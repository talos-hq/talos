"""Guardrails for typed env access, slim/env.json parity, and anti-hazard invariants in slim/."""

from __future__ import annotations

import ast
import dataclasses
import json
import os
import unittest
from enum import Enum
from pathlib import Path

import build_bundle
import ci_plan
import pe_signatures
import setup
import smoke_test
import update
from _env import EnvKey, HostOS, child_env, flag, get_env, get_int, parse_bool

SLIM = Path(__file__).resolve().parent.parent

_RAW_ENV_ATTRS = frozenset({"environ", "environb", "getenv", "getenvb", "putenv", "unsetenv"})


def _prod_slim_files() -> list[Path]:
    return sorted(p for p in SLIM.glob("*.py") if p.name != "_env.py")


class SlimEnvHygieneTests(unittest.TestCase):
    def test_no_raw_os_env_calls_outside_env_adapter(self) -> None:
        offenders: list[str] = []
        for path in _prod_slim_files():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "os"
                    and node.attr in _RAW_ENV_ATTRS
                ):
                    offenders.append(f"{path.name}:{node.lineno}: os.{node.attr}")
                if isinstance(node, ast.ImportFrom) and node.module == "os":
                    for alias in node.names:
                        if alias.name in _RAW_ENV_ATTRS:
                            offenders.append(f"{path.name}:{node.lineno}: from os import {alias.name}")
        self.assertEqual(offenders, [], f"raw env access outside slim/_env.py: {offenders}")

    def test_no_raw_platform_probes_outside_env_adapter(self) -> None:
        offenders: list[str] = []
        for path in _prod_slim_files():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    if node.value.id == "os" and node.attr == "name":
                        offenders.append(f"{path.name}:{node.lineno}: os.name")
                    if node.value.id == "sys" and node.attr == "platform":
                        offenders.append(f"{path.name}:{node.lineno}: sys.platform")
        self.assertEqual(offenders, [], f"raw platform probe outside slim/_env.py: {offenders}")

    def test_env_json_matches_env_key_enum(self) -> None:
        doc = json.loads((SLIM / "env.json").read_text(encoding="utf-8"))
        keys = doc["keys"]
        self.assertIsInstance(keys, list)
        json_names = {entry["name"] for entry in keys}
        enum_names = {key.value for key in EnvKey}
        self.assertEqual(json_names, enum_names)
        for entry in keys:
            for field_name in ("name", "symbol", "kind", "type", "owner", "visibility", "help"):
                self.assertIn(field_name, entry)
            self.assertIn("default", entry)
            self.assertEqual(entry["kind"], entry["type"])
            self.assertIn(entry["owner"], ("owned", "foreign"))
            self.assertIn(entry["visibility"], ("public", "internal"))

    def test_parse_bool_and_env_helpers(self) -> None:
        for truthy in ("1", "true", "TRUE", "yes", "on", " True "):
            self.assertTrue(parse_bool(truthy), truthy)
        for falsy in ("0", "false", "FALSE", "no", "off", "", None, "invalid"):
            self.assertFalse(parse_bool(falsy), repr(falsy))
        self.assertTrue(parse_bool(None, default=True))
        self.assertTrue(parse_bool("", default=True))

        saved_flag = os.environ.get(EnvKey.LINT_NO_CACHE.value)
        saved_port = os.environ.get(EnvKey.HS_API_PORT.value)
        try:
            os.environ[EnvKey.LINT_NO_CACHE.value] = "yes"
            self.assertTrue(flag(EnvKey.LINT_NO_CACHE))
            os.environ[EnvKey.LINT_NO_CACHE.value] = "0"
            self.assertFalse(flag(EnvKey.LINT_NO_CACHE))
            os.environ[EnvKey.HS_API_PORT.value] = "9001"
            self.assertEqual(get_int(EnvKey.HS_API_PORT, 8642), 9001)
            self.assertEqual(get_env(EnvKey.HS_API_PORT), "9001")

            built = child_env(
                {EnvKey.TALOS: "1"},
                unset=(EnvKey.PYTHONPATH,),
                base={"PYTHONPATH": "/tmp/x", "KEEP": "ok"},
            )
            self.assertEqual(built["TALOS"], "1")
            self.assertEqual(built["KEEP"], "ok")
            self.assertNotIn("PYTHONPATH", built)
        finally:
            if saved_flag is None:
                os.environ.pop(EnvKey.LINT_NO_CACHE.value, None)
            else:
                os.environ[EnvKey.LINT_NO_CACHE.value] = saved_flag
            if saved_port is None:
                os.environ.pop(EnvKey.HS_API_PORT.value, None)
            else:
                os.environ[EnvKey.HS_API_PORT.value] = saved_port

    def test_domain_enums_are_plain_enums(self) -> None:
        for enum_cls in (
            EnvKey,
            HostOS,
            build_bundle.Target,
            build_bundle.Arch,
            build_bundle.PackageName,
            setup.DotEnvKey,
            setup.HealthState,
        ):
            self.assertTrue(issubclass(enum_cls, Enum))
            self.assertFalse(issubclass(enum_cls, str), f"{enum_cls.__name__} must not subclass str")

    def test_domain_records_are_frozen_dataclasses(self) -> None:
        for cls in (
            setup.ConfigPaths,
            setup.DotEnvValues,
            setup.HealthExtraItem,
            setup.HealthStatus,
            setup.GatewayRestartSummary,
            setup.SetupSummary,
            setup.SetupErrorPayload,
            build_bundle.ArtifactPin,
            build_bundle.BundleManifest,
            build_bundle.HostKey,
            ci_plan.SlimBundlePlan,
            pe_signatures.SignatureScan,
            update.BundleInfo,
            smoke_test.SmokeSetupSummary,
        ):
            self.assertTrue(dataclasses.is_dataclass(cls), cls.__name__)
            self.assertTrue(
                cls.__dataclass_params__.frozen,  # pyright: ignore[reportAttributeAccessIssue]
                f"{cls.__name__} must be frozen",
            )


if __name__ == "__main__":
    unittest.main()
