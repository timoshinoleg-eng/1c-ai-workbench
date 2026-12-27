# SPDX-FileCopyrightText: 2026 1c-ai-workbench contributors
# SPDX-License-Identifier: MIT

"""Приёмка эксперимента сравнения снимков паспорта. Ожидания заданы спецификацией."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
EXPERIMENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EXPERIMENT))

from compare_passport_snapshots import main  # noqa: E402

PUBLIC = ROOT / "tests" / "fixtures" / "document-passport"
SHA_A = "a" * 64
SHA_B = "b" * 64
DOCUMENT = "Document.Синтетика"
PATH_BASE = "Documents/Синтетика/Ext/ObjectModule.bsl"
PATH_EXT = "extensions/Расш_Склад/Documents/Синтетика/Ext/ObjectModule.bsl"
QUOTE = "Движения.ОстаткиАльфа.Записать();"


def canonical(obj: object) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def semantic_id(key: dict) -> str:
    return "semv1_" + hashlib.sha256(canonical(key)).hexdigest()


def evidence_digest(evidence: dict) -> str:
    return "evv1_" + hashlib.sha256(canonical(evidence)).hexdigest()


def direct_key(
    owner: str, register: str = "AccumulationRegister.ОстаткиАльфа", module: str = "Document.Синтетика.ObjectModule"
) -> dict:
    return {
        "algorithm": "passport-compare-semantic-v1",
        "document": DOCUMENT,
        "observation_class": "direct_write",
        "owner": owner,
        "subject": {"module": module, "procedure": "ОбработкаПроведения", "register": register},
    }


def evidence_for(item: dict, sha: str | None) -> dict:
    evidence = {
        "algorithm": "passport-compare-evidence-v1",
        "line_end": item.get("line_end"),
        "line_start": item.get("line_start"),
        "link_files_status": "match",
        "link_owner_status": "match",
        "link_text_status": "match",
        "path": item.get("path"),
        "procedure": item.get("procedure"),
        "quote": item.get("quote"),
        "register": item.get("register"),
    }
    if sha is not None:
        evidence["cited_file_sha256"] = sha
    return evidence


def envelope(
    snapshot: str,
    findings: list,
    *,
    document: str = DOCUMENT,
    gaps=None,
    closed=None,
    provenance: str = "imported-unreviewed",
) -> dict:
    return {
        "schema": "1c-document-passport-findings",
        "schema_version": 1,
        "provenance": provenance,
        "snapshot": {"id": snapshot, "reviewed_on": "2026-12-26"},
        "object": {"full_name": document, "synonym": "Синтетика"},
        "declared_registers": [{"name": "AccumulationRegister.ОстаткиАльфа", "owner": "base"}],
        "extensions": [],
        "findings": findings,
        "limits": {
            "dynamic_calls": [],
            "closed_modules": [] if closed is None else closed,
            "source_gaps": [] if gaps is None else gaps,
            "configurator_steps": ["Сверить цитату вручную."],
        },
    }


def direct(fid: str, **overrides) -> dict:
    item = {
        "id": fid,
        "kind": "direct_write_candidate",
        "status": "draft",
        "owner": "base",
        "extension_name": "",
        "module": "ObjectModule",
        "procedure": "ОбработкаПроведения",
        "path": PATH_BASE,
        "line_start": 10,
        "line_end": 10,
        "register": "AccumulationRegister.ОстаткиАльфа",
        "quote": QUOTE,
    }
    item.update(overrides)
    return item


def link_result(item: dict, *, owner: str = "match", text: str = "match", files: str = "match") -> dict:
    return {
        "id": item["id"],
        "path": item.get("path"),
        "text": {"status": text, "message": "синтетическая проверка; смысл не подтверждался"},
        "files": {"status": files, "message": "синтетическая проверка файла"},
        "owner": {"status": owner, "message": "синтетическая проверка владельца"},
    }


def dump(path: Path, obj: dict) -> bytes:
    raw = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return raw


def write_side(
    directory: Path,
    name: str,
    findings: dict,
    manifest_files: dict[str, str],
    *,
    bind: bool = True,
    findings_sha256: str | None = None,
    manifest_snapshot: str | None = None,
    results: list | None = None,
    manifest_bytes: bytes | None = None,
) -> tuple[Path, Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    findings_path = directory / f"{name}.findings.json"
    link_path = directory / f"{name}.link-check.json"
    manifest_path = directory / f"{name}.citation-files.json"
    findings_raw = dump(findings_path, findings)
    manifest = {
        "schema": "1c-document-passport-citation-files",
        "schema_version": 1,
        "snapshot_id": manifest_snapshot or findings["snapshot"]["id"],
        "files": manifest_files,
    }
    if manifest_bytes is None:
        manifest_raw = dump(manifest_path, manifest)
    else:
        manifest_path.write_bytes(manifest_bytes)
        manifest_raw = manifest_bytes
    link = {
        "schema": "1c-document-passport-link-check",
        "schema_version": 1,
        "snapshot_id": findings["snapshot"]["id"],
        "provenance": findings["provenance"],
        "findings_sha256": findings_sha256 if findings_sha256 is not None else hashlib.sha256(findings_raw).hexdigest(),
        "scope": {
            "text_coverage": "findings_with_citations_only",
            "manifest_coverage": "listed_cited_files_only",
            "whole_export_verified": False,
            "semantic_confirmation": "unchanged_operator_only",
            "configurator_line_numbers": "not_inferred_for_ambiguous_line_endings",
        },
        "results": results if results is not None else [link_result(item) for item in findings["findings"]],
    }
    if bind:
        link["evidence_binding"] = {
            "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
            "module_map_sha256": None,
            "preflight_sha256": None,
            "snapshot_manifest_sha256": None,
        }
    dump(link_path, link)
    return findings_path, link_path, manifest_path


def run_compare(previous, current, output: Path) -> int:
    return main(
        [
            "--previous-findings",
            str(previous[0]),
            "--previous-link-check",
            str(previous[1]),
            "--previous-manifest",
            str(previous[2]),
            "--current-findings",
            str(current[0]),
            "--current-link-check",
            str(current[1]),
            "--current-manifest",
            str(current[2]),
            "--output-dir",
            str(output),
        ]
    )


def load_report(output: Path) -> tuple[dict, str]:
    report = json.loads((output / "comparison.json").read_text(encoding="utf-8"))
    markdown = (output / "comparison.md").read_text(encoding="utf-8")
    return report, markdown


def hashes(paths) -> dict:
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


class ComparePassportSnapshotsTest(unittest.TestCase):
    def test_comment_line_shift_and_finding_reorder_keep_identity(self) -> None:
        alone = direct("ord-1", status="confirmed", kind="direct_write")
        moved = direct("ord-9", line_start=14, line_end=14)
        extra = direct(
            "keep",
            register="AccumulationRegister.РезервАльфа",
            quote="Движения.РезервАльфа.Записать();",
        )
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [alone]), {PATH_BASE: SHA_A})
            current = write_side(root / "cur", "side", envelope("snap-cur", [moved]), {PATH_BASE: SHA_B})
            output = root / "out"
            self.assertEqual(0, run_compare(previous, current, output))
            report, markdown = load_report(output)
            self.assertTrue(report["applicable"])
            self.assertEqual(0, report["auto_confirmed"])
            self.assertFalse(report["decisions_carried"])
            self.assertFalse(report["deletion_asserted"])
            self.assertFalse(report["code_deletion_asserted"])
            self.assertFalse(report["movement_deletion_asserted"])
            self.assertTrue(report["configuration_absence_unknown"])
            rows = report["rows"]
            self.assertEqual(1, len(rows))
            row = rows[0]
            self.assertEqual("matched_changed_evidence", row["disposition"])
            self.assertTrue(row["file_bytes_compared"])
            self.assertTrue(report["file_bytes_compared"])
            self.assertEqual(["cited_file_sha256", "line_end", "line_start"], row["evidence_delta"])
            self.assertEqual(semantic_id(direct_key("base")), row["semantic_id"])
            self.assertEqual(semantic_id(row["semantic_key"]), row["semantic_id"])
            self.assertNotIn("quote", json.dumps(row["semantic_key"], ensure_ascii=False))
            self.assertNotIn("line_start", json.dumps(row["semantic_key"]))
            self.assertEqual(evidence_digest(evidence_for(alone, SHA_A)), row["previous"]["evidence_digest"])
            self.assertEqual(evidence_digest(evidence_for(moved, SHA_B)), row["current"]["evidence_digest"])
            self.assertNotEqual(row["previous"]["evidence_digest"], row["current"]["evidence_digest"])
            self.assertEqual("confirmed", row["previous"]["source_status"])
            self.assertEqual("draft", row["current"]["source_status"])
            self.assertNotIn("код удалён", markdown)
            self.assertNotIn("движение удалено", markdown)
            self.assertIn("не является подтверждением", markdown)
            self.assertIn("автоподтверждений: 0", markdown)

            first = envelope("snap-cur", [moved, extra])
            second = envelope("snap-cur", [extra, moved])
            files = {PATH_BASE: SHA_B}
            left = write_side(root / "left", "side", first, files)
            right = write_side(root / "right", "side", second, files)
            out_a = root / "out-a"
            out_b = root / "out-b"
            base = write_side(
                root / "base",
                "side",
                envelope("snap-prev", [alone, extra]),
                {PATH_BASE: SHA_A},
            )
            self.assertEqual(0, run_compare(base, left, out_a))
            self.assertEqual(0, run_compare(base, right, out_b))
            report_a, _markdown_a = load_report(out_a)
            report_b, _markdown_b = load_report(out_b)
            self.assertEqual(report_a["rows"], report_b["rows"])
            self.assertEqual(
                report_a["sides"]["previous"]["inputs"],
                report_b["sides"]["previous"]["inputs"],
            )
            self.assertNotEqual(
                report_a["sides"]["current"]["inputs"]["findings_sha256"],
                report_b["sides"]["current"]["inputs"]["findings_sha256"],
            )
            self.assertEqual(
                report_a["sides"]["current"]["inputs"]["findings_sha256"],
                hashlib.sha256(left[0].read_bytes()).hexdigest(),
            )
            self.assertEqual(
                report_b["sides"]["current"]["inputs"]["findings_sha256"],
                hashlib.sha256(right[0].read_bytes()).hexdigest(),
            )
            self.assertEqual(
                report_a["sides"]["current"]["inputs"]["citation_files_sha256"],
                report_b["sides"]["current"]["inputs"]["citation_files_sha256"],
            )

    def test_quote_change_is_evidence_not_new_identity(self) -> None:
        previous_item = direct("id-a")
        current_item = direct("id-b", quote="Движения.ОстаткиАльфа.Записать(); // комментарий внутри цитаты")
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [previous_item]), {PATH_BASE: SHA_A})
            current = write_side(root / "cur", "side", envelope("snap-cur", [current_item]), {PATH_BASE: SHA_A})
            output = root / "out"
            self.assertEqual(0, run_compare(previous, current, output))
            row = load_report(output)[0]["rows"][0]
            self.assertEqual("matched_changed_evidence", row["disposition"])
            self.assertEqual(["quote"], row["evidence_delta"])
            self.assertEqual(row["previous"]["evidence_digest"][:5], "evv1_")
            self.assertNotEqual(row["semantic_id"], row["previous"]["evidence_digest"])

    def test_owner_change_is_not_a_merge_and_not_a_deletion(self) -> None:
        base_item = direct("base-1")
        ext_item = direct(
            "ext-1",
            owner="extension",
            extension_name="Расш_Склад",
            path=PATH_EXT,
        )
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [base_item]), {PATH_BASE: SHA_A})
            current = write_side(root / "cur", "side", envelope("snap-cur", [ext_item]), {PATH_EXT: SHA_A})
            output = root / "out"
            self.assertEqual(0, run_compare(previous, current, output))
            report, _markdown = load_report(output)
            dispositions = sorted(row["disposition"] for row in report["rows"])
            self.assertEqual(["new_observation", "not_observed_in_current_output"], dispositions)
            self.assertNotEqual(report["rows"][0]["semantic_id"], report["rows"][1]["semantic_id"])
            for row in report["rows"]:
                self.assertFalse(row["deletion_asserted"])
                self.assertTrue(row["configuration_absence_unknown"])
            owners = {row["semantic_key"]["owner"] for row in report["rows"]}
            self.assertEqual({"base", "extension:Расш_Склад"}, owners)

    def test_same_phrase_and_procedure_of_two_owners_stay_apart(self) -> None:
        base_item = direct("b")
        ext_item = direct("e", owner="extension", extension_name="Расш_Склад", path=PATH_EXT)
        manual_base = direct("mb", kind="manual_review_candidate", quote=QUOTE)
        manual_ext = direct(
            "me", kind="manual_review_candidate", owner="extension", extension_name="Расш_Склад", path=PATH_EXT, quote=QUOTE
        )
        with self._tmp() as root:
            payload = envelope("snap", [base_item, ext_item, manual_base, manual_ext])
            side = write_side(root / "side", "side", payload, {PATH_BASE: SHA_A, PATH_EXT: SHA_B})
            other = write_side(root / "other", "side", payload, {PATH_BASE: SHA_A, PATH_EXT: SHA_B})
            output = root / "out"
            self.assertEqual(0, run_compare(side, other, output))
            report, _markdown = load_report(output)
            matched = [row for row in report["rows"] if row["disposition"] == "matched_unchanged_evidence"]
            self.assertEqual(2, len(matched))
            self.assertEqual({row["semantic_key"]["owner"] for row in matched}, {"base", "extension:Расш_Склад"})
            self.assertEqual(len({row["semantic_id"] for row in matched}), 2)
            reviews = [row for row in report["rows"] if row["disposition"] == "review_required"]
            self.assertEqual(4, len(reviews))
            self.assertTrue(all(row["semantic_id"] is None for row in reviews))
            self.assertTrue(all(row["review_reason"] == "identity_insufficient" for row in reviews))

    def test_ambiguous_duplicate_key_is_not_merged(self) -> None:
        previous_item = direct("only")
        first = direct("dup-1", quote=QUOTE)
        second = direct("dup-2", quote=QUOTE + " ")
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [previous_item]), {PATH_BASE: SHA_A})
            current = write_side(root / "cur", "side", envelope("snap-cur", [first, second]), {PATH_BASE: SHA_A})
            output = root / "out"
            self.assertEqual(0, run_compare(previous, current, output))
            report, _markdown = load_report(output)
            self.assertTrue(all(row["disposition"] == "review_required" for row in report["rows"]))
            self.assertEqual(3, len(report["rows"]))
            self.assertTrue(all(row["semantic_id"] is None for row in report["rows"]))
            self.assertTrue(all(row["review_reason"] == "ambiguous_key" for row in report["rows"]))
            self.assertTrue(all(row["merge_forbidden"] for row in report["rows"]))
            fingerprints = {row["blocked_key_fingerprint"] for row in report["rows"]}
            self.assertEqual(1, len(fingerprints))
            self.assertNotIn("not_observed_in_current_output", {row["disposition"] for row in report["rows"]})

    def test_short_register_names_are_not_resolved_or_merged(self) -> None:
        item = direct("short", register="Остатки")
        other = direct("short-2", register="Остатки", id="short-2")
        other["id"] = "short-2"
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [item]), {PATH_BASE: SHA_A})
            current = write_side(root / "cur", "side", envelope("snap-cur", [other]), {PATH_BASE: SHA_A})
            output = root / "out"
            self.assertEqual(0, run_compare(previous, current, output))
            report, _markdown = load_report(output)
            self.assertTrue(all(row["disposition"] == "review_required" for row in report["rows"]))
            self.assertTrue(all(row["review_reason"] == "register_name_not_exact" for row in report["rows"]))
            self.assertTrue(all(row["semantic_id"] is None for row in report["rows"]))

    def test_same_short_name_with_different_register_types_do_not_merge(self) -> None:
        left = direct("a", register="AccumulationRegister.Остатки")
        right = direct("b", register="InformationRegister.Остатки")
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [left]), {PATH_BASE: SHA_A})
            current = write_side(root / "cur", "side", envelope("snap-cur", [right]), {PATH_BASE: SHA_A})
            output = root / "out"
            self.assertEqual(0, run_compare(previous, current, output))
            rows = load_report(output)[0]["rows"]
            self.assertEqual(
                ["new_observation", "not_observed_in_current_output"], sorted(row["disposition"] for row in rows)
            )
            self.assertNotEqual(
                rows[0]["semantic_key"]["subject"]["register"], rows[1]["semantic_key"]["subject"]["register"]
            )

    def test_foreign_document_and_foreign_slice_refuse_without_pairing(self) -> None:
        item = direct("one")
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [item]), {PATH_BASE: SHA_A})
            current = write_side(
                root / "cur",
                "side",
                envelope("snap-cur", [item], document="Document.ЧужойДокумент"),
                {PATH_BASE: SHA_A},
            )
            output = root / "out"
            before = hashes(previous + current)
            self.assertEqual(2, run_compare(previous, current, output))
            report, _markdown = load_report(output)
            self.assertFalse(report["applicable"])
            self.assertEqual("foreign_document", report["refusal_reason"])
            self.assertEqual([], report["rows"])
            self.assertEqual(before, hashes(previous + current))
            again = root / "slice"
            foreign_manifest = write_side(
                root / "slice-cur",
                "side",
                envelope("snap-cur", [direct("one")]),
                {PATH_BASE: SHA_A},
                manifest_snapshot="other-slice",
            )
            self.assertEqual(2, run_compare(previous, foreign_manifest, again))
            refused, _markdown = load_report(again)
            self.assertEqual("manifest_snapshot_mismatch", refused["refusal_reason"])
            self.assertEqual([], refused["rows"])

    def test_foreign_link_check_and_substituted_manifest_refuse(self) -> None:
        item = direct("one")
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [item]), {PATH_BASE: SHA_A})
            current = write_side(
                root / "cur",
                "side",
                envelope("snap-cur", [item]),
                {PATH_BASE: SHA_A},
                findings_sha256="f" * 64,
            )
            output = root / "out"
            before = hashes(previous + current)
            self.assertEqual(2, run_compare(previous, current, output))
            report, _markdown = load_report(output)
            self.assertEqual("findings_binding_mismatch", report["refusal_reason"])
            self.assertEqual([], report["rows"])
            self.assertEqual(before, hashes(previous + current))
            # The helper dumps its own manifest unless manifest_bytes is passed; binding uses those bytes.
            substituted = write_side(
                root / "sub",
                "side",
                envelope("snap-sub", [direct("one")]),
                {PATH_BASE: SHA_A},
            )
            link_path = substituted[1]
            link = json.loads(link_path.read_text(encoding="utf-8"))
            link["evidence_binding"]["manifest_sha256"] = "c" * 64
            link_path.write_text(json.dumps(link, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            sub_out = root / "sub-out"
            self.assertEqual(2, run_compare(previous, substituted, sub_out))
            refused, _markdown = load_report(sub_out)
            self.assertEqual("substituted_manifest", refused["refusal_reason"])
            self.assertEqual([], refused["rows"])

    def test_incomplete_output_does_not_become_absence(self) -> None:
        kept = direct("kept")
        missing = direct("gone", register="AccumulationRegister.РезервАльфа", quote="Движения.РезервАльфа.Записать();")
        gaps = [{"what": "grep_code", "note": "complete: false; выдача неполна, отсутствие кода не утверждается."}]
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [kept, missing]), {PATH_BASE: SHA_A})
            current = write_side(root / "cur", "side", envelope("snap-cur", [kept], gaps=gaps), {PATH_BASE: SHA_A})
            output = root / "out"
            self.assertEqual(0, run_compare(previous, current, output))
            report, markdown = load_report(output)
            dispositions = {row["disposition"] for row in report["rows"]}
            self.assertNotIn("not_observed_in_current_output", dispositions)
            self.assertNotIn("new_observation", dispositions)
            unknown = [row for row in report["rows"] if row["review_reason"] == "incomplete_counterpart_output"]
            self.assertEqual(1, len(unknown))
            self.assertEqual("unknown", unknown[0]["certainty"])
            self.assertFalse(unknown[0]["deletion_asserted"])
            self.assertEqual("gone", unknown[0]["previous"]["local_id"])
            self.assertIsNone(unknown[0]["current"])
            self.assertIn("не утверждается", markdown)

    def test_recorded_absence_still_denies_deletion(self) -> None:
        missing = direct("gone", register="AccumulationRegister.РезервАльфа", quote="Движения.РезервАльфа.Записать();")
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [missing]), {PATH_BASE: SHA_A})
            current = write_side(root / "cur", "side", envelope("snap-cur", []), {PATH_BASE: SHA_A})
            output = root / "out"
            self.assertEqual(0, run_compare(previous, current, output))
            row = load_report(output)[0]["rows"][0]
            self.assertEqual("not_observed_in_current_output", row["disposition"])
            self.assertFalse(row["deletion_asserted"])
            self.assertTrue(row["configuration_absence_unknown"])
            self.assertEqual("absent_from_recorded_output", row["certainty"])

    def test_owner_not_proven_blocks_disappearance(self) -> None:
        proven = direct("was")
        unproven = direct("now")
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [proven]), {PATH_BASE: SHA_A})
            current_findings = envelope("snap-cur", [unproven])
            current = write_side(
                root / "cur",
                "side",
                current_findings,
                {PATH_BASE: SHA_A},
                results=[link_result(unproven, owner="not_checked")],
            )
            output = root / "out"
            self.assertEqual(0, run_compare(previous, current, output))
            report, _markdown = load_report(output)
            self.assertNotIn("not_observed_in_current_output", {row["disposition"] for row in report["rows"]})
            self.assertNotIn("new_observation", {row["disposition"] for row in report["rows"]})
            reasons = {row["review_reason"] for row in report["rows"]}
            self.assertIn("possible_unkeyed_counterpart", reasons)
            self.assertIn("owner_unresolved", reasons)

    def test_rerun_is_exclusive_and_inputs_stay_put(self) -> None:
        item = direct("one")
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [item]), {PATH_BASE: SHA_A})
            current = write_side(root / "cur", "side", envelope("snap-cur", [item]), {PATH_BASE: SHA_A})
            output = root / "out"
            before = hashes(previous + current)
            self.assertEqual(0, run_compare(previous, current, output))
            first_json = (output / "comparison.json").read_bytes()
            first_md = (output / "comparison.md").read_bytes()
            self.assertEqual(1, run_compare(previous, current, output))
            self.assertEqual(first_json, (output / "comparison.json").read_bytes())
            self.assertEqual(first_md, (output / "comparison.md").read_bytes())
            self.assertEqual(before, hashes(previous + current))
            other = root / "out-2"
            self.assertEqual(0, run_compare(previous, current, other))
            self.assertEqual(first_json, (other / "comparison.json").read_bytes())
            self.assertEqual(first_md, (other / "comparison.md").read_bytes())

    def test_partial_write_removes_the_new_directory(self) -> None:
        item = direct("one")
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [item]), {PATH_BASE: SHA_A})
            current = write_side(root / "cur", "side", envelope("snap-cur", [item]), {PATH_BASE: SHA_A})
            output = root / "out"
            real_write = os.write

            def fail_second(fd, data):
                if fail_second.calls >= 1:
                    raise OSError("disk full")
                fail_second.calls += 1
                return real_write(fd, data)

            fail_second.calls = 0
            with mock.patch("compare_passport_snapshots.os.write", fail_second):
                self.assertEqual(1, run_compare(previous, current, output))
            self.assertFalse(output.exists())

    def test_public_prihod_self_compare_does_not_confirm_or_use_ordinal_ids(self) -> None:
        with self._tmp() as root:
            previous = (
                PUBLIC / "prihod-tovara.findings.json",
                PUBLIC / "prihod-tovara.link-check.json",
                PUBLIC / "citation-files.json",
            )
            current_dir = root / "copy"
            current_dir.mkdir()
            current = tuple(current_dir / path.name for path in previous)
            for source, target in zip(previous, current, strict=True):
                target.write_bytes(source.read_bytes())
            output = root / "out"
            before = hashes(previous + current)
            self.assertEqual(0, run_compare(previous, current, output))
            report, markdown = load_report(output)
            self.assertEqual(before, hashes(previous + current))
            self.assertTrue(report["applicable"])
            self.assertEqual("Document.ПриходТовара", report["document"])
            self.assertEqual(0, report["auto_confirmed"])
            self.assertFalse(report["file_bytes_compared"])
            self.assertEqual("unbound", report["sides"]["previous"]["manifest_binding"])
            self.assertTrue(report["sides"]["previous"]["search_incomplete"])
            self._assert_six_input_hashes(report, previous, current)
            matched = [row for row in report["rows"] if row["disposition"] == "matched_unchanged_evidence"]
            self.assertEqual(
                [
                    "syn-base-write",
                    "syn-ext-write",
                    "syn-register-declared",
                    "syn-unconfirmed-branch",
                ],
                sorted(row["previous"]["local_id"] for row in matched),
            )
            self.assertTrue(all(row["file_bytes_compared"] is False for row in report["rows"]))
            bad = next(row for row in report["rows"] if self._local_id(row) == "syn-bad-range")
            self.assertEqual("review_required", bad["disposition"])
            self.assertEqual("unverified_link_status", bad["review_reason"])
            self.assertEqual("unknown", bad["certainty"])
            self.assertEqual("syn-bad-range", bad["previous"]["local_id"])
            self.assertEqual("syn-bad-range", bad["current"]["local_id"])
            self.assertIsNotNone(bad["semantic_id"])
            self.assertNotEqual("matched_unchanged_evidence", bad["disposition"])
            base = next(row for row in matched if row["previous"]["local_id"] == "syn-base-write")
            ext = next(row for row in matched if row["previous"]["local_id"] == "syn-ext-write")
            self.assertNotEqual(base["semantic_id"], ext["semantic_id"])
            self.assertEqual("base", base["semantic_key"]["owner"])
            self.assertEqual("extension:Расш_Склад", ext["semantic_key"]["owner"])
            self.assertEqual("Document.ПриходТовара.ObjectModule", base["semantic_key"]["subject"]["module"])
            self.assertEqual("AccumulationRegister.ОстаткиТоваров", base["semantic_key"]["subject"]["register"])
            declared = next(row for row in matched if row["previous"]["local_id"] == "syn-register-declared")
            self.assertEqual("register_declaration", declared["observation_class"])
            self.assertNotIn("line_start", declared["semantic_key"]["subject"])
            dynamic = next(row for row in matched if row["previous"]["local_id"] == "syn-unconfirmed-branch")
            self.assertEqual("dynamic_call", dynamic["observation_class"])
            self.assertNotIn("register", dynamic["semantic_key"]["subject"])
            reviews = [row for row in report["rows"] if row["disposition"] == "review_required"]
            self.assertEqual(
                ["syn-bad-range", "syn-missing-path", "syn-missing-path"],
                sorted(self._local_id(row) for row in reviews),
            )
            missing = [row for row in reviews if self._local_id(row) == "syn-missing-path"]
            self.assertEqual({"owner_unresolved"}, {row["review_reason"] for row in missing})
            self.assertNotIn("код удалён", markdown)
            self.assertIn("не является подтверждением", markdown)
            self.assertIn("не является квалифицированным манифестом всей выгрузки", markdown)

    def test_substituted_result_path_is_not_the_same_finding(self) -> None:
        item = direct("one")
        forged = direct("two", path="Documents/Синтетика/Ext/ManagerModule.bsl")
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [item]), {PATH_BASE: SHA_A})
            current = write_side(root / "cur", "side", envelope("snap-cur", [item, forged]), {PATH_BASE: SHA_A})
            link_path = current[1]
            link = json.loads(link_path.read_text(encoding="utf-8"))
            for result in link["results"]:
                if result["id"] == "one":
                    result["path"] = "CommonModules/Чужой/Ext/Module.bsl"
            link_path.write_text(json.dumps(link, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            output = root / "out"
            before = hashes(previous + current)
            self.assertEqual(2, run_compare(previous, current, output))
            report, _markdown = load_report(output)
            self.assertFalse(report["applicable"])
            self.assertEqual("link_check_path_mismatch", report["refusal_reason"])
            self.assertEqual([], report["rows"])
            self.assertEqual(before, hashes(previous + current))
            self._assert_six_input_hashes(report, previous, current)

    def test_bound_empty_citation_files_do_not_claim_compared_bytes(self) -> None:
        listed = direct("listed")
        missing = direct(
            "missing",
            register="AccumulationRegister.РезервАльфа",
            quote="Движения.РезервАльфа.Записать();",
            path="CommonModules/Общий/Ext/Module.bsl",
        )
        with self._tmp() as root:
            previous = write_side(
                root / "prev",
                "side",
                envelope("snap-prev", [listed, missing]),
                {},
                results=[link_result(listed, files="not_listed"), link_result(missing, files="not_listed")],
            )
            current = write_side(
                root / "cur",
                "side",
                envelope("snap-cur", [listed, missing]),
                {},
                results=[link_result(listed, files="not_listed"), link_result(missing, files="not_listed")],
            )
            output = root / "out"
            self.assertEqual(0, run_compare(previous, current, output))
            report, markdown = load_report(output)
            self.assertTrue(report["applicable"])
            self.assertFalse(report["file_bytes_compared"])
            self.assertGreaterEqual(len(report["rows"]), 1)
            self.assertTrue(all(row["file_bytes_compared"] is False for row in report["rows"]))
            self.assertNotIn("matched_unchanged_evidence", {row["disposition"] for row in report["rows"]})
            self.assertTrue(all(row["review_reason"] == "unverified_link_status" for row in report["rows"]))
            self.assertIn("не является квалифицированным манифестом всей выгрузки", markdown)
            self._assert_six_input_hashes(report, previous, current)

            verified = direct("bytes")
            without_hash = direct(
                "status-only",
                register="AccumulationRegister.РезервАльфа",
                quote="Движения.РезервАльфа.Записать();",
                path="CommonModules/БезХеша/Ext/Module.bsl",
            )
            both = write_side(
                root / "both",
                "side",
                envelope("snap-both", [verified, without_hash]),
                {PATH_BASE: SHA_A},
                results=[link_result(verified), link_result(without_hash)],
            )
            # Второй путь заявлен как match, но в citation-files его нет.
            mixed = root / "mixed"
            self.assertEqual(0, run_compare(both, both, mixed))
            mixed_report, _mixed_md = load_report(mixed)
            by_id = {row["previous"]["local_id"]: row for row in mixed_report["rows"]}
            self.assertTrue(by_id["bytes"]["file_bytes_compared"])
            self.assertFalse(by_id["status-only"]["file_bytes_compared"])
            self.assertEqual("review_required", by_id["status-only"]["disposition"])
            self.assertEqual("inconsistent_link_evidence", by_id["status-only"]["review_reason"])
            self.assertFalse(mixed_report["file_bytes_compared"])
            self.assertEqual(
                evidence_digest(evidence_for(without_hash, None)),
                by_id["status-only"]["previous"]["evidence_digest"],
            )
            self.assertEqual(
                evidence_digest(evidence_for(verified, SHA_A)),
                by_id["bytes"]["previous"]["evidence_digest"],
            )

    def test_canonical_extension_owner_with_real_link_checker(self) -> None:
        """Production collector emits extensions/<name>, not a bare name."""
        import shutil

        fixture = ROOT / "tests" / "fixtures" / "passport-demo-dump"
        replay = ROOT / "demo-showcase" / "passport-review" / "evidence-binding-2026-12-22" / "replay"
        baseline = json.loads((replay / "findings.json").read_text(encoding="utf-8"))
        chosen = [item for item in baseline["findings"] if item["id"] in {"grep-007", "grep-011"}]
        self.assertEqual(2, len(chosen))
        with self._tmp() as root:
            sides = []
            for name, shift in (("before", 0), ("after", 1)):
                export = root / f"export-{name}"
                shutil.copytree(fixture, export)
                side = json.loads(json.dumps(baseline))
                side["snapshot"]["id"] = name
                side["findings"] = json.loads(json.dumps(chosen))
                listed = {}
                for item in side["findings"]:
                    source = export / item["path"]
                    # The procedure is supplied explicitly from the public source,
                    # not guessed from the saved replay (which omits it).
                    self.assertTrue(source.read_text(encoding="utf-8").startswith("Процедура ОбработкаПроведения("))
                    item["procedure"] = "ОбработкаПроведения"
                    if item["owner"] == "extension" and shift:
                        source.write_bytes("// Сдвиг строки\n".encode() + source.read_bytes())
                        item["line_start"] += shift
                        item["line_end"] += shift
                    listed[item["path"]] = hashlib.sha256(source.read_bytes()).hexdigest()
                inputs = write_side(root / name, "side", side, listed)
                # Replace the synthetic status-only report with actual producer output.
                inputs[1].unlink()
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "scripts/31_check_passport_links.py"),
                        str(inputs[0]),
                        "--export-root",
                        str(export),
                        "--manifest",
                        str(inputs[2]),
                        "--module-map",
                        str(replay / "module-map.json"),
                        "--output",
                        str(inputs[1]),
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(0, proc.returncode, proc.stderr)
                result = json.loads(inputs[1].read_text(encoding="utf-8"))
                self.assertTrue(
                    all(row[k]["status"] == "match" for row in result["results"] for k in ("text", "files", "owner"))
                )
                sides.append(inputs)
            output = root / "comparison"
            self.assertEqual(0, run_compare(*sides, output))
            report, _ = load_report(output)
            self.assertEqual(2, len(report["rows"]))
            by_owner = {row["semantic_key"]["owner"]: row for row in report["rows"]}
            self.assertEqual("matched_unchanged_evidence", by_owner["base"]["disposition"])
            self.assertEqual("matched_changed_evidence", by_owner["extension:Расш_Пробы"]["disposition"])
            self.assertEqual(
                ["cited_file_sha256", "line_end", "line_start"], by_owner["extension:Расш_Пробы"]["evidence_delta"]
            )
            self.assertTrue(report["file_bytes_compared"])
            self.assertEqual(0, report["auto_confirmed"])

    def test_real_saved_collector_chain_with_synthetic_comment_shift(self) -> None:
        """No test-injected procedure in findings: the collector attaches it."""
        import shutil

        fixture = ROOT / "tests/fixtures/passport-demo-dump"
        replay = ROOT / "tests/fixtures/passport-review-live-replay-67"
        path = "extensions/Расш_Пробы/Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"
        with self._tmp() as directory:
            source = directory / "changed-export"
            raw = directory / "changed-raw"
            shutil.copytree(fixture, source)
            shutil.copytree(replay / "raw", raw)
            changed_file = source / path
            changed_bytes = "// Синтетический сдвиг строк\n".encode() + changed_file.read_bytes()
            changed_file.write_bytes(changed_bytes)

            # Explicit synthetic replay: update only the affected exact records
            # for the public line shift, not a claim of live MCP on this side.
            grep_path = raw / "grep_code.target-002.stdio.json"
            grep = json.loads(grep_path.read_text(encoding="utf-8"))
            grep_payload = json.loads(grep["result"]["content"][0]["text"])
            lines = grep_payload["result"]["files"][path]
            grep_payload["result"]["files"][path] = [
                f"{int(line.split(': ', 1)[0]) + 1}: {line.split(': ', 1)[1]}" for line in lines
            ]
            grep["result"]["content"][0]["text"] = json.dumps(grep_payload, ensure_ascii=False, separators=(",", ":"))
            dump(grep_path, grep)
            summary_path = raw / "file-summary-1002.stdio.json"
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            summary_payload = json.loads(summary["result"]["content"][0]["text"])
            result = summary_payload["result"]
            self.assertEqual(path, result["file"]["path"])
            result["file"]["file_size"] = len(changed_bytes)
            result["file"]["lines_total"] += 1
            for procedure in result["functions"]:
                procedure["line_start"] += 1
                procedure["line_end"] += 1
            summary["result"]["content"][0]["text"] = json.dumps(summary_payload, ensure_ascii=False, separators=(",", ":"))
            dump(summary_path, summary)
            requests_path = raw / "mcp-requests.json"
            requests = json.loads(requests_path.read_text(encoding="utf-8"))
            requests["origin"] = "synthetic-fixture"
            for name, record in requests["responses"].items():
                record["response_sha256"] = hashlib.sha256((raw / name).read_bytes()).hexdigest()
            dump(requests_path, requests)
            capture = directory / "capture.json"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/35_export_preflight.py"),
                    "capture",
                    "--export-root",
                    str(source),
                    "--declaration",
                    str(ROOT / "tests/fixtures/export-preflight/declaration.passport-demo-dump.json"),
                    "--output",
                    str(capture),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(0, proc.returncode, proc.stderr)
            sides = []
            for name, export, responses, qualified in (
                ("before", fixture, replay / "raw", replay / "capture.json"),
                ("after", source, raw, capture),
            ):
                output = directory / name
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "scripts/33_collect_passport_review.py"),
                        "--document",
                        "Document.ПеремещениеПроб",
                        "--export-root",
                        str(export),
                        "--saved-responses",
                        str(responses),
                        "--preflight",
                        str(qualified),
                        "--snapshot-id",
                        name,
                        "--snapshot-date",
                        "2026-12-27",
                        "--output",
                        str(output),
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(0, proc.returncode, proc.stderr)
                run = json.loads((output / "run.json").read_text(encoding="utf-8"))
                self.assertEqual("saved-mcp", run["mode"])
                self.assertEqual(0, run["automatic_confirmations"])
                findings = json.loads((output / "findings.json").read_text(encoding="utf-8"))
                self.assertTrue(all(item["status"] == "draft" for item in findings["findings"]))
                sides.append(tuple(output / file for file in ("findings.json", "link-check.json", "citation-files.json")))
            output = directory / "diff"
            before = hashes(sides[0] + sides[1])
            self.assertEqual(0, run_compare(*sides, output))
            report, _ = load_report(output)
            self.assertEqual(before, hashes(sides[0] + sides[1]))
            self.assertEqual(1, report["counts"]["matched_changed_evidence"])
            self.assertEqual(3, report["counts"]["matched_unchanged_evidence"])
            self.assertEqual(12, report["counts"]["review_required"])
            self.assertEqual(0, report["auto_confirmed"])
            self.assertFalse(report["decisions_carried"])
            changed = next(row for row in report["rows"] if row["disposition"] == "matched_changed_evidence")
            self.assertEqual("extension:Расш_Пробы", changed["semantic_key"]["owner"])
            self.assertEqual(["cited_file_sha256", "line_end", "line_start"], changed["evidence_delta"])
            self.assertEqual(
                2,
                sum(
                    row["observation_class"] == "register_declaration" and row["disposition"] == "matched_unchanged_evidence"
                    for row in report["rows"]
                ),
            )

    def test_conflicting_extension_owner_does_not_get_semantic_key(self) -> None:
        item = direct("foreign-owner", owner="extension", extension_name="extensions/Чужое", path=PATH_EXT)
        with self._tmp() as root:
            side = write_side(root / "one", "side", envelope("snap", [item]), {PATH_EXT: SHA_A})
            output = root / "out"
            self.assertEqual(0, run_compare(side, side, output))
            report, _ = load_report(output)
            self.assertEqual(2, len(report["rows"]))
            self.assertTrue(all(row["semantic_id"] is None for row in report["rows"]))
            self.assertTrue(all(row["review_reason"] == "owner_path_conflict" for row in report["rows"]))

    def test_matching_status_cannot_hide_invalid_citation_shape(self) -> None:
        invalid = direct("invalid", line_start=0, line_end=0)
        with self._tmp() as root:
            side = write_side(root / "one", "side", envelope("snap", [invalid]), {PATH_BASE: SHA_A})
            output = root / "out"
            self.assertEqual(0, run_compare(side, side, output))
            report, _ = load_report(output)
            self.assertEqual("review_required", report["rows"][0]["disposition"])
            self.assertFalse(report["rows"][0]["file_bytes_compared"])
            self.assertEqual("inconsistent_link_evidence", report["rows"][0]["review_reason"])

    def test_report_names_six_input_hashes_without_calling_citation_files_qualified(self) -> None:
        item = direct("one")
        with self._tmp() as root:
            previous = write_side(root / "prev", "side", envelope("snap-prev", [item]), {PATH_BASE: SHA_A})
            current = write_side(root / "cur", "side", envelope("snap-cur", [item]), {PATH_BASE: SHA_B})
            output = root / "out"
            self.assertEqual(0, run_compare(previous, current, output))
            report, markdown = load_report(output)
            self._assert_six_input_hashes(report, previous, current)
            blob = json.dumps(report, ensure_ascii=False)
            self.assertNotIn("qualified_manifest", blob)
            self.assertNotIn("whole_export_manifest", blob)
            self.assertNotIn(
                "квалифицированный манифест всей выгрузки",
                blob.replace("не является квалифицированным манифестом всей выгрузки", ""),
            )
            self.assertIn("не является квалифицированным манифестом всей выгрузки", markdown)
            self.assertIn(report["sides"]["previous"]["inputs"]["citation_files_sha256"], markdown)
            self.assertIn(report["sides"]["current"]["inputs"]["findings_sha256"], markdown)

    def test_cli_subprocess_on_public_fixture(self) -> None:
        with self._tmp() as root:
            output = root / "cli-out"
            completed = subprocess.run(
                [
                    sys.executable,
                    str(EXPERIMENT / "compare_passport_snapshots.py"),
                    "--previous-findings",
                    str(PUBLIC / "prihod-tovara.findings.json"),
                    "--previous-link-check",
                    str(PUBLIC / "prihod-tovara.link-check.json"),
                    "--previous-manifest",
                    str(PUBLIC / "citation-files.json"),
                    "--current-findings",
                    str(PUBLIC / "prihod-tovara.findings.json"),
                    "--current-link-check",
                    str(PUBLIC / "prihod-tovara.link-check.json"),
                    "--current-manifest",
                    str(PUBLIC / "citation-files.json"),
                    "--output-dir",
                    str(output),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(0, completed.returncode, completed.stderr)
            self.assertIn("COMPARISON_JSON=", completed.stdout)
            report = json.loads((output / "comparison.json").read_text(encoding="utf-8"))
            self.assertEqual(0, report["auto_confirmed"])

    def _local_id(self, row: dict) -> str:
        side = row["previous"] or row["current"]
        return side["local_id"]

    def _assert_six_input_hashes(self, report: dict, previous, current) -> None:
        roles = ("findings_sha256", "link_check_sha256", "citation_files_sha256")
        for side_name, paths in (("previous", previous), ("current", current)):
            inputs = report["sides"][side_name]["inputs"]
            self.assertEqual(set(roles), set(inputs))
            for role, path in zip(roles, paths, strict=True):
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), inputs[role])
            self.assertNotIn("manifest_sha256", inputs)

    def _tmp(self):
        return TempfileContext(self)


class TempfileContext:
    def __init__(self, test: unittest.TestCase) -> None:
        self.test = test

    def __enter__(self) -> Path:
        import tempfile

        self.handle = tempfile.TemporaryDirectory()
        return Path(self.handle.__enter__())

    def __exit__(self, exc_type, exc, tb) -> None:
        self.handle.__exit__(exc_type, exc, tb)


if __name__ == "__main__":
    unittest.main()
