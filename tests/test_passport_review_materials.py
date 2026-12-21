# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DUMP = ROOT / "tests" / "fixtures" / "passport-demo-dump"
RESPONSES = ROOT / "tests" / "fixtures" / "passport-review-mcp"
OBJECT = "Document.ПеремещениеПроб"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


collector = _load("passport_review_materials", ROOT / "scripts" / "33_collect_passport_review.py")


def saved_args(output: Path, responses: Path = RESPONSES) -> list[str]:
    return ["--document", OBJECT, "--export-root", str(DUMP), "--saved-responses", str(responses), "--snapshot-id", "synthetic-manual-review", "--snapshot-date", "2026-12-21", "--output", str(output)]


def tree_bytes(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def test_saved_responses_one_command_builds_unconfirmed_review_materials(tmp_path: Path) -> None:
    output = tmp_path / "materials"
    assert collector.main(saved_args(output)) == 0
    findings = json.loads((output / "findings.json").read_text(encoding="utf-8"))
    assert findings["provenance"] == "imported-unreviewed"
    assert findings["object"]["full_name"] == OBJECT
    assert findings["findings"]
    assert {item["status"] for item in findings["findings"]} == {"draft"}
    assert all(item["status"] != "confirmed" for item in findings["findings"])
    writes = [item for item in findings["findings"] if item["kind"] == "direct_write_candidate"]
    base = next(item for item in writes if item.get("owner") == "base")
    extension = next(item for item in writes if item.get("owner") == "extension")
    common = next(item for item in writes if item["path"].startswith("CommonModules/"))
    assert base["path"] != extension["path"]
    assert base["module"] == extension["module"] == "ObjectModule"
    assert base["register"] == extension["register"] == common["register"] == "AccumulationRegister.ОстаткиПроб"
    assert extension["extension_name"] == "extensions/Расш_Пробы"
    assert "owner" not in common
    declarations = [item for item in findings["findings"] if item["kind"] == "register_declaration"]
    assert {item["register"] for item in declarations} == {"AccumulationRegister.ОстаткиПроб", "InformationRegister.ЦеныПроб"}
    subscriptions = [item for item in findings["findings"] if item["kind"] == "subscription_handler_candidate"]
    assert len(subscriptions) == 1
    transition = subscriptions[0]
    assert transition["subscription"] == "ПроведениеПоПодписке"
    assert transition["event"] == "ОбработкаПроведения"
    assert transition["handler_module"] == "ПроведениеПоПодписке"
    assert transition["handler_proc"] == "ПроведениеПоПодпискеОбработкаПроведения"
    assert transition["path"] == common["path"]
    assert transition["quote"] == common["quote"]
    assert len(findings["limits"]["dynamic_calls"]) == 2
    notes = " ".join(item["note"] for item in findings["limits"]["source_gaps"])
    assert "не полный граф" in notes and "без однозначного владельца" in notes
    review = (output / "review.md").read_text(encoding="utf-8")
    assert "## Объявленные регистры" in review and "## Кандидаты на код записи" in review
    assert "## Переход от подписки к обработчику" in review and "## Кандидаты на ручную сверку" in review
    assert "код записи в полученной выдаче не найден" in review and "Выполнить" in review
    assert "не полный граф" in review and "вся выгрузка этим не проверяется" in review
    assert "status confirmed" not in "\n".join(line for line in review.splitlines() if not line.startswith("Ни одна находка"))
    assert (output / "passport.md").is_file()
    link_check = json.loads((output / "link-check.json").read_text(encoding="utf-8"))
    assert link_check["scope"]["whole_export_verified"] is False
    assert link_check["scope"]["manifest_coverage"] == "listed_cited_files_only"
    assert link_check["scope"]["semantic_confirmation"] == "unchanged_operator_only"
    common_owner = next(item for item in link_check["results"] if item["id"] == common["id"])
    assert common_owner["owner"]["status"] == "not_found"
    manifest = json.loads((output / "citation-files.json").read_text(encoding="utf-8"))
    assert manifest["files"]
    assert set(manifest["files"]) <= {item["path"] for item in findings["findings"] if "path" in item}
    for name in RESPONSES.glob("*.stdio.json"):
        assert (output / "raw" / name).read_bytes() == name.read_bytes()


def test_second_run_refuses_to_overwrite_any_artifact(tmp_path: Path, capsys: Any) -> None:
    output = tmp_path / "materials"
    assert collector.main(saved_args(output)) == 0
    before = tree_bytes(output)
    assert collector.main(saved_args(output)) != 0
    assert "уже существует" in capsys.readouterr().err
    assert tree_bytes(output) == before


def test_truncated_output_and_ambiguous_owner_remain_visible() -> None:
    profile = {"result": {"full_name": OBJECT, "modules": [{"code_path": "CommonModules/Общий/Ext/Module.bsl", "extension_name": "", "module_type": "Module"}, {"code_path": "CommonModules/Общий/Ext/Module.bsl", "extension_name": "Расш", "module_type": "Module"}], "data_links": {"writes_to_registers": ["AccumulationRegister.ОстаткиПроб"]}}}
    grep = {"result": {"files": {"CommonModules/Общий/Ext/Module.bsl": ["8: Д = Движения.ОстаткиПроб.Добавить();"]}, "truncated": True}}
    draft = collector.build_review_draft(profile, grep, None, OBJECT, "ambiguous", "2026-12-21")
    write = next(item for item in draft["findings"] if item["kind"] == "direct_write_candidate")
    assert write["status"] == "draft" and "owner" not in write and "extension_name" not in write
    notes = " ".join(item["note"] for item in draft["limits"]["source_gaps"])
    assert "truncated: true" in notes and "путь без однозначного владельца" in notes


def test_missing_subscription_tool_is_a_limit_not_an_empty_graph(tmp_path: Path) -> None:
    responses = tmp_path / "responses"
    responses.mkdir()
    for name in ("get_object_profile.stdio.json", "grep_code.stdio.json"):
        shutil.copy2(RESPONSES / name, responses / name)
    output = tmp_path / "materials"
    assert collector.main(saved_args(output, responses)) == 0
    findings = json.loads((output / "findings.json").read_text(encoding="utf-8"))
    assert not any(item["kind"] == "subscription_handler_candidate" for item in findings["findings"])
    notes = " ".join(item["note"] for item in findings["limits"]["source_gaps"])
    assert "get_event_subscriptions" in notes and "недоступ" in notes
    assert "недоступ" in (output / "review.md").read_text(encoding="utf-8")


def test_unavailable_index_produces_unconfirmed_report_and_keeps_raw_error(tmp_path: Path) -> None:
    responses = tmp_path / "responses"
    responses.mkdir()
    error = {"jsonrpc": "2.0", "id": 3, "error": {"code": -32000, "message": "synthetic index unavailable"}}
    (responses / "get_object_profile.stdio.json").write_text(json.dumps(error, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "materials"
    assert collector.main(saved_args(output, responses)) == 2
    findings = json.loads((output / "findings.json").read_text(encoding="utf-8"))
    assert findings["findings"] == [] and findings["provenance"] == "imported-unreviewed"
    notes = " ".join(item["note"] for item in findings["limits"]["source_gaps"])
    assert "индекс недоступен" in notes and "synthetic index unavailable" in notes
    assert "индекс недоступен" in (output / "review.md").read_text(encoding="utf-8")
    assert (output / "raw" / "get_object_profile.stdio.json").is_file() and (output / "passport.md").is_file()


def test_missing_live_binary_becomes_visible_unconfirmed_report(tmp_path: Path) -> None:
    output = tmp_path / "live-materials"
    args = saved_args(output)
    value_index = args.index(str(RESPONSES))
    args[value_index - 1] = "--binary"
    args[value_index] = str(tmp_path / "missing-bsl-indexer.exe")
    assert collector.main(args) == 2
    findings = json.loads((output / "findings.json").read_text(encoding="utf-8"))
    assert findings["findings"] == []
    assert all(item.get("status") != "confirmed" for item in findings["findings"])
    notes = " ".join(item["note"] for item in findings["limits"]["source_gaps"])
    assert "индекс недоступен" in notes and "missing-bsl-indexer.exe" in notes
    assert "индекс недоступен" in (output / "review.md").read_text(encoding="utf-8")
    assert (output / "raw" / "live-stdio-error.json").is_file()
    run = json.loads((output / "run.json").read_text(encoding="utf-8"))
    assert run["mode"] == "live-stdio" and run["automatic_confirmations"] == 0


def test_grep_plan_prioritizes_document_and_subscription_modules() -> None:
    profile = {
        "result": {
            "full_name": OBJECT,
            "modules": [
                {"code_path": "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"},
                {"code_path": "extensions/Расш_Пробы/Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"},
            ],
        }
    }
    subscriptions = {
        "result": {
            "subscriptions": [
                {"name": "ПроведениеПоПодписке", "handler_module": "ПроведениеПоПодписке"}
            ]
        }
    }
    requests = collector.plan_grep_requests(profile, subscriptions, OBJECT, "ОстаткиПроб")
    assert [item["arguments"]["path_glob"] for item in requests] == [
        "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl",
        "extensions/Расш_Пробы/Documents/ПеремещениеПроб/Ext/ObjectModule.bsl",
        "CommonModules/ПроведениеПоПодписке/Ext/Module.bsl",
    ]
    assert all(item["arguments"]["limit"] == 100 for item in requests)
    assert all("path_glob" in item["arguments"] for item in requests)


def test_grep_plan_reads_live_json_rpc_envelopes() -> None:
    def envelope(result: dict[str, Any]) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "result": {
                "content": [{"type": "text", "text": json.dumps({"result": result}, ensure_ascii=False)}],
                "isError": False,
            },
        }

    profile = envelope({
        "full_name": OBJECT,
        "modules": [{"code_path": "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"}],
    })
    subscriptions = envelope({
        "subscriptions": [{"name": "ПроведениеПоПодписке", "handler_module": "ПроведениеПоПодписке"}]
    })
    requests = collector.plan_grep_requests(profile, subscriptions, OBJECT, "ОстаткиПроб")
    assert [item["arguments"]["path_glob"] for item in requests] == [
        "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl",
        "CommonModules/ПроведениеПоПодписке/Ext/Module.bsl",
    ]


def test_more_than_100_other_document_matches_are_incomplete_not_no_write_code() -> None:
    profile = {
        "result": {
            "full_name": OBJECT,
            "modules": [{"code_path": "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"}],
            "data_links": {"writes_to_registers": ["AccumulationRegister.ОстаткиПроб"]},
        }
    }
    other_files = {
        f"Documents/ДругойДокумент{index}/Ext/ObjectModule.bsl": [
            "3: Выполнить(ИмяМетода);"
        ]
        for index in range(101)
    }
    grep = {"result": {"files": other_files, "shown": 100, "limit": 100, "truncated": True}}
    draft = collector.build_review_draft(profile, grep, None, OBJECT, "overflow", "2026-12-21")
    review = collector.render_review(draft, {"results": []})
    assert "выдача неполна" in review
    assert "код записи в полученной выдаче не найден" not in review


def test_output_cannot_be_created_inside_export(tmp_path: Path, capsys: Any) -> None:
    export = tmp_path / "export"
    shutil.copytree(DUMP, export)
    before = tree_bytes(export)
    args = saved_args(export / "materials")
    args[args.index(str(DUMP))] = str(export)
    assert collector.main(args) != 0
    assert "внутри корня выгрузки" in capsys.readouterr().err
    assert tree_bytes(export) == before
