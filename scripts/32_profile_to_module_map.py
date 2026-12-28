# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Преобразовать сохранённый stdio get_object_profile в карту для --module-map.

Команда читает локальный JSON-RPC tools/call, не вызывает MCP, сеть или живую
1С. Она сохраняет все кандидаты modules: повторный code_path с разными владельцами
не выбирается автоматически и остаётся неоднозначным при проверке ссылок.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Не удалось загрузить локальный модуль: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


importer = _load("passport_import_for_module_map", ROOT / "scripts" / "30_import_passport_draft.py")
link_checker = _load("passport_link_check_for_module_map", ROOT / "scripts" / "31_check_passport_links.py")


def build_module_map(profile: dict[str, Any]) -> dict[str, Any]:
    """Оставить только поля modules, нужные существующему --module-map."""

    result = importer._tool_result(profile, "get_object_profile")
    modules = result.get("modules")
    if not isinstance(modules, list):
        raise importer.PassportImportError("get_object_profile.result.modules должен быть массивом.")
    mapped: list[dict[str, Any]] = []
    for module in modules:
        if not isinstance(module, dict):
            raise importer.PassportImportError("Каждый элемент get_object_profile.result.modules должен быть объектом.")
        mapped.append({key: module[key] for key in ("code_path", "extension_name", "module_type") if key in module})
    return {"modules": mapped}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="32_profile_to_module_map.py",
        description="Создать module-map из сохранённого stdio-ответа get_object_profile без живого MCP.",
    )
    parser.add_argument("profile_response", type=Path, help="Полный сохранённый JSON-RPC tools/call")
    parser.add_argument("--output", type=Path, required=True, help="Новый JSON module-map; не перезаписывается")
    args = parser.parse_args(argv)
    if link_checker._same_path(args.output, args.profile_response):
        print("Отказ: --output совпадает с сохранённым ответом. Вход не изменён.", file=sys.stderr)
        return 1
    try:
        profile = importer.read_saved_tool_json(args.profile_response)
        module_map = build_module_map(profile)
        data = (json.dumps(module_map, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        link_checker._create_new_file(args.output, data)
    except (OSError, UnicodeError, json.JSONDecodeError, importer.PassportImportError) as exc:
        print(f"Карта модулей не создана: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
