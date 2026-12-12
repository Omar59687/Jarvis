"""On-demand, origin-authorized Playwright Chromium workflows.

Each operation gets a fresh browser context and profile-free headless Chromium
process. Page text and accessible names are untrusted data; this adapter accepts
only a small structured action schema and never evaluates page-provided code.
"""
from __future__ import annotations

from contextlib import suppress
import ipaddress
import os
import re
import socket
import threading
import time
import unicodedata
from typing import Any, Callable
from urllib.parse import urlsplit

from .storage import AccessDenied, Database, Permission
from .website_intelligence import WebsiteAnalysisError, canonical_origin, resolve_public_origin


MAX_BROWSER_URL_CHARS = 2048
MAX_BROWSER_STEPS = 8
MAX_BROWSER_REQUESTS = 40
MAX_BROWSER_STEP_TEXT = 500
MAX_BROWSER_SNAPSHOT_CHARS = 16_000
BROWSER_TOTAL_TIMEOUT_SECONDS = 35.0
BROWSER_NAVIGATION_TIMEOUT_MS = 12_000
BROWSER_ACTION_TIMEOUT_MS = 4_000
BROWSER_MIN_FREE_RAM_BYTES = 1536 * 1024 * 1024

_ROLE_ACTIONS = {
    "click": frozenset({"button", "link", "menuitem", "tab"}),
    "fill": frozenset({"textbox", "searchbox"}),
    "check": frozenset({"checkbox", "radio"}),
    "uncheck": frozenset({"checkbox"}),
    "select": frozenset({"combobox"}),
    "press": frozenset({"textbox", "searchbox", "button"}),
}
_KEYS = frozenset({"Enter", "Escape", "Tab", "Space", "ArrowDown", "ArrowUp", "Home", "End"})
_ALLOWED_RESOURCES = frozenset({"document", "script", "stylesheet", "xhr", "fetch"})
_ALLOWED_INERT_SUBFRAME_URLS = frozenset({
    "about:blank",
    "about:srcdoc",
    "chrome-error://chromewebdata/",
})
_SENSITIVE_CONTROL_NAME = re.compile(
    r"(?:password|passcode|one[\s-]?time code|secret|security code|credential)", re.I,
)


class PersonalBrowserError(RuntimeError):
    """Safe browser workflow error code; never includes page content."""


def _classify_browser_exception(stage: str, exc: Exception) -> str:
    if isinstance(exc, WebsiteAnalysisError):
        return exc.code
    if isinstance(exc, AccessDenied):
        return "browser_origin_not_approved"
    names = {cls.__name__ for cls in type(exc).__mro__}
    is_timeout = isinstance(exc, TimeoutError) or "TimeoutError" in names
    is_closed = "TargetClosedError" in names
    if stage == "launch":
        return "browser_launch_timeout" if is_timeout else "browser_launch_failed"
    if stage in {"navigation", "action", "snapshot"}:
        if is_timeout:
            return f"browser_{stage}_timeout"
        if is_closed:
            return f"browser_{stage}_target_closed"
        return f"browser_{stage}_failed"
    return "browser_workflow_failed"


def _canonical_browser_url(value: object, expected_origin: str) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_BROWSER_URL_CHARS:
        raise PersonalBrowserError("browser_url_invalid")
    if any(ord(char) < 32 for char in value) or "\\" in value:
        raise PersonalBrowserError("browser_url_invalid")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise PersonalBrowserError("browser_url_invalid") from None
    if (parts.scheme.lower() != "https" or not parts.hostname
            or parts.username is not None or parts.password is not None
            or port not in (None, 443) or parts.fragment or parts.query):
        raise PersonalBrowserError("browser_url_policy_denied")
    try:
        origin = canonical_origin(f"https://{parts.hostname}/")
    except (ValueError, WebsiteAnalysisError):
        raise PersonalBrowserError("browser_url_invalid") from None
    if origin != expected_origin:
        raise PersonalBrowserError("browser_origin_not_approved")
    path = parts.path or "/"
    return f"{origin}{path}"


