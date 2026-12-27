# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "31_check_passport_links.py"
FIXTURES = ROOT / "tests" / "fixtures" / "document-passport"
PUBLIC_FINDINGS = FIXTURES / "prihod-tovara.findings.json"
PUBLIC_EXPORT = FIXTURES / "export"
PUBLIC_MANIFEST = FIXTURES / "citation-files.json"
PUBLIC_MODULE_MAP = FIXTURES / "module-map.json"
PUBLIC_EXAMPLE = FIXTURES / "prihod-tovara.link-check.json"
SAVED_PROFILE = ROOT / "tests" / "fixtures" / "passport-mcp" / "get_object_profile.stdio.json"
PROFILE_TO_MAP = ROOT / "scripts" / "32_profile_to_module_map.py"
STDIO_EXPORT = ROOT / "tools/cc-1c-skills/tests/skills/cases/cfe-patch-method/snapshots/document-manager"
STDIO_PATH = "ext/Documents/ПриходТоваров/Ext/ManagerModule.bsl"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


checker = _load("passport_link_check", MODULE_PATH)


def _finding(**changes: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": "f1",
        "kind": "direct_write",
        "status": "draft",
        "owner": "base",
        "extension_name": "",
        "module": "ObjectModule",
        "procedure": "ОбработкаПроведения",
        "path": "Documents/ПриходТовара/Ext/ObjectModule.bsl",
        "line_start": 2,
        "line_end": 3,
        "register": "AccumulationRegister.ОстаткиТоваров",
        "quote": "Первая строка;\nВторая строка;",
    }
    item.update(changes)
    return item


def _payload(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "1c-document-passport-findings",
        "schema_version": 1,
        "provenance": "imported-unreviewed",
        "snapshot": {"id": "synthetic-links", "reviewed_on": "2026-12-21"},
        "object": {"full_name": "Document.ПриходТовара"},
        "declared_registers": [],
        "extensions": [],
        "findings": [item],
        "limits": {
            "dynamic_calls": [],
            "closed_modules": [],
            "source_gaps": [],
            "configurator_steps": ["Проверить вручную."],
        },
    }


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def _inputs(
    tmp_path: Path, item: dict[str, Any] | None = None, content: bytes | None = None
) -> tuple[Path, Path, dict[str, Any]]:
    findings = tmp_path / "findings.json"
    export = tmp_path / "export"
    source = export / "Documents" / "ПриходТовара" / "Ext" / "ObjectModule.bsl"
    source.parent.mkdir(parents=True)
    source.write_bytes(
        content
        if content is not None
        else "Процедура ОбработкаПроведения()\nПервая строка;\nВторая строка;\nКонецПроцедуры\n".encode()
    )
    payload = _payload(item or _finding())
    _write_json(findings, payload)
    return findings, export, payload


def _manifest(tmp_path: Path, export: Path, relative: str, *, content: bytes | None = None) -> Path:
    source = export / Path(relative)
    blob = source.read_bytes() if content is None else content
    path = tmp_path / "manifest.json"
    _write_json(
        path,
        {
            "schema": "1c-document-passport-citation-files",
            "schema_version": 1,
            "snapshot_id": "synthetic-links",
            "files": {relative: hashlib.sha256(blob).hexdigest()},
        },
    )
    return path


def _module_map(tmp_path: Path, candidates: list[dict[str, str]] | None = None) -> Path:
    path = tmp_path / "modules.json"
    _write_json(
        path,
        {
            "modules": (
                candidates
                if candidates is not None
                else [{"code_path": _finding()["path"], "extension_name": "", "module_type": "ObjectModule"}]
            )
        },
    )
    return path


def _row(report: dict[str, Any], finding_id: str = "f1") -> dict[str, Any]:
    return next(item for item in report["results"] if item["id"] == finding_id)


def test_exact_match_has_independent_file_and_owner_statuses(tmp_path: Path) -> None:
    findings, export, payload = _inputs(tmp_path)
    original = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    report = checker.check_links(findings, export, _manifest(tmp_path, export, _finding()["path"]), _module_map(tmp_path))
    row = _row(report)
    assert row["text"]["status"] == "match"
    assert row["files"]["status"] == "match"
    assert row["owner"]["status"] == "match"
    assert report["scope"]["whole_export_verified"] is False
    assert report["scope"]["manifest_coverage"] == "listed_cited_files_only"
    assert report["provenance"] == "imported-unreviewed"
    assert json.dumps(payload, ensure_ascii=False, sort_keys=True) == original


