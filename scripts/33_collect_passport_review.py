# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Собрать неподтверждённые материалы ручной сверки одного документа 1С.

Автономный режим читает сохранённые JSON-RPC-ответы MCP. Живой индекс, сеть,
LLM и Конфигуратор не вызываются. Импорт, проверка ссылок и рендер паспорта
выполняются существующими командами #27. Новый Markdown — короткий указатель
для оператора, а не полный граф вызовов и не подтверждение смысла находок.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import sys
from collections import Counter
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PROFILE_NAME = "get_object_profile.stdio.json"
GREP_NAME = "grep_code.stdio.json"
SUBSCRIPTIONS_NAME = "get_event_subscriptions.stdio.json"
_DYNAMIC = re.compile(r"\b(?:Выполнить|Вычислить)\s*\(", re.IGNORECASE)
_DIRECT_WRITE = re.compile(
    r"\bДвижения\.([^\W\d]\w*)\.(?:Добавить|ДобавитьПриход|ДобавитьРасход)\s*\(",
    re.IGNORECASE,
)


class ReviewCollectionError(ValueError):
    """Материалы не соответствуют локальному контракту ручной сверки."""


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Не удалось загрузить локальный модуль: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


importer = _load("passport_import_for_review", ROOT / "scripts" / "30_import_passport_draft.py")
link_checker = _load("passport_links_for_review", ROOT / "scripts" / "31_check_passport_links.py")
module_mapper = _load("passport_module_map_for_review", ROOT / "scripts" / "32_profile_to_module_map.py")
passport_renderer = _load("passport_render_for_review", ROOT / "scripts" / "29_render_document_passport.py")


def _gap(what: str, note: str) -> dict[str, str]:
    return {"what": what, "note": note}


def _empty_draft(
    document: str,
    snapshot_id: str,
    snapshot_date: str,
    gaps: list[dict[str, str]],
) -> dict[str, Any]:
    """Пустой черновик через существующий импортёр, чтобы сохранить его валидацию."""

    draft = importer.build_draft(
        {"result": {"full_name": document, "modules": []}},
        {"result": {"files": {}}},
        snapshot_id,
        snapshot_date,
    )
    draft["limits"]["source_gaps"] = gaps
    return draft


def _subscription_result(subscriptions: dict[str, Any] | None) -> dict[str, Any] | None:
    if subscriptions is None:
        return None
    result = importer._tool_result(subscriptions, "get_event_subscriptions")
    if not isinstance(result.get("subscriptions"), list):
        raise ReviewCollectionError("get_event_subscriptions.result.subscriptions должен быть массивом.")
    return result


def _handler_paths(findings: list[dict[str, Any]], handler_module: str) -> list[dict[str, Any]]:
    suffix = f"CommonModules/{handler_module}/Ext/Module.bsl"
    return [
        item
        for item in findings
        if item.get("kind") == "direct_write_candidate"
        and isinstance(item.get("path"), str)
        and item["path"].replace("\\", "/").endswith(suffix)
    ]


