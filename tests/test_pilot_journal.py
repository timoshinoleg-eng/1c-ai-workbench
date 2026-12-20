"""Synthetic checks for the pilot journal scorer.

These journals are not 1C dumps. PRISM citation checks stay in
``tests/test_prism_evidence.py``.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "29_score_pilot_journal.py"
FIXTURE = ROOT / "tests" / "fixtures" / "pilot-journal" / "synthetic-honest-pass.json"

spec = importlib.util.spec_from_file_location("pilot_journal", SCRIPT)
assert spec and spec.loader
journal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(journal)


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
        self.assertGreaterEqual(report["workbench_vs_rg"]["time_savings_ratio"], 0.30)
        self.assertTrue(report["counts_as_configurator_threshold"])
        self.assertFalse(report["counts_as_edt_threshold"])
        self.assertFalse(report["real_1c_run_verified"])
        self.assertIn("не прогон", report["disclaimer"])
        self.assertEqual(report["modes"]["workbench"]["included_incorrect_ids"], ["q19", "q20"])

    def test_one_critical_answer_fails(self) -> None:
        payload = journal._mutate_workbench(self.honest, "q19", critical=True)
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertEqual(report["modes"]["workbench"]["critical"], 1)
        self.assertIn("critical", report["gate_reasons"])
        self.assertGreaterEqual(report["workbench_vs_rg"]["time_savings_ratio"], 0.30)

    def test_duplicate_does_not_keep_the_faster_row(self) -> None:
        payload = _copy(self.honest)
        payload["answers"].append(journal._row("q19", "workbench", correct=True, search=1, review=0, fix=0))
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIsNone(report["modes"]["workbench"]["correct"])
        self.assertIsNone(report["workbench_vs_rg"]["time_savings_ratio"])
        self.assertIn("duplicate", report["gate_reasons"])

    def test_skipped_question_does_not_pass(self) -> None:
        payload = _copy(self.honest)
        payload["answers"] = [
            answer for answer in payload["answers"] if not (answer["mode"] == "workbench" and answer["question_id"] == "q20")
        ]
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "FAIL")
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
        self.assertEqual(omitted_report["verdict"], "FAIL")

    def test_unmeasured_recovery_blocks_the_comparison(self) -> None:
        payload = journal._mutate_workbench(self.honest, "q19", fix_seconds=None)
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertFalse(report["comparison_complete"])
        self.assertIsNone(report["workbench_vs_rg"]["time_savings_ratio"])
        self.assertIn("recovery_unmeasured", report["gate_reasons"])

    def test_edt_pass_is_not_a_configurator_pass(self) -> None:
        payload = _copy(self.honest)
        payload["source_format"] = "edt"
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "PASS")
        self.assertTrue(report["counts_as_edt_threshold"])
        self.assertFalse(report["counts_as_configurator_threshold"])

    def test_mixed_formats_fail(self) -> None:
        payload = _copy(self.honest)
        payload["answers"][0]["source_format"] = "edt"
        report = journal.score_journal(payload)
        self.assertEqual(report["verdict"], "FAIL")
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
        )
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertIn("не являются прогоном на 1С", checked.stdout)
        self.assertIn("kept_failures_block_false_savings: PASS", checked.stdout)


if __name__ == "__main__":
    unittest.main()
