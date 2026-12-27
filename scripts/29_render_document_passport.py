# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Локальный паспорт одного документа 1С для тимлида.

Команда читает версионированный JSON находок, которые оператор уже проверил,
и печатает Markdown. Она не вызывает LLM, не ходит в сеть, не подключается к
живой 1С и не открывает файлы по путям из находок.

Почему это не экспорт MCP
-------------------------
У текущих инструментов нет общего формата цитаты (владелец, модуль, процедура,
относительный путь, диапазон строк, текст):

* ``get_object_profile`` отдаёт структуру, формы, модули (``extension_name``,
  ``code_path``) и ``data_links``. ``writes_to_registers`` — декларативное ребро
  recorder из ``<RegisterRecords>``, без процедуры и цитаты.
* Инструмента ``posting_map`` нет. Карта движений — ``get_register_writers``:
  только имена в ``writers`` / ``writes_to``, снова из состава регистраторов,
  а не из кода проведения.
* Поиск по расширениям не стыкуется с этими ответами. У модулей признак
  расширения — пустая или непустая ``metadata_modules.extension_name``
  (пустая строка — база, в том числе корень ``base/``). ``metadata_code_usages``
  хранит ``file_path`` и ``line`` без колонки расширения, процедуры и цитаты.
  ``search_text`` возвращает ``path`` и ``snippet``.

Поэтому вход — схема ``1c-document-passport-findings`` версии 1 с полем
``provenance = operator-reviewed-findings``. Прямой ответ MCP команда отвергает.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA = "1c-document-passport-findings"
SCHEMA_VERSION = 1
PROVENANCE = "operator-reviewed-findings"
PROVENANCE_IMPORT = "imported-unreviewed"
DIRECT_WRITE = "direct_write"
REGISTER_DECLARATION = "register_declaration"
CONFIRMED_KINDS = (DIRECT_WRITE, REGISTER_DECLARATION)
_SNAPSHOT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_PLAIN_FORBIDDEN = set("`\r\n")


class PassportError(ValueError):
    """Вход не является паспортом находок оператора."""


@dataclass(frozen=True)
class Citation:
    owner: str
    extension_name: str
    module: str
    procedure: str
    path: str
    line_start: int
    line_end: int
    quote: str
    register: str


@dataclass(frozen=True)
class ClassifiedFinding:
    finding_id: str
    kind: str
    citation: Citation | None
    reason: str | None


@dataclass(frozen=True)
class OperatorDecisionEvent:
    sequence: int
    previous_sequence: int | None
    finding_id: str
    status: str
    accepted_kind: str | None
    note: str
    at: str


@dataclass(frozen=True)
class OperatorRenderContext:
    findings_sha256: str
    link_check_sha256: str
    journal_sha256: str
    events: tuple[OperatorDecisionEvent, ...]
    verified: bool
    verification_notes: tuple[str, ...]


@dataclass(frozen=True)
class DeclaredRegister:
    name: str
    owner: str
    extension_name: str


@dataclass(frozen=True)
class Envelope:
    full_name: str
    synonym: str
    snapshot_id: str
    reviewed_on: str
    declared_registers: tuple[DeclaredRegister, ...]
    extensions: tuple[str, ...]
    findings: tuple[ClassifiedFinding, ...]
    dynamic_calls: tuple[dict[str, Any], ...]
    closed_modules: tuple[dict[str, Any], ...]
    source_gaps: tuple[dict[str, Any], ...]
    configurator_steps: tuple[str, ...]
    imported: bool


def render_passport(payload: dict[str, Any]) -> str:
    """Собрать Markdown. Одинаковый словарь всегда даёт одинаковый текст."""

    envelope = _parse_envelope(payload)
    return _render(envelope)


