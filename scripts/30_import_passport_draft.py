# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Черновик находок для паспорта документа из двух локальных JSON.

Живой MCP не вызывается. На входе файлы, совпадающие с форматами этой сборки.
Сверено по коду, не по догадке:

* ``get_object_profile`` — ``tools/code-index-mcp/crates/bsl-extension/src/tools/get_object_profile.rs``
  (``assemble_profile``, ``query_modules``, ``query_data_links``) и обёртка
  ``{result, _meta.dependent_files}`` в ``tools/mod.rs`` (``wrap_with_meta``).
  Модуль несёт ``code_path`` и ``extension_name`` (пустая строка — база, см.
  ``schema.rs``). ``data_links.writes_to_registers`` — декларативные recorder-рёбра,
  не код проведения.
* Фрагмент BSL и координата — ``grep_code`` в
  ``tools/code-index-mcp/crates/code-index-core/src/mcp/tools.rs``: ``result.files``
  это путь → список строк ``"N: текст"`` (``compact_text_matches``). Обёртка core
  добавляет ``_meta.dependent_files`` и ``file_mtimes``. Владельца, процедуры и
  регистра в этой выдаче нет.
* Инструмента ``posting_map`` в ``processor.rs`` нет. ``get_function`` отдаёт тело
  и ``line_start``/``line_end``, но не кладёт путь в запись, поэтому одноимённые
  методы базы и расширения по нему не развести. Этот импорт его не читает.

Ни одной находке не ставится ``status: confirmed``. Нет владельца, диапазона или
цитаты — поля не достраиваются, остаётся заметка в ``limits.source_gaps``.
``grep_code.result.truncated: true`` даёт одно предупреждение: выдача обрезана.
На каждый относительный путь без одного однозначного модуля в профиле ставится
одна пометка ручной сверки. Владелец не выбирается, разобранные цитаты остаются.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA = "1c-document-passport-findings"
SCHEMA_VERSION = 1
PROVENANCE = "imported-unreviewed"
DRAFT = "draft"
_COMPACT_LINE = re.compile(r"^(\d+): (.*)$")
_SNAPSHOT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class PassportImportError(ValueError):
    """Локальный JSON не совпал с ожидаемым контрактом инструмента."""


