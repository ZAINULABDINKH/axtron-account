"""Command-line entrypoint for Axtron portal access and network capture."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from axtron_portal import __version__
from axtron_portal.browser_capture import (
    CaptureAction,
    CaptureOptions,
    capture_network,
)
from axtron_portal.config import (
    PortalConfig,
    PortalError,
    PortalRequestError,
    load_config,
)
from axtron_portal.http_client import (
    COOKIES_FILENAME,
    HttpRequestOptions,
    login_http,
    request_http,
)
from axtron_portal.session_store import (
    redact_url,
    sanitize_error_message,
    scope_auth_file,
)

BODY_PREVIEW_CHARS = 1200


def parse_key_value_pairs(items: Sequence[str]) -> dict[str, str]:
    """Parse KEY=VALUE CLI arguments into a dictionary."""
    result: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"Expected KEY=VALUE format, got: {item}")
        key, value = item.split("=", 1)
        if not key:
            raise ValueError(f"Empty key in pair: {item}")
        result[key] = value
    return result


def _load_actions(actions_path: str | None) -> tuple[CaptureAction, ...]:
    if not actions_path:
        return ()
    raw = json.loads(Path(actions_path).read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(
            "Actions JSON file must contain a list of action objects"
        )
    actions: list[CaptureAction] = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict) or not isinstance(
            entry.get("type"), str
        ):
            raise ValueError(
                f"Invalid action object at index {idx}; expected 'type' field"
            )
        actions.append(entry)  # type: ignore[arg-type]
    return tuple(actions)


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="axtron-portal",
        description="Lightweight CLI access and network capture for Axtron.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Path to .env file (defaults to .env in current directory)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser(
        "login", help="Authenticate via HTTP and save local session cookies"
    )

    check_p = sub.add_parser(
        "check", help="Check whether portal page loads authenticated"
    )
    check_p.add_argument(
        "--path", default="/home.php", help="Portal path to verify"
    )

    fetch_p = sub.add_parser(
        "fetch", help="Send an authenticated HTTP request via CLI"
    )
    fetch_p.add_argument("path", help="Relative portal path or portal URL")
    fetch_p.add_argument(
        "--method", default="GET", help="HTTP method (default: GET)"
    )
    fetch_p.add_argument(
        "--param", action="append", default=[], help="Query param KEY=VALUE"
    )
    fetch_p.add_argument(
        "--data", action="append", default=[], help="Form field KEY=VALUE"
    )
    fetch_p.add_argument(
        "--json", dest="json_str", default=None, help="JSON body string"
    )
    fetch_p.add_argument(
        "--save", action="store_true", help="Save capture log to captures/"
    )
    fetch_p.add_argument(
        "--full", action="store_true", help="Print full response body"
    )

    cap_p = sub.add_parser(
        "capture", help="Headless Playwright network & HAR capture"
    )
    cap_p.add_argument(
        "--path", default="/home.php", help="Portal path to open"
    )
    cap_p.add_argument(
        "--wait-ms", type=int, default=2000, help="Wait in ms after load"
    )
    cap_p.add_argument(
        "--no-har", action="store_true", help="Skip saving .har file"
    )
    cap_p.add_argument(
        "--headed", action="store_true", help="Run visible browser window"
    )
    cap_p.add_argument(
        "--actions", default=None, help="JSON file of post-load actions"
    )

    return parser


def _cmd_login(config: PortalConfig) -> int:
    session = login_http(config)
    session.close()
    cookie_path = scope_auth_file(
        config.auth_dir, config.base_url, config.username, COOKIES_FILENAME
    )
    print(f"OK: Authenticated and saved cookies in {cookie_path}")
    return 0


def _cmd_check(config: PortalConfig, args: argparse.Namespace) -> int:
    summary = request_http(config, "GET", args.path)
    state = (
        "LOGIN_REQUIRED" if summary.redirected_to_login else "AUTHENTICATED"
    )
    safe_url = redact_url(summary.url)
    print(
        f"{state}: HTTP {summary.status_code} {safe_url} "
        f"(reauthenticated={summary.reauthenticated})"
    )
    return 1 if summary.redirected_to_login else 0


def _cmd_fetch(config: PortalConfig, args: argparse.Namespace) -> int:
    if args.data and args.json_str is not None:
        raise PortalRequestError(
            "Use either --data or --json, not both together"
        )
    params = parse_key_value_pairs(args.param) if args.param else None
    data = parse_key_value_pairs(args.data) if args.data else None
    json_body = (
        json.loads(args.json_str) if args.json_str is not None else None
    )
    opts = HttpRequestOptions(
        params=params,
        data=data,
        json_body=json_body,
        save_capture=args.save,
    )
    summary = request_http(config, args.method, args.path, options=opts)
    safe_url = redact_url(summary.url)
    print(
        f"HTTP {summary.status_code} {safe_url} "
        f"(login_redirect={summary.redirected_to_login})"
    )
    if summary.capture_path:
        print(f"Capture saved: {summary.capture_path}")
    body = summary.body if args.full else summary.body[:BODY_PREVIEW_CHARS]
    print(sanitize_error_message(body, max_len=len(body) + 1))
    return 0


def _cmd_capture(config: PortalConfig, args: argparse.Namespace) -> int:
    if args.wait_ms < 0:
        raise ValueError("--wait-ms must be non-negative")
    actions = _load_actions(args.actions)
    opts = CaptureOptions(
        wait_ms=args.wait_ms,
        record_har=not args.no_har,
        headless=not args.headed,
        actions=actions,
    )
    result = capture_network(config, args.path, options=opts)
    safe_title = sanitize_error_message(result.title, max_len=120)
    print(
        f"Captured {len(result.exchanges)} requests | "
        f"authenticated={result.authenticated} | title={safe_title!r}"
    )
    print(f"JSON: {result.capture_json_path}")
    if result.har_path:
        print(f"HAR:  {result.har_path}")
    for ex in result.exchanges:
        if ex.resource_type in {"document", "xhr", "fetch"} or ex.failure:
            status_label = (
                ex.status
                if ex.status is not None
                else f"FAILED:{ex.failure}"
            )
            safe_ex_url = sanitize_error_message(ex.url, max_len=240)
            print(
                f"  [{ex.resource_type}] {ex.method} "
                f"{status_label} {safe_ex_url}"
            )
    return 0 if result.authenticated else 1


def main(argv: Sequence[str] | None = None) -> int:
    """Run CLI command and return exit status."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        env_path = Path(args.env_file) if args.env_file else None
        config = load_config(env_path=env_path)
        if args.command == "login":
            return _cmd_login(config)
        if args.command == "check":
            return _cmd_check(config, args)
        if args.command == "fetch":
            return _cmd_fetch(config, args)
        return _cmd_capture(config, args)
    except (PortalError, OSError, ValueError) as exc:
        safe_err = sanitize_error_message(str(exc))
        print(f"ERROR: {safe_err}", file=sys.stderr)
        return 1
