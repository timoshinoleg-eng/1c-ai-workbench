"""Provider-free diagnostic of setup.ps1 against synthetic dependency upgrades.

Run the full probe ONLY on fresh GitHub-hosted Windows with CPython 3.11 x64.
The wheelhouse overlay is a model of Inno's [Files] copy semantics, NOT an
Inno install. All setup calls use the actual offline entrypoint, tiny generated
wheels, an isolated test Workbench root and a locally compiled benign EXE.
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

SETUP_SCRIPT = Path(__file__).resolve().parents[1] / "scripts/setup.ps1"
ORIGINAL = 'VALUE = "APPROVED_ORIGINAL"\n'
TAMPERED = 'VALUE = "DELIBERATELY_ALTERED_SYNTHETIC_MARKER"\n'
INTENTIONAL_FAILURE = 'raise RuntimeError("WB_UPGRADE_SYNTHETIC_IMPORT_FAIL")\n'
BRIDGE_MODULES = ("fastmcp", "pydantic", "httpx", "lxml")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_wheel(
    wheelhouse: Path, module: str, version: str, module_code: str
) -> Path:
    """Write a deterministic minimal pure-Python wheel, including RECORD."""
    dist_info = f"{module}-{version}.dist-info"
    contents = {
        f"{module}.py": module_code.encode("utf-8"),
        f"{dist_info}/METADATA": (
            f"Metadata-Version: 2.1\nName: {module.replace('_', '-')}\n"
            f"Version: {version}\n"
        ).encode("utf-8"),
        f"{dist_info}/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: workbench-synthetic-fixture\n"
            "Root-Is-Purelib: true\nTag: py3-none-any\n"
        ).encode("utf-8"),
    }
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for name, data in contents.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
        writer.writerow((name, f"sha256={digest}", len(data)))
    record_path = f"{dist_info}/RECORD"
    writer.writerow((record_path, "", ""))
    contents[record_path] = buf.getvalue().encode("utf-8")

    wheel = wheelhouse / f"{module}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "x", compression=zipfile.ZIP_STORED) as archive:
        for name, data in sorted(contents.items()):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    return wheel


def write_bundle(root: Path, stage: str) -> tuple[Path, Path]:
    """A/B have different exact locked sets; C is validly hashed but import-broken."""
    wheelhouse = root / "wheels"
    wheelhouse.mkdir(parents=True)
    packages = {
        name: ("1.0", 'VALUE = "SYNTHETIC_BRIDGE_STUB"\n') for name in BRIDGE_MODULES
    }
    packages["wbupgrade_marker"] = ("1.0", ORIGINAL)  # unchanged across versions
    changed_version = {"A": "1.0", "B": "2.0", "C": "3.0", "D": "4.0"}[stage]
    packages["wbupgrade_changed"] = (changed_version, f'VERSION = "{changed_version}"\n')
    if stage == "A":
        packages["wbupgrade_retired"] = ("1.0", 'VALUE = "RETIRED"\n')
    else:
        packages["wbupgrade_added"] = ("1.0", 'VALUE = "ADDED"\n')
    if stage == "C":
        packages["httpx"] = ("2.0", INTENTIONAL_FAILURE)
    if stage == "D":
        # Only the hosted generation probe sets this exact synthetic fixture
        # pathname; emulate concurrent selector/root-lock replacement at import.
        packages["httpx"] = ("3.0", (
            "import os\nfrom pathlib import Path\n"
            "Path(os.environ['WB_FIXTURE_MUTATION_PATH']).write_bytes(b'synthetic changed identity')\n"
        ))

    lock = root / "requirements-production.lock"
    requirements: list[str] = []
    for module, (version, code) in sorted(packages.items()):
        wheel = build_wheel(wheelhouse, module, version, code)
        requirements.append(
            f"{module.replace('_', '-')}=={version} --hash=sha256:{sha256(wheel.read_bytes())}"
        )
    lock.write_bytes(("\n".join(requirements) + "\n").encode("ascii"))

    metadata = {
        "schema_version": 1,
        "python_abi": "cp311",
        "architecture": "windows-x64",
        "python": "3.11.0",
        "lock_file": lock.name,
        "lock_sha256": sha256(lock.read_bytes()).upper(),
        "wheel_count": len(packages),
        "synthetic_test_fixture": True,
    }
    (wheelhouse / "wheelhouse-metadata.json").write_bytes(
        (json.dumps(metadata, sort_keys=True) + "\n").encode("ascii")
    )
    (wheelhouse / "THIRD_PARTY_PYTHON.json").write_bytes(
        b'{"synthetic_test_fixture":true,"packages":[]}\n'
    )
    (wheelhouse / "THIRD_PARTY_NOTICES.txt").write_bytes(b"Synthetic fixture only; not a product.\n")
    manifest = wheelhouse / "SHA256SUMS.txt"
    lines = [
        f"{sha256(path.read_bytes())}  {path.name}"
        for path in sorted(wheelhouse.iterdir())
    ]
    manifest.write_bytes(("\n".join(lines) + "\n").encode("ascii"))
    validate_bundle(lock, wheelhouse)
    return lock, wheelhouse


def validate_bundle(lock: Path, wheelhouse: Path) -> None:
    manifest = {
        line.split("  ", 1)[1]: line.split("  ", 1)[0]
        for line in (wheelhouse / "SHA256SUMS.txt").read_text(encoding="ascii").splitlines()
    }
    actual = {p.name: sha256(p.read_bytes()) for p in wheelhouse.iterdir() if p.name != "SHA256SUMS.txt"}
    assert manifest == actual, "fixture manifest does not match exact file bytes"
    metadata = json.loads((wheelhouse / "wheelhouse-metadata.json").read_bytes())
    assert metadata["lock_sha256"].lower() == sha256(lock.read_bytes())
    wheels = sorted(wheelhouse.glob("*.whl"))
    assert len(wheels) == metadata["wheel_count"]
    hashes = {
        line.split("--hash=sha256:", 1)[1] for line in lock.read_text(encoding="ascii").splitlines()
    }
    assert hashes == {sha256(w.read_bytes()) for w in wheels}
    for wheel in wheels:
        with zipfile.ZipFile(wheel) as archive:
            assert archive.testzip() is None
            names = set(archive.namelist())
            record = next(name for name in names if name.endswith(".dist-info/RECORD"))
            rows = list(csv.reader(io.StringIO(archive.read(record).decode("utf-8"))))
            assert {row[0] for row in rows} == names
            for name, digest, size in rows:
                if name == record:
                    assert digest == size == ""
                    continue
                data = archive.read(name)
                expected = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
                assert digest == "sha256=" + expected and size == str(len(data))


def fixture_self_check() -> None:
    """Portable file/manifest test only, no setup, pip, or native code execution."""
    with tempfile.TemporaryDirectory(prefix="wb-fixture-check-") as tmp:
        root = Path(tmp)
        for stage in ("A", "B", "C"):
            lock1, wh1 = write_bundle(root / f"{stage}1", stage)
            lock2, wh2 = write_bundle(root / f"{stage}2", stage)
            assert lock1.read_bytes() == lock2.read_bytes()
            assert {p.name: p.read_bytes() for p in wh1.iterdir()} == {
                p.name: p.read_bytes() for p in wh2.iterdir()
            }
        a = {p.name for p in (root / "A1/wheels").glob("*.whl")}
        b = {p.name for p in (root / "B1/wheels").glob("*.whl")}
        assert a - b == {"wbupgrade_retired-1.0-py3-none-any.whl", "wbupgrade_changed-1.0-py3-none-any.whl"}
        assert b - a == {"wbupgrade_added-1.0-py3-none-any.whl", "wbupgrade_changed-2.0-py3-none-any.whl"}
        print("UPGRADE_FIXTURE_SELF_CHECK_PASS (deterministic wheels, RECORD, lock, manifest)")


def checked_runner() -> Path:
    if (
        sys.platform != "win32"
        or os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or sys.implementation.name != "cpython"
        or sys.version_info[:2] != (3, 11)
        or struct.calcsize("P") != 8
    ):
        raise SystemExit("REFUSED: full probe requires fresh GitHub-hosted Windows CPython 3.11 x64")
    if not os.environ.get("RUNNER_TEMP"):
        raise SystemExit("REFUSED: RUNNER_TEMP not set")
    runner_temp = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    if not runner_temp.is_dir() or runner_temp == Path(runner_temp.anchor):
        raise SystemExit("REFUSED: invalid runner temporary directory")
    return runner_temp


def sterile_environment() -> dict[str, str]:
    # No user pip config, index URL, injected PYTHONPATH or user site settings.
    # The workflow parent is PowerShell 7; Windows PowerShell must discover
    # its own builtin modules rather than inherit the incompatible module path.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("PIP_", "PYTHON"))
        and k.upper() not in {"VIRTUAL_ENV", "CONDA_PREFIX", "PSMODULEPATH"}
    }
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    env.update(
        {
            "PIP_CONFIG_FILE": os.devnull,
            "PIP_NO_INDEX": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_NO_CACHE_DIR": "1",
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUTF8": "1",
        }
    )
    return env


def run_capture(args: list[str], *, env: dict[str, str], cwd: Path, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        env=env,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=timeout,
    )


def compile_stub(root: Path, powershell: str, env: dict[str, str]) -> tuple[Path, str]:
    # Own known fixture, same harmless Add-Type approach as the #49 sentinel test.
    source = root / "compile.ps1"
    source.write_text(
        """param([Parameter(Mandatory)][string]$OutputAssembly)
