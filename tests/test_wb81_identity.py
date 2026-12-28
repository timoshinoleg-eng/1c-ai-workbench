# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Owner-specific qualified document and XML declaration controls on public synthetic sources."""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_passport_collector_integrity import collect as collect_bsl

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests/fixtures"
EXTENSION = "extensions/Расш_Пробы"
DOC_XML = "Documents/ПеремещениеПроб.xml"
DOC_MODULE = "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"
NODE = r"""
const fs = require('fs');
const decisions = require(process.argv[1]);
(async () => {
  const context = await decisions.bind(
    fs.readFileSync(process.argv[2]), fs.readFileSync(process.argv[3]),
    require('node:crypto').webcrypto.subtle);
  console.log(JSON.stringify(decisions.allowedKinds(context, process.argv[4])));
})().catch(error => { console.error(error); process.exit(1); });
"""


def _run(script, *args):
    return subprocess.run(
        [sys.executable, "-B", str(ROOT / "scripts" / (script + ".py")), *map(str, args)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=40,
    )


def _read(path):
    return json.loads(path.read_bytes())


def _write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _checked(script, *args):
    run = _run(script, *args)
    assert run.returncode == 0, run.stderr
    return run


def _report_row(report, item):
    return next(row for row in report["results"] if row["id"] == item["id"])


def _find_item(findings, kind, path):
    return next(item for item in findings["findings"] if item["kind"] == kind and item.get("path") == path)


def _collect(tmp_path, *, orphan=False):
    dump = tmp_path / "export"
    shutil.copytree(FIX / "passport-demo-dump", dump)
    if orphan:
        path = dump / EXTENSION / DOC_XML
        path.unlink()  # local disposable public fixture copy only
        config = dump / EXTENSION / "Configuration.xml"
        xml = config.read_text(encoding="utf-8")
        assert "<Document>ПеремещениеПроб</Document>" in xml
        config.write_text(xml.replace("<Document>ПеремещениеПроб</Document>", ""), encoding="utf-8")
        assert (dump / EXTENSION / DOC_MODULE).is_file()
    else:
        assert "Adopted" in (dump / EXTENSION / DOC_XML).read_text(encoding="utf-8")
        assert "RegisterRecords" not in (dump / EXTENSION / DOC_XML).read_text(encoding="utf-8")
    capture = tmp_path / "capture.json"
    _checked(
        "35_export_preflight",
        "capture",
        "--export-root",
        dump,
        "--declaration",
        FIX / "export-preflight/declaration.passport-demo-dump.json",
        "--output",
        capture,
    )
    assert _read(capture)["completeness_confirmed"] is True
    out = tmp_path / "review"
    _checked(
        "33_collect_passport_review",
        "--document",
        "Document.ПеремещениеПроб",
        "--export-root",
        dump,
        "--preflight",
        capture,
        "--snapshot-id",
        "owner-qualified-synthetic",
        "--snapshot-date",
        "2026-12-27",
        "--output",
        out,
        "--saved-responses",
        FIX / "passport-review-live-replay-67/raw",
        "--pattern",
        "Движения|Регистры|Выполнить|Вычислить",
    )
    return out, _binding(tmp_path, out)


def _binding(tmp_path, out):
    return [
        "--export-root",
        tmp_path / "export",
        "--manifest",
        out / "citation-files.json",
        "--module-map",
        out / "module-map.json",
        "--preflight",
        tmp_path / "capture.json",
    ]


def _finalize(tmp_path, findings, report, item, accepted_kind, options, label):
    decisions = tmp_path / (label + ".json")
    _write(
        decisions,
        {
            "schema": "1c-document-passport-operator-decisions",
            "schema_version": 1,
            "snapshot_id": _read(findings)["snapshot"]["id"],
            "findings_sha256": _sha(findings),
            "link_check_sha256": _sha(report),
            "events": [
                {
                    "sequence": index,
                    "previous_sequence": None,
                    "id": row["id"],
                    "status": "accepted" if row["id"] == item["id"] else "unresolved",
                    "accepted_kind": accepted_kind if row["id"] == item["id"] else None,
                    "note": "Synthetic operator decision",
                    "at": "2026-12-27T00:00:00Z",
                }
                for index, row in enumerate(_read(findings)["findings"], 1)
            ],
        },
    )
    passport, journal = tmp_path / (label + ".md"), tmp_path / (label + "-application.md")
    result = _run(
        "35_finalize_operator_passport",
        "--findings",
        findings,
        "--link-check",
        report,
        "--journal",
        decisions,
        *options,
        "--output-passport",
        passport,
        "--output-journal",
        journal,
    )
    assert (passport.exists(), journal.exists()) == ((True, True) if result.returncode in (0, 2) else (False, False))
    return result


def _allowed(findings, report, item):
    if shutil.which("node") is None:
        pytest.skip("Node is required for the decision-core control")
    result = subprocess.run(
        [
            "node",
            "-e",
            NODE,
            str(ROOT / "prototypes/workbench-desktop/decision-core.js"),
            str(findings),
            str(report),
            item["id"],
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("orphan", [True, False])
def test_qualified_module_belongs_to_its_own_document_owner(tmp_path, orphan):
    out, options = _collect(tmp_path, orphan=orphan)
    findings = out / "findings.json"
    data = _read(findings)
    ext = _find_item(data, "direct_write_candidate", EXTENSION + "/" + DOC_MODULE)
    # The base document remains declared and is not invalidated by this owner distinction.
    base = _find_item(data, "direct_write_candidate", DOC_MODULE)
    report = out / "link-check.json"
    checks = _read(report)
    assert _report_row(checks, base)["owner"]["status"] == "match"
    row = _report_row(checks, ext)
    assert row["text"]["status"] == row["files"]["status"] == "match"
    expected = "mismatch" if orphan else "match"
    assert row["owner"]["status"] == expected

    result = _finalize(tmp_path, findings, report, ext, "direct_write", options, "normal")
    assert result.returncode == (1 if orphan else 0), result.stderr
    if orphan:
        # A previously accepted-looking report must not override fresh verification.
        row["owner"]["status"] = "match"
        old = tmp_path / "old-links.json"
        _write(old, checks)
        result = _finalize(tmp_path, findings, old, ext, "direct_write", options, "recheck")
        assert result.returncode == 1
    assert _allowed(findings, report, ext) == ([] if orphan else ["direct_write"])


@pytest.mark.parametrize("procedure", [None, "", "НесуществующаяПроцедура"])
def test_xml_declaration_never_establishes_a_bsl_procedure(tmp_path, procedure):
    out, options = _collect(tmp_path)
    data = _read(out / "findings.json")
    item = _find_item(data, "register_declaration", DOC_XML)
    item["procedure"] = procedure
    findings, report = tmp_path / "findings.json", tmp_path / "links.json"
    _write(findings, data)
    _checked("31_check_passport_links", findings, *options, "--output", report)
    checks = _read(report)
    row = _report_row(checks, item)
    assert row["text"]["status"] == row["files"]["status"] == "match"
    assert row["owner"]["status"] == ("match" if procedure is None else "mismatch")
    result = _finalize(tmp_path, findings, report, item, "register_declaration", options, "normal")
    assert result.returncode == (0 if procedure is None else 1), result.stderr
    if procedure is not None:
        # Independent UI and CLI gate: even an incoming matched link report
        # must not confer procedure identity on an XML declaration.
        row["owner"]["status"] = "match"
        previous = tmp_path / "old-links.json"
        _write(previous, checks)
        result = _finalize(tmp_path, findings, previous, item, "register_declaration", options, "recheck")
        assert result.returncode == 1
        assert _allowed(findings, previous, item) == []
    assert _allowed(findings, report, item) == (["register_declaration"] if procedure is None else [])


@pytest.mark.parametrize(
    ("hit", "eligible"),
    [
        pytest.param(3, False, id="structure-member"),
        pytest.param(7, False, id="dot-before-comments-and-blank-line"),
        pytest.param(8, False, id="explicit-self"),
        pytest.param(9, True, id="standalone"),
        pytest.param(13, True, id="continued-assignment"),
        pytest.param(14, True, id="standalone-after-member"),
    ],
)
def test_direct_write_receiver(tmp_path, monkeypatch, hit, eligible):
    call = "Движения.ОстаткиПроб.Добавить();"
    lines = [
        "Процедура ОбработкаПроведения(Отказ)",
        '    Контейнер = Новый Структура("Движения", Новый Структура("ОстаткиПроб", Новый ТаблицаЗначений));',
        f"    Контейнер.{call}",
        "    Контейнер. // продолжение",
        "",
        "        // поле структуры",
        f"        {call}",
        f"    ЭтотОбъект.{call}",
        f"    Движение = {call}",
        "    Движение =",
        "",
        "        // Контейнер.",
        f"        {call}",
        f"    Контейнер.{call} Движение = {call}",
        "КонецПроцедуры",
    ]
    rc, out = collect_bsl(tmp_path, monkeypatch, lines=lines, hit=hit)
    assert rc == 0
    findings, report = out / "findings.json", out / "link-check.json"
    item = _find_item(_read(findings), "direct_write_candidate", DOC_MODULE)
    assert item["procedure"] == "ОбработкаПроведения" and item["quote"] == lines[hit - 1]
    assert item["line_start"] == item["line_end"] == hit
    row = _report_row(_read(report), item)
    assert row["text"]["status"] == row["files"]["status"] == "match"
    result = _finalize(tmp_path, findings, report, item, "direct_write", _binding(tmp_path, out), "decision")
    expected = ("match", 0) if eligible else ("not_checked", 1)
    assert (row["owner"]["status"], result.returncode) == expected, result.stdout + result.stderr
    if eligible:
        assert "STATUS=FINAL" in result.stdout
    else:
        assert "owner.status='not_checked'" in result.stderr
    assert _allowed(findings, report, item) == (["direct_write"] if eligible else [])
