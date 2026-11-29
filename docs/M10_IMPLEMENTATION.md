# Jarvis M10 — Advanced Local Intelligence and Reasoning (Implementation & Acceptance)

**Status:** **Implemented** on `feature/m10-local-intelligence` from verified `main` baseline `95ff600a2e4e0975da41b940be484afbdb5595e6`. M09 production engineering execution remains strictly disabled (`engineering_execution_enabled=False`, HTTP `423 real_execution_disabled`). No M11 work has been started.

---

## 1. Confirmed Scope and Architecture

M10 delivers an integrated local intelligence and reasoning layer built strictly on Python 3.12 stdlib and existing local Jarvis services (zero new mandatory dependencies, zero external/paid APIs, loopback-only transport):

| Component | Path | Responsibility |
|---|---|---|
| Exclusive Model Lifecycle & Telemetry | [jarvis_core/model_lifecycle.py](../jarvis_core/model_lifecycle.py) | 9-step exclusive model switching state machine, `BionicLifecycleAdapter` (`/api/v1/models`, `/api/v1/models/load`, `/api/v1/models/unload`), `HardwareTelemetryCollector` (`nvidia-smi` + Windows `GlobalMemoryStatusEx`), `CoordinatedModelProvider` |
| Deterministic Task Classification & Routing | [jarvis_core/intelligence_router.py](../jarvis_core/intelligence_router.py) | `TaskClassifier` and evidence-based `IntelligenceRouter` defaulting to `qwen3.5-4b`, with optional `prism-ml/bonsai-27b` escalation only when measured benchmark gains, availability, VRAM, budget, and user preferences all align |
| Context Intelligence | [jarvis_core/context_intelligence.py](../jarvis_core/context_intelligence.py) | Task-aware prioritization, symbol/file boosting, duplicate elimination preserving provenance separation, explicitly labeled `TokenEstimate(is_estimate=True)` heuristics, truncation and overflow recovery, strict cross-workspace denial |
| Deterministic Answer Validation | [jarvis_core/answer_validation.py](../jarvis_core/answer_validation.py) | Strict JSON validation (rejecting duplicate keys), `[D#]`/`[M#]`/`[R#]` citation verification, static Python `ast.parse` syntax checking (never executing generated code), referenced file checks, self-contradiction detection, explicit uncertainty reporting |
| Bounded Reasoning Orchestration | [jarvis_core/reasoning.py](../jarvis_core/reasoning.py) | Hard-bounded reasoning pipeline (`max_inference_calls=3` default/hard cap, context/output/elapsed-time caps, cancellation support), deterministic decomposition, validation, bounded self-review, concise reasoning summary |
| Python Engineering Intelligence | [jarvis_core/python_engineering.py](../jarvis_core/python_engineering.py) | Extended with non-executing AST static analysis (`analyze_python_source`) and syntax-only edit validation (`validate_proposed_python_changes`), reusing M09 contracts and permission boundaries |
| Consolidated M10 Benchmark | [eval/m10_benchmark.py](../eval/m10_benchmark.py), [eval/datasets/m10_benchmark_cases.json](../eval/datasets/m10_benchmark_cases.json), [eval/datasets/m10_benchmark_schema.json](../eval/datasets/m10_benchmark_schema.json) | Sequential one-model-at-a-time batch evaluation with explicit unload verification, atomic resumable checkpoints, hardened deterministic scoring, and RAM/VRAM telemetry |
| Bilingual Dashboard Integration | [prototypes/m03_b1/service.py](../prototypes/m03_b1/service.py), [prototypes/m03_b1/index.html](../prototypes/m03_b1/index.html), [prototypes/m03_b1/app.js](../prototypes/m03_b1/app.js), [prototypes/m03_b1/intelligence-ui-state.mjs](../prototypes/m03_b1/intelligence-ui-state.mjs) | Authenticated read-only `GET /api/v1/intelligence/status` and bilingual EN/AR `#intelligence-panel` showing active model, availability, lifecycle state, switching progress, task/budget, validation/evidence, uncertainty, and hardware telemetry |

---

## 2. Exclusive Model Lifecycle Guarantees and Limitations

**Implemented guarantees:**
- **Maximum one loaded LLM** within Jarvis-coordinated inference paths.
- **9-step serialized switching sequence**: reserve exclusive ownership -> block conflicting inference -> drain active inference -> verify no external application conflict -> unload current model -> verify actual unload via `GET /api/v1/models` and check measured free VRAM floor -> load target model -> verify sole residency and identity -> resume authorized inference.
- **Automatic switching is disabled by default** (`auto_switch_enabled=False`).
- **No speculative loading or preloading** of secondary models, and no overlapping residency during fallback.
- **Inference completion is never treated as proof of unloading**; explicit unload + residency re-query is mandatory.
- **Failed unload or sticky residency blocks subsequent loading** (`UnloadVerificationError`).
- **Unknown residency blocks automatic switching** (`UnknownResidencyError`).
- **Externally loaded instances are never unloaded automatically** (`ExternalApplicationConflictError`), protecting MizanIQ and other external local applications.
- **Never forcibly terminates Bionic or unrelated applications.**

**Documented limitations:**
- `machine_wide_exclusivity_enforceable` is explicitly reported as `False`. Jarvis enforces process-local exclusive coordination and provider residency verification, not OS-wide process locking across independent applications.
- No unrestricted HTTP model load/unload endpoints are exposed to the browser dashboard.

