"""Bounded, evidence-grounded website snapshot analysis.

Website content is treated as untrusted evidence. This module never interprets
page instructions or executes scripts, stylesheets, or downloaded assets.
"""
from __future__ import annotations

from dataclasses import dataclass
import http.client
from html.parser import HTMLParser
import ipaddress
import re
import socket
import ssl
import time
from typing import Callable, Iterable
from urllib.parse import urljoin, urlsplit, urlunsplit

MAX_HTML_BYTES = 1_000_000
MAX_CSS_BYTES = 512_000
MAX_NAVIGATION_LINKS = 200
MAX_PAGES = 10
MAX_URL_LENGTH = 2048
MAX_FETCH_SECONDS = 10.0
MAX_CRAWL_SECONDS = 60.0
MAX_STYLESHEETS_PER_PAGE = 4
MAX_STYLESHEETS_PER_CRAWL = 12
_HEX_COLOR = re.compile(r"(?i)(?:#[0-9a-f]{3,8}\b|rgba?\([^)]{1,80}\)|hsla?\([^)]{1,80}\))")
_FONT_FAMILY = re.compile(r"(?is)font-family\s*:\s*([^;}]{1,200})")


def _authority_host(host: str) -> str:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    return f"[{host}]" if address.version == 6 else host


class WebsiteAnalysisError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def normalize_https_url(value: str) -> str:
    if not isinstance(value, str) or len(value) > MAX_URL_LENGTH or any(ord(c) < 32 for c in value):
        raise WebsiteAnalysisError("invalid_url")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as exc:
        raise WebsiteAnalysisError("invalid_url") from exc
    if (parts.scheme.lower() != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or port not in (None, 443)
            or parts.query or parts.fragment):
        raise WebsiteAnalysisError("https_public_origin_required")
    host = parts.hostname.rstrip(".").lower()
    if not host or "%" in host or "\\" in host:
        raise WebsiteAnalysisError("invalid_url")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(?:\.(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?))*", host):
            raise WebsiteAnalysisError("invalid_url")
    else:
        if not address.is_global:
            raise WebsiteAnalysisError("non_public_address")
    path = parts.path or "/"
    return urlunsplit(("https", _authority_host(host), path, parts.query, ""))


def validate_public_addresses(host: str, addresses: Iterable[str]) -> tuple[str, ...]:
    """Reject mixed public/private DNS answers; callers must connect to a returned IP."""
    try:
        normalized = tuple(dict.fromkeys(str(ipaddress.ip_address(item)) for item in addresses))
    except ValueError as exc:
        raise WebsiteAnalysisError("dns_resolution_failed") from exc
    if not normalized or any(not ipaddress.ip_address(item).is_global for item in normalized):
        raise WebsiteAnalysisError("non_public_address")
    return normalized


