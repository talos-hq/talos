#!/usr/bin/env python3
"""talos setup: configure Hermes for OpenRouter and bring the gateway up.

Interactive by default. Every value also has a flag and an environment
variable, so CI (and scripted installs) can run with --non-interactive:

    talos-setup --non-interactive --first-name "Ada" --last-name "Lovelace" \\
        --openrouter-key sk-or-... --skip-online-checks

Writes the same config.yaml / .env keys Hermes' own wizard writes when the user
picks OpenRouter, using Hermes' own writers, then starts the gateway and waits
for its /health endpoint.
"""

from __future__ import annotations

import argparse
import getpass
import json
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TypedDict, cast

from _env import EnvKey, HostOS, child_env, current_os, flag, get_int, get_optional

APP = Path(__file__).resolve().parent.parent

DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_API_PORT = 8642
_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z'\-]*$")


class SetupError(Exception):
    pass


class DotEnvKey(Enum):
    OPENROUTER_API_KEY = "OPENROUTER_API_KEY"
    API_SERVER_KEY = "API_SERVER_KEY"
    API_SERVER_HOST = "API_SERVER_HOST"
    API_SERVER_PORT = "API_SERVER_PORT"
    TALOS = "TALOS"


class HealthState(Enum):
    OK = "ok"


class ConfigPathsWire(TypedDict):
    home: str
    config: str
    env: str


class SetupErrorWire(TypedDict):
    ok: bool
    error: str


class GatewayRestartBaseWire(TypedDict):
    ok: bool
    home: str


class SetupSummaryBaseWire(TypedDict):
    ok: bool
    first_name: str
    last_name: str
    model: str
    home: str
    config: str
    env: str


class HermesModelConfig(TypedDict, total=False):
    default: str
    provider: str
    base_url: str
    api_mode: str
    api_key: str


class HermesNousConfig(TypedDict, total=False):
    guest: bool


class SlimUserConfig(TypedDict):
    first_name: str
    last_name: str


class HermesConfig(TypedDict, total=False):
    model: HermesModelConfig
    nous: HermesNousConfig
    slim: SlimUserConfig


@dataclass(frozen=True)
class ConfigPaths:
    home: str
    config: str
    env: str

    def to_wire(self) -> ConfigPathsWire:
        return {"home": self.home, "config": self.config, "env": self.env}


@dataclass(frozen=True)
class DotEnvValues:
    openrouter_api_key: str = ""
    api_server_key: str = ""
    api_server_port: int | None = None

    @classmethod
    def from_file(cls, path: Path) -> DotEnvValues:  # pyrighter: edge
        parsed: dict[str, str] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.split("=", 1)
                    parsed[k.strip().removeprefix("export ").strip()] = v.strip().strip("'\"")
        raw_port = parsed.get(DotEnvKey.API_SERVER_PORT.value, "")
        port = int(raw_port) if raw_port.isdigit() else None
        return cls(
            openrouter_api_key=parsed.get(DotEnvKey.OPENROUTER_API_KEY.value, ""),
            api_server_key=parsed.get(DotEnvKey.API_SERVER_KEY.value, ""),
            api_server_port=port,
        )


@dataclass(frozen=True)
class HealthExtraItem:
    key: str
    value: object


@dataclass(frozen=True)
class HealthStatus:
    status: HealthState
    extra: tuple[HealthExtraItem, ...] = ()

    @classmethod
    def from_payload(cls, raw: object) -> HealthStatus | None:  # pyrighter: edge
        if not isinstance(raw, dict):
            return None
        if raw.get("status") != HealthState.OK.value:
            return None
        extra = tuple(HealthExtraItem(key=str(k), value=v) for k, v in raw.items() if k != "status")
        return cls(status=HealthState.OK, extra=extra)

    @classmethod
    def parse_json(cls, raw: bytes) -> HealthStatus | None:  # pyrighter: edge
        return cls.from_payload(json.loads(raw))

    def to_json(self) -> str:  # pyrighter: edge
        out: dict[str, object] = {"status": self.status.value}
        for item in self.extra:
            out[item.key] = item.value
        return json.dumps(out)


@dataclass(frozen=True)
class GatewayRestartSummary:
    ok: bool
    home: str
    gateway: HealthStatus

    def to_json(self) -> str:
        base: GatewayRestartBaseWire = {"ok": self.ok, "home": self.home}
        return f'{json.dumps(base)[:-1]}, "gateway": {self.gateway.to_json()}}}'