def _add_subscription_transition(
    draft: dict[str, Any],
    subscriptions: dict[str, Any] | None,
    document: str,
) -> None:
    gaps = draft["limits"]["source_gaps"]
    if subscriptions is None:
        gaps.append(
            _gap(
                "get_event_subscriptions",
                "Инструмент get_event_subscriptions недоступен или его сохранённый ответ отсутствует. "
                "Это не означает, что подписок нет.",
            )
        )
        return
    try:
        result = _subscription_result(subscriptions)
    except (importer.PassportImportError, ReviewCollectionError) as exc:
        gaps.append(_gap("get_event_subscriptions", f"Проверка подписок недоступна: {exc}"))
        return
    assert result is not None
    if result.get("truncated") is True:
        gaps.append(
            _gap(
                "get_event_subscriptions",
                "Ответ подписок обрезан (truncated: true). Показан неполный список; полный граф не строится.",
            )
        )
    rows = [item for item in result["subscriptions"] if isinstance(item, dict)]
    if not rows:
        gaps.append(
            _gap(
                "get_event_subscriptions",
                "В полученном ответе нет подписок для документа. Это не доказательство их отсутствия в конфигурации.",
            )
        )
        return

    # Один явно запрошенный переход. Остальные строки не разворачиваются в граф.
    row = rows[0]
    name = row.get("name")
    event = row.get("event")
    handler_module = row.get("handler_module")
    handler_proc = row.get("handler_proc")
    if not all(isinstance(value, str) and value.strip() for value in (name, event, handler_module, handler_proc)):
        gaps.append(
            _gap(
                "get_event_subscriptions",
                "У первой подписки нет полного имени, события или обработчика; переход не достроен.",
            )
        )
        return
    transition: dict[str, Any] = {
        "id": "subscription-001",
        "status": "draft",
        "kind": "subscription_handler_candidate",
        "subscription": name.strip(),
        "event": event.strip(),
        "source": document,
        "handler_module": handler_module.strip(),
        "handler_proc": handler_proc.strip(),
        "module": "CommonModule",
        "procedure": handler_proc.strip(),
        "review_note": (
            "Переход взят из ответа get_event_subscriptions. Цитата, если есть, "
            "является кандидатом по модулю; принадлежность процедуре проверяет оператор."
        ),
    }
    candidates = _handler_paths(draft["findings"], handler_module.strip())
    paths = {item["path"] for item in candidates}
    if len(paths) == 1:
        candidate = candidates[0]
        for key in ("path", "line_start", "line_end", "quote", "owner", "extension_name", "register"):
            if key in candidate:
                transition[key] = candidate[key]
    elif len(paths) > 1:
        gaps.append(
            _gap(
                handler_module,
                "У модуля обработчика несколько путей или владельцев. Цитата для перехода не выбрана; нужна ручная сверка.",
            )
        )
    else:
        gaps.append(
            _gap(
                handler_module,
                "Код-кандидат обработчика не найден в полученной выдаче grep_code. "
                "Это не доказательство отсутствия обработчика.",
            )
        )
    draft["findings"].append(transition)
    if len(rows) > 1:
        gaps.append(
            _gap(
                "get_event_subscriptions",
                f"В ответе {len(rows)} подписок; отдельной находкой показан только первый переход. Полный граф не строится.",
            )
        )


def build_review_draft(
    profile: dict[str, Any],
    grep_code: dict[str, Any],
    subscriptions: dict[str, Any] | None,
    document: str,
    snapshot_id: str,
    snapshot_date: str,
) -> dict[str, Any]:
    """Разделить объявления, код-кандидаты и ручную сверку, не подтверждая ничего."""

    draft = importer.build_draft(profile, grep_code, snapshot_id, snapshot_date)
    if draft["object"]["full_name"] != document:
        raise ReviewCollectionError(
            f"Профиль относится к {draft['object']['full_name']}, а оператор задал {document}."
        )
    declared = {
        item["register"].rsplit(".", 1)[1]: item["register"]
        for item in draft["findings"]
        if item.get("kind") == "register_declaration" and isinstance(item.get("register"), str)
    }
    for item in list(draft["findings"]):
        if item.get("kind") != "unclassified":
            continue
        quote = item.get("quote", "")
        if _DYNAMIC.search(quote):
            item["kind"] = "dynamic_call_candidate"
            dynamic: dict[str, Any] = {
                "what": f"{item['id']}: динамический вызов",
                "note": "Цель вызова по сохранённой строке не определена. Нужна ручная сверка; переход не угадан.",
            }
            for key in (
                "owner",
                "extension_name",
                "module",
                "path",
                "line_start",
                "line_end",
                "quote",
            ):
                if key in item:
                    dynamic[key] = item[key]
            draft["limits"]["dynamic_calls"].append(dynamic)
            continue
        match = _DIRECT_WRITE.search(quote)
        if match is not None:
            item["kind"] = "direct_write_candidate"
            register = declared.get(match.group(1))
            if register is not None:
                item["register"] = register
            item["review_note"] = (
                "Текст похож на добавление движения. Это кандидат по grep_code, "
                "а не подтверждённая семантика записи."
            )
        else:
            item["kind"] = "manual_review_candidate"
    _add_subscription_transition(draft, subscriptions, document)
    draft["limits"]["source_gaps"].append(
        _gap(
            "область анализа",
            "Собраны только материалы полученных ответов MCP; это не полный граф вызовов и не доказательство отсутствия других путей.",
        )
    )
    for item in draft["findings"]:
        if item.get("status") != "draft":
            raise ReviewCollectionError("Внутренняя ошибка: автоматический сбор изменил статус находки.")
    return draft


