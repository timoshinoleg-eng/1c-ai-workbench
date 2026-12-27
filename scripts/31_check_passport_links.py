# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Проверить ссылки находок паспорта на файлы внутри одной локальной выгрузки.

Команда не вызывает LLM, MCP, сеть или живую 1С. Она не меняет findings.json,
не подтверждает смысл находок и не считает хеши цитируемых файлов проверкой
всей выгрузки. Одиночные CR и смешанные CRLF/LF требуют локальной сверки:
нумерация Конфигуратора в таких файлах автоматически не определяется.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import importlib.util
import json
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

try:  # direct CLI invocation
    import passport_procedure_identity as procedure_identity
    import register_declaration_evidence as declaration_evidence
    from export_safety import (
        UnsafeExportPath,
        read_verified_file,
        safe_existing_path,
        safe_new_path,
        safe_relative,
        timed_phase,
    )
except ModuleNotFoundError:  # importlib-based tests from repository root
    from scripts import passport_procedure_identity as procedure_identity
    from scripts import register_declaration_evidence as declaration_evidence
    from scripts.export_safety import (  # type: ignore[no-redef]
        UnsafeExportPath,
        read_verified_file,
        safe_existing_path,
        safe_new_path,
        safe_relative,
        timed_phase,
    )

FINDINGS_SCHEMA = "1c-document-passport-findings"
MANIFEST_SCHEMA = "1c-document-passport-citation-files"
REPORT_SCHEMA = "1c-document-passport-link-check"
PROVENANCE_VALUES = {"operator-reviewed-findings", "imported-unreviewed"}
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class LinkCheckError(ValueError):
    """Вход не соответствует контракту локальной проверки ссылок."""