$ErrorActionPreference = "Stop"
Add-Type -Language CSharp -OutputType ConsoleApplication -OutputAssembly $OutputAssembly -TypeDefinition @'
using System;
public static class LocalWorkbenchTestIndexer {
    public static void Main() { Console.WriteLine("code-index 0.45.0"); }
}
'@
""",
        encoding="utf-8",
    )
    target = root / "tools/code-index-mcp/target/release/bsl-indexer.exe"
    target.parent.mkdir(parents=True)
    result = run_capture(
        [powershell, "-NoProfile", "-NonInteractive", "-File", str(source), "-OutputAssembly", str(target)],
        env=env,
        cwd=root,
    )
    if result.returncode or not target.is_file():
        raise RuntimeError(f"fixture compiler failed: {result.stdout}")
    return target, sha256(target.read_bytes())


def setup(root: Path, wheelhouse: Path, pin: str, powershell: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return run_capture(
        [
            powershell, "-NoProfile", "-NonInteractive", "-File", str(SETUP_SCRIPT),
            "-WorkbenchRoot", str(root), "-Offline", "-SkipBinaryDownload",
            "-IndexerSha256", pin, "-Wheelhouse", str(wheelhouse),
        ],
        cwd=root,
        env=env,
    )


def require_success(result: subprocess.CompletedProcess[str], stage: str) -> None:
    if result.returncode or "=== Setup complete ===" not in result.stdout:
        raise RuntimeError(f"{stage}: unexpected setup failure ({result.returncode})\n{result.stdout}")


RUNTIME_PROBE = """
import hashlib, importlib.util, json
from pathlib import Path
import wbupgrade_marker as marker
import wbupgrade_changed as changed
try:
    import httpx
    bridge = "ok"
