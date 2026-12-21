# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Сохранённый пример демо паспорта. Синтетика, без вызова MCP."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo-showcase" / "passport-mcp"
SOURCE = ROOT / "tests/fixtures/passport-demo-dump/Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


importer = _load("passport_import_demo", ROOT / "scripts" / "30_import_passport_draft.py")
passport = _load("document_passport_demo", ROOT / "scripts" / "29_render_document_passport.py")


def test_saved_fresh_mcp_json_replays_to_unconfirmed_draft() -> None:
    profile = json.loads((DEMO / "fresh/get_object_profile.tool.json").read_text(encoding="utf-8"))
    grep_code = json.loads((DEMO / "fresh/grep_code.tool.json").read_text(encoding="utf-8"))
    draft = importer.build_draft(profile, grep_code, "synthetic-passport-demo", "2026-12-21")
    saved = json.loads((DEMO / "fresh/draft.findings.json").read_text(encoding="utf-8"))
    assert draft == saved
    assert draft["provenance"] == "imported-unreviewed"
    assert {item["status"] for item in draft["findings"]} == {"draft"}
    xml_owners = [item.get("owner") for item in draft["findings"] if str(item.get("path", "")).endswith(".xml")]
    assert xml_owners
    assert all(owner is None for owner in xml_owners)
    report = passport.render_passport(draft)
    confirmed = report.split("## Подтверждённые оператором находки", 1)[1].split("## Не вошло", 1)[0]
    assert "Движения.ОстаткиПроб" not in confirmed
    assert "Оператор не приложил подтверждённой прямой записи" in confirmed


def test_reviewed_passport_keeps_one_manual_confirmation() -> None:
    reviewed = json.loads((DEMO / "reviewed/reviewed.findings.json").read_text(encoding="utf-8"))
    confirmed = [item for item in reviewed["findings"] if item.get("status") == "confirmed"]
    assert [item["id"] for item in confirmed] == ["grep-004"]
    source = SOURCE.read_text(encoding="utf-8").splitlines()
    assert source[2] == confirmed[0]["quote"]
    assert confirmed[0]["procedure"] == "ОбработкаПроведения"
    report = passport.render_passport(reviewed)
    saved = (DEMO / "reviewed/reviewed.passport.md").read_text(encoding="utf-8")
    assert report == saved
    assert "grep-004" in report
    assert "Выполнить(ИмяМетода);" in report
    assert "ДобавитьПриход" not in report.split("## Подтверждённые оператором находки", 1)[1].split("## Не вошло", 1)[0]
