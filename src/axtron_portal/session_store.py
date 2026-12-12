"""Local session persistence, secret redaction, and HAR scrubbing."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import requests
from requests.cookies import RequestsCookieJar, create_cookie

from axtron_portal.config import PortalRequestError

REDACTED = "***REDACTED***"
_SENSITIVE_MARKERS = (
    "pword",
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "api_key",
    "api-key",
    "apikey",
    "authorization",
    "bearer",
    "cookie",
    "phpsessid",
    "session_id",
    "session-id",
    "sessionid",
    "csrf",
    "xsrf",
)
_EXACT_SENSITIVE_KEYS = frozenset({"pass", "auth"})

_KEY_GROUP = (
    r"[a-zA-Z0-9_.-]*(?:pword|password|passwd|pwd|secret|token|"
    r"api_key|api-key|apikey|authorization|bearer|cookie|phpsessid|"
    r"session_id|session-id|sessionid|csrf|xsrf)"
    r"[a-zA-Z0-9_.-]*|pass"
)
_FORM_SECRET_RE = re.compile(
    rf"(?i)(^|[&\s?])({_KEY_GROUP})=([^&\s]*)"
)
_DQ_JSON_RE = re.compile(
    rf'(?i)"({_KEY_GROUP})"\s*:\s*"((?:\\.|[^"\\])*)"'
)
_SQ_JSON_RE = re.compile(
    rf"(?i)'({_KEY_GROUP})'\s*:\s*'((?:\\.|[^'\\])*)'"
)
_EMBEDDED_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)


def is_sensitive_key(key: str) -> bool:
    """Return True if a header, field, or query key looks sensitive."""
    lowered = key.strip().lower()
    if lowered in _EXACT_SENSITIVE_KEYS:
        return True
    return any(marker in lowered for marker in _SENSITIVE_MARKERS)


def redact_json_value(value: Any) -> Any:
    """Recursively mask sensitive keys inside JSON-compatible structures."""
    if isinstance(value, Mapping):
        return {
            k: (REDACTED if is_sensitive_key(str(k)) else redact_json_value(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_json_value(item) for item in value]
    if isinstance(value, tuple):
        return [redact_json_value(item) for item in value]
    if isinstance(value, str):
        return _redact_string_patterns(value)
    return value


def _redact_string_patterns(text: str) -> str:
    masked = _FORM_SECRET_RE.sub(rf"\1\2={REDACTED}", text)
    masked = _DQ_JSON_RE.sub(rf'"\1": "{REDACTED}"', masked)
    return _SQ_JSON_RE.sub(rf"'\1': '{REDACTED}'", masked)


def redact_mapping(data: Mapping[str, str] | None) -> dict[str, str]:
    """Return a copy of mapping with sensitive keys and values masked."""
    if not data:
        return {}
    result: dict[str, str] = {}
    for key, value in data.items():
        if is_sensitive_key(key):
            result[key] = REDACTED
        else:
            result[key] = redact_text(value) or ""
    return result


def redact_text(text: str | None) -> str | None:
    """Mask credential fields inside JSON, form payloads, or free text."""
    if text is None:
        return None
    stripped = text.strip()
    if stripped.startswith(("{", "[")):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, (dict, list)):
                return json.dumps(redact_json_value(parsed))
        except json.JSONDecodeError:
            pass
    return _redact_string_patterns(text)


def redact_url(url: str) -> str:
    """Strip URL userinfo and redact sensitive query parameter values."""
    parsed = urlparse(url)
    netloc = (
        parsed.netloc.split("@", 1)[-1]
        if "@" in parsed.netloc
        else parsed.netloc
    )
    if not parsed.query:
        return urlunparse(parsed._replace(netloc=netloc))
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    redacted_pairs = [
        (k, REDACTED if is_sensitive_key(k) else v) for k, v in pairs
    ]
    new_query = urlencode(redacted_pairs)
    return urlunparse(parsed._replace(netloc=netloc, query=new_query))


def sanitize_error_message(message: str, max_len: int = 240) -> str:
    """Redact URL credentials/queries and bound length in error strings."""
    cleaned = _EMBEDDED_URL_RE.sub(lambda m: redact_url(m.group(0)), message)
    cleaned = _redact_string_patterns(cleaned)
    cleaned = "".join(
        ch
        for ch in cleaned
        if ch in ("\n", "\t") or 32 <= ord(ch) <= 126 or ord(ch) >= 160
    ).strip()
    if len(cleaned) > max_len:
        return f"{cleaned[:max_len]}..."
    return cleaned


def scope_auth_file(
    auth_dir: Path, base_url: str, username: str, filename: str
) -> Path:
    """Return an auth cache path scoped by portal origin and username."""
    raw = f"{base_url.lower()}|{username.strip()}".encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()[:12]
    return auth_dir / f"{digest}_{filename}"


def ensure_private_dir(directory: Path) -> Path:
    """Create directory safely for local session/capture artifacts."""
    if directory.is_symlink():
        raise PortalRequestError(f"Refusing symlink directory: {directory}")
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(directory, 0o700)
    return directory


def write_private_text(path: Path, content: str) -> Path:
    """Atomically write text to a private non-symlink file."""
    if path.is_symlink():
        raise PortalRequestError(f"Refusing symlink file: {path}")
    ensure_private_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return path


def save_cookies(cookies: RequestsCookieJar, path: Path) -> Path:
    """Serialize RequestsCookieJar entries to a private JSON file."""
    serialized = [
        {
            "name": cookie.name,
            "value": cookie.value,
            "domain": cookie.domain,
            "path": cookie.path,
            "secure": cookie.secure,
            "expires": cookie.expires,
        }
        for cookie in cookies
    ]
    return write_private_text(path, json.dumps(serialized, indent=2))


def _cookie_host_matches(
    cookie_domain: str, expected_host: str | None
) -> bool:
    if not expected_host:
        return True
    cleaned = cookie_domain.lstrip(".").lower()
    host = expected_host.split(":", 1)[0].lower()
    return not cleaned or host == cleaned or host.endswith(f".{cleaned}")


def apply_cookies(
    session: requests.Session,
    path: Path,
    expected_host: str | None = None,
) -> bool:
    """Load non-expired matching cookies into session; True if applied."""
    if not path.is_file() or path.is_symlink():
        return False
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(raw, list):
        return False

    now = time.time()
    applied = 0
    for entry in raw:
        if not isinstance(entry, Mapping):
            continue
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        expires = entry.get("expires")
        if (
            isinstance(expires, (int, float))
            and not isinstance(expires, bool)
            and expires <= now
        ):
            continue
        domain = str(entry.get("domain") or "")
        if not _cookie_host_matches(domain, expected_host):
            continue
        cookie_path = str(entry.get("path") or "/")
        cookie = create_cookie(
            name=name,
            value=str(entry.get("value") or ""),
            domain=domain,
            path=cookie_path,
            secure=bool(entry.get("secure", False)),
            expires=expires,
        )
        session.cookies.set_cookie(cookie)
        applied += 1
    return applied > 0


def save_json_capture(
    records: Sequence[Mapping[str, Any]], out_path: Path
) -> Path:
    """Write captured network exchange records as formatted JSON."""
    return write_private_text(out_path, json.dumps(list(records), indent=2))


def _redact_har_nv_list(
    items: Any, *, force_all: bool = False
) -> None:
    if not isinstance(items, list):
        return
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if force_all or is_sensitive_key(name):
            item["value"] = REDACTED
        elif isinstance(item.get("value"), str):
            item["value"] = redact_text(item["value"])


def _redact_har_entry(entry: dict[str, Any]) -> None:
    req = entry.get("request")
    if isinstance(req, dict):
        if isinstance(req.get("url"), str):
            req["url"] = redact_url(req["url"])
        _redact_har_nv_list(req.get("headers"))
        _redact_har_nv_list(req.get("cookies"), force_all=True)
        _redact_har_nv_list(req.get("queryString"))
        post_data = req.get("postData")
        if isinstance(post_data, dict):
            if isinstance(post_data.get("text"), str):
                post_data["text"] = redact_text(post_data["text"])
            _redact_har_nv_list(post_data.get("params"))
    resp = entry.get("response")
    if isinstance(resp, dict):
        if isinstance(resp.get("redirectURL"), str) and resp["redirectURL"]:
            resp["redirectURL"] = redact_url(resp["redirectURL"])
        _redact_har_nv_list(resp.get("headers"))
        _redact_har_nv_list(resp.get("cookies"), force_all=True)
        content = resp.get("content")
        if isinstance(content, dict) and isinstance(content.get("text"), str):
            content["text"] = redact_text(content["text"])


def redact_har_file(har_path: Path) -> Path:
    """Scrub sensitive headers, cookies, URL queries, and bodies from a HAR."""
    if not har_path.is_file():
        return har_path
    data = json.loads(har_path.read_text(encoding="utf-8"))
    entries = data.get("log", {}).get("entries", [])
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict):
                _redact_har_entry(entry)
    return write_private_text(har_path, json.dumps(data, indent=2))
