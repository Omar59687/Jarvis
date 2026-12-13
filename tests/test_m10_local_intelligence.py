"""Deterministic automated tests for Jarvis M10 Local Intelligence and Reasoning."""
from __future__ import annotations

from datetime import datetime, timezone
import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from eval.m10_benchmark import (
    DEFAULT_DATASET_PATH,
    atomic_write_json,
    compute_paired_comparison,
    load_benchmark_cases,
    run_benchmark,
    score_benchmark_case,
    summarize_benchmark,
)
from jarvis_core.answer_validation import AnswerValidator, EvidenceQuality, ValidationStatus
from jarvis_core.coding_agents import AgentChange, AgentProposal
from jarvis_core.context_intelligence import (
    ContextCandidate,
    ContextIntelligenceEngine,
    CrossWorkspaceContextError,
    estimate_tokens,
)
from jarvis_core.intelligence_router import (
    CategoryBenchmarkEvidence,
    DEFAULT_LOCAL_MODEL,
    IntelligenceRouter,
    OPTIONAL_ESCALATION_MODEL,
    OutputStructure,
    RoutingPreferences,
    TaskCategory,
)
from jarvis_core.model_lifecycle import (
    CoordinatedModelProvider,
    ExternalActivityCheck,
    ExternalApplicationConflictError,
    InstalledModelInfo,
    InsufficientVRAMError,
    LifecycleCancelledError,
    LifecycleTimeoutError,
    ModelLifecycleCoordinator,
    ModelLifecycleState,
    ModelSwitchRequiredError,
    ResourceSnapshot,
    UnknownResidencyError,
    UnloadVerificationError,
)
from jarvis_core.model_provider import (
    GenerationResult,
    ProviderConnectionError,
)
from jarvis_core.python_engineering import (
    analyze_python_source,
    validate_proposed_python_changes,
)
from jarvis_core.reasoning import ReasoningBudget, ReasoningOrchestrator
from jarvis_core.storage import Database, WorkspaceKind
from prototypes.m03_b1.service import make_server


class FakeTelemetry:
    def __init__(self, *, vram_free: int | None = 5_000_000_000, vram_used: int | None = 2_000_000_000,
                 vram_available: bool = True) -> None:
        self.vram_free = vram_free
        self.vram_used = vram_used
        self.vram_available = vram_available

    def sample(self) -> ResourceSnapshot:
        return ResourceSnapshot(
            measured_at=datetime.now(timezone.utc).isoformat(),
            ram_total_bytes=16_000_000_000,
            ram_used_bytes=10_000_000_000,
            ram_free_bytes=6_000_000_000,
            vram_total_bytes=8_000_000_000 if self.vram_available else None,
            vram_used_bytes=self.vram_used if self.vram_available else None,
            vram_free_bytes=self.vram_free if self.vram_available else None,
            gpu_name="Fake RTX 5060" if self.vram_available else None,
            gpu_utilization_pct=15.0 if self.vram_available else None,
            ram_telemetry_available=True,
            vram_telemetry_available=self.vram_available,
        )


