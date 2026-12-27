# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "35_finalize_operator_passport.py"
LEGACY_FIXTURES = ROOT / "tests" / "fixtures" / "operator-passport"
OPERATOR_FIXTURES = LEGACY_FIXTURES / "qualified"
DECISIONS = OPERATOR_FIXTURES / "decisions.json"
EXPECTED_PASSPORT = OPERATOR_FIXTURES / "expected.passport.md"
EXPECTED_APPLICATION_JOURNAL = OPERATOR_FIXTURES / "expected.application-journal.md"
REPLAY = ROOT / "demo-showcase" / "passport-review" / "evidence-binding-2026-12-22" / "replay"
FINDINGS = OPERATOR_FIXTURES / "findings.json"
LINK_CHECK = OPERATOR_FIXTURES / "link-check.json"
PREFLIGHT = OPERATOR_FIXTURES / "capture.json"
MANIFEST = REPLAY / "citation-files.json"
MODULE_MAP = REPLAY / "module-map.json"
EXPORT = ROOT / "tests" / "fixtures" / "passport-demo-dump"

DOCUMENT_FIXTURES = ROOT / "tests" / "fixtures" / "document-passport"
DOCUMENT_FINDINGS = DOCUMENT_FIXTURES / "prihod-tovara.findings.json"
DOCUMENT_LINK_CHECK = DOCUMENT_FIXTURES / "prihod-tovara.link-check.json"
DOCUMENT_MANIFEST = DOCUMENT_FIXTURES / "citation-files.json"
DOCUMENT_MODULE_MAP = DOCUMENT_FIXTURES / "module-map.json"
DOCUMENT_EXPORT = DOCUMENT_FIXTURES / "export"


