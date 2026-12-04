"""Automated, deterministic M12-C acceptance setup and authenticated plan check."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import threading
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


def _request(server, path, *, method="GET", payload=None, cookie=None, csrf=None):
    headers = {"Host": server.expected_host, "Origin": server.expected_origin}
    if cookie:
        headers["Cookie"] = cookie
    if csrf:
        headers["X-Jarvis-CSRF"] = csrf
    data = json.dumps(payload).encode() if payload is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = Request(f"http://{server.expected_host}{path}", data=data,
                      headers=headers, method=method)
    try:
        with urlopen(request, timeout=20) as response:
            return response.status, response.headers, response.read()
    except HTTPError as response:
        with response:
            return response.code, response.headers, response.read()


def run(work_dir: Path) -> dict[str, object]:
    scope = m12c_live_acceptance_scope()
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
    # authenticated planner. Repository administration stays with the isolated
    # bootstrap manager, which is never used for HTTP authentication.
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
    indexed = (registered if pinned and registered.index_status == "ready"
               and registered.head_commit == pinned["base_commit"]
               else repositories.index(BOOTSTRAP, WORKSPACE, registered.id))
    policy = CodingCapabilityPolicy(db)
    for capability in (CodingCapability.READ_REPOSITORY_METADATA,
                       CodingCapability.READ_INDEXED_SOURCE):
        if not policy.is_granted(PRINCIPAL, WORKSPACE, indexed.id, capability):
            policy.grant(BOOTSTRAP, WORKSPACE, indexed.id, PRINCIPAL,
                         capability, confirmed=True)

    projects = ProjectIntelligenceService(db)
    project = next((item for item in projects.list_projects(PRINCIPAL, WORKSPACE)
                    if item.name == PROJECT_NAME), None)
    if project is None:
        project = projects.create_project(PRINCIPAL, WORKSPACE, PROJECT_NAME,
                                          repository_id=indexed.id)
    tasks = projects.list_tasks(PRINCIPAL, project.id)
    task = next((item for item in tasks if item.task_key == TASK_KEY), None)
    if task is None:
        task = projects.add_task(
            PRINCIPAL, project.id, TASK_KEY, scope["task_title"],
            description=scope["task_description"],
            acceptance_criteria=scope["acceptance_criteria"],
        )
    if task.title != scope["task_title"] or list(task.acceptance_criteria) != scope["acceptance_criteria"]:
        raise RuntimeError("pinned_synthetic_task_mismatch")

    server = make_server(0, generator=DeterministicProvider(), model=MODEL,
                         actor_id=PRINCIPAL, database=db,
                         pairing_code="m12c-automated-acceptance")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, headers, body = _request(server, f"{API_PREFIX}/session/pair",
                                         method="POST",
                                         payload={"pairing_code": "m12c-automated-acceptance"})
        if status != 200:
            raise RuntimeError(f"pair_failed_http_{status}")
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        csrf = json.loads(body)["csrf_token"]
        status, _, body = _request(server, f"{API_PREFIX}/session/workspace",
                                   method="PUT", payload={"workspace_id": WORKSPACE},
                                   cookie=cookie, csrf=csrf)
        if status != 200:
            raise RuntimeError(f"workspace_selection_failed_http_{status}")
        payload = {
            "project_id": project.id,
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
        if existing_jobs and existing_jobs[0]["state"] == "plan_ready":
            response = {"job": server.engineering_jobs.get(
                PRINCIPAL, WORKSPACE, existing_jobs[0]["id"]
            )}
        else:
            if existing_jobs and existing_jobs[0]["state"] not in {"failed", "planning_failed"}:
                raise RuntimeError("acceptance_resume_state_not_recoverable")
            status, _, body = _request(
                server, f"{API_PREFIX}/engineering/jobs/from-project-task",
                method="POST", payload=payload, cookie=cookie, csrf=csrf,
            )
            if status != 201:
                try:
                    code = json.loads(body).get("error", "unknown")
                except (ValueError, AttributeError):
                    code = "unparseable_error"
                raise RuntimeError(f"authenticated_plan_failed_http_{status}_{code}")
            response = json.loads(body)
        jobs = server.engineering_jobs.list(PRINCIPAL, WORKSPACE)
        projects_after = projects.list_projects(PRINCIPAL, WORKSPACE)
        tasks_after = projects.list_tasks(PRINCIPAL, project.id)
        if (response["job"]["state"] != "plan_ready" or len(jobs) != 1
                or len(projects_after) != 1 or len(tasks_after) != 1):
            raise RuntimeError("planning_workflow_or_duplicate_record_check_failed")
        plan = response["job"]["plan"]
        binding = plan["project_binding"]
        if (binding["allowed_paths"] != scope["allowed_paths"]
                or binding["protected_test_paths"] != scope["protected_test_paths"]
                or binding["criterion_command_map"] != scope["criterion_command_map"]
                or binding["base_commit"] != response["job"]["base_commit"]
                or (not existing_jobs and binding["base_commit"] != indexed.head_commit)):
            raise RuntimeError("pinned_scope_binding_mismatch")
        return {
            "result": "PASS",
            "endpoint": "authenticated POST /api/v1/engineering/jobs/from-project-task",
            "provider": "deterministic-test-provider",
            "commit": response["job"]["base_commit"],
            "project_count": len(projects_after),
            "task_count": len(tasks_after),
            "job_count": len(jobs),
            "job_state": response["job"]["state"],
            "database": str(db.path),
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True,
                        help="persistent isolated acceptance state directory")
    args = parser.parse_args()
    try:
        report = run(args.work_dir.resolve())
    except Exception as exc:
        # Diagnostics intentionally expose only stable error types/codes, never
        # request bodies, source text, cookies, CSRF tokens, or provider prompts.
        known = {
            "pinned_fixture_file_unavailable", "pinned_fixture_digest_mismatch",
            "pinned_synthetic_task_mismatch", "acceptance_duplicate_jobs_detected",
            "acceptance_resume_state_not_recoverable",
            "planning_workflow_or_duplicate_record_check_failed",
            "pinned_scope_binding_mismatch",
        }
        diagnostic = str(exc) if str(exc) in known else "acceptance_workflow_failed"
        if isinstance(exc, RuntimeError) and str(exc).startswith("authenticated_plan_failed_http_"):
            diagnostic = str(exc)
        report = {"result": "FAIL", "error_type": type(exc).__name__,
                  "diagnostic": f"missing_field:{exc.args[0]}" if isinstance(exc, KeyError)
                  and exc.args and isinstance(exc.args[0], str) else diagnostic}
        print(json.dumps(report, sort_keys=True))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
