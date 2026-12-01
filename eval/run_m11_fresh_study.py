"""Fresh, evaluation-only M11 A/B/C/D run using one resident local model."""
from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Mapping

from eval.m11_experiment import STUDY_CONFIG, activate_skills, skill_provenance
from eval.m11_runner import (
    EXPECTED_MODEL_SHA256,
    LLAMA_SERVER,
    MODEL_PATH,
    M11StudyRunner,
    StudyResourceGate,
    load_case_inputs,
    score_outcome,
    selection_for_case,
    verify_local_model,
)
from eval.m11_study import StudyRecorder, verify_case_digests
from jarvis_core.llamacpp import LlamaServerClient
from jarvis_core.diagnostic_evidence import DIAGNOSTIC_SYSTEM_PROMPT


RUNTIME_PROFILE = "m11-qwen4b-ctx4096-eval-v1"
PORT = 8080
RUNTIME_FLAGS = (
    "--model", str(MODEL_PATH), "--host", "127.0.0.1", "--ctx-size", "4096",
    "--cache-type-k", "q8_0", "--cache-type-v", "q8_0", "--parallel", "1",
    "--flash-attn", "on", "--no-cache-prompt", "--cache-ram", "0",
    "--ctx-checkpoints", "0", "--reasoning-budget", "0", "--models-max", "1",
    "--no-models-autoload", "--no-mmproj", "--no-ui", "--no-cors-credentials",
    "--cors-origins", "localhost", "--offline", "--port", str(PORT),
)
EXPECTED_BASELINE_COMMIT = "1ea2f1990b06ea2ae54b783dcfb8082fbab57121"
STUDY_ROOT = Path(__file__).resolve().parent / "results" / "m11_skill_agent_study"
SAMPLER = Path(__file__).resolve().parent / "results" / "m11_memory_investigation" / "sample_memory.ps1"
MIN_PRELOAD_MIB = 4_630
MIN_RUNTIME_MIB = 2_048


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False).encode("utf-8")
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


def _memory_available_mib() -> int:
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("GlobalMemoryStatusEx failed")
    return int(status.ullAvailPhys // (1024 * 1024))


def _nvidia_snapshot() -> dict[str, Any] | None:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.used,memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        if result.returncode:
            return None
        parts = [part.strip() for part in result.stdout.strip().splitlines()[0].split(",")]
        return {"name": parts[0], "total_mib": int(parts[1]),
                "used_mib": int(parts[2]), "free_mib": int(parts[3])}
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        return None


def _process_inventory() -> list[dict[str, Any]]:
    script = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -match 'python|llama|ollama|lmstudio|bionic' } | "
        "Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=8, check=False,
        )
        if result.returncode or not result.stdout.strip():
            return []
        values = json.loads(result.stdout)
        return values if isinstance(values, list) else [values]
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return []


def _competing_inference(inventory: list[dict[str, Any]], own_pid: int | None) -> bool:
    for proc in inventory:
        pid = proc.get("ProcessId")
        if own_pid is not None and pid == own_pid:
            continue
        name = str(proc.get("Name") or "").casefold()
        command = str(proc.get("CommandLine") or "").casefold()
        if name in {"llama-server.exe", "ollama.exe", "ollama_llama_server.exe"}:
            return True
        if name == "python.exe" and any(term in command for term in (
            "inspect_arabic_candidates", "embedding", "sentence_transformers",
            "transformers", "llama_cpp",
        )):
            return True
    return False