def render_operator_passport(payload: dict[str, Any], context: OperatorRenderContext) -> str:
    """Собрать паспорт по журналу решений, не меняя переданный словарь.

    Временная копия нужна только существующему разбору находок: последнее
    событие журнала задаёт вид и текущий итог. Исходный ``findings.json`` эта
    функция не пишет и не изменяет.
    """

    if not isinstance(context, OperatorRenderContext):
        raise PassportError("Для паспорта по журналу нужен OperatorRenderContext.")
    findings = payload.get("findings")
    if not isinstance(findings, list):
        raise PassportError("findings должен быть массивом.")
    finding_ids: list[str] = []
    for item in findings:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise PassportError("Каждая находка должна быть объектом со строковым id.")
        finding_ids.append(item["id"])
    if len(finding_ids) != len(set(finding_ids)):
        raise PassportError("Идентификатор находки повторяется.")
    latest: dict[str, OperatorDecisionEvent] = {}
    for event in context.events:
        if event.finding_id not in finding_ids:
            raise PassportError(f"Журнал ссылается на неизвестную находку: {event.finding_id}.")
        latest[event.finding_id] = event
    if set(latest) != set(finding_ids):
        missing = sorted(set(finding_ids) - set(latest))
        raise PassportError("Журнал не покрывает полный набор находок: " + ", ".join(missing))

    effective = copy.deepcopy(payload)
    for item in effective["findings"]:
        event = latest[item["id"]]
        if event.status == "accepted":
            original_kind = item.get("kind")
            if event.accepted_kind == DIRECT_WRITE and original_kind not in {DIRECT_WRITE, "direct_write_candidate"}:
                raise PassportError(f"Находку {item['id']} нельзя принять как direct_write из вида {original_kind!r}.")
            if event.accepted_kind == REGISTER_DECLARATION and original_kind != REGISTER_DECLARATION:
                raise PassportError(
                    f"Находку {item['id']} нельзя принять как register_declaration из вида {original_kind!r}."
                )
            if event.accepted_kind not in CONFIRMED_KINDS:
                raise PassportError(f"Вид принятого заявления не поддерживается: {event.accepted_kind!r}.")
            item["status"] = "confirmed"
            item["kind"] = event.accepted_kind
        else:
            item["status"] = "draft"
    envelope = _parse_envelope(effective, require_direct_write_procedure=True)
    return _render(envelope, operator=context)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="29_render_document_passport.py",
        description=(
            "Собрать Markdown-паспорт одного документа 1С из находок, которые "
            "оператор уже проверил. Без LLM, без сети и без живой 1С. Вход — "
            "JSON схемы 1c-document-passport-findings версии 1, а не ответ MCP."
        ),
    )
    parser.add_argument("findings", type=Path, help="JSON-файл находок оператора")
    parser.add_argument(
        "--output",
        type=Path,
        help=(
            "Куда записать новый Markdown-файл (байтово, с LF). "
            "Отказ, если путь совпадает со входом или файл уже есть. Без флага — в stdout."
        ),
    )
    args = parser.parse_args(argv)
    if args.output is not None and _same_path(args.findings, args.output):
        print(
            "Отказ: --output совпадает со входным файлом. "
            f"Исходный файл не изменён: {args.findings}. Укажите другой путь.",
            file=sys.stderr,
        )
        return 1
    try:
        raw = args.findings.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"Не удалось прочитать файл: {exc}", file=sys.stderr)
        return 1
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"Файл не является JSON: {exc}", file=sys.stderr)
        return 1
    if not isinstance(payload, dict):
        print("Корень JSON должен быть объектом.", file=sys.stderr)
        return 1
    try:
        report = render_passport(payload)
    except PassportError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.output is None:
        sys.stdout.reconfigure(newline="\n")
        sys.stdout.write(report)
        return 0
    try:
        _create_new_file(args.output, report.encode("utf-8"))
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
    """Create ``destination`` exclusively and write ``data``.

    ``O_CREAT | O_EXCL`` fails without truncating when the path already exists.
    A prior ``exists()`` check is not used.
    """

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


def _parse_envelope(payload: dict[str, Any], *, require_direct_write_procedure: bool = True) -> Envelope:
    if _looks_like_mcp_export(payload):
        raise PassportError(
            "Файл похож на ответ MCP (get_object_profile, get_register_writers "
            "или поиск ссылок/текста), а не на находки оператора. Схема "
            f"{SCHEMA} версии {SCHEMA_VERSION} этим инструментам не принадлежит, "
            "и генератор не принимает прямой экспорт MCP."
        )
    if payload.get("schema") != SCHEMA or payload.get("schema_version") != SCHEMA_VERSION:
        raise PassportError(
            f"Ожидается schema={SCHEMA!r} и schema_version={SCHEMA_VERSION}. "
            "Это версия находок оператора, а не формат ответа MCP."
        )
    provenance = payload.get("provenance")
    if provenance not in {PROVENANCE, PROVENANCE_IMPORT}:
        raise PassportError(
            f"Поле provenance должно быть {PROVENANCE!r} или {PROVENANCE_IMPORT!r}. "
            "Второе значение — черновик импорта: импортёр не имеет права ставить "
            "проверку оператора. Это не экспорт MCP."
        )
    imported = provenance == PROVENANCE_IMPORT
    snapshot = _object(payload.get("snapshot"), "snapshot")
    snapshot_id = _token(snapshot.get("id"), "snapshot.id")
    if not _SNAPSHOT_ID.fullmatch(snapshot_id):
        raise PassportError("snapshot.id должен быть коротким идентификатором среза без пробелов.")
    reviewed_on = _date(snapshot.get("reviewed_on"), "snapshot.reviewed_on")
    obj = _object(payload.get("object"), "object")
    full_name = _token(obj.get("full_name"), "object.full_name")
    if not full_name.startswith("Document.") or full_name == "Document." or "/" in full_name:
        raise PassportError("object.full_name должен быть одним документом вида Document.<Имя>.")
    synonym = _optional_plain(obj.get("synonym"), "object.synonym")
    declared = tuple(
        _declared_register(item, index)
        for index, item in enumerate(_array(payload.get("declared_registers"), "declared_registers"))
    )
    extensions = _extensions(payload.get("extensions"))
    findings_raw = _array(payload.get("findings"), "findings")
    findings = _classify_all(findings_raw, require_direct_write_procedure=require_direct_write_procedure)
    limits = _object(payload.get("limits"), "limits")
    return Envelope(
        full_name=full_name,
        synonym=synonym,
        snapshot_id=snapshot_id,
        reviewed_on=reviewed_on,
        declared_registers=declared,
        extensions=extensions,
        findings=findings,
        dynamic_calls=tuple(
            _limit_object(item, index, "limits.dynamic_calls")
            for index, item in enumerate(_array(limits.get("dynamic_calls"), "limits.dynamic_calls"))
        ),
        closed_modules=tuple(
            _limit_object(item, index, "limits.closed_modules")
            for index, item in enumerate(_array(limits.get("closed_modules"), "limits.closed_modules"))
        ),
        source_gaps=tuple(
            _limit_object(item, index, "limits.source_gaps")
            for index, item in enumerate(_array(limits.get("source_gaps"), "limits.source_gaps"))
        ),
        configurator_steps=_steps(limits.get("configurator_steps")),
        imported=imported,
    )


