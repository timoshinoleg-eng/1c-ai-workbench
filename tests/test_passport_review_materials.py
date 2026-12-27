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

import pytest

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
    return [
        "--document",
        OBJECT,
        "--export-root",
        str(DUMP),
        "--saved-responses",
        str(responses),
        "--snapshot-id",
        "synthetic-manual-review",
        "--snapshot-date",
        "2026-12-21",
        "--output",
        str(output),
    ]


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
    assert {item["register"] for item in declarations} == {
        "AccumulationRegister.ОстаткиПроб",
        "InformationRegister.ЦеныПроб",
    }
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
    assert "status confirmed" not in "\n".join(
        line for line in review.splitlines() if not line.startswith("Ни одна находка")
    )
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
    profile = {
        "result": {
            "full_name": OBJECT,
            "modules": [
                {"code_path": "CommonModules/Общий/Ext/Module.bsl", "extension_name": "", "module_type": "Module"},
                {"code_path": "CommonModules/Общий/Ext/Module.bsl", "extension_name": "Расш", "module_type": "Module"},
            ],
            "data_links": {"writes_to_registers": ["AccumulationRegister.ОстаткиПроб"]},
        }
    }
    grep = {
        "result": {
            "files": {"CommonModules/Общий/Ext/Module.bsl": ["8: Д = Движения.ОстаткиПроб.Добавить();"]},
            "truncated": True,
        }
    }
    draft = collector.build_review_draft(profile, grep, None, OBJECT, "ambiguous", "2026-12-21")
    write = next(item for item in draft["findings"] if item["kind"] == "direct_write_candidate")
    assert write["status"] == "draft" and "owner" not in write and "extension_name" not in write
    notes = " ".join(item["note"] for item in draft["limits"]["source_gaps"])
    assert "truncated: true" in notes and "путь без однозначного владельца" in notes


def test_missing_subscription_tool_is_a_limit_not_an_empty_graph(tmp_path: Path) -> None:
    responses = tmp_path / "responses"
    responses.mkdir()
    for name in (collector.PROFILE_NAME, "grep_code.target-001.stdio.json"):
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


def test_multiline_daemon_failure_remains_renderable_and_unconfirmed(tmp_path: Path, monkeypatch) -> None:
    output = tmp_path / "live-materials"
    args = saved_args(output)
    value_index = args.index(str(RESPONSES))
    args[value_index - 1] = "--binary"
    args[value_index] = str(tmp_path / "synthetic-indexer.exe")
    error = "индекс недоступен: демон не готов; код 3221226505;\nsynthetic allocation failed\r\nworker aborted"

    def fail_daemon(*args, **kwargs):
        raise collector.ReviewCollectionError(error)

    monkeypatch.setattr(collector, "run_live_stdio", fail_daemon)
    assert collector.main(args) == 2
    raw = json.loads((output / "raw" / "live-stdio-error.json").read_text(encoding="utf-8"))
    assert raw["error"] == error
    findings = json.loads((output / "findings.json").read_text(encoding="utf-8"))
    assert findings["findings"] == []
    notes = " ".join(item["note"] for item in findings["limits"]["source_gaps"])
    assert "synthetic allocation failed" in notes and "worker aborted" in notes
    assert "\n" not in notes and "\r" not in notes
    assert (output / "passport.md").is_file() and (output / "review.md").is_file()
    run = json.loads((output / "run.json").read_text(encoding="utf-8"))
    assert run["automatic_confirmations"] == 0 and run["whole_export_verified"] is False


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
                {
                    "name": "ПроведениеПоПодписке",
                    "handler_module": "ПроведениеПоПодписке",
                    "matched_source": "cfg:DocumentObject.ПеремещениеПроб",
                    "matches_source": True,
                }
            ]
        }
    }
    requests = collector.plan_grep_requests(
        profile,
        subscriptions,
        OBJECT,
        "ОстаткиПроб",
        candidate_paths=[p.relative_to(DUMP).as_posix() for p in DUMP.rglob("Module.bsl")],
    )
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

    profile = envelope(
        {
            "full_name": OBJECT,
            "modules": [{"code_path": "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"}],
        }
    )
    subscriptions = envelope(
        {
            "subscriptions": [
                {
                    "name": "ПроведениеПоПодписке",
                    "handler_module": "ПроведениеПоПодписке",
                    "matched_source": "cfg:DocumentObject.ПеремещениеПроб",
                    "matches_source": True,
                }
            ]
        }
    )
    requests = collector.plan_grep_requests(
        profile,
        subscriptions,
        OBJECT,
        "ОстаткиПроб",
        candidate_paths=[p.relative_to(DUMP).as_posix() for p in DUMP.rglob("Module.bsl")],
    )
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
        f"Documents/ДругойДокумент{index}/Ext/ObjectModule.bsl": ["3: Выполнить(ИмяМетода);"] for index in range(101)
    }
    grep = {"result": {"files": other_files, "shown": 100, "limit": 100, "truncated": True}}
    draft = collector.build_review_draft(profile, grep, None, OBJECT, "overflow", "2026-12-21")
    review = collector.render_review(draft, {"results": []})
    assert "выдача неполна" in review
    assert "код записи в полученной выдаче не найден" not in review


