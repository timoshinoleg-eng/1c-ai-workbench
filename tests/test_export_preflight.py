# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "35_export_preflight.py"


class ExportPreflightCaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="preflight-тест-")
        self.home = Path(self.temporary.name)
        self.export = self.home / "Выгрузка клиента" / "Основная конфигурация"
        self.export.mkdir(parents=True)
        self.declaration = self.home / "операторская декларация.json"
        self.output = self.home / "результаты проверки" / "capture.json"

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def run_cli(self, *arguments: object) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *(os.fspath(argument) for argument in arguments)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    def write_declaration(self, extensions: list[dict[str, str]] | None = None) -> None:
        payload = {
            "schema": "1c-export-preflight-declaration",
            "schema_version": 1,
            "platform_version": "8.3.25.1000",
            "configuration_version": "1.2.3.4",
            "active_extensions": [
                {"name": "Расш_Склад", "version": "2.0.1.0", "path": "extensions/Расш_Склад"}
            ]
            if extensions is None
            else extensions,
        }
        self.declaration.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def make_valid_export(self) -> None:
        (self.export / "Configuration.xml").write_bytes(b"<MetaDataObject>synthetic-main</MetaDataObject>\r\n")
        module = self.export / "CommonModules" / "Общий" / "Ext"
        module.mkdir(parents=True)
        (module / "Module.bsl").write_bytes("СИНТЕТИЧЕСКИЙ_BSL_НЕ_В_ОТЧЁТ\r\n".encode())
        extension = self.export / "extensions" / "Расш_Склад"
        extension.mkdir(parents=True)
        (extension / "Configuration.xml").write_bytes(b"<MetaDataObject>synthetic-extension</MetaDataObject>\n")

    def read_report(self, path: Path | None = None) -> dict:
        target = path or self.output
        self.assertTrue(target.is_file(), "JSON-отчёт не создан")
        return json.loads(target.read_text(encoding="utf-8"))

    def test_valid_capture_is_canonical_and_privacy_safe(self) -> None:
        self.make_valid_export()
        self.write_declaration()

        result = self.run_cli("capture", "--export-root", self.export, "--declaration", self.declaration, "--output", self.output)

        self.assertEqual(result.returncode, 0, result.stderr)
        report = self.read_report()
        self.assertEqual(report["status"], "ok")
        self.assertTrue(report["completeness_confirmed"])
        self.assertEqual(report["file_count"], 3)
        self.assertEqual(report["manifest"]["file_count"], 3)
        self.assertEqual(report["declaration"]["active_extensions"][0]["version"], "2.0.1.0")
        paths = [row["path"] for row in report["manifest"]["files"]]
        self.assertEqual(paths, sorted(paths))
        self.assertIn("CommonModules/Общий/Ext/Module.bsl", paths)
        self.assertIn("extensions/Расш_Склад/Configuration.xml", paths)
        core = {
            "schema": "1c-export-file-manifest",
            "schema_version": 1,
            "files": report["manifest"]["files"],
        }
        canonical = json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.assertEqual(report["manifest"]["sha256"], hashlib.sha256(canonical).hexdigest())
        serialized = json.dumps(report, ensure_ascii=False)
        self.assertNotIn(str(self.export), serialized)
        self.assertNotIn(str(self.output), serialized)
        self.assertNotIn("СИНТЕТИЧЕСКИЙ_BSL_НЕ_В_ОТЧЁТ", serialized)
        self.assertIn("не доказ", report["evidence_limits"]["sha256"].lower())

        second_output = self.home / "результаты проверки" / "capture-second.json"
        second = self.run_cli("capture", "--export-root", self.export, "--declaration", self.declaration, "--output", second_output)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.read_report(second_output)["manifest"]["sha256"], report["manifest"]["sha256"])

    def test_missing_declaration_remains_unconfirmed_with_extension_folder(self) -> None:
        self.make_valid_export()

        result = self.run_cli("capture", "--export-root", self.export, "--output", self.output)

        self.assertEqual(result.returncode, 2, result.stderr)
        report = self.read_report()
        self.assertEqual(report["status"], "extension_activity_unknown")
        self.assertFalse(report["completeness_confirmed"])
        self.assertEqual(report["issues"][0]["code"], "extension_activity_unknown")
        self.assertEqual(report["file_count"], 3)

    def test_explicit_empty_active_extension_list_can_be_valid(self) -> None:
        (self.export / "Configuration.xml").write_bytes(b"synthetic")
        self.write_declaration([])

        result = self.run_cli("capture", "--export-root", self.export, "--declaration", self.declaration, "--output", self.output)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_report()["status"], "ok")

    def test_missing_main_configuration_is_distinct(self) -> None:
        (self.export / "readme.txt").write_bytes(b"not a configuration")
        self.write_declaration([])

        result = self.run_cli("capture", "--export-root", self.export, "--declaration", self.declaration, "--output", self.output)

        self.assertEqual(result.returncode, 2, result.stderr)
        report = self.read_report()
        self.assertEqual(report["status"], "missing_configuration")
        self.assertEqual(report["issues"][0]["path"], "Configuration.xml")

    def test_declared_extension_not_exported_is_distinct(self) -> None:
        (self.export / "Configuration.xml").write_bytes(b"synthetic")
        self.write_declaration()

        result = self.run_cli("capture", "--export-root", self.export, "--declaration", self.declaration, "--output", self.output)

        self.assertEqual(result.returncode, 2, result.stderr)
        report = self.read_report()
        self.assertEqual(report["status"], "declared_extension_missing")
        self.assertEqual(report["issues"][0]["path"], "extensions/Расш_Склад/Configuration.xml")

    def test_edt_project_is_unsupported_not_missing_configuration(self) -> None:
        (self.export / ".project").write_bytes(b"synthetic Eclipse project")
        edt = self.export / "src" / "Configuration"
        edt.mkdir(parents=True)
        (edt / "Configuration.mdo").write_bytes(b"synthetic EDT")
        self.write_declaration([])

        result = self.run_cli("capture", "--export-root", self.export, "--declaration", self.declaration, "--output", self.output)

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.read_report()["status"], "unsupported_format")

    def test_archive_file_is_unsupported(self) -> None:
        archive = self.home / "выгрузка.dt"
        archive.write_bytes(b"not a supported directory export")
        self.write_declaration([])

        result = self.run_cli("capture", "--export-root", archive, "--declaration", self.declaration, "--output", self.output)

        self.assertEqual(result.returncode, 2, result.stderr)
        report = self.read_report()
        self.assertEqual(report["status"], "unsupported_format")
        self.assertEqual(report["file_count"], 0)

    def test_non_regular_configuration_is_file_unavailable(self) -> None:
        (self.export / "Configuration.xml").mkdir()
        self.write_declaration([])

        result = self.run_cli("capture", "--export-root", self.export, "--declaration", self.declaration, "--output", self.output)

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.read_report()["status"], "file_unavailable")

    def test_symlink_or_junction_is_not_followed(self) -> None:
        (self.export / "Configuration.xml").write_bytes(b"synthetic")
        outside = self.home / "внешний каталог"
        outside.mkdir()
        (outside / "secret.bsl").write_bytes(b"OUTSIDE_CONTENT_NEVER_REPORT")
        linked = self.export / "linked-directory"
        linked_target = False
        if os.name == "nt":
            junction = subprocess.run(["cmd", "/c", "mklink", "/J", str(linked), str(outside)], check=False, capture_output=True)
            linked_target = junction.returncode == 0
        if not linked_target:
            try:
                linked.symlink_to(outside, target_is_directory=True)
                linked_target = True
            except OSError:
                pass
        if not linked_target:
            self.skipTest("Платформа не разрешила создать symlink/junction")
        self.write_declaration([])

        result = self.run_cli("capture", "--export-root", self.export, "--declaration", self.declaration, "--output", self.output)

        self.assertEqual(result.returncode, 2, result.stderr)
        report = self.read_report()
        self.assertEqual(report["status"], "file_unavailable")
        self.assertEqual(report["issues"][0]["path"], "linked-directory")
        serialized = json.dumps(report, ensure_ascii=False)
        self.assertNotIn(str(outside), serialized)
        self.assertNotIn("OUTSIDE_CONTENT_NEVER_REPORT", serialized)
        self.assertEqual(report["file_count"], 1)

    def test_traversal_in_declaration_is_rejected_without_report(self) -> None:
        (self.export / "Configuration.xml").write_bytes(b"synthetic")
        self.write_declaration([{"name": "bad", "version": "1", "path": "../outside"}])

        result = self.run_cli("capture", "--export-root", self.export, "--declaration", self.declaration, "--output", self.output)

        self.assertEqual(result.returncode, 1)
        self.assertFalse(self.output.exists())

    def test_report_inside_export_is_rejected_without_source_changes(self) -> None:
        self.make_valid_export()
        self.write_declaration()
        before = {path.relative_to(self.export).as_posix(): path.read_bytes() for path in self.export.rglob("*") if path.is_file()}
        inside = self.export / "reports" / "capture.json"

        result = self.run_cli("capture", "--export-root", self.export, "--declaration", self.declaration, "--output", inside)

        self.assertEqual(result.returncode, 1)
        self.assertFalse(inside.exists())
        after = {path.relative_to(self.export).as_posix(): path.read_bytes() for path in self.export.rglob("*") if path.is_file()}
        self.assertEqual(after, before)

    def test_existing_report_is_never_overwritten(self) -> None:
        self.make_valid_export()
        self.write_declaration()
        self.output.parent.mkdir(parents=True)
        self.output.write_bytes(b"previous-report-must-survive")

        result = self.run_cli("capture", "--export-root", self.export, "--declaration", self.declaration, "--output", self.output)

        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.output.read_bytes(), b"previous-report-must-survive")

    def test_repeat_with_same_output_preserves_first_report(self) -> None:
        self.make_valid_export()
        self.write_declaration()
        first = self.run_cli("capture", "--export-root", self.export, "--declaration", self.declaration, "--output", self.output)
        self.assertEqual(first.returncode, 0, first.stderr)
        before = self.output.read_bytes()

        second = self.run_cli("capture", "--export-root", self.export, "--declaration", self.declaration, "--output", self.output)

        self.assertEqual(second.returncode, 1)
        self.assertEqual(self.output.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
