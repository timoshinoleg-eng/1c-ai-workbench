# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "29_render_document_passport.py"
FIXTURE = ROOT / "tests" / "fixtures" / "document-passport" / "prihod-tovara.findings.json"
EXAMPLE = FIXTURE.with_name("prihod-tovara.passport.md")

spec = importlib.util.spec_from_file_location("document_passport", MODULE_PATH)
assert spec and spec.loader
passport = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = passport
spec.loader.exec_module(passport)


def load_fixture() -> dict[str, object]:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def section(text: str, start: str, end: str | None) -> str:
    begin = text.index(start)
    if end is None:
        return text[begin:]
    finish = text.index(end, begin + len(start))
    return text[begin:finish]


def test_same_input_renders_same_markdown() -> None:
    payload = load_fixture()
    first = passport.render_passport(payload)
    second = passport.render_passport(json.loads(json.dumps(payload, ensure_ascii=False, sort_keys=True)))
    assert first == second
    assert first.endswith("\n")
    assert "\r" not in first
    assert "synthetic-prihod-2026-12-20" in first
    assert "2026-12-20" in first
    assert "Document.ПриходТовара" in first
    assert EXAMPLE.read_bytes() == first.encode("utf-8")


def test_base_and_extension_stay_separate() -> None:
    report = passport.render_passport(load_fixture())
    direct = section(report, "### Прямая запись", "### Только объявление регистра")
    base = section(direct, "#### База", "#### Расширение «Расш_Склад»")
    extension = direct.split("#### Расширение «Расш_Склад»", 1)[1]
    assert "`ОбработкаПроведения`" in base
    assert "`ОбработкаПроведения`" in extension
    assert "Движение = Движения.ОстаткиТоваров.Добавить();" in base
    assert "Движение = Движения.ОстаткиТоваров.Добавить();" not in extension
    assert "Движение.Количество = КоличествоРасширения;" in extension
    assert "Движение.Количество = КоличествоРасширения;" not in base
    assert "`Documents/ПриходТовара/Ext/ObjectModule.bsl`" in base
    assert "`Documents/ПриходТовара/Ext/ObjectModule.bsl`" not in extension
    assert "`extensions/Расш_Склад/Documents/ПриходТовара/Ext/ObjectModule.bsl`" in extension
    assert "`extensions/Расш_Склад/Documents/ПриходТовара/Ext/ObjectModule.bsl`" not in base
    assert "syn-base-write" in base
    assert "syn-ext-write" not in base
    assert "syn-ext-write" in extension
    assert "syn-base-write" not in extension


def test_direct_write_is_not_a_register_declaration() -> None:
    report = passport.render_passport(load_fixture())
    confirmed = section(report, "## Подтверждённые оператором находки", "## Не вошло в подтверждённые находки")
    direct = section(confirmed, "### Прямая запись", "### Только объявление регистра")
    declared = section(confirmed, "### Только объявление регистра", None)
    assert "syn-base-write" in direct
    assert "syn-ext-write" in direct
    assert "syn-register-declared" not in direct
    assert "xr:MDObjectRef" not in direct
    assert "syn-register-declared" in declared
    assert "xr:MDObjectRef" in declared
    assert "Движение = Движения.ОстаткиТоваров.Добавить();" not in declared
    assert "Движение.Количество = КоличествоРасширения;" not in declared
    assert "InformationRegister.ЦеныПоставщиков" in report
    assert "не запись в коде" in report


def test_missing_reference_and_bad_range_are_not_confirmed() -> None:
    report = passport.render_passport(load_fixture())
    confirmed = section(report, "## Подтверждённые оператором находки", "## Не вошло в подтверждённые находки")
    excluded = section(report, "## Не вошло в подтверждённые находки", "## Ручная проверка")
    assert "syn-missing-path" not in confirmed
    assert "syn-bad-range" not in confirmed
    assert "syn-unconfirmed-branch" not in confirmed
    assert "Движения.РезервыТоваров.Записать();" not in report
    assert "Движения.СвободныеОстатки.Записать();" not in report
    assert "syn-missing-path" in excluded
    assert "нет относительного пути или цитаты" in excluded
    assert "syn-bad-range" in excluded
    assert "диапазон строк не целые числа от 1, либо конец раньше начала" in excluded
    assert "syn-unconfirmed-branch" in excluded
    manual = section(report, "## Ручная проверка", None)
    assert "Выполнить(ИмяПроцедуры);" in manual
    assert "Выполнить(ИмяПроцедуры);" not in confirmed
    assert "Генератор код не запускал" in manual
    assert "не является утверждением, что объекта нет в конфигурации" in report


