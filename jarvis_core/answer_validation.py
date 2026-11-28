"""Deterministic answer validation and self-review diagnostics.

Validates structured JSON, citations, Python syntax (via AST only — never
executing generated code), referenced repository files/symbols, deterministic
contradictions, and missing-information / uncertainty markers.

Never presents heuristic confidence scores as calibrated probabilities.
Distinguishes syntax validity from functional correctness.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from enum import Enum
import json
import re
from typing import Any, Sequence

from .context_intelligence import SelectedContextItem
from .intelligence_router import OutputStructure


_CITATION_RE = re.compile(r"\[([DMRC][1-9][0-9]*)\]")
_PYTHON_FENCE_RE = re.compile(r"```(?:python|py)\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_FILE_REF_RE = re.compile(r"\b([A-Za-z0-9_./-]+\.(?:py|js|mjs|ts|json|md))\b")
_UNCERTAINTY_RE = re.compile(
    r"\b(?:uncertain|cannot\s+verify|not\s+enough\s+(?:information|evidence)|insufficient\s+evidence|unknown|unverified|may\s+not|cannot\s+confirm|JARVIS_ABSTAIN)\b",
    re.I,
)


class ValidationStatus(str, Enum):
    VALID = "valid"
    NEEDS_REVIEW = "needs_review"
    INVALID = "invalid"


class EvidenceQuality(str, Enum):
    STRONG = "strong"
    PARTIAL = "partial"
    WEAK = "weak"
    NONE = "none"


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    severity: str  # "error", "warning"
    message: str
    fixable: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "fixable": self.fixable,
        }


@dataclass(frozen=True)
class ValidationReport:
    status: ValidationStatus
    evidence_quality: EvidenceQuality
    structured_output_valid: bool | None
    citations_valid: bool | None
    cited_labels: tuple[str, ...]
    invalid_citations: tuple[str, ...]
    python_syntax_valid: bool | None
    functional_correctness_verified: bool
    missing_referenced_files: tuple[str, ...]
    contradiction_detected: bool
    uncertainty_expressed: bool
    issues: tuple[ValidationIssue, ...]
    unresolved_uncertainty: tuple[str, ...]

    @property
    def has_fixable_errors(self) -> bool:
        return any(issue.severity == "error" and issue.fixable for issue in self.issues)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "evidence_quality": self.evidence_quality.value,
            "structured_output_valid": self.structured_output_valid,
            "citations_valid": self.citations_valid,
            "cited_labels": list(self.cited_labels),
            "invalid_citations": list(self.invalid_citations),
            "python_syntax_valid": self.python_syntax_valid,
            "functional_correctness_verified": self.functional_correctness_verified,
            "missing_referenced_files": list(self.missing_referenced_files),
            "contradiction_detected": self.contradiction_detected,
            "uncertainty_expressed": self.uncertainty_expressed,
            "issues": [i.to_dict() for i in self.issues],
            "unresolved_uncertainty": list(self.unresolved_uncertainty),
        }


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate_json_key:{k}")
        out[k] = v
    return out


def extract_json_payload(text: str) -> tuple[Any | None, str | None]:
    """Deterministically parse strict JSON (or a single fenced JSON block)."""
    stripped = (text or "").strip()
    if not stripped:
        return None, "empty_response"
    candidate = stripped
    fence = _JSON_FENCE_RE.search(stripped)
    if fence and not stripped.startswith("{") and not stripped.startswith("["):
        candidate = fence.group(1).strip()
    try:
        parsed = json.loads(candidate, object_pairs_hook=_reject_duplicate_keys)
        return parsed, None
    except ValueError as exc:
        return None, str(exc)


def extract_python_blocks(text: str) -> tuple[str, ...]:
    """Extract Python code blocks for static AST syntax checking (never executed)."""
    blocks = [m.group(1).strip() for m in _PYTHON_FENCE_RE.finditer(text or "") if m.group(1).strip()]
    if blocks:
        return tuple(blocks)
    stripped = (text or "").strip()
    if stripped.startswith(("def ", "class ", "import ", "from ")):
        return (stripped,)
    return ()


def check_python_syntax_only(code: str) -> tuple[bool, str | None]:
    """Validate Python syntax using ast.parse only. Never executes code."""
    try:
        ast.parse(code)
        return True, None
    except SyntaxError as exc:
        return False, f"SyntaxError at line {exc.lineno}: {exc.msg}"


class AnswerValidator:
    """Deterministic validator for M10 answers and intermediate candidates."""

    def validate(
        self,
        answer: str,
        *,
        expected_output: OutputStructure = OutputStructure.FREE_TEXT,
        required_json_keys: set[str] | None = None,
        evidence_items: Sequence[SelectedContextItem] = (),
        require_citations: bool = False,
        context_truncated: bool = False,
    ) -> ValidationReport:
        issues: list[ValidationIssue] = []
        uncertainty_notes: list[str] = []
        text = (answer or "").strip()

        if not text:
            issues.append(ValidationIssue("empty_answer", "error", "Model returned an empty answer.", fixable=True))
            return ValidationReport(
                status=ValidationStatus.INVALID,
                evidence_quality=EvidenceQuality.NONE,
                structured_output_valid=False if expected_output is OutputStructure.JSON else None,
                citations_valid=False if require_citations else None,
                cited_labels=(),
                invalid_citations=(),
                python_syntax_valid=False if expected_output is OutputStructure.CODE else None,
                functional_correctness_verified=False,
                missing_referenced_files=(),
                contradiction_detected=False,
                uncertainty_expressed=False,
                issues=tuple(issues),
                unresolved_uncertainty=("Model produced no answer.",),
            )

        # 1. Structured JSON validation.
        structured_valid: bool | None = None
        if expected_output is OutputStructure.JSON or required_json_keys is not None:
            parsed, err = extract_json_payload(text)
            if err is not None or not isinstance(parsed, dict):
                structured_valid = False
                issues.append(
                    ValidationIssue("invalid_json", "error", f"Expected valid JSON object: {err or 'not_object'}", fixable=True)
                )
            elif required_json_keys is not None and not required_json_keys.issubset(parsed.keys()):
                structured_valid = False
                missing = sorted(required_json_keys - set(parsed.keys()))
                issues.append(
                    ValidationIssue("missing_json_keys", "error", f"Missing required JSON keys: {', '.join(missing)}", fixable=True)
                )
            else:
                structured_valid = True

        # 2. Citation & evidence verification.
        issued_labels = {item.label for item in evidence_items}
        cited = tuple(dict.fromkeys(_CITATION_RE.findall(text)))
        invalid_cited = tuple(lbl for lbl in cited if lbl not in issued_labels) if issued_labels else ()
        citations_valid: bool | None = None
        if issued_labels or require_citations:
            if invalid_cited:
                citations_valid = False
                issues.append(
                    ValidationIssue(
                        "invalid_citation_label",
                        "error",
                        f"Answer cited non-existent evidence label(s): {', '.join(invalid_cited)}",
                        fixable=True,
                    )
                )
            elif require_citations and not cited and "JARVIS_ABSTAIN" not in text:
                citations_valid = False
                issues.append(
                    ValidationIssue(
                        "missing_citations",
                        "error",
                        "Answer did not cite any supplied evidence labels.",
                        fixable=True,
                    )
                )
            else:
                citations_valid = True

        # 3. Python syntax validation (static AST only — never executed!).
        python_syntax_valid: bool | None = None
        code_blocks = extract_python_blocks(text)
        if code_blocks:
            all_ok = True
            for idx, block in enumerate(code_blocks, 1):
                ok, err = check_python_syntax_only(block)
                if not ok:
                    all_ok = False
                    issues.append(
                        ValidationIssue("python_syntax_error", "error", f"Code block {idx}: {err}", fixable=True)
                    )
            python_syntax_valid = all_ok
            uncertainty_notes.append(
                "Python syntax was checked statically with ast.parse; runtime functional correctness was not executed."
            )
        elif expected_output is OutputStructure.CODE:
            python_syntax_valid = None
            uncertainty_notes.append("No fenced Python code block was detected for static syntax verification.")

        # 4. Referenced repository file validation against supplied evidence.
        known_paths = {item.relative_path for item in evidence_items if item.relative_path}
        known_basenames = {p.rsplit("/", 1)[-1] for p in known_paths}
        missing_files: list[str] = []
        if known_paths:
            for ref in dict.fromkeys(_FILE_REF_RE.findall(text)):
                base = ref.rsplit("/", 1)[-1]
                if ref not in known_paths and base not in known_basenames:
                    missing_files.append(ref)
            if missing_files:
                issues.append(
                    ValidationIssue(
                        "unverified_file_reference",
                        "warning",
                        f"Referenced file(s) not present in supplied evidence: {', '.join(missing_files[:5])}",
                        fixable=True,
                    )
                )

        # 5. Deterministic self-contradiction check (e.g. stating both "Yes, ..." and "No, ..." as direct polarity).
        contradiction_detected = False
        first_line = text.splitlines()[0].strip().lower()
        if re.match(r"^yes\b", first_line) and re.search(r"\b(?:actually,\s*no|the\s+answer\s+is\s+no|it\s+is\s+not\s+certain)\b", text, re.I):
            contradiction_detected = True
            issues.append(
                ValidationIssue("self_contradiction", "error", "Answer starts with 'yes' but contradicts itself later.", fixable=True)
            )
        elif re.match(r"^no\b", first_line) and re.search(r"\b(?:actually,\s*yes|the\s+answer\s+is\s+yes|it\s+is\s+certain)\b", text, re.I):
            contradiction_detected = True
            issues.append(
                ValidationIssue("self_contradiction", "error", "Answer starts with 'no' but contradicts itself later.", fixable=True)
            )

        # 6. Uncertainty & evidence quality assessment.
        uncertainty_expressed = bool(_UNCERTAINTY_RE.search(text))
        if context_truncated:
            uncertainty_notes.append("Input context was truncated to stay within conservative token limits.")
        if not evidence_items:
            evidence_quality = EvidenceQuality.NONE
        elif cited and not invalid_cited and not context_truncated:
            evidence_quality = EvidenceQuality.STRONG
        elif cited and not invalid_cited:
            evidence_quality = EvidenceQuality.PARTIAL
        else:
            evidence_quality = EvidenceQuality.WEAK

        has_error = any(i.severity == "error" for i in issues)
        has_warning = any(i.severity == "warning" for i in issues)
        if has_error:
            status = ValidationStatus.INVALID
        elif has_warning or context_truncated:
            status = ValidationStatus.NEEDS_REVIEW
        else:
            status = ValidationStatus.VALID

        return ValidationReport(
            status=status,
            evidence_quality=evidence_quality,
            structured_output_valid=structured_valid,
            citations_valid=citations_valid,
            cited_labels=cited,
            invalid_citations=invalid_cited,
            python_syntax_valid=python_syntax_valid,
            functional_correctness_verified=False,
            missing_referenced_files=tuple(missing_files),
            contradiction_detected=contradiction_detected,
            uncertainty_expressed=uncertainty_expressed,
            issues=tuple(issues),
            unresolved_uncertainty=tuple(uncertainty_notes),
        )


__all__ = [
    "AnswerValidator",
    "EvidenceQuality",
    "ValidationIssue",
    "ValidationReport",
    "ValidationStatus",
    "check_python_syntax_only",
    "extract_json_payload",
    "extract_python_blocks",
]