class SafeLiteral(ast.NodeVisitor):
    """Evaluate only strings, string concatenation, and frozen literal containers."""

    def visit_Constant(self, node: ast.Constant) -> Any:
        if isinstance(node.value, (str, int, float, bool, type(None))):
            return node.value
        raise ValueError("unsupported baseline literal")

    def visit_Set(self, node: ast.Set) -> set[Any]:
        return {self.visit(item) for item in node.elts}

    def visit_List(self, node: ast.List) -> list[Any]:
        return [self.visit(item) for item in node.elts]

    def visit_Tuple(self, node: ast.Tuple) -> tuple[Any, ...]:
        return tuple(self.visit(item) for item in node.elts)

    def visit_BinOp(self, node: ast.BinOp) -> Any:
        if isinstance(node.op, ast.Add):
            return self.visit(node.left) + self.visit(node.right)
        raise ValueError("unsupported baseline expression")

    def visit_Call(self, node: ast.Call) -> Any:
        if (isinstance(node.func, ast.Name) and node.func.id == "frozenset"
                and len(node.args) == 1 and not node.keywords):
            return frozenset(self.visit(node.args[0]))
        raise ValueError("unsupported baseline call")

    def generic_visit(self, node: ast.AST) -> Any:
        raise ValueError(f"unsupported baseline syntax: {type(node).__name__}")


def _recovered_baseline_prompt() -> tuple[str, dict[str, str]]:
    source = subprocess.run(
        ["git", "show", f"{EXPECTED_BASELINE_COMMIT}:jarvis_core/diagnostic_evidence.py"],
        capture_output=True, text=True, check=True, timeout=10,
    ).stdout
    tree = ast.parse(source)
    prompt = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "DIAGNOSTIC_SYSTEM_PROMPT"
            for target in node.targets
        ):
            prompt = SafeLiteral().visit(node.value)
            break
    if not isinstance(prompt, str):
        raise ValueError("could not recover the original A system prompt")
    prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    if prompt_sha != "5e10b2e82c0275274cfe91588780a2388d97a6c85a8529bc3ea495af2f4e5e0f":
        raise ValueError("recovered A system-prompt digest does not match the retained provenance")
    provenance = {
        "source_commit": EXPECTED_BASELINE_COMMIT,
        "source_file": "jarvis_core/diagnostic_evidence.py",
        "source_blob_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "prompt_sha256": prompt_sha,
        "scope": "Recovered original prompt; shared current evidence selector and validator",
    }
    if prompt == DIAGNOSTIC_SYSTEM_PROMPT:
        raise ValueError("expected the recovered baseline prompt to be distinct")
    return prompt, provenance


def _focused_digest_preflight(cases: tuple[dict[str, Any], ...],
                              key_map: Mapping[str, Mapping[str, Any]],
                              prompt_a: str, baseline_provenance: Mapping[str, str],
                              variants: tuple[str, ...]) -> dict[str, Any]:
    """Persist/reload/verify all variant-case inputs in a temporary directory; no inference."""
    with tempfile.TemporaryDirectory(prefix="m11-digest-preflight-") as directory:
        root = Path(directory)
        verified = 0
        for variant in variants:
            for case in cases:
                task = str(case.get("prompt") or "")
                skills = activate_skills(task) if variant in {"C", "D"} else ()
                config = M11StudyRunner.configuration_for_variant(
                    variant, str(MODEL_PATH), EXPECTED_MODEL_SHA256, skills,
                    runtime_flags=RUNTIME_FLAGS, runtime_profile=RUNTIME_PROFILE,
                    system_prompt_a=prompt_a, baseline_provenance=baseline_provenance,
                )
                recorder = StudyRecorder(
                    config, root=root, run_id=f"preflight-{variant}-{len(skills)}"
                )
                selection = selection_for_case(case)
                identity = _identities(case["case_id"])
                hashes = recorder.begin_case(
                    case["case_id"],
                    request={"task": task, "variant": variant},
                    evidence=case,
                    identities=identity,
                    selected_components=[
                        component.to_metadata() | {"content": component.content}
                        for component in selection.components
                    ],
                    budgets=STUDY_CONFIG,
                )
                saved = json.loads(recorder.path.read_text(encoding="utf-8"))
                event = next(
                    event for event in saved["events"]
                    if event.get("type") == "case_started"
                    and event.get("payload", {}).get("case_id") == case["case_id"]
                )
                if not verify_case_digests(event):
                    raise ValueError(f"canonical digest verification failed: {variant}/{case['case_id']}")
                if (event["payload"]["request_sha256"] != hashes["request_sha256"]
                        or event["payload"]["evidence_sha256"] != hashes["evidence_sha256"]):
                    raise ValueError(f"canonical digest mismatch: {variant}/{case['case_id']}")
                verified += 1
        return {"persisted_and_reloaded_case_inputs": verified, "inference_calls": 0,
                "passed": verified == len(cases) * len(variants)}


