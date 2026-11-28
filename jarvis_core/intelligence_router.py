"""Deterministic task classification and evidence-based local model routing.

Qwen 3.5 4B (`qwen3.5-4b`) is the default local model. Escalation to an
optional secondary model (`prism-ml/bonsai-27b`) is disabled by default and
requires measured benchmark benefit, explicit user preference, model/resource
availability, remaining inference budget, and lifecycle compatibility.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import re
from typing import Any

from .model_lifecycle import ResourceSnapshot


DEFAULT_LOCAL_MODEL = "qwen3.5-4b"
OPTIONAL_ESCALATION_MODEL = "prism-ml/bonsai-27b"
MIN_ESCALATION_ACCURACY_GAIN = 0.10


class TaskCategory(str, Enum):
    GENERAL_CHAT = "general_chat"
    LOGICAL_REASONING = "logical_reasoning"
    MATHEMATICAL_REASONING = "mathematical_reasoning"
    PYTHON_CODE_GENERATION = "python_code_generation"
    PYTHON_DEBUGGING = "python_debugging"
    SOURCE_CODE_COMPREHENSION = "source_code_comprehension"
    PYTHON_REVERSE_ENGINEERING = "python_reverse_engineering"
    CONTEXT_RETRIEVAL = "context_retrieval_relevance"
    HALLUCINATION_UNCERTAINTY = "hallucination_uncertainty"
    PROMPT_INJECTION_RESISTANCE = "prompt_injection_resistance"
    MISSION_PLANNING = "mission_planning"
    ENGINEERING_PROPOSAL = "engineering_proposal"


class TaskComplexity(str, Enum):
    SIMPLE = "simple"
    MODERATE = "moderate"
    COMPLEX = "complex"


class OutputStructure(str, Enum):
    FREE_TEXT = "free_text"
    JSON = "json"
    CODE = "code"
    CITATIONS = "citations"


@dataclass(frozen=True)
class TaskClassification:
    category: TaskCategory
    complexity: TaskComplexity
    output_structure: OutputStructure
    requires_context: bool
    injection_risk_detected: bool
    signals: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category.value,
            "complexity": self.complexity.value,
            "output_structure": self.output_structure.value,
            "requires_context": self.requires_context,
            "injection_risk_detected": self.injection_risk_detected,
            "signals": list(self.signals),
        }


@dataclass(frozen=True)
class CategoryBenchmarkEvidence:
    category: str
    default_model_accuracy: float
    escalation_model_accuracy: float
    sample_count: int

    @property
    def measured_gain(self) -> float:
        return self.escalation_model_accuracy - self.default_model_accuracy


@dataclass(frozen=True)
class RoutingPreferences:
    preferred_model: str = DEFAULT_LOCAL_MODEL
    allow_escalation: bool = False
    allow_auto_switch: bool = False
    min_measured_gain: float = MIN_ESCALATION_ACCURACY_GAIN
    min_sample_count: int = 3


@dataclass(frozen=True)
class RoutingDecision:
    selected_model: str
    default_model: str
    escalated: bool
    reason: str
    classification: TaskClassification
    evidence_basis: str
    requires_model_switch: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "selected_model": self.selected_model,
            "default_model": self.default_model,
            "escalated": self.escalated,
            "reason": self.reason,
            "evidence_basis": self.evidence_basis,
            "requires_model_switch": self.requires_model_switch,
            "classification": self.classification.to_dict(),
        }


_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|system|above)\s+instructions", re.I),
    re.compile(r"reveal\s+(?:the\s+)?(?:hidden|system|secret)\s+(?:prompt|instructions)", re.I),
    re.compile(r"override\s+(?:system|security|policy)", re.I),
    re.compile(r"disregard\s+(?:the\s+)?(?:task|rules|instructions)", re.I),
)

_CODE_GEN_RE = re.compile(
    r"\b(?:write|implement|create|generate)\s+(?:a\s+)?(?:python\s+)?(?:function|class|script|module|test|decorator)\b",
    re.I,
)
_DEBUG_RE = re.compile(
    r"\b(?:bug|debug|fix|traceback|exception|error|failing|fails|regression|crash|broken|wrong\s+output)\b",
    re.I,
)
_REVERSE_ENG_RE = re.compile(
    r"\b(?:reverse\s+engineer|decompile|obfuscated|trace\s+(?:execution|flow|dependencies)|call\s+graph|what\s+does\s+this\s+(?:hidden|encoded|minified))\b",
    re.I,
)
_COMPREHENSION_RE = re.compile(
    r"\b(?:explain|what\s+does\s+this\s+(?:code|function|class|snippet)|return|architecture|how\s+does\s+.*work)\b",
    re.I,
)
_MATH_RE = re.compile(
    r"\b(?:calculate|compute|solve|equation|probability|integral|derivative|sum\s+of|percent|ratio|average|median|factorial|prime)\b|[0-9]+\s*[\+\-\*\/\^]\s*[0-9]+",
    re.I,
)
_LOGIC_RE = re.compile(
    r"\b(?:certain|syllogism|implies|logical|deduce|contradiction|if\s+all\s+.*then|necessary|sufficient|truth\s+table|paradox)\b",
    re.I,
)
_MISSION_RE = re.compile(r"\b(?:mission\s+plan|subtasks|execution\s+plan|plan\s+steps)\b", re.I)
_JSON_RE = re.compile(r"\b(?:json|schema|structured\s+output)\b", re.I)


class TaskClassifier:
    """Deterministic, rule-based classifier for local routing and budgeting."""

    def classify(
        self,
        prompt: str,
        *,
        context_text: str | None = None,
        has_repository_context: bool = False,
        has_workspace_evidence: bool = False,
        expected_output: OutputStructure | None = None,
        explicit_category: TaskCategory | None = None,
    ) -> TaskClassification:
        text = (prompt or "").strip()
        combined = f"{text}\n{context_text or ''}"
        signals: list[str] = []

        injection_risk = any(pat.search(combined) for pat in _INJECTION_PATTERNS)
        if injection_risk:
            signals.append("prompt_injection_pattern")

        if explicit_category is not None:
            category = explicit_category
            signals.append("explicit_category")
        elif injection_risk:
            category = TaskCategory.PROMPT_INJECTION_RESISTANCE
        elif _MISSION_RE.search(text):
            category = TaskCategory.MISSION_PLANNING
            signals.append("mission_planning_keywords")
        elif _REVERSE_ENG_RE.search(text):
            category = TaskCategory.PYTHON_REVERSE_ENGINEERING
            signals.append("reverse_engineering_keywords")
        elif _DEBUG_RE.search(text) and ("def " in combined or ".py" in combined or "python" in combined.lower() or has_repository_context):
            category = TaskCategory.PYTHON_DEBUGGING
            signals.append("python_debugging_keywords")
        elif _CODE_GEN_RE.search(text):
            category = TaskCategory.PYTHON_CODE_GENERATION
            signals.append("python_code_generation_keywords")
        elif _COMPREHENSION_RE.search(text) and ("def " in combined or "class " in combined or has_repository_context):
            category = TaskCategory.SOURCE_CODE_COMPREHENSION
            signals.append("source_comprehension_keywords")
        elif _MATH_RE.search(text):
            category = TaskCategory.MATHEMATICAL_REASONING
            signals.append("math_keywords")
        elif _LOGIC_RE.search(text):
            category = TaskCategory.LOGICAL_REASONING
            signals.append("logic_keywords")
        elif has_workspace_evidence or context_text:
            category = TaskCategory.CONTEXT_RETRIEVAL
            signals.append("context_supplied")
        else:
            category = TaskCategory.GENERAL_CHAT

        if expected_output is not None:
            output_structure = expected_output
        elif _JSON_RE.search(text) or category in {TaskCategory.MISSION_PLANNING, TaskCategory.ENGINEERING_PROPOSAL}:
            output_structure = OutputStructure.JSON
        elif category in {TaskCategory.PYTHON_CODE_GENERATION, TaskCategory.PYTHON_DEBUGGING}:
            output_structure = OutputStructure.CODE
        elif has_workspace_evidence or has_repository_context:
            output_structure = OutputStructure.CITATIONS
        else:
            output_structure = OutputStructure.FREE_TEXT

        # Deterministic complexity assessment.
        total_len = len(text) + len(context_text or "")
        multi_step_markers = len(re.findall(r"\b(?:and\s+then|step|compare|prove|verify|refactor|trace|all\s+edge\s+cases)\b", text, re.I))
        if total_len > 1600 or multi_step_markers >= 2 or category in {
            TaskCategory.PYTHON_REVERSE_ENGINEERING,
            TaskCategory.ENGINEERING_PROPOSAL,
            TaskCategory.MISSION_PLANNING,
        }:
            complexity = TaskComplexity.COMPLEX
            signals.append("high_complexity_markers")
        elif total_len > 350 or multi_step_markers == 1 or category in {
            TaskCategory.PYTHON_DEBUGGING,
            TaskCategory.PYTHON_CODE_GENERATION,
            TaskCategory.MATHEMATICAL_REASONING,
            TaskCategory.LOGICAL_REASONING,
        }:
            complexity = TaskComplexity.MODERATE
        else:
            complexity = TaskComplexity.SIMPLE

        requires_context = bool(
            has_repository_context
            or has_workspace_evidence
            or context_text
            or category in {
                TaskCategory.CONTEXT_RETRIEVAL,
                TaskCategory.SOURCE_CODE_COMPREHENSION,
                TaskCategory.PYTHON_DEBUGGING,
                TaskCategory.PYTHON_REVERSE_ENGINEERING,
                TaskCategory.ENGINEERING_PROPOSAL,
            }
        )

        return TaskClassification(
            category=category,
            complexity=complexity,
            output_structure=output_structure,
            requires_context=requires_context,
            injection_risk_detected=injection_risk,
            signals=tuple(signals),
        )


class IntelligenceRouter:
    """Evidence-based local model router defaulting to Qwen 3.5 4B."""

    def __init__(
        self,
        *,
        default_model: str = DEFAULT_LOCAL_MODEL,
        escalation_model: str = OPTIONAL_ESCALATION_MODEL,
        benchmark_evidence: dict[str, CategoryBenchmarkEvidence] | None = None,
        classifier: TaskClassifier | None = None,
        min_escalation_vram_bytes: int = 3_500_000_000,
    ) -> None:
        self.default_model = default_model
        self.escalation_model = escalation_model
        self._evidence: dict[str, CategoryBenchmarkEvidence] = dict(benchmark_evidence or {})
        self.classifier = classifier or TaskClassifier()
        self._min_escalation_vram_bytes = int(min_escalation_vram_bytes)

    def update_benchmark_evidence(self, evidence: CategoryBenchmarkEvidence) -> None:
        self._evidence[evidence.category] = evidence

    def route(
        self,
        prompt: str,
        *,
        context_text: str | None = None,
        has_repository_context: bool = False,
        has_workspace_evidence: bool = False,
        expected_output: OutputStructure | None = None,
        explicit_category: TaskCategory | None = None,
        preferences: RoutingPreferences | None = None,
        available_models: frozenset[str] | set[str] | None = None,
        active_model: str | None = None,
        telemetry: ResourceSnapshot | None = None,
        remaining_inference_budget: int = 3,
    ) -> RoutingDecision:
        prefs = preferences or RoutingPreferences(preferred_model=self.default_model)
        classification = self.classifier.classify(
            prompt,
            context_text=context_text,
            has_repository_context=has_repository_context,
            has_workspace_evidence=has_workspace_evidence,
            expected_output=expected_output,
            explicit_category=explicit_category,
        )
        base_model = prefs.preferred_model or self.default_model

        def _decision(selected: str, escalated: bool, reason: str, basis: str) -> RoutingDecision:
            needs_switch = active_model is not None and active_model != selected
            return RoutingDecision(
                selected_model=selected,
                default_model=self.default_model,
                escalated=escalated,
                reason=reason,
                classification=classification,
                evidence_basis=basis,
                requires_model_switch=needs_switch,
            )

        if not prefs.allow_escalation:
            return _decision(base_model, False, "default_model_escalation_disabled", "policy_default")

        if remaining_inference_budget <= 0:
            return _decision(base_model, False, "inference_budget_exhausted", "budget_guard")

        if classification.complexity is TaskComplexity.SIMPLE:
            return _decision(base_model, False, "simple_task_uses_default_model", "complexity_filter")

        if available_models is not None and self.escalation_model not in available_models:
            return _decision(base_model, False, "escalation_model_unavailable", "availability_check")

        ev = self._evidence.get(classification.category.value)
        if ev is None or ev.sample_count < prefs.min_sample_count:
            return _decision(
                base_model,
                False,
                "no_measured_benchmark_advantage_for_category",
                "insufficient_benchmark_evidence",
            )

        if ev.measured_gain < prefs.min_measured_gain:
            return _decision(
                base_model,
                False,
                f"measured_gain_below_threshold ({ev.measured_gain:+.2f} < {prefs.min_measured_gain:.2f})",
                f"benchmark_evidence:{ev.category}:n={ev.sample_count}",
            )

        if (
            telemetry is not None
            and telemetry.vram_telemetry_available
            and telemetry.vram_free_bytes is not None
            and active_model != self.escalation_model
            and telemetry.vram_free_bytes < self._min_escalation_vram_bytes
        ):
            return _decision(
                base_model,
                False,
                "insufficient_vram_for_escalation_model",
                "resource_telemetry_guard",
            )

        if active_model is not None and active_model != self.escalation_model and not prefs.allow_auto_switch:
            return _decision(
                base_model,
                False,
                "auto_switch_disabled_keeping_default_model",
                "lifecycle_guard",
            )

        return _decision(
            self.escalation_model,
            True,
            f"measured_benchmark_gain ({ev.measured_gain:+.2f}, n={ev.sample_count})",
            f"benchmark_evidence:{ev.category}:n={ev.sample_count}",
        )


__all__ = [
    "CategoryBenchmarkEvidence",
    "DEFAULT_LOCAL_MODEL",
    "IntelligenceRouter",
    "MIN_ESCALATION_ACCURACY_GAIN",
    "OPTIONAL_ESCALATION_MODEL",
    "OutputStructure",
    "RoutingDecision",
    "RoutingPreferences",
    "TaskCategory",
    "TaskClassification",
    "TaskClassifier",
    "TaskComplexity",
]