def test_findings_sha256_uses_the_same_exact_bytes_that_are_decoded(tmp_path: Path, monkeypatch: Any) -> None:
    findings, export, _ = _inputs(tmp_path)
    original = findings.read_bytes()
    reads = 0
    real_read_verified = checker.read_verified_file

    def observing_read_verified(path: Path) -> bytes:
        nonlocal reads
        if path == findings:
            reads += 1
        return real_read_verified(path)

    monkeypatch.setattr(checker, "read_verified_file", observing_read_verified)
    first = checker.check_links(findings, export)
    assert reads == 1
    assert first["schema_version"] == 1
    assert first["findings_sha256"] == hashlib.sha256(original).hexdigest()

    findings.write_bytes(original.replace(b"\n", b"\r\n"))
    second = checker.check_links(findings, export)
    assert second["findings_sha256"] == hashlib.sha256(findings.read_bytes()).hexdigest()
    assert second["findings_sha256"] != first["findings_sha256"]
    assert second["results"] == first["results"]


def test_unique_shifted_quote_reports_its_actual_range(tmp_path: Path) -> None:
    content = "0\n1\n2\n3\n4\nПервая строка;\nВторая строка;\n7\n".encode()
    findings, export, _ = _inputs(tmp_path, content=content)
    row = _row(checker.check_links(findings, export))
    assert row["text"]["status"] == "lines_mismatch"
    assert row["text"]["actual_line_start"] == 6
    assert row["text"]["actual_line_end"] == 7
    assert row["files"]["status"] == "not_checked"
    assert row["owner"]["status"] == "not_checked"


def test_repeated_quote_never_suggests_a_new_line(tmp_path: Path) -> None:
    content = "Первая строка;\nВторая строка;\n\nПервая строка;\nВторая строка;\n".encode()
    findings, export, _ = _inputs(tmp_path, content=content)
    row = _row(checker.check_links(findings, export))
    assert row["text"]["status"] == "ambiguous_quote"
    assert "actual_line_start" not in row["text"]
    assert "actual_line_end" not in row["text"]
    assert "не" in row["text"]["message"].casefold()


def test_changed_file_reports_text_and_manifest_mismatch(tmp_path: Path) -> None:
    findings, export, _ = _inputs(tmp_path)
    original = (export / Path(_finding()["path"])).read_bytes()
    manifest = _manifest(tmp_path, export, _finding()["path"], content=original)
    (export / Path(_finding()["path"])).write_bytes(
        "Процедура ОбработкаПроведения()\nИзменено;\nИначе;\nКонецПроцедуры\n".encode()
    )
    row = _row(checker.check_links(findings, export, manifest))
    assert row["text"]["status"] == "content_mismatch"
    assert row["files"]["status"] == "mismatch"
    assert "не" in row["files"]["message"].casefold()


def test_missing_file_does_not_claim_absence_from_configuration(tmp_path: Path) -> None:
    findings, export, _ = _inputs(tmp_path)
    (export / Path(_finding()["path"])).unlink()
    row = _row(checker.check_links(findings, export))
    assert row["text"]["status"] == "file_not_found"
    assert row["files"]["status"] == "not_checked"
    assert "не доказательство" in row["text"]["message"]


def test_owner_is_not_checked_without_a_module_map(tmp_path: Path) -> None:
    findings, export, _ = _inputs(tmp_path)
    row = _row(checker.check_links(findings, export))
    assert row["text"]["status"] == "match"
    assert row["owner"] == {
        "status": "not_checked",
        "message": "Карта модулей не передана: владелец не проверен.",
    }