def _looks_like_mcp_export(payload: dict[str, Any]) -> bool:
    if payload.get("schema") == SCHEMA:
        return False
    keys = set(payload)
    if "full_name" in keys and keys & {"data_links", "modules", "structure", "forms"}:
        return True
    if {"writers", "writes_to"} <= keys:
        return True
    if {"data_refs", "code_usages"} <= keys:
        return True
    return bool({"path", "snippet"} <= keys and "schema" not in keys)


def _classify_all(items: list[Any], *, require_direct_write_procedure: bool = True) -> tuple[ClassifiedFinding, ...]:
    classified: list[ClassifiedFinding] = []
    seen: set[str] = set()
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise PassportError(f"findings[{index}] должен быть объектом.")
        finding_id = item.get("id")
        if not isinstance(finding_id, str) or not finding_id.strip() or any(ch in finding_id for ch in _PLAIN_FORBIDDEN):
            raise PassportError(f"findings[{index}].id должен быть непустым идентификатором без переводов строк.")
        finding_id = finding_id.strip()
        if finding_id in seen:
            raise PassportError(f"Идентификатор находки повторяется: {finding_id}.")
        seen.add(finding_id)
        classified.append(
            _classify_finding(
                finding_id,
                item,
                require_direct_write_procedure=require_direct_write_procedure,
            )
        )
    return tuple(classified)


def _classify_finding(
    finding_id: str,
    item: dict[str, Any],
    *,
    require_direct_write_procedure: bool = True,
) -> ClassifiedFinding:
    kind = item.get("kind")
    kind_text = kind if isinstance(kind, str) else ""
    if item.get("status") != "confirmed":
        return ClassifiedFinding(finding_id, kind_text, None, "оператор не отметил находку как подтверждённую")
    if kind not in CONFIRMED_KINDS:
        return ClassifiedFinding(
            finding_id,
            kind_text,
            None,
            "нет вида direct_write или register_declaration",
        )
    if kind == REGISTER_DECLARATION and item.get("procedure") is not None:
        return ClassifiedFinding(finding_id, kind, None, "XML-объявление не доказывает процедуру BSL")
    owner_error = _owner_problem(item)
    if owner_error is not None:
        return ClassifiedFinding(finding_id, kind, None, owner_error)
    path = _relative_path(item.get("path"))
    quote = item.get("quote")
    if path is None or not isinstance(quote, str) or not quote.strip():
        return ClassifiedFinding(finding_id, kind, None, "нет относительного пути или цитаты")
    line_pair = _line_pair(item.get("line_start"), item.get("line_end"))
    if line_pair is None:
        return ClassifiedFinding(
            finding_id,
            kind,
            None,
            "диапазон строк не целые числа от 1, либо конец раньше начала",
        )
    module = _name(item.get("module"))
    procedure, procedure_ok = _optional_name(item.get("procedure"))
    register = _name(item.get("register"))
    if not procedure_ok:
        return ClassifiedFinding(finding_id, kind, None, "имя процедуры не пригодно для ссылки")
    if not module or not register or (kind == DIRECT_WRITE and require_direct_write_procedure and not procedure):
        if kind == DIRECT_WRITE:
            if require_direct_write_procedure:
                reason = "для прямой записи не указаны модуль, процедура или регистр"
            else:
                reason = "для прямой записи не указаны модуль или регистр"
        else:
            reason = "для объявления регистра не указаны модуль или регистр"
        return ClassifiedFinding(finding_id, kind, None, reason)
    extension_name = item.get("extension_name", "")
    if not isinstance(extension_name, str):
        extension_name = ""
    citation = Citation(
        owner=str(item["owner"]),
        extension_name=extension_name.strip(),
        module=module,
        procedure=procedure,
        path=path,
        line_start=line_pair[0],
        line_end=line_pair[1],
        quote=quote,
        register=register,
    )
    return ClassifiedFinding(finding_id, kind, citation, None)