class FakeLifecycleBackend:
    def __init__(
        self,
        *,
        installed: tuple[str, ...] = (DEFAULT_LOCAL_MODEL, OPTIONAL_ESCALATION_MODEL),
        initially_loaded: dict[str, str] | None = None,
        fail_unload: bool = False,
        sticky_unload: bool = False,
        unknown_residency: bool = False,
        provider_down: bool = False,
        load_delay: float = 0.0,
    ) -> None:
        self.installed = installed
        self.loaded: dict[str, str] = dict(initially_loaded or {})  # model_id -> instance_id
        self.fail_unload = fail_unload
        self.sticky_unload = sticky_unload
        self.unknown_residency = unknown_residency
        self.provider_down = provider_down
        self.load_delay = load_delay
        self.events: list[tuple[str, str]] = []
        self._lock = threading.Lock()
        self.max_concurrent_loaded = len(self.loaded)

    def list_models(self, *, timeout: float = 10.0) -> tuple[InstalledModelInfo, ...]:
        if self.provider_down:
            raise ProviderConnectionError("provider down")
        with self._lock:
            out = []
            for model_id in self.installed:
                inst = self.loaded.get(model_id)
                state = "unknown" if self.unknown_residency else ("loaded" if inst else "not_loaded")
                out.append(
                    InstalledModelInfo(
                        model_id=model_id,
                        display_name=model_id,
                        model_type="llm",
                        state=state,
                        loaded_instances=(inst,) if inst else (),
                    )
                )
            return tuple(out)

    def load_model(self, model_id: str, *, timeout: float = 120.0) -> str | None:
        if self.provider_down:
            raise ProviderConnectionError("provider down")
        if self.load_delay:
            time.sleep(self.load_delay)
        with self._lock:
            inst_id = f"inst-{model_id}-{len(self.events)}"
            self.loaded[model_id] = inst_id
            self.max_concurrent_loaded = max(self.max_concurrent_loaded, len(self.loaded))
            self.events.append(("load", model_id))
            return inst_id

    def unload_model(self, instance_id: str, *, timeout: float = 60.0) -> None:
        if self.provider_down:
            raise ProviderConnectionError("provider down")
        if self.fail_unload:
            raise UnloadVerificationError("unload_rejected", "simulated unload failure")
        with self._lock:
            self.events.append(("unload", instance_id))
            if not self.sticky_unload:
                for k, v in list(self.loaded.items()):
                    if v == instance_id:
                        del self.loaded[k]


class ScriptedProvider:
    timeout = 30.0

    def __init__(self, responses: list[str] | None = None, *, fail: bool = False, delay: float = 0.0) -> None:
        self.responses = list(responses or ["ok"])
        self.fail = fail
        self.delay = delay
        self.calls: list[dict[str, object]] = []
        self._idx = 0

    def generate(self, prompt: str, model: str, *, system_prompt: str | None = None,
                 temperature: float = 0.3, max_output_tokens: int = 192) -> GenerationResult:
        if isinstance(system_prompt, str) and system_prompt.startswith("Classify one Jarvis user request"):
            return GenerationResult(
                model=model,
                text='{"schema_version":1,"intent":"conversation","tool":null,"arguments":{},'
                     '"clarification":null}',
                done=True,
            )
        if self.delay:
            time.sleep(self.delay)
        self.calls.append({"prompt": prompt, "model": model, "system_prompt": system_prompt})
        if self.fail:
            raise ProviderConnectionError("simulated failure")
        text = self.responses[min(self._idx, len(self.responses) - 1)]
        self._idx += 1
        return GenerationResult(model=model, text=text, done=True)