SUBSCRIPTION_SOURCE = (
    ROOT / "tests" / "fixtures" / "passport-review-subscription-source" / "get_event_subscriptions.stdio.json"
)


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
    grep = {
        "result": {
            "files": (
                files
                if files is not None
                else {"CommonModules/Общий/Ext/Module.bsl": ["2: Д = Движения.ОстаткиПроб.Добавить();"]}
            )
        }
    }
    subscriptions = {"result": {"subscriptions": rows, **response_flags}}
    return collector.build_review_draft(profile, grep, subscriptions, OBJECT, "subscriptions", "2026-12-22")


def subscription_transitions(draft: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in draft["findings"] if item["kind"] == "subscription_handler_candidate"]


def test_subscription_selects_exact_target_row_not_first() -> None:
    profile = collector.importer.read_saved_tool_json(RESPONSES / "get_object_profile.stdio.json")
    grep = collector._read_grep_responses(RESPONSES)
    subscriptions = collector.importer.read_saved_tool_json(SUBSCRIPTION_SOURCE)
    draft = collector.build_review_draft(profile, grep, subscriptions, OBJECT, "source-filter", "2026-12-22")
    transitions = subscription_transitions(draft)
    assert [item["subscription"] for item in transitions] == ["ПроведениеПоПодписке"]
    assert transitions[0]["matched_source"] == "cfg:DocumentObject.ПеремещениеПроб"
    assert "path" not in transitions[0] and "quote" not in transitions[0]
    requests = collector.plan_grep_requests(
        profile,
        subscriptions,
        OBJECT,
        "ОстаткиПроб",
        candidate_paths=[p.relative_to(DUMP).as_posix() for p in DUMP.rglob("Module.bsl")],
    )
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
        ("base", ""),
        ("extension", "extensions/Расш_Пробы"),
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
    assert collector._subscription_matches_document(row, DEFINED_TYPE_OBJECT, request_bound=True)

    rejected = []
    for key in ("matched_source", "matched_via", "defined_type"):
        missing = dict(row)
        del missing[key]
        rejected.append(missing)
    rejected.extend(
        [
            {**row, "matches_source": False},
            {**row, "matched_via": "type_set"},
            {**row, "matched_via": "unresolved"},
            {**row, "defined_type": "DefinedType.ДругойТип"},
            {**row, "matched_source": "cfg:DefinedType."},
        ]
    )
    assert not any(
        collector._subscription_matches_document(item, DEFINED_TYPE_OBJECT, request_bound=True) for item in rejected
    )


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


