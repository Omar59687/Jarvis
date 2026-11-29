"""Unbiased production-path evaluation harness for Jarvis M10+.

Strictly separates evaluation-only metadata (ground-truth category, scoring
mode, expected answers, difficulty, split, case ID) from the production
`ReasoningOrchestrator` invocation so benchmark labels cannot leak into
inference, classification, prompting, or validation.

Does NOT modify `eval/m10_benchmark.py` or original frozen M10 checkpoints.
"""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Callable, Mapping, Sequence

from jarvis_core.context_intelligence import ContextCandidate
from jarvis_core.intelligence_router import (
    IntelligenceRouter,
    OutputStructure,
    RoutingPreferences,
)
from jarvis_core.model_lifecycle import (
    CoordinatedModelProvider,
    HardwareTelemetryCollector,
    ModelLifecycleCoordinator,
    ResourceSnapshot,
)
from jarvis_core.model_provider import ModelProvider, ProviderError
from jarvis_core.reasoning import ReasoningBudget, ReasoningOrchestrator, ReasoningResult


@dataclass(frozen=True)
class ProductionRequest:
    """Sanitized user-level request containing zero evaluation-only metadata."""

    prompt: str
    raw_context: str | None = None
    workspace_id: str | None = None
    context_candidates: tuple[ContextCandidate, ...] = ()
    explicit_schema: OutputStructure | None = None
    required_json_keys: frozenset[str] | None = None
    require_citations: bool = False


def strip_evaluation_metadata(case: Mapping[str, Any]) -> ProductionRequest:
    """Convert an evaluation record into a strictly sanitized production request.

    Explicitly drops `id`, `case_id`, `category`, `difficulty`, `split`,
    `expected`, and `scoring`. Only honors `explicit_schema` if explicitly
    declared as a genuine user/API schema contract (never derived from `scoring`).
    """
    prompt = case.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Evaluation case must include a non-empty string 'prompt'")

    raw_context = case.get("context")
    if raw_context is not None and not isinstance(raw_context, str):
        raise ValueError("Evaluation case 'context' must be a string or None")

    api_contract = case.get("api_contract")
    explicit_schema: OutputStructure | None = None
    required_keys: frozenset[str] | None = None
    require_citations = False
    if isinstance(api_contract, Mapping):
        schema_val = api_contract.get("output_structure")
        if isinstance(schema_val, OutputStructure):
            explicit_schema = schema_val
        elif isinstance(schema_val, str) and schema_val:
            explicit_schema = OutputStructure(schema_val)
        req_keys = api_contract.get("required_json_keys")
        if isinstance(req_keys, (list, tuple, set, frozenset)):
            required_keys = frozenset(str(k) for k in req_keys)
        require_citations = bool(api_contract.get("require_citations", False))

    candidates = tuple(case.get("context_candidates") or ())
    workspace_id = case.get("workspace_id") if isinstance(case.get("workspace_id"), str) else None
    return ProductionRequest(
        prompt=prompt,
        raw_context=raw_context,
        workspace_id=workspace_id,
        context_candidates=candidates,
        explicit_schema=explicit_schema,
        required_json_keys=required_keys,
        require_citations=require_citations,
    )


def run_production_request(
    orchestrator: ReasoningOrchestrator,
    request: ProductionRequest,
    *,
    model: str,
    temperature: float = 0.0,
    max_output_tokens: int = 384,
) -> ReasoningResult:
    """Invoke `ReasoningOrchestrator` identically to ordinary production requests.

    Always passes `explicit_category=None` and never passes scoring metadata.
    """
    return orchestrator.run(
        request.prompt,
        workspace_id=request.workspace_id,
        context_candidates=request.context_candidates,
        raw_context=request.raw_context,
        expected_output=request.explicit_schema,
        required_json_keys=set(request.required_json_keys) if request.required_json_keys else None,
        explicit_category=None,
        require_citations=request.require_citations,
        preferences=RoutingPreferences(preferred_model=model, allow_escalation=False),
        temperature=temperature,
        max_output_tokens=max_output_tokens,
    )


def evaluate_unbiased_suite(
    cases: Sequence[Mapping[str, Any]],
    *,
    model: str,
    provider: ModelProvider,
    scorer: Callable[[Mapping[str, Any], str | None], dict[str, Any]],
    coordinator: ModelLifecycleCoordinator | None = None,
    telemetry: HardwareTelemetryCollector | None = None,
    temperature: float = 0.0,
    max_output_tokens: int = 384,
    max_inference_calls: int = 3,
) -> dict[str, Any]:
    """Run an unbiased evaluation where scoring metadata stays strictly external."""
    active_provider: ModelProvider = (
        CoordinatedModelProvider(provider, coordinator, explicit_switch=False)
        if coordinator is not None
        else provider
    )
    orchestrator = ReasoningOrchestrator(
        active_provider,
        router=IntelligenceRouter(default_model=model),
        coordinator=coordinator,
        budget=ReasoningBudget(
            max_inference_calls=max_inference_calls,
            max_output_tokens=max_output_tokens,
        ),
    )
    tel = telemetry or HardwareTelemetryCollector()
    rows: list[dict[str, Any]] = []

    for idx, case in enumerate(cases):
        prod_req = strip_evaluation_metadata(case)
        started = time.perf_counter()
        error_text: str | None = None
        response_text: str | None = None
        result: ReasoningResult | None = None
        try:
            result = run_production_request(
                orchestrator,
                prod_req,
                model=model,
                temperature=temperature,
                max_output_tokens=max_output_tokens,
            )
            response_text = result.answer if not result.error else None
            error_text = result.error
        except ProviderError as exc:
            error_text = str(exc)

        latency = round(time.perf_counter() - started, 4)
        scored = scorer(case, response_text) if error_text is None else {"score": 0.0, "correct": False, "status": "provider_failure"}
        snap: ResourceSnapshot = tel.sample()
        rows.append({
            "case_id": case.get("id", f"case-{idx}"),
            "model": model,
            "response": response_text,
            "error": error_text,
            "latency_seconds": latency,
            "inference_calls": result.inference_calls_used if result else 0,
            "correction_attempts": result.correction_attempts if result else 0,
            "classified_category": result.routing.classification.category.value if result else None,
            "classification_uncertain": result.routing.classification.uncertain if result else None,
            "plan_applied": result.plan.applied_to_prompt if result else False,
            "validation_status": result.validation.status.value if result else None,
            "resource": snap.to_dict(),
            **scored,
        })

    scored_rows = [r for r in rows if r.get("status") != "provider_failure"]
    accuracy = (sum(float(r.get("score", 0.0)) for r in scored_rows) / len(scored_rows)) if scored_rows else None
    return {
        "mode": "unbiased_production_orchestration",
        "model": model,
        "total_cases": len(rows),
        "scored_cases": len(scored_rows),
        "accuracy": accuracy,
        "results": rows,
    }


__all__ = [
    "ProductionRequest",
    "evaluate_unbiased_suite",
    "run_production_request",
    "strip_evaluation_metadata",
]
