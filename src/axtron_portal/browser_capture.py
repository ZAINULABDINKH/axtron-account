"""Headless Playwright CLI network capture for the Axtron portal."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol, TypedDict

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from axtron_portal.config import (
    PortalAuthError,
    PortalConfig,
    PortalRequestError,
    is_same_origin,
    require_credentials,
    resolve_url,
)
from axtron_portal.http_client import is_login_redirect
from axtron_portal.session_store import (
    ensure_private_dir,
    redact_har_file,
    redact_mapping,
    redact_text,
    redact_url,
    sanitize_error_message,
    save_json_capture,
    scope_auth_file,
)

LOGGER = logging.getLogger(__name__)
STORAGE_STATE_FILENAME = "storage_state.json"
MAX_BODY_CHARS = 50_000
TEXT_MIME_PREFIXES = (
    "text/",
    "application/json",
    "application/javascript",
    "application/xml",
)

_LOGIN_EVAL_SCRIPT = """
async ({ username, password }) => {
    const body = new URLSearchParams({ uname: username, pword: password });
    const resp = await fetch("login.php", {
        method: "POST",
        headers: {
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"
        },
        body,
        credentials: "same-origin",
        redirect: "error",
    });
    if (!resp.ok) {
        return "http-error-" + resp.status;
    }
    return (await resp.text()).trim();
}
"""


class CaptureAction(TypedDict, total=False):
    """Typed schema for post-load capture actions."""

    type: str
    target: str
    selector: str
    value: str
    ms: int


class PlaywrightRequestLike(Protocol):
    """Minimal Playwright request interface used by capture listeners."""

    method: str
    url: str
    resource_type: str
    headers: dict[str, str]
    post_data: str | None
    failure: str | None


class PlaywrightResponseLike(Protocol):
    """Minimal Playwright response interface used by capture listeners."""

    url: str
    status: int
    headers: dict[str, str]
    request: PlaywrightRequestLike

    def text(self) -> str: ...


class PlaywrightRouteLike(Protocol):
    """Minimal Playwright route interface for same-origin filtering."""

    request: PlaywrightRequestLike

    def continue_(self) -> None: ...
    def abort(self, error_code: str | None = None) -> None: ...


class PlaywrightPageLike(Protocol):
    """Minimal Playwright page interface."""

    url: str

    def on(self, event: str, handler: Callable[..., None]) -> None: ...

    def goto(
        self, url: str, wait_until: str = ..., timeout: int = ...
    ) -> None: ...

    def click(self, selector: str, timeout: int = ...) -> None: ...

    def fill(
        self, selector: str, value: str, timeout: int = ...
    ) -> None: ...

    def wait_for_timeout(self, timeout: float) -> None: ...
    def content(self) -> str: ...
    def title(self) -> str: ...
    def evaluate(self, expression: str, arg: object = ...) -> object: ...


class PlaywrightContextLike(Protocol):
    """Minimal Playwright browser context interface."""

    def new_page(self) -> PlaywrightPageLike: ...

    def route(
        self, url: str, handler: Callable[[PlaywrightRouteLike], None]
    ) -> None: ...

    def storage_state(self, path: str) -> object: ...

    def close(self) -> None: ...


class PlaywrightBrowserLike(Protocol):
    """Minimal Playwright browser interface."""

    def new_context(self, **kwargs: object) -> PlaywrightContextLike: ...

    def close(self) -> None: ...


class PlaywrightChromiumLike(Protocol):
    """Minimal Playwright chromium launcher interface."""

    def launch(self, headless: bool = True) -> PlaywrightBrowserLike: ...


class PlaywrightLike(Protocol):
    """Minimal Playwright entry interface."""

    chromium: PlaywrightChromiumLike


PlaywrightFactory = Callable[[], AbstractContextManager[PlaywrightLike]]


@dataclass(frozen=True)
class CaptureOptions:
    """Configuration options for a Playwright capture run."""

    wait_ms: int = 2000
    record_har: bool = True
    headless: bool = True
    actions: tuple[CaptureAction, ...] = ()
    playwright_factory: PlaywrightFactory | None = None


@dataclass(frozen=True)
class CapturedExchange:
    """Immutable record of a captured browser HTTP request/response."""

    timestamp: str
    method: str
    url: str
    resource_type: str
    status: int | None
    request_headers: dict[str, str]
    post_data: str | None
    response_headers: dict[str, str]
    response_body: str | None = None
    failure: str | None = None


@dataclass(frozen=True)
class CaptureResult:
    """Summary of a headless Playwright capture session."""

    target_url: str
    final_url: str
    title: str
    authenticated: bool
    exchanges: tuple[CapturedExchange, ...]
    capture_json_path: Path
    har_path: Path | None = None


def _is_text_response(headers: Mapping[str, str]) -> bool:
    content_type = ""
    for key, value in headers.items():
        if key.lower() == "content-type":
            content_type = value.lower()
            break
    return any(
        content_type.startswith(prefix) or "json" in content_type
        for prefix in TEXT_MIME_PREFIXES
    )


def _extract_response_body(response: PlaywrightResponseLike) -> str | None:
    headers = dict(getattr(response, "headers", {}) or {})
    if not _is_text_response(headers):
        return None
    try:
        text = response.text()
    except PlaywrightError as exc:
        LOGGER.debug("Skipping unreadable response body: %s", exc)
        return None
    redacted = redact_text(text) or ""
    return (
        redacted[:MAX_BODY_CHARS]
        if len(redacted) > MAX_BODY_CHARS
        else redacted
    )


def _map_browser_login_error(token: str) -> PortalAuthError:
    mapping = {
        "error-user": "Invalid username reported by portal",
        "error-password": "Invalid password reported by portal",
        "error-ip": "Network/IP is not authorized for portal login",
    }
    safe_token = sanitize_error_message(token, max_len=64)
    return PortalAuthError(
        mapping.get(
            token, f"Unexpected portal login response: {safe_token}"
        )
    )


def _install_same_origin_route(
    context: PlaywrightContextLike, base_url: str
) -> None:
    if not hasattr(context, "route"):
        return

    def handle_route(route: PlaywrightRouteLike) -> None:
        if is_same_origin(base_url, route.request.url):
            route.continue_()
        else:
            route.abort("blockedbyclient")

    context.route("**/*", handle_route)


def _save_private_storage_state(
    context: PlaywrightContextLike, state_path: Path
) -> None:
    if state_path.is_symlink():
        raise PortalRequestError(f"Refusing symlink file: {state_path}")
    ensure_private_dir(state_path.parent)
    context.storage_state(path=str(state_path))
    if os.name == "posix" and state_path.exists():
        os.chmod(state_path, 0o600)


def _try_reuse_state(
    browser: PlaywrightBrowserLike, config: PortalConfig, state_path: Path
) -> bool:
    if not state_path.is_file() or state_path.is_symlink():
        return False
    timeout_ms = int(config.timeout_seconds * 1000)
    try:
        context = browser.new_context(storage_state=str(state_path))
    except (OSError, json.JSONDecodeError, PlaywrightError):
        return False

    try:
        _install_same_origin_route(context, config.base_url)
        page = context.new_page()
        page.goto(
            resolve_url(config.base_url, "/home.php"),
            wait_until="networkidle",
            timeout=timeout_ms,
        )
        if is_same_origin(config.base_url, page.url) and not is_login_redirect(
            page.content(), page.url
        ):
            _save_private_storage_state(context, state_path)
            return True
        return False
    except (OSError, PlaywrightError):
        return False
    finally:
        context.close()


def _authenticate_state(
    browser: PlaywrightBrowserLike, config: PortalConfig, state_path: Path
) -> None:
    """Authenticate in a non-HAR context so secrets never enter HAR files."""
    if _try_reuse_state(browser, config, state_path):
        return

    username, password = require_credentials(config)
    timeout_ms = int(config.timeout_seconds * 1000)
    ensure_private_dir(state_path.parent)

    context = browser.new_context()
    try:
        _install_same_origin_route(context, config.base_url)
        page = context.new_page()
        page.goto(
            resolve_url(config.base_url, "/index.php"),
            wait_until="domcontentloaded",
            timeout=timeout_ms,
        )
        if not is_same_origin(config.base_url, page.url):
            raise PortalAuthError(
                "Login page navigated outside portal origin"
            )

        token = str(
            page.evaluate(
                _LOGIN_EVAL_SCRIPT,
                {"username": username, "password": password},
            )
        ).strip()
        if token != "true":
            raise _map_browser_login_error(token)

        page.goto(
            resolve_url(config.base_url, "/home.php"),
            wait_until="networkidle",
            timeout=timeout_ms,
        )
        if not is_same_origin(config.base_url, page.url) or is_login_redirect(
            page.content(), page.url
        ):
            raise PortalAuthError(
                "Browser login succeeded but home.php redirected to login"
            )
        _save_private_storage_state(context, state_path)
    finally:
        context.close()


def _ensure_page_origin(page: PlaywrightPageLike, base_url: str) -> None:
    if not is_same_origin(base_url, page.url):
        raise PortalRequestError("Page navigated outside portal origin")


def _run_actions(
    page: PlaywrightPageLike,
    actions: Sequence[CaptureAction],
    base_url: str,
    timeout_ms: int,
) -> None:
    for action in actions:
        if not isinstance(action, Mapping):
            raise PortalRequestError("Each action entry must be a JSON object")
        _ensure_page_origin(page, base_url)
        kind = str(action.get("type", "")).lower()
        if kind == "goto":
            target = action.get("target")
            if not isinstance(target, str):
                raise PortalRequestError("goto action requires string target")
            page.goto(
                resolve_url(base_url, target),
                wait_until="networkidle",
                timeout=timeout_ms,
            )
        elif kind == "click":
            selector = action.get("selector")
            if not isinstance(selector, str):
                raise PortalRequestError("click requires string selector")
            page.click(selector, timeout=timeout_ms)
        elif kind == "fill":
            selector, value = action.get("selector"), action.get("value")
            if not isinstance(selector, str) or not isinstance(value, str):
                raise PortalRequestError("fill requires string selector/value")
            page.fill(selector, value, timeout=timeout_ms)
        elif kind == "wait":
            ms_raw = action.get("ms", 1000)
            if not isinstance(ms_raw, int) or isinstance(ms_raw, bool):
                raise PortalRequestError("wait action ms must be an integer")
            if ms_raw < 0:
                raise PortalRequestError("wait action ms must be non-negative")
            page.wait_for_timeout(ms_raw)
        else:
            raise PortalRequestError(f"Unsupported capture action: {kind}")
        _ensure_page_origin(page, base_url)


def _attach_capture_listeners(
    page: PlaywrightPageLike, exchanges: list[CapturedExchange]
) -> None:
    def on_response(response: PlaywrightResponseLike) -> None:
        req = response.request
        exchanges.append(
            CapturedExchange(
                timestamp=datetime.now(timezone.utc).isoformat(),
                method=req.method,
                url=redact_url(response.url),
                resource_type=req.resource_type,
                status=response.status,
                request_headers=redact_mapping(dict(req.headers)),
                post_data=redact_text(req.post_data),
                response_headers=redact_mapping(dict(response.headers)),
                response_body=_extract_response_body(response),
            )
        )

    def on_failed(req: PlaywrightRequestLike) -> None:
        exchanges.append(
            CapturedExchange(
                timestamp=datetime.now(timezone.utc).isoformat(),
                method=req.method,
                url=redact_url(req.url),
                resource_type=req.resource_type,
                status=None,
                request_headers=redact_mapping(dict(req.headers)),
                post_data=redact_text(req.post_data),
                response_headers={},
                failure=sanitize_error_message(str(req.failure)),
            )
        )

    page.on("response", on_response)
    page.on("requestfailed", on_failed)


def _run_capture_context(
    browser: PlaywrightBrowserLike,
    config: PortalConfig,
    target_url: str,
    state_path: Path,
    har_path: Path | None,
    opts: CaptureOptions,
) -> tuple[str, str, bool, list[CapturedExchange]]:
    timeout_ms = int(config.timeout_seconds * 1000)
    exchanges: list[CapturedExchange] = []
    context_kwargs: dict[str, object] = {"storage_state": str(state_path)}
    if har_path is not None:
        context_kwargs["record_har_path"] = str(har_path)

    context = browser.new_context(**context_kwargs)
    try:
        _install_same_origin_route(context, config.base_url)
        page = context.new_page()
        _attach_capture_listeners(page, exchanges)
        page.goto(target_url, wait_until="networkidle", timeout=timeout_ms)
        _ensure_page_origin(page, config.base_url)
        if opts.actions:
            _run_actions(page, opts.actions, config.base_url, timeout_ms)
        if opts.wait_ms > 0:
            page.wait_for_timeout(opts.wait_ms)
        final_url = page.url
        title = page.title()
        authenticated = is_same_origin(
            config.base_url, final_url
        ) and not is_login_redirect(page.content(), final_url)
    finally:
        context.close()

    if har_path is not None:
        redact_har_file(har_path)
    return final_url, title, authenticated, exchanges


def _execute_browser_capture(
    factory: PlaywrightFactory,
    config: PortalConfig,
    target_url: str,
    state_path: Path,
    har_path: Path | None,
    opts: CaptureOptions,
) -> tuple[str, str, bool, list[CapturedExchange]]:
    try:
        with factory() as pw:
            browser = pw.chromium.launch(headless=opts.headless)
            try:
                _authenticate_state(browser, config, state_path)
                return _run_capture_context(
                    browser, config, target_url, state_path, har_path, opts
                )
            finally:
                browser.close()
    except PortalAuthError:
        if har_path is not None:
            har_path.unlink(missing_ok=True)
        raise
    except (OSError, json.JSONDecodeError, PlaywrightError) as exc:
        if har_path is not None:
            har_path.unlink(missing_ok=True)
        msg = sanitize_error_message(str(exc))
        raise PortalRequestError(f"Playwright capture failed: {msg}") from exc


def capture_network(
    config: PortalConfig,
    target_path: str = "/home.php",
    options: CaptureOptions | None = None,
) -> CaptureResult:
    """Capture network exchanges from the portal via headless Playwright."""
    opts = options or CaptureOptions()
    if opts.wait_ms < 0:
        raise PortalRequestError("wait_ms must be non-negative")

    target_url = resolve_url(config.base_url, target_path)
    state_path = scope_auth_file(
        config.auth_dir,
        config.base_url,
        config.username,
        STORAGE_STATE_FILENAME,
    )
    ensure_private_dir(config.capture_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    json_path = config.capture_dir / f"capture_{stamp}.json"
    har_path = (
        (config.capture_dir / f"capture_{stamp}.har")
        if opts.record_har
        else None
    )
    factory = opts.playwright_factory or sync_playwright
    final_url, title, authenticated, exchanges = _execute_browser_capture(
        factory, config, target_url, state_path, har_path, opts
    )
    save_json_capture([asdict(item) for item in exchanges], json_path)
    return CaptureResult(
        target_url=target_url,
        final_url=final_url,
        title=title,
        authenticated=authenticated,
        exchanges=tuple(exchanges),
        capture_json_path=json_path,
        har_path=har_path,
    )