@dataclass(frozen=True)
class SetupSummary:
    ok: bool
    first_name: str
    last_name: str
    model: str
    paths: ConfigPaths
    gateway: HealthStatus | None = None

    def to_json(self) -> str:
        base: SetupSummaryBaseWire = {
            "ok": self.ok,
            "first_name": self.first_name,
            "last_name": self.last_name,
            "model": self.model,
            "home": self.paths.home,
            "config": self.paths.config,
            "env": self.paths.env,
        }
        rendered = json.dumps(base)
        if self.gateway is not None:
            return f'{rendered[:-1]}, "gateway": {self.gateway.to_json()}}}'
        return rendered


@dataclass(frozen=True)
class SetupErrorPayload:
    error: str
    ok: bool = False

    def to_wire(self) -> SetupErrorWire:
        return {"ok": self.ok, "error": self.error}

    def to_json(self) -> str:
        return json.dumps(self.to_wire())


# ---------------------------------------------------------------- validation


def clean_name(raw: str, field: str) -> str:
    """Trim, collapse inner whitespace, and validate a first/last name.

    Inner spaces are removed ("Mary Ann" -> "MaryAnn") because the name is
    later used in Telegram bot usernames, which allow no spaces.
    """
    name = "".join((raw or "").split())
    if not name:
        raise SetupError(f"{field} is required")
    if len(name) > 32:
        raise SetupError(f"{field} must be at most 32 characters")
    if not _NAME_RE.match(name):
        raise SetupError(f"{field} may contain only letters, apostrophes and hyphens: {raw!r}")
    return name


def username_part(name: str) -> str:
    """Lowercase ASCII form of a name for bot usernames (apostrophes/hyphens dropped)."""
    return re.sub(r"[^a-z]", "", name.lower())


def bot_username(first: str, last: str, n: int) -> str:
    """hermes_<first>_<last>_<N>_bot, within Telegram's 5-32 character limit."""
    username = f"hermes_{username_part(first)}_{username_part(last)}_{n}_bot"
    if len(username) > 32:
        raise SetupError(f"bot username {username!r} exceeds Telegram's 32-character limit")
    return username


def clean_openrouter_key(raw: str) -> str:
    key = (raw or "").strip()
    if not key:
        raise SetupError("OpenRouter API key is required")
    if not key.startswith("sk-or-") or len(key) < 20 or any(c.isspace() for c in key):
        raise SetupError("OpenRouter API key should look like sk-or-v1-...")
    return key


def _validate_json_response(raw: bytes) -> None:  # pyrighter: edge
    json.loads(raw)


