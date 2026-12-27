"""CSV to JSON collection. Synthetic only. Not a 1C run."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COLLECT_PATH = ROOT / "scripts" / "30_collect_pilot_journal.py"
SCORE_PATH = ROOT / "scripts" / "29_score_pilot_journal.py"
MANIFEST = ROOT / "tests" / "fixtures" / "pilot-journal" / "question-manifest.json"
RUN_ID = "synthetic-collector-run"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


collect = _load(COLLECT_PATH, "pilot_collect")
score = _load(SCORE_PATH, "pilot_score_for_collect")


def _fill_honest(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    order: list[str] = []
    for row in rows:
        if row["question_id"] not in order:
            order.append(row["question_id"])
    wrong = set(order[-2:])
    filled: list[dict[str, str]] = []
    for row in rows:
        item = dict(row)
        item["critical"] = "false"
        if row["mode"] == "rg":
            item["correct"] = "true"
            item["search_seconds"] = "40"
            item["review_seconds"] = "10"
            item["fix_seconds"] = "0"
        elif row["mode"] == "regsorm":
            item["correct"] = "true"
            item["search_seconds"] = "30"
            item["review_seconds"] = "10"
            item["fix_seconds"] = "0"
        else:
            bad = row["question_id"] in wrong
            item["correct"] = "false" if bad else "true"
            item["search_seconds"] = "40" if bad else "20"
            item["review_seconds"] = "20" if bad else "5"
            item["fix_seconds"] = "30" if bad else "0"
        filled.append(item)
    return filled


class TestPilotJournalCollect(unittest.TestCase):
    def test_intake_zero_row_rejected_before_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / "journal.csv"
            exported = root / "journal.json"
            questions = [f"q{number:02d}" for number in range(1, 21)]
            rows = _fill_honest(collect.template_rows(questions, score.MODES))
            for field in collect.TIME_FIELDS:
                rows[0][field] = "0"
            collect.write_csv(csv_path, collect.COLUMNS, rows)
            self.assertNotEqual(
                collect.main(
                    [
                        "--manifest",
                        str(MANIFEST),
                        "--csv",
                        str(csv_path),
                        "--export",
                        str(exported),
                        "--run-id",
                        RUN_ID,
                        "--synthetic",
                    ]
                ),
                0,
            )
            self.assertFalse(exported.exists())

    def test_template_has_sixty_rows_and_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            template = root / "template.csv"
            filled_path = root / "filled.csv"
            exported = root / "journal.json"
            self.assertEqual(collect.main(["--manifest", str(MANIFEST), "--template", str(template)]), 0)
            rows = collect.read_csv(template, collect.COLUMNS)
            self.assertEqual(len(rows), 60)
            self.assertEqual(rows[0]["question_id"], "q01")
            self.assertEqual(rows[0]["mode"], "rg")
            self.assertEqual(rows[0]["attempt"], "1")
            self.assertEqual(rows[0]["search_seconds"], "")
            self.assertNotIn("question", collect.COLUMNS)
            collect.write_csv(filled_path, collect.COLUMNS, _fill_honest(rows))
            self.assertEqual(
                collect.main(
                    [
                        "--manifest",
                        str(MANIFEST),
                        "--csv",
                        str(filled_path),
                        "--export",
                        str(exported),
                        "--run-id",
                        RUN_ID,
                        "--synthetic",
                    ]
                ),
                0,
            )
            payload = json.loads(exported.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema_version"], 2)
            self.assertEqual(payload["run_id"], RUN_ID)
            self.assertEqual({answer["attempt"] for answer in payload["answers"]}, {1})
            self.assertEqual({answer["run_id"] for answer in payload["answers"]}, {RUN_ID})
            self.assertEqual(payload["question_ids"], [f"q{number:02d}" for number in range(1, 21)])
            self.assertNotIn("edt_cases", payload)
            wrong = [
                answer
                for answer in payload["answers"]
                if answer["mode"] == "workbench" and answer["question_id"] in {"q19", "q20"}
            ]
            self.assertEqual([answer["correct"] for answer in wrong], [False, False])
            self.assertEqual([answer["fix_seconds"] for answer in wrong], [30, 30])
            rg_fix = next(
                answer["fix_seconds"]
                for answer in payload["answers"]
                if answer["mode"] == "rg" and answer["question_id"] == "q01"
            )
            self.assertEqual(rg_fix, 0)
            report = score.score_journal(payload, manifest_path=MANIFEST)
            self.assertEqual(report["verdict"], "PASS")
            self.assertEqual(report["modes"]["workbench"]["correct"], 18)
            self.assertEqual(report["modes"]["workbench"]["critical"], 0)
            self.assertEqual(report["modes"]["rg"]["full_seconds"], 1000)
            self.assertEqual(report["modes"]["workbench"]["full_seconds"], 630)
            self.assertEqual(report["workbench_vs_rg"]["time_savings_ratio"], 0.37)
            self.assertEqual(report["real_1c_benchmark"], "NOT_RUN")
            self.assertEqual(report["modes"]["workbench"]["included_incorrect_ids"], ["q19", "q20"])

    def test_blank_time_duplicate_and_unknown_id_do_not_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            template = root / "template.csv"
            filled_path = root / "filled.csv"
            exported = root / "journal.json"
            collect.main(["--manifest", str(MANIFEST), "--template", str(template)])
            rows = _fill_honest(collect.read_csv(template, collect.COLUMNS))
            rows[2]["search_seconds"] = ""
            collect.write_csv(filled_path, collect.COLUMNS, rows)
            exported.write_text("sentinel", encoding="utf-8")
            code = collect.main(
                [
                    "--manifest",
                    str(MANIFEST),
                    "--csv",
                    str(filled_path),
                    "--export",
                    str(exported),
                    "--run-id",
                    RUN_ID,
                ]
            )
            self.assertEqual(code, 1)
            self.assertEqual(exported.read_text(encoding="utf-8"), "sentinel")
            self.assertIsNone(collect.parse_time(""))
            self.assertEqual(collect.parse_time("0"), 0)

            rows[2]["search_seconds"] = "20"
            rows.append(dict(rows[0]))
            filled_path.unlink()
            collect.write_csv(filled_path, collect.COLUMNS, rows)
            duplicate = collect.main(
                [
                    "--manifest",
                    str(MANIFEST),
                    "--csv",
                    str(filled_path),
                    "--export",
                    str(exported),
                    "--run-id",
                    RUN_ID,
                ]
            )
            self.assertEqual(duplicate, 1)
            self.assertEqual(exported.read_text(encoding="utf-8"), "sentinel")

            rows.pop()
            rows[0]["question_id"] = "q99"
            filled_path.unlink()
            collect.write_csv(filled_path, collect.COLUMNS, rows)
            unknown = collect.main(
                [
                    "--manifest",
                    str(MANIFEST),
                    "--csv",
                    str(filled_path),
                    "--export",
                    str(exported),
                    "--run-id",
                    RUN_ID,
                ]
            )
            self.assertEqual(unknown, 1)

    def test_fix_seconds_on_correct_answer_is_rejected_before_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            template = root / "template.csv"
            filled_path = root / "filled.csv"
            exported = root / "journal.json"
            collect.main(["--manifest", str(MANIFEST), "--template", str(template)])
            rows = _fill_honest(collect.read_csv(template, collect.COLUMNS))
            rows[0]["fix_seconds"] = "45"
            collect.write_csv(filled_path, collect.COLUMNS, rows)

            code = collect.main(["--manifest", str(MANIFEST), "--csv", str(filled_path), "--status"])
            self.assertEqual(code, 1)
            code = collect.main(
                [
                    "--manifest",
                    str(MANIFEST),
                    "--csv",
                    str(filled_path),
                    "--export",
                    str(exported),
                    "--run-id",
                    RUN_ID,
                ]
            )
            self.assertEqual(code, 1)
            self.assertFalse(exported.exists())

    def test_real_manifest_is_not_rewritten_to_the_synthetic_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            question_ids = [f"task-{number:02d}" for number in range(1, 21)]
            manifest = root / "real-manifest.json"
            manifest.write_text(
                json.dumps(
                    {"schema_version": 1, "question_ids": question_ids, "edt_ids": ["e1", "e2", "e3"]},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            template = root / "template.csv"
            edt_template = root / "edt.csv"
            self.assertEqual(collect.main(["--manifest", str(manifest), "--template", str(template)]), 0)
            self.assertEqual(collect.main(["--manifest", str(manifest), "--edt-template", str(edt_template)]), 0)
            rows = collect.read_csv(template, collect.COLUMNS)
            edt_rows = collect.read_csv(edt_template, collect.EDT_COLUMNS)
            self.assertEqual(len(rows), 60)
            self.assertEqual(len(edt_rows), 3)
            self.assertEqual([row["id"] for row in edt_rows], ["e1", "e2", "e3"])
            self.assertNotIn("q01", {row["question_id"] for row in rows})
            filled = root / "filled.csv"
            exported = root / "journal.json"
            collect.write_csv(filled, collect.COLUMNS, _fill_honest(rows))
            self.assertEqual(
                collect.main(
                    [
                        "--manifest",
                        str(manifest),
                        "--csv",
                        str(filled),
                        "--export",
                        str(exported),
                        "--run-id",
                        RUN_ID,
                        "--synthetic",
                    ]
                ),
                0,
            )
            payload = json.loads(exported.read_text(encoding="utf-8"))
            self.assertEqual(payload["question_ids"], question_ids)
            blocked = score.score_journal(payload)
            self.assertEqual(blocked["verdict"], "INVALID_INPUT")
            self.assertIn("manifest_mismatch", blocked["gate_reasons"])
            scored = score.score_journal(payload, manifest_path=manifest)
            self.assertEqual(scored["verdict"], "PASS")
            self.assertEqual(scored["modes"]["workbench"]["correct"], 18)
            self.assertEqual(scored["workbench_vs_rg"]["time_savings_ratio"], 0.37)

    def test_duplicate_edt_stays_out_of_the_configurator_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            template = root / "template.csv"
            filled = root / "filled.csv"
            edt = root / "edt.csv"
            exported = root / "journal.json"
            collect.main(["--manifest", str(MANIFEST), "--template", str(template)])
            collect.write_csv(filled, collect.COLUMNS, _fill_honest(collect.read_csv(template, collect.COLUMNS)))
            collect.write_csv(
                edt,
                collect.EDT_COLUMNS,
                [
                    {
                        "id": "edt-1",
                        "correct": "true",
                        "critical": "false",
                        "search_seconds": "1",
                        "review_seconds": "0",
                        "fix_seconds": "0",
                        "attempt": "1",
                    },
                    {
                        "id": "edt-1",
                        "correct": "true",
                        "critical": "false",
                        "search_seconds": "1",
                        "review_seconds": "0",
                        "fix_seconds": "0",
                        "attempt": "1",
                    },
                    {
                        "id": "edt-1",
                        "correct": "false",
                        "critical": "true",
                        "search_seconds": "1",
                        "review_seconds": "0",
                        "fix_seconds": "0",
                        "attempt": "1",
                    },
                ],
            )
            code = collect.main(
                [
                    "--manifest",
                    str(MANIFEST),
                    "--csv",
                    str(filled),
                    "--edt-csv",
                    str(edt),
                    "--export",
                    str(exported),
                    "--run-id",
                    RUN_ID,
                ]
            )
            self.assertEqual(code, 1)
            self.assertFalse(exported.exists())

    def test_retry_attempt_and_missing_run_id_do_not_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            template = root / "template.csv"
            filled = root / "filled.csv"
            exported = root / "journal.json"
            collect.main(["--manifest", str(MANIFEST), "--template", str(template)])
            rows = _fill_honest(collect.read_csv(template, collect.COLUMNS))
            rows[0]["attempt"] = "2"
            collect.write_csv(filled, collect.COLUMNS, rows)
            retry = collect.main(
                [
                    "--manifest",
                    str(MANIFEST),
                    "--csv",
                    str(filled),
                    "--export",
                    str(exported),
                    "--run-id",
                    RUN_ID,
                ]
            )
            self.assertEqual(retry, 1)
            self.assertFalse(exported.exists())

            rows[0]["attempt"] = "1"
            filled.unlink()
            collect.write_csv(filled, collect.COLUMNS, rows)
            missing_run = collect.main(["--manifest", str(MANIFEST), "--csv", str(filled), "--export", str(exported)])
            self.assertEqual(missing_run, 2)
            self.assertFalse(exported.exists())


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(COLLECT_PATH), *args],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class TestCollectorCliDoesNotOverwrite(unittest.TestCase):
    def test_export_keeps_csv_named_like_old_temporary_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "journal.json"
            filled = target.with_suffix(".json.partial")
            question_ids = [f"q{number:02d}" for number in range(1, 21)]
            rows = _fill_honest(collect.template_rows(question_ids, ("rg", "workbench", "regsorm")))
            collect.write_csv(filled, collect.COLUMNS, rows)
            before = filled.read_bytes()
            result = _run_cli(
                [
                    "--manifest",
                    str(MANIFEST),
                    "--csv",
                    str(filled),
                    "--export",
                    str(target),
                    "--run-id",
                    RUN_ID,
                    "--synthetic",
                ]
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(filled.exists(), "export must preserve its input")
            self.assertEqual(filled.read_bytes(), before)
            self.assertEqual(len(json.loads(target.read_bytes())["answers"]), 60)

    def test_existing_template_edt_template_and_export_stay_byte_for_byte(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "real-manifest.json"
            question_ids = [f"task-{number:02d}" for number in range(1, 21)]
            manifest.write_text(
                json.dumps({"schema_version": 1, "question_ids": question_ids, "edt_ids": ["e1", "e2", "e3"]}),
                encoding="utf-8",
            )
            filled = root / "filled.csv"
            blank = root / "blank.csv"
            self.assertEqual(_run_cli(["--manifest", str(manifest), "--template", str(blank)]).returncode, 0)
            rows = _fill_honest(collect.read_csv(blank, collect.COLUMNS))
            rows[1]["correct"] = "false"
            rows[1]["fix_seconds"] = "45"
            collect.write_csv(filled, collect.COLUMNS, rows)
            filled_bytes = filled.read_bytes()
            again = _run_cli(["--manifest", str(manifest), "--template", str(filled)])
            self.assertEqual(again.returncode, 2, again.stderr)
            self.assertEqual(filled.read_bytes(), filled_bytes)
            self.assertIn("не изменён", again.stderr)

            edt = root / "edt.csv"
            edt.write_bytes(b"id,correct,critical,search_seconds,review_seconds,fix_seconds\r\ne1,false,true,9,8,7\r\n")
            edt_bytes = edt.read_bytes()
            edt_again = _run_cli(["--manifest", str(manifest), "--edt-template", str(edt)])
            self.assertEqual(edt_again.returncode, 2, edt_again.stderr)
            self.assertEqual(edt.read_bytes(), edt_bytes)

            exported = root / "journal.json"
            first = _run_cli(
                [
                    "--manifest",
                    str(manifest),
                    "--csv",
                    str(filled),
                    "--export",
                    str(exported),
                    "--run-id",
                    RUN_ID,
                    "--synthetic",
                ]
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            exported_bytes = exported.read_bytes()
            payload = json.loads(exported_bytes)
            workbench = next(
                answer
                for answer in payload["answers"]
                if answer["question_id"] == question_ids[0] and answer["mode"] == "workbench"
            )
            self.assertFalse(workbench["correct"])
            self.assertEqual(workbench["fix_seconds"], 45)
            second = _run_cli(
                [
                    "--manifest",
                    str(manifest),
                    "--csv",
                    str(filled),
                    "--export",
                    str(exported),
                    "--run-id",
                    RUN_ID,
                    "--synthetic",
                ]
            )
            self.assertEqual(second.returncode, 2, second.stderr)
            self.assertEqual(exported.read_bytes(), exported_bytes)

            onto_csv = _run_cli(
                [
                    "--manifest",
                    str(manifest),
                    "--csv",
                    str(filled),
                    "--export",
                    str(filled),
                    "--run-id",
                    RUN_ID,
                ]
            )
            self.assertEqual(onto_csv.returncode, 2, onto_csv.stderr)
            self.assertEqual(filled.read_bytes(), filled_bytes)
            self.assertIn("совпадает", onto_csv.stderr)

            manifest_bytes = manifest.read_bytes()
            onto_manifest = _run_cli(
                [
                    "--manifest",
                    str(manifest),
                    "--csv",
                    str(filled),
                    "--export",
                    str(manifest),
                    "--run-id",
                    RUN_ID,
                ]
            )
            self.assertEqual(onto_manifest.returncode, 2, onto_manifest.stderr)
            self.assertEqual(manifest.read_bytes(), manifest_bytes)
            self.assertIn("совпадает", onto_manifest.stderr)


if __name__ == "__main__":
    unittest.main()