except Exception as exc:
    bridge = type(exc).__name__
print(json.dumps({
    "marker_path": str(Path(marker.__file__).resolve()),
    "marker_value": marker.VALUE,
    "marker_sha256": hashlib.sha256(Path(marker.__file__).read_bytes()).hexdigest(),
    "changed": changed.VERSION,
    "retired": importlib.util.find_spec("wbupgrade_retired") is not None,
    "added": importlib.util.find_spec("wbupgrade_added") is not None,
    "bridge": bridge
}))
"""


def runtime(root: Path, env: dict[str, str]) -> dict[str, object]:
    # Existing product contract. If future version-directory selection changes the
    # runtime location, adapt this helper to read the new public selection contract.
    python = root / ".venv/Scripts/python.exe"
    if not python.is_file():
        raise RuntimeError("expected current .venv/Scripts/python.exe contract")
    result = run_capture([str(python), "-c", RUNTIME_PROBE], env=env, cwd=root)
    if result.returncode:
        raise RuntimeError(f"runtime probe failed: {result.stdout}")
    value = json.loads(result.stdout)
    marker = Path(value["marker_path"])
    if not marker.is_relative_to(root.resolve() / ".venv"):
        raise RuntimeError("marker escaped fixture .venv; refuse tamper")
    return value


def runtime_files(root: Path) -> dict[str, str]:
    runtime_dir = root / ".venv"
    return {str(path.relative_to(runtime_dir)): sha256(path.read_bytes()) for path in runtime_dir.rglob("*") if path.is_file()}


def transaction_guard_probes(
    root: Path, wheels: Path, pin: str, powershell: str, env: dict[str, str], top: Path
) -> None:
    """Actual setup entrypoint, with guard failures on private fixture paths only."""
    previous = runtime(root, env)
    backups = sorted(p.name for p in root.glob(".venv-backup-*"))
    pending = root / ".setup-runtime.pending.json"
    pending_contents = b'{"synthetic_interrupted_transaction":true}\n'
    pending.write_bytes(pending_contents)
    interrupted = setup(root, wheels, pin, powershell, env)
    assert interrupted.returncode != 0 and "unfinished or ambiguous runtime transaction" in interrupted.stdout.lower(), interrupted.stdout
    assert pending.read_bytes() == pending_contents
    assert runtime(root, env) == previous
    # Explicit fixture-only resolution; real setup must never do this itself.
    pending.rename(root / "fixture-pending-evidence.json")
    print("FIXED_INTERRUPTED_JOURNAL_REFUSAL_PASS")

    # Hold the same Windows FileShare.None lock in the test PowerShell process
    # while invoking the real entrypoint. No uncontrolled concurrent writes.
    lock_probe = top / "hold-setup-lock.ps1"
    lock_probe.write_text(
        """param([string]$SetupPath,[string]$Root,[string]$Wheels,[string]$Pin)
