"""Automated M12-C acceptance runner with separated deterministic and real modes.

- `deterministic` mode: verifies isolated setup, minimum permissions, commit-pinned
  repository indexing, project/task creation, and authenticated planning via a
  deterministic local test provider. Never starts llama.cpp, Qwen, or Docker.
- `real` mode: connects to the already-started loopback llama.cpp router serving
  Qwen 3.5 4B, prepares the same isolated configuration, generates the plan with
  the live local model, presents the exact plan for explicit owner approval,
  executes the approved implementation through Jarvis in Docker with bounded
  repair, collects independent verification evidence, resource measurements, and
  final unified diff, and cleans up only processes/containers it owns.
"""
from __future__ import annotations

import argparse
import base64
import difflib
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from jarvis_core.autonomous_engineering import m12c_live_acceptance_scope
from jarvis_core.coding_agents import CodingCapability, CodingCapabilityPolicy
from jarvis_core.developer import DeveloperRepositoryService
from jarvis_core.model_provider import GenerationResult
from jarvis_core.project_intelligence import ProjectIntelligenceService
from jarvis_core.storage import Database, Permission, WorkspaceKind
from prototypes.m03_b1.service import API_PREFIX, make_server

PRINCIPAL = "m12c-synthetic-principal"
BOOTSTRAP = "m12c-acceptance-bootstrap"
WORKSPACE = "m12c-acceptance"
PROJECT_NAME = "M12-C synthetic acceptance"
TASK_KEY = "M12C-DISCOUNT-1"
MODEL = "qwen3.5-4b"
TERMINAL_JOB_STATES = frozenset({
    "completed", "failed", "cancelled", "interrupted", "quarantined",
})
REAL_MIN_FREE_RAM_BYTES = 2048 * 1024 * 1024
REAL_MAX_EXTERNAL_VRAM_BYTES = 1536 * 1024 * 1024
DEFAULT_EXECUTION_TIMEOUT_SECONDS = 600.0
DEFAULT_POLL_INTERVAL_SECONDS = 2.0


class DeterministicProvider:
    timeout = 2.0

    def generate(self, prompt, model, **kwargs):
        value = json.loads(prompt)
        if value.get("operation") != "plan":
            raise ValueError("unexpected_provider_operation")
        return GenerationResult(model, json.dumps({
            "summary": "Implement the pinned percentage discount helper.",
            "steps": ["Inspect the indexed implementation", "Validate the protected suite"],
            "risks": [],
            "test_targets": ["verification/m12c_live_acceptance/test_discounts.py"],
        }), True)


