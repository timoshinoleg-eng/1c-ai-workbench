from __future__ import annotations

import json
from pathlib import Path
from typing import Any

TOOL_NAME = "read_fixture_line"
SAMPLE_PATH = "CommonModules/ПилотИндекса/Ext/Module.bsl"
SAMPLE_LINE = 2

TOOL_DESCRIPTION = "Прочитать одну строку публичной синтетической фикстуры. Только чтение."
TOOL_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "Путь относительно корня фикстуры."},
        "line": {"type": "integer", "description": "Номер строки, начиная с 1."},
    },
    "required": ["path", "line"],
}


class ToolRefusedError(Exception):
    """The requested tool is not the single allowed read-only tool, or the path is refused."""


def fixture_owner(fixture: Path) -> str:
    """The public fixture is a base configuration dump, not an extension."""
    if (fixture / "Configuration.xml").is_file() and not (fixture / "ConfigurationExtension.xml").is_file():
        return "base"
    raise ToolRefusedError("fixture owner is not the base configuration")


def parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ToolRefusedError("tool arguments are not JSON") from exc
    if not isinstance(raw, dict):
        raise ToolRefusedError("tool arguments must be an object")
    return raw


def read_fixture_line(fixture: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    path = arguments.get("path")
    line = arguments.get("line")
    if not isinstance(path, str) or not path.strip():
        raise ToolRefusedError("path is required")
    if not isinstance(line, int) or isinstance(line, bool) or line < 1:
        raise ToolRefusedError("line must be a positive integer")
    relative = Path(path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ToolRefusedError("path must stay inside the fixture")
    root = fixture.resolve()
    target = (root / relative).resolve()
    if root not in target.parents and target != root:
        raise ToolRefusedError("path must stay inside the fixture")
    if not target.is_file():
        raise ToolRefusedError("path is not a file in the fixture")
    lines = target.read_text(encoding="utf-8").splitlines()
    if line > len(lines):
        raise ToolRefusedError("line is outside the file")
    return {
        "owner": fixture_owner(root),
        "path": relative.as_posix(),
        "line": line,
        "text": lines[line - 1],
    }


def execute_allowed(name: str, arguments: Any, fixture: Path, allowed: tuple[str, ...]) -> dict[str, Any]:
    if name not in allowed or name != TOOL_NAME:
        raise ToolRefusedError(f"unknown tool: {name}")
    return read_fixture_line(fixture, parse_arguments(arguments))