def _load(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


finalizer = _load(MODULE_PATH, "operator_passport_finalizer")
link_checker = _load(ROOT / "scripts" / "31_check_passport_links.py", "operator_passport_link_checker")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def _write_json(path: Path, payload: Any) -> None:
    path.write_bytes((json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def _base_journal() -> dict[str, Any]:
    return copy.deepcopy(_json(DECISIONS))


def _event(journal: dict[str, Any], finding_id: str) -> dict[str, Any]:
    return next(item for item in journal["events"] if item["id"] == finding_id)


def _journal_at(tmp_path: Path, payload: dict[str, Any]) -> Path:
    path = tmp_path / "decisions.json"
    _write_json(path, payload)
    return path


def _full_kwargs() -> dict[str, Any]:
    return {
        "export_root": EXPORT,
        "manifest_path": MANIFEST,
        "module_map_path": MODULE_MAP,
        "preflight_path": PREFLIGHT,
    }


def _section(text: str, start: str, end: str | None) -> str:
    begin = text.index(start)
    if end is None:
        return text[begin:]
    return text[begin : text.index(end, begin + len(start))]


def _make_journal(
    findings_path: Path,
    link_check_path: Path,
    overrides: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    findings_bytes = findings_path.read_bytes()
    link_bytes = link_check_path.read_bytes()
    findings = json.loads(findings_bytes.decode("utf-8"))
    events: list[dict[str, Any]] = []
    for sequence, finding in enumerate(findings["findings"], start=1):
        setting = {"status": "unresolved", "accepted_kind": None}
        setting.update(overrides.get(finding["id"], {}))
        events.append(
            {
                "sequence": sequence,
                "previous_sequence": None,
                "id": finding["id"],
                "status": setting["status"],
                "accepted_kind": setting["accepted_kind"],
                "note": f"Синтетическое решение {sequence}: {finding['id']}.",
                "at": f"2026-12-23T00:00:{sequence - 1:02d}.000Z",
            }
        )
    return {
        "schema": "1c-document-passport-operator-decisions",
        "schema_version": 1,
        "snapshot_id": findings["snapshot"]["id"],
        "findings_sha256": _sha(findings_bytes),
        "link_check_sha256": _sha(link_bytes),
        "events": events,
    }


def _cli_args(
    *,
    findings: Path = FINDINGS,
    link_check: Path = LINK_CHECK,
    decisions: Path = DECISIONS,
    output_passport: Path,
    output_journal: Path,
    export_root: Path | None = EXPORT,
    manifest: Path | None = MANIFEST,
    module_map: Path | None = MODULE_MAP,
    preflight: Path | None = PREFLIGHT,
) -> list[str]:
    args = [
        sys.executable,
        str(MODULE_PATH),
        "--findings",
        str(findings),
        "--link-check",
        str(link_check),
        "--journal",
        str(decisions),
        "--output-passport",
        str(output_passport),
        "--output-journal",
        str(output_journal),
    ]
    for flag, value in (
        ("--export-root", export_root),
        ("--manifest", manifest),
        ("--module-map", module_map),
        ("--preflight", preflight),
    ):
        if value is not None:
            args.extend([flag, str(value)])
    return args


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def test_public_fixture_finalizes_to_verified_markdown_and_history() -> None:
    result = finalizer.finalize(FINDINGS, LINK_CHECK, DECISIONS, **_full_kwargs())

    assert result.verified is True
    assert result.findings_sha256 == "729c16a7b38df849c5f3c61def0e1191bb2cbd15826608a5a6d4ba75c279568a"
    assert result.link_check_sha256 == "1daf150c2ab864795e441f631551a58dad6e67558d257804653810a1e28b3510"
    assert result.accepted_ids == ("grep-007",)
    assert result.rejected_ids == ("grep-003", "grep-004")
    assert len(result.unresolved_ids) == 11
    assert result.passport_markdown.encode("utf-8") == EXPECTED_PASSPORT.read_bytes()
    assert result.application_journal_markdown.encode("utf-8") == EXPECTED_APPLICATION_JOURNAL.read_bytes()
    assert "\r" not in result.passport_markdown
    assert "\r" not in result.application_journal_markdown
    assert "grep-004" in result.rejected_ids
    assert "4: unresolved → 5: rejected" in result.application_journal_markdown
    assert "8: accepted" in result.application_journal_markdown


def test_cli_end_to_end_keeps_inputs_and_raw_mcp_byte_identical(tmp_path: Path) -> None:
    watched = [FINDINGS, LINK_CHECK, DECISIONS, MANIFEST, MODULE_MAP, *sorted(EXPORT.rglob("*"))]
    watched.extend(sorted((REPLAY / "raw").glob("*.json")))
    watched_files = [path for path in watched if path.is_file()]
    before = {path: path.read_bytes() for path in watched_files}
    passport_path = tmp_path / "passport.md"
    journal_path = tmp_path / "application-journal.md"

    completed = _run_cli(
        _cli_args(
            output_passport=passport_path,
            output_journal=journal_path,
        )
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""
    assert "STATUS=FINAL" in completed.stdout
    assert "ACCEPTED=1 REJECTED=2 UNRESOLVED=11" in completed.stdout
    assert "passport.md" in completed.stdout and "application-journal.md" in completed.stdout
    assert passport_path.read_bytes() == EXPECTED_PASSPORT.read_bytes()
    assert journal_path.read_bytes() == EXPECTED_APPLICATION_JOURNAL.read_bytes()
    assert {path: path.read_bytes() for path in watched_files} == before


def test_cli_without_local_recheck_is_explicit_draft_with_exit_code_2(tmp_path: Path) -> None:
    passport_path = tmp_path / "draft.passport.md"
    journal_path = tmp_path / "draft.application-journal.md"

    completed = _run_cli(
        _cli_args(
            output_passport=passport_path,
            output_journal=journal_path,
            export_root=None,
            manifest=None,
            module_map=None,
            preflight=None,
        )
    )

    assert completed.returncode == 2
    assert "ЧЕРНОВИК" in completed.stderr
    passport = passport_path.read_text(encoding="utf-8")
    application_journal = journal_path.read_text(encoding="utf-8")
    assert "Статус: **ЧЕРНОВИК — ТРЕБУЕТ ЛОКАЛЬНОЙ СВЕРКИ; итоговое подтверждение не выдано**." in passport
    confirmed = _section(
        passport,
        "## Подтверждено экспертом и повторно проверено локально",
        "## Принято экспертом, но требует локальной сверки",
    )
    pending = _section(
        passport,
        "## Принято экспертом, но требует локальной сверки",
        "## Отклонено экспертом",
    )
    assert "Финально подтверждённых заявлений нет." in confirmed
    assert "grep-007" not in confirmed
    assert "grep-007" in pending
    assert "Движение = Движения.ОстаткиПроб.Добавить();" in pending
    assert "не передан --export-root" in passport
    assert "ИТОГОВЫЙ" not in passport
    assert "требует локальной сверки" in application_journal
    assert "ИТОГОВЫЙ" not in application_journal


@pytest.mark.parametrize(
    ("missing", "expected_note"),
    [
        ("export_root", "не передан --export-root"),
        ("manifest_path", "не передан --manifest"),
        ("module_map_path", "не передана --module-map"),
        ("preflight_path", "не передан --preflight"),
    ],
)
def test_partial_reverification_never_confirms_accepted_claim(
    missing: str,
    expected_note: str,
) -> None:
    kwargs = _full_kwargs()
    kwargs[missing] = None

    result = finalizer.finalize(FINDINGS, LINK_CHECK, DECISIONS, **kwargs)

    assert result.verified is False
    assert any(expected_note in note for note in result.verification_notes)
    assert "ЧЕРНОВИК" in result.passport_markdown
    confirmed = _section(
        result.passport_markdown,
        "## Подтверждено экспертом и повторно проверено локально",
        "## Принято экспертом, но требует локальной сверки",
    )
    assert "grep-007" not in confirmed


def test_foreign_snapshot_is_rejected(tmp_path: Path) -> None:
    journal = _base_journal()
    journal["snapshot_id"] = "foreign-snapshot"

    with pytest.raises(finalizer.FinalizationError, match="snapshot"):
        finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())


def test_same_ids_with_changed_findings_bytes_are_rejected(tmp_path: Path) -> None:
    altered = tmp_path / "findings.json"
    original = FINDINGS.read_bytes()
    altered.write_bytes(original + b"\n")
    assert json.loads(altered.read_text(encoding="utf-8")) == json.loads(original.decode("utf-8"))

    with pytest.raises(finalizer.FinalizationError, match="SHA-256"):
        finalizer.finalize(altered, LINK_CHECK, DECISIONS, **_full_kwargs())


def test_changed_link_check_bytes_are_rejected(tmp_path: Path) -> None:
    altered = tmp_path / "link-check.json"
    altered.write_bytes(LINK_CHECK.read_bytes() + b"\n")

    with pytest.raises(finalizer.FinalizationError, match=r"link-check.*SHA-256"):
        finalizer.finalize(FINDINGS, altered, DECISIONS, **_full_kwargs())


@pytest.mark.parametrize("case", ["wrong_previous", "null_previous"])
def test_broken_or_substituted_history_is_rejected(tmp_path: Path, case: str) -> None:
    journal = _base_journal()
    event = next(item for item in journal["events"] if item["id"] == "grep-004" and item["sequence"] == 5)
    assert event["sequence"] == 5
    event["previous_sequence"] = 1 if case == "wrong_previous" else None

    with pytest.raises(finalizer.FinalizationError, match="история"):
        finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())


def test_sequence_gap_is_rejected(tmp_path: Path) -> None:
    journal = _base_journal()
    journal["events"][2]["sequence"] = 4

    with pytest.raises(finalizer.FinalizationError, match="нумерацию"):
        finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())


def test_unknown_finding_id_is_rejected(tmp_path: Path) -> None:
    journal = _base_journal()
    journal["events"][0]["id"] = "unknown-finding"

    with pytest.raises(finalizer.FinalizationError, match="неизвестный id"):
        finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())


def test_journal_must_cover_full_finding_set(tmp_path: Path) -> None:
    journal = _base_journal()
    journal["events"].pop()

    with pytest.raises(finalizer.FinalizationError, match="неполный набор ID"):
        finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())


def test_link_check_must_cover_exact_finding_set(tmp_path: Path) -> None:
    payload = _json(LINK_CHECK)
    payload["results"].pop()
    altered = tmp_path / "link-check.json"
    _write_json(altered, payload)

    with pytest.raises(finalizer.FinalizationError, match="link-check: неполный набор ID"):
        finalizer.finalize(FINDINGS, altered, DECISIONS, **_full_kwargs())


