# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Windows regression tests for ordinary long paths with LongPathsEnabled=0.

The worker clears only its own process's cached longPathAware bit, which is
the in-memory result of LongPathsEnabled.  The registry is never modified.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "tests" / "export_long_path_worker.py"
FIXTURES = ROOT / "tests" / "fixtures"
OPERATOR = FIXTURES / "operator-passport" / "qualified"
REPLAY = ROOT / "demo-showcase" / "passport-review" / "evidence-binding-2026-12-22" / "replay"
COLLECTOR_EXPORT = FIXTURES / "passport-demo-dump"
COLLECTOR_RESPONSES = FIXTURES / "passport-review-mcp"
FINALIZER_EXPORT = FIXTURES / "passport-demo-dump"

LONG_PARTS = (
    "ОбщийМодуль_" + "Я" * 58,
    "СлужебныйРаздел_" + "Ж" * 52,
    "ВложенныйКаталог_" + "Э" * 50,
    "ГлубокийФайл_" + "Ю" * 50,
)
DEEP_REL = "/".join((*LONG_PARTS, "МодульДляПроверки.bsl"))
DEEP_MODULE_REL = "/".join((*LONG_PARTS, "Module.bsl"))
QUOTE = "СИНТЕТИЧЕСКАЯ СТРОКА ДЛЯ ЦИТАТЫ"
DEEP_BYTES = (QUOTE + "\r\n").encode("utf-8")
MAIN_XML = (
    b'<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses"><Configuration><Properties>'
    b"<Name>synthetic-main</Name></Properties><ChildObjects/></Configuration></MetaDataObject>\n"
)


def _ext(path: Path) -> Path:
    text = os.fspath(path)
    if os.name != "nt" or text.startswith("\\\\?\\"):
        return Path(text)
    if text.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + text[2:])
    return Path("\\\\?\\" + text)


def _mkdir(path: Path) -> None:
    _ext(path).mkdir(parents=True, exist_ok=True)


