# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Применить журнал экспертных решений к паспорту документа.

Команда читает исходные findings.json и link-check.json, строго проверяет
журнал решений и его SHA-256 привязки к точным байтам. Затем существующий
31_check_passport_links.py повторно проверяет цитаты по локальной выгрузке,
согласованному манифесту и карте модулей. Существующий рендерер
29_render_document_passport.py собирает итоговый Markdown и отдельный журнал
применения. Исходные файлы не переписываются.

Без полной повторной проверки команда создаёт явный ЧЕРНОВИК и возвращает код
2. Код 0 означает успешную техническую проверку текущих accepted, даже если
таких решений нет; отсутствие принятых находок явно отражено в обоих выходах.
Сеть, LLM, живая 1С и MCP не используются.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

try:  # direct CLI invocation
    from export_safety import UnsafeExportPath, read_verified_file, safe_existing_path, safe_new_path, timed_phase
except ModuleNotFoundError:  # importlib-based tests from repository root
    from scripts.export_safety import (  # type: ignore[no-redef]
        UnsafeExportPath,
        read_verified_file,
        safe_existing_path,
        safe_new_path,
        timed_phase,
    )

SCRIPT_DIR = Path(__file__).resolve().parent
_RENDER_PATH = SCRIPT_DIR / "29_render_document_passport.py"
_LINKS_PATH = SCRIPT_DIR / "31_check_passport_links.py"


