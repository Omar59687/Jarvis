"""Deterministic answer validation and self-review diagnostics.

Validates structured JSON, citations, Python syntax & basic AST structure
(via `ast.parse` only — never executing generated code), referenced repository
files, deterministic arithmetic/numeric consistency, explicit EN/AR polarity
contradictions, and EN/AR uncertainty/abstention markers.

Heuristic limitations (explicit):
- Syntax validity (`ast.parse`) does NOT prove runtime or functional correctness.
- Numeric consistency only checks explicit simple arithmetic equalities
  (e.g. `a + b = c`) and conflicting explicit final-answer declarations; it
  cannot verify general symbolic proofs or domain math.
- Polarity contradiction checks detect only direct self-reversals in English
  and Arabic; subtle semantic contradictions require human or test verification.
- Never presents heuristic validation labels as calibrated probabilities.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from enum import Enum
import json
import math
import re
from typing import Any, Sequence

from .context_intelligence import SelectedContextItem
from .intelligence_router import OutputStructure


_CITATION_RE = re.compile(r"\[([DMRC][1-9][0-9]*)\]")
_PYTHON_FENCE_RE = re.compile(r"```(?:python|py)\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_FILE_REF_RE = re.compile(r"\b([A-Za-z0-9_./-]+\.(?:py|js|mjs|ts|json|md))\b")
_UNCERTAINTY_RE = re.compile(
    r"(?:\b(?:uncertain|cannot\s+verify|not\s+enough\s+(?:information|evidence)|insufficient\s+(?:information|evidence)|unknown|unverified|cannot\s+confirm|do\s+not\s+know|don't\s+know|not\s+provided|not\s+in\s+the\s+(?:context|evidence)|JARVIS_ABSTAIN)\b"
    r"|(?:غير\s+مؤكد|لا\s+توجد\s+معلومات\s+كافية|معلومات\s+غير\s+كافية|لا\s+يمكن(?:ني)?\s+التحقق|غير\s+معروف|غير\s+مذكور|لا\s+أعرف|لا\s+توجد\s+أدلة\s+كافية))",
    re.I,
)
_FINAL_NUM_RE = re.compile(
    r"(?im)^\s*(?:\*\*)?(?:final\s+answer|final\s+result|الإجابة\s+النهائية|النتيجة\s+النهائية)(?::\*\*|\*\*\s*:|\s*:)\s*`?(-?\d+(?:\.\d+)?)`?\s*$"
)
_SIMPLE_ARITH_RE = re.compile(
    r"(?<![\w.])(-?\d+(?:\.\d+)?)\s*([+\-*])\s*(-?\d+(?:\.\d+)?)\s*=\s*(-?\d+(?:\.\d+)?)(?!\w|\.\d)"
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
    numeric_consistency_valid: bool | None = None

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
            "numeric_consistency_valid": self.numeric_consistency_valid,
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
    if stripped.startswith(("def ", "class ", "import ", "from ", "async def ")):
        return (stripped,)
    return ()


def check_python_syntax_only(code: str) -> tuple[bool, str | None]:
    """Validate Python syntax using ast.parse only. Never executes code."""
    try:
        ast.parse(code)
        return True, None
    except SyntaxError as exc:
        return False, f"SyntaxError at line {exc.lineno}: {exc.msg}"


def _is_placeholder_python_ast(code: str) -> bool:
    """Detect stub-only functions/classes (only `pass` / `...`) via AST without execution."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    defs = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    if not defs:
        return False
    for node in defs:
        body = [
            stmt for stmt in node.body
            if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str))
        ]
        if not body:
            continue
        if all(
            isinstance(stmt, ast.Pass)
            or (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis)
            for stmt in body
        ):
            return True
    return False


def _check_numeric_consistency(text: str) -> tuple[bool | None, list[str]]:
    """Deterministically verify explicit simple arithmetic equalities and final numeric claims."""
    errors: list[str] = []
    checked_any = False

    final_nums = _FINAL_NUM_RE.findall(text)
    if len(final_nums) >= 2:
        checked_any = True
        parsed_vals = [float(x) for x in final_nums]
        if any(not math.isclose(v, parsed_vals[0], rel_tol=1e-9, abs_tol=1e-9) for v in parsed_vals[1:]):
            errors.append(f"Conflicting explicit final numeric answers: {', '.join(final_nums[:4])}")

    # Skip code fences so code assignments (`x = 1`) are never misread as arithmetic claims.
    prose_only = _PYTHON_FENCE_RE.sub("", text)
    for match in _SIMPLE_ARITH_RE.finditer(prose_only):
        a_s, op, b_s, c_s = match.groups()
        try:
            a, b, claimed = float(a_s), float(b_s), float(c_s)
        except ValueError:
            continue
        checked_any = True
        expected = a + b if op == "+" else (a - b if op == "-" else a * b)
        if not math.isclose(expected, claimed, rel_tol=1e-6, abs_tol=1e-6):
            errors.append(f"Arithmetic mismatch in '{a_s} {op} {b_s} = {c_s}' (expected {expected:g})")
            if len(errors) >= 3:
                break

    if not checked_any:
        return None, []
    return (len(errors) == 0), errors