def check_openrouter_key(key: str) -> None:
    req = urllib.request.Request(f"{OPENROUTER_BASE_URL}/key", headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            _validate_json_response(r.read())
    except urllib.error.HTTPError as e:
        raise SetupError(f"OpenRouter rejected the key (HTTP {e.code})") from e
    except OSError as e:
        raise SetupError(f"could not reach OpenRouter to check the key: {e}") from e


# ---------------------------------------------------------------- prompting


def ask(
    label: str,
    value: str | None,
    clean: Callable[[str], str],
    *,
    secret: bool = False,
    interactive: bool,
    default: str | None = None,
) -> str:
    """Return clean(value), prompting (and re-prompting on bad input) when interactive."""
    if value:
        return clean(value)
    if not interactive:
        if default is not None:
            return clean(default)
        raise SetupError(f"{label} is required (pass it as a flag or environment variable)")
    while True:
        suffix = f" [{default}]" if default else ""
        raw = getpass.getpass(f"{label}: ") if secret else input(f"{label}{suffix}: ")
        try:
            return clean(raw or default or "")
        except SetupError as e:
            print(f"  ✗ {e}")


# ---------------------------------------------------------------- config


def write_config(first: str, last: str, key: str, model: str, api_port: int) -> ConfigPaths:  # pyrighter: edge
    """Autofill exactly what Hermes' OpenRouter wizard flow writes, plus gateway API settings."""
    from hermes_cli import config as hc

    hc.ensure_hermes_home()
    hc.save_env_value(DotEnvKey.OPENROUTER_API_KEY.value, key)
    env = _read_env(hc.get_env_path())
    if len(env.api_server_key) < 16:
        hc.save_env_value(DotEnvKey.API_SERVER_KEY.value, secrets.token_hex(24))
    hc.save_env_value(DotEnvKey.API_SERVER_HOST.value, "127.0.0.1")
    hc.save_env_value(DotEnvKey.API_SERVER_PORT.value, str(api_port))
    # Hermes loads .env into the environment before provider plugins, so this keeps
    # Nous hidden in processes the launchers don't start (launchd/systemd/task gateway).
    hc.save_env_value(DotEnvKey.TALOS.value, "1")

    cfg = cast(HermesConfig, hc.load_config())
    raw_model = cfg.get("model")
    model_cfg: HermesModelConfig = cast(HermesModelConfig, raw_model) if isinstance(raw_model, dict) else {}
    model_cfg["default"] = model
    model_cfg["provider"] = "openrouter"
    model_cfg["base_url"] = OPENROUTER_BASE_URL
    model_cfg["api_mode"] = "chat_completions"
    model_cfg.pop("api_key", None)
    cfg["model"] = model_cfg
    raw_nous = cfg.get("nous")
    nous_cfg: HermesNousConfig = cast(HermesNousConfig, raw_nous) if isinstance(raw_nous, dict) else {}
    nous_cfg["guest"] = False
    cfg["nous"] = nous_cfg
    cfg["slim"] = {"first_name": first, "last_name": last}
    hc.save_config(dict(cfg))
    return ConfigPaths(
        home=str(hc.get_config_path().parent),
        config=str(hc.get_config_path()),
        env=str(hc.get_env_path()),
    )


def _read_env(path: Path) -> DotEnvValues:
    return DotEnvValues.from_file(path)


# ---------------------------------------------------------------- gateway


def hermes_cmd(*args: str) -> list[str]:
    return [sys.executable, str(APP / "hermes"), *args]


def health(port: int, key: str | None = None, timeout: float = 3) -> HealthStatus | None:
    """/health of the gateway on `port`, or None. With `key`, only if that gateway is ours:
    anything (another Hermes, any web server) can answer /health, only ours takes our key."""
    base = f"http://127.0.0.1:{port}"
    try:
        with urllib.request.urlopen(f"{base}/health", timeout=timeout) as r:
            parsed = HealthStatus.parse_json(r.read())
        if parsed is None:
            return None
        if key:
            req = urllib.request.Request(f"{base}/v1/models", headers={"Authorization": f"Bearer {key}"})
            with urllib.request.urlopen(req, timeout=timeout):
                pass
        return parsed
    except (OSError, ValueError):
        return None


def wait_healthy(port: int, key: str, wait: float) -> HealthStatus | None:
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if h := health(port, key):
            return h
        time.sleep(0.25)
    return None


# How long a just-installed service gets to answer /health before setup runs the
# gateway itself.
SERVICE_GRACE = 30.0


def has_service_manager() -> bool:
    """launchd and the Task Scheduler are always there; on Linux only systemd is supported,
    and Hermes declines services inside containers (even ones running systemd)."""
    if current_os() is not HostOS.LINUX:
        return True
    from hermes_platform.host.runtime import is_container

    return Path("/run/systemd/system").is_dir() and not is_container()


def start_gateway(service: bool, port: int, key: str, wait: float, log_path: Path) -> HealthStatus:
    overrides: dict[EnvKey, str] = {
        EnvKey.HERMES_NONINTERACTIVE: "1",
        EnvKey.PYTHONPATH: str(APP),
    }
    if service and not has_service_manager():
        print(
            "no systemd user services here (container or no systemd); running the gateway in the background "
            "(it will not start on login)",
            file=sys.stderr,
        )
        service = False
    if service:
        overrides[EnvKey.HERMES_GATEWAY_INSTALL_START_NOW] = "1"
        overrides[EnvKey.HERMES_GATEWAY_INSTALL_START_ON_LOGIN] = "1"
    env = child_env(overrides)
    if service:
        # With no service manager (containers, WSL without systemd, minimal servers) Hermes
        # declines to install one and still exits 0, so judge the service by /health.
        installed = (
            subprocess.run(
                hermes_cmd("gateway", "install", "--force", "--start-now", "--start-on-login"),
                env=env,
                stdin=subprocess.DEVNULL,
            ).returncode
            == 0
        )
        if installed and (h := wait_healthy(port, key, SERVICE_GRACE)):
            return h
        print("gateway service did not start; running the gateway in the background instead", file=sys.stderr)
    # Always start our own (--replace takes over this HERMES_HOME's gateway): an answer on
    # the port alone may come from another install, or from something that is not Hermes.
    log = open(log_path, "ab")
    cmd = hermes_cmd("gateway", "run", "--replace")
    if current_os() is HostOS.WINDOWS:
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=0x00000008 | 0x00000200,
        )
    else:
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise SetupError(f"gateway exited with {proc.returncode} (is port {port} taken? log: {log_path})")
        if h := health(port, key):
            return h
        time.sleep(0.25)
    raise SetupError(
        f"gateway did not report healthy on 127.0.0.1:{port} within {wait:.0f}s "
        f"(if something else holds that port, pass --api-port; log: {log_path})"
    )


