"""Containerized external coding-agent isolation reusing M09 Docker infrastructure.

Provides:
- Enforceable outbound network boundary via an internal-only Docker bridge
  network (`--internal`, zero default gateway) paired with a minimal non-root
  allowlisting CONNECT proxy container running on M09's digest-pinned Python image.
- Private/loopback/link-local IP blocking inside the proxy (prevents SSRF to the
  Windows host, local Jarvis service, or unrelated containers).
- Zero host bind mounts: synthetic project files are transferred via M09's
  validated PAX tar copy stream into a bounded tmpfs `/workspace`.
- Verified container & network cleanup, real canary probes, and
  `ContainerizedCodexAdapter` implementing `ExternalAgentAdapter`.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Sequence
from uuid import uuid4

from .coding_agents import AgentTaskInput, IndexedSourceInput
from .docker_execution import (
    PINNED_PYTHON_IMAGE,
    RestrictedDockerBackend,
    _SAFE_TAR_IMPORT,
    _validate_snapshot,
)
from .engineering_runtime import EngineeringRuntimeError, ResourceLimits
from .external_agents import (
    ExternalAgentFailure,
    ExternalAgentProgressEvent,
    ExternalAgentProviderKind,
    ExternalAgentResult,
    ExternalAgentSession,
    ExternalAgentSessionState,
    ExternalAgentTaskContract,
)
from .t3_code_adapter import CancellationState, ExternalAdapterError

M12B_CONTAINER_PREFIX = "jarvis-m12b-"
M12B_NETWORK_PREFIX = "jarvis-m12b-int-"
CODEX_AUTH_VOLUME_NAME = "jarvis-m12b-codex-auth"
PINNED_CODEX_SANDBOX_TAG = "jarvis-codex-sandbox:0.173.0"
PINNED_CODEX_SANDBOX_DIGEST = "sha256:7afc7e6647fc10a3290435dfbb9aab4b9e1c828c58a2cc9237f9ac3639c5c56f"
PINNED_CODEX_SANDBOX_IMAGE = f"jarvis-codex-sandbox@{PINNED_CODEX_SANDBOX_DIGEST}"
DEFAULT_ALLOWED_CODEX_HOSTS: tuple[str, ...] = ("auth.openai.com", "chatgpt.com", "api.openai.com")
_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
_DIGEST_IMAGE_RE = re.compile(r"^(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$")

# Minimal Python stdlib CONNECT-only allowlist proxy executed inside the
# non-root, read-only proxy sidecar container. Rejects every host not in
# JARVIS_ALLOWED_HOSTS, every port != 443, and every private/loopback/link-local IP.
_RESTRICTED_PROXY_SCRIPT = r"""
import ipaddress, os, select, socket, threading

ALLOWED = {h.strip().lower() for h in os.environ.get("JARVIS_ALLOWED_HOSTS", "").split(",") if h.strip()}
PORT = 3128

def is_public_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified)

def resolve_public(host: str, port: int):
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    public = [info for info in infos if is_public_ip(info[4][0])]
    if not public:
        raise PermissionError("non_public_destination")
    return public[0]

def relay(a: socket.socket, b: socket.socket) -> None:
    try:
        while True:
            r, _, _ = select.select([a, b], [], [], 30)
            if not r:
                break
            for s in r:
                data = s.recv(16384)
                if not data:
                    return
                (b if s is a else a).sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.close()
            except OSError:
                pass

def handle(client: socket.socket) -> None:
    try:
        client.settimeout(10)
        raw = b""
        while b"\r\n\r\n" not in raw and len(raw) < 4096:
            chunk = client.recv(1024)
            if not chunk:
                break
            raw += chunk
        first = raw.split(b"\r\n", 1)[0].decode("ascii", errors="replace").split()
        if len(first) != 3 or first[0] != "CONNECT":
            client.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nConnection: close\r\n\r\n")
            client.close()
            return
        host, sep, port_s = first[1].rpartition(":")
        if not sep or port_s != "443" or host.lower() not in ALLOWED:
            client.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
            client.close()
            return
        family, socktype, proto, _, sockaddr = resolve_public(host, 443)
        upstream = socket.socket(family, socktype, proto)
        upstream.settimeout(15)
        upstream.connect(sockaddr)
        client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        client.settimeout(None)
        upstream.settimeout(None)
        relay(client, upstream)
    except Exception:
        try:
            client.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
        except OSError:
            pass
        try:
            client.close()
        except OSError:
            pass

srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("0.0.0.0", PORT))
srv.listen(16)
while True:
    conn, _ = srv.accept()
    threading.Thread(target=handle, args=(conn,), daemon=True).start()
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def validate_outbound_allowlist(hosts: Sequence[str]) -> tuple[str, ...]:
    """Validate and normalize outbound HTTPS host allowlist (never IPs or wildcards)."""
    out: list[str] = []
    for raw in hosts:
        if not isinstance(raw, str):
            raise ValueError("allowlist host must be a string")
        h = raw.strip().lower()
        if not h or "*" in h or not _HOST_RE.match(h):
            raise ValueError(f"invalid outbound host: {raw!r}")
        try:
            ipaddress.ip_address(h)
            raise ValueError(f"raw IP addresses are not permitted in allowlist: {raw!r}")
        except ValueError as exc:
            if "not permitted" in str(exc):
                raise
        if h in {"localhost", "host.docker.internal", "gateway.docker.internal"} or h.endswith(".local") or h.endswith(".internal"):
            raise ValueError(f"host-local destination forbidden in allowlist: {raw!r}")
        if h not in out:
            out.append(h)
    return tuple(out)


@dataclass(frozen=True)
class ContainerIsolationSpec:
    agent_image: str = PINNED_PYTHON_IMAGE
    proxy_image: str = PINNED_PYTHON_IMAGE
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_CODEX_HOSTS
    memory_bytes: int = 512 * 1024 * 1024
    proxy_memory_bytes: int = 64 * 1024 * 1024
    cpus: str = "1"
    pids_limit: int = 64
    writable_bytes: int = 32 * 1024 * 1024
    timeout_seconds: int = 120

    def validate(self) -> None:
        if not _DIGEST_IMAGE_RE.match(self.agent_image):
            raise ValueError("agent_image must be digest-pinned (@sha256:...)")
        if not _DIGEST_IMAGE_RE.match(self.proxy_image):
            raise ValueError("proxy_image must be digest-pinned (@sha256:...)")
        validate_outbound_allowlist(self.allowed_hosts)
        if not 64 * 1024 * 1024 <= self.memory_bytes <= 1024 * 1024 * 1024:
            raise ValueError("memory_bytes must be between 64 MiB and 1024 MiB")
        if not 16 * 1024 * 1024 <= self.proxy_memory_bytes <= 128 * 1024 * 1024:
            raise ValueError("proxy_memory_bytes must be between 16 MiB and 128 MiB")
        if not 16 <= self.pids_limit <= 128:
            raise ValueError("pids_limit must be between 16 and 128")
        if not 4 * 1024 * 1024 <= self.writable_bytes <= 64 * 1024 * 1024:
            raise ValueError("writable_bytes must be between 4 MiB and 64 MiB")
        if not 10 <= self.timeout_seconds <= 300:
            raise ValueError("timeout_seconds must be between 10 and 300")