def _md(value: object) -> str:
    return str(value).replace("`", "'").replace("\r", " ").replace("\n", " ")


def _citation_line(item: dict[str, Any]) -> str:
    path = _md(item.get("path", "путь не определён"))
    if isinstance(item.get("line_start"), int):
        path += f":{item['line_start']}"
    owner = item.get("owner")
    if owner == "base":
        owner_text = "база"
    elif owner == "extension":
        owner_text = f"расширение {_md(item.get('extension_name', ''))}"
    else:
        owner_text = "владелец не определён — ручная сверка"
    return f"- `{_md(item['id'])}` — {owner_text}; `{path}`; регистр: `{_md(item.get('register', 'не определён'))}`."


def render_review(draft: dict[str, Any], link_report: dict[str, Any]) -> str:
    """Короткий операторский указатель поверх стандартного rendered passport."""

    findings = draft["findings"]
    declarations = [item for item in findings if item.get("kind") == "register_declaration"]
    writes = [item for item in findings if item.get("kind") == "direct_write_candidate"]
    subscriptions = [item for item in findings if item.get("kind") == "subscription_handler_candidate"]
    manual = [item for item in findings if item.get("kind") in {"manual_review_candidate", "dynamic_call_candidate"}]
    lines = [
        f"# Материалы для ручной сверки: `{_md(draft['object']['full_name'])}`",
        "",
        "Ни одна находка не подтверждена автоматически; status confirmed не устанавливался. "
        "Это не полный граф и не утверждение об отсутствии ненайденного кода.",
        "",
        "## Объявленные регистры",
        "",
    ]
    if declarations:
        for declaration in declarations:
            register = declaration["register"]
            count = sum(item.get("register") == register for item in writes)
            if count:
                state = f"найдено кандидатов на код записи: {count}; они не подтверждены"
            else:
                state = "код записи в полученной выдаче не найден; это не доказательство его отсутствия"
            lines.append(f"- `{_md(register)}` — объявление состава движений; {state}.")
    else:
        lines.append("- Объявленные регистры в полученном профиле не показаны; индекс мог быть недоступен.")
    lines.extend(["", "## Кандидаты на код записи", ""])
    if writes:
        for item in writes:
            lines.append(_citation_line(item))
            lines.extend(["", "```bsl", *_md(item.get("quote", "")).split("\n"), "```", ""])
    else:
        lines.extend(["Код-кандидатов в полученной выдаче нет. Это не доказательство их отсутствия.", ""])
    lines.extend(["## Переход от подписки к обработчику", ""])
    if subscriptions:
        for item in subscriptions:
            lines.append(
                f"- `{_md(item['id'])}` — `{_md(item['subscription'])}`: "
                f"`{_md(item['source'])}` — `{_md(item['event'])}` → "
                f"`{_md(item['handler_module'])}.{_md(item['handler_proc'])}`."
            )
            if "path" in item:
                lines.append(f"  Код-кандидат по модулю: `{_md(item['path'])}:{item.get('line_start', '?')}`.")
            else:
                lines.append("  Код-кандидат по модулю не найден в полученной выдаче.")
            lines.append("  Принадлежность цитаты процедуре и смысл записи проверяет оператор.")
    else:
        lines.append("Отдельного перехода нет: инструмент недоступен или ответ не содержит пригодной подписки.")
    lines.extend(["", "## Кандидаты на ручную сверку", ""])
    if manual:
        for item in manual:
            label = "динамический вызов" if item["kind"] == "dynamic_call_candidate" else "кандидат"
            lines.append(_citation_line(item)[:-1] + f"; {label}.")
            if "quote" in item:
                lines.append(f"  Цитата: `{_md(item['quote'])}`")
    else:
        lines.append("Дополнительных кандидатов в полученной выдаче нет; полнота не утверждается.")
    lines.extend(["", "## Ограничения и пробелы", ""])
    gaps = draft["limits"]["source_gaps"]
    for gap in gaps:
        lines.append(f"- `{_md(gap.get('what', 'источник'))}` — {_md(gap.get('note', 'нужна ручная сверка'))}")
    for call in draft["limits"]["dynamic_calls"]:
        lines.append(f"- `{_md(call.get('what', 'динамический вызов'))}` — {_md(call['note'])}")
    status_counts: Counter[str] = Counter()
    for result in link_report.get("results", []):
        for area in ("text", "files", "owner"):
            status = result.get(area, {}).get("status")
            if isinstance(status, str):
                status_counts[f"{area}:{status}"] += 1
    lines.extend(["", "## Проверка ссылок", ""])
    lines.append(
        "- Хеши SHA-256 посчитаны только для существующих цитируемых файлов из manifest; "
        "вся выгрузка этим не проверяется."
    )
    lines.append("- Проверка цитаты, хеша и владельца не меняет draft и не подтверждает смысл находки.")
    if status_counts:
        lines.append("- Статусы ссылок: " + ", ".join(f"{key}={value}" for key, value in sorted(status_counts.items())) + ".")
    return "\n".join(lines).rstrip("\n") + "\n"


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    link_checker._create_new_file(path, data)