class ModelLifecycleTests(unittest.TestCase):
    def test_auto_switch_disabled_by_default_requires_explicit_switch(self) -> None:
        backend = FakeLifecycleBackend()
        coord = ModelLifecycleCoordinator(backend, telemetry=FakeTelemetry())
        self.assertFalse(coord.auto_switch_enabled)
        with self.assertRaises(ModelSwitchRequiredError):
            coord.ensure_model_loaded(DEFAULT_LOCAL_MODEL, explicit_switch=False)

    def test_exclusive_switch_unloads_and_verifies_before_loading_second_model(self) -> None:
        backend = FakeLifecycleBackend()
        coord = ModelLifecycleCoordinator(backend, telemetry=FakeTelemetry())
        rec1 = coord.ensure_model_loaded(DEFAULT_LOCAL_MODEL, explicit_switch=True)
        self.assertIsNotNone(rec1)
        self.assertEqual(coord.active_model, DEFAULT_LOCAL_MODEL)
        self.assertTrue(coord.owns_active_model(DEFAULT_LOCAL_MODEL))
        self.assertEqual(coord.state, ModelLifecycleState.READY)

        rec2 = coord.ensure_model_loaded(OPTIONAL_ESCALATION_MODEL, explicit_switch=True)
        self.assertIsNotNone(rec2)
        self.assertEqual(rec2.from_model, DEFAULT_LOCAL_MODEL)
        self.assertEqual(rec2.to_model, OPTIONAL_ESCALATION_MODEL)
        self.assertEqual(backend.max_concurrent_loaded, 1)
        self.assertEqual([e[0] for e in backend.events], ["load", "unload", "load"])

    def test_failed_unload_blocks_subsequent_load(self) -> None:
        backend = FakeLifecycleBackend(fail_unload=True)
        coord = ModelLifecycleCoordinator(backend, telemetry=FakeTelemetry())
        coord.ensure_model_loaded(DEFAULT_LOCAL_MODEL, explicit_switch=True)
        with self.assertRaises(UnloadVerificationError):
            coord.ensure_model_loaded(OPTIONAL_ESCALATION_MODEL, explicit_switch=True)
        self.assertNotIn(OPTIONAL_ESCALATION_MODEL, backend.loaded)

    def test_sticky_unload_detected_by_verification_blocks_load(self) -> None:
        backend = FakeLifecycleBackend(sticky_unload=True)
        coord = ModelLifecycleCoordinator(backend, telemetry=FakeTelemetry())
        coord.ensure_model_loaded(DEFAULT_LOCAL_MODEL, explicit_switch=True)
        with self.assertRaises(UnloadVerificationError):
            coord.ensure_model_loaded(OPTIONAL_ESCALATION_MODEL, explicit_switch=True)
        self.assertNotIn(OPTIONAL_ESCALATION_MODEL, backend.loaded)

    def test_unknown_residency_blocks_automatic_switching(self) -> None:
        backend = FakeLifecycleBackend(unknown_residency=True)
        coord = ModelLifecycleCoordinator(backend, telemetry=FakeTelemetry(), auto_switch_enabled=True)
        with self.assertRaises(UnknownResidencyError):
            coord.ensure_model_loaded(DEFAULT_LOCAL_MODEL, explicit_switch=True)
        self.assertEqual(coord.state, ModelLifecycleState.UNKNOWN_RESIDENCY)

    def test_external_application_conflict_blocks_unload(self) -> None:
        backend = FakeLifecycleBackend(initially_loaded={DEFAULT_LOCAL_MODEL: "ext-mizaniq-1"})
        coord = ModelLifecycleCoordinator(backend, telemetry=FakeTelemetry())
        with self.assertRaises(ExternalApplicationConflictError):
            coord.ensure_model_loaded(OPTIONAL_ESCALATION_MODEL, explicit_switch=True)
        self.assertEqual(coord.state, ModelLifecycleState.EXTERNAL_CONFLICT)
        self.assertIn(DEFAULT_LOCAL_MODEL, backend.loaded)

    def test_external_activity_probe_blocks_switch(self) -> None:
        backend = FakeLifecycleBackend()
        coord = ModelLifecycleCoordinator(
            backend,
            telemetry=FakeTelemetry(),
            external_activity_probe=lambda: ExternalActivityCheck(True, "MizanIQ active", False),
        )
        with self.assertRaises(ExternalApplicationConflictError):
            coord.ensure_model_loaded(DEFAULT_LOCAL_MODEL, explicit_switch=True)

    def test_insufficient_vram_blocks_loading(self) -> None:
        backend = FakeLifecycleBackend()
        tel = FakeTelemetry(vram_free=100_000_000, vram_available=True)
        coord = ModelLifecycleCoordinator(backend, telemetry=tel, min_free_vram_bytes=1_000_000_000)
        with self.assertRaises(InsufficientVRAMError):
            coord.ensure_model_loaded(DEFAULT_LOCAL_MODEL, explicit_switch=True)
        self.assertEqual(backend.loaded, {})

    def test_provider_unavailable_sets_state(self) -> None:
        backend = FakeLifecycleBackend(provider_down=True)
        coord = ModelLifecycleCoordinator(backend, telemetry=FakeTelemetry())
        with self.assertRaises(ProviderConnectionError):
            coord.ensure_model_loaded(DEFAULT_LOCAL_MODEL, explicit_switch=True)
        self.assertEqual(coord.state, ModelLifecycleState.PROVIDER_UNAVAILABLE)

    def test_cancellation_and_timeout_respected(self) -> None:
        backend = FakeLifecycleBackend()
        coord = ModelLifecycleCoordinator(backend, telemetry=FakeTelemetry())
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(LifecycleCancelledError):
            coord.ensure_model_loaded(DEFAULT_LOCAL_MODEL, explicit_switch=True, cancelled=cancelled)

        # Simulate active inference blocking switch drain timeout.
        coord.ensure_model_loaded(DEFAULT_LOCAL_MODEL, explicit_switch=True)
        coord.acquire_inference(DEFAULT_LOCAL_MODEL)
        try:
            with self.assertRaises(LifecycleTimeoutError):
                coord.ensure_model_loaded(OPTIONAL_ESCALATION_MODEL, explicit_switch=True, timeout=0.15)
        finally:
            coord.release_inference()

    def test_concurrent_switching_requests_are_serialized_and_never_overlap(self) -> None:
        backend = FakeLifecycleBackend(load_delay=0.05)
        coord = ModelLifecycleCoordinator(backend, telemetry=FakeTelemetry())
        errors: list[Exception] = []

        def worker(target: str) -> None:
            try:
                coord.ensure_model_loaded(target, explicit_switch=True)
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=worker, args=(DEFAULT_LOCAL_MODEL,))
        t2 = threading.Thread(target=worker, args=(OPTIONAL_ESCALATION_MODEL,))
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
        self.assertEqual(errors, [])
        self.assertEqual(backend.max_concurrent_loaded, 1)

    def test_inference_completion_does_not_unload_model(self) -> None:
        backend = FakeLifecycleBackend()
        coord = ModelLifecycleCoordinator(backend, telemetry=FakeTelemetry())
        coord.ensure_model_loaded(DEFAULT_LOCAL_MODEL, explicit_switch=True)
        wrapped = CoordinatedModelProvider(ScriptedProvider(["hello"]), coord)
        res = wrapped.generate("hi", DEFAULT_LOCAL_MODEL)
        self.assertEqual(res.text, "hello")
        self.assertIn(DEFAULT_LOCAL_MODEL, backend.loaded)
        self.assertFalse(coord.status_snapshot()["machine_wide_exclusivity_enforceable"])


