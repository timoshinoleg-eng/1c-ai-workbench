# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "passport-import"
PROFILE = FIXTURES / "get_object_profile.json"
GREP = FIXTURES / "grep_code.json"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


importer = _load("passport_import", ROOT / "scripts" / "30_import_passport_draft.py")
passport = _load("document_passport_for_import", ROOT / "scripts" / "29_render_document_passport.py")


def section(text: str, start: str, end: str | None) -> str:
    begin = text.index(start)
    if end is None:
        return text[begin:]
    return text[begin : text.index(end, begin + len(start))]


def import_args(output: Path) -> list[str]:
    return [
        "--profile",
        str(PROFILE),
        "--grep-code",
        str(GREP),
        "--snapshot-id",
        "synthetic-prihod-import",
        "--snapshot-date",
        "2026-12-20",
        "--output",
        str(output),
    ]


def test_same_inputs_build_the_same_draft() -> None:
    profile = json.loads(PROFILE.read_text(encoding="utf-8"))
    grep_code = json.loads(GREP.read_text(encoding="utf-8"))
    first = importer.build_draft(profile, grep_code, "synthetic-prihod-import", "2026-12-20")
    second = importer.build_draft(
        json.loads(json.dumps(profile, sort_keys=True)),
        json.loads(json.dumps(grep_code, sort_keys=True)),
        "synthetic-prihod-import",
        "2026-12-20",
    )
    assert first == second
    assert first["provenance"] == "imported-unreviewed"
    assert all(item["status"] == "draft" for item in first["findings"])
    assert all(item["status"] != "confirmed" for item in first["findings"])


def test_base_and_extension_stay_separate() -> None:
    draft = importer.build_draft(
        json.loads(PROFILE.read_text(encoding="utf-8")),
        json.loads(GREP.read_text(encoding="utf-8")),
        "synthetic-prihod-import",
        "2026-12-20",
    )
    findings = draft["findings"]
    base = [item for item in findings if item.get("owner") == "base"]
    extension = [item for item in findings if item.get("owner") == "extension"]
    assert [item["quote"] for item in base] == [
        "Движения.ОстаткиТоваров.Записывать = Истина;",
        "Движение = Движения.ОстаткиТоваров.Добавить();",
    ]
    assert {item["path"] for item in base} == {"Documents/ПриходТовара/Ext/ObjectModule.bsl"}
    assert {item["extension_name"] for item in base} == {""}
    assert [item["quote"] for item in extension] == [
        "Движение = Движения.ОстаткиТоваров.ДобавитьПриход();",
        "Движение.Количество = КоличествоРасширения;",
    ]
    assert {item["path"] for item in extension} == {"extensions/Расш_Склад/Documents/ПриходТовара/Ext/ObjectModule.bsl"}
    assert {item["extension_name"] for item in extension} == {"extensions/Расш_Склад"}
    assert "Движение = Движения.ОстаткиТоваров.Добавить();" not in {item["quote"] for item in extension}
    assert "ДобавитьПриход();" not in "".join(item["quote"] for item in base)
    loose = [item for item in findings if item.get("kind") == "unclassified" and "owner" not in item]
    assert len(loose) == 1
    assert loose[0]["path"] == "CommonModules/Чужой/Ext/Module.bsl"
    assert loose[0]["quote"] == 'Сообщить("вне профиля");'


def test_incomplete_coordinates_are_not_filled_in() -> None:
    draft = importer.build_draft(
        json.loads(PROFILE.read_text(encoding="utf-8")),
        json.loads(GREP.read_text(encoding="utf-8")),
        "synthetic-prihod-import",
        "2026-12-20",
    )
    assert all("это не координата" not in item.get("quote", "") for item in draft["findings"])
    assert all("line_start" not in item or item["line_start"] >= 1 for item in draft["findings"])
    notes = " ".join(item["note"] for item in draft["limits"]["source_gaps"])
    assert "это не координата" in notes
    registers = [item for item in draft["findings"] if item["kind"] == "register_declaration"]
    assert len(registers) == 1
    register = registers[0]
    assert register["status"] == "draft"
    assert register["register"] == "AccumulationRegister.ОстаткиТоваров"
    assert "quote" not in register
    assert "path" not in register
    assert "owner" not in register
    assert "line_start" not in register
    assert draft["declared_registers"] == []
    assert all(item["kind"] != "direct_write" for item in draft["findings"])
    assert "доказательство записи" in notes


def test_import_is_unconfirmed_until_a_human_marks_one_finding() -> None:
    draft = importer.build_draft(
        json.loads(PROFILE.read_text(encoding="utf-8")),
        json.loads(GREP.read_text(encoding="utf-8")),
        "synthetic-prihod-import",
        "2026-12-20",
    )
    report = passport.render_passport(draft)
    confirmed = section(report, "## Подтверждённые оператором находки", "## Не вошло в подтверждённые находки")
    assert "Добавить();" not in confirmed
    assert "ДобавитьПриход();" not in confirmed
    assert 'Сообщить("вне профиля");' not in confirmed
    assert "Оператор не приложил подтверждённой прямой записи" in confirmed
    target = next(
        item for item in draft["findings"] if item.get("quote") == "Движение = Движения.ОстаткиТоваров.Добавить();"
    )
    target["status"] = "confirmed"
    target["kind"] = "direct_write"
    target["procedure"] = "ОбработкаПроведения"
    target["register"] = "AccumulationRegister.ОстаткиТоваров"
    marked = passport.render_passport(draft)
    marked_confirmed = section(marked, "## Подтверждённые оператором находки", "## Не вошло в подтверждённые находки")
    assert target["id"] in marked_confirmed
    assert "Движение = Движения.ОстаткиТоваров.Добавить();" in marked_confirmed
    assert "ДобавитьПриход();" not in marked_confirmed
    assert "КоличествоРасширения" not in marked_confirmed
    assert 'Сообщить("вне профиля");' not in marked_confirmed
    assert "AccumulationRegister.ОстаткиТоваров" in marked_confirmed
    others = [item["id"] for item in draft["findings"] if item["id"] != target["id"]]
    assert others
    assert all(item_id not in marked_confirmed for item_id in others)