def test_two_owner_candidates_are_ambiguous_even_when_operator_named_one(tmp_path: Path) -> None:
    findings, export, _ = _inputs(tmp_path)
    modules = _module_map(
        tmp_path,
        [
            {"code_path": _finding()["path"], "extension_name": "", "module_type": "ObjectModule"},
            {"code_path": _finding()["path"], "extension_name": "Расш_Склад", "module_type": "ObjectModule"},
        ],
    )
    row = _row(checker.check_links(findings, export, module_map_path=modules))
    assert row["text"]["status"] == "match"
    assert row["owner"]["status"] == "ambiguous"
    assert "не" in row["owner"]["message"].casefold()


def test_single_owner_candidate_can_disagree_with_the_declaration(tmp_path: Path) -> None:
    findings, export, _ = _inputs(tmp_path, _finding(owner="extension", extension_name="Расш_Склад"))
    row = _row(checker.check_links(findings, export, module_map_path=_module_map(tmp_path)))
    assert row["owner"]["status"] == "mismatch"


def test_lone_cr_requires_local_review_and_no_new_coordinates(tmp_path: Path) -> None:
    content = "Процедура ОбработкаПроведения()\rПервая строка;\rВторая строка;\rКонецПроцедуры".encode()
    findings, export, _ = _inputs(tmp_path, content=content)
    row = _row(checker.check_links(findings, export))
    assert row["text"]["status"] == "needs_local_review"
    assert "Конфигуратор" in row["text"]["message"]
    assert "actual_line_start" not in row["text"]
    assert "actual_line_end" not in row["text"]


def test_mixed_crlf_and_lf_require_local_review_and_no_new_coordinates(tmp_path: Path) -> None:
    content = "Процедура ОбработкаПроведения()\r\nПервая строка;\nВторая строка;\r\nКонецПроцедуры\n".encode()
    findings, export, _ = _inputs(tmp_path, content=content)
    row = _row(checker.check_links(findings, export))
    assert row["text"]["status"] == "needs_local_review"
    assert "смешан" in row["text"]["message"].casefold()
    assert "actual_line_start" not in row["text"]


def test_pure_crlf_is_compared_without_guessing_mixed_line_endings(tmp_path: Path) -> None:
    content = "Процедура ОбработкаПроведения()\r\nПервая строка;\r\nВторая строка;\r\nКонецПроцедуры\r\n".encode()
    findings, export, _ = _inputs(tmp_path, content=content)
    row = _row(checker.check_links(findings, export))
    assert row["text"]["status"] == "match"


def test_manifest_does_not_claim_unlisted_or_whole_export_coverage(tmp_path: Path) -> None:
    findings, export, _ = _inputs(tmp_path)
    manifest = _manifest(tmp_path, export, "Documents/Другой.bsl", content=b"other")
    report = checker.check_links(findings, export, manifest)
    row = _row(report)
    assert row["files"]["status"] == "not_listed"
    assert report["scope"]["whole_export_verified"] is False
    assert report["scope"]["manifest_coverage"] == "listed_cited_files_only"


@pytest.mark.parametrize("bad_path", ["../outside.bsl", "Documents/../../outside.bsl", "C:/outside.bsl", "/outside.bsl"])
def test_non_relative_or_escaping_paths_are_rejected(tmp_path: Path, bad_path: str) -> None:
    findings, export, _ = _inputs(tmp_path, _finding(path=bad_path))
    row = _row(checker.check_links(findings, export))
    assert row["text"]["status"] == "invalid_reference"
    assert row["files"]["status"] == "invalid_reference"
    assert row["owner"]["status"] == "invalid_reference"


def test_resolved_junction_escape_is_rejected_on_windows(tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("Windows directory junction проверяется только на Windows")
    findings, export, _ = _inputs(tmp_path)
    outside = tmp_path / "outside"
    (outside / "Documents" / "ПриходТовара" / "Ext").mkdir(parents=True)
    source = export / Path(_finding()["path"])
    target = outside / Path(_finding()["path"])
    source.replace(target)
    (export / "Documents").rename(export / "Documents-empty")
    linked = export / "Documents"
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(linked), str(outside / "Documents")],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    row = _row(checker.check_links(findings, export))
    assert row["text"]["status"] == "invalid_reference"
    assert "корен" in row["text"]["message"].casefold()