def _request(
    server,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    cookie: str | None = None,
    csrf: str | None = None,
    timeout: float = 20.0,
) -> tuple[int, Any, bytes]:
    headers = {"Host": server.expected_host, "Origin": server.expected_origin}
    if cookie:
        headers["Cookie"] = cookie
    if csrf:
        headers["X-Jarvis-CSRF"] = csrf
    data = json.dumps(payload).encode() if payload is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = Request(
        f"http://{server.expected_host}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status, response.headers, response.read()
    except HTTPError as response:
        with response:
            return response.code, response.headers, response.read()


def _verify_pinned_fixture(scope: dict[str, Any]) -> None:
    for paths_key, digest_key in (
        ("allowed_paths", "implementation_base_sha256"),
        ("protected_test_paths", "protected_test_sha256"),
    ):
        items = []
        for relative in scope[paths_key]:
            file_path = (ROOT / relative).resolve()
            if ROOT.resolve() not in file_path.parents or not file_path.is_file():
                raise RuntimeError("pinned_fixture_file_unavailable")
            items.append((relative, hashlib.sha256(file_path.read_bytes()).hexdigest()))
        digest = hashlib.sha256(json.dumps(
            sorted(items), separators=(",", ":")
        ).encode()).hexdigest()
        if digest != scope[digest_key]:
            raise RuntimeError("pinned_fixture_digest_mismatch")


def _prepare_isolated_environment(work_dir: Path, scope: dict[str, Any]):
    _verify_pinned_fixture(scope)
    work_dir.mkdir(parents=True, exist_ok=True)
    db = Database(work_dir / "acceptance.sqlite3")
    db.initialize()
    with db._connection() as connection:
        workspace_exists = connection.execute(
            "SELECT 1 FROM workspaces WHERE id=?", (WORKSPACE,)
        ).fetchone() is not None
    if not workspace_exists:
        db.create_workspace(PROJECT_NAME, WorkspaceKind.PROJECT, BOOTSTRAP, WORKSPACE)
    # The synthetic session principal receives only the rights needed by the
    # authenticated engineering workflow. Repository administration stays with
    # the isolated bootstrap manager, which is never used for HTTP auth.
    for permission in (Permission.READ, Permission.WRITE):
        db.grant_permission(BOOTSTRAP, WORKSPACE, PRINCIPAL, permission)
    repositories = DeveloperRepositoryService(db)
    registered = next(iter(repositories.list_repositories(BOOTSTRAP, WORKSPACE)), None)
    if registered is None:
        root = db.register_approved_root(BOOTSTRAP, WORKSPACE, ROOT)
        registered = repositories.register(BOOTSTRAP, WORKSPACE, root.id, ROOT, confirmed=True)
    with db._connection() as connection:
        pinned = connection.execute(
            "SELECT base_commit FROM engineering_jobs WHERE workspace_id=? "
            "AND principal_id=? ORDER BY created_at LIMIT 1",
            (WORKSPACE, PRINCIPAL),
        ).fetchone()
    indexed = (
        registered
        if pinned and registered.index_status == "ready"
        and registered.head_commit == pinned["base_commit"]
        else repositories.index(BOOTSTRAP, WORKSPACE, registered.id)
    )
    policy = CodingCapabilityPolicy(db)
    for capability in (
        CodingCapability.READ_REPOSITORY_METADATA,
        CodingCapability.READ_INDEXED_SOURCE,
    ):
        if not policy.is_granted(PRINCIPAL, WORKSPACE, indexed.id, capability):
            policy.grant(
                BOOTSTRAP, WORKSPACE, indexed.id, PRINCIPAL,
                capability, confirmed=True,
            )

    projects = ProjectIntelligenceService(db)
    project = next(
        (item for item in projects.list_projects(PRINCIPAL, WORKSPACE)
         if item.name == PROJECT_NAME),
        None,
    )
    if project is None:
        project = projects.create_project(
            PRINCIPAL, WORKSPACE, PROJECT_NAME, repository_id=indexed.id
        )
    tasks = projects.list_tasks(PRINCIPAL, project.id)
    task = next((item for item in tasks if item.task_key == TASK_KEY), None)
    if task is None:
        task = projects.add_task(
            PRINCIPAL, project.id, TASK_KEY, scope["task_title"],
            description=scope["task_description"],
            acceptance_criteria=scope["acceptance_criteria"],
        )
    if (task.title != scope["task_title"]
            or list(task.acceptance_criteria) != scope["acceptance_criteria"]):
        raise RuntimeError("pinned_synthetic_task_mismatch")
    return db, indexed, projects, project, task


def _authenticate_session(server, pairing_code: str) -> tuple[str, str]:
    status, headers, body = _request(
        server, f"{API_PREFIX}/session/pair",
        method="POST", payload={"pairing_code": pairing_code},
    )
    if status != 200:
        raise RuntimeError(f"pair_failed_http_{status}")
    cookie = headers["Set-Cookie"].split(";", 1)[0]
    csrf = json.loads(body)["csrf_token"]
    status, _, _ = _request(
        server, f"{API_PREFIX}/session/workspace",
        method="PUT", payload={"workspace_id": WORKSPACE},
        cookie=cookie, csrf=csrf,
    )
    if status != 200:
        raise RuntimeError(f"workspace_selection_failed_http_{status}")
    return cookie, csrf


def _extract_http_error(body: bytes) -> str:
    try:
        decoded = json.loads(body)
        if isinstance(decoded, dict):
            code = str(decoded.get("error", "unknown"))
            reason = decoded.get("reason")
            if isinstance(reason, str) and reason:
                return f"{code}:{reason}"
            return code
    except (ValueError, AttributeError):
        pass
    return "unparseable_error"


def _plan_or_reuse_job(
    server,
    *,
    project_id: str,
    scope: dict[str, Any],
    indexed_head_commit: str,
    cookie: str,
    csrf: str,
    plan_timeout: float,
) -> tuple[dict[str, Any], bool]:
    payload = {
        "project_id": project_id,
        "task_key": TASK_KEY,
        "allowed_paths": scope["allowed_paths"],
        "verification_paths": scope["protected_test_paths"],
        "criterion_command_map": scope["criterion_command_map"],
        "execution_preference": "local_only",
        "model_id": MODEL,
    }
    existing_jobs = server.engineering_jobs.list(PRINCIPAL, WORKSPACE)
    if existing_jobs and len(existing_jobs) != 1:
        raise RuntimeError("acceptance_duplicate_jobs_detected")
    reused = False
    if existing_jobs and existing_jobs[0]["state"] == "plan_ready":
        response = {"job": server.engineering_jobs.get(
            PRINCIPAL, WORKSPACE, existing_jobs[0]["id"]
        )}
        reused = True
    else:
        if existing_jobs and existing_jobs[0]["state"] not in {"failed", "planning_failed"}:
            raise RuntimeError("acceptance_resume_state_not_recoverable")
        status, _, body = _request(
            server, f"{API_PREFIX}/engineering/jobs/from-project-task",
            method="POST", payload=payload, cookie=cookie, csrf=csrf,
            timeout=plan_timeout,
        )
        if status != 201:
            code = _extract_http_error(body)
            raise RuntimeError(f"authenticated_plan_failed_http_{status}_{code}")
        response = json.loads(body)

    jobs = server.engineering_jobs.list(PRINCIPAL, WORKSPACE)
    job = response["job"]
    if job["state"] != "plan_ready" or len(jobs) != 1:
        raise RuntimeError("planning_workflow_or_duplicate_record_check_failed")
    plan = job["plan"]
    binding = plan["project_binding"]
    if (binding["allowed_paths"] != scope["allowed_paths"]
            or binding["protected_test_paths"] != scope["protected_test_paths"]
            or binding["criterion_command_map"] != scope["criterion_command_map"]
            or binding["base_commit"] != job["base_commit"]
            or (not existing_jobs and binding["base_commit"] != indexed_head_commit)):
        raise RuntimeError("pinned_scope_binding_mismatch")
    return job, reused


def format_plan_for_owner_approval(job: dict[str, Any]) -> str:
    """Format the exact commit-pinned plan for explicit owner review."""
    plan = job.get("plan") or {}
    binding = plan.get("project_binding") or {}
    limits = job.get("limits") or {}
    lines = [
        "=== M12-C Real Acceptance Plan (Owner Approval Required) ===",
        f"Job ID: {job.get('id')}",
        f"Base Commit: {job.get('base_commit')}",
        f"Plan SHA-256: {job.get('plan_sha256')}",
        f"Model: {binding.get('selected_model', MODEL)}",
        f"Task: {binding.get('task_key', TASK_KEY)} - {binding.get('task_title', '')}",
        f"Allowed Writable Paths: {', '.join(binding.get('allowed_paths') or [])}",
        f"Protected Test Paths: {', '.join(binding.get('protected_test_paths') or [])}",
        f"Protected Test SHA-256: {binding.get('protected_test_sha256', '')}",
        f"Criterion Command Map: {json.dumps(binding.get('criterion_command_map') or {}, sort_keys=True)}",
        f"Limits: {json.dumps(limits, sort_keys=True)}",
        "",
        f"Plan Summary: {plan.get('summary', '')}",
        "Plan Steps:",
    ]
    for index, step in enumerate(plan.get("steps") or [], start=1):
        lines.append(f"  {index}. {step}")
    risks = plan.get("risks") or []
    lines.append(f"Risks: {', '.join(str(r) for r in risks) if risks else 'none'}")
    targets = plan.get("test_targets") or []
    lines.append(f"Test Targets: {', '.join(str(t) for t in targets) if targets else 'none'}")
    lines.append("============================================================")
    return "\n".join(lines)


def _interactive_owner_approval(job: dict[str, Any]) -> bool:
    print(format_plan_for_owner_approval(job), file=sys.stderr, flush=True)
    if not sys.stdin or sys.stdin.closed:
        return False
    try:
        print(
            "Type APPROVE to authorize and execute this exact plan in Docker "
            "(anything else cancels): ",
            end="", file=sys.stderr, flush=True,
        )
        answer = sys.stdin.readline()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip() == "APPROVE"


def _compute_unified_diffs(artifacts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    diffs: list[dict[str, Any]] = []
    for item in artifacts:
        relative_path = str(item["path"])
        base_file = (ROOT / relative_path).resolve()
        if ROOT.resolve() not in base_file.parents or not base_file.is_file():
            raise RuntimeError("artifact_path_outside_repository")
        base_text = base_file.read_text(encoding="utf-8", errors="replace")
        new_bytes = base64.b64decode(item["content_base64"])
        new_text = new_bytes.decode("utf-8", errors="replace")
        unified = "".join(difflib.unified_diff(
            base_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{relative_path}",
            tofile=f"b/{relative_path}",
        ))
        diffs.append({
            "path": relative_path,
            "sha256": item["sha256"],
            "unified_diff": unified,
        })
    return diffs


def _cleanup_owned_docker_containers(coding_task_id: str | None) -> dict[str, Any]:
    """Remove only Docker containers labeled for this specific coding task."""
    if not coding_task_id:
        return {"checked": False, "removed_containers": [], "remaining_containers": []}
    task_label = hashlib.sha256(coding_task_id.encode("utf-8")).hexdigest()
    query_cmd = [
        "docker", "ps", "-a", "-q",
        "--filter", "label=com.jarvis.m09.owner=jarvis",
        "--filter", f"label=com.jarvis.m09.task={task_label}",
    ]
    try:
        listed = subprocess.run(
            query_cmd, capture_output=True, text=True, timeout=15, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {"checked": False, "removed_containers": [], "remaining_containers": []}
    if listed.returncode != 0:
        return {"checked": False, "removed_containers": [], "remaining_containers": []}
    container_ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    removed: list[str] = []
    for container_id in container_ids:
        rm = subprocess.run(
            ["docker", "rm", "-f", container_id],
            capture_output=True, text=True, timeout=20, check=False,
        )
        if rm.returncode == 0:
            removed.append(container_id)
    recheck = subprocess.run(
        query_cmd, capture_output=True, text=True, timeout=15, check=False,
    )
    remaining = (
        [line.strip() for line in recheck.stdout.splitlines() if line.strip()]
        if recheck.returncode == 0 else []
    )
    return {
        "checked": True,
        "task_label": task_label,
        "removed_containers": removed,
        "remaining_containers": remaining,
    }


def _collect_resource_measurements(
    job: dict[str, Any],
    *,
    telemetry_before: dict[str, Any] | None,
    telemetry_after: dict[str, Any] | None,
) -> dict[str, Any]:
    results = job.get("results") or []
    cgroup_samples = [
        {"command_id": item.get("command_id"), **item["resource_usage"]}
        for item in results
        if isinstance(item, dict) and isinstance(item.get("resource_usage"), dict)
    ]
    return {
        "telemetry_before": telemetry_before,
        "telemetry_after": telemetry_after,
        "resource_admission": (job.get("progress") or {}).get("resource_admission"),
        "cgroup_samples": cgroup_samples,
        "peak_container_memory_bytes": max(
            (int(sample.get("memory_peak_bytes", 0)) for sample in cgroup_samples),
            default=0,
        ),
        "peak_container_pids": max(
            (int(sample.get("pids_current", 0)) for sample in cgroup_samples),
            default=0,
        ),
        "command_exit_codes": [
            item.get("exit_code") for item in results if isinstance(item, dict)
        ],
    }


def _safe_lifecycle_telemetry(server) -> dict[str, Any] | None:
    lifecycle = getattr(server, "model_lifecycle", None)
    if lifecycle is None:
        return None
    try:
        status = lifecycle.refresh_status(timeout=5.0)
        return {
            "state": status.get("state"),
            "active_model": status.get("active_model"),
            "telemetry": status.get("telemetry"),
        }
    except Exception:
        return None


def run(work_dir: Path) -> dict[str, object]:
    """Deterministic planning-only acceptance check (no Qwen, no Docker)."""
    scope = m12c_live_acceptance_scope()
    db, indexed, projects, project, _ = _prepare_isolated_environment(work_dir, scope)
    pairing_code = "m12c-automated-acceptance"
    server = make_server(
        0, generator=DeterministicProvider(), model=MODEL,
        actor_id=PRINCIPAL, database=db, pairing_code=pairing_code,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cookie, csrf = _authenticate_session(server, pairing_code)
        job, _ = _plan_or_reuse_job(
            server,
            project_id=project.id,
            scope=scope,
            indexed_head_commit=indexed.head_commit,
            cookie=cookie,
            csrf=csrf,
            plan_timeout=20.0,
        )
        jobs = server.engineering_jobs.list(PRINCIPAL, WORKSPACE)
        projects_after = projects.list_projects(PRINCIPAL, WORKSPACE)
        tasks_after = projects.list_tasks(PRINCIPAL, project.id)
        if len(projects_after) != 1 or len(tasks_after) != 1:
            raise RuntimeError("planning_workflow_or_duplicate_record_check_failed")
        return {
            "mode": "deterministic",
            "result": "PASS",
            "endpoint": "authenticated POST /api/v1/engineering/jobs/from-project-task",
            "provider": "deterministic-test-provider",
            "commit": job["base_commit"],
            "project_count": len(projects_after),
            "task_count": len(tasks_after),
            "job_count": len(jobs),
            "job_state": job["state"],
            "database": str(db.path),
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def run_real(
    work_dir: Path,
    *,
    base_url: str,
    approval_callback: Callable[[dict[str, Any]], bool] | None = None,
    server_factory: Callable[..., Any] | None = None,
    container_cleanup: Callable[[str | None], dict[str, Any]] | None = None,
    poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
    execution_timeout: float = DEFAULT_EXECUTION_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Real local Qwen + Docker acceptance workflow with explicit owner approval."""
    scope = m12c_live_acceptance_scope()
    db, indexed, projects, project, _ = _prepare_isolated_environment(work_dir, scope)
    pairing_code = secrets.token_hex(16)
    approve = approval_callback or _interactive_owner_approval
    cleanup_containers = container_cleanup or _cleanup_owned_docker_containers

    if server_factory is not None:
        server = server_factory(
            db=db,
            scope=scope,
            base_url=base_url,
            pairing_code=pairing_code,
        )
    else:
        server = make_server(
            0,
            provider="llamacpp",
            model=MODEL,
            base_url=base_url,
            timeout=120.0,
            actor_id=PRINCIPAL,
            database=db,
            pairing_code=pairing_code,
            engineering_execution_enabled=True,
            engineering_execution_scope=scope,
            min_free_ram_bytes=REAL_MIN_FREE_RAM_BYTES,
            max_external_vram_used_bytes=REAL_MAX_EXTERNAL_VRAM_BYTES,
        )

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    coding_task_id: str | None = None
    model_unloaded = False
    owned_container_cleanup: dict[str, Any] = {
        "checked": False, "removed_containers": [], "remaining_containers": [],
    }
    try:
        cookie, csrf = _authenticate_session(server, pairing_code)
        telemetry_before = _safe_lifecycle_telemetry(server)

        try:
            job, reused_plan = _plan_or_reuse_job(
                server,
                project_id=project.id,
                scope=scope,
                indexed_head_commit=indexed.head_commit,
                cookie=cookie,
                csrf=csrf,
                plan_timeout=180.0,
            )
        except RuntimeError as exc:
            if str(exc).startswith("authenticated_plan_failed_http_"):
                failed_jobs = server.engineering_jobs.list(PRINCIPAL, WORKSPACE)
                failed_job = failed_jobs[0] if len(failed_jobs) == 1 else None
                failure_reason = (
                    (failed_job.get("progress") or {}).get("error")
                    if isinstance(failed_job, dict) else None
                )
                failed_events = (
                    server.engineering_jobs.events(PRINCIPAL, WORKSPACE, failed_job["id"])
                    if isinstance(failed_job, dict) and failed_job.get("id") else []
                )
                evidence_path = work_dir / "evidence.json"
                failure_evidence: dict[str, Any] = {
                    "mode": "real",
                    "result": "FAIL",
                    "owner_approved": False,
                    "provider": "llamacpp",
                    "model": MODEL,
                    "commit": indexed.head_commit,
                    "diagnostic": str(exc),
                    "job_id": failed_job["id"] if isinstance(failed_job, dict) else None,
                    "job_state": failed_job["state"] if isinstance(failed_job, dict) else None,
                    "planning_failure_reason": failure_reason,
                    "events": failed_events,
                    "telemetry_before": telemetry_before,
                    "database": str(db.path),
                    "evidence_path": str(evidence_path),
                }
                evidence_path.write_text(
                    json.dumps(failure_evidence, indent=2, sort_keys=True),
                    encoding="utf-8",
                )
            raise
        coding_task_id = job.get("coding_task_id")

        if not approve(job):
            evidence_path = work_dir / "evidence.json"
            report: dict[str, Any] = {
                "mode": "real",
                "result": "DECLINED",
                "owner_approved": False,
                "provider": "llamacpp",
                "model": MODEL,
                "commit": job["base_commit"],
                "job_id": job["id"],
                "job_state": job["state"],
                "plan_sha256": job["plan_sha256"],
                "reused_plan": reused_plan,
                "database": str(db.path),
                "evidence_path": str(evidence_path),
            }
            evidence_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
            return report

        # 1. Authorize exact plan digest.
        status, _, body = _request(
            server, f"{API_PREFIX}/engineering/jobs/{job['id']}/authorize",
            method="POST",
            payload={"confirmed": True, "plan_sha256": job["plan_sha256"]},
            cookie=cookie, csrf=csrf, timeout=30.0,
        )
        if status != 200:
            code = _extract_http_error(body)
            raise RuntimeError(f"authorize_failed_http_{status}_{code}")

        # 2. If resuming a previously generated plan, ensure Qwen is loaded and
        # owned by the lifecycle coordinator before resource admission runs.
        lifecycle = getattr(server, "model_lifecycle", None)
        if lifecycle is not None and not lifecycle.owns_active_model(MODEL):
            lifecycle.ensure_model_loaded(
                MODEL, explicit_switch=True, allow_unload_external=False
            )

        # 3. Execute approved implementation through Jarvis (Docker + bounded repair).
        status, _, body = _request(
            server, f"{API_PREFIX}/engineering/jobs/{job['id']}/execute",
            method="POST",
            payload={"confirmed": True},
            cookie=cookie, csrf=csrf, timeout=60.0,
        )
        if status != 202:
            code = _extract_http_error(body)
            raise RuntimeError(f"execute_failed_http_{status}_{code}")

        # 4. Poll until terminal state.
        deadline = time.monotonic() + execution_timeout
        last_phase = None
        final_job = job
        events: list[dict[str, Any]] = []
        while True:
            status, _, body = _request(
                server, f"{API_PREFIX}/engineering/jobs/{job['id']}",
                method="GET", cookie=cookie, csrf=csrf, timeout=30.0,
            )
            if status != 200:
                code = _extract_http_error(body)
                raise RuntimeError(f"poll_failed_http_{status}_{code}")
            payload = json.loads(body)
            final_job = payload["job"]
            events = payload.get("events") or []
            phase = (final_job.get("progress") or {}).get("phase")
            state_marker = f"{final_job['state']}:{phase}"
            if state_marker != last_phase:
                print(f"[m12c-real] job={final_job['id']} state={final_job['state']} phase={phase}",
                      file=sys.stderr, flush=True)
                last_phase = state_marker
            if final_job["state"] in TERMINAL_JOB_STATES:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("execution_poll_timeout")
            time.sleep(poll_interval)

        # 5. Collect verification packet, artifacts, unified diff, and telemetry.
        verification: dict[str, Any] | None = None
        if final_job["state"] == "completed":
            status, _, body = _request(
                server, f"{API_PREFIX}/engineering/jobs/{job['id']}/verify",
                method="POST", payload={"confirmed": True},
                cookie=cookie, csrf=csrf, timeout=60.0,
            )
            if status != 200:
                code = _extract_http_error(body)
                raise RuntimeError(f"verify_failed_http_{status}_{code}")
            verification = json.loads(body).get("verification")

        status, _, body = _request(
            server, f"{API_PREFIX}/engineering/jobs/{job['id']}/artifacts",
            method="GET", cookie=cookie, csrf=csrf, timeout=30.0,
        )
        artifacts_raw = json.loads(body).get("artifacts") or [] if status == 200 else []
        diffs = _compute_unified_diffs(artifacts_raw)

        # Confirm canonical repository fixture files on disk remain untouched.
        _verify_pinned_fixture(scope)

        telemetry_after = _safe_lifecycle_telemetry(server)
        resource_measurements = _collect_resource_measurements(
            final_job,
            telemetry_before=telemetry_before,
            telemetry_after=telemetry_after,
        )

        # Verify/clean any owned container before finalizing the evidence report.
        owned_container_cleanup = cleanup_containers(coding_task_id)

        jobs = server.engineering_jobs.list(PRINCIPAL, WORKSPACE)
        projects_after = projects.list_projects(PRINCIPAL, WORKSPACE)
        tasks_after = projects.list_tasks(PRINCIPAL, project.id)
        if len(jobs) != 1 or len(projects_after) != 1 or len(tasks_after) != 1:
            raise RuntimeError("planning_workflow_or_duplicate_record_check_failed")

        verified_ok = bool(
            final_job["state"] == "completed"
            and final_job.get("cleanup_state") == "clean"
            and isinstance(verification, dict)
            and verification.get("execution_evidence_complete") is True
            and verification.get("trusted_execution_receipt") is not None
            and verification.get("trusted_project_evidence_recorded") is True
            and not owned_container_cleanup.get("remaining_containers")
        )
        evidence_path = work_dir / "evidence.json"
        evidence_bundle: dict[str, Any] = {
            "mode": "real",
            "result": "PASS" if verified_ok else "FAIL",
            "owner_approved": True,
            "provider": "llamacpp",
            "model": MODEL,
            "commit": final_job["base_commit"],
            "job_id": final_job["id"],
            "job_state": final_job["state"],
            "cleanup_state": final_job.get("cleanup_state"),
            "plan_sha256": final_job["plan_sha256"],
            "project_count": len(projects_after),
            "task_count": len(tasks_after),
            "job_count": len(jobs),
            "reused_plan": reused_plan,
            "repair_attempts": (final_job.get("progress") or {}).get("repair_attempts", 0),
            "resource_measurements": resource_measurements,
            "verification": verification,
            "final_diffs": diffs,
            "events": events,
            "owned_container_cleanup": owned_container_cleanup,
            "database": str(db.path),
            "evidence_path": str(evidence_path),
        }
        evidence_path.write_text(
            json.dumps(evidence_bundle, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return {
            "mode": "real",
            "result": evidence_bundle["result"],
            "owner_approved": True,
            "provider": "llamacpp",
            "model": MODEL,
            "commit": final_job["base_commit"],
            "job_id": final_job["id"],
            "job_state": final_job["state"],
            "cleanup_state": final_job.get("cleanup_state"),
            "execution_evidence_complete": (
                verification.get("execution_evidence_complete")
                if isinstance(verification, dict) else False
            ),
            "trusted_project_evidence_recorded": (
                verification.get("trusted_project_evidence_recorded")
                if isinstance(verification, dict) else False
            ),
            "command_exit_codes": resource_measurements["command_exit_codes"],
            "peak_container_memory_bytes": resource_measurements["peak_container_memory_bytes"],
            "peak_container_pids": resource_measurements["peak_container_pids"],
            "diff_files": [item["path"] for item in diffs],
            "owned_containers_remaining": len(
                owned_container_cleanup.get("remaining_containers") or []
            ),
            "database": str(db.path),
            "evidence_path": str(evidence_path),
        }
    finally:
        # Clean up only containers owned by this job and only the model owned by
        # this lifecycle coordinator.
        if coding_task_id and not owned_container_cleanup.get("checked"):
            cleanup_containers(coding_task_id)
        lifecycle = getattr(server, "model_lifecycle", None)
        if lifecycle is not None and lifecycle.owns_active_model(MODEL):
            try:
                lifecycle.unload_active_model(allow_unload_external=False, timeout=60.0)
                model_unloaded = True
            except Exception:
                model_unloaded = False
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        if model_unloaded:
            print("[m12c-real] unloaded owned qwen3.5-4b model cleanly",
                  file=sys.stderr, flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=("deterministic", "real"),
        default="deterministic",
        help="acceptance mode: deterministic planning-only or real local Qwen + Docker",
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        required=True,
        help="persistent isolated acceptance state directory",
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:1236",
        help="loopback llama-server URL (used only in --mode real)",
    )
    parser.add_argument(
        "--execution-timeout",
        type=float,
        default=DEFAULT_EXECUTION_TIMEOUT_SECONDS,
        help="maximum seconds to wait for real Docker execution + bounded repair",
    )
    args = parser.parse_args()
    try:
        if args.mode == "deterministic":
            report = run(args.work_dir.resolve())
        else:
            report = run_real(
                args.work_dir.resolve(),
                base_url=args.base_url,
                execution_timeout=args.execution_timeout,
            )
    except Exception as exc:
        # Diagnostics intentionally expose only stable error types/codes, never
        # request bodies, source text, cookies, CSRF tokens, or provider prompts.
        known = {
            "pinned_fixture_file_unavailable",
            "pinned_fixture_digest_mismatch",
            "pinned_synthetic_task_mismatch",
            "acceptance_duplicate_jobs_detected",
            "acceptance_resume_state_not_recoverable",
            "planning_workflow_or_duplicate_record_check_failed",
            "pinned_scope_binding_mismatch",
            "artifact_path_outside_repository",
            "execution_poll_timeout",
        }
        prefixes = (
            "pair_failed_http_",
            "workspace_selection_failed_http_",
            "authenticated_plan_failed_http_",
            "authorize_failed_http_",
            "execute_failed_http_",
            "poll_failed_http_",
            "verify_failed_http_",
        )
        message = str(exc)
        diagnostic = (
            message
            if message in known or (isinstance(exc, RuntimeError) and message.startswith(prefixes))
            else "acceptance_workflow_failed"
        )
        report = {
            "mode": args.mode,
            "result": "FAIL",
            "error_type": type(exc).__name__,
            "diagnostic": (
                f"missing_field:{exc.args[0]}"
                if isinstance(exc, KeyError) and exc.args and isinstance(exc.args[0], str)
                else diagnostic
            ),
        }
        print(json.dumps(report, sort_keys=True))
        return 1
    print(json.dumps(report, sort_keys=True))
    if report.get("result") == "DECLINED":
        return 2
    return 0 if report.get("result") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
