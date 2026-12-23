"""Offline deterministic tests for direct llama.cpp (`llama-server`) provider & resource guards.

Covers:
- Generation contracts (`POST /v1/chat/completions`, `cache_prompt=False`, thinking disabled).
- Malformed responses, empty outputs, reasoning-only responses, and tool-call rejection.
- Unsupported model formats / unavailable model HTTP codes (400/404/422/501/503).
- Router-mode lifecycle state transitions (`GET /models`, `POST /models/load`, `POST /models/unload`).
- Failed unload verification and transitional/unknown residency fail-closed behavior.
- System RAM and GPU VRAM resource admission failures (including missing telemetry fail-closed).
- External GPU occupancy detection (e.g. MizanIQ on another port occupying VRAM).
- Timeouts and cancellation during lifecycle transitions and inference.
- Security boundaries (non-loopback rejection, proxy bypass, redirect rejection, error redaction, size caps).
- Existing provider compatibility (`make_server` with `lmstudio`, `ollama`, and opt-in `llamacpp`).
"""
from __future__ import annotations

import json
import threading
import unittest
import urllib.request
from typing import Any

from jarvis_core.llamacpp import (
    qwen4b_local_engineering_profile,
    LlamaServerClient,
    LlamaServerLifecycleAdapter,
    MAX_RESPONSE_BYTES,
)
from jarvis_core.lmstudio import LMStudioBionicClient
from jarvis_core.model_lifecycle import (
    CoordinatedModelProvider,
    CoordinatedModelProvider,
    ExternalActivityCheck,
    ExternalApplicationConflictError,
    InsufficientRAMError,
    InsufficientVRAMError,
    LifecycleCancelledError,
    LifecycleTimeoutError,
    ModelLifecycleCoordinator,
    ModelLifecycleState,
    ResourceSnapshot,
    UnknownResidencyError,
    UnloadVerificationError,
)
from jarvis_core.model_provider import (
    ProviderConfigurationError,
    ProviderHTTPError,
    ProviderModelUnavailable,
    ProviderProtocolError,
    ProviderResponseTooLarge,
    ProviderTimeout,
)
from prototypes.m03_b1.service import OllamaProvider, make_server


class _FakeTransport:
    def __init__(self, handler) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    def request(self, url: str, body: bytes, timeout: float, max_response_bytes: int) -> tuple[int, bytes]:
        self.calls.append({
            "url": url,
            "body": json.loads(body.decode("utf-8")),
            "timeout": timeout,
            "max_response_bytes": max_response_bytes,
        })
        return self._handler(url, body, timeout, max_response_bytes)


class _FakeLifecycleOpener:
    def __init__(self, initial_models: list[dict[str, Any]], *, fail_unload: bool = False, sticky_unload: bool = False,
                 unsupported_load_models: set[str] | None = None, load_returns_false: bool = False) -> None:
        self.models = [dict(m) for m in initial_models]
        self.fail_unload = fail_unload
        self.sticky_unload = sticky_unload
        self.unsupported_load_models = set(unsupported_load_models or ())
        self.load_returns_false = load_returns_false
        self.requests: list[tuple[str, str, dict[str, Any] | None]] = []

    def __call__(self, req: urllib.request.Request, timeout: float) -> tuple[int, bytes]:
        method = req.get_method()
        path = req.full_url.split("://", 1)[1].split("/", 1)[1]
        path = "/" + path
        payload = json.loads(req.data.decode("utf-8")) if req.data else None
        self.requests.append((method, path, payload))

        if method == "GET" and path == "/models":
            return 200, json.dumps({"object": "list", "data": self.models}).encode("utf-8")

        if method == "POST" and path == "/models/load":
            target = (payload or {}).get("model")
            if target in self.unsupported_load_models:
                return 422, json.dumps({"error": {"message": "unsupported ggml tensor type PTQ1_0"}}).encode("utf-8")
            if self.load_returns_false:
                return 200, json.dumps({"success": False}).encode("utf-8")
            for entry in self.models:
                if entry["id"] == target:
                    entry["status"] = {"value": "loaded"}
                    return 200, json.dumps({"success": True}).encode("utf-8")
            return 404, json.dumps({"error": {"message": "model not found"}}).encode("utf-8")

        if method == "POST" and path == "/models/unload":
            target = (payload or {}).get("model")
            if self.fail_unload:
                return 500, json.dumps({"error": "unload_failed"}).encode("utf-8")
            if not self.sticky_unload:
                for entry in self.models:
                    if entry["id"] == target:
                        entry["status"] = {"value": "unloaded"}
            return 200, json.dumps({"success": True}).encode("utf-8")

        return 404, b"{}"


