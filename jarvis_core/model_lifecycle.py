"""Centralized exclusive local model lifecycle coordination and hardware telemetry.

Enforces Jarvis's strict single-loaded-LLM policy across all local inference
paths (chat, mission planning, engineering proposals, reasoning, fallback, and
benchmarking).

Scope honesty:
- Enforces process-local exclusive model coordination and provider residency
  verification through explicit Bionic/LM Studio REST lifecycle APIs.
- Does NOT claim OS-wide or machine-wide exclusivity across unrelated
  applications; if an externally loaded model or external application conflict
  is detected, Jarvis blocks unloading/switching and requires manual
  coordination.
- Never forcibly terminates Bionic or unrelated processes.
- Never infers VRAM residency solely from model file sizes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import ctypes
import ipaddress
import json
import socket
import subprocess
import threading
import time
from typing import Any, Callable, Protocol
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from .model_provider import (
    GenerationResult,
    ModelProvider,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderError,
    ProviderHTTPError,
    ProviderModelUnavailable,
    ProviderProtocolError,
    ProviderResponseTooLarge,
    ProviderTimeout,
)


MAX_LIFECYCLE_RESPONSE_BYTES = 2_000_000
DEFAULT_MIN_FREE_VRAM_BYTES = 512 * 1024 * 1024  # 512 MiB conservative floor
DEFAULT_DRAIN_TIMEOUT_SECONDS = 30.0
DEFAULT_SWITCH_TIMEOUT_SECONDS = 180.0
DEFAULT_TELEMETRY_TIMEOUT_SECONDS = 5.0


class ModelLifecycleState(str, Enum):
    IDLE = "idle"
    CHECKING_RESIDENCY = "checking_residency"
    DRAINING_INFERENCE = "draining_inference"
    UNLOADING = "unloading"
    VERIFYING_UNLOAD = "verifying_unload"
    LOADING = "loading"
    VERIFYING_READY = "verifying_ready"
    READY = "ready"
    SWITCH_FAILED = "switch_failed"
    EXTERNAL_CONFLICT = "external_conflict"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    UNKNOWN_RESIDENCY = "unknown_residency"


class ModelLifecycleError(ProviderError):
    """Base error for exclusive model lifecycle coordination."""

    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(message or code)
        self.code = code


class ModelSwitchRequiredError(ModelLifecycleError, ProviderModelUnavailable):
    """Automatic switching is disabled and the requested model is not loaded."""


class ExternalApplicationConflictError(ModelLifecycleError):
    """Another application or externally loaded model prevents safe switching."""


class UnloadVerificationError(ModelLifecycleError):
    """Unloading failed or the previously loaded model remained resident."""


class UnknownResidencyError(ModelLifecycleError):
    """Provider residency could not be determined; automatic switching is blocked."""


class InsufficientVRAMError(ModelLifecycleError):
    """Measured free VRAM is below the configured safety threshold."""


class InsufficientRAMError(ModelLifecycleError):
    """Measured free system RAM is below the configured safety threshold or unmeasurable."""


class LifecycleTimeoutError(ModelLifecycleError, ProviderTimeout):
    """Timed out waiting for exclusive lifecycle lock, drain, or transition."""


class LifecycleCancelledError(ModelLifecycleError):
    """Lifecycle transition or inference acquisition was cancelled."""


@dataclass(frozen=True)
class ResourceSnapshot:
    measured_at: str
    ram_total_bytes: int | None = None
    ram_used_bytes: int | None = None
    ram_free_bytes: int | None = None
    vram_total_bytes: int | None = None
    vram_used_bytes: int | None = None
    vram_free_bytes: int | None = None
    gpu_name: str | None = None
    gpu_utilization_pct: float | None = None
    ram_telemetry_available: bool = False
    vram_telemetry_available: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "measured_at": self.measured_at,
            "ram_total_bytes": self.ram_total_bytes,
            "ram_used_bytes": self.ram_used_bytes,
            "ram_free_bytes": self.ram_free_bytes,
            "vram_total_bytes": self.vram_total_bytes,
            "vram_used_bytes": self.vram_used_bytes,
            "vram_free_bytes": self.vram_free_bytes,
            "gpu_name": self.gpu_name,
            "gpu_utilization_pct": self.gpu_utilization_pct,
            "ram_telemetry_available": self.ram_telemetry_available,
            "vram_telemetry_available": self.vram_telemetry_available,
        }


@dataclass(frozen=True)
class InstalledModelInfo:
    model_id: str
    display_name: str
    model_type: str  # "llm", "vlm", "embeddings", "unknown"
    state: str  # "loaded", "not_loaded", "unknown"
    loaded_instances: tuple[str, ...] = ()
    quantization: str | None = None
    params_string: str | None = None
    size_bytes: int | None = None
    max_context_length: int | None = None
    loaded_context_length: int | None = None

    @property
    def is_llm(self) -> bool:
        return self.model_type in {"llm", "vlm"}

    @property
    def is_loaded(self) -> bool:
        return self.state == "loaded" or bool(self.loaded_instances)

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "display_name": self.display_name,
            "model_type": self.model_type,
            "state": self.state,
            "loaded_instances": list(self.loaded_instances),
            "quantization": self.quantization,
            "params_string": self.params_string,
            "size_bytes": self.size_bytes,
            "max_context_length": self.max_context_length,
            "loaded_context_length": self.loaded_context_length,
        }


@dataclass(frozen=True)
class ExternalActivityCheck:
    conflict_detected: bool
    reason: str | None = None
    detection_enforceable: bool = False


@dataclass(frozen=True)
class ModelSwitchRecord:
    from_model: str | None
    to_model: str
    unload_duration_seconds: float | None
    load_duration_seconds: float | None
    total_duration_seconds: float
    pre_switch_telemetry: ResourceSnapshot | None
    post_unload_telemetry: ResourceSnapshot | None
    post_load_telemetry: ResourceSnapshot | None
    verified_instance_id: str | None


class TelemetryCollector(Protocol):
    def sample(self) -> ResourceSnapshot: ...


class ModelLifecycleBackend(Protocol):
    def list_models(self, *, timeout: float = 10.0) -> tuple[InstalledModelInfo, ...]: ...
    def load_model(self, model_id: str, *, timeout: float = 120.0) -> str | None: ...
    def unload_model(self, instance_id: str, *, timeout: float = 60.0) -> None: ...


class HardwareTelemetryCollector:
    """Best-effort real RAM and GPU VRAM measurement without external deps."""

    def __init__(
        self,
        *,
        nvidia_smi_path: str = "nvidia-smi",
        timeout_seconds: float = DEFAULT_TELEMETRY_TIMEOUT_SECONDS,
        ram_reader: Callable[[], tuple[int, int, int] | None] | None = None,
        vram_reader: Callable[[], tuple[str, int, int, int, float | None] | None] | None = None,
    ) -> None:
        self._nvidia_smi = nvidia_smi_path
        self._timeout = timeout_seconds
        self._ram_reader = ram_reader or self._read_system_ram
        self._vram_reader = vram_reader or self._read_nvidia_vram

    @staticmethod
    def _read_system_ram() -> tuple[int, int, int] | None:
        # Try Windows GlobalMemoryStatusEx via ctypes (stdlib, zero deps).
        try:
            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            if hasattr(ctypes, "windll") and hasattr(ctypes.windll, "kernel32"):
                status = _MemoryStatusEx()
                status.dwLength = ctypes.sizeof(_MemoryStatusEx)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                    total = int(status.ullTotalPhys)
                    free = int(status.ullAvailPhys)
                    used = max(0, total - free)
                    return total, used, free
        except Exception:
            pass
        # Fallback to psutil if installed.
        try:
            import psutil  # type: ignore[import-not-found]
            vm = psutil.virtual_memory()
            return int(vm.total), int(vm.used), int(vm.available)
        except Exception:
            return None

    def _read_nvidia_vram(self) -> tuple[str, int, int, int, float | None] | None:
        try:
            proc = subprocess.run(
                [
                    self._nvidia_smi,
                    "--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return None
            first_line = proc.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first_line.split(",")]
            if len(parts) < 4:
                return None
            name = parts[0]
            mib = 1024 * 1024
            total = int(float(parts[1]) * mib)
            used = int(float(parts[2]) * mib)
            free = int(float(parts[3]) * mib)
            util = None
            if len(parts) >= 5:
                try:
                    util = float(parts[4])
                except ValueError:
                    util = None
            return name, total, used, free, util
        except Exception:
            return None

    def sample(self) -> ResourceSnapshot:
        now = datetime.now(timezone.utc).isoformat()
        ram = self._ram_reader()
        vram = self._vram_reader()
        return ResourceSnapshot(
            measured_at=now,
            ram_total_bytes=ram[0] if ram else None,
            ram_used_bytes=ram[1] if ram else None,
            ram_free_bytes=ram[2] if ram else None,
            vram_total_bytes=vram[1] if vram else None,
            vram_used_bytes=vram[2] if vram else None,
            vram_free_bytes=vram[3] if vram else None,
            gpu_name=vram[0] if vram else None,
            gpu_utilization_pct=vram[4] if vram else None,
            ram_telemetry_available=ram is not None,
            vram_telemetry_available=vram is not None,
        )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class BionicLifecycleAdapter:
    """Loopback-only LM Studio / Bionic REST v1 model lifecycle backend."""

    def __init__(
        self,
        base_url: str,
        *,
        opener: Callable[[urllib.request.Request, float], tuple[int, bytes]] | None = None,
    ) -> None:
        self._base_url = self._validate_base_url(base_url)
        self._opener = opener or self._default_request

    @staticmethod
    def _validate_base_url(value: str) -> str:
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
            or parsed.path not in ("", "/", "/v1", "/api/v1", "/api/v1/chat")
            or parsed.query
            or parsed.fragment
        ):
            raise ProviderConfigurationError("Model service URL must be plain HTTP on numeric loopback")
        host = f"[{address.compressed}]" if address.version == 6 else address.compressed
        return f"http://{host}:{port}"

    @staticmethod
    def _default_request(request: urllib.request.Request, timeout: float) -> tuple[int, bytes]:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        try:
            response = opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            response = exc
        except (TimeoutError, socket.timeout) as exc:
            raise ProviderTimeout("Local model lifecycle request timed out") from exc
        except (urllib.error.URLError, OSError) as exc:
            if isinstance(getattr(exc, "reason", None), (TimeoutError, socket.timeout)):
                raise ProviderTimeout("Local model lifecycle request timed out") from exc
            raise ProviderConnectionError("Could not connect to local model lifecycle service") from exc
        try:
            data = response.read(MAX_LIFECYCLE_RESPONSE_BYTES + 1)
            if len(data) > MAX_LIFECYCLE_RESPONSE_BYTES:
                raise ProviderResponseTooLarge("Lifecycle response exceeded size limit")
            return int(response.status), data
        except (TimeoutError, socket.timeout) as exc:
            raise ProviderTimeout("Local model lifecycle request timed out") from exc
        except OSError as exc:
            raise ProviderConnectionError("Could not read local model lifecycle response") from exc
        finally:
            response.close()

    def _json_request(
        self, method: str, path: str, payload: dict[str, Any] | None, timeout: float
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

    def list_models(self, *, timeout: float = 10.0) -> tuple[InstalledModelInfo, ...]:
        status, data = self._json_request("GET", "/api/v1/models", None, timeout)
        if not 200 <= status < 300 or not isinstance(data.get("models"), list):
            raise ProviderProtocolError("Bionic /api/v1/models endpoint unavailable or invalid")
        models: list[InstalledModelInfo] = []
        for entry in data["models"]:
            if not isinstance(entry, dict):
                continue
            model_id = str(entry.get("key") or entry.get("id") or "").strip()
            if not model_id:
                continue
            raw_type = str(entry.get("type") or "unknown").lower()
            model_type = "embeddings" if "embed" in raw_type else (raw_type if raw_type in {"llm", "vlm"} else "unknown")
            loaded_raw = entry.get("loaded_instances")
            loaded_ctx: int | None = None
            if isinstance(loaded_raw, list):
                instances: list[str] = []
                for inst in loaded_raw:
                    if isinstance(inst, str) and inst.strip():
                        instances.append(inst.strip())
                    elif isinstance(inst, dict) and isinstance(inst.get("id"), str):
                        instances.append(inst["id"].strip())
                        inst_cfg = inst.get("config")
                        if isinstance(inst_cfg, dict) and loaded_ctx is None:
                            raw_ctx = inst_cfg.get("context_length")
                            if isinstance(raw_ctx, int) and not isinstance(raw_ctx, bool) and raw_ctx > 0:
                                loaded_ctx = int(raw_ctx)
                loaded_instances = tuple(instances)
                state = "loaded" if loaded_instances else "not_loaded"
            else:
                loaded_instances = ()
                state = "unknown"
            quant = entry.get("quantization")
            quant_name = quant.get("name") if isinstance(quant, dict) else (str(quant) if quant else None)
            size_val = entry.get("size_bytes")
            ctx_val = entry.get("max_context_length")
            models.append(
                InstalledModelInfo(
                    model_id=model_id,
                    display_name=str(entry.get("display_name") or model_id),
                    model_type=model_type,
                    state=state,
                    loaded_instances=loaded_instances,
                    quantization=str(quant_name) if quant_name else None,
                    params_string=str(entry["params_string"]) if entry.get("params_string") else None,
                    size_bytes=int(size_val) if isinstance(size_val, int) and not isinstance(size_val, bool) else None,
                    max_context_length=int(ctx_val) if isinstance(ctx_val, int) and not isinstance(ctx_val, bool) else None,
                    loaded_context_length=loaded_ctx,
                )
            )
        return tuple(models)

    def load_model(self, model_id: str, *, timeout: float = 120.0) -> str | None:
        status, data = self._json_request("POST", "/api/v1/models/load", {"model": model_id}, timeout)
        if status in (400, 404):
            raise ProviderModelUnavailable(f"Model could not be loaded: {model_id}")
        if not 200 <= status < 300:
            raise ProviderHTTPError(f"Model load rejected with HTTP {status}")
        inst = data.get("instance_id")
        return str(inst) if isinstance(inst, str) and inst.strip() else None

    def unload_model(self, instance_id: str, *, timeout: float = 60.0) -> None:
        status, _ = self._json_request(
            "POST", "/api/v1/models/unload", {"instance_id": instance_id}, timeout
        )
        if not 200 <= status < 300:
            raise UnloadVerificationError(
                "unload_rejected",
                f"Provider rejected model unload for instance '{instance_id}' (HTTP {status})",
            )


class ModelLifecycleCoordinator:
    """Centralized exclusive LLM lifecycle coordinator.

    Guarantees:
    - At most one LLM loaded by Jarvis at any moment.
    - Serialized concurrent lifecycle requests.
    - No simultaneous inference between two different LLMs.
    - No speculative loading or preloading of secondary models.
    - Automatic switching disabled by default.
    - Explicit unload + residency verification before loading another LLM.
    - Blocks loading if unload fails, residency is unknown, external app
      conflict is detected, or measured free VRAM is below floor.
    """

    def __init__(
        self,
        backend: ModelLifecycleBackend | None,
        *,
        default_model: str = "qwen3.5-4b",
        telemetry: TelemetryCollector | None = None,
        external_activity_probe: Callable[[], ExternalActivityCheck] | None = None,
        auto_switch_enabled: bool = False,
        min_free_vram_bytes: int = DEFAULT_MIN_FREE_VRAM_BYTES,
        min_free_ram_bytes: int | None = None,
        min_runtime_free_ram_bytes: int | None = None,
        max_external_vram_used_bytes: int | None = None,
        drain_timeout_seconds: float = DEFAULT_DRAIN_TIMEOUT_SECONDS,
        switch_timeout_seconds: float = DEFAULT_SWITCH_TIMEOUT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._backend = backend
        self._default_model = default_model
        self._telemetry = telemetry or HardwareTelemetryCollector()
        self._external_probe = external_activity_probe
        self._auto_switch_enabled = bool(auto_switch_enabled)
        self._min_free_vram_bytes = int(min_free_vram_bytes)
        if min_free_ram_bytes is not None and (type(min_free_ram_bytes) is not int or min_free_ram_bytes < 0):
            raise ValueError("min_free_ram_bytes must be a non-negative integer or None")
        if min_runtime_free_ram_bytes is not None and (
            type(min_runtime_free_ram_bytes) is not int or min_runtime_free_ram_bytes < 0
        ):
            raise ValueError("min_runtime_free_ram_bytes must be a non-negative integer or None")
        if max_external_vram_used_bytes is not None and (
            type(max_external_vram_used_bytes) is not int or max_external_vram_used_bytes < 0
        ):
            raise ValueError("max_external_vram_used_bytes must be a non-negative integer or None")
        self._min_free_ram_bytes = min_free_ram_bytes
        self._min_runtime_free_ram_bytes = min_runtime_free_ram_bytes
        self._max_external_vram_used_bytes = max_external_vram_used_bytes
        self._drain_timeout = float(drain_timeout_seconds)
        self._switch_timeout = float(switch_timeout_seconds)
        self._clock = clock

        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._state = ModelLifecycleState.IDLE
        self._switching_in_progress = False
        self._switching_step: str | None = None
        self._switching_target: str | None = None
        self._active_inference_count = 0
        self._active_inference_model: str | None = None
        self._active_model: str | None = None
        self._jarvis_owned_instances: dict[str, str] = {}  # instance_id -> model_id
        self._last_models: tuple[InstalledModelInfo, ...] = ()
        self._last_telemetry: ResourceSnapshot | None = None
        self._last_switch: ModelSwitchRecord | None = None
        self._last_error: str | None = None

    @property
    def auto_switch_enabled(self) -> bool:
        with self._lock:
            return self._auto_switch_enabled

    @property
    def state(self) -> ModelLifecycleState:
        with self._lock:
            return self._state

    @property
    def active_model(self) -> str | None:
        with self._lock:
            return self._active_model

    def owns_active_model(self, model_id: str) -> bool:
        """Report whether Jarvis itself loaded a resident instance of this model."""
        with self._lock:
            return bool(
                self._active_model == model_id
                and any(owned_model == model_id
                        for owned_model in self._jarvis_owned_instances.values())
            )

    def current_telemetry(self) -> ResourceSnapshot | None:
        """Return the latest recorded hardware telemetry snapshot without blocking."""
        with self._lock:
            return self._last_telemetry

    def active_context_length(self, model_id: str | None = None) -> int | None:
        """Return the active loaded context length reported by the runtime, if known."""
        with self._lock:
            target = model_id or self._active_model or self._default_model
            if not self._last_models and self._backend is not None:
                try:
                    self.refresh_status(timeout=3.0)
                except Exception:
                    return None
            for info in self._last_models:
                if target and info.model_id == target and info.loaded_context_length:
                    return info.loaded_context_length
            for info in self._last_models:
                if info.is_llm and info.is_loaded and info.loaded_context_length:
                    return info.loaded_context_length
            return None

    def refresh_status(self, *, timeout: float = 10.0) -> dict[str, Any]:
        """Inspect provider residency and hardware telemetry without mutating models."""
        with self._lock:
            snap = self._telemetry.sample()
            self._last_telemetry = snap
            if self._backend is None:
                self._state = ModelLifecycleState.UNKNOWN_RESIDENCY
                return self.status_snapshot()
            try:
                models = self._backend.list_models(timeout=timeout)
            except ProviderError as exc:
                self._state = ModelLifecycleState.PROVIDER_UNAVAILABLE
                self._last_error = str(exc)
                return self.status_snapshot()
            self._last_models = models
            loaded_llms = [m for m in models if m.is_llm and m.is_loaded]
            unknown_llms = [m for m in models if m.is_llm and m.state == "unknown"]
            if unknown_llms:
                self._state = ModelLifecycleState.UNKNOWN_RESIDENCY
                self._active_model = None
            elif len(loaded_llms) == 0:
                if not self._switching_in_progress:
                    self._state = ModelLifecycleState.IDLE
                self._active_model = None
            elif len(loaded_llms) == 1:
                self._active_model = loaded_llms[0].model_id
                if not self._switching_in_progress:
                    self._state = ModelLifecycleState.READY
            else:
                # Multiple LLMs already loaded externally — do not silently treat as READY.
                self._active_model = loaded_llms[0].model_id
                self._state = ModelLifecycleState.EXTERNAL_CONFLICT
                self._last_error = "multiple_llms_loaded_externally"
            return self.status_snapshot()

    def status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self._state.value,
                "active_model": self._active_model,
                "default_model": self._default_model,
                "auto_switch_enabled": self._auto_switch_enabled,
                "machine_wide_exclusivity_enforceable": False,
                "switching_in_progress": self._switching_in_progress,
                "switching_step": self._switching_step,
                "switching_target": self._switching_target,
                "active_inference_count": self._active_inference_count,
                "installed_models": [m.to_dict() for m in self._last_models if m.is_llm],
                "telemetry": self._last_telemetry.to_dict() if self._last_telemetry else None,
                "last_switch": (
                    {
                        "from_model": self._last_switch.from_model,
                        "to_model": self._last_switch.to_model,
                        "unload_duration_seconds": self._last_switch.unload_duration_seconds,
                        "load_duration_seconds": self._last_switch.load_duration_seconds,
                        "total_duration_seconds": self._last_switch.total_duration_seconds,
                    }
                    if self._last_switch
                    else None
                ),
                "last_error": self._last_error,
            }

    def _check_cancelled(self, cancelled: threading.Event | None) -> None:
        if cancelled is not None and cancelled.is_set():
            raise LifecycleCancelledError("lifecycle_cancelled", "Model lifecycle operation was cancelled")

    def _wait_for_ownership(
        self, *, timeout: float, cancelled: threading.Event | None
    ) -> None:
        deadline = self._clock() + timeout
        while self._switching_in_progress:
            self._check_cancelled(cancelled)
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise LifecycleTimeoutError("lifecycle_lock_timeout", "Timed out waiting for exclusive model lifecycle lock")
            self._cond.wait(timeout=min(remaining, 0.1))

    def _drain_active_inference(
        self, *, timeout: float, cancelled: threading.Event | None
    ) -> None:
        deadline = self._clock() + timeout
        while self._active_inference_count > 0:
            self._check_cancelled(cancelled)
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise LifecycleTimeoutError("inference_drain_timeout", "Timed out waiting for active inference to finish")
            self._cond.wait(timeout=min(remaining, 0.1))

    def _query_models_or_fail(self, *, timeout: float) -> tuple[InstalledModelInfo, ...]:
        if self._backend is None:
            self._state = ModelLifecycleState.UNKNOWN_RESIDENCY
            raise UnknownResidencyError("lifecycle_backend_unavailable", "Provider lifecycle management is unavailable; manual coordination required")
        try:
            models = self._backend.list_models(timeout=timeout)
        except ProviderError as exc:
            self._state = ModelLifecycleState.PROVIDER_UNAVAILABLE
            self._last_error = str(exc)
            raise
        self._last_models = models
        if any(m.is_llm and m.state == "unknown" for m in models):
            self._state = ModelLifecycleState.UNKNOWN_RESIDENCY
            raise UnknownResidencyError("unknown_model_residency", "Provider did not report deterministic model residency")
        return models

    def _check_external_conflict(
        self, loaded_llms: list[InstalledModelInfo], *, allow_unload_external: bool
    ) -> None:
        if self._external_probe is not None:
            check = self._external_probe()
            if check.conflict_detected:
                self._state = ModelLifecycleState.EXTERNAL_CONFLICT
                self._last_error = check.reason or "external_application_active"
                raise ExternalApplicationConflictError(
                    "external_application_conflict",
                    f"External application is actively using the local provider: {check.reason or 'conflict detected'}",
                )
        if not allow_unload_external:
            for model in loaded_llms:
                for inst_id in model.loaded_instances:
                    if inst_id not in self._jarvis_owned_instances:
                        self._state = ModelLifecycleState.EXTERNAL_CONFLICT
                        self._last_error = f"externally_loaded_instance:{model.model_id}"
                        raise ExternalApplicationConflictError(
                            "externally_loaded_model",
                            f"Model '{model.model_id}' (instance '{inst_id}') was loaded outside Jarvis; refusing automatic unload",
                        )

    def ensure_model_loaded(
        self,
        target_model: str,
        *,
        explicit_switch: bool = False,
        allow_unload_external: bool = False,
        cancelled: threading.Event | None = None,
        timeout: float | None = None,
    ) -> ModelSwitchRecord | None:
        """Execute the 9-step exclusive model switching sequence when needed.

        Returns a ModelSwitchRecord if a load/switch occurred, or None if
        target_model was already the sole loaded LLM.
        """
        total_timeout = self._switch_timeout if timeout is None else float(timeout)
        started = self._clock()
        with self._lock:
            self._check_cancelled(cancelled)
            # Step 1: Reserve exclusive model lifecycle ownership.
            self._wait_for_ownership(timeout=total_timeout, cancelled=cancelled)
            self._switching_in_progress = True
            self._switching_target = target_model
            self._switching_step = "1_reserve_ownership"
            self._last_error = None
            try:
                # Step 2: Prevent new conflicting inference requests (gated by _switching_in_progress).
                self._switching_step = "2_block_conflicting_inference"
                self._state = ModelLifecycleState.CHECKING_RESIDENCY

                # Check current residency before draining if already ready.
                models = self._query_models_or_fail(timeout=min(15.0, total_timeout))
                installed_by_id = {m.model_id: m for m in models if m.is_llm}
                if target_model not in installed_by_id:
                    self._state = ModelLifecycleState.SWITCH_FAILED
                    raise ProviderModelUnavailable(f"Requested model is not installed: {target_model}")

                loaded_llms = [m for m in models if m.is_llm and m.is_loaded]
                if len(loaded_llms) == 1 and loaded_llms[0].model_id == target_model:
                    self._active_model = target_model
                    self._state = ModelLifecycleState.READY
                    return None

                if not explicit_switch and not self._auto_switch_enabled:
                    self._state = ModelLifecycleState.IDLE if not loaded_llms else ModelLifecycleState.READY
                    raise ModelSwitchRequiredError(
                        "manual_switch_required",
                        f"Model '{target_model}' is not loaded and automatic switching is disabled",
                    )

                # Step 3: Finish or safely cancel active inference.
                self._switching_step = "3_drain_active_inference"
                self._state = ModelLifecycleState.DRAINING_INFERENCE
                self._drain_active_inference(
                    timeout=min(self._drain_timeout, max(0.1, total_timeout - (self._clock() - started))),
                    cancelled=cancelled,
                )

                # Step 4: Verify no conflicting external application is using the model.
                self._switching_step = "4_verify_no_external_conflict"
                self._check_external_conflict(loaded_llms, allow_unload_external=allow_unload_external)

                pre_telemetry = self._telemetry.sample()
                self._last_telemetry = pre_telemetry
                unload_duration: float | None = None

                # Step 5: Unload currently loaded model(s).
                if loaded_llms:
                    self._switching_step = "5_unload_current_model"
                    self._state = ModelLifecycleState.UNLOADING
                    unload_started = self._clock()
                    for loaded in loaded_llms:
                        self._check_cancelled(cancelled)
                        for inst_id in loaded.loaded_instances:
                            assert self._backend is not None
                            self._backend.unload_model(
                                inst_id,
                                timeout=min(60.0, max(1.0, total_timeout - (self._clock() - started))),
                            )
                            self._jarvis_owned_instances.pop(inst_id, None)
                    unload_duration = max(0.0, self._clock() - unload_started)

                # Step 6: Verify actual unloading and sufficient resource availability.
                self._switching_step = "6_verify_unload_and_resources"
                self._state = ModelLifecycleState.VERIFYING_UNLOAD
                self._check_cancelled(cancelled)
                after_unload_models = self._query_models_or_fail(timeout=min(15.0, total_timeout))
                still_loaded = [m for m in after_unload_models if m.is_llm and m.is_loaded]
                if still_loaded:
                    self._state = ModelLifecycleState.SWITCH_FAILED
                    still_ids = ", ".join(m.model_id for m in still_loaded)
                    self._last_error = f"unload_verification_failed:{still_ids}"
                    raise UnloadVerificationError(
                        "unload_verification_failed",
                        f"Refusing to load '{target_model}' because LLM(s) remain loaded: {still_ids}",
                    )
                self._active_model = None
                post_unload_telemetry = self._telemetry.sample()
                self._last_telemetry = post_unload_telemetry
                if self._max_external_vram_used_bytes is not None:
                    if (
                        not post_unload_telemetry.vram_telemetry_available
                        or post_unload_telemetry.vram_used_bytes is None
                    ):
                        self._state = ModelLifecycleState.EXTERNAL_CONFLICT
                        self._last_error = "vram_telemetry_unavailable_for_external_check"
                        raise ExternalApplicationConflictError(
                            "vram_telemetry_unavailable_for_external_check",
                            "GPU VRAM telemetry is unavailable; cannot verify absence of external GPU consumers",
                        )
                    if post_unload_telemetry.vram_used_bytes > self._max_external_vram_used_bytes:
                        self._state = ModelLifecycleState.EXTERNAL_CONFLICT
                        self._last_error = "external_gpu_occupancy"
                        raise ExternalApplicationConflictError(
                            "external_gpu_occupancy",
                            (
                                f"GPU VRAM already occupied ({post_unload_telemetry.vram_used_bytes} bytes > "
                                f"limit {self._max_external_vram_used_bytes} bytes) with 0 models loaded on this "
                                "provider; refusing to load to protect external GPU consumers"
                            ),
                        )
                if (
                    post_unload_telemetry.vram_telemetry_available
                    and post_unload_telemetry.vram_free_bytes is not None
                    and post_unload_telemetry.vram_free_bytes < self._min_free_vram_bytes
                ):
                    self._state = ModelLifecycleState.SWITCH_FAILED
                    self._last_error = "insufficient_vram"
                    raise InsufficientVRAMError(
                        "insufficient_vram",
                        f"Free VRAM ({post_unload_telemetry.vram_free_bytes} bytes) is below minimum threshold ({self._min_free_vram_bytes} bytes)",
                    )
                if self._min_free_ram_bytes is not None:
                    if (
                        not post_unload_telemetry.ram_telemetry_available
                        or post_unload_telemetry.ram_free_bytes is None
                    ):
                        self._state = ModelLifecycleState.SWITCH_FAILED
                        self._last_error = "ram_telemetry_unavailable"
                        raise InsufficientRAMError(
                            "ram_telemetry_unavailable",
                            "System RAM telemetry is unavailable; failing closed on RAM admission check",
                        )
                    if post_unload_telemetry.ram_free_bytes < self._min_free_ram_bytes:
                        self._state = ModelLifecycleState.SWITCH_FAILED
                        self._last_error = "insufficient_ram"
                        raise InsufficientRAMError(
                            "insufficient_ram",
                            f"Free system RAM ({post_unload_telemetry.ram_free_bytes} bytes) is below minimum threshold ({self._min_free_ram_bytes} bytes)",
                        )

                # Step 7: Load the requested model.
                self._switching_step = "7_load_requested_model"
                self._state = ModelLifecycleState.LOADING
                self._check_cancelled(cancelled)
                load_started = self._clock()
                assert self._backend is not None
                remaining = total_timeout - (self._clock() - started)
                if remaining <= 0:
                    raise LifecycleTimeoutError("load_timeout", "Timed out before loading target model")
                returned_instance = self._backend.load_model(target_model, timeout=remaining)
                load_duration = max(0.0, self._clock() - load_started)

                # Step 8: Verify readiness and model identity.
                self._switching_step = "8_verify_readiness_and_identity"
                self._state = ModelLifecycleState.VERIFYING_READY
                after_load_models = self._query_models_or_fail(timeout=min(15.0, total_timeout))
                loaded_after = [m for m in after_load_models if m.is_llm and m.is_loaded]
                if len(loaded_after) != 1 or loaded_after[0].model_id != target_model:
                    self._state = ModelLifecycleState.SWITCH_FAILED
                    self._last_error = "load_identity_verification_failed"
                    raise ModelLifecycleError(
                        "load_identity_verification_failed",
                        f"Expected sole loaded model '{target_model}', found {[m.model_id for m in loaded_after]}",
                    )
                verified_instance = (
                    loaded_after[0].loaded_instances[0]
                    if loaded_after[0].loaded_instances
                    else returned_instance
                )
                for inst_id in loaded_after[0].loaded_instances:
                    self._jarvis_owned_instances[inst_id] = target_model
                if returned_instance:
                    self._jarvis_owned_instances[returned_instance] = target_model

                post_load_telemetry = self._telemetry.sample()
                self._last_telemetry = post_load_telemetry
                previous = loaded_llms[0].model_id if loaded_llms else None
                self._active_model = target_model
                self._state = ModelLifecycleState.READY
                # Step 9: Resume authorized inference.
                self._switching_step = "9_resume_authorized_inference"
                record = ModelSwitchRecord(
                    from_model=previous,
                    to_model=target_model,
                    unload_duration_seconds=unload_duration,
                    load_duration_seconds=load_duration,
                    total_duration_seconds=max(0.0, self._clock() - started),
                    pre_switch_telemetry=pre_telemetry,
                    post_unload_telemetry=post_unload_telemetry,
                    post_load_telemetry=post_load_telemetry,
                    verified_instance_id=verified_instance,
                )
                self._last_switch = record
                return record
            except Exception as exc:
                self._last_error = str(exc)
                if self._state not in {
                    ModelLifecycleState.EXTERNAL_CONFLICT,
                    ModelLifecycleState.PROVIDER_UNAVAILABLE,
                    ModelLifecycleState.UNKNOWN_RESIDENCY,
                    ModelLifecycleState.IDLE,
                    ModelLifecycleState.READY,
                }:
                    self._state = ModelLifecycleState.SWITCH_FAILED
                raise
            finally:
                self._switching_in_progress = False
                self._switching_step = None
                self._switching_target = None
                self._cond.notify_all()

    def unload_active_model(
        self,
        *,
        allow_unload_external: bool = False,
        cancelled: threading.Event | None = None,
        timeout: float = 60.0,
    ) -> float:
        """Explicitly unload the currently loaded LLM and verify actual unloading."""
        started = self._clock()
        with self._lock:
            self._check_cancelled(cancelled)
            self._wait_for_ownership(timeout=timeout, cancelled=cancelled)
            self._switching_in_progress = True
            self._switching_target = None
            self._switching_step = "unload_only"
            try:
                self._state = ModelLifecycleState.DRAINING_INFERENCE
                self._drain_active_inference(
                    timeout=min(self._drain_timeout, timeout), cancelled=cancelled
                )
                models = self._query_models_or_fail(timeout=min(15.0, timeout))
                loaded_llms = [m for m in models if m.is_llm and m.is_loaded]
                if not loaded_llms:
                    self._active_model = None
                    self._state = ModelLifecycleState.IDLE
                    return 0.0
                self._check_external_conflict(loaded_llms, allow_unload_external=allow_unload_external)
                self._state = ModelLifecycleState.UNLOADING
                unload_started = self._clock()
                for loaded in loaded_llms:
                    for inst_id in loaded.loaded_instances:
                        assert self._backend is not None
                        self._backend.unload_model(inst_id, timeout=timeout)
                        self._jarvis_owned_instances.pop(inst_id, None)
                elapsed = max(0.0, self._clock() - unload_started)
                self._state = ModelLifecycleState.VERIFYING_UNLOAD
                after = self._query_models_or_fail(timeout=min(15.0, timeout))
                still_loaded = [m for m in after if m.is_llm and m.is_loaded]
                if still_loaded:
                    self._state = ModelLifecycleState.SWITCH_FAILED
                    raise UnloadVerificationError(
                        "unload_verification_failed",
                        f"Model(s) still loaded after unload: {[m.model_id for m in still_loaded]}",
                    )
                self._active_model = None
                self._state = ModelLifecycleState.IDLE
                self._last_telemetry = self._telemetry.sample()
                return elapsed
            finally:
                self._switching_in_progress = False
                self._switching_step = None
                self._switching_target = None
                self._cond.notify_all()

    def acquire_inference(
        self,
        model: str,
        *,
        explicit_switch: bool = False,
        allow_unload_external: bool = False,
        cancelled: threading.Event | None = None,
        timeout: float | None = None,
    ) -> None:
        """Reserve exclusive model inference slot; blocks conflicting models."""
        wait_timeout = self._switch_timeout if timeout is None else float(timeout)
        deadline = self._clock() + wait_timeout
        with self._lock:
            while True:
                self._check_cancelled(cancelled)
                if self._switching_in_progress:
                    remaining = deadline - self._clock()
                    if remaining <= 0:
                        raise LifecycleTimeoutError("inference_wait_timeout", "Timed out waiting for model switch to finish")
                    self._cond.wait(timeout=min(remaining, 0.1))
                    continue
                if self._active_inference_count > 0 and self._active_inference_model != model:
                    # Never allow simultaneous inference between two different models.
                    remaining = deadline - self._clock()
                    if remaining <= 0:
                        raise LifecycleTimeoutError(
                            "conflicting_model_busy",
                            f"Another model ('{self._active_inference_model}') is currently running inference",
                        )
                    self._cond.wait(timeout=min(remaining, 0.1))
                    continue
                loaded_now = False
                if self._backend is not None and self._active_model != model:
                    loaded_now = self.ensure_model_loaded(
                        model,
                        explicit_switch=explicit_switch,
                        allow_unload_external=allow_unload_external,
                        cancelled=cancelled,
                        timeout=max(0.1, deadline - self._clock()),
                    ) is not None
                if self._min_runtime_free_ram_bytes is not None:
                    rt_telemetry = self._telemetry.sample()
                    self._last_telemetry = rt_telemetry
                    if rt_telemetry.ram_free_bytes is None:
                        if loaded_now:
                            try:
                                self.unload_active_model(timeout=15.0)
                            except Exception:
                                pass
                        raise InsufficientRAMError(
                            "ram_telemetry_unavailable",
                            "System RAM telemetry is unavailable; refusing resident inference",
                        )
                    if rt_telemetry.ram_free_bytes < self._min_runtime_free_ram_bytes:
                        if loaded_now:
                            try:
                                self.unload_active_model(timeout=15.0)
                            except Exception:
                                pass
                        raise InsufficientRAMError(
                            "insufficient_ram",
                            f"Free system RAM ({rt_telemetry.ram_free_bytes} bytes) is below resident runtime floor "
                            f"({self._min_runtime_free_ram_bytes} bytes)",
                        )
                self._active_inference_count += 1
                self._active_inference_model = model
                return

    def release_inference(self) -> None:
        """Release an active inference slot. Does NOT imply model unloading."""
        with self._lock:
            if self._active_inference_count > 0:
                self._active_inference_count -= 1
            if self._active_inference_count == 0:
                self._active_inference_model = None
            self._cond.notify_all()


class CoordinatedModelProvider:
    """ModelProvider wrapper enforcing exclusive lifecycle coordination."""

    def __init__(
        self,
        provider: ModelProvider,
        coordinator: ModelLifecycleCoordinator,
        *,
        explicit_switch: bool = False,
        allow_unload_external: bool = False,
    ) -> None:
        self._provider = provider
        self._coordinator = coordinator
        self._explicit_switch = explicit_switch
        self._allow_unload_external = allow_unload_external
        self.timeout = getattr(provider, "timeout", 120.0)

    @property
    def coordinator(self) -> ModelLifecycleCoordinator:
        return self._coordinator

    def generate(
        self,
        prompt: str,
        model: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.3,
        max_output_tokens: int = 192,
        cancelled: threading.Event | None = None,
        timeout: float | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> GenerationResult:
        effective_timeout = self.timeout if timeout is None else float(timeout)
        self._coordinator.acquire_inference(
            model,
            explicit_switch=self._explicit_switch,
            allow_unload_external=self._allow_unload_external,
            cancelled=cancelled,
            timeout=effective_timeout,
        )
        try:
            kwargs: dict[str, Any] = {
                "system_prompt": system_prompt,
                "temperature": temperature,
                "max_output_tokens": max_output_tokens,
            }
            if timeout is not None:
                kwargs["timeout"] = effective_timeout
            if response_format is not None:
                kwargs["response_format"] = response_format
            try:
                return self._provider.generate(prompt, model, **kwargs)
            except TypeError:
                if "response_format" in kwargs:
                    kwargs.pop("response_format")
                    try:
                        return self._provider.generate(prompt, model, **kwargs)
                    except TypeError:
                        if "timeout" not in kwargs:
                            raise
                        kwargs.pop("timeout")
                        return self._provider.generate(prompt, model, **kwargs)
                if "timeout" not in kwargs:
                    raise
                kwargs.pop("timeout")
                return self._provider.generate(prompt, model, **kwargs)
        finally:
            self._coordinator.release_inference()


__all__ = [
    "BionicLifecycleAdapter",
    "CoordinatedModelProvider",
    "DEFAULT_MIN_FREE_VRAM_BYTES",
    "ExternalActivityCheck",
    "ExternalApplicationConflictError",
    "HardwareTelemetryCollector",
    "InstalledModelInfo",
    "InsufficientRAMError",
    "InsufficientVRAMError",
    "LifecycleCancelledError",
    "LifecycleTimeoutError",
    "ModelLifecycleBackend",
    "ModelLifecycleCoordinator",
    "ModelLifecycleError",
    "ModelLifecycleState",
    "ModelSwitchRecord",
    "ModelSwitchRequiredError",
    "ResourceSnapshot",
    "TelemetryCollector",
    "UnknownResidencyError",
    "UnloadVerificationError",
]
