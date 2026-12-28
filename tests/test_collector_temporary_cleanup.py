# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
# SPDX-License-Identifier: MIT
"""Private temporary mirror lifecycle; no real indexer or network invocation."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_collector_live_deadlines import FakeLive
from test_passport_review_materials import DUMP, OBJECT, collector


def test_ordinary_temporarydirectory_failure_does_not_mask_live_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Model WinError 145 on the original stdlib TemporaryDirectory path.
    # The timeout and owned-process shutdown run through production collector;
    # the mirror and its source are real public synthetic files.
    live: FakeLive | None = None

    def ordinary_cleanup_fails(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(145, "simulated short-spelling cleanup failed")

    try:
        with monkeypatch.context() as scoped:
            live = FakeLive(tmp_path, scoped, ready_after=2)
            scoped.setattr(collector.tempfile.TemporaryDirectory, "_rmtree", classmethod(ordinary_cleanup_fails))
            with pytest.raises(collector.ReviewCollectionError, match="1 сек"):
                collector.run_live_stdio(live.binary, DUMP, OBJECT, "bsl", daemon_timeout_seconds=1)
            assert live.daemon.poll() is not None
            assert live.home is not None and not live.home.exists()
    finally:
        if live is not None and live.home is not None and live.home.exists():
            shutil.rmtree(live.home)


def test_cleanup_uses_checked_filesystem_spelling_and_deletes_private_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Identity of the returned Path object models a different filesystem spelling
    # (e.g. Win32 extended-length) without attempting Win32 syscalls on Linux.
    checked: list[Path] = []
    original_check = collector.safe_existing_path
    original_rmtree = shutil.rmtree

    class NormalizedPath(type(Path())):
        pass

    def safe_existing(path: Path) -> Path:
        normalized = NormalizedPath(original_check(path))
        checked.append(normalized)
        return normalized

    def rmtree(path: Path) -> None:
        assert path is checked[-1], "cleanup must use checked filesystem spelling, not original tempfile name"
        original_rmtree(path)

    monkeypatch.setattr(collector, "safe_existing_path", safe_existing)
    monkeypatch.setattr(shutil, "rmtree", rmtree)
    with collector._temporary_home([], []) as home:
        (home / "mirror").mkdir()
        (home / "mirror" / "fixture.txt").write_text("synthetic", encoding="utf-8")
    assert not home.exists()


def test_live_cleanup_occurs_after_owned_processes_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    live = FakeLive(tmp_path, monkeypatch, ready_after=0)
    original_rmtree = shutil.rmtree
    calls: list[Path] = []

    def checked_remove(path: Path) -> None:
        assert live.home is not None and path == collector.safe_existing_path(live.home)
        assert live.launched == [live.daemon, live.serve]
        assert all(process.poll() is not None for process in live.launched)
        calls.append(path)
        original_rmtree(path)

    monkeypatch.setattr(shutil, "rmtree", checked_remove)
    result = collector.run_live_stdio(live.binary, DUMP, OBJECT, "bsl")
    assert "owned daemon and stdio stopped" in result["log"]
    assert len(calls) == 1 and not calls[0].exists()


def test_live_cleanup_failure_is_persisted_as_diagnostic_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from test_collector_live_deadlines import live_args

    live: FakeLive | None = None

    def failed(_path: Path) -> None:
        raise OSError(145, "simulated failure")

    try:
        with monkeypatch.context() as scoped:
            live = FakeLive(tmp_path, scoped, ready_after=0)
            scoped.setattr(shutil, "rmtree", failed)
            assert collector.main(live_args(tmp_path)) == collector.EXIT_INDEX_UNAVAILABLE
            run = json.loads((tmp_path / "result" / "run.json").read_bytes())
            assert run["automatic_confirmations"] == 0
            assert run["whole_export_verified"] is False
            assert live.home is not None and live.home.exists()
            assert any(live.home.name in item and "Очистка" in item for item in run["log"])
            error = json.loads((tmp_path / "result" / "raw" / "live-stdio-error.json").read_bytes())
            assert "Очистка" in error["error"]
            assert all(process.poll() is not None for process in live.launched)
    finally:
        if live is not None and live.home is not None and live.home.exists():
            shutil.rmtree(live.home)


def test_cleanup_failure_after_success_is_explicit_and_partial_tree_retained(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    log: list[str] = []
    home: Path | None = None

    def partial_fail(path: Path) -> None:
        (path / "partial.txt").unlink()
        raise OSError(145, "simulated directory not empty")

    try:
        with monkeypatch.context() as scoped:
            scoped.setattr(shutil, "rmtree", partial_fail)
            with pytest.raises(collector.ReviewCollectionError, match="Очистка"), collector._temporary_home(log, []) as home:
                (home / "partial.txt").write_text("fixture", encoding="utf-8")
                (home / "kept.txt").write_text("keep", encoding="utf-8")
            assert home is not None and (home / "kept.txt").exists()
            assert not (home / "partial.txt").exists()
            assert any(home.name in item and "Очистка" in item for item in log)
            assert home.name in capsys.readouterr().err
    finally:
        if home is not None and home.exists():
            shutil.rmtree(home)


def test_cleanup_failure_does_not_replace_original_exception(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    log: list[str] = []
    original = ValueError("analysis original")
    home: Path | None = None

    def failed(_path: Path) -> None:
        raise OSError(145, "cleanup failed")

    try:
        with monkeypatch.context() as scoped:
            scoped.setattr(shutil, "rmtree", failed)
            caught: ValueError | None = None
            try:
                with collector._temporary_home(log, []) as home:
                    raise original
            except ValueError as exc:
                caught = exc
            assert caught is original
            assert "analysis original" in str(caught)
            assert home is not None and home.exists()
            assert any(home.name in item and "Очистка" in item for item in log)
            assert home.name in capsys.readouterr().err
    finally:
        if home is not None and home.exists():
            shutil.rmtree(home)


def test_cleanup_refuses_running_owned_process() -> None:
    log: list[str] = []
    home: Path | None = None
    try:
        with (
            pytest.raises(collector.ReviewCollectionError, match="Очистка"),
            collector._temporary_home(log, [SimpleNamespace(poll=lambda: None)]) as home,
        ):
            (home / "kept.txt").write_text("keep", encoding="utf-8")
        assert home is not None and (home / "kept.txt").exists()
        assert any("процесс" in item for item in log)
    finally:
        if home is not None and home.exists():
            shutil.rmtree(home)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink regression")
def test_replaced_root_symlink_does_not_delete_foreign_directory(tmp_path: Path) -> None:
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    sentinel = foreign / "sentinel"
    sentinel.write_bytes(b"foreign")
    home: Path | None = None
    original = tmp_path / "original-home"
    log: list[str] = []
    try:
        with pytest.raises(collector.ReviewCollectionError, match="Очистка"), collector._temporary_home(log, []) as home:
            home.rename(original)
            home.symlink_to(foreign, target_is_directory=True)
        assert sentinel.read_bytes() == b"foreign"
        assert home is not None and home.is_symlink()
        assert original.is_dir()
    finally:
        if home is not None and home.is_symlink():
            home.unlink()
        if original.exists():
            shutil.rmtree(original)


def test_replaced_plain_root_refused(tmp_path: Path) -> None:
    original = tmp_path / "original-home"
    home: Path | None = None
    try:
        with pytest.raises(collector.ReviewCollectionError, match="Очистка"), collector._temporary_home([], []) as home:
            home.rename(original)
            home.mkdir()
            (home / "foreign-sentinel.txt").write_text("replacement", encoding="utf-8")
        assert home is not None and (home / "foreign-sentinel.txt").exists()
        assert original.is_dir()
    finally:
        if home is not None and home.exists():
            shutil.rmtree(home)
        if original.exists():
            shutil.rmtree(original)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink regression")
def test_nested_symlink_never_follows_foreign_tree(tmp_path: Path) -> None:
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    sentinel = foreign / "sentinel"
    sentinel.write_bytes(b"foreign")
    with collector._temporary_home([], []) as home:
        (home / "junction-like").symlink_to(foreign, target_is_directory=True)
    assert not home.exists()
    assert sentinel.read_bytes() == b"foreign"


@pytest.mark.skipif(os.name != "nt", reason="Windows LongPathsEnabled=0 cleanup only")
def test_windows_private_deep_tree_cleanup_with_long_paths_disabled() -> None:
    # True process-effective disabled state only; no changes to registry or PEB.
    query = getattr(ctypes.WinDLL("ntdll"), "RtlAreLongPathsEnabled", None)
    if query is None:
        pytest.skip("LongPathsEnabled availability cannot be established")
    query.restype = ctypes.c_ubyte
    if query():
        pytest.skip("LongPathsEnabled is not disabled for this process")
    with collector._temporary_home([], []) as home:
        deep = collector.safe_new_path(home / ("a" * 120) / ("b" * 120) / ("c" * 70) / "fixture.txt")
        assert len(str(deep)) > 260
        deep.parent.mkdir(parents=True)
        deep.write_bytes(b"synthetic")
        assert deep.read_bytes() == b"synthetic"
    assert not home.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction cleanup only")
def test_windows_nested_junction_never_follows_foreign_tree(tmp_path: Path) -> None:
    foreign = tmp_path / "foreign-junction-target"
    foreign.mkdir()
    sentinel = foreign / "sentinel"
    sentinel.write_bytes(b"foreign")
    with collector._temporary_home([], []) as home:
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(home / "alias"), str(foreign)],
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            pytest.skip("Cannot create junction in this runner")
        assert (home / "alias" / "sentinel").read_bytes() == b"foreign"
    assert not home.exists()
    assert sentinel.read_bytes() == b"foreign"
