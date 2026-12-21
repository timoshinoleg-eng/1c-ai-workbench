# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Replay-диагностика одного синтетического вопроса. Это не прогон 1С и не 20 вопросов."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "34_diagnose_benchmark_question.py"
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "benchmark-diagnosis"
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


if __name__ == "__main__":
    unittest.main()