@pytest.mark.parametrize("where", ["root", "event"])
def test_unknown_journal_fields_are_rejected(tmp_path: Path, where: str) -> None:
    journal = _base_journal()
    if where == "root":
        journal["unexpected"] = True
    else:
        journal["events"][0]["unexpected"] = True

    with pytest.raises(finalizer.FinalizationError, match="неизвестные поля"):
        finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())


def test_unknown_journal_status_is_rejected(tmp_path: Path) -> None:
    journal = _base_journal()
    journal["events"][0]["status"] = "approved"

    with pytest.raises(finalizer.FinalizationError, match="неизвестный status"):
        finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())


@pytest.mark.parametrize(
    ("mutator", "fragment"),
    [
        (lambda journal: journal["events"][0].__setitem__("accepted_kind", "direct_write"), "обязан быть null"),
        (lambda journal: _event(journal, "grep-007").__setitem__("accepted_kind", None), "accepted_kind"),
        (
            lambda journal: _event(journal, "grep-007").__setitem__("accepted_kind", "register_declaration"),
            "нельзя принять как register_declaration",
        ),
        (
            lambda journal: _event(journal, "grep-001").update(status="accepted", accepted_kind="direct_write"),
            "нельзя принять как direct_write",
        ),
    ],
)
def test_accepted_kind_rules_are_enforced(
    tmp_path: Path,
    mutator: Any,
    fragment: str,
) -> None:
    journal = _base_journal()
    mutator(journal)

    with pytest.raises(finalizer.FinalizationError, match=fragment):
        finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())


@pytest.mark.parametrize("accepted_kind", ["subscription_handler", "extension_intercept"])
def test_future_multireference_types_are_never_accepted(tmp_path: Path, accepted_kind: str) -> None:
    journal = _base_journal()
    _event(journal, "subscription-001").update(status="accepted", accepted_kind=accepted_kind)

    with pytest.raises(finalizer.FinalizationError, match="многоссылочного контракта"):
        finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())


@pytest.mark.parametrize("finding_id", ["grep-002", "register-012"])
def test_acceptance_without_admissible_evidence_is_rejected(tmp_path: Path, finding_id: str) -> None:
    journal = _base_journal()
    accepted_kind = "register_declaration" if finding_id == "register-012" else "direct_write"
    _event(journal, finding_id).update(status="accepted", accepted_kind=accepted_kind)

    with pytest.raises(finalizer.FinalizationError, match="не имеет допустимых доказательств"):
        finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())


@pytest.mark.parametrize(
    ("field", "value", "fragment"),
    [
        ("note", "", "note обязателен"),
        ("note", "x" * 4097, "длиннее 4096"),
        ("at", "2026-12-23T00:00:00+03:00", "ISO UTC"),
        ("at", "not-a-time", "ISO UTC"),
    ],
)
def test_note_and_utc_time_contract_is_enforced(
    tmp_path: Path,
    field: str,
    value: str,
    fragment: str,
) -> None:
    journal = _base_journal()
    journal["events"][0][field] = value

    with pytest.raises(finalizer.FinalizationError, match=fragment):
        finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())


def test_note_requires_field_and_4096_characters_are_allowed(tmp_path: Path) -> None:
    journal = _base_journal()
    del journal["events"][0]["note"]
    with pytest.raises(finalizer.FinalizationError, match="отсутствуют обязательные поля"):
        finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())

    journal = _base_journal()
    journal["events"][0]["note"] = "x" * 4096
    result = finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())
    assert result.verified is True
    assert "x" * 4096 in result.application_journal_markdown


def test_more_than_10000_events_are_rejected(tmp_path: Path) -> None:
    journal = _base_journal()
    journal["events"].extend(copy.deepcopy(journal["events"][0]) for _ in range(10001 - len(journal["events"])))
    assert len(journal["events"]) == 10001

    with pytest.raises(finalizer.FinalizationError, match="MAX_EVENTS=10000"):
        finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())


def test_ambiguous_owner_in_bound_link_check_is_rejected(tmp_path: Path) -> None:
    module_map = _json(MODULE_MAP)
    module_map["modules"].append(
        {
            "code_path": "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl",
            "extension_name": "ДругойВладелец",
            "module_type": "ObjectModule",
        }
    )
    ambiguous_map = tmp_path / "ambiguous-map.json"
    _write_json(ambiguous_map, module_map)
    report = link_checker.check_links(FINDINGS, EXPORT, MANIFEST, ambiguous_map)
    altered_link_check = tmp_path / "link-check-ambiguous.json"
    _write_json(altered_link_check, report)
    journal = _base_journal()
    journal["link_check_sha256"] = _sha(altered_link_check.read_bytes())

    with pytest.raises(finalizer.FinalizationError, match=r"owner.status='ambiguous'"):
        finalizer.finalize(
            FINDINGS,
            altered_link_check,
            _journal_at(tmp_path, journal),
            export_root=None,
        )


def test_fresh_recheck_with_ambiguous_owner_refuses_to_confirm(tmp_path: Path) -> None:
    module_map = _json(MODULE_MAP)
    module_map["modules"].append(
        {
            "code_path": "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl",
            "extension_name": "ДругойВладелец",
            "module_type": "ObjectModule",
        }
    )
    temp_map = tmp_path / "ambiguous-map.json"
    _write_json(temp_map, module_map)

    with pytest.raises(finalizer.FinalizationError, match="Повторная локальная проверка не подтвердила grep-007"):
        finalizer.finalize(
            FINDINGS,
            LINK_CHECK,
            DECISIONS,
            export_root=EXPORT,
            manifest_path=MANIFEST,
            module_map_path=temp_map,
        )


def test_changed_source_file_fails_closed_without_outputs(tmp_path: Path) -> None:
    export_copy = tmp_path / "export"
    shutil.copytree(EXPORT, export_copy)
    source = export_copy / "Documents" / "ПеремещениеПроб" / "Ext" / "ObjectModule.bsl"
    original = source.read_bytes()
    source.write_bytes(original + b"\n")
    passport_path = tmp_path / "passport.md"
    journal_path = tmp_path / "application-journal.md"

    completed = _run_cli(
        _cli_args(
            output_passport=passport_path,
            output_journal=journal_path,
            export_root=export_copy,
        )
    )

    assert completed.returncode == 1
    assert "квалифицированный срез изменился" in completed.stderr
    assert "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl" in completed.stderr
    assert "35_export_preflight.py verify" in completed.stderr
    assert not passport_path.exists()
    assert not journal_path.exists()
    assert (EXPORT / "Documents" / "ПеремещениеПроб" / "Ext" / "ObjectModule.bsl").read_bytes() != original + b"\n"