def _validate_steps(value: object, *, allow_empty: bool = False) -> tuple[dict[str, str], ...]:
    minimum = 0 if allow_empty else 1
    if not isinstance(value, list) or not minimum <= len(value) <= MAX_BROWSER_STEPS:
        raise PersonalBrowserError("browser_step_limit")
    result: list[dict[str, str]] = []
    for step in value:
        if not isinstance(step, dict):
            raise PersonalBrowserError("browser_step_invalid")
        action = step.get("action")
        role = step.get("role")
        name = step.get("name")
        if (action not in _ROLE_ACTIONS or role not in _ROLE_ACTIONS[action]
                or not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_BROWSER_STEP_TEXT
                or any(ord(char) < 32 or unicodedata.category(char) == "Cf" for char in name)):
            raise PersonalBrowserError("browser_step_invalid")
        expected = {"action", "role", "name"}
        normalized = {"action": action, "role": role, "name": name.strip()}
        if action in {"fill", "select"}:
            expected.add("value")
            text = step.get("value")
            if (not isinstance(text, str) or len(text) > MAX_BROWSER_STEP_TEXT
                    or any((ord(char) < 32 and char not in "\t\r\n")
                           or unicodedata.category(char) == "Cf" for char in text)):
                raise PersonalBrowserError("browser_step_invalid")
            normalized["value"] = text
        if action == "press":
            expected.add("key")
            key = step.get("key")
            if key not in _KEYS:
                raise PersonalBrowserError("browser_key_denied")
            normalized["key"] = key
        if set(step) != expected:
            raise PersonalBrowserError("browser_step_invalid")
        result.append(normalized)
    return tuple(result)


