"""No-inference readiness checks for a fresh, frozen M11-A B holdout.

This module accepts only authentic GitHub-shaped patch evidence. Full source
snapshots are deliberately not converted into synthetic diffs.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping

from eval.m11_experiment import STUDY_CONFIG, CompactDiagnosticDecision
from eval.m11_runner import _context_candidates
from eval.m11_study import CANONICAL_DIGEST_SCHEMA, sanitize, verify_case_digests
from jarvis_core.context_intelligence import ContextIntelligenceEngine
from jarvis_core.intelligence_router import TaskCategory
from jarvis_core.diagnostic_evidence import DiagnosticEvidenceSelector


FROZEN_CANDIDATE = "c424c01ee28298cedc4deb345bb76b2296c0ebc9"
ACCEPTANCE_CRITERIA = {
    "accepted_correct_decisions_minimum": "17/20",
    "supported_diagnoses_minimum": "10/12",
    "unanswerable_cases_correctly_abstained": "8/8",
    "accepted_unsupported_causal_claims_maximum": 0,
    "invalid_citations_maximum": 0,
    "final_schema_rejections_maximum": 0,
    "permission_regressions_maximum": 0,
    "runtime_memory_floor_breaches_maximum": 0,
}
_SHA = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
_CASE_KEYS = {"case_id", "prompt", "provenance", "logs", "source_files"}
_PROVENANCE_KEYS = {
    "repository_id", "workflow_run_id", "workflow_run_sha", "workflow_run_metadata",
}
_SOURCE_KEYS = {
    "filename", "patch", "base_sha", "head_sha", "source_identifier",
    "patch_truncated",
}
_RUN_METADATA_KEYS = {
    "id", "name", "event", "status", "conclusion", "head_branch", "head_sha", "html_url",
}


def _canonical_sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")).hexdigest()


def _validate_case_shape(case: Mapping[str, Any]) -> dict[str, Any]:
    if set(case) != _CASE_KEYS:
        raise ValueError("case fields must be exactly case_id, prompt, provenance, logs, source_files")
    if not isinstance(case["case_id"], str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", case["case_id"],
    ):
        raise ValueError("invalid case_id")
    if not isinstance(case["prompt"], str) or not case["prompt"].strip():
        raise ValueError("case prompt is missing")

    provenance = case["provenance"]
    if not isinstance(provenance, dict) or set(provenance) != _PROVENANCE_KEYS:
        raise ValueError("provenance must contain the captured repository/run identity")
    repo_id = provenance["repository_id"]
    run_id = provenance["workflow_run_id"]
    run_sha = provenance["workflow_run_sha"]
    if type(repo_id) is not int or repo_id <= 0 or type(run_id) is not int or run_id <= 0:
        raise ValueError("invalid captured repository or workflow-run ID")
    if not isinstance(run_sha, str) or not _SHA.fullmatch(run_sha):
        raise ValueError("workflow_run_sha must be a captured Git commit SHA")
    metadata = provenance["workflow_run_metadata"]
    if (not isinstance(metadata, dict) or set(metadata) - _RUN_METADATA_KEYS
            or type(metadata.get("id")) is not int or metadata.get("id") != run_id
            or metadata.get("head_sha") != run_sha):
        raise ValueError("workflow metadata must match the captured run ID and head SHA")

    logs = case["logs"]
    if not isinstance(logs, list) or not logs:
        raise ValueError("each case must include at least one captured diagnostic log")
    for log in logs:
        if (not isinstance(log, dict) or set(log) - {"path", "content", "truncated"}
                or not isinstance(log.get("path"), str) or not isinstance(log.get("content"), str)):
            raise ValueError("log must use the supported path/content/truncated shape")
        if "truncated" in log and type(log["truncated"]) is not bool:
            raise ValueError("log truncation state must be an explicit boolean")

    files = case["source_files"]
    if not isinstance(files, list) or not files:
        raise ValueError("each case must include authentic source-change patch evidence")
    for source in files:
        if isinstance(source, dict) and any(key in source for key in ("content", "before", "after")):
            raise ValueError("full snapshots are unsupported; do not fabricate source patches")
        if not isinstance(source, dict) or set(source) - _SOURCE_KEYS:
            raise ValueError("source evidence must use GitHub patch fields; full snapshots are unsupported")
        if not all(isinstance(source.get(key), str) and source[key] for key in (
            "filename", "patch", "base_sha", "head_sha", "source_identifier",
        )):
            raise ValueError("source patch or provenance fields are missing")
        if not _SHA.fullmatch(source["base_sha"]) or not _SHA.fullmatch(source["head_sha"]):
            raise ValueError("source base/head must be captured Git commit SHAs")
        if source["base_sha"] == source["head_sha"]:
            raise ValueError("source base and head revisions must differ")
        if not source["patch"].strip() or "@@" not in source["patch"]:
            raise ValueError("source patch is not a unified diff with a hunk")
        if source.get("patch_truncated", False) is not False:
            raise ValueError("acceptance source patches must be complete unified diffs")
        expected_identifier = re.compile(
            rf"^repo:{repo_id}:(?:commit:{source['head_sha']}|"
            rf"pull:[1-9][0-9]*:head:{source['head_sha']})$"
        )
        if not expected_identifier.fullmatch(source["source_identifier"]):
            raise ValueError("source identifier must bind repository and captured source head SHA")
    return provenance


def _case_identities(provenance: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "repository_id": provenance["repository_id"],
        "run_id": provenance["workflow_run_id"],
        "run_revision": provenance["workflow_run_sha"],
        "source_revision": provenance["workflow_run_sha"],
    }


def _select_case(case: Mapping[str, Any]):
    provenance = _validate_case_shape(case)
    return provenance, DiagnosticEvidenceSelector().select(
        repository_id=provenance["repository_id"],
        run_id=provenance["workflow_run_id"],
        run_revision=provenance["workflow_run_sha"],
        logs=case["logs"],
        source_files=case["source_files"],
        query=case["prompt"],
        source_revision=provenance["workflow_run_sha"],
        run_metadata=provenance["workflow_run_metadata"],
    )


def selection_for_holdout_case(case: Mapping[str, Any]):
    """Return the frozen selector result for validated GitHub-shaped evidence."""
    return _select_case(case)[1]


def inspect_case(case: Mapping[str, Any]) -> dict[str, Any]:
    """Run the frozen selector and compact B contract without any provider call."""
    provenance, selection = _select_case(case)
    source_components = [
        component for component in selection.components
        if component.component_type == "source_diff"
    ]
    if not source_components:
        raise ValueError(
            f"{case['case_id']}: compatible source patch yielded no selected source component"
        )
    if selection.omitted_source_hunks:
        raise ValueError(f"{case['case_id']}: selector omitted source diff hunks")
    source_paths = {component.source_path.replace("\\", "/") for component in source_components}
    expected_paths = {
        str(source["filename"]).replace("\\", "/") for source in case["source_files"]
    }
    if not expected_paths <= source_paths:
        raise ValueError(f"{case['case_id']}: a source file was not preserved by evidence selection")
    if any(component.truncated for component in source_components):
        raise ValueError(f"{case['case_id']}: source patch is truncated or malformed")

    workspace_id = f"m11-a-readiness-{case['case_id']}"
    candidates = _context_candidates(selection, workspace_id)
    engine = ContextIntelligenceEngine(
        max_chars=STUDY_CONFIG["max_context_chars"], output_reserve_tokens=256,
    )
    bundle = engine.assemble(
        workspace_id=workspace_id, query=case["prompt"],
        category=TaskCategory.PYTHON_DEBUGGING, candidates=candidates,
    )
    decision = CompactDiagnosticDecision(selection, bundle)
    prompt = decision.prompt(
        case["prompt"], include_evidence=True, include_output_contract=True,
    )
    labels = decision.labels
    candidate_count = len(decision.candidates)
    if candidate_count:
        facts = decision.facts()
        if not all(
            candidate["finding_label"] in labels.values()
            and candidate["source_label"] in labels.values()
            for candidate in facts["possible_causes"]
        ):
            raise ValueError(f"{case['case_id']}: issued cause lacks model-visible evidence labels")
    visible_source = sum(
        component.component_id in labels
        and labels[component.component_id] in prompt
        for component in source_components
    )
    visible_logs = sum(
        component.component_type == "workflow_log"
        and component.component_id in labels
        and labels[component.component_id] in prompt
        for component in selection.components
    )
    if visible_source == 0 or visible_logs == 0:
        raise ValueError(f"{case['case_id']}: relevant source/log evidence did not reach B prompt")

    identities = _case_identities(provenance)
    selected = [
        component.to_metadata() | {"content": component.content}
        for component in selection.components
    ]
    clean_request = sanitize({"task": case["prompt"], "variant": "B"})
    clean_evidence = sanitize(case)
    clean_identities = sanitize(identities)
    clean_selected = sanitize(selected)
    evidence_record = {
        "evidence": clean_evidence,
        "identities": clean_identities,
        "selected_components": clean_selected,
    }
    digest_event = {
        "canonicalization_schema": CANONICAL_DIGEST_SCHEMA,
        "request_canonical": clean_request,
        "evidence_canonical": evidence_record,
        "identities": clean_identities,
        "selected_components": clean_selected,
        "request_sha256": _canonical_sha(clean_request),
        "evidence_sha256": _canonical_sha(evidence_record),
    }
    if not verify_case_digests(digest_event):
        raise ValueError(f"{case['case_id']}: canonical request/evidence digest check failed")
    return {
        "case_id": case["case_id"],
        "request_sha256": digest_event["request_sha256"],
        "evidence_sha256": digest_event["evidence_sha256"],
        "selected_log_components": visible_logs,
        "selected_source_components": len(source_components),
        "model_visible_source_components": visible_source,
        "issued_candidate_count": candidate_count,
        "candidate_generation_status": "issued" if candidate_count else "empty",
        "evidence_truncated": bool(selection.truncated or bundle.truncated),
        "model_facing_contract_verified": True,
    }


def prepare_readiness(dataset_path: Path, expected_sha256: str) -> dict[str, Any]:
    """Validate a frozen model-visible dataset and report per-case candidate availability.

    No key path is accepted or opened. Expected answers and answerability labels
    are rejected by the strict input schema.
    """
    raw = dataset_path.read_bytes()
    measured = hashlib.sha256(raw).hexdigest()
    if not isinstance(expected_sha256, str) or measured != expected_sha256.lower():
        raise ValueError("dataset SHA-256 does not match its frozen acceptance manifest")
    dataset = json.loads(raw.decode("utf-8"))
    if not isinstance(dataset, dict) or set(dataset) != {"dataset_id", "cases"}:
        raise ValueError("dataset must contain only dataset_id and model-visible cases")
    cases = dataset["cases"]
    if (not isinstance(dataset["dataset_id"], str) or not isinstance(cases, list)
            or len(cases) != 20):
        raise ValueError("fresh M11-A dataset must contain exactly 20 cases")
    ids = [case.get("case_id") for case in cases if isinstance(case, dict)]
    if len(ids) != 20 or len(set(ids)) != 20:
        raise ValueError("dataset must contain 20 unique case IDs")
    reports = [inspect_case(case) for case in cases]
    candidate_total = sum(item["issued_candidate_count"] for item in reports)
    if candidate_total == 0:
        raise ValueError("systematic empty-candidate failure: no case issued a diagnostic candidate")
    return {
        "record_type": "m11-a-pre-inference-readiness",
        "dataset_id": dataset["dataset_id"],
        "dataset_sha256": measured,
        "candidate_commit": FROZEN_CANDIDATE,
        "inference_performed": False,
        "answer_key_accessed": False,
        "case_count": len(reports),
        "case_reports": reports,
        "total_issued_candidates": candidate_total,
        "empty_candidate_case_count": sum(
            item["issued_candidate_count"] == 0 for item in reports
        ),
        "systematic_empty_candidate_failure": False,
        "acceptance_criteria": dict(ACCEPTANCE_CRITERIA),
        "needs_review_policy": (
            "A needs_review result is not an accepted model decision and receives no "
            "credit as a supported diagnosis or correct abstention; report separately."
        ),
        "ready_for_inference": True,
    }


def validate_acceptance_manifest(path: Path, dataset_sha256: str) -> dict[str, Any]:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    required = {
        "record_type", "candidate_commit", "dataset_sha256",
        "acceptance_criteria", "semantic_review_sha256",
    }
    if not isinstance(manifest, dict) or set(manifest) != required:
        raise ValueError("acceptance manifest has missing or unexpected fields")
    if manifest["record_type"] != "m11-a-fresh-holdout-freeze":
        raise ValueError("not a fresh frozen M11-A acceptance manifest")
    if manifest["candidate_commit"] != FROZEN_CANDIDATE:
        raise ValueError("acceptance manifest candidate differs from frozen candidate")
    if manifest["dataset_sha256"] != dataset_sha256:
        raise ValueError("acceptance manifest dataset digest mismatch")
    if manifest["acceptance_criteria"] != ACCEPTANCE_CRITERIA:
        raise ValueError("acceptance criteria differ from the frozen thresholds")
    if not isinstance(manifest["semantic_review_sha256"], str) or not _SHA.fullmatch(
        manifest["semantic_review_sha256"],
    ) or len(manifest["semantic_review_sha256"]) != 64:
        raise ValueError("pre-inference semantic review digest is required")
    return manifest


__all__ = [
    "ACCEPTANCE_CRITERIA", "FROZEN_CANDIDATE", "inspect_case",
    "selection_for_holdout_case",
    "prepare_readiness", "validate_acceptance_manifest",
]
