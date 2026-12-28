# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT
"""Partial profile / register coverage and the actual Designer wrapper fixture."""

import hashlib
import importlib.util
import json
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures"
spec = importlib.util.spec_from_file_location("collector_coverage", ROOT / "scripts/33_collect_passport_review.py")
assert spec and spec.loader
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


def test_partial_profile_replay_keeps_unassigned_candidates_visible(tmp_path):
    fixture = FIX / "passport-review-live-replay-67"
    raw = tmp_path / "raw"
    shutil.copytree(fixture / "raw", raw)
    profile = raw / collector.PROFILE_NAME
    envelope = json.loads(profile.read_bytes())
    for result in (envelope["result"]["structuredContent"]["result"],):
        result["complete"] = False
        result["warnings"] = ["interrupted"]
        result["data_links"] = None
    payload = envelope["result"]["structuredContent"]
    envelope["result"]["content"][0]["text"] = json.dumps(payload, ensure_ascii=False)
    profile.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
    request_path = raw / collector.REQUESTS_NAME
    requests = json.loads(request_path.read_bytes())
    requests["responses"][collector.PROFILE_NAME]["response_sha256"] = hashlib.sha256(profile.read_bytes()).hexdigest()
    request_path.write_text(json.dumps(requests, ensure_ascii=False), encoding="utf-8")

    output = tmp_path / "out"
    assert (
        collector.main(
            [
                "--document",
                "Document.ПеремещениеПроб",
                "--export-root",
                str(FIX / "passport-demo-dump"),
                "--saved-responses",
                str(raw),
                "--pattern",
                "Движения|Регистры|Выполнить|Вычислить",
                "--preflight",
                str(fixture / "capture.json"),
                "--snapshot-id",
                "u3-partial",
                "--snapshot-date",
                "2026-12-27",
                "--output",
                str(output),
            ]
        )
        == 0
    )
    findings = json.loads((output / "findings.json").read_bytes())
    rows = findings["findings"]
    declarations = [r for r in rows if r["kind"] == "register_declaration"]
    writes = [r for r in rows if r["kind"] == "direct_write_candidate"]
    assert len(writes) == 3 and all("register" not in w for w in writes)
    assert len(declarations) == 2 and all(r["path"].endswith(".xml") for r in declarations)
    assert all(r["status"] == "draft" for r in rows)
    report = (output / "review.md").read_text(encoding="utf-8")
    section = report.split("## Объявленные регистры", 1)[1].split("##", 1)[0]
    assert "код записи в полученной выдаче не найден" not in section
    assert "Без однозначной привязки к регистру: 3" in section
    assert "однозначно связанных кандидатов: 0" in section
    assert all((output / "raw" / p.name).read_bytes() == p.read_bytes() for p in raw.iterdir())


@pytest.mark.parametrize("register", [None, "AccumulationRegister.Остатки"])
def test_coverage_does_not_overclaim_unassigned_or_bound_writes(register):
    findings = [
        {"id": "r", "kind": "register_declaration", "register": "AccumulationRegister.Остатки"},
        {"id": "g", "kind": "direct_write_candidate", "quote": "Движения.Остатки.Добавить();"},
        {"id": "h", "kind": "manual_review_candidate", "quote": "Движения.Омоним.Добавить();"},
        {"id": "j", "kind": "manual_review_candidate", "quote": "Сообщить(1);"},
    ]
    if register:
        findings[1]["register"] = register
    draft = {
        "object": {"full_name": "Document.Проба"},
        "findings": findings,
        "limits": {"source_gaps": [], "dynamic_calls": []},
    }
    text = collector.render_review(draft, {"results": []})
    assert f"Без однозначной привязки к регистру: {1 if register else 2}" in text
    section = text.split("## Объявленные регистры", 1)[1].split("##", 1)[0]
    assert f"однозначно связанных кандидатов: {1 if register else 0}" in section
    assert "код записи в полученной выдаче не найден" not in section
    assert ("register" in findings[1]) == bool(register)


