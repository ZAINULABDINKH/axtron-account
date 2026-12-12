"""Tests for session persistence, redaction, and HAR scrubbing."""

import json
import time
from pathlib import Path

import requests

from axtron_portal.session_store import (
    REDACTED,
    apply_cookies,
    redact_har_file,
    redact_json_value,
    redact_mapping,
    redact_text,
    redact_url,
    sanitize_error_message,
    save_cookies,
    save_json_capture,
    scope_auth_file,
)


def test_redact_mapping_and_json_value_mask_sensitive_fields() -> None:
    masked = redact_mapping(
        {
            "User-Agent": "cli",
            "Cookie": "PHPSESSID=abc",
            "Authorization": "Bearer xyz",
            "X-API-Key": "secret-api-key",
            "X-Session-Id": "sess-999",
            "X-CSRF-Token": "tok-1",
            "pword": "my-secret",
            "user_password": "another-secret",
            "uname": "zain",
        }
    )
    assert masked["User-Agent"] == "cli"
    assert masked["uname"] == "zain"
    assert masked["Cookie"] == REDACTED
    assert masked["Authorization"] == REDACTED
    assert masked["X-API-Key"] == REDACTED
    assert masked["X-Session-Id"] == REDACTED
    assert masked["X-CSRF-Token"] == REDACTED
    assert masked["pword"] == REDACTED
    assert masked["user_password"] == REDACTED

    nested = redact_json_value(
        {"uname": "zain", "nested": [{"api_key": "k123", "ok": 1}]}
    )
    assert nested == {
        "uname": "zain",
        "nested": [{"api_key": REDACTED, "ok": 1}],
    }


def test_redact_text_handles_json_single_quotes_and_escaped_quotes() -> None:
    form_masked = redact_text("uname=zain&pword=Secret123%21&remember=1")
    assert "Secret123" not in (form_masked or "")
    assert "uname=zain" in (form_masked or "")

    json_masked = redact_text(
        '{"uname": "zain", "password": "a\\"b", "access_token": "jwt-xyz-9"}'
    )
    assert json_masked is not None
    assert "a\\" not in json_masked
    assert "jwt-xyz-9" not in json_masked
    assert '"uname": "zain"' in json_masked

    sq_masked = redact_text("{'uname': 'zain', 'pword': 'sec\\'ret'}")
    assert "sec" not in (sq_masked or "")
    assert "zain" in (sq_masked or "")


def test_redact_url_and_sanitize_error_message() -> None:
    url = "https://u:p@awt.solexp4.com/api?token=abc123&page=2"
    cleaned = redact_url(url)
    assert "u:p@" not in cleaned
    assert "abc123" not in cleaned
    assert "page=2" in cleaned

    err = sanitize_error_message(f"Failed calling {url}\x1b[31m")
    assert "abc123" not in err
    assert "\x1b" not in err


def test_redact_har_file_scrubs_cookies_headers_query_and_postdata(
    tmp_path: Path,
) -> None:
    har_path = tmp_path / "cap.har"
    raw_har = {
        "log": {
            "entries": [
                {
                    "request": {
                        "url": "https://awt.solexp4.com/x?token=sec",
                        "headers": [
                            {"name": "Cookie", "value": "PHPSESSID=123"},
                            {"name": "Accept", "value": "*/*"},
                        ],
                        "cookies": [{"name": "sid", "value": "123"}],
                        "queryString": [{"name": "token", "value": "sec"}],
                        "postData": {
                            "text": '{"password": "pw"}',
                            "params": [{"name": "pword", "value": "pw"}],
                        },
                    },
                    "response": {
                        "redirectURL": "https://awt.solexp4.com/r?token=sec2",
                        "headers": [{"name": "Set-Cookie", "value": "a=b"}],
                        "cookies": [{"name": "sid", "value": "123"}],
                        "content": {"text": '{"api_key": "secret_k"}'},
                    },
                }
            ]
        }
    }
    har_path.write_text(json.dumps(raw_har), encoding="utf-8")
    redact_har_file(har_path)

    scrubbed = json.loads(har_path.read_text(encoding="utf-8"))
    entry = scrubbed["log"]["entries"][0]
    assert "sec" not in entry["request"]["url"]
    assert entry["request"]["headers"][0]["value"] == REDACTED
    assert entry["request"]["cookies"][0]["value"] == REDACTED
    assert entry["request"]["queryString"][0]["value"] == REDACTED
    assert "pw" not in entry["request"]["postData"]["text"]
    assert entry["request"]["postData"]["params"][0]["value"] == REDACTED
    assert entry["response"]["headers"][0]["value"] == REDACTED
    assert entry["response"]["cookies"][0]["value"] == REDACTED
    assert "sec2" not in entry["response"]["redirectURL"]
    assert "secret_k" not in entry["response"]["content"]["text"]


def test_save_and_apply_cookies_handles_expiry_host_and_corrupt_json(
    tmp_path: Path,
) -> None:
    cookie_file = scope_auth_file(
        tmp_path / ".auth", "https://awt.solexp4.com", "alice", "cookies.json"
    )
    session = requests.Session()
    session.cookies.set(
        "PHPSESSID",
        "sess-123",
        domain="awt.solexp4.com",
        path="/",
        expires=int(time.time()) + 3600,
    )
    session.cookies.set(
        "EXPIRED",
        "old",
        domain="awt.solexp4.com",
        path="/",
        expires=int(time.time()) - 10,
    )
    save_cookies(session.cookies, cookie_file)

    new_session = requests.Session()
    assert apply_cookies(new_session, cookie_file, "awt.solexp4.com") is True
    assert new_session.cookies.get("PHPSESSID") == "sess-123"
    assert new_session.cookies.get("EXPIRED") is None

    other_host = requests.Session()
    assert apply_cookies(other_host, cookie_file, "other.example.com") is False

    bad_file = tmp_path / "bad.json"
    bad_file.write_text("{not-json", encoding="utf-8")
    assert apply_cookies(other_host, bad_file) is False

    empty_obj_file = tmp_path / "empty_obj.json"
    empty_obj_file.write_text("[{}]", encoding="utf-8")
    assert apply_cookies(other_host, empty_obj_file) is False
    assert apply_cookies(other_host, tmp_path / "missing.json") is False


def test_save_json_capture_writes_pretty_json(tmp_path: Path) -> None:
    out = tmp_path / "captures" / "test.json"
    written = save_json_capture([{"method": "GET", "status": 200}], out)
    assert written == out
    assert json.loads(out.read_text(encoding="utf-8")) == [
        {"method": "GET", "status": 200}
    ]