$ErrorActionPreference = "Stop"
$held = [IO.File]::Open((Join-Path $Root ".setup-runtime.lock"),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
try {
  $caught = $null
  try { & $SetupPath -WorkbenchRoot $Root -Wheelhouse $Wheels -Offline -SkipBinaryDownload -IndexerSha256 $Pin }
  catch { $caught = $_.Exception.Message }
  if ($null -eq $caught -or $caught -notlike "*Setup lock unavailable*") { throw "Expected setup lock refusal, got: $caught" }
  Write-Host "FIXED_EXCLUSIVE_LOCK_REFUSAL_PASS"
} finally { $held.Dispose() }
""",
        encoding="utf-8",
    )
    held = run_capture(
        [powershell, "-NoProfile", "-NonInteractive", "-File", str(lock_probe), "-SetupPath",
         str(SETUP_SCRIPT), "-Root", str(root), "-Wheels", str(wheels), "-Pin", pin],
        env=env, cwd=root,
    )
    assert held.returncode == 0 and "FIXED_EXCLUSIVE_LOCK_REFUSAL_PASS" in held.stdout, held.stdout
    print("FIXED_EXCLUSIVE_LOCK_REFUSAL_PASS")

    # The PATH may accidentally point at the existing runtime, even when
    # VIRTUAL_ENV is unset. Reject it without executing that interpreter.
    old_host = dict(env)
    old_host["PATH"] = str(root / ".venv/Scripts") + os.pathsep + env["PATH"]
    selection = setup(root, wheels, pin, powershell, old_host)
    assert selection.returncode != 0 and "host python must be outside workbenchroot" in selection.stdout.lower(), selection.stdout
    print("FIXED_EXISTING_VENV_HOST_REFUSAL_PASS")

    external = top / "unrelated-synthetic-data"
    external.mkdir()
    sentinel = external / "preserve.txt"
    sentinel.write_bytes(b"unrelated sentinel")
    hardlink = root / ".venv/fixture-hardlink.txt"
    os.link(sentinel, hardlink)
    try:
        linked = setup(root, wheels, pin, powershell, env)
        assert linked.returncode != 0 and "hard-linked writable" in linked.stdout.lower(), linked.stdout
        assert sentinel.read_bytes() == b"unrelated sentinel"
    finally:
        hardlink.unlink()  # unlink only the explicit synthetic fixture name
    print("FIXED_HARDLINK_REFUSAL_PASS")

    junction = root / ".venv/fixture-junction"
    link_probe = top / "make-synthetic-junction.ps1"
    link_probe.write_text(
        'param([string]$Link,[string]$Target)\n$ErrorActionPreference="Stop"\n'
        'New-Item -ItemType Junction -Path $Link -Target $Target | Out-Null\n',
        encoding="utf-8",
    )
    created = run_capture(
        [powershell, "-NoProfile", "-NonInteractive", "-File", str(link_probe), "-Link", str(junction), "-Target", str(external)],
        env=env, cwd=root,
    )
    assert created.returncode == 0, created.stdout
    try:
        linked = setup(root, wheels, pin, powershell, env)
        assert linked.returncode != 0 and "reparse points" in linked.stdout.lower(), linked.stdout
        assert sentinel.read_bytes() == b"unrelated sentinel"
    finally:
        os.rmdir(junction)  # remove only the junction itself, never traverse it
    assert sentinel.read_bytes() == b"unrelated sentinel"
    print("FIXED_JUNCTION_REFUSAL_PASS")
    assert not pending.exists()
    assert sorted(p.name for p in root.glob(".venv-backup-*")) == backups
    assert runtime(root, env) == previous


def full_probe(mode: str) -> None:
    temp_root = checked_runner()
    env = sterile_environment()
    powershell = shutil.which("powershell.exe", path=env["PATH"])
    if not powershell:
        raise SystemExit("REFUSED: Windows PowerShell not found")
    with tempfile.TemporaryDirectory(prefix="wb-upgrade-probe-", dir=temp_root) as tmp:
        top = Path(tmp)
        root = top / "workbench synthetic"
        root.mkdir()
        _, pin = compile_stub(root, powershell, env)
        lock_a, wheels_a = write_bundle(top / "A", "A")
        lock_b, wheels_b = write_bundle(top / "B", "B")
        lock_c, wheels_c = write_bundle(top / "C", "C")
        installed_wheels = root / "offline-wheelhouse"

        sentinels = {}
        for folder in ("generated", "logs", "reports"):
            path = root / folder / "preserve.txt"
            path.parent.mkdir()
            data = ("untouched " + folder).encode("ascii")
            path.write_bytes(data)
            sentinels[path] = data

        def check_sentinels() -> None:
            for path, data in sentinels.items():
                assert path.read_bytes() == data, f"user-like sentinel changed: {path.name}"

        shutil.copytree(wheels_a, installed_wheels)
        live_lock = root / "requirements-production.lock"
        shutil.copyfile(lock_a, live_lock)
        require_success(setup(root, installed_wheels, pin, powershell, env), "fresh synthetic A")
        initial = runtime(root, env)
        assert initial["marker_sha256"] == sha256(ORIGINAL.encode())
        assert initial["marker_value"] == "APPROVED_ORIGINAL"
        assert initial["retired"] and not initial["added"] and initial["changed"] == "1.0"
        assert initial["bridge"] == "ok"
        check_sentinels()
        print("FRESH_SYNTHETIC_A_PASS (actual offline setup; generated fixture, not product install)")

        marker_path = Path(str(initial["marker_path"]))
        marker_path.write_bytes(TAMPERED.encode())
        marker_relative = marker_path.relative_to(root.resolve() / ".venv")
        execution_sentinel = top / "old-runtime-executed.txt"
        if mode == "fixed":
            # Python sitecustomize runs at startup even with -I. This benign
            # marker would expose any accidental execution of the old venv.
            marker_path.with_name("sitecustomize.py").write_text(
                f"from pathlib import Path\nPath({str(execution_sentinel)!r}).write_text('executed')\n",
                encoding="utf-8",
            )
        require_success(setup(root, installed_wheels, pin, powershell, env), "same-lock rerun")
        same = runtime(root, env)
        check_sentinels()
        if mode == "baseline":
            assert same["marker_sha256"] == sha256(TAMPERED.encode()), same
            assert same["marker_value"] == "DELIBERATELY_ALTERED_SYNTHETIC_MARKER", same
            print("BASELINE_TAMPERED_VENV_REPRO (setup exit 0, changed module bytes survive)")
        else:
            assert same["marker_sha256"] == sha256(ORIGINAL.encode()), same
            assert not execution_sentinel.exists(), "old venv interpreter executed during setup"
            retained = list(root.glob(".venv-backup-*"))
            assert len(retained) == 1
            assert (retained[0] / marker_relative).read_bytes() == TAMPERED.encode()
            assert (retained[0] / marker_relative).with_name("sitecustomize.py").is_file()
            print("FIXED_TAMPERED_VENV_PASS (old runtime not executed; original bytes retained)")

        # Model Inno [Files] overlay, not actual installation. Exact B manifest
        # is deliberately preserved, while two unlisted old wheels remain.
        shutil.copytree(wheels_b, installed_wheels, dirs_exist_ok=True)
        shutil.copyfile(lock_b, live_lock)
        stale = {p.name for p in installed_wheels.iterdir()} - {p.name for p in wheels_b.iterdir()}
        assert stale == {"wbupgrade_retired-1.0-py3-none-any.whl", "wbupgrade_changed-1.0-py3-none-any.whl"}
        overlay = setup(root, installed_wheels, pin, powershell, env)
        assert overlay.returncode != 0, "overlay accepted despite stale wheel files"
        assert "manifest does not exactly" in overlay.stdout.lower(), overlay.stdout
        assert runtime(root, env) == same, "rejected overlay changed active runtime"
        check_sentinels()
        print("WHEELHOUSE_OVERLAY_REJECTION_PASS (modeled copy, actual setup exact-set check)")

        # Supply independently exact B wheelhouse. No in-place wheel deletion;
        # distinguish package-set correctness from the existing installer overlay.
        require_success(setup(root, wheels_b, pin, powershell, env), "exact B upgrade")
        b = runtime(root, env)
        assert b["added"] and b["changed"] == "2.0" and b["bridge"] == "ok", b
        check_sentinels()
        if mode == "baseline":
            assert b["retired"] and b["marker_sha256"] == sha256(TAMPERED.encode()), b
            print("BASELINE_CHANGED_LOCK_VENV_REPRO (setup exit 0, retired package and tamper survive)")
        else:
            assert not b["retired"] and b["marker_sha256"] == sha256(ORIGINAL.encode()), b
            print("FIXED_CHANGED_LOCK_VENV_PASS")
            transaction_guard_probes(root, wheels_b, pin, powershell, env, top)
            check_sentinels()

        # C has a fully matching manifest/lock but a deliberate package import
        # failure. Ensure the failed attempt cannot count as successful upgrade.
        # Current implementation mutates selected runtime in place. Future
        # transactional setup must leave previously verified B intact.
        old_runtime_files = runtime_files(root) if mode == "fixed" else {}
        shutil.copyfile(lock_c, live_lock)
        broken = setup(root, wheels_c, pin, powershell, env)
        assert broken.returncode != 0 and "Setup complete" not in broken.stdout, broken.stdout
        after = runtime(root, env)
        check_sentinels()
        if mode == "baseline":
            assert after["changed"] == "3.0" and after["bridge"] == "RuntimeError", after
            print("BASELINE_FAILED_UPGRADE_MUTATION_REPRO (validly hashed, import-broken fixture)")
        else:
            assert after == b, "failed upgrade mutated active B runtime"
            assert runtime_files(root) == old_runtime_files, "rollback did not preserve every previous runtime file byte"
            failed_candidates = list(root.glob(".venv-failed-*"))
            assert len(failed_candidates) == 1, failed_candidates
            assert (failed_candidates[0] / marker_relative).with_name("httpx.py").read_bytes() == INTENTIONAL_FAILURE.encode()
            assert not (root / ".setup-runtime.pending.json").exists()
            assert len(list(root.glob(".setup-runtime-*-committed.json"))) == 3
            assert len(list(root.glob(".setup-runtime-*-rolledback.json"))) == 1
            assert not execution_sentinel.exists(), "retained old runtime executed"
            print("FIXED_FAILED_UPGRADE_ROLLBACK_PASS (failed candidate retained)")

        print(f"WINDOWS_SETUP_UPGRADE_PROBE_PASS mode={mode}; no Inno, product, 1C or network-isolation attestation")


def main() -> None:
    if not __debug__:
        raise SystemExit("REFUSED: run without Python optimization; assertions are required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture-self-check", action="store_true")
    parser.add_argument("--mode", choices=("baseline", "fixed"), default="baseline")
    args = parser.parse_args()
    if args.fixture_self_check:
        fixture_self_check()
    else:
        full_probe(args.mode)


if __name__ == "__main__":
    main()
