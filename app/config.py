"""TOML file + environment configuration.

Sources, in increasing precedence:
1. Built-in defaults.
2. ``~/.dylen-pt/config.toml`` (non-secrets only; see ``config.example.toml``).
3. Private ``~/.dylen-pt/.env`` values, then project/process environment variables.

``OPENCODE_API_KEY`` and ``DYLEN_PT_DATABASE_URL`` are env-only and are never
written back to TOML. ``/model`` persists the non-secret default model via
:func:`save_config`.
"""

from __future__ import annotations

import ipaddress
import os
import tomllib
from pathlib import Path

import tomli_w
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.exceptions import ConfigError

DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_THINKING_LEVEL = "medium"
DEFAULT_CACHE_RETENTION = "24h"
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_DATABASE_URL = "postgresql+asyncpg://dylen:dylen_password@localhost:5432/dylen-pt"
DEFAULT_COMPOSE_PROJECT = "dylen-rift"

THINKING_LEVELS = ("off", "on", "minimal", "low", "medium", "high", "xhigh", "max")

ENV_API_KEY = "OPENCODE_API_KEY"
ENV_DATABASE_URL = "DYLEN_PT_DATABASE_URL"
ENV_DEFAULT_MODEL = "DYLEN_PT_DEFAULT_MODEL"
ENV_THINKING_LEVEL = "DYLEN_PT_THINKING_LEVEL"
ENV_CACHE_RETENTION = "DYLEN_PT_CACHE_RETENTION"
ENV_LOG_LEVEL = "DYLEN_PT_LOG_LEVEL"
ENV_DNS_RESOLVERS = "DYLEN_PT_DNS_RESOLVERS"
ENV_COMPOSE_PROJECT = "DYLEN_RIFT_COMPOSE_PROJECT"


def dylen_home() -> Path:
    """Return the dylen-pt home directory (``~/.dylen-pt``)."""
    return Path.home() / ".dylen-pt"


def config_path() -> Path:
    """Return the path to the user TOML config file."""
    return dylen_home() / "config.toml"


def history_path() -> Path:
    """Return the path to the REPL history file."""
    return dylen_home() / "history"


class AppConfig(BaseModel):
    """Resolved application configuration (TOML overlaid by environment)."""

    default_model: str = DEFAULT_MODEL
    thinking_level: str = DEFAULT_THINKING_LEVEL
    cache_retention: str = DEFAULT_CACHE_RETENTION
    log_level: str = DEFAULT_LOG_LEVEL
    opencode_api_key: str = ""
    database_url: str = DEFAULT_DATABASE_URL
    dns_resolvers: list[str] = Field(default_factory=list, description="Optional DNS override; empty uses the system's default DNS settings.")
    compose_project: str = DEFAULT_COMPOSE_PROJECT

    @field_validator("default_model", "thinking_level", "cache_retention", "log_level", "compose_project")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("must not be empty")
        return value.strip()

    @field_validator("thinking_level")
    @classmethod
    def _known_thinking_level(cls, value: str) -> str:
        if value not in THINKING_LEVELS:
            raise ValueError(f"unknown thinking level: {value}")
        return value

    @field_validator("dns_resolvers")
    @classmethod
    def _explicit_dns_resolvers(cls, values: list[str]) -> list[str]:
        """Allow only explicit unicast resolver IPs outside loopback/link-local."""
        result: list[str] = []
        for value in values:
            address = ipaddress.ip_address(value.strip())
            if address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified:
                raise ValueError("runtime DNS resolvers must be explicit unicast addresses")
            normalized = str(address)
            if normalized not in result:
                result.append(normalized)
        return result


def _read_toml(path: Path) -> dict:
    """Read a TOML file, returning an empty mapping when absent."""
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ConfigError("Configuration file is invalid.")
    return data


def _section(data: dict, name: str) -> dict:
    """Return a section mapping, erroring on the wrong shape."""
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError("Configuration file is invalid.")
    return value


def load_config(path: Path | None = None) -> AppConfig:
    """Load config from TOML with environment overrides applied."""
    try:
        from dotenv import load_dotenv
        load_dotenv()
        load_dotenv(dylen_home() / ".env")
    except Exception:
        pass
    resolved = path or config_path()
    try:
        data = _read_toml(resolved)
        model = _section(data, "model")
        cache = _section(data, "cache")
        logging_section = _section(data, "logging")
        runtime = _section(data, "runtime")
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError("Configuration file is invalid.") from exc

    # Env overrides TOML on conflict; secrets are env-only and never read from TOML.
    configured_resolvers = os.environ.get(ENV_DNS_RESOLVERS)
    dns_resolvers = [value.strip() for value in configured_resolvers.split(",") if value.strip()] if configured_resolvers is not None else runtime.get("dns_resolvers", [])
    try:
        config = AppConfig(
            default_model=os.environ.get(ENV_DEFAULT_MODEL, model.get("default", DEFAULT_MODEL)),
            thinking_level=os.environ.get(ENV_THINKING_LEVEL, model.get("thinking_level", DEFAULT_THINKING_LEVEL)),
            cache_retention=os.environ.get(ENV_CACHE_RETENTION, cache.get("retention", DEFAULT_CACHE_RETENTION)),
            log_level=os.environ.get(ENV_LOG_LEVEL, logging_section.get("level", DEFAULT_LOG_LEVEL)).upper(),
            opencode_api_key=os.environ.get(ENV_API_KEY, ""),
            database_url=os.environ.get(ENV_DATABASE_URL, DEFAULT_DATABASE_URL),
            dns_resolvers=dns_resolvers,
            compose_project=os.environ.get(ENV_COMPOSE_PROJECT, runtime.get("compose_project", DEFAULT_COMPOSE_PROJECT)),
        )
    except ValidationError as exc:
        raise ConfigError("Configuration file is invalid.") from exc
    dylen_home().mkdir(parents=True, exist_ok=True)
    return config


def save_config(config: AppConfig, path: Path | None = None) -> Path:
    """Persist non-secret settings back to TOML (secrets are never written)."""
    resolved = path or config_path()
    payload = {
        "model": {"default": config.default_model, "thinking_level": config.thinking_level},
        "cache": {"retention": config.cache_retention},
        "logging": {"level": config.log_level},
        "runtime": {"dns_resolvers": config.dns_resolvers, "compose_project": config.compose_project},
    }
    resolved.parent.mkdir(parents=True, exist_ok=True)
    with open(resolved, "wb") as handle:
        tomli_w.dump(payload, handle)
    return resolved
