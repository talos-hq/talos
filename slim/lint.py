#!/usr/bin/env python3
"""Fork-scoped Python lint for slim/ via `soldr lint python` + `zccache fp`.

Runs `soldr lint python --check` strictly against fork-owned `slim/` without
touching or scanning upstream NousResearch/hermes-agent files or root ruff.toml.
Uses client-side `zccache fp --cache-file .cache/soldr-lint-fp.json` for sub-second
no-op hits.

Usage:
    ./lint                  # cached `soldr lint python --check` over slim/
    ./lint --no-cache       # bypass zccache fp cache
    ./lint --fix            # format slim/ via `soldr lint python --fix`
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from _env import EnvKey, flag

REPO_ROOT = Path(__file__).resolve().parent.parent
SLIM_DIR = REPO_ROOT / "slim"
CACHE_FILE = REPO_ROOT / ".cache" / "soldr-lint-fp.json"
EXCLUDES = ("__pycache__", ".pytest_cache", ".ruff_cache")
PYRIGHTER_WHEEL = "https://github.com/forge-ci/pyrighter/releases/download/v0.4.0/pyrighter-0.4.0-py3-none-any.whl"


def _stage_slim(stage_root: Path) -> list[Path]:
    """Copy slim/**/*.py into an isolated dir outside `.git` so `soldr lint python`
    scopes strictly to fork-owned `slim/` and does not pick up upstream `ruff.toml`.
    """
    dst_slim = stage_root / "slim"
    rel_files: list[Path] = []
    for src in sorted(SLIM_DIR.rglob("*.py")):
        if any(part in EXCLUDES for part in src.parts):
            continue
        rel = src.relative_to(SLIM_DIR)
        out = dst_slim / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, out)
        rel_files.append(rel)

    base_pyproject = (SLIM_DIR / "pyproject.toml").read_text(encoding="utf-8")
    extra_paths = json.dumps([str(dst_slim), str(REPO_ROOT)])
    (stage_root / "pyproject.toml").write_text(
        f"{base_pyproject.rstrip()}\nextraPaths = {extra_paths}\n",
        encoding="utf-8",
    )
    (stage_root / "Cargo.toml").write_text(
        '[workspace]\nmembers = []\n\n[workspace.metadata.soldr.lint]\nsteps = ["python"]\n'
        'python = { basedpyright = { mode = "off" } }\n',
        encoding="utf-8",
    )
    return rel_files


def _sync_back(stage_root: Path, rel_files: list[Path]) -> None:
    dst_slim = stage_root / "slim"
    for rel in rel_files:
        staged = dst_slim / rel
        orig = SLIM_DIR / rel
        if staged.exists() and staged.read_bytes() != orig.read_bytes():
            shutil.copy2(staged, orig)


def _fp_cmd(subcommand: str) -> list[str]:
    return [
        "zccache",
        "fp",
        "--cache-file",
        str(CACHE_FILE),
        "--cache-type",
        "two-layer",
        subcommand,
    ]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    no_cache = flag(EnvKey.LINT_NO_CACHE)
    fix_mode = False
    soldr_args: list[str] = []

    for arg in args:
        if arg == "--no-cache":
            no_cache = True
        elif arg == "--fix":
            fix_mode = True
            soldr_args.append(arg)
        else:
            soldr_args.append(arg)

    if not fix_mode and "--check" not in soldr_args:
        soldr_args.append("--check")

    has_filter = "--only" in soldr_args or "--skip" in soldr_args
    use_fp = (not no_cache) and (not fix_mode) and (not has_filter) and (shutil.which("zccache") is not None)

    if use_fp:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        check_cmd = [
            *_fp_cmd("check"),
            "--root",
            str(SLIM_DIR),
            "--ext",
            "py",
            "--ext",
            "toml",
        ]
        for exc in EXCLUDES:
            check_cmd.extend(["--exclude", exc])
        fp_check = subprocess.run(check_cmd, cwd=REPO_ROOT, check=False)
        if fp_check.returncode == 1:
            print("lint: slim/ up to date (zccache fp cache hit)")
            return 0

    if shutil.which("soldr") is None:
        print("lint: error: `soldr` is required on PATH (install via `uv tool install soldr`)", file=sys.stderr)
        return 127

    with tempfile.TemporaryDirectory(prefix="talos-lint-") as tmp:
        stage_root = Path(tmp)
        rel_files = _stage_slim(stage_root)
        proc = subprocess.run(["soldr", "lint", "python", *soldr_args], cwd=stage_root, check=False)
        lint_rc = proc.returncode
        if lint_rc == 0 and not fix_mode:
            pyrighter = subprocess.run(
                [
                    "uv",
                    "tool",
                    "run",
                    "--isolated",
                    "--no-config",
                    "--from",
                    PYRIGHTER_WHEEL,
                    "pyrighter",
                    "--project",
                    str(stage_root / "pyproject.toml"),
                    "--baselinemode",
                    "discard",
                ],
                cwd=stage_root,
                check=False,
            )
            lint_rc = pyrighter.returncode
        if fix_mode:
            _sync_back(stage_root, rel_files)

    if use_fp:
        if lint_rc == 0:
            subprocess.run(_fp_cmd("mark-success"), cwd=REPO_ROOT, check=False)
        else:
            subprocess.run(_fp_cmd("mark-failure"), cwd=REPO_ROOT, check=False)

    return lint_rc


if __name__ == "__main__":
    sys.exit(main())