def test_repeated_output_paths_are_refused_and_existing_bytes_are_kept(tmp_path: Path) -> None:
    passport_path = tmp_path / "passport.md"
    journal_path = tmp_path / "application-journal.md"
    args = _cli_args(output_passport=passport_path, output_journal=journal_path)
    first = _run_cli(args)
    assert first.returncode == 0, first.stderr
    first_passport = passport_path.read_bytes()
    first_journal = journal_path.read_bytes()

    second = _run_cli(args)

    assert second.returncode == 1
    assert "уже существует" in second.stderr
    assert passport_path.read_bytes() == first_passport
    assert journal_path.read_bytes() == first_journal


def test_existing_second_output_prevents_creating_the_first(tmp_path: Path) -> None:
    passport_path = tmp_path / "new-passport.md"
    journal_path = tmp_path / "existing-journal.md"
    sentinel = b"KEEP-EXISTING-JOURNAL\n"
    journal_path.write_bytes(sentinel)

    completed = _run_cli(_cli_args(output_passport=passport_path, output_journal=journal_path))

    assert completed.returncode == 1
    assert "уже существует" in completed.stderr
    assert not passport_path.exists()
    assert journal_path.read_bytes() == sentinel


@pytest.mark.parametrize(
    ("status", "decision_summary"),
    [
        ("unresolved", "экспертная сверка не завершена; не разрешено: 14"),
        ("rejected", "все находки отклонены экспертом; не разрешено: 0"),
    ],
)
def test_cli_zero_accepted_reports_no_confirmed_findings(tmp_path: Path, status: str, decision_summary: str) -> None:
    overrides = {finding["id"]: {"status": status, "accepted_kind": None} for finding in _json(FINDINGS)["findings"]}
    decisions = _journal_at(tmp_path, _make_journal(FINDINGS, LINK_CHECK, overrides))
    passport_path = tmp_path / "passport.md"
    journal_path = tmp_path / "application-journal.md"

    completed = _run_cli(_cli_args(decisions=decisions, output_passport=passport_path, output_journal=journal_path))

    # Technical re-verification remains successful, even without a current acceptance.
    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""
    assert "STATUS=VERIFIED_NO_ACCEPTED" in completed.stdout
    assert "STATUS=FINAL" not in completed.stdout
    for path in (passport_path, journal_path):
        markdown = path.read_text(encoding="utf-8")
        assert "Статус: **Подтверждённых находок нет; " + decision_summary + "**." in markdown
        assert "ИТОГОВЫЙ" not in markdown
        assert "Допуск платного пилота не подтверждён" in markdown
        assert "Все текущие решения accepted дали" not in markdown


def test_empty_findings_does_not_claim_an_expert_rejection(tmp_path: Path) -> None:
    findings = _json(FINDINGS)
    findings["findings"] = []
    findings_path = tmp_path / "findings.json"
    _write_json(findings_path, findings)
    link_path = tmp_path / "link-check.json"
    report = link_checker.check_links(findings_path, EXPORT, MANIFEST, MODULE_MAP, preflight_path=PREFLIGHT)
    _write_json(link_path, report)

    result = finalizer.finalize(
        findings_path, link_path, _journal_at(tmp_path, _make_journal(findings_path, link_path, {})), **_full_kwargs()
    )

    assert result.verified is True
    for markdown in (result.passport_markdown, result.application_journal_markdown):
        assert "Статус: **Подтверждённых находок нет; нет находок для экспертной сверки; не разрешено: 0**." in markdown
        assert "ИТОГОВЫЙ" not in markdown
        assert "Допуск платного пилота не подтверждён" in markdown


def test_zero_accepted_without_local_recheck_still_requires_local_verification(tmp_path: Path) -> None:
    journal = _make_journal(FINDINGS, LINK_CHECK, {})
    decisions = _journal_at(tmp_path, journal)
    passport_path = tmp_path / "passport.md"
    journal_path = tmp_path / "application-journal.md"

    completed = _run_cli(
        _cli_args(
            decisions=decisions,
            output_passport=passport_path,
            output_journal=journal_path,
            export_root=None,
            manifest=None,
            module_map=None,
            preflight=None,
        )
    )

    assert completed.returncode == 2
    for path in (passport_path, journal_path):
        markdown = path.read_text(encoding="utf-8")
        assert "Статус: **ЧЕРНОВИК — ТРЕБУЕТ ЛОКАЛЬНОЙ СВЕРКИ" in markdown
        assert "Подтверждённых находок нет; экспертная сверка не завершена; не разрешено: 14" in markdown
        assert "Допуск платного пилота не подтверждён" in markdown


def test_accepted_then_rejected_uses_latest_decision_and_preserves_history(tmp_path: Path) -> None:
    journal = _base_journal()
    assert _event(journal, "grep-007")["status"] == "accepted"
    journal["events"].append(
        {
            "sequence": 16,
            "previous_sequence": 8,
            "id": "grep-007",
            "status": "rejected",
            "accepted_kind": None,
            "note": "Повторное решение эксперта: отозвать принятие после смысловой сверки.",
            "at": "2026-12-23T00:00:15.000Z",
        }
    )

    result = finalizer.finalize(FINDINGS, LINK_CHECK, _journal_at(tmp_path, journal), **_full_kwargs())

    assert result.verified is True
    assert result.accepted_ids == ()
    assert "grep-007" in result.rejected_ids
    for markdown in (result.passport_markdown, result.application_journal_markdown):
        assert "Статус: **Подтверждённых находок нет; экспертная сверка не завершена; не разрешено: 11**." in markdown
        assert "ИТОГОВЫЙ" not in markdown
        assert "Допуск платного пилота не подтверждён" in markdown
    confirmed = _section(
        result.passport_markdown,
        "## Подтверждено экспертом и повторно проверено локально",
        "## Принято экспертом, но требует локальной сверки",
    )
    rejected = _section(
        result.passport_markdown,
        "## Отклонено экспертом",
        "## Не разрешено экспертом",
    )
    assert "Финально подтверждённых заявлений нет." in confirmed
    assert "Движение = Движения.ОстаткиПроб.Добавить();" not in confirmed
    assert "grep-007" in rejected
    assert "8: accepted → 16: rejected" in rejected
    assert "8: accepted → 16: rejected" in result.application_journal_markdown
    assert "отозвать принятие" in result.application_journal_markdown


