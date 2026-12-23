"""Restricted Docker Desktop backend for synthetic/local Python tasks.

The engine remains trusted host infrastructure. The container receives only
validated commit-pinned source bytes via Docker's copy stream; it receives no
host path, profile, credential, socket, or network access.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from io import BytesIO
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import threading
import time
from typing import BinaryIO
from uuid import uuid4

from .coding_agents import AgentTaskInput, AgentChange
from .engineering_runtime import (
    ArtifactEntry, EngineeringRuntimeError, ExecutionResult, PythonCommand,
    PythonCommandRequest, ResourceLimits, _safe_repo_path, validate_artifacts,
    validate_command,
)


PINNED_PYTHON_IMAGE = (
    "python@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b"
)
MAX_SOURCE_FILES = 50
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_ARTIFACT_BYTES = 2 * 1024 * 1024
CONTAINER_NAME_PREFIX = "jarvis-m09-"
_SAFE_TAR_IMPORT = (
    "import os,sys,tarfile; root='/workspace'; "
    "archive=tarfile.open(fileobj=sys.stdin.buffer,mode='r|'); "
    "exec(\"for member in archive:\\n"
    " if not member.isfile() or member.issym() or member.islnk(): raise ValueError('member')\\n"
    " name=member.name.rstrip('/')\\n"
    " if not name or name.startswith('/') or any(p in ('','.','..') for p in name.split('/')): raise ValueError('path')\\n"
    " path=os.path.join(root,name)\\n"
    " if os.path.commonpath((root,os.path.abspath(path)))!=root: raise ValueError('escape')\\n"
    " parts=name.split('/')\\n"
    " current=root\\n"
    " for part in parts[:-1]:\\n"
    "  current=os.path.join(current,part)\\n"
    "  if os.path.islink(current): raise ValueError('symlink')\\n"
    "  if not os.path.exists(current): os.mkdir(current)\\n"
    "  if not os.path.isdir(current): raise ValueError('parent')\\n"
    " if os.path.islink(path): raise ValueError('symlink')\\n"
    " source=archive.extractfile(member)\\n"
    " if source is None: raise ValueError('content')\\n"
    " with open(path,'wb') as target: target.write(source.read(member.size+1))\\n"
    " os.chmod(path,0o600)\")"
)
def _readonly_import_script(root: str) -> str:
    if root not in {"/verification", "/verification-code", "/readonly-context"}:
        raise EngineeringRuntimeError("readonly_import_root_invalid")
    return (
        _SAFE_TAR_IMPORT
        .replace("root='/workspace'", f"root='{root}'")
        .replace("os.chmod(path,0o600)", "os.chmod(path,0o444)")
        + "; "
        + f"[(os.chmod(os.path.join(dirpath,dirname),0o555)) "
          f"for dirpath,dirnames,_files in os.walk('{root}',topdown=False) "
          f"for dirname in dirnames]; os.chmod('{root}',0o555)"
    )


def _is_verification_asset(path: str) -> bool:
    parts = path.casefold().split("/")
    name = parts[-1] if parts else ""
    return (
        any(part in {"tests", "test", "verification", "verifications"} for part in parts)
        or (name.startswith("test_") and name.endswith(".py"))
        or name.endswith("_test.py")
        or name in {"conftest.py", "pytest.ini", "tox.ini"}
    )


def _forbidden_snapshot_path(path: str) -> bool:
    return any(
        part in {"eval", "holdouts", ".git", ".env", ".github"}
        for part in path.casefold().split("/")
    )


@dataclass(frozen=True)
class DockerContainmentReport:
    container_id: str
    image_digest: str
    uid: int
    network_mode: str
    read_only_root: bool
    cap_drop: tuple[str, ...]
    no_new_privileges: bool
    bind_mounts: tuple[str, ...]
    memory_limit: int
    cpu_quota: int
    pids_limit: int
    writable_tmpfs_bytes: int


def _validate_snapshot(task: AgentTaskInput) -> bytes:
    if not isinstance(task, AgentTaskInput) or not (
        task.indexed_sources or task.verification_sources
    ):
        raise EngineeringRuntimeError("source_snapshot_missing")
    all_sources = (*task.indexed_sources, *task.verification_sources)
    if len(all_sources) > MAX_SOURCE_FILES:
        raise EngineeringRuntimeError("source_snapshot_file_limit")
    source_paths = {source.relative_path for source in task.indexed_sources}
    source_fold = {p.casefold() for p in source_paths}
    creatable = task.creatable_paths
    read_only = task.read_only_context_paths
    if type(creatable) is not tuple or len(creatable) > MAX_SOURCE_FILES:
        raise EngineeringRuntimeError("creatable_scope_invalid")
    if type(read_only) is not tuple or len(read_only) > MAX_SOURCE_FILES:
        raise EngineeringRuntimeError("read_only_scope_invalid")
    if creatable:
        if (len({p.casefold() for p in creatable}) != len(creatable)
                or any(not _safe_repo_path(path) or path.casefold() in source_fold
                       or _forbidden_snapshot_path(path) for path in creatable)):
            raise EngineeringRuntimeError("creatable_scope_invalid")
        if any(_is_verification_asset(path) for path in creatable):
            raise EngineeringRuntimeError("verification_asset_write_scope_rejected")
    if read_only:
        if (len({p.casefold() for p in read_only}) != len(read_only)
                or any(not _safe_repo_path(path) or path not in source_paths
                       or _forbidden_snapshot_path(path) for path in read_only)):
            raise EngineeringRuntimeError("read_only_scope_invalid")
    if task.writable_paths is not None:
        if (type(task.writable_paths) is not tuple or (not task.writable_paths and not creatable)
                or len(task.writable_paths) > MAX_SOURCE_FILES
                or len({p.casefold() for p in task.writable_paths}) != len(task.writable_paths)
                or any(not _safe_repo_path(path) or path not in source_paths
                       or _forbidden_snapshot_path(path)
                       for path in task.writable_paths)):
            raise EngineeringRuntimeError("writable_scope_invalid")
        if any(_is_verification_asset(path) for path in task.writable_paths):
            raise EngineeringRuntimeError("verification_asset_write_scope_rejected")
        wr_fold = {p.casefold() for p in task.writable_paths}
        cr_fold = {p.casefold() for p in creatable}
        ro_fold = {p.casefold() for p in read_only}
        if (wr_fold & cr_fold) or (wr_fold & ro_fold) or (cr_fold & ro_fold):
            raise EngineeringRuntimeError("scope_overlap")
        ro_set = set(read_only)
        if any(
            source.relative_path not in task.writable_paths
            and source.relative_path not in ro_set
            and not _is_verification_asset(source.relative_path)
            for source in task.indexed_sources
        ):
            raise EngineeringRuntimeError("unclassified_read_only_snapshot_asset")
    elif read_only:
        raise EngineeringRuntimeError("read_only_scope_invalid")
    if any(
        not _is_verification_asset(source.relative_path)
        or _forbidden_snapshot_path(source.relative_path)
        for source in task.verification_sources
    ):
        raise EngineeringRuntimeError("protected_verification_snapshot_invalid")
    seen: set[str] = set()
    total = 0
    stream = BytesIO()
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for source in all_sources:
            if (not _safe_repo_path(source.relative_path)
                    or source.relative_path.casefold() in seen
                    or not re.fullmatch(r"[0-9a-f]{64}", source.content_sha256)
                    or not isinstance(source.content, str)):
                raise EngineeringRuntimeError("source_snapshot_invalid")
            seen.add(source.relative_path.casefold())
            try:
                data = source.content.encode("utf-8", errors="strict")
            except UnicodeEncodeError:
                raise EngineeringRuntimeError("source_snapshot_invalid") from None
            if hashlib.sha256(data).hexdigest() != source.content_sha256:
                raise EngineeringRuntimeError("source_snapshot_digest_mismatch")
            total += len(data)
            if total > MAX_SOURCE_BYTES:
                raise EngineeringRuntimeError("source_snapshot_size_limit")
            info = tarfile.TarInfo(source.relative_path)
            info.size = len(data)
            info.mode = 0o600
            info.uid = info.gid = 65532
            info.uname = info.gname = ""
            info.mtime = 0
            archive.addfile(info, BytesIO(data))
    return stream.getvalue()


def parse_artifact_archive(data: bytes, *, allowed_paths: set[str],
                           max_files: int = 50, max_file_bytes: int = 262144,
                           max_total_bytes: int = MAX_ARTIFACT_BYTES) -> tuple[ArtifactEntry, ...]:
    """Parse a bounded Docker archive without extracting paths on the host."""
    if type(data) is not bytes or len(data) > max_total_bytes + max_files * 1024:
        raise EngineeringRuntimeError("artifact_archive_size_limit")
    entries: list[ArtifactEntry] = []
    try:
        with tarfile.open(fileobj=BytesIO(data), mode="r:") as archive:
            members = archive.getmembers()
            if len(members) > max_files:
                raise EngineeringRuntimeError("artifact_count_limit")
            for member in members:
                # Docker can include the root directory entry. It is not an
                # artifact and is accepted only as an ordinary directory.
                name = member.name.rstrip("/")
                if name == "workspace" and member.isdir():
                    continue
                if name.startswith("workspace/"):
                    name = name[len("workspace/"):]
                if member.isdir() and member.name in ("", ".", "./"):
                    continue
                if member.isdir():
                    if not _safe_repo_path(name) or not any(
                            path.startswith(name + "/") for path in allowed_paths):
                        raise EngineeringRuntimeError("artifact_directory_invalid")
                    continue
                if not member.isfile() or member.issym() or member.islnk() or member.isdev():
                    raise EngineeringRuntimeError("artifact_type_invalid")
                if not _safe_repo_path(name) or member.size > max_file_bytes:
                    raise EngineeringRuntimeError("artifact_path_or_size_invalid")
                source = archive.extractfile(member)
                if source is None:
                    raise EngineeringRuntimeError("artifact_archive_invalid")
                content = source.read(max_file_bytes + 1)
                if len(content) != member.size:
                    raise EngineeringRuntimeError("artifact_archive_invalid")
                entries.append(ArtifactEntry(name, content))
    except (tarfile.TarError, OSError, EOFError):
        raise EngineeringRuntimeError("artifact_archive_invalid") from None
    return validate_artifacts(tuple(entries), allowed_paths=allowed_paths,
                              max_files=max_files, max_file_bytes=max_file_bytes,
                              max_total_bytes=max_total_bytes)


class RestrictedDockerBackend:
    """One-task-at-a-time Docker backend with fail-closed creation/cleanup."""

    def __init__(self, image: str = PINNED_PYTHON_IMAGE, *, enabled: bool = False,
                 docker_executable: str | None = None) -> None:
        if not isinstance(image, str) or not re.fullmatch(
                r"(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}", image):
            raise ValueError("container_image_must_be_digest_pinned")
        self.image = image
        self.enabled = enabled
        self.docker = docker_executable or shutil.which("docker") or "docker"
        self._lock = threading.RLock()
        self._container_id: str | None = None
        self._task_id: str | None = None
        self._allowed_paths: set[str] = set()
        self._readonly_context_entries: tuple[ArtifactEntry, ...] = ()
        self._limits: ResourceLimits | None = None
        self._last_report: DockerContainmentReport | None = None
        self._execution_attestation: dict[str, object] | None = None
        self._task_label_digest: str | None = None
        self._quarantined_task_ids: set[str] = set()

    @staticmethod
    def _docker_env() -> dict[str, str]:
        # The Docker CLI runs in the trusted supervisor process and needs the
        # profile path for its context metadata. None of this environment is
        # copied into a container; DOCKER_HOST is deliberately omitted.
        allowed = ("PATH", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT",
                   "WINDIR", "TEMP", "TMP")
        env = {key: os.environ[key] for key in allowed if os.environ.get(key)}
        env["DOCKER_CONTEXT"] = "desktop-linux"
        return env

    @property
    def last_report(self) -> DockerContainmentReport | None:
        return self._last_report

    @property
    def execution_attestation(self) -> dict[str, object] | None:
        return dict(self._execution_attestation) if self._execution_attestation else None

    def _cli(self, args: list[str], *, timeout: float = 20,
             input_bytes: bytes | None = None, output_limit: int = 256 * 1024) -> bytes:
        try:
            result = subprocess.run(
                [self.docker, *args], input=input_bytes, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=timeout, check=False,
                env=self._docker_env(),
            )
        except subprocess.TimeoutExpired:
            raise EngineeringRuntimeError("docker_cli_timeout") from None
        except OSError:
            raise EngineeringRuntimeError("docker_engine_unavailable") from None
        if len(result.stdout) > output_limit or len(result.stderr) > 16 * 1024:
            raise EngineeringRuntimeError("docker_cli_output_limit")
        if result.returncode != 0:
            raise EngineeringRuntimeError("docker_operation_failed")
        return result.stdout

    def _check_image(self) -> None:
        digest = self._cli(["image", "inspect", self.image,
                            "--format", "{{json .RepoDigests}}"], output_limit=4096)
        try:
            values = json.loads(digest.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise EngineeringRuntimeError("container_image_unavailable") from None
        if not isinstance(values, list) or self.image not in values:
            raise EngineeringRuntimeError("container_image_digest_mismatch")

    def preflight(self) -> None:
        """Check an already-running Linux Docker engine and cached digest only.

        This does not start Docker Desktop, pull images, or create containers.
        """
        server_os = self._cli(
            ["version", "--format", "{{.Server.Os}}"], timeout=5,
            output_limit=4096,
        ).decode("utf-8", "replace").strip().lower()
        if server_os != "linux":
            raise EngineeringRuntimeError("linux_docker_engine_unavailable")
        self._check_image()

    def _inspect_and_validate(self, container_id: str, limits: ResourceLimits,
                              task_id: str) -> DockerContainmentReport:
        raw = self._cli(["inspect", container_id], output_limit=64 * 1024)
        try:
            record = json.loads(raw.decode("utf-8"))[0]
            config, host = record["Config"], record["HostConfig"]
            labels = config.get("Labels") or {}
            expected_label = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
            if (labels.get("com.jarvis.m09.owner") != "jarvis"
                    or labels.get("com.jarvis.m09.task") != expected_label):
                raise EngineeringRuntimeError("container_ownership_unverified")
            mounts = record.get("Mounts", [])
            binds = tuple(m["Source"] for m in mounts if m.get("Type") == "bind")
            tmpfs = host.get("Tmpfs", {})
            tmpfs_bytes = limits.writable_bytes
            if binds or host.get("Binds") or host.get("Mounts"):
                raise EngineeringRuntimeError("container_host_mount_detected")
            if host.get("NetworkMode") != "none" or not host.get("ReadonlyRootfs"):
                raise EngineeringRuntimeError("container_isolation_config_invalid")
            if host.get("CapDrop") != ["ALL"] or "no-new-privileges:true" not in host.get("SecurityOpt", []):
                raise EngineeringRuntimeError("container_privilege_config_invalid")
            if config.get("User") != "65532:65532":
                raise EngineeringRuntimeError("container_user_config_invalid")
            if host.get("Memory", 0) > limits.memory_bytes or host.get("Memory", 0) <= 0:
                raise EngineeringRuntimeError("container_memory_config_invalid")
            if host.get("PidsLimit", 0) > limits.process_count or host.get("PidsLimit", 0) <= 0:
                raise EngineeringRuntimeError("container_pids_config_invalid")
            cpu_quota = host.get("CpuQuota", 0) or host.get("NanoCpus", 0)
            if cpu_quota <= 0:
                raise EngineeringRuntimeError("container_cpu_config_invalid")
            if not all(k in tmpfs for k in (
                "/workspace", "/tmp", "/verification", "/verification-code", "/readonly-context"
            )):
                raise EngineeringRuntimeError("container_storage_config_invalid")
            workspace_size = re.search(r"(?:^|,)size=(\d+)(?:,|$)", tmpfs["/workspace"])
            temp_size = re.search(r"(?:^|,)size=(\d+)(?:,|$)", tmpfs["/tmp"])
            if (workspace_size is None or int(workspace_size.group(1)) > limits.writable_bytes
                    or temp_size is None or int(temp_size.group(1)) > 16 * 1024 * 1024):
                raise EngineeringRuntimeError("container_storage_limit_invalid")
            verification_size = re.search(r"(?:^|,)size=(\d+)(?:,|$)", tmpfs["/verification"])
            if verification_size is None or int(verification_size.group(1)) > 16 * 1024 * 1024:
                raise EngineeringRuntimeError("verification_storage_limit_invalid")
            verification_options = {
                item.split("=", 1)[0]: item.split("=", 1)[1]
                for item in tmpfs["/verification"].split(",") if "=" in item
            }
            if (verification_options.get("uid") != "0"
                    or verification_options.get("gid") != "0"
                    or verification_options.get("mode") != "755"):
                raise EngineeringRuntimeError("verification_storage_owner_invalid")
            code_size = re.search(r"(?:^|,)size=(\d+)(?:,|$)", tmpfs["/verification-code"])
            code_options = {
                item.split("=", 1)[0]: item.split("=", 1)[1]
                for item in tmpfs["/verification-code"].split(",") if "=" in item
            }
            if (code_size is None or int(code_size.group(1)) > 16 * 1024 * 1024
                    or code_options.get("uid") != "0"
                    or code_options.get("gid") != "0"
                    or code_options.get("mode") != "755"):
                raise EngineeringRuntimeError("verification_code_storage_invalid")
            ro_size = re.search(r"(?:^|,)size=(\d+)(?:,|$)", tmpfs["/readonly-context"])
            ro_options = {
                item.split("=", 1)[0]: item.split("=", 1)[1]
                for item in tmpfs["/readonly-context"].split(",") if "=" in item
            }
            if (ro_size is None or int(ro_size.group(1)) > 16 * 1024 * 1024
                    or ro_options.get("uid") != "0"
                    or ro_options.get("gid") != "0"
                    or ro_options.get("mode") != "755"):
                raise EngineeringRuntimeError("readonly_context_storage_invalid")
            return DockerContainmentReport(
                container_id, self.image.rsplit("@", 1)[1], 65532,
                host["NetworkMode"], bool(host["ReadonlyRootfs"]),
                tuple(host["CapDrop"]),
                "no-new-privileges:true" in host["SecurityOpt"], binds,
                int(host["Memory"]), int(cpu_quota), int(host["PidsLimit"]),
                tmpfs_bytes,
            )
        except (KeyError, IndexError, TypeError, ValueError):
            raise EngineeringRuntimeError("container_inspection_invalid") from None

    def start(self, task: AgentTaskInput, limits: ResourceLimits) -> DockerContainmentReport:
        """Create an ephemeral container and transfer only the supplied snapshot."""
        limits.validate()
        if limits.memory_bytes > 1024 * 1024 * 1024 or limits.process_count > 128:
            raise EngineeringRuntimeError("container_resource_limit_too_high")
        with self._lock:
            self._execution_attestation = None
            self._last_report = None
            if not self.enabled:
                raise EngineeringRuntimeError("real_execution_disabled")
            if self._container_id is not None:
                raise EngineeringRuntimeError("docker_backend_busy")
            if task.task_id in self._quarantined_task_ids:
                raise EngineeringRuntimeError("task_environment_quarantined")
            _validate_snapshot(task)
            writable_paths = (
                set(task.writable_paths) if task.writable_paths is not None
                else {source.relative_path for source in task.indexed_sources}
            )
            ro_paths = set(task.read_only_context_paths)
            writable_sources = tuple(
                source for source in task.indexed_sources
                if source.relative_path in writable_paths
            )
            readonly_sources = tuple(
                source for source in task.indexed_sources
                if source.relative_path in ro_paths
            )
            readonly_context_entries = tuple(
                ArtifactEntry(source.relative_path, source.content.encode("utf-8"))
                for source in readonly_sources
            )
            verification_sources = tuple(
                task.verification_sources
                + tuple(source for source in task.indexed_sources
                        if source.relative_path not in writable_paths
                        and source.relative_path not in ro_paths)
            )
            workspace_archive = (
                _validate_snapshot(replace(
                    task, indexed_sources=writable_sources, verification_sources=(),
                    writable_paths=None, creatable_paths=(), read_only_context_paths=(),
                ))
                if writable_sources else None
            )
            readonly_archive = (
                _validate_snapshot(replace(
                    task, indexed_sources=readonly_sources, verification_sources=(),
                    writable_paths=None, creatable_paths=(), read_only_context_paths=(),
                ))
                if readonly_sources else None
            )
            verification_archive = (
                _validate_snapshot(replace(
                    task, indexed_sources=(), verification_sources=verification_sources,
                    writable_paths=None, creatable_paths=(), read_only_context_paths=(),
                ))
                if verification_sources else None
            )
            self._check_image()
            name = CONTAINER_NAME_PREFIX + uuid4().hex
            command = [
                "create", "--name", name, "--network", "none",
                "--label", "com.jarvis.m09.owner=jarvis",
                "--label", "com.jarvis.m09.task=" + hashlib.sha256(
                    task.task_id.encode("utf-8")).hexdigest(),
                "--memory", str(limits.memory_bytes), "--memory-swap", str(limits.memory_bytes),
                "--cpus", "1", "--pids-limit", str(limits.process_count),
                "--ulimit", f"cpu={limits.cpu_seconds}:{limits.cpu_seconds}",
                "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges:true",
                "--user", "65532:65532",
                "--tmpfs", f"/workspace:rw,nosuid,nodev,noexec,size={limits.writable_bytes},uid=65532,gid=65532,mode=700",
                "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16777216,uid=65532,gid=65532,mode=700",
                "--tmpfs", "/verification:rw,nosuid,nodev,noexec,size=16777216,uid=0,gid=0,mode=755",
                "--tmpfs", "/verification-code:rw,nosuid,nodev,noexec,size=16777216,uid=0,gid=0,mode=755",
                "--tmpfs", "/readonly-context:rw,nosuid,nodev,noexec,size=16777216,uid=0,gid=0,mode=755",
                "--env", "PYTHONDONTWRITEBYTECODE=1",
                "--log-driver", "local", "--log-opt", "max-size=1m", "--log-opt", "max-file=2",
                "--entrypoint", "python", self.image,
                "-I", "-c", "import time; time.sleep(86400)",
            ]
            container_id = self._cli(command, timeout=60, output_limit=4096).decode().strip()
            if not re.fullmatch(r"[0-9a-f]{64}", container_id):
                raise EngineeringRuntimeError("container_create_invalid")
            self._container_id, self._task_id, self._limits = container_id, task.task_id, limits
            self._task_label_digest = hashlib.sha256(task.task_id.encode("utf-8")).hexdigest()
            self._allowed_paths = (
                (set(task.writable_paths) | set(task.creatable_paths))
                if task.writable_paths is not None
                else ({s.relative_path for s in task.indexed_sources} | set(task.creatable_paths))
            ) - ro_paths
            self._readonly_context_entries = readonly_context_entries
            try:
                self._last_report = self._inspect_and_validate(container_id, limits, task.task_id)
                self._cli(["start", container_id], timeout=30, output_limit=4096)
                if workspace_archive is not None:
                    self._import_archive(container_id, workspace_archive)
                if readonly_archive is not None:
                    self._import_archive(
                        container_id, readonly_archive, readonly_root="/readonly-context"
                    )
                else:
                    self._cli([
                        "exec", "--user", "0:0", container_id,
                        "python", "-I", "-c",
                        "import os; os.chmod('/readonly-context',0o555)",
                    ], timeout=15, output_limit=4096)
                if verification_archive is not None:
                    self._import_archive(
                        container_id, verification_archive, readonly_root="/verification"
                    )
                else:
                    self._cli([
                        "exec", "--user", "0:0", container_id,
                        "python", "-I", "-c",
                        "import os; os.chmod('/verification',0o555)",
                    ], timeout=15, output_limit=4096)
                self._verify_read_only_verification_assets(
                    container_id, tuple(source.relative_path for source in verification_sources),
                    code_snapshot=False,
                    readonly_context_paths=tuple(source.relative_path for source in readonly_sources),
                )
                report = self._last_report
                if report is None:
                    raise EngineeringRuntimeError("container_containment_report_missing")
                self._execution_attestation = {
                    "backend": "m09_restricted_docker",
                    "image_digest": report.image_digest,
                    "uid": report.uid,
                    "network_mode": report.network_mode,
                    "readonly_root": report.read_only_root,
                    "cap_drop": list(report.cap_drop),
                    "no_new_privileges": report.no_new_privileges,
                    "bind_mounts": list(report.bind_mounts),
                    "verification_assets_sha256": hashlib.sha256(json.dumps(
                        sorted(
                            (source.relative_path, source.content_sha256)
                            for source in (*task.indexed_sources, *task.verification_sources)
                            if source.relative_path not in writable_paths
                        ),
                        separators=(",", ":"),
                    ).encode("utf-8")).hexdigest(),
                    "verification_assets_immutable_observed": True,
                    "memory_limit_bytes": report.memory_limit,
                    "cpu_quota": report.cpu_quota,
                    "process_limit": report.pids_limit,
                }
                return self._last_report
            except Exception:
                self.close(task.task_id, quarantine=True)
                raise

    def apply_changes(self, task_id: str, changes: tuple[AgentChange, ...]) -> None:
        """Copy validated proposal bytes into tmpfs; never writes to the host checkout."""
        with self._lock:
            container_id = self._require_container(task_id)
            entries = tuple(ArtifactEntry(change.relative_path,
                                          change.new_content.encode("utf-8"))
                            for change in changes
                            if isinstance(change, AgentChange)
                            and isinstance(change.new_content, str))
            if len(entries) != len(changes):
                raise EngineeringRuntimeError("proposal_invalid")
            validate_artifacts(entries, allowed_paths=self._allowed_paths,
                               max_files=MAX_SOURCE_FILES, max_file_bytes=262144,
                               max_total_bytes=MAX_SOURCE_BYTES)
            archive = _build_archive(entries)
            self._import_archive(container_id, archive)

    def _import_archive(
        self,
        container_id: str,
        archive: bytes,
        *,
        readonly_root: str | None = None,
    ) -> None:
        args = ["exec", "-i"]
        if readonly_root is not None:
            args.extend(["--user", "0:0"])
        args.extend([
            "--workdir", readonly_root or "/workspace",
            container_id, "python", "-I", "-c",
            _readonly_import_script(readonly_root) if readonly_root else _SAFE_TAR_IMPORT,
        ])
        self._cli(args,
                  timeout=30, input_bytes=archive, output_limit=4096)

    def prepare_verification_snapshot(
        self, task_id: str, entries: tuple[ArtifactEntry, ...]
    ) -> str:
        """Freeze the exact implementation artifact set used by protected tests."""
        with self._lock:
            container_id = self._require_container(task_id)
            if not self._allowed_paths or not entries:
                raise EngineeringRuntimeError("verification_writable_scope_missing")
            validate_artifacts(
                entries, allowed_paths=self._allowed_paths,
                max_files=MAX_SOURCE_FILES, max_file_bytes=262144,
                max_total_bytes=MAX_ARTIFACT_BYTES,
            )
            # Merge host-verified immutable read-only sibling sources (never read back from
            # writable /workspace) with validated writable/creatable artifacts into root-owned
            # /verification-code/workspace (dirs 0555, files 0444).
            copied = tuple(
                ArtifactEntry(f"workspace/{entry.path}", entry.content)
                for entry in (*self._readonly_context_entries, *entries)
            )
            clear_snapshot = (
                "import os,shutil; root='/verification-code'; "
                "target=os.path.join(root,'workspace'); "
                "assert not os.path.islink(root); "
                "os.chmod(root,0o755); "
                "exec(\"if os.path.exists(target):\\n"
                " if os.path.islink(target): raise ValueError('symlink')\\n"
                " for dirpath,dirnames,filenames in os.walk(target,topdown=False):\\n"
                "  for filename in filenames: os.chmod(os.path.join(dirpath,filename),0o600)\\n"
                "  for dirname in dirnames: os.chmod(os.path.join(dirpath,dirname),0o700)\\n"
                "  os.chmod(dirpath,0o700)\\n"
                " shutil.rmtree(target)\")"
            )
            self._cli(
                ["exec", "--user", "0:0", container_id, "python", "-I", "-c", clear_snapshot],
                timeout=15, output_limit=4096,
            )
            self._import_archive(
                container_id, _build_archive(copied),
                readonly_root="/verification-code",
            )
            self._verify_read_only_verification_assets(
                container_id, (), code_snapshot=True
            )
            artifact_digest = hashlib.sha256(json.dumps(
                sorted(
                    (entry.path, hashlib.sha256(entry.content).hexdigest())
                    for entry in entries
                ),
                separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
            if self._execution_attestation is None:
                raise EngineeringRuntimeError("execution_attestation_unavailable")
            self._execution_attestation = {
                **self._execution_attestation,
                "tested_artifact_sha256": artifact_digest,
                "tested_code_snapshot_immutable_observed": True,
            }
            return artifact_digest

    def _verify_read_only_verification_assets(
        self, container_id: str, relative_paths: tuple[str, ...], *,
        code_snapshot: bool,
        readonly_context_paths: tuple[str, ...] = (),
    ) -> None:
        probe = (
            "import json,os,stat,sys; root='/verification'; code='/verification-code'; ro='/readonly-context'; "
            "paths=json.loads(sys.argv[1]); check_code=(sys.argv[2]=='1'); ro_paths=json.loads(sys.argv[3]); "
            "mode=lambda p: stat.S_IMODE(os.stat(p,follow_symlinks=False).st_mode); "
            "assert os.stat(root,follow_symlinks=False).st_uid==0 and mode(root)&0o222==0; "
            "assert os.stat(code,follow_symlinks=False).st_uid==0 and mode(code)&0o022==0; "
            "assert os.stat(ro,follow_symlinks=False).st_uid==0 and mode(ro)&0o222==0; "
            "exec(\"if check_code:\\n"
            " code_root=os.path.join(code,'workspace')\\n"
            " if not os.path.isdir(code_root): raise ValueError('verification_code_missing')\\n"
            " for dirpath,dirnames,filenames in os.walk(code_root):\\n"
            "  if os.stat(dirpath,follow_symlinks=False).st_uid!=0 or mode(dirpath)&0o222: raise ValueError('mutable_code_directory')\\n"
            "  for filename in filenames:\\n"
            "   candidate=os.path.join(dirpath,filename)\\n"
            "   if os.stat(candidate,follow_symlinks=False).st_uid!=0 or mode(candidate)&0o222: raise ValueError('mutable_code_file')\") ; "
            "exec(\"for base_dir, rel_list in ((root, paths), (ro, ro_paths)):\\n"
            " for rel in rel_list:\\n"
            "  if not isinstance(rel,str) or not rel or rel.startswith('/') or any(p in ('','.','..') for p in rel.split('/')): raise ValueError('path')\\n"
            "  path=os.path.join(base_dir,rel)\\n"
            "  if os.path.commonpath((base_dir,os.path.abspath(path)))!=base_dir: raise ValueError('escape')\\n"
            "  current=base_dir\\n"
            "  for part in rel.split('/'):\\n"
            "   current=os.path.join(current,part)\\n"
            "   st=os.stat(current,follow_symlinks=False)\\n"
            "   if st.st_uid!=0 or mode(current)&0o222: raise ValueError('mutable_readonly_asset')\\n"
            "   if os.path.islink(current): raise ValueError('symlink')\\n"
            "   if current!=path and mode(current)&0o111==0: raise ValueError('directory_not_searchable')\\n"
            "  if not stat.S_ISREG(os.stat(path,follow_symlinks=False).st_mode): raise ValueError('not_regular')\")"
        )
        encoded_paths = json.dumps(list(relative_paths), separators=(",", ":"))
        encoded_ro = json.dumps(list(readonly_context_paths), separators=(",", ":"))
        self._cli(
            ["exec", container_id, "python", "-I", "-c", probe, encoded_paths,
             "1" if code_snapshot else "0", encoded_ro],
            timeout=15, output_limit=4096,
        )

    def execute(self, task: AgentTaskInput, request: PythonCommandRequest,
                limits: ResourceLimits, cancelled: threading.Event) -> ExecutionResult:
        validate_command(request)
        limits.validate()
        with self._lock:
            container_id = self._require_container(task.task_id)
            if limits != self._limits:
                raise EngineeringRuntimeError("execution_limits_changed")
        if cancelled.is_set():
            self.close(task.task_id, quarantine=True)
            return ExecutionResult(130, cancelled=True, simulated=False)
        if request.command is PythonCommand.COMPILE:
            source_path = request.arguments[0]
            compile_script = (
                "import os,sys; root='/workspace'; path=os.path.realpath(os.path.join(root,sys.argv[1])); "
                "assert os.path.commonpath((root,path))==root; "
                "compile(open(path,encoding='utf-8').read(),path,'exec'); print('syntax-ok')"
            )
            argv = ["python", "-I", "-B", "-c", compile_script, source_path]
        elif request.command is PythonCommand.UNITTEST:
            selector = ""
            if request.arguments:
                # Restrict to validated test selectors only; never interpreted as a shell command.
                if not request.arguments[0].startswith("test"):
                    raise EngineeringRuntimeError("command_arguments_invalid")
                selector = request.arguments[0]
            test_script = (
                "import json,os,sys,unittest; "
                "root='/verification' if os.listdir('/verification') else '/workspace'; "
                "code='/verification-code/workspace' if root=='/verification' else '/workspace'; "
                "sys.path.insert(0,code); "
                "src=os.path.join(code,'src'); "
                "sys.path.insert(0,src) if os.path.isdir(src) else None; "
                "sys.path.insert(1,'/readonly-context') if root!= '/verification' and os.path.isdir('/readonly-context') else None; "
                "sys.path.insert(2,'/readonly-context/src') if root!= '/verification' and os.path.isdir('/readonly-context/src') else None; "
                "sys.path.insert(0,root) if root!=code else None; "
                "sys.exit(2) if not os.path.isdir(code) else None; "
                "loader=unittest.defaultTestLoader; "
                "suite=(loader.loadTestsFromName(sys.argv[1]) if len(sys.argv)>1 and sys.argv[1] "
                "else loader.discover(root,pattern='test*.py',top_level_dir=root)); "
                "result=unittest.TextTestRunner(verbosity=2).run(suite); "
                "passed=result.wasSuccessful() and result.testsRun>0; "
                "print('JARVIS_TEST_RESULT:'+json.dumps({'tests_run':result.testsRun,"
                "'failures':len(result.failures),'errors':len(result.errors),"
                "'passed':passed},sort_keys=True,separators=(',',':'))); "
                "sys.exit(0 if passed else 1)"
            )
            argv = ["python", "-I", "-B", "-c", test_script] + ([selector] if selector else [])
        else:
            raise EngineeringRuntimeError("command_invalid")
        process = subprocess.Popen(
            [self.docker, "exec", "--workdir", "/workspace", container_id, *argv],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=self._docker_env(),
        )
        stdout = bytearray()
        stderr = bytearray()
        overflow = threading.Event()
        readers = [
            threading.Thread(target=_bounded_reader, args=(process.stdout, stdout,
                                                            limits.output_bytes, overflow), daemon=True),
            threading.Thread(target=_bounded_reader, args=(process.stderr, stderr,
                                                            limits.output_bytes, overflow), daemon=True),
        ]
        for reader in readers:
            reader.start()
        deadline = time.monotonic() + limits.wall_seconds
        reason: str | None = None
        try:
            while process.poll() is None:
                if cancelled.is_set():
                    reason = "cancelled"
                    self.close(task.task_id, quarantine=True)
                    break
                if overflow.is_set():
                    reason = "output_limit"
                    self.close(task.task_id, quarantine=True)
                    break
                if time.monotonic() >= deadline:
                    reason = "timeout"
                    self.close(task.task_id, quarantine=True)
                    break
                time.sleep(0.05)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        finally:
            for reader in readers:
                reader.join(timeout=3)
            for pipe in (process.stdout, process.stderr):
                if pipe:
                    pipe.close()
        if reason is None and overflow.is_set():
            reason = "output_limit"
            self.close(task.task_id, quarantine=True)
        if reason in {"cancelled", "timeout", "output_limit"}:
            return ExecutionResult(130 if reason == "cancelled" else 124,
                                   stdout.decode("utf-8", "replace"),
                                   stderr.decode("utf-8", "replace"),
                                   simulated=False, cancelled=reason == "cancelled")
        try:
            resource_usage = self.resource_usage(task.task_id)
        except EngineeringRuntimeError:
            resource_usage = None
        return ExecutionResult(process.returncode or 0,
                               stdout.decode("utf-8", "replace"),
                               stderr.decode("utf-8", "replace"), simulated=False,
                               resource_usage=resource_usage)

    def resource_usage(self, task_id: str) -> dict[str, int]:
        """Read bounded cgroup-v2 usage counters from the isolated container."""
        with self._lock:
            container_id = self._require_container(task_id)
        script = (
            "import json; root='/sys/fs/cgroup/'; "
            "memory=int(open(root+'memory.current').read().strip()); "
            "peak=int(open(root+'memory.peak').read().strip()); "
            "pids=int(open(root+'pids.current').read().strip()); "
            "cpu={line.split()[0]:int(line.split()[1]) for line in open(root+'cpu.stat') "
            "if len(line.split())==2 and line.split()[1].isdigit()}; "
            "print(json.dumps({'memory_current_bytes':memory,'memory_peak_bytes':peak,"
            "'pids_current':pids,'cpu_usage_usec':cpu['usage_usec']}))"
        )
        output = self._cli(
            ["exec", container_id, "python", "-I", "-c", script],
            timeout=5, output_limit=4096,
        )
        try:
            value = json.loads(output.decode("utf-8"))
            expected = {
                "memory_current_bytes", "memory_peak_bytes",
                "pids_current", "cpu_usage_usec",
            }
            if (type(value) is not dict or set(value) != expected
                    or any(type(value[key]) is not int or value[key] < 0 for key in expected)):
                raise ValueError("resource_usage_invalid")
            return value
        except (ValueError, UnicodeDecodeError):
            raise EngineeringRuntimeError("resource_usage_unavailable") from None

    def export_artifacts(self, task_id: str, *, max_file_bytes: int = 262144,
                         max_total_bytes: int = MAX_ARTIFACT_BYTES) -> tuple[ArtifactEntry, ...]:
        with self._lock:
            container_id = self._require_container(task_id)
            output = self._bounded_docker_cp(container_id, max_total_bytes + 64 * 1024)
            return parse_artifact_archive(
                output, allowed_paths=self._allowed_paths,
                max_files=MAX_SOURCE_FILES, max_file_bytes=max_file_bytes,
                max_total_bytes=max_total_bytes)

    def containment_probe(self, task_id: str, *, host_loopback_port: int) -> dict[str, object]:
        """Run only fixed synthetic probes; no user-supplied command is accepted."""
        if type(host_loopback_port) is not int or not 1 <= host_loopback_port <= 65535:
            raise ValueError("loopback_probe_port_invalid")
        with self._lock:
            container_id = self._require_container(task_id)
        probe = (
            "import os,socket; "
            "s=open('/proc/self/status').read(); "
            "uid=os.getuid(); caps=next(x.split()[1] for x in s.splitlines() if x.startswith('CapEff:')); "
            "sock=os.path.exists('/var/run/docker.sock'); "
            "host_paths=[p for p in ['/mnt/c/Users','/run/desktop/mnt/host/c/Users'] if os.path.exists(p)]; "
            "loop=False; "
            f"\ntry:\n s=socket.create_connection(('127.0.0.1',{host_loopback_port}),timeout=1); loop=True; s.close()\nexcept OSError: pass\n"
            "internet=False; "
            "\ntry:\n s=socket.create_connection(('1.1.1.1',443),timeout=1); internet=True; s.close()\nexcept OSError: pass\n"
            "root_write=False; "
            "\ntry:\n open('/etc/jarvis-m09-write-probe','w').write('x'); root_write=True\nexcept OSError: pass\n"
            "workspace_write=False; "
            "\ntry:\n open('/workspace/.jarvis-m09-probe','w').write('x'); workspace_write=True; os.unlink('/workspace/.jarvis-m09-probe')\nexcept OSError: pass\n"
            "limits={}; "
            "\nfor name in ['cpu.max','memory.max','pids.max']:\n\n try:\n  limits[name]=open('/sys/fs/cgroup/'+name).read().strip()\n except OSError: pass\n"
            "print(__import__('json').dumps({'uid':uid,'cap_eff':caps,'root_write':root_write,"
            "'docker_socket':sock,'host_paths':host_paths,'host_loopback_reached':loop,"
            "'internet_reached':internet,'workspace_write':workspace_write,'cgroup_limits':limits}))"
        )
        result = self._cli(["exec", "--workdir", "/workspace", container_id,
                            "python", "-I", "-c", probe], timeout=8, output_limit=4096)
        try:
            return json.loads(result.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise EngineeringRuntimeError("containment_probe_invalid") from None

    def _bounded_docker_cp(self, container_id: str, limit: int) -> bytes:
        # Docker Desktop's `docker cp CONTAINER:path -` on Windows returned
        # only the root directory header for tmpfs sources. Build a read-only
        # tar stream with the image's Python instead; tarfile does not follow
        # symlinks, and host-side validation still rejects every link entry.
        export_script = (
            "import sys,tarfile; "
            "a=tarfile.open(fileobj=sys.stdout.buffer,mode='w|'); "
            "a.add('/workspace',arcname='workspace',recursive=True); a.close()"
        )
        process = subprocess.Popen(
            [self.docker, "exec", container_id, "python", "-I", "-B", "-c", export_script],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=self._docker_env())
        output = bytearray()
        errors = bytearray()
        overflow = threading.Event()
        error_overflow = threading.Event()
        readers = [
            threading.Thread(target=_bounded_reader,
                              args=(process.stdout, output, limit, overflow), daemon=True),
            threading.Thread(target=_bounded_reader,
                              args=(process.stderr, errors, 16 * 1024, error_overflow), daemon=True),
        ]
        for reader in readers:
            reader.start()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
            raise EngineeringRuntimeError("artifact_export_timeout") from None
        finally:
            for reader in readers:
                reader.join(timeout=3)
            for pipe in (process.stdout, process.stderr):
                if pipe:
                    pipe.close()
        if overflow.is_set() or process.returncode != 0:
            raise EngineeringRuntimeError("artifact_export_failed_or_unbounded")
        return bytes(output)

    def _require_container(self, task_id: str) -> str:
        if self._container_id is None or self._task_id != task_id:
            raise EngineeringRuntimeError("execution_container_unavailable")
        return self._container_id

    def _kill(self, container_id: str) -> None:
        try:
            self._cli(["kill", container_id], timeout=8, output_limit=4096)
        except EngineeringRuntimeError:
            # Cleanup still attempts force removal, which asks the engine to
            # terminate the container and all its namespace processes.
            pass

    def _verify_container_absent(self, container_id: str, timeout: float) -> bool:
        """Return true only when the exact owned container ID no longer exists."""
        try:
            result = subprocess.run(
                [self.docker, "inspect", container_id], stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=max(0.1, timeout), check=False,
                env=self._docker_env(),
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        if result.returncode == 0:
            return False
        diagnostic = result.stderr.decode("utf-8", "replace").casefold()
        return (result.returncode == 1 and container_id.casefold() in diagnostic
                and ("no such object" in diagnostic or "no such container" in diagnostic))

    def close(self, task_id: str, *, quarantine: bool = False) -> None:
        """Kill and remove only the inspected task-labeled container.

        A failed inspection/removal retains the container identity and marks
        the task quarantined so callers cannot silently recycle its backend.
        """
        with self._lock:
            if self._container_id is None:
                return
            if self._task_id != task_id:
                raise EngineeringRuntimeError("execution_container_task_mismatch")
            if quarantine:
                self._quarantined_task_ids.add(task_id)
            container_id = self._container_id
            deadline = time.monotonic() + 10.0
            try:
                raw = self._cli(["inspect", container_id], output_limit=64 * 1024)
                record = json.loads(raw.decode("utf-8"))[0]
                labels = record.get("Config", {}).get("Labels") or {}
                if (labels.get("com.jarvis.m09.owner") != "jarvis"
                        or labels.get("com.jarvis.m09.task") != self._task_label_digest):
                    self._quarantined_task_ids.add(task_id)
                    raise EngineeringRuntimeError("container_ownership_unverified")
            except (ValueError, KeyError, IndexError, TypeError, UnicodeDecodeError):
                self._quarantined_task_ids.add(task_id)
                raise EngineeringRuntimeError("container_cleanup_unverified") from None
            except EngineeringRuntimeError:
                self._quarantined_task_ids.add(task_id)
                raise
            try:
                self._cli(["rm", "-f", container_id],
                          timeout=max(0.1, min(8.0, deadline - time.monotonic())),
                          output_limit=4096)
            except EngineeringRuntimeError:
                self._quarantined_task_ids.add(task_id)
                raise EngineeringRuntimeError("container_cleanup_failed") from None
            if not self._verify_container_absent(container_id, deadline - time.monotonic()):
                self._quarantined_task_ids.add(task_id)
                raise EngineeringRuntimeError("container_termination_unconfirmed")
            self._container_id = None
            self._task_id = None
            self._task_label_digest = None
            self._allowed_paths = set()
            self._readonly_context_entries = ()
            self._limits = None
            if quarantine:
                self._last_report = None


def _build_archive(entries: tuple[ArtifactEntry, ...]) -> bytes:
    stream = BytesIO()
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for entry in entries:
            info = tarfile.TarInfo(entry.path)
            info.size = len(entry.content)
            info.mode = 0o600
            info.uid = info.gid = 65532
            info.mtime = 0
            archive.addfile(info, BytesIO(entry.content))
    return stream.getvalue()


def _bounded_reader(pipe: BinaryIO | None, target: bytearray,
                    limit: int, overflow: threading.Event) -> None:
    if pipe is None:
        return
    while True:
        chunk = pipe.read(8192)
        if not chunk:
            return
        remaining = limit - len(target)
        if remaining > 0:
            target.extend(chunk[:remaining])
        if len(chunk) > remaining:
            overflow.set()


__all__ = ["DockerContainmentReport", "PINNED_PYTHON_IMAGE",
           "RestrictedDockerBackend", "parse_artifact_archive"]
