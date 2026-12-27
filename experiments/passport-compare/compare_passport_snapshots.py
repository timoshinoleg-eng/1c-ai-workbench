# SPDX-FileCopyrightText: 2026 1c-ai-workbench contributors
# SPDX-License-Identifier: MIT

"""Сравнить два снимка паспорта проведения одного документа.

Read-only эксперимент. Не читает журнал решений, не финализирует паспорт и не
ставит подтверждение. Спецификация: experiments/passport-compare/SPEC.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import defaultdict
from contextlib import suppress
from pathlib import Path
from typing import Any

SEMANTIC_ALGORITHM = "passport-compare-semantic-v1"
EVIDENCE_ALGORITHM = "passport-compare-evidence-v1"
FINDINGS_SCHEMA = "1c-document-passport-findings"
LINK_SCHEMA = "1c-document-passport-link-check"
MANIFEST_SCHEMA = "1c-document-passport-citation-files"
COMPARISON_SCHEMA = "1c-passport-snapshot-comparison"
PROVENANCE = {"operator-reviewed-findings", "imported-unreviewed"}
REGISTER_KINDS = {
    "AccumulationRegister",
    "InformationRegister",
    "AccountingRegister",
    "CalculationRegister",
}
CLASS_BY_KIND = {
    "direct_write": "direct_write",
    "direct_write_candidate": "direct_write",
    "register_declaration": "register_declaration",
    "dynamic_call": "dynamic_call",
    "dynamic_call_candidate": "dynamic_call",
    "subscription_handler": "subscription_handler",
    "subscription_handler_candidate": "subscription_handler",
    "extension_intercept": "extension_intercept",
    "extension_intercept_candidate": "extension_intercept",
    "manual_review": "manual_review",
    "manual_review_candidate": "manual_review",
    "unclassified": "unclassified",
}
KEYED_CLASSES = {"direct_write", "dynamic_call", "register_declaration", "subscription_handler"}
INCOMPLETE_SNIPPETS = (
    "truncated: true",
    "выдача неполна",
    "complete: false",
    "Полнота ответа не установлена",
    "Показаны не все совпадения",
    "Список находок неполный",
    "неполный",
    "полнота требует сверки",
    "не полный граф",
    "не доказательство отсутствия",
    "не является утверждением",
    "не встретился",
)
DISPOSITION_ORDER = {
    "matched_unchanged_evidence": 0,
    "matched_changed_evidence": 1,
    "new_observation": 2,
    "not_observed_in_current_output": 3,
    "review_required": 4,
}
LIMITS = [
    "SHA-256 связывает байты переданных артефактов, а не смысл BSL и не факт проведения.",
    "Совпадение смыслового ключа не является подтверждением записи.",
    "Отсутствие наблюдения в записанной выдаче не утверждается как удаление кода или движения.",
    "Журнал экспертных решений не читался и не переносился.",
    "Предварительный манифест перечисляет только заявленные цитируемые файлы, не всю выгрузку.",
    "Файл citation-files не является квалифицированным манифестом всей выгрузки.",
    "Пустой список пробелов не доказывает полноту индекса.",
]
MAX_BYTES = 8_000_000


class CompareError(ValueError):
    """Вход или запись не соответствуют контракту эксперимента."""


def canonical(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def semantic_id(key: dict[str, Any]) -> str:
    return "semv1_" + hashlib.sha256(canonical(key)).hexdigest()


def evidence_digest(evidence: dict[str, Any]) -> str:
    return "evv1_" + hashlib.sha256(canonical(evidence)).hexdigest()


def _identifier(value: object) -> str | None:
    if isinstance(value, str) and value.isidentifier():
        return value
    return None


def _exact_register(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    kind, separator, name = value.partition(".")
    if separator != "." or kind not in REGISTER_KINDS or not name.isidentifier():
        return None
    return value


def _line(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _relative(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or "\\" in text or text.startswith("/") or ".." in text.split("/"):
        return None
    if any(part == "" for part in text.split("/")):
        return None
    return text


def _parse_path(path: str) -> dict[str, str] | None:
    parts = path.split("/")
    if parts[0] == "extensions":
        if len(parts) < 3 or _identifier(parts[1]) is None:
            return None
        owner = parts[1]
        parts = parts[2:]
    else:
        owner = ""
    if (
        len(parts) == 4
        and parts[0] == "Documents"
        and parts[2] == "Ext"
        and parts[3] in {"ObjectModule.bsl", "ManagerModule.bsl"}
    ):
        document = _identifier(parts[1])
        if document is None:
            return None
        kind = "ObjectModule" if parts[3] == "ObjectModule.bsl" else "ManagerModule"
        return {"owner": owner, "module": f"Document.{document}.{kind}"}
    if len(parts) == 4 and parts[0] == "CommonModules" and parts[2] == "Ext" and parts[3] == "Module.bsl":
        name = _identifier(parts[1])
        if name is None:
            return None
        return {"owner": owner, "module": f"CommonModule.{name}"}
    if len(parts) == 2 and parts[0] == "Documents" and parts[1].endswith(".xml"):
        document = _identifier(parts[1][: -len(".xml")])
        if document is None:
            return None
        return {"owner": owner, "metadata": f"Document.{document}"}
    return None


def _claimed_owner(item: dict[str, Any]) -> str | None:
    owner = item.get("owner")
    extension_name = item.get("extension_name", "")
    if extension_name is None:
        extension_name = ""
    if owner == "base" and extension_name == "":
        return "base"
    if owner == "extension" and isinstance(extension_name, str):
        # The collector emits the canonical prefix; older findings used the
        # bare name. Both still require exact agreement with the parsed path.
        name = extension_name.removeprefix("extensions/")
        if _identifier(name) is not None:
            return f"extension:{name}"
    return None


def _owner_agrees(claimed: str, parsed: dict[str, str]) -> bool:
    path_owner = parsed["owner"]
    if claimed == "base":
        return path_owner == ""
    return claimed == f"extension:{path_owner}"


def _status(block: object) -> str | None:
    if isinstance(block, dict) and isinstance(block.get("status"), str):
        return block["status"]
    return None


def _link_problem(side: dict[str, Any], prepared: dict[str, Any]) -> str | None:
    link, item = prepared["link"], prepared["item"]
    if any(_status(link.get(field)) != "match" for field in ("text", "files", "owner")):
        return "unverified_link_status"
    # A status cannot make an impossible citation valid. The upstream
    # link checker would not emit match for these ranges or quotes.
    start, end, quote = _line(item.get("line_start")), _line(item.get("line_end")), item.get("quote")
    if start is None or end is None or start < 1 or end < start or not isinstance(quote, str) or not quote.strip():
        return "inconsistent_link_evidence"
    normalized = quote.replace("\r\n", "\n")
    if "\r" in normalized or ("\r\n" in quote and "\n" in quote.replace("\r\n", "")):
        return "inconsistent_link_evidence"
    if end - start + 1 != len(normalized.split("\n")):
        return "inconsistent_link_evidence"
    # Historical unbound link-checks can be compared as recorded evidence,
    # never as bytes. A *bound* manifest missing the cited path contradicts
    # files.status=match (the real checker would emit not_listed).
    if side["manifest_binding"] == "bound" and _cited_sha(side, item) is None:
        return "inconsistent_link_evidence"
    return None


def _citation_path(container: dict[str, Any]) -> object:
    value = container.get("path")
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return ("non-string", type(value).__name__)


def _document_name(full_name: str) -> str | None:
    if not full_name.startswith("Document."):
        return None
    name = full_name.removeprefix("Document.")
    if not name.isidentifier() or name != full_name.split(".", 1)[1]:
        return None
    return name


def _load_json(path: Path, raw: bytes) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CompareError(f"{path.name}: файл не является строгим UTF-8.") from exc

    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise CompareError(f"{path.name}: ключ JSON повторяется: {key!r}.")
            result[key] = value
        return result

    def no_constants(token: str) -> None:
        raise CompareError(f"{path.name}: недопустимая JSON-константа {token!r}.")

    try:
        payload = json.loads(text, object_pairs_hook=no_duplicates, parse_constant=no_constants)
    except json.JSONDecodeError as exc:
        raise CompareError(f"{path.name}: файл не является JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise CompareError(f"{path.name}: корень JSON должен быть объектом.")
    return payload


def _read_input(path: Path) -> bytes:
    candidate = path if path.is_absolute() else Path.cwd() / path
    current = Path(candidate.anchor)
    rest = candidate.parts[1:] if candidate.anchor else candidate.parts
    for part in rest:
        current = current / part
        if current.is_symlink():
            raise CompareError(f"символическая ссылка не поддерживается: {current}")
    if not candidate.is_file():
        raise CompareError(f"вход не является обычным файлом: {path}")
    raw = candidate.read_bytes()
    if len(raw) > MAX_BYTES:
        raise CompareError(f"{path.name}: файл больше допустимого размера эксперимента.")
    return raw


def _sha256_field(value: object, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdefABCDEF" for char in value):
        raise CompareError(f"{label} должен быть SHA-256 в шестнадцатеричном виде.")
    return value.lower()


def _search_incomplete(limits: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    closed = limits.get("closed_modules")
    gaps = limits.get("source_gaps")
    if not isinstance(closed, list) or not isinstance(gaps, list):
        raise CompareError("limits.closed_modules и limits.source_gaps должны быть массивами.")
    if closed:
        reasons.append("closed_modules")
    for gap in gaps:
        note = gap.get("note") if isinstance(gap, dict) else None
        if not isinstance(gap, dict) or not isinstance(note, str) or any(snippet in note for snippet in INCOMPLETE_SNIPPETS):
            reasons.append("source_gap_incompleteness")
            break
    return reasons


def _evidence(item: dict[str, Any], link: dict[str, Any], cited_sha: str | None, include_sha: bool) -> dict[str, Any]:
    evidence: dict[str, Any] = {
        "algorithm": EVIDENCE_ALGORITHM,
        "line_end": _line(item.get("line_end")),
        "line_start": _line(item.get("line_start")),
        "link_files_status": _status(link.get("files")),
        "link_owner_status": _status(link.get("owner")),
        "link_text_status": _status(link.get("text")),
        "path": item.get("path") if isinstance(item.get("path"), str) else None,
        "procedure": item.get("procedure") if isinstance(item.get("procedure"), str) else None,
        "quote": item.get("quote") if isinstance(item.get("quote"), str) else None,
        "register": item.get("register") if isinstance(item.get("register"), str) else None,
    }
    if include_sha:
        evidence["cited_file_sha256"] = cited_sha
    return evidence


def _partial(item: dict[str, Any], observation_class: str | None, parsed: dict[str, str] | None) -> dict[str, str]:
    partial: dict[str, str] = {}
    if observation_class is not None:
        partial["class"] = observation_class
    if parsed is not None and "module" in parsed:
        partial["module"] = parsed["module"]
    procedure = _identifier(item.get("procedure"))
    if procedure is not None:
        partial["procedure"] = procedure
    register = _exact_register(item.get("register"))
    if register is not None:
        partial["register"] = register
    return partial


def _subscription_source_ok(item: dict[str, Any], document: str, document_name: str) -> bool:
    allowed = {document, f"cfg:DocumentObject.{document_name}"}
    source = item.get("source")
    matched = item.get("matched_source")
    return (isinstance(source, str) and source in allowed) or (isinstance(matched, str) and matched in allowed)


def _classify(item: dict[str, Any], link: dict[str, Any], document: str, document_name: str) -> dict[str, Any]:
    kind = item.get("kind")
    observation_class = CLASS_BY_KIND.get(kind) if isinstance(kind, str) else None
    path = _relative(item.get("path"))
    parsed = _parse_path(path) if path is not None else None
    claimed = _claimed_owner(item)
    owner_status = _status(link.get("owner"))
    prepared: dict[str, Any] = {
        "local_id": item["id"].strip(),
        "source_status": item.get("status") if isinstance(item.get("status"), str) else None,
        "observation_class": observation_class,
        "key": None,
        "failure": None,
        "identity_status": "insufficient",
        "partial": _partial(item, observation_class, parsed),
    }
    if observation_class not in KEYED_CLASSES:
        prepared["failure"] = "identity_insufficient"
        return prepared
    if owner_status != "match":
        prepared["identity_status"] = "owner_unresolved"
        prepared["failure"] = "owner_unresolved"
        return prepared
    if claimed is None or parsed is None:
        prepared["identity_status"] = "owner_unresolved"
        prepared["failure"] = "owner_unresolved"
        return prepared
    if not _owner_agrees(claimed, parsed):
        prepared["identity_status"] = "owner_unresolved"
        prepared["failure"] = "owner_path_conflict"
        return prepared
    procedure = _identifier(item.get("procedure"))
    register = _exact_register(item.get("register"))
    subject: dict[str, str] | None = None
    failure = None
    if observation_class == "direct_write":
        if "module" not in parsed or procedure is None:
            failure = "identity_insufficient"
        elif register is None:
            failure = "register_name_not_exact"
        else:
            subject = {"module": parsed["module"], "procedure": procedure, "register": register}
    elif observation_class == "dynamic_call":
        if "module" not in parsed or procedure is None:
            failure = "identity_insufficient"
        else:
            subject = {"module": parsed["module"], "procedure": procedure}
    elif observation_class == "register_declaration":
        metadata = parsed.get("metadata")
        if metadata != document:
            failure = "identity_insufficient"
        elif register is None:
            failure = "register_name_not_exact"
        else:
            subject = {"metadata": metadata, "register": register}
    else:
        handler_module = item.get("handler_module")
        handler_proc = item.get("handler_proc")
        module = parsed.get("module")
        unresolved = item.get("handler_resolution") == "unresolved"
        module_disagrees = (
            isinstance(handler_module, str)
            and handler_module != ""
            and (module is None or module.split(".")[-1] != handler_module)
        )
        procedure_disagrees = isinstance(handler_proc, str) and handler_proc != "" and handler_proc != procedure
        if (
            unresolved
            or module is None
            or procedure is None
            or _identifier(item.get("subscription")) is None
            or _identifier(item.get("event")) is None
            or not _subscription_source_ok(item, document, document_name)
            or module_disagrees
            or procedure_disagrees
        ):
            failure = "identity_insufficient"
        else:
            subject = {
                "event": item["event"],
                "module": module,
                "procedure": procedure,
                "subscription": item["subscription"],
            }
    if failure is not None or subject is None:
        prepared["failure"] = failure or "identity_insufficient"
        return prepared
    prepared["identity_status"] = "unique"
    prepared["key"] = {
        "algorithm": SEMANTIC_ALGORITHM,
        "document": document,
        "observation_class": observation_class,
        "owner": claimed,
        "subject": subject,
    }
    return prepared


def _load_side(findings_path: Path, link_path: Path, manifest_path: Path) -> dict[str, Any]:
    findings_raw = _read_input(findings_path)
    link_raw = _read_input(link_path)
    manifest_raw = _read_input(manifest_path)
    findings = _load_json(findings_path, findings_raw)
    link = _load_json(link_path, link_raw)
    manifest = _load_json(manifest_path, manifest_raw)
    if findings.get("schema") != FINDINGS_SCHEMA or findings.get("schema_version") != 1:
        raise CompareError("Ожидается 1c-document-passport-findings версии 1.")
    if findings.get("provenance") not in PROVENANCE:
        raise CompareError("Неизвестное provenance находок.")
    snapshot = findings.get("snapshot")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("id"), str) or not snapshot["id"].strip():
        raise CompareError("snapshot.id должен быть непустой строкой.")
    if not isinstance(snapshot.get("reviewed_on"), str) or not snapshot["reviewed_on"].strip():
        raise CompareError("snapshot.reviewed_on должен быть непустой строкой.")
    obj = findings.get("object")
    if not isinstance(obj, dict) or not isinstance(obj.get("full_name"), str):
        raise CompareError("object.full_name должен быть строкой Document.<Имя>.")
    document = obj["full_name"]
    document_name = _document_name(document)
    if document_name is None:
        raise CompareError("object.full_name должен быть одним документом вида Document.<Имя>.")
    if not isinstance(findings.get("findings"), list):
        raise CompareError("findings должен быть массивом.")
    if not isinstance(findings.get("declared_registers"), list) or not isinstance(findings.get("extensions"), list):
        raise CompareError("declared_registers и extensions должны быть массивами.")
    limits = findings.get("limits")
    if not isinstance(limits, dict):
        raise CompareError("limits должен быть объектом.")
    for name in ("dynamic_calls", "closed_modules", "source_gaps", "configurator_steps"):
        if not isinstance(limits.get(name), list):
            raise CompareError(f"limits.{name} должен быть массивом.")
    incomplete = _search_incomplete(limits)
    if link.get("schema") != LINK_SCHEMA or link.get("schema_version") != 1:
        raise CompareError("Ожидается 1c-document-passport-link-check версии 1.")
    if not isinstance(link.get("scope"), dict):
        raise CompareError("link-check.scope должен быть объектом.")
    if manifest.get("schema") != MANIFEST_SCHEMA or manifest.get("schema_version") != 1:
        raise CompareError("Ожидается 1c-document-passport-citation-files версии 1.")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise CompareError("Манифест files должен быть объектом путь → SHA-256.")
    manifest_files: dict[str, str] = {}
    for raw_path, digest in files.items():
        relative = _relative(raw_path)
        sha = _sha256_field(digest, "хеш файла манифеста")
        if relative is None or sha is None:
            raise CompareError("Манифест содержит некорректный путь или SHA-256.")
        if relative in manifest_files:
            raise CompareError(f"Путь в манифесте повторяется: {relative}.")
        manifest_files[relative] = sha
    problem = None
    claimed_findings_sha = link.get("findings_sha256")
    if claimed_findings_sha is None:
        problem = "link_check_unbound"
    else:
        claimed_findings_sha = _sha256_field(claimed_findings_sha, "findings_sha256")
        if claimed_findings_sha != hashlib.sha256(findings_raw).hexdigest():
            problem = "findings_binding_mismatch"
    if problem is None and link.get("snapshot_id") != snapshot["id"]:
        problem = "link_check_snapshot_mismatch"
    if problem is None and link.get("provenance") != findings.get("provenance"):
        problem = "provenance_mismatch"
    if manifest.get("snapshot_id") != snapshot["id"] and problem is None:
        problem = "manifest_snapshot_mismatch"
    binding = link.get("evidence_binding")
    manifest_binding = "unbound"
    if binding is not None and not isinstance(binding, dict):
        raise CompareError("evidence_binding должен быть объектом.")
    if isinstance(binding, dict) and "manifest_sha256" in binding and binding.get("manifest_sha256") is not None:
        expected = _sha256_field(binding.get("manifest_sha256"), "evidence_binding.manifest_sha256")
        manifest_binding = "bound" if expected == hashlib.sha256(manifest_raw).hexdigest() else "mismatch"
        if manifest_binding == "mismatch" and problem is None:
            problem = "substituted_manifest"
    results = link.get("results")
    if not isinstance(results, list):
        raise CompareError("link-check.results должен быть массивом.")
    by_id: dict[str, dict[str, Any]] = {}
    for result in results:
        if not isinstance(result, dict) or not isinstance(result.get("id"), str) or not result["id"].strip():
            raise CompareError("Каждый результат link-check должен иметь непустой id.")
        result_id = result["id"].strip()
        if result_id in by_id:
            raise CompareError(f"Идентификатор link-check повторяется: {result_id}.")
        by_id[result_id] = result
    prepared_rows = []
    seen: set[str] = set()
    for item in findings["findings"]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"].strip():
            raise CompareError("Каждая находка должна быть объектом с непустым id.")
        if any(char in item["id"] for char in "\r\n"):
            raise CompareError("Идентификатор находки содержит перевод строки.")
        finding_id = item["id"].strip()
        if finding_id in seen:
            raise CompareError(f"Идентификатор находки повторяется: {finding_id}.")
        seen.add(finding_id)
        if finding_id not in by_id and problem is None:
            problem = "link_check_id_set_mismatch"
        elif finding_id in by_id and problem is None and _citation_path(item) != _citation_path(by_id[finding_id]):
            problem = "link_check_path_mismatch"
        link_row = by_id.get(finding_id, {"id": finding_id, "text": {}, "files": {}, "owner": {}})
        prepared_rows.append(_classify(item, link_row, document, document_name))
        prepared_rows[-1]["item"] = item
        prepared_rows[-1]["link"] = link_row
    if by_id.keys() != seen and problem is None:
        problem = "link_check_id_set_mismatch"
    return {
        "document": document,
        "snapshot_id": snapshot["id"],
        "findings_sha256": hashlib.sha256(findings_raw).hexdigest(),
        "link_check_sha256": hashlib.sha256(link_raw).hexdigest(),
        "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
        "manifest_binding": manifest_binding,
        "manifest_files": manifest_files,
        "search_incomplete": bool(incomplete),
        "search_incomplete_reasons": incomplete,
        "problem": problem,
        "rows": prepared_rows,
    }


def _side_public(side: dict[str, Any]) -> dict[str, Any]:
    return {
        "document": side["document"],
        "manifest_binding": side["manifest_binding"],
        "search_incomplete": side["search_incomplete"],
        "search_incomplete_reasons": side["search_incomplete_reasons"],
        "snapshot_id": side["snapshot_id"],
        "inputs": {
            "citation_files_sha256": side["manifest_sha256"],
            "findings_sha256": side["findings_sha256"],
            "link_check_sha256": side["link_check_sha256"],
        },
    }


def _pointer(prepared: dict[str, Any], evidence: dict[str, Any]) -> dict[str, Any]:
    return {
        "evidence_digest": evidence_digest(evidence),
        "local_id": prepared["local_id"],
        "source_status": prepared["source_status"],
    }


def _review_row(prepared: dict[str, Any], evidence: dict[str, Any], side_name: str, reason: str) -> dict[str, Any]:
    pointer = _pointer(prepared, evidence)
    row = _blank_row("review_required", "unknown", prepared["observation_class"])
    row["identity_status"] = prepared["identity_status"]
    row["review_reason"] = reason
    row["semantic_key"] = prepared["key"]
    row["semantic_id"] = (
        semantic_id(prepared["key"]) if prepared["key"] is not None and prepared["identity_status"] == "unique" else None
    )
    if prepared["key"] is not None and reason == "ambiguous_key":
        row["semantic_id"] = None
        row["semantic_key"] = None
        row["identity_status"] = "ambiguous"
        row["merge_forbidden"] = True
        row["blocked_key_fingerprint"] = hashlib.sha256(canonical(prepared["key"])).hexdigest()
    row["previous" if side_name == "previous" else "current"] = pointer
    return row


def _blank_row(disposition: str, certainty: str, observation_class: str | None) -> dict[str, Any]:
    return {
        "blocked_key_fingerprint": None,
        "certainty": certainty,
        "configuration_absence_unknown": True,
        "current": None,
        "deletion_asserted": False,
        "disposition": disposition,
        "evidence_delta": [],
        "file_bytes_compared": False,
        "identity_status": "unique",
        "merge_forbidden": False,
        "observation_class": observation_class,
        "previous": None,
        "review_reason": None,
        "semantic_id": None,
        "semantic_key": None,
    }


def _overlaps(partial: dict[str, str], key: dict[str, Any]) -> bool:
    if partial.get("class") != key.get("observation_class"):
        return False
    subject = key.get("subject")
    if not isinstance(subject, dict):
        return False
    compared: list[bool] = []
    for field in ("module", "procedure", "register"):
        if field in partial and field in subject:
            compared.append(partial[field] == subject[field])
    return len(compared) >= 2 and all(compared)


def _cited_sha(side: dict[str, Any], item: dict[str, Any]) -> str | None:
    if side["manifest_binding"] != "bound":
        return None
    path = item.get("path")
    if not isinstance(path, str):
        return None
    relative = _relative(path)
    if relative is None:
        return None
    return side["manifest_files"].get(relative)


def _build(previous: dict[str, Any], current: dict[str, Any]) -> tuple[dict[str, Any], int]:
    problem = previous["problem"] or current["problem"]
    same_document = previous["document"] == current["document"]
    if problem is None and not same_document:
        problem = "foreign_document"
    report = _report_shell(previous, current, problem)
    if problem is not None:
        return report, 2
    evidence_by_side = {"previous": previous, "current": current}
    prepared_evidence: dict[tuple[str, str], dict[str, Any]] = {}
    grouped: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    unkeyed: dict[str, list[dict[str, Any]]] = {"previous": [], "current": []}
    for side_name, side in evidence_by_side.items():
        for prepared in side["rows"]:
            cited = _cited_sha(side, prepared["item"])
            evidence = _evidence(prepared["item"], prepared["link"], cited, cited is not None)
            prepared_evidence[(side_name, prepared["local_id"])] = evidence
            if prepared["key"] is None:
                unkeyed[side_name].append(prepared)
            else:
                grouped[hashlib.sha256(canonical(prepared["key"])).hexdigest()].append((side_name, prepared))
    rows: list[dict[str, Any]] = []
    for _fingerprint, members in grouped.items():
        counts = {
            "previous": [prepared for side_name, prepared in members if side_name == "previous"],
            "current": [prepared for side_name, prepared in members if side_name == "current"],
        }
        if len(counts["previous"]) == 1 and len(counts["current"]) == 1:
            left = counts["previous"][0]
            right = counts["current"][0]
            left_evidence = prepared_evidence[("previous", left["local_id"])]
            right_evidence = prepared_evidence[("current", right["local_id"])]
            link_problem = _link_problem(previous, left) or _link_problem(current, right)
            if link_problem is not None:
                row = _blank_row("review_required", "unknown", left["observation_class"])
                row["review_reason"] = link_problem
                row["semantic_key"] = left["key"]
                row["semantic_id"] = semantic_id(left["key"])
                row["previous"] = _pointer(left, left_evidence)
                row["current"] = _pointer(right, right_evidence)
                rows.append(row)
                continue
            delta = sorted(
                key for key in set(left_evidence) | set(right_evidence) if left_evidence.get(key) != right_evidence.get(key)
            )
            disposition = "matched_unchanged_evidence" if not delta else "matched_changed_evidence"
            row = _blank_row(disposition, "recorded_pair", left["observation_class"])
            row["semantic_key"] = left["key"]
            row["semantic_id"] = semantic_id(left["key"])
            row["previous"] = _pointer(left, left_evidence)
            row["current"] = _pointer(right, right_evidence)
            row["evidence_delta"] = delta
            row["file_bytes_compared"] = (
                _cited_sha(previous, left["item"]) is not None and _cited_sha(current, right["item"]) is not None
            )
            rows.append(row)
            continue
        if len(counts["previous"]) > 1 or len(counts["current"]) > 1:
            for side_name, prepared in members:
                evidence = prepared_evidence[(side_name, prepared["local_id"])]
                rows.append(_review_row(prepared, evidence, side_name, "ambiguous_key"))
            continue
        side_name = "previous" if counts["previous"] else "current"
        other_name = "current" if side_name == "previous" else "previous"
        prepared = counts[side_name][0]
        other = evidence_by_side[other_name]
        evidence = prepared_evidence[(side_name, prepared["local_id"])]
        link_problem = _link_problem(evidence_by_side[side_name], prepared)
        if link_problem is not None:
            rows.append(_review_row(prepared, evidence, side_name, link_problem))
            continue
        if any(_overlaps(candidate["partial"], prepared["key"]) for candidate in unkeyed[other_name]):
            rows.append(_review_row(prepared, evidence, side_name, "possible_unkeyed_counterpart"))
            continue
        if other["search_incomplete"]:
            rows.append(_review_row(prepared, evidence, side_name, "incomplete_counterpart_output"))
            continue
        disposition = "not_observed_in_current_output" if side_name == "previous" else "new_observation"
        row = _blank_row(disposition, "absent_from_recorded_output", prepared["observation_class"])
        row["semantic_key"] = prepared["key"]
        row["semantic_id"] = semantic_id(prepared["key"])
        row["previous" if side_name == "previous" else "current"] = _pointer(prepared, evidence)
        rows.append(row)
    for side_name, prepared_list in unkeyed.items():
        for prepared in prepared_list:
            evidence = prepared_evidence[(side_name, prepared["local_id"])]
            rows.append(_review_row(prepared, evidence, side_name, prepared["failure"] or "identity_insufficient"))
    rows.sort(
        key=lambda row: (
            DISPOSITION_ORDER[row["disposition"]],
            row["semantic_id"] or "",
            row["blocked_key_fingerprint"] or "",
            row["review_reason"] or "",
            (row["previous"] or {}).get("local_id") or "",
            (row["current"] or {}).get("local_id") or "",
        )
    )
    report["rows"] = rows
    pairs = [row for row in rows if row["previous"] and row["current"]]
    report["file_bytes_compared"] = bool(pairs) and all(row["file_bytes_compared"] for row in pairs)
    report["counts"] = {name: sum(row["disposition"] == name for row in rows) for name in DISPOSITION_ORDER}
    return report, 0


def _report_shell(previous: dict[str, Any], current: dict[str, Any], problem: str | None) -> dict[str, Any]:
    document = previous["document"] if previous["document"] == current["document"] and problem is None else None
    return {
        "algorithm": {"evidence": EVIDENCE_ALGORITHM, "semantic": SEMANTIC_ALGORITHM},
        "applicable": problem is None,
        "auto_confirmed": 0,
        "code_deletion_asserted": False,
        "configuration_absence_unknown": True,
        "counts": dict.fromkeys(DISPOSITION_ORDER, 0),
        "decisions_carried": False,
        "deletion_asserted": False,
        "document": document,
        "file_bytes_compared": False,
        "limits": list(LIMITS),
        "movement_deletion_asserted": False,
        "refusal_reason": problem,
        "rows": [],
        "schema": COMPARISON_SCHEMA,
        "schema_version": 1,
        "sides": {"current": _side_public(current), "previous": _side_public(previous)},
    }


def _render(report: dict[str, Any]) -> str:
    lines = [
        "# Сравнение снимков паспорта проведения",
        "",
        "Эксперимент passport-compare-semantic-v1. Это не итоговый паспорт и не является подтверждением.",
        "",
        f"- Документ: {report['document'] or 'не сопоставлен'}",
        f"- Применимо: {'да' if report['applicable'] else 'нет'}",
        f"- Отказ: {report['refusal_reason'] or 'нет'}",
        "- автоподтверждений: 0",
        "- Журнал решений не переносился.",
        "- Удаление кода или движения не утверждается.",
        "- Файл citation-files не является квалифицированным манифестом всей выгрузки.",
        f"- file_bytes_compared по всему отчёту: {'да' if report['file_bytes_compared'] else 'нет'}.",
        "- SHA-256 цитируемого файла сравнивается только по строке, где он реально есть в связанном citation-files.",
    ]
    for side_name in ("previous", "current"):
        inputs = report["sides"][side_name]["inputs"]
        lines.append(f"- SHA-256 {side_name} findings: {inputs['findings_sha256']}")
        lines.append(f"- SHA-256 {side_name} link-check: {inputs['link_check_sha256']}")
        lines.append(f"- SHA-256 {side_name} citation-files: {inputs['citation_files_sha256']}")
    lines.extend(
        [
            "",
            "Отсутствие наблюдения в записанной выдаче не утверждается как удаление кода или движения.",
            "",
        ]
    )
    for row in report["rows"]:
        previous = (row["previous"] or {}).get("local_id")
        current = (row["current"] or {}).get("local_id")
        lines.append(
            f"- `{row['disposition']}` {row['observation_class'] or 'без класса'} "
            f"previous={previous or '—'} current={current or '—'} "
            f"semantic_id={row['semantic_id'] or 'null'} reason={row['review_reason'] or 'нет'}"
        )
    lines.extend(["", "## Пределы", ""])
    lines.extend(f"- {item}" for item in report["limits"])
    lines.append("")
    return "\n".join(lines)


def _write_exclusive(path: Path, data: bytes) -> None:
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    descriptor = os.open(os.fspath(path), flags, 0o600)
    try:
        view = memoryview(data)
        while view:
            written = os.write(descriptor, view)
            if written == 0:
                raise OSError(f"Запись в {path.name} не продвинулась")
            view = view[written:]
    except Exception:
        os.close(descriptor)
        with suppress(FileNotFoundError):
            os.unlink(path)
        raise
    os.close(descriptor)


def _cleanup(directory: Path, paths: list[Path]) -> None:
    for path in paths:
        with suppress(FileNotFoundError):
            os.unlink(path)
    with suppress(OSError):
        os.rmdir(directory)


def execute(
    previous_findings: Path,
    previous_link: Path,
    previous_manifest: Path,
    current_findings: Path,
    current_link: Path,
    current_manifest: Path,
    output_dir: Path,
) -> int:
    previous = _load_side(previous_findings, previous_link, previous_manifest)
    current = _load_side(current_findings, current_link, current_manifest)
    report, code = _build(previous, current)
    payload = (json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    markdown = _render(report).encode("utf-8")
    try:
        os.mkdir(output_dir)
    except FileExistsError as exc:
        raise CompareError("выходной каталог уже существует; повторный запуск его не меняет.") from exc
    json_path = output_dir / "comparison.json"
    md_path = output_dir / "comparison.md"
    try:
        _write_exclusive(json_path, payload)
        _write_exclusive(md_path, markdown)
    except Exception:
        _cleanup(output_dir, [json_path, md_path])
        raise
    print(f"COMPARISON_JSON={json_path}")
    print(f"COMPARISON_MD={md_path}")
    return code


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Сравнить два read-only снимка паспорта проведения одного документа.")
    parser.add_argument("--previous-findings", required=True, type=Path)
    parser.add_argument("--previous-link-check", required=True, type=Path)
    parser.add_argument("--previous-manifest", required=True, type=Path)
    parser.add_argument("--current-findings", required=True, type=Path)
    parser.add_argument("--current-link-check", required=True, type=Path)
    parser.add_argument("--current-manifest", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_args(argv)
        return execute(
            args.previous_findings,
            args.previous_link_check,
            args.previous_manifest,
            args.current_findings,
            args.current_link_check,
            args.current_manifest,
            args.output_dir,
        )
    except CompareError as exc:
        print(f"ERROR={exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"ERROR={exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