def test_wrapper_stock_fixture_is_indexable_designer_xml_not_citation_fixture(tmp_path):
    # Real metadata is mandatory for get_object_profile.found. Qualification
    # of the XML fixture is checked here; actual Windows index launch is CI only.
    smoke = (ROOT / "tests/34_collect_passport_review_local.ps1").read_text(encoding="utf-8-sig")
    fixture_path = smoke.split('$Fixture = Join-Path $RepoRoot "', 1)[1].split('"', 1)[0].replace("\\", "/")
    fixture = ROOT / fixture_path
    config = ET.parse(fixture / "Configuration.xml").getroot()
    assert config.findtext("./Configuration/ChildObjects/Document") == "ПриходТовара"
    document = ET.parse(fixture / "Documents/ПриходТовара.xml").getroot()
    assert document.findtext("./Document/Properties/Name") == "ПриходТовара"
    assert (
        document.findtext("./Document/Properties/RegisterRecords/{http://v8.1c.ru/8.3/xcf/readable}Item")
        == "AccumulationRegister.ОстаткиТоваров"
    )
    register = ET.parse(fixture / "AccumulationRegisters/ОстаткиТоваров.xml").getroot()
    assert register.findtext("./AccumulationRegister/Properties/Name") == "ОстаткиТоваров"
    extension = fixture / "extensions/Расш_Склад"
    assert ET.parse(extension / "Configuration.xml").findtext("./Configuration/ChildObjects/Document") == "ПриходТовара"
    assert (fixture / "Documents/ПриходТовара/Ext/ObjectModule.bsl").is_file()
    assert "Движения.ОстаткиТоваров.Добавить" in (fixture / "Documents/ПриходТовара/Ext/ObjectModule.bsl").read_text(
        encoding="utf-8"
    )
    assert not (FIX / "document-passport/export/Configuration.xml").exists()

    declaration = tmp_path / "declaration.json"
    declaration.write_text(
        json.dumps(
            {
                "schema": "1c-export-preflight-declaration",
                "schema_version": 1,
                "platform_version": "synthetic",
                "configuration_version": "synthetic",
                "active_extensions": [{"name": "Расш_Склад", "version": "synthetic", "path": "extensions/Расш_Склад"}],
            }
        ),
        encoding="utf-8",
    )
    capture = tmp_path / "capture.json"
    assert (
        collector.preflight.main(
            ["capture", "--export-root", str(fixture), "--declaration", str(declaration), "--output", str(capture)]
        )
        == 0
    )
    evidence = collector.declaration_evidence.evidence_for_document(
        fixture, "Document.ПриходТовара", json.loads(capture.read_bytes())
    )
    assert list(evidence) == ["AccumulationRegister.ОстаткиТоваров"]
    assert len(evidence["AccumulationRegister.ОстаткиТоваров"]) == 1


@pytest.mark.parametrize(
    "flag",
    ["subscriptions_truncated", "response_truncated", "subscriptions_has_more", "subscriptions_total", "count", "total"],
)
def test_subscription_cap_keeps_visible_handler_and_marks_search_incomplete(flag):
    raw = FIX / "passport-review-live-replay-67/raw"
    profile = collector.importer.read_saved_tool_json(raw / collector.PROFILE_NAME)
    subscriptions = collector.importer.read_saved_tool_json(raw / collector.SUBSCRIPTIONS_NAME)
    result = subscriptions["result"]
    delivered = len(result["subscriptions"])
    result.update(complete=True, truncated=False, count=delivered, total=delivered)
    if flag == "response_truncated":
        subscriptions[flag] = True
    else:
        result[flag] = delivered + 1 if flag in ("subscriptions_total", "count", "total") else True
    draft = collector.build_review_draft(
        profile,
        {"result": {"files": {}, "complete": True}},
        subscriptions,
        "Document.ПеремещениеПроб",
        "cap",
        "2026-12-27",
        subscription_binding="bound",
    )
    assert sum(row["kind"] == "subscription_handler_candidate" for row in draft["findings"]) == delivered == 1
    review = collector.render_review(draft, {"results": []})
    assert "Ответ подписок неполон" in review and flag in review
    assert "выдача неполна" in review and "код записи в полученной выдаче не найден" not in review