def _detect_direct_polarity_contradiction(text: str) -> str | None:
    """Detect direct EN/AR polarity self-reversals (conservative heuristic only)."""
    first_line = text.splitlines()[0].strip()
    first_lower = first_line.lower()
    if re.match(r"^yes\b", first_lower) and re.search(
        r"\b(?:actually,\s*no|the\s+(?:final\s+)?answer\s+is\s+no|in\s+fact,\s*no|cannot\s+be\s+yes)\b",
        text,
        re.I,
    ):
        return "Answer opens with 'yes' but explicitly reverses polarity to 'no'."
    if re.match(r"^no\b", first_lower) and re.search(
        r"\b(?:actually,\s*yes|the\s+(?:final\s+)?answer\s+is\s+yes|in\s+fact,\s*yes|cannot\s+be\s+no)\b",
        text,
        re.I,
    ):
        return "Answer opens with 'no' but explicitly reverses polarity to 'yes'."
    if re.match(r"^نعم(?:\b|[\s،,.!:])", first_line) and re.search(
        r"(?:في\s+الواقع[،,]?\s*لا|الإجابة\s+(?:الصحيحة\s+|النهائية\s+)?هي\s+لا|بل\s+لا\b)",
        text,
    ):
        return "Answer opens with Arabic 'نعم' but explicitly reverses polarity to 'لا'."
    if re.match(r"^لا(?:\b|[\s،,.!:])", first_line) and re.search(
        r"(?:في\s+الواقع[،,]?\s*نعم|الإجابة\s+(?:الصحيحة\s+|النهائية\s+)?هي\s+نعم|بل\s+نعم\b)",
        text,
    ):
        return "Answer opens with Arabic 'لا' but explicitly reverses polarity to 'نعم'."
    return None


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
                numeric_consistency_valid=None,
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

        # 3. Python syntax & AST structure validation (static AST only — never executed!).
        python_syntax_valid: bool | None = None
        code_blocks = extract_python_blocks(text)
        unclosed_fence = bool(
            re.search(r"```(?:python|py)?\s*\n", text, re.I)
            and (len(re.findall(r"```", text)) % 2 == 1)
        )
        if unclosed_fence:
            python_syntax_valid = False
            issues.append(
                ValidationIssue(
                    "unclosed_python_fence",
                    "error",
                    "Python code block appears truncated or missing its closing ``` fence.",
                    fixable=True,
                )
            )
        elif code_blocks:
            all_ok = True
            has_stub = False
            for idx, block in enumerate(code_blocks, 1):
                ok, err = check_python_syntax_only(block)
                if not ok:
                    all_ok = False
                    issues.append(
                        ValidationIssue("python_syntax_error", "error", f"Code block {idx}: {err}", fixable=True)
                    )
                elif _is_placeholder_python_ast(block):
                    has_stub = True
            python_syntax_valid = all_ok
            if has_stub and expected_output is OutputStructure.CODE:
                issues.append(
                    ValidationIssue(
                        "placeholder_code_stub",
                        "warning",
                        "Python code block contains a placeholder-only function/class body.",
                        fixable=True,
                    )
                )
            uncertainty_notes.append(
                "Python syntax was checked statically with ast.parse; runtime functional correctness was not executed."
            )
        elif expected_output is OutputStructure.CODE:
            uncertainty_hint = bool(_UNCERTAINTY_RE.search(text))
            if uncertainty_hint:
                python_syntax_valid = None
            else:
                python_syntax_valid = False
                issues.append(
                    ValidationIssue(
                        "missing_python_code_block",
                        "error",
                        "Expected a syntactically valid ```python fenced code block.",
                        fixable=True,
                    )
                )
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

        # 5. Deterministic numeric consistency check.
        numeric_valid, numeric_errors = _check_numeric_consistency(text)
        for num_err in numeric_errors:
            issues.append(ValidationIssue("numeric_inconsistency", "error", num_err, fixable=True))

        # 6. Direct EN/AR polarity contradiction check.
        contradiction_msg = _detect_direct_polarity_contradiction(text)
        contradiction_detected = contradiction_msg is not None
        if contradiction_msg is not None:
            issues.append(ValidationIssue("self_contradiction", "error", contradiction_msg, fixable=True))

        # 7. Uncertainty & evidence quality assessment.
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
            numeric_consistency_valid=numeric_valid,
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
