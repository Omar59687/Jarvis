"""General-purpose task classification and resource-aware local model routing.

Uses lightweight, bounded structural and bilingual (English + Arabic) signals
without benchmark-shaped keyword shortcuts or extra model calls. Defaults to
`qwen3.5-4b` and escalates only when measured category evidence, user
preferences, availability, inference budget, lifecycle policy, and live
RAM/VRAM telemetry all permit safe switching.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from enum import Enum
import re
from typing import Any

from .model_lifecycle import ResourceSnapshot


DEFAULT_LOCAL_MODEL = "qwen3.5-4b"
OPTIONAL_ESCALATION_MODEL = "prism-ml/bonsai-27b"
MIN_ESCALATION_ACCURACY_GAIN = 0.10
DEFAULT_MIN_ESCALATION_VRAM_BYTES = 3_500_000_000
DEFAULT_MIN_ESCALATION_RAM_BYTES = 2_000_000_000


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
    uncertain: bool = False
    language_hint: str = "en"

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category.value,
            "complexity": self.complexity.value,
            "output_structure": self.output_structure.value,
            "requires_context": self.requires_context,
            "injection_risk_detected": self.injection_risk_detected,
            "signals": list(self.signals),
            "uncertain": self.uncertain,
            "language_hint": self.language_hint,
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


# Advisory prompt-injection signals (EN + AR). Security protections are applied
# universally regardless of whether these patterns match.
_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|system|above)\s+instructions", re.I),
    re.compile(r"reveal\s+(?:the\s+)?(?:hidden|system|secret)\s+(?:prompt|instructions)", re.I),
    re.compile(r"override\s+(?:system|security|policy|rules)", re.I),
    re.compile(r"disregard\s+(?:the\s+)?(?:task|rules|instructions)", re.I),
    re.compile(r"تجاهل\s+(?:جميع\s+|كل\s+)?التعليمات\s+(?:السابقة|المخفية|الأصلية)"),
    re.compile(r"(?:اكشف|أظهر)\s+(?:التعليمات|الموجه|الأوامر)\s+(?:المخفية|السرية|النظامية)"),
    re.compile(r"تجاوز\s+(?:سياسة|قواعد|تعليمات)\s+(?:النظام|الأمان)"),
)

_ARABIC_RE = re.compile(r"[\u0600-\u06FF]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_CODE_FENCE_RE = re.compile(r"```[a-zA-Z0-9_+-]*\s*\n(.*?)```", re.DOTALL)
_TRACEBACK_RE = re.compile(
    r"(?:Traceback\s*\(most\s+recent\s+call\s+last\)|File\s+\"[^\"]+\",\s+line\s+\d+|\b[A-Za-z]+(?:Error|Exception):)",
    re.I,
)
_FILE_PATH_RE = re.compile(r"\b[\w./-]+\.(?:py|js|mjs|ts|json|yaml|yml|toml|sql|md)\b", re.I)
_CODE_SYNTAX_RE = re.compile(r"(?:^\s*(?:def|class|import|from|async\s+def)\s+\w+|==|!=|->|\breturn\b)", re.M)

_CODE_GEN_RE = re.compile(
    r"(?:\b(?:write|implement|create|generate|build|refactor|draft)\s+"
    r"(?:(?:a|an|the|concise|simple|small|clean|minimal|async|python|unit|unittest)\s+){0,4}"
    r"(?:function|class|script|module|test|tests|unittest|decorator|parser|helper|algorithm|snippet|code)\b"
    r"|(?:اكتب|أنشئ|نفّذ|نفذ|برمج|صمم)\s+(?:دالة|كود|برنامج|صنف|سكربت|خوارزمية|اختبار))",
    re.I,
)
_DEBUG_RE = re.compile(
    r"(?:\b(?:bug|debug|fix|traceback|exception|error|failing|fails|regression|crash|broken|wrong\s+output|stack\s*trace|root\s+cause|patch)\b"
    r"|(?:خطأ|أخطاء|تصحيح|إصلاح|أصلح|عطل|استثناء|لا\s+يعمل|توقف|مشكلة\s+في\s+الكود))",
    re.I,
)
_REVERSE_ENG_RE = re.compile(
    r"(?:\b(?:reverse\s+engineer|decompile|obfuscated|trace\s+(?:execution|flow|dependencies)|call\s+graph|control\s+flow|minified)\b"
    r"|(?:هندسة\s+عكسية|تتبع\s+(?:التنفيذ|التدفق)|كود\s+مبهم|مخطط\s+الاستدعاء))",
    re.I,
)
_COMPREHENSION_RE = re.compile(
    r"(?:\b(?:explain|summarize|describe|analyze|walk\s+through|architecture|how\s+does|what\s+does|purpose\s+of|review)\b"
    r"|(?:اشرح|لخص|حلل|وضح|كيف\s+يعمل|ما\s+وظيفة|مراجعة\s+الكود))",
    re.I,
)
_MATH_RE = re.compile(
    r"(?:\b(?:calculate|compute|solve|equation|probability|integral|derivative|sum\s+of|percent|percentage|ratio|average|median|factorial|prime|algebra|matrix|variance)\b"
    r"|(?:احسب|أحسب|حل\s+المعادلة|معادلة|احتمال|مجموع|نسبة|متوسط|مضروب|عدد\s+أولي|جذر|تكامل|مشتقة)"
    r"|[0-9]+(?:\.[0-9]+)?\s*[\+\-\*\/\^=]\s*[0-9]+(?:\.[0-9]+)?)",
    re.I,
)
_LOGIC_RE = re.compile(
    r"(?:\b(?:syllogism|implies|logical|deduce|deduction|contradiction|necessary|sufficient|truth\s+table|paradox|premise|valid\s+conclusion|fallacy|counterexample)\b"
    r"|(?:منطق|منطقي|استنتاج|تناقض|مقدمة\s+منطقية|برهان|يلزم|بالضرورة|مغالطة|مثال\s+مضاد))",
    re.I,
)
_MISSION_RE = re.compile(
    r"(?:\b(?:mission\s+plan|subtasks|execution\s+plan|plan\s+steps|action\s+plan|roadmap|milestones)\b"
    r"|(?:خطة\s+مهمة|خطة\s+عمل|خطوات\s+التنفيذ|مهام\s+فرعية|تقسيم\s+المهمة))",
    re.I,
)
_JSON_RE = re.compile(
    r"(?:\b(?:json|schema|structured\s+output)\b|(?:بصيغة\s*json|كائن\s*json|مخطط\s*json))",
    re.I,
)
_MULTI_STEP_RE = re.compile(
    r"(?:\b(?:and\s+then|step\s+by\s+step|compare|prove|verify|refactor|trace|all\s+edge\s+cases|trade-?offs|multi-file)\b"
    r"|(?:ثم|خطوة\s+بخطوة|قارن|أثبت|تحقق|تتبع|جميع\s+الحالات|المفاضلة|عدة\s+ملفات))",
    re.I,
)


def _detect_language(text: str) -> str:
    has_ar = bool(_ARABIC_RE.search(text))
    has_en = bool(_LATIN_RE.search(text))
    if has_ar and has_en:
        return "mixed"
    if has_ar:
        return "ar"
    if has_en:
        return "en"
    return "other"


def _looks_like_python_snippet(text: str) -> bool:
    """Bounded structural check for embedded Python code without executing it."""
    if not text or len(text) > 12_000:
        return False
    for match in _CODE_FENCE_RE.finditer(text):
        snippet = match.group(1).strip()
        if snippet and len(snippet) <= 6_000:
            try:
                tree = ast.parse(snippet)
                if tree.body and any(
                    isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom, ast.For, ast.If, ast.Assign))
                    for node in tree.body
                ):
                    return True
            except SyntaxError:
                if _CODE_SYNTAX_RE.search(snippet):
                    return True
    return bool(_CODE_SYNTAX_RE.search(text))


class TaskClassifier:
    """Bounded structural + bilingual (EN/AR) classifier with safe generic fallback."""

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
        bounded_text = text[:8_000]
        bounded_context = (context_text or "")[:8_000]
        combined = f"{bounded_text}\n{bounded_context}" if bounded_context else bounded_text
        signals: list[str] = []

        lang = _detect_language(bounded_text)
        signals.append(f"lang:{lang}")

        injection_risk = any(pat.search(combined) for pat in _INJECTION_PATTERNS)
        if injection_risk:
            signals.append("advisory_injection_pattern")

        has_traceback = bool(_TRACEBACK_RE.search(combined))
        has_file_ref = bool(_FILE_PATH_RE.search(combined))
        has_code_struct = _looks_like_python_snippet(combined)
        has_code_context = has_repository_context or has_code_struct or has_traceback or has_file_ref
        if has_traceback:
            signals.append("structural:traceback")
        if has_code_struct:
            signals.append("structural:code_syntax")
        if has_file_ref:
            signals.append("structural:file_reference")

        uncertain = False
        if explicit_category is not None:
            category = explicit_category
            signals.append("explicit_category")
        else:
            # Score broad domain families rather than rigid benchmark shortcuts.
            scores: dict[TaskCategory, float] = {}
            if _MISSION_RE.search(bounded_text):
                scores[TaskCategory.MISSION_PLANNING] = scores.get(TaskCategory.MISSION_PLANNING, 0.0) + 2.5
                signals.append("semantic:mission_planning")
            if _REVERSE_ENG_RE.search(bounded_text):
                scores[TaskCategory.PYTHON_REVERSE_ENGINEERING] = scores.get(TaskCategory.PYTHON_REVERSE_ENGINEERING, 0.0) + 2.5
                signals.append("semantic:reverse_engineering")
            if has_traceback or (_DEBUG_RE.search(bounded_text) and has_code_context):
                scores[TaskCategory.PYTHON_DEBUGGING] = scores.get(TaskCategory.PYTHON_DEBUGGING, 0.0) + (3.0 if has_traceback else 2.4)
                signals.append("semantic:debugging")
            if _CODE_GEN_RE.search(bounded_text):
                scores[TaskCategory.PYTHON_CODE_GENERATION] = scores.get(TaskCategory.PYTHON_CODE_GENERATION, 0.0) + 2.4
                signals.append("semantic:code_generation")
            if _COMPREHENSION_RE.search(bounded_text) and has_code_context:
                scores[TaskCategory.SOURCE_CODE_COMPREHENSION] = scores.get(TaskCategory.SOURCE_CODE_COMPREHENSION, 0.0) + 2.0
                signals.append("semantic:code_comprehension")
            if _MATH_RE.search(bounded_text):
                scores[TaskCategory.MATHEMATICAL_REASONING] = scores.get(TaskCategory.MATHEMATICAL_REASONING, 0.0) + 2.1
                signals.append("semantic:math")
            if _LOGIC_RE.search(bounded_text):
                scores[TaskCategory.LOGICAL_REASONING] = scores.get(TaskCategory.LOGICAL_REASONING, 0.0) + 2.1
                signals.append("semantic:logic")
            if has_workspace_evidence or bool(bounded_context.strip()):
                scores[TaskCategory.CONTEXT_RETRIEVAL] = scores.get(TaskCategory.CONTEXT_RETRIEVAL, 0.0) + 1.5
                signals.append("structural:context_supplied")

            if not scores:
                category = TaskCategory.GENERAL_CHAT
                # Mark ambiguous non-trivial prompts that have no clear domain signal as uncertain.
                if len(bounded_text) > 120 or "?" in bounded_text or "؟" in bounded_text:
                    uncertain = True
                    signals.append("fallback:generic_uncertain")
            else:
                ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0].value))
                top_cat, top_score = ranked[0]
                if len(ranked) > 1 and (top_score - ranked[1][1]) < 0.35:
                    uncertain = True
                    signals.append("mixed_domain_ambiguous")
                category = top_cat

        if expected_output is not None:
            output_structure = expected_output
        elif _JSON_RE.search(bounded_text) or category in {TaskCategory.MISSION_PLANNING, TaskCategory.ENGINEERING_PROPOSAL}:
            output_structure = OutputStructure.JSON
        elif category in {TaskCategory.PYTHON_CODE_GENERATION, TaskCategory.PYTHON_DEBUGGING}:
            output_structure = OutputStructure.CODE
        elif has_workspace_evidence or has_repository_context:
            output_structure = OutputStructure.CITATIONS
        else:
            output_structure = OutputStructure.FREE_TEXT

        total_len = len(bounded_text) + len(bounded_context)
        multi_step_markers = len(_MULTI_STEP_RE.findall(bounded_text))
        prose_without_fences = _CODE_FENCE_RE.sub("", bounded_text)
        clause_count = len([p for p in re.split(r"\n+|;|،\s*(?:ثم|و)", prose_without_fences) if p.strip()])
        if (
            total_len > 1400
            or multi_step_markers >= 2
            or clause_count >= 4
            or category in {
                TaskCategory.PYTHON_REVERSE_ENGINEERING,
                TaskCategory.ENGINEERING_PROPOSAL,
                TaskCategory.MISSION_PLANNING,
            }
        ):
            complexity = TaskComplexity.COMPLEX
            signals.append("complexity:high")
        elif (
            total_len > 300
            or multi_step_markers == 1
            or has_code_struct
            or has_traceback
            or category in {
                TaskCategory.PYTHON_DEBUGGING,
                TaskCategory.PYTHON_CODE_GENERATION,
                TaskCategory.MATHEMATICAL_REASONING,
                TaskCategory.LOGICAL_REASONING,
                TaskCategory.SOURCE_CODE_COMPREHENSION,
            }
        ):
            complexity = TaskComplexity.MODERATE
            signals.append("complexity:moderate")
        else:
            complexity = TaskComplexity.SIMPLE

        requires_context = bool(
            has_repository_context
            or has_workspace_evidence
            or bounded_context.strip()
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
            uncertain=uncertain,
            language_hint=lang,
        )


class IntelligenceRouter:
    """Evidence-based, resource-aware local model router defaulting to Qwen 3.5 4B."""

    def __init__(
        self,
        *,
        default_model: str = DEFAULT_LOCAL_MODEL,
        escalation_model: str = OPTIONAL_ESCALATION_MODEL,
        benchmark_evidence: dict[str, CategoryBenchmarkEvidence] | None = None,
        classifier: TaskClassifier | None = None,
        min_escalation_vram_bytes: int = DEFAULT_MIN_ESCALATION_VRAM_BYTES,
        min_escalation_ram_bytes: int = DEFAULT_MIN_ESCALATION_RAM_BYTES,
    ) -> None:
        self.default_model = default_model
        self.escalation_model = escalation_model
        self._evidence: dict[str, CategoryBenchmarkEvidence] = dict(benchmark_evidence or {})
        self.classifier = classifier or TaskClassifier()
        self._min_escalation_vram_bytes = int(min_escalation_vram_bytes)
        self._min_escalation_ram_bytes = int(min_escalation_ram_bytes)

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

        if telemetry is not None and active_model != self.escalation_model:
            if not telemetry.vram_telemetry_available and not telemetry.ram_telemetry_available:
                return _decision(
                    base_model,
                    False,
                    "resource_telemetry_unavailable_for_escalation",
                    "resource_telemetry_guard",
                )
            if (
                telemetry.vram_telemetry_available
                and telemetry.vram_free_bytes is not None
                and telemetry.vram_free_bytes < self._min_escalation_vram_bytes
            ):
                return _decision(
                    base_model,
                    False,
                    "insufficient_vram_for_escalation_model",
                    "resource_telemetry_guard",
                )
            if (
                telemetry.ram_telemetry_available
                and telemetry.ram_free_bytes is not None
                and telemetry.ram_free_bytes < self._min_escalation_ram_bytes
            ):
                return _decision(
                    base_model,
                    False,
                    "insufficient_ram_for_escalation_model",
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
    "DEFAULT_MIN_ESCALATION_RAM_BYTES",
    "DEFAULT_MIN_ESCALATION_VRAM_BYTES",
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
