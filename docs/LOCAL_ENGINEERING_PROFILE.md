# Jarvis 2.0 — Explicitly Selectable Local Engineering Inference Profile

**Status:** **Proposed / Implemented as Opt-In Profile** (production defaults remain unchanged pending explicit owner approval).

This document defines the portable, explicitly selectable local engineering inference profile validated during M10 (`qwen4b_local_engineering_profile()` in [jarvis_core/llamacpp.py](../jarvis_core/llamacpp.py)).

## 1. Profile Identity & Verified Provenance (**Confirmed**)

- **Profile ID:** `local-engineering-qwen4b-llamacpp`
- **Model ID:** `qwen3.5-4b` (`Qwen3.5-4B-Q4_K_M.gguf`, `2,707,513,696` bytes)
- **Verified Model SHA-256:** `25082A7DD3776CC3C741C6347D3BD04523F05796607B3FBC32FA3A25DFA1418C`
- **Verified Runtime:** Portable upstream `llama.cpp` `b12843` (`llama-server`, `win-cuda-12.4-x64`, commit `918fe468d`, MIT license)
- **Portability:** No machine-specific file paths are hardcoded in application defaults. The operator supplies the local GGUF path and preset file path explicitly at runtime.

## 2. Bounded Runtime & Resource Controls (**Implemented**)

| Setting | Value | Purpose |
|---|---|---|
| Resident models (`--models-max`) | `1` | Single-model residency; prevents RAM/VRAM exhaustion |
| Autoload (`--no-models-autoload`) | Disabled | Explicit load/unload only; no silent startup residency |
| Automatic escalation | Disabled | No automatic model switching |
| Automatic downloads / cloud inference | Disabled | Local-only, zero paid/cloud services |
| Context window (`ctx-size`) | `8192` | Optimal balance of multi-file context, VRAM (`3,192 MiB`), and latency (`3.95s`) |
| KV cache precision (`cache-type-k/v`) | `q8_0` | Saves ~98 MiB VRAM vs `f16` with identical accuracy |
| Flash attention (`flash-attn`) | `on` | Lower memory footprint and faster attention |
| Parallel slots (`parallel`) | `1` | Deterministic single-slot memory bound |
| Host prompt cache (`cache-ram`, `no-cache-prompt`) | `0` / `true` | Prevents progressive RAM growth across hundreds of calls |
| Context checkpoints (`ctx-checkpoints`) | `0` | Prevents unbounded SSM/checkpoint accumulation |
| Thinking / reasoning budget (`reasoning-budget`) | `0` | Prevents silent token inflation |
| Text-only (`no-mmproj`) | `true` | Omits vision projector to save RAM/VRAM |
| GPU offloading (`n-gpu-layers`) | `99` | Full supported GPU offloading |

## 3. Resource Admission & Output Budgets (**Implemented**)

- **Admission floors:** `min_free_ram_bytes = 2 GiB`, `min_free_vram_bytes = 4 GiB`, `max_external_vram_used_bytes = 1536 MiB`. Fails closed (`InsufficientRAMError` / `InsufficientVRAMError` / `ExternalApplicationConflictError`) when the host lacks headroom or when external GPU consumers are active.
- **Engineering output budgets:** `simple = 192`, `moderate = 640`, `complex = 1536`, `engineering_proposal = 2048`, `mission_plan = 1024`.
- **Safe failure & timeout bounds:** When `llama-server` or the model is unavailable, `LlamaServerClient` raises redacted `ProviderConnectionError` / `ProviderModelUnavailable` / `ProviderTimeout` without auto-starting processes or downloading weights. `MissionPlanningService` passes remaining cumulative deadline budgets via `timeout=` to timeout-capable providers (such as `LlamaServerClient`) and skips retries on legacy providers whose fixed timeout exceeds remaining time; socket-level timeouts bound network/read waits but do **not** provide an absolute OS-level wall-clock guarantee if a provider or server thread stalls outside socket I/O.

## 4. Explicit Startup, Usage, and Shutdown (**Confirmed**)

```python
from jarvis_core.llamacpp import (
    LlamaServerClient,
    LlamaServerLifecycleAdapter,
    qwen4b_local_engineering_profile,
)

profile = qwen4b_local_engineering_profile()
ini_text = profile.render_models_preset_ini("<OPERATOR_SUPPLIED_GGUF_PATH>")
args = profile.server_args("<OPERATOR_SUPPLIED_PRESET_INI_PATH>", host="127.0.0.1", port=1236)
# Operator starts `llama-server` explicitly with `args`, loads via LlamaServerLifecycleAdapter.load_model("qwen3.5-4b"),
# and shuts down via LlamaServerLifecycleAdapter.unload_model("qwen3.5-4b") + process termination.
```

## 5. Compatibility & Security Boundaries (**Confirmed**)

- **Bionic & Bonsai compatibility:** Existing LM Studio Bionic adapter (`jarvis_core/lmstudio.py`), Ollama adapter (`jarvis_core/ollama.py`), and installed Bonsai models remain untouched and selectable.
- **Execution gate preserved:** Normal production code execution remains disabled (`HTTP 423 real_execution_disabled`).
