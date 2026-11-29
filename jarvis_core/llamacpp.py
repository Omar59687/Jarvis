"""Direct llama.cpp (`llama-server`) adapter with strict loopback-only transport.

Implements Jarvis's vendor-neutral `ModelProvider` contract over
`POST /v1/chat/completions` and `ModelLifecycleBackend` over llama-server's
router-mode lifecycle endpoints (`GET /models`, `POST /models/load`,
`POST /models/unload`).

Security and resource invariants:
- Plain HTTP on explicit numeric IPv4/IPv6 loopback addresses only.
- Bypasses system/environment proxies and never follows HTTP redirects.
- Bounds request sizes, response sizes, and network timeouts.
- Defaults to `cache_prompt=False` and thinking disabled so host RAM does not
  accumulate unbounded prompt/SSM checkpoints across independent requests.
- Rejects tool-call payloads and never exposes hidden reasoning content.
- Never downloads models or starts external server processes automatically.
- Redacts raw provider bodies, headers, and local paths from errors.
"""
from __future__ import annotations

import ipaddress
import json
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

from .model_lifecycle import (
    InstalledModelInfo,
    MAX_LIFECYCLE_RESPONSE_BYTES,
    UnloadVerificationError,
)
from .model_provider import (
    GenerationResult,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderHTTPError,
    ProviderModelUnavailable,
    ProviderProtocolError,
    ProviderResponseTooLarge,
    ProviderTimeout,
    validate_generation_options,
)

MAX_RESPONSE_BYTES = 2_000_000
MAX_PROMPT_CHARS = 64_000
MAX_SYSTEM_CHARS = 4_000
MAX_OUTPUT_CHARS = 100_000
MAX_MODEL_ID_CHARS = 128


class HTTPTransport(Protocol):
    def request(
        self,
        url: str,
        body: bytes,
        timeout: float,
        max_response_bytes: int,
    ) -> tuple[int, bytes]: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _validate_loopback_origin(value: str, *, allowed_paths: tuple[str, ...]) -> str:
    try:
        parsed = urlsplit(value)
        address = ipaddress.ip_address(parsed.hostname or "")
        port = parsed.port
    except (ValueError, TypeError) as exc:
        raise ProviderConfigurationError("Use an explicit numeric loopback URL and port") from exc
    if (
        parsed.scheme != "http"
        or not address.is_loopback
        or port is None
        or not 1 <= port <= 65535
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in allowed_paths
        or parsed.query
        or parsed.fragment
    ):
        raise ProviderConfigurationError("Model service URL must be plain HTTP on numeric loopback")
    host = f"[{address.compressed}]" if address.version == 6 else address.compressed
    return f"http://{host}:{port}"


def _open_no_proxy_no_redirect(
    request: urllib.request.Request,
    timeout: float,
    *,
    max_response_bytes: int,
    timeout_msg: str,
    connect_msg: str,
    read_msg: str,
    too_large_msg: str,
) -> tuple[int, bytes]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        response = exc
    except (TimeoutError, socket.timeout) as exc:
        raise ProviderTimeout(timeout_msg) from exc
    except (urllib.error.URLError, OSError) as exc:
        if isinstance(getattr(exc, "reason", None), (TimeoutError, socket.timeout)):
            raise ProviderTimeout(timeout_msg) from exc
        raise ProviderConnectionError(connect_msg) from exc
    try:
        data = response.read(max_response_bytes + 1)
        if len(data) > max_response_bytes:
            raise ProviderResponseTooLarge(too_large_msg)
        return int(response.status), data
    except (TimeoutError, socket.timeout) as exc:
        raise ProviderTimeout(timeout_msg) from exc
    except OSError as exc:
        raise ProviderConnectionError(read_msg) from exc
    finally:
        response.close()


