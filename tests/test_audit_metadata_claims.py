# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Регрессия формулировок audit_metadata. Анализатор не вызывается и зависимости не нужны."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

OLD_UNUSED_CLAIM = "неиспользуемые объекты, дубли"
OLD_HEURISTIC_CLAIM = "эвристический аудит"

REQUIRED = (
    "совпадение имён",
    "пустой синоним",
    "дочерн",
    "ручн",
    "не поиск неиспользуемых объектов",
    "find_references",
    "пустой результат не доказывает, что объект не используется",
    "get_object_profile.found: false",
    "не значит, что объекта нет",
    "формы или модули",
)


def _docstring(path: Path, function_name: str) -> str:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and node.name == function_name:
            text = ast.get_docstring(node)
            assert text, f"{path}::{function_name} has no docstring"
            return text
    raise AssertionError(f"{function_name} not found in {path}")


def test_audit_metadata_tool_description_matches_the_three_checks() -> None:
    text = _docstring(ROOT / "tools" / "skills-bridge" / "server.py", "audit_metadata")
    for fragment in REQUIRED:
        assert fragment in text, fragment
    assert OLD_UNUSED_CLAIM not in text
    assert "неиспользуемых объектов" in text
    assert text.index("не поиск") < text.index("неиспользуемых объектов")


def test_user_facing_copy_does_not_promise_an_unused_object_search() -> None:
    paths = (
        ROOT / "demo-showcase" / "index.html",
        ROOT / "docs" / "cc-1c-skills-analysis.md",
        ROOT / "tools" / "skills-bridge" / "README.md",
        ROOT / "README.md",
    )
    combined = "\n".join(path.read_text(encoding="utf-8") for path in paths)
    assert OLD_UNUSED_CLAIM not in combined
    assert OLD_HEURISTIC_CLAIM not in combined
    showcase = (ROOT / "demo-showcase" / "index.html").read_text(encoding="utf-8")
    analysis = (ROOT / "docs" / "cc-1c-skills-analysis.md").read_text(encoding="utf-8")
    bridge = (ROOT / "tools" / "skills-bridge" / "README.md").read_text(encoding="utf-8")
    for text in (showcase, analysis, bridge):
        folded = text.casefold()
        for fragment in REQUIRED:
            assert fragment.casefold() in folded, fragment
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "дублируются, пусты" not in readme
    assert "требуют ручной проверки" in readme


def test_builtin_prompts_do_not_assign_unused_search_to_audit_metadata() -> None:
    assert not (ROOT / "prompts" / "audit-metadata.md").exists()
    prompts = sorted((ROOT / "prompts").glob("*.md"))
    assert prompts, "prompts directory is the built-in prompt layer"
    for path in prompts:
        text = path.read_text(encoding="utf-8")
        lowered = text.casefold()
        if "audit" in lowered and "неиспользуем" in lowered:
            raise AssertionError(f"{path} still assigns an unused-object search to audit metadata")
        assert OLD_UNUSED_CLAIM not in text
        assert "/audit-metadata" not in text

    analysis = (ROOT / "docs" / "cc-1c-skills-analysis.md").read_text(encoding="utf-8")
    catalog = analysis[analysis.index("### 2.1 Существующие промпты") : analysis.index("### 2.2")]
    table = "\n".join(line for line in catalog.splitlines() if line.startswith("|"))
    assert "/audit-metadata" not in table
    assert "audit_metadata" not in table
    assert "Промпт `/audit-metadata` не реализован" in analysis
    assert "MCP-инструмент `audit_metadata`" in analysis

    showcase = (ROOT / "demo-showcase" / "index.html").read_text(encoding="utf-8")
    gallery = showcase[showcase.index("Галерея сценариев") : showcase.index("Полный каталог")]
    assert "audit-metadata" not in gallery
    assert "/audit-metadata" not in gallery
    assert "prompts/audit-metadata.md" not in showcase
    assert "MCP-инструмент" in showcase
    assert "<code>audit_metadata</code>" in showcase
    assert "не реализован" in showcase