def test_cli_does_not_overwrite_inputs_or_existing_output(tmp_path: Path, capsys: Any) -> None:
    profile = tmp_path / "get_object_profile.json"
    grep_code = tmp_path / "grep_code.json"
    profile.write_bytes(PROFILE.read_bytes())
    grep_code.write_bytes(GREP.read_bytes())
    existing = tmp_path / "draft.json"
    existing.write_bytes(b"KEEP\x00")
    common = [
        "--profile",
        str(profile),
        "--grep-code",
        str(grep_code),
        "--snapshot-id",
        "synthetic-prihod-import",
        "--snapshot-date",
        "2026-12-20",
    ]
    same_input = importer.main([*common, "--output", str(profile)])
    same_err = capsys.readouterr()
    assert same_input != 0
    assert profile.read_bytes() == PROFILE.read_bytes()
    assert grep_code.read_bytes() == GREP.read_bytes()
    assert "совпадает" in same_err.err
    refused = importer.main([*common, "--output", str(existing)])
    refused_err = capsys.readouterr()
    assert refused != 0
    assert existing.read_bytes() == b"KEEP\x00"
    assert profile.read_bytes() == PROFILE.read_bytes()
    assert "уже существует" in refused_err.err
    created = tmp_path / "nested" / "draft.json"
    assert importer.main([*common, "--output", str(created)]) == 0
    written = json.loads(created.read_text(encoding="utf-8"))
    assert written["provenance"] == "imported-unreviewed"
    assert all(item["status"] == "draft" for item in written["findings"])
    assert profile.read_bytes() == PROFILE.read_bytes()
    assert grep_code.read_bytes() == GREP.read_bytes()


def test_truncated_grep_and_ambiguous_owner_remain_unconfirmed_warnings() -> None:
    profile = {
        "result": {
            "full_name": "Document.ПриходТовара",
            "modules": [
                {
                    "code_path": "Documents/ПриходТовара/Ext/ObjectModule.bsl",
                    "extension_name": "",
                    "module_type": "ObjectModule",
                },
                {
                    "code_path": "CommonModules/Чужой/Ext/Module.bsl",
                    "extension_name": "",
                    "module_type": "Module",
                },
                {
                    "code_path": "CommonModules/Чужой/Ext/Module.bsl",
                    "extension_name": "Расш",
                    "module_type": "Module",
                },
            ],
        }
    }
    grep_code = {
        "result": {
            "truncated": True,
            "files": {
                "CommonModules/Чужой/Ext/Module.bsl": [
                    '3: Сообщить("вне профиля");',
                    "4: Возврат;",
                ],
                "Documents/ПриходТовара/Ext/ObjectModule.bsl": [
                    "14: Движения.ОстаткиТоваров.Записывать = Истина;",
                ],
            },
        }
    }
    draft = importer.build_draft(profile, grep_code, "synthetic-truncated", "2026-12-21")
    assert all(item["status"] == "draft" for item in draft["findings"])
    assert all(item["status"] != "confirmed" for item in draft["findings"])
    ambiguous = [item for item in draft["findings"] if item["path"] == "CommonModules/Чужой/Ext/Module.bsl"]
    assert [item["quote"] for item in ambiguous] == ['Сообщить("вне профиля");', "Возврат;"]
    assert all("owner" not in item and "extension_name" not in item for item in ambiguous)
    owned = next(item for item in draft["findings"] if item["path"].startswith("Documents/"))
    assert owned["owner"] == "base"
    assert owned["quote"] == "Движения.ОстаткиТоваров.Записывать = Истина;"
    marks = [item for item in draft["limits"]["source_gaps"] if item["note"].startswith("Ручная сверка:")]
    assert len(marks) == 1
    assert marks[0]["what"] == "CommonModules/Чужой/Ext/Module.bsl"
    warnings = [item["note"] for item in draft["limits"]["source_gaps"] if "truncated: true" in item["note"]]
    assert len(warnings) == 1
    report = passport.render_passport(draft)
    confirmed = section(report, "## Подтверждённые оператором находки", "## Не вошло в подтверждённые находки")
    assert "truncated: true" in report
    assert "Ручная сверка: путь без однозначного владельца" in report
    assert report.count("Ручная сверка:") == 1
    assert "Отдельных пробелов разбора нет" not in report
    assert 'Сообщить("вне профиля");' not in confirmed
    assert "Возврат;" not in confirmed
    assert "Записывать = Истина;" not in confirmed
    assert "Оператор не приложил подтверждённой прямой записи" in confirmed
    assert "Оператор не приложил подтверждённого объявления регистра" in confirmed
