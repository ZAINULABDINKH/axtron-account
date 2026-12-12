"""Tests for headless Playwright capture and CLI."""

import json
import runpy
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from axtron_portal.browser_capture import (
    CaptureOptions,
    CapturedExchange,
    CaptureResult,
    capture_network,
)
from axtron_portal.cli import main, parse_key_value_pairs
from axtron_portal.config import (
    PortalAuthError,
    PortalConfig,
    PortalRequestError,
)
from axtron_portal.session_store import REDACTED, scope_auth_file


def _make_config(tmp_path: Path, password: str = "secret") -> PortalConfig:
    return PortalConfig(
        base_url="https://awt.solexp4.com",
        username="alice",
        password=password,
        timeout_seconds=10.0,
        auth_dir=tmp_path / ".auth",
        capture_dir=tmp_path / "captures",
    )


def _make_fake_playwright(
    *,
    login_token: str = "true",
    home_html: str = "<html><title>Home</title><div>Portal</div></html>",
    home_url: str = "https://awt.solexp4.com/home.php",
    write_har_secret: bool = False,
):
    context_kwargs_log: list[dict] = []
    route_outcomes: list[tuple[str, str]] = []
    action_calls: list[tuple[str, str]] = []

    class FakeRequest:
        def __init__(
            self,
            url: str,
            method: str = "GET",
            resource_type: str = "xhr",
            post_data: str | None = None,
            failure: str | None = None,
        ) -> None:
            self.url = url
            self.method = method
            self.resource_type = resource_type
            self.headers = {"cookie": "PHPSESSID=1", "x-test": "1"}
            self.post_data = post_data
            self.failure = failure

    class FakeResponse:
        def __init__(
            self,
            url: str,
            status: int = 200,
            body: str = '{"api_key":"secret_k"}',
            content_type: str = "application/json",
        ) -> None:
            self.url = url
            self.status = status
            self.headers = {
                "content-type": content_type,
                "set-cookie": "PHPSESSID=1",
            }
            self._body = body
            self.request = FakeRequest(url, post_data="pword=secret")

        def text(self) -> str:
            return self._body

    class FakeRoute:
        def __init__(self, url: str) -> None:
            self.request = FakeRequest(url)

        def continue_(self) -> None:
            route_outcomes.append(("continue", self.request.url))

        def abort(self, code: str | None = None) -> None:
            route_outcomes.append((f"abort:{code}", self.request.url))

    class FakePage:
        def __init__(self, har_file: str | None = None) -> None:
            self.url = "https://awt.solexp4.com/index.php"
            self._listeners: dict[str, list] = {}
            self._har_file = har_file

        def on(self, event: str, handler) -> None:
            self._listeners.setdefault(event, []).append(handler)

        def goto(
            self,
            url: str,
            wait_until: str = "networkidle",
            timeout: int = 10000,
        ) -> None:
            self.url = url
            action_calls.append(("goto", url))
            for h in self._listeners.get("response", []):
                h(FakeResponse(url))
                h(FakeResponse(url + "/logo.png", content_type="image/png"))
            for h in self._listeners.get("requestfailed", []):
                h(
                    FakeRequest(
                        url + "/fail.js",
                        resource_type="script",
                        failure="net::ERR_ABORTED",
                    )
                )

        def click(self, selector: str, timeout: int = 10000) -> None:
            action_calls.append(("click", selector))

        def fill(
            self, selector: str, value: str, timeout: int = 10000
        ) -> None:
            action_calls.append(("fill", selector))

        def wait_for_timeout(self, ms: float) -> None:
            action_calls.append(("wait", str(ms)))

        def content(self) -> str:
            return home_html

        def title(self) -> str:
            return "Home"

        def evaluate(self, script: str, arg=None):
            return login_token

    class FakeContext:
        def __init__(self, **kwargs) -> None:
            context_kwargs_log.append(kwargs)
            self._har = kwargs.get("record_har_path")
            self._route_handler = None
            self._page = FakePage(har_file=self._har)

        def route(self, pattern: str, handler) -> None:
            self._route_handler = handler

        def new_page(self) -> FakePage:
            if self._route_handler is not None:
                self._route_handler(FakeRoute(home_url))
                self._route_handler(FakeRoute("https://evil.example.com/x"))
            return self._page

        def storage_state(self, path: str) -> None:
            Path(path).write_text('{"cookies": []}', encoding="utf-8")

        def close(self) -> None:
            if self._har and write_har_secret:
                raw = {
                    "log": {
                        "entries": [
                            {
                                "request": {
                                    "url": "https://awt.solexp4.com/?token=t",
                                    "headers": [
                                        {"name": "Cookie", "value": "S=1"}
                                    ],
                                },
                                "response": {"headers": []},
                            }
                        ]
                    }
                }
                Path(self._har).write_text(json.dumps(raw), encoding="utf-8")

    class FakeBrowser:
        def new_context(self, **kwargs) -> FakeContext:
            return FakeContext(**kwargs)

        def close(self) -> None:
            return None

    class FakeChromium:
        def launch(self, headless: bool = True) -> FakeBrowser:
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

    return (
        lambda: FakePlaywright(),
        context_kwargs_log,
        route_outcomes,
        action_calls,
    )