class UrllibTransport:
    """Stdlib HTTP transport that ignores proxies and never follows redirects."""

    def request(
        self,
        url: str,
        body: bytes,
        timeout: float,
        max_response_bytes: int,
    ) -> tuple[int, bytes]:
        request = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        return _open_no_proxy_no_redirect(
            request,
            timeout,
            max_response_bytes=max_response_bytes,
            timeout_msg="Local model request timed out",
            connect_msg="Could not connect to the configured local model service",
            read_msg="Could not read the local model response",
            too_large_msg="Local model response exceeded its size limit",
        )


class LlamaServerClient:
    """Explicit loopback client for `llama-server` `/v1/chat/completions`."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 120.0,
        transport: HTTPTransport | None = None,
        cache_prompt: bool = False,
        disable_thinking: bool = True,
    ) -> None:
        origin = _validate_loopback_origin(
            base_url,
            allowed_paths=("", "/", "/v1", "/v1/chat/completions"),
        )
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0.1 <= timeout <= 300:
            raise ProviderConfigurationError("timeout must be between 0.1 and 300 seconds")
        if type(cache_prompt) is not bool:
            raise ProviderConfigurationError("cache_prompt must be a boolean")
        if type(disable_thinking) is not bool:
            raise ProviderConfigurationError("disable_thinking must be a boolean")
        self._endpoint = f"{origin}/v1/chat/completions"
        self.timeout = float(timeout)
        self.cache_prompt = cache_prompt
        self.disable_thinking = disable_thinking
        self._transport = transport or UrllibTransport()

    @staticmethod
    def validate_model(model: str) -> None:
        if (
            not isinstance(model, str)
            or not model.strip()
            or len(model) > MAX_MODEL_ID_CHARS
            or any(ord(char) < 32 or ord(char) == 127 for char in model)
        ):
            raise ProviderConfigurationError("An explicit bounded model identifier is required")

    def generate(
        self,
        prompt: str,
        model: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.3,
        max_output_tokens: int = 192,
    ) -> GenerationResult:
        validate_generation_options(temperature=temperature, max_output_tokens=max_output_tokens)
        self.validate_model(model)
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS or "\x00" in prompt:
            raise ProviderConfigurationError("prompt must be non-empty and within the input limit")
        if system_prompt is not None and (
            not isinstance(system_prompt, str)
            or len(system_prompt) > MAX_SYSTEM_CHARS
            or "\x00" in system_prompt
        ):
            raise ProviderConfigurationError("system prompt is outside the input limit")
        try:
            prompt.encode("utf-8")
            if system_prompt is not None:
                system_prompt.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ProviderConfigurationError("prompt text must contain valid Unicode") from exc

        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "temperature": float(temperature),
            "max_tokens": max_output_tokens,
            "cache_prompt": self.cache_prompt,
        }
        if self.disable_thinking:
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        try:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, UnicodeEncodeError) as exc:
            raise ProviderConfigurationError("request contains invalid text") from exc

        status, response_body = self._transport.request(
            self._endpoint, body, self.timeout, MAX_RESPONSE_BYTES
        )
        if 300 <= status < 400:
            raise ProviderHTTPError("Local model service returned a redirect")
        if status in (400, 404, 422, 501, 503):
            raise ProviderModelUnavailable("The explicitly configured model is unavailable or unsupported")
        if not 200 <= status < 300:
            raise ProviderHTTPError("Local model service rejected the request")

        try:
            value = json.loads(response_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderProtocolError("Local model service returned malformed JSON") from exc

        if not isinstance(value, dict):
            raise ProviderProtocolError("Local model service returned an unexpected response")
        choices = value.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ProviderProtocolError("Local model service returned no completion choices")
        choice = choices[0]
        finish_reason = choice.get("finish_reason")
        if finish_reason == "tool_calls":
            raise ProviderProtocolError("Tool responses are unsupported")
        if finish_reason is not None and finish_reason not in {"stop", "length"}:
            raise ProviderProtocolError("Local model response finished with an unsupported reason")

        message = choice.get("message")
        if not isinstance(message, dict):
            raise ProviderProtocolError("Local model service returned an unexpected message format")
        if message.get("tool_calls") or message.get("function_call"):
            raise ProviderProtocolError("Tool responses are unsupported")

        content = message.get("content")
        if not isinstance(content, str) or not content.strip() or len(content) > MAX_OUTPUT_CHARS or "\x00" in content:
            raise ProviderProtocolError("Local model response text is invalid")
        try:
            content.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ProviderProtocolError("Local model response text is invalid") from exc

        return GenerationResult(model=model, text=content, done=True)


class LlamaServerLifecycleAdapter:
    """Loopback-only `llama-server` router-mode lifecycle backend.

    Uses `GET /models`, `POST /models/load`, and `POST /models/unload` as
    documented in upstream `ggml-org/llama.cpp` (`b12843`).
    """

    def __init__(
        self,
        base_url: str,
        *,
        opener: Callable[[urllib.request.Request, float], tuple[int, bytes]] | None = None,
    ) -> None:
        self._base_url = _validate_loopback_origin(
            base_url,
            allowed_paths=("", "/", "/v1", "/v1/chat/completions"),
        )
        self._opener = opener or self._default_request

    @staticmethod
    def _default_request(request: urllib.request.Request, timeout: float) -> tuple[int, bytes]:
        return _open_no_proxy_no_redirect(
            request,
            timeout,
            max_response_bytes=MAX_LIFECYCLE_RESPONSE_BYTES,
            timeout_msg="Local model lifecycle request timed out",
            connect_msg="Could not connect to local model lifecycle service",
            read_msg="Could not read local model lifecycle response",
            too_large_msg="Lifecycle response exceeded size limit",
        )

    def _json_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        timeout: float,
    ) -> tuple[int, dict[str, Any]]:
        url = self._base_url + path
        body = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        status, raw = self._opener(req, timeout)
        if 300 <= status < 400:
            raise ProviderHTTPError("Local model lifecycle service returned a redirect")
        if not raw:
            return status, {}
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderProtocolError("Local model lifecycle service returned malformed JSON") from exc
        if not isinstance(parsed, dict):
            raise ProviderProtocolError("Local model lifecycle service returned unexpected JSON")
        return status, parsed

    @staticmethod
    def _classify_model_type(entry: dict[str, Any]) -> str:
        arch = entry.get("architecture")
        if isinstance(arch, dict):
            in_mod = arch.get("input_modalities")
            out_mod = arch.get("output_modalities")
            if isinstance(out_mod, list):
                out_set = {str(x).lower() for x in out_mod}
                if "text" not in out_set:
                    if "decisions" in out_set:
                        return "decision"
                    if "audio" in out_set:
                        return "audio"
                    return "embeddings" if "embeddings" in out_set else "unknown"
            if isinstance(in_mod, list) and "image" in {str(x).lower() for x in in_mod}:
                return "vlm"
        return "llm"

    def list_models(self, *, timeout: float = 10.0) -> tuple[InstalledModelInfo, ...]:
        status, data = self._json_request("GET", "/models", None, timeout)
        entries = data.get("data")
        if not 200 <= status < 300 or not isinstance(entries, list):
            raise ProviderProtocolError("llama-server /models endpoint unavailable or invalid")
        models: list[InstalledModelInfo] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            model_id = str(entry.get("id") or "").strip()
            if not model_id:
                continue
            raw_status = entry.get("status")
            if isinstance(raw_status, dict):
                status_val = str(raw_status.get("value") or "").strip().lower()
            elif isinstance(raw_status, str):
                status_val = raw_status.strip().lower()
            else:
                status_val = ""

            if status_val == "loaded":
                state = "loaded"
                loaded_instances: tuple[str, ...] = (model_id,)
            elif status_val == "unloaded":
                state = "not_loaded"
                loaded_instances = ()
            else:
                # Transitional states ("loading", "sleeping") or missing status fail closed.
                state = "unknown"
                loaded_instances = ()

            meta = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
            size_val = meta.get("size")
            ctx_val = meta.get("n_ctx_train")
            models.append(
                InstalledModelInfo(
                    model_id=model_id,
                    display_name=model_id,
                    model_type=self._classify_model_type(entry),
                    state=state,
                    loaded_instances=loaded_instances,
                    size_bytes=int(size_val) if isinstance(size_val, int) and not isinstance(size_val, bool) else None,
                    max_context_length=int(ctx_val) if isinstance(ctx_val, int) and not isinstance(ctx_val, bool) else None,
                )
            )
        return tuple(models)

    def load_model(self, model_id: str, *, timeout: float = 120.0) -> str | None:
        LlamaServerClient.validate_model(model_id)
        deadline = time.monotonic() + max(1.0, float(timeout))
        status, data = self._json_request("POST", "/models/load", {"model": model_id}, min(30.0, max(1.0, float(timeout))))
        if status in (400, 404, 422, 501):
            raise ProviderModelUnavailable("Model could not be loaded or format is unsupported")
        if not 200 <= status < 300:
            raise ProviderHTTPError(f"Model load rejected with HTTP {status}")
        if data.get("success") is not True:
            raise ProviderModelUnavailable("Provider did not confirm model load success")
        # `llama-server` router mode loads asynchronously: poll `/models` until
        # the target leaves `loading` and reaches `loaded`, or fail closed on timeout.
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderTimeout("Timed out waiting for llama-server model load to complete")
            _, catalog = self._json_request("GET", "/models", None, min(10.0, max(1.0, remaining)))
            entries = catalog.get("data")
            if not isinstance(entries, list):
                raise ProviderProtocolError("llama-server /models endpoint unavailable or invalid")
            target_state: str | None = None
            for entry in entries:
                if isinstance(entry, dict) and str(entry.get("id") or "").strip() == model_id:
                    raw_status = entry.get("status")
                    if isinstance(raw_status, dict):
                        target_state = str(raw_status.get("value") or "").strip().lower()
                    elif isinstance(raw_status, str):
                        target_state = raw_status.strip().lower()
                    break
            if target_state == "loaded":
                return model_id
            if target_state != "loading":
                raise ProviderModelUnavailable("Model failed to reach loaded state in llama-server")
            time.sleep(min(0.25, max(0.01, deadline - time.monotonic())))

    def unload_model(self, instance_id: str, *, timeout: float = 60.0) -> None:
        LlamaServerClient.validate_model(instance_id)
        deadline = time.monotonic() + max(1.0, float(timeout))
        status, data = self._json_request(
            "POST", "/models/unload", {"model": instance_id}, min(30.0, max(1.0, float(timeout)))
        )
        if not 200 <= status < 300 or data.get("success") is False:
            raise UnloadVerificationError(
                "unload_rejected",
                f"Provider rejected model unload for '{instance_id}' (HTTP {status})",
            )
        # `llama-server` router mode unloads asynchronously: wait briefly until
        # `/models` confirms `unloaded`, or raise UnloadVerificationError on timeout.
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise UnloadVerificationError(
                    "unload_timeout",
                    f"Timed out waiting for '{instance_id}' to reach unloaded state",
                )
            _, catalog = self._json_request("GET", "/models", None, min(10.0, max(1.0, remaining)))
            entries = catalog.get("data")
            if not isinstance(entries, list):
                raise ProviderProtocolError("llama-server /models endpoint unavailable or invalid")
            target_state: str | None = None
            for entry in entries:
                if isinstance(entry, dict) and str(entry.get("id") or "").strip() == instance_id:
                    raw_status = entry.get("status")
                    if isinstance(raw_status, dict):
                        target_state = str(raw_status.get("value") or "").strip().lower()
                    elif isinstance(raw_status, str):
                        target_state = raw_status.strip().lower()
                    break
            if target_state == "unloaded" or target_state is None:
                return
            time.sleep(min(0.2, max(0.01, deadline - time.monotonic())))


__all__ = [
    "HTTPTransport",
    "LlamaServerClient",
    "LlamaServerLifecycleAdapter",
    "MAX_MODEL_ID_CHARS",
    "MAX_OUTPUT_CHARS",
    "MAX_PROMPT_CHARS",
    "MAX_RESPONSE_BYTES",
    "MAX_SYSTEM_CHARS",
    "UrllibTransport",
]