def test_owner_conflict_is_not_folded_into_the_other_side() -> None:
    payload = load_fixture()
    findings = payload["findings"]
    assert isinstance(findings, list)
    base = next(item for item in findings if item["id"] == "syn-base-write")
    base["extension_name"] = "Расш_Склад"
    report = passport.render_passport(payload)
    confirmed = section(report, "## Подтверждённые оператором находки", "## Не вошло в подтверждённые находки")
    direct = section(confirmed, "### Прямая запись", "### Только объявление регистра")
    assert "syn-base-write" not in confirmed
    assert "Движение = Движения.ОстаткиТоваров.Добавить();" not in report
    assert "владелец «база» указан вместе с именем расширения" in report
    extension = direct.split("#### Расширение «Расш_Склад»", 1)[1]
    assert "syn-ext-write" in extension
    assert "Движение.Количество = КоличествоРасширения;" in extension
    assert "Движение = Движения.ОстаткиТоваров.Добавить();" not in extension


def test_report_does_not_claim_the_generator_checked_sources() -> None:
    report = passport.render_passport(load_fixture())
    lowered = report.casefold()
    for phrase in (
        "код выполнял",
        "код был выполнен",
        "сверено с исход",
        "генератор сверил",
        "отсутствует в конфигурации",
        "не существует",
    ):
        assert phrase not in lowered
    assert "не сверял" in report
    assert "не прямой экспорт MCP" in report


def test_mcp_payloads_are_rejected() -> None:
    profile = {
        "full_name": "Document.ПриходТовара",
        "found": True,
        "modules": [],
        "data_links": {"writes_to_registers": ["AccumulationRegister.ОстаткиТоваров"]},
    }
    writers = {"object": "Document.ПриходТовара", "writers": [], "writes_to": ["AccumulationRegister.ОстаткиТоваров"]}
    for payload in (profile, writers):
        try:
            passport.render_passport(payload)
        except passport.PassportError as exc:
            assert "MCP" in str(exc)
        else:
            raise AssertionError("MCP payload was accepted")


def test_cli_writes_lf_markdown(tmp_path: Path) -> None:
    destination = tmp_path / "passport.md"
    exit_code = passport.main([str(FIXTURE), "--output", str(destination)])
    assert exit_code == 0
    blob = destination.read_bytes()
    assert b"\r" not in blob
    assert blob.decode("utf-8") == passport.render_passport(load_fixture())


def test_cli_refuses_output_that_matches_input(tmp_path: Path, capsys: Any) -> None:
    source = tmp_path / "findings.json"
    original = FIXTURE.read_bytes()
    source.write_bytes(original)
    dotted = os.path.join(str(source.parent), ".", source.name)
    assert os.path.normcase(os.path.abspath(dotted)) == os.path.normcase(os.path.abspath(source))
    assert dotted != str(source)
    for output in (str(source), dotted):
        exit_code = passport.main([str(source), "--output", output])
        captured = capsys.readouterr()
        assert exit_code != 0
        assert source.read_bytes() == original
        assert captured.out == ""
        assert "совпадает" in captured.err
        assert "не изменён" in captured.err


def test_cli_refuses_existing_output(tmp_path: Path, capsys: Any) -> None:
    source = tmp_path / "findings.json"
    destination = tmp_path / "passport.md"
    source.write_bytes(FIXTURE.read_bytes())
    original = b"KEEP-EXISTING-PASSPORT\x00\n"
    destination.write_bytes(original)
    exit_code = passport.main([str(source), "--output", str(destination)])
    captured = capsys.readouterr()
    assert exit_code != 0
    assert destination.read_bytes() == original
    assert source.read_bytes() == FIXTURE.read_bytes()
    assert captured.out == ""
    assert "уже существует" in captured.err
    assert "не изменён" in captured.err


def test_cli_writes_a_new_output_path(tmp_path: Path) -> None:
    source = tmp_path / "findings.json"
    destination = tmp_path / "nested" / "passport.md"
    source.write_bytes(FIXTURE.read_bytes())
    assert not destination.exists()
    exit_code = passport.main([str(source), "--output", str(destination)])
    assert exit_code == 0
    assert destination.read_bytes() == passport.render_passport(load_fixture()).encode("utf-8")
    assert source.read_bytes() == FIXTURE.read_bytes()
