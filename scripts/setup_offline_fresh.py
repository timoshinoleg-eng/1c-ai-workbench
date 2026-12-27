# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
# SPDX-License-Identifier: MIT
"""Fresh installed offline runtime, without PowerShell or policy changes.

This entry deliberately does not replace/repair a runtime. A failed transaction
retains pending evidence for explicit recovery. Use only a verified package,
approved host Python and a private, frozen local installation directory.
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import hashlib
import json
import os
import re
import stat
import struct
import subprocess
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path

# Isolated CPython excludes the script directory. Import only the sibling
# helper shipped in the same independently verified Workbench package.
sys.path.insert(0, str(Path(__file__).absolute().parent))
from export_safety import is_reparse, read_verified_file, safe_existing_path, safe_new_path

HEX = re.compile(r"[0-9a-f]{64}")
PIN = re.compile(r"[A-Za-z0-9_.-]+(?:\[[A-Za-z0-9_,.-]+\])?==[A-Za-z0-9.+!_-]+")
HASH = re.compile(r"--hash=sha256:[0-9a-f]{64}")
EXTRAS = {"wheelhouse-metadata.json", "THIRD_PARTY_PYTHON.json", "THIRD_PARTY_NOTICES.txt"}
RUNTIME = ".venv"
PENDING = ".setup-runtime.pending.json"
ACTIVE = ".setup-runtime-active.json"
LOCK = ".setup-runtime.lock"


def ordinary(path: Path, *, directory=False, absent=False) -> Path:
    """Reject ambiguous local names, static links and hardlinked files."""
    path = Path(path)
    if path.anchor and not path.is_absolute():
        raise ValueError("Drive-relative path prohibited")
    for part in path.parts[1:] if path.is_absolute() else path.parts:
        if (
            part in {".", ".."}
            or part.endswith((".", " "))
            or ":" in part
            or re.search(r"~[0-9]+(?:\.|$)", part)
            or re.match(r"(?i)^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", part)
            or any(ord(ch) < 32 for ch in part)
        ):
            raise ValueError("Unsafe local path component")
    path = path.absolute()
    if os.name == "nt":
        if not re.fullmatch(r"[A-Za-z]:\\", path.anchor):
            raise ValueError("Only ordinary drive paths are accepted")
        if ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) not in (2, 3, 5, 6):
            raise ValueError("Local drive required")
    checked = safe_new_path(path) if absent else safe_existing_path(path)
    try:
        info = checked.lstat()
    except FileNotFoundError:
        if absent:
            return path
        raise
    if absent:
        raise ValueError(f"Existing path must be retained: {path.name}")
    if is_reparse(info) or (directory and not stat.S_ISDIR(info.st_mode)):
        raise ValueError("Unsafe directory or link")
    if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise ValueError("Regular non-hardlinked file required")
    return path


def raw(path: Path) -> bytes:
    return read_verified_file(ordinary(path))


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def unique_json(data: bytes) -> dict:
    def pairs(items):
        obj = {}
        for key, value in items:
            if key in obj:
                raise ValueError("Duplicate JSON key")
            obj[key] = value
        return obj

    value = json.loads(data, object_pairs_hook=pairs)
    if not isinstance(value, dict):
        raise ValueError("JSON object required")
    return value


def validate_lock(data: bytes) -> None:
    """Accept only hash-pinned registry names; refuse URLs and pip directives."""
    current = None
    hashes = 0
    seen = set()
    for line in data.decode("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        continuation = line.endswith("\\")
        token = line[:-1].strip() if continuation else line
        if current is None:
            if not continuation or not PIN.fullmatch(token):
                raise ValueError("Only exact hash-locked requirements are supported")
            key = re.sub(r"[-_.]+", "-", token.split("==")[0].split("[")[0].lower())
            if key in seen:
                raise ValueError("Duplicate locked package")
            seen.add(key)
            current, hashes = key, 0
        else:
            if not HASH.fullmatch(token):
                raise ValueError("Unapproved lock option or hash")
            hashes += 1
            if not continuation:
                current = None
    if current is not None or not seen or not hashes:
        raise ValueError("Incomplete or empty lock")


def verify_payload(root: Path, indexer_pin: str) -> dict:
    ordinary(root, directory=True)
    if not HEX.fullmatch(indexer_pin):
        raise ValueError("Independent lower-case indexer SHA-256 required")
    lock = raw(root / "requirements-production.lock")
    validate_lock(lock)
    lock_sha = sha(lock)
    request_bytes = raw(root / "offline-payload-request.json")
    request = unique_json(request_bytes)
    generation = request.get("generation")
    if (
        type(request.get("schema_version")) is not int
        or request["schema_version"] != 1
        or request.get("kind") != "1c-workbench-offline-payload-request"
        or request.get("production_lock_sha256") != lock_sha
        or not isinstance(generation, str)
        or not HEX.fullmatch(generation)
    ):
        raise ValueError("Invalid installer payload request")
    gen = ordinary(root / "offline-payloads" / generation, directory=True)
    if {p.name for p in gen.iterdir()} != {"requirements-production.lock", "wheelhouse"}:
        raise ValueError("Unexpected generation entries")
    if raw(gen / "requirements-production.lock") != lock:
        raise ValueError("Generation lock mismatch")
    wheels = ordinary(gen / "wheelhouse", directory=True)
    manifest = raw(wheels / "SHA256SUMS.txt")
    if sha(manifest) != generation:
        raise ValueError("Generation manifest mismatch")
    names = set()
    folded = set()
    for line in manifest.decode("utf-8-sig").splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64})  ([A-Za-z0-9_.+-]+)", line)
        if not match:
            raise ValueError("Invalid wheelhouse manifest entry")
        digest, name = match.groups()
        if name.casefold() in folded or (name not in EXTRAS and not name.endswith(".whl")):
            raise ValueError("Unexpected or duplicate wheelhouse entry")
        names.add(name)
        folded.add(name.casefold())
        if sha(raw(wheels / name)) != digest.lower():
            raise ValueError("Wheelhouse checksum mismatch")
    if not names >= EXTRAS or {p.name for p in wheels.iterdir()} != names | {"SHA256SUMS.txt"}:
        raise ValueError("Wheelhouse file set mismatch")
    metadata = unique_json(raw(wheels / "wheelhouse-metadata.json"))
    count = len(names - EXTRAS)
    if (
        type(metadata.get("schema_version")) is not int
        or metadata["schema_version"] != 1
        or metadata.get("python_abi") != "cp311"
        or metadata.get("architecture") != "windows-x64"
        or not re.fullmatch(r"3\.11\.\d+", str(metadata.get("python", "")))
        or metadata.get("lock_file") != "requirements-production.lock"
        or metadata.get("lock_sha256") != lock_sha
        or type(metadata.get("wheel_count")) is not int
        or metadata["wheel_count"] != count
        or not count
    ):
        raise ValueError("Wheelhouse metadata mismatch")
    binary = root / "tools/code-index-mcp/target/release/bsl-indexer.exe"
    if sha(raw(binary)) != indexer_pin:
        raise ValueError("Indexer checksum mismatch")
    return {
        "generation": generation,
        "lock_sha256": lock_sha,
        "request_sha256": sha(request_bytes),
        "indexer_sha256": indexer_pin,
    }


def assert_fresh(root: Path) -> None:
    for name in (RUNTIME, PENDING, ACTIVE):
        ordinary(root / name, absent=True)
    if any(p.name.startswith((".venv-backup-", ".venv-failed-", ".setup-runtime-")) for p in root.iterdir()):
        raise ValueError("Existing runtime history; use explicit approved recovery/upgrade")


@contextmanager
def exclusive_lock(root: Path):
    """Interoperates with the existing FileShare.None setup lock on Windows."""
    if os.name != "nt":
        raise ValueError("Windows required")
    path = root / LOCK
    try:
        ordinary(path)
    except FileNotFoundError:
        ordinary(path, absent=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    create.restype = ctypes.c_void_p
    close = kernel.CloseHandle
    close.argtypes = [ctypes.c_void_p]
    close.restype = ctypes.c_int
    handle = create(str(path), 0xC0000000, 0, None, 4, 0x00200080, None)
    if handle == ctypes.c_void_p(-1).value or handle is None:
        raise OSError(ctypes.get_last_error(), "Setup lock unavailable")
    try:
        yield
    finally:
        close(handle)


def write_new(path: Path, obj: dict) -> None:
    ordinary(path, absent=True)
    with path.open("xb") as stream:
        stream.write(json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def command(argv, root: Path, *, capture=False):
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(("PIP_", "PYTHON"))}
    env["PIP_CONFIG_FILE"] = os.devnull
    return subprocess.run(
        [str(arg) for arg in argv], cwd=root, env=env, check=True, capture_output=capture, text=True, timeout=1800
    )


def local_tree(root: Path):
    ordinary(root, directory=True)
    for child in root.iterdir():
        # Do not follow a junction to determine its type.
        info = safe_existing_path(child).lstat()
        if stat.S_ISDIR(info.st_mode):
            local_tree(child)
        else:
            ordinary(child)


def setup(root: Path, pin: str) -> None:
    if (
        sys.platform != "win32"
        or sys.implementation.name != "cpython"
        or sys.version_info[:2] != (3, 11)
        or struct.calcsize("P") != 8
        or sys.prefix != sys.base_prefix
        or os.environ.get("VIRTUAL_ENV")
    ):
        raise ValueError("Approved 64-bit Windows CPython 3.11 outside any venv required")
    ordinary(root, directory=True)
    if root == Path(root.anchor):
        raise ValueError("Drive root prohibited")
    host = ordinary(Path(sys.executable))
    if host.is_relative_to(root):
        raise ValueError("Host interpreter must be outside Workbench root")
    with exclusive_lock(root):
        execute_fresh(root, pin, host)


def execute_fresh(root: Path, pin: str, host: Path) -> None:
    # Caller holds the exclusive setup lock.
    assert_fresh(root)
    identity = verify_payload(root, pin)
    binary = root / "tools/code-index-mcp/target/release/bsl-indexer.exe"
    if command([binary, "--version"], root, capture=True).stdout.strip() != "code-index 0.45.0":
        raise ValueError("Indexer version mismatch")
    if verify_payload(root, pin) != identity:
        raise ValueError("Installer payload changed")
    tid = uuid.uuid4().hex
    journal = f".setup-runtime-{tid}-committed.json"
    pending = root / PENDING
    runtime = root / RUNTIME
    write_new(
        pending,
        {
            "schema_version": 1,
            "transaction_id": tid,
            "started_utc": utc(),
            "runtime": str(runtime),
            "had_previous": False,
            "offline": True,
            "committed_journal": str(root / journal),
            "requested_generation": identity["generation"],
            "requested_lock_sha256": identity["lock_sha256"],
            "requested_wheelhouse_manifest_sha256": identity["generation"],
            "installed_root_lock_sha256": identity["lock_sha256"],
            "installer_request_sha256": identity["request_sha256"],
            "active_record": str(root / ACTIVE),
            "entry": "offline-fresh-python",
        },
    )
    pending_sha = sha(raw(pending))
    # On any subsequent error, retain partial files and pending marker.
    ordinary(runtime, absent=True)
    command([host, "-I", "-m", "venv", runtime], root)
    local_tree(runtime)
    python = ordinary(runtime / "Scripts/python.exe")
    if verify_payload(root, pin) != identity or sha(raw(pending)) != pending_sha:
        raise ValueError("Setup inputs changed before package installation")
    generation = root / "offline-payloads" / identity["generation"]
    command(
        [
            python,
            "-I",
            "-m",
            "pip",
            "--isolated",
            "install",
            "--disable-pip-version-check",
            "--require-hashes",
            "--no-index",
            "--only-binary=:all:",
            "--no-cache-dir",
            "--find-links",
            generation / "wheelhouse",
            "-r",
            generation / "requirements-production.lock",
        ],
        root,
    )
    command(
        [
            python,
            "-I",
            "-c",
            "import sys,struct; assert sys.platform=='win32' and sys.implementation.name=='cpython' and sys.version_info[:2]==(3,11) and struct.calcsize('P')==8; import fastmcp,pydantic,httpx,lxml; print('imports OK')",
        ],
        root,
    )
    local_tree(runtime)
    if verify_payload(root, pin) != identity or sha(raw(pending)) != pending_sha:
        raise ValueError("Installer payload or pending journal changed during setup")
    write_new(
        root / ACTIVE,
        {
            "schema_version": 1,
            "kind": "1c-workbench-active-runtime",
            "transaction_id": tid,
            "mode": "offline-versioned",
            "generation": identity["generation"],
            "lock_sha256": identity["lock_sha256"],
            "wheelhouse_manifest_sha256": identity["generation"],
            "installed_root_lock_sha256": identity["lock_sha256"],
            "installer_request_sha256": identity["request_sha256"],
            "committed_journal": journal,
            "verified_utc": utc(),
        },
    )
    ordinary(root / journal, absent=True)
    pending.rename(root / journal)
    print("PASS_OFFLINE_FRESH_SETUP (runtime verified; live query and OS isolation not asserted)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbench-root", required=True, type=Path)
    parser.add_argument("--indexer-sha256", required=True)
    args = parser.parse_args()
    try:
        # Validate original spelling before absolute normalization.
        root = ordinary(args.workbench_root, directory=True)
        setup(root, args.indexer_sha256.lower())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"BLOCKED: {exc}. Do not execute any pending runtime; inspect retained files.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