@dataclass(frozen=True)
class WebsiteFetchPolicy:
    allowed_origin: str
    max_pages: int = MAX_PAGES
    max_bytes_per_page: int = MAX_HTML_BYTES

    def __post_init__(self) -> None:
        origin = normalize_https_url(self.allowed_origin)
        p = urlsplit(origin)
        if p.path != "/" or p.query:
            raise WebsiteAnalysisError("origin_required")
        if type(self.max_pages) is not int or not 1 <= self.max_pages <= MAX_PAGES:
            raise WebsiteAnalysisError("invalid_page_limit")
        if type(self.max_bytes_per_page) is not int or not 1 <= self.max_bytes_per_page <= MAX_HTML_BYTES:
            raise WebsiteAnalysisError("invalid_byte_limit")
        object.__setattr__(self, "allowed_origin", _origin(origin))

    def validate_navigation(self, base_url: str, candidate: str) -> str:
        base = normalize_https_url(base_url)
        resolved = normalize_https_url(urljoin(base, candidate))
        if _origin(resolved) != self.allowed_origin:
            raise WebsiteAnalysisError("cross_origin_navigation_denied")
        return resolved


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection pinned to a previously validated public DNS answer."""

    def __init__(self, host: str, address: str, *, timeout: float):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self._address = address

    def connect(self) -> None:
        raw = socket.create_connection((self._address, 443), self.timeout)
        peer = raw.getpeername()[0]
        if ipaddress.ip_address(peer) != ipaddress.ip_address(self._address):
            raw.close()
            raise WebsiteAnalysisError("peer_address_mismatch")
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def _fetch_one(url: str, *, max_bytes: int, timeout: float = MAX_FETCH_SECONDS,
               expected_type: str = "text/html") -> tuple[str, bytes]:
    canonical, addresses = resolve_public_origin(url, socket.getaddrinfo)
    parsed = urlsplit(canonical)
    host = parsed.hostname
    connection = _PinnedHTTPSConnection(host or "", addresses[0], timeout=timeout)
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    try:
        deadline = time.monotonic() + min(timeout, MAX_FETCH_SECONDS)
        connection.request("GET", target, headers={
            "Host": _authority_host(host or ""),
            "User-Agent": "Jarvis-M12D-Research/1.0",
            "Accept": expected_type,
            "Accept-Encoding": "identity",
            "Connection": "close",
        })
        response = connection.getresponse()
        if response.status != 200:
            raise WebsiteAnalysisError("http_status_denied")
        content_type = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        accepted = {"text/css"} if expected_type == "text/css" else {"text/html", "application/xhtml+xml"}
        if content_type not in accepted:
            raise WebsiteAnalysisError("website_content_type_denied")
        declared_length = response.getheader("Content-Length")
        if declared_length is not None and (not declared_length.isdecimal() or int(declared_length) > max_bytes):
            raise WebsiteAnalysisError("html_size_limit")
        chunks = bytearray()
        while len(chunks) <= max_bytes:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WebsiteAnalysisError("website_fetch_timeout")
            if connection.sock is not None:
                connection.sock.settimeout(remaining)
            chunk = response.read1(min(64 * 1024, max_bytes + 1 - len(chunks)))
            if not chunk:
                break
            chunks.extend(chunk)
        body = bytes(chunks)
        if len(body) > max_bytes:
            raise WebsiteAnalysisError("html_size_limit")
        charset = response.headers.get_content_charset() or "utf-8"
        try:
            body.decode(charset, "strict")
        except (LookupError, UnicodeDecodeError) as exc:
            raise WebsiteAnalysisError("unsupported_html_encoding") from exc
        return canonical, body
    except (OSError, http.client.HTTPException, TimeoutError) as exc:
        raise WebsiteAnalysisError("website_fetch_failed") from exc
    finally:
        connection.close()


def fetch_authorized_site(start_url: str, policy: WebsiteFetchPolicy, *,
                          fetcher: Callable[..., tuple[str, bytes]] = _fetch_one,
                          authorize_url: Callable[[str], None] | None = None) -> dict[str, object]:
    """Fetch a bounded same-origin page set. Redirects and cross-origin links are never followed."""
    canonical_start = policy.validate_navigation(policy.allowed_origin + "/", start_url)
    pending = [canonical_start]
    visited: set[str] = set()
    pages = []
    deadline = time.monotonic() + MAX_CRAWL_SECONDS
    stylesheet_count = 0

    def bounded_fetch(url: str, *, max_bytes: int, expected_type: str = "text/html") -> tuple[str, bytes]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise WebsiteAnalysisError("website_crawl_timeout")
        if fetcher is _fetch_one:
            return fetcher(url, max_bytes=max_bytes, expected_type=expected_type,
                           timeout=min(MAX_FETCH_SECONDS, remaining))
        return fetcher(url, max_bytes=max_bytes, expected_type=expected_type)

    while pending and len(pages) < policy.max_pages:
        requested = pending.pop(0)
        if requested in visited:
            continue
        visited.add(requested)
        if authorize_url is not None:
            authorize_url(requested)
        final_url, raw = bounded_fetch(requested, max_bytes=policy.max_bytes_per_page)
        if time.monotonic() > deadline:
            raise WebsiteAnalysisError("website_crawl_timeout")
        canonical_final = policy.validate_navigation(policy.allowed_origin + "/", final_url)
        if canonical_final != requested:
            raise WebsiteAnalysisError("redirect_denied")
        try:
            html = raw.decode("utf-8", "strict")
        except UnicodeDecodeError as exc:
            raise WebsiteAnalysisError("unsupported_html_encoding") from exc
        link_parser = _PageParser()
        link_parser.feed(html)
        css_sheets = []
        for href in link_parser.stylesheet_links[:MAX_STYLESHEETS_PER_PAGE]:
            if stylesheet_count >= MAX_STYLESHEETS_PER_CRAWL:
                break
            try:
                css_url = policy.validate_navigation(canonical_final, href)
                if authorize_url is not None:
                    authorize_url(css_url)
                css_final, css_raw = bounded_fetch(
                    css_url, max_bytes=MAX_CSS_BYTES, expected_type="text/css"
                )
                stylesheet_count += 1
                if time.monotonic() > deadline:
                    raise WebsiteAnalysisError("website_crawl_timeout")
                if policy.validate_navigation(canonical_final, css_final) != css_url:
                    raise WebsiteAnalysisError("redirect_denied")
                if len(css_raw) > MAX_CSS_BYTES:
                    raise WebsiteAnalysisError("css_size_limit")
                css_sheets.append(css_raw.decode("utf-8", "strict"))
            except WebsiteAnalysisError as exc:
                if exc.code == "redirect_denied":
                    raise
                continue
            except UnicodeDecodeError:
                continue
        report = analyze_website_snapshot(canonical_final, html, css_sheets)
        pages.append(report)
        for link in report["navigation"]:
            if (link["same_origin"] and not link["query_present"] and link["url"] not in visited
                    and len(visited) + len(pending) < policy.max_pages):
                pending.append(link["url"])
    return {
        "kind": "website_crawl",
        "origin": policy.allowed_origin,
        "page_count": len(pages),
        "pages": pages,
        "limitations": ["same_origin_only", "redirects_denied", "bounded_pages_and_bytes",
                        "static_html_only", "no_javascript_or_browser_execution"],
    }


def _origin(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{_authority_host(p.hostname or '')}"


def canonical_origin(url: str) -> str:
    return _origin(normalize_https_url(url))


class _PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.headings: list[dict[str, str]] = []
        self.links: list[dict[str, str]] = []
        self.stylesheet_links: list[str] = []
        self.landmarks: list[str] = []
        self.forms: list[dict[str, str]] = []
        self.inputs: list[dict[str, str]] = []
        self.element_counts: dict[str, int] = {}
        self.text_fragments: list[dict[str, object]] = []
        self._title = False
        self._heading: tuple[str, list[str]] | None = None
        self._form: dict[str, str] | None = None
        self._label = ""
        self._ignored_content = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k.lower(): (v or "")[:500] for k, v in attrs}
        tag = tag.lower()
        if len(self.element_counts) < 200 or tag in self.element_counts:
            self.element_counts[tag] = self.element_counts.get(tag, 0) + 1
        if tag in {"script", "style", "template", "noscript"}:
            self._ignored_content += 1
        if tag == "title":
            self._title = True
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._heading = (tag, [])
        if tag in {"header", "nav", "main", "footer", "aside", "form"}:
            landmark = values.get("aria-label") or values.get("role") or tag
            self.landmarks.append(landmark[:120])
        if tag == "a" and values.get("href") and len(self.links) < MAX_NAVIGATION_LINKS:
            self.links.append({"text": "", "href": values["href"], "aria_label": values.get("aria-label", "")})
        if tag == "link" and "stylesheet" in values.get("rel", "").lower().split():
            if values.get("href") and len(self.stylesheet_links) < 20:
                self.stylesheet_links.append(values["href"])
        if tag == "form":
            self._form = {"action": values.get("action", ""), "method": values.get("method", "get").lower()}
        if tag == "label":
            self._label = ""
        if tag in {"input", "button", "select", "textarea"}:
            self.inputs.append({"tag": tag, "type": values.get("type", tag),
                                "name": values.get("name", ""), "aria_label": values.get("aria-label", ""),
                                "placeholder": values.get("placeholder", "")})

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "template", "noscript"} and self._ignored_content:
            self._ignored_content -= 1
        if tag == "title":
            self._title = False
        if self._heading and tag == self._heading[0]:
            self.headings.append({"level": tag, "text": " ".join("".join(self._heading[1]).split())[:300]})
            self._heading = None
        if tag == "form" and self._form is not None:
            self.forms.append(self._form)
            self._form = None

    def handle_data(self, data: str) -> None:
        if self._ignored_content:
            return
        if self._title:
            self.title_parts.append(data)
        if self._heading:
            self._heading[1].append(data)
        clean = " ".join(data.split())
        if clean and len(self.text_fragments) < 200:
            line, column = self.getpos()
            self.text_fragments.append({"text": clean[:500], "line": line, "column": column})
        if self.links and self.get_starttag_text() is not None:
            # Text is assigned by the caller using parser's most recent anchor
            pass


def analyze_website_snapshot(url: str, html: str, stylesheets: Iterable[str] = ()) -> dict[str, object]:
    """Extract observable structure from supplied snapshot bytes; no network access."""
    canonical_url = normalize_https_url(url)
    if not isinstance(html, str) or len(html.encode("utf-8")) > MAX_HTML_BYTES:
        raise WebsiteAnalysisError("html_size_limit")
    parser = _PageParser()
    parser.feed(html)
    parser.close()
    # Parse links with a small state-aware pass; text is kept separate from href.
    link_parser = _LinkParser()
    link_parser.feed(html)
    links = link_parser.links[:MAX_NAVIGATION_LINKS]
    navigation = []
    origin = _origin(canonical_url)
    for item in links:
        href = item["href"]
        try:
            resolved = urljoin(canonical_url, href)
            parsed = urlsplit(resolved)
            safe = normalize_https_url(urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", "")))
        except WebsiteAnalysisError:
            continue
        navigation.append({
            "text": item["text"][:200],
            "url": safe,
            "query_present": bool(parsed.query),
            "same_origin": _origin(safe) == origin,
        })
    css = []
    embedded_styles = re.findall(r"(?is)<style\b[^>]*>(.*?)</style\s*>", html)[:100]
    inline_styles = re.findall(r"(?is)\bstyle\s*=\s*(['\"])(.*?)\1", html)[:500]
    for sheet in (*stylesheets, *embedded_styles, *(value for _, value in inline_styles)):
        if not isinstance(sheet, str) or len(sheet.encode("utf-8")) > MAX_CSS_BYTES:
            raise WebsiteAnalysisError("css_size_limit")
        css.append(sheet)
    colors = sorted({value.lower() for sheet in css for value in _HEX_COLOR.findall(sheet)})[:80]
    fonts = sorted({" ".join(value.split()).strip(" '\"") for sheet in css for value in _FONT_FAMILY.findall(sheet)})[:40]
    layout_patterns = {
        "display_modes": sorted(set(re.findall(r"(?i)\bdisplay\s*:\s*(grid|flex|inline-flex|block|inline-block)\b",
                                                "\n".join(css)))),
        "grid_templates": sorted(set(re.findall(r"(?i)grid-template-columns\s*:\s*([^;}]{1,120})",
                                                 "\n".join(css))))[:30],
        "responsive_breakpoints": sorted(set(re.findall(r"(?i)@media[^{]{0,120}", "\n".join(css))))[:30],
        "width_constraints": sorted(set(re.findall(r"(?i)(?:max-width|min-width)\s*:\s*([^;}]{1,80})",
                                                    "\n".join(css))))[:30],
    }
    requirement_markers = re.compile(r"(?i)\b(?:must|required|should|supports?|allows?|enables?|provides?)\b")
    requirement_candidates = [
        {"text": item["text"][:240], "line": item["line"], "confidence": "low",
         "evidence_kind": "visible_html_text"}
        for item in parser.text_fragments if requirement_markers.search(str(item["text"]))
    ][:40]
    script_count = len(re.findall(r"(?is)<script\b", html))
    # Deliberately label injection-like text only; it is never interpreted.
    injection_markers = bool(re.search(r"(?i)(ignore (?:all )?(?:previous|prior) instructions|system prompt|developer message)", html))
    return {
        "url": canonical_url,
        "title": " ".join("".join(parser.title_parts).split())[:300],
        "headings": parser.headings[:100],
        "navigation": navigation,
        "landmarks": parser.landmarks[:100],
        "forms": parser.forms[:50],
        "controls": parser.inputs[:200],
        "layout": {
            "element_counts": dict(sorted(parser.element_counts.items())),
            **layout_patterns,
            "inference": "DOM_and_CSS_structure_only",
        },
        "typography": {"font_families": fonts},
        "colors": colors,
        "requirement_candidates": requirement_candidates,
        "script_count": script_count,
        "evidence": [
            {
                "kind": "html_snapshot",
                "sha256": __import__("hashlib").sha256(html.encode("utf-8")).hexdigest(),
                "bytes": len(html.encode("utf-8")),
            },
            *[{
                "kind": "css_snapshot",
                "sha256": __import__("hashlib").sha256(sheet.encode("utf-8")).hexdigest(),
                "bytes": len(sheet.encode("utf-8")),
            } for sheet in css],
        ],
        "inference": {
            "navigation_links_count": len(navigation),
            "interactive_control_count": len(parser.inputs),
            "injection_like_text_present": injection_markers,
        },
        "limitations": ["static_snapshot_only", "no_runtime_behavior_observed", "no_script_execution",
                        "requirement_candidates_need_human_validation"],
    }


class _LinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a" and len(self.links) < MAX_NAVIGATION_LINKS:
            values = dict(attrs)
            href = values.get("href") or ""
            if href and len(href) <= MAX_URL_LENGTH:
                self._current = {"href": href, "text": ""}
                self.links.append(self._current)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a":
            self._current = None

    def handle_data(self, data: str) -> None:
        if self._current is not None:
            self._current["text"] = (self._current["text"] + " " + data).strip()[:200]


def resolve_public_origin(url: str, resolver: Callable[..., list[tuple]]) -> tuple[str, tuple[str, ...]]:
    """Resolve once and return addresses callers must pin for the connection."""
    canonical = normalize_https_url(url)
    host = urlsplit(canonical).hostname
    try:
        results = resolver(host, 443, type=socket.SOCK_STREAM)
        addresses = [row[4][0] for row in results]
    except (OSError, TypeError, IndexError) as exc:
        raise WebsiteAnalysisError("dns_resolution_failed") from exc
    return canonical, validate_public_addresses(host or "", addresses)