def _write(path: Path, data: bytes) -> None:
    target = _ext(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def _read(path: Path) -> bytes:
    return _ext(path).read_bytes()


def _exists(path: Path) -> bool:
    return _ext(path).exists()


def _write_declaration(path: Path) -> None:
    _write(
        path,
        json.dumps(
            {
                "schema": "1c-export-preflight-declaration",
                "schema_version": 1,
                "platform_version": "synthetic",
                "configuration_version": "1.0",
                "active_extensions": [],
            },
            ensure_ascii=False,
        ).encode("utf-8"),
    )


def _make_export(root: Path, *, deep: bool) -> Path:
    _mkdir(root)
    _write(root / "Configuration.xml", MAIN_XML)
    if deep:
        target = root.joinpath(*DEEP_REL.split("/"))
        _write(target, DEEP_BYTES)
        return target
    module = root / "CommonModules" / "Общий" / "Ext" / "Module.bsl"
    _write(module, "СИНТЕТИКА\r\n".encode())
    return module


def _tree_digest(root: Path) -> dict[str, str]:
    base = _ext(root)
    result: dict[str, str] = {}
    for current, _directories, filenames in os.walk(base):
        directory = Path(current)
        for filename in filenames:
            path = directory / filename
            relative = path.relative_to(base).as_posix()
            result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def _copy_tree(source: Path, destination: Path) -> None:
    for current, _directories, filenames in os.walk(source):
        directory = Path(current)
        for filename in filenames:
            source_file = directory / filename
            relative = source_file.relative_to(source)
            _write(destination / relative, source_file.read_bytes())


def _longifier(work: Path) -> Path:
    return work.joinpath(*LONG_PARTS[:3], "Результаты")


class WindowsLongPathTests(unittest.TestCase):
    def setUp(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows extended-length path regression")
        self.work = Path(tempfile.mkdtemp(prefix="export-long-path-"))
        self.addCleanup(shutil.rmtree, _ext(self.work))
        self.declaration = self.work / "declaration.json"
        _write_declaration(self.declaration)
        self._jobs = 0

    def run_worker(self, scenario: str, **values: Any) -> dict[str, Any]:
        self._jobs += 1
        job = self.work / f"job-{self._jobs}.json"
        job.write_text(json.dumps({"scenario": scenario, **values}, ensure_ascii=False), encoding="utf-8")
        completed = subprocess.run(
            [sys.executable, "-X", "utf8", str(WORKER), str(job)],
            cwd=ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, completed.stdout + completed.stderr)
        result = json.loads(lines[0])
        if not result.get("supported"):
            self.skipTest(f"PEB long-path emulation unavailable: {result.get('reason')}")
        if result.get("exception"):
            self.fail(result["exception"])
        self.assertFalse(result.get("long_path_enabled_after"), "process-local long-path opt-in was not cleared")
        return result

    def test_ordinary_short_path_keeps_working_with_long_path_bit_cleared(self) -> None:
        root = self.work / "короткая выгрузка"
        _make_export(root, deep=False)
        before = _tree_digest(root)
        baseline = self.work / "short-baseline.json"

        result = self.run_worker("preflight", root=str(root), declaration=str(self.declaration), baseline=str(baseline))

        self.assertEqual(result["ordinary"]["status"], "ok")
        self.assertEqual(result["ordinary"]["file_count"], 2)
        paths = [row["path"] for row in result["ordinary"]["manifest"]["files"]]
        self.assertEqual(paths, ["CommonModules/Общий/Ext/Module.bsl", "Configuration.xml"])
        self.assertTrue(all("\\" not in path and ":" not in path for path in paths))
        self.assertEqual(result["ordinary"]["manifest"], result["extended"]["manifest"])
        self.assertEqual(result["verified"]["status"], "unchanged")
        self.assertEqual(_tree_digest(root), before)

    def test_deep_file_capture_verify_and_manifest_match_extended_path(self) -> None:
        root = self.work / "длинная выгрузка"
        deep = _make_export(root, deep=True)
        self.assertGreater(len(str(deep)), 260, "the synthetic file must exceed MAX_PATH")
        before = _tree_digest(root)
        baseline = self.work / "long-baseline.json"
        capture_cli = _longifier(self.work) / "cli-capture.json"
        verify_cli = _longifier(self.work) / "cli-verify.json"
        self.assertGreater(len(str(capture_cli)), 260)

        result = self.run_worker(
            "preflight",
            root=str(root),
            declaration=str(self.declaration),
            baseline=str(baseline),
            cli_capture=str(capture_cli),
            cli_verify=str(verify_cli),
        )

        self.assertEqual(result["ordinary"]["status"], "ok")
        self.assertEqual(result["ordinary"]["file_count"], 2)
        self.assertEqual(result["ordinary"]["issues"], [])
        self.assertIn(DEEP_REL, [row["path"] for row in result["ordinary"]["manifest"]["files"]])
        self.assertEqual(result["ordinary"]["manifest"], result["extended"]["manifest"])
        self.assertEqual(result["verified"]["status"], "unchanged")
        self.assertEqual(result["verified"]["changes"], {"added": [], "removed": [], "modified": []})
        self.assertEqual(result["cli_capture"]["returncode"], 0, result["cli_capture"]["stderr"])
        self.assertEqual(result["cli_capture_repeated"]["returncode"], 1)
        self.assertIn("уже существует", result["cli_capture_repeated"]["stderr"])
        self.assertTrue(result["cli_capture_preserved"])
        self.assertEqual(result["cli_verify"]["returncode"], 0, result["cli_verify"]["stderr"])
        self.assertEqual(result["cli_verify_report"]["status"], "unchanged")
        self.assertEqual(_tree_digest(root), before)

    def test_deep_file_is_read_through_safe_existing_path(self) -> None:
        root = self.work / "файл в глубине"
        deep = _make_export(root, deep=True)
        self.assertGreater(len(str(deep)), 260)

        result = self.run_worker("deep_file", deep=str(deep))

        self.assertTrue(result["safe_path"].startswith("\\\\?\\"))
        self.assertEqual(result["sha256"], hashlib.sha256(DEEP_BYTES).hexdigest())
        self.assertEqual(result["size"], len(DEEP_BYTES))

    def test_quote_check_matches_deep_file(self) -> None:
        root = self.work / "цитата из глубины"
        _make_export(root, deep=True)
        before = _tree_digest(root)

        result = self.run_worker(
            "quote",
            root=str(root),
            declaration=str(self.declaration),
            relative=DEEP_REL,
            quote=QUOTE,
            work=str(self.work),
        )

        self.assertEqual(result["row"]["text"]["status"], "match")
        self.assertEqual(result["row"]["files"]["status"], "match")
        self.assertEqual(result["row"]["owner"]["status"], "not_checked")
        self.assertEqual(_tree_digest(root), before)

    def test_mirror_copies_deep_file_without_overwrite(self) -> None:
        root = self.work / "зеркало исходника"
        _make_export(root, deep=True)
        before = _tree_digest(root)
        mirror = self.work / "зеркало"

        result = self.run_worker(
            "mirror",
            root=str(root),
            declaration=str(self.declaration),
            mirror=str(mirror),
        )

        self.assertTrue(result["all_matched"])
        self.assertIn(DEEP_REL, result["matched"])
        self.assertTrue(result["reused_refused"])
        self.assertTrue(result["reused_preserved"])
        self.assertEqual(_tree_digest(root), before)
        self.assertTrue(_exists(mirror / Path(DEEP_REL)))

    def test_share_locked_deep_file_is_reported_unavailable(self) -> None:
        root = self.work / "недоступный файл"
        deep = _make_export(root, deep=True)
        before = _tree_digest(root)

        result = self.run_worker(
            "unavailable",
            root=str(root),
            declaration=str(self.declaration),
            deep=str(deep),
        )

        self.assertTrue(result["locked"])
        report = result["report"]
        self.assertEqual(report["status"], "file_unavailable")
        self.assertEqual(report["file_count"], 1)
        self.assertFalse(report["completeness_confirmed"])
        self.assertIn(DEEP_REL, [row["path"] for row in report["issues"]])
        self.assertNotIn(DEEP_REL, [row["path"] for row in report["manifest"]["files"]])
        self.assertEqual(_tree_digest(root), before)

    def test_deep_junction_is_rejected_and_target_not_read(self) -> None:
        root = self.work / "ссылка в глубине"
        _make_export(root, deep=False)
        outside = self.work / "внешний каталог"
        _mkdir(outside)
        _write(outside / "секрет.bsl", b"OUTSIDE_MUST_NOT_BE_READ\r\n")
        junction = root.joinpath(*LONG_PARTS[:3], "СсылкаНаВнешнийКаталог")
        _mkdir(junction.parent)
        # Create the junction at a short, owned path; CMD mklink may itself
        # reject a long spelling even though the filesystem supports it.
        staged = self.work / "junction-stage"
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(staged), str(outside)],
            capture_output=True,
            text=True,
            check=False,
        )
        if created.returncode != 0:
            self.skipTest("junction unavailable")
        os.rename(_ext(staged), _ext(junction))
        before = _tree_digest(outside)

        result = self.run_worker(
            "capture",
            root=str(root),
            declaration=str(self.declaration),
        )

        report = result["report"]
        self.assertEqual(report["status"], "file_unavailable")
        self.assertFalse(report["completeness_confirmed"])
        self.assertTrue(
            any(
                row["code"] == "reparse_point_skipped" and row["path"] == junction.relative_to(root).as_posix()
                for row in report["issues"]
            )
        )
        self.assertNotIn("OUTSIDE_MUST_NOT_BE_READ", json.dumps(report, ensure_ascii=False))
        self.assertEqual(_tree_digest(outside), before)

    def test_collector_saved_responses_with_long_export_and_output(self) -> None:
        export_root = _longifier(self.work) / "Выгрузка"
        responses = _longifier(self.work) / "Ответы"
        output = _longifier(self.work) / "Материалы"
        _copy_tree(COLLECTOR_EXPORT, export_root)
        _copy_tree(COLLECTOR_RESPONSES, responses)
        self.assertGreater(len(str(output / "findings.json")), 260)
        before = _tree_digest(export_root)

        result = self.run_worker(
            "collector",
            argv=[
                "--document",
                "Document.ПеремещениеПроб",
                "--export-root",
                str(export_root),
                "--saved-responses",
                str(responses),
                "--snapshot-id",
                "long-path-synthetic",
                "--snapshot-date",
                "2026-12-24",
                "--output",
                str(output),
            ],
        )

        self.assertEqual(result["returncode"], 0, result["stderr"])
        findings = json.loads(_read(output / "findings.json"))
        self.assertEqual(findings["provenance"], "imported-unreviewed")
        self.assertNotEqual(findings["findings"][0]["status"], "confirmed")
        link_check = json.loads(_read(output / "link-check.json"))
        self.assertFalse(link_check["scope"]["whole_export_verified"])
        self.assertEqual(link_check["scope"]["manifest_coverage"], "listed_cited_files_only")
        self.assertTrue(_exists(output / "passport.md"))
        self.assertEqual(_tree_digest(export_root), before)

    def test_collector_live_grep_planning_retains_deep_manifest_module(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "long_path_collector_module_paths",
            ROOT / "scripts" / "33_collect_passport_review.py",
        )
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader if spec else None)
        assert spec is not None and spec.loader is not None
        collector = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(collector)

        observed = collector._observed_module_paths(
            [
                {"path": DEEP_MODULE_REL},
                {"path": "CommonModules/Общий/Ext/Module.bsl"},
                {"path": "CommonModules/Общий/Ext/ObjectModule.bsl"},
            ]
        )

        self.assertEqual(observed, sorted([DEEP_MODULE_REL, "CommonModules/Общий/Ext/Module.bsl"]))

    def test_finalizer_cli_long_inputs_outputs_and_no_overwrite(self) -> None:
        input_dir = _longifier(self.work) / "Вход"
        export_root = _longifier(self.work) / "Экспорт"
        output_dir = _longifier(self.work) / "Выход"
        mapping = {
            "findings.json": OPERATOR / "findings.json",
            "link-check.json": OPERATOR / "link-check.json",
            "decisions.json": OPERATOR / "decisions.json",
            "preflight.json": OPERATOR / "capture.json",
            "citation-files.json": REPLAY / "citation-files.json",
            "module-map.json": REPLAY / "module-map.json",
        }
        for name, source in mapping.items():
            _write(input_dir / name, source.read_bytes())
        _copy_tree(FINALIZER_EXPORT, export_root)
        self.assertGreater(len(str(input_dir / "findings.json")), 260)
        before = _tree_digest(export_root)
        passport_output = output_dir / "passport.md"
        journal_output = output_dir / "application-journal.md"

        result = self.run_worker(
            "finalizer",
            repeat=True,
            argv=[
                "--findings",
                str(input_dir / "findings.json"),
                "--link-check",
                str(input_dir / "link-check.json"),
                "--journal",
                str(input_dir / "decisions.json"),
                "--export-root",
                str(export_root),
                "--manifest",
                str(input_dir / "citation-files.json"),
                "--module-map",
                str(input_dir / "module-map.json"),
                "--preflight",
                str(input_dir / "preflight.json"),
                "--output-passport",
                str(passport_output),
                "--output-journal",
                str(journal_output),
            ],
        )

        self.assertEqual(result["first"]["returncode"], 0, result["first"]["stderr"])
        self.assertEqual(result["second"]["returncode"], 1, result["second"]["stderr"])
        self.assertIn("уже существует", result["second"]["stderr"])
        self.assertEqual(_read(passport_output), (OPERATOR / "expected.passport.md").read_bytes())
        self.assertEqual(
            _read(journal_output),
            (OPERATOR / "expected.application-journal.md").read_bytes(),
        )
        self.assertTrue(_exists(passport_output))
        self.assertEqual(_tree_digest(export_root), before)


if __name__ == "__main__":
    unittest.main()
