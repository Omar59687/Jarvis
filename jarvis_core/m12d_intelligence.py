"""M12-D durable reports, approved website origins, and inert skill knowledge."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from uuid import uuid4

from jarvis_core.repository_intelligence import RepositoryIntelligenceService
from jarvis_core.storage import AccessDenied, Database, Permission
from jarvis_core.website_intelligence import (
    WebsiteAnalysisError, WebsiteFetchPolicy, analyze_website_snapshot, canonical_origin,
    fetch_authorized_site, normalize_https_url,
)

MAX_REPORT_BYTES = 1_000_000
MAX_REPORTS_PER_SCOPE = 100
MAX_SKILL_BYTES = 65_536
MAX_SKILL_REVISIONS_PER_SCOPE = 200
MAX_WEBSITE_TARGETS_PER_SCOPE = 100
_SKILL_KEY = re.compile(r"^[a-z0-9][a-z0-9._-]{0,99}$")
_SKILL_VERSION = re.compile(r"^(?:0|[1-9]\d{0,4})\.(?:0|[1-9]\d{0,4})\.(?:0|[1-9]\d{0,4})(?:-[a-zA-Z0-9.-]{1,20})?$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _website_snapshot_digest(evidence: list[dict[str, object]]) -> str:
    material = [(item["kind"], item["sha256"]) for item in evidence]
    return hashlib.sha256(_json(material).encode("utf-8")).hexdigest()


class M12DIntelligenceService:
    def __init__(self, database: Database, repositories):
        self.db = database
        self.repositories = repositories
        self.repository_intelligence = RepositoryIntelligenceService(database, repositories)

    def analyze_repository(self, actor_id: str, workspace_id: str, repository_id: str,
                           *, project_id: str | None = None, persist: bool = True) -> dict[str, object]:
        report = self.repository_intelligence.analyze(actor_id, workspace_id, repository_id)
        if persist:
            report["report_id"] = self.save_report(actor_id, workspace_id, "repository", report,
                                                   str(report["snapshot_sha256"]), project_id=project_id)
        return report

    def register_website_target(self, actor_id: str, workspace_id: str, url: str,
                                *, confirmed: bool) -> dict[str, object]:
        if confirmed is not True:
            raise WebsiteAnalysisError("explicit_target_approval_required")
        self.db.require_access(actor_id, workspace_id, Permission.MANAGE_SOURCES)
        origin = normalize_https_url(url)
        from urllib.parse import urlsplit
        parsed = urlsplit(origin)
        if parsed.path != "/" or parsed.query:
            raise WebsiteAnalysisError("origin_required")
        target_origin = canonical_origin(origin)
        target_id = uuid4().hex
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                Database._require_access(connection, actor_id, workspace_id, Permission.MANAGE_SOURCES)
                existing = connection.execute(
                    "SELECT 1 FROM m12d_website_targets WHERE workspace_id=? AND principal_id=? AND origin=?",
                    (workspace_id, actor_id, target_origin),
                ).fetchone()
                active_count = connection.execute(
                    "SELECT count(*) FROM m12d_website_targets WHERE workspace_id=? AND principal_id=? "
                    "AND revoked_at IS NULL",
                    (workspace_id, actor_id),
                ).fetchone()[0]
                if existing is None and active_count >= MAX_WEBSITE_TARGETS_PER_SCOPE:
                    raise WebsiteAnalysisError("website_target_limit")
                connection.execute(
                    "INSERT INTO m12d_website_targets(id,workspace_id,principal_id,origin,approved_by,approved_at) "
                    "VALUES(?,?,?,?,?,?) ON CONFLICT(workspace_id,principal_id,origin) DO UPDATE SET "
                    "id=excluded.id,approved_by=excluded.approved_by,approved_at=excluded.approved_at,revoked_at=NULL",
                    (target_id, workspace_id, actor_id, target_origin, actor_id, _now()),
                )
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return {"id": target_id, "origin": target_origin, "status": "approved"}

    def revoke_website_target(self, actor_id: str, workspace_id: str, target_id: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{32}", target_id):
            raise ValueError("invalid target")
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                Database._require_access(connection, actor_id, workspace_id, Permission.MANAGE_SOURCES)
                cursor = connection.execute(
                    "UPDATE m12d_website_targets SET revoked_at=? WHERE id=? AND workspace_id=? "
                    "AND principal_id=? AND revoked_at IS NULL",
                    (_now(), target_id, workspace_id, actor_id),
                )
                if cursor.rowcount != 1:
                    raise AccessDenied("website target unavailable")
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise

    def list_website_targets(self, actor_id: str, workspace_id: str) -> list[dict[str, object]]:
        with self.db._connection() as connection:
            Database._require_access(connection, actor_id, workspace_id, Permission.READ)
            rows = connection.execute(
                "SELECT id,origin,approved_at FROM m12d_website_targets WHERE workspace_id=? "
                "AND principal_id=? AND revoked_at IS NULL ORDER BY origin LIMIT 100",
                (workspace_id, actor_id),
            ).fetchall()
        return [{"id": r[0], "origin": r[1], "approved_at": r[2]} for r in rows]

    def analyze_website_snapshot(self, actor_id: str, workspace_id: str, url: str, html: str,
                                 stylesheets: tuple[str, ...] = (), *, project_id: str | None = None,
                                 persist: bool = True) -> dict[str, object]:
        canonical = normalize_https_url(url)
        origin = canonical_origin(canonical)
        with self.db._connection() as connection:
            Database._require_access(connection, actor_id, workspace_id, Permission.READ)
            row = connection.execute(
                "SELECT 1 FROM m12d_website_targets WHERE workspace_id=? AND principal_id=? "
                "AND origin=? AND revoked_at IS NULL",
                (workspace_id, actor_id, origin),
            ).fetchone()
        if row is None:
            raise AccessDenied("website target unavailable")
        report = analyze_website_snapshot(canonical, html, stylesheets)
        if persist:
            snapshot = _website_snapshot_digest(report["evidence"])
            report["report_id"] = self.save_report(actor_id, workspace_id, "website", report,
                                                   snapshot, project_id=project_id)
        return report

    def crawl_website(self, actor_id: str, workspace_id: str, start_url: str, *,
                      confirmed: bool, project_id: str | None = None,
                      max_pages: int = 5) -> dict[str, object]:
        if confirmed is not True:
            raise WebsiteAnalysisError("explicit_crawl_approval_required")
        canonical = normalize_https_url(start_url)
        origin = canonical_origin(canonical)
        with self.db._connection() as connection:
            Database._require_access(connection, actor_id, workspace_id, Permission.READ)
            row = connection.execute(
                "SELECT 1 FROM m12d_website_targets WHERE workspace_id=? AND principal_id=? "
                "AND origin=? AND revoked_at IS NULL",
                (workspace_id, actor_id, origin),
            ).fetchone()
        if row is None:
            raise AccessDenied("website target unavailable")

        def recheck_target(url: str) -> None:
            if canonical_origin(url) != origin:
                raise WebsiteAnalysisError("cross_origin_navigation_denied")
            with self.db._connection() as connection:
                Database._require_access(connection, actor_id, workspace_id, Permission.READ)
                active = connection.execute(
                    "SELECT 1 FROM m12d_website_targets WHERE workspace_id=? AND principal_id=? "
                    "AND origin=? AND revoked_at IS NULL",
                    (workspace_id, actor_id, origin),
                ).fetchone()
            if active is None:
                raise AccessDenied("website target unavailable")

        report = fetch_authorized_site(
            canonical, WebsiteFetchPolicy(origin, max_pages=max_pages),
            authorize_url=recheck_target,
        )
        recheck_target(canonical)
        snapshot = hashlib.sha256(_json([
            {"url": page["url"], "evidence": _website_snapshot_digest(page["evidence"])}
            for page in report["pages"]
        ]).encode("utf-8")).hexdigest()
        report["snapshot_sha256"] = snapshot
        report["report_id"] = self.save_report(
            actor_id, workspace_id, "website", report, snapshot, project_id=project_id
        )
        return report

    def register_skill(self, actor_id: str, workspace_id: str, *, skill_key: str, version: str,
                       name: str, summary: str, content_markdown: str, provenance: dict[str, object]) -> dict[str, object]:
        self.db.require_access(actor_id, workspace_id, Permission.WRITE)
        if not isinstance(skill_key, str) or not _SKILL_KEY.fullmatch(skill_key):
            raise ValueError("invalid skill key")
        if not isinstance(version, str) or not _SKILL_VERSION.fullmatch(version):
            raise ValueError("invalid skill version")
        for value, maximum in ((name, 160), (summary, 500)):
            if not isinstance(value, str) or not value.strip() or len(value) > maximum:
                raise ValueError("invalid skill metadata")
        if (not isinstance(content_markdown, str) or not content_markdown.strip()
                or len(content_markdown.encode("utf-8")) > MAX_SKILL_BYTES):
            raise ValueError("invalid skill content")
        if not isinstance(provenance, dict) or set(provenance) - {"source_kind", "source_ref", "revision", "license", "captured_at"}:
            raise ValueError("invalid skill provenance")
        if provenance.get("source_kind") not in {"owner_authored", "curated_import", "approved_external"}:
            raise ValueError("invalid skill provenance")
        if not isinstance(provenance.get("source_ref"), str) or not provenance["source_ref"].strip():
            raise ValueError("skill source provenance required")
        provenance_json = _json(provenance)
        if len(provenance_json) > 8192:
            raise ValueError("skill provenance too large")
        skill_id = uuid4().hex
        digest = hashlib.sha256(content_markdown.encode("utf-8")).hexdigest()
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                Database._require_access(connection, actor_id, workspace_id, Permission.WRITE)
                revision_count = connection.execute(
                    "SELECT count(*) FROM engineering_skill_revisions WHERE workspace_id=? AND principal_id=?",
                    (workspace_id, actor_id),
                ).fetchone()[0]
                if revision_count >= MAX_SKILL_REVISIONS_PER_SCOPE:
                    raise ValueError("skill_revision_limit")
                connection.execute(
                    "INSERT INTO engineering_skill_revisions(id,workspace_id,principal_id,skill_key,version,name,summary,"
                    "content_markdown,content_sha256,provenance_json,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,'pending',?)",
                    (skill_id, workspace_id, actor_id, skill_key, version, name.strip(), summary.strip(),
                     content_markdown, digest, provenance_json, _now()),
                )
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return {"id": skill_id, "skill_key": skill_key, "version": version, "content_sha256": digest,
                "status": "pending", "provenance": provenance, "executable": False}

    def approve_skill(self, actor_id: str, workspace_id: str, skill_id: str, *,
                      expected_sha256: str, confirmed: bool) -> dict[str, object]:
        if confirmed is not True or not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256):
            raise ValueError("explicit snapshot-bound skill approval required")
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                Database._require_access(connection, actor_id, workspace_id, Permission.WRITE)
                row = connection.execute(
                    "SELECT content_markdown,content_sha256,status FROM engineering_skill_revisions WHERE id=? AND workspace_id=? AND principal_id=?",
                    (skill_id, workspace_id, actor_id),
                ).fetchone()
                if row is None:
                    raise AccessDenied("skill unavailable")
                if (hashlib.sha256(row[0].encode("utf-8")).hexdigest() != row[1]
                        or row[1] != expected_sha256 or row[2] != "pending"):
                    raise ValueError("skill_snapshot_changed")
                connection.execute(
                    "UPDATE engineering_skill_revisions SET status='approved',approved_at=? WHERE id=?",
                    (_now(), skill_id),
                )
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return self.get_skill(actor_id, workspace_id, skill_id)

    def revoke_skill(self, actor_id: str, workspace_id: str, skill_id: str) -> None:
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                Database._require_access(connection, actor_id, workspace_id, Permission.WRITE)
                cursor = connection.execute(
                    "UPDATE engineering_skill_revisions SET status='revoked',revoked_at=? "
                    "WHERE id=? AND workspace_id=? AND principal_id=? AND status='approved'",
                    (_now(), skill_id, workspace_id, actor_id),
                )
                if cursor.rowcount != 1:
                    raise AccessDenied("skill unavailable")
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise

    def list_skills(self, actor_id: str, workspace_id: str, *, include_pending: bool = False) -> list[dict[str, object]]:
        with self.db._connection() as connection:
            Database._require_access(connection, actor_id, workspace_id, Permission.READ)
            status_filter = "status IN ('approved','pending')" if include_pending else "status='approved'"
            rows = connection.execute(
                "SELECT id,skill_key,version,name,summary,content_sha256,provenance_json,status,created_at "
                "FROM engineering_skill_revisions WHERE workspace_id=? AND principal_id=? AND "
                + status_filter + " ORDER BY skill_key,version LIMIT 200",
                (workspace_id, actor_id),
            ).fetchall()
        return [{"id": r[0], "skill_key": r[1], "version": r[2], "name": r[3], "summary": r[4],
                 "content_sha256": r[5], "provenance": json.loads(r[6]), "status": r[7], "created_at": r[8],
                 "executable": False} for r in rows]

    def get_skill(self, actor_id: str, workspace_id: str, skill_id: str) -> dict[str, object]:
        with self.db._connection() as connection:
            Database._require_access(connection, actor_id, workspace_id, Permission.READ)
            row = connection.execute(
                "SELECT id,skill_key,version,name,summary,content_markdown,content_sha256,provenance_json,status "
                "FROM engineering_skill_revisions WHERE id=? AND workspace_id=? AND principal_id=?",
                (skill_id, workspace_id, actor_id),
            ).fetchone()
        if row is None:
            raise AccessDenied("skill unavailable")
        if hashlib.sha256(row[5].encode("utf-8")).hexdigest() != row[6]:
            raise ValueError("skill_digest_mismatch")
        return {"id": row[0], "skill_key": row[1], "version": row[2], "name": row[3], "summary": row[4],
                "content_markdown": row[5], "content_sha256": row[6], "provenance": json.loads(row[7]),
                "status": row[8], "executable": False, "trusted_instructions": False}

    def save_report(self, actor_id: str, workspace_id: str, report_type: str, report: dict[str, object],
                    snapshot_sha256: str, *, project_id: str | None = None) -> str:
        if report_type not in {"repository", "website", "visual"} or not _SHA256.fullmatch(snapshot_sha256):
            raise ValueError("invalid report")
        encoded = _json(report)
        if len(encoded.encode("utf-8")) > MAX_REPORT_BYTES:
            raise ValueError("report_too_large")
        report_id = uuid4().hex
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                Database._require_access(connection, actor_id, workspace_id, Permission.WRITE)
                if project_id is not None:
                    exists = connection.execute(
                        "SELECT 1 FROM projects WHERE id=? AND workspace_id=? AND principal_id=? AND status!='deleted'",
                        (project_id, workspace_id, actor_id),
                    ).fetchone()
                    if exists is None:
                        raise AccessDenied("project unavailable")
                report_count = connection.execute(
                    "SELECT count(*) FROM m12d_reports WHERE workspace_id=? AND principal_id=?",
                    (workspace_id, actor_id),
                ).fetchone()[0]
                if report_count >= MAX_REPORTS_PER_SCOPE:
                    raise ValueError("report_limit")
                connection.execute(
                    "INSERT INTO m12d_reports(id,workspace_id,principal_id,project_id,report_type,snapshot_sha256,report_json,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (report_id, workspace_id, actor_id, project_id, report_type, snapshot_sha256, encoded, _now()),
                )
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return report_id

    def delete_report(self, actor_id: str, workspace_id: str, report_id: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{32}", report_id):
            raise ValueError("invalid report")
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                Database._require_access(connection, actor_id, workspace_id, Permission.WRITE)
                cursor = connection.execute(
                    "DELETE FROM m12d_reports WHERE id=? AND workspace_id=? AND principal_id=?",
                    (report_id, workspace_id, actor_id),
                )
                if cursor.rowcount != 1:
                    raise AccessDenied("report unavailable")
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise

    def list_reports(self, actor_id: str, workspace_id: str, *, project_id: str | None = None) -> list[dict[str, object]]:
        with self.db._connection() as connection:
            Database._require_access(connection, actor_id, workspace_id, Permission.READ)
            if project_id is None:
                rows = connection.execute(
                    "SELECT id,report_type,snapshot_sha256,report_json,created_at,project_id FROM m12d_reports "
                    "WHERE workspace_id=? AND principal_id=? ORDER BY created_at DESC LIMIT 100",
                    (workspace_id, actor_id),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT id,report_type,snapshot_sha256,report_json,created_at,project_id FROM m12d_reports "
                    "WHERE workspace_id=? AND principal_id=? AND project_id=? ORDER BY created_at DESC LIMIT 100",
                    (workspace_id, actor_id, project_id),
                ).fetchall()
        return [{"id": r[0], "report_type": r[1], "snapshot_sha256": r[2], "report": json.loads(r[3]),
                 "created_at": r[4], "project_id": r[5]} for r in rows]

    def current_project_repository_report(self, actor_id: str, workspace_id: str,
                                          project_id: str, repository_id: str,
                                          commit_sha: str) -> dict[str, object] | None:
        """Return only a report tied to this authorized project/repository snapshot."""
        with self.db._connection() as connection:
            Database._require_access(connection, actor_id, workspace_id, Permission.READ)
            rows = connection.execute(
            "SELECT id,snapshot_sha256,report_json FROM m12d_reports "
                "WHERE workspace_id=? AND principal_id=? AND project_id=? AND report_type='repository' "
                "ORDER BY created_at DESC LIMIT 20",
                (workspace_id, actor_id, project_id),
            ).fetchall()
        for row in rows:
            report = json.loads(row[2])
            if report.get("repository_id") == repository_id and report.get("commit_sha") == commit_sha:
                return {"report_id": row[0], "snapshot_sha256": row[1]}
        return None
