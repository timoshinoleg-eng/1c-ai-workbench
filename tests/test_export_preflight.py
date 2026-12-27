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
MAIN_XML = b'<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses"><Configuration><Properties><Name>synthetic-main</Name></Properties><ChildObjects/></Configuration></MetaDataObject>\r\n'
EXT_XML = '<MetaDataObject><Configuration><Properties><Name>Расш_Склад</Name></Properties><ChildObjects/></Configuration></MetaDataObject>\n'.encode("utf-8")


class ExportPreflightTestCase(unittest.TestCase):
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
        (self.export / "Configuration.xml").write_bytes(MAIN_XML)
        module = self.export / "CommonModules" / "Общий" / "Ext"
        module.mkdir(parents=True)
        (module / "Module.bsl").write_bytes("СИНТЕТИЧЕСКИЙ_BSL_НЕ_В_ОТЧЁТ\r\n".encode())
        extension = self.export / "extensions" / "Расш_Склад"
        extension.mkdir(parents=True)
        (extension / "Configuration.xml").write_bytes(EXT_XML)

    def read_report(self, path: Path | None = None) -> dict:
        target = path or self.output
        self.assertTrue(target.is_file(), "JSON-отчёт не создан")
        return json.loads(target.read_text(encoding="utf-8"))


class ExportPreflightCaptureTests(ExportPreflightTestCase):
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
        (self.export / "Configuration.xml").write_bytes(MAIN_XML)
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
        (self.export / "Configuration.xml").write_bytes(MAIN_XML)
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
        self.assertEqual(self.read_report()["file_count"], self.read_report()["manifest"]["file_count"])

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
        (self.export / "Configuration.xml").write_bytes(MAIN_XML)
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
                # The platform may prohibit symlink creation; skip explicitly below.
                linked_target = False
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
        (self.export / "Configuration.xml").write_bytes(MAIN_XML)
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


