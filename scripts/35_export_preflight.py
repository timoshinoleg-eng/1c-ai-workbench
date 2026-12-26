# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Локальный входной контроль иерархической XML-выгрузки Конфигуратора 1С.

Используются только модули стандартной библиотеки. Содержимое BSL и абсолютные
пути в JSON не попадают. Активность расширений и версии — заявления оператора,
а не выводы из имён папок или хешей.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
from contextlib import suppress
from pathlib import Path, PurePosixPath
from typing import Any
from xml.etree import ElementTree

try:
    from export_safety import (
        UnsafeExportPath,
        absolute_lexical,
        is_reserved_index_root,
        open_verified_file,
        read_verified_file,
        safe_existing_path,
        safe_new_path,
        safe_relative,
        timed_phase,
    )
except ModuleNotFoundError:
    from scripts.export_safety import (
        UnsafeExportPath,
        absolute_lexical,
        is_reserved_index_root,
        open_verified_file,
        read_verified_file,
        safe_existing_path,
        safe_new_path,
        safe_relative,
        timed_phase,
    )

REPORT_SCHEMA = "1c-export-preflight-report"
DECLARATION_SCHEMA = "1c-export-preflight-declaration"
MANIFEST_SCHEMA = "1c-export-file-manifest"
SCHEMA_VERSION = 1


class PreflightError(ValueError):
    """Входные аргументы или декларация нарушают контракт проверки."""


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _safe_relative(value: object) -> str:
    try:
        return safe_relative(value)
    except UnsafeExportPath as exc:
        raise PreflightError(str(exc)) from exc


def _read_json_object(raw: bytes, label: str) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PreflightError(f"{label}: файл не является строгим UTF-8.") from exc

    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise PreflightError(f"{label}: ключ JSON повторяется: {key!r}.")
            result[key] = value
        return result

    def no_constants(token: str) -> None:
        raise PreflightError(f"{label}: недопустимая JSON-константа {token!r}.")

    try:
        payload = json.loads(text, object_pairs_hook=no_duplicates, parse_constant=no_constants)
    except json.JSONDecodeError as exc:
        raise PreflightError(f"{label}: файл не является JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise PreflightError(f"{label}: корень JSON должен быть объектом.")
    return payload


def _load_declaration(path: Path | None) -> tuple[dict[str, Any] | None, str | None]:
    if path is None:
        return None, None
    raw = read_verified_file(path)
    payload = _read_json_object(raw, str(path))
    return _normalize_declaration(payload), hashlib.sha256(raw).hexdigest()


def _normalize_declaration(payload: object) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise PreflightError("Корень декларации должен быть JSON-объектом.")
    if payload.get("schema") != DECLARATION_SCHEMA or payload.get("schema_version") != SCHEMA_VERSION:
        raise PreflightError("Ожидается 1c-export-preflight-declaration версии 1.")
    required = {"platform_version", "configuration_version", "active_extensions"}
    if set(payload) != {"schema", "schema_version", *required}:
        raise PreflightError("Декларация содержит неизвестные поля или не содержит обязательные.")
    for field in ("platform_version", "configuration_version"):
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise PreflightError(f"Поле {field} должно быть непустой строкой, заданной оператором.")
        payload[field] = payload[field].strip()
    rows = payload["active_extensions"]
    if not isinstance(rows, list):
        raise PreflightError("active_extensions должен быть массивом, возможно пустым.")
    names: set[str] = set()
    paths: set[str] = set()
    normalized: list[dict[str, str]] = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"name", "version", "path"}:
            raise PreflightError("Каждое расширение задаётся ровно полями name, version, path.")
        name, version = row["name"], row["version"]
        if not isinstance(name, str) or not name.strip() or not isinstance(version, str) or not version.strip():
            raise PreflightError("Имя и версия активного расширения должны быть непустыми строками.")
        relative = _safe_relative(row["path"])
        if len(PurePosixPath(relative).parts) != 2 or PurePosixPath(relative).parts[0] != "extensions":
            raise PreflightError("Путь активного расширения должен иметь вид extensions/<имя>.")
        name_key, path_key = name.strip().casefold(), relative.casefold()
        if name_key in names or path_key in paths:
            raise PreflightError("Имена и пути активных расширений не должны повторяться.")
        names.add(name_key)
        paths.add(path_key)
        normalized.append({"name": name.strip(), "version": version.strip(), "path": relative})
    normalized.sort(key=lambda row: (row["path"], row["name"]))
    declaration = {
        "platform_version": payload["platform_version"],
        "configuration_version": payload["configuration_version"],
        "active_extensions": normalized,
    }
    return declaration


