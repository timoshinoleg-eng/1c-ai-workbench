# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT
"""The collector may label a method only when the bound summary agrees with actual BSL."""

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures"
spec = importlib.util.spec_from_file_location("collector_integrity", ROOT / "scripts" / "33_collect_passport_review.py")
assert spec and spec.loader
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)
DOCUMENT = "Document.ПеремещениеПроб"
MODULE = "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"
WRITE = "    Движения.ОстаткиПроб.Добавить();"
CANCEL = [
    "Процедура ОбработкаПроведения(Отказ)",
    "    Сообщить(1);",
    "КонецПроцедуры",
    "Процедура ПриОтменеПроведения",
    "    (Отказ)",
    WRITE,
    "    Сообщить(2);",
    "КонецПроцедуры",
]
DEFAULT_PROFILE = {
    "found": True,
    "full_name": DOCUMENT,
    "complete": True,
    "modules": [{"code_path": MODULE, "extension_name": "", "module_type": "ObjectModule"}],
    "data_links": {"writes_to_registers": ["AccumulationRegister.ОстаткиПроб"]},
}


def collect(
    tmp_path,
    monkeypatch,
    *,
    live=False,
    lines=CANCEL,
    functions=None,
    hit=6,
    profile=None,
    qualified=True,
    document=DOCUMENT,
):
    export = tmp_path / "export"
    shutil.copytree(FIX / "passport-demo-dump", export)
    source = ("\n".join(lines) + "\n").encode()
    (export / MODULE).write_bytes(source)
    declaration_path = FIX / "export-preflight/declaration.passport-demo-dump.json"
    capture = tmp_path / "capture.json"
    assert (
        collector.preflight.main(
            ["capture", "--export-root", str(export), "--declaration", str(declaration_path), "--output", str(capture)]
        )
        == 0
    )
    directory = tmp_path / "raw"
    directory.mkdir()
    records = {}
    responses = {}
    raw = {}

    def add(name, tool, args, result):
        ident = len(records) + 1
        request = {"jsonrpc": "2.0", "method": "tools/call", "id": ident, "params": {"name": tool, "arguments": args}}
        envelope = {
            "jsonrpc": "2.0",
            "id": ident,
            "result": {"content": [{"type": "text", "text": json.dumps({"result": result})}], "isError": False},
        }
        responses[name] = envelope
        raw[name] = json.dumps(envelope).encode()
        (directory / name).write_bytes(raw[name])
        records[name] = collector._request_entry(request, raw[name])

    add(
        collector.PROFILE_NAME,
        "get_object_profile",
        {"repo": "onec", "full_name": document},
        DEFAULT_PROFILE if profile is None else profile,
    )
    add(
        collector.GREP_NAME,
        "grep_code",
        {},
        {"files": ({MODULE: [f"{hit}: {lines[hit-1]}"]} if hit else {}), "complete": True},
    )
    if functions is None:
        functions = [("ОбработкаПроведения", 1, len(lines))]
    add(
        "file-summary-7.stdio.json",
        "get_file_summary",
        {"repo": "onec", "path": MODULE},
        {
            "file": {"path": MODULE, "file_size": len(source), "language": "bsl", "lines_total": len(lines)},
            "functions_total": len(functions),
            "functions": [{"name": n, "line_start": a, "line_end": b} for n, a, b in functions],
        },
    )
    (directory / collector.REQUESTS_NAME).write_text(
        json.dumps(
            {"schema": collector.REQUESTS_SCHEMA, "schema_version": 1, "origin": "synthetic-fixture", "responses": records}
        ),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    mode = ["--saved-responses", str(directory)]
    if live:
        monkeypatch.setattr(
            collector,
            "run_live_stdio",
            lambda *a, **k: {
                "request_records": records,
                "responses": responses,
                "raw_responses": raw,
                "log": [],
                "warnings": [],
                "binary_version": "MOCK",
                "binary_sha256": "0" * 64,
            },
        )
        mode = ["--binary", str(tmp_path / "NEVER_EXECUTED")]
    rc = collector.main(
        [
            "--document",
            document,
            "--export-root",
            str(export),
            "--snapshot-id",
            "fixture",
            "--snapshot-date",
            "2026-12-27",
            "--output",
            str(out),
            *mode,
            *(["--preflight", str(capture)] if qualified else []),
        ]
    )
    assert (export / MODULE).read_bytes() == source
    for name, original in raw.items():
        assert (out / "raw" / name).read_bytes() == original
    return rc, out


@pytest.mark.parametrize("live", [True, False], ids=["mock-live", "saved"])
@pytest.mark.parametrize("correct", [False, True], ids=["overbroad", "correct-multiline"])
def test_cancellation_is_not_posting(tmp_path, monkeypatch, live, correct):
    functions = [("ОбработкаПроведения", 1, 3), ("ПриОтменеПроведения", 4, 8)] if correct else None
    rc, out = collect(tmp_path, monkeypatch, live=live, functions=functions)
    assert rc == 0
    draft = json.loads((out / "findings.json").read_bytes())
    item = next(f for f in draft["findings"] if f["kind"] == "direct_write_candidate")
    assert item["status"] == "draft" and item["quote"] == WRITE
    assert item.get("procedure") == ("ПриОтменеПроведения" if correct else None)
    if not correct:
        assert any("get_file_summary" in gap["what"] for gap in draft["limits"]["source_gaps"])


@pytest.mark.parametrize("qualified", [False, True])
def test_unavailable_data_links_do_not_mean_zero_registers(tmp_path, monkeypatch, qualified):
    profile = {**DEFAULT_PROFILE, "complete": False, "warnings": ["секция data_links недоступна"], "data_links": None}
    rc, out = collect(tmp_path, monkeypatch, profile=profile, qualified=qualified, hit=None)
    assert rc == 0
    draft = json.loads((out / "findings.json").read_bytes())
    notes = " ".join(g["note"] for g in draft["limits"]["source_gaps"] if g["what"] == "get_object_profile")
    assert "complete: false" in notes and "data_links" in notes
    registers = [f for f in draft["findings"] if f.get("kind") == "register_declaration"]
    if qualified:
        assert len(registers) == 2 and all(
            f["status"] == "draft" and f["path"].endswith(".xml") and f["quote"] for f in registers
        )
    else:
        assert not registers


def test_found_false_stops_before_any_finalizable_material(tmp_path, monkeypatch, capsys):
    rc, out = collect(tmp_path, monkeypatch, profile={**DEFAULT_PROFILE, "found": False}, hit=None)
    assert rc != 0 and "found: false" in capsys.readouterr().err
    assert not any((out / p).exists() for p in ["findings.json", "passport.md", "run.json", "link-check.json"])


@pytest.mark.parametrize(
    "code", ["    // Движения.ОстаткиПроб.Добавить();", '    Сообщить("Движения.ОстаткиПроб.Добавить();");']
)
def test_lexical_noise_does_not_receive_procedure(tmp_path, monkeypatch, code):
    rc, out = collect(tmp_path, monkeypatch, lines=["Процедура ОбработкаПроведения()", code, "КонецПроцедуры"], hit=2)
    assert rc == 0
    draft = json.loads((out / "findings.json").read_bytes())
    assert not any(f.get("procedure") for f in draft["findings"])


def test_profile_name_not_in_frozen_export_stops(tmp_path, monkeypatch, capsys):
    missing = "Document.НетВСрезе"
    rc, out = collect(tmp_path, monkeypatch, profile={**DEFAULT_PROFILE, "full_name": missing}, document=missing, hit=None)
    assert rc != 0 and "отсутствует" in capsys.readouterr().err
    assert not (out / "findings.json").exists()


def test_subscription_summary_distinguishes_partial_empty_from_absence():
    draft = collector.build_review_draft(
        {"result": DEFAULT_PROFILE},
        {"result": {"files": {}, "complete": True}},
        {"result": {"requested_source": DOCUMENT, "subscriptions": [], "complete": False}},
        DOCUMENT,
        "fixture",
        "2026-12-27",
        subscription_binding="bound",
    )
    review = collector.render_review(draft, {"results": []})
    section = review.split("## Переход от подписки к обработчику", 1)[1].split("##", 1)[0]
    assert "неполон" in section and "отсутствие" in section
