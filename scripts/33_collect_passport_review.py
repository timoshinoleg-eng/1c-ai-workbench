# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Собрать неподтверждённые материалы ручной сверки одного документа 1С.

Автономный режим читает сохранённые JSON-RPC-ответы MCP. Живой режим запускает
существующий локальный индексатор в изолированном stdio на копии выгрузки.
LLM и Конфигуратор не вызываются. Импорт, проверка ссылок и рендер паспорта
выполняются существующими командами #27. Новый Markdown — короткий указатель
для оператора, а не полный граф вызовов и не подтверждение смысла находок.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections import Counter
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PROFILE_NAME = "get_object_profile.stdio.json"
GREP_NAME = "grep_code.stdio.json"
SUBSCRIPTIONS_NAME = "get_event_subscriptions.stdio.json"
EXIT_INDEX_UNAVAILABLE = 2
_DYNAMIC = re.compile(r"\b(?:Выполнить|Вычислить)\s*\(", re.IGNORECASE)
_DIRECT_WRITE = re.compile(r"\bДвижения\.([^\W\d]\w*)\.(?:Добавить|ДобавитьПриход|ДобавитьРасход)\s*\(", re.IGNORECASE)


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


def _empty_draft(document: str, snapshot_id: str, snapshot_date: str, gaps: list[dict[str, str]]) -> dict[str, Any]:
    """Пустой черновик через существующий импортёр, чтобы сохранить его валидацию."""
    draft = importer.build_draft({"result": {"full_name": document, "modules": []}}, {"result": {"files": {}}}, snapshot_id, snapshot_date)
    draft["limits"]["source_gaps"] = gaps
    return draft


def _subscription_result(subscriptions: dict[str, Any] | None) -> dict[str, Any] | None:
    if subscriptions is None:
        return None
    result = importer._tool_result(subscriptions, "get_event_subscriptions")
    if not isinstance(result.get("subscriptions"), list):
        raise ReviewCollectionError("get_event_subscriptions.result.subscriptions должен быть массивом.")
    return result