def _read_json(path: Path, raw: bytes) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise LinkCheckError(f"{path}: файл не является строгим UTF-8.") from exc

    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise LinkCheckError(f"{path}: ключ JSON повторяется: {key!r}.")
            result[key] = value
        return result

    def no_constants(token: str) -> None:
        raise LinkCheckError(f"{path}: недопустимая JSON-константа {token!r}.")

    try:
        payload = json.loads(text, object_pairs_hook=no_duplicates, parse_constant=no_constants)
    except json.JSONDecodeError as exc:
        raise LinkCheckError(f"{path}: файл не является JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise LinkCheckError(f"{path}: корень JSON должен быть объектом.")
    return payload


def _relative_path(value: object) -> tuple[str, tuple[str, ...]] | None:
    if not isinstance(value, str):
        return None
    text = value.strip().replace("\\", "/")
    if not text or "`" in text or "\n" in text or "\r" in text:
        return None
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        return None
    try:
        safe_relative(text)
    except UnsafeExportPath:
        return None
    return text, tuple(text.split("/"))


def _resolve_inside(root: Path, relative: tuple[str, tuple[str, ...]] | None) -> Path | None:
    if relative is None:
        return None
    try:
        candidate = safe_new_path(root.joinpath(*relative[1]))
        candidate.relative_to(root)
    except (ValueError, OSError):
        return None
    return candidate


def _valid_range(item: dict[str, Any]) -> bool:
    start = item.get("line_start")
    end = item.get("line_end")
    return (
        isinstance(start, int)
        and not isinstance(start, bool)
        and isinstance(end, int)
        and not isinstance(end, bool)
        and start >= 1
        and end >= start
    )


def _invalid_reference(message: str = "Некорректная относительная ссылка, цитата или диапазон строк.") -> dict[str, str]:
    return {"status": "invalid_reference", "message": message}


def _newline_problem(text: str, label: str) -> str | None:
    has_crlf = "\r\n" in text
    remainder = text.replace("\r\n", "")
    has_lf = "\n" in remainder
    has_lone_cr = "\r" in remainder
    if has_lone_cr:
        return (
            f"В {label} есть одиночный CR. Нумерацию Конфигуратора не определяю; "
            "нужна локальная сверка без автоматического нового диапазона."
        )
    if has_crlf and has_lf:
        return (
            f"В {label} смешанные CRLF и LF. Нумерацию Конфигуратора не определяю; "
            "нужна локальная сверка без автоматического нового диапазона."
        )
    return None


def _text_result(
    item: dict[str, Any], source: Path | None, blob: bytes | None, read_error: OSError | None
) -> dict[str, Any]:
    relative = _relative_path(item.get("path"))
    quote = item.get("quote")
    if relative is None or not isinstance(quote, str) or not quote.strip() or not _valid_range(item):
        return _invalid_reference()
    if source is None:
        return _invalid_reference(
            "Путь выходит за корень выгрузки, содержит ссылку или небезопасный компонент; файл не читался."
        )
    if read_error is not None:
        return {"status": "needs_local_review", "message": f"Файл не прочитан: {read_error}."}
    if blob is None:
        return {
            "status": "file_not_found",
            "message": "Файл не найден в указанной выгрузке; это не доказательство его отсутствия в конфигурации.",
        }
    try:
        text = blob.decode("utf-8-sig")
    except UnicodeDecodeError:
        return {
            "status": "needs_local_review",
            "message": "Файл не является UTF-8; кодировку и строки нужно сверить локально.",
        }
    newline_problem = _newline_problem(text, "файле") or _newline_problem(quote, "цитате")
    if newline_problem is not None:
        return {"status": "needs_local_review", "message": newline_problem}

    normalized = text.replace("\r\n", "\n")
    normalized_quote = quote.replace("\r\n", "\n")
    lines = normalized.split("\n")
    quote_lines = normalized_quote.split("\n")
    start = item["line_start"]
    end = item["line_end"]
    if end - start + 1 == len(quote_lines) and lines[start - 1 : end] == quote_lines:
        return {"status": "match", "message": "Цитата совпала с указанными строками; смысл находки не проверялся."}

    matches: list[tuple[int, int]] = []
    width = len(quote_lines)
    for offset in range(0, len(lines) - width + 1):
        if lines[offset : offset + width] == quote_lines:
            matches.append((offset + 1, offset + width))
    if len(matches) == 1:
        actual_start, actual_end = matches[0]
        return {
            "status": "lines_mismatch",
            "message": "Цитата найдена в другом единственном диапазоне; оператор должен проверить и исправить ссылку.",
            "actual_line_start": actual_start,
            "actual_line_end": actual_end,
        }
    if len(matches) > 1:
        return {
            "status": "ambiguous_quote",
            "message": f"Одинаковый фрагмент найден {len(matches)} раза; новую строку не предлагаю.",
        }
    return {
        "status": "content_mismatch",
        "message": "Цитата не совпала с диапазоном и не найдена как полный фрагмент; возможен изменённый файл или срез.",
    }


def _load_manifest(path: Path | None, snapshot_id: str, raw: bytes | None) -> dict[str, str] | None:
    if path is None:
        return None
    assert raw is not None
    payload = _read_json(path, raw)
    if payload.get("schema") != MANIFEST_SCHEMA or payload.get("schema_version") != 1:
        raise LinkCheckError("Манифест должен иметь schema=1c-document-passport-citation-files и schema_version=1.")
    if payload.get("snapshot_id") != snapshot_id:
        raise LinkCheckError("snapshot_id манифеста не совпадает с findings.json.")
    raw_files = payload.get("files")
    if not isinstance(raw_files, dict):
        raise LinkCheckError("manifest.files должен быть объектом путь → SHA-256.")
    files: dict[str, str] = {}
    for raw_path, digest in raw_files.items():
        relative = _relative_path(raw_path)
        if relative is None or not isinstance(digest, str) or not _SHA256.fullmatch(digest.lower()):
            raise LinkCheckError("Манифест содержит некорректный относительный путь или SHA-256.")
        if relative[0] in files:
            raise LinkCheckError(f"Путь в манифесте повторяется: {relative[0]}.")
        files[relative[0]] = digest.lower()
    return files


def _files_result(
    item: dict[str, Any],
    source: Path | None,
    blob: bytes | None,
    read_error: OSError | None,
    manifest: dict[str, str] | None,
) -> dict[str, str]:
    relative = _relative_path(item.get("path"))
    if relative is None or source is None:
        return _invalid_reference("Относительный путь некорректен или выходит за корень выгрузки.")
    if manifest is None:
        return {"status": "not_checked", "message": "Манифест не передан: цитируемый файл и срез не проверены."}
    expected = manifest.get(relative[0])
    if expected is None:
        return {
            "status": "not_listed",
            "message": "Файл не перечислен в манифесте; это не проверка ни файла, ни всей выгрузки.",
        }
    if read_error is not None:
        return {"status": "needs_local_review", "message": f"Файл не прочитан: {read_error}."}
    if blob is None:
        return {"status": "file_not_found", "message": "Файл из манифеста не найден в указанной выгрузке."}
    actual = hashlib.sha256(blob).hexdigest()
    if actual != expected:
        return {"status": "mismatch", "message": "SHA-256 цитируемого файла не совпал с манифестом."}
    return {
        "status": "match",
        "message": "SHA-256 совпал для цитируемого файла; вся выгрузка этим не проверяется.",
    }


def _load_module_map(path: Path | None, raw: bytes | None) -> dict[str, list[dict[str, str]]] | None:
    if path is None:
        return None
    assert raw is not None
    payload = _read_json(path, raw)
    result = payload.get("result", payload)
    if not isinstance(result, dict) or not isinstance(result.get("modules"), list):
        raise LinkCheckError("Карта модулей должна содержать массив modules.")
    grouped: dict[str, list[dict[str, str]]] = {}
    for index, module in enumerate(result["modules"]):
        if not isinstance(module, dict):
            raise LinkCheckError(f"Карта модулей: modules[{index}] должен быть объектом.")
        relative = _relative_path(module.get("code_path"))
        extension_name = module.get("extension_name")
        module_type = module.get("module_type", "")
        if relative is None or not isinstance(extension_name, str) or not isinstance(module_type, str):
            raise LinkCheckError(f"Карта модулей: modules[{index}] содержит небезопасный путь или неверные типы полей.")
        if any(char in extension_name or char in module_type for char in "`\r\n"):
            raise LinkCheckError(f"Карта модулей: modules[{index}] содержит недопустимые символы.")
        grouped.setdefault(relative[0], []).append(
            {"extension_name": extension_name.strip(), "module_type": module_type.strip()}
        )
    return grouped


def _owner_result(
    item: dict[str, Any],
    modules: dict[str, list[dict[str, str]]] | None,
    bsl_paths: set[str] | None = None,
    extension_roots: frozenset[str] = frozenset(),
) -> dict[str, str]:
    relative = _relative_path(item.get("path"))
    if relative is None:
        return _invalid_reference("Владелец не проверен: некорректный относительный путь.")
    if modules is None:
        return {"status": "not_checked", "message": "Карта модулей не передана: владелец не проверен."}
    candidates = modules.get(relative[0], [])
    if len(candidates) > 1:
        return {
            "status": "ambiguous",
            "message": "У пути несколько владельцев в карте модулей; владельца автоматически не выбираю.",
        }
    if not candidates:
        return {"status": "not_found", "message": "Путь отсутствует в карте модулей; владелец не проверен."}
    extension_name = candidates[0]["extension_name"]
    if bsl_paths is not None and relative[0].casefold().endswith(".bsl"):
        # verify() requalifies Configuration.xml identities. Use the exact source
        # spelling and declared directory, never a guessed runtime owner.
        path, parts = relative
        in_extensions = parts[0].casefold() == "extensions"
        prefix = "/".join(parts[:2]) if in_extensions else ""
        if path not in bsl_paths or (in_extensions and prefix not in extension_roots) or extension_name != prefix:
            return {
                "status": "mismatch",
                "message": "Путь BSL или владелец карты не соответствует источнику в квалифицированном срезе.",
            }
    expected_owner = "base" if extension_name == "" else "extension"
    declared_extension = item.get("extension_name", "")
    if item.get("owner") == expected_owner and declared_extension == extension_name:
        return {"status": "match", "message": "Единственный владелец в карте совпал с полями находки."}
    return {
        "status": "mismatch",
        "message": "Владелец или extension_name находки не совпал с единственным кандидатом карты; поля не изменены.",
    }


def _direct_write_owner(
    owner: dict[str, str],
    item: dict[str, Any],
    object_name: object,
    modules: dict[str, list[dict[str, str]]] | None,
    blob: bytes | None,
    parse_source: Callable[[bytes], procedure_identity.ModuleProof],
    evidence: dict[str, list[dict[str, Any]]] | None,
    document_owners: set[str],
) -> dict[str, str]:
    """Check source identity only, not reachability, runtime execution or effect."""
    if owner["status"] != "match" or not item.get("procedure"):
        return owner  # An absent procedure already blocks acceptance.
    relative = _relative_path(item.get("path"))
    assert relative and modules is not None
    path, parts = relative
    module = modules[path][0]
    if module["extension_name"]:
        parts = parts[2:]  # qualified owner check already verified the exact prefix
    if len(parts) != 4 or parts[0] != "Documents" or parts[2] != "Ext":
        return {
            "status": "not_checked",
            "message": "Одна BSL-ссылка не доказывает принадлежность общему пути проведения документа.",
        }
    if object_name != "Document." + parts[1] or not parts[1].isidentifier():
        return {"status": "mismatch", "message": "Документ в паспорте не совпал с объектом пути исходника."}
    if not (
        parts[3] in {"ManagerModule.bsl", "ObjectModule.bsl"}
        and parts[3][:-4] == module["module_type"] == item.get("module")
    ):
        return {"status": "mismatch", "message": "Вид модуля не совпал с путём исходника и картой модулей."}
    if evidence is None:
        return {"status": "not_checked", "message": "XML-идентичность документа не подтверждена."}
    if module["extension_name"] not in document_owners:
        return {
            "status": "mismatch",
            "message": "Документ не объявлен в Configuration.xml и XML метаданных этого владельца модуля.",
        }
    if blob is None or not _valid_range(item):
        return {"status": "not_checked", "message": "Исходник или диапазон процедуры недоступен."}
    proof = parse_source(blob)
    start, end = item["line_start"], item["line_end"]
    method = proof.procedure_at(start, end)
    if method is None:
        return {"status": "not_checked", "message": "Не доказаны границы единственной процедуры в исходнике."}
    if not isinstance(item["procedure"], str) or method[0].casefold() != item["procedure"].casefold():
        return {"status": "mismatch", "message": "Указанная процедура не совпала с телом в исходнике."}
    # Current single-source classifier recognises these literal record-set
    # operations, not variable aliases or indirect execution paths.
    register = item.get("register")
    short = register.rsplit(".", 1)[-1] if isinstance(register, str) else ""
    if not short.isidentifier():
        return {"status": "not_checked", "message": "Регистр в прямой ссылке не определён."}
    declared = {name for name in evidence if name.rsplit(".", 1)[-1].casefold() == short.casefold()}
    if len(declared) > 1:
        return {"status": "ambiguous", "message": "Короткое имя соответствует нескольким декларациям регистров."}
    if declared != {register}:
        return {"status": "mismatch", "message": "Полное имя регистра не совпало с квалифицированным XML."}
    write = re.compile(
        r"\bДвижения\s*\.\s*" + re.escape(short) + r"\s*\.\s*(?:Добавить|ДобавитьПриход|ДобавитьРасход|Записать)\s*\(", re.I
    )
    code = "\n".join(proof.code_line(i) for i in range(start, end + 1))
    # A member-access dot can precede the citation, even across blank lines and comments.
    for call in write.finditer(code):
        pos = call.start()
        while pos and code[pos - 1].isspace():
            pos -= 1
        previous = code[pos - 1] if pos else ""
        line = start - 1
        while not previous and line > method[1]:
            previous = proof.code_line(line).rstrip()[-1:]
            line -= 1
        if previous != ".":
            return owner
    return {"status": "not_checked", "message": "В цитируемом коде нет однозначной операции с указанным регистром."}


def _qualified_capture(root: Path, path: Path) -> tuple[dict[str, str], dict[str, Any]]:
    """Verify a declared freeze and bind its exact bytes, not just a label."""
    before = read_verified_file(path)
    spec = importlib.util.spec_from_file_location("_link_preflight", Path(__file__).with_name("35_export_preflight.py"))
    assert spec is not None and spec.loader is not None
    preflight = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(preflight)
    try:
        checked = preflight.verify(root, path)
    except (ValueError, OSError) as exc:
        raise LinkCheckError(f"Не удалось проверить capture: {exc}") from exc
    if checked.get("status") != "unchanged" or checked.get("completeness_confirmed") is not True:
        changes = checked.get("changes", {})
        details = []
        for category in ("added", "removed", "modified"):
            paths = changes.get(category, []) if isinstance(changes, dict) else []
            if isinstance(paths, list) and paths:
                shown = [json.dumps(item, ensure_ascii=False) for item in paths[:5] if isinstance(item, str)]
                details.append(f"{category}={len(paths)}: {', '.join(shown)}")
        suffix = " " + "; ".join(details) + "." if details else ""
        raise LinkCheckError(
            "Исходный квалифицированный срез изменился или не подтверждён."
            + suffix
            + " Запустите 35_export_preflight.py verify --export-root <выгрузка> "
            "--baseline <исходный capture> --output <новый verify.json>; "
            "при изменениях нужен новый срез и журнал решений."
        )
    if read_verified_file(path) != before:
        raise LinkCheckError("Capture изменился во время проверки.")
    return {
        "preflight_sha256": hashlib.sha256(before).hexdigest(),
        "snapshot_manifest_sha256": checked["current_manifest_sha256"],
    }, _read_json(path, before)


def _xml_declaration_owner(
    item: dict[str, Any],
    modules: dict[str, list[dict[str, str]]] | None,
    evidence: dict[str, list[dict[str, Any]]] | None,
) -> dict[str, str]:
    if item.get("kind") != "register_declaration":
        return _invalid_reference("XML-объявление допустимо только для register_declaration.")
    if item.get("procedure") is not None:
        return {"status": "mismatch", "message": "XML-объявление не подтверждает процедуру BSL."}
    if evidence is None or modules is None:
        return {
            "status": "not_checked",
            "message": "Не удалось однозначно проверить XML-объявление, capture или карту модулей.",
        }
    candidates = evidence.get(item.get("register"), []) if isinstance(item.get("register"), str) else []
    if len(candidates) > 1:
        return {"status": "ambiguous", "message": "Несколько XML-объявлений; владельца не выбираю."}
    if not candidates:
        return {"status": "not_found", "message": "Точное XML-объявление не найдено."}
    candidate = candidates[0]
    if any(item.get(key) != value for key, value in candidate.items()):
        return {"status": "mismatch", "message": "Ссылка, декларация регистра или владелец не совпали с XML."}
    return {
        "status": "match",
        "message": "Владелец XML-объявления сверён с Configuration.xml и квалифицированным capture; исполнение не доказано.",
    }


@timed_phase
def check_links(
    findings_path: Path,
    export_root: Path,
    manifest_path: Path | None = None,
    module_map_path: Path | None = None,
    *,
    preflight_path: Path | None = None,
) -> dict[str, Any]:
    """Построить отчёт по ссылкам, ничего не меняя во входном findings.json."""

    findings_bytes = read_verified_file(findings_path)
    payload = _read_json(findings_path, findings_bytes)
    findings_sha256 = hashlib.sha256(findings_bytes).hexdigest()
    if payload.get("schema") != FINDINGS_SCHEMA or payload.get("schema_version") != 1:
        raise LinkCheckError("Ожидается 1c-document-passport-findings версии 1.")
    provenance = payload.get("provenance")
    if provenance not in PROVENANCE_VALUES:
        raise LinkCheckError("Неизвестное provenance находок.")
    snapshot = payload.get("snapshot")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("id"), str) or not snapshot["id"].strip():
        raise LinkCheckError("snapshot.id должен быть непустой строкой.")
    findings = payload.get("findings")
    if not isinstance(findings, list):
        raise LinkCheckError("findings должен быть массивом.")
    try:
        root = safe_existing_path(export_root)
    except (UnsafeExportPath, OSError) as exc:
        raise LinkCheckError("Корень выгрузки недоступен или содержит небезопасную ссылку.") from exc
    if not root.is_dir():
        raise LinkCheckError("Корень выгрузки должен быть папкой.")
    capture_binding, capture_data = _qualified_capture(root, preflight_path) if preflight_path is not None else ({}, None)
    bsl_paths = None
    extension_roots: frozenset[str] = frozenset()
    if capture_data is not None:
        extension_roots = frozenset(row["path"] for row in capture_data["declaration"]["active_extensions"])
        bsl_paths = {row["path"] for row in capture_data["manifest"]["files"] if row["path"].casefold().endswith(".bsl")}
    metadata = None
    document_owners: set[str] = set()
    if capture_data is not None and any(
        isinstance(item, dict)
        and item.get("kind") in {"register_declaration", "direct_write", "direct_write_candidate"}
        and item.get("path")
        for item in findings
    ):
        object_data = payload.get("object")
        try:
            metadata = declaration_evidence.evidence_for_document(
                root,
                object_data.get("full_name") if isinstance(object_data, dict) else None,
                capture_data,
                document_owners=document_owners,
            )
        except (declaration_evidence.DeclarationEvidenceError, UnsafeExportPath):
            # Fail closed, without pretending the metadata source doesn't exist.
            metadata = None
    manifest_bytes = read_verified_file(manifest_path) if manifest_path is not None else None
    module_map_bytes = read_verified_file(module_map_path) if module_map_path is not None else None
    manifest = _load_manifest(manifest_path, snapshot["id"], manifest_bytes)
    modules = _load_module_map(module_map_path, module_map_bytes)

    # Cache only the most recent module, for repeated references; never across runs.
    parse_source = functools.lru_cache(maxsize=1)(procedure_identity.parse_module)
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in findings:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"].strip():
            raise LinkCheckError("Каждая находка должна быть объектом с непустым id.")
        finding_id = item["id"].strip()
        if finding_id in seen:
            raise LinkCheckError(f"Идентификатор находки повторяется: {finding_id}.")
        seen.add(finding_id)
        relative = _relative_path(item.get("path"))
        source = _resolve_inside(root, relative)
        blob: bytes | None = None
        read_error: OSError | None = None
        if source is not None:
            try:
                safe_existing_path(source)
                blob = read_verified_file(source)
            except FileNotFoundError:
                # Keep blob absent so the result explicitly reports file_not_found.
                pass
            except (UnsafeExportPath, OSError):
                read_error = OSError("путь или файл изменился, недоступен либо небезопасен")
        if relative is not None and (
            item.get("evidence_kind") == declaration_evidence.EVIDENCE_KIND
            or (
                item.get("kind") == "register_declaration" and (capture_data is not None or not relative[0].endswith(".xml"))
            )
        ):
            owner = _xml_declaration_owner(item, modules, metadata)
        else:
            owner = _owner_result(item, modules, bsl_paths, extension_roots)
            if capture_data is not None and item.get("kind") in {"direct_write", "direct_write_candidate"}:
                object_data = payload.get("object")
                owner = _direct_write_owner(
                    owner,
                    item,
                    object_data.get("full_name") if isinstance(object_data, dict) else None,
                    modules,
                    blob,
                    parse_source,
                    metadata,
                    document_owners,
                )
        results.append(
            {
                "id": finding_id,
                "path": relative[0] if relative is not None else item.get("path"),
                "text": _text_result(item, source, blob, read_error),
                "files": _files_result(item, source, blob, read_error, manifest),
                "owner": owner,
            }
        )
    if preflight_path is not None and _qualified_capture(root, preflight_path)[0] != capture_binding:
        raise LinkCheckError("Срез или capture изменился во время проверки ссылок.")
    return {
        "schema": REPORT_SCHEMA,
        "schema_version": 1,
        "snapshot_id": snapshot["id"],
        "provenance": provenance,
        "findings_sha256": findings_sha256,
        "evidence_binding": {
            "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest() if manifest_bytes is not None else None,
            "module_map_sha256": hashlib.sha256(module_map_bytes).hexdigest() if module_map_bytes is not None else None,
            **capture_binding,
        },
        "scope": {
            "text_coverage": "findings_with_citations_only",
            "manifest_coverage": "not_checked" if manifest is None else "listed_cited_files_only",
            "whole_export_verified": False,
            "semantic_confirmation": "unchanged_operator_only",
            "configurator_line_numbers": "not_inferred_for_ambiguous_line_endings",
        },
        "results": results,
    }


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
    destination = safe_new_path(destination)
    parent = destination.parent
    if parent.parts:
        parent.mkdir(parents=True, exist_ok=True)
    safe_existing_path(parent)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    descriptor = os.open(os.fspath(destination), flags, 0o600)
    try:
        view = memoryview(data)
        while view:
            written = os.write(descriptor, data[view.nbytes - len(view) :])
            if written == 0:
                raise OSError("Запись отчёта не продвинулась")
            view = view[written:]
    except Exception:
        os.close(descriptor)
        os.unlink(destination)
        raise
    else:
        os.close(descriptor)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="31_check_passport_links.py",
        description="Проверить цитаты findings.json в локальной выгрузке без изменения находок и смыслового подтверждения.",
    )
    parser.add_argument("findings", type=Path, help="Входной findings.json; не изменяется")
    parser.add_argument("--export-root", type=Path, required=True, help="Корень локальной выгрузки")
    parser.add_argument("--manifest", type=Path, help="Манифест SHA-256 только цитируемых файлов")
    parser.add_argument("--module-map", type=Path, help="Карта modules с code_path и extension_name")
    parser.add_argument("--preflight", type=Path, help="Исходный квалифицированный capture выгрузки")
    parser.add_argument("--output", type=Path, required=True, help="Новый JSON-отчёт; существующий файл не перезаписывается")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        findings_path = safe_existing_path(args.findings)
        manifest_path = safe_existing_path(args.manifest) if args.manifest is not None else None
        module_map_path = safe_existing_path(args.module_map) if args.module_map is not None else None
        preflight_path = safe_existing_path(args.preflight) if args.preflight is not None else None
        export_root = safe_existing_path(args.export_root)
        output = safe_new_path(args.output)
    except (OSError, UnsafeExportPath) as exc:
        print(f"Проверка ссылок не выполнена: {exc}", file=sys.stderr)
        return 1
    inputs = [
        findings_path,
        *(path for path in (manifest_path, module_map_path, preflight_path) if path is not None),
    ]
    if any(_same_path(output, source) for source in inputs):
        print("Отказ: --output совпадает со входным файлом. Вход не изменён.", file=sys.stderr)
        return 1
    if os.path.lexists(output):
        print(f"Отказ: отчёт уже существует и не изменён: {args.output}.", file=sys.stderr)
        return 1
    if output.is_relative_to(export_root):
        print("Отказ: отчёт внутри корня выгрузки не создаётся; выгрузка остаётся неизменной.", file=sys.stderr)
        return 1
    try:
        report = check_links(findings_path, export_root, manifest_path, module_map_path, preflight_path=preflight_path)
        text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        _create_new_file(output, text.encode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, LinkCheckError, UnsafeExportPath) as exc:
        print(f"Проверка ссылок не выполнена: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