def _fixture_request(directory: Path, document: str) -> None:
    """Isolate a bad subscription binding. Without a trusted handler or profile module, the plan is unscoped."""
    path = directory / collector.REQUESTS_NAME
    manifest = json.loads(path.read_bytes())
    records = manifest["responses"]
    records[collector.SUBSCRIPTIONS_NAME]["request"]["params"]["arguments"]["source"] = document
    for target in directory.glob("grep_code.target-*.stdio.json"):
        pair = records.pop(target.name)
        if target.name == "grep_code.target-001.stdio.json":
            del pair["request"]["params"]["arguments"]["path_glob"]
            records[collector.GREP_NAME] = pair
            target.rename(directory / collector.GREP_NAME)
        else:
            target.unlink()
    path.write_text(json.dumps(manifest), encoding="utf-8")


def test_foreign_defined_type_response_with_other_document_request_is_not_attributed(tmp_path: Path) -> None:
    responses = tmp_path / "responses"
    shutil.copytree(DEFINED_TYPE_RESPONSES, responses)
    _fixture_request(responses, "Document.ЧужойДокумент")
    output = tmp_path / "out"
    args = saved_args(output, responses)
    args[args.index(OBJECT)] = DEFINED_TYPE_OBJECT
    args[args.index(str(DUMP))] = str(DEFINED_TYPE_DUMP)
    assert collector.main(args) == 0
    findings = json.loads((output / "findings.json").read_text(encoding="utf-8"))
    assert subscription_transitions(findings) == []
    assert "привяз" in (output / "review.md").read_text(encoding="utf-8").lower()


def test_byte_swapped_subscription_response_invalidates_request_binding(tmp_path: Path) -> None:
    responses = tmp_path / "responses"
    shutil.copytree(DEFINED_TYPE_RESPONSES, responses)
    _fixture_request(responses, DEFINED_TYPE_OBJECT)
    # Even semantically identical JSON with different bytes is not the captured response.
    path = responses / collector.SUBSCRIPTIONS_NAME
    path.write_bytes(path.read_bytes() + b"\n")
    output = tmp_path / "out"
    args = saved_args(output, responses)
    args[args.index(OBJECT)] = DEFINED_TYPE_OBJECT
    args[args.index(str(DUMP))] = str(DEFINED_TYPE_DUMP)
    assert collector.main(args) == 0
    findings = json.loads((output / "findings.json").read_text(encoding="utf-8"))
    assert subscription_transitions(findings) == []
    assert "SHA-256" in (output / "review.md").read_text(encoding="utf-8")


def test_unbound_legacy_and_defined_type_rows_are_not_attributed() -> None:
    legacy = subscription_row("Старая", "Общий", "Обработчик")
    for field in ("matched_source", "matched_via"):
        del legacy[field]
    typed = subscription_row("Тип", "Общий", "Обработчик")
    typed.update({"matched_via": "defined_type", "matched_source": "cfg:DefinedType.X", "defined_type": "DefinedType.X"})
    assert not collector._subscription_matches_document(legacy, OBJECT)
    assert not collector._subscription_matches_document(typed, OBJECT)


def test_contradictory_exact_row_is_not_attributed() -> None:
    row = subscription_row("Подписка", "Общий", "Обработчик")
    assert collector._subscription_matches_document(row, OBJECT)
    assert not collector._subscription_matches_document({**row, "matched_via": "unresolved"}, OBJECT)
    assert not collector._subscription_matches_document({**row, "defined_type": "DefinedType.X"}, OBJECT)
    assert not collector._subscription_matches_document({**row, "requested_source": "Document.Чужой"}, OBJECT)


def test_handler_paths_are_observed_not_guessed_from_subscription_owner() -> None:
    base = "CommonModules/Общий/Ext/Module.bsl"
    extension = "extensions/РеальныйОбработчик/CommonModules/Общий/Ext/Module.bsl"
    profile = {
        "result": {
            "full_name": OBJECT,
            "modules": [
                {"code_path": base, "extension_name": ""},
                {"code_path": extension, "extension_name": "extensions/РеальныйОбработчик"},
            ],
        }
    }
    row = subscription_row("Подписка", "CommonModule.Общий", "Обработчик", owner="extensions/ВладелецПодписки")
    subs = {"result": {"subscriptions": [row]}}
    requests = collector.plan_grep_requests(profile, subs, OBJECT, "Движения")
    paths = [request["arguments"].get("path_glob") for request in requests]
    assert paths == [base, extension]
    draft = collector.build_review_draft(profile, {"result": {"files": {}}}, subs, OBJECT, "owner", "2026-12-22")
    transition = subscription_transitions(draft)[0]
    assert transition["extension_name"] == "extensions/ВладелецПодписки"
    assert transition["handler_candidate_paths"] == [base, extension]
    assert transition["handler_resolution"] == "ambiguous"
    assert "handler_owner" not in transition and "path" not in transition


