from __future__ import annotations

"""Bounded, fixed-host GitHub API transport. Redirects are never automatic."""

from dataclasses import dataclass
import http.client
import json
import ssl
import time
from typing import Callable, Mapping, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import (HTTPSHandler, HTTPRedirectHandler, ProxyHandler,
                            Request, build_opener)


API_ROOT = "https://api.github.com"
OAUTH_ROOT = "https://github.com"
API_VERSION = "2026-03-10"
MAX_JSON_RESPONSE = 2 * 1024 * 1024
MAX_LOG_ARCHIVE = 16 * 1024 * 1024
MAX_LOG_TEXT = 2 * 1024 * 1024
MAX_LOG_ENTRIES = 100
MAX_LOG_ENTRY = 1024 * 1024


class GitHubError(RuntimeError):
    def __init__(self, code: str, *, status: int | None = None, retry_after: int | None = None):
        super().__init__(code)
        self.code = code
        self.status = status
        self.retry_after = retry_after


@dataclass(frozen=True)
class HTTPResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes


class Transport(Protocol):
    def request(self, method: str, url: str, headers: Mapping[str, str],
                body: bytes | None, *, timeout: float, max_bytes: int) -> HTTPResponse: ...


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class UrllibTransport:
    """Standard-library HTTPS transport with proxies and redirects disabled."""

    def __init__(self) -> None:
        self._opener = build_opener(ProxyHandler({}), _NoRedirect(),
                                   HTTPSHandler(context=ssl.create_default_context()))

    def request(self, method: str, url: str, headers: Mapping[str, str],
                body: bytes | None, *, timeout: float, max_bytes: int) -> HTTPResponse:
        request = Request(url, data=body, headers=dict(headers), method=method)
        try:
            response = self._opener.open(request, timeout=timeout)
        except HTTPError as exc:
            # Exception target names are cleared when the except block exits.
            # Keep the response in a separate local for the shared bounded read.
            response = exc
        except (URLError, TimeoutError, OSError, http.client.HTTPException):
            raise GitHubError("github_transport_error") from None
        with response:
            payload = response.read(max_bytes + 1)
            if len(payload) > max_bytes:
                raise GitHubError("github_response_too_large")
            return HTTPResponse(int(getattr(response, "status", getattr(response, "code", 0))),
                                dict(response.headers.items()), payload)


def validate_download_url(value: str, *, allowed_hosts: tuple[str, ...] = ("blob.core.windows.net",)) -> str:
    """Check the documented Azure Blob Actions-log destination family.

    The returned URL is fetched without GitHub Authorization and automatic
    redirects are disabled. Host suffixes are label-boundary checked. GitHub's
    documented Actions log receiver is allowed as one exact host.
    """
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        raise GitHubError("unsafe_download_url") from None
    allowed = (host == "results-receiver.actions.githubusercontent.com"
               or any(host.endswith("." + suffix) for suffix in allowed_hosts))
    if (parsed.scheme != "https" or not host or parsed.username or parsed.password
            or port not in (None, 443) or not allowed or parsed.fragment
            or len(value) > 8192):
        raise GitHubError("unsafe_download_url")
    return value


