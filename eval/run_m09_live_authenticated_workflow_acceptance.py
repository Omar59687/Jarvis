"""End-to-end live Qwen 3.5 4B acceptance through the authenticated engineering job workflow."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jarvis_core.coding_agents import CodingCapability, CodingCapabilityPolicy
from jarvis_core.developer import DeveloperRepositoryService
from jarvis_core.docker_execution import PINNED_PYTHON_IMAGE, RestrictedDockerBackend
from jarvis_core.engineering_jobs import EngineeringJobService
from jarvis_core.lmstudio import LMStudioBionicClient
from jarvis_core.python_engineering import LocalPythonEngineeringAdapter
from jarvis_core.storage import Database, WorkspaceKind
from prototypes.m03_b1.service import API_PREFIX, make_server


BASE_URL = "http://127.0.0.1:1235"
SOURCES = {
    "src/summary.py": "def summarize(values):\n    return sum(values[1:])\n",
    "test_summary.py": (
        "import unittest\n"
        "from src.summary import summarize\n"
        "class SummaryTests(unittest.TestCase):\n"
        "    def test_first_value_is_included(self):\n"
        "        self.assertEqual(summarize([1, 2, 3]), 6)\n"
    ),
}


def _request(server, path: str, *, method: str = "GET", payload=None,
             cookie: str | None = None, csrf: str | None = None):
    headers = {"Host": server.expected_host, "Origin": server.expected_origin}
    if cookie:
        headers["Cookie"] = cookie
    if csrf:
        headers["X-Jarvis-CSRF"] = csrf
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request("http://" + server.expected_host + path, data=data,
                  headers=headers, method=method)
    try:
        with urlopen(req, timeout=180) as response:
            return response.status, response.headers, response.read()
    except HTTPError as response:
        with response:
            return response.code, response.headers, response.read()


def main() -> int:
    record: dict[str, object] = {
        "model": "qwen3.5-4b",
        "workflow": "authenticated_http_plan_approval_plus_opt_in_docker_execution",
        "simulated": False,
        "status": "BLOCKED",
    }
    stage = "setup"
    with tempfile.TemporaryDirectory(prefix="jarvis-m09-auth-live-") as temp_dir:
        base = Path(temp_dir)
        db = Database(base / "jarvis.sqlite3")
        db.initialize()
        db.create_workspace("Engineering", WorkspaceKind.PROJECT, "alice", "workspace")
        approved = base / "approved"
        approved.mkdir()
        root = db.register_approved_root("alice", "workspace", approved)
        repo_path = approved / "repo"
        repo_path.mkdir()
        (repo_path / "src").mkdir()
        for rel_path, content in SOURCES.items():
            (repo_path / rel_path).write_text(content, encoding="utf-8")
        for args in (
            ("init", "-q"),
            ("config", "user.name", "Synthetic"),
            ("config", "user.email", "synthetic@example.invalid"),
            ("add", "."),
            ("commit", "-qm", "baseline"),
        ):
            subprocess.run(["git", "-C", str(repo_path), *args], check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        repos = DeveloperRepositoryService(db)
        registered = repos.register("alice", "workspace", root.id, repo_path, confirmed=True)
        repository = repos.index("alice", "workspace", registered.id)
        policy = CodingCapabilityPolicy(db)
        for capability in (CodingCapability.READ_REPOSITORY_METADATA,
                           CodingCapability.READ_INDEXED_SOURCE):
            policy.grant("alice", "workspace", repository.id, "alice", capability, confirmed=True)

        client = LMStudioBionicClient(BASE_URL, timeout=120, reasoning="off")
        server = make_server(0, generator=client, model="qwen3.5-4b",
                             actor_id="alice", database=db,
                             pairing_code="live-auth-pair")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            stage = "pair_and_workspace"
            status, headers, body = _request(
                server, f"{API_PREFIX}/session/pair", method="POST",
                payload={"pairing_code": "live-auth-pair"},
            )
            assert status == 200, (status, body)
            cookie = headers["Set-Cookie"].split(";", 1)[0]
            csrf = json.loads(body)["csrf_token"]
            status, _, body = _request(
                server, f"{API_PREFIX}/session/workspace", method="PUT",
                payload={"workspace_id": "workspace"}, cookie=cookie, csrf=csrf,
            )
            assert status == 200, (status, body)

            stage = "authenticated_plan"
            status, _, body = _request(
                server, f"{API_PREFIX}/engineering/jobs", method="POST",
                payload={
                    "repository_id": repository.id,
                    "objective": "Fix summarize in src/summary.py so it includes the first value and passes test_summary.py.",
                },
                cookie=cookie, csrf=csrf,
            )
            assert status == 201, (status, body)
            planned = json.loads(body)["job"]
            record["job_id"] = planned["id"]
            record["base_commit"] = planned["base_commit"]
            record["plan_steps"] = len(planned["plan"]["steps"])
            record["plan_sha256"] = planned["plan_sha256"]

            stage = "authenticated_approval"
            status, _, body = _request(
                server, f"{API_PREFIX}/engineering/jobs/{planned['id']}/authorize",
                method="POST",
                payload={"confirmed": True, "plan_sha256": planned["plan_sha256"]},
                cookie=cookie, csrf=csrf,
            )
            assert status == 200, (status, body)
            auth_resp = json.loads(body)
            record["production_execution_enabled"] = auth_resp["production_execution_enabled"]
            record["authorization_sha256"] = auth_resp["job"]["authorization_sha256"]

            stage = "verify_product_execute_disabled"
            status, _, body = _request(
                server, f"{API_PREFIX}/engineering/jobs/{planned['id']}/execute",
                method="POST", payload={"confirm": True}, cookie=cookie, csrf=csrf,
            )
            assert status == 423, (status, body)
            record["product_execute_gate"] = json.loads(body)["error"]

            stage = "opt_in_docker_execution_and_repair"
            runner = EngineeringJobService(db, policy=policy, execution_enabled=True)
            backend = RestrictedDockerBackend(PINNED_PYTHON_IMAGE, enabled=True)
            adapter = LocalPythonEngineeringAdapter(client, model="qwen3.5-4b",
                                                    max_output_tokens=2048)
            completed = runner.execute_authorized(
                "alice", "workspace", planned["id"], backend, adapter,
            )
            record["job_state"] = completed["state"]
            record["cleanup_state"] = completed["cleanup_state"]
            record["command_exit_codes"] = [
                item.get("exit_code") for item in completed["results"]
                if "exit_code" in item
            ]
            record["repaired_from_failure"] = (
                len(record["command_exit_codes"]) >= 2
                and record["command_exit_codes"][0] != 0
                and record["command_exit_codes"][-1] == 0
            )

            stage = "authenticated_artifact_review_and_export"
            status, _, body = _request(
                server, f"{API_PREFIX}/engineering/jobs/{planned['id']}/artifacts",
                cookie=cookie,
            )
            assert status == 200, (status, body)
            artifacts = json.loads(body)["artifacts"]
            decoded = {
                item["path"]: base64.b64decode(item["content_base64"]).decode("utf-8")
                for item in artifacts
            }
            record["exported_paths"] = sorted(decoded)
            record["patch_validated"] = (
                "src/summary.py" in decoded
                and "sum(values)" in decoded["src/summary.py"]
            )

            stage = "verify_canonical_repo_untouched"
            git_status = subprocess.run(
                ["git", "-C", str(repo_path), "status", "--porcelain"],
                check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            ).stdout.strip()
            record["canonical_repo_unchanged"] = (
                git_status == ""
                and (repo_path / "src/summary.py").read_text(encoding="utf-8") == SOURCES["src/summary.py"]
            )

            record["broad_execution_grant_absent"] = not policy.is_granted(
                "alice", "workspace", repository.id, CodingCapability.EXECUTE_VERIFICATION
            )
            record["status"] = "PASSED" if (
                completed["state"] == "completed"
                and completed["cleanup_state"] == "clean"
                and record["product_execute_gate"] == "real_execution_disabled"
                and record["repaired_from_failure"]
                and record["patch_validated"]
                and record["canonical_repo_unchanged"]
                and record["broad_execution_grant_absent"]
            ) else "FAILED"
        except Exception as exc:
            record["stage"] = stage
            record["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
    print(json.dumps(record, sort_keys=True))
    return 0 if record["status"] == "PASSED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