def test_legacy_xml_reference_is_reviewable_not_qualified(tmp_path: Path) -> None:
    overrides = {"syn-base-write": {"status": "accepted", "accepted_kind": "direct_write"}}

    def finish():
        journal = _make_journal(DOCUMENT_FINDINGS, DOCUMENT_LINK_CHECK, overrides)
        return finalizer.finalize(
            DOCUMENT_FINDINGS,
            DOCUMENT_LINK_CHECK,
            _journal_at(tmp_path, journal),
            export_root=DOCUMENT_EXPORT,
            manifest_path=DOCUMENT_MANIFEST,
            module_map_path=DOCUMENT_MODULE_MAP,
        )

    result = finish()
    assert not result.verified
    assert result.accepted_ids == ("syn-base-write",)
    assert "syn-register-declared" in result.unresolved_ids
    overrides["syn-register-declared"] = {"status": "accepted", "accepted_kind": "register_declaration"}
    with pytest.raises(finalizer.FinalizationError, match="XML"):
        finish()


def test_unsafe_relative_path_cannot_be_accepted(tmp_path: Path) -> None:
    payload = _json(FINDINGS)
    finding = next(item for item in payload["findings"] if item["id"] == "grep-007")
    finding["path"] = "../outside.bsl"
    altered_findings = tmp_path / "findings.json"
    _write_json(altered_findings, payload)
    report = link_checker.check_links(altered_findings, EXPORT, MANIFEST, MODULE_MAP)
    altered_link_check = tmp_path / "link-check.json"
    _write_json(altered_link_check, report)
    journal = _make_journal(
        altered_findings,
        altered_link_check,
        {"grep-007": {"status": "accepted", "accepted_kind": "direct_write"}},
    )

    with pytest.raises(finalizer.FinalizationError, match="относительного пути"):
        finalizer.finalize(
            altered_findings,
            altered_link_check,
            _journal_at(tmp_path, journal),
            export_root=EXPORT,
            manifest_path=MANIFEST,
            module_map_path=MODULE_MAP,
        )


@pytest.mark.parametrize("target", ["findings", "link_check"])
def test_unknown_fields_in_source_artifacts_are_rejected(tmp_path: Path, target: str) -> None:
    if target == "findings":
        payload = _json(FINDINGS)
        payload["unexpected"] = True
        altered = tmp_path / "findings.json"
        _write_json(altered, payload)
        with pytest.raises(finalizer.FinalizationError, match="неизвестные поля"):
            finalizer.finalize(altered, LINK_CHECK, DECISIONS, **_full_kwargs())
    else:
        payload = _json(LINK_CHECK)
        payload["unexpected"] = True
        altered = tmp_path / "link-check.json"
        _write_json(altered, payload)
        with pytest.raises(finalizer.FinalizationError, match="неизвестные поля"):
            finalizer.finalize(FINDINGS, altered, DECISIONS, **_full_kwargs())


def test_unknown_link_check_status_is_rejected(tmp_path: Path) -> None:
    payload = _json(LINK_CHECK)
    payload["results"][0]["owner"]["status"] = "certain"
    altered = tmp_path / "link-check.json"
    _write_json(altered, payload)

    with pytest.raises(finalizer.FinalizationError, match=r"неизвестный owner.status"):
        finalizer.finalize(FINDINGS, altered, DECISIONS, **_full_kwargs())


def test_replacement_manifest_cannot_revalidate_old_journal(tmp_path: Path) -> None:
    export_copy = tmp_path / "export"
    shutil.copytree(EXPORT, export_copy)
    source = export_copy / "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"
    source.write_bytes(source.read_bytes() + b"\n// changed after review\n")
    replacement = _json(MANIFEST)
    replacement["files"]["Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"] = _sha(source.read_bytes())
    path = tmp_path / "replacement.json"
    _write_json(path, replacement)
    with pytest.raises(finalizer.FinalizationError, match="связанное доказательство manifest_sha256"):
        finalizer.finalize(
            FINDINGS,
            LINK_CHECK,
            DECISIONS,
            export_root=export_copy,
            manifest_path=path,
            module_map_path=MODULE_MAP,
        )


def test_fresh_link_report_binds_exact_manifest_and_map_bytes() -> None:
    report = link_checker.check_links(FINDINGS, EXPORT, MANIFEST, MODULE_MAP)
    assert report["evidence_binding"]["manifest_sha256"] == _sha(MANIFEST.read_bytes())
    assert report["evidence_binding"]["module_map_sha256"] == _sha(MODULE_MAP.read_bytes())


def test_legacy_journal_without_procedure_is_not_accepted() -> None:
    with pytest.raises(finalizer.FinalizationError, match="процедура"):
        finalizer.finalize(REPLAY / "findings.json", REPLAY / "link-check.json", LEGACY_FIXTURES / "decisions.json")


def test_legacy_report_without_bindings_stays_draft(tmp_path: Path) -> None:
    report = _json(LINK_CHECK)
    del report["evidence_binding"]
    path = tmp_path / "legacy.json"
    _write_json(path, report)
    journal = _base_journal()
    journal["link_check_sha256"] = _sha(path.read_bytes())
    result = finalizer.finalize(FINDINGS, path, _journal_at(tmp_path, journal), **_full_kwargs())
    assert not result.verified
    assert any("не привязан" in note for note in result.verification_notes)


def test_byte_identical_owner_semantics_but_different_map_is_rejected(tmp_path: Path) -> None:
    altered = tmp_path / "map.json"
    altered.write_bytes(MODULE_MAP.read_bytes() + b"\n")
    kwargs = _full_kwargs()
    kwargs["module_map_path"] = altered
    with pytest.raises(finalizer.FinalizationError, match="module_map_sha256"):
        finalizer.finalize(FINDINGS, LINK_CHECK, DECISIONS, **kwargs)


