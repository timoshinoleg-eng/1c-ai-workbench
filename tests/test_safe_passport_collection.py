# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from test_passport_review_materials import DUMP, OBJECT, RESPONSES, collector, saved_args


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink regression; junction requires Windows")
def test_replay_rejects_root_symlink(tmp_path: Path) -> None:
    alias = tmp_path / "alias"
    alias.symlink_to(DUMP, target_is_directory=True)
    output = tmp_path / "report"
    args = saved_args(output)
    args[args.index("--export-root") + 1] = str(alias)
    assert collector.main(args) != 0
    assert not output.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink regression; junction requires Windows")
def test_live_refuses_unsafe_export_before_running_binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    export = tmp_path / "export"
    shutil.copytree(DUMP, export)
    external = tmp_path / "outside.bsl"
    external.write_text("synthetic sentinel", encoding="utf-8")
    (export / "alias.bsl").symlink_to(external)

    def no_process(*args, **kwargs):
        pytest.fail("indexer executable was invoked before checking unsafe export")

    monkeypatch.setattr(collector.subprocess, "run", no_process)
    monkeypatch.setattr(collector.subprocess, "Popen", no_process)
    args = [
        "--document",
        OBJECT,
        "--export-root",
        str(export),
        "--binary",
        sys.executable,
        "--snapshot-id",
        "synthetic",
        "--snapshot-date",
        "2026-12-23",
        "--output",
        str(tmp_path / "report"),
    ]
    assert collector.main(args) != 0


def test_unqualified_capture_does_not_pass_pilot_gate(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps(collector.preflight.capture(DUMP, None)), encoding="utf-8")
    output = tmp_path / "report"
    assert collector.main([*saved_args(output), "--preflight", str(baseline)]) != 0
    assert not output.exists()


def test_qualified_unchanged_snapshot_gate_is_recorded(tmp_path: Path) -> None:
    declaration = tmp_path / "declaration.json"
    declaration.write_text(
        json.dumps(
            {
                "schema": "1c-export-preflight-declaration",
                "schema_version": 1,
                "platform_version": "8.3.27",
                "configuration_version": "synthetic",
                "active_extensions": [{"name": "Расш_Пробы", "version": "synthetic", "path": "extensions/Расш_Пробы"}],
            }
        ),
        encoding="utf-8",
    )
    capture = collector.preflight.capture(DUMP, declaration)
    assert capture["completeness_confirmed"] is True
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps(capture), encoding="utf-8")
    output = tmp_path / "report"
    assert collector.main([*saved_args(output), "--preflight", str(baseline)]) == 0
    report = json.loads((output / "run.json").read_text())
    assert report["snapshot_manifest_sha256"] == capture["manifest"]["sha256"]
    assert report["whole_export_verified"] is False


def test_source_mutation_during_analysis_never_emits_findings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    export = tmp_path / "export"
    shutil.copytree(DUMP, export)
    args = saved_args(tmp_path / "report")
    args[args.index("--export-root") + 1] = str(export)
    # Exercise the live integration boundary without running any executable.
    idx = args.index("--saved-responses")
    args[idx : idx + 2] = ["--binary", str(tmp_path / "fake")]

    def changed(*_args, **_kwargs):
        (export / "Configuration.xml").write_bytes(b"mutated after capture")
        raw = {p.name: p.read_bytes() for p in RESPONSES.glob("*.stdio.json")}
        return {
            "raw_responses": raw,
            "request_records": {},
            "warnings": [],
            "binary_version": "synthetic",
            "binary_sha256": "0" * 64,
            "log": [],
        }

    monkeypatch.setattr(collector, "run_live_stdio", changed)
    assert collector.main(args) != 0
    assert not (tmp_path / "report" / "findings.json").exists()
