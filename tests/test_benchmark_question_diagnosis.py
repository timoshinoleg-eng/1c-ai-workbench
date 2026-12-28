# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Replay-диагностика одного синтетического вопроса. Это не прогон 1С и не 20 вопросов."""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "34_diagnose_benchmark_question.py"
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "benchmark-diagnosis"
LIVE_DIR = FIXTURE_DIR / "live-control"
CAPTURE = ROOT / "scripts" / "34_capture_benchmark_control.py"
BASE_PATH = "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"
EXT_PATH = "extensions/Расш_Пробы/Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"
GOLD_LINE = "    Движения.ОстаткиПроб.Записывать = Истина;"
NEEDED_ARGS = {
    "repo": "onec",
    "regex": "Движения\\.ОстаткиПроб\\.Записывать",
    "path_glob": BASE_PATH,
}

spec = importlib.util.spec_from_file_location("benchmark_diagnosis", SCRIPT)
assert spec and spec.loader
diagnosis = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = diagnosis
spec.loader.exec_module(diagnosis)

capture_spec = importlib.util.spec_from_file_location("benchmark_capture", CAPTURE)
assert capture_spec and capture_spec.loader
capture = importlib.util.module_from_spec(capture_spec)
sys.modules[capture_spec.name] = capture
capture_spec.loader.exec_module(capture)


def _envelope(files: dict[str, list[str]], *, truncated: bool = False) -> dict[str, Any]:
    payload = {
        "result": {"files": files, "limit": 30, "shown": sum(len(rows) for rows in files.values()), "truncated": truncated}
    }
    return {
        "jsonrpc": "2.0",
        "id": 4,
        "result": {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], "isError": False},
    }


def _etalon() -> dict[str, Any]:
    return {
        "question_id": "synth-posting-base-line2",
        "owner": "база",
        "path": BASE_PATH,
        "line_start": 2,
        "line_end": 2,
        "quote": GOLD_LINE,
        "needed_tool": "grep_code",
        "needed_arguments": dict(NEEDED_ARGS),
    }


def _verdict(*, correct: bool) -> dict[str, Any]:
    return {
        "question_id": "synth-posting-base-line2",
        "correct": correct,
        "critical": False,
        "search_seconds": 12,
        "review_seconds": 4,
        "fix_seconds": 0 if correct else 9,
        "aggregator_verdict": "NOT_SCORED",
    }


def _module_map() -> dict[str, Any]:
    return json.loads((FIXTURE_DIR / "module-map.json").read_text(encoding="utf-8"))


def _control(files: dict[str, list[str]], **overrides: Any) -> dict[str, Any]:
    call = {
        "status": "RUN",
        "tool": "grep_code",
        "arguments": dict(NEEDED_ARGS),
        "response": _envelope(files),
    }
    call.update(overrides)
    return call


def _found_files() -> dict[str, list[str]]:
    return {BASE_PATH: [f"2: {GOLD_LINE}"]}


def _bundle(**overrides: Any) -> dict[str, Any]:
    payload = {
        "schema": "1c-benchmark-question-bundle",
        "schema_version": 1,
        "etalon": _etalon(),
        "control": _control(_found_files()),
        "trace": {
            "steps": [
                {
                    "id": "step-grep",
                    "tool": "grep_code",
                    "arguments": dict(NEEDED_ARGS),
                    "response": _envelope(_found_files()),
                }
            ]
        },
        "verdict": _verdict(correct=True),
        "fallback": {"used": False, "rg_hit": False},
        "module_map": _module_map(),
    }
    payload.update(overrides)
    return payload


_OWNER_OMITTED = object()
READ_FILE_PATH = "synthetic/Module.bsl"
READ_FILE_LINE = "    SyntheticResult = True;"


