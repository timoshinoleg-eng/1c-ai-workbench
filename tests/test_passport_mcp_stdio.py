# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Импорт сохранённого stdio-ответа MCP. Синтетика репозитория, не живая 1С."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CAPTURES = ROOT / "tests" / "fixtures" / "passport-mcp"
SOURCE = (
    ROOT
    / "tools/cc-1c-skills/tests/skills/cases/cfe-patch-method/snapshots/document-manager"
    / "ext/Documents/ПриходТоваров/Ext/ManagerModule.bsl"
)
PATH = "ext/Documents/ПриходТоваров/Ext/ManagerModule.bsl"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


importer = _load("passport_import_stdio", ROOT / "scripts" / "30_import_passport_draft.py")
passport = _load("document_passport_stdio", ROOT / "scripts" / "29_render_document_passport.py")


def saved_tool_json(name: str) -> dict[str, Any]:
    """Полезный JSON для импортёра: разобрать content[0].text, поля не менять."""
    envelope = json.loads((CAPTURES / name).read_text(encoding="utf-8"))
    call = envelope["result"]
    assert call["isError"] is False
    text = call["content"][0]["text"]
    saved = json.loads(text)
    structured = call.get("structuredContent")
    if structured is not None:
        assert structured == saved
    assert "_meta" not in saved
    return saved


def section(text: str, start: str, end: str) -> str:
    begin = text.index(start)
    return text[begin : text.index(end, begin + len(start))]


def test_saved_stdio_tool_json_imports_without_editing_fields() -> None:
    profile = saved_tool_json("get_object_profile.stdio.json")
    grep_code = saved_tool_json("grep_code.stdio.json")
    modules = profile["result"]["modules"]
    owners = {item["extension_name"] for item in modules if item["code_path"] == PATH}
    assert owners == {"", "ext"}
    source = SOURCE.read_text(encoding="utf-8-sig").splitlines()
    raw_lines = grep_code["result"]["files"][PATH]
    for raw in raw_lines:
        number, quote = raw.split(": ", 1)
        assert source[int(number) - 1] == quote

    draft = importer.build_draft(profile, grep_code, "synthetic-stdio", "2026-12-21")
    assert draft["provenance"] == "imported-unreviewed"
    findings = draft["findings"]
    assert findings
    assert {item["status"] for item in findings} == {"draft"}
    assert {item["kind"] for item in findings} == {"unclassified"}
    assert all("owner" not in item and "extension_name" not in item for item in findings)
    assert [(item["line_start"], item["quote"]) for item in findings] == [
        (int(raw.split(": ", 1)[0]), raw.split(": ", 1)[1]) for raw in raw_lines
    ]
    assert any(item["what"] == PATH for item in draft["limits"]["source_gaps"])

    report = passport.render_passport(draft)
    confirmed = section(report, "## Подтверждённые оператором находки", "## Не вошло в подтверждённые находки")
    for raw in raw_lines:
        assert raw.split(": ", 1)[1] not in confirmed
    assert "Оператор не приложил подтверждённой прямой записи" in confirmed
