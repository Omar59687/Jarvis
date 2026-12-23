from __future__ import annotations

import http.client
import socket
import json
from pathlib import Path
import threading
import unittest
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from jarvis_core.ollama import GenerationResult, OllamaClient, OllamaModelUnavailable, OllamaTimeout
from jarvis_core.lmstudio import LMStudioBionicClient
from prototypes.m03_b1.service import (
    CHAT_HISTORY_CONTEXT_MAX_BYTES,
    CHAT_HISTORY_MAX_TURNS,
    API_PREFIX,
    GENERAL_CHAT_SYSTEM_PROMPT,
    SESSION_IDLE_SECONDS,
    _bounded_conversation_turns,
    make_server,
)


MODEL = "prism-ml/bonsai-27b"


class FakeGenerator:
    def __init__(self, result=None, error=None):
        self.result = result or GenerationResult(model=MODEL, text="I'm doing well, thanks!", done=True)
        self.error = error
        self.calls = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.completed = threading.Event()
        self.block = False

    def generate(self, prompt, model, *, system_prompt=None, temperature=0.3, max_output_tokens=192):
        if isinstance(system_prompt, str) and system_prompt.startswith("Classify one Jarvis user request"):
            self.entered.set()
            if self.block:
                self.release.wait(timeout=4)
            if self.error is not None:
                self.completed.set()
                raise self.error
            self.completed.set()
            return GenerationResult(
                model=model,
                text='{"schema_version":1,"intent":"conversation","tool":null,"arguments":{},'
                     '"clarification":null}',
                done=True,
            )
        self.calls.append((prompt, model, system_prompt, max_output_tokens))
        self.entered.set()
        if self.block:
            self.release.wait(timeout=4)
        if self.error is not None:
            self.completed.set()
            raise self.error
        self.completed.set()
        return self.result


class MutableClock:
    def __init__(self, value=100.0):
        self.value = value

    def __call__(self):
        return self.value