def _identities(case_id: str) -> dict[str, Any]:
    run_number = int(hashlib.sha256(case_id.encode("utf-8")).hexdigest()[:8], 16) or 1
    revision = hashlib.sha256((case_id + ":run").encode("utf-8")).hexdigest()[:40]
    return {"repository_id": 1, "run_id": run_number, "run_revision": revision,
            "source_revision": revision}


def _preload_sample_summary(path: Path) -> dict[str, Any]:
    records = [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines()
               if line.strip()]
    if len(records) < 2 or any(x.get("stage") != "fresh-preload-10s" for x in records):
        raise ValueError("the required 10-second preload sampler did not produce enough samples")
    available = [int(round(x["system"]["available_physical_mib"])) for x in records]
    minimum, maximum = min(available), max(available)
    if minimum < MIN_PRELOAD_MIB:
        raise ValueError(f"preload sample crossed the {MIN_PRELOAD_MIB} MiB gate")
    if maximum - minimum > 512:
        raise ValueError("preload physical memory was not stable across the 10-second sample")
    return {"samples": len(records), "available_min_mib": minimum,
            "available_max_mib": maximum, "range_mib": maximum - minimum,
            "start_timestamp": records[0]["timestamp"],
            "end_timestamp": records[-1]["timestamp"]}


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run(args: argparse.Namespace) -> int:
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True,
        timeout=5, check=True,
    ).stdout.strip()
    branch = subprocess.run(
        ["git", "branch", "--show-current"], capture_output=True, text=True,
        timeout=5, check=True,
    ).stdout.strip()
    base_ancestor = subprocess.run(
        ["git", "merge-base", "--is-ancestor",
         "d40a624ce82602985a2aa04738e1bcbb8ebd0256", "HEAD"],
        timeout=5, check=False,
    )
    if (base_ancestor.returncode != 0
            or branch != "feature/m11-developer-integrations"):
        raise RuntimeError("repository baseline or branch does not match the approved checkpoint")
    variants = tuple(args.variants)
    if not variants or len(set(variants)) != len(variants):
        raise ValueError("variant selection must be non-empty and unique")
    cases = load_case_inputs(Path("eval/m11_candidate_engineering_cases.json"))
    key_data = json.loads(Path("eval/m11_candidate_engineering_key.json").read_text(encoding="utf-8"))
    key_map = {item["case_id"]: item for item in key_data["cases"]}
    if set(key_map) != {item["case_id"] for item in cases}:
        raise ValueError("development case/key IDs differ")

    if "A" in variants:
        prompt_a, baseline_provenance = _recovered_baseline_prompt()
    else:
        prompt_a, baseline_provenance = DIAGNOSTIC_SYSTEM_PROMPT, {}
    digest_preflight = _focused_digest_preflight(
        cases, key_map, prompt_a, baseline_provenance, variants
    )
    if not digest_preflight["passed"]:
        raise ValueError("canonical provenance preflight failed")
    model_sha = verify_local_model()
    if model_sha != EXPECTED_MODEL_SHA256:
        raise ValueError("local model digest changed")
    preload = _preload_sample_summary(args.preload_samples)

    run_id = args.run_id or f"m11-fresh-{datetime.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:8]}"
    if any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for char in run_id):
        raise ValueError("invalid fresh run ID")
    manifest_path = STUDY_ROOT / f"{run_id}-manifest.json"
    summary_path = STUDY_ROOT / f"{run_id}-summary.json"
    memory_path = STUDY_ROOT / f"{run_id}-process-memory.jsonl"
    if any(path.exists() for path in (manifest_path, summary_path, memory_path)):
        raise FileExistsError("fresh run ID already exists; prior artifacts are never overwritten")
    if not LLAMA_SERVER.is_file():
        raise FileNotFoundError("approved portable llama-server is missing")
    if Path("eval/results/m11_memory_investigation/server.pid").is_file():
        # Historical PID file is retained as evidence; check process inventory, not the stale PID value.
        pass
    inventory = _process_inventory()
    if any(str(x.get("Name", "")).casefold() in {
        "llama-server.exe", "ollama.exe", "ollama_llama_server.exe"
    } for x in inventory):
        raise RuntimeError("a competing local inference process is active")
    if any(str(x.get("Name", "")).casefold() == "python.exe"
           and "inspect_arabic_candidates" in str(x.get("CommandLine", "")).casefold()
           for x in inventory):
        raise RuntimeError("the known heavy MizanIQ candidate-inspection workload is active")

    available = _memory_available_mib()
    if available < MIN_PRELOAD_MIB:
        raise RuntimeError(f"immediate preload RAM {available} MiB is below the gate")
    gate = StudyResourceGate()
    if not gate.preload_allowed({
        "free_ram_mib": available, "runtime_floor_mib": MIN_RUNTIME_MIB,
        "competing_inference_active": False, "model_sha256": model_sha,
    }):
        raise RuntimeError("preload admission failed")

    manifest: dict[str, Any] = {
        "run_id": run_id, "status": "preload_admitted",
        "started_utc": _timestamp(), "branch": "feature/m11-developer-integrations",
        "head": head,
        "development_only": True, "suite": "m11-candidate-engineering-v1",
        "case_ids": [x["case_id"] for x in cases],
        "model_sha256": model_sha, "model_path": str(MODEL_PATH),
        "runtime_profile": RUNTIME_PROFILE, "runtime_flags": list(RUNTIME_FLAGS),
        "study_budget": STUDY_CONFIG, "temperature": 0.1,
        "preload_gate_mib": MIN_PRELOAD_MIB, "runtime_floor_mib": MIN_RUNTIME_MIB,
        "preload_samples": preload, "preload_snapshot_mib": available,
        "digest_preflight": digest_preflight,
        "baseline_a": baseline_provenance | {
            "evidence_selector": "shared selector at repository HEAD",
            "report_validator": "shared validator at repository HEAD",
        },
        "preload_process_inventory": inventory,
        "memory_samples": str(memory_path),
        "variants_order": list(variants),
        "scoring_key_sha256": hashlib.sha256(
            Path("eval/m11_candidate_engineering_key.json").read_bytes()
        ).hexdigest(),
        "input_cases_sha256": hashlib.sha256(
            Path("eval/m11_candidate_engineering_cases.json").read_bytes()
        ).hexdigest(),
    }
    _atomic_json(manifest_path, manifest)

    sampler = subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(SAMPLER),
         "-OutputPath", str(memory_path), "-Stage", f"{run_id}-live",
         "-DurationSeconds", "3600"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    server_log = STUDY_ROOT / f"{run_id}-llama-server.log"
    server_err = STUDY_ROOT / f"{run_id}-llama-server.stderr.log"
    log_out = server_log.open("ab")
    log_err = server_err.open("ab")
    server: subprocess.Popen[bytes] | None = None
    monitor_stop = threading.Event()
    floor_breached = threading.Event()
    floor_detail: dict[str, Any] = {}
    process_id = os.getpid()

    def floor_monitor() -> None:
        while not monitor_stop.wait(0.5):
            try:
                free = _memory_available_mib()
                if free < MIN_RUNTIME_MIB:
                    floor_detail.update({"timestamp_utc": _timestamp(),
                                         "available_ram_mib": free})
                    floor_breached.set()
                    if server is not None and server.poll() is None:
                        server.terminate()
                    return
            except Exception as exc:
                floor_detail.update({"monitor_error": type(exc).__name__,
                                     "timestamp_utc": _timestamp()})
                return

    results: list[dict[str, Any]] = []
    resource_samples: list[dict[str, Any]] = []
    recorder_cache: dict[str, tuple[StudyRecorder, M11StudyRunner]] = {}
    try:
        server = subprocess.Popen(
            [str(LLAMA_SERVER), *RUNTIME_FLAGS],
            stdin=subprocess.DEVNULL, stdout=log_out, stderr=log_err,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        manifest["server_pid"] = server.pid
        manifest["status"] = "loading"
        _atomic_json(manifest_path, manifest)
        threading.Thread(target=floor_monitor, name="m11-memory-floor-monitor",
                         daemon=True).start()

        base_url = f"http://127.0.0.1:{PORT}"
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            if floor_breached.is_set():
                raise RuntimeError("runtime RAM floor crossed during model loading")
            if server.poll() is not None:
                raise RuntimeError(f"llama-server exited during load with code {server.returncode}")
            try:
                with urllib.request.urlopen(base_url + "/health", timeout=2) as response:
                    if response.status == 200:
                        break
            except (OSError, urllib.error.URLError):
                pass
            time.sleep(1)
        else:
            raise TimeoutError("llama-server did not become healthy")
        post_load = _memory_available_mib()
        if post_load < MIN_RUNTIME_MIB:
            raise RuntimeError("post-load available RAM is below the runtime floor")
        manifest["status"] = "running"
        manifest["post_load_available_ram_mib"] = post_load
        _atomic_json(manifest_path, manifest)

        def snapshot() -> Mapping[str, Any]:
            free = _memory_available_mib()
            gpu = _nvidia_snapshot()
            inventory_now = _process_inventory()
            competitors = _competing_inference(inventory_now, server.pid if server else None)
            alive = bool(server and server.poll() is None)
            item = {
                "timestamp_utc": _timestamp(), "free_ram_mib": free,
                "runtime_floor_mib": free, "competing_inference_active": competitors,
                "model_sha256": model_sha, "free_vram_mib": gpu.get("free_mib") if gpu else None,
                "used_vram_mib": gpu.get("used_mib") if gpu else None,
                "total_vram_mib": gpu.get("total_mib") if gpu else None,
                "model_loaded": alive, "active_model": str(MODEL_PATH) if alive else None,
                "resident_model_count": 1 if alive else 0,
                "backend_processes": [f"{server.pid}|llama-server.exe"] if alive and server else [],
                "evaluation_runner_pid": process_id,
            }
            resource_samples.append(item)
            if free < MIN_RUNTIME_MIB:
                floor_detail.update({"timestamp_utc": item["timestamp_utc"],
                                     "available_ram_mib": free,
                                     "process_inventory": inventory_now})
                floor_breached.set()
                if alive and server:
                    server.terminate()
            return item

        for variant in variants:
            for case in cases:
                if floor_breached.is_set() or server.poll() is not None:
                    break
                selection = selection_for_case(case)
                task = str(case.get("prompt") or "")
                skills = activate_skills(task) if variant in {"C", "D"} else ()
                config = M11StudyRunner.configuration_for_variant(
                    variant, str(MODEL_PATH), model_sha, skills,
                    runtime_flags=RUNTIME_FLAGS, runtime_profile=RUNTIME_PROFILE,
                    system_prompt_a=prompt_a, baseline_provenance=baseline_provenance,
                )
                key = hashlib.sha256(json.dumps(
                    config, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                ).encode("utf-8")).hexdigest()
                if key not in recorder_cache:
                    recorder = StudyRecorder(
                        config, run_id=f"{run_id}-{variant}", root=STUDY_ROOT
                    )
                    if recorder.path.exists() and recorder.data.get("events"):
                        raise FileExistsError("fresh configuration unexpectedly resolves to prior events")
                    runner = M11StudyRunner(
                        LlamaServerClient(base_url, timeout=120, cache_prompt=False,
                                          disable_thinking=True),
                        str(MODEL_PATH), model_sha, recorder=recorder,
                        resource_snapshot=snapshot, admission=StudyResourceGate(),
                        runtime_flags=RUNTIME_FLAGS, runtime_profile=RUNTIME_PROFILE,
                        system_prompt_a=prompt_a, baseline_provenance=baseline_provenance,
                    )
                    recorder_cache[key] = (recorder, runner)
                recorder, runner = recorder_cache[key]
                start_utc = _timestamp()
                try:
                    output = runner.run_case(
                        variant, case["case_id"], task, selection,
                        workspace_id=f"{run_id}-development",
                        identities=_identities(case["case_id"]),
                        evidence=case,
                    )
                    recorder.completed_case(
                        case["case_id"],
                        recorder.case_started(case["case_id"]) or {},
                    )
                    completed_event = next(
                        (e["payload"] for e in reversed(recorder.data["events"])
                         if e.get("type") == "case_completed"
                         and e.get("payload", {}).get("case_id") == case["case_id"]),
                        None,
                    )
                    metrics = completed_event.get("metrics", {}) if completed_event else {}
                    score = score_outcome(output, selection, key_map[case["case_id"]])
                    finished_utc = _timestamp()
                    row = {
                        "variant": variant, "case_id": case["case_id"],
                        "started_utc": start_utc, "finished_utc": finished_utc,
                        "status": output.get("status"),
                        "failure_category": output.get("failure_category"),
                        "outcome_class": (
                            "resource_denial" if output.get("failure_category") == "resource_admission_denied"
                            else "harness_or_provider_failure" if output.get("status") == "not_run"
                            else "intelligence_result"
                        ),
                        "score": score, "metrics": metrics,
                        "agent_roles": output.get("roles", []),
                        "validation_status": output.get("validation_status"),
                        "issue_codes": output.get("issue_codes", []),
                        "selected_candidate": output.get("selected_candidate"),
                        "model_explanation": output.get("model_explanation"),
                        "resource_samples": [
                            sample for sample in resource_samples
                            if start_utc <= sample["timestamp_utc"] <= finished_utc
                        ],
                    }
                    results.append(row)
                    _atomic_json(summary_path, {
                        "run_id": run_id, "status": "running", "results": results,
                    })
                except Exception as exc:
                    failure = {
                        "variant": variant, "case_id": case["case_id"],
                        "started_utc": start_utc, "finished_utc": _timestamp(),
                        "status": "harness_failure", "failure_category": type(exc).__name__,
                        "error": str(exc)[:1000], "outcome_class": "harness_failure",
                    }
                    recorder.event("harness_failure", failure)
                    results.append(failure)
                    _atomic_json(summary_path, {
                        "run_id": run_id, "status": "partial", "results": results,
                    })
                    if floor_breached.is_set() or server.poll() is not None:
                        break
            if floor_breached.is_set() or server.poll() is not None:
                break

        manifest["status"] = "partial_safety_stop" if floor_breached.is_set() else (
            "complete" if len(results) == len(cases) * len(variants) else "partial"
        )
        manifest["finished_utc"] = _timestamp()
        manifest["runtime_floor_event"] = floor_detail or None
        manifest["completed_case_count"] = len(results)
        manifest["resource_sample_count"] = len(resource_samples)
        _atomic_json(manifest_path, manifest)
        _atomic_json(summary_path, {
            "run_id": run_id, "status": manifest["status"],
            "manifest": str(manifest_path), "results": results,
        })
        return 0 if manifest["status"] == "complete" else 2
    finally:
        monitor_stop.set()
        if server is not None and server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
        if sampler.poll() is None:
            sampler.terminate()
            try:
                sampler.wait(timeout=5)
            except subprocess.TimeoutExpired:
                sampler.kill()
                sampler.wait(timeout=5)
        log_out.close()
        log_err.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--preload-samples", required=True, type=Path)
    parser.add_argument("--run-id")
    parser.add_argument("--variants", nargs="+", choices=("B", "C", "D", "A"),
                        default=("B", "C", "D", "A"))
    args = parser.parse_args()
    try:
        status = _run(args)
    except Exception as exc:
        print(f"M11 fresh run stopped before/at safety gate: {type(exc).__name__}: {exc}")
        raise
    raise SystemExit(status)


if __name__ == "__main__":
    main()