def test_full_preflight_covers_uncited_files(tmp_path: Path) -> None:
    export = tmp_path / "copy"
    shutil.copytree(EXPORT, export)
    (export / "new-uncited.txt").write_text("new")
    kwargs = _full_kwargs()
    kwargs["export_root"] = export
    with pytest.raises(finalizer.FinalizationError, match="квалифицированный срез изменился"):
        finalizer.finalize(FINDINGS, LINK_CHECK, DECISIONS, **kwargs)


def test_replacing_capture_and_manifest_after_review_cannot_finalize(tmp_path: Path) -> None:
    export = tmp_path / "copy"
    shutil.copytree(EXPORT, export)
    (export / "new-uncited.txt").write_text("new")
    original = _json(PREFLIGHT)
    declaration = tmp_path / "declaration.json"
    _write_json(
        declaration,
        {
            "schema": "1c-export-preflight-declaration",
            "schema_version": 1,
            **original["declaration"],
        },
    )
    preflight = _load(ROOT / "scripts" / "35_export_preflight.py", "operator_test_preflight")
    replacement = preflight.capture(export, declaration)
    assert replacement["completeness_confirmed"] is True
    replacement_path = tmp_path / "new-capture.json"
    _write_json(replacement_path, replacement)
    kwargs = _full_kwargs()
    kwargs.update(export_root=export, preflight_path=replacement_path)
    with pytest.raises(finalizer.FinalizationError, match="preflight_sha256"):
        finalizer.finalize(FINDINGS, LINK_CHECK, DECISIONS, **kwargs)


