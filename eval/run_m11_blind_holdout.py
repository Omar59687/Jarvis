"""Blinded, evaluation-only execution of frozen M11 Architecture B inputs.

This entry point deliberately has no scoring-key or semantic-scoring dependency.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import threading
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Mapping

from eval.m11_experiment import STUDY_CONFIG
from eval.m11_runner import (
    EXPECTED_MODEL_SHA256, LLAMA_SERVER, MODEL_PATH, M11StudyRunner,
    StudyResourceGate, load_case_inputs, verify_local_model,
)
from eval.m11_study import StudyRecorder, verify_case_digests
from eval.m11a_readiness import (
    ACCEPTANCE_CRITERIA, prepare_readiness, selection_for_holdout_case,
    validate_acceptance_manifest,
)
from jarvis_core.diagnostic_evidence import DIAGNOSTIC_SYSTEM_PROMPT
from jarvis_core.llamacpp import LlamaServerClient


RUNTIME_PROFILE = "m11-qwen4b-ctx4096-eval-v1"
RUNTIME_FLAGS = (
    "--model", str(MODEL_PATH), "--host", "127.0.0.1", "--ctx-size", "4096",
    "--cache-type-k", "q8_0", "--cache-type-v", "q8_0", "--parallel", "1",
    "--flash-attn", "on", "--no-cache-prompt", "--cache-ram", "0",
    "--ctx-checkpoints", "0", "--reasoning-budget", "0", "--models-max", "1",
    "--no-models-autoload", "--no-mmproj", "--no-ui", "--no-cors-credentials",
    "--cors-origins", "localhost", "--offline", "--port", "8080",
)
RESULT_ROOT = Path(__file__).resolve().parent / "results" / "m11_a_blind"
SAMPLER = Path(__file__).resolve().parent / "results" / "m11_memory_investigation" / "sample_memory.ps1"
MIN_PRELOAD_MIB = 4_630
MIN_RUNTIME_MIB = 2_048
FROZEN_CANDIDATE = "c424c01ee28298cedc4deb345bb76b2296c0ebc9"
RUNNER_CHANGE_ALLOWLIST = {
    "eval/run_m11_blind_holdout.py",
    "eval/m11a_readiness.py",
    "tests/test_m11_blind_holdout.py",
    "tests/test_m11a_readiness.py",
    "docs/M11A_FINAL_HOLDOUT_HANDOFF.md",
    "eval/holdouts/m11-a/verification-record.json",
    "eval/holdouts/m11-a/readiness-record.json",
}


def _atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False).encode("utf-8")
    fd, temporary = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _available_ram_mib() -> int:
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    state = MEMORYSTATUSEX()
    state.dwLength = ctypes.sizeof(state)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
        raise OSError("GlobalMemoryStatusEx failed")
    return int(state.ullAvailPhys // (1024 * 1024))


def _gpu() -> dict[str, Any] | None:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.used,memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        if result.returncode:
            return None
        name, total, used, free = (part.strip() for part in result.stdout.splitlines()[0].split(","))
        return {"name": name, "total_mib": int(total), "used_mib": int(used), "free_mib": int(free)}
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        return None


def _processes() -> list[dict[str, Any]]:
    ps = (
        "Get-CimInstance Win32_Process | Where-Object { $_.Name -match "
        "'python|llama|ollama|lmstudio|bionic' } | "
        "Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=8, check=False,
        )
        values = json.loads(result.stdout) if result.returncode == 0 and result.stdout.strip() else []
        return values if isinstance(values, list) else [values]
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return []


def _worker_memory(pid: int) -> dict[str, Any]:
    script = (
        f"Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}' | "
        "Select-Object ProcessId,WorkingSetSize,PrivatePageCount | ConvertTo-Json -Compress"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=5, check=False,
        )
        value = json.loads(result.stdout) if result.returncode == 0 and result.stdout.strip() else {}
        return {
            "working_set_mib": round(int(value.get("WorkingSetSize", 0)) / 1048576, 2),
            "private_mib": round(int(value.get("PrivatePageCount", 0)) / 1048576, 2),
        }
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, TypeError, ValueError):
        return {"unavailable": True}


def _competing(inventory: list[dict[str, Any]], own_pid: int | None = None) -> bool:
    for process in inventory:
        if own_pid is not None and process.get("ProcessId") == own_pid:
            continue
        name = str(process.get("Name") or "").casefold()
        command = str(process.get("CommandLine") or "").casefold()
        if name in {"llama-server.exe", "ollama.exe", "ollama_llama_server.exe"}:
            return True
        if name == "python.exe" and any(term in command for term in (
            "inspect_arabic_candidates", "embedding", "sentence_transformers",
            "transformers", "llama_cpp",
        )):
            return True
    return False


def _sample_preload(path: Path) -> dict[str, Any]:
    records = [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    if len(records) < 2 or any(record.get("stage") != "m11-a-preload-10s" for record in records):
        raise RuntimeError("10-second preload RAM sampler did not produce sufficient samples")
    levels = [int(round(row["system"]["available_physical_mib"])) for row in records]
    if min(levels) < MIN_PRELOAD_MIB or max(levels) - min(levels) > 512:
        raise RuntimeError("preload RAM gate/stability check failed")
    return {"samples": len(records), "minimum_mib": min(levels), "maximum_mib": max(levels),
            "range_mib": max(levels) - min(levels)}


def _case_class(result: Mapping[str, Any]) -> str:
    if result.get("status") == "not_run":
        return "safe_fallback_abstention"
    if result.get("validation_status") == "invalid":
        return "rejected"
    if result.get("validation_status") == "needs_review":
        return "needs_review"
    if result.get("cause_candidate_index") is None:
        return "needs_review"
    return "accepted_decision"


def _case_identities(case: Mapping[str, Any]) -> dict[str, Any]:
    provenance = case.get("provenance")
    if not isinstance(provenance, Mapping):
        raise ValueError("case provenance is required")
    return {
        "repository_id": provenance["repository_id"],
        "run_id": provenance["workflow_run_id"],
        "run_revision": provenance["workflow_run_sha"],
        "source_revision": provenance["workflow_run_sha"],
    }


def _assert_frozen_execution_tree() -> None:
    paths = ("jarvis_core", "eval/run_m11_blind_holdout.py", "eval/m11a_readiness.py")
    tracked = subprocess.run(
        ["git", "diff", "--name-only", "HEAD", "--", *paths],
        capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard", "--", *paths],
        capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    if tracked or untracked:
        raise RuntimeError("frozen candidate/evaluation execution files must be committed and clean")


def run(dataset: Path, preload_samples: Path, acceptance_manifest: Path,
        run_id: str | None = None) -> Path:
    import uuid as _uuid

    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    branch = subprocess.run(["git", "branch", "--show-current"], capture_output=True, text=True, check=True).stdout.strip()
    if branch != "feature/m11-developer-integrations":
        raise RuntimeError("candidate commit/branch differs from frozen M11-A baseline")
    _assert_frozen_execution_tree()
    if head != FROZEN_CANDIDATE:
        is_ancestor = subprocess.run(
            ["git", "merge-base", "--is-ancestor", FROZEN_CANDIDATE, head],
            capture_output=True, text=True, check=False,
        )
        changed = subprocess.run(
            ["git", "diff", "--name-only", FROZEN_CANDIDATE, head],
            capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        if is_ancestor.returncode != 0 or not changed or not set(changed) <= RUNNER_CHANGE_ALLOWLIST:
            raise RuntimeError("post-candidate commit is not the approved evaluation-only runner checkpoint")
    dataset_sha = hashlib.sha256(dataset.read_bytes()).hexdigest()
    frozen = validate_acceptance_manifest(acceptance_manifest, dataset_sha)
    readiness = prepare_readiness(dataset, frozen["dataset_sha256"])
    cases = load_case_inputs(dataset)
    if len(cases) != 20 or len({str(c.get("case_id", "")) for c in cases}) != 20:
        raise ValueError("expected 20 uniquely identified model-visible cases")
    model_sha = verify_local_model()
    if not _sample_preload(preload_samples):
        raise RuntimeError("preload samples missing")
    run_id = run_id or f"m11-a-{datetime.now().strftime('%Y%m%d')}-{_uuid.uuid4().hex[:10]}"
    if not all(c.isalnum() or c in "_.-" for c in run_id) or not run_id:
        raise ValueError("invalid run id")
    root = (RESULT_ROOT / run_id).resolve()
    if root.exists() or RESULT_ROOT.resolve() not in root.parents:
        raise FileExistsError("run path already exists or escaped results root")
    if not LLAMA_SERVER.is_file():
        raise FileNotFoundError("approved local llama-server is unavailable")
    inventory = _processes()
    if any(str(row.get("Name", "")).casefold() in
           {"llama-server.exe", "ollama.exe", "ollama_llama_server.exe"} for row in inventory):
        raise RuntimeError("competing model server is active")
    if _competing(inventory):
        raise RuntimeError("competing heavy inference workload is active")
    if _available_ram_mib() < MIN_PRELOAD_MIB:
        raise RuntimeError("immediate preload RAM is below 4630 MiB")

    cfg = M11StudyRunner.configuration_for_variant(
        "B", str(MODEL_PATH), model_sha, (), runtime_flags=RUNTIME_FLAGS,
        runtime_profile=RUNTIME_PROFILE,
    )
    recorder = StudyRecorder(cfg, root=root, run_id=f"{run_id}-B")
    output_path = root / "results.json"
    manifest = {
        "run_id": run_id, "status": "preload_admitted", "candidate_commit": head,
        "branch": branch, "dataset_sha256": dataset_sha,
        "case_ids": [case["case_id"] for case in cases], "runtime_profile": RUNTIME_PROFILE,
        "runtime_flags": list(RUNTIME_FLAGS), "model_sha256": model_sha,
        "preload_samples": _sample_preload(preload_samples), "preload_gate_mib": MIN_PRELOAD_MIB,
        "runtime_floor_mib": MIN_RUNTIME_MIB, "preload_process_inventory": inventory,
        "acceptance_manifest_sha256": hashlib.sha256(
            acceptance_manifest.read_bytes()
        ).hexdigest(),
        "acceptance_criteria": dict(ACCEPTANCE_CRITERIA),
        "readiness": readiness,
        "production_enabled": False, "skills_enabled": False, "multi_agent_enabled": False,
    }
    _atomic_json(root / "manifest.json", manifest)
    server_log = (root / "model-worker.log").open("wb")
    server = None
    samples: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    monitor_stop = threading.Event()
    floor_event: dict[str, Any] = {}
    try:
        server = subprocess.Popen(
            [str(LLAMA_SERVER), *RUNTIME_FLAGS], stdin=subprocess.DEVNULL,
            stdout=server_log, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        manifest.update(status="loading", server_pid=server.pid)
        _atomic_json(root / "manifest.json", manifest)
        endpoint = "http://127.0.0.1:8080"
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            if server.poll() is not None:
                raise RuntimeError("model worker exited while loading")
            try:
                with urllib.request.urlopen(endpoint + "/health", timeout=2) as response:
                    if response.status == 200:
                        break
            except (OSError, urllib.error.URLError):
                pass
            if _available_ram_mib() < MIN_RUNTIME_MIB:
                raise RuntimeError("2048 MiB runtime floor breached during load")
            time.sleep(1)
        else:
            raise TimeoutError("model worker did not become healthy")
        client = LlamaServerClient(endpoint, timeout=120, cache_prompt=False, disable_thinking=True)

        def monitor_floor() -> None:
            while not monitor_stop.wait(0.5):
                try:
                    free = _available_ram_mib()
                    if free < MIN_RUNTIME_MIB:
                        floor_event.update({
                            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                            "available_ram_mib": free,
                        })
                        if server is not None and server.poll() is None:
                            server.terminate()
                        return
                except Exception as error:
                    floor_event.update({
                        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                        "monitor_error": type(error).__name__,
                    })
                    if server is not None and server.poll() is None:
                        server.terminate()
                    return

        threading.Thread(target=monitor_floor, name="m11-a-memory-floor-monitor",
                         daemon=True).start()

        def snapshot() -> Mapping[str, Any]:
            gpu = _gpu()
            free = _available_ram_mib()
            current = _processes()
            worker_mem = _worker_memory(server.pid)
            item = {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "free_ram_mib": free, "runtime_floor_mib": MIN_RUNTIME_MIB,
                "competing_inference_active": _competing(current, server.pid),
                "model_sha256": model_sha, "free_vram_mib": gpu.get("free_mib") if gpu else None,
                "used_vram_mib": gpu.get("used_mib") if gpu else None,
                "total_vram_mib": gpu.get("total_mib") if gpu else None,
                "model_loaded": server.poll() is None, "active_model": str(MODEL_PATH),
                "resident_model_count": 1, "model_worker_memory": worker_mem,
            }
            samples.append(item)
            if free < MIN_RUNTIME_MIB:
                raise RuntimeError("2048 MiB runtime floor breached")
            return item

        gate = StudyResourceGate()
        runner = M11StudyRunner(
            client, str(MODEL_PATH), model_sha, recorder=recorder,
            resource_snapshot=snapshot, admission=gate, runtime_flags=RUNTIME_FLAGS,
            runtime_profile=RUNTIME_PROFILE,
        )
        for case in cases:
            if floor_event:
                raise RuntimeError("runtime memory monitor stopped inference")
            selection = selection_for_holdout_case(case)
            started = time.monotonic()
            result = runner.run_case(
                "B", case["case_id"], str(case.get("prompt") or ""), selection,
                workspace_id=f"{run_id}-blind", identities=_case_identities(case),
                evidence=case,
            )
            event = recorder.completed_case(case["case_id"], recorder.case_started(case["case_id"]) or {})
            if event is None:
                raise RuntimeError("case completion checkpoint missing")
            row = {
                "case_id": case["case_id"], "classification": _case_class(result),
                "final_result": result, "metrics": event.get("metrics", {}),
                "elapsed_seconds_wall": time.monotonic() - started,
                "request_sha256": (recorder.case_started(case["case_id"]) or {}).get("request_sha256"),
                "evidence_sha256": (recorder.case_started(case["case_id"]) or {}).get("evidence_sha256"),
            }
            rows.append(row)
            _atomic_json(output_path, {"run_id": run_id, "status": "running", "results": rows})
        manifest.update(status="complete", finished_utc=datetime.now(timezone.utc).isoformat(),
                        completed_case_count=len(rows), resource_sample_count=len(samples))
        _atomic_json(root / "telemetry.json", {"samples": samples})
        _atomic_json(output_path, {"run_id": run_id, "status": "complete", "results": rows})
        _atomic_json(root / "manifest.json", manifest)
        return root
    except Exception as exc:
        manifest.update(status="partial", blocker=f"{type(exc).__name__}: {exc}",
                        completed_case_count=len(rows), finished_utc=datetime.now(timezone.utc).isoformat())
        _atomic_json(root / "telemetry.json", {"samples": samples})
        _atomic_json(output_path, {"run_id": run_id, "status": "partial", "results": rows})
        _atomic_json(root / "manifest.json", manifest)
        raise
    finally:
        monitor_stop.set()
        if server is not None and server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
        server_log.close()
        manifest["unload_verified"] = server is None or server.poll() is not None
        manifest["runtime_floor_event"] = floor_event or None
        manifest["finished_utc"] = datetime.now(timezone.utc).isoformat()
        _atomic_json(root / "telemetry.json", {"samples": samples})
        artifact_hashes = {}
        for artifact in sorted(root.iterdir()):
            if artifact.is_file() and artifact.name != "manifest.json":
                artifact_hashes[artifact.name] = hashlib.sha256(artifact.read_bytes()).hexdigest()
        manifest["artifact_sha256"] = artifact_hashes
        _atomic_json(root / "manifest.json", manifest)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--preload-samples", type=Path, required=True)
    parser.add_argument("--run-id")
    args = parser.parse_args()
    print(run(args.dataset, args.preload_samples, args.run_id))


if __name__ == "__main__":
    main()
