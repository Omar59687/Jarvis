"""Unified loopback-only CLI launcher and Windows onboarding diagnostics for Jarvis M13-H.

Commands:
  start             Validate loopback-only configuration and launch the local Jarvis server.
  status            Report database status, safety gates, and optional local provider health.
  doctor            Check Python version, SQLite FTS5, loopback policy, and local runtime tools.
  onboarding-check  Print clear Windows onboarding diagnostics without modifying system state.

This launcher never installs packages, downloads models, starts external services,
or changes Windows settings.
"""
from __future__ import annotations

import argparse
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import sqlite3
import sys
from typing import Any, Callable, Sequence
import urllib.error
import urllib.request
from urllib.parse import urlsplit

if __package__ in (None, ""):
    _REPO_ROOT = Path(__file__).resolve().parent.parent
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))

from jarvis_core.lifecycle import DEFAULT_SAFETY_GATES, UnifiedLifecycleCoordinator
from jarvis_core.storage import Database, SCHEMA_VERSION, default_database_path


DEFAULT_LOOPBACK_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MIN_PYTHON_VERSION = (3, 11)
PROBE_MAX_BYTES = 131_072


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_loopback_host(host: str) -> str:
    """Validate that host is an explicit numeric loopback IP address."""
    if not isinstance(host, str) or not host.strip():
        raise ValueError("Host must be an explicit numeric loopback address (127.0.0.1 or ::1)")
    raw = host.strip()
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    try:
        address = ipaddress.ip_address(raw)
    except ValueError as exc:
        raise ValueError(
            f"Non-numeric or invalid host rejected: {host!r}; use 127.0.0.1"
        ) from exc
    if not address.is_loopback:
        raise ValueError(
            f"Non-loopback host rejected: {address.compressed}; Jarvis only binds to loopback"
        )
    return address.compressed


