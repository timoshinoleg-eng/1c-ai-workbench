# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Reject dynamic MSVC CRT imports in the x64 Windows offline indexer."""

import argparse
import re
import struct
from pathlib import Path

CRT_DLL = re.compile(r"(?:vcruntime|msvcp|msvcr|concrt|vcomp|vccorlib|mfc|mfcm|vcamp|ucrtbase|api-ms-win-crt-).*\.dll", re.I)


def pe_imports(data: bytes) -> set[str]:
    """Read ordinary and delay-load PE32+ imports; reject invalid structure."""

    def unpack(fmt: str, offset: int) -> tuple:
        if offset < 0 or offset + struct.calcsize(fmt) > len(data):
            raise ValueError("Truncated PE")
        return struct.unpack_from(fmt, data, offset)

    if data[:2] != b"MZ":
        raise ValueError("Missing DOS header")
    pe = unpack("<I", 0x3C)[0]
    if data[pe : pe + 4] != b"PE\0\0":
        raise ValueError("Missing PE signature")
    machine, nsections, _, _, _, optional_size, _ = unpack("<HHIIIHH", pe + 4)
    optional = pe + 24
    if machine != 0x8664 or not 1 <= nsections <= 96 or optional_size < 112 or unpack("<H", optional)[0] != 0x20B:
        raise ValueError("Expected x64 PE32+ executable")
    directories = unpack("<I", optional + 108)[0]
    if directories < 2 or optional_size < 112 + directories * 8:
        raise ValueError("Invalid PE data directories")
    sections = []
    for i in range(nsections):
        section = optional + optional_size + i * 40
        unpack("<40s", section)
        vs, va, raw_size, raw = unpack("<IIII", section + 8)
        if raw_size and (raw == 0 or raw + raw_size > len(data)):
            raise ValueError("Invalid PE section")
        sections.append((va, vs, raw_size, raw))

    def locate(rva: int, count: int) -> tuple[int, int]:
        matches = []
        for va, vs, raw_size, raw in sections:
            offset = rva - va
            if 0 <= offset < max(vs, raw_size) and offset + count <= raw_size:
                matches.append((raw + offset, raw + raw_size))
        if len(matches) != 1:
            raise ValueError("Invalid or ambiguous PE import RVA")
        return matches[0]

    def read_name(rva: int) -> str:
        offset, end = locate(rva, 1)
        nul = data.find(b"\0", offset, min(end, offset + 256))
        if nul < 0:
            raise ValueError("Unterminated DLL name")
        name = data[offset:nul].decode("ascii")
        if not re.fullmatch(r"[A-Za-z0-9._-]+\.dll", name, re.I):
            raise ValueError("Invalid DLL name")
        return name.lower()

    def read_directory(index: int, width: int, delay: bool) -> set[str]:
        if index >= directories:
            return set()
        rva, size = unpack("<II", optional + 112 + index * 8)
        if rva == size == 0:
            return set()
        if not rva or size < width:
            raise ValueError("Invalid PE import directory")
        pos, _ = locate(rva, size)
        names: set[str] = set()
        for i in range(0, size - width + 1, width):
            fields = unpack("<" + "I" * (width // 4), pos + i)
            if not any(fields):
                return names
            if delay and fields[0] != 1:
                raise ValueError("Unsupported delay-load import addressing")
            names.add(read_name(fields[1] if delay else fields[3]))
        raise ValueError("Missing PE import terminator")

    normal = read_directory(1, 20, False)
    if not normal:
        raise ValueError("No ordinary PE imports")
    return normal | read_directory(13, 32, True)


def verify(data: bytes) -> set[str]:
    names = pe_imports(data)
    blockers = sorted(name for name in names if CRT_DLL.fullmatch(name))
    if blockers:
        raise ValueError("Dynamic CRT dependencies: " + ", ".join(blockers))
    return names


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    try:
        names = verify(args.binary.read_bytes())
    except (OSError, ValueError, UnicodeError) as exc:
        parser.exit(1, f"PE import gate FAILED: {exc}\n")
    print("PE import gate PASS (ordinary and delay-load): " + ", ".join(sorted(names)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