class M03B1LocalChatTests(unittest.TestCase):
    def setUp(self):
        self.generator = FakeGenerator()
        self.server = make_server(0, generator=self.generator, model=MODEL, pairing_code="test-pairing-code")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://{self.server.expected_host}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, path, *, payload=None, raw=None, method="POST", headers=None, origin="expected", host="expected"):
        request_headers = {"Content-Type": "application/json"}
        if origin == "expected":
            request_headers["Origin"] = self.server.expected_origin
        elif origin is not None:
            request_headers["Origin"] = origin
        if host == "expected":
            request_headers["Host"] = self.server.expected_host
        elif host is not None:
            request_headers["Host"] = host
        if headers:
            request_headers.update(headers)
        body = raw
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = Request(self.base + path, data=body, method=method, headers=request_headers)
        try:
            with urlopen(req, timeout=5) as response:
                return response.status, response.headers, response.read()
        except HTTPError as response:
            with response:
                return response.code, response.headers, response.read()

    def pair(self):
        status, headers, body = self.request(f"{API_PREFIX}/session/pair", payload={
            "pairing_code": self.server.pairing.terminal_code
        })
        self.assertEqual(status, 200)
        cookie = headers.get("Set-Cookie", "").split(";", 1)[0]
        csrf = json.loads(body)["csrf_token"]
        return cookie, csrf

    def chat(self, *, cookie=None, csrf=None, message="How are you?", origin="expected", host="expected", raw=None):
        headers = {}
        if cookie:
            headers["Cookie"] = cookie
        if csrf is not None:
            headers["X-Jarvis-CSRF"] = csrf
        body = raw if raw is not None else json.dumps({"message": message}, ensure_ascii=False).encode("utf-8")
        return self.request(f"{API_PREFIX}/chat", raw=body, headers=headers, origin=origin, host=host)

    def test_binds_loopback_serves_shared_galaxy_and_harmless_health(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        status, headers, body = self.request("/health", method="GET", origin=None)
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["service"], "m03-b2")
        self.assertIs(payload["data_connected"], False)
        self.assertIsInstance(payload["lifecycle"], dict)
        self.assertEqual(
            set(payload["lifecycle"].keys()),
            {"loopback_only", "gates", "recovery_never_resumed"},
        )
        self.assertIs(payload["lifecycle"]["loopback_only"], True)
        self.assertIs(payload["lifecycle"]["recovery_never_resumed"], True)
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        status, _, body = self.request("/", method="GET", origin=None)
        self.assertEqual(status, 200)
        self.assertIn(b"Knowledge galaxy", body)
        status, _, body = self.request("/chat.css", method="GET", origin=None)
        self.assertEqual(status, 200)
        self.assertIn(b".chat-form", body)
        status, _, body = self.request("/chat-ui-state.mjs", method="GET", origin=None)
        self.assertEqual(status, 200)
        self.assertIn(b"chatInputPlaceholder", body)

    def test_pairing_sets_http_only_strict_cookie_and_one_time_code_cannot_replay(self):
        code = self.server.pairing.terminal_code
        status, headers, body = self.request(f"{API_PREFIX}/session/pair", payload={"pairing_code": code})
        self.assertEqual(status, 200)
        cookie = headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn(f"Path={API_PREFIX}", cookie)
        self.assertIn("Max-Age=14400", cookie)
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        payload = json.loads(body)
        self.assertEqual(payload["model"], MODEL)
        self.assertNotEqual(payload["csrf_token"], code)
        status, _, _ = self.request(f"{API_PREFIX}/session/pair", payload={"pairing_code": code})
        self.assertEqual(status, 401)
        self.assertEqual(self.generator.calls, [])

    def test_pairing_retries_and_expiry_are_bounded(self):
        for _ in range(5):
            status, _, _ = self.request(f"{API_PREFIX}/session/pair", payload={"pairing_code": "wrong"})
            self.assertEqual(status, 401)
        status, _, _ = self.request(f"{API_PREFIX}/session/pair", payload={
            "pairing_code": self.server.pairing.terminal_code
        })
        self.assertEqual(status, 401)
        clock = MutableClock(0)
        other = make_server(0, generator=FakeGenerator(), model=MODEL, pairing_code="expires", clock=clock)
        thread = threading.Thread(target=other.serve_forever, daemon=True)
        thread.start()
        try:
            clock.value = 301
            request = Request(f"http://{other.expected_host}{API_PREFIX}/session/pair",
                              data=json.dumps({"pairing_code": "expires"}).encode(), method="POST",
                              headers={"Host": other.expected_host, "Origin": other.expected_origin,
                                       "Content-Type": "application/json"})
            with self.assertRaises(HTTPError) as caught:
                urlopen(request, timeout=5)
            with caught.exception as response:
                self.assertEqual(response.code, 401)
        finally:
            other.shutdown()
            other.server_close()
            thread.join(timeout=2)

    def test_unauthenticated_and_expired_sessions_never_call_generator(self):
        status, _, _ = self.chat()
        self.assertEqual(status, 401)
        cookie, csrf = self.pair()
        clock = MutableClock(10)
        other_generator = FakeGenerator()
        other = make_server(0, generator=other_generator, model=MODEL, pairing_code="expiry-code", clock=clock)
        thread = threading.Thread(target=other.serve_forever, daemon=True)
        thread.start()
        try:
            origin = other.expected_origin
            host = other.expected_host
            status, headers, body = self.request_to(other, f"{API_PREFIX}/session/pair", {"pairing_code": "expiry-code"})
            self.assertEqual(status, 200)
            expired_cookie = headers.get("Set-Cookie", "").split(";", 1)[0]
            expired_csrf = json.loads(body)["csrf_token"]
            clock.value += SESSION_IDLE_SECONDS + 1
            status, _, _ = self.request_to(other, f"{API_PREFIX}/chat", {"message": "hello"},
                                           cookie=expired_cookie, csrf=expired_csrf)
            self.assertEqual(status, 401)
            self.assertEqual(other_generator.calls, [])
        finally:
            other.shutdown()
            other.server_close()
            thread.join(timeout=2)
        self.assertEqual(self.generator.calls, [])

    def request_to(self, server, path, payload, *, cookie=None, csrf=None):
        headers = {"Host": server.expected_host, "Origin": server.expected_origin,
                   "Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        if csrf:
            headers["X-Jarvis-CSRF"] = csrf
        req = Request(f"http://{server.expected_host}{path}", data=json.dumps(payload).encode(),
                      method="POST", headers=headers)
        try:
            with urlopen(req, timeout=5) as response:
                return response.status, response.headers, response.read()
        except HTTPError as response:
            with response:
                return response.code, response.headers, response.read()

    def test_origin_host_and_csrf_are_checked_before_generation(self):
        cookie, csrf = self.pair()
        for origin in ("https://attacker.example", "null", None):
            status, headers, _ = self.chat(cookie=cookie, csrf=csrf, origin=origin)
            self.assertEqual(status, 403)
            self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        status, _, _ = self.chat(cookie=cookie, csrf=csrf, host="attacker.example")
        self.assertEqual(status, 421)
        status, _, _ = self.chat(cookie=cookie, csrf="wrong")
        self.assertEqual(status, 403)
        self.assertEqual(self.generator.calls, [])

    def test_authorized_chat_uses_fixed_model_and_temporary_session_context(self):
        cookie, csrf = self.pair()
        for message in ("How are you?", "What was my previous question?"):
            self.generator.result = GenerationResult(model=MODEL, text="I'm doing well, thanks!", done=True)
            status, headers, body = self.chat(cookie=cookie, csrf=csrf, message=message)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"reply": "I'm doing well, thanks!", "model": MODEL,
                                                "provider": "test"})
            self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        self.assertEqual(len(self.generator.calls), 2)
        prompt, model, system_prompt, max_output_tokens = self.generator.calls[0]
        self.assertIn('"How are you?"', prompt)
        self.assertIn('"What was my previous question?"', self.generator.calls[1][0])
        self.assertIn('"assistant":"I\'m doing well, thanks!"', self.generator.calls[1][0])
        self.assertEqual(model, MODEL)
        self.assertTrue(system_prompt.startswith(GENERAL_CHAT_SYSTEM_PROMPT))
        self.assertIn("Reply language for this turn: English.", system_prompt)
        self.assertIn("no access to the user's other memories", system_prompt)
        self.assertNotIn("[D1]", system_prompt)
        self.assertEqual(max_output_tokens, 192)

    def test_transcribed_voice_text_shares_the_same_authenticated_history(self):
        cookie, csrf = self.pair()
        status, _, _ = self.request(f"{API_PREFIX}/chat", payload={"message": "First spoken question"},
                                    headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf})
        self.assertEqual(status, 200)
        status, _, _ = self.chat(cookie=cookie, csrf=csrf, message="Follow-up from text")
        self.assertEqual(status, 200)
        self.assertIn('"First spoken question"', self.generator.calls[1][0])

    def test_conversation_history_isolated_between_authenticated_sessions(self):
        first_cookie, first_csrf = self.pair()
        self.assertEqual(self.chat(cookie=first_cookie, csrf=first_csrf, message="Private first question")[0], 200)
        second_session_id, second_record = self.server.sessions.issue()
        second_cookie = f"jarvis_local_session={second_session_id}"
        second_csrf = second_record.csrf_token
        self.assertEqual(self.chat(cookie=second_cookie, csrf=second_csrf, message="Second session")[0], 200)
        self.assertNotIn("Private first question", self.generator.calls[1][0])

    def test_disconnected_chat_request_does_not_store_generated_turn(self):
        cookie, csrf = self.pair()
        self.generator.block = True
        conn = http.client.HTTPConnection(self.server.expected_host, timeout=5)
        result = []
        payload = json.dumps({"message": "Cancelled private question"}).encode("utf-8")
        headers = {"Host": self.server.expected_host, "Origin": self.server.expected_origin,
                   "Cookie": cookie, "X-Jarvis-CSRF": csrf,
                   "Content-Type": "application/json", "Content-Length": str(len(payload))}
        worker = threading.Thread(target=lambda: self._send_raw_chat(conn, payload, headers, result), daemon=True)
        worker.start()
        self.assertTrue(self.generator.entered.wait(timeout=2))
        if conn.sock is not None:
            conn.sock.shutdown(socket.SHUT_RDWR)
        conn.close()
        self.generator.release.set()
        self.assertTrue(self.generator.completed.wait(timeout=2))
        worker.join(timeout=2)
        self.generator.block = False
        self.assertEqual(self.chat(cookie=cookie, csrf=csrf, message="Next question")[0], 200)
        self.assertNotIn("Cancelled private question", self.generator.calls[-1][0])

    @staticmethod
    def _send_raw_chat(conn, payload, headers, result):
        try:
            conn.request("POST", f"{API_PREFIX}/chat", body=payload, headers=headers)
            response = conn.getresponse()
            result.append(response.status)
        except OSError:
            pass

    def test_context_window_is_recent_ordered_and_byte_bounded(self):
        turns = [(f"q{i}", f"a{i}") for i in range(CHAT_HISTORY_MAX_TURNS + 4)]
        bounded = _bounded_conversation_turns(turns, CHAT_HISTORY_CONTEXT_MAX_BYTES)
        self.assertLessEqual(len(bounded), CHAT_HISTORY_MAX_TURNS)
        self.assertEqual(bounded, turns[-len(bounded):])
        serialized = json.dumps([{"user": u, "assistant": a} for u, a in bounded],
                                ensure_ascii=False, separators=(",", ":"))
        self.assertLessEqual(len(serialized.encode("utf-8")), CHAT_HISTORY_CONTEXT_MAX_BYTES)

    def test_logout_revokes_session_and_drops_its_conversation_context(self):
        cookie, csrf = self.pair()
        self.assertEqual(self.chat(cookie=cookie, csrf=csrf, message="Temporary session question")[0], 200)
        session_id = cookie.split("=", 1)[1]
        status, _, body = self.request(f"{API_PREFIX}/session", method="DELETE",
                                       headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf})
        self.assertEqual(status, 200)
        self.assertIsNone(self.server.sessions.resolve(session_id))
        status, _, body = self.chat(cookie=cookie, csrf=csrf, message="After logout")
        self.assertEqual(status, 401)
        self.assertEqual(len(self.generator.calls), 1)
    def test_failed_generation_does_not_enter_conversation_history(self):
        cookie, csrf = self.pair()
        self.generator.error = RuntimeError("synthetic provider failure")
        self.assertEqual(self.chat(cookie=cookie, csrf=csrf, message="Do not retain this failed turn")[0], 502)
        self.generator.error = None
        self.assertEqual(self.chat(cookie=cookie, csrf=csrf, message="Next turn")[0], 200)
        self.assertEqual(len(self.generator.calls), 1)
        self.assertNotIn("Do not retain this failed turn", self.generator.calls[0][0])

    def test_duplicate_generation_is_rejected_and_chat_rate_is_bounded(self):
        cookie, csrf = self.pair()
        self.generator.block = True
        first_result = []
        first = threading.Thread(target=lambda: first_result.append(
            self.chat(cookie=cookie, csrf=csrf, message="first")
        ), daemon=True)
        first.start()
        self.assertTrue(self.generator.entered.wait(timeout=2))
        status, _, _ = self.chat(cookie=cookie, csrf=csrf, message="duplicate")
        self.assertEqual(status, 409)
        self.assertEqual(len(self.generator.calls), 0)
        self.generator.release.set()
        first.join(timeout=5)
        self.assertFalse(first.is_alive())
        self.assertEqual(first_result[0][0], 200)

        self.generator.block = False
        for _ in range(5):
            status, _, _ = self.chat(cookie=cookie, csrf=csrf)
            self.assertEqual(status, 200)
        status, _, body = self.chat(cookie=cookie, csrf=csrf)
        self.assertEqual(status, 429)
        self.assertEqual(json.loads(body), {"error": "rate_limited"})

    def test_request_limits_and_malformed_messages_are_rejected(self):
        cookie, csrf = self.pair()
        too_large = b"{" + b" " * 4096 + b"}"
        status, _, _ = self.chat(cookie=cookie, csrf=csrf, raw=too_large)
        self.assertEqual(status, 413)
        status, _, _ = self.chat(cookie=cookie, csrf=csrf, message="x" * 1001)
        self.assertEqual(status, 400)
        status, _, _ = self.chat(cookie=cookie, csrf=csrf, message="  ")
        self.assertEqual(status, 400)
        self.assertEqual(self.generator.calls, [])

    def test_model_errors_are_redacted_and_local_model_absence_is_clear(self):
        cookie, csrf = self.pair()
        self.generator.error = RuntimeError("secret-token C:\\private\\path stack trace")
        status, _, body = self.chat(cookie=cookie, csrf=csrf)
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body), {"error": "generation_failed"})
        self.assertNotIn(b"secret-token", body)
        self.assertNotIn(b"private", body)
        self.generator.error = OllamaModelUnavailable("private local detail")
        status, _, body = self.chat(cookie=cookie, csrf=csrf)
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body), {"error": "model_not_installed"})
        self.generator.error = OllamaTimeout("private timed-out request detail")
        status, _, body = self.chat(cookie=cookie, csrf=csrf)
        self.assertEqual(status, 504)
        self.assertEqual(json.loads(body), {"error": "generation_timeout"})
        self.assertNotIn(b"private", body)
        self.generator.error = None
        self.generator.result = GenerationResult(model=MODEL, text="x" * 16001, done=True)
        status, _, body = self.chat(cookie=cookie, csrf=csrf)
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body), {"error": "generation_failed"})
        self.generator.result = GenerationResult(model=MODEL, text="\ud800", done=True)
        status, _, body = self.chat(cookie=cookie, csrf=csrf)
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body), {"error": "generation_failed"})

    def test_incomplete_generation_is_rejected_with_generic_error(self):
        cookie, csrf = self.pair()
        incomplete_results = (
            GenerationResult(model=MODEL, text="partial secret answer", done=False),
            SimpleNamespace(text="partial without completion field"),
            SimpleNamespace(text="partial with invalid completion", done="true"),
        )
        for result in incomplete_results:
            self.generator.result = result
            status, _, body = self.chat(cookie=cookie, csrf=csrf)
            self.assertEqual(status, 502)
            self.assertEqual(json.loads(body), {"error": "generation_failed"})
            self.assertNotIn(b"partial", body)

    def test_factory_requires_explicit_provider_model_and_loopback_endpoint(self):
        with self.assertRaises(ValueError):
            make_server(0)
        with self.assertRaises(ValueError):
            make_server(0, provider="lmstudio", model=MODEL)
        server = make_server(0, provider="lmstudio", model=MODEL,
                             base_url="http://127.0.0.1:1235", timeout=120)
        try:
            self.assertIsInstance(server.generator, LMStudioBionicClient)
            self.assertEqual(server.generator._endpoint, "http://127.0.0.1:1235/api/v1/chat")
            self.assertEqual(server.generator.reasoning, "off")
            self.assertEqual(server.model, MODEL)
            self.assertEqual(server.provider_name, "lmstudio")
        finally:
            server.server_close()
        ollama = make_server(0, provider="ollama", model="gemma3:4b",
                             base_url="http://127.0.0.1:11434")
        try:
            self.assertIsInstance(ollama.generator.client, OllamaClient)
            self.assertEqual(ollama.generator.client.allowed_models, frozenset({"gemma3:4b"}))
            self.assertEqual(ollama.generator.client._origin, "http://127.0.0.1:11434")
        finally:
            ollama.server_close()

    def test_authenticated_chat_returns_bionic_message_through_local_service(self):
        class FakeBionicTransport:
            def __init__(self):
                self.requests = []

            def request(self, url, body, timeout, max_response_bytes):
                payload = json.loads(body.decode("utf-8"))
                self.requests.append((url, payload, timeout))
                if payload.get("system_prompt", "").startswith("Classify one Jarvis user request"):
                    response = ('{"schema_version":1,"intent":"conversation","tool":null,"arguments":{},'
                                '"clarification":null}')
                    return 200, json.dumps({"output": [{"type": "message", "content": response}]}).encode()
                return 200, json.dumps({"output": [{"type": "message", "content": "I’m well, thanks."}]}).encode()

        transport = FakeBionicTransport()
        provider = LMStudioBionicClient("http://127.0.0.1:1235", transport=transport)
        other = make_server(0, provider="lmstudio", model=MODEL,
                            base_url="http://127.0.0.1:1235", generator=provider,
                            pairing_code="bionic-code")
        thread = threading.Thread(target=other.serve_forever, daemon=True)
        thread.start()
        try:
            status, headers, body = self.request_to(
                other, f"{API_PREFIX}/session/pair", {"pairing_code": "bionic-code"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["provider"], "lmstudio")
            cookie = headers.get("Set-Cookie", "").split(";", 1)[0]
            csrf = json.loads(body)["csrf_token"]
            status, _, body = self.request_to(
                other, f"{API_PREFIX}/chat", {"message": "How are you?"},
                cookie=cookie, csrf=csrf,
            )
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {
                "reply": "I’m well, thanks.", "model": MODEL, "provider": "lmstudio",
            })
            self.assertEqual(transport.requests[0][1]["reasoning"], "off")
            self.assertIs(transport.requests[0][1]["store"], False)
        finally:
            other.shutdown()
            other.server_close()
            thread.join(timeout=2)

    def test_frontend_uses_same_origin_chat_and_never_persists_or_calls_ollama(self):
        app_js = (Path(__file__).parents[1] / "prototypes/m03_b1/app.js").read_text(encoding="utf-8")
        page = (Path(__file__).parents[1] / "prototypes/m03_b1/index.html").read_text(encoding="utf-8")
        self.assertIn('fetch("/api/v1/chat"', app_js)
        self.assertIn("setTimeout(() => controller.abort(), 310000)", app_js)
        self.assertNotIn("gemma3:4b", app_js)
        self.assertIn("value.model !== configuredModel", app_js)
        self.assertIn('"X-Jarvis-CSRF": csrfToken', app_js)
        self.assertIn("sending || !csrfToken", app_js)
        self.assertIn("autocomplete=\"one-time-code\"", page)
        self.assertIn('id="chat-mode"', page)
        self.assertIn("Workspace knowledge to search the selected authorized workspace", page)
        self.assertNotIn("localStorage", app_js)
        self.assertNotIn("sessionStorage", app_js)
        self.assertNotIn("11434", app_js)
        self.assertNotIn('fetch("http', app_js.lower())
        self.assertNotIn('"/api/chat"', app_js.lower())
        self.assertNotIn("/api/v1/chat", (Path(__file__).parents[1] / "prototypes/m03_a/app.js").read_text(encoding="utf-8"))

    def test_p2a_ui_uses_authenticated_workspace_and_explicit_memory_review_only(self):
        app_js = (Path(__file__).parents[1] / "prototypes/m03_b1/app.js").read_text(encoding="utf-8")
        index_html = (Path(__file__).parents[1] / "prototypes/m03_b1/index.html").read_text(encoding="utf-8")
        self.assertIn('fetch("/api/v1/workspaces"', app_js)
        self.assertIn("/api/v1/session/workspace", app_js)
        self.assertIn('fetch("/api/v1/memory-candidates"', app_js)
        self.assertIn("memoryProposalPayload({", app_js)
        self.assertIn("if (response.status === 401)", app_js)
        self.assertIn("evidence_request_expired:", (Path(__file__).parents[1] / "prototypes/m03_b1/chat-ui-state.mjs").read_text(encoding="utf-8"))
        self.assertIn('confirmed_snapshot: true', app_js)
        self.assertIn('retain_existing_sources: true', app_js)
        self.assertIn('data-ar=', index_html)
        self.assertIn('id="candidate-review-dialog"', index_html)
        self.assertIn('id="evidence-panel"', index_html)
        self.assertIn('id="workspace-select"', index_html)
        self.assertNotIn("localStorage", app_js)
        self.assertNotIn("sessionStorage", app_js)
        self.assertNotIn('fetch("http', app_js.lower())
        self.assertIn("العربية", index_html)

    def test_p3_ui_uses_authenticated_developer_endpoints_and_keeps_galaxy_synthetic(self):
        app_js = (Path(__file__).parents[1] / "prototypes/m03_b1/app.js").read_text(encoding="utf-8")
        index_html = (Path(__file__).parents[1] / "prototypes/m03_b1/index.html").read_text(encoding="utf-8")
        self.assertIn('fetch("/api/v1/developer/repositories"', app_js)
        self.assertIn('fetch("/api/v1/developer/chat"', app_js)
        self.assertIn('/graph?limit=300', app_js)
        self.assertIn('/commits`', app_js)
        self.assertIn('/changes?base=', app_js)
        self.assertIn('payload.comparison_base', app_js)
        self.assertIn('createElementNS(svgNS', app_js)
        self.assertIn('label.textContent = node.label', app_js)
        self.assertIn('title.textContent = `${localizeDeveloperValue(node.type)}: ${node.label}`', app_js)
        self.assertIn('edge.confidence === "lexical_partial"', app_js)
        self.assertIn('function localizeDeveloperValue(value)', app_js)
        self.assertIn('excerpt.textContent = change.excerpt', app_js)
        self.assertGreaterEqual(app_js.count('generation !== developerLoadGeneration'), 4)
        self.assertIn('"تحليل AST مكتمل"', app_js)
        self.assertIn('type_changed: "تغيّر النوع"', app_js)
        self.assertIn('font-size: 14px; letter-spacing: 0', (Path(__file__).parents[1] / "prototypes/m03_b1/chat.css").read_text(encoding="utf-8"))
        self.assertIn('"X-Jarvis-CSRF": csrfToken', app_js)
        self.assertIn('id="developer-repo"', index_html)
        self.assertIn('id="developer-results"', index_html)
        self.assertIn('id="developer-answer"', index_html)
        self.assertIn('id="developer-graph-list"', index_html)
        self.assertIn('id="developer-compare-base"', index_html)
        self.assertIn('data-ar="رسم المستودع المرتبط بالالتزام"', index_html)
        self.assertIn("galaxy remains synthetic.", index_html)
        self.assertNotIn('fetch("http', app_js.lower())
        self.assertNotIn("11434", app_js)
        self.assertIn("updateChatInputPlaceholder()", app_js)
        self.assertRegex(app_js, r'import\s*\{[^}]*\bchatInputPlaceholder\b[^}]*\}\s*from "/chat-ui-state\.mjs"')

    def test_repeated_unauthenticated_posts_with_bodies_receive_401_and_close_cleanly(self):
        payload = json.dumps({"message": "Unauthorized request"}).encode("utf-8")
        for _ in range(20):
            connection = http.client.HTTPConnection(self.server.server_address[0],
                                                    self.server.server_address[1], timeout=5)
            try:
                connection.request(
                    "POST", f"{API_PREFIX}/chat", body=payload,
                    headers={"Host": self.server.expected_host,
                             "Origin": self.server.expected_origin,
                             "Content-Type": "application/json"},
                )
                response = connection.getresponse()
                self.assertEqual(response.status, 401)
                self.assertEqual(json.loads(response.read()), {"error": "authentication_required"})
                self.assertEqual(response.getheader("Connection"), "close")
            finally:
                connection.close()
        self.assertEqual(self.generator.calls, [])

    def test_unauthenticated_oversized_declared_body_is_not_read(self):
        connection = http.client.HTTPConnection(self.server.server_address[0],
                                                self.server.server_address[1], timeout=5)
        try:
            connection.putrequest("POST", f"{API_PREFIX}/chat", skip_host=True)
            connection.putheader("Host", self.server.expected_host)
            connection.putheader("Origin", self.server.expected_origin)
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Content-Length", "4097")
            connection.endheaders()
            response = connection.getresponse()
            self.assertEqual(response.status, 401)
            self.assertEqual(json.loads(response.read()), {"error": "authentication_required"})
            self.assertEqual(response.getheader("Connection"), "close")
        finally:
            connection.close()
        self.assertEqual(self.generator.calls, [])


if __name__ == "__main__":
    unittest.main()