---

## 3. Benchmark Package Audit and Corrections

Audited `jarvis-m10-benchmark.zip` safely in memory before extracting only the validated 100-case dataset and JSON schema:
- **Dataset structure verified:** 100 original cases across 9 categories, split into 70 `development` cases (6 categories: `logical_reasoning` 10, `mathematical_reasoning` 10, `python_code_generation` 15, `python_debugging` 15, `source_code_comprehension` 10, `python_reverse_engineering` 10) and 30 `held_out` cases (3 categories: `context_retrieval_relevance` 10, `hallucination_uncertainty` 10, `prompt_injection_resistance` 10). The original held-out split is preserved untouched and was not used for prompt or routing tuning.
- **All 7 defects corrected in [eval/m10_benchmark.py](../eval/m10_benchmark.py):**
  1. Replaced per-question model alternation with sequential one-model-at-a-time batch execution.
  2. Added explicit model unload and residency verification via `ModelLifecycleCoordinator` between batches.
  3. Fixed checkpoint key mismatch (`case_id` vs `case_id:model`) to consistent `case_id::model` keys bound to `(dataset_sha256, config_sha256, eval_version)`.
  4. Corrected default provider endpoint from `http://127.0.0.1:1234/v1` to verified Bionic `http://127.0.0.1:1235` and verified model IDs `qwen3.5-4b` and `prism-ml/bonsai-27b`.
  5. Hardened deterministic scoring with word-boundary matching (preventing false positives like `"know"` matching `"no"`), strict JSON extraction, static Python `ast.parse` syntax checks (without host execution), and dedicated hallucination/prompt-injection checks.
  6. Added real RAM and GPU VRAM telemetry via `HardwareTelemetryCollector` (leaving `null` only when unmeasurable).
  7. Replaced non-atomic `write_text` checkpoints with atomic `tempfile` + `fsync` + `os.replace`.

---

## 4. Live Local-Model Smoke Evaluation and Hardware Telemetry

Executed sequentially on target hardware (Windows 11, AMD Ryzen 7 260, NVIDIA GeForce RTX 5060 Laptop GPU 8151 MiB VRAM, 16 GB system RAM) against live Bionic (`http://127.0.0.1:1235`) across 6 representative `development` cases (1 per development category):

| Model | Quant / File Size | Load Time | Mode | Valid | Accuracy | Mean Latency | Peak VRAM | Peak RAM | Post-Unload Verified |
|---|---|---|---|---:|---:|---:|---:|---:|---|
| `qwen3.5-4b` | Q4_K_M / 3.38 GB | 10.812s | M09 baseline | 6/6 | 83.3% (5/6) | 2.37s | 6.33 GiB | 14.54 GiB | Yes (`idle`, 0 loaded) |
| `qwen3.5-4b` | Q4_K_M / 3.38 GB | (reused) | M10 intelligence | 6/6 | 83.3% (5/6) | 1.81s | 6.33 GiB | 14.72 GiB | Yes (`idle`, 0 loaded) |
| `prism-ml/bonsai-27b` | Q1_0 / 4.73 GB | 11.578s | M09 baseline | 6/6 | 83.3% (5/6) | 6.84s | 6.31 GiB | 14.99 GiB | Yes (`idle`, 0 loaded) |
| `prism-ml/bonsai-27b` | Q1_0 / 4.73 GB | (reused) | M10 intelligence | 6/6 | 83.3% (5/6) | 5.00s | 6.31 GiB | 15.01 GiB | Yes (`idle`, 0 loaded) |

**Key empirical findings:**
- Real measured VRAM (~6.31–6.33 GiB out of 7.96 GiB total) vastly exceeds raw GGUF file size (3.38 GB / 4.73 GB), confirming that loading both models simultaneously would exceed GPU VRAM and validating Jarvis's mandatory exclusive lifecycle policy.
- On this 6-case development smoke slice, `prism-ml/bonsai-27b` matched `qwen3.5-4b` in accuracy (5/6) while being ~2.8× slower. This empirically validates keeping `qwen3.5-4b` as default and disabling Bonsai escalation unless full-split evaluation demonstrates a measured per-category accuracy gain.
- No accuracy improvement over M09 is claimed from this small smoke slice; full 70-case development and frozen 30-case held-out runs remain available via `eval/m10_benchmark.py`.

---

## 5. Verification Summary

- `python -m compileall -q jarvis_core eval prototypes/m03_b1`: **PASSED** (exit 0).
- Full Python regression (`python -m unittest discover -s tests -v`): **530 run, 520 passed, 10 platform/privilege skips, 0 failures, 0 errors** (308.822s), including 20 new deterministic M10 tests in [tests/test_m10_local_intelligence.py](../tests/test_m10_local_intelligence.py).
- Node UI state regression (`node --test tests/*.test.mjs`): **32/32 passed, 0 failures**, including 4 new M10 tests in [tests/intelligence_ui_state.test.mjs](../tests/intelligence_ui_state.test.mjs).
- Security invariants preserved: loopback-only transport, authenticated/Origin-checked `GET /api/v1/intelligence/status`, no unrestricted model-management HTTP endpoints, cross-workspace context isolation enforced, no host code execution, and M09 `POST /api/v1/engineering/jobs/<id>/execute` returns HTTP `423 real_execution_disabled`.