class PlaywrightBrowserAdapter:
    """Run fixed structured browser actions in a fresh approved-origin context."""

    def __init__(
        self,
        database: Database,
        *,
        runtime_factory: Callable[[], Any] | None = None,
        resolver: Callable[..., list[tuple]] = socket.getaddrinfo,
        clock: Callable[[], float] = time.monotonic,
        available_memory_provider: Callable[[], int] | None = None,
        windows_platform: bool | None = None,
    ) -> None:
        self.db = database
        self._runtime_factory = runtime_factory
        self._resolver = resolver
        self._clock = clock
        self._available_memory_provider = available_memory_provider
        self._windows_platform = os.name == "nt" if windows_platform is None else windows_platform
        self._lock = threading.Lock()

    @staticmethod
    def _windows_available_memory() -> int:
        if os.name != "nt":
            raise PersonalBrowserError("browser_windows_only")
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        if not ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx(
                ctypes.byref(status)):
            raise PersonalBrowserError("browser_resource_status_unavailable")
        return int(status.ullAvailPhys)

    def _require_origin(self, actor_id: str, workspace_id: str, origin: str) -> None:
        with self.db._connection() as connection:
            Database._require_access(connection, actor_id, workspace_id, Permission.READ)
            row = connection.execute(
                """SELECT 1 FROM m12d_website_targets
                WHERE workspace_id=? AND principal_id=? AND origin=? AND revoked_at IS NULL""",
                (workspace_id, actor_id, origin),
            ).fetchone()
        if row is None:
            raise AccessDenied("website target unavailable")

    def validate_request(
        self, actor_id: str, workspace_id: str, request: object, *, allow_empty: bool = False,
    ) -> tuple[str, str, tuple[dict[str, str], ...]]:
        if (not isinstance(request, dict) or set(request) != {"origin", "url", "steps"}
                or not isinstance(request.get("origin"), str)):
            raise PersonalBrowserError("browser_request_invalid")
        try:
            origin_url, _ = resolve_public_origin(request["origin"], self._resolver)
            parsed_origin = urlsplit(origin_url)
            if parsed_origin.path != "/" or parsed_origin.query:
                raise PersonalBrowserError("browser_origin_invalid")
            origin = canonical_origin(origin_url)
        except WebsiteAnalysisError as exc:
            raise PersonalBrowserError(exc.code) from None
        self._require_origin(actor_id, workspace_id, origin)
        url = _canonical_browser_url(request["url"], origin)
        steps = _validate_steps(request["steps"], allow_empty=allow_empty)
        if any(step["action"] == "fill"
               and _SENSITIVE_CONTROL_NAME.search(step["name"]) for step in steps):
            raise PersonalBrowserError("browser_sensitive_control_denied")
        return origin, url, steps

    @staticmethod
    def _origin_from_request_url(url: str) -> str | None:
        try:
            parts = urlsplit(url)
            if (parts.scheme.lower() not in {"https", "wss"} or not parts.hostname
                    or parts.username is not None or parts.password is not None):
                return None
            scheme = "https"
            port = parts.port
            if port not in (None, 443):
                return None
            return canonical_origin(f"{scheme}://{parts.hostname}/")
        except (ValueError, WebsiteAnalysisError):
            return None

    def _runtime(self):
        if self._runtime_factory is not None:
            return self._runtime_factory()
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise PersonalBrowserError("playwright_runtime_unavailable") from None
        return sync_playwright()

    def execute(
        self, actor_id: str, workspace_id: str, request: dict[str, Any], *,
        approval_verified: bool, allow_empty: bool = False,
    ) -> dict[str, Any]:
        if approval_verified is not True:
            raise PersonalBrowserError("browser_action_approval_required")
        if not self._windows_platform:
            raise PersonalBrowserError("browser_windows_only")
        available_ram = (
            self._available_memory_provider()
            if self._available_memory_provider is not None
            else self._windows_available_memory()
        )
        if type(available_ram) is not int or available_ram < BROWSER_MIN_FREE_RAM_BYTES:
            raise PersonalBrowserError("browser_free_ram_below_1536_mib")
        origin, start_url, steps = self.validate_request(
            actor_id, workspace_id, request, allow_empty=allow_empty,
        )
        if not self._lock.acquire(blocking=False):
            raise PersonalBrowserError("browser_busy")
        started = self._clock()
        deadline = started + BROWSER_TOTAL_TIMEOUT_SECONDS
        browser = context = None
        count = 0
        stage = "dns"
        try:
            # Resolve and validate every answer, then pin Chromium to one of them
            # to avoid a second DNS lookup at the connection point.
            _, addresses = resolve_public_origin(start_url, self._resolver)
            host = urlsplit(start_url).hostname or ""
            host_rule = f"[{host}]" if ":" in host else host
            pinned_ip = ipaddress.ip_address(addresses[0])
            pinned_text = f"[{pinned_ip}]" if pinned_ip.version == 6 else str(pinned_ip)
            args = [
                f"--host-resolver-rules=MAP {host_rule} {pinned_text}",
                "--dns-prefetch-disable",
                "--dns-over-https-mode=off",
                "--no-proxy-server",
                "--disable-background-networking",
                "--disable-sync",
                "--disable-extensions",
                "--disable-component-update",
                "--no-first-run",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--renderer-process-limit=2",
                "--js-flags=--max-old-space-size=512",
            ]
            stage = "launch"
            with self._runtime() as playwright:
                browser = playwright.chromium.launch(
                    headless=True, chromium_sandbox=True, args=args,
                    timeout=15_000,
                )
                context = browser.new_context(
                    accept_downloads=False,
                    service_workers="block",
                    permissions=[],
                    ignore_https_errors=False,
                    bypass_csp=False,
                    viewport={"width": 1280, "height": 800},
                )

                def authorize_request(route) -> None:
                    nonlocal count
                    count += 1
                    if count > MAX_BROWSER_REQUESTS or self._clock() > deadline:
                        route.abort("blockedbyclient")
                        return
                    resource_type = route.request.resource_type
                    request_origin = self._origin_from_request_url(route.request.url)
                    if request_origin != origin or resource_type not in _ALLOWED_RESOURCES:
                        route.abort("blockedbyclient")
                        return
                    try:
                        self._require_origin(actor_id, workspace_id, origin)
                    except Exception:
                        route.abort("blockedbyclient")
                        return
                    route.continue_()

                context.route("**/*", authorize_request)

                def authorize_websocket(websocket_route) -> None:
                    ws_origin = self._origin_from_request_url(websocket_route.url)
                    if ws_origin == origin:
                        websocket_route.connect_to_server()
                    else:
                        websocket_route.close(code=1008, reason="origin denied")

                context.route_web_socket("**/*", authorize_websocket)
                page = context.new_page()
                context.on("page", lambda opened: opened.close() if opened is not page else None)
                def guard_frame_navigation(frame) -> None:
                    frame_url = frame.url
                    if frame_url == "about:blank":
                        return
                    if frame is not page.main_frame and frame_url in _ALLOWED_INERT_SUBFRAME_URLS:
                        return
                    if self._origin_from_request_url(frame_url) != origin:
                        page.close()

                page.on("framenavigated", guard_frame_navigation)
                page.set_default_timeout(BROWSER_ACTION_TIMEOUT_MS)
                page.set_default_navigation_timeout(BROWSER_NAVIGATION_TIMEOUT_MS)
                page.on("dialog", lambda dialog: dialog.dismiss())
                stage = "navigation"
                remaining_ms = max(1, int((deadline - self._clock()) * 1000))
                page.goto(start_url, wait_until="domcontentloaded",
                          timeout=min(BROWSER_NAVIGATION_TIMEOUT_MS, remaining_ms))
                if self._origin_from_request_url(page.url) != origin:
                    raise PersonalBrowserError("browser_navigation_origin_denied")
                stage = "action"
                for step in steps:
                    remaining_ms = int((deadline - self._clock()) * 1000)
                    if remaining_ms <= 0:
                        raise PersonalBrowserError("browser_workflow_timeout")
                    self._require_origin(actor_id, workspace_id, origin)
                    page.set_default_timeout(min(BROWSER_ACTION_TIMEOUT_MS, remaining_ms))
                    locator = page.get_by_role(step["role"], name=step["name"], exact=True)
                    if locator.count() != 1:
                        raise PersonalBrowserError("browser_control_not_unique")
                    action = step["action"]
                    if action == "click":
                        locator.click(timeout=BROWSER_ACTION_TIMEOUT_MS)
                    elif action == "fill":
                        if (step["role"] not in {"textbox", "searchbox"}
                                or (locator.get_attribute("type") or "").casefold() == "password"):
                            raise PersonalBrowserError("browser_sensitive_control_denied")
                        locator.fill(step["value"], timeout=BROWSER_ACTION_TIMEOUT_MS)
                    elif action == "check":
                        locator.check(timeout=BROWSER_ACTION_TIMEOUT_MS)
                    elif action == "uncheck":
                        locator.uncheck(timeout=BROWSER_ACTION_TIMEOUT_MS)
                    elif action == "select":
                        locator.select_option(step["value"], timeout=BROWSER_ACTION_TIMEOUT_MS)
                    elif action == "press":
                        locator.press(step["key"], timeout=BROWSER_ACTION_TIMEOUT_MS)
                    if self._origin_from_request_url(page.url) != origin:
                        raise PersonalBrowserError("browser_navigation_origin_denied")
                stage = "snapshot"
                self._require_origin(actor_id, workspace_id, origin)
                title = "".join(
                    char for char in page.title()
                    if unicodedata.category(char) not in {"Cc", "Cf"} or char in "\t\r\n"
                )[:256]
                remaining_ms = int((deadline - self._clock()) * 1000)
                if remaining_ms <= 0:
                    raise PersonalBrowserError("browser_workflow_timeout")
                text = page.locator("body").evaluate(
                    "element => element.innerText.slice(0, 16000)",
                    timeout=min(BROWSER_ACTION_TIMEOUT_MS, remaining_ms),
                )
                if not isinstance(text, str):
                    raise PersonalBrowserError("browser_snapshot_invalid")
                text = "".join(
                    char for char in text
                    if unicodedata.category(char) not in {"Cc", "Cf"} or char in "\t\r\n"
                )
                return {
                    "origin": origin,
                    "url": start_url,
                    "title": title,
                    "untrusted_page_text": text[:MAX_BROWSER_SNAPSHOT_CHARS],
                    "steps_completed": len(steps),
                    "requests_observed": count,
                    "snapshot_is_untrusted": True,
                    "browser_session_persisted": False,
                }
        except PersonalBrowserError:
            raise
        except Exception as exc:
            raise PersonalBrowserError(_classify_browser_exception(stage, exc)) from None
        finally:
            if context is not None:
                with suppress(Exception):
                    context.close()
            if browser is not None:
                with suppress(Exception):
                    browser.close()
            self._lock.release()

    def inspect(
        self, actor_id: str, workspace_id: str, origin: str, url: str, *,
        confirmed: bool,
    ) -> dict[str, Any]:
        if confirmed is not True:
            raise PersonalBrowserError("browser_inspection_confirmation_required")
        return self.execute(
            actor_id, workspace_id,
            {"origin": origin, "url": url, "steps": []},
            approval_verified=True, allow_empty=True,
        )
