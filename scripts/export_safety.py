# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT
"""Dependency-free path and verified-copy primitives for local export consumers.

No source paths or contents are included in raised errors. POSIX source opens
walk directory descriptors with O_NOFOLLOW; Windows checks reparse attributes
and file identity before/after opening. Long Windows paths get the extended-
length prefix for filesystem calls, so ordinary user input also works when
LongPathsEnabled is disabled. This is not a sandbox for a malicious process with
write access to the tree; use a private, frozen local export.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Any


class UnsafeExportPathError(ValueError):
    """An export path, manifest or copy could not be safely verified."""


UnsafeExportPath = UnsafeExportPathError  # stable integration name


def is_reparse(metadata: os.stat_result) -> bool:
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def filesystem_path(path: Path) -> Path:
    """Return the extended-length Win32 spelling of an absolute path.

    Without ``\\\\?\\`` (or ``\\\\?\\UNC\\``), Win32 file APIs enforce MAX_PATH
    when LongPathsEnabled=0 or when the host process is not longPathAware.
    Only the spelling passed to filesystem APIs changes; manifest and report
    paths stay relative and lexically unchanged. This function does not
    validate components or follow links.
    """

    path = Path(path)
    if os.name != "nt" or not path.is_absolute():
        return path
    text = os.fspath(path)
    if text.startswith("\\\\?\\") or text.startswith("\\\\.\\"):
        return path
    if text.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + text[2:])
    if len(text) >= 3 and text[0].isalpha() and text[1] == ":" and text[2] == "\\":
        return Path("\\\\?\\" + text)
    return path


def absolute_lexical(path: Path) -> Path:
    path = Path(path)
    if ".." in path.parts or (path.anchor and not path.is_absolute()):
        raise UnsafeExportPath("Неоднозначный путь или родительский переход.")
    absolute = path if path.is_absolute() else Path.cwd() / path
    return filesystem_path(absolute)


def _check_path(path: Path, *, allow_missing: bool = False) -> Path:
    path = absolute_lexical(path)
    current = Path(path.anchor)
    # The drive/root/share anchor is also checked.
    for index, component in enumerate(("", *path.parts[1:])):
        if index:
            current = current / component
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            if allow_missing:
                return path
            raise
        if is_reparse(metadata):
            raise UnsafeExportPath("Symlink/junction/reparse point в пути запрещён.")
        if current != path and not stat.S_ISDIR(metadata.st_mode):
            raise UnsafeExportPath("Родитель пути не является каталогом.")
    return path


def safe_existing_path(path: Path) -> Path:
    """Return the lexical absolute path, checking every component with lstat."""
    return _check_path(path)


def safe_new_path(path: Path) -> Path:
    """Reject every existing link (including a dangling final link)."""
    return _check_path(path, allow_missing=True)


def safe_relative(value: object) -> str:
    if not isinstance(value, str) or not value or value == "." or "\\" in value or any(ord(c) < 32 for c in value):
        raise UnsafeExportPath("Небезопасный относительный путь.")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        raise UnsafeExportPath("Требуется канонический относительный POSIX-путь.")
    if any(part in {"", ".", ".."} or ":" in part or part.endswith((" ", ".")) for part in path.parts):
        raise UnsafeExportPath("Обход каталога или неоднозначный компонент запрещён.")
    # Windows aliases may resolve even without a filesystem reparse point.
    if any(re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part) for part in path.parts):
        raise UnsafeExportPath("Зарезервированное имя файла.")
    return value


def _identity(info: os.stat_result) -> tuple[int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


@contextmanager
def open_verified_file(path: Path) -> Iterator[tuple[int, os.stat_result]]:
    """Read only a regular file, using no-follow directory traversal on POSIX."""
    directory_fd: int | None = None
    descriptor: int | None = None
    try:
        path = safe_existing_path(path)
        before = path.lstat()
        if is_reparse(before) or not stat.S_ISREG(before.st_mode):
            raise UnsafeExportPath("Ожидается обычный файл.")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        # NONBLOCK prevents hanging if a file is swapped for a FIFO.
        flags |= getattr(os, "O_NONBLOCK", 0)
        if os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"):
            dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            directory_fd = os.open(path.anchor, dir_flags)
            for component in path.parts[1:-1]:
                next_fd = os.open(component, dir_flags, dir_fd=directory_fd)
                os.close(directory_fd)
                directory_fd = next_fd
            descriptor = os.open(path.name, flags, dir_fd=directory_fd)
        else:
            descriptor = os.open(path, flags)
        opened = os.fstat(descriptor)
        if is_reparse(opened) or not stat.S_ISREG(opened.st_mode) or _identity(before) != _identity(opened):
            raise UnsafeExportPath("Файл изменился до чтения.")
        yield descriptor, opened
        if _identity(os.fstat(descriptor)) != _identity(opened) or _identity(safe_existing_path(path).lstat()) != _identity(
            opened
        ):
            raise UnsafeExportPath("Файл или путь изменился во время чтения.")
    except OSError as exc:
        raise UnsafeExportPath("Файл недоступен, изменился или небезопасен.") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if directory_fd is not None:
            os.close(directory_fd)


def read_verified_file(path: Path) -> bytes:
    """Read stable bytes from a regular file without following static links."""
    with open_verified_file(path) as (descriptor, metadata):
        chunks = []
        remaining = metadata.st_size
        while remaining:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                raise UnsafeExportPath("Размер файла изменился во время чтения.")
            chunks.append(chunk)
            remaining -= len(chunk)
        if os.read(descriptor, 1):
            raise UnsafeExportPath("Размер файла изменился во время чтения.")
        return b"".join(chunks)


def copy_verified_snapshot(export_root: Path, destination: Path, manifest_files: list[dict[str, Any]]) -> None:
    """Copy only listed bytes to a fresh outside directory; discard mirror on any error.

    Caller is responsible for validating capture qualification, and for discarding
    any partial destination on exception. Never start an indexer after an error.
    """
    rows: list[tuple[str, int, str]] = []
    seen: set[str] = set()
    for row in manifest_files:
        if not isinstance(row, dict) or set(row) != {"path", "size", "sha256"}:
            raise UnsafeExportPath("Неверная запись манифеста.")
        name = safe_relative(row["path"])
        size, digest = row["size"], row["sha256"]
        if (
            name.casefold() in seen
            or type(size) is not int
            or size < 0
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
        ):
            raise UnsafeExportPath("Неверная или повторная запись манифеста.")
        seen.add(name.casefold())
        rows.append((name, size, digest))
    try:
        root = safe_existing_path(export_root)
        dest = safe_new_path(destination)
        if not root.is_dir() or dest.is_relative_to(root) or root.is_relative_to(dest):
            raise UnsafeExportPath("Зеркало должно располагаться вне исходной выгрузки.")
        safe_existing_path(dest.parent)
        dest.mkdir(mode=0o700)
        for relative, expected_size, expected_digest in rows:
            parts = PurePosixPath(relative).parts
            target = safe_new_path(dest.joinpath(*parts))
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            safe_existing_path(target.parent)
            digest = hashlib.sha256()
            with open_verified_file(root.joinpath(*parts)) as (source_fd, metadata):
                if metadata.st_size != expected_size:
                    raise UnsafeExportPath("Размер исходного файла не совпадает с манифестом.")
                with target.open("xb") as stream:
                    remaining = expected_size
                    while remaining:
                        chunk = os.read(source_fd, min(1024 * 1024, remaining))
                        if not chunk:
                            raise UnsafeExportPath("Размер исходного файла изменился.")
                        digest.update(chunk)
                        stream.write(chunk)
                        remaining -= len(chunk)
                    if os.read(source_fd, 1):
                        raise UnsafeExportPath("Размер исходного файла изменился.")
            if digest.hexdigest() != expected_digest:
                raise UnsafeExportPath("Хеш скопированных байтов не совпадает с манифестом.")
            # Verify the bytes actually present at the destination as well.
            with open_verified_file(target) as (descriptor, copied):
                checked = hashlib.sha256()
                while chunk := os.read(descriptor, 1024 * 1024):
                    checked.update(chunk)
                if copied.st_size != expected_size or checked.hexdigest() != expected_digest:
                    raise UnsafeExportPath("Зеркало не совпадает с манифестом.")
    except OSError as exc:
        raise UnsafeExportPath("Зеркало не может быть безопасно создано.") from exc
