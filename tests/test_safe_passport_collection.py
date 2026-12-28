# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_passport_review_materials import DUMP, OBJECT, RESPONSES, collector, saved_args


@pytest.mark.parametrize("encoding", ["cp1251", "utf-8"])
def test_collector_help_with_redirected_stdout(encoding: str) -> None:
    result = subprocess.run(
        [sys.executable, "-B", collector.__file__, "--help"],
        env={**os.environ, "PYTHONIOENCODING": encoding},
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    help_text = result.stdout.decode(encoding)
    assert "--saved-responses" in help_text and "--binary" in help_text and "сохранённые" in help_text


@pytest.mark.parametrize("kind", ["missing", "file", "link"])
def test_invalid_saved_directory_creates_no_output(tmp_path: Path, kind: str) -> None:
    saved = tmp_path / "saved"
    if kind == "file":
        saved.write_bytes(b"regular file")
    elif kind == "link":
        target = shutil.copytree(RESPONSES, tmp_path / "target")
        if os.name == "nt":
            junction = subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", saved.name, target.name],
                cwd=tmp_path,
                capture_output=True,
            )
            if junction.returncode:
                pytest.skip("Directory junction unavailable")
        else:
            saved.symlink_to(target, target_is_directory=True)

    existing = tmp_path / "unrelated.txt"
    existing.write_bytes(b"preserve")
    output = tmp_path / "new" / "report"
    assert collector.main(saved_args(output, saved)) == 1
    assert not output.parent.exists()
    assert existing.read_bytes() == b"preserve"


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


def test_mirror_parent_creation_and_phase(tmp_path, monkeypatch, capsys):
    root = tmp_path / "src"
    (root / "folder").mkdir(parents=True)
    for i in range(20):
        (root / "folder" / str(i)).write_bytes(b"x")
    rows, issues = collector.preflight.scan_snapshot(root)
    assert not issues
    dest = tmp_path / "mirror"
    calls = []
    mkdir = Path.mkdir

    def spy(path, *args, **kwargs):
        calls.append(path)
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", spy)
    monkeypatch.setenv("WORKBENCH_PHASES", "1")
    collector.copy_verified_snapshot(root, dest, rows)
    assert calls.count(collector.safe_existing_path(dest / "folder")) == 1
    assert collector.preflight.scan_snapshot(dest) == (rows, [])
    events = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert events[0]["phase"] == "copy_verified_snapshot"
    assert events[1]["elapsed_ns"] >= 0
    assert str(tmp_path) not in str(events)


@pytest.mark.parametrize("change", ["same-size", "add", "delete"])
def test_postcopy_gate(tmp_path, monkeypatch, change):
    root = tmp_path / "src"
    root.mkdir()
    source = root / "a"
    source.write_bytes(b"x")
    rows, issues = collector.preflight.scan_snapshot(root)
    assert not issues
    copy = collector.copy_verified_snapshot

    def mutate(*args):
        copy(*args)
        if change == "delete":
            source.unlink()
        elif change == "add":
            (root / "new").write_bytes(b"x")
        else:
            source.write_bytes(b"y")

    monkeypatch.setattr(collector, "copy_verified_snapshot", mutate)
    monkeypatch.setattr(collector.subprocess, "run", lambda *a, **k: pytest.fail("binary started"))
    with pytest.raises(collector.ReviewCollectionError, match="изменилась"):
        collector.run_live_stdio(Path(sys.executable), root, OBJECT, "", manifest_files=rows)


def test_partial_mirror_stops_before_launch(tmp_path, monkeypatch):
    root = tmp_path / "src"
    root.mkdir()
    for name in ["a", "b"]:
        (root / name).write_bytes(b"x")
    rows, issues = collector.preflight.scan_snapshot(root)
    assert not issues
    (root / "b").write_bytes(b"y")
    destinations = []
    copy = collector.copy_verified_snapshot

    def record(src, dest, files):
        destinations.append(dest)
        copy(src, dest, files)

    monkeypatch.setattr(collector, "copy_verified_snapshot", record)
    monkeypatch.setattr(collector.subprocess, "run", lambda *a, **k: pytest.fail("binary started"))
    with pytest.raises(collector.ReviewCollectionError, match="зеркало"):
        collector.run_live_stdio(Path(sys.executable), root, OBJECT, "", manifest_files=rows)
    assert destinations and not destinations[0].exists()