def test_real_js_decision_core_journal_is_finalized_by_cli(tmp_path: Path) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for the real decision-core integration")
    helper = ROOT / "prototypes" / "workbench-desktop" / "tests" / "qualified-decision-journal.js"
    decisions = tmp_path / "js-decisions.json"
    generated = subprocess.run(
        [node, str(helper), str(decisions)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert generated.returncode == 0, generated.stderr
    passport_path = tmp_path / "js-passport.md"
    journal_path = tmp_path / "js-application-journal.md"

    completed = _run_cli(_cli_args(decisions=decisions, output_passport=passport_path, output_journal=journal_path))

    assert completed.returncode == 0, completed.stderr
    passport_text = passport_path.read_text(encoding="utf-8")
    journal_text = journal_path.read_text(encoding="utf-8")
    assert "Статус: **ИТОГОВЫЙ" in passport_text
    assert "### `grep-007`" in journal_text
    assert "действующих решений: accepted — 1, rejected — 0, unresolved — 13." in journal_text


def test_malformed_module_map_duplicate_owner_is_rejected(tmp_path: Path) -> None:
    module_map = _json(MODULE_MAP)
    module_map["modules"].append(
        {
            "code_path": "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl",
            "extension_name": None,
            "module_type": "ObjectModule",
        }
    )
    malformed = tmp_path / "malformed-map.json"
    _write_json(malformed, module_map)

    with pytest.raises(link_checker.LinkCheckError, match="module"):
        link_checker.check_links(FINDINGS, EXPORT, MANIFEST, malformed, preflight_path=PREFLIGHT)


@pytest.mark.parametrize("artifact", ["manifest", "module-map", "capture"])
def test_duplicate_json_keys_in_evidence_files_are_rejected(tmp_path: Path, artifact: str) -> None:
    if artifact == "manifest":
        raw = MANIFEST.read_text(encoding="utf-8")
        line = '  "snapshot_id": "evidence-binding-2026-12-22",\n'
        assert line in raw
        duplicate = tmp_path / "duplicate-manifest.json"
        duplicate.write_text(raw.replace(line, '  "snapshot_id": "foreign",\n' + line), encoding="utf-8")
        manifest_path, module_map_path, preflight_path = duplicate, MODULE_MAP, PREFLIGHT
    elif artifact == "module-map":
        payload = _json(MODULE_MAP)
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        duplicate_modules = json.dumps([payload["modules"][0]], ensure_ascii=False, indent=2).replace("\n", "\n  ")
        raw = text.rstrip()[:-1] + ',\n  "modules": ' + duplicate_modules + "\n}\n"
        duplicate = tmp_path / "duplicate-module-map.json"
        duplicate.write_text(raw, encoding="utf-8")
        manifest_path, module_map_path, preflight_path = MANIFEST, duplicate, PREFLIGHT
    else:
        raw = PREFLIGHT.read_text(encoding="utf-8")
        line = '  "status": "ok",\n'
        assert line in raw
        duplicate = tmp_path / "duplicate-capture.json"
        duplicate.write_text(raw.replace(line, '  "status": "failed",\n' + line), encoding="utf-8")
        manifest_path, module_map_path, preflight_path = MANIFEST, MODULE_MAP, duplicate

    with pytest.raises(link_checker.LinkCheckError, match=r"повтор|JSON"):
        link_checker.check_links(FINDINGS, EXPORT, manifest_path, module_map_path, preflight_path=preflight_path)


def test_crlf_quote_keeps_verified_result_and_lf_only_rendering(tmp_path: Path) -> None:
    payload = _json(FINDINGS)
    finding = next(item for item in payload["findings"] if item["id"] == "grep-007")
    finding["quote"] = finding["quote"] + "\r\n    Движение.Количество = 1;"
    finding["line_start"] = 3
    finding["line_end"] = 4
    findings_path = tmp_path / "crlf-findings.json"
    _write_json(findings_path, payload)
    report = link_checker.check_links(findings_path, EXPORT, MANIFEST, MODULE_MAP, preflight_path=PREFLIGHT)
    report_path = tmp_path / "crlf-link-check.json"
    _write_json(report_path, report)
    journal = _base_journal()
    journal["findings_sha256"] = _sha(findings_path.read_bytes())
    journal["link_check_sha256"] = _sha(report_path.read_bytes())

    result = finalizer.finalize(
        findings_path,
        report_path,
        _journal_at(tmp_path, journal),
        **_full_kwargs(),
    )

    assert result.verified is True
    assert "\r" not in result.passport_markdown
    assert "\r" not in result.application_journal_markdown


def test_output_journal_cannot_be_parent_directory_of_passport(tmp_path: Path) -> None:
    journal_output = tmp_path / "both"
    passport_output = journal_output / "passport.md"

    completed = _run_cli(_cli_args(output_passport=passport_output, output_journal=journal_output))

    assert completed.returncode == 1
    assert not journal_output.exists()
    assert not passport_output.exists()


def test_second_output_failure_rolls_back_first_created_file(tmp_path: Path) -> None:
    first = tmp_path / "passport.md"
    blocker = tmp_path / "not-a-directory"
    blocker.write_bytes(b"keep")
    second = blocker / "application-journal.md"

    with pytest.raises(OSError):
        finalizer._write_new_outputs(first, "passport\n", second, "journal\n")

    assert not first.exists()
    assert blocker.read_bytes() == b"keep"
    assert not second.exists()


def test_partial_second_output_write_removes_both_new_files(tmp_path: Path, monkeypatch: Any) -> None:
    first = tmp_path / "passport.md"
    second = tmp_path / "application-journal.md"
    renderer_os = finalizer.renderer.os
    real_open = renderer_os.open
    real_write = renderer_os.write
    second_fds: set[int] = set()

    def tracking_open(path: Any, flags: int, mode: int = 0o777) -> int:
        descriptor = real_open(path, flags, mode)
        if Path(path) == second:
            second_fds.add(descriptor)
        return descriptor

    def failing_write(descriptor: int, data: Any) -> int:
        if descriptor in second_fds:
            real_write(descriptor, bytes(data[:2]))
            raise OSError("simulated disk full")
        return real_write(descriptor, data)

    monkeypatch.setattr(renderer_os, "open", tracking_open)
    monkeypatch.setattr(renderer_os, "write", failing_write)

    with pytest.raises(OSError, match="simulated disk full"):
        finalizer._write_new_outputs(first, "passport\n", second, "journal\n")

    assert not first.exists()
    assert not second.exists()


def test_manifest_change_after_local_recheck_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_bytes(MANIFEST.read_bytes())
    real_check = finalizer.link_checker.check_links
    calls = 0

    def check_then_change(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        report = real_check(*args, **kwargs)
        calls += 1
        manifest.write_bytes(manifest.read_bytes() + b"\n")
        return report

    monkeypatch.setattr(finalizer.link_checker, "check_links", check_then_change)
    kwargs = _full_kwargs()
    kwargs["manifest_path"] = manifest

    with pytest.raises(finalizer.FinalizationError, match="изменился во время выполнения"):
        finalizer.finalize(FINDINGS, LINK_CHECK, DECISIONS, **kwargs)

    assert calls == 1


@pytest.mark.parametrize(
    ("finding_id", "wrong_prefix"),
    [
        ("grep-007", "extensions/Расш_Пробы"),
        ("grep-011", ""),
        ("grep-011", "extensions/Чужое"),
    ],
)
def test_qualified_owner_rejects_consistent_wrong_map(tmp_path, finding_id, wrong_prefix):
    findings, module_map = _json(FINDINGS), _json(MODULE_MAP)
    item = next(row for row in findings["findings"] if row["id"] == finding_id)
    module = next(row for row in module_map["modules"] if row["code_path"] == item["path"])
    item.update(owner="extension" if wrong_prefix else "base", extension_name=wrong_prefix)
    module["extension_name"] = wrong_prefix
    findings_path, map_path, links_path = (tmp_path / name for name in ("findings.json", "module-map.json", "links.json"))
    _write_json(findings_path, findings)
    _write_json(map_path, module_map)

    def result(report):
        return next(row for row in report["results"] if row["id"] == finding_id)

    assert result(link_checker.check_links(findings_path, EXPORT, MANIFEST, map_path))["owner"]["status"] == "match"
    report = link_checker.check_links(findings_path, EXPORT, MANIFEST, map_path, preflight_path=PREFLIGHT)
    row = result(report)
    assert row["text"]["status"] == row["files"]["status"] == "match"
    if finding_id == "grep-007":
        _write_json(links_path, report)
        journal = _make_journal(
            findings_path, links_path, {finding_id: {"status": "accepted", "accepted_kind": "direct_write"}}
        )
        with pytest.raises(finalizer.FinalizationError, match=r"owner.status='mismatch'"):
            finalizer.finalize(
                findings_path, links_path, _journal_at(tmp_path, journal), **{**_full_kwargs(), "module_map_path": map_path}
            )
    assert row["owner"]["status"] == "mismatch"


@pytest.mark.parametrize("folder", ["extensions/Расш_Пробы_extra", "Extensions/Чужое"])
def test_qualified_undeclared_extension_source_is_not_base(tmp_path, folder):
    root = tmp_path / "dump"
    shutil.copytree(EXPORT, root)
    findings, module_map = _json(FINDINGS), _json(MODULE_MAP)
    item = next(row for row in findings["findings"] if row["id"] == "grep-007")
    old = item["path"]
    item["path"] = f"{folder}/{old}"
    target = root / item["path"]
    target.parent.mkdir(parents=True)
    shutil.copyfile(root / old, target)
    module = next(row for row in module_map["modules"] if row["code_path"] == old)
    module["code_path"] = item["path"]
    findings_path, map_path, capture_path, declaration_path = [
        tmp_path / name for name in ("findings", "modules", "capture", "declaration")
    ]
    _write_json(findings_path, findings)
    _write_json(map_path, module_map)
    _write_json(
        declaration_path,
        {"schema": "1c-export-preflight-declaration", "schema_version": 1, **_json(PREFLIGHT)["declaration"]},
    )
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/35_export_preflight.py"),
            "capture",
            "--export-root",
            root,
            "--declaration",
            declaration_path,
            "--output",
            capture_path,
        ],
        check=True,
    )
    report = link_checker.check_links(findings_path, root, None, map_path, preflight_path=capture_path)
    row = next(row for row in report["results"] if row["id"] == "grep-007")
    assert row["text"]["status"] == "match"
    assert row["owner"]["status"] == "mismatch"


def test_qualified_bsl_owner_accepts_declared_base_and_extension():
    report = link_checker.check_links(FINDINGS, EXPORT, MANIFEST, MODULE_MAP, preflight_path=PREFLIGHT)
    rows = {row["id"]: row["owner"]["status"] for row in report["results"]}
    assert rows["grep-007"] == rows["grep-011"] == "match"


@pytest.mark.parametrize("changed", ["object", "module", "map_type", "procedure", "common", "register_type", "register_bsl"])
def test_final_requires_source_identity(tmp_path, changed):
    findings, mapping = _json(FINDINGS), _json(MODULE_MAP)
    item = next(f for f in findings["findings"] if f["id"] == "grep-007")
    target = next(m for m in mapping["modules"] if m["code_path"] == item["path"])
    if changed == "object":
        findings["object"]["full_name"] = "Document.Другой"
    elif changed == "module":
        item["module"] = "ManagerModule"
    elif changed == "map_type":
        item["module"] = target["module_type"] = "ManagerModule"
    elif changed == "procedure":
        item["procedure"] = "ДругаяПроцедура"
    elif changed == "common":
        item["path"] = target["code_path"] = "CommonModules/ПроведениеПоПодписке/Ext/Module.bsl"
        item["module"] = target["module_type"] = "CommonModule"
        source_lines = (EXPORT / item["path"]).read_text(encoding="utf-8-sig").splitlines()
        item.update(line_start=2, line_end=2, quote=source_lines[1], procedure=source_lines[0].split()[1].split("(")[0])
    elif changed == "register_type":
        item["register"] = "InformationRegister." + item["register"].split(".")[-1]
    else:
        item.update(kind="register_declaration", register="AccumulationRegister.Другой")
    fpath, mpath, lpath = [tmp_path / name for name in ("findings", "map", "links")]
    _write_json(fpath, findings)
    _write_json(mpath, mapping)
    report = link_checker.check_links(fpath, EXPORT, MANIFEST, mpath, preflight_path=PREFLIGHT)
    _write_json(lpath, report)
    accepted = "register_declaration" if changed == "register_bsl" else "direct_write"
    journal = _make_journal(fpath, lpath, {item["id"]: {"status": "accepted", "accepted_kind": accepted}})
    with pytest.raises(finalizer.FinalizationError):
        finalizer.finalize(fpath, lpath, _journal_at(tmp_path, journal), **{**_full_kwargs(), "module_map_path": mpath})


@pytest.mark.parametrize("disposition", ["rejected", "unresolved"])
def test_full_reverification_covers_nonaccepted_row_status(tmp_path, disposition):
    original = _json(LINK_CHECK)
    row = next(r for r in original["results"] if r["id"] == "grep-001")
    assert row["text"]["status"] == "match"
    row["text"]["status"] = "content_mismatch"
    path = tmp_path / "link-check.json"
    _write_json(path, original)
    journal = _make_journal(FINDINGS, path, {"grep-001": {"status": disposition}})
    with pytest.raises(finalizer.FinalizationError):
        finalizer.finalize(FINDINGS, path, _journal_at(tmp_path, journal), **_full_kwargs())


def test_declared_subscription_fields_accepted_only_on_subscription_and_with_types():
    findings = _json(FINDINGS)
    item = next(f for f in findings["findings"] if f["kind"] == "subscription_handler_candidate")
    item.update(defined_type="DefinedType.Тип", handler_owner="extensions/Тест")
    finalizer._validate_findings_payload(findings)
    for key in ("defined_type", "handler_owner"):
        with pytest.raises(finalizer.FinalizationError):
            finalizer._validate_findings_payload({**findings, "findings": [{**item, key: ["unexpected"]}]})
    with pytest.raises(finalizer.FinalizationError):
        finalizer._validate_findings_payload({**findings, "findings": [{**item, "kind": "direct_write"}]})


def test_full_reverification_ignores_human_wording_and_row_order(tmp_path):
    report = _json(LINK_CHECK)
    report["results"].reverse()
    report["results"][0]["owner"]["message"] = "Иная редакция того же результата."
    path = tmp_path / "links"
    _write_json(path, report)
    journal = _make_journal(FINDINGS, path, {"grep-007": {"status": "accepted", "accepted_kind": "direct_write"}})
    result = finalizer.finalize(FINDINGS, path, _journal_at(tmp_path, journal), **_full_kwargs())
    assert result.verified
    assert result.accepted_ids == ("grep-007",)


def test_comments_strings_and_wrong_literal_register_do_not_establish_write():
    direct = finalizer.link_checker._direct_write_owner
    parse = finalizer.link_checker.procedure_identity.parse_module
    path = "Documents/Д/Ext/ObjectModule.bsl"
    item = {
        "procedure": "П",
        "module": "ObjectModule",
        "register": "AccumulationRegister.Р",
        "line_start": 2,
        "line_end": 2,
        "path": path,
    }
    modules = {path: [{"module_type": "ObjectModule", "extension_name": ""}]}
    for line, status in (
        ("Движения.Р.Добавить();", "match"),
        ('Сообщить("Движения.Р.Добавить();");', "not_checked"),
        ("// Движения.Р.Добавить();", "not_checked"),
        ("Движения.Другой.Добавить();", "not_checked"),
    ):
        source = ("Процедура П()\n" + line + "\nКонецПроцедуры").encode()
        assert (
            direct({"status": "match"}, item, "Document.Д", modules, source, parse, {"AccumulationRegister.Р": [{}]}, {""})[
                "status"
            ]
            == status
        )


def test_collector_defined_type_replay_is_draft_input_to_finalizer(tmp_path):
    out = tmp_path / "collected"
    fixtures = ROOT / "tests" / "fixtures"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/33_collect_passport_review.py"),
            "--document",
            "Document.ЦелевойДокумент",
            "--export-root",
            str(fixtures / "passport-review-defined-type"),
            "--saved-responses",
            str(fixtures / "passport-review-defined-type-mcp"),
            "--snapshot-id",
            "defined-type-subscriptions",
            "--snapshot-date",
            "2026-12-21",
            "--output",
            str(out),
        ],
        check=True,
    )
    findings, links = out / "findings.json", out / "link-check.json"
    assert any("defined_type" in item for item in _json(findings)["findings"])
    journal = _make_journal(findings, links, {})
    result = finalizer.finalize(findings, links, _journal_at(tmp_path, journal))
    assert not result.verified and not result.accepted_ids