def _read_file_bundle(
    *,
    control_owner: object = _OWNER_OMITTED,
    agent_owner: object = _OWNER_OMITTED,
    etalon_owner: str = "база",
    map_owner: str = "база",
    extension_name: str = "",
) -> dict[str, Any]:
    arguments = {"repo": "public-demo", "path": READ_FILE_PATH, "line_start": 2, "line_end": 2}

    def response(owner: object) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "path": READ_FILE_PATH,
            "line_start": 2,
            "content": READ_FILE_LINE,
        }
        if owner is not _OWNER_OMITTED:
            payload["owner"] = owner
        return {"result": payload}

    def call(owner: object) -> dict[str, Any]:
        return {
            "status": "RUN",
            "tool": "read_file",
            "arguments": dict(arguments),
            "response": response(owner),
        }

    return {
        "schema": "1c-benchmark-question-bundle",
        "schema_version": 1,
        "etalon": {
            "question_id": "synthetic-owner-semantics",
            "owner": etalon_owner,
            "path": READ_FILE_PATH,
            "line_start": 2,
            "line_end": 2,
            "quote": READ_FILE_LINE,
            "needed_tool": "read_file",
            "needed_arguments": dict(arguments),
        },
        "control": call(control_owner),
        "trace": {
            "steps": [
                {
                    "id": "first-read",
                    "tool": "read_file",
                    "arguments": dict(arguments),
                    "response": response(agent_owner),
                }
            ]
        },
        "verdict": {
            "question_id": "synthetic-owner-semantics",
            "correct": True,
            "critical": False,
            "search_seconds": 7,
            "review_seconds": 2,
            "fix_seconds": 0,
            "aggregator_verdict": "NOT_SCORED",
        },
        "fallback": {"used": False, "rg_hit": False},
        "module_map": {
            "modules": [
                {
                    "code_path": READ_FILE_PATH,
                    "extension_name": extension_name,
                    "owner": map_owner,
                    "module_type": "ObjectModule",
                }
            ]
        },
    }


