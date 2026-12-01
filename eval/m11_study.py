"""Opt-in, sanitized, resumable records for the M11 engineering study.

Evaluation-only: production services do not construct a recorder or enable
reasoning trace callbacks by default.
"""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Mapping


STUDY_DIR = Path(__file__).resolve().parent / "results" / "m11_skill_agent_study"
MAX_ARTIFACT_BYTES = 2_000_000
MAX_TEXT_CHARS = 80_000
CANONICAL_DIGEST_SCHEMA = "sanitized-json-sortkeys-utf8-v1"
_SENSITIVE_KEY = re.compile(
    r"(?i)(authorization|cookie|session|access[_-]?token|refresh[_-]?token|"
    r"client[_-]?secret|password|private[_-]?key|credential|api[_-]?key)"
)
_SECRET_TEXT = (
    re.compile(r"(?i)\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"(?i)\b(?:bearer|token|password|secret|api[_-]?key)\s*[:=]\s*[^\s,;\"']+"),
    re.compile(r"(?i)([\"']?(?:token|password|secret|api[_-]?key)[\"']?\s*:\s*[\"']?)[^\"'\\s,;]+"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"(?i)\b(?:authorization|proxy-authorization|cookie|set-cookie)\s*:\s*[^\r\n]+"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*"),
    re.compile(r"(?i)\b(?:session|sessionid|session_id|csrf|xsrf)\s*[:=]\s*[^\s,;\"']+"),
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sanitize(value: Any, *, key: str = "") -> Any:
    """Bound and redact known credential/session forms before persistence."""
    if _SENSITIVE_KEY.search(key):
        return "[REDACTED]"
    if is_dataclass(value):
        value = asdict(value)
    if isinstance(value, Mapping):
        return {str(k)[:128]: sanitize(v, key=str(k))
                for k, v in list(value.items())[:2_000]}
    if isinstance(value, (list, tuple)):
        return [sanitize(item) for item in value[:2_000]]
    if isinstance(value, str):
        text = value[:MAX_TEXT_CHARS]
        for pattern in _SECRET_TEXT:
            text = pattern.sub("[REDACTED_SECRET]", text)
        return text
    if value is None or type(value) in (bool, int, float):
        return value
    return str(value)[:2_000]


def _canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def verify_case_digests(event: Mapping[str, Any]) -> bool:
    """Independently validate a persisted case_started event's canonical inputs."""
    try:
        payload = event.get("payload", event)
        if not isinstance(payload, Mapping):
            return False
        if payload.get("canonicalization_schema") != CANONICAL_DIGEST_SCHEMA:
            return False
        request = payload["request_canonical"]
        evidence = payload["evidence_canonical"]
        if not isinstance(evidence, Mapping):
            return False
        if evidence.get("identities") != payload.get("identities"):
            return False
        if evidence.get("selected_components") != payload.get("selected_components"):
            return False
        request_hash = _sha256(_canonical_json(request))
        evidence_hash = _sha256(_canonical_json(evidence))
        return (
            request_hash == payload.get("request_sha256")
            and evidence_hash == payload.get("evidence_sha256")
        )
    except (KeyError, TypeError, ValueError, UnicodeEncodeError):
        return False


class StudyRecorder:
    """Atomic per-configuration recorder with configuration-bound resume."""

    def __init__(self, configuration: Mapping[str, Any], *,
                 root: Path = STUDY_DIR, run_id: str = "study") -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", run_id):
            raise ValueError("invalid study run id")
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.configuration = sanitize(configuration)
        encoded_config = json.dumps(self.configuration, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False).encode("utf-8")
        self.configuration_sha256 = _sha256(encoded_config)
        self.path = (self.root / f"{run_id}-{self.configuration_sha256[:16]}.json").resolve()
        if self.path.parent != self.root:
            raise ValueError("study artifact path escaped configured root")
        self.data: dict[str, Any] = {
            "schema_version": 1, "run_id": run_id,
            "configuration": self.configuration,
            "configuration_sha256": self.configuration_sha256, "events": [],
        }
        if self.path.exists():
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            if (saved.get("configuration_sha256") != self.configuration_sha256
                    or saved.get("schema_version") != 1
                    or not isinstance(saved.get("events"), list)):
                raise ValueError("study checkpoint is invalid or configuration-mismatched")
            self.data = saved

    def event(self, event_type: str, payload: Mapping[str, Any]) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", event_type):
            raise ValueError("invalid event type")
        self.data["events"].append({"type": event_type, "payload": sanitize(payload)})
        self.checkpoint()

    def begin_case(self, case_id: str, *, request: Any, evidence: Any,
                   identities: Mapping[str, Any], selected_components: Any,
                   budgets: Mapping[str, Any]) -> dict[str, str]:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", case_id):
            raise ValueError("invalid study case id")
        clean_request = sanitize(request)
        clean_evidence = sanitize(evidence)
        clean_identities = sanitize(identities)
        clean_components = sanitize(selected_components)
        clean_evidence_record = {
            "evidence": clean_evidence, "identities": clean_identities,
            "selected_components": clean_components,
        }
        hashes = {"request_sha256": _sha256(_canonical_json(clean_request)),
                  "evidence_sha256": _sha256(_canonical_json(clean_evidence_record))}
        existing = self.case_started(case_id)
        if existing is not None:
            if not verify_case_digests(existing):
                raise ValueError("stored case canonical input digests are invalid or unverifiable")
            if (existing.get("request_sha256") != hashes["request_sha256"]
                    or existing.get("evidence_sha256") != hashes["evidence_sha256"]):
                raise ValueError("study case checkpoint request/evidence mismatch")
            return hashes
        self.event("case_started", {
            "case_id": case_id, **hashes,
            "canonicalization_schema": CANONICAL_DIGEST_SCHEMA,
            "request_canonical": clean_request,
            "evidence_canonical": clean_evidence_record,
            "identities": clean_identities,
            "selected_components": clean_components,
            "budgets": sanitize(budgets),
        })
        return hashes

    def case_started(self, case_id: str) -> dict[str, Any] | None:
        for event in self.data["events"]:
            if (event.get("type") == "case_started"
                    and event.get("payload", {}).get("case_id") == case_id):
                return event["payload"]
        return None

    def completed_case(self, case_id: str, hashes: Mapping[str, str]) -> dict[str, Any] | None:
        started = self.case_started(case_id)
        if started is None:
            return None
        if not verify_case_digests(started):
            raise ValueError("stored case canonical input digests are invalid or unverifiable")
        if any(started.get(key) != hashes.get(key)
               for key in ("request_sha256", "evidence_sha256")):
            raise ValueError("study resume case digest mismatch")
        for event in reversed(self.data["events"]):
            if (event.get("type") == "case_completed"
                    and event.get("payload", {}).get("case_id") == case_id):
                return event["payload"]
        return None

    def finish_case(self, case_id: str, *, final_result: Any,
                    metrics: Mapping[str, Any]) -> None:
        self.event("case_completed", {
            "case_id": case_id,
            "final_result": sanitize(final_result),
            "metrics": sanitize(metrics),
        })

    def trace_callback(self, event_type: str, payload: dict[str, Any]) -> None:
        self.event(event_type, payload)

    def checkpoint(self) -> None:
        encoded = json.dumps(self.data, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_ARTIFACT_BYTES:
            raise ValueError("study artifact size limit exceeded")
        descriptor, temporary = tempfile.mkstemp(
            prefix=f".{self.path.stem}.", suffix=".tmp", dir=self.root
        )
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


__all__ = [
    "CANONICAL_DIGEST_SCHEMA", "MAX_ARTIFACT_BYTES", "STUDY_DIR",
    "StudyRecorder", "sanitize", "verify_case_digests",
]
