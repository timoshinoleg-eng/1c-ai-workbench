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
from pathlib import Path, PurePosixPath
from typing import Any

REPORT_SCHEMA = "1c-export-preflight-report"
DECLARATION_SCHEMA = "1c-export-preflight-declaration"
MANIFEST_SCHEMA = "1c-export-file-manifest"
SCHEMA_VERSION = 1


class PreflightError(ValueError):
    """Входные аргументы или декларация нарушают контракт проверки."""


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _safe_relative(value: object) -> str:
    if not isinstance(value, str) or not value or value == "." or "\\" in value or "\x00" in value:
        raise PreflightError("Относительный путь должен быть непустой POSIX-строкой без обратных слешей.")
    if any(ord(character) < 32 for character in value):
        raise PreflightError("Относительный путь содержит управляющий символ.")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        raise PreflightError("Разрешён только нормализованный относительный POSIX-путь.")
    if any(part in {"", ".", ".."} or ":" in part for part in path.parts):
        raise PreflightError("Обход каталога, абсолютные пути и двоеточия запрещены.")
    return value


def _load_declaration(path: Path | None) -> tuple[dict[str, Any] | None, str | None]:
    if path is None:
        return None, None
    raw = path.read_bytes()
    payload = json.loads(raw.decode("utf-8"))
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
    return declaration, hashlib.sha256(raw).hexdigest()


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
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise OSError("Файл изменился до чтения")
        digest = hashlib.sha256()
        size = 0
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
        after = os.fstat(descriptor)
        if size != before.st_size or (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise OSError("Файл изменился во время чтения")
        return digest.hexdigest(), size
    finally:
        os.close(descriptor)


def scan_snapshot(export_root: Path) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Хешировать обычные файлы, не переходя по symlink/junction/reparse point."""

    files: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []

    def walk(directory: Path, relative_directory: str) -> None:
        try:
            with os.scandir(directory) as entries:
                ordered = sorted(entries, key=lambda entry: entry.name)
        except OSError:
            issues.append(_issue("directory_unavailable", relative_directory, "Каталог недоступен; его содержимое не проверено."))
            return
        for entry in ordered:
            relative = entry.name if relative_directory == "." else f"{relative_directory}/{entry.name}"
            try:
                relative = _safe_relative(relative)
                path = Path(entry.path)
                metadata = path.lstat()
                if _is_reparse(path, metadata):
                    issues.append(_issue("reparse_point_skipped", relative, "Symlink/junction/reparse point пропущен, цель не читалась."))
                    continue
                if stat.S_ISDIR(metadata.st_mode):
                    walk(path, relative)
                    continue
                if not stat.S_ISREG(metadata.st_mode):
                    issues.append(_issue("special_file_skipped", relative, "Специальный файл не читался и не вошёл в манифест."))
                    continue
                sha256, size = _hash_regular_file(path, metadata)
            except (OSError, PreflightError):
                issues.append(_issue("file_unavailable", relative, "Файл недоступен, небезопасен или изменился во время чтения."))
                continue
            files.append({"path": relative, "size": size, "sha256": sha256})

    walk(export_root, ".")
    files.sort(key=lambda row: row["path"])
    issues.sort(key=lambda row: (row["path"], row["code"]))
    return files, issues


def _required_file_state(root: Path, relative: str) -> tuple[str, str | None]:
    """Проверить путь, не переходя по reparse point ни в одном компоненте."""

    current = root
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
            return "unavailable", _issue("reparse_point_skipped", relative, "Обязательный путь содержит symlink/junction/reparse point.")
        if index < len(parts) - 1 and not stat.S_ISDIR(metadata.st_mode):
            return "missing", None
        if index == len(parts) - 1 and not stat.S_ISREG(metadata.st_mode):
            return "unavailable", _issue("configuration_not_regular_file", relative, "Configuration.xml не является обычным файлом.")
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


def capture(export_root: Path, declaration_path: Path | None) -> dict[str, Any]:
    declaration, declaration_sha256 = _load_declaration(declaration_path)
    issues: list[dict[str, str]] = []
    files: list[dict[str, Any]] = []
    unsupported = False
    root_unavailable = False

    try:
        root_metadata = export_root.lstat()
    except FileNotFoundError:
        root_unavailable = True
        issues.append(_issue("export_root_unavailable", ".", "Корень выгрузки не существует или недоступен."))
    except OSError:
        root_unavailable = True
        issues.append(_issue("export_root_unavailable", ".", "Корень выгрузки недоступен."))
    else:
        if _is_reparse(export_root, root_metadata):
            root_unavailable = True
            issues.append(_issue("reparse_point_skipped", ".", "Корень выгрузки является symlink/junction/reparse point."))
        elif not stat.S_ISDIR(root_metadata.st_mode):
            unsupported = True
            issues.append(_issue("unsupported_format", ".", "Ожидается папка иерархической XML-выгрузки, не архив или EDT-проект."))
        else:
            files, scan_issues = scan_snapshot(export_root)
            issues.extend(scan_issues)

    main_state: str = "missing"
    if not unsupported and not root_unavailable:
        main_state, main_issue = _required_file_state(export_root, "Configuration.xml")
        if main_issue is not None:
            issues.append(main_issue)
        edt_detected = (export_root / ".project").exists() or any(row["path"].endswith(".mdo") for row in files)
        if main_state == "missing" and edt_detected:
            unsupported = True
            issues.append(_issue("unsupported_format", ".", "Обнаружены признаки EDT; поддерживается только иерархическая XML-выгрузка Конфигуратора."))
        elif main_state == "missing":
            issues.append(_issue("missing_configuration", "Configuration.xml", "В корне основной выгрузки нет Configuration.xml."))

        if declaration is not None:
            for extension in declaration["active_extensions"]:
                relative = f"{extension['path']}/Configuration.xml"
                extension_state, extension_issue = _required_file_state(export_root, relative)
                if extension_issue is not None:
                    issues.append(extension_issue)
                elif extension_state != "present":
                    issues.append(_issue("declared_extension_missing", relative, "Заявленное активное расширение не выгружено по указанному оператором пути."))
    if declaration is None:
        issues.insert(0, _issue("extension_activity_unknown", ".", "Таблица активных расширений не передана; комплектность не подтверждена."))

    unavailable_codes = {
        "export_root_unavailable",
        "directory_unavailable",
        "file_unavailable",
        "reparse_point_skipped",
        "special_file_skipped",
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
    elif declaration is None:
        status = "extension_activity_unknown"
    else:
        status = "ok"

    manifest = _manifest(files) if not unsupported and not root_unavailable else _empty_manifest()
    return {
        "schema": REPORT_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "operation": "capture",
        "status": status,
        "completeness_confirmed": status == "ok",
        "format": "1c-designer-xml-hierarchical",
        "declaration": declaration,
        "declaration_sha256": declaration_sha256,
        "file_count": len(files),
        "issues": issues,
        "manifest": manifest,
        "evidence_limits": {
            "sha256": "SHA-256 доказывает только тождество учтённых исходных байтов; это не доказательство истинности метаданных, свежести или полноты выгрузки.",
            "extensions": "Активность расширений является декларацией оператора и никогда не выводится из наличия папки.",
            "versions": "Версии записаны из декларации оператора и не сверены с живой базой или метаданными.",
            "format": "EDT, DT, CF и CFE не поддерживаются; содержимое BSL не анализируется и в отчёт не включается.",
        },
    }


def _create_new_file(destination: Path, data: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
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
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    export_root = args.export_root.resolve(strict=False)
    output = args.output.resolve(strict=False)
    if output.is_relative_to(export_root):
        print("Отказ: отчёт внутри проверяемой выгрузки не создаётся.", file=sys.stderr)
        return 1
    if os.path.lexists(output):
        print("Отказ: выходной путь уже существует; прежний отчёт не изменён.", file=sys.stderr)
        return 1
    try:
        report = capture(export_root, args.declaration)
        _create_new_file(output, (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, PreflightError) as exc:
        print(f"Входной контроль не выполнен: {exc}", file=sys.stderr)
        return 1
    print(f"STATUS={report['status']}")
    print(f"FILES={report['file_count']}")
    return 0 if report["status"] == "ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())
