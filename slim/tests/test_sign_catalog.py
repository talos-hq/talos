"""The Authenticode signing catalog writes relative, wildcard-escaped paths.

azure/artifact-signing-action resolves each line of unsigned.txt relative to the catalog
file's directory via Resolve-Path. Absolute paths get double-prefixed
(D:\\a\\_temp\\hs-work\\D:\\a\\_temp\\hs-work\\talos\\...) and PowerShell wildcards
(` [ ] * ?) must be backtick-escaped so Resolve-Path treats them literally.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path, PureWindowsPath

SLIM = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SLIM))

import build_bundle  # noqa: E402


class SignCatalogTests(unittest.TestCase):
    def test_wildcard_characters_are_escaped(self) -> None:
        rel = PureWindowsPath(r"talos\tools\bin\[.exe")
        self.assertEqual(build_bundle.catalog_entry(rel), r"talos\tools\bin\`[.exe")
        self.assertEqual(build_bundle.catalog_entry(PureWindowsPath(r"a\[[.exe")), r"a\`[`[.exe")
        self.assertEqual(build_bundle.catalog_entry(PureWindowsPath(r"a\x]y.dll")), r"a\x`]y.dll")
        self.assertEqual(build_bundle.catalog_entry(PureWindowsPath(r"a\b*c?d`e.pyd")), r"a\b`*c`?d``e.pyd")

    def test_ordinary_paths_are_unchanged(self) -> None:
        rel = PureWindowsPath(r"talos\python\Lib\site-packages\_cffi_backend.cp314-win_amd64.pyd")
        self.assertEqual(build_bundle.catalog_entry(rel), str(rel))

    def test_write_unsigned_list_writes_relative_escaped_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve() / "hs-work"
            bundle = work / "talos"
            pyd = bundle / "python" / "Lib" / "site-packages" / "_cffi_backend.cp314-win_amd64.pyd"
            bracket_exe = bundle / "tools" / "bin" / "[.exe"
            for binary in (pyd, bracket_exe):
                binary.parent.mkdir(parents=True, exist_ok=True)
                binary.write_bytes(b"MZ".ljust(64, b"\0"))
            (bundle / "README.txt").write_text("not a binary", encoding="utf-8")

            build_bundle.write_unsigned_list(bundle, work)
            entries = (work / "unsigned.txt").read_text(encoding="utf-8").splitlines()

            expected_pyd = str(Path("talos", "python", "Lib", "site-packages", "_cffi_backend.cp314-win_amd64.pyd"))
            expected_bracket = str(Path("talos", "tools", "bin", "`[.exe"))
            self.assertEqual(sorted(entries), sorted([expected_pyd, expected_bracket]))
            for entry in entries:
                self.assertFalse(os.path.isabs(entry), entry)
                self.assertNotIn(str(work), entry)
            self.assertTrue((work / expected_pyd).is_file())


if __name__ == "__main__":
    unittest.main()