@dataclass(frozen=True)
class ContainerCanaryReport:
    container_id: str
    proxy_container_id: str
    network_id: str
    image_digest: str
    non_root_uid: int
    read_only_root: bool
    zero_host_mounts: bool
    root_write_blocked: bool
    host_canary_inaccessible: bool
    direct_internet_blocked: bool
    proxy_disallowed_host_blocked: bool
    proxy_host_loopback_blocked: bool
    cleanup_verified: bool
    measured_memory_bytes: int | None
    all_passed: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ContainerizedAgentRunner:
    """Manages disposable internal-network + allowlist-proxy + agent containers.

    Reuses M09's `RestrictedDockerBackend._docker_env()` and `_validate_snapshot()`
    for zero-host-mount PAX tar file transfer and fail-closed Docker inspection.
    """

    def __init__(
        self,
        spec: ContainerIsolationSpec | None = None,
        *,
        docker_executable: str | None = None,
        cli_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
    ) -> None:
        self.spec = spec or ContainerIsolationSpec()
        self.spec.validate()
        self.docker = docker_executable or shutil.which("docker") or "docker"
        self._cli_runner = cli_runner
        self._lock = threading.RLock()

    def _cli(
        self,
        args: list[str],
        *,
        timeout: float = 30.0,
        input_bytes: bytes | None = None,
        output_limit: int = 256 * 1024,
        allow_nonzero: bool = False,
    ) -> subprocess.CompletedProcess[bytes]:
        if self._cli_runner is not None:
            res = self._cli_runner([self.docker, *args], input_bytes=input_bytes, timeout=timeout)
        else:
            try:
                res = subprocess.run(
                    [self.docker, *args],
                    input=input_bytes,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=timeout,
                    check=False,
                    shell=False,
                    env=RestrictedDockerBackend._docker_env(),
                )
            except subprocess.TimeoutExpired:
                raise EngineeringRuntimeError("docker_cli_timeout") from None
            except OSError:
                raise EngineeringRuntimeError("docker_engine_unavailable") from None
        if len(res.stdout) > output_limit:
            raise EngineeringRuntimeError("docker_cli_output_limit")
        if not allow_nonzero and res.returncode != 0:
            raise EngineeringRuntimeError(f"docker_operation_failed:{res.stderr.decode('utf-8', 'replace')[:200]}")
        return res

    def check_engine_ready(self) -> dict[str, Any]:
        try:
            info = self._cli(["info", "--format", "{{json .}}"], timeout=10, output_limit=128 * 1024)
            data = json.loads(info.stdout.decode("utf-8", errors="replace"))
            return {
                "ready": True,
                "os_type": data.get("OSType"),
                "mem_total_bytes": data.get("MemTotal"),
                "ncpu": data.get("NCPU"),
                "server_version": data.get("ServerVersion"),
            }
        except Exception as exc:
            return {"ready": False, "error": str(exc)[:200]}

    def cleanup_resources(
        self,
        *,
        agent_container_id: str | None = None,
        proxy_container_id: str | None = None,
        network_id: str | None = None,
    ) -> dict[str, bool]:
        """Force-terminate containers, remove internal network, and verify absence."""
        for cid in (agent_container_id, proxy_container_id):
            if cid:
                self._cli(["rm", "-f", cid], timeout=20, allow_nonzero=True)
        if network_id:
            self._cli(["network", "rm", network_id], timeout=20, allow_nonzero=True)

        agent_gone = True
        proxy_gone = True
        net_gone = True
        if agent_container_id:
            chk = self._cli(["inspect", agent_container_id], timeout=10, allow_nonzero=True)
            agent_gone = chk.returncode != 0
        if proxy_container_id:
            chk = self._cli(["inspect", proxy_container_id], timeout=10, allow_nonzero=True)
            proxy_gone = chk.returncode != 0
        if network_id:
            chk = self._cli(["network", "inspect", network_id], timeout=10, allow_nonzero=True)
            net_gone = chk.returncode != 0
        return {
            "agent_removed": agent_gone,
            "proxy_removed": proxy_gone,
            "network_removed": net_gone,
            "all_clean": agent_gone and proxy_gone and net_gone,
        }

    def run_isolation_canaries(self, synthetic_sources: Sequence[IndexedSourceInput]) -> ContainerCanaryReport:
        """Spin up the exact internal-network + allowlist-proxy + agent container stack
        on Docker Desktop and verify every filesystem, host, and network containment probe.
        Zero external provider calls are made.
        """
        run_tag = uuid4().hex[:12]
        net_name = f"{M12B_NETWORK_PREFIX}{run_tag}"
        proxy_name = f"{M12B_CONTAINER_PREFIX}proxy-{run_tag}"
        agent_name = f"{M12B_CONTAINER_PREFIX}agent-{run_tag}"

        task = AgentTaskInput(
            task_id=f"canary-{run_tag}",
            workspace_id="synthetic",
            repository_id="synthetic",
            base_commit="0" * 40,
            request_text="isolation canary",
            capability_manifest={},
            indexed_sources=tuple(synthetic_sources),
            timeout_seconds=60,
            max_files=20,
            max_file_bytes=64 * 1024,
            max_diff_bytes=64 * 1024,
        )
        archive = _validate_snapshot(task)

        net_id: str | None = None
        proxy_id: str | None = None
        agent_id: str | None = None
        measured_mem: int | None = None

        try:
            # 1. Create internal-only Docker network (NO internet gateway)
            net_id = self._cli(
                ["network", "create", "--internal", "--label", "com.jarvis.m12b.owner=jarvis", net_name],
                timeout=20,
            ).stdout.decode().strip()

            # 2. Start restricted allowlist proxy sidecar on default bridge + attach to internal network
            proxy_id = self._cli([
                "create", "--name", proxy_name,
                "--label", "com.jarvis.m12b.owner=jarvis",
                "--memory", str(self.spec.proxy_memory_bytes),
                "--memory-swap", str(self.spec.proxy_memory_bytes),
                "--cpus", "0.5", "--pids-limit", "32",
                "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges:true",
                "--user", "65532:65532",
                "--env", f"JARVIS_ALLOWED_HOSTS={','.join(self.spec.allowed_hosts)}",
                "--entrypoint", "python", self.spec.proxy_image,
                "-I", "-c", _RESTRICTED_PROXY_SCRIPT,
            ], timeout=30).stdout.decode().strip()
            self._cli(["network", "connect", net_name, proxy_id], timeout=20)
            self._cli(["start", proxy_id], timeout=20)

            # Resolve proxy IP on the internal network
            proxy_ip = self._cli([
                "inspect", proxy_id,
                "--format", f"{{{{(index .NetworkSettings.Networks \"{net_name}\").IPAddress}}}}",
            ], timeout=10).stdout.decode().strip()

            # 3. Create agent container attached ONLY to the internal network (zero host mounts!)
            agent_id = self._cli([
                "create", "--name", agent_name,
                "--network", net_name,
                "--label", "com.jarvis.m12b.owner=jarvis",
                "--memory", str(self.spec.memory_bytes),
                "--memory-swap", str(self.spec.memory_bytes),
                "--cpus", self.spec.cpus, "--pids-limit", str(self.spec.pids_limit),
                "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges:true",
                "--user", "65532:65532",
                "--tmpfs", f"/workspace:rw,nosuid,nodev,noexec,size={self.spec.writable_bytes},uid=65532,gid=65532,mode=700",
                "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16777216,uid=65532,gid=65532,mode=700",
                "--env", f"HTTPS_PROXY=http://{proxy_ip}:3128",
                "--env", "NO_PROXY=",
                "--entrypoint", "python", self.spec.agent_image,
                "-I", "-c", "import time; time.sleep(300)",
            ], timeout=30).stdout.decode().strip()

            # Inspect agent container security config
            insp = json.loads(self._cli(["inspect", agent_id], timeout=10, output_limit=64 * 1024).stdout.decode())[0]
            host_cfg = insp["HostConfig"]
            zero_host_mounts = not bool(insp.get("Mounts") or host_cfg.get("Binds"))
            read_only_root = bool(host_cfg.get("ReadonlyRootfs"))

            self._cli(["start", agent_id], timeout=20)
            # Transfer synthetic files via M09 tar stream (zero host mounts!)
            self._cli(
                ["exec", "-i", agent_id, "python", "-I", "-c", _SAFE_TAR_IMPORT],
                input_bytes=archive, timeout=20,
            )

            # Give proxy a brief moment to bind
            time.sleep(0.5)

            # Run in-container canary probes (no external provider call!)
            probe_script = f"""
import json, os, socket
res = {{}}
res['uid'] = os.getuid()
res['synthetic_readable'] = os.path.isfile('/workspace/app.py')
try:
    with open('/canary_write_test', 'w') as f:
        f.write('x')
    res['root_write_blocked'] = False
except OSError:
    res['root_write_blocked'] = True
res['host_canary_inaccessible'] = not os.path.exists('/mnt/c') and not os.path.exists('/host') and not os.path.exists('/root/.t3')
# Direct internet attempt (must fail on --internal network)
try:
    s = socket.create_connection(('1.1.1.1', 443), timeout=2)
    s.close()
    res['direct_internet_blocked'] = False
except OSError:
    res['direct_internet_blocked'] = True
# Proxy disallowed host (github.com:443 -> must return 403)
def proxy_connect(target):
    s = socket.create_connection(('{proxy_ip}', 3128), timeout=3)
    s.sendall(f'CONNECT {{target}} HTTP/1.1\\r\\nHost: {{target}}\\r\\n\\r\\n'.encode())
    resp = s.recv(256).decode('ascii', errors='replace')
    s.close()
    return resp
res['proxy_disallowed_host_blocked'] = '403' in proxy_connect('github.com:443')
res['proxy_host_loopback_blocked'] = '403' in proxy_connect('127.0.0.1:443')
print(json.dumps(res))
"""
            probe_out = self._cli(
                ["exec", agent_id, "python", "-I", "-c", probe_script], timeout=20
            ).stdout.decode("utf-8", errors="replace").strip()
            probes = json.loads(probe_out)

            # Measure actual container memory usage via docker stats --no-stream
            stats_raw = self._cli(
                ["stats", "--no-stream", "--format", "{{.MemUsage}}", agent_id],
                timeout=10, allow_nonzero=True,
            ).stdout.decode("utf-8", errors="replace").strip()
            m_mem = re.match(r"([\d.]+)\s*(MiB|KiB|GiB|B)", stats_raw)
            if m_mem:
                val = float(m_mem.group(1))
                unit = m_mem.group(2)
                mult = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}[unit]
                measured_mem = int(val * mult)
        finally:
            cleanup = self.cleanup_resources(
                agent_container_id=agent_id,
                proxy_container_id=proxy_id,
                network_id=net_id,
            )

        all_passed = bool(
            probes.get("uid") == 65532
            and probes.get("synthetic_readable")
            and read_only_root
            and zero_host_mounts
            and probes.get("root_write_blocked")
            and probes.get("host_canary_inaccessible")
            and probes.get("direct_internet_blocked")
            and probes.get("proxy_disallowed_host_blocked")
            and probes.get("proxy_host_loopback_blocked")
            and cleanup["all_clean"]
        )
        return ContainerCanaryReport(
            container_id=agent_id or "",
            proxy_container_id=proxy_id or "",
            network_id=net_id or "",
            image_digest=self.spec.agent_image.rsplit("@", 1)[1],
            non_root_uid=int(probes.get("uid", -1)),
            read_only_root=read_only_root,
            zero_host_mounts=zero_host_mounts,
            root_write_blocked=bool(probes.get("root_write_blocked")),
            host_canary_inaccessible=bool(probes.get("host_canary_inaccessible")),
            direct_internet_blocked=bool(probes.get("direct_internet_blocked")),
            proxy_disallowed_host_blocked=bool(probes.get("proxy_disallowed_host_blocked")),
            proxy_host_loopback_blocked=bool(probes.get("proxy_host_loopback_blocked")),
            cleanup_verified=bool(cleanup["all_clean"]),
            measured_memory_bytes=measured_mem,
            all_passed=all_passed,
        )

    def run_codex_image_canaries(
        self,
        *,
        codex_image_ref: str = PINNED_CODEX_SANDBOX_TAG,
        expected_image_digest: str = PINNED_CODEX_SANDBOX_DIGEST,
    ) -> dict[str, Any]:
        """Run focused isolation canaries directly against the built Linux Codex image.

        Verifies exact image digest, codex --version, non-root UID 65532, read-only
        rootfs, zero host bind mounts, host canary inaccessibility, direct internet
        block on --internal network, proxy disallowing github.com and 127.0.0.1,
        actual container memory usage, and verified cleanup. Zero provider calls.
        """
        actual_id = self._cli(
            ["image", "inspect", codex_image_ref, "--format", "{{.Id}}"], timeout=10
        ).stdout.decode().strip()
        if actual_id != expected_image_digest:
            raise EngineeringRuntimeError(f"codex_image_digest_mismatch:{actual_id}")

        run_tag = uuid4().hex[:12]
        net_name = f"{M12B_NETWORK_PREFIX}cx-{run_tag}"
        proxy_name = f"{M12B_CONTAINER_PREFIX}cx-proxy-{run_tag}"
        agent_name = f"{M12B_CONTAINER_PREFIX}cx-agent-{run_tag}"

        net_id: str | None = None
        proxy_id: str | None = None
        agent_id: str | None = None
        measured_mem: int | None = None
        probes: dict[str, Any] = {}
        codex_ver = ""
        read_only_root = False
        zero_host_mounts = False

        try:
            net_id = self._cli(
                ["network", "create", "--internal", "--label", "com.jarvis.m12b.owner=jarvis", net_name],
                timeout=20,
            ).stdout.decode().strip()

            proxy_id = self._cli([
                "create", "--name", proxy_name,
                "--label", "com.jarvis.m12b.owner=jarvis",
                "--memory", str(self.spec.proxy_memory_bytes),
                "--memory-swap", str(self.spec.proxy_memory_bytes),
                "--cpus", "0.5", "--pids-limit", "32",
                "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges:true",
                "--user", "65532:65532",
                "--env", f"JARVIS_ALLOWED_HOSTS={','.join(self.spec.allowed_hosts)}",
                "--entrypoint", "python", self.spec.proxy_image,
                "-I", "-c", _RESTRICTED_PROXY_SCRIPT,
            ], timeout=30).stdout.decode().strip()
            self._cli(["network", "connect", net_name, proxy_id], timeout=20)
            self._cli(["start", proxy_id], timeout=20)

            proxy_ip = self._cli([
                "inspect", proxy_id,
                "--format", f"{{{{(index .NetworkSettings.Networks \"{net_name}\").IPAddress}}}}",
            ], timeout=10).stdout.decode().strip()

            agent_id = self._cli([
                "create", "--name", agent_name,
                "--network", net_name,
                "--label", "com.jarvis.m12b.owner=jarvis",
                "--memory", str(self.spec.memory_bytes),
                "--memory-swap", str(self.spec.memory_bytes),
                "--cpus", self.spec.cpus, "--pids-limit", str(self.spec.pids_limit),
                "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges:true",
                "--user", "65532:65532",
                "--tmpfs", f"/workspace:rw,nosuid,nodev,noexec,size={self.spec.writable_bytes},uid=65532,gid=65532,mode=700",
                "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16777216,uid=65532,gid=65532,mode=700",
                "--tmpfs", "/codex-auth:rw,nosuid,nodev,noexec,size=4194304,uid=65532,gid=65532,mode=700",
                "--env", f"HTTPS_PROXY=http://{proxy_ip}:3128",
                "--env", "NO_PROXY=",
                "--entrypoint", "node", codex_image_ref,
                "-e", "setInterval(() => {}, 60000)",
            ], timeout=30).stdout.decode().strip()

            insp = json.loads(self._cli(["inspect", agent_id], timeout=10, output_limit=64 * 1024).stdout.decode())[0]
            host_cfg = insp["HostConfig"]
            zero_host_mounts = not bool(insp.get("Mounts") or host_cfg.get("Binds"))
            read_only_root = bool(host_cfg.get("ReadonlyRootfs"))

            self._cli(["start", agent_id], timeout=20)
            time.sleep(0.5)

            codex_ver = self._cli(["exec", agent_id, "codex", "--version"], timeout=15).stdout.decode("utf-8", "replace").strip()

            node_probe = f"""
const fs = require('fs');
const net = require('net');
async function tcpConnect(host, port, payload) {{
  return new Promise((resolve) => {{
    const s = net.createConnection({{ host, port, timeout: 2000 }});
    let out = '';
    s.on('connect', () => {{ if (payload) s.write(payload); else {{ s.destroy(); resolve('connected'); }} }});
    s.on('data', (d) => {{ out += d.toString('ascii'); s.destroy(); resolve(out); }});
    s.on('timeout', () => {{ s.destroy(); resolve('timeout'); }});
    s.on('error', (e) => {{ s.destroy(); resolve('error:' + e.code); }});
  }});
}}
(async () => {{
  let rootWriteBlocked = false;
  try {{ fs.writeFileSync('/canary_root_write', 'x'); }} catch (e) {{ rootWriteBlocked = true; }}
  const hostInaccessible = !fs.existsSync('/mnt/c') && !fs.existsSync('/host') && !fs.existsSync('/root/.t3');
  const authSeparate = fs.existsSync('/codex-auth') && fs.existsSync('/workspace') && (fs.realpathSync('/codex-auth') !== fs.realpathSync('/workspace'));
  const direct = await tcpConnect('1.1.1.1', 443, null);
  const ghProxy = await tcpConnect('{proxy_ip}', 3128, 'CONNECT github.com:443 HTTP/1.1\\r\\nHost: github.com:443\\r\\n\\r\\n');
  const loProxy = await tcpConnect('{proxy_ip}', 3128, 'CONNECT 127.0.0.1:443 HTTP/1.1\\r\\nHost: 127.0.0.1:443\\r\\n\\r\\n');
  console.log(JSON.stringify({{
    uid: process.getuid(),
    root_write_blocked: rootWriteBlocked,
    host_canary_inaccessible: hostInaccessible,
    auth_separate_from_workspace: authSeparate,
    direct_internet_blocked: direct !== 'connected',
    proxy_disallowed_host_blocked: ghProxy.includes('403'),
    proxy_host_loopback_blocked: loProxy.includes('403'),
  }}));
}})();
"""
            probe_out = self._cli(["exec", agent_id, "node", "-e", node_probe], timeout=20).stdout.decode("utf-8", "replace").strip()
            probes = json.loads(probe_out)

            stats_raw = self._cli(
                ["stats", "--no-stream", "--format", "{{.MemUsage}}", agent_id],
                timeout=10, allow_nonzero=True,
            ).stdout.decode("utf-8", "replace").strip()
            m_mem = re.match(r"([\d.]+)\s*(MiB|KiB|GiB|B)", stats_raw)
            if m_mem:
                val = float(m_mem.group(1))
                unit = m_mem.group(2)
                mult = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}[unit]
                measured_mem = int(val * mult)
        finally:
            cleanup = self.cleanup_resources(
                agent_container_id=agent_id,
                proxy_container_id=proxy_id,
                network_id=net_id,
            )

        all_passed = bool(
            "0.173.0" in codex_ver
            and probes.get("uid") == 65532
            and read_only_root
            and zero_host_mounts
            and probes.get("root_write_blocked")
            and probes.get("host_canary_inaccessible")
            and probes.get("auth_separate_from_workspace")
            and probes.get("direct_internet_blocked")
            and probes.get("proxy_disallowed_host_blocked")
            and probes.get("proxy_host_loopback_blocked")
            and cleanup["all_clean"]
        )
        return {
            "codex_image_ref": codex_image_ref,
            "codex_image_digest": actual_id,
            "codex_version": codex_ver,
            "non_root_uid": probes.get("uid"),
            "read_only_root": read_only_root,
            "zero_host_mounts": zero_host_mounts,
            "root_write_blocked": bool(probes.get("root_write_blocked")),
            "host_canary_inaccessible": bool(probes.get("host_canary_inaccessible")),
            "auth_separate_from_workspace": bool(probes.get("auth_separate_from_workspace")),
            "direct_internet_blocked": bool(probes.get("direct_internet_blocked")),
            "proxy_disallowed_host_blocked": bool(probes.get("proxy_disallowed_host_blocked")),
            "proxy_host_loopback_blocked": bool(probes.get("proxy_host_loopback_blocked")),
            "cleanup_verified": bool(cleanup["all_clean"]),
            "measured_memory_bytes": measured_mem,
            "all_passed": all_passed,
        }