def validate_loopback_url(base_url: str) -> str:
    """Validate that a local provider URL is plain HTTP on numeric loopback."""
    try:
        parsed = urlsplit(base_url)
        address = ipaddress.ip_address(parsed.hostname or "")
        port = parsed.port
    except (ValueError, TypeError) as exc:
        raise ValueError("Use an explicit numeric loopback HTTP URL with port") from exc
    if (
        parsed.scheme != "http"
        or not address.is_loopback
        or port is None
        or not 1 <= port <= 65535
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Provider URL must be plain HTTP on numeric loopback with explicit port")
    host = f"[{address.compressed}]" if address.version == 6 else address.compressed
    return f"http://{host}:{port}"


def check_python_version(version_info: tuple[int, ...] | None = None) -> dict[str, Any]:
    info = tuple(version_info if version_info is not None else sys.version_info[:3])
    major, minor = info[0], info[1]
    micro = info[2] if len(info) >= 3 else 0
    ok = (major, minor) >= MIN_PYTHON_VERSION
    voice_recommended = (major, minor) in {(3, 11), (3, 12)}
    return {
        "ok": ok,
        "version": f"{major}.{minor}.{micro}",
        "minimum": f"{MIN_PYTHON_VERSION[0]}.{MIN_PYTHON_VERSION[1]}",
        "voice_wheel_tier": "recommended" if voice_recommended else "isolated_env_recommended",
    }


def check_sqlite_fts5() -> dict[str, Any]:
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE _fts5_probe USING fts5(content)")
        conn.execute("INSERT INTO _fts5_probe(content) VALUES ('jarvis local probe')")
        row = conn.execute(
            "SELECT content FROM _fts5_probe WHERE _fts5_probe MATCH 'jarvis'"
        ).fetchone()
        ok = row is not None and row[0] == "jarvis local probe"
        return {
            "ok": ok,
            "sqlite_version": sqlite3.sqlite_version,
            "fts5_available": ok,
        }
    except sqlite3.OperationalError as exc:
        return {
            "ok": False,
            "sqlite_version": sqlite3.sqlite_version,
            "fts5_available": False,
            "error": str(exc)[:120],
        }
    finally:
        conn.close()


def _default_http_get(url: str, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        response = opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        response = exc
    except (TimeoutError, socket.timeout, urllib.error.URLError, OSError) as exc:
        raise ConnectionError(type(exc).__name__) from exc
    try:
        return int(response.status), response.read(PROBE_MAX_BYTES)
    finally:
        response.close()


def probe_local_provider(
    base_url: str,
    *,
    timeout: float = 2.0,
    http_get: Callable[[str, float], tuple[int, bytes]] | None = None,
) -> dict[str, Any]:
    """Perform a bounded loopback-only health probe for Bionic or llama-server."""
    normalized = validate_loopback_url(base_url)
    getter = http_get or _default_http_get
    endpoints = (
        ("bionic_rest_v1", "/api/v1/models"),
        ("llamacpp_health", "/health"),
    )
    last_error = "unreachable"
    for kind, path in endpoints:
        try:
            status, body = getter(normalized + path, float(timeout))
        except Exception as exc:
            last_error = type(exc).__name__
            continue
        if 200 <= status < 300:
            loaded_models: list[str] = []
            try:
                parsed = json.loads(body.decode("utf-8")) if body else {}
                if isinstance(parsed, dict) and isinstance(parsed.get("models"), list):
                    for entry in parsed["models"]:
                        if isinstance(entry, dict) and entry.get("loaded_instances"):
                            model_id = str(entry.get("key") or entry.get("id") or "").strip()
                            if model_id:
                                loaded_models.append(model_id)
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
            return {
                "reachable": True,
                "url": normalized,
                "probe_kind": kind,
                "status_code": status,
                "loaded_models": loaded_models,
            }
        last_error = f"http_{status}"
    return {
        "reachable": False,
        "url": normalized,
        "probe_kind": None,
        "status_code": None,
        "loaded_models": [],
        "detail": last_error,
    }


def _check_database_status(database_path: Path | None = None) -> dict[str, Any]:
    path = (database_path or default_database_path()).expanduser()
    exists = path.exists()
    schema_version: int | None = None
    integrity: str | None = None
    if exists:
        conn = None
        try:
            conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
            row = conn.execute("PRAGMA user_version").fetchone()
            schema_version = int(row[0]) if row is not None else None
            integrity_row = conn.execute("PRAGMA quick_check").fetchone()
            integrity = str(integrity_row[0]) if integrity_row is not None else None
        except Exception as exc:
            integrity = f"error:{type(exc).__name__}"
        finally:
            if conn is not None:
                conn.close()
    return {
        "path": str(path),
        "exists": exists,
        "expected_schema_version": SCHEMA_VERSION,
        "schema_version": schema_version,
        "integrity": integrity,
    }


def _optional_module_available(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        return False


def run_doctor(
    *,
    host: str = DEFAULT_LOOPBACK_HOST,
    database_path: Path | None = None,
    provider_url: str | None = None,
    provider_probe: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run non-destructive local diagnostics without modifying settings or installing packages."""
    loopback_error: str | None = None
    normalized_host = host
    try:
        normalized_host = validate_loopback_host(host)
        loopback_ok = True
    except ValueError as exc:
        loopback_ok = False
        loopback_error = str(exc)

    py_check = check_python_version()
    fts_check = check_sqlite_fts5()
    db_check = _check_database_status(database_path)

    provider_check: dict[str, Any] | None = None
    if provider_url:
        try:
            if provider_probe is not None:
                validate_loopback_url(provider_url)
                provider_check = provider_probe(provider_url)
            else:
                provider_check = probe_local_provider(provider_url)
        except ValueError as exc:
            provider_check = {
                "reachable": False,
                "url": "non_loopback_rejected",
                "detail": str(exc),
            }

    optional_tools = {
        "faster_whisper_installed": _optional_module_available("faster_whisper"),
        "piper_tts_installed": _optional_module_available("piper"),
        "playwright_installed": _optional_module_available("playwright"),
        "nvidia_smi_on_path": shutil.which("nvidia-smi") is not None,
        "docker_on_path": shutil.which("docker") is not None,
    }

    checks_ok = py_check["ok"] and fts_check["ok"] and loopback_ok
    return {
        "ok": checks_ok,
        "python": py_check,
        "sqlite_fts5": fts_check,
        "loopback": {
            "ok": loopback_ok,
            "host": normalized_host if loopback_ok else "non_loopback_rejected",
            "allowed_bind": DEFAULT_LOOPBACK_HOST,
            "error": loopback_error,
        },
        "database": db_check,
        "provider": provider_check,
        "optional_tools": optional_tools,
        "gates": dict(DEFAULT_SAFETY_GATES),
        "modifications_made": False,
    }


def run_onboarding_check(
    *,
    host: str = DEFAULT_LOOPBACK_HOST,
    database_path: Path | None = None,
    provider_url: str | None = None,
    provider_probe: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Generate Windows-focused local onboarding readiness diagnostics."""
    doctor = run_doctor(
        host=host,
        database_path=database_path,
        provider_url=provider_url,
        provider_probe=provider_probe,
    )
    is_windows = os.name == "nt"
    local_app_data = os.environ.get("LOCALAPPDATA")
    notes: list[str] = []
    if not doctor["python"]["ok"]:
        notes.append(
            f"Upgrade Python to >= {doctor['python']['minimum']} (3.11 or 3.12 recommended for optional voice wheels)."
        )
    elif doctor["python"]["voice_wheel_tier"] != "recommended":
        notes.append(
            "Core Jarvis runs on this Python version; use an isolated Python 3.11/3.12 venv if installing optional voice wheels."
        )
    if not doctor["sqlite_fts5"]["ok"]:
        notes.append("SQLite FTS5 is required for local search and memory indexing.")
    if not doctor["loopback"]["ok"]:
        notes.append("Use loopback host 127.0.0.1 only; non-loopback bindings are rejected.")
    if not doctor["database"]["exists"]:
        notes.append(
            f"No database exists yet at {doctor['database']['path']}; Jarvis creates it on first authorized launch."
        )
    if doctor["provider"] is None:
        notes.append(
            "Pass --base-url http://127.0.0.1:<port> to probe Bionic/LM Studio or llama-server (no auto-start or download)."
        )
    elif not doctor["provider"].get("reachable"):
        notes.append(
            "Local model provider is not reachable yet; start Bionic or llama-server manually on loopback."
        )
    if not doctor["optional_tools"]["nvidia_smi_on_path"]:
        notes.append("nvidia-smi was not found on PATH; GPU VRAM telemetry will be unavailable.")
    if not doctor["optional_tools"]["faster_whisper_installed"]:
        notes.append("Optional local STT (faster-whisper) is not installed; text mode works without it.")
    if not doctor["optional_tools"]["playwright_installed"]:
        notes.append("Optional browser adapter (playwright) is not installed; core assistant works without it.")

    return {
        "ok": doctor["ok"],
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "is_windows": is_windows,
            "localappdata_configured": bool(local_app_data),
        },
        "readiness": doctor,
        "notes": notes,
        "modifications_made": False,
        "packages_installed": False,
    }


def _format_doctor_text(report: dict[str, Any]) -> str:
    lines = [
        f"Jarvis Doctor: {'OK' if report['ok'] else 'FAILED'}",
        f"  Python: {report['python']['version']} (requires >={report['python']['minimum']}, ok={report['python']['ok']})",
        f"  SQLite FTS5: {report['sqlite_fts5']['sqlite_version']} (available={report['sqlite_fts5']['fts5_available']})",
        f"  Loopback: host={report['loopback']['host']} (ok={report['loopback']['ok']})",
        f"  Database: exists={report['database']['exists']}, schema={report['database']['schema_version']}/{report['database']['expected_schema_version']}",
        f"    path={report['database']['path']}",
    ]
    if report["loopback"]["error"]:
        lines.append(f"    loopback_error={report['loopback']['error']}")
    provider = report.get("provider")
    if provider is not None:
        lines.append(
            f"  Provider ({provider['url']}): reachable={provider['reachable']}"
            + (f", kind={provider.get('probe_kind')}" if provider.get("probe_kind") else "")
            + (f", detail={provider.get('detail')}" if provider.get("detail") else "")
        )
    else:
        lines.append("  Provider: not probed (pass --base-url http://127.0.0.1:<port>)")
    tools = report["optional_tools"]
    lines.append(
        "  Optional tools: "
        f"faster_whisper={tools['faster_whisper_installed']}, "
        f"piper_tts={tools['piper_tts_installed']}, "
        f"playwright={tools['playwright_installed']}, "
        f"nvidia_smi={tools['nvidia_smi_on_path']}, "
        f"docker={tools['docker_on_path']}"
    )
    gates = report["gates"]
    lines.append(
        "  Safety gates: "
        f"production_execution={gates['production_execution_enabled']}, "
        f"external_delegation={gates['external_delegation_enabled']}, "
        f"github_write={gates['github_write_enabled']}, "
        f"voice_action_auth={gates['voice_action_authorization_enabled']}"
    )
    return "\n".join(lines)


def _format_onboarding_text(report: dict[str, Any]) -> str:
    plat = report["platform"]
    lines = [
        f"Jarvis Windows Onboarding Check: {'READY' if report['ok'] else 'ACTION REQUIRED'}",
        f"  Platform: {plat['system']} {plat['release']} (windows={plat['is_windows']}, LOCALAPPDATA={plat['localappdata_configured']})",
        _format_doctor_text(report["readiness"]),
    ]
    if report["notes"]:
        lines.append("  Notes:")
        for note in report["notes"]:
            lines.append(f"    - {note}")
    lines.append("  No system settings were modified and no packages were installed.")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jarvis",
        description="Unified loopback-only Jarvis local launcher and diagnostics.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    for name, help_text in (
        ("doctor", "Check Python, SQLite FTS5, loopback binding, and optional local tools."),
        ("onboarding-check", "Print Windows onboarding diagnostics without modifying settings."),
        ("status", "Report local database status, safety gates, and optional provider health."),
    ):
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("--host", default=DEFAULT_LOOPBACK_HOST, help="Must be numeric loopback (default: 127.0.0.1)")
        cmd.add_argument("--database", type=Path, default=None, help="Optional SQLite database path override")
        cmd.add_argument("--base-url", default=None, help="Optional loopback Bionic/llama-server URL to probe")
        cmd.add_argument("--json", action="store_true", help="Emit JSON output")

    start = sub.add_parser("start", help="Validate loopback configuration and start local Jarvis server.")
    start.add_argument("--host", default=DEFAULT_LOOPBACK_HOST, help="Must be numeric loopback (default: 127.0.0.1)")
    start.add_argument("--port", type=int, default=DEFAULT_PORT, help="Loopback port (default: 8765)")
    start.add_argument("--provider", choices=("lmstudio", "ollama", "llamacpp"), required=True)
    start.add_argument("--model", required=True, help="Explicit local model identifier")
    start.add_argument("--base-url", required=True, help="Numeric loopback HTTP URL for local model provider")
    start.add_argument("--timeout", type=float, default=120.0, help="Provider request timeout in seconds")
    start.add_argument("--actor-id", default=None, help="Trusted existing principal ID")
    start.add_argument("--database", type=Path, default=None, help="Optional SQLite database path override")
    start.add_argument("--check-only", action="store_true", help="Validate startup settings without starting the server")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "doctor":
        report = run_doctor(
            host=args.host,
            database_path=args.database,
            provider_url=args.base_url,
        )
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(_format_doctor_text(report))
        return 0 if report["ok"] else 1

    if args.command == "onboarding-check":
        report = run_onboarding_check(
            host=args.host,
            database_path=args.database,
            provider_url=args.base_url,
        )
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(_format_onboarding_text(report))
        return 0 if report["ok"] else 1

    if args.command == "status":
        try:
            safe_host = validate_loopback_host(args.host)
        except ValueError as exc:
            if args.json:
                print(json.dumps({"status": "degraded", "loopback_only": False, "error": str(exc)}, indent=2))
            else:
                print(f"Jarvis Status: REJECTED ({exc})")
            return 1
        db_info = _check_database_status(args.database)
        db = Database(Path(db_info["path"])) if db_info["exists"] else None
        coordinator = UnifiedLifecycleCoordinator(database=db)
        summary = coordinator.health_summary(host=safe_host, port=None)
        summary["database"] = db_info
        if args.base_url:
            try:
                summary["provider"] = probe_local_provider(args.base_url)
            except ValueError as exc:
                summary["provider"] = {
                    "reachable": False,
                    "url": "non_loopback_rejected",
                    "detail": str(exc),
                }
        else:
            summary["provider"] = None
        if args.json:
            print(json.dumps(summary, indent=2))
        else:
            print(f"Jarvis Status: {summary['status'].upper()} (loopback_only={summary['loopback_only']}, host={summary['host']})")
            print(f"  Database: exists={db_info['exists']}, schema={db_info['schema_version']}/{db_info['expected_schema_version']}")
            gates = summary["gates"]
            print(
                "  Gates: "
                f"production_execution={gates['production_execution_enabled']}, "
                f"external_delegation={gates['external_delegation_enabled']}, "
                f"github_write={gates['github_write_enabled']}, "
                f"voice_action_auth={gates['voice_action_authorization_enabled']}"
            )
            if summary["provider"] is not None:
                print(f"  Provider: reachable={summary['provider']['reachable']} ({summary['provider']['url']})")
        return 0 if summary["status"] == "ok" else 1

    if args.command == "start":
        try:
            safe_host = validate_loopback_host(args.host)
            safe_base_url = validate_loopback_url(args.base_url)
        except ValueError as exc:
            print(f"Refusing to start: {exc}", file=sys.stderr)
            return 2
        if safe_host != DEFAULT_LOOPBACK_HOST:
            print(
                f"Refusing to start: service binds strictly to {DEFAULT_LOOPBACK_HOST}, got {safe_host}",
                file=sys.stderr,
            )
            return 2
        if not 1 <= int(args.port) <= 65535:
            print(f"Refusing to start: invalid port {args.port}", file=sys.stderr)
            return 2
        py_check = check_python_version()
        fts_check = check_sqlite_fts5()
        if not py_check["ok"] or not fts_check["ok"]:
            print("Refusing to start: Python >=3.11 and SQLite FTS5 are required.", file=sys.stderr)
            return 1
        if args.check_only:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "host": safe_host,
                        "port": args.port,
                        "provider": args.provider,
                        "model": args.model,
                        "base_url": safe_base_url,
                        "gates": dict(DEFAULT_SAFETY_GATES),
                    },
                    indent=2,
                )
            )
            return 0
        from prototypes.m03_b1.service import make_server

        server = make_server(
            args.port,
            provider=args.provider,
            model=args.model,
            base_url=safe_base_url,
            timeout=args.timeout,
            actor_id=args.actor_id,
            database_path=args.database,
        )
        print(f"Jarvis local server listening on http://{safe_host}:{server.server_port}/")
        print("Pairing code (valid for 5 minutes; one use; do not share):")
        print(server.pairing.terminal_code)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