class GitHubClient:
    def __init__(self, transport: Transport | None = None, *, timeout: float = 15,
                 max_retries: int = 2, sleep: Callable[[float], None] = time.sleep) -> None:
        if not 1 <= timeout <= 60 or not 0 <= max_retries <= 3:
            raise ValueError("invalid GitHub client limits")
        self.transport = transport or UrllibTransport()
        self.timeout = timeout
        self.max_retries = max_retries
        self.sleep = sleep

    @staticmethod
    def _object(body: bytes) -> object:
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise GitHubError("github_invalid_response") from None

    @staticmethod
    def _api_path(path: str) -> str:
        if not isinstance(path, str) or not path.startswith("/") or path.startswith("//") \
                or ".." in path.split("/") or "\\" in path or "#" in path:
            raise GitHubError("github_path_invalid")
        return API_ROOT + path

    def oauth_form(self, path: str, values: Mapping[str, str]) -> dict[str, object]:
        if path not in {"/login/device/code", "/login/oauth/access_token"}:
            raise GitHubError("github_oauth_endpoint_invalid")
        body = urlencode(values).encode("ascii")
        response = self.transport.request("POST", OAUTH_ROOT + path, {
            "Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "Jarvis-Local-Engineering", "Content-Length": str(len(body)),
        }, body, timeout=self.timeout, max_bytes=64 * 1024)
        parsed = self._object(response.body)
        if not isinstance(parsed, dict):
            raise GitHubError("github_invalid_response")
        if response.status >= 400 or parsed.get("error"):
            error = parsed.get("error")
            allowed = {"authorization_pending", "slow_down", "expired_token", "access_denied",
                       "incorrect_client_credentials", "unsupported_grant_type"}
            raise GitHubError(error if isinstance(error, str) and error in allowed
                              else "github_authorization_failed", status=response.status)
        if response.status not in (200, 201):
            raise GitHubError("github_authorization_failed", status=response.status)
        return parsed

    def request_json(self, method: str, path: str, token: str, *,
                     params: Mapping[str, str | int] | None = None,
                     body: dict[str, object] | None = None) -> object:
        if method != "GET":
            raise GitHubError("github_read_only")
        url = self._api_path(path)
        if params:
            if len(params) > 12:
                raise GitHubError("github_query_invalid")
            url += "?" + urlencode(params)
        payload = json.dumps(body, separators=(",", ":")).encode("utf-8") if body else None
        headers = {"Accept": "application/vnd.github+json", "Authorization": "Bearer " + token,
                   "X-GitHub-Api-Version": API_VERSION,
                   "User-Agent": "Jarvis-Local-Engineering"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        response = self._send_with_retry(method, url, headers, payload, MAX_JSON_RESPONSE)
        if response.status not in (200, 201):
            raise self._status_error(response)
        return self._object(response.body)

    def request_text(self, path: str, token: str, *, accept: str = "application/vnd.github.diff",
                     max_bytes: int = MAX_JSON_RESPONSE) -> str:
        if accept not in {"application/vnd.github.diff", "application/vnd.github.patch"}:
            raise GitHubError("github_accept_invalid")
        headers = {"Accept": accept, "Authorization": "Bearer " + token,
                   "X-GitHub-Api-Version": API_VERSION,
                   "User-Agent": "Jarvis-Local-Engineering"}
        response = self._send_with_retry("GET", self._api_path(path), headers, None, max_bytes)
        if response.status != 200:
            raise self._status_error(response)
        try:
            return response.body.decode("utf-8")
        except UnicodeError:
            raise GitHubError("github_invalid_response") from None

    def request_log_redirect(self, path: str, token: str) -> tuple[str, str | None]:
        url = self._api_path(path)
        headers = {"Accept": "application/vnd.github+json", "Authorization": "Bearer " + token,
                   "X-GitHub-Api-Version": API_VERSION,
                   "User-Agent": "Jarvis-Local-Engineering"}
        response = self._send_with_retry("GET", url, headers, None, 64 * 1024)
        if response.status != 302:
            raise self._status_error(response)
        location = next((v for k, v in response.headers.items() if k.lower() == "location"), None)
        if not location:
            raise GitHubError("github_redirect_missing")
        return validate_download_url(location), response.headers.get("Content-Type")

    def fetch_log_archive(self, url: str, *, content_type: str | None = None) -> bytes:
        url = validate_download_url(url)
        response = self.transport.request("GET", url, {
            "Accept": "application/zip, application/octet-stream", "User-Agent": "Jarvis-Local-Engineering",
        }, None, timeout=self.timeout, max_bytes=MAX_LOG_ARCHIVE)
        if response.status != 200:
            raise GitHubError("github_log_download_failed", status=response.status)
        return response.body

    def _send_with_retry(self, method: str, url: str, headers: Mapping[str, str],
                         body: bytes | None, max_bytes: int) -> HTTPResponse:
        for attempt in range(self.max_retries + 1):
            response = self.transport.request(method, url, headers, body,
                                              timeout=self.timeout, max_bytes=max_bytes)
            if len(response.body) > max_bytes:
                raise GitHubError("github_response_too_large")
            if response.status not in (429, 502, 503, 504) or attempt >= self.max_retries:
                return response
            retry_after = next((v for k, v in response.headers.items()
                                if k.lower() == "retry-after"), None)
            try:
                delay = min(max(int(retry_after or "1"), 1), 10)
            except ValueError:
                delay = 1
            self.sleep(delay)
        raise GitHubError("github_unavailable")

    @staticmethod
    def _status_error(response: HTTPResponse) -> GitHubError:
        if response.status == 401:
            return GitHubError("github_credential_revoked", status=401)
        if response.status == 403:
            retry_after = next((v for k, v in response.headers.items()
                                if k.lower() == "retry-after"), None)
            try:
                retry = min(max(int(retry_after or "0"), 0), 86400)
            except ValueError:
                retry = None
            return GitHubError("github_permission_or_rate_limited", status=403,
                               retry_after=retry)
        if response.status == 404:
            return GitHubError("github_resource_unavailable", status=404)
        if response.status == 429:
            return GitHubError("github_rate_limited", status=429)
        return GitHubError("github_unavailable", status=response.status)


__all__ = ["API_ROOT", "GitHubClient", "GitHubError", "HTTPResponse", "MAX_LOG_ARCHIVE",
           "MAX_LOG_ENTRY", "MAX_LOG_ENTRIES", "MAX_LOG_TEXT", "Transport", "UrllibTransport",
           "validate_download_url"]
