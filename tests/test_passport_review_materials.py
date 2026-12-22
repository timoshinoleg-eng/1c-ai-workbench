# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

from __future__ import annotations

import hashlib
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
DEFINED_TYPE_DUMP = ROOT / "tests" / "fixtures" / "passport-review-defined-type"
DEFINED_TYPE_RESPONSES = ROOT / "tests" / "fixtures" / "passport-review-defined-type-mcp"
DEFINED_TYPE_OBJECT = "Document.ЦелевойДокумент"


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
    assert "path" not in transition and "quote" not in transition
    assert "ручн" in transition["review_note"]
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
    assert link_check["findings_sha256"] == hashlib.sha256((output / "findings.json").read_bytes()).hexdigest()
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
                {"name": "ПроведениеПоПодписке", "handler_module": "ПроведениеПоПодписке", "matched_source": "cfg:DocumentObject.ПеремещениеПроб", "matches_source": True}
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
        "subscriptions": [{"name": "ПроведениеПоПодписке", "handler_module": "ПроведениеПоПодписке", "matched_source": "cfg:DocumentObject.ПеремещениеПроб", "matches_source": True}]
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


SUBSCRIPTION_SOURCE = ROOT / "tests" / "fixtures" / "passport-review-subscription-source" / "get_event_subscriptions.stdio.json"


def subscription_row(
    name: str,
    handler_module: str,
    handler_proc: str,
    *,
    owner: str = "",
    source: str = OBJECT,
) -> dict[str, Any]:
    return {
        "name": name,
        "event": "ОбработкаПроведения",
        "handler_module": handler_module,
        "handler_proc": handler_proc,
        "matched_source": f"cfg:DocumentObject.{source.split('.', 1)[1]}",
        "matched_via": "exact",
        "matches_source": source == OBJECT,
        "owner": owner,
        "sources_count": 1,
    }


def subscription_draft(
    rows: list[dict[str, Any]],
    *,
    files: dict[str, list[str]] | None = None,
    **response_flags: Any,
) -> dict[str, Any]:
    profile = {"result": {"full_name": OBJECT, "modules": [], "data_links": {"writes_to_registers": []}}}
    grep = {"result": {"files": files if files is not None else {
        "CommonModules/Общий/Ext/Module.bsl": ["2: Д = Движения.ОстаткиПроб.Добавить();"]
    }}}
    subscriptions = {"result": {"subscriptions": rows, **response_flags}}
    return collector.build_review_draft(profile, grep, subscriptions, OBJECT, "subscriptions", "2026-12-22")


def subscription_transitions(draft: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in draft["findings"] if item["kind"] == "subscription_handler_candidate"]


def test_subscription_selects_exact_target_row_not_first() -> None:
    profile = collector.importer.read_saved_tool_json(RESPONSES / "get_object_profile.stdio.json")
    grep = collector.importer.read_saved_tool_json(RESPONSES / "grep_code.stdio.json")
    subscriptions = collector.importer.read_saved_tool_json(SUBSCRIPTION_SOURCE)
    draft = collector.build_review_draft(profile, grep, subscriptions, OBJECT, "source-filter", "2026-12-22")
    transitions = subscription_transitions(draft)
    assert [item["subscription"] for item in transitions] == ["ПроведениеПоПодписке"]
    assert transitions[0]["matched_source"] == "cfg:DocumentObject.ПеремещениеПроб"
    assert "path" not in transitions[0] and "quote" not in transitions[0]
    requests = collector.plan_grep_requests(profile, subscriptions, OBJECT, "ОстаткиПроб")
    paths = [item["arguments"].get("path_glob") for item in requests]
    assert "CommonModules/ПроведениеПоПодписке/Ext/Module.bsl" in paths
    assert "CommonModules/ЧужойОбработчик/Ext/Module.bsl" not in paths


def test_two_handlers_in_one_module_stay_distinct_without_quotes() -> None:
    rows = [
        subscription_row("Первая", "Общий", "ПервыйОбработчик"),
        subscription_row("Вторая", "Общий", "ВторойОбработчик"),
    ]
    transitions = subscription_transitions(subscription_draft(rows))
    assert [item["handler_proc"] for item in transitions] == ["ПервыйОбработчик", "ВторойОбработчик"]
    assert all("path" not in item and "quote" not in item for item in transitions)
    assert all(item["status"] == "draft" for item in transitions)


def test_same_procedure_in_base_and_extension_keeps_owner_without_quote() -> None:
    rows = [
        subscription_row("Базовая", "Общий", "ОдинаковыйОбработчик"),
        subscription_row("Расширяющая", "Общий", "ОдинаковыйОбработчик", owner="extensions/Расш_Пробы"),
    ]
    files = {
        "CommonModules/Общий/Ext/Module.bsl": ["2: Д = Движения.ОстаткиПроб.Добавить();"],
        "extensions/Расш_Пробы/CommonModules/Общий/Ext/Module.bsl": ["2: Д = Движения.ОстаткиПроб.Добавить();"],
    }
    transitions = subscription_transitions(subscription_draft(rows, files=files))
    assert [(item.get("owner"), item.get("extension_name")) for item in transitions] == [
        ("base", ""), ("extension", "extensions/Расш_Пробы")
    ]
    assert all("path" not in item and "quote" not in item for item in transitions)