def test_windows_extended_spelling(monkeypatch):
    from pathlib import PureWindowsPath
    from types import SimpleNamespace

    from scripts import export_safety as safety

    monkeypatch.setattr(safety, "Path", PureWindowsPath)
    monkeypatch.setattr(safety, "os", SimpleNamespace(name="nt", fspath=os.fspath))
    for prefix, extended in [("C:\\", "\\\\?\\C:\\"), ("\\\\host\\share\\", "\\\\?\\UNC\\host\\share\\")]:
        suffix = "путь\\" * 60 + "file"
        path = safety.filesystem_path(PureWindowsPath(prefix + suffix))
        assert str(path) == extended + suffix
        assert safety.filesystem_path(path) == path


def test_second_scan_detects_change_during_requalification(tmp_path, monkeypatch, capsys):
    root = tmp_path / "src"
    shutil.copytree(DUMP, root)
    declaration = tmp_path / "declaration"
    declaration.write_text(
        json.dumps(
            {
                "schema": "1c-export-preflight-declaration",
                "schema_version": 1,
                "platform_version": "8.3",
                "configuration_version": "synthetic",
                "active_extensions": [{"name": "Расш_Пробы", "version": "test", "path": "extensions/Расш_Пробы"}],
            }
        ),
        encoding="utf8",
    )
    source = root / "extra.bsl"
    source.write_bytes(b"x")
    preflight = collector.preflight
    baseline = tmp_path / "baseline"
    baseline.write_text(json.dumps(preflight.capture(root, declaration)), encoding="utf8")
    scan = preflight.scan_snapshot

    def change_after_scan(path):
        result = scan(path)
        source.write_bytes(b"y")
        return result

    monkeypatch.setattr(preflight, "scan_snapshot", change_after_scan)
    monkeypatch.setenv("WORKBENCH_PHASES", "1")
    with pytest.raises(preflight.PreflightError, match="Baseline"):
        preflight.verify(root, baseline)
    events = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert sum(e["phase"] == "scan_snapshot" and e["event"] == "return" for e in events) == 2
    assert events[-1]["event"] == "error"
    assert events[-1]["error_type"] == "PreflightError"


@pytest.mark.parametrize("kind", ["config", "empty", "file", "link"])
def test_reserved_root_capture_verify_without_reading(tmp_path, monkeypatch, kind):
    from test_operator_passport import PREFLIGHT

    root = tmp_path / "src"
    shutil.copytree(DUMP, root)
    preflight = collector.preflight
    declaration = tmp_path / "declaration"
    declaration.write_text(
        json.dumps(
            {
                "schema": "1c-export-preflight-declaration",
                "schema_version": 1,
                **json.loads(PREFLIGHT.read_bytes())["declaration"],
            }
        ),
        encoding="utf8",
    )
    assert preflight.verify(root, PREFLIGHT)["completeness_confirmed"]
    reserved = root / (".code-index" if kind == "config" else ".CoDe-InDeX")
    if kind == "file":
        reserved.write_bytes(b"synthetic")
    elif kind == "link":
        if os.name == "nt":
            pytest.skip("symlink creation requires Windows privileges")
        reserved.symlink_to(tmp_path / "missing", target_is_directory=True)
    else:
        reserved.mkdir()
        if kind == "config":
            (reserved / "config.json").write_bytes(b'{"exclude_dirs":["Documents"]}')
    original = preflight._hash_regular_file
    scandir = os.scandir

    def guard(path, metadata):
        assert path != reserved and reserved not in path.parents
        return original(path, metadata)

    def guard_directory(path):
        assert path != reserved
        return scandir(path)

    monkeypatch.setattr(preflight, "_hash_regular_file", guard)
    monkeypatch.setattr(os, "scandir", guard_directory)
    capture = preflight.capture(root, declaration)
    verified = preflight.verify(root, PREFLIGHT)
    for report in (capture, verified):
        assert report["status"] == "file_unavailable" and not report["completeness_confirmed"]
        assert any(i["code"] == "reserved_index_root" and i["path"] == reserved.name for i in report["issues"])
    assert capture["manifest"] == verified["current_manifest"] == json.loads(PREFLIGHT.read_bytes())["manifest"]
    assert os.path.lexists(reserved)