def _write_text(path: Path, text: str) -> None:
    link_checker._create_new_file(path, text.encode("utf-8"))


def _response_error(path: Path) -> str:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return str(exc)
    if isinstance(payload, dict) and "error" in payload:
        return json.dumps(payload["error"], ensure_ascii=False)
    if isinstance(payload, dict) and isinstance(payload.get("result"), dict):
        return json.dumps(payload["result"], ensure_ascii=False)[:1000]
    return "сохранённый ответ не разобран"


def _read_saved(path: Path, tool: str) -> dict[str, Any]:
    try:
        return importer.read_saved_tool_json(path)
    except (OSError, UnicodeError, json.JSONDecodeError, importer.PassportImportError) as exc:
        raise ReviewCollectionError(f"{tool}: индекс недоступен или ответ не читается: {_response_error(path)}; {exc}") from exc


def _manifest(draft: dict[str, Any], export_root: Path) -> dict[str, Any]:
    files: dict[str, str] = {}
    for item in draft["findings"]:
        relative = link_checker._relative_path(item.get("path"))
        source = link_checker._resolve_inside(export_root, relative)
        if relative is None or source is None or relative[0] in files:
            continue
        try:
            blob = source.read_bytes()
        except OSError:
            continue
        files[relative[0]] = hashlib.sha256(blob).hexdigest()
    return {
        "schema": link_checker.MANIFEST_SCHEMA,
        "schema_version": 1,
        "snapshot_id": draft["snapshot"]["id"],
        "scope": "existing_cited_files_only_not_whole_export",
        "files": dict(sorted(files.items())),
    }


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="33_collect_passport_review.py",
        description=(
            "Одна команда: сохранённые MCP → исходные ответы, draft findings, "
            "проверка ссылок и Markdown для ручной сверки. Без автоматических подтверждений."
        ),
    )
    parser.add_argument("--document", required=True, help="Document.<Имя>")
    parser.add_argument("--export-root", type=Path, required=True, help="Локальная выгрузка; не изменяется")
    parser.add_argument("--saved-responses", type=Path, required=True, help="Каталог сохранённых JSON-RPC tools/call")
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument("--snapshot-date", required=True)
    parser.add_argument("--output", type=Path, required=True, help="Новый каталог; повторный запуск его не затирает")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    output = args.output.resolve(strict=False)
    export_root = args.export_root.resolve(strict=False)
    if output.exists():
        print(f"Отказ: каталог уже существует и не изменён: {args.output}.", file=sys.stderr)
        return 1
    if output.is_relative_to(export_root):
        print("Отказ: каталог результатов внутри корня выгрузки не создаётся.", file=sys.stderr)
        return 1
    if not export_root.is_dir():
        print("Отказ: --export-root должен быть существующей папкой.", file=sys.stderr)
        return 1
    try:
        output.mkdir(parents=True, exist_ok=False)
        responses = args.saved_responses
        for source in sorted(responses.glob("*.stdio.json")):
            link_checker._create_new_file(output / "raw" / source.name, source.read_bytes())

        profile: dict[str, Any] | None = None
        grep_code: dict[str, Any] | None = None
        subscriptions: dict[str, Any] | None = None
        gaps: list[dict[str, str]] = []
        try:
            profile = _read_saved(responses / PROFILE_NAME, "get_object_profile")
            grep_code = _read_saved(responses / GREP_NAME, "grep_code")
        except ReviewCollectionError as exc:
            gaps.append(_gap("index", str(exc)))
        subscription_path = responses / SUBSCRIPTIONS_NAME
        if subscription_path.is_file():
            try:
                subscriptions = _read_saved(subscription_path, "get_event_subscriptions")
            except ReviewCollectionError as exc:
                gaps.append(_gap("get_event_subscriptions", str(exc)))

        if profile is not None and grep_code is not None:
            draft = build_review_draft(
                profile,
                grep_code,
                subscriptions,
                args.document,
                args.snapshot_id,
                args.snapshot_date,
            )
            draft["limits"]["source_gaps"].extend(gaps)
        else:
            if not any(item["what"] == "get_event_subscriptions" for item in gaps):
                gaps.append(
                    _gap(
                        "get_event_subscriptions",
                        "Проверка подписок недоступна вместе с индексом или её ответ отсутствует.",
                    )
                )
            gaps.append(
                _gap(
                    "область анализа",
                    "Индекс недоступен; собран только отчёт об ограничении. Это не полный граф и не проверка конфигурации.",
                )
            )
            draft = _empty_draft(args.document, args.snapshot_id, args.snapshot_date, gaps)

        findings_path = output / "findings.json"
        _write_json(findings_path, draft)
        module_map = module_mapper.build_module_map(profile) if profile is not None else {"modules": []}
        module_map_path = output / "module-map.json"
        _write_json(module_map_path, module_map)
        _write_json(output / "citation-files.json", _manifest(draft, export_root))
        link_report = link_checker.check_links(
            findings_path,
            export_root,
            output / "citation-files.json",
            module_map_path,
        )
        _write_json(output / "link-check.json", link_report)
        _write_text(output / "passport.md", passport_renderer.render_passport(draft))
        _write_text(output / "review.md", render_review(draft, link_report))
        _write_json(
            output / "run.json",
            {
                "schema": "1c-document-passport-review-run",
                "schema_version": 1,
                "mode": "saved-mcp",
                "document": args.document,
                "snapshot_id": args.snapshot_id,
                "snapshot_date": args.snapshot_date,
                "automatic_confirmations": 0,
                "whole_export_verified": False,
                "full_call_graph": False,
            },
        )
    except (
        OSError,
        UnicodeError,
        json.JSONDecodeError,
        importer.PassportImportError,
        link_checker.LinkCheckError,
        passport_renderer.PassportError,
        ReviewCollectionError,
    ) as exc:
        print(f"Материалы не собраны: {exc}", file=sys.stderr)
        return 1
    print(f"Неподтверждённые материалы сохранены: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