class _FakeTelemetry:
    def __init__(self, snapshot: ResourceSnapshot) -> None:
        self.snapshot = snapshot

    def sample(self) -> ResourceSnapshot:
        return self.snapshot


def _make_snapshot(
    *,
    ram_free_mib: int | None = 6000,
    ram_total_mib: int = 16000,
    vram_free_mib: int | None = 7000,
    vram_used_mib: int | None = 1151,
    vram_total_mib: int = 8151,
) -> ResourceSnapshot:
    mib = 1024 * 1024
    ram_avail = ram_free_mib is not None
    vram_avail = vram_free_mib is not None and vram_used_mib is not None
    return ResourceSnapshot(
        measured_at="2026-11-29T00:00:00+00:00",
        ram_total_bytes=ram_total_mib * mib if ram_avail else None,
        ram_used_bytes=(ram_total_mib - ram_free_mib) * mib if ram_avail and ram_free_mib is not None else None,
        ram_free_bytes=ram_free_mib * mib if ram_avail and ram_free_mib is not None else None,
        vram_total_bytes=vram_total_mib * mib if vram_avail else None,
        vram_used_bytes=vram_used_mib * mib if vram_avail and vram_used_mib is not None else None,
        vram_free_bytes=vram_free_mib * mib if vram_avail and vram_free_mib is not None else None,
        gpu_name="NVIDIA GeForce RTX 5060 Laptop GPU" if vram_avail else None,
        gpu_utilization_pct=0.0 if vram_avail else None,
        ram_telemetry_available=ram_avail,
        vram_telemetry_available=vram_avail,
    )