class BenchmarkQuestionDiagnosisTests(unittest.TestCase):
    def test_published_replay_matches_expected_reason(self) -> None:
        actual, expected = diagnosis.replay_published()
        self.assertTrue(diagnosis.diagnosis_matches_expected(actual, expected), actual)
        self.assertEqual(actual["reason"], diagnosis.REASON_AGENT_SKIPPED)
        self.assertEqual(actual["real_20_question_benchmark"], "NOT_RUN")

    def test_cli_replay_from_checkout(self) -> None:
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--replay"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["reason"], diagnosis.REASON_AGENT_SKIPPED)
        self.assertIn("REPLAY_PASS", completed.stderr)

    def test_control_not_run(self) -> None:
        result = diagnosis.diagnose(_bundle(control={"status": "NOT_RUN"}, trace=None))
        self.assertEqual(result["reason"], diagnosis.REASON_CONTROL_NOT_RUN)
        self.assertFalse(result["indexer_defect"])

    def test_timeout_is_not_indexer_defect(self) -> None:
        result = diagnosis.diagnose(
            _bundle(
                control={"status": "RUN", "tool": "grep_code", "arguments": dict(NEEDED_ARGS), "error": {"kind": "timeout"}}
            )
        )
        self.assertEqual(result["reason"], diagnosis.REASON_TIMEOUT)
        self.assertFalse(result["indexer_defect"])

    def test_truncated_is_not_indexer_defect(self) -> None:
        result = diagnosis.diagnose(
            _bundle(control=_control(_found_files(), response=_envelope(_found_files(), truncated=True)))
        )
        self.assertEqual(result["reason"], diagnosis.REASON_TRUNCATED)
        self.assertFalse(result["indexer_defect"])

    def test_complete_addressed_response_without_etalon(self) -> None:
        result = diagnosis.diagnose(
            _bundle(
                control=_control({BASE_PATH: ["3:     Движение = Движения.ОстаткиПроб.Добавить();"]}),
                verdict=_verdict(correct=False),
            )
        )
        self.assertEqual(result["reason"], diagnosis.REASON_INDEX_MISS)
        self.assertTrue(result["indexer_defect"])

    def test_agent_did_not_call_needed_tool(self) -> None:
        result = diagnosis.diagnose(
            _bundle(
                trace={
                    "steps": [
                        {
                            "id": "step-profile",
                            "tool": "get_object_profile",
                            "arguments": {"full_name": "Document.ПеремещениеПроб"},
                        }
                    ]
                },
                verdict=_verdict(correct=False),
            )
        )
        self.assertEqual(result["reason"], diagnosis.REASON_AGENT_SKIPPED)
        self.assertEqual(result["trace_step"], "step-profile")

    def test_agent_called_with_other_path_or_filter(self) -> None:
        other_args = dict(NEEDED_ARGS)
        other_args["path_glob"] = EXT_PATH
        result = diagnosis.diagnose(
            _bundle(
                trace={
                    "steps": [
                        {
                            "id": "step-wrong-filter",
                            "tool": "grep_code",
                            "arguments": other_args,
                            "response": _envelope({EXT_PATH: [f"2: {GOLD_LINE}"]}),
                        }
                    ]
                },
                verdict=_verdict(correct=False),
            )
        )
        self.assertEqual(result["reason"], diagnosis.REASON_AGENT_FILTER)
        self.assertEqual(result["trace_step"], "step-wrong-filter")

    def test_tool_returned_evidence_but_answer_wrong(self) -> None:
        result = diagnosis.diagnose(_bundle(verdict=_verdict(correct=False)))
        self.assertEqual(result["reason"], diagnosis.REASON_ANSWER_WRONG)
        self.assertEqual(result["preserved_verdict"]["correct"], False)
        self.assertEqual(result["trace_step"], "step-grep")

    def test_rg_saved_answer_after_miss(self) -> None:
        result = diagnosis.diagnose(
            _bundle(
                control=_control({BASE_PATH: ["3:     Движение = Движения.ОстаткиПроб.Добавить();"]}),
                verdict=_verdict(correct=True),
                fallback={"used": True, "rg_hit": True},
            )
        )
        self.assertEqual(result["reason"], diagnosis.REASON_RG_SAVED)
        self.assertEqual(result["preserved_verdict"]["correct"], True)
        self.assertFalse(result["indexer_defect"])

    def test_false_match_path_from_one_record_lines_from_another(self) -> None:
        result = diagnosis.diagnose(
            _bundle(
                control=_control(
                    {
                        BASE_PATH: ["3:     Движение = Движения.ОстаткиПроб.Добавить();"],
                        EXT_PATH: [f"2: {GOLD_LINE}"],
                    }
                ),
                verdict=_verdict(correct=False),
            )
        )
        self.assertEqual(result["reason"], diagnosis.REASON_FALSE_MATCH)
        self.assertFalse(result["indexer_defect"])

    def test_false_match_same_code_other_owner(self) -> None:
        result = diagnosis.diagnose(
            _bundle(
                control=_control({EXT_PATH: [f"2: {GOLD_LINE}"]}),
                verdict=_verdict(correct=False),
            )
        )
        self.assertEqual(result["reason"], diagnosis.REASON_FALSE_MATCH)
        self.assertFalse(result["indexer_defect"])

    def test_transport_error_is_not_indexer_defect(self) -> None:
        result = diagnosis.diagnose(
            _bundle(
                control={
                    "status": "RUN",
                    "tool": "grep_code",
                    "arguments": dict(NEEDED_ARGS),
                    "error": {"kind": "transport"},
                }
            )
        )
        self.assertEqual(result["reason"], diagnosis.REASON_TRANSPORT)
        self.assertFalse(result["indexer_defect"])

    def test_different_arguments_are_not_indexer_defect(self) -> None:
        other = dict(NEEDED_ARGS)
        other["path_glob"] = EXT_PATH
        result = diagnosis.diagnose(
            _bundle(control=_control(_found_files(), arguments=other), verdict=_verdict(correct=False))
        )
        self.assertEqual(result["reason"], diagnosis.REASON_ARGUMENTS)
        self.assertFalse(result["indexer_defect"])

    def test_incomplete_response_is_not_indexer_defect(self) -> None:
        result = diagnosis.diagnose(
            _bundle(
                control={
                    "status": "RUN",
                    "tool": "grep_code",
                    "arguments": dict(NEEDED_ARGS),
                    "response": {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "result": {"content": [{"type": "text", "text": "{}"}], "isError": False},
                    },
                },
                verdict=_verdict(correct=False),
            )
        )
        self.assertEqual(result["reason"], diagnosis.REASON_INCOMPLETE)
        self.assertFalse(result["indexer_defect"])

    def test_missing_owner_map_does_not_guess_owner(self) -> None:
        result = diagnosis.diagnose(_bundle(module_map=None, verdict=_verdict(correct=False)))
        self.assertEqual(result["reason"], diagnosis.REASON_UNDETERMINED)
        self.assertIn("карта владельца или ручная сверка", result["missing"])

    def test_unknown_explicit_owner_in_control_is_undetermined(self) -> None:
        bundle = _read_file_bundle(control_owner="unrecognized-owner", agent_owner="unrecognized-owner")
        original_verdict = dict(bundle["verdict"])
        result = diagnosis.diagnose(bundle)
        self.assertEqual(result["reason"], diagnosis.REASON_UNDETERMINED)
        self.assertEqual(result["trace_step"], "control")
        self.assertFalse(result["indexer_defect"])
        self.assertEqual(bundle["verdict"], original_verdict)
        self.assertEqual(result["preserved_verdict"]["correct"], True)
        self.assertEqual(result["preserved_verdict"]["search_seconds"], 7)
        self.assertEqual(result["preserved_verdict"]["review_seconds"], 2)
        self.assertEqual(result["preserved_verdict"]["fix_seconds"], 0)
        self.assertEqual(result["preserved_verdict"]["aggregator_verdict"], "NOT_SCORED")
        self.assertEqual(result["real_20_question_benchmark"], "NOT_RUN")

    def test_unknown_explicit_owner_in_first_read_is_undetermined(self) -> None:
        result = diagnosis.diagnose(_read_file_bundle(agent_owner="unrecognized-owner"))
        self.assertEqual(result["reason"], diagnosis.REASON_UNDETERMINED)
        self.assertEqual(result["trace_step"], "first-read")

    def test_missing_and_null_read_file_owner_use_unique_map(self) -> None:
        for owner in (_OWNER_OMITTED, None):
            for resolved_owner, extension_name in (("база", ""), ("расширение", "SyntheticExtension")):
                with self.subTest(
                    owner="missing" if owner is _OWNER_OMITTED else "null",
                    resolved_owner=resolved_owner,
                ):
                    result = diagnosis.diagnose(
                        _read_file_bundle(
                            control_owner=owner,
                            agent_owner=owner,
                            etalon_owner=resolved_owner,
                            map_owner=resolved_owner,
                            extension_name=extension_name,
                        )
                    )
                    self.assertEqual(result["reason"], diagnosis.REASON_EVIDENCE_KEPT)

    def test_explicit_matching_read_file_owner_is_accepted(self) -> None:
        result = diagnosis.diagnose(_read_file_bundle(control_owner="база", agent_owner="база"))
        self.assertEqual(result["reason"], diagnosis.REASON_EVIDENCE_KEPT)

    def test_explicit_matching_extension_owner_is_accepted(self) -> None:
        result = diagnosis.diagnose(
            _read_file_bundle(
                control_owner="расширение",
                agent_owner="расширение",
                etalon_owner="расширение",
                map_owner="расширение",
                extension_name="SyntheticExtension",
            )
        )
        self.assertEqual(result["reason"], diagnosis.REASON_EVIDENCE_KEPT)

    def test_explicit_conflicting_read_file_owner_is_not_overridden_by_map(self) -> None:
        result = diagnosis.diagnose(_read_file_bundle(control_owner="расширение", agent_owner="расширение"))
        self.assertEqual(result["reason"], diagnosis.REASON_UNDETERMINED)

    def test_nonstring_and_empty_explicit_read_file_owner_are_not_overridden(self) -> None:
        for owner in (False, ""):
            with self.subTest(owner=owner):
                result = diagnosis.diagnose(_read_file_bundle(control_owner=owner, agent_owner=owner))
                self.assertEqual(result["reason"], diagnosis.REASON_UNDETERMINED)

    def test_ownerless_grep_findings_remain_compatible_with_unique_map(self) -> None:
        result = diagnosis.diagnose(_bundle())
        self.assertEqual(result["reason"], diagnosis.REASON_EVIDENCE_KEPT)

    def test_quote_match_does_not_rewrite_correct(self) -> None:
        bundle = _bundle(verdict=_verdict(correct=False))
        before = json.dumps(bundle["verdict"], sort_keys=True)
        result = diagnosis.diagnose(bundle)
        self.assertEqual(json.dumps(bundle["verdict"], sort_keys=True), before)
        self.assertEqual(result["preserved_verdict"]["correct"], False)
        self.assertEqual(result["preserved_verdict"]["search_seconds"], 12)
        self.assertEqual(result["preserved_verdict"]["aggregator_verdict"], "NOT_SCORED")
        self.assertNotEqual(result["reason"], diagnosis.REASON_EVIDENCE_KEPT)

    def test_conflicting_fallback_is_undetermined(self) -> None:
        result = diagnosis.diagnose(
            _bundle(
                control=_control({BASE_PATH: ["3:     Движение = Движения.ОстаткиПроб.Добавить();"]}),
                verdict=_verdict(correct=False),
                fallback={"used": True, "rg_hit": True},
            )
        )
        self.assertEqual(result["reason"], diagnosis.REASON_UNDETERMINED)
        self.assertTrue(result["missing"])

    def test_output_file_is_not_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_path = Path(tmp) / "bundle.json"
            output_path = Path(tmp) / "diagnosis.json"
            bundle_path.write_text(json.dumps(_bundle(verdict=_verdict(correct=False))), encoding="utf-8")
            output_path.write_text("keep-me\n", encoding="utf-8")
            completed = subprocess.run(
                [sys.executable, str(SCRIPT), "--bundle", str(bundle_path), "--output", str(output_path)],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(completed.returncode, 1)
            self.assertEqual(output_path.read_text(encoding="utf-8"), "keep-me\n")

    def test_cli_writes_new_output_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_path = Path(tmp) / "bundle.json"
            output_path = Path(tmp) / "diagnosis.json"
            bundle_path.write_text(json.dumps(_bundle(), ensure_ascii=False), encoding="utf-8")
            completed = subprocess.run(
                [sys.executable, str(SCRIPT), "--bundle", str(bundle_path), "--output", str(output_path)],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["reason"], diagnosis.REASON_EVIDENCE_KEPT)

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits; Windows uses directory ACLs")
    def test_capture_evidence_is_private_and_never_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "control.json"
            previous = os.umask(0)
            try:
                capture._write_new_text(path, "синтетика")
            finally:
                os.umask(previous)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            original = path.read_bytes()
            with self.assertRaises(FileExistsError):
                capture._write_new_text(path, "replacement")
            self.assertEqual(path.read_bytes(), original)

    def test_etalon_is_recorded_from_public_fixture_before_any_call(self) -> None:
        etalon = capture.record_etalon(ROOT / "tests" / "fixtures" / "passport-demo-dump")
        self.assertTrue(etalon["recorded_before_tool_call"])
        self.assertEqual(etalon["owner"], "база")
        self.assertEqual(etalon["path"], BASE_PATH)
        self.assertEqual(etalon["line_start"], 2)
        self.assertEqual(etalon["other_owner"]["owner"], "расширение")
        self.assertEqual(etalon["quote"], etalon["other_owner"]["quote"])

    def test_saved_live_control_is_not_replay_and_has_no_posting_map(self) -> None:
        run = json.loads((LIVE_DIR / "run.json").read_text(encoding="utf-8"))
        self.assertTrue(run["live"])
        self.assertFalse(run["replay"])
        self.assertEqual(run["status"], "PASS")
        self.assertEqual(run["indexer_source_sha"], "1149e50b43ceac653a499b72bd52bc6ad089c631")
        self.assertTrue(run["indexer_sources_match_requested_sha"])
        self.assertEqual(run["binary_version"], "code-index 0.45.0")
        self.assertEqual(run["language"], "bsl")
        listed = json.loads((LIVE_DIR / "tools-list.stdio.json").read_text(encoding="utf-8"))
        names = [item["name"] for item in listed["result"]["tools"]]
        self.assertEqual(len(names), 31)
        self.assertIn("grep_code", names)
        self.assertNotIn("posting_map", names)
        grep = next(item for item in listed["result"]["tools"] if item["name"] == "grep_code")
        self.assertIn("path_glob", grep["inputSchema"]["properties"])
        both = json.loads((LIVE_DIR / "grep_code.both-owners.stdio.json").read_text(encoding="utf-8"))
        files = json.loads(both["result"]["content"][0]["text"])["result"]["files"]
        self.assertIn(BASE_PATH, files)
        self.assertIn(EXT_PATH, files)
        control = json.loads((LIVE_DIR / "grep_code.control.stdio.json").read_text(encoding="utf-8"))
        control_files = json.loads(control["result"]["content"][0]["text"])["result"]["files"]
        self.assertEqual(list(control_files), [BASE_PATH])
        self.assertTrue(control_files[BASE_PATH][0].startswith("2: "))

    def test_live_control_without_owner_map_does_not_guess_owner(self) -> None:
        replay = json.loads((FIXTURE_DIR / "published-replay.json").read_text(encoding="utf-8"))
        replay["module_map"] = None
        result = diagnosis.diagnose(replay)
        self.assertEqual(result["reason"], diagnosis.REASON_UNDETERMINED)
        self.assertIn("карта владельца или ручная сверка", result["missing"])

    def test_wrong_gold_quote_is_not_a_match(self) -> None:
        bundle = _bundle()
        bundle["etalon"]["quote"] = "    ПодменённаяЦитата = Ложь;"
        result = diagnosis.diagnose(bundle)
        self.assertEqual(result["reason"], "неверная цитата")
        self.assertFalse(result["indexer_defect"])
        self.assertNotEqual(result["reason"], diagnosis.REASON_EVIDENCE_KEPT)

    def test_missing_gold_quote_is_undetermined(self) -> None:
        bundle = _bundle()
        bundle["etalon"].pop("quote", None)
        result = diagnosis.diagnose(bundle)
        self.assertEqual(result["reason"], diagnosis.REASON_UNDETERMINED)
        self.assertFalse(result["indexer_defect"])
        self.assertNotEqual(result["reason"], diagnosis.REASON_EVIDENCE_KEPT)

    def test_wrong_returned_quote_is_not_a_match(self) -> None:
        result = diagnosis.diagnose(_bundle(control=_control({BASE_PATH: ["2:     ПодменённаяЦитата = Ложь;"]})))
        self.assertEqual(result["reason"], "неверная цитата")
        self.assertFalse(result["indexer_defect"])

    def test_mismatched_question_id_is_undetermined(self) -> None:
        bundle = _bundle()
        bundle["verdict"]["question_id"] = "synth-other-question"
        result = diagnosis.diagnose(bundle)
        self.assertEqual(result["reason"], diagnosis.REASON_UNDETERMINED)
        self.assertTrue(result["missing"])
        self.assertFalse(result["indexer_defect"])

    def test_owner_conflict_between_response_and_map_is_not_a_match(self) -> None:
        etalon = _etalon()
        finding = {"index": 0, "path": BASE_PATH, "lines": {2: GOLD_LINE}, "owner": "база"}
        module_map = {
            "modules": [
                {
                    "code_path": BASE_PATH,
                    "extension_name": "Расш_Синтетика",
                    "owner": "расширение",
                }
            ]
        }
        result = diagnosis._match_etalon(etalon, [finding], module_map)
        self.assertFalse(result["matched"])
        self.assertTrue(result["owner_gap"])

    def test_conflicting_owner_map_does_not_confirm_owner(self) -> None:
        bundle = _bundle()
        bundle["module_map"]["modules"][0]["extension_name"] = "Расш_Синтетика"
        result = diagnosis.diagnose(bundle)
        self.assertEqual(result["reason"], diagnosis.REASON_UNDETERMINED)
        self.assertFalse(result["indexer_defect"])
        self.assertIn("карта владельца или ручная сверка", result["missing"])

    def test_extra_control_argument_is_not_an_index_miss(self) -> None:
        arguments = dict(NEEDED_ARGS)
        arguments["limit"] = 0
        control = _control({BASE_PATH: ["3:     Движение = Движения.ОстаткиПроб.Добавить();"]})
        control["arguments"] = arguments
        result = diagnosis.diagnose(_bundle(control=control, verdict=_verdict(correct=False)))
        self.assertEqual(result["reason"], diagnosis.REASON_ARGUMENTS)
        self.assertFalse(result["indexer_defect"])

    def test_retry_after_wrong_filter_is_not_counted_as_first_attempt(self) -> None:
        bundle = _bundle()
        other_args = dict(NEEDED_ARGS)
        other_args["path_glob"] = EXT_PATH
        first = {
            "id": "step-first-wrong-filter",
            "tool": "grep_code",
            "arguments": other_args,
            "response": _envelope({EXT_PATH: [f"2: {GOLD_LINE}"]}),
        }
        bundle["trace"]["steps"].insert(0, first)
        result = diagnosis.diagnose(bundle)
        self.assertEqual(result["reason"], "повторная попытка вместо первой")
        self.assertEqual(result["trace_step"], "step-first-wrong-filter")
        self.assertFalse(result["indexer_defect"])
        self.assertNotEqual(result["reason"], diagnosis.REASON_EVIDENCE_KEPT)

    def test_omitted_truncated_flag_is_not_a_complete_index_miss(self) -> None:
        payload = {
            "result": {
                "files": {BASE_PATH: ["3:     Движение = Движения.ОстаткиПроб.Добавить();"]},
                "limit": 30,
                "shown": 1,
            }
        }
        response = {
            "jsonrpc": "2.0",
            "id": 4,
            "result": {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], "isError": False},
        }
        result = diagnosis.diagnose(_bundle(control=_control({}, response=response), verdict=_verdict(correct=False)))
        self.assertEqual(result["reason"], diagnosis.REASON_INCOMPLETE)
        self.assertFalse(result["indexer_defect"])

    def test_capture_arguments_follow_the_first_schema(self) -> None:
        etalon = capture.record_etalon(ROOT / "tests" / "fixtures" / "passport-demo-dump")
        arguments = capture.control_arguments_for_schema(etalon, {"repo": {}, "regex": {}, "language": {}})
        self.assertNotIn("path_glob", arguments)
        self.assertEqual(arguments["language"], "bsl")
        self.assertEqual(arguments["repo"], "onec")
        self.assertEqual(arguments["regex"], NEEDED_ARGS["regex"])


if __name__ == "__main__":
    unittest.main()
