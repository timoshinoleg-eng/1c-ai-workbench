# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT
"""Windows PowerShell 5.1 regression for ordinary paths over MAX_PATH.

The fixture is a copy of the public synthetic export.  The driver clears only
its process-local longPathAware bit in the PEB, so the registry is untouched.
The child Python processes get the same process-local state through
``sitecustomize``.
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "tests" / "export_long_path_ps51_driver.ps1"
EXPORT_FIXTURE = ROOT / "tests" / "fixtures" / "passport-demo-dump"
CAPTURE_FIXTURE = ROOT / "tests" / "fixtures" / "operator-passport" / "qualified" / "capture.json"

pytestmark = pytest.mark.skipif(
    os.name != "nt" or shutil.which("powershell.exe") is None,
    reason="Windows PowerShell 5.1 long-path contract",
)

SITECUSTOMIZE = """\
import ctypes
import os

if os.environ.get("WORKBENCH_TEST_DISABLE_LONG_PATH_AWARE") == "1":
    _ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    _ntdll.RtlGetCurrentPeb.restype = ctypes.c_void_p
    _peb = _ntdll.RtlGetCurrentPeb()
    _flag = ctypes.c_ubyte.from_address(_peb + 3)
    _flag.value &= 0x7F
"""


def _ext(path: Path) -> Path:
    text = os.fspath(path)
    if text.startswith("\\\\?\\"):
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


def _copy_tree(source: Path, destination: Path) -> None:
    for current, _directories, filenames in os.walk(source):
        directory = Path(current)
        for filename in filenames:
            source_file = directory / filename
            _write(destination / source_file.relative_to(source), source_file.read_bytes())


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    base = _ext(root)
    for current, _directories, filenames in os.walk(base):
        directory = Path(current)
        for filename in sorted(filenames):
            path = directory / filename
            relative = path.relative_to(base).as_posix()
            digest.update(relative.encode("utf-8") + b"\n")
            digest.update(path.read_bytes() + b"\n")
    return digest.hexdigest()


def _expand_long_name(path: Path) -> Path:
    buffer = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetLongPathNameW(str(path), buffer, len(buffer))
    return Path(buffer.value) if size else path


def _long_paths_enabled() -> int:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:
            return int(winreg.QueryValueEx(key, "LongPathsEnabled")[0])
    except FileNotFoundError:
        return 0


def _make_junction(link: Path, target: Path) -> None:
    completed = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(_ext(link)), str(_ext(target))],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def _workspace() -> tuple[Path, dict[str, Path]]:
    temp = _expand_long_name(Path(tempfile.gettempdir()))
    base = temp / f"wb-ps51-longpath-{uuid.uuid4().hex}"
    components = [
        "Публичная синтетика с пробелами и кириллицей — контроль MAX_PATH",
        "Пользовательский путь без extended префикса в Windows PowerShell 5.1",
        "Проверка capture verify обёртки сборщика и кода выхода",
        "Ещё один длинный каталог с пробелами и кириллицей",
        "Дополнительный сегмент для превышения порога в триста сорок символов",
    ]
    work = base.joinpath(*components)
    while len(str(work)) <= 340:
        work = work / ("Дополнительный длинный компонент для проверки длины пути " + "Я" * 30)
    assert "~" not in str(work)
    assert not re.search(r"(?:^|[\\/])[^\\/]*~[0-9]+(?:[.\\/]|$)", str(work))

    export_root = work / "Выгрузка"
    declaration = work / "операторская декларация.json"
    report_dir = work / "результаты preflight"
    paths = {
        "base": base,
        "work": work,
        "export_root": export_root,
        "declaration": declaration,
        "capture_output": report_dir / "capture.json",
        "verify_output": report_dir / "verify.json",
        "changed_verify_output": report_dir / "verify-changed.json",
        "wrapper_output": work / "результаты сборщика",
        "changed_wrapper_output": work / "результаты сборщика после изменения",
        "junction_link": work / "ссылка_на_выгрузку",
        "junction_target": work / "цель_для_ссылки",
        "missing_binary": base / "нет такого индекса.exe",
        "argv_output": base / "argv-probe.json",
        "job": base / "job.json",
        "sitecustomize": base / "peb_site",
    }
    return base, paths


def test_windows_powershell51_ordinary_long_export_pipeline() -> None:
    base, paths = _workspace()
    foreign = _expand_long_name(Path(tempfile.gettempdir())) / ("passport-review-foreign-" + uuid.uuid4().hex)
    sentinel = foreign / "keep.txt"
    junction_created = False
    try:
        _mkdir(paths["work"])
        _copy_tree(EXPORT_FIXTURE, paths["export_root"])
        fixture = json.loads(CAPTURE_FIXTURE.read_text(encoding="utf-8"))
        declaration = dict(fixture["declaration"])
        declaration["schema"] = "1c-export-preflight-declaration"
        declaration["schema_version"] = 1
        _write(
            paths["declaration"],
            (json.dumps(declaration, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
        _mkdir(paths["junction_target"])
        _make_junction(paths["junction_link"], paths["export_root"])
        junction_created = True
        _mkdir(paths["sitecustomize"])
        _write(paths["sitecustomize"] / "sitecustomize.py", SITECUSTOMIZE.encode("utf-8"))
        _mkdir(foreign)
        _write(sentinel, b"foreign temporary tree must survive\n")

        assert len(str(paths["export_root"])) > 340
        assert len(str(paths["capture_output"])) > 340
        assert len(str(paths["wrapper_output"])) > 340
        assert " " in str(paths["export_root"]) and "приход" not in str(paths["export_root"])

        job = {
            "repo": str(ROOT),
            "export_root": str(paths["export_root"]),
            "declaration": str(paths["declaration"]),
            "document": "Document.ПеремещениеПроб",
            "capture_output": str(paths["capture_output"]),
            "verify_output": str(paths["verify_output"]),
            "changed_verify_output": str(paths["changed_verify_output"]),
            "wrapper_output": str(paths["wrapper_output"]),
            "changed_wrapper_output": str(paths["changed_wrapper_output"]),
            "missing_binary": str(paths["missing_binary"]),
            "argv_output": str(paths["argv_output"]),
            "junction_link": str(paths["junction_link"]),
            "source_file": str(paths["export_root"] / "Documents" / "ПеремещениеПроб" / "Ext" / "ObjectModule.bsl"),
        }
        _write(paths["job"], (json.dumps(job, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

        registry_before = _long_paths_enabled()
        sources_before = _tree_digest(paths["export_root"])
        environment = os.environ.copy()
        previous_pythonpath = environment.get("PYTHONPATH")
        environment["PYTHONPATH"] = str(paths["sitecustomize"]) + (";" + previous_pythonpath if previous_pythonpath else "")
        environment["WORKBENCH_TEST_DISABLE_LONG_PATH_AWARE"] = "1"

        completed = subprocess.run(
            [
                shutil.which("powershell.exe") or "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(DRIVER),
                str(paths["job"]),
            ],
            cwd=ROOT,
            env=environment,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        if os.environ.get("WORKBENCH_PS51_VERBOSE") == "1":
            print(completed.stdout)
        assert completed.returncode == 0, completed.stdout + completed.stderr
        assert "PS_LONG_PATH_OK passed=8" in completed.stdout
        assert completed.stdout.count(" PASS\n") >= 8
        assert _long_paths_enabled() == registry_before
        assert _tree_digest(paths["export_root"]) == sources_before
        assert _read(sentinel) == b"foreign temporary tree must survive\n"

        capture_report = json.loads(_read(paths["capture_output"]))
        verify_report = json.loads(_read(paths["verify_output"]))
        changed_report = json.loads(_read(paths["changed_verify_output"]))
        assert capture_report["status"] == "ok"
        assert capture_report["file_count"] == 11
        assert verify_report["status"] == "unchanged"
        assert verify_report["completeness_confirmed"] is True
        assert changed_report["status"] == "snapshot_changed"
        assert changed_report["completeness_confirmed"] is False
        assert capture_report["manifest"] == verify_report["current_manifest"]
        assert all(
            not row["path"].startswith("\\\\?\\") and ":" not in row["path"] for row in capture_report["manifest"]["files"]
        )

        review = paths["wrapper_output"] / "review.md"
        sidecar = Path(str(paths["wrapper_output"]) + ".exit-code.txt")
        run = json.loads(_read(paths["wrapper_output"] / "run.json"))
        assert _read(review)
        assert _read(sidecar).decode("utf-8").strip() == "2"
        assert run["preflight_status"] == "verified_against_operator_declaration"
        assert run["automatic_confirmations"] == 0
        assert run["whole_export_verified"] is False
        assert not _ext(paths["wrapper_output"] / "raw" / "initialize.stdio.json").exists()
        assert _read(paths["wrapper_output"] / "raw" / "live-stdio-error.json")
    finally:
        if junction_created:
            with contextlib.suppress(OSError):
                os.rmdir(_ext(paths["junction_link"]))
        shutil.rmtree(_ext(base), ignore_errors=True)
        shutil.rmtree(_ext(foreign), ignore_errors=True)
