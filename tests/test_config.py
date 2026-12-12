"""Tests for configuration loading and URL validation."""

from pathlib import Path

import pytest

from axtron_portal.config import (
    ConfigError,
    PortalConfig,
    PortalRequestError,
    is_same_origin,
    load_config,
    require_credentials,
    resolve_url,
)


def test_load_config_from_env_mapping_normalizes_base_url(
    tmp_path: Path,
) -> None:
    env_file = tmp_path / "custom.env"
    env_file.write_text("", encoding="utf-8")
    cfg = load_config(
        env_path=env_file,
        environ={
            "AXTRON_BASE_URL": "https://awt.solexp4.com/",
            "AXTRON_USERNAME": "alice",
            "AXTRON_PASSWORD": "secret-value",
            "AXTRON_TIMEOUT": "15",
            "AXTRON_AUTH_DIR": str(tmp_path / ".auth"),
            "AXTRON_CAPTURE_DIR": str(tmp_path / "captures"),
        },
    )
    assert isinstance(cfg, PortalConfig)
    assert cfg.base_url == "https://awt.solexp4.com"
    assert cfg.username == "alice"
    assert cfg.password == "secret-value"
    assert cfg.timeout_seconds == 15.0
    assert "secret-value" not in repr(cfg)


def test_load_config_reads_dotenv_and_errors_if_explicit_missing(
    tmp_path: Path,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "AXTRON_BASE_URL=https://awt.solexp4.com\n"
        "AXTRON_USERNAME=bob\n"
        "AXTRON_PASSWORD=pw123\n",
        encoding="utf-8",
    )
    cfg = load_config(env_path=env_file, environ={})
    assert cfg.username == "bob"
    assert cfg.password == "pw123"

    with pytest.raises(ConfigError, match="Env file not found"):
        load_config(env_path=tmp_path / "missing.env", environ={})


def test_load_config_rejects_invalid_urls_dirs_and_timeouts(
    tmp_path: Path,
) -> None:
    with pytest.raises(ConfigError, match="http/https"):
        load_config(environ={"AXTRON_BASE_URL": "ftp://awt.solexp4.com"})
    with pytest.raises(ConfigError, match="userinfo"):
        load_config(
            environ={"AXTRON_BASE_URL": "https://user:pass@awt.solexp4.com"}
        )
    with pytest.raises(ConfigError, match="AXTRON_AUTH_DIR"):
        load_config(environ={"AXTRON_AUTH_DIR": "   "})

    for bad_timeout in ("-5", "0", "abc", "nan", "inf", "-inf"):
        with pytest.raises(ConfigError, match="AXTRON_TIMEOUT"):
            load_config(environ={"AXTRON_TIMEOUT": bad_timeout})

    with pytest.raises(ConfigError, match="finite positive"):
        PortalConfig(timeout_seconds=float("nan"))


def test_require_credentials_fails_without_leaking_secret() -> None:
    cfg = PortalConfig(
        base_url="https://awt.solexp4.com",
        username="",
        password="super-secret-password",
    )
    with pytest.raises(ConfigError, match="AXTRON_USERNAME") as exc_info:
        require_credentials(cfg)
    assert "super-secret-password" not in str(exc_info.value)

    cfg_pw = PortalConfig(
        base_url="https://awt.solexp4.com", username="alice", password=""
    )
    with pytest.raises(ConfigError, match="AXTRON_PASSWORD"):
        require_credentials(cfg_pw)


def test_resolve_url_and_same_origin_enforce_strict_checks() -> None:
    base = "https://awt.solexp4.com"
    assert resolve_url(base, "home.php") == "https://awt.solexp4.com/home.php"
    assert (
        resolve_url(base, "/api/data.php?x=1")
        == "https://awt.solexp4.com/api/data.php?x=1"
    )
    assert (
        resolve_url(base, "https://awt.solexp4.com/reports.php")
        == "https://awt.solexp4.com/reports.php"
    )
    assert is_same_origin(base, "https://awt.solexp4.com/home.php") is True
    assert is_same_origin(base, "http://awt.solexp4.com/home.php") is False

    with pytest.raises(PortalRequestError, match="External host"):
        resolve_url(base, "https://evil.example.com/steal")
    with pytest.raises(PortalRequestError, match="downgrade"):
        resolve_url(base, "http://awt.solexp4.com/home.php")
    with pytest.raises(PortalRequestError, match="userinfo"):
        resolve_url(base, "https://user@awt.solexp4.com/home.php")
    with pytest.raises(PortalRequestError, match="empty"):
        resolve_url(base, "   ")
    with pytest.raises(PortalRequestError, match="Unsupported URL scheme"):
        resolve_url(base, "javascript:alert(1)")