class ExportPreflightVerifyTests(ExportPreflightTestCase):
    def capture_baseline(self, with_declaration: bool = True) -> bytes:
        self.make_valid_export()
        if with_declaration:
            self.write_declaration()
        arguments: list[object] = ["capture", "--export-root", self.export]
        if with_declaration:
            arguments.extend(["--declaration", self.declaration])
        arguments.extend(["--output", self.output])
        result = self.run_cli(*arguments)
        self.assertEqual(result.returncode, 0 if with_declaration else 2, result.stderr)
        return self.output.read_bytes()

    def run_verify(self, output: Path | None = None, baseline: Path | None = None) -> subprocess.CompletedProcess[str]:
        return self.run_cli(
            "verify",
            "--export-root",
            self.export,
            "--baseline",
            baseline or self.output,
            "--output",
            output or self.home / "результаты проверки" / "verify.json",
        )

    def test_unchanged_snapshot_preserves_baseline_and_sources(self) -> None:
        baseline_before = self.capture_baseline()
        sources_before = {path.relative_to(self.export).as_posix(): path.read_bytes() for path in self.export.rglob("*") if path.is_file()}
        verified = self.home / "результаты проверки" / "verify.json"

        result = self.run_verify()

        self.assertEqual(result.returncode, 0, result.stderr)
        report = self.read_report(verified)
        baseline = self.read_report(self.output)
        self.assertEqual(report["status"], "unchanged")
        self.assertTrue(report["completeness_confirmed"])
        self.assertEqual(report["changes"], {"added": [], "removed": [], "modified": []})
        self.assertEqual(report["baseline_manifest_sha256"], baseline["manifest"]["sha256"])
        self.assertEqual(report["current_manifest_sha256"], baseline["manifest"]["sha256"])
        self.assertEqual(self.output.read_bytes(), baseline_before)
        sources_after = {path.relative_to(self.export).as_posix(): path.read_bytes() for path in self.export.rglob("*") if path.is_file()}
        self.assertEqual(sources_after, sources_before)

    def test_added_file_is_detected(self) -> None:
        self.capture_baseline()
        added = self.export / "CommonModules" / "Общий" / "Ext" / "New.bsl"
        added.write_bytes(b"synthetic-added")

        result = self.run_verify()

        self.assertEqual(result.returncode, 2, result.stderr)
        report = self.read_report(self.home / "результаты проверки" / "verify.json")
        self.assertEqual(report["status"], "snapshot_changed")
        self.assertFalse(report["completeness_confirmed"])
        self.assertEqual(report["changes"]["added"], ["CommonModules/Общий/Ext/New.bsl"])
        self.assertEqual(report["changes"]["removed"], [])
        self.assertEqual(report["changes"]["modified"], [])

    def test_removed_file_is_detected(self) -> None:
        self.capture_baseline()
        (self.export / "CommonModules" / "Общий" / "Ext" / "Module.bsl").unlink()

        result = self.run_verify()

        self.assertEqual(result.returncode, 2, result.stderr)
        report = self.read_report(self.home / "результаты проверки" / "verify.json")
        self.assertEqual(report["status"], "snapshot_changed")
        self.assertEqual(report["changes"]["removed"], ["CommonModules/Общий/Ext/Module.bsl"])

    def test_modified_file_is_detected_even_at_same_size(self) -> None:
        self.capture_baseline()
        configuration = self.export / "Configuration.xml"
        before = configuration.read_bytes()
        self.assertIn(b"main", before)
        configuration.write_bytes(before.replace(b"main", b"MAIN"))
        self.assertEqual(configuration.stat().st_size, len(before))

        result = self.run_verify()

        self.assertEqual(result.returncode, 2, result.stderr)
        report = self.read_report(self.home / "результаты проверки" / "verify.json")
        self.assertEqual(report["status"], "snapshot_changed")
        self.assertEqual(report["changes"]["modified"], ["Configuration.xml"])
        self.assertNotEqual(report["baseline_manifest_sha256"], report["current_manifest_sha256"])

    def test_unavailable_current_file_is_distinct_from_drift(self) -> None:
        self.capture_baseline()
        configuration = self.export / "Configuration.xml"
        configuration.unlink()
        configuration.mkdir()

        result = self.run_verify()

        self.assertEqual(result.returncode, 2, result.stderr)
        report = self.read_report(self.home / "результаты проверки" / "verify.json")
        self.assertEqual(report["status"], "file_unavailable")
        self.assertTrue(any(issue["code"] == "configuration_not_regular_file" for issue in report["issues"]))

    def test_unconfirmed_baseline_does_not_become_confirmed(self) -> None:
        self.capture_baseline(with_declaration=False)

        result = self.run_verify()

        self.assertEqual(result.returncode, 2, result.stderr)
        report = self.read_report(self.home / "результаты проверки" / "verify.json")
        self.assertEqual(report["status"], "unchanged")
        self.assertFalse(report["completeness_confirmed"])
        self.assertEqual(report["baseline_status"], "extension_activity_unknown")

    def test_malicious_baseline_path_is_rejected(self) -> None:
        self.capture_baseline()
        baseline = self.read_report()
        baseline["manifest"]["files"].append({"path": "../outside.bsl", "size": 1, "sha256": "0" * 64})
        self.output.write_text(json.dumps(baseline, ensure_ascii=False), encoding="utf-8")

        result = self.run_verify()

        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.home / "результаты проверки" / "verify.json").exists())

    def test_invalid_baseline_digest_is_rejected(self) -> None:
        self.capture_baseline()
        baseline = self.read_report()
        baseline["manifest"]["sha256"] = "0" * 64
        self.output.write_text(json.dumps(baseline, ensure_ascii=False), encoding="utf-8")

        result = self.run_verify()

        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.home / "результаты проверки" / "verify.json").exists())

    def test_wrong_baseline_schema_is_rejected(self) -> None:
        self.capture_baseline()
        baseline = self.read_report()
        baseline["schema"] = "wrong"
        self.output.write_text(json.dumps(baseline, ensure_ascii=False), encoding="utf-8")

        result = self.run_verify()

        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.home / "результаты проверки" / "verify.json").exists())

    def test_verify_does_not_overwrite_existing_report(self) -> None:
        self.capture_baseline()
        verified = self.home / "результаты проверки" / "verify.json"
        verified.write_bytes(b"previous-verification")

        result = self.run_verify()

        self.assertEqual(result.returncode, 1)
        self.assertEqual(verified.read_bytes(), b"previous-verification")

    def test_repeat_verify_requires_new_output(self) -> None:
        self.capture_baseline()
        verified = self.home / "результаты проверки" / "verify.json"
        first = self.run_verify()
        self.assertEqual(first.returncode, 0, first.stderr)
        before = verified.read_bytes()

        second = self.run_verify()

        self.assertEqual(second.returncode, 1)
        self.assertEqual(verified.read_bytes(), before)

    def test_verify_report_inside_export_is_rejected(self) -> None:
        self.capture_baseline()
        inside = self.export / "reports" / "verify.json"

        result = self.run_verify(output=inside)

        self.assertEqual(result.returncode, 1)
        self.assertFalse(inside.exists())