def test_module_gap_keeps_hits_and_identifies_unchecked_target():
    raw = FIX / "passport-review-live-replay-67/raw"
    profile = collector.importer.read_saved_tool_json(raw / collector.PROFILE_NAME)
    grep = collector.importer.read_saved_tool_json(raw / "grep_code.target-001.stdio.json")
    target = "extensions/Расш_Пробы/Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"
    grep["result"].update(complete=False, warnings=[f"missing_module: {target}"])
    draft = collector.build_review_draft(profile, grep, None, "Document.ПеремещениеПроб", "scope", "2026-12-27")
    assert any(row["kind"] == "direct_write_candidate" for row in draft["findings"])
    assert any(target in gap["note"] for gap in draft["limits"]["source_gaps"] if gap["what"] == "grep_code")
    review = collector.render_review(draft, {"results": []})
    assert "выдача неполна" in review and "код записи в полученной выдаче не найден" not in review


@pytest.mark.parametrize(
    ("size", "reason"),
    [(None, "отсутствует"), (5_242_881, "превышает"), (5_242_880, None)],
    ids=["missing", "oversize", "at-limit"],
)
def test_bound_replay_checks_exact_targets_against_capture(tmp_path, size, reason):
    export, raw, out = (tmp_path / name for name in ("export", "raw", "out"))
    shutil.copytree(FIX / "passport-demo-dump", export)
    shutil.copytree(FIX / "passport-review-mcp", raw)
    sidecar = raw / collector.REQUESTS_NAME
    records = json.loads(sidecar.read_bytes())
    response = raw / "grep_code.target-002.stdio.json"
    record = records["responses"][response.name]
    target = record["request"]["params"]["arguments"]["path_glob"]
    if size is None:
        (export / target).unlink()
    else:
        (export / target).write_bytes(b"//" + b"x" * (size - 2))
    outside = "Unrelated.bsl"
    (export / outside).write_bytes(b"//" + b"x" * 5_242_880)
    capture = tmp_path / "capture.json"
    declaration = FIX / "export-preflight/declaration.passport-demo-dump.json"
    assert (
        collector.preflight.main(
            ["capture", "--export-root", str(export), "--declaration", str(declaration), "--output", str(capture)]
        )
        == 0
    )

    # Correctly bound empty answer claiming completeness, with valid hits in other modules.
    envelope = json.loads(response.read_bytes())
    content = envelope["result"]["content"][0]
    payload = json.loads(content["text"])
    payload["result"].update(files={}, shown=0, complete=True)
    content["text"] = json.dumps(payload)
    response.write_bytes(json.dumps(envelope).encode())
    record["response_sha256"] = hashlib.sha256(response.read_bytes()).hexdigest()
    sidecar.write_bytes(json.dumps(records).encode())
    assert (
        collector.main(
            [
                "--document",
                "Document.ПеремещениеПроб",
                "--export-root",
                str(export),
                "--preflight",
                str(capture),
                "--saved-responses",
                str(raw),
                "--snapshot-id",
                "scope",
                "--snapshot-date",
                "2026-12-27",
                "--output",
                str(out),
            ]
        )
        == 0
    )
    run = json.loads((out / "run.json").read_bytes())
    assert run["grep_request_binding"] == run["profile_request_binding"] == "bound"
    assert (out / "raw" / response.name).read_bytes() == response.read_bytes()
    draft = json.loads((out / "findings.json").read_bytes())
    assert any(
        row["kind"] == "direct_write_candidate" and row.get("owner") == "base" and row["status"] == "draft"
        for row in draft["findings"]
    )
    assert not draft["limits"]["closed_modules"]
    notes = [g["note"] for g in draft["limits"]["source_gaps"] if g["what"] == "grep_code"]
    assert not any(outside in note for note in notes)
    if reason is None:
        assert not notes
        return
    assert any(target in note and reason in note for note in notes)
    for name in ("review.md", "passport.md"):
        text = (out / name).read_text(encoding="utf-8")
        assert target in text and reason in text and "выдача неполна" in text
        assert "код записи в полученной выдаче не найден" not in text


def test_global_replay_does_not_infer_module_coverage():
    plan = collector.plan_grep_requests(None, None, "Document.ПеремещениеПроб", "Движения")
    assert collector._replay_coverage_gaps(plan, [{"path": "Large.bsl", "size": 5_242_881}]) == []
