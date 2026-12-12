"""Lightweight HTTP CLI client for the Axtron portal."""

from __future__ import annotations

import re
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

from axtron_portal.config import (
    PortalAuthError,
    PortalConfig,
    PortalRequestError,
    require_credentials,
    resolve_url,
)
from axtron_portal.session_store import (
    apply_cookies,
    redact_json_value,
    redact_mapping,
    redact_text,
    redact_url,
    sanitize_error_message,
    save_cookies,
    save_json_capture,
    scope_auth_file,
)

COOKIES_FILENAME = "cookies.json"
MAX_CAPTURE_BODY_CHARS = 50_000
ALLOWED_HTTP_METHODS = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
)
MAX_REDIRECTS = 5
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})

_JS_REDIRECT_RE = re.compile(
    r"""location\.href\s*=\s*['"]index\.php['"]""",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class HttpRequestOptions:
    """Optional parameters for a portal HTTP request."""

    params: Mapping[str, str] | None = None
    data: Mapping[str, str] | None = None
    json_body: Any = None
    save_capture: bool = False


@dataclass(frozen=True)
class HttpResponseSummary:
    """Immutable summary of an HTTP portal call."""

    method: str
    url: str
    status_code: int
    headers: Mapping[str, str]
    body: str
    reauthenticated: bool
    redirected_to_login: bool
    capture_path: Path | None = None


def is_login_redirect(html: str, url: str = "") -> bool:
    """Return True when response points to index.php or displays login UI."""
    if url:
        path = urlparse(url).path.rstrip("/")
        if path.endswith("/index.php") or path == "index.php":
            return True
    if not html:
        return False
    if _JS_REDIRECT_RE.search(html):
        return True
    return (
        'id="form_login"' in html
        or "id='form_login'" in html
        or "<title>Welcome| Login</title>" in html
    )


def _map_login_error(response_text: str, status_code: int) -> PortalAuthError:
    status_token = response_text.strip()
    error_map = {
        "error-user": "Invalid username reported by portal",
        "error-password": "Invalid password reported by portal",
        "error-ip": "Network/IP is not authorized for portal login",
    }
    message = error_map.get(
        status_token,
        f"Unexpected login response from portal (HTTP {status_code})",
    )
    return PortalAuthError(message)


def _send_with_safe_redirects(
    session: requests.Session,
    config: PortalConfig,
    method: str,
    url: str,
    *,
    params: Mapping[str, str] | None = None,
    data: Mapping[str, str] | None = None,
    json_body: Any = None,
) -> requests.Response:
    current_method = method
    current_url = resolve_url(config.base_url, url)
    current_params = params
    current_data = data
    current_json = json_body

    for _ in range(MAX_REDIRECTS + 1):
        try:
            resp = session.request(
                current_method,
                current_url,
                params=current_params,
                data=current_data,
                json=current_json,
                timeout=config.timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            msg = sanitize_error_message(str(exc))
            raise PortalRequestError(f"HTTP request failed: {msg}") from exc

        if resp.status_code not in _REDIRECT_CODES:
            return resp
        location = resp.headers.get("Location", "").strip()
        if not location:
            return resp

        next_raw = urljoin(current_url, location)
        current_url = resolve_url(config.base_url, next_raw)
        current_params = None
        if resp.status_code in {301, 302, 303} and current_method == "POST":
            current_method = "GET"
            current_data = None
            current_json = None

    raise PortalRequestError("Exceeded maximum safe redirects")


def login_http(
    config: PortalConfig,
    session: requests.Session | None = None,
) -> requests.Session:
    """Authenticate against login.php and persist scoped session cookies."""
    username, password = require_credentials(config)
    active_session = session if session is not None else requests.Session()
    cookie_path = scope_auth_file(
        config.auth_dir, config.base_url, username, COOKIES_FILENAME
    )
    try:
        _send_with_safe_redirects(active_session, config, "GET", "/index.php")
        login_resp = _send_with_safe_redirects(
            active_session,
            config,
            "POST",
            "/login.php",
            data={"uname": username, "pword": password},
        )
        if login_resp.status_code >= 400 or login_resp.text.strip() != "true":
            raise _map_login_error(login_resp.text, login_resp.status_code)

        verify_resp = _send_with_safe_redirects(
            active_session, config, "GET", "/home.php"
        )
        if verify_resp.status_code >= 400 or is_login_redirect(
            verify_resp.text, verify_resp.url
        ):
            raise PortalAuthError(
                "Login succeeded but home.php failed or redirected to login"
            )
        save_cookies(active_session.cookies, cookie_path)
    except Exception:
        if session is None:
            active_session.close()
        raise
    return active_session


def _build_capture_record(
    method: str,
    url: str,
    status_code: int,
    headers: Mapping[str, str],
    body: str,
    options: HttpRequestOptions,
) -> dict[str, Any]:
    redacted_body = redact_text(body) or ""
    if len(redacted_body) > MAX_CAPTURE_BODY_CHARS:
        redacted_body = redacted_body[:MAX_CAPTURE_BODY_CHARS]
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "method": method,
        "url": redact_url(url),
        "request_data": (
            redact_mapping(options.data) if options.data else None
        ),
        "request_json": (
            redact_json_value(options.json_body)
            if options.json_body is not None
            else None
        ),
        "status_code": status_code,
        "response_headers": redact_mapping(dict(headers)),
        "response_body": redacted_body,
    }


def _save_http_capture(
    config: PortalConfig,
    method: str,
    resp: requests.Response,
    opts: HttpRequestOptions,
) -> Path | None:
    if not opts.save_capture:
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    capture_path = config.capture_dir / f"http_{stamp}.json"
    record = _build_capture_record(
        method, resp.url, resp.status_code, dict(resp.headers), resp.text, opts
    )
    return save_json_capture([record], capture_path)


def _validate_method(method: str) -> str:
    normalized = method.strip().upper()
    if normalized not in ALLOWED_HTTP_METHODS:
        raise PortalRequestError(f"Unsupported HTTP method: {method}")
    return normalized


def request_http(
    config: PortalConfig,
    method: str,
    path_or_url: str,
    options: HttpRequestOptions | None = None,
    session: requests.Session | None = None,
) -> HttpResponseSummary:
    """Send an authenticated HTTP request, refreshing cookies if expired."""
    opts = options or HttpRequestOptions()
    normalized_method = _validate_method(method)
    target_url = resolve_url(config.base_url, path_or_url)
    expected_host = urlparse(config.base_url).netloc
    cookie_path = scope_auth_file(
        config.auth_dir, config.base_url, config.username, COOKIES_FILENAME
    )
    cm = nullcontext(session) if session is not None else requests.Session()
    with cm as active_session:
        reauthenticated = False
        if len(active_session.cookies) == 0 and not apply_cookies(
            active_session, cookie_path, expected_host=expected_host
        ):
            login_http(config, session=active_session)
            reauthenticated = True

        resp = _send_with_safe_redirects(
            active_session, config, normalized_method, target_url,
            params=opts.params, data=opts.data, json_body=opts.json_body,
        )
        if is_login_redirect(resp.text, resp.url) and not reauthenticated:
            login_http(config, session=active_session)
            reauthenticated = True
            resp = _send_with_safe_redirects(
                active_session, config, normalized_method, target_url,
                params=opts.params, data=opts.data, json_body=opts.json_body,
            )

        login_redirected = is_login_redirect(resp.text, resp.url)
        if not login_redirected and resp.status_code < 400:
            save_cookies(active_session.cookies, cookie_path)

    capture_path = _save_http_capture(config, normalized_method, resp, opts)
    return HttpResponseSummary(
        method=normalized_method,
        url=resp.url,
        status_code=resp.status_code,
        headers=dict(resp.headers),
        body=resp.text,
        reauthenticated=reauthenticated,
        redirected_to_login=login_redirected,
        capture_path=capture_path,
    )
