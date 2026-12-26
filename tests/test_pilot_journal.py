"""Synthetic checks for the pilot journal scorer.

These journals are not 1C dumps. PRISM citation checks stay in
``tests/test_prism_evidence.py``.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "29_score_pilot_journal.py"
FIXTURE = ROOT / "tests" / "fixtures" / "pilot-journal" / "synthetic-honest-pass.json"

spec = importlib.util.spec_from_file_location("pilot_journal", SCRIPT)
assert spec and spec.loader
journal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(journal)


def _edt_case(
    case_id: str,
    *,
    correct: bool,
    critical: bool,
    search: int,
    review: int = 0,
    fix: int = 0,
) -> dict:
    return {
        "id": case_id,
        "attempt": 1,
        "correct": correct,
        "critical": critical,
        "search_seconds": search,
        "review_seconds": review,
        "fix_seconds": fix,
    }


def _timed_journal(
    *,
    correct_until: int,
    rg_search: int,
    good: tuple[int, int, int],
    bad: tuple[int, int, int],
    critical: bool = False,
) -> dict:
    question_ids = [f"q{number:02d}" for number in range(1, 21)]
    run_id = f"synthetic-timed-{correct_until}"
    answers = []
    for index, question_id in enumerate(question_ids, start=1):
        answers.append(
            {
                "question_id": question_id,
                "mode": "rg",
                "attempt": 1,
                "run_id": run_id,
                "correct": True,
                "critical": False,
                "search_seconds": rg_search,
                "review_seconds": 0,
                "fix_seconds": 0,
            }
        )
        passed = index <= correct_until
        search, review, fix = good if passed else bad
        answers.append(
            {
                "question_id": question_id,
                "mode": "workbench",
                "attempt": 1,
                "run_id": run_id,
                "correct": passed,
                "critical": bool(critical and not passed),
                "search_seconds": search,
                "review_seconds": review,
                "fix_seconds": fix,
            }
        )
        answers.append(
            {
                "question_id": question_id,
                "mode": "regsorm",
                "attempt": 1,
                "run_id": run_id,
                "correct": True,
                "critical": False,
                "search_seconds": 40,
                "review_seconds": 0,
                "fix_seconds": 0,
            }
        )
    return {
        "schema_version": 2,
        "synthetic": True,
        "run_id": run_id,
        "manifest_sha256": journal.load_protocol_manifest()["sha256"],
        "source_format": "configurator",
        "question_ids": question_ids,
        "answers": answers,
    }


def _copy(payload: dict) -> dict:
    return json.loads(json.dumps(payload))


class TestPilotJournal(unittest.TestCase):
    def setUp(self) -> None:
        self.honest = journal.synthetic_honest_journal()

    def test_fixture_matches_honest_journal(self) -> None:
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(payload, self.honest)

    def test_honest_pass_is_synthetic(self) -> None:
        report = journal.score_journal(self.honest)
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["modes"]["workbench"]["correct"], 18)
        self.assertEqual(report["modes"]["workbench"]["critical"], 0)
        self.assertEqual(report["modes"]["rg"]["full_seconds"], 1000)
        self.assertEqual(report["modes"]["workbench"]["full_seconds"], 630)
        self.assertEqual(report["workbench_vs_rg"]["time_savings_ratio"], 0.37)
        self.assertFalse(report["counts_as_configurator_threshold"])
        self.assertEqual(report["threshold_scope"], "numeric_formula_only")
        self.assertFalse(report["counts_as_edt_threshold"])
        self.assertFalse(report["real_1c_run_verified"])
        self.assertIn("не прогон", report["disclaimer"])
        self.assertEqual(report["modes"]["workbench"]["included_incorrect_ids"], ["q19", "q20"])

    def test_one_critical_answer_fails(self) -> None:
        payload = journal._mutate_workbench(self.honest, "q19", critical=True)
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertTrue(report["data_valid"])
        self.assertEqual(report["modes"]["workbench"]["critical"], 1)
        self.assertIn("critical", report["gate_reasons"])
        self.assertGreaterEqual(report["workbench_vs_rg"]["time_savings_ratio"], 0.30)

    def test_duplicate_does_not_keep_the_faster_row(self) -> None:
        payload = _copy(self.honest)
        payload["answers"].append(journal._row("q19", "workbench", correct=True, search=1, review=0, fix=0))
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertIsNone(report["modes"]["workbench"]["correct"])
        self.assertIsNone(report["workbench_vs_rg"]["time_savings_ratio"])
        self.assertIn("duplicate", report["gate_reasons"])

    def test_skipped_question_does_not_pass(self) -> None:
        payload = _copy(self.honest)
        payload["answers"] = [
            answer for answer in payload["answers"] if not (answer["mode"] == "workbench" and answer["question_id"] == "q20")
        ]
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertIsNone(report["workbench_vs_rg"]["time_savings_ratio"])
        self.assertEqual(report["modes"]["workbench"]["missing_ids"], ["q20"])
        self.assertIn("missing_question", report["gate_reasons"])

    def test_discarded_failures_cannot_invent_savings(self) -> None:
        kept = _copy(self.honest)
        for answer in kept["answers"]:
            if answer["mode"] == "workbench" and answer["correct"] is False:
                answer["fix_seconds"] = 500
        kept_report = journal.score_journal(kept)
        illusion = (1000 - 450) / 1000
        self.assertEqual(kept_report["modes"]["workbench"]["correct"], 18)
        self.assertEqual(kept_report["modes"]["workbench"]["full_seconds"], 1570)
        self.assertLess(kept_report["workbench_vs_rg"]["time_savings_ratio"], 0.30)
        self.assertNotEqual(kept_report["workbench_vs_rg"]["time_savings_ratio"], illusion)
        self.assertIn("time_savings", kept_report["gate_reasons"])

        omitted = _copy(self.honest)
        omitted["answers"] = [
            answer for answer in omitted["answers"] if not (answer["mode"] == "workbench" and answer["correct"] is False)
        ]
        omitted_report = journal.score_journal(omitted)
        self.assertIsNone(omitted_report["workbench_vs_rg"]["time_savings_ratio"])
        self.assertIsNone(omitted_report["modes"]["workbench"]["full_seconds"])
        self.assertEqual(omitted_report["verdict"], "INVALID_INPUT")

    def test_unmeasured_recovery_blocks_the_comparison(self) -> None:
        payload = journal._mutate_workbench(self.honest, "q19", fix_seconds=None)
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertFalse(report["comparison_complete"])
        self.assertIsNone(report["workbench_vs_rg"]["time_savings_ratio"])
        self.assertIn("recovery_unmeasured", report["gate_reasons"])

    def test_fix_seconds_are_only_for_incorrect_answers(self) -> None:
        inflated = _copy(self.honest)
        for answer in inflated["answers"]:
            if answer["mode"] == "rg":
                answer["fix_seconds"] = 1000
        report = journal.score_journal(inflated)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertFalse(report["data_valid"])
        self.assertIn("unexpected_fix_time", report["gate_reasons"])
        self.assertIsNone(report["workbench_vs_rg"]["time_savings_ratio"])

    def test_edt_journal_is_not_the_twenty_question_threshold(self) -> None:
        payload = _copy(self.honest)
        payload["source_format"] = "edt"
        report = journal.score_journal(payload)
        self.assertNotEqual(report["verdict"], "PASS")
        self.assertFalse(report["counts_as_configurator_threshold"])
        self.assertFalse(report["counts_as_edt_threshold"])
        self.assertEqual(report["real_1c_benchmark"], "NOT_RUN")

    def test_same_row_count_with_different_ids_is_invalid(self) -> None:
        for mode in ("rg", "workbench", "regsorm"):
            payload = _copy(self.honest)
            for answer in payload["answers"]:
                if answer["mode"] == mode and answer["question_id"] == "q01":
                    answer["question_id"] = "q21"
            self.assertEqual(sum(answer["mode"] == mode for answer in payload["answers"]), 20)
            report = journal.score_journal(payload)
            self.assertEqual(report["verdict"], "INVALID_INPUT", mode)
            self.assertFalse(report["data_valid"])
            self.assertIn("q01", report["modes"][mode]["missing_ids"])
            self.assertIn("q21", report["extra_ids"])
            self.assertIsNone(report["workbench_vs_rg"]["time_savings_ratio"])

        extra = _copy(self.honest)
        extra["answers"].append(journal._row("q21", "workbench", correct=True, search=1, review=0, fix=0))
        extra_report = journal.score_journal(extra)
        self.assertEqual(extra_report["verdict"], "INVALID_INPUT")
        self.assertEqual(extra_report["modes"]["workbench"]["missing_ids"], [])
        self.assertIn("q21", extra_report["extra_ids"])
        self.assertIsNone(extra_report["workbench_vs_rg"]["time_savings_ratio"])

    def test_duplicate_and_missing_with_same_row_count_are_invalid(self) -> None:
        payload = _copy(self.honest)
        for answer in payload["answers"]:
            if answer["mode"] == "workbench" and answer["question_id"] == "q20":
                answer["question_id"] = "q01"
        self.assertEqual(sum(answer["mode"] == "workbench" for answer in payload["answers"]), 20)
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertIn("duplicate", report["gate_reasons"])
        self.assertIn("missing_question", report["gate_reasons"])
        self.assertIn("q20", report["modes"]["workbench"]["missing_ids"])

    def test_bad_times_are_invalid_not_a_scored_fail(self) -> None:
        negative = journal._mutate_workbench(self.honest, "q01", search_seconds=-1)
        negative_report = journal.score_journal(negative)
        self.assertEqual(negative_report["verdict"], "INVALID_INPUT")
        self.assertIn("negative_time", negative_report["gate_reasons"])
        self.assertNotIn("q01", negative_report["modes"]["workbench"]["missing_ids"])
        self.assertIsNone(negative_report["workbench_vs_rg"]["time_savings_ratio"])

        text_time = journal._mutate_workbench(self.honest, "q01", review_seconds="5")
        self.assertEqual(journal.score_journal(text_time)["verdict"], "INVALID_INPUT")
        self.assertIn("non_numeric_time", journal.score_journal(text_time)["gate_reasons"])

        boolean_time = journal._mutate_workbench(self.honest, "q01", fix_seconds=True)
        self.assertIn("non_numeric_time", journal.score_journal(boolean_time)["gate_reasons"])

        infinite = journal._mutate_workbench(self.honest, "q01", search_seconds=float("inf"))
        self.assertEqual(journal.score_journal(infinite)["verdict"], "INVALID_INPUT")
        self.assertIn("non_numeric_time", journal.score_journal(infinite)["gate_reasons"])

        missing = _copy(self.honest)
        for answer in missing["answers"]:
            if answer["mode"] == "workbench" and answer["question_id"] == "q02":
                del answer["search_seconds"]
        missing_report = journal.score_journal(missing)
        self.assertEqual(missing_report["verdict"], "INVALID_INPUT")
        self.assertIn("missing_time", missing_report["gate_reasons"])
        self.assertIsNone(missing_report["modes"]["workbench"]["full_seconds"])
        self.assertNotEqual(missing_report["verdict"], "FAIL")

        nan_time = journal._mutate_workbench(self.honest, "q01", search_seconds=float("nan"))
        nan_report = journal.score_journal(nan_time)
        self.assertEqual(nan_report["verdict"], "INVALID_INPUT")
        self.assertIn("non_numeric_time", nan_report["gate_reasons"])
        self.assertIsNone(nan_report["modes"]["workbench"]["full_seconds"])

    def test_zero_baseline_total_is_invalid(self) -> None:
        payload = _copy(self.honest)
        for answer in payload["answers"]:
            if answer["mode"] == "rg":
                answer["search_seconds"] = 0
                answer["review_seconds"] = 0
                answer["fix_seconds"] = 0
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertFalse(report["data_valid"])
        self.assertIn("baseline_time", report["gate_reasons"])
        self.assertIsNone(report["workbench_vs_rg"]["time_savings_ratio"])
        self.assertNotIn("time_savings", report["gate_reasons"])

    def test_exact_threshold_passes_and_each_miss_fails_alone(self) -> None:
        exact = _timed_journal(correct_until=18, rg_search=50, good=(30, 0, 0), bad=(70, 5, 5))
        exact_report = journal.score_journal(exact)
        self.assertEqual(exact_report["verdict"], "PASS")
        self.assertTrue(exact_report["data_valid"])
        self.assertEqual(exact_report["modes"]["workbench"]["correct"], 18)
        self.assertEqual(exact_report["modes"]["workbench"]["incorrect"], 2)
        self.assertEqual(exact_report["modes"]["workbench"]["critical"], 0)
        self.assertEqual(exact_report["modes"]["workbench"]["declared"], 20)
        self.assertEqual(exact_report["modes"]["workbench"]["full_seconds"], 700)
        self.assertEqual(exact_report["workbench_vs_rg"]["time_savings_ratio"], 0.3)
        self.assertEqual(exact_report["real_1c_benchmark"], "NOT_RUN")

        short = _timed_journal(correct_until=17, rg_search=50, good=(10, 0, 0), bad=(10, 0, 0))
        short_report = journal.score_journal(short)
        self.assertEqual(short_report["verdict"], "FAIL")
        self.assertTrue(short_report["data_valid"])
        self.assertEqual(short_report["gate_reasons"], ["accuracy"])
        self.assertEqual(short_report["modes"]["workbench"]["correct"], 17)
        self.assertEqual(short_report["modes"]["workbench"]["incorrect"], 3)
        self.assertEqual(short_report["modes"]["workbench"]["correct"] + short_report["modes"]["workbench"]["incorrect"], 20)
        self.assertGreaterEqual(short_report["workbench_vs_rg"]["time_savings_ratio"], 0.30)

        critical = _timed_journal(correct_until=19, rg_search=50, good=(10, 0, 0), bad=(10, 0, 0), critical=True)
        critical_report = journal.score_journal(critical)
        self.assertEqual(critical_report["verdict"], "FAIL")
        self.assertEqual(critical_report["gate_reasons"], ["critical"])
        self.assertGreaterEqual(critical_report["modes"]["workbench"]["correct"], 18)
        self.assertGreaterEqual(critical_report["workbench_vs_rg"]["time_savings_ratio"], 0.30)

        under = _timed_journal(correct_until=18, rg_search=5000, good=(3500, 0, 0), bad=(3500, 1, 1))
        under_report = journal.score_journal(under)
        ratio = under_report["workbench_vs_rg"]["time_savings_ratio"]
        self.assertEqual(under_report["verdict"], "FAIL")
        self.assertEqual(under_report["gate_reasons"], ["time_savings"])
        self.assertEqual(under_report["modes"]["workbench"]["critical"], 0)
        self.assertGreaterEqual(under_report["modes"]["workbench"]["correct"], 18)
        self.assertLess(ratio, 0.30)
        self.assertEqual(round(ratio, 2), 0.30)
        rendered = journal.render_markdown(under_report)
        self.assertIn("30.0%", rendered)
        self.assertIn("**FAIL**", rendered)
        self.assertNotIn("INVALID_INPUT", rendered)

    def test_three_edt_cases_stay_outside_the_threshold(self) -> None:
        payload = _copy(self.honest)
        payload["edt_cases"] = [
            _edt_case("edt-1", correct=False, critical=True, search=1000),
            _edt_case("edt-2", correct=True, critical=False, search=1, review=1, fix=0),
            _edt_case("edt-3", correct=False, critical=False, search=5, review=5, fix=5),
        ]
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["modes"]["workbench"]["critical"], 0)
        self.assertEqual(report["modes"]["workbench"]["full_seconds"], 630)
        self.assertFalse(report["edt_included_in_threshold"])
        self.assertEqual([case["id"] for case in report["edt_cases"]], ["edt-1", "edt-2", "edt-3"])
        self.assertEqual(report["edt_cases"][0]["full_seconds"], 1000)
        rendered = journal.render_markdown(report)
        self.assertIn("edt-1", rendered)
        self.assertIn("не входит", rendered)
        self.assertNotIn("Порог EDT: PASS", rendered)

        payload["edt_cases"][0]["search_seconds"] = -1
        invalid = journal.score_journal(payload)
        self.assertEqual(invalid["verdict"], "PASS")
        self.assertEqual(invalid["modes"]["workbench"]["full_seconds"], 630)
        self.assertEqual(invalid["edt_cases"], [])
        self.assertEqual(invalid["edt_assessment"]["verdict"], "INVALID_INPUT")
        self.assertFalse(invalid["edt_assessment"]["affects_configurator"])
        self.assertFalse(invalid["counts_as_configurator_threshold"])
        self.assertTrue(invalid["threshold_met"])

        payload["edt_cases"] = [
            _edt_case("edt-1", correct=False, critical=False, search=10, review=0, fix=0),
            _edt_case("edt-2", correct=True, critical=False, search=1, review=1, fix=1),
            _edt_case("edt-3", correct=False, critical=False, search=5, review=5, fix=5),
        ]
        invalid_edt_fix = journal.score_journal(payload)
        self.assertEqual(invalid_edt_fix["edt_assessment"]["verdict"], "INVALID_INPUT")
        self.assertFalse(invalid_edt_fix["edt_assessment"]["affects_configurator"])

    def test_journal_list_cannot_replace_the_fixed_manifest(self) -> None:
        manifest = json.loads(
            (ROOT / "tests" / "fixtures" / "pilot-journal" / "question-manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["question_ids"], [f"q{number:02d}" for number in range(1, 21)])
        payload = _copy(self.honest)
        payload["question_ids"] = ["q21" if question_id == "q20" else question_id for question_id in payload["question_ids"]]
        for answer in payload["answers"]:
            if answer["question_id"] == "q20":
                answer["question_id"] = "q21"
        self.assertEqual(payload["question_ids"][-1], "q21")
        self.assertEqual(
            [answer["question_id"] for answer in payload["answers"] if answer["mode"] == "rg"],
            payload["question_ids"],
        )
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertIn("manifest_mismatch", report["gate_reasons"])
        self.assertEqual(report["manifest_missing_ids"], ["q20"])
        self.assertEqual(report["manifest_extra_ids"], ["q21"])
        self.assertFalse(report["counts_as_configurator_threshold"])
        self.assertIsNone(report["workbench_vs_rg"]["time_savings_ratio"])

    def test_no_control_call_is_not_an_agent_cause(self) -> None:
        payload = journal._mutate_workbench(
            self.honest,
            "q01",
            observation={
                "indexer_called": False,
                "indexer_found": False,
                "agent_called_indexer": False,
                "agent_distorted": False,
            },
        )
        report = journal.score_journal(payload)
        attribution = report["attributions"]["workbench"]["q01"]
        self.assertEqual(attribution["label"], "insufficient_data")
        self.assertFalse(attribution["control_called"])
        self.assertFalse(attribution["agent_called_indexer"])
        rendered = journal.render_markdown(report)
        self.assertIn("данных недостаточно", rendered)
        self.assertIn("причиной не считается", rendered)
        self.assertNotIn("агент не вызвал", rendered)

    def test_duplicate_edt_id_is_not_counted_three_times(self) -> None:
        payload = _copy(self.honest)
        payload["edt_cases"] = [
            _edt_case("edt-1", correct=True, critical=False, search=1),
            _edt_case("edt-1", correct=True, critical=False, search=2),
            _edt_case("edt-1", correct=False, critical=True, search=3),
        ]
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["modes"]["workbench"]["correct"], 18)
        self.assertEqual(report["modes"]["workbench"]["full_seconds"], 630)
        self.assertEqual(report["edt_cases"], [])
        self.assertEqual(report["edt_assessment"]["verdict"], "INVALID_INPUT")
        self.assertEqual(report["edt_assessment"]["duplicate_ids"], ["edt-1"])
        self.assertEqual(report["edt_assessment"]["unique_ids"], ["edt-1"])
        self.assertEqual(report["edt_assessment"]["expected_ids"], ["edt-1", "edt-2", "edt-3"])
        self.assertFalse(report["edt_assessment"]["affects_configurator"])
        self.assertFalse(report["counts_as_configurator_threshold"])
        self.assertTrue(report["threshold_met"])
        rendered = journal.render_markdown(report)
        self.assertIn("не меняет оценку Конфигуратора", rendered)
        self.assertIn("не засчитан трижды", rendered)

        payload["edt_cases"] = [
            _edt_case("edt-4", correct=True, critical=False, search=1),
            _edt_case("edt-5", correct=True, critical=False, search=1),
            _edt_case("edt-6", correct=True, critical=False, search=1),
        ]
        unexpected = journal.score_journal(payload)
        self.assertEqual(unexpected["verdict"], "PASS")
        self.assertEqual(unexpected["edt_cases"], [])
        self.assertEqual(unexpected["edt_assessment"]["defect"], "unexpected_ids")
        self.assertEqual(unexpected["edt_assessment"]["verdict"], "INVALID_INPUT")

    def test_missing_trace_says_cause_unknown(self) -> None:
        rendered = journal.render_markdown(journal.score_journal(self.honest))
        self.assertIn("причина неизвестна", rendered)
        self.assertNotIn("индекс не нашёл", rendered)
        self.assertIn("NOT_RUN", rendered)

    def test_mixed_formats_fail(self) -> None:
        payload = _copy(self.honest)
        payload["answers"][0]["source_format"] = "edt"
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertIn("mixed_source_format", report["gate_reasons"])
        self.assertFalse(report["counts_as_configurator_threshold"])
        self.assertFalse(report["counts_as_edt_threshold"])

    def test_rg_fallback_does_not_clear_index_miss(self) -> None:
        payload = journal._mutate_workbench(
            self.honest,
            "q01",
            observation={
                "indexer_called": True,
                "indexer_found": False,
                "agent_called_indexer": True,
                "agent_distorted": False,
                "rg_fallback_hit": True,
            },
        )
        report = journal.score_journal(payload)
        attribution = report["attributions"]["workbench"]["q01"]
        self.assertEqual(attribution["label"], "index_miss")
        self.assertTrue(attribution["rg_fallback_hit"])
        self.assertFalse(attribution["fallback_clears_miss"])
        rendered = journal.render_markdown(report)
        self.assertIn("индекс не нашёл", rendered)
        self.assertIn("не отменяет", rendered)

    def test_agent_miss_and_distortion_are_distinct(self) -> None:
        not_called = journal.classify_observation(
            {
                "indexer_called": True,
                "indexer_found": True,
                "agent_called_indexer": False,
                "agent_distorted": False,
                "rg_fallback_hit": True,
            }
        )
        distorted = journal.classify_observation(
            {
                "indexer_called": True,
                "indexer_found": True,
                "agent_called_indexer": True,
                "agent_distorted": True,
            }
        )
        unknown = journal.classify_observation({"indexer_called": True})
        absent = journal.classify_observation(None)
        self.assertEqual(not_called["label"], "agent_did_not_call")
        self.assertEqual(distorted["label"], "agent_distorted")
        self.assertEqual(unknown["label"], "insufficient_data")
        self.assertEqual(absent["label"], "not_recorded")

    def test_missing_trace_does_not_invent_a_cause(self) -> None:
        rendered = journal.render_markdown(journal.score_journal(self.honest))
        self.assertIn("не выдумываем", rendered)
        self.assertNotIn("индекс не нашёл", rendered)

    def test_regsorm_critical_does_not_fail_workbench(self) -> None:
        payload = _copy(self.honest)
        for answer in payload["answers"]:
            if answer["mode"] == "regsorm" and answer["question_id"] == "q01":
                answer["correct"] = False
                answer["critical"] = True
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["modes"]["regsorm"]["critical"], 1)
        self.assertEqual(report["modes"]["workbench"]["critical"], 0)

    def test_cli_honest_fixture_and_self_check(self) -> None:
        scored = subprocess.run(
            [sys.executable, str(SCRIPT), "--journal", str(FIXTURE)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(scored.returncode, 0, scored.stderr)
        self.assertIn("Синтетический журнал", scored.stdout)
        self.assertIn("18/20", scored.stdout)
        self.assertIn("Вердикт журнала: **PASS**", scored.stdout)

        checked = subprocess.run(
            [sys.executable, str(SCRIPT), "--self-check"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertIn("не являются прогоном на 1С", checked.stdout)
        self.assertIn("kept_failures_block_false_savings: PASS", checked.stdout)

    def test_incomplete_attempt_at_exact_numeric_threshold_never_passes(self) -> None:
        payload = _timed_journal(correct_until=18, rg_search=50, good=(30, 0, 0), bad=(70, 5, 5))
        complete = journal.score_journal(payload)
        self.assertEqual(complete["verdict"], "PASS")
        self.assertEqual(complete["modes"]["workbench"]["correct"], 18)
        self.assertEqual(complete["modes"]["workbench"]["critical"], 0)
        self.assertEqual(complete["workbench_vs_rg"]["time_savings_ratio"], 0.30)

        incomplete = _copy(payload)
        row = next(item for item in incomplete["answers"] if item["mode"] == "workbench" and item["question_id"] == "q01")
        self.assertEqual(row["review_seconds"], 0)
        del row["review_seconds"]
        report = journal.score_journal(incomplete)

        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertFalse(report["threshold_met"])
        self.assertFalse(report["data_valid"])
        self.assertFalse(report["counts_as_configurator_threshold"])
        self.assertFalse(report["comparison_complete"])
        self.assertIsNone(report["modes"]["workbench"]["correct"])
        self.assertIsNone(report["modes"]["workbench"]["critical"])
        self.assertIsNone(report["modes"]["workbench"]["full_seconds"])
        self.assertIsNone(report["workbench_vs_rg"]["time_savings_ratio"])
        self.assertIn("missing_time", report["gate_reasons"])

    def test_synthetic_marker_is_required_and_never_counts_as_verified_threshold(self) -> None:
        missing = _copy(self.honest)
        missing.pop("synthetic", None)
        missing_report = journal.score_journal(missing)
        self.assertEqual(missing_report["verdict"], "INVALID_INPUT")
        self.assertIn("invalid_format", missing_report["gate_reasons"])
        self.assertFalse(missing_report["counts_as_configurator_threshold"])

        marked_synthetic = journal.score_journal(self.honest)
        self.assertTrue(marked_synthetic["threshold_met"])
        self.assertFalse(marked_synthetic["counts_as_configurator_threshold"])
        self.assertFalse(marked_synthetic["real_1c_run_verified"])
        self.assertEqual(marked_synthetic["real_1c_benchmark"], "NOT_RUN")

        copied_without_flag = _copy(self.honest)
        copied_without_flag["synthetic"] = False
        copied_report = journal.score_journal(copied_without_flag)
        self.assertFalse(copied_report["counts_as_configurator_threshold"])
        self.assertFalse(copied_report["real_1c_run_verified"])
        self.assertEqual(copied_report["real_1c_benchmark"], "NOT_RUN")

    def test_zero_workbench_total_is_not_a_measured_saving(self) -> None:
        payload = _copy(self.honest)
        for answer in payload["answers"]:
            if answer["mode"] == "workbench":
                for field in journal.TIME_FIELDS:
                    answer[field] = 0
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertIn("workbench_time", report["gate_reasons"])
        self.assertIsNone(report["workbench_vs_rg"]["time_savings_ratio"])
        self.assertFalse(report["threshold_met"])

    def test_intake_zero_row_in_each_method_is_invalid(self) -> None:
        for mode in journal.MODES:
            with self.subTest(mode=mode):
                payload = _copy(self.honest)
                answer = next(row for row in payload["answers"] if row["mode"] == mode)
                for field in journal.TIME_FIELDS:
                    answer[field] = 0
                report = journal.score_journal(payload)
                self.assertEqual(report["verdict"], "INVALID_INPUT")
                self.assertIn("zero_row_time", report["gate_reasons"])
                self.assertFalse(report["threshold_met"])

    def test_out_of_range_time_is_invalid_not_a_crash(self) -> None:
        payload = _copy(self.honest)
        payload["answers"][0]["search_seconds"] = 10**400
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertIn("time_out_of_range", report["gate_reasons"])
        self.assertFalse(report["data_valid"])

    def test_first_attempt_and_run_identity_are_mandatory(self) -> None:
        without_attempt = _copy(self.honest)
        without_attempt["answers"][0].pop("attempt", None)
        report = journal.score_journal(without_attempt)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertIn("not_first_attempt", report["gate_reasons"])

        without_run = _copy(self.honest)
        without_run["answers"][0].pop("run_id", None)
        report = journal.score_journal(without_run)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertIn("incomparable_measurements", report["gate_reasons"])

        mixed_run = _copy(self.honest)
        for answer in mixed_run["answers"]:
            answer["run_id"] = "run-a"
        mixed_run["answers"][0]["run_id"] = "run-b"
        report = journal.score_journal(mixed_run)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertIn("incomparable_measurements", report["gate_reasons"])
        self.assertIsNone(report["workbench_vs_rg"]["time_savings_ratio"])

    def test_retry_attempt_cannot_be_counted_as_first(self) -> None:
        payload = _copy(self.honest)
        row = next(
            answer for answer in payload["answers"] if answer["mode"] == "workbench" and answer["question_id"] == "q01"
        )
        row["attempt"] = 2
        row["first_attempt"] = False
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertIn("not_first_attempt", report["gate_reasons"])
        self.assertFalse(report["threshold_met"])
        self.assertIsNone(report["workbench_vs_rg"]["time_savings_ratio"])

    def test_manifest_bytes_are_bound_even_when_the_ids_are_the_same(self) -> None:
        manifest = json.loads((FIXTURE.parent / "question-manifest.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            changed_bytes = Path(tmp) / "manifest.json"
            changed_bytes.write_text(json.dumps(manifest, ensure_ascii=False, indent=4) + "\n", encoding="utf-8")
            report = journal.score_journal(self.honest, manifest_path=changed_bytes)
        self.assertEqual(report["verdict"], "INVALID_INPUT")
        self.assertIn("manifest_mismatch", report["gate_reasons"])
        self.assertFalse(report["threshold_met"])
        self.assertIsNone(report["workbench_vs_rg"]["time_savings_ratio"])


if __name__ == "__main__":
    unittest.main()
