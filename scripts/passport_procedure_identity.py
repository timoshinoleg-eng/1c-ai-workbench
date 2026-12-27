# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Conservative lexical evidence for named Designer BSL method bodies, not control flow."""

from __future__ import annotations

import re
from dataclasses import dataclass

_START = re.compile(r"^\s*(?:(?:асинх|async)\s+)?(процедура|procedure|функция|function)\s+([^\W\d]\w*)\b", re.I)
_END = re.compile(r"^\s*(конецпроцедуры|endprocedure|конецфункции|endfunction)\s*;?\s*$", re.I)
_KEYWORD = re.compile(
    r"\b(процедура|procedure|функция|function|конецпроцедуры|endprocedure|конецфункции|endfunction)\b", re.I
)
_REGION = re.compile(r"^\s*#\s*(?:область|конецобласти|region|endregion)\b", re.I)
_EXPORT = re.compile(r"^\s*(?:экспорт|export)?\s*$", re.I)


@dataclass(frozen=True)
class ModuleProof:
    lines: tuple[str, ...] = ()
    # Name, start of declaration, last line of signature, end marker.
    methods: tuple[tuple[str, int, int, int], ...] = ()

    def code_line(self, line: int) -> str:
        return self.lines[line - 1] if 1 <= line <= len(self.lines) else ""

    def procedure_at(self, start: int, end: int) -> tuple[str, int, int] | None:
        if isinstance(start, bool) or isinstance(end, bool) or not isinstance(start, int) or not isinstance(end, int):
            return None
        for name, decl, signature_end, last in self.methods:
            if signature_end < start <= end < last:
                return name, decl, last
        return None


def parse_module(blob: bytes) -> ModuleProof:
    """Never resolve incomplete/duplicate methods, unsupported preprocessing or ambiguous newlines."""
    try:
        text = blob.decode("utf-8-sig")
    except UnicodeDecodeError:
        return ModuleProof()
    if "\r" in text.replace("\r\n", "") or ("\r\n" in text and "\n" in text.replace("\r\n", "")):
        return ModuleProof()
    masked = []
    quoted = False
    for line in text.replace("\r\n", "\n").split("\n"):
        i = 0
        buf = []
        if quoted and not line.lstrip().startswith("|"):
            return ModuleProof()
        while i < len(line):
            if not quoted and line.startswith("//", i):
                break
            if line[i] == '"':
                buf.append(" ")
                if quoted and line.startswith('""', i):
                    i += 2
                    buf.append(" ")
                    continue
                # A string is an operand, not whitespace reconnecting two code fragments.
                if not quoted:
                    buf[-1] = "@"
                quoted = not quoted
            else:
                buf.append(" " if quoted else line[i])
            i += 1
        masked.append("".join(buf))

    if quoted:
        return ModuleProof()
    methods = []
    names = set()
    pending = None
    depth = 0
    signature_end = 0
    for num, line in enumerate(masked, 1):
        if line.lstrip().startswith("#"):
            if not _REGION.match(line):
                return ModuleProof()
            continue
        header = _START.match(line)
        if header:
            kind, name = header.groups()
            if pending is not None or name.casefold() in names:
                return ModuleProof()
            names.add(name.casefold())
            pending = (name, num, kind.casefold() in {"функция", "function"})
            depth, signature_end = 0, 0
            line = line[header.end() :]
        if pending and not signature_end:
            if not depth:
                line = line.lstrip()
                if not line:
                    continue
                if not line.startswith("("):
                    return ModuleProof()
                depth = 1
                line = line[1:]
            for index, char in enumerate(line):
                depth += (char == "(") - (char == ")")
                if depth == 0:
                    if not _EXPORT.fullmatch(line[index + 1 :]):
                        return ModuleProof()
                    signature_end = num
                    break
            if _KEYWORD.search(line):
                return ModuleProof()
            continue
        trailer = _END.fullmatch(line)
        if trailer:
            function_end = trailer.group(1).casefold() in {"конецфункции", "endfunction"}
            if not pending or pending[2] != function_end:
                return ModuleProof()
            methods.append((pending[0], pending[1], signature_end, num))
            pending = None
        elif _KEYWORD.search(line):
            return ModuleProof()
    return ModuleProof() if pending else ModuleProof(tuple(masked), tuple(methods))