def build_draft(profile: dict[str, Any], grep_code: dict[str, Any], snapshot_id: str, snapshot_date: str) -> dict[str, Any]:
    """Собрать редактируемый черновик схемы паспорта. Подтверждений нет."""

    if not _SNAPSHOT_ID.fullmatch(snapshot_id):
        raise PassportImportError("snapshot-id должен быть коротким идентификатором без пробелов.")
    try:
        datetime.strptime(snapshot_date, "%Y-%m-%d")
    except ValueError as exc:
        raise PassportImportError("snapshot-date должен быть датой YYYY-MM-DD.") from exc
    profile_result = _tool_result(profile, "get_object_profile")
    grep_result = _tool_result(grep_code, "grep_code")
    full_name = profile_result.get("full_name")
    if not isinstance(full_name, str) or not full_name.startswith("Document.") or full_name == "Document.":
        raise PassportImportError("get_object_profile.result.full_name должен быть Document.<Имя>.")
    require_found_if_reported(profile_result)
    modules = _modules_by_path(profile_result.get("modules"))
    files = grep_result.get("files")
    if not isinstance(files, dict):
        raise PassportImportError("grep_code.result.files должен быть объектом путь → список строк.")
    findings: list[dict[str, Any]] = []
    gaps = _profile_gaps(profile_result)
    if grep_result.get("truncated") is True:
        gaps.append(
            {
                "what": "grep_code",
                "note": (
                    "Предупреждение: grep_code вернул truncated: true. "
                    "Показаны не все совпадения. Список находок неполный и не подтверждён."
                ),
            }
        )
    if grep_result.get("complete") is False or grep_result.get("warnings") or grep_code.get("response_truncated") is True:
        gaps.append(
            {
                "what": "grep_code",
                "note": (
                    ("complete: false. " if grep_result.get("complete") is False else "")
                    + "Охват поиска ограничен, выдача неполна. Отсутствие кода не установлено."
                ),
            }
        )
        # Keep a bounded sample of recognized module diagnostics. Arbitrary
        # server text remains in raw, outside the generated operator report.
        warnings = grep_result.get("warnings")
        for warning in warnings[:10] if isinstance(warnings, list) else []:
            if not isinstance(warning, str):
                continue
            cause, _, target = warning.partition(": ")
            if (
                cause in {"oversize", "missing_content", "missing_module", "unreadable_content"}
                and target.isprintable()
                and _relative_path(target)
            ):
                gaps.append({"what": "grep_code", "note": f"Модуль не проверен ({cause}): {target[:256]}"})
    for path in sorted(files, key=str):
        raw_lines = files[path]
        if not isinstance(path, str) or not isinstance(raw_lines, list):
            gaps.append(
                {
                    "what": "строка grep_code",
                    "note": "Элемент result.files не является путём со списком строк. Координаты и цитата не достроены.",
                }
            )
            continue
        relative = _relative_path(path)
        owner = _owner_for_path(path, modules) if relative is not None else None
        if relative is None:
            gaps.append(
                {
                    "what": "путь grep_code",
                    "note": f"Путь {path!r} не относительный. Владелец и цитата по нему не достроены.",
                }
            )
        elif owner is None:
            gaps.append(
                {
                    "what": relative,
                    "note": (
                        "Ручная сверка: путь без однозначного владельца. "
                        "Владелец не угадан и не записан. "
                        "Разобранные цитаты остаются в черновике без подтверждения."
                    ),
                }
            )
        for raw in raw_lines:
            if not isinstance(raw, str) or "\n" in raw or "\r" in raw:
                gaps.append(
                    {
                        "what": path,
                        "note": "Строка grep_code не является одной строкой формата 'N: текст'. Диапазон и цитата не достроены.",
                    }
                )
                continue
            parsed = _COMPACT_LINE.fullmatch(raw)
            if parsed is None:
                gaps.append(
                    {
                        "what": path,
                        "note": f"Нет координаты в формате grep_code 'N: текст': {raw}. Диапазон и цитата не достроены.",
                    }
                )
                continue
            line_no = int(parsed.group(1))
            quote = parsed.group(2)
            if line_no < 1 or not quote.strip():
                gaps.append(
                    {
                        "what": path,
                        "note": f"Строка {line_no} не даёт цитату и диапазон от 1. Поля не достроены. Исходный фрагмент оставлен как есть: {raw}.",
                    }
                )
                continue
            if relative is None:
                continue
            finding: dict[str, Any] = {
                "id": f"grep-{len(findings) + 1:03d}",
                "status": DRAFT,
                "kind": "unclassified",
                "path": relative,
                "line_start": line_no,
                "line_end": line_no,
                "quote": quote,
            }
            if owner is not None:
                finding["owner"] = owner[0]
                finding["extension_name"] = owner[1]
                if owner[2] is not None:
                    finding["module"] = owner[2]
            findings.append(finding)
    for name in _register_names(profile_result):
        findings.append(
            {
                "id": f"register-{len(findings) + 1:03d}",
                "status": DRAFT,
                "kind": "register_declaration",
                "register": name,
            }
        )
        gaps.append(
            {
                "what": name,
                "note": (
                    "Имя есть в get_object_profile.result.data_links.writes_to_registers. "
                    "Это объявление состава движений, не доказательство записи. "
                    "Владелец, путь и цитата в ответе отсутствуют и не достроены."
                ),
            }
        )
    if not gaps:
        gaps.append(
            {
                "what": "импорт grep_code",
                "note": "Отдельных пробелов разбора нет. Подтверждение оператора всё равно не поставлено.",
            }
        )
    synonym = profile_result.get("synonym")
    draft: dict[str, Any] = {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "provenance": PROVENANCE,
        "snapshot": {"id": snapshot_id, "reviewed_on": snapshot_date},
        "object": {"full_name": full_name},
        "declared_registers": [],
        "extensions": _extension_names(profile_result.get("modules")),
        "findings": findings,
        "limits": {
            "dynamic_calls": [],
            "closed_modules": [],
            "source_gaps": gaps,
            "configurator_steps": [
                "Сверьте черновые цитаты с модулем в Конфигураторе.",
                "Не изменяйте findings.json: решение эксперта фиксируется только в журнале решений на странице review.html (принять, отклонить или оставить неразрешённой).",
            ],
        },
    }
    if isinstance(synonym, str) and synonym.strip() and "`" not in synonym and "\n" not in synonym:
        draft["object"]["synonym"] = synonym.strip()
    return draft


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="30_import_passport_draft.py",
        description=(
            "Собрать редактируемый черновик находок паспорта из локальных JSON "
            "get_object_profile и grep_code. Без сети, без живой 1С и без status confirmed."
        ),
    )
    parser.add_argument("--profile", type=Path, required=True, help="Локальный JSON ответа get_object_profile")
    parser.add_argument("--grep-code", type=Path, required=True, help="Локальный JSON ответа grep_code")
    parser.add_argument("--snapshot-id", required=True, help="Идентификатор среза, его задаёт человек")
    parser.add_argument("--snapshot-date", required=True, help="Дата среза YYYY-MM-DD, её задаёт человек")
    parser.add_argument(
        "--output",
        type=Path,
        help="Новый JSON-файл черновика. Отказ, если путь совпадает со входом или файл уже есть. Без флага — stdout.",
    )
    args = parser.parse_args(argv)
    inputs = (args.profile, args.grep_code)
    if args.output is not None and any(_same_path(args.output, source) for source in inputs):
        print(
            "Отказ: --output совпадает с входным JSON. Файлы не изменены. Укажите другой путь.",
            file=sys.stderr,
        )
        return 1
    try:
        profile = _read_json(args.profile)
        grep_code = _read_json(args.grep_code)
        draft = build_draft(profile, grep_code, args.snapshot_id, args.snapshot_date)
    except (OSError, PassportImportError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    text = json.dumps(draft, ensure_ascii=False, indent=2) + "\n"
    if args.output is None:
        sys.stdout.reconfigure(newline="\n")
        sys.stdout.write(text)
        return 0
    try:
        _create_new_file(args.output, text.encode("utf-8"))
    except FileExistsError:
        print(
            "Отказ: выходной файл уже существует. " f"Ни один байт не изменён: {args.output}. Укажите новый путь.",
            file=sys.stderr,
        )
        return 1
    except OSError as exc:
        print(f"Не удалось записать файл: {exc}", file=sys.stderr)
        return 1
    return 0


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise PassportImportError(f"{path} должен быть JSON-объектом.")
    return payload


def parse_saved_tool_envelope(envelope: dict[str, Any]) -> dict[str, Any]:
    """Разобрать сохранённый JSON-RPC tools/call, не переписывая поля ответа."""

    call = envelope.get("result")
    if not isinstance(call, dict) or call.get("isError") is not False:
        raise PassportImportError("Сохранённый tools/call должен содержать result с isError=false.")
    content = call.get("content")
    if (
        not isinstance(content, list)
        or not content
        or not isinstance(content[0], dict)
        or not isinstance(content[0].get("text"), str)
    ):
        raise PassportImportError("Сохранённый tools/call должен содержать result.content[0].text.")
    saved = json.loads(content[0]["text"])
    if not isinstance(saved, dict):
        raise PassportImportError("result.content[0].text должен содержать JSON-объект.")
    structured = call.get("structuredContent")
    if structured is not None and structured != saved:
        raise PassportImportError("structuredContent не совпадает с разобранным content[0].text.")
    if "_meta" in saved:
        raise PassportImportError("Сохранённый ответ инструмента не должен содержать _meta.")
    return saved


def read_saved_tool_json(path: Path) -> dict[str, Any]:
    """Прочитать полный stdio-envelope и вернуть исходный ответ инструмента."""

    return parse_saved_tool_envelope(_read_json(path))


def _tool_result(payload: dict[str, Any], tool: str) -> dict[str, Any]:
    result = payload.get("result", payload)
    if not isinstance(result, dict):
        raise PassportImportError(f"{tool}: поле result должно быть объектом.")
    return result


def _modules_by_path(modules: object) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    if modules is None:
        return grouped
    if not isinstance(modules, list):
        raise PassportImportError("get_object_profile.result.modules должен быть массивом.")
    for module in modules:
        if not isinstance(module, dict):
            continue
        code_path = module.get("code_path")
        if not isinstance(code_path, str) or not code_path.strip():
            continue
        grouped.setdefault(_slash(code_path), []).append(module)
    return grouped


def _owner_for_path(path: str, modules: dict[str, list[dict[str, Any]]]) -> tuple[str, str, str | None] | None:
    matches = modules.get(_slash(path), [])
    if len(matches) != 1:
        return None
    module = matches[0]
    if "extension_name" not in module or module.get("extension_name") is None:
        return None
    extension_name = module.get("extension_name")
    if not isinstance(extension_name, str) or any(char in extension_name for char in "`\r\n"):
        return None
    extension_name = extension_name.strip()
    module_name = _plain_name(module.get("module_type"))
    if extension_name == "":
        return ("base", "", module_name)
    return ("extension", extension_name, module_name)


def _extension_names(modules: object) -> list[str]:
    if not isinstance(modules, list):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for module in modules:
        if not isinstance(module, dict):
            continue
        extension_name = module.get("extension_name")
        if not isinstance(extension_name, str):
            continue
        extension_name = extension_name.strip()
        if not extension_name or extension_name in seen or any(char in extension_name for char in "`\r\n"):
            continue
        seen.add(extension_name)
        names.append(extension_name)
    return sorted(names, key=str.casefold)


def require_found_if_reported(profile: dict[str, Any]) -> None:
    # Residual rows can survive a missing header. A matching full_name is not
    # proof that the requested object exists, even when grep/sections look valid.
    if "found" in profile and profile["found"] is not True:
        detail = "found: false" if profile["found"] is False else "некорректное found"
        raise PassportImportError(
            f"get_object_profile: {detail}; объект {profile.get('full_name', '?')} не доказан. Черновик не сформирован."
        )


def _profile_gaps(result: dict[str, Any]) -> list[dict[str, str]]:
    """Keep partial and legacy profiles usable as drafts without asserting coverage."""
    reasons = []
    if "found" not in result:
        reasons.append("старый ответ без found: true")
    if result.get("complete") is not True:
        reasons.append("complete: false" if result.get("complete") is False else "нет complete: true")
    if result.get("warnings"):
        reasons.append("предупреждения профиля сохранены в исходном ответе")
    links = result.get("data_links")
    if not isinstance(links, dict) or not isinstance(links.get("writes_to_registers"), list):
        reasons.append("секция data_links.writes_to_registers отсутствует или не прочитана")
    elif links.get("complete") is False or links.get("warnings"):
        reasons.append("неполная секция data_links; предупреждения и исходные строки сохранены в ответе")
    if not reasons:
        return []
    return [
        {
            "what": "get_object_profile",
            "note": "; ".join(reasons)
            + ". Полнота профиля не доказана; пропуск не означает отсутствие регистра или движения.",
        }
    ]


def _register_names(profile_result: dict[str, Any]) -> list[str]:
    links = profile_result.get("data_links")
    if not isinstance(links, dict):
        return []
    names = links.get("writes_to_registers")
    if not isinstance(names, list):
        return []
    clean: list[str] = []
    seen: set[str] = set()
    for name in names:
        if not isinstance(name, str) or "." not in name or any(char in name for char in "`\r\n"):
            continue
        name = name.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        clean.append(name)
    return sorted(clean, key=str.casefold)


def _plain_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or any(char in text for char in "`\r\n"):
        return None
    return text


def _slash(path: str) -> str:
    return path.strip().replace("\\", "/")


def _relative_path(path: str) -> str | None:
    text = _slash(path)
    if not text or text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        return None
    if "`" in text or any(part in {"", ".."} for part in text.split("/")):
        return None
    return text


def _same_path(left: Path, right: Path) -> bool:
    left_key = os.path.normcase(os.path.abspath(os.fspath(left)))
    right_key = os.path.normcase(os.path.abspath(os.fspath(right)))
    if left_key == right_key:
        return True
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def _create_new_file(destination: Path, data: bytes) -> None:
    parent = destination.parent
    if parent.parts and not parent.exists():
        parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    descriptor = os.open(os.fspath(destination), flags, 0o600)
    try:
        view = memoryview(data)
        while view:
            written = os.write(descriptor, view)
            if written == 0:
                raise OSError(f"Запись в {destination} не продвинулась")
            view = view[written:]
    except Exception:
        os.close(descriptor)
        os.unlink(destination)
        raise
    else:
        os.close(descriptor)


if __name__ == "__main__":
    raise SystemExit(main())