def test_cli_refuses_to_write_a_report_inside_the_export(tmp_path: Path, capsys: Any) -> None:
    findings, export, _ = _inputs(tmp_path)
    output = export / "link-check.json"
    exit_code = checker.main([str(findings), "--export-root", str(export), "--output", str(output)])
    assert exit_code != 0
    assert not output.exists()
    assert "внутри корня" in capsys.readouterr().err


def test_cli_never_overwrites_findings_or_an_existing_report(tmp_path: Path, capsys: Any) -> None:
    findings, export, payload = _inputs(tmp_path)
    original = findings.read_bytes()
    output = tmp_path / "report.json"
    args = [str(findings), "--export-root", str(export), "--output", str(output)]
    assert checker.main(args) == 0
    first = output.read_bytes()
    assert json.loads(first)["results"][0]["text"]["status"] == "match"
    assert findings.read_bytes() == original
    assert payload["findings"][0]["status"] == "draft"
    assert checker.main(args) != 0
    captured = capsys.readouterr()
    assert "уже существует" in captured.err
    assert output.read_bytes() == first
    assert findings.read_bytes() == original
    assert checker.main([str(findings), "--export-root", str(export), "--output", str(findings)]) != 0
    assert findings.read_bytes() == original


def test_public_synthetic_example_is_reproducible() -> None:
    report = checker.check_links(PUBLIC_FINDINGS, PUBLIC_EXPORT, PUBLIC_MANIFEST, PUBLIC_MODULE_MAP)
    expected = json.loads(PUBLIC_EXAMPLE.read_text(encoding="utf-8"))
    # Historical example predates exact manifest/map binding.
    binding = report.pop("evidence_binding")
    assert len(binding["manifest_sha256"]) == len(binding["module_map_sha256"]) == 64
    assert report == expected
    assert report["scope"]["whole_export_verified"] is False
    assert all("confirmed" not in item["text"]["status"] for item in report["results"])