def _owner_problem(item: dict[str, Any]) -> str | None:
    owner = item.get("owner")
    extension_name = item.get("extension_name", "")
    if extension_name is None:
        extension_name = ""
    if owner not in {"base", "extension"} or not isinstance(extension_name, str):
        return "владелец и имя расширения противоречат друг другу"
    if any(ch in extension_name for ch in _PLAIN_FORBIDDEN):
        return "владелец и имя расширения противоречат друг другу"
    extension_name = extension_name.strip()
    if owner == "base" and extension_name:
        return "владелец «база» указан вместе с именем расширения"
    if owner == "extension" and not extension_name:
        return "владелец «расширение» без имени расширения"
    return None


def _relative_path(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    path = value.strip()
    if not path or "`" in path or "\n" in path or "\r" in path:
        return None
    if path.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", path):
        return None
    parts = re.split(r"[\\/]", path)
    if any(part == ".." or part == "" for part in parts):
        return None
    return path


def _line_pair(start: object, end: object) -> tuple[int, int] | None:
    if isinstance(start, bool) or isinstance(end, bool):
        return None
    if not isinstance(start, int) or not isinstance(end, int):
        return None
    if start < 1 or end < start:
        return None
    return start, end


def _optional_name(value: object) -> tuple[str, bool]:
    if value is None or value == "":
        return "", True
    text = _name(value)
    if text is None:
        return "", False
    return text, True


def _name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or any(ch in text for ch in _PLAIN_FORBIDDEN):
        return None
    return text


def _declared_register(item: Any, index: int) -> DeclaredRegister:
    obj = _object(item, f"declared_registers[{index}]")
    name = _token(obj.get("name"), f"declared_registers[{index}].name")
    if "." not in name:
        raise PassportError(f"declared_registers[{index}].name должен быть полным именем регистра.")
    owner = obj.get("owner")
    extension_name = obj.get("extension_name", "")
    if extension_name is None:
        extension_name = ""
    if owner not in {"base", "extension"} or not isinstance(extension_name, str):
        raise PassportError(f"declared_registers[{index}] должен различать базу и расширение.")
    extension_name = extension_name.strip()
    if any(ch in extension_name for ch in _PLAIN_FORBIDDEN):
        raise PassportError(f"declared_registers[{index}].extension_name содержит недопустимый символ.")
    if owner == "base" and extension_name:
        raise PassportError(f"declared_registers[{index}] смешивает базу и имя расширения.")
    if owner == "extension" and not extension_name:
        raise PassportError(f"declared_registers[{index}] — расширение без имени.")
    return DeclaredRegister(name=name, owner=owner, extension_name=extension_name)


def _extensions(value: object) -> tuple[str, ...]:
    items = _array(value, "extensions")
    names: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        name = _token(item, f"extensions[{index}]")
        if name in seen:
            raise PassportError(f"Имя расширения повторяется: {name}.")
        seen.add(name)
        names.append(name)
    return tuple(names)


def _steps(value: object) -> tuple[str, ...]:
    items = _array(value, "limits.configurator_steps")
    if not 1 <= len(items) <= 3:
        raise PassportError("limits.configurator_steps должен содержать от 1 до 3 шагов.")
    steps: list[str] = []
    for index, item in enumerate(items):
        text = _token(item, f"limits.configurator_steps[{index}]")
        steps.append(text)
    return tuple(steps)


def _limit_object(item: Any, index: int, label: str) -> dict[str, Any]:
    obj = _object(item, f"{label}[{index}]")
    cleaned: dict[str, Any] = {}
    for key in ("owner", "extension_name", "module", "procedure", "path", "quote", "note", "what"):
        if key not in obj:
            continue
        value = obj[key]
        if not isinstance(value, str) or any(ch in value for ch in "\r\n"):
            raise PassportError(f"{label}[{index}].{key} должен быть одной строкой.")
        if not value.strip():
            continue
        cleaned[key] = value.strip()
    if "line_start" in obj or "line_end" in obj:
        pair = _line_pair(obj.get("line_start"), obj.get("line_end"))
        if pair is not None:
            cleaned["line_start"] = pair[0]
            cleaned["line_end"] = pair[1]
    if not cleaned:
        raise PassportError(f"{label}[{index}] пуст.")
    return cleaned


def _object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PassportError(f"{label} должен быть объектом.")
    return value


def _array(value: object, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise PassportError(f"{label} должен быть массивом.")
    return value


def _token(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise PassportError(f"{label} должен быть строкой.")
    text = value.strip()
    if not text or any(ch in text for ch in _PLAIN_FORBIDDEN):
        raise PassportError(f"{label} должен быть непустой строкой без переводов строк и обратных кавычек.")
    return text


def _optional_plain(value: object, label: str) -> str:
    if value is None:
        return ""
    return _token(value, label)


def _date(value: object, label: str) -> str:
    text = _token(value, label)
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise PassportError(f"{label} должен быть датой вида YYYY-MM-DD.") from exc
    return parsed.strftime("%Y-%m-%d")


def _render(envelope: Envelope, *, operator: OperatorRenderContext | None = None) -> str:
    if operator is not None:
        return _render_operator(envelope, operator)
    lines: list[str] = []
    title = f"# Паспорт документа: `{envelope.full_name}`"
    lines.extend([title, ""])
    if envelope.imported:
        lines.extend(
            [
                "Это черновик импорта локальных JSON, а не проверка оператора.",
                "Импорт не ставил признак проверки. В подтверждённый раздел попадает только пункт, которому человек сам поставил status confirmed и оставил полную ссылку.",
                "Генератор не открывал исходники, не вызывал MCP, не выходил в сеть и не подключался к живой 1С.",
                "Содержимое цитат генератор с файлами не сверял.",
                "Источник — схема `1c-document-passport-findings` версии 1, provenance `imported-unreviewed`. Это не прямой экспорт MCP.",
            ]
        )
    else:
        lines.extend(
            [
                "Отчёт показывает, какие данные оператор проверил по одному документу.",
                "Генератор не открывал исходники, не вызывал MCP, не выходил в сеть и не подключался к живой 1С.",
                "Содержимое цитат генератор с файлами не сверял: он лишь проверил, что у подтверждённого пункта есть относительный путь, непустая цитата и корректный диапазон строк.",
                "Источник — схема `1c-document-passport-findings` версии 1 (находки оператора). Это не прямой экспорт MCP.",
            ]
        )
    _append_metadata(lines, envelope)
    confirmed = [item for item in envelope.findings if item.citation is not None]
    excluded = [item for item in envelope.findings if item.citation is None]
    writes = [item for item in confirmed if item.kind == DIRECT_WRITE]
    declarations = [item for item in confirmed if item.kind == REGISTER_DECLARATION]
    lines.extend(
        [
            "## Подтверждённые оператором находки",
            "",
            "Статус подтверждения проставил оператор. Ниже остаются только пункты с полной ссылкой.",
            "Прямая запись движения и одно лишь объявление регистра разведены по разделам и не смешиваются.",
            "База и расширение с одинаковым именем процедуры тоже разведены: владелец берётся из находки, а не из имени метода.",
            "",
            "### Прямая запись",
            "",
            "Цитаты, которые оператор отнёс к прямой записи движения. Объявление регистра в составе документа сюда не входит.",
            "",
        ]
    )
    _render_citations(lines, _sorted_citations(writes), "Оператор не приложил подтверждённой прямой записи движения.")
    lines.extend(
        [
            "### Только объявление регистра",
            "",
            "Цитаты состава движений (XML или иной фрагмент, который оператор пометил как объявление).",
            "Такая цитата не подтверждает, что процедура проведения записывает регистр.",
            "",
        ]
    )
    _render_citations(lines, _sorted_citations(declarations), "Оператор не приложил подтверждённого объявления регистра.")
    lines.extend(
        [
            "## Не вошло в подтверждённые находки",
            "",
            "У этих пунктов нет полной ссылки, диапазон строк некорректен, база смешана с расширением, либо оператор сам не поставил подтверждение.",
            "Цитаты таких пунктов в отчёт не копируются, чтобы они не выглядели как проверенные.",
            "",
        ]
    )
    if excluded:
        for item in excluded:
            lines.append(f"- `{item.finding_id}` — {item.reason}.")
        lines.append("")
    else:
        lines.extend(["Таких пунктов нет.", ""])
    _append_manual(lines, envelope)
    return "\n".join(lines).rstrip("\n") + "\n"


def _append_metadata(lines: list[str], envelope: Envelope) -> None:
    lines.extend(["", "## Метаданные", ""])
    if envelope.synonym:
        lines.append(f"- Объект: `{envelope.full_name}` ({envelope.synonym})")
    else:
        lines.append(f"- Объект: `{envelope.full_name}`")
    lines.append(f"- Идентификатор среза: `{envelope.snapshot_id}`")
    lines.append(f"- Дата среза: {envelope.reviewed_on}")
    if envelope.declared_registers:
        for register in envelope.declared_registers:
            where = _owner_phrase(register.owner, register.extension_name)
            lines.append(f"- Объявленный регистр: `{register.name}` — {where}. Это состав движений, не запись в коде.")
    else:
        if envelope.imported:
            lines.append(
                "- Объявленные регистры с владельцем: импорт не записал. Регистр без владельца остаётся заметкой, а не доказательством записи."
            )
        else:
            lines.append("- Объявленные регистры: оператор не записал ни одного в этот срез.")
    if envelope.extensions:
        for name in envelope.extensions:
            lines.append(f"- Расширение в срезе: `{name}`")
    else:
        lines.append("- Расширения в срезе: оператор не отметил ни одного.")
    lines.append("")


def _append_manual(lines: list[str], envelope: Envelope) -> None:
    note_label = "Заметка импорта" if envelope.imported else "Пометка оператора"
    manual_lead = (
        "Генератор код не запускал. Динамический вызов, закрытый модуль и пробел в источниках ниже — заметки импорта, а не результат выполнения."
        if envelope.imported
        else "Генератор код не запускал. Динамический вызов, закрытый модуль и пробел в источниках ниже — пометки оператора, а не результат выполнения."
    )
    lines.extend(
        [
            "## Ручная проверка",
            "",
            manual_lead,
            "Пустой результат просмотра индекса или среза не является утверждением, что объекта нет в конфигурации.",
            "",
            "### Динамические вызовы",
            "",
        ]
    )
    if envelope.dynamic_calls:
        lines.append("Оператор увидел вызов, цель которого по срезу не подтверждена.")
        lines.append("")
        for call in envelope.dynamic_calls:
            lines.extend(_limit_block(call, note_label))
    else:
        lines.extend(["Оператор не отметил динамических вызовов в этом срезе.", ""])
    lines.extend(["### Закрытые модули", ""])
    if envelope.closed_modules:
        for module in envelope.closed_modules:
            lines.extend(_limit_block(module, note_label))
    else:
        lines.extend(["Оператор не отметил закрытых модулей в этом срезе.", ""])
    lines.extend(["### Пробелы в источниках", ""])
    if envelope.source_gaps:
        for gap in envelope.source_gaps:
            lines.extend(_limit_block(gap, note_label))
    else:
        lines.extend(["Оператор не отметил пробелов в просмотренных источниках.", ""])
    step_intro = (
        "Шаг ниже — напоминание импорта. Генератор его не выполнял и проверку оператора не ставил."
        if envelope.imported
        else "Шаги записал оператор. Генератор их не выполнял."
    )
    lines.extend(["### Шаги в Конфигураторе", "", step_intro, ""])
    for index, step in enumerate(envelope.configurator_steps, start=1):
        lines.append(f"{index}. {step}")
    lines.append("")


def operator_no_acceptance_status(*, verified: bool, rejected: int, unresolved: int) -> list[str]:
    """Separate a successful technical check from a review with zero acceptances."""
    if unresolved:
        review = "экспертная сверка не завершена"
    elif rejected:
        review = "все находки отклонены экспертом"
    else:
        review = "нет находок для экспертной сверки"
    disposition = f"Подтверждённых находок нет; {review}; не разрешено: {unresolved}"
    if verified:
        lines = [
            f"Статус: **{disposition}**.",
            "Техническая повторная проверка выполнена, но текущих решений accepted нет (код 0).",
        ]
    else:
        lines = [
            "Статус: **ЧЕРНОВИК — ТРЕБУЕТ ЛОКАЛЬНОЙ СВЕРКИ; итоговое подтверждение не выдано**.",
            f"**{disposition}**.",
        ]
    lines.append("Допуск платного пилота не подтверждён; это не доказательство отсутствия объекта или записи.")
    return lines


def _render_operator(envelope: Envelope, context: OperatorRenderContext) -> str:
    latest: dict[str, OperatorDecisionEvent] = {}
    histories: dict[str, list[OperatorDecisionEvent]] = defaultdict(list)
    for event in context.events:
        latest[event.finding_id] = event
        histories[event.finding_id].append(event)
    accepted = [item for item in envelope.findings if latest[item.finding_id].status == "accepted"]
    rejected = [item for item in envelope.findings if latest[item.finding_id].status == "rejected"]
    unresolved = [item for item in envelope.findings if latest[item.finding_id].status == "unresolved"]
    for item in accepted:
        if item.citation is None:
            raise PassportError(f"У принятого заявления {item.finding_id} нет полной и допустимой ссылки.")
    confirmed = accepted if context.verified else []
    pending = [] if context.verified else accepted
    accepted_events = {item.finding_id: latest[item.finding_id] for item in accepted}

    lines: list[str] = [f"# Паспорт документа: `{envelope.full_name}`", ""]
    if not accepted:
        lines.extend(
            operator_no_acceptance_status(verified=context.verified, rejected=len(rejected), unresolved=len(unresolved))
        )
    elif context.verified:
        lines.extend(
            [
                "Статус: **ИТОГОВЫЙ — повторная локальная проверка выполнена**.",
                "Для всех текущих решений `accepted` повторно получены `text=match`, `files=match`, `owner=match`.",
            ]
        )
    else:
        lines.extend(
            [
                "Статус: **ЧЕРНОВИК — ТРЕБУЕТ ЛОКАЛЬНОЙ СВЕРКИ; итоговое подтверждение не выдано**.",
                "Принятые экспертом заявления ниже не считаются финально подтверждёнными без полной повторной проверки.",
            ]
        )
    lines.extend(
        [
            "Паспорт собран по исходным findings.json и link-check.json, журналу экспертных решений и результату повторной локальной проверки.",
            "Журнал задаёт текущий статус каждой находки; предыдущие решения сохраняются в отдельном журнале применения.",
            "Принятие заявления экспертом не доказывает реальное исполнение BSL и не подтверждает смысл цитаты.",
            "Исходные findings.json, link-check.json, raw MCP и журнал решений не изменяются.",
            "",
            "Проверка и ограничения:",
            "",
        ]
    )
    for note in context.verification_notes:
        lines.append(f"- {note}")
    lines.append(
        "- Проверка цитат и владельцев ограничена ссылками; квалифицированный capture проверяет только неизменность учтённых байтов. Смысл всей выгрузки, активность расширений и исполнение BSL не подтверждаются."
    )
    lines.extend(
        [
            "",
            "## Привязка входов",
            "",
            f"- findings.json SHA-256: `{context.findings_sha256}`",
            f"- link-check.json SHA-256: `{context.link_check_sha256}`",
            f"- журнал решений SHA-256: `{context.journal_sha256}`",
            f"- Событий журнала: {len(context.events)}; текущих решений: принято — {len(accepted)}, отклонено — {len(rejected)}, не разрешено — {len(unresolved)}.",
        ]
    )
    _append_metadata(lines, envelope)

    lines.extend(
        [
            "## Подтверждено экспертом и повторно проверено локально",
            "",
            "Здесь только текущие решения `accepted`, для которых повторно подтверждены цитата, диапазон, SHA-256 цитируемого файла и единственный владелец.",
            "Эксперт подтверждает заявление о находке; это не является подтверждением выполнения кода или смысла всей процедуры.",
            "",
        ]
    )
    if confirmed:
        confirmed_writes = [item for item in confirmed if item.kind == DIRECT_WRITE]
        confirmed_declarations = [item for item in confirmed if item.kind == REGISTER_DECLARATION]
        lines.extend(
            [
                "### Прямая запись",
                "",
                "Только принятые заявления `direct_write`, прошедшие повторную локальную проверку. Объявление регистра сюда не входит.",
                "",
            ]
        )
        _render_citations(
            lines,
            _sorted_citations(confirmed_writes),
            "Подтверждённых прямой записей движения нет.",
            accepted_events,
        )
        lines.extend(
            [
                "### Только объявление регистра",
                "",
                "Только принятые заявления `register_declaration`, прошедшие повторную локальную проверку. Это состав движений, а не запись в коде.",
                "",
            ]
        )
        _render_citations(
            lines,
            _sorted_citations(confirmed_declarations),
            "Подтверждённых объявлений регистра нет.",
            accepted_events,
        )
    else:
        lines.extend(["Финально подтверждённых заявлений нет.", ""])

    lines.extend(
        [
            "## Принято экспертом, но требует локальной сверки",
            "",
            "Это заявления с текущим решением `accepted`, но без полной повторной локальной проверки. Они не подтверждены итоговым паспортом.",
            "Цитаты ниже — заявленные данные для сверки, а не финальное подтверждение.",
            "",
        ]
    )
    if pending:
        pending_writes = [item for item in pending if item.kind == DIRECT_WRITE]
        pending_declarations = [item for item in pending if item.kind == REGISTER_DECLARATION]
        lines.extend(["### Прямая запись", ""])
        _render_citations(
            lines,
            _sorted_citations(pending_writes),
            "Принятых, но требующих сверки прямых записей нет.",
            accepted_events,
        )
        lines.extend(["### Только объявление регистра", ""])
        _render_citations(
            lines,
            _sorted_citations(pending_declarations),
            "Принятых, но требующих сверки объявлений регистра нет.",
            accepted_events,
        )
    else:
        lines.extend(["Таких пунктов нет.", ""])

    lines.extend(
        [
            "## Отклонено экспертом",
            "",
            "Текущий статус этих находок — `rejected`; цитаты отклонённых пунктов не воспроизводятся как подтверждение.",
            "",
        ]
    )
    _append_decision_list(lines, rejected, latest, histories)
    lines.extend(
        [
            "## Не разрешено экспертом",
            "",
            "Текущий статус этих находок — `unresolved`: решения нет, подтверждать их нельзя.",
            "",
        ]
    )
    _append_decision_list(lines, unresolved, latest, histories)
    lines.extend(
        [
            "## Границы подтверждения и будущий многоссылочный контракт",
            "",
            "Сейчас итоговый паспорт может принять только одиночные `direct_write` (из `direct_write_candidate` или `direct_write`) и доказанный `register_declaration`.",
            "Будущий контракт `subscription_handler`: XML-источник подписки + обработчик; одной ссылки недостаточно, нужны обе проверяемые ссылки.",
            "Будущий контракт `extension_intercept`: расширение + базовая цель; нужны обе проверяемые ссылки, включая однозначных владельцев.",
            "Пока обе ссылки многоссылочного контракта не проверяются, `subscription_handler` и `extension_intercept` (включая их candidate-виды) не подтверждаются.",
            "",
        ]
    )
    _append_manual(lines, envelope)
    return "\n".join(lines).rstrip("\n") + "\n"


def _append_decision_list(
    lines: list[str],
    items: list[ClassifiedFinding],
    latest: dict[str, OperatorDecisionEvent],
    histories: dict[str, list[OperatorDecisionEvent]],
) -> None:
    if not items:
        lines.extend(["Таких пунктов нет.", ""])
        return
    for item in items:
        event = latest[item.finding_id]
        accepted_kind = f"`{event.accepted_kind}`" if event.accepted_kind is not None else "`null`"
        history = " → ".join(f"{entry.sequence}: {entry.status}" for entry in histories[item.finding_id])
        lines.extend(
            [
                f"- Идентификатор: `{item.finding_id}`",
                f"- Последнее решение: `{event.status}`; accepted_kind: {accepted_kind}; событие: `{event.sequence}`; время UTC: `{event.at}`",
                f"- История этой находки: {history}",
                f"- Заметка эксперта (JSON-строка): {json.dumps(event.note, ensure_ascii=False)}",
                "",
            ]
        )


def _sorted_citations(items: list[ClassifiedFinding]) -> list[ClassifiedFinding]:
    def key(item: ClassifiedFinding) -> tuple[Any, ...]:
        citation = item.citation
        assert citation is not None
        owner_rank = 0 if citation.owner == "base" else 1
        return (
            owner_rank,
            citation.extension_name.casefold(),
            citation.path,
            citation.line_start,
            citation.line_end,
            item.finding_id,
        )

    return sorted(items, key=key)


def _render_citations(
    lines: list[str],
    items: list[ClassifiedFinding],
    empty: str,
    decisions: dict[str, OperatorDecisionEvent] | None = None,
) -> None:
    if not items:
        lines.extend([empty, ""])
        return
    grouped: dict[tuple[str, str], list[ClassifiedFinding]] = defaultdict(list)
    order: list[tuple[str, str]] = []
    for item in items:
        citation = item.citation
        assert citation is not None
        group_key = (citation.owner, citation.extension_name)
        if group_key not in grouped:
            order.append(group_key)
        grouped[group_key].append(item)
    for group_key in order:
        owner, extension_name = group_key
        lines.extend([f"#### {_owner_heading(owner, extension_name)}", ""])
        for item in grouped[group_key]:
            decision = decisions.get(item.finding_id) if decisions is not None else None
            lines.extend(_citation_block(item, decision))


def _citation_block(item: ClassifiedFinding, decision: OperatorDecisionEvent | None = None) -> list[str]:
    citation = item.citation
    assert citation is not None
    block = [
        f"- Идентификатор: `{item.finding_id}`",
    ]
    if decision is not None:
        block.extend(
            [
                f"- Решение эксперта: `accepted`; событие: `{decision.sequence}`; время UTC: `{decision.at}`",
                f"- Заметка эксперта (JSON-строка): {json.dumps(decision.note, ensure_ascii=False)}",
            ]
        )
    block.extend(
        [
            f"- Владелец: {_owner_phrase(citation.owner, citation.extension_name)}",
            f"- Модуль: `{citation.module}`",
        ]
    )
    if citation.procedure:
        block.append(f"- Процедура: `{citation.procedure}`")
    block.extend(
        [
            f"- Файл: `{citation.path}`",
            f"- {_format_lines(citation.line_start, citation.line_end)}",
            f"- Регистр: `{citation.register}`",
            "",
        ]
    )
    block.extend(_fence_lines(citation.quote, "xml" if item.kind == REGISTER_DECLARATION else "bsl"))
    block.append("")
    return block


def _limit_block(item: dict[str, Any], note_label: str = "Пометка оператора") -> list[str]:
    block: list[str] = []
    if "what" in item:
        block.append(f"- Что не рассмотрено: {item['what']}")
    if "owner" in item:
        extension_name = item.get("extension_name", "")
        if not isinstance(extension_name, str):
            extension_name = ""
        owner = item["owner"]
        if owner in {"base", "extension"}:
            block.append(f"- Владелец: {_owner_phrase(owner, extension_name)}")
    for label, key in (("Модуль", "module"), ("Процедура", "procedure"), ("Файл", "path")):
        if key in item:
            block.append(f"- {label}: `{item[key]}`")
    if "line_start" in item and "line_end" in item:
        block.append(f"- {_format_lines(item['line_start'], item['line_end'])}")
    if "note" in item:
        block.append(f"- {note_label}: {item['note']}")
    if not block:
        block.append("- Пометка оператора без разобранных полей.")
    block.append("")
    if "quote" in item:
        block.append("Цитата, которую оператор не подтвердил как находку:")
        block.append("")
        block.extend(_fence_lines(item["quote"], "bsl"))
        block.append("")
    return block


def _owner_heading(owner: str, extension_name: str) -> str:
    if owner == "base":
        return "База"
    return f"Расширение «{extension_name}»"


def _owner_phrase(owner: str, extension_name: str) -> str:
    if owner == "base":
        return "база"
    return f"расширение «{extension_name}»"


def _format_lines(start: int, end: int) -> str:
    if start == end:
        return f"Строка: {start}"
    return f"Строки: {start}–{end}"


def _fence_lines(quote: str, language: str) -> list[str]:
    quote = quote.replace("\r\n", "\n").replace("\r", "\n")
    fence = "```"
    while fence in quote:
        fence += "`"
    return [f"{fence}{language}", *quote.split("\n"), fence]


if __name__ == "__main__":
    raise SystemExit(main())