def _canonical_document_source(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    source = value.strip()
    if source.lower().startswith("cfg:"):
        source = source[4:]
    source = source.casefold()
    if source.startswith("documentobject."):
        source = "document." + source[len("documentobject."):]
    return source if source.startswith("document.") else None


def _canonical_defined_type_source(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    source = value.strip()
    if source.lower().startswith("cfg:"):
        source = source[4:]
    source = source.casefold()
    return source if source.startswith("definedtype.") and len(source) > len("definedtype.") else None


def _subscription_matches_document(row: dict[str, Any], document: str) -> bool:
    if row.get("matches_source") is not True:
        return False
    matched_source = row.get("matched_source")
    # Старый источник-filtered ответ содержит только matches_source: true.
    # Новый ответ позволяет дополнительно сверить фактический объект строки.
    if matched_source is None:
        return "matched_via" not in row and "defined_type" not in row
    if _canonical_document_source(matched_source) == _canonical_document_source(document):
        return True
    return (
        row.get("matched_via") == "defined_type"
        and _canonical_defined_type_source(matched_source) is not None
        and _canonical_defined_type_source(matched_source)
        == _canonical_defined_type_source(row.get("defined_type"))
    )


def plan_grep_requests(
    profile: dict[str, Any] | None,
    subscriptions: dict[str, Any] | None,
    document: str,
    pattern: str,
) -> list[dict[str, Any]]:
    """Сначала ограничить поиск модулями документа и известного обработчика."""

    paths: list[str] = []

    def add(path: object) -> None:
        if isinstance(path, str) and path.strip() and path not in paths:
            paths.append(path)

    def normalized(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return importer.parse_saved_tool_envelope(payload)
        except (importer.PassportImportError, json.JSONDecodeError, KeyError, TypeError):
            return payload

    if profile is not None:
        try:
            result = importer._tool_result(normalized(profile), "get_object_profile")
        except importer.PassportImportError:
            result = {}
        for module in result.get("modules", []):
            if isinstance(module, dict):
                add(module.get("code_path"))
    if subscriptions is not None:
        try:
            result = _subscription_result(normalized(subscriptions))
        except (importer.PassportImportError, ReviewCollectionError):
            result = None
        if result:
            for row in result["subscriptions"]:
                if isinstance(row, dict) and _subscription_matches_document(row, document) and isinstance(row.get("handler_module"), str):
                    add(f"CommonModules/{row['handler_module']}/Ext/Module.bsl")
    if not paths:
        return [{"name": GREP_NAME, "arguments": {"repo": "onec", "regex": pattern, "limit": 100}}]
    return [
        {
            "name": f"grep_code.target-{index:03d}.stdio.json",
            "arguments": {"repo": "onec", "regex": pattern, "limit": 100, "path_glob": path},
        }
        for index, path in enumerate(paths, 1)
    ]


def _subscription_owner_fields(row: dict[str, Any]) -> dict[str, str]:
    owner = row.get("owner")
    if not isinstance(owner, str):
        return {}
    owner = owner.strip()
    if not owner:
        return {"owner": "base", "extension_name": ""}
    return {"owner": "extension", "extension_name": owner}


def _add_subscription_transition(draft: dict[str, Any], subscriptions: dict[str, Any] | None, document: str) -> None:
    gaps = draft["limits"]["source_gaps"]
    if subscriptions is None:
        gaps.append(_gap("get_event_subscriptions", "Инструмент get_event_subscriptions недоступен или его сохранённый ответ отсутствует. Это не означает, что подписок нет."))
        return
    try:
        result = _subscription_result(subscriptions)
    except (importer.PassportImportError, ReviewCollectionError) as exc:
        gaps.append(_gap("get_event_subscriptions", f"Проверка подписок недоступна: {exc}"))
        return
    assert result is not None
    incomplete = []
    if result.get("truncated") is True:
        incomplete.append("truncated: true")
    if result.get("complete") is False:
        incomplete.append("complete: false")
    if result.get("subscriptions_has_more") is True:
        incomplete.append("subscriptions_has_more: true")
    if incomplete:
        gaps.append(_gap("get_event_subscriptions", "Ответ подписок неполон (" + ", ".join(incomplete) + "). Видимые строки остаются черновыми; полнота не утверждается."))
    rows = [item for item in result["subscriptions"] if isinstance(item, dict)]
    if not rows:
        gaps.append(_gap("get_event_subscriptions", "В полученном ответе нет подписок для документа. Это не доказательство их отсутствия в конфигурации."))
        return
    matching_rows = [row for row in rows if _subscription_matches_document(row, document)]
    if not matching_rows:
        gaps.append(_gap("get_event_subscriptions", f"В ответе нет строки с точным источником {document}. Связь документ → подписка → обработчик не создана; источник требует ручной проверки."))
        return
    added = 0
    for row in matching_rows:
        name, event = row.get("name"), row.get("event")
        handler_module, handler_proc = row.get("handler_module"), row.get("handler_proc")
        if not all(isinstance(value, str) and value.strip() for value in (name, event, handler_module, handler_proc)):
            gaps.append(_gap("get_event_subscriptions", "У подходящей строки нет полного имени, события или обработчика; переход не достроен."))
            continue
        added += 1
        transition: dict[str, Any] = {
            "id": f"subscription-{added:03d}", "status": "draft", "kind": "subscription_handler_candidate",
            "subscription": name.strip(), "event": event.strip(), "source": document,
            "handler_module": handler_module.strip(), "handler_proc": handler_proc.strip(),
            "module": "CommonModule", "procedure": handler_proc.strip(),
            "review_note": "Строка соответствует документу по matched_source/matches_source. Ответ не содержит проверяемые путь и границы строк процедуры; цитата не присоединена. Владелец, модуль, процедура и строки требуют ручной проверки.",
            **_subscription_owner_fields(row),
        }
        if isinstance(row.get("matched_source"), str):
            transition["matched_source"] = row["matched_source"]
        if isinstance(row.get("matched_via"), str):
            transition["matched_via"] = row["matched_via"]
        draft["findings"].append(transition)
    if added:
        gaps.append(_gap("get_event_subscriptions", "В ответе нет проверяемых путей и диапазонов строк обработчиков. Цитаты grep_code не присоединены к переходам только по совпадению пути; нужна ручная проверка владельца, модуля, процедуры и строк."))


def build_review_draft(profile: dict[str, Any], grep_code: dict[str, Any], subscriptions: dict[str, Any] | None, document: str, snapshot_id: str, snapshot_date: str) -> dict[str, Any]:
    """Разделить объявления, код-кандидаты и ручную сверку, не подтверждая ничего."""
    draft = importer.build_draft(profile, grep_code, snapshot_id, snapshot_date)
    if draft["object"]["full_name"] != document:
        raise ReviewCollectionError(f"Профиль относится к {draft['object']['full_name']}, а оператор задал {document}.")
    declared = {item["register"].rsplit(".", 1)[1]: item["register"] for item in draft["findings"] if item.get("kind") == "register_declaration" and isinstance(item.get("register"), str)}
    for item in list(draft["findings"]):
        if item.get("kind") != "unclassified":
            continue
        quote = item.get("quote", "")
        if _DYNAMIC.search(quote):
            item["kind"] = "dynamic_call_candidate"
            dynamic: dict[str, Any] = {"what": f"{item['id']}: динамический вызов", "note": "Цель вызова по сохранённой строке не определена. Нужна ручная сверка; переход не угадан."}
            for key in ("owner", "extension_name", "module", "path", "line_start", "line_end", "quote"):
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
            item["review_note"] = "Текст похож на добавление движения. Это кандидат по grep_code, а не подтверждённая семантика записи."
        else:
            item["kind"] = "manual_review_candidate"
    _add_subscription_transition(draft, subscriptions, document)
    draft["limits"]["source_gaps"].append(_gap("область анализа", "Собраны только материалы полученных ответов MCP; это не полный граф вызовов и не доказательство отсутствия других путей."))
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
    gaps = draft["limits"]["source_gaps"]
    search_incomplete = any("truncated: true" in gap.get("note", "") or "выдача неполна" in gap.get("note", "") for gap in gaps)
    index_unavailable = any(gap.get("what") == "index" for gap in gaps)
    lines = [f"# Материалы для ручной сверки: `{_md(draft['object']['full_name'])}`", "", "Ни одна находка не подтверждена автоматически; status confirmed не устанавливался. Это не полный граф и не утверждение об отсутствии ненайденного кода.", "", "## Объявленные регистры", ""]
    if declarations:
        for declaration in declarations:
            register = declaration["register"]
            count = sum(item.get("register") == register for item in writes)
            if search_incomplete:
                state = f"выдача неполна; видимых кандидатов: {count}; код записи требует ручной сверки, отсутствие не утверждается"
            elif count:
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
    elif index_unavailable:
        lines.extend(["Код записи не проверен: индекс недоступен. Это диагностический отчёт, а не пустой результат поиска.", ""])
    elif search_incomplete:
        lines.extend(["Выдача неполна; код записи не проверен полностью. Отсутствие кода не утверждается.", ""])
    else:
        lines.extend(["Код-кандидатов в полученной выдаче нет. Это не доказательство их отсутствия.", ""])
    lines.extend(["## Переход от подписки к обработчику", ""])
    if subscriptions:
        for item in subscriptions:
            owner = item.get("owner")
            if owner == "base":
                owner_text = "база"
            elif owner == "extension":
                owner_text = f"расширение {_md(item.get('extension_name', ''))}"
            else:
                owner_text = "не указан — ручная сверка"
            lines.append(f"- `{_md(item['id'])}` — `{_md(item['subscription'])}`: `{_md(item['source'])}` — `{_md(item['event'])}` → `{_md(item['handler_module'])}.{_md(item['handler_proc'])}`; владелец: {owner_text}.")
            if "matched_source" in item:
                lines.append(f"  Точный источник из ответа: `{_md(item['matched_source'])}`.")
            else:
                lines.append("  Поле matched_source отсутствует; есть только matches_source: true — точный источник проверяет оператор.")
            lines.append("  Цитата не присоединена: границы процедуры в ответе отсутствуют. Владелец, модуль, процедура и строки требуют ручной проверки.")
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
    for gap in draft["limits"]["source_gaps"]:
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
    lines.append("- Хеши SHA-256 посчитаны только для существующих цитируемых файлов из manifest; вся выгрузка этим не проверяется.")
    lines.append("- Проверка цитаты, хеша и владельца не меняет draft и не подтверждает смысл находки.")
    if status_counts:
        lines.append("- Статусы ссылок: " + ", ".join(f"{key}={value}" for key, value in sorted(status_counts.items())) + ".")
    return "\n".join(lines).rstrip("\n") + "\n"


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    link_checker._create_new_file(path, (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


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


def _read_grep_responses(directory: Path) -> dict[str, Any]:
    paths = sorted(directory.glob("grep_code*.stdio.json"))
    if not paths:
        return _read_saved(directory / GREP_NAME, "grep_code")
    envelopes = [_read_saved(path, "grep_code") for path in paths]
    if len(envelopes) == 1:
        return envelopes[0]
    files: dict[str, list[str]] = {}
    truncated = False
    shown = 0
    for envelope in envelopes:
        result = importer._tool_result(envelope, "grep_code")
        truncated = truncated or result.get("truncated") is True
        shown += int(result.get("shown", 0))
        for path, lines in result.get("files", {}).items():
            files.setdefault(path, []).extend(lines)
    return {"result": {"files": files, "shown": shown, "limit": 100, "truncated": truncated}}


def _manifest(draft: dict[str, Any], export_root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for item in draft["findings"]:
        relative = link_checker._relative_path(item.get("path"))
        source = link_checker._resolve_inside(export_root, relative)
        if relative is None or source is None or relative[0] in files:
            continue
        try:
            files[relative[0]] = hashlib.sha256(source.read_bytes()).hexdigest()
        except OSError:
            continue
    return {"schema": link_checker.MANIFEST_SCHEMA, "schema_version": 1, "snapshot_id": draft["snapshot"]["id"], "scope": "existing_cited_files_only_not_whole_export", "files": dict(sorted(files.items()))}


def _close_process(process: subprocess.Popen[Any] | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _binary_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_live_stdio(binary: Path, export_root: Path, document: str, pattern: str) -> dict[str, Any]:
    """Запустить существующий индексатор в изолированном stdio и сохранить ответы."""
    binary = binary.resolve(strict=False)
    if not binary.is_file():
        raise ReviewCollectionError(f"индекс недоступен: локальный бинарник не найден: {binary}")
    responses: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    log: list[str] = []
    version = subprocess.run([str(binary), "--version"], check=False, capture_output=True, text=True, encoding="utf-8", timeout=15)
    with tempfile.TemporaryDirectory(prefix="passport-review-") as temporary:
        home = Path(temporary)
        mirror = home / "mirror"
        shutil.copytree(export_root, mirror)
        env = dict(os.environ, CODE_INDEX_HOME=str(home), CODE_INDEX_DAEMON_DETACHED="1", NO_COLOR="1")
        config = home / "daemon.toml"
        config.write_text('[daemon]\nhttp_host = "127.0.0.1"\nhttp_port = 0\n[[paths]]\npath = ' + json.dumps(mirror.as_posix(), ensure_ascii=False) + '\nalias = "onec"\nlanguage = "bsl"\n', encoding="utf-8")
        error_path = home / "indexer.err"
        daemon: subprocess.Popen[Any] | None = None
        serve: subprocess.Popen[str] | None = None
        runtime: dict[str, Any] = {}
        ready = False
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with error_path.open("w+b") as error_output:
            try:
                daemon = subprocess.Popen([str(binary), "daemon", "run"], stdin=subprocess.DEVNULL, stdout=error_output, stderr=error_output, env=env)
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline and daemon.poll() is None:
                    try:
                        runtime = json.loads((home / "daemon.json").read_text(encoding="utf-8"))
                        if runtime["pid"] != daemon.pid or runtime["http_host"] != "127.0.0.1":
                            raise ReviewCollectionError("Изолированный демон сообщил чужой pid или адрес.")
                        with opener.open(f"http://127.0.0.1:{runtime['http_port']}/health", timeout=0.5) as health:
                            paths = json.load(health)["paths"]
                        ready = len(paths) == 1 and os.path.samefile(paths[0]["path"], mirror) and paths[0]["status"] == "ready"
                        if ready:
                            break
                    except (OSError, ValueError, KeyError):
                        pass
                    time.sleep(0.1)
                if not ready:
                    error_output.flush()
                    tail = error_path.read_text(encoding="utf-8", errors="replace")[-4000:]
                    raise ReviewCollectionError(f"индекс недоступен: демон не готов, код {daemon.poll()}; {tail}")
                log.append("isolated daemon ready")
                serve = subprocess.Popen([str(binary), "serve", "--config", str(config), "--transport", "stdio"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=error_output, text=True, encoding="utf-8", env=env)
                lines: queue.Queue[str | None] = queue.Queue()
                def reader() -> None:
                    assert serve is not None and serve.stdout is not None
                    for line in serve.stdout:
                        lines.put(line)
                    lines.put(None)
                threading.Thread(target=reader, daemon=True).start()
                def rpc(method: str, params: dict[str, Any] | None, request_id: int | None) -> dict[str, Any] | None:
                    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
                    if params is not None:
                        message["params"] = params
                    if request_id is not None:
                        message["id"] = request_id
                    assert serve is not None and serve.stdin is not None
                    serve.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
                    serve.stdin.flush()
                    if request_id is None:
                        return None
                    wait_until = time.monotonic() + 20
                    while True:
                        try:
                            line = lines.get(timeout=max(0.1, wait_until - time.monotonic()))
                        except queue.Empty as exc:
                            raise ReviewCollectionError(f"stdio не ответил на {method} за 20 секунд.") from exc
                        if line is None:
                            raise ReviewCollectionError(f"stdio закрылся до ответа на {method}.")
                        payload = json.loads(line)
                        if payload.get("id") == request_id:
                            if not isinstance(payload, dict):
                                raise ReviewCollectionError(f"stdio вернул не JSON-объект на {method}.")
                            return payload
                initialized = rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "passport-review-collector", "version": "1"}}, 1)
                assert initialized is not None
                responses["initialize.stdio.json"] = initialized
                if "result" not in initialized:
                    raise ReviewCollectionError(f"initialize не выполнен: {initialized}")
                rpc("notifications/initialized", None, None)
                listed = rpc("tools/list", {}, 2)
                assert listed is not None
                responses["tools-list.stdio.json"] = listed
                try:
                    tool_rows = listed["result"]["tools"]
                    names = {item["name"] for item in tool_rows}
                except (KeyError, TypeError) as exc:
                    raise ReviewCollectionError(f"tools/list не возвращён: {listed}") from exc
                log.append("tools/list: " + ", ".join(sorted(names)))
                def call(name: str, arguments: dict[str, Any], request_id: int, response_name: str | None = None) -> None:
                    reply = rpc("tools/call", {"name": name, "arguments": arguments}, request_id)
                    assert reply is not None
                    responses[response_name or f"{name}.stdio.json"] = reply
                if "get_object_profile" in names:
                    call("get_object_profile", {"repo": "onec", "full_name": document}, 3)
                else:
                    warnings.append("get_object_profile отсутствует в tools/list; индекс недоступен для этого сценария.")
                if "get_event_subscriptions" in names:
                    call("get_event_subscriptions", {"repo": "onec", "source": document, "limit": 50}, 4)
                else:
                    warnings.append("get_event_subscriptions отсутствует в tools/list; подписки не проверены.")
                if "grep_code" in names:
                    grep_tool = next(item for item in tool_rows if item["name"] == "grep_code")
                    supports_path = "path_glob" in grep_tool.get("inputSchema", {}).get("properties", {})
                    requests = plan_grep_requests(
                        responses.get(PROFILE_NAME), responses.get(SUBSCRIPTIONS_NAME), document, pattern
                    )
                    if not supports_path and any("path_glob" in item["arguments"] for item in requests):
                        requests = [{"name": GREP_NAME, "arguments": {"repo": "onec", "regex": pattern, "limit": 100}}]
                        warnings.append("grep_code не поддерживает path_glob; приоритет модулей недоступен, выдача неполна.")
                    for index, request in enumerate(requests, 10):
                        call("grep_code", request["arguments"], index, request["name"])
                        log.append(f"{request['name']}: {request['arguments']}")
                else:
                    warnings.append("grep_code отсутствует в tools/list; код не запрошен.")
            except ReviewCollectionError:
                raise
            except (OSError, subprocess.SubprocessError, UnicodeError, json.JSONDecodeError) as exc:
                raise ReviewCollectionError(f"индекс недоступен во время локального stdio: {exc}") from exc
            finally:
                _close_process(serve)
                if daemon is not None and daemon.poll() is None and ready:
                    try:
                        opener.open(urllib.request.Request(f"http://127.0.0.1:{runtime['http_port']}/stop", data=b"", method="POST"), timeout=2).close()
                        daemon.wait(8)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                _close_process(daemon)
                log.append("owned daemon and stdio stopped")
    return {"responses": responses, "warnings": warnings, "binary_version": (version.stdout or version.stderr).strip(), "binary_sha256": _binary_sha256(binary), "log": log}


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="33_collect_passport_review.py", description="Одна команда: сохранённые или живые локальные MCP → исходные ответы, draft findings, проверка ссылок и Markdown. Без автоматических подтверждений.")
    parser.add_argument("--document", required=True, help="Document.<Имя>")
    parser.add_argument("--export-root", type=Path, required=True, help="Локальная выгрузка; не изменяется")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--saved-responses", type=Path, help="Каталог сохранённых JSON-RPC tools/call")
    source.add_argument("--binary", type=Path, help="Существующий bsl-indexer/code-index для живого локального stdio")
    parser.add_argument("--pattern", default="Движения|Регистры|Выполнить|Вычислить", help="Regex для существующего grep_code в живом режиме")
    parser.add_argument("--binary-origin", default="operator-provided", help="Происхождение бинарника для run.json")
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument("--snapshot-date", required=True)
    parser.add_argument("--output", type=Path, required=True, help="Новый каталог; повторный запуск его не затирает")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    output, export_root = args.output.resolve(strict=False), args.export_root.resolve(strict=False)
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
        mode = "saved-mcp" if args.saved_responses is not None else "live-stdio"
        live_metadata: dict[str, Any] = {}
        gaps: list[dict[str, str]] = []
        if args.saved_responses is not None:
            responses = args.saved_responses
            for source in sorted(responses.glob("*.stdio.json")):
                link_checker._create_new_file(output / "raw" / source.name, source.read_bytes())
        else:
            responses = output / "raw"
            try:
                captured = run_live_stdio(args.binary, export_root, args.document, args.pattern)
            except ReviewCollectionError as exc:
                _write_json(output / "raw" / "live-stdio-error.json", {"tool": "local-stdio", "error": str(exc)})
                gaps.append(_gap("index", str(exc)))
            else:
                for name, envelope in captured["responses"].items():
                    _write_json(output / "raw" / name, envelope)
                for warning in captured["warnings"]:
                    gaps.append(_gap("live stdio", warning))
                live_metadata = {"binary_version": captured["binary_version"], "binary_sha256": captured["binary_sha256"], "binary_origin": args.binary_origin, "pattern": args.pattern, "log": captured["log"]}
        profile: dict[str, Any] | None = None
        grep_code: dict[str, Any] | None = None
        subscriptions: dict[str, Any] | None = None
        if not any(item["what"] == "index" for item in gaps):
            try:
                profile = _read_saved(responses / PROFILE_NAME, "get_object_profile")
                grep_code = _read_grep_responses(responses)
            except ReviewCollectionError as exc:
                gaps.append(_gap("index", str(exc)))
        subscription_path = responses / SUBSCRIPTIONS_NAME
        if subscription_path.is_file():
            try:
                subscriptions = _read_saved(subscription_path, "get_event_subscriptions")
            except ReviewCollectionError as exc:
                gaps.append(_gap("get_event_subscriptions", str(exc)))
        if profile is not None and grep_code is not None:
            draft = build_review_draft(profile, grep_code, subscriptions, args.document, args.snapshot_id, args.snapshot_date)
            draft["limits"]["source_gaps"].extend(gaps)
        else:
            if not any(item["what"] == "get_event_subscriptions" for item in gaps):
                gaps.append(_gap("get_event_subscriptions", "Проверка подписок недоступна вместе с индексом или её ответ отсутствует."))
            gaps.append(_gap("область анализа", "Индекс недоступен; собран только отчёт об ограничении. Это не полный граф и не проверка конфигурации."))
            draft = _empty_draft(args.document, args.snapshot_id, args.snapshot_date, gaps)
        findings_path = output / "findings.json"
        _write_json(findings_path, draft)
        module_map = module_mapper.build_module_map(profile) if profile is not None else {"modules": []}
        module_map_path = output / "module-map.json"
        _write_json(module_map_path, module_map)
        _write_json(output / "citation-files.json", _manifest(draft, export_root))
        link_report = link_checker.check_links(findings_path, export_root, output / "citation-files.json", module_map_path)
        _write_json(output / "link-check.json", link_report)
        _write_text(output / "passport.md", passport_renderer.render_passport(draft))
        _write_text(output / "review.md", render_review(draft, link_report))
        _write_json(output / "run.json", {"schema": "1c-document-passport-review-run", "schema_version": 1, "mode": mode, "document": args.document, "snapshot_id": args.snapshot_id, "snapshot_date": args.snapshot_date, "automatic_confirmations": 0, "whole_export_verified": False, "full_call_graph": False, **live_metadata})
    except (OSError, UnicodeError, json.JSONDecodeError, importer.PassportImportError, link_checker.LinkCheckError, passport_renderer.PassportError, ReviewCollectionError) as exc:
        print(f"Материалы не собраны: {exc}", file=sys.stderr)
        return 1
    print(f"Неподтверждённые материалы сохранены: {args.output}")
    if any(gap.get("what") == "index" for gap in gaps):
        print(f"Индекс недоступен; диагностический отчёт сохранён, код {EXIT_INDEX_UNAVAILABLE}.", file=sys.stderr)
        return EXIT_INDEX_UNAVAILABLE
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