# ---------------------------------------------------------------- main


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--first-name", default=get_optional(EnvKey.HS_FIRST_NAME))
    ap.add_argument("--last-name", default=get_optional(EnvKey.HS_LAST_NAME))
    ap.add_argument(
        "--openrouter-key",
        default=get_optional(EnvKey.HS_OPENROUTER_KEY) or get_optional(EnvKey.OPENROUTER_API_KEY),
    )
    ap.add_argument("--model", default=get_optional(EnvKey.HS_MODEL) or DEFAULT_MODEL)
    ap.add_argument("--api-port", type=int, default=get_int(EnvKey.HS_API_PORT, DEFAULT_API_PORT))
    ap.add_argument(
        "--non-interactive",
        action="store_true",
        default=flag(EnvKey.HS_NON_INTERACTIVE),
        help="never prompt; fail on missing values",
    )
    ap.add_argument(
        "--skip-online-checks",
        action="store_true",
        default=flag(EnvKey.HS_SKIP_ONLINE_CHECKS),
        help="do not validate the OpenRouter key against the API",
    )
    ap.add_argument("--no-gateway", action="store_true", help="write config only")
    ap.add_argument(
        "--service",
        action="store_true",
        default=flag(EnvKey.HS_SERVICE),
        help="install the gateway as a login service (launchd/systemd/Windows task)",
    )
    ap.add_argument(
        "--gateway-only",
        action="store_true",
        help="keep the existing configuration and only (re)start the gateway (upgrades)",
    )
    ap.add_argument("--gateway-wait", type=float, default=180)
    ap.add_argument("--json", action="store_true", help="print a machine-readable summary")
    return ap.parse_args(argv)


def restart_gateway(args: argparse.Namespace) -> GatewayRestartSummary:
    """Upgrade path: the user configured this HERMES_HOME already; bring its gateway back."""
    from hermes_cli import config as hc

    env = _read_env(hc.get_env_path())
    if not env.openrouter_api_key:
        raise SetupError("no existing configuration to keep; run talos-setup")
    port = env.api_server_port or args.api_port
    log = hc.get_config_path().parent / "logs" / "slim-gateway.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    gateway = start_gateway(args.service, port, env.api_server_key, args.gateway_wait, log)
    return GatewayRestartSummary(ok=True, home=str(hc.get_config_path().parent), gateway=gateway)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    interactive = not args.non_interactive and sys.stdin.isatty()
    if args.gateway_only:
        try:
            restart_summary = restart_gateway(args)
        except SetupError as e:
            err = SetupErrorPayload(error=str(e))
            print(err.to_json() if args.json else f"error: {e}", file=sys.stderr)
            return 2
        print(restart_summary.to_json() if args.json else f"✓ gateway healthy ({restart_summary.home})")
        return 0
    try:
        if interactive:
            print("talos setup — OpenRouter + DeepSeek\n")
        first = ask("First name", args.first_name, lambda v: clean_name(v, "first name"), interactive=interactive)
        last = ask("Last name", args.last_name, lambda v: clean_name(v, "last name"), interactive=interactive)
        while True:
            key = ask(
                "OpenRouter API key", args.openrouter_key, clean_openrouter_key, secret=True, interactive=interactive
            )
            if args.skip_online_checks:
                break
            try:
                check_openrouter_key(key)
                break
            except SetupError as e:
                if not interactive:
                    raise
                print(f"  ✗ {e}")
                args.openrouter_key = None
        model = args.model.strip()
        paths = write_config(first, last, key, model, args.api_port)
        gateway: HealthStatus | None = None
        if not args.no_gateway:
            log = Path(paths.home) / "logs" / "slim-gateway.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            api_key = _read_env(Path(paths.env)).api_server_key
            gateway = start_gateway(args.service, args.api_port, api_key, args.gateway_wait, log)
        summary = SetupSummary(ok=True, first_name=first, last_name=last, model=model, paths=paths, gateway=gateway)
    except SetupError as e:
        err = SetupErrorPayload(error=str(e))
        print(err.to_json() if args.json else f"error: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(summary.to_json())
    else:
        print(f"✓ configured {model} via OpenRouter in {summary.paths.home}")
        if summary.gateway is not None:
            print(f"✓ gateway healthy on 127.0.0.1:{args.api_port}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
