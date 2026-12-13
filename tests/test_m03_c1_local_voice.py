"""HTTP, security, privacy, and integration tests for Jarvis M03-C1 local voice."""
from __future__ import annotations

import http.client
import json
import math
from pathlib import Path
import struct
import tempfile
import threading
import unittest

from jarvis_core.model_provider import GenerationResult
from jarvis_core.storage import Database, Permission, WorkspaceKind
from jarvis_core.voice import (
    SynthesisResult,
    TranscriptionResult,
    VoiceModelUnavailableError,
    VoiceService,
    VoiceSynthesisError,
    VoiceTimeoutError,
    VoiceTranscriptionError,
    wrap_pcm16_as_wav,
)
from prototypes.m03_b1.service import (
    API_PREFIX,
    GENERAL_CHAT_SYSTEM_PROMPT,
    MAX_VOICE_OPS_PER_MINUTE,
    make_server,
)


MODEL = "local-voice-test-model"


def make_wav_bytes(duration_seconds: float = 0.4, sample_rate: int = 16000) -> bytes:
    frames = max(1, int(round(duration_seconds * sample_rate)))
    pcm = bytearray()
    for i in range(frames):
        pcm.extend(struct.pack("<h", int(round(8000 * math.sin(2.0 * math.pi * 440.0 * i / sample_rate)))))
    return wrap_pcm16_as_wav(bytes(pcm), sample_rate=sample_rate, channels=1)


class FakeGenerator:
    def __init__(self, reply: str = "At your service, sir."):
        self.reply = reply
        self.calls: list[tuple] = []

    def generate(self, prompt: str, model: str, *, system_prompt: str | None = None,
                 temperature: float = 0.3, max_output_tokens: int = 192):
        if isinstance(system_prompt, str) and system_prompt.startswith("Classify one Jarvis user request"):
            return GenerationResult(
                model=model,
                text='{"schema_version":1,"intent":"conversation","tool":null,"arguments":{},'
                     '"clarification":null}',
                done=True,
            )
        self.calls.append((prompt, model, system_prompt, max_output_tokens))
        return GenerationResult(model=model, text=self.reply, done=True)


class FakeSTT:
    backend_name = "faster-whisper"

    def __init__(self):
        self.ready = True
        self.error: Exception | None = None
        self.result_text = "What is the status?"
        self.result_lang = "en"
        self.calls: list[tuple[int, str | None]] = []
        self.block = False
        self.started = threading.Event()
        self.release = threading.Event()

    def is_ready(self) -> bool:
        return self.ready

    def transcribe(self, audio_bytes: bytes, *, language: str | None = None) -> TranscriptionResult:
        self.calls.append((len(audio_bytes), language))
        if self.block:
            self.started.set()
            self.release.wait(timeout=5)
        if self.error is not None:
            raise self.error
        return TranscriptionResult(
            text=self.result_text,
            language=language or self.result_lang,
            duration_seconds=0.4,
            backend=self.backend_name,
        )


class FakeTTS:
    backend_name = "piper"
    supported_languages = frozenset({"en", "ar"})

    def __init__(self):
        self.ready = True
        self.error: Exception | None = None
        self.calls: list[tuple[str, str]] = []

    def is_ready(self) -> bool:
        return self.ready

    def synthesize(self, text: str, *, language: str = "en") -> SynthesisResult:
        self.calls.append((text, language))
        if self.error is not None:
            raise self.error
        wav = make_wav_bytes(0.3, sample_rate=22050)
        return SynthesisResult(
            audio_bytes=wav,
            content_type="audio/wav",
            sample_rate=22050,
            duration_seconds=0.3,
            language=language,
            backend=self.backend_name,
        )


class LocalVoiceServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 1000.0
        self.generator = FakeGenerator()
        self.stt = FakeSTT()
        self.tts = FakeTTS()
        self.voice_service = VoiceService(stt=self.stt, tts=self.tts, persona="default")
        self.server = make_server(
            0,
            provider="test",
            model=MODEL,
            generator=self.generator,
            pairing_code="voice-pair-secret",
            voice_service=self.voice_service,
            clock=lambda: self.now,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def raw_request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        server=None,
    ) -> tuple[int, dict[str, str], bytes]:
        srv = server or self.server
        conn = http.client.HTTPConnection(srv.server_address[0], srv.server_address[1], timeout=5)
        try:
            req_headers = {"Host": srv.expected_host}
            if method in {"POST", "PUT", "DELETE"}:
                req_headers["Origin"] = srv.expected_origin
            if headers:
                req_headers.update(headers)
            conn.request(method, path, body=body, headers=req_headers)
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read()
        finally:
            conn.close()

    def pair(self, server=None, code: str = "voice-pair-secret") -> tuple[str, str]:
        payload = json.dumps({"pairing_code": code}).encode("utf-8")
        status, headers, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/session/pair",
            body=payload,
            headers={"Content-Type": "application/json"},
            server=server,
        )
        self.assertEqual(status, 200)
        cookie = headers.get("Set-Cookie", "").split(";", 1)[0]
        csrf = json.loads(body)["csrf_token"]
        return cookie, csrf

    def test_voice_status_requires_auth_and_reports_offline_posture(self) -> None:
        status, _, body = self.raw_request("GET", f"{API_PREFIX}/voice/status")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body), {"error": "authentication_required"})

        cookie, _ = self.pair()
        # Foreign Origin rejected even on GET
        status, _, body = self.raw_request(
            "GET",
            f"{API_PREFIX}/voice/status",
            headers={"Cookie": cookie, "Origin": "http://evil.example"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body), {"error": "origin_not_allowed"})

        status, headers, body = self.raw_request(
            "GET",
            f"{API_PREFIX}/voice/status",
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertIn("media-src 'self' blob:", headers.get("Content-Security-Policy", ""))
        payload = json.loads(body)
        self.assertEqual(payload["mode"], "push_to_talk")
        self.assertTrue(payload["stt_configured"])
        self.assertTrue(payload["stt_ready"])
        self.assertEqual(payload["stt_backend"], "faster-whisper")
        self.assertTrue(payload["tts_configured"])
        self.assertTrue(payload["tts_ready"])
        self.assertEqual(payload["tts_backend"], "piper")
        self.assertEqual(payload["languages"], ["ar", "en"])
        self.assertFalse(payload["raw_audio_stored"])
        self.assertFalse(payload["transcripts_stored"])
        self.assertFalse(payload["browser_speech_fallback"])

    def test_transcribe_security_validation_errors_and_bilingual_success(self) -> None:
        wav = make_wav_bytes(0.4)
        # Unauthenticated rejected before reading oversized body
        conn = http.client.HTTPConnection(self.server.server_address[0], self.server.server_address[1], timeout=5)
        try:
            conn.putrequest("POST", f"{API_PREFIX}/voice/transcribe", skip_host=True)
            conn.putheader("Host", self.server.expected_host)
            conn.putheader("Origin", self.server.expected_origin)
            conn.putheader("Content-Type", "audio/wav")
            conn.putheader("Content-Length", "99999999")
            conn.endheaders()
            resp = conn.getresponse()
            self.assertEqual(resp.status, 401)
            self.assertEqual(json.loads(resp.read()), {"error": "authentication_required"})
        finally:
            conn.close()

        cookie, csrf = self.pair()
        # Missing CSRF rejected
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/transcribe",
            body=wav,
            headers={"Cookie": cookie, "Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body), {"error": "csrf_rejected"})

        # Wrong Content-Type rejected
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/transcribe",
            body=wav,
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "audio/webm"},
        )
        self.assertEqual(status, 415)
        self.assertEqual(json.loads(body), {"error": "wav_audio_required"})

        # Corrupt WAV rejected
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/transcribe",
            body=b"NOT_A_WAV_FILE" * 10,
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "invalid_audio"})

        # Invalid language hint rejected
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/transcribe",
            body=wav,
            headers={
                "Cookie": cookie,
                "X-Jarvis-CSRF": csrf,
                "Content-Type": "audio/wav",
                "X-Jarvis-Voice-Language": "fr",
            },
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "invalid_language"})

        # Valid English transcription
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/transcribe",
            body=wav,
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {
            "text": "What is the status?",
            "language": "en",
            "duration_seconds": 0.4,
            "backend": "faster-whisper",
        })

        # Valid Arabic transcription
        self.stt.result_text = "ما هو الوضع الحالي؟"
        self.stt.result_lang = "ar"
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/transcribe",
            body=wav,
            headers={
                "Cookie": cookie,
                "X-Jarvis-CSRF": csrf,
                "Content-Type": "audio/wav",
                "X-Jarvis-Voice-Language": "ar",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["text"], "ما هو الوضع الحالي؟")
        self.assertEqual(json.loads(body)["language"], "ar")

        # Unavailable model / timeout / generic error redaction
        self.stt.error = VoiceModelUnavailableError("secret C:\\models\\whisper path")
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/transcribe",
            body=wav,
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body), {"error": "stt_model_unavailable"})
        self.assertNotIn(b"secret", body)

        self.stt.error = VoiceTimeoutError("timed out")
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/transcribe",
            body=wav,
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 504)
        self.assertEqual(json.loads(body), {"error": "transcription_timeout"})

        self.stt.error = VoiceTranscriptionError("internal stack secret")
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/transcribe",
            body=wav,
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body), {"error": "transcription_failed"})
        self.assertNotIn(b"secret", body)

    def test_synthesize_security_validation_and_wav_playback_headers(self) -> None:
        cookie, csrf = self.pair()
        # Reject unknown fields and identity spoofing
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/synthesize",
            body=json.dumps({"text": "Hello", "actor_id": "admin"}).encode("utf-8"),
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "invalid_request"})

        # Reject invalid language
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/synthesize",
            body=json.dumps({"text": "Hello", "language": "de"}).encode("utf-8"),
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "invalid_language"})

        # Success English
        status, headers, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/synthesize",
            body=json.dumps({"text": "Very good, sir.", "language": "en"}).encode("utf-8"),
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "audio/wav")
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("X-Jarvis-Voice-Backend"), "piper")
        self.assertEqual(headers.get("X-Jarvis-Voice-Language"), "en")
        self.assertEqual(body[:4], b"RIFF")

        # Success Arabic
        status, headers, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/synthesize",
            body=json.dumps({"text": "بكل سرور يا سيدي.", "language": "ar"}).encode("utf-8"),
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("X-Jarvis-Voice-Language"), "ar")

        # Unavailable TTS model redacts detail
        self.tts.error = VoiceModelUnavailableError("C:\\private\\voice.onnx missing")
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/synthesize",
            body=json.dumps({"text": "Hello"}).encode("utf-8"),
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
        )
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body), {"error": "tts_model_unavailable"})
        self.assertNotIn(b"private", body)

        self.tts.error = VoiceSynthesisError("internal secret")
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/synthesize",
            body=json.dumps({"text": "Hello"}).encode("utf-8"),
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
        )
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body), {"error": "synthesis_failed"})
        self.assertNotIn(b"secret", body)

        self.tts.error = VoiceTimeoutError("private timeout detail")
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/synthesize",
            body=json.dumps({"text": "مرحبا.", "language": "ar"}).encode("utf-8"),
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
        )
        self.assertEqual(status, 504)
        self.assertEqual(json.loads(body), {"error": "synthesis_timeout"})
        self.assertNotIn(b"private", body)

    def test_voice_concurrency_and_rate_limit(self) -> None:
        cookie, csrf = self.pair()
        wav = make_wav_bytes(0.3)
        self.stt.block = True
        first_result: list[tuple] = []

        def run_first():
            first_result.append(self.raw_request(
                "POST",
                f"{API_PREFIX}/voice/transcribe",
                body=wav,
                headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "audio/wav"},
            ))

        worker = threading.Thread(target=run_first)
        worker.start()
        self.assertTrue(self.stt.started.wait(timeout=5))
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/transcribe",
            body=wav,
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body), {"error": "voice_in_progress"})
        self.stt.release.set()
        worker.join(timeout=5)
        self.assertEqual(first_result[0][0], 200)

        self.stt.block = False
        for _ in range(MAX_VOICE_OPS_PER_MINUTE - 1):
            status, _, _ = self.raw_request(
                "POST",
                f"{API_PREFIX}/voice/transcribe",
                body=wav,
                headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "audio/wav"},
            )
            self.assertEqual(status, 200)
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/voice/transcribe",
            body=wav,
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 429)
        self.assertEqual(json.loads(body), {"error": "rate_limited"})

    def test_unconfigured_backends_return_503_without_fallback(self) -> None:
        other = make_server(
            0,
            provider="test",
            model=MODEL,
            generator=FakeGenerator(),
            pairing_code="no-voice-code",
            voice_service=VoiceService(stt=None, tts=None),
        )
        t = threading.Thread(target=other.serve_forever, daemon=True)
        t.start()
        try:
            cookie, csrf = self.pair(server=other, code="no-voice-code")
            status, _, body = self.raw_request(
                "POST",
                f"{API_PREFIX}/voice/transcribe",
                body=make_wav_bytes(0.3),
                headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "audio/wav"},
                server=other,
            )
            self.assertEqual(status, 503)
            self.assertEqual(json.loads(body), {"error": "voice_stt_not_configured"})

            status, _, body = self.raw_request(
                "POST",
                f"{API_PREFIX}/voice/synthesize",
                body=json.dumps({"text": "Hello"}).encode("utf-8"),
                headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
                server=other,
            )
            self.assertEqual(status, 503)
            self.assertEqual(json.loads(body), {"error": "voice_tts_not_configured"})
        finally:
            other.shutdown()
            other.server_close()
            t.join(timeout=2)

    def test_voice_mode_chat_applies_jarvis_persona_and_preserves_default_chat(self) -> None:
        cookie, csrf = self.pair()
        # Standard typed chat keeps the base safeguards and adds per-turn language guidance.
        status, _, _ = self.raw_request(
            "POST",
            f"{API_PREFIX}/chat",
            body=json.dumps({"message": "Hello"}).encode("utf-8"),
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        prompt = self.generator.calls[-1][2]
        self.assertTrue(prompt.startswith(GENERAL_CHAT_SYSTEM_PROMPT))
        self.assertIn("Reply language for this turn: English.", prompt)
        self.assertNotIn("British-butler", prompt)

        # Voice-mode chat activates Jarvis butler persona while keeping safety rules
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/chat",
            body=json.dumps({"message": "Good evening Jarvis", "voice_mode": True}).encode("utf-8"),
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {
            "reply": "At your service, sir.",
            "model": MODEL,
            "provider": "test",
        })
        prompt = self.generator.calls[-1][2]
        self.assertIn("no access to the user's other memories", prompt)
        self.assertIn("British-butler", prompt)
        self.assertIn("Never claim to have executed tasks", prompt)

        # Non-boolean voice_mode rejected
        status, _, body = self.raw_request(
            "POST",
            f"{API_PREFIX}/chat",
            body=json.dumps({"message": "Hello", "voice_mode": "yes"}).encode("utf-8"),
            headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "invalid_request"})

    def test_voice_transcripts_and_text_followups_share_session_conversation_context(self) -> None:
        cookie, csrf = self.pair()
        headers = {"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "audio/wav"}

        # Simulate an authenticated local STT transcript, then use the same chat endpoint
        # that text input uses. The generated reply is retained in this session only.
        first_question = "What was my first question?"
        self.stt.result_text = first_question
        status, _, body = self.raw_request(
            "POST", f"{API_PREFIX}/voice/transcribe", body=make_wav_bytes(), headers=headers,
        )
        self.assertEqual(status, 200)
        transcript = json.loads(body)["text"]
        self.assertEqual(transcript, first_question)
        chat_headers = {"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"}
        status, _, body = self.raw_request(
            "POST", f"{API_PREFIX}/chat",
            body=json.dumps({"message": transcript, "voice_mode": True}).encode("utf-8"),
            headers=chat_headers,
        )
        self.assertEqual(status, 200)
        first_reply = json.loads(body)["reply"]
        self.assertIn("British-butler", self.generator.calls[-1][2])

        # A text follow-up receives the earlier voice transcript and assistant reply.
        self.generator.reply = "You asked what your first question was, sir."
        follow_up = "What was my previous question?"
        status, _, body = self.raw_request(
            "POST", f"{API_PREFIX}/chat",
            body=json.dumps({"message": follow_up}).encode("utf-8"),
            headers=chat_headers,
        )
        self.assertEqual(status, 200)
        self.assertIn(first_question, self.generator.calls[-1][0])
        self.assertIn(first_reply, self.generator.calls[-1][0])

        # A later voice-mode turn sees the text question and both preceding replies.
        self.stt.result_text = "And what did you tell me?"
        status, _, body = self.raw_request(
            "POST", f"{API_PREFIX}/voice/transcribe", body=make_wav_bytes(), headers=headers,
        )
        self.assertEqual(status, 200)
        second_transcript = json.loads(body)["text"]
        status, _, body = self.raw_request(
            "POST", f"{API_PREFIX}/chat",
            body=json.dumps({"message": second_transcript, "voice_mode": True}).encode("utf-8"),
            headers=chat_headers,
        )
        self.assertEqual(status, 200)
        prompt = self.generator.calls[-1][0]
        self.assertIn(follow_up, prompt)
        self.assertIn("And what did you tell me?", prompt)
        self.assertIn("You asked what your first question was, sir.", prompt)

        session_id = cookie.split("=", 1)[1]
        record = self.server.sessions.resolve(session_id)
        self.assertIsNotNone(record)
        history = self.server.sessions.conversation_history(session_id, None)
        self.assertIsNotNone(history)
        self.assertEqual(len(history), 3)
        self.assertEqual(len(record.conversation_turns), 3)
        self.assertEqual(record.conversation_turns[0][0], first_question)
        self.assertEqual(record.conversation_turns[1][0], follow_up)
        self.assertEqual(record.conversation_turns[2][0], second_transcript)

    def test_minor_voice_transcript_variations_reach_authenticated_semantic_chat(self) -> None:
        cookie, csrf = self.pair()
        audio_headers = {
            "Cookie": cookie,
            "X-Jarvis-CSRF": csrf,
            "Content-Type": "audio/wav",
        }
        chat_headers = {
            "Cookie": cookie,
            "X-Jarvis-CSRF": csrf,
            "Content-Type": "application/json",
        }
        transcript_variations = (
            "Could you show my task list?",
            "Could you show my tasks?",
        )

        for variation in transcript_variations:
            self.stt.result_text = variation
            status, _, body = self.raw_request(
                "POST", f"{API_PREFIX}/voice/transcribe",
                body=make_wav_bytes(), headers=audio_headers,
            )
            self.assertEqual(status, 200)
            transcript = json.loads(body)["text"]
            self.assertEqual(transcript, variation)

            status, _, chat_body = self.raw_request(
                "POST", f"{API_PREFIX}/chat",
                body=json.dumps(
                    {"message": transcript, "voice_mode": True},
                ).encode("utf-8"),
                headers=chat_headers,
            )
            self.assertEqual(status, 200)
            self.assertIn(variation, self.generator.calls[-1][0])
            self.assertIn("Adopt the Jarvis persona", self.generator.calls[-1][2])
            chat_result = json.loads(chat_body)
            self.assertNotIn("preview", chat_result)
            self.assertNotIn("action", chat_result)

        # Typed general chat also remains conversational: it does not synthesize
        # a personal-action preview from an action-like request.
        typed_request = "Please open the editor and continue."
        status, _, typed_body = self.raw_request(
            "POST", f"{API_PREFIX}/chat",
            body=json.dumps({"message": typed_request}).encode("utf-8"),
            headers=chat_headers,
        )
        self.assertEqual(status, 200)
        self.assertIn(typed_request, self.generator.calls[-1][0])
        typed_result = json.loads(typed_body)
        self.assertNotIn("preview", typed_result)
        self.assertNotIn("action", typed_result)

    def test_chat_history_and_sequential_followup_are_visible_before_handler_teardown(self) -> None:
        from unittest.mock import patch
        from prototypes.m03_b1.service import LocalChatHandler

        cookie, csrf = self.pair()
        session_id = cookie.split("=", 1)[1]
        chat_headers = {"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"}
        post_flush_hold = threading.Event()
        post_flush_entered = threading.Event()
        original_json = LocalChatHandler._json

        def delayed_after_first_ok(handler, status, payload, **kwargs):
            delivered = original_json(handler, status, payload, **kwargs)
            if status == 200 and not post_flush_entered.is_set():
                post_flush_entered.set()
                post_flush_hold.wait(timeout=3)
            return delivered

        with patch.object(LocalChatHandler, "_json", delayed_after_first_ok):
            status, _, _ = self.raw_request(
                "POST", f"{API_PREFIX}/chat",
                body=json.dumps({"message": "First sequential turn", "voice_mode": True}).encode("utf-8"),
                headers=chat_headers,
            )
            self.assertEqual(status, 200)
            # First handler is still paused after flushing HTTP 200; history and
            # sequential follow-up eligibility must already be visible.
            self.assertTrue(post_flush_entered.is_set())
            history = self.server.sessions.conversation_history(session_id, None)
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0][0], "First sequential turn")

            status, _, _ = self.raw_request(
                "POST", f"{API_PREFIX}/chat",
                body=json.dumps({"message": "Immediate follow-up"}).encode("utf-8"),
                headers=chat_headers,
            )
            self.assertEqual(status, 200)
            self.assertIn("First sequential turn", self.generator.calls[-1][0])
            post_flush_hold.set()

        history = self.server.sessions.conversation_history(session_id, None)
        self.assertEqual(len(history), 2)
        self.assertEqual([turn[0] for turn in history], ["First sequential turn", "Immediate follow-up"])

    def test_failed_response_delivery_rolls_back_and_fences_concurrent_mutations(self) -> None:
        cookie, _ = self.pair()
        session_id = cookie.split("=", 1)[1]
        state, record = self.server.sessions.begin_chat(session_id)
        self.assertEqual(state, "ok")
        owner = record.chat_owner
        generation = record.history_generation

        committed = self.server.sessions.commit_conversation_turn(
            session_id, None, generation, "Undelivered question", "Undelivered answer",
            release_chat_owner=owner,
        )
        self.assertIsNotNone(committed)
        previous_turns, committed_revision = committed
        self.assertEqual(len(self.server.sessions.conversation_history(session_id, None)), 1)
        self.assertTrue(self.server.sessions.rollback_conversation_turn(
            session_id, None, generation, committed_revision, previous_turns,
        ))
        self.assertEqual(self.server.sessions.conversation_history(session_id, None), [])

        # Rollback must be fenced if a newer turn or workspace change occurred.
        state, record = self.server.sessions.begin_chat(session_id)
        self.assertEqual(state, "ok")
        committed2 = self.server.sessions.commit_conversation_turn(
            session_id, None, record.history_generation, "Turn A", "Reply A",
            release_chat_owner=record.chat_owner,
        )
        self.assertIsNotNone(committed2)
        prev2, rev2 = committed2
        self.assertTrue(self.server.sessions.append_conversation_turn(session_id, None, "Turn B", "Reply B"))
        self.assertFalse(self.server.sessions.rollback_conversation_turn(
            session_id, None, record.history_generation, rev2, prev2,
        ))
        self.assertEqual(
            [turn[0] for turn in self.server.sessions.conversation_history(session_id, None)],
            ["Turn A", "Turn B"],
        )

    def test_genuinely_concurrent_chat_generation_is_still_rejected_with_409(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        original_generate = self.generator.generate

        def blocking_generate(prompt, model, **kwargs):
            if not entered.is_set():
                entered.set()
                release.wait(timeout=3)
            return original_generate(prompt, model, **kwargs)

        self.generator.generate = blocking_generate
        cookie, csrf = self.pair()
        chat_headers = {"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"}
        first_result: list[int] = []

        def run_first():
            status, _, _ = self.raw_request(
                "POST", f"{API_PREFIX}/chat",
                body=json.dumps({"message": "Long generation"}).encode("utf-8"),
                headers=chat_headers,
            )
            first_result.append(status)

        worker = threading.Thread(target=run_first, daemon=True)
        worker.start()
        self.assertTrue(entered.wait(timeout=2))
        status, _, body = self.raw_request(
            "POST", f"{API_PREFIX}/chat",
            body=json.dumps({"message": "Overlapping request"}).encode("utf-8"),
            headers=chat_headers,
        )
        release.set()
        worker.join(timeout=3)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body), {"error": "chat_in_progress"})
        self.assertEqual(first_result, [200])
    def test_voice_workflow_preserves_workspace_permissions_and_stores_no_audio_or_transcripts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "jarvis.db"
            db = Database(db_path)
            db.initialize()
            ws = db.create_workspace("Atlas Voice Test", WorkspaceKind.PERSONAL, "alice", "ws-voice")
            db.create_workspace("Bob Private", WorkspaceKind.PERSONAL, "bob", "ws-bob")

            voice_server = make_server(
                0,
                provider="test",
                model=MODEL,
                generator=FakeGenerator("No evidence available."),
                pairing_code="ws-voice-code",
                actor_id="alice",
                database=db,
                voice_service=VoiceService(stt=self.stt, tts=self.tts, persona="jarvis"),
            )
            t = threading.Thread(target=voice_server.serve_forever, daemon=True)
            t.start()
            try:
                cookie, csrf = self.pair(server=voice_server, code="ws-voice-code")
                # Attempting to select Bob's unauthorized workspace fails closed
                status, _, _ = self.raw_request(
                    "PUT",
                    f"{API_PREFIX}/session/workspace",
                    body=json.dumps({"workspace_id": "ws-bob"}).encode("utf-8"),
                    headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
                    server=voice_server,
                )
                self.assertEqual(status, 404)

                # Select Alice's authorized workspace
                status, _, _ = self.raw_request(
                    "PUT",
                    f"{API_PREFIX}/session/workspace",
                    body=json.dumps({"workspace_id": ws.id}).encode("utf-8"),
                    headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
                    server=voice_server,
                )
                self.assertEqual(status, 200)

                # Transcribe unique sensitive utterance
                secret_phrase = "UNIQUE_VOICE_UTTERANCE_NEVER_STORE_9911"
                self.stt.result_text = secret_phrase
                status, _, body = self.raw_request(
                    "POST",
                    f"{API_PREFIX}/voice/transcribe",
                    body=make_wav_bytes(0.35),
                    headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "audio/wav"},
                    server=voice_server,
                )
                self.assertEqual(status, 200)
                recognized = json.loads(body)["text"]
                self.assertEqual(recognized, secret_phrase)

                # Send recognized text to authenticated workspace chat -> abstains safely (no unauthorized data)
                status, _, body = self.raw_request(
                    "POST",
                    f"{API_PREFIX}/chat",
                    body=json.dumps({"message": recognized, "voice_mode": True}).encode("utf-8"),
                    headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
                    server=voice_server,
                )
                self.assertEqual(status, 200)
                chat_payload = json.loads(body)
                self.assertEqual(chat_payload["workspace_id"], ws.id)
                self.assertTrue(chat_payload["abstained"])

                # Synthesize reply
                status, _, wav_out = self.raw_request(
                    "POST",
                    f"{API_PREFIX}/voice/synthesize",
                    body=json.dumps({"text": chat_payload["reply"], "language": "en"}).encode("utf-8"),
                    headers={"Cookie": cookie, "X-Jarvis-CSRF": csrf, "Content-Type": "application/json"},
                    server=voice_server,
                )
                self.assertEqual(status, 200)
                self.assertEqual(wav_out[:4], b"RIFF")

                # Verify zero audio files written in tmpdir and zero transcripts persisted in SQLite
                tmp_files = sorted(p.name for p in Path(tmp).iterdir())
                self.assertEqual([name for name in tmp_files if name.endswith(".wav")], [])
                raw_db_bytes = db_path.read_bytes()
                self.assertNotIn(secret_phrase.encode("utf-8"), raw_db_bytes)
            finally:
                voice_server.shutdown()
                voice_server.server_close()
                t.join(timeout=2)

    def test_frontend_voice_assets_enforce_local_only_privacy_and_no_browser_speech_fallback(self) -> None:
        root = Path(__file__).parents[1] / "prototypes/m03_b1"
        app_js = (root / "app.js").read_text(encoding="utf-8")
        voice_mjs = (root / "voice-ui-state.mjs").read_text(encoding="utf-8")
        index_html = (root / "index.html").read_text(encoding="utf-8")

        # Never silently fall back to browser speech synthesis or recognition
        for text in (app_js, voice_mjs, index_html):
            self.assertNotIn("speechSynthesis", text)
            self.assertNotIn("SpeechSynthesisUtterance", text)
            self.assertNotIn("SpeechRecognition", text)
            self.assertNotIn("webkitSpeechRecognition", text)

        # Static file served by local service
        status, headers, body = self.raw_request("GET", "/voice-ui-state.mjs")
        self.assertEqual(status, 200)
        self.assertIn(b"encodePcm16Wav", body)
        self.assertIn("media-src 'self' blob:", headers.get("Content-Security-Policy", ""))
        status, _, _ = self.raw_request("GET", "/voice-evaluation.mjs")
        self.assertEqual(status, 404)

        # Required endpoints, cleanup hooks, and controls present
        self.assertIn('fetch("/api/v1/voice/status"', app_js)
        self.assertIn('fetch("/api/v1/voice/transcribe"', app_js)
        self.assertNotIn("/voice-confirm", app_js)
        self.assertNotIn("voice-evaluation", app_js)
        self.assertNotIn("voice-evaluation", index_html)
        self.assertIn('fetch("/api/v1/voice/synthesize"', app_js)
        self.assertIn("navigator.mediaDevices.getUserMedia", app_js)
        self.assertIn("if (voiceMicAcquisitionPending) return;", app_js)
        self.assertIn("voiceMicAcquisitionPending = true;", app_js)
        self.assertIn("sessionToken !== csrfToken", app_js)
        self.assertIn("!isVoiceOperationCurrent(voiceGeneration, sessionToken, workspaceId)", app_js)
        self.assertIn("if (fromVoice) voiceChatInFlight = true;", app_js)
        self.assertIn("if (fromVoice && !isVoiceOperationCurrent", app_js)
        self.assertIn("userEntry.remove();", app_js)
        self.assertIn("track.stop()", app_js)
        self.assertIn("URL.revokeObjectURL", app_js)
        self.assertIn('window.addEventListener("pagehide"', app_js)
        self.assertIn('window.addEventListener("beforeunload"', app_js)
        self.assertIn('id="voice-ptt"', index_html)
        self.assertIn('id="voice-play"', index_html)
        self.assertIn('id="voice-stop"', index_html)
        self.assertIn('id="voice-mute"', index_html)
        self.assertIn('id="voice-transcript-toggle"', index_html)


if __name__ == "__main__":
    unittest.main()
