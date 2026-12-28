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
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import Any

try:
    import passport_procedure_identity as procedure_identity
    import register_declaration_evidence as declaration_evidence
    from export_safety import (
        UnsafeExportPath,
        copy_verified_snapshot,
        is_reparse,
        is_reserved_index_root,
        phase_event,
        read_verified_file,
        safe_existing_path,
        safe_new_path,
        timed_phase,
    )
except ModuleNotFoundError:
    from scripts import passport_procedure_identity as procedure_identity
    from scripts import register_declaration_evidence as declaration_evidence
    from scripts.export_safety import (
        UnsafeExportPath,
        copy_verified_snapshot,
        is_reparse,
        is_reserved_index_root,
        phase_event,
        read_verified_file,
        safe_existing_path,
        safe_new_path,
        timed_phase,
    )

ROOT = Path(__file__).resolve().parents[1]
PROFILE_NAME = "get_object_profile.stdio.json"
GREP_NAME = "grep_code.stdio.json"
SUBSCRIPTIONS_NAME = "get_event_subscriptions.stdio.json"
REQUESTS_NAME = "mcp-requests.json"
REQUESTS_SCHEMA = "1c-passport-mcp-requests"
EXIT_INDEX_UNAVAILABLE = 2
# Match DEFAULT_MAX_CODE_FILE_SIZE_BYTES in code-index-core/src/daemon_core/config.rs.
DEFAULT_MAX_CODE_FILE_SIZE_BYTES = 5 * 1024 * 1024
DEFAULT_DAEMON_TIMEOUT_SECONDS = 60
DEFAULT_RPC_TIMEOUT_SECONDS = 20
MAX_DAEMON_TIMEOUT_SECONDS = 3600
MAX_RPC_TIMEOUT_SECONDS = 600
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
preflight = _load("passport_preflight_for_review", ROOT / "scripts" / "35_export_preflight.py")


def _gap(what: str, note: str) -> dict[str, str]:
    return {"what": what, "note": note}