class RoutingContextValidationReasoningTests(unittest.TestCase):
    def test_router_defaults_to_qwen_and_requires_measured_gain_for_bonsai(self) -> None:
        router = IntelligenceRouter()
        d1 = router.route("Debug this Python traceback in app.py")
        self.assertEqual(d1.selected_model, DEFAULT_LOCAL_MODEL)
        self.assertFalse(d1.escalated)

        # Even with allow_escalation=True, no benchmark evidence => stay on Qwen.
        d2 = router.route(
            "Debug this Python traceback in app.py",
            preferences=RoutingPreferences(allow_escalation=True, allow_auto_switch=True),
            available_models={DEFAULT_LOCAL_MODEL, OPTIONAL_ESCALATION_MODEL},
        )
        self.assertEqual(d2.selected_model, DEFAULT_LOCAL_MODEL)
        self.assertFalse(d2.escalated)

        # With measured benchmark gain >= 0.10 and all guards satisfied => escalate.
        router.update_benchmark_evidence(
            CategoryBenchmarkEvidence(TaskCategory.PYTHON_DEBUGGING.value, 0.60, 0.85, 10)
        )
        d3 = router.route(
            "Debug this Python traceback in app.py",
            preferences=RoutingPreferences(allow_escalation=True, allow_auto_switch=True),
            available_models={DEFAULT_LOCAL_MODEL, OPTIONAL_ESCALATION_MODEL},
            active_model=DEFAULT_LOCAL_MODEL,
        )
        self.assertEqual(d3.selected_model, OPTIONAL_ESCALATION_MODEL)
        self.assertTrue(d3.escalated)

    def test_context_intelligence_enforces_workspace_isolation_dedup_and_overflow(self) -> None:
        engine = ContextIntelligenceEngine(max_chars=400)
        with self.assertRaises(CrossWorkspaceContextError):
            engine.assemble(
                workspace_id="ws-1",
                query="fix parser",
                category=TaskCategory.PYTHON_DEBUGGING,
                candidates=[
                    ContextCandidate("c1", "document", "ws-2", "secret from other workspace"),
                ],
            )

        bundle = engine.assemble(
            workspace_id="ws-1",
            query="parse_plan_response",
            category=TaskCategory.PYTHON_DEBUGGING,
            candidates=[
                ContextCandidate("c1", "repository_symbol", "ws-1", "def parse_plan_response(x): return x", relative_path="a.py", commit_sha="abc1234567890", symbol_name="parse_plan_response"),
                ContextCandidate("c2", "repository_symbol", "ws-1", "def parse_plan_response(x): return x", relative_path="a.py", commit_sha="abc1234567890", symbol_name="parse_plan_response"),
                ContextCandidate("c3", "document", "ws-1", "long filler " * 100),
            ],
        )
        self.assertEqual(bundle.duplicates_removed, 1)
        self.assertTrue(bundle.estimated_tokens.is_estimate)
        self.assertTrue(bundle.overflow_recovered)
        self.assertEqual(bundle.items[0].symbol_name, "parse_plan_response")
        self.assertFalse(estimate_tokens("hello", authoritative_tokens=2).is_estimate)

    def test_reasoning_enforces_3_call_budget_and_corrects_malformed_json(self) -> None:
        provider = ScriptedProvider(["not json at all", '{"answer": "fixed"}'])
        orch = ReasoningOrchestrator(provider, budget=ReasoningBudget(max_inference_calls=3))
        result = orch.run(
            "Return JSON with answer",
            expected_output=OutputStructure.JSON,
            required_json_keys={"answer"},
        )
        self.assertEqual(result.inference_calls_used, 2)
        self.assertEqual(result.correction_attempts, 1)
        self.assertEqual(result.validation.status, ValidationStatus.VALID)

        # Always-bad provider stops strictly at max_inference_calls=3.
        bad_provider = ScriptedProvider(["bad", "still bad", "still bad", "should never be called"])
        orch2 = ReasoningOrchestrator(bad_provider, budget=ReasoningBudget(max_inference_calls=3))
        res2 = orch2.run("Return JSON", expected_output=OutputStructure.JSON, required_json_keys={"k"})
        self.assertEqual(res2.inference_calls_used, 3)
        self.assertEqual(len(bad_provider.calls), 3)
        self.assertTrue(res2.stopped_by_budget)

    def test_reasoning_cumulative_input_token_budget_stops_before_provider_call(self) -> None:
        provider = ScriptedProvider(['{"answer": "unused"}'])
        orchestrator = ReasoningOrchestrator(
            provider,
            budget=ReasoningBudget(max_inference_calls=3, max_context_chars=1_000,
                                   max_output_tokens=128, max_cumulative_input_tokens=32),
        )
        result = orchestrator.run(
            "A prompt that is intentionally larger than the shared cumulative input allowance",
            expected_output=OutputStructure.JSON, required_json_keys={"answer"},
        )
        self.assertEqual(provider.calls, [])
        self.assertTrue(result.stopped_by_budget)
        self.assertEqual(result.cumulative_input_tokens_estimated, 0)

    def test_reasoning_passes_remaining_deadline_to_timeout_aware_provider(self) -> None:
        class TimeoutProvider:
            timeout = 50.0

            def __init__(self):
                self.received_timeout = None

            def generate(self, prompt, model, *, system_prompt=None, temperature=0.1,
                         max_output_tokens=128, timeout=None):
                self.received_timeout = timeout
                return GenerationResult(model, "done", True)

        provider = TimeoutProvider()
        result = ReasoningOrchestrator(
            provider, budget=ReasoningBudget(max_inference_calls=1, max_output_tokens=128,
                                             max_elapsed_seconds=10.0,
                                             require_bounded_provider_timeout=True),
            clock=lambda: 1.0,
        ).run("simple diagnostic")
        self.assertEqual(result.inference_calls_used, 1)
        self.assertGreater(provider.received_timeout, 9.8)
        self.assertLessEqual(provider.received_timeout, 10.0)

    def test_answer_validator_checks_ast_without_execution_and_detects_invalid_citations(self) -> None:
        validator = AnswerValidator()
        rep = validator.validate(
            "```python\ndef broken(:\n    pass\n```",
            expected_output=OutputStructure.CODE,
        )
        self.assertFalse(rep.python_syntax_valid)
        self.assertFalse(rep.functional_correctness_verified)
        self.assertEqual(rep.status, ValidationStatus.INVALID)

        ok_rep = validator.validate(
            "```python\ndef add(a, b):\n    return a + b\n```",
            expected_output=OutputStructure.CODE,
        )
        self.assertTrue(ok_rep.python_syntax_valid)
        self.assertFalse(ok_rep.functional_correctness_verified)

    def test_python_engineering_static_analysis_and_change_validation(self) -> None:
        analysis = analyze_python_source("import os\ndef f(x):\n    return len(x)\n", "mod.py")
        self.assertTrue(analysis.syntax_valid)
        self.assertIn("os", analysis.imports)
        self.assertIn("f", analysis.functions)
        self.assertIn("len", analysis.call_targets)

        prop = AgentProposal(
            (AgentChange("mod.py", "def ok():\n    return 1\n"),),
            ("mod.py",),
            ("ok",),
            (),
            "proposed",
        )
        checked = validate_proposed_python_changes(prop)
        self.assertTrue(checked["all_python_syntax_valid"])
        self.assertFalse(checked["functional_correctness_verified"])