def _load_script(module_name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Не удалось загрузить существующий помощник: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


renderer = _load_script("_operator_passport_render", _RENDER_PATH)
link_checker = _load_script("_operator_passport_links", _LINKS_PATH)

JOURNAL_SCHEMA = "1c-document-passport-operator-decisions"
JOURNAL_SCHEMA_VERSION = 1
FINDINGS_SCHEMA = "1c-document-passport-findings"
LINK_CHECK_SCHEMA = "1c-document-passport-link-check"
MAX_EVENTS = 10000
MAX_NOTE_LENGTH = 4096

JOURNAL_STATUSES = {"accepted", "rejected", "unresolved"}
SUPPORTED_ACCEPT_KINDS = {"direct_write", "register_declaration"}
FUTURE_MULTIREF_KINDS = {
    "subscription_handler",
    "subscription_handler_candidate",
    "extension_intercept",
    "extension_intercept_candidate",
}
FINDING_STATUSES = {"confirmed", "draft", "unconfirmed"}

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")

_FINDINGS_TOP_KEYS = {
    "schema",
    "schema_version",
    "provenance",
    "snapshot",
    "object",
    "declared_registers",
    "extensions",
    "findings",
    "limits",
}
_FINDINGS_ITEM_KEYS = {
    "id",
    "kind",
    "status",
    "owner",
    "extension_name",
    "module",
    "procedure",
    "path",
    "line_start",
    "line_end",
    "quote",
    "register",
    "evidence_kind",
    "review_note",
    "subscription",
    "event",
    "source",
    "handler_module",
    "handler_proc",
    "defined_type",
    "handler_owner",
    "matched_source",
    "matched_via",
    "handler_candidate_paths",
    "handler_resolution",
    "request_binding",
    "subscription_owner_scope",
}
_LIMIT_KEYS = {
    "owner",
    "extension_name",
    "module",
    "procedure",
    "path",
    "quote",
    "note",
    "what",
    "line_start",
    "line_end",
}
_LIMITS_KEYS = {"dynamic_calls", "closed_modules", "source_gaps", "configurator_steps"}

_LINK_CHECK_TOP_KEYS = {
    "schema",
    "schema_version",
    "snapshot_id",
    "provenance",
    "findings_sha256",
    "scope",
    "results",
}
_LINK_SCOPE_KEYS = {
    "text_coverage",
    "manifest_coverage",
    "whole_export_verified",
    "semantic_confirmation",
    "configurator_line_numbers",
}
_LINK_ROW_KEYS = {"id", "path", "text", "files", "owner"}
_LINK_TEXT_STATUSES = {
    "match",
    "lines_mismatch",
    "ambiguous_quote",
    "content_mismatch",
    "needs_local_review",
    "file_not_found",
    "invalid_reference",
}
_LINK_FILES_STATUSES = {
    "match",
    "mismatch",
    "needs_local_review",
    "file_not_found",
    "invalid_reference",
    "not_checked",
    "not_listed",
}
_LINK_OWNER_STATUSES = {
    "match",
    "ambiguous",
    "not_found",
    "invalid_reference",
    "not_checked",
    "mismatch",
}

_JOURNAL_KEYS = {
    "schema",
    "schema_version",
    "snapshot_id",
    "findings_sha256",
    "link_check_sha256",
    "events",
}
_EVENT_KEYS = {"sequence", "previous_sequence", "id", "status", "accepted_kind", "note", "at"}


class FinalizationError(ValueError):
    """Входы несовместимы с контрактом итогового паспорта."""


@dataclass(frozen=True)
class FinalizationResult:
    verified: bool
    findings_sha256: str
    link_check_sha256: str
    journal_sha256: str
    passport_markdown: str
    application_journal_markdown: str
    accepted_ids: tuple[str, ...]
    rejected_ids: tuple[str, ...]
    unresolved_ids: tuple[str, ...]
    verification_notes: tuple[str, ...]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_json(path: Path, label: str) -> tuple[bytes, dict[str, Any]]:
    try:
        raw = read_verified_file(path)
    except (OSError, UnsafeExportPath) as exc:
        raise FinalizationError(f"{label}: не удалось прочитать файл: {exc}") from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FinalizationError(f"{label}: файл не является строгим UTF-8.") from exc

    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise FinalizationError(f"{label}: ключ JSON повторяется: {key!r}.")
            result[key] = value
        return result

    def no_constants(token: str) -> None:
        raise FinalizationError(f"{label}: недопустимая JSON-константа {token!r}.")

    try:
        payload = json.loads(text, object_pairs_hook=no_duplicates, parse_constant=no_constants)
    except json.JSONDecodeError as exc:
        raise FinalizationError(f"{label}: файл не является JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise FinalizationError(f"{label}: корень JSON должен быть объектом.")
    return raw, payload


def _object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise FinalizationError(f"{label} должен быть объектом.")
    return value


def _array(value: object, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise FinalizationError(f"{label} должен быть массивом.")
    return value


def _check_keys(
    value: object,
    label: str,
    *,
    required: set[str],
    allowed: set[str],
) -> dict[str, Any]:
    obj = _object(value, label)
    missing = sorted(required - set(obj))
    extra = sorted(set(obj) - allowed)
    if missing:
        raise FinalizationError(f"{label}: отсутствуют обязательные поля: {', '.join(missing)}.")
    if extra:
        raise FinalizationError(f"{label}: неизвестные поля: {', '.join(extra)}.")
    return obj


def _validate_finding_id(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise FinalizationError(f"{label} должен быть строкой.")
    if not value or value != value.strip() or any(char in value for char in "`\r\n\0"):
        raise FinalizationError(f"{label} должен быть точным непустым идентификатором без обратных кавычек.")
    return value


def _validate_findings_payload(payload: dict[str, Any]) -> None:
    _check_keys(
        payload,
        "findings",
        required=_FINDINGS_TOP_KEYS,
        allowed=_FINDINGS_TOP_KEYS,
    )
    if payload["schema"] != FINDINGS_SCHEMA:
        raise FinalizationError("findings: неизвестная schema.")
    if isinstance(payload["schema_version"], bool) or payload["schema_version"] != 1:
        raise FinalizationError("findings: schema_version должен быть числом 1.")
    snapshot = _check_keys(
        payload["snapshot"],
        "findings.snapshot",
        required={"id", "reviewed_on"},
        allowed={"id", "reviewed_on"},
    )
    if not isinstance(snapshot["id"], str):
        raise FinalizationError("findings.snapshot.id должен быть строкой.")
    _check_keys(
        payload["object"],
        "findings.object",
        required={"full_name"},
        allowed={"full_name", "synonym"},
    )
    registers = _array(payload["declared_registers"], "findings.declared_registers")
    for index, raw_register in enumerate(registers):
        _check_keys(
            raw_register,
            f"findings.declared_registers[{index}]",
            required={"name", "owner"},
            allowed={"name", "owner", "extension_name"},
        )
    _array(payload["extensions"], "findings.extensions")
    raw_findings = _array(payload["findings"], "findings.findings")
    for index, raw_finding in enumerate(raw_findings):
        item = _check_keys(
            raw_finding,
            f"findings.findings[{index}]",
            required={"id", "kind", "status"},
            allowed=_FINDINGS_ITEM_KEYS,
        )
        _validate_finding_id(item["id"], f"findings.findings[{index}].id")
        if not isinstance(item["kind"], str) or not item["kind"].strip():
            raise FinalizationError(f"findings.findings[{index}].kind должен быть непустой строкой.")
        if not isinstance(item["status"], str) or item["status"] not in FINDING_STATUSES:
            raise FinalizationError(f"findings.findings[{index}]: неизвестный status {item['status']!r}.")
        if "evidence_kind" in item and (
            item["kind"] != "register_declaration"
            or item["evidence_kind"] != link_checker.declaration_evidence.EVIDENCE_KIND
        ):
            raise FinalizationError("findings: неизвестный или неподходящий kind XML-доказательства.")
        subscription_fields = {
            "defined_type",
            "handler_owner",
            "handler_candidate_paths",
            "handler_resolution",
            "request_binding",
            "subscription_owner_scope",
        }
        if subscription_fields.intersection(item):
            if item["kind"] not in {"subscription_handler", "subscription_handler_candidate"}:
                raise FinalizationError("Поля подписки допустимы только у находок подписок.")
            if "defined_type" in item:
                defined_type = item["defined_type"]
                if not isinstance(defined_type, str) or not re.fullmatch(
                    r"(?:(?:cfg:)?definedtype\.)?[^\W\d]\w*", defined_type, re.IGNORECASE
                ):
                    raise FinalizationError("findings: недопустимое значение defined_type.")
            if "handler_owner" in item:
                value = item["handler_owner"]
                relative = link_checker._relative_path(value)
                if value != "" and (
                    not relative or relative[0] != value or len(relative[1]) != 2 or relative[1][0] != "extensions"
                ):
                    raise FinalizationError("findings: недопустимое значение handler_owner.")
            for key, allowed in (
                ("handler_resolution", ("ambiguous", "candidate", "unresolved")),
                ("request_binding", ("sha256-request-response", "explicit-source-unbound")),
                ("subscription_owner_scope", ("subscription_only",)),
            ):
                if key in item and item[key] not in allowed:
                    raise FinalizationError(f"findings: недопустимое значение {key}.")
            if "handler_candidate_paths" in item and any(
                link_checker._relative_path(path) is None
                for path in _array(item["handler_candidate_paths"], "handler_candidate_paths")
            ):
                raise FinalizationError("findings: небезопасный путь кандидата обработчика.")
        if "path" in item and item["path"] is not None and not isinstance(item["path"], str):
            raise FinalizationError(f"findings.findings[{index}].path должен быть строкой или отсутствовать.")
    limits = _check_keys(
        payload["limits"],
        "findings.limits",
        required=_LIMITS_KEYS,
        allowed=_LIMITS_KEYS,
    )
    for key in ("dynamic_calls", "closed_modules", "source_gaps"):
        for index, raw_limit in enumerate(_array(limits[key], f"findings.limits.{key}")):
            _check_keys(
                raw_limit,
                f"findings.limits.{key}[{index}]",
                required=set(),
                allowed=_LIMIT_KEYS,
            )
    steps = _array(limits["configurator_steps"], "findings.limits.configurator_steps")
    for index, step in enumerate(steps):
        if not isinstance(step, str):
            raise FinalizationError(f"findings.limits.configurator_steps[{index}] должен быть строкой.")


def _message(value: object, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise FinalizationError(f"{label} должен быть непустой строкой.")


def _validate_link_check_payload(
    payload: dict[str, Any],
    findings_payload: dict[str, Any],
    findings_by_id: dict[str, dict[str, Any]],
    findings_sha256: str,
) -> dict[str, dict[str, Any]]:
    _check_keys(
        payload,
        "link-check",
        required=_LINK_CHECK_TOP_KEYS,
        allowed=_LINK_CHECK_TOP_KEYS | {"evidence_binding"},
    )
    if payload["schema"] != LINK_CHECK_SCHEMA or payload["schema_version"] != 1:
        raise FinalizationError("link-check: ожидается schema=1c-document-passport-link-check версии 1.")
    if isinstance(payload["schema_version"], bool):
        raise FinalizationError("link-check.schema_version должен быть числом 1.")
    if payload["provenance"] != findings_payload["provenance"]:
        raise FinalizationError("link-check.provenance не совпадает с provenance findings.")
    _message(payload["snapshot_id"], "link-check.snapshot_id")
    if payload["snapshot_id"] != findings_payload["snapshot"]["id"]:
        raise FinalizationError("snapshot: link-check и findings относятся к разным срезам.")
    if not isinstance(payload["findings_sha256"], str) or not _SHA256.fullmatch(payload["findings_sha256"]):
        raise FinalizationError("link-check.findings_sha256 должен быть SHA-256 в нижнем регистре.")
    if payload["findings_sha256"] != findings_sha256:
        raise FinalizationError("findings: SHA-256 точных байтов findings.json не совпал с link-check.findings_sha256.")
    if "evidence_binding" in payload:
        binding = _check_keys(
            payload["evidence_binding"],
            "link-check.evidence_binding",
            required={"manifest_sha256", "module_map_sha256"},
            allowed={"manifest_sha256", "module_map_sha256", "preflight_sha256", "snapshot_manifest_sha256"},
        )
        for key, digest in binding.items():
            if digest is not None and (not isinstance(digest, str) or not _SHA256.fullmatch(digest)):
                raise FinalizationError(f"link-check.evidence_binding.{key}: некорректный SHA-256.")
    scope = _check_keys(
        payload["scope"],
        "link-check.scope",
        required=_LINK_SCOPE_KEYS,
        allowed=_LINK_SCOPE_KEYS,
    )
    if scope["text_coverage"] != "findings_with_citations_only":
        raise FinalizationError("link-check.scope.text_coverage имеет неизвестное значение.")
    if scope["manifest_coverage"] not in {"not_checked", "listed_cited_files_only"}:
        raise FinalizationError("link-check.scope.manifest_coverage имеет неизвестное значение.")
    if scope["whole_export_verified"] is not False:
        raise FinalizationError("link-check.scope.whole_export_verified обязан быть false.")
    if scope["semantic_confirmation"] != "unchanged_operator_only":
        raise FinalizationError("link-check.scope.semantic_confirmation имеет неизвестное значение.")
    if scope["configurator_line_numbers"] != "not_inferred_for_ambiguous_line_endings":
        raise FinalizationError("link-check.scope.configurator_line_numbers имеет неизвестное значение.")

    rows: dict[str, dict[str, Any]] = {}
    for index, raw_row in enumerate(_array(payload["results"], "link-check.results")):
        row = _check_keys(
            raw_row,
            f"link-check.results[{index}]",
            required=_LINK_ROW_KEYS,
            allowed=_LINK_ROW_KEYS,
        )
        finding_id = _validate_finding_id(row["id"], f"link-check.results[{index}].id")
        if finding_id not in findings_by_id:
            raise FinalizationError(f"link-check: неизвестный id находки: {finding_id}.")
        if finding_id in rows:
            raise FinalizationError(f"link-check: id находки повторяется: {finding_id}.")
        finding = findings_by_id[finding_id]
        relative = link_checker._relative_path(finding.get("path"))
        expected_path = relative[0] if relative is not None else finding.get("path")
        if row["path"] != expected_path:
            raise FinalizationError(f"link-check: путь строки {finding_id} не совпадает с findings.")

        text = _check_keys(
            row["text"],
            f"link-check.results[{index}].text",
            required={"status", "message"},
            allowed={"status", "message", "actual_line_start", "actual_line_end"},
        )
        if not isinstance(text["status"], str) or text["status"] not in _LINK_TEXT_STATUSES:
            raise FinalizationError(f"link-check: неизвестный text.status: {text['status']!r}.")
        _message(text["message"], f"link-check.results[{index}].text.message")
        has_actual = "actual_line_start" in text or "actual_line_end" in text
        if text["status"] == "lines_mismatch":
            if "actual_line_start" not in text or "actual_line_end" not in text:
                raise FinalizationError(f"link-check: у lines_mismatch строки {finding_id} нет нового диапазона.")
            has_actual = True
        if has_actual:
            if text["status"] != "lines_mismatch":
                raise FinalizationError(f"link-check: новый диапазон допустим только у lines_mismatch, id {finding_id}.")
            start = text.get("actual_line_start")
            end = text.get("actual_line_end")
            if (
                isinstance(start, bool)
                or isinstance(end, bool)
                or not isinstance(start, int)
                or not isinstance(end, int)
                or start < 1
                or end < start
            ):
                raise FinalizationError(f"link-check: некорректный новый диапазон строк для {finding_id}.")

        files = _check_keys(
            row["files"],
            f"link-check.results[{index}].files",
            required={"status", "message"},
            allowed={"status", "message"},
        )
        if not isinstance(files["status"], str) or files["status"] not in _LINK_FILES_STATUSES:
            raise FinalizationError(f"link-check: неизвестный files.status: {files['status']!r}.")
        _message(files["message"], f"link-check.results[{index}].files.message")
        owner = _check_keys(
            row["owner"],
            f"link-check.results[{index}].owner",
            required={"status", "message"},
            allowed={"status", "message"},
        )
        if not isinstance(owner["status"], str) or owner["status"] not in _LINK_OWNER_STATUSES:
            raise FinalizationError(f"link-check: неизвестный owner.status: {owner['status']!r}.")
        _message(owner["message"], f"link-check.results[{index}].owner.message")
        rows[finding_id] = row
    expected_ids = set(findings_by_id)
    if set(rows) != expected_ids:
        missing = sorted(expected_ids - set(rows))
        raise FinalizationError("link-check: неполный набор ID; отсутствуют: " + ", ".join(missing))
    return rows


def _parse_utc(value: object, label: str) -> str:
    if not isinstance(value, str) or not _UTC.fullmatch(value):
        raise FinalizationError(f"{label} должен быть временем ISO UTC с суффиксом Z.")
    try:
        datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise FinalizationError(f"{label} не является корректным временем ISO UTC.") from exc
    return value


def _parse_journal_payload(
    payload: dict[str, Any],
    *,
    snapshot_id: str,
    findings_sha256: str,
    link_check_sha256: str,
    finding_ids: set[str],
) -> tuple[Any, ...]:
    _check_keys(payload, "journal", required=_JOURNAL_KEYS, allowed=_JOURNAL_KEYS)
    if payload["schema"] != JOURNAL_SCHEMA or payload["schema_version"] != JOURNAL_SCHEMA_VERSION:
        raise FinalizationError("journal: ожидается schema=1c-document-passport-operator-decisions и schema_version=1.")
    if isinstance(payload["schema_version"], bool):
        raise FinalizationError("journal.schema_version должен быть числом 1.")
    _message(payload["snapshot_id"], "journal.snapshot_id")
    if payload["snapshot_id"] != snapshot_id:
        raise FinalizationError("snapshot: journal и findings относятся к разным срезам.")
    if not isinstance(payload["findings_sha256"], str) or not _SHA256.fullmatch(payload["findings_sha256"]):
        raise FinalizationError("journal.findings_sha256 должен быть SHA-256 в нижнем регистре.")
    if payload["findings_sha256"] != findings_sha256:
        raise FinalizationError("findings: SHA-256 точных байтов findings.json не совпал с журналом.")
    if not isinstance(payload["link_check_sha256"], str) or not _SHA256.fullmatch(payload["link_check_sha256"]):
        raise FinalizationError("journal.link_check_sha256 должен быть SHA-256 в нижнем регистре.")
    if payload["link_check_sha256"] != link_check_sha256:
        raise FinalizationError("link-check: SHA-256 точных байтов link-check.json не совпал с журналом.")

    raw_events = _array(payload["events"], "journal.events")
    if len(raw_events) > MAX_EVENTS:
        raise FinalizationError(f"journal.events: больше MAX_EVENTS={MAX_EVENTS} событий.")
    events: list[Any] = []
    last_by_id: dict[str, int] = {}
    for index, raw_event in enumerate(raw_events):
        event = _check_keys(
            raw_event,
            f"journal.events[{index}]",
            required=_EVENT_KEYS,
            allowed=_EVENT_KEYS,
        )
        sequence = event["sequence"]
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence != index + 1:
            raise FinalizationError(f"journal.events[{index}].sequence нарушает непрерывную нумерацию с 1.")
        finding_id = _validate_finding_id(event["id"], f"journal.events[{index}].id")
        if finding_id not in finding_ids:
            raise FinalizationError(f"journal: неизвестный id находки: {finding_id}.")
        previous = event["previous_sequence"]
        if previous is not None and (isinstance(previous, bool) or not isinstance(previous, int)):
            raise FinalizationError(f"journal.events[{index}].previous_sequence должен быть числом или null.")
        expected_previous = last_by_id.get(finding_id)
        if previous != expected_previous:
            raise FinalizationError(f"journal: разорвана или подменена история находки {finding_id} в событии {sequence}.")
        status = event["status"]
        if not isinstance(status, str) or status not in JOURNAL_STATUSES:
            raise FinalizationError(f"journal.events[{index}]: неизвестный status {status!r}.")
        accepted_kind = event["accepted_kind"]
        if status == "accepted":
            if not isinstance(accepted_kind, str) or accepted_kind not in SUPPORTED_ACCEPT_KINDS:
                if isinstance(accepted_kind, str) and accepted_kind in FUTURE_MULTIREF_KINDS:
                    raise FinalizationError(
                        f"journal.events[{index}]: {accepted_kind!r} требует будущего многоссылочного контракта и сейчас запрещён."
                    )
                raise FinalizationError(
                    f"journal.events[{index}]: accepted_kind должен быть direct_write или register_declaration."
                )
        elif accepted_kind is not None:
            raise FinalizationError(f"journal.events[{index}]: accepted_kind обязан быть null для status={status!r}.")
        note = event["note"]
        if not isinstance(note, str) or not note.strip():
            raise FinalizationError(f"journal.events[{index}].note обязателен и не может быть пустым.")
        if len(note) > MAX_NOTE_LENGTH:
            raise FinalizationError(f"journal.events[{index}].note длиннее {MAX_NOTE_LENGTH} символов.")
        at = _parse_utc(event["at"], f"journal.events[{index}].at")
        events.append(
            renderer.OperatorDecisionEvent(
                sequence=sequence,
                previous_sequence=previous,
                finding_id=finding_id,
                status=status,
                accepted_kind=accepted_kind,
                note=note,
                at=at,
            )
        )
        last_by_id[finding_id] = sequence

    if set(last_by_id) != finding_ids:
        missing = sorted(finding_ids - set(last_by_id))
        raise FinalizationError("journal: неполный набор ID; нет решений для: " + ", ".join(missing))
    return tuple(events)


def _validate_acceptance(
    event: Any,
    finding: dict[str, Any],
    row: dict[str, Any],
    binding: dict[str, Any],
) -> None:
    finding_id = event.finding_id
    original_kind = finding.get("kind")
    accepted_kind = event.accepted_kind
    if accepted_kind == "direct_write":
        if original_kind not in {"direct_write_candidate", "direct_write"}:
            raise FinalizationError(f"findings: {finding_id} вида {original_kind!r} нельзя принять как direct_write.")
    elif accepted_kind == "register_declaration":
        if original_kind != "register_declaration":
            raise FinalizationError(
                f"findings: {finding_id} вида {original_kind!r} нельзя принять как register_declaration."
            )
    else:
        raise FinalizationError(f"findings: accepted_kind {accepted_kind!r} не поддерживается.")

    probe = dict(finding)
    probe["kind"] = accepted_kind
    probe["status"] = "confirmed"
    classified = renderer._classify_finding(finding_id, probe, require_direct_write_procedure=True)
    if classified.citation is None:
        raise FinalizationError(
            f"findings: принятая находка {finding_id} не имеет допустимых доказательств: {classified.reason}."
        )
    if accepted_kind == "register_declaration" and (
        finding.get("procedure") is not None
        or finding.get("evidence_kind") != link_checker.declaration_evidence.EVIDENCE_KIND
        or finding.get("module") != link_checker.declaration_evidence.MODULE_NAME
        or not str(finding.get("path", "")).endswith(".xml")
        or not all(
            binding.get(k) for k in ("preflight_sha256", "snapshot_manifest_sha256", "manifest_sha256", "module_map_sha256")
        )
    ):
        raise FinalizationError(
            f"findings: {finding_id} не имеет допустимых доказательств: нужно квалифицированное XML-объявление."
        )
    for field in ("text", "files", "owner"):
        status = row[field]["status"]
        if status != "match":
            raise FinalizationError(
                f"link-check: принятая находка {finding_id} имеет {field}.status={status!r}; нужен ровно match."
            )


def _reverify(
    *,
    findings_path: Path,
    export_root: Path | None,
    manifest_path: Path | None,
    module_map_path: Path | None,
    findings_sha256: str,
    snapshot_id: str,
    accepted_events: list[Any],
    original_binding: dict[str, Any],
    original_rows: dict[str, dict[str, Any]],
    original_scope: dict[str, Any],
    preflight_path: Path | None,
) -> tuple[bool, tuple[str, ...]]:
    missing_inputs: list[str] = []
    if export_root is None:
        missing_inputs.append("не передан --export-root: локальные файлы не читались")
    if manifest_path is None:
        missing_inputs.append("не передан --manifest: SHA-256 цитируемых файлов не сверялся")
    if module_map_path is None:
        missing_inputs.append("не передана --module-map: однозначный владелец не сверялся")
    if preflight_path is None:
        missing_inputs.append("не передан --preflight: исходный срез целиком не сверялся")
    if export_root is None:
        return False, tuple(missing_inputs)

    try:
        fresh = link_checker.check_links(
            findings_path, export_root, manifest_path, module_map_path, preflight_path=preflight_path
        )
    except (OSError, UnicodeError, json.JSONDecodeError, link_checker.LinkCheckError, ValueError) as exc:
        raise FinalizationError(f"Повторная локальная проверка не выполнена: {exc}") from exc
    if fresh.get("findings_sha256") != findings_sha256 or fresh.get("snapshot_id") != snapshot_id:
        raise FinalizationError("Повторная локальная проверка получила другой findings.json или snapshot.")
    fresh_rows = {row["id"]: row for row in fresh["results"]}

    insufficient: list[str] = []
    for event in accepted_events:
        finding_id = event.finding_id
        row = fresh_rows.get(finding_id)
        if row is None:
            raise FinalizationError(f"Повторная проверка не вернула строку для {finding_id}.")
        statuses = {field: row[field]["status"] for field in ("text", "files", "owner")}
        if all(status == "match" for status in statuses.values()):
            continue
        if all(status in {"match", "not_checked", "not_listed"} for status in statuses.values()):
            insufficient.append(
                f"для {finding_id} манифест или карта модулей не покрывают проверку: "
                + ", ".join(f"{field}={status}" for field, status in statuses.items())
            )
            continue
        raise FinalizationError(
            f"Повторная локальная проверка не подтвердила {finding_id}: "
            + ", ".join(f"{field}={status}" for field, status in statuses.items())
            + ". Исходный файл, манифест или карта модулей изменились."
        )

    notes = list(missing_inputs)
    fresh_binding = fresh["evidence_binding"]
    for field in ("manifest_sha256", "module_map_sha256", "preflight_sha256", "snapshot_manifest_sha256"):
        old = original_binding.get(field)
        current = fresh_binding.get(field)
        if old is None:
            notes.append(f"Исходный link-check не привязан к {field}; нужен новый отчёт и журнал.")
        elif current is not None and current != old:
            raise FinalizationError(f"Изменилось связанное доказательство {field}; нужен новый отчёт и журнал.")
    if not notes:
        # Compare observable evidence, not human wording. Only compare fully
        # bound runs with the same inputs; partial coverage remains a draft.
        if original_scope != fresh["scope"]:
            raise FinalizationError("Область проверки в исходном отчёте отличается от повторной.")
        if fresh_rows.keys() != original_rows.keys():
            raise FinalizationError("Набор строк повторной проверки не совпал с исходным.")
        for key, old_row in original_rows.items():
            new_row = fresh_rows[key]
            if (
                old_row["path"] != new_row["path"]
                or any(old_row[k]["status"] != new_row[k]["status"] for k in ("text", "files", "owner"))
                or any(old_row["text"].get(k) != new_row["text"].get(k) for k in ("actual_line_start", "actual_line_end"))
            ):
                raise FinalizationError(f"Повторная проверка: результат строки {key} отличается от исходного отчёта.")
    notes.extend(insufficient)
    verified = not notes
    if verified:
        notes = [
            "31_check_passport_links.py повторно выполнен с --export-root, --manifest, --module-map и --preflight.",
            (
                "Все текущие решения accepted дали text=match, files=match и owner=match."
                if accepted_events
                else "Текущих решений accepted нет: подтверждённых находок по этой проверке нет."
            ),
            "SHA-256 исходного capture, манифеста и карты модулей совпали; все учтённые файлы неизменны.",
        ]
    return verified, tuple(notes)


def _latest_events(events: tuple[Any, ...]) -> dict[str, Any]:
    latest: dict[str, Any] = {}
    for event in events:
        latest[event.finding_id] = event
    return latest


def _display_note(note: str) -> str:
    return note.replace("\r\n", "\n").replace("\r", "\n")


def _render_application_journal(
    *,
    envelope: Any,
    context: Any,
    finding_ids: list[str],
) -> str:
    latest = _latest_events(context.events)
    histories: dict[str, list[Any]] = defaultdict(list)
    for event in context.events:
        histories[event.finding_id].append(event)
    accepted = sum(1 for event in latest.values() if event.status == "accepted")
    rejected = sum(1 for event in latest.values() if event.status == "rejected")
    unresolved = sum(1 for event in latest.values() if event.status == "unresolved")
    lines = [
        f"# Журнал применения экспертных решений: `{envelope.full_name}`",
        "",
    ]
    if not accepted:
        lines.extend(
            renderer.operator_no_acceptance_status(verified=context.verified, rejected=rejected, unresolved=unresolved)
        )
    elif context.verified:
        lines.append("Статус: **ИТОГОВЫЙ — повторная локальная проверка выполнена**.")
    else:
        lines.append("Статус: **ЧЕРНОВИК — ТРЕБУЕТ ЛОКАЛЬНОЙ СВЕРКИ; итоговое подтверждение не выдано**.")
    lines.extend(
        [
            "Это производный журнал применения, а не исходный журнал решений; исходные файлы не изменяются.",
            "",
            f"- Snapshot: `{envelope.snapshot_id}`",
            f"- findings.json SHA-256: `{context.findings_sha256}`",
            f"- link-check.json SHA-256: `{context.link_check_sha256}`",
            f"- журнал решений SHA-256: `{context.journal_sha256}`",
            f"- Событий: {len(context.events)}; действующих решений: accepted — {accepted}, rejected — {rejected}, unresolved — {unresolved}.",
            "",
            "Проверка и ограничения:",
            "",
        ]
    )
    lines.extend(f"- {note}" for note in context.verification_notes)
    lines.append(
        "- Проверка цитат и владельцев ограничена ссылками; квалифицированный capture проверяет только неизменность учтённых байтов. Смысл всей выгрузки, активность расширений и исполнение BSL не подтверждаются."
    )
    lines.extend(["", "## Итоги по находкам", ""])
    for finding_id in finding_ids:
        event = latest[finding_id]
        if event.status == "accepted" and context.verified:
            outcome = "подтверждено после локальной проверки"
        elif event.status == "accepted":
            outcome = "принято экспертом; требует локальной сверки"
        elif event.status == "rejected":
            outcome = "отклонено экспертом"
        else:
            outcome = "не разрешено экспертом"
        accepted_kind = f"`{event.accepted_kind}`" if event.accepted_kind is not None else "`null`"
        history = " → ".join(f"{item.sequence}: {item.status}" for item in histories[finding_id])
        lines.extend(
            [
                f"### `{finding_id}` — `{event.status}`: {outcome}",
                "",
                f"- accepted_kind: {accepted_kind}",
                f"- Последнее событие: `{event.sequence}`; время UTC: `{event.at}`",
                f"- История: {history}",
                "",
            ]
        )
    lines.extend(["## События журнала", ""])
    for event in context.events:
        previous = "`null`" if event.previous_sequence is None else f"`{event.previous_sequence}`"
        accepted_kind = f"`{event.accepted_kind}`" if event.accepted_kind is not None else "`null`"
        lines.extend(
            [
                f"### Событие {event.sequence} — `{event.finding_id}` — `{event.status}`",
                "",
                f"- sequence: `{event.sequence}`; previous_sequence: {previous}",
                f"- accepted_kind: {accepted_kind}",
                f"- Время UTC: `{event.at}`",
                "",
                "Заметка эксперта:",
                "",
            ]
        )
        lines.extend(renderer._fence_lines(_display_note(event.note), "text"))
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


@timed_phase
def finalize(
    findings_path: Path,
    link_check_path: Path,
    journal_path: Path,
    *,
    export_root: Path | None = None,
    manifest_path: Path | None = None,
    module_map_path: Path | None = None,
    preflight_path: Path | None = None,
) -> FinalizationResult:
    """Проверить входы, повторно сверить ссылки и вернуть два Markdown-документа."""

    findings_bytes, findings_payload = _read_json(findings_path, "findings")
    link_check_bytes, link_check_payload = _read_json(link_check_path, "link-check")
    journal_bytes, journal_payload = _read_json(journal_path, "journal")
    input_bytes: dict[Path, bytes] = {
        findings_path: findings_bytes,
        link_check_path: link_check_bytes,
        journal_path: journal_bytes,
    }
    if manifest_path is not None:
        try:
            input_bytes[manifest_path] = read_verified_file(manifest_path)
        except (OSError, UnsafeExportPath) as exc:
            raise FinalizationError(f"manifest: не удалось прочитать файл: {exc}") from exc
    if module_map_path is not None:
        try:
            input_bytes[module_map_path] = read_verified_file(module_map_path)
        except (OSError, UnsafeExportPath) as exc:
            raise FinalizationError(f"module-map: не удалось прочитать файл: {exc}") from exc

    if preflight_path is not None:
        try:
            input_bytes[preflight_path] = read_verified_file(preflight_path)
        except (OSError, UnsafeExportPath) as exc:
            raise FinalizationError(f"preflight: не удалось прочитать файл: {exc}") from exc

    findings_sha256 = _sha256(findings_bytes)
    link_check_sha256 = _sha256(link_check_bytes)
    journal_sha256 = _sha256(journal_bytes)
    _validate_findings_payload(findings_payload)
    try:
        envelope = renderer._parse_envelope(findings_payload)
    except (renderer.PassportError, TypeError, ValueError, KeyError) as exc:
        raise FinalizationError(f"findings: {exc}") from exc
    if findings_payload["snapshot"]["id"] != envelope.snapshot_id:
        raise FinalizationError("findings.snapshot.id содержит лишние пробелы по краям.")
    finding_ids = [item.finding_id for item in envelope.findings]
    finding_id_set = set(finding_ids)
    if len(finding_id_set) != len(finding_ids):
        raise FinalizationError("findings: идентификаторы находок повторяются.")
    findings_by_id = dict(zip(finding_ids, findings_payload["findings"], strict=True))
    rows = _validate_link_check_payload(link_check_payload, findings_payload, findings_by_id, findings_sha256)
    events = _parse_journal_payload(
        journal_payload,
        snapshot_id=envelope.snapshot_id,
        findings_sha256=findings_sha256,
        link_check_sha256=link_check_sha256,
        finding_ids=finding_id_set,
    )
    for event in events:
        if event.status == "accepted":
            _validate_acceptance(
                event,
                findings_by_id[event.finding_id],
                rows[event.finding_id],
                link_check_payload.get("evidence_binding", {}),
            )

    latest = _latest_events(events)
    accepted_events = [latest[finding_id] for finding_id in finding_ids if latest[finding_id].status == "accepted"]
    verified, notes = _reverify(
        findings_path=findings_path,
        export_root=export_root,
        manifest_path=manifest_path,
        module_map_path=module_map_path,
        findings_sha256=findings_sha256,
        snapshot_id=envelope.snapshot_id,
        accepted_events=accepted_events,
        original_rows=rows,
        original_scope=link_check_payload["scope"],
        original_binding=link_check_payload.get("evidence_binding", {}),
        preflight_path=preflight_path,
    )
    for path, original in input_bytes.items():
        try:
            current = read_verified_file(path)
        except (OSError, UnsafeExportPath) as exc:
            raise FinalizationError(f"Входной файл стал недоступен во время выполнения: {path}: {exc}") from exc
        if current != original:
            raise FinalizationError(f"Входной файл изменился во время выполнения: {path}.")

    context = renderer.OperatorRenderContext(
        findings_sha256=findings_sha256,
        link_check_sha256=link_check_sha256,
        journal_sha256=journal_sha256,
        events=events,
        verified=verified,
        verification_notes=notes,
    )
    try:
        passport_markdown = renderer.render_operator_passport(findings_payload, context)
    except (renderer.PassportError, TypeError, ValueError, KeyError) as exc:
        raise FinalizationError(f"Паспорт не собран: {exc}") from exc
    application_journal_markdown = _render_application_journal(
        envelope=envelope,
        context=context,
        finding_ids=finding_ids,
    )
    return FinalizationResult(
        verified=verified,
        findings_sha256=findings_sha256,
        link_check_sha256=link_check_sha256,
        journal_sha256=journal_sha256,
        passport_markdown=passport_markdown,
        application_journal_markdown=application_journal_markdown,
        accepted_ids=tuple(item for item in finding_ids if latest[item].status == "accepted"),
        rejected_ids=tuple(item for item in finding_ids if latest[item].status == "rejected"),
        unresolved_ids=tuple(item for item in finding_ids if latest[item].status == "unresolved"),
        verification_notes=notes,
    )


def _validate_output_destinations(
    *,
    passport_path: Path,
    journal_output_path: Path,
    input_paths: list[Path],
    export_root: Path | None,
) -> None:
    outputs = [passport_path, journal_output_path]
    passport_resolved = passport_path.resolve(strict=False)
    journal_resolved = journal_output_path.resolve(strict=False)
    if (
        renderer._same_path(passport_path, journal_output_path)
        or passport_resolved.is_relative_to(journal_resolved)
        or journal_resolved.is_relative_to(passport_resolved)
    ):
        raise FinalizationError("--output-passport и --output-journal должны быть разными и не вложенными путями.")
    for output in outputs:
        for source in input_paths:
            if renderer._same_path(output, source):
                raise FinalizationError(f"Выходной файл совпадает с входным: {output}.")
        if output.exists():
            raise FinalizationError(f"Выходной файл уже существует и не изменён: {output}.")
        if export_root is not None and output.resolve(strict=False).is_relative_to(export_root.resolve(strict=False)):
            raise FinalizationError(f"Выходной файл внутри корня выгрузки запрещён: {output}.")


def _write_new_outputs(passport_path: Path, passport: str, journal_path: Path, journal: str) -> None:
    created: list[Path] = []
    try:
        renderer._create_new_file(passport_path, passport.encode("utf-8"))
        created.append(passport_path)
        renderer._create_new_file(journal_path, journal.encode("utf-8"))
        created.append(journal_path)
    except Exception:
        for path in reversed(created):
            with contextlib.suppress(OSError):
                path.unlink()
        raise


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="35_finalize_operator_passport.py",
        description=(
            "Применить журнал экспертных решений к паспорту документа. "
            "Без --export-root, --manifest, --module-map и --preflight создаётся черновик с кодом 2."
        ),
    )
    parser.add_argument("--findings", type=Path, required=True, help="Исходный findings.json; не изменяется")
    parser.add_argument("--link-check", type=Path, required=True, help="Исходный link-check.json; не изменяется")
    parser.add_argument(
        "--journal",
        "--decisions",
        "--operator-decisions",
        dest="journal",
        type=Path,
        required=True,
        help="Журнал 1c-document-passport-operator-decisions версии 1; не изменяется",
    )
    parser.add_argument("--export-root", type=Path, help="Корень локальной выгрузки для повторной проверки")
    parser.add_argument("--manifest", type=Path, help="Согласованный манифест SHA-256 цитируемых файлов")
    parser.add_argument("--module-map", type=Path, help="Карта modules для однозначного владельца")
    parser.add_argument("--preflight", type=Path, help="Исходный квалифицированный capture выгрузки")
    parser.add_argument("--output-passport", type=Path, required=True, help="Новый итоговый/черновой Markdown-паспорт")
    parser.add_argument("--output-journal", type=Path, required=True, help="Новый Markdown-журнал применения")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        findings_path = safe_existing_path(args.findings)
        link_check_path = safe_existing_path(args.link_check)
        journal_path = safe_existing_path(args.journal)
        manifest_path = safe_existing_path(args.manifest) if args.manifest is not None else None
        module_map_path = safe_existing_path(args.module_map) if args.module_map is not None else None
        preflight_path = safe_existing_path(args.preflight) if args.preflight is not None else None
        export_root = safe_existing_path(args.export_root) if args.export_root is not None else None
        passport_output = safe_new_path(args.output_passport)
        journal_output = safe_new_path(args.output_journal)
    except (OSError, UnsafeExportPath) as exc:
        print(f"Применение журнала не выполнено: {exc}", file=sys.stderr)
        return 1
    input_paths = [
        findings_path,
        link_check_path,
        journal_path,
        *(path for path in (manifest_path, module_map_path, preflight_path) if path is not None),
    ]
    try:
        _validate_output_destinations(
            passport_path=passport_output,
            journal_output_path=journal_output,
            input_paths=input_paths,
            export_root=export_root,
        )
        result = finalize(
            findings_path,
            link_check_path,
            journal_path,
            export_root=export_root,
            manifest_path=manifest_path,
            module_map_path=module_map_path,
            preflight_path=preflight_path,
        )
        _write_new_outputs(
            passport_output,
            result.passport_markdown,
            journal_output,
            result.application_journal_markdown,
        )
    except FinalizationError as exc:
        print(f"Применение журнала не выполнено: {exc}", file=sys.stderr)
        return 1
    except FileExistsError as exc:
        print(f"Отказ: выходной файл уже существует и не изменён: {exc}.", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Не удалось записать результат: {exc}", file=sys.stderr)
        return 1
    if not result.verified:
        print("ЧЕРНОВИК: паспорт создан, но требует локальной сверки; итоговое подтверждение не выдано.", file=sys.stderr)
        return 2
    status = "FINAL" if result.accepted_ids else "VERIFIED_NO_ACCEPTED"
    print(
        f"STATUS={status} PASSPORT={args.output_passport} JOURNAL={args.output_journal} "
        f"ACCEPTED={len(result.accepted_ids)} REJECTED={len(result.rejected_ids)} "
        f"UNRESOLVED={len(result.unresolved_ids)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
