"""Configuration loading, validation, and URL safety helpers."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse

from dotenv import dotenv_values

DEFAULT_BASE_URL = "https://awt.solexp4.com"
DEFAULT_TIMEOUT_SECONDS = 20.0


class PortalError(Exception):
    """Base exception for Axtron portal CLI operations."""


class ConfigError(PortalError):
    """Raised when configuration or credentials are missing/invalid."""


class PortalAuthError(PortalError):
    """Raised when portal authentication fails."""


class PortalRequestError(PortalError):
    """Raised when a portal HTTP or capture request is invalid/fails."""


def _normalize_base_url(raw_url: str) -> str:
    parsed = urlparse(raw_url.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ConfigError("AXTRON_BASE_URL must be a valid http/https URL")
    if parsed.username is not None or parsed.password is not None:
        raise ConfigError("AXTRON_BASE_URL must not contain userinfo")
    base = f"{parsed.scheme.lower()}://{parsed.netloc}{parsed.path}"
    return base.rstrip("/")


def _validate_timeout(timeout: float) -> float:
    if not math.isfinite(timeout) or timeout <= 0:
        raise ConfigError("AXTRON_TIMEOUT must be a finite positive number")
    return timeout


def _parse_timeout(raw_timeout: str) -> float:
    try:
        timeout = float(raw_timeout.strip())
    except ValueError as exc:
        raise ConfigError("AXTRON_TIMEOUT must be a finite number") from exc
    return _validate_timeout(timeout)


def _parse_dir(raw_dir: str | None, default: str, var_name: str) -> Path:
    value = (default if raw_dir is None else raw_dir).strip()
    if not value:
        raise ConfigError(f"{var_name} must not be empty")
    return Path(value)


@dataclass(frozen=True)
class PortalConfig:
    """Immutable configuration for accessing the Axtron portal."""

    base_url: str = DEFAULT_BASE_URL
    username: str = ""
    password: str = field(default="", repr=False)
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    auth_dir: Path = Path(".auth")
    capture_dir: Path = Path("captures")

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "base_url", _normalize_base_url(self.base_url)
        )
        object.__setattr__(
            self, "timeout_seconds", _validate_timeout(self.timeout_seconds)
        )


def load_config(
    env_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> PortalConfig:
    """Load portal configuration from .env and process environment."""
    if env_path is not None:
        if not env_path.is_file():
            raise ConfigError(f"Env file not found: {env_path}")
        file_values = dotenv_values(env_path)
    else:
        default_env = Path(".env")
        file_values = (
            dotenv_values(default_env) if default_env.is_file() else {}
        )

    env_map = os.environ if environ is None else environ
    merged: dict[str, str] = {
        k: v for k, v in file_values.items() if v is not None
    }
    for key, value in env_map.items():
        if value is not None:
            merged[key] = value

    raw_base = merged.get("AXTRON_BASE_URL")
    base_url = _normalize_base_url(
        raw_base if raw_base and raw_base.strip() else DEFAULT_BASE_URL
    )
    raw_timeout = merged.get("AXTRON_TIMEOUT")
    timeout_seconds = (
        _parse_timeout(raw_timeout)
        if raw_timeout and raw_timeout.strip()
        else DEFAULT_TIMEOUT_SECONDS
    )

    return PortalConfig(
        base_url=base_url,
        username=merged.get("AXTRON_USERNAME", "").strip(),
        password=merged.get("AXTRON_PASSWORD", ""),
        timeout_seconds=timeout_seconds,
        auth_dir=_parse_dir(
            merged.get("AXTRON_AUTH_DIR"), ".auth", "AXTRON_AUTH_DIR"
        ),
        capture_dir=_parse_dir(
            merged.get("AXTRON_CAPTURE_DIR"), "captures", "AXTRON_CAPTURE_DIR"
        ),
    )


def require_credentials(config: PortalConfig) -> tuple[str, str]:
    """Ensure non-empty portal credentials exist without exposing values."""
    if not config.username:
        raise ConfigError(
            "AXTRON_USERNAME is missing; set it in your local .env file"
        )
    if not config.password:
        raise ConfigError(
            "AXTRON_PASSWORD is missing; set it in your local .env file"
        )
    return config.username, config.password


def is_same_origin(base_url: str, target_url: str) -> bool:
    """Return True if target_url matches base_url scheme and host."""
    base_parsed = urlparse(base_url)
    target_parsed = urlparse(target_url)
    if (
        target_parsed.username is not None
        or target_parsed.password is not None
    ):
        return False
    return (
        target_parsed.scheme.lower() == base_parsed.scheme.lower()
        and target_parsed.netloc.lower() == base_parsed.netloc.lower()
    )


def resolve_url(base_url: str, path_or_url: str) -> str:
    """Resolve a relative path or verify a strict same-origin target URL."""
    target = path_or_url.strip()
    if not target:
        raise PortalRequestError("Target URL or path cannot be empty")

    base_parsed = urlparse(base_url)
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc:
        if parsed.scheme.lower() not in {"http", "https"}:
            raise PortalRequestError(
                "Unsupported URL scheme; expected http/https"
            )
        if parsed.username is not None or parsed.password is not None:
            raise PortalRequestError("URL must not contain userinfo")
        if parsed.scheme.lower() != base_parsed.scheme.lower():
            raise PortalRequestError(
                "URL scheme downgrade/mismatch blocked for session safety"
            )
        if parsed.netloc.lower() != base_parsed.netloc.lower():
            raise PortalRequestError(
                f"External host blocked for session safety: {parsed.netloc}"
            )
        return target

    normalized = target if target.startswith("/") else f"/{target}"
    return urljoin(f"{base_url}/", normalized.lstrip("/"))
