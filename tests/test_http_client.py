"""Tests for lightweight HTTP CLI client."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from axtron_portal.config import (
    PortalAuthError,
    PortalConfig,
    PortalRequestError,
)
from axtron_portal.http_client import (
    COOKIES_FILENAME,
    HttpRequestOptions,
    is_login_redirect,
    login_http,
    request_http,
)
from axtron_portal.session_store import save_cookies, scope_auth_file


def _make_response(
    text: str,
    status_code: int = 200,
    url: str = "https://awt.solexp4.com/home.php",
    headers: dict[str, str] | None = None,
) -> Mock:
    resp = Mock(spec=requests.Response)
    resp.text = text
    resp.status_code = status_code
    resp.url = url
    resp.headers = headers or {"Content-Type": "text/html; charset=UTF-8"}
    return resp


def _make_config(tmp_path: Path) -> PortalConfig:
    return PortalConfig(
        base_url="https://awt.solexp4.com",
        username="alice",
        password="secret-password",
        timeout_seconds=10.0,
        auth_dir=tmp_path / ".auth",
        capture_dir=tmp_path / "captures",
    )


def test_is_login_redirect_detects_script_form_and_url() -> None:
    assert is_login_redirect("<script>location.href='index.php'</script>")
    assert is_login_redirect('<form id="form_login">')
    assert is_login_redirect("<form id='form_login'>")
    assert is_login_redirect(
        "<html></html>", "https://awt.solexp4.com/index.php"
    )
    assert not is_login_redirect("<!DOCTYPE html><title>Home</title>")


def test_login_http_posts_uname_pword_without_open_redirects(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path)
    session = Mock(spec=requests.Session)
    session.cookies = requests.cookies.RequestsCookieJar()
    session.cookies.set(
        "PHPSESSID", "valid-session", domain="awt.solexp4.com"
    )
    session.request.side_effect = [
        _make_response(
            "<title>Welcome| Login</title>",
            url="https://awt.solexp4.com/index.php",
        ),
        _make_response("true", url="https://awt.solexp4.com/login.php"),
        _make_response("<!DOCTYPE html><title>Home</title><div>Ok</div>"),
    ]

    result = login_http(cfg, session=session)
    assert result is session
    post_call = session.request.call_args_list[1]
    assert post_call.args == ("POST", "https://awt.solexp4.com/login.php")
    assert post_call.kwargs["data"] == {
        "uname": "alice",
        "pword": "secret-password",
    }
    assert post_call.kwargs["allow_redirects"] is False
    cookie_path = scope_auth_file(
        cfg.auth_dir, cfg.base_url, cfg.username, COOKIES_FILENAME
    )
    assert cookie_path.exists()


@pytest.mark.parametrize(
    ("body", "expected_msg"),
    [
        ("error-user", "Invalid username"),
        ("error-password", "Invalid password"),
        ("error-ip", "not authorized"),
        ("unexpected", "Unexpected login response"),
    ],
)
def test_login_http_maps_portal_errors_without_leaking_password(
    tmp_path: Path, body: str, expected_msg: str
) -> None:
    cfg = _make_config(tmp_path)
    session = Mock(spec=requests.Session)
    session.cookies = requests.cookies.RequestsCookieJar()
    session.request.side_effect = [
        _make_response("<title>Welcome| Login</title>"),
        _make_response(body),
    ]

    with pytest.raises(PortalAuthError, match=expected_msg) as exc_info:
        login_http(cfg, session=session)
    assert "secret-password" not in str(exc_info.value)


def test_request_http_reauthenticates_and_redacts_json_capture(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path)
    cookie_path = scope_auth_file(
        cfg.auth_dir, cfg.base_url, cfg.username, COOKIES_FILENAME
    )
    seed = requests.Session()
    seed.cookies.set("PHPSESSID", "expired", domain="awt.solexp4.com")
    save_cookies(seed.cookies, cookie_path)

    session = Mock(spec=requests.Session)
    session.cookies = requests.cookies.RequestsCookieJar()
    session.request.side_effect = [
        _make_response("<script>location.href='index.php'</script>"),
        _make_response("<title>Welcome| Login</title>"),
        _make_response("true"),
        _make_response("<title>Home</title><div>Ok</div>"),
        _make_response("<html><title>Home</title><div>Data</div></html>"),
    ]

    opts = HttpRequestOptions(
        json_body={"uname": "alice", "password": "secret-password"},
        save_capture=True,
    )
    summary = request_http(
        cfg, "POST", "/home.php", options=opts, session=session
    )
    assert summary.reauthenticated is True
    assert summary.redirected_to_login is False
    assert summary.capture_path is not None
    written = summary.capture_path.read_text(encoding="utf-8")
    assert "secret-password" not in written
    payload = json.loads(written)[0]
    assert payload["request_json"]["password"] == "***REDACTED***"


def test_request_http_blocks_external_redirect_and_invalid_method(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path)
    with pytest.raises(PortalRequestError, match="Unsupported HTTP method"):
        request_http(cfg, "TRACE", "/home.php")

    session = Mock(spec=requests.Session)
    session.cookies = requests.cookies.RequestsCookieJar()
    session.cookies.set("PHPSESSID", "ok", domain="awt.solexp4.com")
    session.request.return_value = _make_response(
        "",
        status_code=302,
        headers={"Location": "https://evil.example.com/steal"},
    )
    with pytest.raises(PortalRequestError, match="External host"):
        request_http(cfg, "GET", "/home.php", session=session)


def test_request_http_follows_safe_same_origin_redirect(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path)
    session = Mock(spec=requests.Session)
    session.cookies = requests.cookies.RequestsCookieJar()
    session.cookies.set("PHPSESSID", "ok", domain="awt.solexp4.com")
    session.request.side_effect = [
        _make_response(
            "", status_code=302, headers={"Location": "/dashboard.php"}
        ),
        _make_response(
            "<html><title>Dashboard</title></html>",
            url="https://awt.solexp4.com/dashboard.php",
        ),
    ]
    summary = request_http(cfg, "POST", "/submit.php", session=session)
    assert summary.url == "https://awt.solexp4.com/dashboard.php"
    assert session.request.call_args_list[1].args[0] == "GET"


def test_login_http_handles_500_verify_and_network_error(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path)
    session = Mock(spec=requests.Session)
    session.cookies = requests.cookies.RequestsCookieJar()
    session.request.side_effect = [
        _make_response("<title>Welcome| Login</title>"),
        _make_response("true"),
        _make_response("Server Error", status_code=500),
    ]
    with pytest.raises(PortalAuthError, match="failed or redirected"):
        login_http(cfg, session=session)

    bad = Mock(spec=requests.Session)
    bad.cookies = requests.cookies.RequestsCookieJar()
    bad.request.side_effect = requests.Timeout(
        "https://user:pw@awt.solexp4.com/?token=abc timed out"
    )
    with pytest.raises(PortalRequestError, match="HTTP request failed") as err:
        login_http(cfg, session=bad)
    assert "user:pw" not in str(err.value)
    assert "abc" not in str(err.value)
