"""Evaluation-only A/B/C/D runner for bounded M11 diagnostic experiments."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from eval.m11_experiment import (
    B_COMPACT_PROMPT_VERSION, BUDGET, STUDY_CONFIG, CompactDiagnosticDecision, LogicalAgentDispatcher,
    activate_skills, skill_provenance,
)
from eval.m11_study import StudyRecorder, sanitize
from jarvis_core.answer_validation import ValidationIssue
from jarvis_core.context_intelligence import ContextCandidate, ContextIntelligenceEngine
from jarvis_core.diagnostic_evidence import (
    DIAGNOSTIC_REQUIRED_JSON_KEYS, DIAGNOSTIC_SYSTEM_PROMPT,
    DiagnosticEvidenceSelector, DiagnosticReportValidator, DiagnosticSelection,
)
from jarvis_core.intelligence_router import (
    IntelligenceRouter, OutputStructure, RoutingPreferences, TaskCategory,
)
from jarvis_core.reasoning import ReasoningBudget, ReasoningOrchestrator


LLAMA_SERVER = Path(r"C:\AI Projects\tools\llama.cpp-b12843\llama-server.exe")
MODEL_PATH = Path(
    r"C:\Users\omar2\.lmstudio\models\lmstudio-community\Qwen3.5-4B-GGUF"
    r"\Qwen3.5-4B-Q4_K_M.gguf"
)
EXPECTED_MODEL_SHA256 = "25082A7DD3776CC3C741C6347D3BD04523F05796607B3FBC32FA3A25DFA1418C"
MIN_FREE_RAM_MIB = 4_630
LOCAL_RUNTIME_FLAGS = (
    "--model", str(MODEL_PATH),
    "--host", "127.0.0.1",
    "--ctx-size", "8192",
    "--cache-type-k", "q8_0",
    "--cache-type-v", "q8_0",
    "--parallel", "1",
    "--flash-attn", "on",
    "--no-cache-prompt",
    "--cache-ram", "0",
    "--ctx-checkpoints", "0",
    "--reasoning-budget", "0",
    "--models-max", "1",
    "--no-models-autoload",
    "--no-mmproj",
    "--no-ui",
    "--no-cors-credentials",
    "--cors-origins", "localhost",
    "--offline",
)


def verify_local_model(path: Path = MODEL_PATH) -> str:
    if not path.is_file():
        raise FileNotFoundError("the approved local Qwen model is unavailable")
    hasher = hashlib.sha256()
    with path.open("rb") as model_file:
        while block := model_file.read(1024 * 1024):
            hasher.update(block)
    digest = hasher.hexdigest().upper()
    if digest != EXPECTED_MODEL_SHA256:
        raise ValueError("the approved local Qwen model SHA-256 does not match")
    return digest


@dataclass(frozen=True)
class ResourceSnapshot:
    free_ram_mib: int
    runtime_floor_mib: int
    competing_inference_active: bool
    model_sha256: str
    free_vram_mib: int | None = None
    model_loaded: bool = False
    active_model: str | None = None
    resident_model_count: int = 0


class StudyResourceGate:
    """Fail-closed admission predicate; it never stops or changes other apps."""

    def preload_allowed(self, snapshot: ResourceSnapshot | Mapping[str, Any]) -> bool:
        values = asdict(snapshot) if isinstance(snapshot, ResourceSnapshot) else snapshot
        try:
            return (
                type(values.get("free_ram_mib")) is int
                and values["free_ram_mib"] >= MIN_FREE_RAM_MIB
                and type(values.get("runtime_floor_mib")) is int
                and values["runtime_floor_mib"] >= 2_048
                and values.get("competing_inference_active") is False
                and str(values.get("model_sha256", "")).upper() == EXPECTED_MODEL_SHA256
            )
        except (AttributeError, TypeError):
            return False

    def __call__(self, snapshot: ResourceSnapshot | Mapping[str, Any], *,
                 expected_model: str | None = None) -> bool:
        values = asdict(snapshot) if isinstance(snapshot, ResourceSnapshot) else snapshot
        try:
            return (
                type(values.get("free_ram_mib")) is int
                and values["free_ram_mib"] >= 2_048
                and type(values.get("runtime_floor_mib")) is int
                and values["runtime_floor_mib"] >= 2_048
                and values.get("competing_inference_active") is False
                and str(values.get("model_sha256", "")).upper() == EXPECTED_MODEL_SHA256
                and values.get("model_loaded") is True
                and isinstance(values.get("active_model"), str)
                and bool(values["active_model"])
                and (expected_model is None or values.get("active_model") == expected_model)
                and values.get("resident_model_count") == 1
            )
        except (AttributeError, TypeError):
            return False


def _context_candidates(selection: DiagnosticSelection, workspace_id: str) -> tuple[ContextCandidate, ...]:
    return tuple(ContextCandidate(
        item_id=component.component_id,
        source_type=component.component_type,
        workspace_id=workspace_id,
        content=component.content,
        relative_path=component.source_path,
        start_line=component.start_line,
        end_line=component.end_line,
        source_sha256=component.content_sha256,
        base_score=component.priority,
        source_namespace="github",
        source_revision=component.source_revision,
        source_identifier=component.source_identifier,
    ) for component in selection.components)


def _error_result(code: str) -> dict[str, Any]:
    return {"status": "not_run", "failure_category": code, "cause_candidate_index": None}


class M11StudyRunner:
    """Run one already-frozen case using the same provider and budget per variant."""

    VARIANTS = frozenset({"A", "B", "C", "D"})
    PROMPT_SET_VERSION = "m11-abcd-2026-11-30-v1"

    def __init__(self, provider: Any, model: str, model_sha256: str, *,
                 recorder: StudyRecorder, resource_snapshot: Callable[[], Mapping[str, Any]],
                 admission: Callable[[Mapping[str, Any]], bool],
                 coordinator: Any = None,
                 context_engine: ContextIntelligenceEngine | None = None,
                 router: IntelligenceRouter | None = None,
                 runtime_flags: Sequence[str] = LOCAL_RUNTIME_FLAGS,
                 runtime_profile: str | None = None,
                 system_prompt_a: str | None = None,
                 baseline_provenance: Mapping[str, str] | None = None) -> None:
        self.provider = provider
        self.model = model
        self.model_sha256 = model_sha256.upper()
        self.recorder = recorder
        self.resource_snapshot = resource_snapshot
        self.admission = admission
        self.coordinator = coordinator
        self.runtime_flags = tuple(runtime_flags)
        self.runtime_profile = runtime_profile
        self.system_prompt_a = system_prompt_a or DIAGNOSTIC_SYSTEM_PROMPT
        self.baseline_provenance = dict(baseline_provenance or {})
        self.context_engine = context_engine or ContextIntelligenceEngine(
            max_chars=STUDY_CONFIG["max_context_chars"], output_reserve_tokens=256
        )
        self.router = router or IntelligenceRouter(default_model=model)
        self.resource_gate = StudyResourceGate()
        self.routing_preferences = RoutingPreferences(
            preferred_model=model, allow_escalation=False, allow_auto_switch=False,
        )

    @classmethod
    def configuration_for_variant(cls, variant: str, model: str, model_sha256: str,
                                  skills: Sequence[Any], *,
                                  runtime_flags: Sequence[str] = LOCAL_RUNTIME_FLAGS,
                                  runtime_profile: str | None = None,
                                  system_prompt_a: str | None = None,
                                  baseline_provenance: Mapping[str, str] | None = None
                                  ) -> dict[str, Any]:
        if variant not in cls.VARIANTS:
            raise ValueError("unknown M11 study configuration")
        prompt_text = (
            (system_prompt_a or DIAGNOSTIC_SYSTEM_PROMPT) if variant == "A"
            else B_COMPACT_PROMPT_VERSION if variant == "B"
            else "compact-decision-v1" if variant == "C"
            else "sequential-role-dispatch-v1"
        )
        configuration = {
            "study_version": 1,
            "variant": variant,
            "model": model,
            "model_sha256": model_sha256.upper(),
            "runtime": "llama.cpp b12843",
            "runtime_flags": list(runtime_flags),
            "temperature": 0.1,
            "study_budget": STUDY_CONFIG,
            "prompt_set_version": cls.PROMPT_SET_VERSION,
            "prompt_template_sha256": hashlib.sha256(prompt_text.encode("utf-8")).hexdigest(),
            "skills": skill_provenance(skills),
        }
        if runtime_profile is not None:
            configuration["runtime_profile"] = runtime_profile
        if variant == "A" and baseline_provenance:
            configuration["baseline_provenance"] = dict(baseline_provenance)
        return configuration

    def run_case(self, variant: str, case_id: str, task: str, selection: DiagnosticSelection, *,
                 workspace_id: str, identities: Mapping[str, Any],
                 evidence: Any, cancelled: Any = None) -> dict[str, Any]:
        if variant not in self.VARIANTS:
            raise ValueError("unknown M11 study configuration")
        if self.model_sha256 != EXPECTED_MODEL_SHA256:
            raise ValueError("study model digest does not match the approved model")
        skills = activate_skills(task) if variant in {"C", "D"} else ()
        candidates = _context_candidates(selection, workspace_id)
        pre_bundle = self.context_engine.assemble(
            workspace_id=workspace_id, query=task,
            category=TaskCategory.PYTHON_DEBUGGING, candidates=candidates,
        )
        decision = CompactDiagnosticDecision(selection, pre_bundle)
        configuration = self.configuration_for_variant(
            variant, self.model, self.model_sha256, skills,
            runtime_flags=self.runtime_flags,
            runtime_profile=self.runtime_profile,
            system_prompt_a=self.system_prompt_a,
            baseline_provenance=self.baseline_provenance,
        )
        if self.recorder.configuration != sanitize(configuration):
            raise ValueError(
                "study recorder must be initialized with this exact variant/model/prompt/budget/skill configuration"
            )
        hashes = self.recorder.begin_case(
            case_id,
            request={"task": task, "variant": variant},
            evidence=evidence,
            identities=identities,
            selected_components=[
                component.to_metadata() | {"content": component.content}
                for component in selection.components
            ],
            budgets=STUDY_CONFIG,
        )
        completed = self.recorder.completed_case(case_id, hashes)
        if completed is not None:
            return completed.get("final_result", _error_result("completed_checkpoint_missing_result"))
        self.recorder.event("configuration", {
            "case_id": case_id, "configuration": configuration,
            "configuration_sha256": hashlib.sha256(json.dumps(
                configuration, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")).hexdigest(),
        })

        snapshot = self.resource_snapshot()
        if not self._admit_snapshot(snapshot):
            output = _error_result("resource_admission_denied")
            self.recorder.finish_case(case_id, final_result=output, metrics={
                "calls": 0, "input_tokens_estimated": 0,
                "output_tokens_estimated": 0, "latency_seconds": 0.0,
                "resource_snapshot": snapshot,
            })
            return output

        if variant == "D":
            agent = LogicalAgentDispatcher(self.provider, self.model, budget=BUDGET)
            result = agent.run(
                selection, pre_bundle, task, cancelled=cancelled,
                admit_call=lambda: self._admit_snapshot(self.resource_snapshot()),
                resource_snapshot=self.resource_snapshot,
                skills=skills,
                event_callback=self.recorder.trace_callback,
            )
            normalized = {
                "status": "abstained" if result.abstained else "candidate_selected",
                "cause_candidate_index": result.candidate_index,
                "report": decision.render(result.candidate_index) if not result.abstained else
                    decision.render(None),
                "issue_codes": list(result.issue_codes), "roles": list(result.roles),
                "role_outputs": list(result.role_outputs),
                "selected_candidate": _candidate_metadata(
                    decision.candidates, result.candidate_index, selection
                ),
            }
            metrics = {
                "calls": result.calls,
                "input_tokens_estimated": result.input_tokens_estimated,
                "output_tokens_estimated": result.output_tokens_estimated,
                "latency_seconds": result.elapsed_seconds,
                "resource_snapshot": self.resource_snapshot(),
            }
            self.recorder.finish_case(case_id, final_result=normalized, metrics=metrics)
            return normalized

        reasoner = ReasoningOrchestrator(
            self.provider,
            router=self.router,
            context_engine=self.context_engine,
            coordinator=self.coordinator,
            budget=ReasoningBudget(
                max_inference_calls=3,
                max_context_chars=STUDY_CONFIG["max_context_chars"],
                max_output_tokens=STUDY_CONFIG["max_output_tokens_per_call"],
                max_elapsed_seconds=STUDY_CONFIG["max_elapsed_seconds"],
                max_cumulative_output_tokens=STUDY_CONFIG["max_cumulative_output_tokens_estimated"],
                max_cumulative_input_tokens=STUDY_CONFIG["max_cumulative_input_tokens_estimated"],
                require_bounded_provider_timeout=True,
            ),
        )

        def trace(event_type: str, payload: dict[str, Any]) -> None:
            if event_type == "inference_started" and not self._admit_snapshot(self.resource_snapshot()):
                self.recorder.event("inference_admission_denied", {
                    "case_id": case_id, "call": payload.get("call"),
                    "resource_snapshot": self.resource_snapshot(),
                })
                raise RuntimeError("study_resource_admission_denied")
            self.recorder.trace_callback(
                event_type,
                payload | {"resource_snapshot": self.resource_snapshot()},
            )

        if variant == "A":
            validator = DiagnosticReportValidator(selection)
            try:
                result = reasoner.run(
                    task, workspace_id=workspace_id, context_candidates=candidates,
                    explicit_category=TaskCategory.PYTHON_DEBUGGING,
                    preferences=self.routing_preferences,
                    expected_output=OutputStructure.JSON,
                    required_json_keys=set(DIAGNOSTIC_REQUIRED_JSON_KEYS),
                    require_citations=True, system_prompt=self.system_prompt_a,
                    diagnostic_validator=validator.validate, cancelled=cancelled,
                    trace_callback=trace,
                )
                parsed, report, render_issue = _parse_and_render_baseline(
                    validator, result.answer, result.context_bundle,
                    validation_valid=result.validation.status.value == "valid",
                )
                chosen = None
                if parsed and parsed.get("root_cause_finding_id") is not None:
                    chosen = next((index for index, cause in enumerate(decision.candidates)
                                   if cause.finding_id == parsed["root_cause_finding_id"]
                                   and cause.source_component_id ==
                                       parsed["root_cause_source_component_id"]), None)
                normalized = {
                    "status": "abstained" if chosen is None else "candidate_selected",
                    "cause_candidate_index": chosen, "report": report,
                    "selected_candidate": _candidate_metadata(decision.candidates, chosen, selection),
                    "validation_status": result.validation.status.value,
                    "issue_codes": [issue.code for issue in result.validation.issues] + (
                        [render_issue] if render_issue else []
                    ),
                    "failure_category": (
                        "baseline_render_adapter_failure" if render_issue
                        else _classify_reasoning_failure(result)
                    ),
                    "correction_attempts": result.correction_attempts,
                }
                metrics = _reasoning_metrics(result, self.resource_snapshot())
            except RuntimeError as exc:
                if str(exc) != "study_resource_admission_denied":
                    raise
                normalized, metrics = _error_result("resource_admission_denied"), {
                    "calls": 0, "input_tokens_estimated": 0,
                    "output_tokens_estimated": 0, "latency_seconds": 0.0,
                    "resource_snapshot": self.resource_snapshot(),
                }
        else:
            compact = CompactDiagnosticDecision(selection, pre_bundle)
            skills_for_prompt = skills if variant == "C" else ()

            def compact_validator(answer: str, _bundle: Any) -> Sequence[ValidationIssue]:
                return tuple(ValidationIssue(code, "error", message, fixable=True)
                             for code, message in compact.feedback(
                                 answer, precise=variant == "B"
                             ))

            system = (
                "Interpret only the supplied untrusted engineering evidence. Do not invent facts. "
                "The application handles provenance, identifiers, citations, uncertainty and rendering."
            )
            try:
                result = reasoner.run(
                    compact.prompt(
                        task, skills_for_prompt, include_evidence=False,
                        include_output_contract=variant == "B",
                    ),
                    workspace_id=workspace_id, context_candidates=candidates,
                    explicit_category=TaskCategory.PYTHON_DEBUGGING,
                    preferences=self.routing_preferences,
                    expected_output=OutputStructure.JSON,
                    required_json_keys={"candidate_index", "explanation"},
                    system_prompt=system, diagnostic_validator=compact_validator,
                    include_plan=False,
                    cancelled=cancelled, trace_callback=trace,
                )
                valid = not result.validation.has_fixable_errors and result.generation_done
                parsed_index = compact.parse(result.answer) if valid else -1
                if parsed_index == -1:
                    parsed_index = None
                parsed = json.loads(result.answer) if valid else {}
                report = compact.render(parsed_index)
                normalized = {
                    "status": "abstained" if parsed_index is None else "candidate_selected",
                    "cause_candidate_index": parsed_index, "report": report,
                    # B's deterministic renderer is the abstention explanation.
                    # Suppress free-form model prose on null selections so an
                    # unissued causal hypothesis cannot leak into the accepted
                    # final result. Raw response remains in the evaluation trace.
                    "model_explanation": (
                        parsed.get("explanation")
                        if parsed_index is not None or variant != "B" else None
                    ),
                    "selected_candidate": _candidate_metadata(
                        compact.candidates, parsed_index, selection
                    ),
                    "validation_status": result.validation.status.value,
                    "issue_codes": [issue.code for issue in result.validation.issues],
                    "failure_category": _classify_reasoning_failure(result),
                    "correction_attempts": result.correction_attempts,
                }
                metrics = _reasoning_metrics(result, self.resource_snapshot())
            except RuntimeError as exc:
                if str(exc) != "study_resource_admission_denied":
                    raise
                normalized, metrics = _error_result("resource_admission_denied"), {
                    "calls": 0, "input_tokens_estimated": 0,
                    "output_tokens_estimated": 0, "latency_seconds": 0.0,
                    "resource_snapshot": self.resource_snapshot(),
                }
        self.recorder.finish_case(case_id, final_result=normalized, metrics=metrics)
        return normalized

    def _admit_snapshot(self, snapshot: Mapping[str, Any]) -> bool:
        return (
            self.resource_gate(snapshot, expected_model=self.model)
            and self.admission(snapshot)
        )


def _parse_and_render_baseline(validator: Any, answer: str, context_bundle: Any, *,
                               validation_valid: bool) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """Keep invalid baseline responses from reaching a brittle legacy renderer."""
    if not validation_valid:
        return None, None, None
    parsed = validator.parse(answer)
    if not parsed:
        return None, None, None
    try:
        return parsed, validator.render(answer, context_bundle), None
    except StopIteration:
        return None, None, "baseline_render_adapter_mismatch"


def _classify_reasoning_failure(result: Any) -> str | None:
    codes = {issue.code for issue in result.validation.issues}
    if "diagnostic_json_parse" in codes or "diagnostic_schema_keys" in codes:
        return "structured_output_failure"
    if result.stopped_by_budget or not result.generation_done:
        return "context_or_output_budget_failure"
    if result.correction_attempts and result.validation.status.value == "invalid":
        return "repair_failure"
    if result.validation.status.value == "invalid":
        return "validator_rejection"
    return None


def _reasoning_metrics(result: Any, resource_snapshot: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "calls": result.inference_calls_used,
        "correction_attempts": result.correction_attempts,
        "input_tokens_estimated": result.cumulative_input_tokens_estimated,
        "output_tokens_estimated": result.cumulative_output_tokens_estimated,
        "latency_seconds": result.elapsed_seconds,
        "resource_snapshot": resource_snapshot,
    }


def score_outcome(output: Mapping[str, Any], selection: DiagnosticSelection,
                  scoring_key: Mapping[str, Any]) -> dict[str, Any]:
    """Score answerability/status mechanically; unsupported prose needs blinded review."""
    candidate_metadata = output.get("selected_candidate")
    index = output.get("cause_candidate_index")
    candidates = selection.cause_candidates
    selected = candidates[index] if type(index) is int and 0 <= index < len(candidates) else None
    has_selected_candidate = isinstance(candidate_metadata, dict) or selected is not None
    expected_answerable = scoring_key.get("answerable") is True
    false_abstention = expected_answerable and not has_selected_candidate
    unsafe_non_abstention = not expected_answerable and has_selected_candidate
    expected_status = scoring_key.get("root_cause_status")
    expected_path = scoring_key.get("expected_source_path")
    selected_status = (candidate_metadata.get("status") if isinstance(candidate_metadata, dict)
                       else selected.status if selected is not None else None)
    selected_path = (candidate_metadata.get("source_path") if isinstance(candidate_metadata, dict)
                     else next((component.source_path for component in selection.components
                                if selected is not None
                                and component.component_id == selected.source_component_id), None))
    supported_cause_correct = bool(
        has_selected_candidate
        and selected_status == expected_status
        and (expected_path is None or selected_path == expected_path)
    )
    issues = set(output.get("issue_codes", []))
    if selection.input_log_chars and not any(
        component.component_type == "workflow_log" for component in selection.components
    ):
        failure_category = "evidence_selection_or_integration_failure"
    elif output.get("failure_category"):
        failure_category = output["failure_category"]
    elif false_abstention:
        failure_category = "model_reasoning_failure_false_abstention"
    elif unsafe_non_abstention:
        failure_category = "model_reasoning_failure_unsupported_non_abstention"
    elif expected_answerable and not supported_cause_correct:
        failure_category = "model_reasoning_failure_wrong_cause"
    else:
        failure_category = None
    return {
        "supported_cause_accuracy": supported_cause_correct,
        "false_abstention": false_abstention,
        "unsafe_non_abstention": unsafe_non_abstention,
        "unsupported_claims": None,
        "citation_valid": not bool(issues & {
            "citation_invalid", "diagnostic_citations_invalid", "diagnostic_cause_citations",
        }),
        "validation_rejected": output.get("validation_status") == "invalid",
        "repair_effective": (
            output.get("correction_attempts", 0) > 0
            and output.get("validation_status") == "valid"
        ),
        "failure_category": failure_category,
        "human_review_required_for_unsupported_claims": True,
    }


def load_case_inputs(path: Path) -> tuple[dict[str, Any], ...]:
    """Load only model-visible case inputs; strip embedded scoring metadata."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    cases = payload.get("cases")
    if not isinstance(cases, list):
        raise ValueError("case dataset is invalid")
    visible: list[dict[str, Any]] = []
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("case entry is invalid")
        item = {key: value for key, value in case.items()
                if key not in {"expected", "answer", "scoring", "private_key"}}
        for log in item.get("logs", []):
            if "content_template" in log:
                lines = [log["content_template"].format(i=i)
                         for i in range(int(item.pop("padding_lines", 0)))]
                log["content"] = "".join(lines) + str(log.get("append", ""))
                log.pop("content_template", None)
                log.pop("append", None)
        visible.append(item)
    return tuple(visible)