def test_incomplete_subscription_response_is_visible_without_quote() -> None:
    draft = subscription_draft(
        [subscription_row("Неполная", "Общий", "Обработчик")],
        truncated=True,
        complete=False,
        subscriptions_has_more=True,
    )
    transitions = subscription_transitions(draft)
    assert len(transitions) == 1
    assert "path" not in transitions[0] and "quote" not in transitions[0]
    notes = " ".join(item["note"] for item in draft["limits"]["source_gaps"])
    assert "truncated: true" in notes and "complete: false" in notes


def test_missing_subscription_source_creates_no_transition() -> None:
    row = subscription_row("БезИсточника", "Общий", "Обработчик")
    for key in ("matched_source", "matched_via", "matches_source"):
        del row[key]
    draft = subscription_draft([row])
    assert subscription_transitions(draft) == []
    notes = " ".join(item["note"] for item in draft["limits"]["source_gaps"])
    assert "источник" in notes and "не создана" in notes


def test_defined_type_match_requires_consistent_index_evidence() -> None:
    row = {
        "matches_source": True,
        "matched_source": "cfg:DefinedType.ПроверяемыйДокументРеглУчета",
        "matched_via": "defined_type",
        "defined_type": "DefinedType.ПроверяемыйДокументРеглУчета",
    }
    assert collector._subscription_matches_document(row, DEFINED_TYPE_OBJECT)

    rejected = []
    for key in ("matched_source", "matched_via", "defined_type"):
        missing = dict(row)
        del missing[key]
        rejected.append(missing)
    rejected.extend([
        {**row, "matches_source": False},
        {**row, "matched_via": "type_set"},
        {**row, "matched_via": "unresolved"},
        {**row, "defined_type": "DefinedType.ДругойТип"},
        {**row, "matched_source": "cfg:DefinedType."},
    ])
    assert not any(collector._subscription_matches_document(item, DEFINED_TYPE_OBJECT) for item in rejected)


def test_defined_type_subscription_saved_mcp_replay(tmp_path: Path) -> None:
    output = tmp_path / "materials"
    args = saved_args(output, DEFINED_TYPE_RESPONSES)
    args[args.index(OBJECT)] = DEFINED_TYPE_OBJECT
    args[args.index(str(DUMP))] = str(DEFINED_TYPE_DUMP)
    args[args.index("synthetic-manual-review")] = "defined-type-subscriptions"
    assert collector.main(args) == 0
    findings = json.loads((output / "findings.json").read_text(encoding="utf-8"))
    transitions = subscription_transitions(findings)
    assert [item["subscription"] for item in transitions] == [
        "ПроверкаВложенногоТипа",
        "ПроверкаДокументовОбработкаПроведенияДокумента",
        "ПроверкаПрямогоДокумента",
        "ПроверкаРасширения",
    ]
    assert all(item["status"] == "draft" for item in transitions)
    assert all("path" not in item and "quote" not in item for item in transitions)
    assert all("line_start" not in item and "line_end" not in item for item in transitions)
    assert not any(item["subscription"] in {"ПроверкаЧужогоДокумента", "ПроверкаНеразрешенногоТипа"} for item in transitions)
    extension = next(item for item in transitions if item["subscription"] == "ПроверкаРасширения")
    assert extension["owner"] == "extension"
    assert extension["extension_name"] == "extensions/Расш_Проверка"
    notes = " ".join(item["note"] for item in findings["limits"]["source_gaps"])
    assert "complete: false" in notes
    run = json.loads((output / "run.json").read_text(encoding="utf-8"))
    assert run["automatic_confirmations"] == 0
    review = (output / "review.md").read_text(encoding="utf-8")
    assert "cfg:DefinedType.ПроверяемыйДокументРеглУчета" in review
    assert "cfg:DefinedType.ВложенныйПроверяемыйДокумент" in review
    assert "владелец: расширение extensions/Расш_Проверка" in review
    for name in DEFINED_TYPE_RESPONSES.glob("*.stdio.json"):
        assert (output / "raw" / name.name).read_bytes() == name.read_bytes()


def test_output_cannot_be_created_inside_export(tmp_path: Path, capsys: Any) -> None:
    export = tmp_path / "export"
    shutil.copytree(DUMP, export)
    before = tree_bytes(export)
    args = saved_args(export / "materials")
    args[args.index(str(DUMP))] = str(export)
    assert collector.main(args) != 0
    assert "внутри корня выгрузки" in capsys.readouterr().err
    assert tree_bytes(export) == before
