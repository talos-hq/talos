"""Typed environment variable access, child-process env construction, and host OS detection.

All production reads/writes of `os.environ` and host OS probes in fork-owned `slim/`
go through this module. `EnvKey` members mirror `slim/env.json`.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Mapping
from enum import Enum

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off", ""})


class EnvKey(Enum):
    GITHUB_EVENT_NAME = "GITHUB_EVENT_NAME"
    GITHUB_OUTPUT = "GITHUB_OUTPUT"
    GITHUB_REF = "GITHUB_REF"
    HERMES_GATEWAY_INSTALL_START_NOW = "HERMES_GATEWAY_INSTALL_START_NOW"
    HERMES_GATEWAY_INSTALL_START_ON_LOGIN = "HERMES_GATEWAY_INSTALL_START_ON_LOGIN"
    HERMES_HOME = "HERMES_HOME"
    HERMES_NONINTERACTIVE = "HERMES_NONINTERACTIVE"
    HS_API_PORT = "HS_API_PORT"
    HS_FIRST_NAME = "HS_FIRST_NAME"
    HS_LAST_NAME = "HS_LAST_NAME"
    HS_MODEL = "HS_MODEL"
    HS_NON_INTERACTIVE = "HS_NON_INTERACTIVE"
    HS_OPENROUTER_KEY = "HS_OPENROUTER_KEY"
    HS_SERVICE = "HS_SERVICE"
    HS_SKIP_ONLINE_CHECKS = "HS_SKIP_ONLINE_CHECKS"
    LINT_NO_CACHE = "LINT_NO_CACHE"
    OPENROUTER_API_KEY = "OPENROUTER_API_KEY"
    PYTHONDONTWRITEBYTECODE = "PYTHONDONTWRITEBYTECODE"
    PYTHONHOME = "PYTHONHOME"
    PYTHONPATH = "PYTHONPATH"
    TALOS = "TALOS"
    UV_NO_CONFIG = "UV_NO_CONFIG"
    UV_PYTHON_DOWNLOADS = "UV_PYTHON_DOWNLOADS"


class HostOS(Enum):
    DARWIN = "darwin"
    WINDOWS = "win32"
    LINUX = "linux"


def current_os() -> HostOS:
    if sys.platform == "darwin":
        return HostOS.DARWIN
    if sys.platform == "win32" or os.name == "nt":
        return HostOS.WINDOWS
    return HostOS.LINUX


def parse_bool(raw: str | None, *, default: bool = False) -> bool:
    if raw is None:
        return default
    lowered = raw.strip().lower()
    if not lowered:
        return default
    if lowered in _TRUTHY:
        return True
    if lowered in _FALSY:
        return False
    return False


def get_env(key: EnvKey, default: str = "") -> str:
    return os.environ.get(key.value, default)


def get_optional(key: EnvKey) -> str | None:
    return os.environ.get(key.value)


def get_int(key: EnvKey, default: int) -> int:
    raw = os.environ.get(key.value)
    if raw is None or not raw.strip():
        return default
    return int(raw)


def flag(key: EnvKey, default: bool = False) -> bool:
    return parse_bool(os.environ.get(key.value), default=default)


def child_env(
    overrides: Mapping[EnvKey, str] | None = None,
    *,
    unset: Iterable[EnvKey] = (),
    base: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a child-process environment mapping from base/process env plus typed overrides."""
    merged = dict(os.environ if base is None else base)
    for key in unset:
        merged.pop(key.value, None)
    if overrides:
        for key, value in overrides.items():
            merged[key.value] = value
    return merged


__all__ = [
    "EnvKey",
    "HostOS",
    "child_env",
    "current_os",
    "flag",
    "get_env",
    "get_int",
    "get_optional",
    "parse_bool",
]