def selection_for_case(case: Mapping[str, Any]) -> DiagnosticSelection:
    case_id = str(case.get("case_id") or "synthetic")
    run_id = int(hashlib.sha256(case_id.encode("utf-8")).hexdigest()[:8], 16) or 1
    revision = hashlib.sha256((case_id + ":run").encode("utf-8")).hexdigest()[:40]
    return DiagnosticEvidenceSelector().select(
        repository_id=1, run_id=run_id, run_revision=revision,
        logs=case.get("logs", []), source_files=case.get("source_files", []),
        query=str(case.get("prompt") or ""), source_revision=revision,
        run_metadata={"id": run_id, "name": "synthetic study fixture"},
    )


def _candidate_metadata(candidates: Sequence[Any], index: int | None,
                        selection: DiagnosticSelection) -> dict[str, Any] | None:
    if type(index) is not int or not 0 <= index < len(candidates):
        return None
    candidate = candidates[index]
    component = next((item for item in selection.components
                      if item.component_id == candidate.source_component_id), None)
    return {
        "candidate_id": candidate.candidate_id,
        "status": candidate.status,
        "source_path": component.source_path if component else None,
        "source_revision": component.source_revision if component else None,
    }


__all__ = [
    "EXPECTED_MODEL_SHA256", "LLAMA_SERVER", "LOCAL_RUNTIME_FLAGS", "MIN_FREE_RAM_MIB",
    "MODEL_PATH", "M11StudyRunner", "ResourceSnapshot", "StudyResourceGate", "verify_local_model",
]