@pytest.mark.parametrize("name", [".code-index", ".CODE-index/config.json", ".code-index/index.db"])
@pytest.mark.parametrize("gate", ["copy", "baseline"])
def test_reserved_root_rejected_before_copy_and_baseline_scan(tmp_path, monkeypatch, name, gate):
    import hashlib

    from test_operator_passport import PREFLIGHT

    preflight = collector.preflight
    report = json.loads(PREFLIGHT.read_bytes())
    rows = report["manifest"]["files"]
    rows.append({"path": name, "size": 0, "sha256": hashlib.sha256(b"").hexdigest()})
    if gate == "copy":
        dest = tmp_path / "mirror"
        with pytest.raises(collector.UnsafeExportPath, match="code-index"):
            collector.copy_verified_snapshot(DUMP, dest, rows)
        assert not dest.exists()
        return
    rows.sort(key=lambda row: row["path"])
    report["manifest"] = preflight._manifest(rows)
    report["file_count"] = len(rows)
    report["capture_sha256"] = preflight._capture_binding(report)
    baseline = tmp_path / "baseline"
    baseline.write_text(json.dumps(report), encoding="utf8")
    monkeypatch.setattr(preflight, "scan_snapshot", lambda *_: pytest.fail("reserved baseline reached scan"))
    with pytest.raises(preflight.PreflightError, match="code-index"):
        preflight.verify(DUMP, baseline)


def test_reserved_root_nested_and_lookalikes_are_ordinary(tmp_path):
    root = tmp_path / "src"
    for name in ("ordinary/.code-index/data", ".code-index-other/data"):
        path = root / name
        path.parent.mkdir(parents=True)
        path.write_bytes(b"ordinary")
    rows, issues = collector.preflight.scan_snapshot(root)
    assert not issues and len(rows) == 2
    dest = tmp_path / "mirror"
    collector.copy_verified_snapshot(root, dest, rows)
    assert collector.preflight.scan_snapshot(dest) == (rows, [])


@pytest.mark.parametrize("location", ["source", "mirror"])
def test_reserved_root_exploratory_live_never_launches(tmp_path, monkeypatch, location):
    root = tmp_path / "src"
    shutil.copytree(DUMP, root)
    original = collector.copy_verified_snapshot
    mirrors = []

    def copy(src, dest, rows):
        mirrors.append(dest)
        original(src, dest, rows)
        if location == "mirror":
            (dest / ".CoDe-InDeX").mkdir()

    if location == "source":
        (root / ".code-index").mkdir()
    monkeypatch.setattr(collector, "copy_verified_snapshot", copy)
    monkeypatch.setattr(collector.subprocess, "run", lambda *a, **k: pytest.fail("version launched"))
    monkeypatch.setattr(collector.subprocess, "Popen", lambda *a, **k: pytest.fail("daemon launched"))
    args = saved_args(tmp_path / "report")
    args[args.index("--export-root") + 1] = str(root)
    i = args.index("--saved-responses")
    args[i : i + 2] = ["--binary", sys.executable]
    assert collector.main(args) != 0
    assert len(mirrors) == int(location == "mirror")
    assert all(not path.exists() for path in mirrors)
