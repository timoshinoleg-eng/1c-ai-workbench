"""Windows subprocess scenarios for tests/test_export_long_paths.py.

The worker clears only the current process's undocumented long-path opt-in bit
in the PEB (offset 3, bit 0x80).  That models a process whose cached
LongPathsEnabled answer is zero without changing the registry or any other
process.  Registry state is reported by the parent test separately.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes
import hashlib
import importlib.util
import io
import json
import sys
import traceback
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load(name: str, relative: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _clear_long_path_aware_flag() -> dict[str, Any]:
    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    ntdll.RtlGetCurrentPeb.restype = ctypes.c_void_p
    peb = ntdll.RtlGetCurrentPeb()
    flag = ctypes.c_ubyte.from_address(peb + 3)
    before = int(flag.value)
    flag.value &= ~0x80
    query = getattr(ntdll, "RtlAreLongPathsEnabled", None)
    if query is None:
        return {"supported": False, "reason": "RtlAreLongPathsEnabled is unavailable"}
    query.restype = ctypes.c_ubyte
    return {
        "supported": True,
        "peb_bitfield_before": before,
        "peb_bitfield_after": int(flag.value),
        "long_path_enabled_after": bool(query()),
    }


def _run_main(function: Any, argv: list[str]) -> dict[str, Any]:
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = function(argv)
    except Exception:
        return {
            "returncode": None,
            "stdout": out.getvalue(),
            "stderr": err.getvalue(),
            "exception": traceback.format_exc(),
        }
    return {"returncode": code, "stdout": out.getvalue(), "stderr": err.getvalue()}


def _write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _preflight_scenario(job: dict[str, Any], modules: dict[str, Any]) -> dict[str, Any]:
    preflight = modules["preflight"]
    root = Path(job["root"])
    declaration = Path(job["declaration"])
    ordinary = preflight.capture(root, declaration)
    extended = preflight.capture(Path("\\\\?\\" + str(root)), declaration)
    baseline = Path(job["baseline"])
    _write_json(baseline, extended)
    verified = preflight.verify(root, baseline)
    result: dict[str, Any] = {
        "ordinary": ordinary,
        "extended": extended,
        "verified": verified,
    }
    if "cli_capture" in job:
        capture_output = Path(job["cli_capture"])
        verify_output = Path(job["cli_verify"])
        safety = modules["safety"]
        captured = _run_main(
            preflight.main,
            [
                "capture",
                "--export-root",
                str(root),
                "--declaration",
                str(declaration),
                "--output",
                str(capture_output),
            ],
        )
        result["cli_capture"] = captured
        if captured["returncode"] == 0:
            safe_capture = safety.safe_existing_path(capture_output)
            before = safety.read_verified_file(safe_capture)
            repeated = _run_main(
                preflight.main,
                [
                    "capture",
                    "--export-root",
                    str(root),
                    "--declaration",
                    str(declaration),
                    "--output",
                    str(capture_output),
                ],
            )
            result["cli_capture_repeated"] = repeated
            try:
                result["cli_capture_preserved"] = (
                    safety.read_verified_file(safety.safe_existing_path(capture_output)) == before
                )
            except (OSError, safety.UnsafeExportPath):
                result["cli_capture_preserved"] = False
        verified_cli = _run_main(
            preflight.main,
            [
                "verify",
                "--export-root",
                str(root),
                "--baseline",
                str(baseline),
                "--output",
                str(verify_output),
            ],
        )
        result["cli_verify"] = verified_cli
        if verified_cli["returncode"] == 0:
            safe_verify = safety.safe_existing_path(verify_output)
            result["cli_verify_report"] = json.loads(safety.read_verified_file(safe_verify).decode("utf-8"))
    return result


def _quote_scenario(job: dict[str, Any], modules: dict[str, Any]) -> dict[str, Any]:
    preflight = modules["preflight"]
    links = modules["links"]
    root = Path(job["root"])
    relative = job["relative"]
    work = Path(job["work"])
    extended = preflight.capture(Path("\\\\?\\" + str(root)), Path(job["declaration"]))
    rows = extended["manifest"]["files"]
    row = next(item for item in rows if item["path"] == relative)
    baseline = work / "quote-baseline.json"
    manifest = work / "quote-manifest.json"
    findings = work / "quote-findings.json"
    _write_json(baseline, extended)
    _write_json(
        manifest,
        {
            "schema": "1c-document-passport-citation-files",
            "schema_version": 1,
            "snapshot_id": "long-path-synthetic",
            "files": {relative: row["sha256"]},
        },
    )
    _write_json(
        findings,
        {
            "schema": "1c-document-passport-findings",
            "schema_version": 1,
            "provenance": "operator-reviewed-findings",
            "snapshot": {"id": "long-path-synthetic"},
            "findings": [
                {
                    "id": "deep-1",
                    "path": relative,
                    "line_start": 1,
                    "line_end": 1,
                    "quote": job["quote"],
                }
            ],
        },
    )
    report = links.check_links(findings, root, manifest, preflight_path=baseline)
    return {
        "row": report["results"][0],
        "evidence_binding": report["evidence_binding"],
        "manifest_digest": report["evidence_binding"]["manifest_sha256"],
    }


def _mirror_scenario(job: dict[str, Any], modules: dict[str, Any]) -> dict[str, Any]:
    preflight = modules["preflight"]
    safety = modules["safety"]
    root = Path(job["root"])
    mirror = Path(job["mirror"])
    extended = preflight.capture(Path("\\\\?\\" + str(root)), Path(job["declaration"]))
    rows = extended["manifest"]["files"]
    safety.copy_verified_snapshot(root, mirror, rows)
    safe_mirror = safety.safe_existing_path(mirror)
    matched: list[str] = []
    for row in rows:
        parts = row["path"].split("/")
        mirrored = safety.safe_existing_path(safe_mirror.joinpath(*parts))
        data = safety.read_verified_file(mirrored)
        if hashlib.sha256(data).hexdigest() == row["sha256"] and len(data) == row["size"]:
            matched.append(row["path"])
    preserved = safety.read_verified_file(safety.safe_existing_path(safe_mirror / "Configuration.xml"))
    try:
        safety.copy_verified_snapshot(root, mirror, rows)
    except safety.UnsafeExportPath as exc:
        reused_error = str(exc)
    else:
        reused_error = None
    return {
        "matched": matched,
        "all_matched": len(matched) == len(rows),
        "reused_refused": reused_error is not None,
        "reused_error": reused_error,
        "reused_preserved": (
            safety.read_verified_file(safety.safe_existing_path(safe_mirror / "Configuration.xml")) == preserved
        ),
    }


def _deep_file_scenario(job: dict[str, Any], modules: dict[str, Any]) -> dict[str, Any]:
    safety = modules["safety"]
    deep = Path(job["deep"])
    safe = safety.safe_existing_path(deep)
    data = safety.read_verified_file(safe)
    return {
        "safe_path": str(safe),
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
    }


def _unavailable_scenario(job: dict[str, Any], modules: dict[str, Any]) -> dict[str, Any]:
    preflight = modules["preflight"]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        ctypes.wintypes.LPCWSTR,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.LPVOID,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = ctypes.wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
    deep = Path(job["deep"])
    handle = kernel32.CreateFileW(
        "\\\\?\\" + str(deep),
        0x80000000,  # GENERIC_READ
        0,  # no sharing: any reader gets a sharing violation
        None,
        3,  # OPEN_EXISTING
        0x80,  # FILE_ATTRIBUTE_NORMAL
        None,
    )
    invalid = ctypes.c_void_p(-1).value
    if handle == invalid:
        return {"locked": False, "winerror": ctypes.get_last_error()}
    try:
        report = preflight.capture(Path(job["root"]), Path(job["declaration"]))
    finally:
        kernel32.CloseHandle(handle)
    return {"locked": True, "report": report}


def _capture_scenario(job: dict[str, Any], modules: dict[str, Any]) -> dict[str, Any]:
    report = modules["preflight"].capture(Path(job["root"]), Path(job["declaration"]))
    return {"report": report}


def _collector_scenario(job: dict[str, Any], modules: dict[str, Any]) -> dict[str, Any]:
    return _run_main(modules["collector"].main, job["argv"])


def _finalizer_scenario(job: dict[str, Any], modules: dict[str, Any]) -> dict[str, Any]:
    first = _run_main(modules["finalizer"].main, job["argv"])
    result: dict[str, Any] = {"first": first}
    if first["returncode"] == 0 and job.get("repeat"):
        result["second"] = _run_main(modules["finalizer"].main, job["argv"])
    return result


SCENARIOS = {
    "preflight": _preflight_scenario,
    "quote": _quote_scenario,
    "mirror": _mirror_scenario,
    "deep_file": _deep_file_scenario,
    "unavailable": _unavailable_scenario,
    "capture": _capture_scenario,
    "collector": _collector_scenario,
    "finalizer": _finalizer_scenario,
}


def main() -> int:
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    modules = {
        "safety": _load("long_path_safety", "scripts/export_safety.py"),
        "preflight": _load("long_path_preflight", "scripts/35_export_preflight.py"),
        "links": _load("long_path_links", "scripts/31_check_passport_links.py"),
        "collector": _load("long_path_collector", "scripts/33_collect_passport_review.py"),
        "finalizer": _load("long_path_finalizer", "scripts/35_finalize_operator_passport.py"),
    }
    state = _clear_long_path_aware_flag()
    if not state["supported"]:
        print(json.dumps(state, ensure_ascii=False))
        return 0
    try:
        detail = SCENARIOS[job["scenario"]](job, modules)
    except Exception:
        detail = {"exception": traceback.format_exc()}
    print(json.dumps({**state, **detail}, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