class ExportPreflightP0Tests(ExportPreflightTestCase):
    def capture(self, root: Path | None = None, output: Path | None = None):
        return self.run_cli("capture", "--export-root", root or self.export, "--declaration", self.declaration, "--output", output or self.output)

    def link_dir(self, link: Path, target: Path) -> None:
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError:
            if os.name == "nt":
                if subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True).returncode == 0:
                    return
            self.skipTest("symlink/junction unavailable")

    def test_bad_configuration_xml_is_not_qualified(self):
        self.write_declaration([])
        for i, data in enumerate([b"", b"not XML", b"<MetaDataObject/>", b"<MetaDataObject><Catalog/></MetaDataObject>"]):
            (self.export / "Configuration.xml").write_bytes(data)
            result = self.capture(output=self.home / f"bad-{i}.json")
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(self.read_report(self.home / f"bad-{i}.json")["completeness_confirmed"])

    def test_extension_configuration_identity_is_checked(self):
        self.make_valid_export()
        self.write_declaration()
        (self.export / "extensions" / "Расш_Склад" / "Configuration.xml").write_bytes(MAIN_XML)
        self.assertNotEqual(self.capture().returncode, 0)
        self.assertFalse(self.read_report()["completeness_confirmed"])

    def test_undeclared_extension_export_not_qualified(self):
        self.make_valid_export()
        self.write_declaration([])
        self.assertNotEqual(self.capture().returncode, 0)
        self.assertFalse(self.read_report()["completeness_confirmed"])

    def test_mixed_edt_and_xml_is_not_qualified(self):
        self.make_valid_export()
        self.write_declaration()
        (self.export / "Configuration.mdo").write_bytes(b"EDT")
        self.assertEqual(self.capture().returncode, 2)
        self.assertEqual(self.read_report()["status"], "unsupported_format")

    def test_root_link_and_linked_parent_rejected(self):
        self.make_valid_export()
        self.write_declaration()
        linked_root = self.home / "linked-root"
        linked_parent = self.home / "linked-parent"
        self.link_dir(linked_root, self.export)
        self.link_dir(linked_parent, self.export.parent)
        for i, root in enumerate([linked_root, linked_parent / self.export.name]):
            result = self.capture(root=root, output=self.home / f"link-{i}.json")
            self.assertNotEqual(result.returncode, 0)
            if (self.home / f"link-{i}.json").exists():
                self.assertFalse(self.read_report(self.home / f"link-{i}.json")["completeness_confirmed"])

    def test_root_link_cannot_write_report_into_underlying_export(self):
        self.make_valid_export()
        self.write_declaration()
        linked_root = self.home / "linked-root"
        self.link_dir(linked_root, self.export)
        output = self.export / "must-not-write.json"
        result = self.capture(root=linked_root, output=output)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output.exists())

    def test_dangling_output_link_rejected(self):
        self.make_valid_export()
        self.write_declaration()
        victim = self.home / "must-not-be-created.json"
        linked = self.home / "output-link.json"
        try:
            linked.symlink_to(victim)
        except OSError:
            self.skipTest("symlink unavailable")
        self.assertEqual(self.capture(output=linked).returncode, 1)
        self.assertFalse(victim.exists())
        self.assertTrue(linked.is_symlink())

    def test_tampered_status_cannot_promote_incomplete_baseline(self):
        self.make_valid_export()
        self.assertEqual(self.run_cli("capture", "--export-root", self.export, "--output", self.output).returncode, 2)
        baseline = self.read_report()
        baseline["status"] = "ok"
        baseline["completeness_confirmed"] = True
        self.output.write_text(json.dumps(baseline), encoding="utf-8")
        verified = self.home / "verify.json"
        result = self.run_cli("verify", "--export-root", self.export, "--baseline", self.output, "--output", verified)
        self.assertNotEqual(result.returncode, 0)
        if verified.exists():
            self.assertFalse(self.read_report(verified)["completeness_confirmed"])

    def test_copy_only_manifest_bytes_and_reject_changed_source(self):
        from scripts.export_safety import UnsafeExportPath, copy_verified_snapshot

        self.make_valid_export()
        self.write_declaration()
        self.assertEqual(self.capture().returncode, 0)
        rows = self.read_report()["manifest"]["files"]
        (self.export / "not-in-manifest.txt").write_bytes(b"do not copy")
        dest = self.home / "mirror"
        copy_verified_snapshot(self.export, dest, rows)
        self.assertFalse((dest / "not-in-manifest.txt").exists())
        for row in rows:
            self.assertEqual(hashlib.sha256((dest / row["path"]).read_bytes()).hexdigest(), row["sha256"])
        (self.export / "Configuration.xml").write_bytes(MAIN_XML + b" ")
        bad = self.home / "bad-mirror"
        with self.assertRaises(UnsafeExportPath):
            copy_verified_snapshot(self.export, bad, rows)

    def test_copy_rejects_link_substitution(self):
        from scripts.export_safety import UnsafeExportPath, copy_verified_snapshot

        self.make_valid_export()
        self.write_declaration()
        self.assertEqual(self.capture().returncode, 0)
        rows = self.read_report()["manifest"]["files"]
        folder = self.export / "CommonModules"
        outside = self.home / "outside"
        folder.rename(outside)
        self.link_dir(folder, outside)
        with self.assertRaises(UnsafeExportPath):
            copy_verified_snapshot(self.export, self.home / "mirror", rows)


if __name__ == "__main__":
    unittest.main()
