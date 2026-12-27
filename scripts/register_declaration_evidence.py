# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
# SPDX-License-Identifier: MIT
"""Conservative Designer XML evidence for a named RegisterRecords item.

Only an already-qualified capture supplies the root and active extension owners.
The owner describes the declaration *source*, not execution or effective merged
metadata. No module-map entries are fabricated for XML files.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from xml.parsers import expat

try:
    from export_safety import UnsafeExportPath, read_verified_file, safe_relative
except ModuleNotFoundError:
    from scripts.export_safety import UnsafeExportPath, read_verified_file, safe_relative

EVIDENCE_KIND = "designer_register_declaration_v1"
MODULE_NAME = "ObjectMetadata"
_MD = "http://v8.1c.ru/8.3/MDClasses"
_READABLE = "http://v8.1c.ru/8.3/xcf/readable"
_XSI = "http://www.w3.org/2001/XMLSchema-instance"
_MAX_XML_BYTES = 16 * 1024 * 1024


class DeclarationEvidenceError(ValueError):
    """Metadata cannot be connected unambiguously to the frozen export."""


class DocumentAbsentError(DeclarationEvidenceError):
    """No declared configuration in the qualified export contains the target."""


@dataclass
class Node:
    name: str
    attrs: dict[str, str]
    start: int
    end: int = 0
    children: list[Node] = field(default_factory=list)
    text: list[str] = field(default_factory=list)
    namespaces: dict[str, str] = field(default_factory=dict)

    @property
    def value(self) -> str:
        if self.children:
            raise DeclarationEvidenceError("Ожидается простое значение XML.")
        return "".join(self.text).strip()


def _parse(raw: bytes) -> tuple[Node, list[str]]:
    # UTF-8 only matches the line-check contract. Reject ambiguous line endings.
    if len(raw) > _MAX_XML_BYTES:
        raise DeclarationEvidenceError("XML метаданных превышает границу локального разбора.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise DeclarationEvidenceError("XML метаданных не UTF-8.") from exc
    without_crlf = text.replace("\r\n", "")
    if "\r" in without_crlf or ("\r\n" in text and "\n" in without_crlf):
        raise DeclarationEvidenceError("Неоднозначная нумерация XML строк.")
    parser = expat.ParserCreate(namespace_separator="}")
    stack: list[Node] = []
    roots: list[Node] = []
    pending_ns: dict[str, str] = {}
    node_count = 0

    def start_namespace(prefix: str | None, uri: str | None) -> None:
        pending_ns[prefix or ""] = uri or ""

    def start(name: str, attrs: dict[str, str]) -> None:
        nonlocal node_count
        node_count += 1
        if len(stack) >= 128 or node_count > 100_000:
            raise DeclarationEvidenceError("XML метаданных превышает границу структурного разбора.")
        namespaces = dict(stack[-1].namespaces) if stack else {}
        namespaces.update(pending_ns)
        pending_ns.clear()
        node = Node(name, attrs, parser.CurrentLineNumber, namespaces=namespaces)
        (stack[-1].children if stack else roots).append(node)
        stack.append(node)

    def end(_name: str) -> None:
        node = stack.pop()
        node.end = parser.CurrentLineNumber

    def chars(value: str) -> None:
        if stack:
            stack[-1].text.append(value)

    def reject(*_args: object) -> None:
        raise DeclarationEvidenceError("DTD и объявленные XML entities запрещены.")

    def xml_declaration(_version: str, encoding: str | None, _standalone: int) -> None:
        if encoding is not None and encoding.casefold() != "utf-8":
            raise DeclarationEvidenceError("Поддерживается только UTF-8 XML метаданных.")

    parser.XmlDeclHandler = xml_declaration
    parser.StartNamespaceDeclHandler = start_namespace
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = chars
    parser.StartDoctypeDeclHandler = reject
    parser.EntityDeclHandler = reject
    parser.ExternalEntityRefHandler = reject
    try:
        parser.Parse(raw, True)
    except expat.ExpatError as exc:
        raise DeclarationEvidenceError("Некорректный XML метаданных.") from exc
    if len(roots) != 1:
        raise DeclarationEvidenceError("Неоднозначный корневой элемент XML.")
    return roots[0], text.replace("\r\n", "\n").split("\n")


def _one(parent: Node, name: str, *, optional: bool = False) -> Node | None:
    rows = [node for node in parent.children if node.name == name]
    if len(rows) == 1:
        return rows[0]
    if not rows and optional:
        return None
    raise DeclarationEvidenceError("Отсутствует или повторяется обязательный элемент XML.")


def _object(root: Node, kind: str) -> tuple[str, Node, Node]:
    if root.name == "MetaDataObject":
        ns = ""
    elif root.name == _MD + "}MetaDataObject":
        ns = _MD + "}"
    else:
        raise DeclarationEvidenceError("Не поддерживается корень XML метаданных.")
    obj = _one(root, ns + kind)
    assert obj is not None
    if len(root.children) != 1:
        raise DeclarationEvidenceError("Неоднозначный объект XML метаданных.")
    props = _one(obj, ns + "Properties")
    assert props is not None
    return ns, obj, props


def _verified_xml(root: Path, relative: str, files: dict[str, dict[str, Any]]) -> tuple[Node, list[str]]:
    safe_relative(relative)
    expected = files.get(relative)
    if expected is None or expected["size"] > _MAX_XML_BYTES:
        raise DeclarationEvidenceError("XML не включён в манифест или превышает границу разбора.")
    try:
        raw = read_verified_file(root.joinpath(*PurePosixPath(relative).parts))
    except (OSError, UnsafeExportPath) as exc:
        raise DeclarationEvidenceError("XML метаданных недоступен.") from exc
    if len(raw) != expected["size"] or hashlib.sha256(raw).hexdigest() != expected["sha256"]:
        raise DeclarationEvidenceError("XML метаданных не совпадает с квалифицированным срезом.")
    return _parse(raw)


def _register_name(value: str) -> bool:
    kind, sep, name = value.partition(".")
    return (
        sep == "."
        and kind in {"AccumulationRegister", "InformationRegister", "AccountingRegister", "CalculationRegister"}
        and name.isidentifier()
    )


def evidence_for_document(
    root: Path, document: object, capture: dict[str, Any], *, document_owners: set[str] | None = None
) -> dict[str, list[dict[str, Any]]]:
    """Return every qualifying item for each register, retaining distinct sources.

    A missing/ambiguous source is not silently ignored: any ambiguity about the
    target across the declared configurations aborts attachment. Duplicate item
    declarations remain separate candidates; collector attaches only a singleton.
    Optionally return the verified document owner prefixes in a caller-supplied
    set. Only publish owners after the entire XML pass succeeds. An Adopted
    document can have valid identity without its own RegisterRecords.
    """
    if not isinstance(document, str) or not document.startswith("Document."):
        raise DeclarationEvidenceError("Ожидается полное имя документа.")
    name = document.removeprefix("Document.")
    if not name.isidentifier():
        raise DeclarationEvidenceError("Имя документа не является однозначным идентификатором.")
    if capture.get("completeness_confirmed") is not True or capture.get("status") != "ok":
        raise DeclarationEvidenceError("Квалифицированный capture отсутствует.")
    files = {row["path"]: row for row in capture["manifest"]["files"]}
    owners = [("", None)] + [(row["path"], row["name"]) for row in capture["declaration"]["active_extensions"]]
    evidence: dict[str, list[dict[str, Any]]] = {}
    verified_owners: set[str] = set()
    for prefix, extension_name in owners:
        directory = prefix + "/" if prefix else ""
        config, _ = _verified_xml(root, directory + "Configuration.xml", files)
        ns, config_object, config_props = _object(config, "Configuration")
        config_name = _one(config_props, ns + "Name")
        assert config_name is not None
        if not config_name.value or (extension_name is not None and config_name.value != extension_name):
            raise DeclarationEvidenceError("Фактическое имя конфигурации не совпало с декларацией.")
        children = _one(config_object, ns + "ChildObjects")
        assert children is not None
        members = [child.value for child in children.children if child.name == ns + "Document"]
        matches = [member for member in members if member.casefold() == name.casefold()]
        relative = directory + "Documents/" + name + ".xml"
        # Both index membership and physical source must agree; case alias or an
        # unlisted physical source cannot establish ownership.
        path_matches = [path for path in files if path.casefold() == relative.casefold()]
        if not matches and not path_matches:
            continue
        if matches != [name] or path_matches != [relative]:
            raise DeclarationEvidenceError("Документ неоднозначен или XML и ChildObjects не согласованы.")
        doc, lines = _verified_xml(root, relative, files)
        doc_ns, _, properties = _object(doc, "Document")
        doc_name = _one(properties, doc_ns + "Name")
        assert doc_name is not None
        if doc_name.value != name:
            raise DeclarationEvidenceError("Имя документа в XML не совпало с запрошенным.")
        verified_owners.add(prefix)
        records = _one(properties, doc_ns + "RegisterRecords", optional=True)
        if records is None:
            continue
        if "".join(records.text).strip():
            raise DeclarationEvidenceError("Неоднозначное содержимое RegisterRecords.")
        for item in records.children:
            if item.name != _READABLE + "}Item" or item.children:
                raise DeclarationEvidenceError("Неподдерживаемый элемент RegisterRecords.")
            xsi_type = item.attrs.get(_XSI + "}type", "")
            type_prefix, colon, type_name = xsi_type.partition(":")
            if (
                not colon
                or type_name != "MDObjectRef"
                or item.namespaces.get(type_prefix) != _READABLE
                or not _register_name(item.value)
            ):
                raise DeclarationEvidenceError("Неоднозначная ссылка на регистр в XML.")
            quote = "\n".join(lines[item.start - 1 : item.end])
            if not quote.strip():
                raise DeclarationEvidenceError("Не удалось определить точную цитату XML.")
            evidence.setdefault(item.value, []).append(
                {
                    "evidence_kind": EVIDENCE_KIND,
                    "owner": "extension" if extension_name is not None else "base",
                    "extension_name": prefix,
                    "module": MODULE_NAME,
                    "path": relative,
                    "line_start": item.start,
                    "line_end": item.end,
                    "quote": quote,
                }
            )
    if not verified_owners:
        raise DocumentAbsentError("Запрошенный документ отсутствует во всех конфигурациях квалифицированного среза.")
    if document_owners is not None:
        document_owners.update(verified_owners)
    return evidence


def attach(draft: dict[str, Any], evidence: dict[str, list[dict[str, Any]]]) -> None:
    # The profile is just one index projection. The frozen Designer XML can
    # supply an omitted declaration, never a confirmed write or accepted item.
    existing = {item.get("register") for item in draft["findings"] if item.get("kind") == "register_declaration"}
    for index, name in enumerate(sorted(evidence.keys() - existing), 1):
        draft["findings"].append(
            {"id": f"xml-register-{index:03d}", "kind": "register_declaration", "register": name, "status": "draft"}
        )
        draft["limits"]["source_gaps"].append(
            {
                "what": name,
                "note": "Объявление присутствует в квалифицированном XML, но не в списке регистров профиля MCP.",
            }
        )
    for item in draft["findings"]:
        if item.get("kind") != "register_declaration":
            continue
        candidates = evidence.get(item["register"], [])
        if len(candidates) != 1:
            draft["limits"]["source_gaps"].append(
                {
                    "what": item["register"],
                    "note": "XML-объявление отсутствует или неоднозначно в квалифицированном срезе; ссылка не присоединена.",
                }
            )
            continue
        item.update(candidates[0])
        for gap in draft["limits"]["source_gaps"]:
            if gap.get("what") == item["register"] and "Владелец, путь и цитата в ответе отсутствуют" in gap.get("note", ""):
                gap["note"] = (
                    "Профиль MCP сообщил имя регистра, но не источник. "
                    "Точная XML-цитата присоединена из квалифицированного среза; смысл требует решения оператора."
                )
        item["review_note"] = "Точная декларация XML, не доказательство исполнения или фактической записи."