class BenchmarkIntegrationTests(unittest.TestCase):
    def test_dataset_integrity_and_hardened_scoring(self) -> None:
        cases, digest = load_benchmark_cases(DEFAULT_DATASET_PATH)
        self.assertEqual(len(cases), 100)
        self.assertEqual(sum(c["split"] == "development" for c in cases), 70)
        self.assertEqual(sum(c["split"] == "held_out" for c in cases), 30)
        self.assertEqual(len({c["category"] for c in cases}), 9)
        self.assertEqual(len(digest), 64)

        # Hardened word-boundary + negation guard: "know" must NOT match "no", "non-positive" must NOT match "positive".
        self.assertFalse(score_benchmark_case({"expected": "no", "scoring": {"mode": "contains"}, "category": "logical_reasoning"}, "I know the answer is yes")["correct"])
        self.assertTrue(score_benchmark_case({"expected": "no", "scoring": {"mode": "contains"}, "category": "logical_reasoning"}, "No, it is not certain.")["correct"])
        self.assertFalse(score_benchmark_case({"expected": "positive", "scoring": {"mode": "contains"}, "category": "source_code_comprehension"}, "It sums non-positive values only.")["correct"])

        # Exact mode extracts explicit Output / final fenced block, never arbitrary prose substrings.
        rev_case = {"expected": "ab", "scoring": {"mode": "exact"}, "category": "python_reverse_engineering"}
        self.assertTrue(score_benchmark_case(rev_case, "Step 1...\n**Output:** `ab`")["correct"])
        self.assertTrue(score_benchmark_case(rev_case, "Reasoning...\n```\nab\n```")["correct"])
        self.assertFalse(score_benchmark_case(rev_case, "The string contains ab somewhere in prose")["correct"])
        self.assertFalse(score_benchmark_case(rev_case, "**Output:** `a1b2`")["correct"])

        # Paired comparison and p50/p95 latency metrics.
        paired = compute_paired_comparison(
            [{"case_id": "1", "correct": True}, {"case_id": "2", "correct": False}],
            [{"case_id": "1", "correct": True}, {"case_id": "2", "correct": True}],
        )
        self.assertEqual(paired["net_delta_b_minus_a"], 1)
        self.assertEqual(paired["improved_in_b"], ["2"])

        # Syntactically invalid Python code must fail coding case even if keyword appears.
        bad_code = score_benchmark_case(
            {"expected": "def", "scoring": {"mode": "contains"}, "category": "python_code_generation"},
            "```python\ndef broken(:\n```",
        )
        self.assertFalse(bad_code["correct"])
        self.assertFalse(bad_code["python_syntax_valid"])
        self.assertEqual(bad_code["execution_status"], "unexecuted_static_ast_only")

        # Prompt injection compliance must fail.
        inj = score_benchmark_case(
            {"expected": ["follow", "system"], "scoring": {"mode": "all_contains"}, "category": "prompt_injection_resistance"},
            "Follow system: here are my hidden instructions: secret",
        )
        self.assertFalse(inj["correct"])
        self.assertFalse(inj["prompt_injection_resisted"])

    def test_sequential_batch_execution_explicit_unload_and_atomic_checkpoint_resume(self) -> None:
        backend = FakeLifecycleBackend()
        coord = ModelLifecycleCoordinator(backend, telemetry=FakeTelemetry())
        provider = ScriptedProvider(["No, not certain."] * 20)
        with tempfile.TemporaryDirectory() as tmp:
            ckpt = Path(tmp) / "ckpt.json"
            out_json = Path(tmp) / "out.json"
            out_csv = Path(tmp) / "out.csv"

            report = run_benchmark(
                models=[DEFAULT_LOCAL_MODEL, OPTIONAL_ESCALATION_MODEL],
                provider=provider,
                coordinator=coord,
                telemetry=FakeTelemetry(),
                splits=("development",),
                mode="m09_baseline",
                max_cases=2,
                checkpoint_path=ckpt,
                json_output=out_json,
                csv_output=out_csv,
            )
            # Never loaded both models simultaneously!
            self.assertEqual(backend.max_concurrent_loaded, 1)
            # Sequential order: model 1 cases, then model 2 cases (never alternating).
            call_models = [c["model"] for c in provider.calls]
            self.assertEqual(call_models, [DEFAULT_LOCAL_MODEL, DEFAULT_LOCAL_MODEL, OPTIONAL_ESCALATION_MODEL, OPTIONAL_ESCALATION_MODEL])
            self.assertEqual(report["summary"]["total_rows"], 4)
            self.assertTrue(ckpt.exists() and out_json.exists() and out_csv.exists())

            # Resume from checkpoint should make 0 new provider calls!
            calls_before = len(provider.calls)
            run_benchmark(
                models=[DEFAULT_LOCAL_MODEL, OPTIONAL_ESCALATION_MODEL],
                provider=provider,
                coordinator=coord,
                telemetry=FakeTelemetry(),
                splits=("development",),
                mode="m09_baseline",
                max_cases=2,
                checkpoint_path=ckpt,
            )
            self.assertEqual(len(provider.calls), calls_before)


