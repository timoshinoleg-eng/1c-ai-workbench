# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Live, provider-free passport from a public fixture, using the CI-built indexer."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DUMP = ROOT / "tests" / "fixtures" / "passport-demo-dump"
OBJECT = "Document.ПеремещениеПроб"


def run_checked(script: str, *arguments: object) -> None:
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / script),
            *(os.fspath(a) if isinstance(a, Path) else str(a) for a in arguments),
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, result.stdout + "\n" + result.stderr


def test_ci_live_qualified_passport(tmp_path: Path) -> None:
    explicit = os.getenv("BSL_INDEXER")
    if explicit is None:
        if os.getenv("WORKBENCH_REQUIRE_LIVE_PASSPORT") == "1":
            pytest.fail("CI requires the explicitly verified BSL_INDEXER for live passport smoke")
        pytest.skip("live bsl-indexer not provided; synthetic replay is tested separately")
    binary = Path(explicit)
    assert binary.is_file(), "BSL_INDEXER is not a built binary"
    export = tmp_path / "выгрузка проба"
    shutil.copytree(DUMP, export)
    declaration = tmp_path / "declaration.json"
    declaration.write_text(
        json.dumps(
            {
                "schema": "1c-export-preflight-declaration",
                "schema_version": 1,
                "platform_version": "8.3.27",
                "configuration_version": "synthetic",
                "active_extensions": [{"name": "Расш_Пробы", "version": "synthetic", "path": "extensions/Расш_Пробы"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    capture = tmp_path / "capture.json"
    run_checked(
        "35_export_preflight.py", "capture", "--export-root", export, "--declaration", declaration, "--output", capture
    )
    baseline = json.loads(capture.read_bytes())
    assert baseline["completeness_confirmed"] is True
    output = tmp_path / "материалы проверки"
    run_checked(
        "33_collect_passport_review.py",
        "--document",
        OBJECT,
        "--export-root",
        export,
        "--binary",
        binary,
        "--preflight",
        capture,
        "--snapshot-id",
        "live-ci-public-demo",
        "--snapshot-date",
        "2026-12-23",
        "--output",
        output,
    )
    run = json.loads((output / "run.json").read_bytes())
    assert run["mode"] == "live-stdio"
    assert run["binary_sha256"].lower() == hashlib.sha256(binary.read_bytes()).hexdigest()
    assert run["automatic_confirmations"] == 0
    assert run["subscription_request_binding"] == "bound"
    assert run["snapshot_manifest_sha256"] == baseline["manifest"]["sha256"]
    findings = json.loads((output / "findings.json").read_bytes())
    assert findings["object"]["full_name"] == OBJECT
    assert findings["findings"] and all(x["status"] == "draft" for x in findings["findings"])
    rows = [
        x
        for x in findings["findings"]
        if x.get("path") == "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"
        and "Движения.ОстаткиПроб.Добавить()" in x.get("quote", "")
    ]
    assert rows, "public base write candidate absent"
    assert all(x.get("owner") == "base" for x in rows)
    assert all(x.get("procedure") == "ОбработкаПроведения" for x in rows)
    linked = json.loads((output / "link-check.json").read_bytes())
    assert linked["evidence_binding"]["preflight_sha256"] == hashlib.sha256(capture.read_bytes()).hexdigest()
    assert linked["evidence_binding"]["snapshot_manifest_sha256"] == baseline["manifest"]["sha256"]
    assert linked["findings_sha256"] == hashlib.sha256((output / "findings.json").read_bytes()).hexdigest()
    link_by_id = {x["id"]: x for x in linked["results"]}
    assert any(link_by_id[x["id"]]["text"]["status"] == "match" for x in rows)
    assert (output / "review.md").is_file()

    # Exercise the actual JS decision model, not a hand-built Python journal.
    node = shutil.which("node")
    assert node is not None, "Node is required for the live operator contract"
    accepted_id = next(
        x["id"] for x in rows if all(link_by_id[x["id"]][key]["status"] == "match" for key in ("text", "files", "owner"))
    )
    journal = tmp_path / "operator-decisions.json"
    ui = subprocess.run(
        [
            node,
            "-e",
            r"""
const fs = require('node:fs');
const subtle = require('node:crypto').webcrypto.subtle;
const D = require('./prototypes/workbench-desktop/decision-core.js');
const [findings, report, output, accepted] = process.argv.slice(1);
(async () => {
  const f = fs.readFileSync(findings);
  const ctx = await D.bind(f, fs.readFileSync(report), subtle);
  if (!D.allowedKinds(ctx, accepted).includes('direct_write')) throw Error('UI rejects live finding');
  let j = D.empty(ctx);
  for (const {id} of JSON.parse(f).findings) {
    j = D.append(ctx, j, {id, status: id === accepted ? 'accepted' : 'unresolved',
      accepted_kind: id === accepted ? 'direct_write' : null,
      note: 'Synthetic operator decision', at: '2026-12-23T00:00:00.000Z'});
  }
  fs.writeFileSync(output, JSON.stringify(D.parse(ctx, JSON.stringify(j)), null, 2) + '\n');
})().catch(e => { console.error(e); process.exitCode = 1; });
""",
            str(output / "findings.json"),
            str(output / "link-check.json"),
            str(journal),
            accepted_id,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert ui.returncode == 0, ui.stderr
    final = tmp_path / "final.md"
    run_checked(
        "35_finalize_operator_passport.py",
        "--findings",
        output / "findings.json",
        "--link-check",
        output / "link-check.json",
        "--journal",
        journal,
        "--export-root",
        export,
        "--manifest",
        output / "citation-files.json",
        "--module-map",
        output / "module-map.json",
        "--preflight",
        capture,
        "--output-passport",
        final,
        "--output-journal",
        tmp_path / "application.md",
    )
    assert "ИТОГОВЫЙ" in final.read_text(encoding="utf-8")
    assert "ОбработкаПроведения" in final.read_text(encoding="utf-8")


def test_ci_live_owner_aware_defined_types(tmp_path: Path) -> None:
    explicit = os.getenv("BSL_INDEXER")
    if explicit is None:
        if os.getenv("WORKBENCH_REQUIRE_LIVE_PASSPORT") == "1":
            pytest.fail("CI requires the explicitly verified BSL_INDEXER for live subscription smoke")
        pytest.skip("live bsl-indexer not provided")
    binary = Path(explicit)
    assert binary.is_file()
    export = tmp_path / "выгрузка подписок"
    shutil.copytree(ROOT / "tests" / "fixtures" / "passport-review-defined-type", export)
    declaration = tmp_path / "declaration.json"
    declaration.write_text(
        json.dumps(
            {
                "schema": "1c-export-preflight-declaration",
                "schema_version": 1,
                "platform_version": "8.3.27",
                "configuration_version": "synthetic",
                "active_extensions": [{"name": "Расш_Проверка", "version": "synthetic", "path": "extensions/Расш_Проверка"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    capture = tmp_path / "capture.json"
    run_checked(
        "35_export_preflight.py", "capture", "--export-root", export, "--declaration", declaration, "--output", capture
    )
    output = tmp_path / "materials"
    run_checked(
        "33_collect_passport_review.py",
        "--document",
        "Document.ЦелевойДокумент",
        "--export-root",
        export,
        "--binary",
        binary,
        "--preflight",
        capture,
        "--snapshot-id",
        "live-ci-defined-type",
        "--snapshot-date",
        "2026-12-23",
        "--output",
        output,
    )
    run = json.loads((output / "run.json").read_bytes())
    assert run["subscription_request_binding"] == "bound"
    assert run["automatic_confirmations"] == 0
    findings = json.loads((output / "findings.json").read_bytes())
    rows = {x["subscription"]: x for x in findings["findings"] if x["kind"] == "subscription_handler_candidate"}
    assert set(rows) == {
        "ПроверкаВложенногоТипа",
        "ПроверкаДокументовОбработкаПроведенияДокумента",
        "ПроверкаПрямогоДокумента",
        "ПроверкаРасширения",
    }
    assert rows["ПроверкаВложенногоТипа"]["matched_via"] == "type_set"
    assert rows["ПроверкаРасширения"]["extension_name"] == "extensions/Расш_Проверка"
    assert all(row["status"] == "draft" and "quote" not in row and "path" not in row for row in rows.values())
    notes = " ".join(x["note"] for x in findings["limits"]["source_gaps"])
    assert "complete: false" in notes