def test_saved_stdio_profile_to_map_to_public_link_check_cli(tmp_path: Path) -> None:
    item = {
        "id": "saved-stdio-001",
        "status": "draft",
        "kind": "unclassified",
        "path": STDIO_PATH,
        "line_start": 2,
        "line_end": 3,
        "quote": '&Перед("ОбработкаПолученияДанныхВыбора")\nПроцедура Тест_ОбработкаПолученияДанныхВыбора()',
    }
    findings = tmp_path / "findings.json"
    payload = _payload(item)
    payload["object"]["full_name"] = "Document.ПриходТоваров"
    _write_json(findings, payload)
    original = findings.read_bytes()
    module_map = tmp_path / "module-map.json"
    converted = subprocess.run(
        [sys.executable, str(PROFILE_TO_MAP), str(SAVED_PROFILE), "--output", str(module_map)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert converted.returncode == 0, converted.stderr or converted.stdout
    saved_map = json.loads(module_map.read_text(encoding="utf-8"))
    candidates = [module for module in saved_map["modules"] if module.get("code_path") == STDIO_PATH]
    assert {module["extension_name"] for module in candidates} == {"", "ext"}

    report_path = tmp_path / "link-check.json"
    command = [
        sys.executable,
        str(MODULE_PATH),
        str(findings),
        "--export-root",
        str(STDIO_EXPORT),
    ]
    checked = subprocess.run(
        [*command, "--module-map", str(module_map), "--output", str(report_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert checked.returncode == 0, checked.stderr or checked.stdout
    row = _row(json.loads(report_path.read_text(encoding="utf-8")), item["id"])
    assert row["text"]["status"] == "match"
    assert row["files"]["status"] == "not_checked"
    assert row["owner"]["status"] == "ambiguous"
    assert findings.read_bytes() == original
    assert payload["provenance"] == "imported-unreviewed"
    assert payload["findings"][0]["status"] == "draft"
    assert payload["findings"][0]["kind"] == "unclassified"

    without_map_path = tmp_path / "without-map.link-check.json"
    without_map = subprocess.run(
        [*command, "--output", str(without_map_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert without_map.returncode == 0, without_map.stderr or without_map.stdout
    unchecked = _row(json.loads(without_map_path.read_text(encoding="utf-8")), item["id"])
    assert unchecked["text"]["status"] == "match"
    assert unchecked["owner"]["status"] == "not_checked"
    assert unchecked["owner"]["status"] != "match"
    assert findings.read_bytes() == original


def test_cli_requests_posix_owner_only_mode_for_new_report(tmp_path: Path, monkeypatch: Any) -> None:
    findings, export, _ = _inputs(tmp_path)
    output = tmp_path / "report.json"
    expected_path = checker.safe_new_path(output)
    observing_open = Mock(wraps=os.open)
    monkeypatch.setattr(checker.os, "open", observing_open)
    assert checker.main([str(findings), "--export-root", str(export), "--output", str(output)]) == 0
    requested_modes = [
        call.args[2] if len(call.args) > 2 else call.kwargs.get("mode")
        for call in observing_open.call_args_list
        if call.args[1] & os.O_CREAT and Path(call.args[0]) == expected_path
    ]
    assert requested_modes == [0o600]
    if os.name == "posix":
        assert stat.S_IMODE(output.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test; Windows junction tested separately")
def test_internal_symlink_is_not_a_valid_evidence_path(tmp_path: Path) -> None:
    findings, export, _ = _inputs(tmp_path)
    source = export / Path(_finding()["path"])
    actual = source.with_name("Actual.bsl")
    source.rename(actual)
    source.symlink_to(actual)
    row = _row(checker.check_links(findings, export))
    assert row["text"]["status"] == "invalid_reference"
    assert row["files"]["status"] == "invalid_reference"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test; Windows junction tested separately")
def test_export_root_symlink_is_rejected_before_reading(tmp_path: Path) -> None:
    findings, export, _ = _inputs(tmp_path)
    link = tmp_path / "alias"
    link.symlink_to(export, target_is_directory=True)
    with pytest.raises(checker.LinkCheckError):
        checker.check_links(findings, link)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test; Windows junction tested separately")
def test_output_parent_alias_not_followed(tmp_path: Path) -> None:
    findings, export, _ = _inputs(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(outside, target_is_directory=True)
    assert checker.main([str(findings), "--export-root", str(export), "--output", str(alias / "report.json")]) == 1
    assert not (outside / "report.json").exists()


def test_bounds_exclude_headers_next_line_signature_and_end_markers():
    source = """Функция Начало()
    Возврат 1;
КонецФункции
Процедура ПриОтменеПроведения
    (Отказ)
    // литерал ниже не является кодом
    Сообщить("Функция Х()");
КонецПроцедуры"""
    proof = checker.procedure_identity.parse_module(source.encode())
    assert proof.procedure_at(6, 7) == ("ПриОтменеПроведения", 4, 8)
    assert proof.procedure_at(2, 2) == ("Начало", 1, 3)
    for bad in [(2, 4), (4, 4), (5, 5), (8, 8), (-1, 0), (7, 6)]:
        assert proof.procedure_at(*bad) is None
    assert "Функция" not in proof.code_line(7)
    assert not proof.code_line(6).strip()


def test_multiline_string_does_not_create_or_close_an_enclosing_procedure():
    source = """Procedure Real()
    Text = "A ""quoted"" value
| EndProcedure
| Procedure Wrong()";
    // EndProcedure
    Movements = 1;
EndProcedure"""
    proof = checker.procedure_identity.parse_module(source.encode())
    assert proof.procedure_at(6, 6) == ("Real", 1, 7)
    assert not any("procedure" in proof.code_line(i).casefold() for i in (3, 4, 5))


@pytest.mark.parametrize(
    "source",
    [
        "Процедура М()\nВызов();",
        "Procedure P()\nx=1;\nEndFunction",
        "Procedure P()\nx=1;\nEndProcedure\nProcedure p()\ny=2;\nEndProcedure",
        "#If Client Then\nProcedure P()\nx=1;\nEndProcedure\n#EndIf",
        'Procedure P()\nx="unterminated;\nEndProcedure',
        "Procedure P() bad suffix\nx=1;\nEndProcedure",
    ],
)
def test_incomplete_conditional_duplicate_and_unsupported_are_unknown(source):
    assert checker.procedure_identity.parse_module(source.encode()).methods == ()
