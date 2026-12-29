#!/usr/bin/env python3
# pyright: strict
"""Stage-1 typed workflow planner for `.github/workflows/slim-bundle.yml`."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from _env import EnvKey, get_env, get_optional


class SlimBundlePlanWire(TypedDict):
    """JSON wire schema emitted by the Stage-1 slim-bundle planner."""

    sign_windows: bool
    is_release_tag: bool


@dataclass(frozen=True, slots=True)
class SlimBundlePlan:
    """Typed Stage-1 decision plan consumed by bundle and release jobs."""

    sign_windows: bool
    is_release_tag: bool

    def to_wire(self) -> SlimBundlePlanWire:
        """Return the typed JSON wire object for GitHub Actions outputs."""
        return {
            "sign_windows": self.sign_windows,
            "is_release_tag": self.is_release_tag,
        }


def compute_plan(event_name: str, ref: str) -> SlimBundlePlan:
    """Compute signing and release-publishing gates from GitHub Actions context.

    Windows Authenticode signing uses an Entra federated credential that is not
    enrolled for `pull_request` subjects (AADSTS7002131), so PR builds run
    unsigned while push/tag/workflow_dispatch builds sign. Releases publish only
    on `refs/tags/v*`.
    """
    return SlimBundlePlan(
        sign_windows=(event_name != "pull_request"),
        is_release_tag=ref.startswith("refs/tags/v"),
    )


def main() -> int:
    """Evaluate GitHub Actions context and emit a single-line JSON plan."""
    plan = compute_plan(
        event_name=get_env(EnvKey.GITHUB_EVENT_NAME),
        ref=get_env(EnvKey.GITHUB_REF),
    )
    payload = json.dumps(plan.to_wire(), separators=(",", ":"), sort_keys=True)
    output_path = get_optional(EnvKey.GITHUB_OUTPUT)
    if output_path:
        with Path(output_path).open("a", encoding="utf-8") as handle:
            handle.write(f"plan={payload}\n")
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