def test_parse_key_value_pairs_validates_format() -> None:
    assert parse_key_value_pairs(["uname=alice", "filter=a=b"]) == {
        "uname": "alice",
        "filter": "a=b",
    }
    with pytest.raises(ValueError, match="KEY=VALUE"):
        parse_key_value_pairs(["invalid_pair"])
    with pytest.raises(ValueError, match="Empty key"):
        parse_key_value_pairs(["=val"])


def test_capture_network_separates_login_and_scrubs_har(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path)
    factory, ctx_log, routes, _ = _make_fake_playwright(write_har_secret=True)
    opts = CaptureOptions(
        wait_ms=100, record_har=True, playwright_factory=factory
    )
    res = capture_network(cfg, "/home.php", options=opts)

    assert res.authenticated is True
    assert res.har_path is not None and res.har_path.exists()
    assert "record_har_path" not in ctx_log[0]
    assert "record_har_path" in ctx_log[1]
    assert ("continue", "https://awt.solexp4.com/home.php") in routes
    assert ("abort:blockedbyclient", "https://evil.example.com/x") in routes

    har_data = json.loads(res.har_path.read_text(encoding="utf-8"))
    req = har_data["log"]["entries"][0]["request"]
    assert req["headers"][0]["value"] == REDACTED
    assert "token=t" not in req["url"]

    cap_data = json.loads(res.capture_json_path.read_text(encoding="utf-8"))
    assert cap_data[0]["post_data"] == f"pword={REDACTED}"
    assert "secret_k" not in (cap_data[0]["response_body"] or "")


def test_capture_network_handles_corrupt_state_and_runs_actions(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path)
    state_path = scope_auth_file(
        cfg.auth_dir, cfg.base_url, cfg.username, "storage_state.json"
    )
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text("{corrupt", encoding="utf-8")

    factory, _, _, calls = _make_fake_playwright()
    actions = (
        {"type": "fill", "selector": "#q", "value": "abc"},
        {"type": "click", "selector": "#go"},
        {"type": "goto", "target": "/reports.php"},
        {"type": "wait", "ms": 25},
    )
    res = capture_network(
        cfg,
        "/home.php",
        options=CaptureOptions(
            wait_ms=0,
            record_har=False,
            actions=actions,
            playwright_factory=factory,
        ),
    )
    assert res.authenticated is True
    assert ("click", "#go") in calls
    assert ("goto", "https://awt.solexp4.com/reports.php") in calls

    with pytest.raises(PortalRequestError, match="Unsupported"):
        capture_network(
            cfg,
            "/home.php",
            options=CaptureOptions(
                wait_ms=0,
                record_har=False,
                actions=({"type": "bad"},),
                playwright_factory=factory,
            ),
        )
    with pytest.raises(PortalRequestError, match="integer"):
        capture_network(
            cfg,
            "/home.php",
            options=CaptureOptions(
                wait_ms=0,
                record_har=False,
                actions=({"type": "wait", "ms": None},),
                playwright_factory=factory,
            ),
        )