def test_grep_dedup_preserves_incomplete_and_warning_flags(tmp_path: Path) -> None:
    path = "CommonModules/Общий/Ext/Module.bsl"

    def save(name: str, id_: int, result: dict[str, Any]) -> None:
        data = {
            "jsonrpc": "2.0",
            "id": id_,
            "result": {
                "isError": False,
                "content": [{"type": "text", "text": json.dumps({"result": result}, ensure_ascii=False)}],
            },
        }
        (tmp_path / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    save(
        "grep_code.target-001.stdio.json",
        10,
        {"files": {path: ["2: строка", "3: другое"]}, "complete": True, "shown": 2, "warnings": ["one"]},
    )
    save(
        "grep_code.target-002.stdio.json",
        11,
        {
            "files": {path.replace("/", "\\"): ["02: строка", "2: другой текст"]},
            "complete": False,
            "truncated": True,
            "shown": 2,
            "warnings": ["one", "two"],
        },
    )
    merged = collector._read_grep_responses(tmp_path)["result"]
    assert merged["files"] == {path: ["2: строка", "3: другое", "2: другой текст"]}
    assert merged["shown"] == 3
    assert merged["complete"] is False and merged["truncated"] is True
    assert merged["warnings"] == ["one", "two"]


def test_short_subscription_owner_does_not_become_extension_or_base() -> None:
    draft = subscription_draft([subscription_row("Неизвестная", "Общий", "Обработчик", owner="Расш")])
    transition = subscription_transitions(draft)[0]
    assert "owner" not in transition and "extension_name" not in transition


def test_saved_legacy_without_sidecar_does_not_create_transition(tmp_path: Path) -> None:
    responses = tmp_path / "responses"
    shutil.copytree(RESPONSES, responses)
    (responses / "mcp-requests.json").unlink(missing_ok=True)
    output = tmp_path / "out"
    assert collector.main(saved_args(output, responses)) == 0
    findings = json.loads((output / "findings.json").read_text(encoding="utf-8"))
    assert subscription_transitions(findings) == []
    assert "Нет сохранённой привязки" in (output / "review.md").read_text(encoding="utf-8")


def test_direct_source_with_transport_echo_mismatch_is_not_attributed() -> None:
    draft = subscription_draft(
        [subscription_row("Подписка", "Общий", "Обработчик")],
        requested_source="Document.Чужой",
    )
    assert subscription_transitions(draft) == []


def test_duplicate_owner_for_same_handler_path_stays_ambiguous() -> None:
    path = "CommonModules/Общий/Ext/Module.bsl"
    profile = {
        "result": {
            "full_name": OBJECT,
            "modules": [{"code_path": path, "extension_name": ""}, {"code_path": path, "extension_name": "extensions/Расш"}],
        }
    }
    subs = {"result": {"subscriptions": [subscription_row("Подписка", "Общий", "Обработчик")]}}
    draft = collector.build_review_draft(profile, {"result": {"files": {}}}, subs, OBJECT, "owner", "2026-12-22")
    transition = subscription_transitions(draft)[0]
    assert transition["handler_resolution"] == "ambiguous"
    assert "handler_owner" not in transition


def test_actual_extension_handler_candidate_is_retained_even_if_subscription_base() -> None:
    path = "extensions/Handler/CommonModules/Общий/Ext/Module.bsl"
    profile = {
        "result": {
            "full_name": OBJECT,
            "modules": [
                {"code_path": path, "extension_name": "extensions/Handler"},
            ],
        }
    }
    subs = {"result": {"subscriptions": [subscription_row("Подписка", "CommonModule.Общий", "Обработчик")]}}
    draft = collector.build_review_draft(profile, {"result": {"files": {}}}, subs, OBJECT, "owner", "2026-12-22")
    transition = subscription_transitions(draft)[0]
    assert transition["owner"] == "base"
    assert transition["handler_owner"] == "extensions/Handler"
    assert transition["handler_candidate_paths"] == [path]
    assert transition["status"] == "draft"
    assert "path" not in transition and "quote" not in transition


def test_live_materials_preserve_exact_response_bytes_and_request_pair(tmp_path: Path, monkeypatch: Any) -> None:
    # No daemon/binary executed: fake captured responses test the production write,
    # hash, re-read, and attribution path. CRLF detects accidental reserialization.
    raw = {p.name: p.read_bytes().replace(b"\n", b"\r\n") for p in RESPONSES.glob("*.stdio.json")}
    records = json.loads((RESPONSES / collector.REQUESTS_NAME).read_bytes())["responses"]
    for name, blob in raw.items():
        records[name]["response_sha256"] = hashlib.sha256(blob).hexdigest()
    monkeypatch.setattr(
        collector,
        "run_live_stdio",
        lambda *_, **_kwargs: {
            "responses": {k: json.loads(v) for k, v in raw.items()},
            "raw_responses": raw,
            "request_records": records,
            "warnings": [],
            "binary_version": "test fixture",
            "binary_sha256": "0" * 64,
            "log": [],
        },
    )
    output = tmp_path / "out"
    args = saved_args(output)
    index = args.index("--saved-responses")
    args[index : index + 2] = ["--binary", str(tmp_path / "not-executed")]
    assert collector.main(args) == 0
    for name, expected in raw.items():
        assert (output / "raw" / name).read_bytes() == expected
    manifest = json.loads((output / "raw" / "mcp-requests.json").read_bytes())
    assert manifest["responses"] == records
    assert len(subscription_transitions(json.loads((output / "findings.json").read_bytes()))) == 1


def test_render_manual_quote_preserves_whitespace_and_backticks() -> None:
    quote = "    А = ```;"
    draft = subscription_draft([], files={"CommonModules/Общий/Ext/Module.bsl": ["2: " + quote]})
    assert any(item["quote"] == quote for item in draft["findings"] if "quote" in item)
    rendered = collector.render_review(draft, {"results": []})
    assert "\n````bsl\n" + quote + "\n````\n" in rendered


def test_muse_typed_rows_require_bound_concrete_member_and_request() -> None:
    row = {
        "name": "ТиповаяПодписка",
        "event": "ОбработкаПроведения",
        "handler_module": "Общий",
        "handler_proc": "Обработчик",
        "owner": "extensions/Расш_Пробы",
        "requested_source": OBJECT,
        "matches_source": True,
        "matched_source": "cfg:DocumentObject.ПеремещениеПроб",
        "matched_via": "type_set",
        "defined_type": "ПроводимыеДокументы",
        "complete": True,
    }
    assert collector._subscription_matches_document(row, OBJECT, request_bound=True)
    assert collector._subscription_matches_document({**row, "matched_via": "defined_type"}, OBJECT, request_bound=True)
    assert not collector._subscription_matches_document(row, OBJECT)
    for bad in (
        {**row, "requested_source": "Document.Чужой"},
        {**row, "matched_source": "cfg:DocumentRef.ПеремещениеПроб"},
        {**row, "matched_source": "cfg:DocumentObject.Чужой"},
        {**row, "defined_type": None},
        {**row, "defined_type": "путь/к/типу"},
        {**row, "matched_via": "exact"},
        {**row, "matches_source": False},
        {key: value for key, value in row.items() if key != "requested_source"},
    ):
        assert not collector._subscription_matches_document(bad, OBJECT, request_bound=True)
    path = "CommonModules/Общий/Ext/Module.bsl"
    envelope = {"result": {"requested_source": OBJECT, "subscriptions": [row]}}
    requests = collector.plan_grep_requests(
        None, envelope, OBJECT, "ОстаткиПроб", request_bound=True, candidate_paths=[path]
    )
    assert [q["arguments"].get("path_glob") for q in requests] == [path]
    draft = {"findings": [], "limits": {"source_gaps": []}}
    collector._add_subscription_transition(draft, envelope, OBJECT, binding="bound", candidate_paths=[path])
    transition = subscription_transitions(draft)[0]
    assert transition["status"] == "draft" and transition["extension_name"] == "extensions/Расш_Пробы"
    assert transition["defined_type"] == "ПроводимыеДокументы"
    assert transition["matched_via"] == "type_set"
    assert "quote" not in transition and "path" not in transition


def test_procedure_is_not_inferred_from_incomplete_or_ambiguous_file_map() -> None:
    path = "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"
    procedure = {"name": "ОбработкаПроведения", "line_start": 1, "line_end": 6}
    for file_path, functions, total, expected in [
        (path, [procedure], 1, "ОбработкаПроведения"),
        ("another.bsl", [procedure], 1, None),
        (path, [procedure], 2, None),
        (path, [procedure, {**procedure, "name": "ДругойМетод"}], 2, None),
        (path, [procedure, {"name": "НеизвестныйДиапазон"}], 2, None),
    ]:
        source = (DUMP / path).read_bytes()
        finding = {
            "kind": "direct_write_candidate",
            "path": path,
            "line_start": 3,
            "line_end": 3,
            "quote": source.decode("utf-8-sig").splitlines()[2],
        }
        summary = {
            "file": {"path": file_path, "language": "bsl", "lines_total": 6, "file_size": len(source)},
            "functions": functions,
            "functions_total": total,
        }
        collector._match_source_procedures([finding], summary, path, source)
        assert finding.get("procedure") == expected


def test_replay_uses_bound_live_file_maps_without_confirming_findings(tmp_path: Path) -> None:
    fixture = ROOT / "tests" / "fixtures" / "passport-review-live-replay-67"
    output = tmp_path / "review"
    args = [*saved_args(output, fixture / "raw"), "--preflight", str(fixture / "capture.json")]
    args += ["--pattern", "Движения|Регистры|Выполнить|Вычислить"]
    assert collector.main(args) == 0
    draft = json.loads((output / "findings.json").read_text(encoding="utf-8"))
    direct = [f for f in draft["findings"] if f["kind"] == "direct_write_candidate"]
    proven = [f for f in direct if f.get("owner") in {"base", "extension"}]
    assert len(proven) == 2
    assert all(f.get("procedure") == "ОбработкаПроведения" for f in proven)
    assert all(f["status"] == "draft" for f in draft["findings"])
    for source in (fixture / "raw").glob("*.json"):
        assert (output / "raw" / source.name).read_bytes() == source.read_bytes()


def test_replay_refuses_unbound_stale_or_ambiguous_file_maps(tmp_path: Path) -> None:
    fixture = ROOT / "tests" / "fixtures" / "passport-review-live-replay-67"
    summary = "file-summary-1001.stdio.json"
    for case in ("changed_bytes", "wrong_id", "wrong_repo", "wrong_name", "duplicate", "no_capture"):
        raw = tmp_path / case / "raw"
        shutil.copytree(fixture / "raw", raw)
        path = raw / summary
        binding = raw / "mcp-requests.json"
        manifest = json.loads(binding.read_text(encoding="utf-8"))
        response = json.loads(path.read_text(encoding="utf-8"))
        if case == "changed_bytes":
            path.write_bytes(path.read_bytes() + b"\n")
        elif case == "wrong_id":
            response["id"] = 999
        elif case == "wrong_repo":
            manifest["responses"][summary]["request"]["params"]["arguments"]["repo"] = "another"
        elif case == "wrong_name":
            payload = json.loads(response["result"]["content"][0]["text"])
            payload["result"]["functions"][0]["name"] = "ЧужаяПроцедура"
            response["result"]["content"][0]["text"] = json.dumps(payload, ensure_ascii=False)
        elif case == "duplicate":
            duplicate = "file-summary-9999.stdio.json"
            (raw / duplicate).write_bytes(path.read_bytes())
            manifest["responses"][duplicate] = manifest["responses"][summary]
        if case in {"wrong_id", "wrong_name"}:
            path.write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
            manifest["responses"][summary]["response_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        binding.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        output = tmp_path / case / "review"
        args = [*saved_args(output, raw), "--pattern", "Движения|Регистры|Выполнить|Вычислить"]
        if case != "no_capture":
            args += ["--preflight", str(fixture / "capture.json")]
        assert collector.main(args) == 0
        draft = json.loads((output / "findings.json").read_text(encoding="utf-8"))
        direct = [f for f in draft["findings"] if f["kind"] == "direct_write_candidate"]
        base = next(f for f in direct if f.get("owner") == "base")
        extension = next(f for f in direct if f.get("owner") == "extension")
        assert "procedure" not in base, case
        if case != "no_capture":
            assert extension.get("procedure") == "ОбработкаПроведения", case
        else:
            assert "procedure" not in extension, case
        assert all(f["status"] == "draft" for f in draft["findings"])


def test_default_grep_and_explicit_pattern(tmp_path):
    import re

    args = saved_args(tmp_path / "run")
    i = args.index("--saved-responses")
    args[i : i + 2] = ["--binary", "indexer"]
    explicit = "Движения|Регистры|Выполнить|Вычислить"
    assert collector._parse_args([*args, "--pattern", explicit]).pattern == explicit
    pattern = collector._parse_args(args).pattern
    requests = collector.plan_grep_requests(None, None, OBJECT, pattern)
    assert re.search(requests[0]["arguments"]["regex"], "движения.ОстаткиПроб.Добавить()")


@pytest.mark.parametrize("collision", ["остаткипроб", "ОстаткиПроб", None])
def test_replay_register_case_and_collision(tmp_path, collision):
    raw = tmp_path / f"raw-{collision}"
    shutil.copytree(RESPONSES, raw)
    grep = raw / "grep_code.target-001.stdio.json"
    grep.write_text(
        grep.read_text(encoding="utf8").replace("Движения.ОстаткиПроб.Добавить(", "движения.остаткипроб.добавить("),
        encoding="utf8",
    )
    if collision:
        profile = raw / collector.PROFILE_NAME
        envelope = json.loads(profile.read_bytes())
        part = envelope["result"]["content"][0]
        payload = json.loads(part["text"])
        payload["result"]["data_links"]["writes_to_registers"].append(f"InformationRegister.{collision}")
        part["text"] = json.dumps(payload)
        profile.write_text(json.dumps(envelope), encoding="utf8")
    sidecar = raw / collector.REQUESTS_NAME
    manifest = json.loads(sidecar.read_bytes())
    for name in (collector.PROFILE_NAME, grep.name):
        manifest["responses"][name]["response_sha256"] = hashlib.sha256((raw / name).read_bytes()).hexdigest()
    sidecar.write_text(json.dumps(manifest), encoding="utf-8")
    out = tmp_path / f"out-{collision}"
    export = tmp_path / "export"
    shutil.copytree(DUMP, export)
    module = export / "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"
    module.write_bytes(
        module.read_bytes().replace("Движения.ОстаткиПроб.Добавить(".encode(), "движения.остаткипроб.добавить(".encode())
    )
    args = saved_args(out, raw)
    args[args.index("--export-root") + 1] = str(export)
    assert collector.main(args) == 0
    links = json.loads((out / "link-check.json").read_bytes())
    draft = json.loads((out / "findings.json").read_bytes())
    item = next(row for row in draft["findings"] if row.get("owner") == "base" and row.get("line_start") == 3)
    assert next(row for row in links["results"] if row["id"] == item["id"])["text"]["status"] == "match"
    assert "движения.остаткипроб.добавить(" in item["quote"]
    if collision:
        assert "register" not in item
        assert item["kind"] == "manual_review_candidate" and item["status"] == "draft"
        assert any(item["id"] in gap["what"] and "неоднознач" in gap["note"] for gap in draft["limits"]["source_gaps"])
    else:
        assert item.get("register") == "AccumulationRegister.ОстаткиПроб"