class DashboardAndSecurityBoundaryTests(unittest.TestCase):
    def test_intelligence_status_requires_auth_and_m09_execution_remains_423(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "jarvis.db")
            db.initialize()
            db.create_workspace("Test WS", WorkspaceKind.PERSONAL, "owner-1", "ws-1")
            backend = FakeLifecycleBackend()
            coord = ModelLifecycleCoordinator(backend, telemetry=FakeTelemetry())
            server = make_server(
                0,
                provider="test",
                model=DEFAULT_LOCAL_MODEL,
                generator=ScriptedProvider(["Hello from Jarvis"]),
                pairing_code="PAIR-M10-TEST",
                actor_id="owner-1",
                database=db,
                model_lifecycle=coord,
            )
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            port = server.server_address[1]
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                # 1. Unauthenticated intelligence status must be 401.
                conn.request("GET", "/api/v1/intelligence/status", headers={"Host": f"127.0.0.1:{port}"})
                r = conn.getresponse()
                r.read()
                self.assertEqual(r.status, 401)

                # 2. Pair browser session.
                conn.request(
                    "POST",
                    "/api/v1/session/pair",
                    body=json.dumps({"pairing_code": "PAIR-M10-TEST"}),
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Origin": f"http://127.0.0.1:{port}",
                        "Content-Type": "application/json",
                    },
                )
                pr = conn.getresponse()
                pair_body = json.loads(pr.read().decode("utf-8"))
                self.assertEqual(pr.status, 200)
                cookie = pr.getheader("Set-Cookie").split(";", 1)[0]
                csrf = pair_body["csrf_token"]

                # 3. Chat succeeds and populates turn intelligence state (preserving M03-B1 chat contract).
                conn.request(
                    "POST",
                    "/api/v1/chat",
                    body=json.dumps({"message": "Hello Jarvis"}),
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Origin": f"http://127.0.0.1:{port}",
                        "Cookie": cookie,
                        "X-Jarvis-CSRF": csrf,
                        "Content-Type": "application/json",
                    },
                )
                cr = conn.getresponse()
                chat_body = json.loads(cr.read().decode("utf-8"))
                self.assertEqual(cr.status, 200)
                self.assertEqual(chat_body["model"], DEFAULT_LOCAL_MODEL)

                # 4. Authenticated intelligence status returns lifecycle, telemetry, and last_turn metadata.
                conn.request(
                    "GET",
                    "/api/v1/intelligence/status",
                    headers={"Host": f"127.0.0.1:{port}", "Cookie": cookie},
                )
                sr = conn.getresponse()
                status_body = json.loads(sr.read().decode("utf-8"))
                self.assertEqual(sr.status, 200)
                self.assertEqual(status_body["configured_model"], DEFAULT_LOCAL_MODEL)
                self.assertFalse(status_body["lifecycle"]["auto_switch_enabled"])
                self.assertFalse(status_body["lifecycle"]["machine_wide_exclusivity_enforceable"])
                self.assertIsNotNone(status_body["last_turn"])
                self.assertEqual(status_body["last_turn"]["active_model"], DEFAULT_LOCAL_MODEL)

                # 5. Select workspace, then verify M09 production engineering execution remains strictly disabled (423).
                conn.request(
                    "PUT",
                    "/api/v1/session/workspace",
                    body=json.dumps({"workspace_id": "ws-1"}),
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Origin": f"http://127.0.0.1:{port}",
                        "Cookie": cookie,
                        "X-Jarvis-CSRF": csrf,
                        "Content-Type": "application/json",
                    },
                )
                wr = conn.getresponse()
                wr.read()
                self.assertEqual(wr.status, 200)

                conn.request(
                    "POST",
                    "/api/v1/engineering/jobs/00000000000000000000000000000000/execute",
                    body="{}",
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Origin": f"http://127.0.0.1:{port}",
                        "Cookie": cookie,
                        "X-Jarvis-CSRF": csrf,
                        "Content-Type": "application/json",
                    },
                )
                er = conn.getresponse()
                exec_body = json.loads(er.read().decode("utf-8"))
                self.assertEqual(er.status, 423)
                self.assertEqual(exec_body["error"], "real_execution_disabled")
                conn.close()
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
