# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
# SPDX-License-Identifier: MIT
"""Qualified Designer XML declarations are independently verifiable, not automatic confirmations."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OBJECT = "Document.ПеремещениеПроб"
REGISTER = "AccumulationRegister.ОстаткиПроб"
BASE_XML = "Documents/ПеремещениеПроб.xml"
EXT_XML = "extensions/Расш_Пробы/" + BASE_XML
NODE_DECISION = r"""
const fs = require('fs'), assert = require('node:assert/strict');
const decisions = require(process.argv[1]);
(async () => {
  const f = fs.readFileSync(process.argv[2]), r = fs.readFileSync(process.argv[3]);
  const ctx = await decisions.bind(f, r, require('node:crypto').webcrypto.subtle);
  const id = process.argv[4];
  assert.deepEqual(decisions.allowedKinds(ctx, id), ['register_declaration']);
  let journal = decisions.empty(ctx);
  for (const item of JSON.parse(f).findings) {
    const accepted = item.id === id;
    journal = decisions.append(ctx, journal, {
      id: item.id, status: accepted ? 'accepted' : 'unresolved',
      accepted_kind: accepted ? 'register_declaration' : null,
      note: 'Synthetic human decision', at: '2026-12-24T12:00:00Z'
    });
  }
  fs.writeFileSync(process.argv[5], JSON.stringify(journal));
})().catch(error => { console.error(error); process.exit(1); });
"""


def run(script, *args):
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / script), *map(str, args)],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )


def payload(path):
    return json.loads(path.read_text(encoding="utf-8"))


class RegisterDeclarationEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="designer-register-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.export = self.root / "export"
        shutil.copytree(ROOT / "tests/fixtures/passport-demo-dump", self.export)
        self.declaration = self.root / "declaration.json"
        self.declaration.write_text(
            json.dumps(
                {
                    "schema": "1c-export-preflight-declaration",
                    "schema_version": 1,
                    "platform_version": "synthetic",
                    "configuration_version": "synthetic",
                    "active_extensions": [{"name": "Расш_Пробы", "version": "synthetic", "path": "extensions/Расш_Пробы"}],
                }
            ),
            encoding="utf-8",
        )
        self.capture = self.root / "capture.json"
        self.out = self.root / "out"

    def collect(self):
        result = run(
            "35_export_preflight.py",
            "capture",
            "--export-root",
            self.export,
            "--declaration",
            self.declaration,
            "--output",
            self.capture,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result = run(
            "33_collect_passport_review.py",
            "--document",
            OBJECT,
            "--export-root",
            self.export,
            "--saved-responses",
            ROOT / "tests/fixtures/passport-review-mcp",
            "--preflight",
            self.capture,
            "--snapshot-id",
            "test",
            "--snapshot-date",
            "2026-12-24",
            "--output",
            self.out,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = payload(self.out / "findings.json")
        self.assertTrue(all(f["status"] == "draft" for f in data["findings"]))
        return next(f for f in data["findings"] if f["kind"] == "register_declaration" and f["register"] == REGISTER)

    def row(self, item):
        return next(r for r in payload(self.out / "link-check.json")["results"] if r["id"] == item["id"])

    def test_actual_collector_ui_journal_finalizer(self):
        before = {p.relative_to(self.export): p.read_bytes() for p in self.export.rglob("*") if p.is_file()}
        finding = self.collect()
        self.assertEqual(finding.get("path"), BASE_XML)
        self.assertEqual(finding.get("owner"), "base")
        self.assertEqual(finding.get("line_start"), 14)
        self.assertEqual(finding.get("quote"), before[Path(BASE_XML)].decode().splitlines()[13])
        self.assertTrue(all(self.row(finding)[field]["status"] == "match" for field in ("text", "files", "owner")))
        if shutil.which("node") is None:
            self.skipTest("Node is unavailable")
        journal = self.root / "journal.json"
        js = subprocess.run(
            [
                "node",
                "-e",
                NODE_DECISION,
                str(ROOT / "prototypes/workbench-desktop/decision-core.js"),
                str(self.out / "findings.json"),
                str(self.out / "link-check.json"),
                finding["id"],
                str(journal),
            ],
            text=True,
            capture_output=True,
        )
        self.assertEqual(js.returncode, 0, js.stderr)
        final = self.root / "final.md"
        result = run(
            "35_finalize_operator_passport.py",
            "--findings",
            self.out / "findings.json",
            "--link-check",
            self.out / "link-check.json",
            "--journal",
            journal,
            "--output-passport",
            final,
            "--output-journal",
            self.root / "application.md",
            "--export-root",
            self.export,
            "--manifest",
            self.out / "citation-files.json",
            "--module-map",
            self.out / "module-map.json",
            "--preflight",
            self.capture,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ИТОГОВЫЙ", final.read_text(encoding="utf-8"))
        self.assertEqual(before, {p.relative_to(self.export): p.read_bytes() for p in self.export.rglob("*") if p.is_file()})

    def test_declared_extension_only_has_distinct_owner(self):
        base = self.export / BASE_XML
        ext = self.export / EXT_XML
        txt = base.read_text(encoding="utf-8")
        register_line = next(line for line in txt.splitlines() if REGISTER in line)
        base.write_text(txt.replace(register_line + "\n", ""), encoding="utf-8")
        ext_txt = ext.read_text(encoding="utf-8").replace(
            "<MetaDataObject>",
            '<MetaDataObject xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">',
        )
        ext.write_text(
            ext_txt.replace("</Properties>", "<RegisterRecords>\n" + register_line + "\n</RegisterRecords>\n</Properties>"),
            encoding="utf-8",
        )
        finding = self.collect()
        self.assertEqual(finding.get("path"), EXT_XML)
        self.assertEqual(finding.get("owner"), "extension")
        self.assertEqual(finding.get("extension_name"), "extensions/Расш_Пробы")
        self.assertEqual(self.row(finding)["owner"]["status"], "match")

    def test_missing_configuration_membership_does_not_attach_evidence(self):
        config = self.export / "Configuration.xml"
        txt = config.read_text(encoding="utf-8")
        config.write_text(txt.replace("<Document>ПеремещениеПроб</Document>", ""), encoding="utf-8")
        finding = self.collect()
        self.assertNotIn("path", finding)
        self.assertNotEqual(self.row(finding)["owner"]["status"], "match")

    def test_same_register_in_base_and_extension_is_not_assigned_to_a_guessed_owner(self):
        base = self.export / BASE_XML
        ext = self.export / EXT_XML
        register_line = next(line for line in base.read_text(encoding="utf-8").splitlines() if REGISTER in line)
        txt = ext.read_text(encoding="utf-8").replace(
            "<MetaDataObject>",
            '<MetaDataObject xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">',
        )
        ext.write_text(
            txt.replace("</Properties>", "<RegisterRecords>\n" + register_line + "\n</RegisterRecords>\n</Properties>"),
            encoding="utf-8",
        )
        finding = self.collect()
        self.assertNotIn("path", finding)
        self.assertNotEqual(self.row(finding)["owner"]["status"], "match")

    def test_new_evidence_cannot_match_without_qualified_capture_even_with_xml_module_map(self):
        finding = self.collect()
        self.assertEqual(finding.get("path"), BASE_XML)
        fake_map = self.root / "fake-map.json"
        fake_map.write_text(
            json.dumps({"modules": [{"code_path": BASE_XML, "extension_name": "", "module_type": "ObjectMetadata"}]}),
            encoding="utf-8",
        )
        report = self.root / "unqualified.json"
        checked = run(
            "31_check_passport_links.py",
            self.out / "findings.json",
            "--export-root",
            self.export,
            "--manifest",
            self.out / "citation-files.json",
            "--module-map",
            fake_map,
            "--output",
            report,
        )
        self.assertEqual(checked.returncode, 0, checked.stderr)
        row = next(r for r in payload(report)["results"] if r["id"] == finding["id"])
        self.assertEqual(row["owner"]["status"], "not_checked")

    def test_duplicate_item_does_not_attach_evidence(self):
        base = self.export / BASE_XML
        txt = base.read_text(encoding="utf-8")
        register_line = next(line for line in txt.splitlines() if REGISTER in line)
        base.write_text(txt.replace(register_line, register_line + "\n" + register_line), encoding="utf-8")
        finding = self.collect()
        self.assertNotIn("path", finding)
        self.assertNotEqual(self.row(finding)["owner"]["status"], "match")

    def test_dtd_and_entity_do_not_attach_evidence(self):
        base = self.export / BASE_XML
        txt = base.read_text(encoding="utf-8")
        base.write_text(
            txt.replace(
                "<MetaDataObject ", '<!DOCTYPE MetaDataObject [<!ENTITY item "' + REGISTER + '">]>\n<MetaDataObject '
            ).replace(REGISTER + "</xr:Item>", "&item;</xr:Item>"),
            encoding="utf-8",
        )
        finding = self.collect()
        self.assertNotIn("path", finding)
        self.assertNotEqual(self.row(finding)["owner"]["status"], "match")

    def test_wrong_owner_or_register_cannot_pass_fresh_check(self):
        finding = self.collect()
        self.assertEqual(finding.get("path"), BASE_XML)
        original = payload(self.out / "findings.json")
        for label, updates in (
            ("owner", {"owner": "extension", "extension_name": "extensions/Расш_Пробы"}),
            ("register", {"register": "InformationRegister.Fake"}),
            ("document", None),
            (
                "range",
                {
                    "line_start": 15,
                    "line_end": 15,
                    "quote": (self.export / BASE_XML).read_text(encoding="utf-8").splitlines()[14],
                },
            ),
        ):
            fresh = json.loads(json.dumps(original))
            target = next(f for f in fresh["findings"] if f["id"] == finding["id"])
            if updates is None:
                fresh["object"]["full_name"] = "Document.Fake"
            else:
                target.update(updates)
            fp = self.root / (label + ".json")
            fp.write_text(json.dumps(fresh, ensure_ascii=False), encoding="utf-8")
            report = self.root / (label + "-report.json")
            checked = run(
                "31_check_passport_links.py",
                fp,
                "--export-root",
                self.export,
                "--manifest",
                self.out / "citation-files.json",
                "--module-map",
                self.out / "module-map.json",
                "--preflight",
                self.capture,
                "--output",
                report,
            )
            self.assertEqual(checked.returncode, 0, checked.stderr)
            row = next(r for r in payload(report)["results"] if r["id"] == finding["id"])
            self.assertNotEqual(row["owner"]["status"], "match", label)

    def test_source_change_invalidates_bound_capture(self):
        finding = self.collect()
        self.assertEqual(finding.get("path"), BASE_XML)
        with (self.export / BASE_XML).open("ab") as stream:
            stream.write(b"\n")
        report = self.root / "stale.json"
        checked = run(
            "31_check_passport_links.py",
            self.out / "findings.json",
            "--export-root",
            self.export,
            "--manifest",
            self.out / "citation-files.json",
            "--module-map",
            self.out / "module-map.json",
            "--preflight",
            self.capture,
            "--output",
            report,
        )
        self.assertNotEqual(checked.returncode, 0)
        self.assertFalse(report.exists())


if __name__ == "__main__":
    unittest.main()