class TestLlamaServerClient(unittest.TestCase):
    def test_generation_contract_defaults_and_normalization(self) -> None:
        def handler(url, body, timeout, max_bytes):
            return 200, json.dumps({
                "id": "chatcmpl-1",
                "choices": [{
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": "42",
                        "reasoning_content": "hidden chain of thought",
                    },
                }],
            }).encode("utf-8")

        transport = _FakeTransport(handler)
        client = LlamaServerClient("http://127.0.0.1:1236/v1", timeout=45.0, transport=transport)
        res = client.generate("What is 6*7?", "qwen3.5-4b", system_prompt="Be concise.", temperature=0.0, max_output_tokens=64)

        self.assertEqual(res.text, "42")
        self.assertEqual(res.model, "qwen3.5-4b")
        self.assertTrue(res.done)
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual(call["url"], "http://127.0.0.1:1236/v1/chat/completions")
        self.assertEqual(call["max_response_bytes"], MAX_RESPONSE_BYTES)
        self.assertFalse(call["body"]["stream"])
        self.assertFalse(call["body"]["cache_prompt"])
        self.assertEqual(call["body"]["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual(call["body"]["max_tokens"], 64)
        self.assertEqual(call["body"]["messages"][0], {"role": "system", "content": "Be concise."})
        self.assertEqual(call["body"]["messages"][1], {"role": "user", "content": "What is 6*7?"})

    def test_security_loopback_validation_rejects_non_loopback_and_hostnames(self) -> None:
        bad_urls = [
            "http://localhost:1236",
            "http://192.168.1.10:1236",
            "https://127.0.0.1:1236",
            "http://127.0.0.1:1236/other",
            "http://user:pass@127.0.0.1:1236",
            "http://127.0.0.1:1236?foo=bar",
            "http://127.0.0.1",
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                with self.assertRaises(ProviderConfigurationError):
                    LlamaServerClient(url)
                with self.assertRaises(ProviderConfigurationError):
                    LlamaServerLifecycleAdapter(url)
        # IPv6 numeric loopback is accepted.
        client_v6 = LlamaServerClient("http://[::1]:1236")
        self.assertEqual(client_v6._endpoint, "http://[::1]:1236/v1/chat/completions")

    def test_redirect_rejected_and_errors_redacted(self) -> None:
        secret = "SECRET_INTERNAL_BODY_TOKEN_XYZ"
        transport = _FakeTransport(lambda *_: (302, secret.encode("utf-8")))
        client = LlamaServerClient("http://127.0.0.1:1236", transport=transport)
        with self.assertRaises(ProviderHTTPError) as ctx:
            client.generate("hi", "qwen3.5-4b")
        self.assertNotIn(secret, str(ctx.exception))

        transport_500 = _FakeTransport(lambda *_: (500, secret.encode("utf-8")))
        client_500 = LlamaServerClient("http://127.0.0.1:1236", transport=transport_500)
        with self.assertRaises(ProviderHTTPError) as ctx500:
            client_500.generate("hi", "qwen3.5-4b")
        self.assertNotIn(secret, str(ctx500.exception))

    def test_unsupported_model_format_and_unavailable_status_codes(self) -> None:
        for status in (400, 404, 422, 501, 503):
            with self.subTest(status=status):
                transport = _FakeTransport(
                    lambda *_, s=status: (s, b'{"error":{"message":"unsupported tensor PTQ1_0"}}')
                )
                client = LlamaServerClient("http://127.0.0.1:1236", transport=transport)
                with self.assertRaises(ProviderModelUnavailable) as ctx:
                    client.generate("hi", "ternary-bonsai-ptq1")
                self.assertNotIn("PTQ1_0", str(ctx.exception))

    def test_tool_calls_and_malformed_responses_rejected(self) -> None:
        cases = [
            b"not-json",
            b'[]',
            b'{"choices": []}',
            b'{"choices": [{"finish_reason": "tool_calls", "message": {"content": "ok"}}]}',
            b'{"choices": [{"finish_reason": "stop", "message": {"content": "ok", "tool_calls": [{"id": "1"}]}}]}',
            b'{"choices": [{"finish_reason": "stop", "message": {"content": "   ", "reasoning_content": "only thinking"}}]}',
            b'{"choices": [{"finish_reason": "content_filter", "message": {"content": "blocked"}}]}',
            b'{"choices": [{"finish_reason": "stop", "message": {"content": "bad\\u0000null"}}]}',
        ]
        for body in cases:
            with self.subTest(body=body):
                transport = _FakeTransport(lambda *_, b=body: (200, b))
                client = LlamaServerClient("http://127.0.0.1:1236", transport=transport)
                with self.assertRaises(ProviderProtocolError):
                    client.generate("hi", "qwen3.5-4b")

    def test_timeout_and_oversized_response_propagated(self) -> None:
        def timeout_handler(*_):
            raise ProviderTimeout("Local model request timed out")

        client = LlamaServerClient("http://127.0.0.1:1236", transport=_FakeTransport(timeout_handler))
        with self.assertRaises(ProviderTimeout):
            client.generate("hi", "qwen3.5-4b")

        def big_handler(*_):
            raise ProviderResponseTooLarge("Local model response exceeded its size limit")

        client_big = LlamaServerClient("http://127.0.0.1:1236", transport=_FakeTransport(big_handler))
        with self.assertRaises(ProviderResponseTooLarge):
            client_big.generate("hi", "qwen3.5-4b")


class TestLlamaServerLifecycleAndGuards(unittest.TestCase):
    def test_loaded_context_uses_runtime_n_ctx_not_training_context(self) -> None:
        opener = _FakeLifecycleOpener([{
            "id": "qwen3.5-4b",
            "status": {"value": "loaded"},
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            "context_length": 262144,
            "meta": {"n_ctx": 8192, "n_ctx_train": 262144},
        }])
        models = LlamaServerLifecycleAdapter(
            "http://127.0.0.1:1236", opener=opener
        ).list_models()

        self.assertEqual(models[0].loaded_context_length, 8192)
        self.assertEqual(models[0].max_context_length, 262144)

    def test_lifecycle_load_switch_and_unload_verification(self) -> None:
        opener = _FakeLifecycleOpener([
            {
                "id": "qwen3.5-4b",
                "status": {"value": "unloaded"},
                "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            },
            {
                "id": "ternary-bonsai-2-9b-q2_0",
                "status": {"value": "unloaded"},
                "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            },
        ])
        backend = LlamaServerLifecycleAdapter("http://127.0.0.1:1236", opener=opener)
        telemetry = _FakeTelemetry(_make_snapshot(ram_free_mib=6000, vram_free_mib=7500, vram_used_mib=651))
        coord = ModelLifecycleCoordinator(
            backend,
            default_model="qwen3.5-4b",
            telemetry=telemetry,
            auto_switch_enabled=False,
            min_free_vram_bytes=2048 * 1024 * 1024,
            min_free_ram_bytes=2048 * 1024 * 1024,
            max_external_vram_used_bytes=1500 * 1024 * 1024,
        )

        rec1 = coord.ensure_model_loaded("qwen3.5-4b", explicit_switch=True)
        self.assertIsNotNone(rec1)
        self.assertEqual(coord.active_model, "qwen3.5-4b")
        self.assertEqual(coord.state, ModelLifecycleState.READY)

        # Switch to second model: must unload first, verify 0 loaded, then load second.
        rec2 = coord.ensure_model_loaded("ternary-bonsai-2-9b-q2_0", explicit_switch=True)
        self.assertIsNotNone(rec2)
        assert rec2 is not None
        self.assertEqual(rec2.from_model, "qwen3.5-4b")
        self.assertEqual(rec2.to_model, "ternary-bonsai-2-9b-q2_0")
        self.assertEqual(coord.active_model, "ternary-bonsai-2-9b-q2_0")

        # Explicit unload returns to IDLE.
        coord.unload_active_model()
        self.assertIsNone(coord.active_model)
        self.assertEqual(coord.state, ModelLifecycleState.IDLE)

    def test_failed_unload_and_sticky_unload_block_subsequent_load(self) -> None:
        # Case 1: provider HTTP 500 on unload.
        opener = _FakeLifecycleOpener(
            [{"id": "qwen3.5-4b", "status": {"value": "loaded"}}, {"id": "bonsai-9b", "status": {"value": "unloaded"}}],
            fail_unload=True,
        )
        coord = ModelLifecycleCoordinator(
            LlamaServerLifecycleAdapter("http://127.0.0.1:1236", opener=opener),
            telemetry=_FakeTelemetry(_make_snapshot()),
        )
        with self.assertRaises(UnloadVerificationError):
            coord.ensure_model_loaded("bonsai-9b", explicit_switch=True, allow_unload_external=True)

        # Case 2: unload returns 200 but model remains resident in /models.
        opener_sticky = _FakeLifecycleOpener(
            [{"id": "qwen3.5-4b", "status": {"value": "loaded"}}, {"id": "bonsai-9b", "status": {"value": "unloaded"}}],
            sticky_unload=True,
        )
        coord_sticky = ModelLifecycleCoordinator(
            LlamaServerLifecycleAdapter("http://127.0.0.1:1236", opener=opener_sticky),
            telemetry=_FakeTelemetry(_make_snapshot()),
        )
        with self.assertRaises(UnloadVerificationError):
            coord_sticky.ensure_model_loaded("bonsai-9b", explicit_switch=True, allow_unload_external=True, timeout=0.05)

    def test_transitional_or_missing_residency_fails_closed(self) -> None:
        opener = _FakeLifecycleOpener([{"id": "qwen3.5-4b", "status": {"value": "loading"}}])
        coord = ModelLifecycleCoordinator(
            LlamaServerLifecycleAdapter("http://127.0.0.1:1236", opener=opener),
            telemetry=_FakeTelemetry(_make_snapshot()),
        )
        with self.assertRaises(UnknownResidencyError):
            coord.ensure_model_loaded("qwen3.5-4b", explicit_switch=True)
        self.assertEqual(coord.state, ModelLifecycleState.UNKNOWN_RESIDENCY)

    def test_unsupported_model_format_rejected_on_load(self) -> None:
        opener = _FakeLifecycleOpener(
            [{"id": "ternary-bonsai-ptq1", "status": {"value": "unloaded"}}],
            unsupported_load_models={"ternary-bonsai-ptq1"},
        )
        coord = ModelLifecycleCoordinator(
            LlamaServerLifecycleAdapter("http://127.0.0.1:1236", opener=opener),
            telemetry=_FakeTelemetry(_make_snapshot()),
        )
        with self.assertRaises(ProviderModelUnavailable):
            coord.ensure_model_loaded("ternary-bonsai-ptq1", explicit_switch=True)

    def test_ram_and_vram_admission_failures_fail_closed(self) -> None:
        opener = _FakeLifecycleOpener([{"id": "qwen3.5-4b", "status": {"value": "unloaded"}}])
        backend = LlamaServerLifecycleAdapter("http://127.0.0.1:1236", opener=opener)

        # Insufficient RAM blocks load.
        coord_low_ram = ModelLifecycleCoordinator(
            backend,
            telemetry=_FakeTelemetry(_make_snapshot(ram_free_mib=1024, vram_free_mib=7000, vram_used_mib=1151)),
            min_free_ram_bytes=2048 * 1024 * 1024,
        )
        with self.assertRaises(InsufficientRAMError):
            coord_low_ram.ensure_model_loaded("qwen3.5-4b", explicit_switch=True)

        # Missing RAM telemetry fails closed when min_free_ram_bytes is configured.
        coord_no_ram_tel = ModelLifecycleCoordinator(
            backend,
            telemetry=_FakeTelemetry(_make_snapshot(ram_free_mib=None, vram_free_mib=7000, vram_used_mib=1151)),
            min_free_ram_bytes=2048 * 1024 * 1024,
        )
        with self.assertRaises(InsufficientRAMError):
            coord_no_ram_tel.ensure_model_loaded("qwen3.5-4b", explicit_switch=True)

        # Insufficient VRAM blocks load.
        coord_low_vram = ModelLifecycleCoordinator(
            backend,
            telemetry=_FakeTelemetry(_make_snapshot(ram_free_mib=6000, vram_free_mib=300, vram_used_mib=7851)),
            min_free_vram_bytes=2048 * 1024 * 1024,
        )
        with self.assertRaises(InsufficientVRAMError):
            coord_low_vram.ensure_model_loaded("qwen3.5-4b", explicit_switch=True)

    def test_external_gpu_occupancy_blocks_load_across_separate_ports(self) -> None:
        # Dedicated llama-server on port 1236 has 0 loaded models, while MizanIQ on Bionic occupies 6200 MiB VRAM.
        opener = _FakeLifecycleOpener([{"id": "qwen3.5-4b", "status": {"value": "unloaded"}}])
        backend = LlamaServerLifecycleAdapter("http://127.0.0.1:1236", opener=opener)
        coord = ModelLifecycleCoordinator(
            backend,
            telemetry=_FakeTelemetry(_make_snapshot(ram_free_mib=5000, vram_free_mib=1951, vram_used_mib=6200)),
            max_external_vram_used_bytes=1500 * 1024 * 1024,
        )
        with self.assertRaises(ExternalApplicationConflictError) as ctx:
            coord.ensure_model_loaded("qwen3.5-4b", explicit_switch=True)
        self.assertEqual(ctx.exception.code, "external_gpu_occupancy")
        self.assertEqual(coord.state, ModelLifecycleState.EXTERNAL_CONFLICT)

        # External activity probe also blocks before any load.
        coord_probe = ModelLifecycleCoordinator(
            backend,
            telemetry=_FakeTelemetry(_make_snapshot()),
            external_activity_probe=lambda: ExternalActivityCheck(conflict_detected=True, reason="mizaniq_active"),
        )
        with self.assertRaises(ExternalApplicationConflictError):
            coord_probe.ensure_model_loaded("qwen3.5-4b", explicit_switch=True)

    def test_cancellation_and_timeout_during_lifecycle_and_inference(self) -> None:
        opener = _FakeLifecycleOpener([{"id": "qwen3.5-4b", "status": {"value": "unloaded"}}])
        coord = ModelLifecycleCoordinator(
            LlamaServerLifecycleAdapter("http://127.0.0.1:1236", opener=opener),
            telemetry=_FakeTelemetry(_make_snapshot()),
        )
        cancel_ev = threading.Event()
        cancel_ev.set()
        with self.assertRaises(LifecycleCancelledError):
            coord.ensure_model_loaded("qwen3.5-4b", explicit_switch=True, cancelled=cancel_ev)

        # CoordinatedModelProvider respects cancellation before calling provider.
        transport = _FakeTransport(lambda *_: (200, b'{"choices":[{"finish_reason":"stop","message":{"content":"ok"}}]}'))
        client = LlamaServerClient("http://127.0.0.1:1236", transport=transport)
        wrapped = CoordinatedModelProvider(client, coord, explicit_switch=True)
        with self.assertRaises(LifecycleCancelledError):
            wrapped.generate("hi", "qwen3.5-4b", cancelled=cancel_ev)
        self.assertEqual(len(transport.calls), 0)

        # Drain timeout when an active inference slot never releases.
        opener2 = _FakeLifecycleOpener([
            {"id": "qwen3.5-4b", "status": {"value": "loaded"}},
            {"id": "bonsai-9b", "status": {"value": "unloaded"}},
        ])
        coord2 = ModelLifecycleCoordinator(
            LlamaServerLifecycleAdapter("http://127.0.0.1:1236", opener=opener2),
            telemetry=_FakeTelemetry(_make_snapshot()),
            drain_timeout_seconds=0.05,
        )
        coord2.acquire_inference("qwen3.5-4b", explicit_switch=True)
        try:
            with self.assertRaises(LifecycleTimeoutError):
                coord2.ensure_model_loaded("bonsai-9b", explicit_switch=True, allow_unload_external=True, timeout=0.1)
        finally:
            coord2.release_inference()

    def test_async_loading_and_unloading_poll_transitions(self) -> None:
        state = {"val": "unloaded", "polls": 0}

        def async_opener(req: urllib.request.Request, timeout: float) -> tuple[int, bytes]:
            method = req.get_method()
            path = "/" + req.full_url.split("://", 1)[1].split("/", 1)[1]
            if method == "GET" and path == "/models":
                if state["val"] == "loading":
                    state["polls"] += 1
                    if state["polls"] >= 2:
                        state["val"] = "loaded"
                elif state["val"] == "unloading":
                    state["polls"] += 1
                    if state["polls"] >= 2:
                        state["val"] = "unloaded"
                return 200, json.dumps({
                    "object": "list",
                    "data": [{"id": "qwen3.5-4b", "status": {"value": "loaded" if state["val"] == "unloading" else state["val"]}}],
                }).encode("utf-8")
            if method == "POST" and path == "/models/load":
                state["val"] = "loading"
                state["polls"] = 0
                return 200, json.dumps({"success": True}).encode("utf-8")
            if method == "POST" and path == "/models/unload":
                state["val"] = "unloading"
                state["polls"] = 0
                return 200, json.dumps({"success": True}).encode("utf-8")
            return 404, b"{}"

        backend = LlamaServerLifecycleAdapter("http://127.0.0.1:1236", opener=async_opener)
        coord = ModelLifecycleCoordinator(backend, telemetry=_FakeTelemetry(_make_snapshot()))
        rec = coord.ensure_model_loaded("qwen3.5-4b", explicit_switch=True, timeout=5.0)
        self.assertIsNotNone(rec)
        self.assertEqual(coord.active_model, "qwen3.5-4b")
        coord.unload_active_model(timeout=5.0)
        self.assertIsNone(coord.active_model)
        self.assertEqual(coord.state, ModelLifecycleState.IDLE)

    def test_existing_provider_compatibility_in_make_server(self) -> None:
        srv_llama = make_server(
            0, provider="llamacpp", model="qwen3.5-4b", base_url="http://127.0.0.1:1236",
            min_free_ram_bytes=2048 * 1024 * 1024, max_external_vram_used_bytes=1500 * 1024 * 1024,
        )
        try:
            self.assertIsInstance(srv_llama.generator, CoordinatedModelProvider)
            self.assertIsInstance(srv_llama.generator._provider, LlamaServerClient)
            self.assertIs(srv_llama.generator.coordinator, srv_llama.model_lifecycle)
            self.assertEqual(srv_llama.provider_name, "llamacpp")
            self.assertIsInstance(srv_llama.model_lifecycle._backend, LlamaServerLifecycleAdapter)
            self.assertEqual(
                srv_llama.model_lifecycle._min_free_vram_bytes,
                qwen4b_local_engineering_profile().min_free_vram_bytes,
            )
        finally:
            srv_llama.server_close()

        srv_bionic = make_server(0, provider="lmstudio", model="qwen3.5-4b", base_url="http://127.0.0.1:1235")
        try:
            self.assertIsInstance(srv_bionic.generator, LMStudioBionicClient)
            self.assertEqual(srv_bionic.provider_name, "lmstudio")
        finally:
            srv_bionic.server_close()

        srv_ollama = make_server(0, provider="ollama", model="gemma3:4b", base_url="http://127.0.0.1:11434")
        try:
            self.assertIsInstance(srv_ollama.generator, OllamaProvider)
            self.assertEqual(srv_ollama.provider_name, "ollama")
        finally:
            srv_ollama.server_close()


    def test_coordinated_llamacpp_loads_unloaded_model_on_first_inference(self) -> None:
        opener = _FakeLifecycleOpener([{"id": "qwen3.5-4b", "status": {"value": "unloaded"}}])
        backend = LlamaServerLifecycleAdapter("http://127.0.0.1:1236", opener=opener)
        coord = ModelLifecycleCoordinator(
            backend,
            default_model="qwen3.5-4b",
            auto_switch_enabled=False,
            telemetry=_FakeTelemetry(_make_snapshot(ram_free_mib=5000, vram_free_mib=7000, vram_used_mib=500)),
            min_free_ram_bytes=4630 * 1024 * 1024,
            min_free_vram_bytes=4096 * 1024 * 1024,
            max_external_vram_used_bytes=1536 * 1024 * 1024,
        )
        observed_timeouts: list[float | None] = []
        def _fake_transport(url, body, timeout, max_bytes):
            observed_timeouts.append(timeout)
            self.assertEqual(coord.active_model, "qwen3.5-4b")
            return 200, json.dumps({
                "choices": [{"message": {"content": "Hello from Qwen."}, "finish_reason": "stop"}]
            }).encode("utf-8")
        client = LlamaServerClient("http://127.0.0.1:1236", transport=_FakeTransport(_fake_transport))
        coordinated = CoordinatedModelProvider(client, coord, explicit_switch=True, allow_unload_external=False)
        result = coordinated.generate("Hello", "qwen3.5-4b", timeout=15.0)
        self.assertTrue(result.done)
        self.assertEqual(result.text, "Hello from Qwen.")
        self.assertEqual(observed_timeouts, [15.0])
        self.assertEqual(coord.active_model, "qwen3.5-4b")

    def test_preload_ram_reserve_and_resident_runtime_floor_are_enforced_separately(self) -> None:
        opener = _FakeLifecycleOpener([{"id": "qwen3.5-4b", "status": {"value": "unloaded"}}])
        backend = LlamaServerLifecycleAdapter("http://127.0.0.1:1236", opener=opener)
        current_ram = [5000]
        class _DynamicTelemetry:
            def sample(self):
                return _make_snapshot(ram_free_mib=current_ram[0], vram_free_mib=7000, vram_used_mib=500)
        coord = ModelLifecycleCoordinator(
            backend,
            default_model="qwen3.5-4b",
            auto_switch_enabled=False,
            telemetry=_DynamicTelemetry(),
            min_free_ram_bytes=4630 * 1024 * 1024,
            min_runtime_free_ram_bytes=2048 * 1024 * 1024,
            min_free_vram_bytes=4096 * 1024 * 1024,
            max_external_vram_used_bytes=1536 * 1024 * 1024,
        )
        def _fake_transport(url, body, timeout, max_bytes):
            return 200, json.dumps({
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]
            }).encode("utf-8")
        client = LlamaServerClient("http://127.0.0.1:1236", transport=_FakeTransport(_fake_transport))
        coordinated = CoordinatedModelProvider(client, coord, explicit_switch=True, allow_unload_external=False)

        # 1. Preload succeeds at 5000 MiB (>= 4630 MiB)
        self.assertEqual(coordinated.generate("hi 1", "qwen3.5-4b").text, "ok")

        # 2. Resident requests succeed at 2500 MiB (>= 2048 MiB runtime floor, even though < 4630 MiB preload reserve)
        current_ram[0] = 2500
        self.assertEqual(coordinated.generate("hi 2", "qwen3.5-4b").text, "ok")
        self.assertEqual(coordinated.generate("hi 3", "qwen3.5-4b").text, "ok")

        # 3. Resident request fails closed if free RAM drops below 2048 MiB runtime floor
        current_ram[0] = 1500
        with self.assertRaises(InsufficientRAMError):
            coordinated.generate("hi 4", "qwen3.5-4b")

    def test_response_format_json_schema_forwarded_and_validated(self) -> None:
        transport = _FakeTransport(lambda url, body, timeout, max_bytes: (
            200,
            json.dumps({"choices": [{"message": {"content": "{\"ok\":true}"}, "finish_reason": "stop"}]}).encode("utf-8"),
        ))
        client = LlamaServerClient("http://127.0.0.1:1236", transport=transport)
        schema_rf = {
            "type": "json_schema",
            "json_schema": {
                "name": "engineering_plan",
                "strict": True,
                "schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False},
            },
        }
        result = client.generate("plan", "qwen3.5-4b", response_format=schema_rf)
        self.assertEqual(result.text, '{"ok":true}')
        self.assertEqual(transport.calls[0]["body"]["response_format"], schema_rf)

        with self.assertRaises(ProviderConfigurationError):
            client.generate("plan", "qwen3.5-4b", response_format={"type": "invalid"})
        with self.assertRaises(ProviderConfigurationError):
            client.generate("plan", "qwen3.5-4b", response_format={"type": "json_schema", "json_schema": {"name": ""}})

    def test_coordinated_provider_forwards_response_format_and_falls_back(self) -> None:
        opener = _FakeLifecycleOpener([{"id": "qwen3.5-4b", "status": {"value": "unloaded"}}])
        backend = LlamaServerLifecycleAdapter("http://127.0.0.1:1236", opener=opener)
        coord = ModelLifecycleCoordinator(
            backend,
            default_model="qwen3.5-4b",
            auto_switch_enabled=False,
            telemetry=_FakeTelemetry(_make_snapshot(ram_free_mib=6000, vram_free_mib=7000, vram_used_mib=500)),
            min_free_ram_bytes=4096 * 1024 * 1024,
            min_free_vram_bytes=4096 * 1024 * 1024,
            max_external_vram_used_bytes=1536 * 1024 * 1024,
        )
        transport = _FakeTransport(lambda url, body, timeout, max_bytes: (
            200,
            json.dumps({"choices": [{"message": {"content": "{\"ok\":true}"}, "finish_reason": "stop"}]}).encode("utf-8"),
        ))
        client = LlamaServerClient("http://127.0.0.1:1236", transport=transport)
        coordinated = CoordinatedModelProvider(client, coord, explicit_switch=True, allow_unload_external=False)
        rf = {"type": "json_object"}
        coordinated.generate("plan", "qwen3.5-4b", response_format=rf)
        self.assertEqual(transport.calls[0]["body"]["response_format"], rf)

        class _NoResponseFormatProvider:
            timeout = 10.0

            def generate(self, prompt, model, *, system_prompt=None, temperature=0.3, max_output_tokens=192):
                from jarvis_core.model_provider import GenerationResult
                return GenerationResult(model=model, text="fallback", done=True)

        fallback_coord = CoordinatedModelProvider(
            _NoResponseFormatProvider(), coord, explicit_switch=True, allow_unload_external=False
        )
        self.assertEqual(fallback_coord.generate("plan", "qwen3.5-4b", response_format=rf).text, "fallback")


if __name__ == "__main__":
    unittest.main()