def _empty_draft(document: str, snapshot_id: str, snapshot_date: str, gaps: list[dict[str, str]]) -> dict[str, Any]:
    """Пустой черновик через существующий импортёр, чтобы сохранить его валидацию."""
    draft = importer.build_draft(
        {"result": {"full_name": document, "modules": []}}, {"result": {"files": {}}}, snapshot_id, snapshot_date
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


def _canonical_document_source(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    source = value.strip()
    if source.lower().startswith("cfg:"):
        source = source[4:]
    source = source.casefold()
    if source.startswith("documentobject."):
        source = "document." + source[len("documentobject.") :]
    return source if re.fullmatch(r"document\.[^\W\d]\w*", source) else None


def _canonical_defined_type_source(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    source = value.strip()
    if source.lower().startswith("cfg:"):
        source = source[4:]
    source = source.casefold()
    return source if re.fullmatch(r"definedtype\.[^\W\d]\w*", source) else None


def _subscription_matches_document(row: dict[str, Any], document: str, *, request_bound: bool = False) -> bool:
    target = _canonical_document_source(document)
    if target is None or row.get("matches_source") is not True:
        return False
    if "requested_source" in row and _canonical_document_source(row["requested_source"]) != target:
        return False
    source, via = row.get("matched_source"), row.get("matched_via")
    if _canonical_document_source(source) == target:
        # The owner-aware Workbench tool returns the concrete member and the
        # DefinedType name separately. A request-bound row is still only a
        # draft; do not confuse a DocumentRef member or an unbound claim with it.
        if via in ("defined_type", "type_set"):
            defined_type = row.get("defined_type")
            return (
                request_bound
                and _canonical_document_source(row.get("requested_source")) == target
                and isinstance(defined_type, str)
                and (
                    re.fullmatch(r"[^\W\d]\w*", defined_type) is not None
                    or _canonical_defined_type_source(defined_type) is not None
                )
            )
        # Literal direct source is self-identifying; preserve historical rows
        # only as drafts, never promote contradictory matched_via/defined_type.
        return ("matched_via" not in row or via == "exact") and row.get("defined_type") is None
    if not request_bound:
        return False
    if not any(key in row for key in ("matched_source", "matched_via", "defined_type")):
        return True  # legacy source-filtered response, only for a bound request
    canonical_type = _canonical_defined_type_source(source)
    return (
        via == "defined_type"
        and canonical_type is not None
        and canonical_type == _canonical_defined_type_source(row.get("defined_type"))
    )


def _request_entry(request: dict[str, Any], raw_response: bytes) -> dict[str, Any]:
    return {"request": request, "response_sha256": hashlib.sha256(raw_response).hexdigest()}


def _request_records(directory: Path) -> dict[str, Any] | None:
    path = directory / REQUESTS_NAME
    if not path.exists():
        return None
    try:
        manifest = link_checker._read_json(path, read_verified_file(path))
        if (
            manifest["schema"] != REQUESTS_SCHEMA
            or type(manifest["schema_version"]) is not int
            or manifest["schema_version"] != 1
            or manifest["origin"] not in ("live-stdio", "synthetic-fixture")
            or not isinstance(manifest["responses"], dict)
        ):
            raise ValueError("неизвестная схема или происхождение")
        profile_files = {p.name for p in directory.glob("get_object_profile*.stdio.json")}
        profile_records = {name for name in manifest["responses"] if name.startswith("get_object_profile")}
        if profile_files != {PROFILE_NAME} or profile_records != {PROFILE_NAME}:
            raise ValueError("ожидается ровно один запрос и ответ get_object_profile")
        return manifest["responses"]
    except (OSError, ValueError, KeyError) as exc:
        raise ReviewCollectionError(f"Некорректный манифест запросов: {exc}") from exc


def _bound_call(name: str, raw: bytes, records: dict[str, Any], tool: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate and parse the very same response buffer. A pair is not a server signature."""
    try:
        entry = records[name]
        request = entry["request"]
        params = request["params"]
        if entry["response_sha256"] != hashlib.sha256(raw).hexdigest():
            raise ValueError("SHA-256 исходного ответа не совпал")
        response = link_checker._read_json(Path(name), raw)
        if (
            request["jsonrpc"] != "2.0"
            or response.get("jsonrpc") != "2.0"
            or type(request["id"]) not in (int, str)
            or type(response.get("id")) is not type(request["id"])
            or response["id"] != request["id"]
            or "error" in response
        ):
            raise ValueError("некорректный ответ JSON-RPC или несовпадение id")
        if request["method"] != "tools/call" or params["name"] != tool or not isinstance(params["arguments"], dict):
            raise ValueError(f"ожидается запрос tools/call {tool}")
        return response, params["arguments"]
    except (KeyError, TypeError, ValueError) as exc:
        raise ReviewCollectionError(f"{name}: некорректная привязка запроса к ответу: {exc}") from exc


def _subscription_binding(records: dict[str, Any] | None, document: str, raw: bytes) -> tuple[str, str]:
    """Return bound/unbound/invalid; no hash implies no provenance for type matches."""
    if records is None:
        return (
            "unbound",
            "Нет сохранённой привязки запроса к ответу подписок; только явный точный источник остаётся черновым.",
        )
    try:
        _, args = _bound_call(SUBSCRIPTIONS_NAME, raw, records, "get_event_subscriptions")
        if (
            args["repo"] != "onec"
            or _canonical_document_source(args["source"]) != _canonical_document_source(document)
            or _canonical_document_source(document) is None
        ):
            raise ValueError("запрос относится к иному репозиторию или документу")
    except (ValueError, KeyError) as exc:
        return "invalid", f"Некорректная привязка ответа подписок: {exc}; связь не создана."
    return "bound", "Ответ связан с сохранённым запросом и его SHA-256; это не доказательство подлинности MCP."


def _normalized_tool_result(payload: dict[str, Any], tool: str) -> dict[str, Any]:
    if "jsonrpc" in payload:
        payload = importer.parse_saved_tool_envelope(payload)
    return importer._tool_result(payload, tool)


def _module_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if value.casefold().startswith("commonmodule."):
        value = value[len("CommonModule.") :]
    return value if re.fullmatch(r"[^\W\d]\w*", value) else None


def _candidate_path(value: object) -> str | None:
    if not isinstance(value, str) or value != value.strip() or any(char in value for char in "*?[]{}:"):
        return None
    relative = link_checker._relative_path(value)
    return relative[0] if relative else None


def _observed_module_paths(manifest_files: list[dict[str, Any]]) -> list[str]:
    """List Module.bsl paths from the already verified manifest, without a second tree walk."""
    return sorted(
        row["path"]
        for row in manifest_files
        if isinstance(row.get("path"), str) and PurePosixPath(row["path"]).name == "Module.bsl"
    )


def _profile_modules(profile: dict[str, Any] | None) -> list[dict[str, Any]]:
    if profile is None:
        return []
    try:
        result = _normalized_tool_result(profile, "get_object_profile")
    except (importer.PassportImportError, json.JSONDecodeError):
        return []
    modules = result.get("modules")
    return [row for row in modules if isinstance(row, dict)] if isinstance(modules, list) else []


def _handler_candidates(module: object, paths: list[str]) -> list[str]:
    name = _module_name(module)
    if name is None:
        return []
    suffixes = [
        ("commonmodules", name.casefold(), "ext", "module.bsl"),
        ("commonmodules", name.casefold(), "module.bsl"),
    ]
    candidates = []
    for path in paths:
        candidate = _candidate_path(path)
        if candidate is None:
            continue
        parts = tuple(part.casefold() for part in candidate.split("/"))
        if any(parts[-len(suffix) :] == suffix for suffix in suffixes) and candidate not in candidates:
            candidates.append(candidate)
    return sorted(candidates)


def _subscription_response_matches(result: dict[str, Any], document: str) -> bool:
    return "requested_source" not in result or (
        _canonical_document_source(document) is not None
        and _canonical_document_source(result["requested_source"]) == _canonical_document_source(document)
    )


def plan_grep_requests(
    profile: dict[str, Any] | None,
    subscriptions: dict[str, Any] | None,
    document: str,
    pattern: str,
    *,
    request_bound: bool = False,
    candidate_paths: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Limit handler glob queries to actual paths; subscription owner is not handler owner."""
    paths: list[str] = []

    def add(path: object) -> None:
        safe = _candidate_path(path)
        if safe is not None and safe not in paths:
            paths.append(safe)

    observed = [row.get("code_path") for row in _profile_modules(profile)]
    for path in observed:
        add(path)
    available = [*paths, *(candidate_paths or [])]
    if subscriptions is not None:
        try:
            result = _normalized_tool_result(subscriptions, "get_event_subscriptions")
        except (importer.PassportImportError, json.JSONDecodeError):
            result = {}
        rows = result.get("subscriptions")
        if isinstance(rows, list) and _subscription_response_matches(result, document):
            for row in rows:
                if isinstance(row, dict) and _subscription_matches_document(row, document, request_bound=request_bound):
                    for path in _handler_candidates(row.get("handler_module"), available):
                        add(path)
    if not paths:
        return [{"name": GREP_NAME, "arguments": {"repo": "onec", "regex": pattern, "limit": 100}}]
    return [
        {
            "name": f"grep_code.target-{index:03d}.stdio.json",
            "arguments": {"repo": "onec", "regex": pattern, "limit": 100, "path_glob": path},
        }
        for index, path in enumerate(paths, 1)
    ]


def _canonical_owner(owner: object) -> str | None:
    if owner == "":
        return ""
    if not isinstance(owner, str):
        return None
    relative = _candidate_path(owner)
    if relative != owner or not owner.startswith("extensions/") or len(owner.split("/")) != 2:
        return None
    if not owner.split("/")[1].strip():
        return None
    return owner


def _subscription_owner_fields(row: dict[str, Any]) -> dict[str, str]:
    owner = _canonical_owner(row.get("owner"))
    if owner is None:
        return {}
    if "extension_name" in row and _canonical_owner(row["extension_name"]) != owner:
        return {}
    return {"owner": "base" if owner == "" else "extension", "extension_name": owner}


def _add_subscription_transition(
    draft: dict[str, Any],
    subscriptions: dict[str, Any] | None,
    document: str,
    *,
    binding: str = "unbound",
    modules: list[dict[str, Any]] | None = None,
    candidate_paths: list[str] | None = None,
) -> None:
    gaps = draft["limits"]["source_gaps"]
    if subscriptions is None:
        gaps.append(
            _gap(
                "get_event_subscriptions",
                "Инструмент get_event_subscriptions недоступен или его сохранённый ответ отсутствует. Это не означает, что подписок нет.",
            )
        )
        return
    try:
        result = _subscription_result(subscriptions)
    except (importer.PassportImportError, ReviewCollectionError) as exc:
        gaps.append(_gap("get_event_subscriptions", f"Проверка подписок недоступна: {exc}"))
        return
    assert result is not None
    if binding == "invalid" or not _subscription_response_matches(result, document):
        gaps.append(
            _gap(
                "get_event_subscriptions",
                "Некорректная привязка запроса или requested_source не соответствует документу; связь не создана.",
            )
        )
        return
    if binding != "bound":
        gaps.append(
            _gap(
                "get_event_subscriptions",
                "Нет сохранённой привязки запроса; только явный точный источник рассматривается как черновик.",
            )
        )
    # Older servers capped the serialized response after computing count,
    # complete and truncated. Check the delivered rows and both layers.
    incomplete = [
        f"{flag}: true"
        for flag in ("truncated", "subscriptions_has_more", "subscriptions_truncated", "response_truncated")
        if result.get(flag) is True or subscriptions.get(flag) is True
    ]
    if result.get("complete") is False:
        incomplete.append("complete: false")
    delivered = len(result["subscriptions"])
    for field in ("count", "total", "subscriptions_total"):
        if field in result and (type(result[field]) is not int or result[field] != delivered):
            incomplete.append(f"{field} не соответствует числу полученных строк ({delivered})")
    if any(not isinstance(row, dict) for row in result["subscriptions"]):
        incomplete.append("есть неразобранные строки")
    if incomplete:
        gaps.append(
            _gap(
                "get_event_subscriptions",
                "Ответ подписок неполон ("
                + ", ".join(incomplete)
                + "). Видимые строки остаются черновыми; полнота не утверждается.",
            )
        )
        gaps.append(_gap("grep_code", "Поиск по обработчикам ограничен видимыми подписками, выдача неполна."))
    if result.get("warnings"):
        gaps.append(
            _gap(
                "get_event_subscriptions", "Предупреждения индексатора о подписках сохранены в raw; полнота требует сверки."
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
    matching_rows = [row for row in rows if _subscription_matches_document(row, document, request_bound=binding == "bound")]
    if len(matching_rows) != len(rows):
        gaps.append(
            _gap(
                "get_event_subscriptions",
                "Часть строк не связана с запросом, имеет иной источник или неподдерживаемый тип сопоставления; полнота не утверждается.",
            )
        )
    if not matching_rows:
        gaps.append(
            _gap(
                "get_event_subscriptions",
                f"В ответе нет строки с точным источником {document}. Связь документ → подписка → обработчик не создана; источник требует ручной проверки.",
            )
        )
        return
    added = 0
    for row in matching_rows:
        name, event = row.get("name"), row.get("event")
        handler_module, handler_proc = row.get("handler_module"), row.get("handler_proc")
        if not all(isinstance(value, str) and value.strip() for value in (name, event, handler_module, handler_proc)):
            gaps.append(
                _gap(
                    "get_event_subscriptions",
                    "У подходящей строки нет полного имени, события или обработчика; переход не достроен.",
                )
            )
            continue
        candidates = _handler_candidates(
            handler_module, [*(candidate_paths or []), *(row.get("code_path") for row in (modules or []))]
        )
        owner_fields = _subscription_owner_fields(row)
        if not owner_fields:
            gaps.append(_gap("get_event_subscriptions", f"Владелец подписки {name} неизвестен; база не подразумевается."))
        candidates_meta = [
            item
            for item in (modules or [])
            if len(candidates) == 1 and _candidate_path(item.get("code_path")) == candidates[0]
        ]
        ambiguous = len(candidates) > 1 or len(candidates_meta) > 1
        if len(candidates) != 1 or ambiguous:
            gaps.append(
                _gap(
                    "get_event_subscriptions",
                    f"Путь обработчика {handler_module}.{handler_proc} не разрешён однозначно; полнота поиска кода не утверждается.",
                )
            )
        added += 1
        transition: dict[str, Any] = {
            "id": f"subscription-{added:03d}",
            "status": "draft",
            "kind": "subscription_handler_candidate",
            "subscription": name.strip(),
            "event": event.strip(),
            "source": document,
            "handler_module": handler_module.strip(),
            "handler_proc": handler_proc.strip(),
            "module": "CommonModule",
            "procedure": handler_proc.strip(),
            "review_note": "Строка соответствует документу по matched_source/matches_source. Ответ не содержит проверяемые путь и границы строк процедуры; цитата не присоединена. Владелец, модуль, процедура и строки требуют ручной проверки.",
            "subscription_owner_scope": "subscription_only",
            "request_binding": "sha256-request-response" if binding == "bound" else "explicit-source-unbound",
            "handler_candidate_paths": candidates,
            "handler_resolution": "ambiguous" if ambiguous else ("candidate" if candidates else "unresolved"),
            **owner_fields,
        }
        if len(candidates_meta) == 1:
            handler_owner = _canonical_owner(candidates_meta[0].get("extension_name"))
            if handler_owner is not None:
                transition["handler_owner"] = handler_owner
        if isinstance(row.get("matched_source"), str):
            transition["matched_source"] = row["matched_source"]
        if isinstance(row.get("matched_via"), str):
            transition["matched_via"] = row["matched_via"]
        if isinstance(row.get("defined_type"), str):
            transition["defined_type"] = row["defined_type"]
        draft["findings"].append(transition)
    if added:
        gaps.append(
            _gap(
                "get_event_subscriptions",
                "В ответе нет проверяемых путей и диапазонов строк обработчиков. Цитаты grep_code не присоединены к переходам только по совпадению пути; нужна ручная проверка владельца, модуля, процедуры и строк.",
            )
        )


def build_review_draft(
    profile: dict[str, Any],
    grep_code: dict[str, Any],
    subscriptions: dict[str, Any] | None,
    document: str,
    snapshot_id: str,
    snapshot_date: str,
    *,
    subscription_binding: str = "unbound",
) -> dict[str, Any]:
    """Разделить объявления, код-кандидаты и ручную сверку, не подтверждая ничего."""
    draft = importer.build_draft(profile, grep_code, snapshot_id, snapshot_date)
    if draft["object"]["full_name"] != document:
        raise ReviewCollectionError(f"Профиль относится к {draft['object']['full_name']}, а оператор задал {document}.")
    declared: dict[str, set[str]] = {}
    for item in draft["findings"]:
        name = item.get("register")
        if item.get("kind") == "register_declaration" and isinstance(name, str):
            declared.setdefault(name.rsplit(".", 1)[1].casefold(), set()).add(name)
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
            for key in ("owner", "extension_name", "module", "path", "line_start", "line_end", "quote"):
                if key in item:
                    dynamic[key] = item[key]
            draft["limits"]["dynamic_calls"].append(dynamic)
            continue
        match = _DIRECT_WRITE.search(quote)
        if match is not None:
            item["kind"] = "direct_write_candidate"
            candidates = declared.get(match.group(1).casefold())
            if candidates and len(candidates) > 1:
                item["kind"] = "manual_review_candidate"
                item["review_note"] = "Короткое имя регистра неоднозначно. Требуется ручная сверка полного имени."
                draft["limits"]["source_gaps"].append(_gap(f"{item['id']}: регистр", item["review_note"]))
                continue
            if candidates:
                item["register"] = next(iter(candidates))
            item["review_note"] = (
                "Текст похож на добавление движения. Это кандидат по grep_code, а не подтверждённая семантика записи."
            )
        else:
            item["kind"] = "manual_review_candidate"
    grep_result = importer._tool_result(grep_code, "grep_code")
    if grep_result.get("complete") is None:
        draft["limits"]["source_gaps"].append(
            _gap("grep_code", "Нет complete: true. Охват модулей не подтверждён, выдача неполна.")
        )
    _add_subscription_transition(
        draft,
        subscriptions,
        document,
        binding=subscription_binding,
        modules=_profile_modules(profile),
        candidate_paths=list(grep_result.get("files", {})),
    )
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
    # A profile interrupted before data_links can leave real-looking grep
    # candidates with no full register target even after XML declarations are
    # restored. Count them as unassigned (not as absent, not as linked).
    # The ambiguous-short-name branch also retains such rows as manual_review.
    unassigned = sum(
        not item.get("register") and _DIRECT_WRITE.search(item.get("quote", "")) is not None
        for item in [*writes, *(row for row in manual if row["kind"] == "manual_review_candidate")]
    )
    gaps = draft["limits"]["source_gaps"]
    search_incomplete = any(
        gap.get("what") == "grep_code"
        and ("truncated: true" in gap.get("note", "") or "выдача неполна" in gap.get("note", ""))
        for gap in gaps
    )
    index_unavailable = any(gap.get("what") == "index" for gap in gaps)
    lines = [
        f"# Материалы для ручной сверки: `{_md(draft['object']['full_name'])}`",
        "",
        "Ни одна находка не подтверждена автоматически; status confirmed не устанавливался. Это не полный граф и не утверждение об отсутствии ненайденного кода.",
        "",
        "## Объявленные регистры",
        "",
    ]
    if unassigned:
        lines.append(
            f"Без однозначной привязки к регистру: {unassigned} строк-кандидатов; требуется ручная сверка полного имени, "
            "ссылки и владельца. Эти строки не учитываются как доказанные записи."
        )
        lines.append("")
    if declarations:
        for declaration in declarations:
            register = declaration["register"]
            count = sum(item.get("register") == register for item in writes)
            if unassigned:
                prefix = "выдача неполна; " if search_incomplete else ""
                state = (
                    f"{prefix}однозначно связанных кандидатов: {count}; оставшиеся непривязанные строки "
                    "требуют ручной сверки, отсутствие кода не утверждается"
                )
            elif search_incomplete:
                state = f"выдача неполна; видимых кандидатов: {count}; код записи требует ручной сверки, отсутствие не утверждается"
            elif count:
                state = f"найдено кандидатов на код записи: {count}; они не подтверждены"
            else:
                state = "код записи в полученной выдаче не найден; это не доказательство его отсутствия"
            lines.append(f"- `{_md(register)}` — объявление состава движений; {state}.")
            if declaration.get("evidence_kind") == declaration_evidence.EVIDENCE_KIND:
                lines.append(_citation_line(declaration))
    else:
        lines.append("- Объявленные регистры в полученном профиле не показаны; индекс мог быть недоступен.")
    lines.extend(["", "## Кандидаты на код записи", ""])
    if writes:
        for item in writes:
            lines.append(_citation_line(item))
            lines.extend(["", "```bsl", *_md(item.get("quote", "")).split("\n"), "```", ""])
    elif index_unavailable:
        lines.extend(
            ["Код записи не проверен: индекс недоступен. Это диагностический отчёт, а не пустой результат поиска.", ""]
        )
    elif search_incomplete:
        lines.extend(["Выдача неполна; код записи не проверен полностью. Отсутствие кода не утверждается.", ""])
    else:
        lines.extend(["Код-кандидатов в полученной выдаче нет. Это не доказательство их отсутствия.", ""])
    lines.extend(["## Переход от подписки к обработчику", ""])
    if any(
        gap.get("what") == "get_event_subscriptions" and gap.get("note", "").startswith("Ответ подписок неполон")
        for gap in gaps
    ):
        lines.append("Ответ подписок неполон: показаны только доступные переходы; отсутствие других подписок не доказано.")
    if subscriptions:
        for item in subscriptions:
            owner = item.get("owner")
            if owner == "base":
                owner_text = "база"
            elif owner == "extension":
                owner_text = f"расширение {_md(item.get('extension_name', ''))}"
            else:
                owner_text = "не указан — ручная сверка"
            lines.append(
                f"- `{_md(item['id'])}` — `{_md(item['subscription'])}`: `{_md(item['source'])}` — `{_md(item['event'])}` → `{_md(item['handler_module'])}.{_md(item['handler_proc'])}`; владелец: {owner_text} (только подписка)."
            )
            if "matched_source" in item:
                lines.append(f"  Точный источник из ответа: `{_md(item['matched_source'])}`.")
            else:
                lines.append(
                    "  Поле matched_source отсутствует; есть только matches_source: true — точный источник проверяет оператор."
                )
            candidates = item.get("handler_candidate_paths", [])
            if candidates:
                lines.append(
                    "  Кандидаты путей обработчика (не доказательство владельца): "
                    + ", ".join(f"`{_md(path)}`" for path in candidates)
                    + "."
                )
            else:
                lines.append("  Путь обработчика не разрешён, полнота поиска не утверждается.")
            lines.append(
                "  Цитата не присоединена: границы процедуры в ответе отсутствуют. Владелец подписки не считается владельцем обработчика; требуется ручная сверка."
            )
    else:
        lines.append("Отдельного перехода нет: инструмент недоступен или ответ не содержит пригодной подписки.")
    lines.extend(["", "## Кандидаты на ручную сверку", ""])
    if manual:
        for item in manual:
            label = "динамический вызов" if item["kind"] == "dynamic_call_candidate" else "кандидат"
            lines.append(_citation_line(item)[:-1] + f"; {label}.")
            if "quote" in item:
                # Display in a fenced block rather than trimming exact source whitespace.
                quote = str(item["quote"])
                fence = "`" * max(3, 1 + max((len(match) for match in re.findall(r"`+", quote)), default=0))
                lines.extend(["", fence + "bsl", quote, fence, ""])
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
    lines.append(
        "- Хеши SHA-256 посчитаны только для существующих цитируемых файлов из manifest; вся выгрузка этим не проверяется."
    )
    lines.append("- Проверка цитаты, хеша и владельца не меняет draft и не подтверждает смысл находки.")
    if status_counts:
        lines.append(
            "- Статусы ссылок: " + ", ".join(f"{key}={value}" for key, value in sorted(status_counts.items())) + "."
        )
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


def _read_saved(
    path: Path, tool: str, records: dict[str, Any] | None = None, expected: dict[str, Any] | None = None
) -> dict[str, Any]:
    try:
        if records is None:
            return importer.read_saved_tool_json(path)
        response, args = _bound_call(path.name, read_verified_file(path), records, tool)
        if args != expected or ("limit" in args and type(args["limit"]) is not int):
            raise ReviewCollectionError(f"{path.name}: аргументы {tool} не соответствуют плану запроса.")
        return importer.parse_saved_tool_envelope(response)
    except (OSError, UnicodeError, json.JSONDecodeError, importer.PassportImportError) as exc:
        raise ReviewCollectionError(
            f"{tool}: индекс недоступен или ответ не читается: {_response_error(path)}; {exc}"
        ) from exc


def _replay_coverage_gaps(plan: list[dict[str, Any]], manifest_files: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Check only exact planned targets against the verified capture, without reopening source files."""
    sizes: dict[str, int | None] = {}
    for request in plan:
        path = _candidate_path(request["arguments"].get("path_glob"))
        if path is not None:
            sizes[path] = None
    if not sizes:
        return []  # A global search gives no evidence that any particular file was targeted.
    for row in manifest_files:
        if row["path"] in sizes:
            sizes[row["path"]] = row["size"]

    gaps = []
    for target, size in sizes.items():
        if size is None:
            gaps.append(_gap("grep_code", f"Модуль {target} отсутствует в проверенном срезе."))
        elif size > DEFAULT_MAX_CODE_FILE_SIZE_BYTES:
            gaps.append(_gap("grep_code", f"Размер модуля {target} ({size} байт) превышает стандартный лимит поиска 5 МиБ."))
    return gaps


def _read_grep_responses(
    directory: Path, records: dict[str, Any] | None = None, plan: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    paths = sorted(directory.glob("grep_code*.stdio.json"))
    expected = {item["name"]: item["arguments"] for item in plan or []}
    if records is not None:
        recorded = {name for name in records if name.startswith("grep_code")}
        for name, entry in records.items():
            try:
                tool = entry["request"]["params"]["name"]
            except (KeyError, TypeError):
                continue  # initialize, tools/list, or an unrelated malformed optional record
            if tool == "grep_code":
                recorded.add(name)
            if tool == "get_object_profile" and name != PROFILE_NAME:
                raise ReviewCollectionError("Лишняя запись get_object_profile в манифесте.")
        if not expected or recorded != expected.keys() or {path.name for path in paths} != expected.keys():
            raise ReviewCollectionError("Набор целей grep_code в плане, манифесте и каталоге ответов не совпал.")
    if not paths:
        paths = [directory / GREP_NAME]
    files: dict[str, list[Any]] = {}
    seen: set[tuple[str, int, str]] = set()
    truncated = False
    complete: bool | None = True
    warnings: list[Any] = []
    for path in paths:
        args = expected.get(path.name)
        payload = _read_saved(path, "grep_code", records, args)
        result = importer._tool_result(payload, "grep_code")
        if args is not None and "limit" in result and (type(result["limit"]) is not int or result["limit"] != args["limit"]):
            raise ReviewCollectionError(f"{path.name}: limit ответа не соответствует запросу grep_code.")
        truncated = truncated or result.get("truncated") is True or payload.get("response_truncated") is True
        if result.get("complete") is False:
            complete = False
        elif result.get("complete") is not True and complete is True:
            complete = None
        for warning in result.get("warnings", []) if isinstance(result.get("warnings"), list) else []:
            if len(warnings) >= 10:
                break
            if warning not in warnings:
                warnings.append(warning)
        raw_files = result.get("files")
        if not isinstance(raw_files, dict):
            raise ReviewCollectionError("grep_code.result.files должен быть объектом.")
        for relative, lines in raw_files.items():
            canonical = _candidate_path(relative) or relative
            if args is not None and "path_glob" in args and canonical != args["path_glob"]:
                raise ReviewCollectionError(f"{path.name}: ответ grep_code содержит путь вне path_glob.")
            if not isinstance(lines, list):
                raise ReviewCollectionError("grep_code.result.files содержит не список строк.")
            for line in lines:
                parsed = re.fullmatch(r"(\d+): (.*)", line) if isinstance(line, str) else None
                if parsed is not None:
                    key = (canonical, int(parsed.group(1)), parsed.group(2))
                    if key in seen:
                        continue
                    seen.add(key)
                files.setdefault(canonical, []).append(line)
    if truncated or warnings:
        complete = False
    return {
        "result": {
            "files": files,
            "shown": sum(len(lines) for lines in files.values()),
            "limit": 100,
            "truncated": truncated,
            "complete": complete,
            "warnings": warnings,
        }
    }


def _match_source_procedures(items: list[dict[str, Any]], result: dict[str, Any], path: str, blob: bytes) -> None:
    """A summary proposes boundaries; the exact BSL bytes independently prove them."""
    meta, functions = result.get("file"), result.get("functions")
    lines = blob.decode("utf-8-sig").splitlines()
    if (
        not isinstance(meta, dict)
        or _candidate_path(meta.get("path")) != path
        or meta.get("language") != "bsl"
        or meta.get("file_size") != len(blob)
        or meta.get("lines_total") != len(lines)
        or result.get("complete") is False
        or result.get("warnings")
        or result.get("functions_truncated")
        or result.get("truncated")
        or not isinstance(functions, list)
        or type(result.get("functions_total")) is not int
        or result["functions_total"] != len(functions)
        or any(
            not isinstance(f, dict)
            or not isinstance(f.get("name"), str)
            or not f["name"].isidentifier()
            or type(f.get("line_start")) is not int
            or type(f.get("line_end")) is not int
            or not 0 < f["line_start"] < f["line_end"] <= len(lines)
            for f in functions
        )
    ):
        return
    proof = procedure_identity.parse_module(blob)
    for item in items:
        start, end = item.get("line_start"), item.get("line_end")
        # grep_code imports one physical source line. Do not upgrade other
        # shapes, or code-looking strings/comments, to an executable location.
        if (
            type(start) is not int
            or type(end) is not int
            or not 0 < start == end <= len(lines)
            or item.get("quote") != lines[start - 1]
        ):
            continue
        actual = proof.procedure_at(start, end)
        if actual is None:
            continue
        hits = [f for f in functions if f["line_start"] <= start <= end <= f["line_end"]]
        if len(hits) != 1:
            continue
        method = hits[0]
        if (method["name"].casefold(), method["line_start"], method["line_end"]) != (
            actual[0].casefold(),
            actual[1],
            actual[2],
        ):
            continue
        candidate = _DIRECT_WRITE.search(lines[start - 1])
        executable = _DIRECT_WRITE.search(proof.code_line(start))
        if candidate and executable and candidate.span() == executable.span() and candidate.group(1) == executable.group(1):
            item["procedure"] = actual[0]


def _attach_bound_procedures(
    draft: dict[str, Any],
    directory: Path,
    export_root: Path,
    manifest_files: list[dict[str, Any]],
    records: dict[str, Any] | None,
) -> None:
    """Both live and replay use the same request-bound response and checked source bytes."""
    items_by_path: dict[str, list[dict[str, Any]]] = {}
    for item in draft["findings"]:
        path = _candidate_path(item.get("path"))
        if path is not None and item.get("kind") == "direct_write_candidate":
            items_by_path.setdefault(path, []).append(item)
    if not items_by_path:
        return
    if records is None:
        draft["limits"]["source_gaps"].append(
            _gap("get_file_summary", "Нет пригодной привязки запросов MCP. Процедуры кандидатов на запись не доказаны.")
        )
        return
    by_path: dict[str, list[str]] = {}
    for name, record in records.items():
        try:
            request = record["request"]
            if request["params"]["name"] != "get_file_summary":
                continue
            path = _candidate_path(request["params"]["arguments"]["path"])
            if path is not None:
                by_path.setdefault(path, []).append(name)
        except (KeyError, TypeError, AttributeError):
            continue
    hashes = {row["path"]: row["sha256"] for row in manifest_files}
    for path, summaries in by_path.items():
        if len(summaries) != 1 or path not in hashes or path not in items_by_path:
            continue
        name = summaries[0]
        try:
            if not re.fullmatch(r"file-summary-\d+\.stdio\.json", name):
                continue
            payload = _read_saved(directory / name, "get_file_summary", records, {"repo": "onec", "path": path})
            result = importer._tool_result(payload, "get_file_summary")
            relative = link_checker._relative_path(path)
            source = link_checker._resolve_inside(export_root, relative)
            if source is None:
                continue
            blob = read_verified_file(source)
            if hashlib.sha256(blob).hexdigest() == hashes[path]:
                _match_source_procedures(items_by_path[path], result, path, blob)
        except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError, UnsafeExportPath):
            continue
    for path, items in items_by_path.items():
        if any("procedure" not in item for item in items):
            draft["limits"]["source_gaps"].append(
                _gap(
                    "get_file_summary",
                    f"{path}: привязка имени и границ процедуры к исходному BSL не доказана для части кандидатов; требуется ручная сверка.",
                )
            )


def _manifest(
    draft: dict[str, Any], export_root: Path, manifest_files: list[dict[str, Any]] | None = None
) -> dict[str, str]:
    files: dict[str, str] = {}
    snapshot_hashes = {row["path"]: row["sha256"] for row in manifest_files} if manifest_files is not None else None
    for item in draft["findings"]:
        relative = link_checker._relative_path(item.get("path"))
        source = link_checker._resolve_inside(export_root, relative)
        if relative is None or source is None or relative[0] in files:
            continue
        if snapshot_hashes is not None:
            if relative[0] in snapshot_hashes:
                files[relative[0]] = snapshot_hashes[relative[0]]
            continue
        try:
            files[relative[0]] = hashlib.sha256(read_verified_file(source)).hexdigest()
        except (OSError, UnsafeExportPath):
            continue
    return {
        "schema": link_checker.MANIFEST_SCHEMA,
        "schema_version": 1,
        "snapshot_id": draft["snapshot"]["id"],
        "scope": "existing_cited_files_only_not_whole_export",
        "files": dict(sorted(files.items())),
    }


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


def _validate_live_timeouts(daemon_timeout_seconds: int, rpc_timeout_seconds: int) -> None:
    for name, value, maximum in (
        ("daemon-timeout-seconds", daemon_timeout_seconds, MAX_DAEMON_TIMEOUT_SECONDS),
        ("rpc-timeout-seconds", rpc_timeout_seconds, MAX_RPC_TIMEOUT_SECONDS),
    ):
        if type(value) is not int or not 1 <= value <= maximum:
            raise ReviewCollectionError(f"--{name}: требуется целое число секунд от 1 до {maximum}.")


def _progress(stage: str, log: list[str], started: float | None = None) -> float:
    """Record live stage timings, without copying paths or request contents."""
    now = time.monotonic()
    message = f"{stage}: started" if started is None else f"{stage}: completed in {now - started:.3f}s"
    if started is None:
        phase_event(stage, "start")
    else:
        phase_event(stage, "complete", elapsed_ns=int((now - started) * 1e9))
    log.append(message)
    print(f"live-stdio {message}", file=sys.stderr, flush=True)
    return now


@contextmanager
def _temporary_home(log: list[str], owned_processes: list[subprocess.Popen[Any]]) -> Iterator[Path]:
    """Clean only the private directory allocated by this invocation.

    Keep the ordinary spelling for the indexer, but remove with the checked
    filesystem spelling (extended-length on Windows). stdlib rmtree on our
    supported Python >= 3.10 does not follow directory symlinks or junctions.
    No independent TemporaryDirectory finalizer may retry an unsafe deletion.
    """
    home = Path(tempfile.mkdtemp(prefix="passport-review-"))
    identity: tuple[int, int] | None = None
    original_error = False
    try:
        initial = safe_existing_path(home).lstat()
        if is_reparse(initial) or not stat.S_ISDIR(initial.st_mode) or not initial.st_ino:
            raise ReviewCollectionError("Не подтверждена идентичность созданного временного каталога.")
        identity = (initial.st_dev, initial.st_ino)
        yield home
    except BaseException:
        original_error = True
        raise
    finally:
        try:
            if identity is None:
                raise ReviewCollectionError("Не подтверждена идентичность временного каталога.")
            if any(process.poll() is None for process in owned_processes):
                raise ReviewCollectionError("Собственный процесс ещё не завершён; удаление запрещено.")
            checked = safe_existing_path(home)
            current = checked.lstat()
            if is_reparse(current) or not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != identity:
                raise ReviewCollectionError("Временный каталог был заменён; удаление запрещено.")
            shutil.rmtree(checked)
            try:
                checked.lstat()
            except FileNotFoundError:
                pass
            else:
                raise ReviewCollectionError("Временный каталог остался после удаления.")
        except Exception as exc:
            # Never let a secondary cleanup failure replace the analysis
            # exception. The private basename identifies the possible leak
            # without emitting the export path or copying file contents.
            if isinstance(exc, (ReviewCollectionError, UnsafeExportPath)):
                reason = str(exc)
            elif isinstance(exc, OSError):
                reason = f"{type(exc).__name__}, errno={exc.errno}, winerror={getattr(exc, 'winerror', None)}"
            else:
                reason = type(exc).__name__
            message = f"Очистка временного каталога {home.name} не завершена: {reason}"
            log.append(message)
            # If stderr is closed, the shared live log still has the diagnostic.
            with suppress(OSError):
                print(f"live-stdio {message}", file=sys.stderr, flush=True)
            if not original_error:
                raise ReviewCollectionError(message) from exc


@timed_phase
def run_live_stdio(
    binary: Path,
    export_root: Path,
    document: str,
    pattern: str,
    *,
    manifest_files: list[dict[str, Any]] | None = None,
    daemon_timeout_seconds: int = DEFAULT_DAEMON_TIMEOUT_SECONDS,
    rpc_timeout_seconds: int = DEFAULT_RPC_TIMEOUT_SECONDS,
    progress_log: list[str] | None = None,
) -> dict[str, Any]:
    """Запустить существующий индексатор в изолированном stdio и сохранить ответы."""
    _validate_live_timeouts(daemon_timeout_seconds, rpc_timeout_seconds)
    phase_event("live", "limits", daemon_seconds=daemon_timeout_seconds, rpc_seconds=rpc_timeout_seconds)
    binary = binary.resolve(strict=False)
    if not binary.is_file():
        raise ReviewCollectionError(f"индекс недоступен: локальный бинарник не найден: {binary}")
    responses: dict[str, dict[str, Any]] = {}
    raw_responses: dict[str, bytes] = {}
    request_records: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    log = progress_log if progress_log is not None else []
    owned_processes: list[subprocess.Popen[Any]] = []
    with _temporary_home(log, owned_processes) as home:
        mirror = home / "mirror"
        try:
            if manifest_files is None:
                scan_started = _progress("snapshot-before-copy", log)
                manifest_files, issues = preflight.scan_snapshot(export_root)
                _progress("snapshot-before-copy", log, scan_started)
                if issues:
                    raise ReviewCollectionError(
                        "Выгрузка содержит недоступные или небезопасные файлы; индекс не запускался."
                    )
            mirror_started = _progress("mirror-copy", log)
            copy_verified_snapshot(export_root, mirror, manifest_files)
            _progress("mirror-copy", log, mirror_started)
            scan_started = _progress("snapshot-after-copy", log)
            current, issues = preflight.scan_snapshot(export_root)
            _progress("snapshot-after-copy", log, scan_started)
            if issues or current != manifest_files:
                raise ReviewCollectionError("Выгрузка изменилась при копировании; индекс не запускался.")
            # Also inspect the actual fresh mirror, including exploratory runs.
            with os.scandir(safe_existing_path(mirror)) as entries:
                if any(is_reserved_index_root(entry.name) for entry in entries):
                    raise ReviewCollectionError("В зеркале уже есть .code-index; индекс не запускался.")
        except (OSError, UnsafeExportPath) as exc:
            raise ReviewCollectionError("Безопасное зеркало выгрузки создать не удалось; индекс не запускался.") from exc
        try:
            version = subprocess.run(
                [str(binary), "--version"], check=False, capture_output=True, text=True, encoding="utf-8", timeout=15
            )
        except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
            raise ReviewCollectionError("индекс недоступен: проверка версии бинарника не выполнена.") from exc
        env = dict(os.environ, CODE_INDEX_HOME=str(home), CODE_INDEX_DAEMON_DETACHED="1", NO_COLOR="1")
        config = home / "daemon.toml"
        config.write_text(
            '[daemon]\nhttp_host = "127.0.0.1"\nhttp_port = 0\n[[paths]]\npath = '
            + json.dumps(mirror.as_posix(), ensure_ascii=False)
            + '\nalias = "onec"\nlanguage = "bsl"\n',
            encoding="utf-8",
        )
        error_path = home / "indexer.err"
        daemon: subprocess.Popen[Any] | None = None
        serve: subprocess.Popen[bytes] | None = None
        runtime: dict[str, Any] = {}
        ready = False
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with error_path.open("w+b") as error_output:
            try:
                daemon = subprocess.Popen(
                    [str(binary), "daemon", "run"],
                    stdin=subprocess.DEVNULL,
                    stdout=error_output,
                    stderr=error_output,
                    env=env,
                )
                owned_processes.append(daemon)
                daemon_started = _progress("daemon-ready", log)
                deadline = daemon_started + daemon_timeout_seconds
                while time.monotonic() < deadline and daemon.poll() is None:
                    try:
                        runtime = json.loads((home / "daemon.json").read_text(encoding="utf-8"))
                        if runtime["pid"] != daemon.pid or runtime["http_host"] != "127.0.0.1":
                            raise ReviewCollectionError("Изолированный демон сообщил чужой pid или адрес.")
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        with opener.open(
                            f"http://127.0.0.1:{runtime['http_port']}/health", timeout=min(0.5, remaining)
                        ) as health:
                            paths = json.load(health)["paths"]
                        ready = (
                            len(paths) == 1
                            and os.path.samefile(paths[0]["path"], mirror)
                            and paths[0]["status"] == "ready"
                            and time.monotonic() < deadline
                        )
                        if ready:
                            break
                    except ReviewCollectionError:
                        raise
                    except (OSError, ValueError, KeyError):
                        # Daemon may still be starting; retry within the bounded health deadline.
                        pass
                    remaining = deadline - time.monotonic()
                    if remaining > 0:
                        time.sleep(min(0.1, remaining))
                if not ready:
                    phase_event("daemon-ready", "not_ready", elapsed_ns=int((time.monotonic() - daemon_started) * 1e9))
                    error_output.flush()
                    tail = error_path.read_text(encoding="utf-8", errors="replace")[-4000:]
                    raise ReviewCollectionError(
                        f"индекс недоступен: демон не готов (лимит {daemon_timeout_seconds} секунд), "
                        f"код {daemon.poll()}; {tail}"
                    )
                _progress("daemon-ready", log, daemon_started)
                log.append("isolated daemon ready")
                serve = subprocess.Popen(
                    [str(binary), "serve", "--config", str(config), "--transport", "stdio"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=error_output,
                    env=env,
                )
                owned_processes.append(serve)
                lines: queue.Queue[bytes | None] = queue.Queue()

                def reader() -> None:
                    assert serve is not None and serve.stdout is not None
                    for line in serve.stdout:
                        lines.put(line)
                    lines.put(None)

                threading.Thread(target=reader, daemon=True).start()

                def rpc(
                    method: str, params: dict[str, Any] | None, request_id: int | None, response_name: str | None = None
                ) -> dict[str, Any] | None:
                    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
                    if params is not None:
                        message["params"] = params
                    if request_id is not None:
                        message["id"] = request_id
                    assert serve is not None and serve.stdin is not None
                    serve.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
                    serve.stdin.flush()
                    if request_id is None:
                        return None
                    rpc_started = _progress(f"rpc-{method}", log)
                    wait_until = rpc_started + rpc_timeout_seconds

                    def timeout_error() -> ReviewCollectionError:
                        phase_event(f"rpc-{method}", "timeout", elapsed_ns=int((time.monotonic() - rpc_started) * 1e9))
                        return ReviewCollectionError(f"stdio не ответил на {method} за {rpc_timeout_seconds} секунд.")

                    while True:
                        remaining = wait_until - time.monotonic()
                        if remaining <= 0:
                            raise timeout_error()
                        try:
                            line = lines.get(timeout=remaining)
                        except queue.Empty as exc:
                            raise timeout_error() from exc
                        # Unrelated responses/notifications cannot reset the deadline
                        # or keep a queue non-empty past the budget.
                        if time.monotonic() >= wait_until:
                            raise timeout_error()
                        if line is None:
                            raise ReviewCollectionError(f"stdio закрылся до ответа на {method}.")
                        payload = json.loads(line)
                        if not isinstance(payload, dict):
                            raise ReviewCollectionError(f"stdio вернул не JSON-объект на {method}.")
                        if type(payload.get("id")) is int and payload["id"] == request_id:
                            if response_name is None:
                                raise ReviewCollectionError("Для ответа MCP не определён путь сохранения.")
                            raw_responses[response_name] = line
                            request_records[response_name] = _request_entry(message, line)
                            _progress(f"rpc-{method}", log, rpc_started)
                            return payload

                initialized = rpc(
                    "initialize",
                    {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "passport-review-collector", "version": "1"},
                    },
                    1,
                    "initialize.stdio.json",
                )
                assert initialized is not None
                responses["initialize.stdio.json"] = initialized
                if "result" not in initialized:
                    raise ReviewCollectionError(f"initialize не выполнен: {initialized}")
                rpc("notifications/initialized", None, None)
                listed = rpc("tools/list", {}, 2, "tools-list.stdio.json")
                assert listed is not None
                responses["tools-list.stdio.json"] = listed
                try:
                    tool_rows = listed["result"]["tools"]
                    names = {item["name"] for item in tool_rows}
                except (KeyError, TypeError) as exc:
                    raise ReviewCollectionError(f"tools/list не возвращён: {listed}") from exc
                log.append("tools/list: " + ", ".join(sorted(names)))

                def call(name: str, arguments: dict[str, Any], request_id: int, response_name: str | None = None) -> None:
                    filename = response_name or f"{name}.stdio.json"
                    reply = rpc("tools/call", {"name": name, "arguments": arguments}, request_id, filename)
                    assert reply is not None
                    responses[filename] = reply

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
                    # Paths observed in this isolated mirror, not guessed from
                    # the subscription owner. Safe mirror copy is a separate gate.
                    observed = _observed_module_paths(manifest_files)
                    requests = plan_grep_requests(
                        responses.get(PROFILE_NAME),
                        responses.get(SUBSCRIPTIONS_NAME),
                        document,
                        pattern,
                        request_bound=SUBSCRIPTIONS_NAME in request_records,
                        candidate_paths=observed,
                    )
                    if not supports_path and any("path_glob" in item["arguments"] for item in requests):
                        requests = [{"name": GREP_NAME, "arguments": {"repo": "onec", "regex": pattern, "limit": 100}}]
                        warnings.append("grep_code не поддерживает path_glob; приоритет модулей недоступен, выдача неполна.")
                    for index, request in enumerate(requests, 10):
                        call("grep_code", request["arguments"], index, request["name"])
                        log.append(f"{request['name']}: {request['arguments']}")
                    if "get_file_summary" in names:
                        paths = set()
                        for request in requests:
                            try:
                                result = _normalized_tool_result(responses[request["name"]], "grep_code")
                                for path, matches in result.get("files", {}).items():
                                    if (
                                        _candidate_path(path)
                                        and isinstance(matches, list)
                                        and any(isinstance(line, str) and _DIRECT_WRITE.search(line) for line in matches)
                                    ):
                                        paths.add(_candidate_path(path))
                            except (importer.PassportImportError, ValueError, KeyError, TypeError, AttributeError):
                                continue
                        for index, path in enumerate(sorted(paths)[:50], 1000):
                            call(
                                "get_file_summary", {"repo": "onec", "path": path}, index, f"file-summary-{index}.stdio.json"
                            )
                        if len(paths) > 50:
                            warnings.append("Карты процедур ограничены 50 модулями; остальные требуют ручной сверки.")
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
                        opener.open(
                            urllib.request.Request(f"http://127.0.0.1:{runtime['http_port']}/stop", data=b"", method="POST"),
                            timeout=2,
                        ).close()
                        daemon.wait(8)
                    except (OSError, subprocess.TimeoutExpired):
                        # Fall back to explicit termination of the owned process below.
                        pass
                _close_process(daemon)
                log.append("owned daemon and stdio stopped")
    return {
        "responses": responses,
        "raw_responses": raw_responses,
        "request_records": request_records,
        "warnings": warnings,
        "binary_version": (version.stdout or version.stderr).strip(),
        "binary_sha256": _binary_sha256(binary),
        "log": log,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="33_collect_passport_review.py",
        description="Одна команда: сохранённые или живые локальные MCP -> исходные ответы, draft findings, проверка ссылок и Markdown. Без автоматических подтверждений.",
    )
    parser.add_argument("--document", required=True, help="Document.<Имя>")
    parser.add_argument("--export-root", type=Path, required=True, help="Локальная выгрузка; не изменяется")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--saved-responses", type=Path, help="Каталог сохранённых JSON-RPC tools/call")
    source.add_argument("--binary", type=Path, help="Существующий bsl-indexer/code-index для живого локального stdio")
    parser.add_argument(
        "--pattern",
        default="(?i:Движения|Регистры|Выполнить|Вычислить)",
        help="Regex для grep_code и проверки сохранённых запросов при replay",
    )
    parser.add_argument("--binary-origin", default="operator-provided", help="Происхождение бинарника для run.json")
    parser.add_argument(
        "--preflight",
        type=Path,
        help="Квалифицированный capture-отчёт; повторно сверяется перед анализом. Без него режим разведочный.",
    )
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument("--snapshot-date", required=True)
    parser.add_argument("--output", type=Path, required=True, help="Новый каталог; повторный запуск его не затирает")
    parser.add_argument(
        "--daemon-timeout-seconds",
        type=int,
        help=f"Ожидание готовности демона в живом режиме (по умолчанию {DEFAULT_DAEMON_TIMEOUT_SECONDS})",
    )
    parser.add_argument(
        "--rpc-timeout-seconds",
        type=int,
        help=f"Ожидание каждого ответа MCP в живом режиме (по умолчанию {DEFAULT_RPC_TIMEOUT_SECONDS})",
    )
    args = parser.parse_args(argv)
    if args.saved_responses is not None and (
        args.daemon_timeout_seconds is not None or args.rpc_timeout_seconds is not None
    ):
        parser.error("Таймауты поддерживаются только в живом режиме --binary.")
    if args.daemon_timeout_seconds is None:
        args.daemon_timeout_seconds = DEFAULT_DAEMON_TIMEOUT_SECONDS
    if args.rpc_timeout_seconds is None:
        args.rpc_timeout_seconds = DEFAULT_RPC_TIMEOUT_SECONDS
    try:
        _validate_live_timeouts(args.daemon_timeout_seconds, args.rpc_timeout_seconds)
    except ReviewCollectionError as exc:
        parser.error(str(exc))
    return args


@timed_phase
def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        output = safe_new_path(args.output)
        export_root = safe_existing_path(args.export_root)
    except (OSError, UnsafeExportPath):
        print("Отказ: небезопасный или недоступный путь.", file=sys.stderr)
        return 1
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
        manifest_files: list[dict[str, Any]] | None = None
        preflight_status = "exploratory_unqualified"
        snapshot_manifest_digest = None
        capture_sha256 = None
        live_log: list[str] = []
        if args.preflight is not None:
            scan_started = _progress("snapshot-preflight", live_log) if args.binary is not None else None
            capture_sha256 = hashlib.sha256(read_verified_file(args.preflight)).hexdigest()
            checked = preflight.verify(export_root, safe_existing_path(args.preflight))
            if scan_started is not None:
                _progress("snapshot-preflight", live_log, scan_started)
            if checked.get("status") != "unchanged" or checked.get("completeness_confirmed") is not True:
                raise ReviewCollectionError("Квалифицированный срез не подтверждён: анализ остановлен.")
            manifest_files = checked["current_manifest"]["files"]
            snapshot_manifest_digest = checked["current_manifest_sha256"]
            preflight_status = "verified_against_operator_declaration"
        elif args.binary is not None:
            scan_started = _progress("snapshot-before-copy", live_log)
            manifest_files, issues = preflight.scan_snapshot(export_root)
            _progress("snapshot-before-copy", live_log, scan_started)
            if issues:
                raise ReviewCollectionError("Выгрузка содержит недоступные или небезопасные файлы; индекс не запускался.")
        source_directory = safe_existing_path(args.saved_responses) if args.saved_responses is not None else None
        if source_directory is not None and not source_directory.is_dir():
            raise ReviewCollectionError("--saved-responses должен указывать на существующий каталог.")
        output.mkdir(parents=True, exist_ok=False)
        mode = "saved-mcp" if source_directory is not None else "live-stdio"
        live_metadata: dict[str, Any] = {}
        captured: dict[str, Any] | None = None
        gaps: list[dict[str, str]] = []
        if source_directory is not None:
            responses = output / "raw"
            for source in sorted(source_directory.glob("*.stdio.json")):
                link_checker._create_new_file(responses / source.name, read_verified_file(source))
            request_manifest = source_directory / REQUESTS_NAME
            if os.path.lexists(request_manifest):
                link_checker._create_new_file(responses / REQUESTS_NAME, read_verified_file(request_manifest))
        else:
            responses = output / "raw"
            live_metadata = {
                "live_limits_seconds": {
                    "daemon_ready": args.daemon_timeout_seconds,
                    "rpc_response": args.rpc_timeout_seconds,
                },
                "log": live_log,
            }
            try:
                captured = run_live_stdio(
                    args.binary,
                    export_root,
                    args.document,
                    args.pattern,
                    manifest_files=manifest_files,
                    daemon_timeout_seconds=args.daemon_timeout_seconds,
                    rpc_timeout_seconds=args.rpc_timeout_seconds,
                    progress_log=live_log,
                )
            except ReviewCollectionError as exc:
                _write_json(output / "raw" / "live-stdio-error.json", {"tool": "local-stdio", "error": str(exc)})
                # The raw diagnostic is retained verbatim; the passport contract
                # requires a single-line note even if the daemon emits a trace.
                gaps.append(_gap("index", " ".join(str(exc).splitlines())))
            else:
                for name, raw_response in captured["raw_responses"].items():
                    link_checker._create_new_file(responses / name, raw_response)
                _write_json(
                    responses / REQUESTS_NAME,
                    {
                        "schema": REQUESTS_SCHEMA,
                        "schema_version": 1,
                        "origin": "live-stdio",
                        "responses": captured["request_records"],
                    },
                )
                for warning in captured["warnings"]:
                    gaps.append(_gap("live stdio", warning))
                if captured["log"] is not live_log:
                    live_log.extend(captured["log"])
                live_metadata.update(
                    {
                        "binary_version": captured["binary_version"],
                        "binary_sha256": captured["binary_sha256"],
                        "binary_origin": args.binary_origin,
                        "pattern": args.pattern,
                    }
                )
        profile: dict[str, Any] | None = None
        grep_code: dict[str, Any] | None = None
        subscriptions: dict[str, Any] | None = None
        subscription_binding = "unbound"
        search_binding = "unbound"
        records = None
        plan: list[dict[str, Any]] = []
        if not any(item["what"] == "index" for item in gaps):
            try:
                records = _request_records(responses)
                if records is None:
                    gaps.append(
                        _gap(
                            "grep_code",
                            "get_object_profile и grep_code: unbound. Область поиска не доказана без mcp-requests.json, выдача неполна.",
                        )
                    )
                profile = _read_saved(
                    responses / PROFILE_NAME, "get_object_profile", records, {"repo": "onec", "full_name": args.document}
                )
                profile_result = importer._tool_result(profile, "get_object_profile")
                importer.require_found_if_reported(profile_result)
                if records is not None and profile_result.get("full_name") != args.document:
                    raise ReviewCollectionError("Ответ get_object_profile относится к иному документу.")
                subscription_path = responses / SUBSCRIPTIONS_NAME
                if subscription_path.is_file():
                    try:
                        raw_subscription = read_verified_file(subscription_path)
                        subscriptions = importer.parse_saved_tool_envelope(json.loads(raw_subscription))
                        subscription_binding, binding_note = _subscription_binding(records, args.document, raw_subscription)
                        gaps.append(_gap("get_event_subscriptions", binding_note))
                    except (OSError, ValueError, AttributeError) as exc:
                        gaps.append(_gap("get_event_subscriptions", f"Ответ подписок недоступен: {exc}"))
                if records is not None:
                    observed = manifest_files
                    if observed is None and subscription_binding == "bound":
                        # Exploratory replay also needs actual handler paths. This scan does not qualify a capture.
                        observed, issues = preflight.scan_snapshot(export_root)
                        if issues:
                            raise ReviewCollectionError("Не удалось проверить область поиска обработчиков в выгрузке.")
                    plan = plan_grep_requests(
                        profile,
                        subscriptions if subscription_binding == "bound" else None,
                        args.document,
                        args.pattern,
                        request_bound=subscription_binding == "bound",
                        candidate_paths=_observed_module_paths(observed or []),
                    )
                grep_code = _read_grep_responses(responses, records, plan)
                if records is not None:
                    search_binding = "bound"
                    if args.saved_responses is not None and manifest_files is not None:
                        coverage_gaps = _replay_coverage_gaps(plan, manifest_files)
                        if coverage_gaps:
                            # Downgrade only the aggregate. Keep the bound responses and all available hits.
                            grep_code["result"]["complete"] = False
                            gaps.extend(coverage_gaps)
            except ReviewCollectionError as exc:
                profile = None
                detail = " ".join(str(exc).splitlines())
                if (responses / REQUESTS_NAME).exists():
                    search_binding = "invalid"
                    detail = f"{REQUESTS_NAME}: отказ в привязке get_object_profile и grep_code. {detail}"
                    print(detail, file=sys.stderr)
                gaps.append(_gap("index", detail))
        if profile is not None and grep_code is not None:
            draft = build_review_draft(
                profile,
                grep_code,
                subscriptions,
                args.document,
                args.snapshot_id,
                args.snapshot_date,
                subscription_binding=subscription_binding,
            )
            draft["limits"]["source_gaps"].extend(gaps)
            if manifest_files is not None:
                _attach_bound_procedures(draft, responses, export_root, manifest_files, records)
        else:
            if not any(item["what"] == "get_event_subscriptions" for item in gaps):
                gaps.append(
                    _gap(
                        "get_event_subscriptions", "Проверка подписок недоступна вместе с индексом или её ответ отсутствует."
                    )
                )
            gaps.append(
                _gap(
                    "область анализа",
                    "Индекс недоступен; собран только отчёт об ограничении. Это не полный граф и не проверка конфигурации.",
                )
            )
            draft = _empty_draft(args.document, args.snapshot_id, args.snapshot_date, gaps)
        if preflight_status == "exploratory_unqualified":
            draft["limits"]["source_gaps"].append(
                _gap(
                    "входной контроль",
                    "Разведочный прогон: квалифицированный capture не передан, комплектность выгрузки не подтверждена.",
                )
            )
        if manifest_files is not None:
            scan_started = _progress("snapshot-after-analysis", live_log) if args.binary is not None else None
            current_files, scan_issues = preflight.scan_snapshot(export_root)
            if scan_started is not None:
                _progress("snapshot-after-analysis", live_log, scan_started)
            if scan_issues or current_files != manifest_files:
                raise ReviewCollectionError("Выгрузка изменилась во время анализа; findings и паспорт не сформированы.")
        if args.preflight is not None and profile is not None and grep_code is not None:
            capture_bytes = read_verified_file(args.preflight)
            if hashlib.sha256(capture_bytes).hexdigest() != capture_sha256:
                raise ReviewCollectionError("Предварительно проверенный capture изменился во время анализа.")
            try:
                metadata = declaration_evidence.evidence_for_document(
                    export_root, draft["object"]["full_name"], json.loads(capture_bytes)
                )
            except declaration_evidence.DocumentAbsentError as exc:
                raise ReviewCollectionError(str(exc)) from exc
            except (declaration_evidence.DeclarationEvidenceError, UnsafeExportPath) as exc:
                draft["limits"]["source_gaps"].append(_gap("XML RegisterRecords", str(exc)))
            else:
                declaration_evidence.attach(draft, metadata)
        findings_path = output / "findings.json"
        _write_json(findings_path, draft)
        module_map = module_mapper.build_module_map(profile) if profile is not None else {"modules": []}
        module_map_path = output / "module-map.json"
        _write_json(module_map_path, module_map)
        _write_json(output / "citation-files.json", _manifest(draft, export_root, manifest_files))
        link_started = _progress("link-check", live_log) if args.binary is not None else None
        link_report = link_checker.check_links(
            findings_path, export_root, output / "citation-files.json", module_map_path, preflight_path=args.preflight
        )
        if link_started is not None:
            _progress("link-check", live_log, link_started)
        if args.preflight is not None and (
            link_report["evidence_binding"]["preflight_sha256"] != capture_sha256
            or link_report["evidence_binding"]["snapshot_manifest_sha256"] != snapshot_manifest_digest
        ):
            raise ReviewCollectionError("Предварительно проверенный capture изменился во время анализа.")
        _write_json(output / "link-check.json", link_report)
        _write_text(output / "passport.md", passport_renderer.render_passport(draft))
        _write_text(output / "review.md", render_review(draft, link_report))
        _write_json(
            output / "run.json",
            {
                "schema": "1c-document-passport-review-run",
                "schema_version": 1,
                "mode": mode,
                "document": args.document,
                "snapshot_id": args.snapshot_id,
                "snapshot_date": args.snapshot_date,
                "automatic_confirmations": 0,
                "whole_export_verified": False,
                "preflight_status": preflight_status,
                "snapshot_manifest_sha256": snapshot_manifest_digest,
                "full_call_graph": False,
                "subscription_request_binding": subscription_binding,
                "profile_request_binding": search_binding,
                "grep_request_binding": search_binding,
                **live_metadata,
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
        UnsafeExportPath,
        preflight.PreflightError,
    ) as exc:
        print(f"Материалы не собраны: {exc}", file=sys.stderr)
        return 1
    print(f"Неподтверждённые материалы сохранены: {args.output}")
    if any(gap.get("what") == "index" for gap in gaps):
        print(f"Индекс недоступен; диагностический отчёт сохранён, код {EXIT_INDEX_UNAVAILABLE}.", file=sys.stderr)
        return EXIT_INDEX_UNAVAILABLE
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
