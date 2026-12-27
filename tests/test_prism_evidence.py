from __future__ import annotations

import importlib.util
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "prism_eval", Path(__file__).resolve().parents[1] / "scripts" / "26_run_prism_eval.py"
)
assert spec and spec.loader
prism = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prism)


class TestPrismEvidence(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        for filename in ("right.bsl", "wrong.bsl"):
            (self.repo / filename).write_text("procedure Demo\nCall()\nend\n", encoding="utf-8")
        db = self.repo / ".code-index"
        db.mkdir()
        with closing(sqlite3.connect(db / "index.db")) as connection, connection:
            connection.executescript("""
                CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT);
                INSERT INTO files VALUES (1, 'right.bsl'), (2, 'wrong.bsl');
                CREATE TABLE proc_call_graph (caller_proc_key TEXT, callee_proc_name TEXT, call_type TEXT);
                INSERT INTO proc_call_graph VALUES ('wrong.bsl::Demo', 'Call', 'direct');
                CREATE TABLE calls (file_id INTEGER, caller TEXT, callee TEXT, line INTEGER);
                INSERT INTO calls VALUES (2, 'Demo', 'Call', 2);
                """)
        self.case = {
            "id": "symbol",
            "kind": "symbol",
            "query": "Demo",
            "expected_symbol": "Demo",
            "citation": {"path": "right.bsl", "line_start": 1, "line_end": 3, "must_contain": "Demo"},
        }
        self.match = {"name": "Demo", "file_id": 1, "line_start": 1, "line_end": 3}

    def evaluate_symbol(self, match: dict[str, object]) -> dict[str, object]:
        with patch.object(prism, "symbol_result", return_value=match):
            return prism.evaluate_case(Path("unused"), self.repo, self.case)

    def test_correct_symbol_passes(self) -> None:
        result = self.evaluate_symbol(self.match)
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual(result["citation_origin"], "indexer-symbol")

    def test_same_symbol_in_wrong_module_fails(self) -> None:
        with self.assertRaisesRegex(AssertionError, "Observed citation"):
            self.evaluate_symbol({**self.match, "file_id": 2})

    def test_wrong_line_fails(self) -> None:
        with self.assertRaisesRegex(AssertionError, "Observed citation"):
            self.evaluate_symbol({**self.match, "line_start": 999})

    def test_missing_coordinates_fail(self) -> None:
        match = {key: value for key, value in self.match.items() if key != "line_end"}
        with self.assertRaisesRegex(AssertionError, "Missing symbol coordinates"):
            self.evaluate_symbol(match)

    def test_same_call_in_wrong_module_fails(self) -> None:
        case = {
            "id": "edge",
            "kind": "call_graph",
            "caller": "Demo",
            "callee": "Call",
            "citation": {"path": "right.bsl", "line_start": 2, "line_end": 2, "must_contain": "Call()"},
        }
        with self.assertRaisesRegex(AssertionError, "Observed citation"):
            prism.evaluate_case(Path("unused"), self.repo, case)
