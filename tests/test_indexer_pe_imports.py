# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

import importlib.util
import struct
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "verify_indexer_pe_imports", Path(__file__).resolve().parents[1] / "scripts" / "verify_indexer_pe_imports.py"
)
assert SPEC is not None and SPEC.loader is not None
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)


def pe(normal: str = "KERNEL32.dll", delayed: str | None = None) -> bytearray:
    buf = bytearray(1024)
    buf[:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", buf, 0x84, 0x8664, 1, 0, 0, 0, 240, 0)
    optional = 0x98
    struct.pack_into("<H", buf, optional, 0x20B)
    struct.pack_into("<I", buf, optional + 108, 16)
    struct.pack_into("<II", buf, optional + 112 + 8, 0x1000, 40)
    struct.pack_into("<IIII", buf, optional + 240 + 8, 512, 0x1000, 512, 512)
    struct.pack_into("<IIIII", buf, 512, 0, 0, 0, 0x1080, 0x10C0)
    name = normal.encode("ascii") + b"\0"
    buf[640 : 640 + len(name)] = name
    if delayed:
        struct.pack_into("<II", buf, optional + 112 + 13 * 8, 0x1030, 64)
        struct.pack_into("<IIIIIIII", buf, 560, 1, 0x10A0, 0, 0, 0, 0, 0, 0)
        name = delayed.encode("ascii") + b"\0"
        buf[672 : 672 + len(name)] = name
    return buf


def test_os_import_and_delay_allowed() -> None:
    assert gate.verify(pe(delayed="WS2_32.dll")) == {"kernel32.dll", "ws2_32.dll"}


@pytest.mark.parametrize("name", ["VCRUNTIME140.dll", "MSVCP140_1.dll", "api-ms-win-crt-runtime-l1-1-0.dll"])
def test_dynamic_crt_fails_normal_and_delay(name: str) -> None:
    for data in (pe(name), pe(delayed=name)):
        with pytest.raises(ValueError, match="Dynamic CRT dependencies"):
            gate.verify(data)


@pytest.mark.parametrize("data", [b"", b"MZ", pe()[:700], pe()[:60]])
def test_truncated_pe_fails_closed(data: bytes) -> None:
    with pytest.raises(ValueError):
        gate.verify(data)


def test_missing_import_terminator_fails_closed() -> None:
    data = pe()
    data[532:552] = data[512:532]
    with pytest.raises(ValueError, match="terminator"):
        gate.verify(data)


def test_invalid_delay_flags_fails_closed() -> None:
    data = pe(delayed="WS2_32.dll")
    struct.pack_into("<I", data, 560, 0)
    with pytest.raises(ValueError, match="addressing"):
        gate.verify(data)