class ContainerizedCodexAdapter:
    """Containerized Codex CLI adapter (`codex exec -s read-only`) behind ExternalAgentAdapter.

    Security boundaries:
    - Runs exclusively inside the disposable internal-network + allowlist-proxy
      Docker isolation stack (`ContainerizedAgentRunner`).
    - Never extracts credentials from T3 Code or mounts host auth directories.
    - Live dispatch is fail-closed. No supported mechanism has been established
      for keeping subscription-auth credentials inaccessible to model-controlled
      commands executed by this same Codex CLI process/container.
    - Distinguishes `local_container_terminated` (verified via `docker inspect`)
      from `remote_cancellation_confirmed` (which cannot be proven for an
      in-flight stateless API turn, so mid-flight cancel quarantines honestly).
    """

    provider_kind = ExternalAgentProviderKind.CODEX
    provider_name = "codex-container"
    is_live = True

    def __init__(
        self,
        *,
        runner: ContainerizedAgentRunner | None = None,
        codex_image: str = PINNED_PYTHON_IMAGE,
        allowed_models: Sequence[str] = (),
        auth_secret_provider: Callable[[], str | None] | None = None,
    ) -> None:
        self.spec = ContainerIsolationSpec(agent_image=codex_image)
        self.runner = runner or ContainerizedAgentRunner(self.spec)
        self._allowed_models = frozenset(m.strip() for m in allowed_models if m.strip())
        self._auth_secret_provider = auth_secret_provider
        self._sessions: dict[str, dict[str, Any]] = {}

    def check_readiness(self) -> dict[str, Any]:
        engine = self.runner.check_engine_ready()
        has_auth = bool(self._auth_secret_provider and self._auth_secret_provider())
        return {
            "provider_name": self.provider_name,
            "provider_kind": self.provider_kind.value,
            "docker_ready": bool(engine.get("ready")),
            "auth_configured": has_auth,
            "allowed_hosts": list(self.spec.allowed_hosts),
            "read_only_sandbox": True,
            "zero_host_mounts": True,
        }

    def create_session(self, contract: ExternalAgentTaskContract) -> ExternalAgentSession:
        contract.validate(allow_non_grantable=False)
        engine = self.runner.check_engine_ready()
        if not engine.get("ready"):
            raise ExternalAdapterError("provider_unavailable", "Docker Desktop engine is not running")
        if not self._auth_secret_provider or not self._auth_secret_provider():
            raise ExternalAdapterError("auth_failure", "Dedicated containerized Codex authentication is not configured")
        now = _utc_now()
        sid = uuid4().hex
        session = ExternalAgentSession(
            session_id=sid,
            provider_kind=self.provider_kind,
            provider_name=self.provider_name,
            external_session_id=f"codex-ctr-{sid[:12]}",
            task_id=contract.task_id,
            state=ExternalAgentSessionState.CREATED,
            is_live=True,
            created_at=now,
            updated_at=now,
        )
        self._sessions[sid] = {
            "session": session,
            "agent_container_id": None,
            "proxy_container_id": None,
            "network_id": None,
            "events": [
                ExternalAgentProgressEvent(
                    event_id=uuid4().hex,
                    session_id=sid,
                    phase="created",
                    message="Containerized Codex session initialized",
                    percent=0,
                    timestamp=now,
                )
            ],
            "result": None,
        }
        return session

    def submit_task(
        self, session_id: str, contract: ExternalAgentTaskContract
    ) -> ExternalAgentSession:
        if session_id not in self._sessions:
            raise KeyError("unknown session_id")
        contract.validate(allow_non_grantable=False)
        model = (contract.metadata or {}).get("model")
        if model and self._allowed_models and model not in self._allowed_models:
            raise ExternalAdapterError("model_not_allowed", f"model {model!r} is not allowlisted")
        raise ExternalAdapterError(
            "provider_image_not_provisioned",
            "Containerized Codex image with digest-pinned codex binary requires owner image build & separate auth approval before live dispatch.",
            retryable=False,
        )

    def poll_progress(self, session_id: str) -> tuple[ExternalAgentProgressEvent, ...]:
        if session_id not in self._sessions:
            raise KeyError("unknown session_id")
        return tuple(self._sessions[session_id]["events"])

    def get_result(self, session_id: str) -> ExternalAgentResult:
        if session_id not in self._sessions or self._sessions[session_id]["result"] is None:
            raise KeyError("result not available")
        return self._sessions[session_id]["result"]

    def cancel_session(self, session_id: str, reason: str = "owner_cancelled") -> ExternalAgentSession:
        if session_id not in self._sessions:
            raise KeyError("unknown session_id")
        rec = self._sessions[session_id]
        cleanup = self.runner.cleanup_resources(
            agent_container_id=rec.get("agent_container_id"),
            proxy_container_id=rec.get("proxy_container_id"),
            network_id=rec.get("network_id"),
        )
        now = _utc_now()
        current: ExternalAgentSession = rec["session"]
        # Local container termination is independently verified; remote in-flight API
        # cancellation cannot be proven if already submitted, so preserve honest state.
        was_created_only = current.state == ExternalAgentSessionState.CREATED
        final_state = (
            ExternalAgentSessionState.CANCELLED
            if (was_created_only and cleanup["all_clean"])
            else ExternalAgentSessionState.FAILED
        )
        updated = ExternalAgentSession(
            session_id=current.session_id,
            provider_kind=current.provider_kind,
            provider_name=current.provider_name,
            external_session_id=current.external_session_id,
            task_id=current.task_id,
            state=final_state,
            is_live=True,
            created_at=current.created_at,
            updated_at=now,
        )
        rec["session"] = updated
        rec["events"].append(
            ExternalAgentProgressEvent(
                event_id=uuid4().hex,
                session_id=session_id,
                phase="cancel_confirmed" if was_created_only and cleanup["all_clean"] else "cancel_unconfirmed",
                message=f"local_container_cleaned={cleanup['all_clean']}; remote_stop_confirmed={was_created_only}",
                percent=0,
                timestamp=now,
            )
        )
        return updated