def _is_reparse(path: Path, metadata: os.stat_result | None = None) -> bool:
    try:
        metadata = path.lstat() if metadata is None else metadata
    except OSError:
        raise
    if stat.S_ISLNK(metadata.st_mode):
        return True
    attributes = getattr(metadata, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & reparse_flag)


def _issue(code: str, path: str, message: str) -> dict[str, str]:
    return {"code": code, "path": path, "message": message}


def _hash_regular_file(path: Path, before: os.stat_result) -> tuple[str, int]:
    with open_verified_file(path) as (descriptor, opened):
        if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
        ):
            raise UnsafeExportPath("Файл изменился до чтения.")
        digest = hashlib.sha256()
        remaining = opened.st_size
        while remaining:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                raise UnsafeExportPath("Файл изменился во время чтения.")
            digest.update(chunk)
            remaining -= len(chunk)
        if os.read(descriptor, 1):
            raise UnsafeExportPath("Файл изменился во время чтения.")
        return digest.hexdigest(), opened.st_size


@timed_phase
def scan_snapshot(export_root: Path) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Хешировать обычные файлы, не переходя по symlink/junction/reparse point."""

    files: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []

    def walk(directory: Path, relative_directory: str) -> None:
        try:
            directory = safe_existing_path(directory)
            with os.scandir(directory) as entries:
                ordered = sorted(entries, key=lambda entry: entry.name)
        except (OSError, UnsafeExportPath):
            issues.append(
                _issue("directory_unavailable", relative_directory, "Каталог недоступен; его содержимое не проверено.")
            )
            return
        for entry in ordered:
            if relative_directory == "." and is_reserved_index_root(entry.name):
                issues.append(
                    _issue(
                        "reserved_index_root",
                        entry.name,
                        "Корневой .code-index зарезервирован индексатором. Содержимое не читалось.",
                    )
                )
                continue
            relative = entry.name if relative_directory == "." else f"{relative_directory}/{entry.name}"
            try:
                relative = _safe_relative(relative)
                path = Path(entry.path)
                metadata = path.lstat()
                if _is_reparse(path, metadata):
                    issues.append(
                        _issue(
                            "reparse_point_skipped", relative, "Symlink/junction/reparse point пропущен, цель не читалась."
                        )
                    )
                    continue
                if stat.S_ISDIR(metadata.st_mode):
                    walk(path, relative)
                    continue
                if not stat.S_ISREG(metadata.st_mode):
                    issues.append(
                        _issue("special_file_skipped", relative, "Специальный файл не читался и не вошёл в манифест.")
                    )
                    continue
                sha256, size = _hash_regular_file(path, metadata)
            except (OSError, PreflightError, UnsafeExportPath):
                issues.append(
                    _issue("file_unavailable", relative, "Файл недоступен, небезопасен или изменился во время чтения.")
                )
                continue
            files.append({"path": relative, "size": size, "sha256": sha256})

    walk(export_root, ".")
    files.sort(key=lambda row: row["path"])
    issues.sort(key=lambda row: (row["path"], row["code"]))
    return files, issues


def _required_file_state(root: Path, relative: str) -> tuple[str, str | None]:
    """Проверить путь, не переходя по reparse point ни в одном компоненте."""

    try:
        current = safe_existing_path(root)
    except (OSError, UnsafeExportPath):
        return "unavailable", _issue("file_unavailable", relative, "Корень выгрузки недоступен или небезопасен.")
    parts = PurePosixPath(relative).parts
    for index, part in enumerate(parts):
        current = current / part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            return "missing", None
        except OSError:
            return "unavailable", _issue("file_unavailable", relative, "Путь к обязательному файлу недоступен.")
        if _is_reparse(current, metadata):
            return "unavailable", _issue(
                "reparse_point_skipped", relative, "Обязательный путь содержит symlink/junction/reparse point."
            )
        if index < len(parts) - 1 and not stat.S_ISDIR(metadata.st_mode):
            return "missing", None
        if index == len(parts) - 1 and not stat.S_ISREG(metadata.st_mode):
            return "unavailable", _issue(
                "configuration_not_regular_file", relative, "Configuration.xml не является обычным файлом."
            )
    return "present", None


def _manifest(files: list[dict[str, Any]]) -> dict[str, Any]:
    core = {"schema": MANIFEST_SCHEMA, "schema_version": SCHEMA_VERSION, "files": files}
    return {
        **core,
        "file_count": len(files),
        "sha256": hashlib.sha256(_canonical_bytes(core)).hexdigest(),
        "canonicalization": "UTF-8 JSON; sort_keys=true; separators=(',', ':'); paths sorted; file SHA-256 over original bytes",
    }


def _empty_manifest() -> dict[str, Any]:
    return _manifest([])


def _configuration_name(root: Path, relative: str, files: dict[str, dict[str, Any]]) -> str:
    """Validate the exact Configuration.xml bytes already included in the manifest."""
    raw = read_verified_file(root.joinpath(*PurePosixPath(relative).parts))
    row = files.get(relative)
    if row is None or len(raw) != row["size"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
        raise UnsafeExportPath("Configuration.xml изменился после хеширования.")
    # Configuration metadata does not need a DTD. Reject both UTF-8 and
    # UTF-16/32 spellings before parsing rather than accepting internal entities.
    if b"<!DOCTYPE" in raw.replace(b"\x00", b"").upper():
        raise PreflightError("DTD в Configuration.xml не поддерживается.")
    try:
        element = ElementTree.fromstring(raw)
    except (ElementTree.ParseError, ValueError) as exc:
        raise PreflightError("Некорректный Configuration.xml.") from exc

    def local(node: ElementTree.Element) -> str:
        return node.tag.rsplit("}", 1)[-1]

    configs = [child for child in element if local(child) == "Configuration"]
    if local(element) != "MetaDataObject" or len(configs) != 1:
        raise PreflightError("Ожидается структура MetaDataObject/Configuration.")
    props = [child for child in configs[0] if local(child) == "Properties"]
    names = [child for child in props[0] if local(child) == "Name"] if len(props) == 1 else []
    if len(names) != 1 or not names[0].text or not names[0].text.strip():
        raise PreflightError("В Configuration.xml отсутствует однозначное имя конфигурации.")
    if len([child for child in configs[0] if local(child) == "ChildObjects"]) != 1:
        raise PreflightError("В Configuration.xml отсутствует однозначный ChildObjects.")
    return names[0].text.strip()


def _capture_binding(report: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_bytes({k: v for k, v in report.items() if k != "capture_sha256"})).hexdigest()


def capture(export_root: Path, declaration_path: Path | None) -> dict[str, Any]:
    declaration, declaration_sha256 = _load_declaration(declaration_path)
    return _capture(export_root, declaration, declaration_sha256)


@timed_phase
def _capture(export_root: Path, declaration: dict[str, Any] | None, declaration_sha256: str | None) -> dict[str, Any]:
    issues: list[dict[str, str]] = []
    files: list[dict[str, Any]] = []
    unsupported = False
    root_unavailable = False

    try:
        export_root = safe_existing_path(export_root)
        root_metadata = export_root.lstat()
    except FileNotFoundError:
        root_unavailable = True
        issues.append(_issue("export_root_unavailable", ".", "Корень выгрузки не существует или недоступен."))
    except (OSError, UnsafeExportPath):
        root_unavailable = True
        issues.append(_issue("export_root_unavailable", ".", "Корень выгрузки недоступен."))
    else:
        if _is_reparse(export_root, root_metadata):
            root_unavailable = True
            issues.append(_issue("reparse_point_skipped", ".", "Корень выгрузки является symlink/junction/reparse point."))
        elif not stat.S_ISDIR(root_metadata.st_mode):
            unsupported = True
            issues.append(
                _issue("unsupported_format", ".", "Ожидается папка иерархической XML-выгрузки, не архив или EDT-проект.")
            )
        else:
            files, scan_issues = scan_snapshot(export_root)
            issues.extend(scan_issues)

    main_state: str = "missing"
    if not unsupported and not root_unavailable:
        main_state, main_issue = _required_file_state(export_root, "Configuration.xml")
        if main_issue is not None:
            issues.append(main_issue)
        by_path = {row["path"]: row for row in files}
        edt_detected = any(
            PurePosixPath(row["path"]).name.casefold() == ".project" or row["path"].casefold().endswith(".mdo")
            for row in files
        )
        if edt_detected:
            unsupported = True
            issues.append(_issue("unsupported_format", ".", "Обнаружен EDT или смешанный XML/EDT-срез."))
        elif main_state == "missing":
            issues.append(
                _issue("missing_configuration", "Configuration.xml", "В корне основной выгрузки нет Configuration.xml.")
            )

        def check_config(relative: str, expected_name: str | None = None) -> None:
            try:
                actual_name = _configuration_name(export_root, relative, by_path)
                if expected_name is not None and actual_name.casefold() != expected_name.casefold():
                    issues.append(
                        _issue("extension_identity_mismatch", relative, "Имя расширения в XML не совпадает с декларацией.")
                    )
            except PreflightError:
                issues.append(_issue("invalid_configuration_xml", relative, "Неверная структура Configuration.xml."))
            except (OSError, UnsafeExportPath):
                issues.append(_issue("file_unavailable", relative, "Configuration.xml недоступен или изменился."))

        if not unsupported and main_state == "present":
            check_config("Configuration.xml")
        if declaration is not None and not unsupported:
            declared = {f"{row['path']}/Configuration.xml" for row in declaration["active_extensions"]}
            for extension in declaration["active_extensions"]:
                relative = f"{extension['path']}/Configuration.xml"
                extension_state, extension_issue = _required_file_state(export_root, relative)
                if extension_issue is not None:
                    issues.append(extension_issue)
                elif extension_state != "present":
                    issues.append(
                        _issue(
                            "declared_extension_missing",
                            relative,
                            "Заявленное активное расширение не выгружено по указанному оператором пути.",
                        )
                    )
                else:
                    check_config(relative, extension["name"])
            # Do not allow the collector to index additional undeclared configs.
            for relative in sorted(by_path):
                if (
                    relative != "Configuration.xml"
                    and PurePosixPath(relative).name.casefold() == "configuration.xml"
                    and relative not in declared
                ):
                    issues.append(
                        _issue("undeclared_configuration", relative, "Дополнительная конфигурация отсутствует в декларации.")
                    )
    if declaration is None:
        issues.insert(
            0,
            _issue(
                "extension_activity_unknown", ".", "Таблица активных расширений не передана; комплектность не подтверждена."
            ),
        )

    unavailable_codes = {
        "export_root_unavailable",
        "directory_unavailable",
        "file_unavailable",
        "reparse_point_skipped",
        "special_file_skipped",
        "reserved_index_root",
        "configuration_not_regular_file",
    }
    if root_unavailable or any(row["code"] in unavailable_codes for row in issues):
        status = "file_unavailable"
    elif unsupported:
        status = "unsupported_format"
    elif main_state == "missing":
        status = "missing_configuration"
    elif any(row["code"] == "declared_extension_missing" for row in issues):
        status = "declared_extension_missing"
    elif any(
        row["code"] in {"invalid_configuration_xml", "extension_identity_mismatch", "undeclared_configuration"}
        for row in issues
    ):
        status = "invalid_configuration"
    elif declaration is None:
        status = "extension_activity_unknown"
    else:
        status = "ok"

    manifest = _manifest(files) if not unsupported and not root_unavailable else _empty_manifest()
    report = {
        "schema": REPORT_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "operation": "capture",
        "status": status,
        "completeness_confirmed": status == "ok",
        "format": "1c-designer-xml-hierarchical",
        "declaration": declaration,
        "declaration_sha256": declaration_sha256,
        "file_count": manifest["file_count"],
        "issues": issues,
        "manifest": manifest,
        "evidence_limits": {
            "sha256": "SHA-256 доказывает только тождество учтённых исходных байтов; это не доказательство истинности метаданных, свежести или полноты выгрузки.",
            "extensions": "Активность расширений является декларацией оператора и никогда не выводится из наличия папки.",
            "versions": "Версии записаны из декларации оператора и не сверены с живой базой или метаданными.",
            "format": "EDT, DT, CF и CFE не поддерживаются; содержимое BSL не анализируется и в отчёт не включается.",
        },
    }

    report["capture_sha256"] = _capture_binding(report)
    return report


@timed_phase
def _load_baseline(path: Path) -> dict[str, Any]:
    payload = _read_json_object(read_verified_file(path), str(path))
    if (
        payload.get("schema") != REPORT_SCHEMA
        or payload.get("schema_version") != SCHEMA_VERSION
        or payload.get("operation") != "capture"
    ):
        raise PreflightError("Ожидается исходный capture-отчёт 1c-export-preflight-report версии 1.")
    allowed_statuses = {
        "ok",
        "missing_configuration",
        "declared_extension_missing",
        "extension_activity_unknown",
        "file_unavailable",
        "unsupported_format",
        "invalid_configuration",
    }
    if payload.get("status") not in allowed_statuses or not isinstance(payload.get("completeness_confirmed"), bool):
        raise PreflightError("Исходный отчёт содержит неизвестный статус комплектности.")
    if payload["completeness_confirmed"] != (payload["status"] == "ok"):
        raise PreflightError("Исходный отчёт противоречит своему статусу комплектности.")
    if payload.get("capture_sha256") != _capture_binding(payload):
        raise PreflightError("Дайджест всего capture не совпадает; создайте новый baseline.")
    declaration = payload.get("declaration")
    declaration_digest = payload.get("declaration_sha256")
    if declaration is not None:
        if not isinstance(declaration, dict):
            raise PreflightError("Неверная декларация в baseline.")
        if (
            _normalize_declaration({"schema": DECLARATION_SCHEMA, "schema_version": SCHEMA_VERSION, **declaration})
            != declaration
        ):
            raise PreflightError("Неверная или неканоническая декларация в baseline.")
        if (
            not isinstance(declaration_digest, str)
            or len(declaration_digest) != 64
            or any(c not in "0123456789abcdef" for c in declaration_digest)
        ):
            raise PreflightError("Отсутствует дайджест декларации.")
    elif declaration_digest is not None or payload["status"] == "ok":
        raise PreflightError("Подтверждённый baseline требует декларации.")
    if payload["status"] == "ok" and payload.get("issues") != []:
        raise PreflightError("Подтверждённый baseline содержит проблемы.")
    manifest = payload.get("manifest")
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema") != MANIFEST_SCHEMA
        or manifest.get("schema_version") != SCHEMA_VERSION
    ):
        raise PreflightError("В исходном отчёте нет манифеста версии 1.")
    rows = manifest.get("files")
    if not isinstance(rows, list):
        raise PreflightError("manifest.files исходного отчёта должен быть массивом.")
    files: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"path", "size", "sha256"}:
            raise PreflightError("Каждая запись исходного манифеста задаётся полями path, size, sha256.")
        relative = _safe_relative(row["path"])
        if is_reserved_index_root(relative):
            raise PreflightError("Исходный манифест содержит зарезервированный корневой .code-index.")
        size, sha256 = row["size"], row["sha256"]
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise PreflightError("Размер файла в исходном манифесте должен быть неотрицательным целым.")
        if not isinstance(sha256, str) or len(sha256) != 64 or sha256 != sha256.lower():
            raise PreflightError("SHA-256 файла в исходном манифесте имеет неверный формат.")
        try:
            int(sha256, 16)
        except ValueError as exc:
            raise PreflightError("SHA-256 файла в исходном манифесте имеет неверный формат.") from exc
        if relative in seen:
            raise PreflightError("Пути в исходном манифесте не должны повторяться.")
        seen.add(relative)
        files.append({"path": relative, "size": size, "sha256": sha256})
    if [row["path"] for row in files] != sorted(seen):
        raise PreflightError("Пути исходного манифеста не отсортированы канонически.")
    core = {"schema": MANIFEST_SCHEMA, "schema_version": SCHEMA_VERSION, "files": files}
    expected = hashlib.sha256(_canonical_bytes(core)).hexdigest()
    if (
        manifest.get("sha256") != expected
        or manifest.get("file_count") != len(files)
        or payload.get("file_count") != len(files)
    ):
        raise PreflightError("Канонический дайджест или количество файлов исходного манифеста не совпадает.")
    return {"payload": payload, "files": files, "manifest_sha256": expected}


@timed_phase
def verify(export_root: Path, baseline_path: Path) -> dict[str, Any]:
    baseline = _load_baseline(baseline_path)
    baseline_report = baseline["payload"]
    baseline_files = baseline["files"]
    files: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []
    try:
        export_root = safe_existing_path(export_root)
        root_metadata = export_root.lstat()
        if _is_reparse(export_root, root_metadata) or not stat.S_ISDIR(root_metadata.st_mode):
            issues.append(_issue("export_root_unavailable", ".", "Текущий корень не является безопасной папкой выгрузки."))
        else:
            files, issues = scan_snapshot(export_root)
    except (OSError, UnsafeExportPath):
        issues.append(_issue("export_root_unavailable", ".", "Текущий корень выгрузки недоступен."))

    if not issues:
        for row in baseline_files:
            state, required_issue = _required_file_state(export_root, row["path"])
            if state == "unavailable" and required_issue is not None:
                issues.append(required_issue)
    unique_issues = {(row["code"], row["path"]): row for row in issues}
    issues = sorted(unique_issues.values(), key=lambda row: (row["path"], row["code"]))

    old = {row["path"]: row for row in baseline_files}
    new = {row["path"]: row for row in files}
    changes = {
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "modified": sorted(
            path
            for path in old.keys() & new.keys()
            if (old[path]["size"], old[path]["sha256"]) != (new[path]["size"], new[path]["sha256"])
        ),
    }
    if issues:
        status = "file_unavailable"
    elif any(changes.values()):
        status = "snapshot_changed"
    else:
        status = "unchanged"
    current_manifest = _manifest(files)
    if status == "unchanged" and baseline_report["completeness_confirmed"]:
        qualified = _capture(export_root, baseline_report["declaration"], baseline_report["declaration_sha256"])
        if qualified["status"] != "ok" or qualified["manifest"]["sha256"] != current_manifest["sha256"]:
            raise PreflightError(
                "Baseline не подтверждается повторной проверкой структуры/декларации; создайте новый capture."
            )
    return {
        "schema": REPORT_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "operation": "verify",
        "status": status,
        "completeness_confirmed": status == "unchanged" and baseline_report["completeness_confirmed"],
        "format": "1c-designer-xml-hierarchical",
        "baseline_status": baseline_report["status"],
        "baseline_declaration_sha256": baseline_report.get("declaration_sha256"),
        "baseline_manifest_sha256": baseline["manifest_sha256"],
        "current_manifest_sha256": current_manifest["sha256"],
        "file_count": len(files),
        "changes": changes,
        "issues": issues,
        "current_manifest": current_manifest,
        "evidence_limits": {
            "sha256": "SHA-256 доказывает только тождество учтённых исходных байтов; это не доказательство истинности метаданных, свежести или полноты выгрузки.",
            "extensions": "Активность расширений остаётся декларацией оператора из capture; verify её не проверяет и не повышает доверие.",
            "versions": "Версии не сверяются с живой базой или метаданными при повторной проверке.",
            "format": "EDT, DT, CF и CFE не поддерживаются; содержимое BSL не анализируется и в отчёт не включается.",
        },
    }


def _create_new_file(destination: Path, data: bytes) -> None:
    destination = safe_new_path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    safe_existing_path(destination.parent)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(destination, flags, 0o600)
    try:
        view = memoryview(data)
        while view:
            written = os.write(descriptor, view)
            if written == 0:
                raise OSError("Запись отчёта не продвинулась")
            view = view[written:]
    except Exception:
        os.close(descriptor)
        destination.unlink()
        raise
    else:
        os.close(descriptor)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="35_export_preflight.py",
        description="Локальный входной контроль иерархической XML-выгрузки 1С без изменения исходников.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    capture_parser = subparsers.add_parser("capture", help="Проверить комплектность и создать исходный манифест")
    capture_parser.add_argument("--export-root", type=Path, required=True, help="Корень XML-выгрузки Конфигуратора")
    capture_parser.add_argument("--declaration", type=Path, help="JSON активных расширений и версий от оператора")
    capture_parser.add_argument("--output", type=Path, required=True, help="Новый JSON вне выгрузки; не перезаписывается")
    verify_parser = subparsers.add_parser("verify", help="Сравнить текущий срез с исходным capture-манифестом")
    verify_parser.add_argument("--export-root", type=Path, required=True, help="Корень текущей XML-выгрузки")
    verify_parser.add_argument("--baseline", type=Path, required=True, help="Исходный capture JSON; не изменяется")
    verify_parser.add_argument("--output", type=Path, required=True, help="Новый JSON сравнения вне выгрузки")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        export_root = absolute_lexical(args.export_root)
        # If the supplied root is itself an alias, we cannot safely decide
        # whether a lexical outside output is actually inside that export.
        with suppress(FileNotFoundError):
            safe_existing_path(export_root)
        output = safe_new_path(args.output)
    except (OSError, UnsafeExportPath):
        print("Отказ: небезопасный входной или выходной путь.", file=sys.stderr)
        return 1
    if output.is_relative_to(export_root):
        print("Отказ: отчёт внутри проверяемой выгрузки не создаётся.", file=sys.stderr)
        return 1
    if os.path.lexists(output):
        print("Отказ: выходной путь уже существует; прежний отчёт не изменён.", file=sys.stderr)
        return 1
    try:
        if args.command == "capture":
            report = capture(export_root, args.declaration)
        else:
            report = verify(export_root, args.baseline)
        _create_new_file(output, (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, PreflightError, UnsafeExportPath):
        print("Входной контроль не выполнен: неверные данные или небезопасный/недоступный путь.", file=sys.stderr)
        return 1
    print(f"STATUS={report['status']}")
    print(f"FILES={report['file_count']}")
    return 0 if report["completeness_confirmed"] and report["status"] in {"ok", "unchanged"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