def test_capture_network_raises_on_failed_login_and_cleans_har(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path, password="wrong")
    factory, _, _, _ = _make_fake_playwright(
        login_token="error-password",
        home_html="<script>location.href='index.php'</script>",
    )
    with pytest.raises(PortalAuthError, match="Invalid password"):
        capture_network(
            cfg,
            "/home.php",
            options=CaptureOptions(playwright_factory=factory),
        )
    assert list(cfg.capture_dir.glob("*.har")) == []


def test_cli_commands_and_validation_errors(tmp_path: Path, capsys) -> None:
    cfg = _make_config(tmp_path)
    actions_file = tmp_path / "actions.json"
    actions_file.write_text('[{"type": "wait", "ms": 10}]', encoding="utf-8")

    fetch_summary = Mock(
        status_code=200,
        url="https://awt.solexp4.com/api.php?token=secret",
        redirected_to_login=False,
        reauthenticated=False,
        capture_path=tmp_path / "captures" / "c.json",
        body='{"ok": true}',
    )
    cap_ok = CaptureResult(
        target_url="https://awt.solexp4.com/home.php",
        final_url="https://awt.solexp4.com/home.php",
        title="Home",
        authenticated=True,
        exchanges=(
            CapturedExchange(
                timestamp="2026-12-08T13:00:00Z",
                method="GET",
                url="https://awt.solexp4.com/home.php",
                resource_type="document",
                status=200,
                request_headers={},
                post_data=None,
                response_headers={},
                response_body="<html></html>",
            ),
        ),
        capture_json_path=tmp_path / "captures" / "cap.json",
        har_path=tmp_path / "captures" / "cap.har",
    )
    cap_fail = CaptureResult(
        target_url=cap_ok.target_url,
        final_url="https://awt.solexp4.com/index.php",
        title="Login",
        authenticated=False,
        exchanges=(),
        capture_json_path=cap_ok.capture_json_path,
        har_path=None,
    )

    with patch("axtron_portal.cli.load_config", return_value=cfg):
        with patch("axtron_portal.cli.login_http") as mock_login:
            assert main(["login"]) == 0
            mock_login.return_value.close.assert_called_once()

        with patch(
            "axtron_portal.cli.request_http", return_value=fetch_summary
        ):
            assert main(["check"]) == 0
            assert (
                main(
                    [
                        "fetch",
                        "/api.php",
                        "--method",
                        "POST",
                        "--data",
                        "a=1",
                        "--save",
                        "--full",
                    ]
                )
                == 0
            )
            assert (
                main(
                    ["fetch", "/api.php", "--data", "a=1", "--json", "{}"]
                )
                == 1
            )

        with patch("axtron_portal.cli.capture_network", return_value=cap_ok):
            assert main(["capture", "--actions", str(actions_file)]) == 0
        with patch("axtron_portal.cli.capture_network", return_value=cap_fail):
            assert main(["capture"]) == 1
        assert main(["capture", "--wait-ms", "-1"]) == 1
        assert main(["capture", "--actions", str(tmp_path / "no.json")]) == 1

    out = capsys.readouterr()
    assert "AUTHENTICATED" in out.out
    assert "token=secret" not in out.out
    assert "ERROR:" in out.err


def test_python_module_entrypoint_help(monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", ["axtron_portal", "--version"])
    with pytest.raises(SystemExit) as exc_info:
        runpy.run_module("axtron_portal", run_name="__main__")
    assert exc_info.value.code == 0
