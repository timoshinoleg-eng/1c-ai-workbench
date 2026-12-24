"""Hosted-Windows synthetic generation upgrade: real Inno or modeled staging.

No external packages, providers, 1C, actual user install, or network calls.
The real-Inno mode requires a preinstalled independently approved compiler.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from pathlib import Path, PurePosixPath

from windows_setup_upgrade_probe import (
    checked_runner, compile_stub, require_success, run_capture, runtime,
    runtime_files, sha256 as sha256_bytes, sterile_environment, write_bundle,
)

REPO = Path(__file__).resolve().parents[1]


def sha256(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def identity(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): sha256(p)
        for p in root.rglob("*")
        if p.is_file()
    }


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def request_for(lock: Path, wheels: Path) -> dict:
    return {
        "schema_version": 1,
        "kind": "1c-workbench-offline-payload-request",
        "generation": sha256(wheels / "SHA256SUMS.txt"),
        "production_lock_sha256": sha256(lock),
    }


def assert_generation(root: Path, request: dict, lock: Path, wheels: Path) -> Path:
    assert read_json(root / "offline-payload-request.json") == request
    payload = root / "offline-payloads" / request["generation"]
    assert {p.name for p in payload.iterdir()} == {"wheelhouse", "requirements-production.lock"}
    assert (payload / "requirements-production.lock").read_bytes() == lock.read_bytes()
    assert identity(payload / "wheelhouse") == identity(wheels)
    return payload


def assert_active(root: Path, request: dict) -> bytes:
    marker = root / ".setup-runtime-active.json"
    active = read_json(marker)
    assert active["mode"] == "offline-versioned"
    assert active["generation"] == request["generation"]
    assert active["wheelhouse_manifest_sha256"] == request["generation"]
    assert active["lock_sha256"] == request["production_lock_sha256"]
    assert active["installed_root_lock_sha256"] == request["production_lock_sha256"]
    assert active["installer_request_sha256"] == sha256(root / "offline-payload-request.json")
    assert (root / active["committed_journal"]).is_file()
    assert not (root / ".setup-runtime.pending.json").exists()
    return marker.read_bytes()


def stage_model(root: Path, lock: Path, wheels: Path, request: dict) -> None:
    """Only models the intended copy policy; does not attest Inno execution."""
    payload = root / "offline-payloads" / request["generation"]
    if not payload.exists():
        payload.mkdir(parents=True)
        shutil.copyfile(lock, payload / "requirements-production.lock")
        shutil.copytree(wheels, payload / "wheelhouse")
    shutil.copyfile(lock, root / "requirements-production.lock")
    (root / "offline-payload-request.json").write_text(json.dumps(request), encoding="ascii")


def archive_checkout(top: Path) -> Path:
    archive = top / "source.zip"
    source = top / "synthetic-source"
    subprocess.run(
        ["git", "-C", str(REPO), "archive", "--format=zip", "--output", str(archive), "HEAD"],
        check=True, timeout=90,
    )
    source.mkdir()
    with zipfile.ZipFile(archive) as z:
        for name in z.namelist():
            path = PurePosixPath(name)
            assert not path.is_absolute() and ".." not in path.parts and ":" not in name and "\\" not in name
        z.extractall(source)
    return source


def full_probe(mode: str, compiler: Path | None, compiler_sha: str | None) -> None:
    temp_root = checked_runner()
    env = sterile_environment()
    powershell = shutil.which("powershell.exe", path=env["PATH"])
    if not powershell:
        raise SystemExit("REFUSED: Windows PowerShell not found")
    if mode == "inno":
        if compiler is None or compiler_sha is None:
            raise SystemExit("REFUSED: real-Inno mode needs approved compiler + SHA-256")
        compiler = compiler.resolve(strict=True)
        if not compiler.is_file() or sha256(compiler) != compiler_sha.lower():
            raise SystemExit("REFUSED: compiler SHA mismatch")
    # The root is uniquely owned by this test. All binaries run below are
    # self-built from this checkout plus the caller-approved exact compiler.
    with tempfile.TemporaryDirectory(prefix="wb-generation-probe-", dir=temp_root) as tmp:
        top = Path(tmp).resolve(strict=True)
        root = top / "installed synthetic"
        source = archive_checkout(top) if mode == "inno" else root
        if mode == "model":
            root.mkdir()
        stub, pin = compile_stub(source, powershell, env)
        app_id = str(uuid.uuid4()).upper()  # never production or existing test AppId
        packages: dict[str, Path] = {}
        bundles = {stage: write_bundle(top / stage, stage) for stage in ("A", "B", "C", "D")}
        requests = {stage: request_for(*bundles[stage]) for stage in bundles}
        assert len({request["generation"] for request in requests.values()}) == 4

        def build(stage: str) -> Path:
            if stage in packages:
                return packages[stage]
            lock, wheels = bundles[stage]
            shutil.copyfile(lock, source / "requirements-production.lock")
            version = f"99.0.0.{'ABCD'.index(stage)+1}"
            output = top / f"installer-{stage}"
            result = run_capture(
                [
                    powershell, "-NoProfile", "-NonInteractive", "-File",
                    str(source / "scripts/19_build_windows_installer.ps1"),
                    "-WorkbenchRoot", str(source), "-InstallerAppId", app_id,
                    "-InnoCompiler", str(compiler), "-OfflineWheelhouse", str(wheels),
                    "-RequireOfflineWheelhouse", "-AppVersion", version,
                    "-OutputDir", str(output),
                ],
                env=env, cwd=source, timeout=360,
            )
            if result.returncode:
                raise RuntimeError(f"Inno build {stage} failed: {result.stdout}")
            installer = output / f"1c-ai-workbench-setup-{version}.exe"
            expected = installer.with_suffix(".exe.sha256").read_text(encoding="ascii").split()[0]
            assert sha256(installer) == expected
            packages[stage] = installer
            return installer

        def stage(stage_name: str, *, expect_failure: bool = False) -> None:
            lock, wheels = bundles[stage_name]
            if mode == "model":
                assert not expect_failure
                stage_model(root, lock, wheels, requests[stage_name])
                return
            installer = build(stage_name)
            result = run_capture(
                [
                    str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                    "/SP-", "/NOCLOSEAPPLICATIONS", "/NORESTARTAPPLICATIONS",
                    f"/DIR={root}", f"/LOG={top / ('install-' + stage_name + '.log')}", "/TASKS=",
                ],
                env=env, cwd=top, timeout=240,
            )
            if expect_failure:
                assert result.returncode != 0, f"Installer reused generation with wrong identity: {result.stdout}"
            else:
                if result.returncode:
                    raise RuntimeError(f"Install {stage_name} failed: {result.stdout}")
                assert sha256(root / "tools/code-index-mcp/target/release/bsl-indexer.exe") == pin
                assert sha256(root / "scripts/setup.ps1") == sha256(source / "scripts/setup.ps1")

        def setup_default() -> subprocess.CompletedProcess[str]:
            script = root / "scripts/setup.ps1" if mode == "inno" else REPO / "scripts/setup.ps1"
            return run_capture(
                [
                    powershell, "-NoProfile", "-NonInteractive", "-File", str(script),
                    "-WorkbenchRoot", str(root), "-Offline", "-SkipBinaryDownload", "-IndexerSha256", pin,
                ],
                env=env, cwd=root, timeout=300,
            )

        def launcher_selection(expect_match: bool) -> None:
            # The actual launcher function declarations, not an interactive
            # menu. Static tests pin invocation before normal menu actions.
            launcher = root / "START_HERE.ps1" if mode == "inno" else REPO / "START_HERE.ps1"
            guard_probe = top / "launcher-selection-probe.ps1"
            if not guard_probe.exists():
                guard_probe.write_text(
                    r"""param([string]$Launcher,[string]$WorkbenchRoot,[string]$Expected)
$ErrorActionPreference = 'Stop'
. (Join-Path (Split-Path -Parent $Launcher) 'scripts\local_path_safety.ps1')
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Launcher,[ref]$tokens,[ref]$errors)
if ($errors.Count -ne 0) { throw 'Launcher parser error' }
foreach ($decl in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $false)) {
  . ([scriptblock]::Create($decl.Extent.Text))
}
$caught = $null
try { Assert-LauncherActiveSelection } catch { $caught = $_.Exception.Message }
if ($Expected -eq 'yes') {
  if ($null -ne $caught) { throw "Expected matching activation: $caught" }
} elseif ($null -eq $caught -or $caught -notlike '*active runtime do not match*') {
  throw "Expected mismatched activation refusal, got: $caught"
}
Write-Host 'LAUNCHER_SELECTION_CHECK_PASS'
""",
                    encoding="utf-8",
                )
            result = run_capture(
                [powershell, "-NoProfile", "-NonInteractive", "-File", str(guard_probe),
                 "-Launcher", str(launcher), "-WorkbenchRoot", str(root),
                 "-Expected", "yes" if expect_match else "no"],
                env=env, cwd=root,
            )
            assert result.returncode == 0 and "LAUNCHER_SELECTION_CHECK_PASS" in result.stdout, result.stdout

        installed = False
        try:
            stage("A")
            installed = True
            payload_a = assert_generation(root, requests["A"], *bundles["A"])
            a_bytes = identity(payload_a)
            require_success(setup_default(), "generation A")
            previous_active = assert_active(root, requests["A"])
            launcher_selection(True)
            state = runtime(root, env)
            assert state["changed"] == "1.0" and state["retired"] and not state["added"]
            sentinel = root / "generated" / "preserve-generation.txt"
            sentinel.parent.mkdir(exist_ok=True)
            sentinel.write_bytes(b"preserve me")
            print("GENERATION_A_COMMITTED_PASS")

            stage("B")
            launcher_selection(False)
            assert (root / ".setup-runtime-active.json").read_bytes() == previous_active
            assert identity(payload_a) == a_bytes
            payload_b = assert_generation(root, requests["B"], *bundles["B"])
            b_bytes = identity(payload_b)
            require_success(setup_default(), "generation B")
            active_b = assert_active(root, requests["B"])
            launcher_selection(True)
            state_b = runtime(root, env)
            files_b = runtime_files(root)
            assert state_b["changed"] == "2.0" and not state_b["retired"] and state_b["added"]
            assert sentinel.read_bytes() == b"preserve me"
            print("GENERATION_CHANGED_A_B_PASS (separate exact wheel sets and old bytes retained)")

            # An existing same-generation wheel is never silently overwritten.
            marker = payload_b / "wheelhouse/wbupgrade_marker-1.0-py3-none-any.whl"
            original = marker.read_bytes()
            marker.write_bytes(b"synthetic damaged wheel")
            stage("B")
            assert marker.read_bytes() == b"synthetic damaged wheel"
            rejected = setup_default()
            assert rejected.returncode != 0 and "checksum mismatch" in rejected.stdout.lower(), rejected.stdout
            assert (root / ".setup-runtime-active.json").read_bytes() == active_b
            assert runtime_files(root) == files_b
            marker.write_bytes(original)  # explicit synthetic fixture correction
            assert identity(payload_b) == b_bytes
            print("GENERATION_SAME_ID_NO_OVERWRITE_PASS")

            if mode == "inno":
                manifest = payload_b / "wheelhouse/SHA256SUMS.txt"
                original = manifest.read_bytes()
                manifest.write_bytes(original + b"synthetic corruption")
                stage("B", expect_failure=True)
                assert manifest.read_bytes() == original + b"synthetic corruption"
                assert (root / ".setup-runtime-active.json").read_bytes() == active_b
                manifest.write_bytes(original)
                print("INNO_EXISTING_GENERATION_IDENTITY_REFUSAL_PASS")

            stage("C")
            payload_c = assert_generation(root, requests["C"], *bundles["C"])
            c_bytes = identity(payload_c)
            rejected = setup_default()
            assert rejected.returncode != 0 and "Setup complete" not in rejected.stdout, rejected.stdout
            assert runtime_files(root) == files_b
            assert runtime(root, env) == state_b
            assert (root / ".setup-runtime-active.json").read_bytes() == active_b
            assert identity(payload_a) == a_bytes and identity(payload_b) == b_bytes and identity(payload_c) == c_bytes
            assert sentinel.read_bytes() == b"preserve me"
            assert not (root / ".setup-runtime.pending.json").exists()
            launcher_selection(False)
            print("GENERATION_FAILED_C_PRESERVES_B_PASS (launcher refuses stale active runtime)")

            pending = root / "offline-payload-request.json"
            correct_request = pending.read_bytes()
            invalid = {**requests["C"], "generation": "..\\escape"}
            pending.write_text(json.dumps(invalid), encoding="ascii")
            rejected = setup_default()
            assert rejected.returncode != 0 and "invalid offline payload generation" in rejected.stdout.lower(), rejected.stdout
            assert runtime_files(root) == files_b
            assert (root / ".setup-runtime-active.json").read_bytes() == active_b
            pending.write_bytes(correct_request)
            print("GENERATION_INVALID_SELECTOR_REFUSAL_PASS")

            # D's exact, valid fixture wheel intentionally modifies the root
            # lock or installer request during fresh runtime imports. The
            # generation-local lock stays unchanged; both cases must rollback.
            stage("D")
            payload_d = assert_generation(root, requests["D"], *bundles["D"])
            d_bytes = identity(payload_d)
            for target in (root / "requirements-production.lock", pending):
                initial_bytes = target.read_bytes()
                env["WB_FIXTURE_MUTATION_PATH"] = str(target)
                try:
                    rejected = setup_default()
                finally:
                    env.pop("WB_FIXTURE_MUTATION_PATH", None)
                assert rejected.returncode != 0 and "root lock or offline payload request changed" in rejected.stdout.lower(), rejected.stdout
                assert target.read_bytes() == b"synthetic changed identity"
                assert (root / ".setup-runtime-active.json").read_bytes() == active_b
                assert runtime_files(root) == files_b
                assert not (root / ".setup-runtime.pending.json").exists()
                assert identity(payload_d) == d_bytes
                target.write_bytes(initial_bytes)  # fixture-only explicit restore
            launcher_selection(False)
            print("GENERATION_D_CHANGED_ROOT_OR_SELECTOR_ROLLBACK_PASS")
            print(f"WINDOWS_WHEELHOUSE_GENERATION_PROBE_PASS mode={mode}; no real product/1C or disconnected-network attestation")
        finally:
            # Only uninstall our random AppId installed within this private
            # fixture root. Never run an unknown pre-existing uninstaller.
            if mode == "inno" and installed:
                uninstaller = root / "unins000.exe"
                if uninstaller.is_file():
                    result = run_capture(
                        [str(uninstaller), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                        env=env, cwd=top, timeout=180,
                    )
                    if result.returncode:
                        raise RuntimeError(f"Fixture uninstall failed: {result.stdout}")


def main() -> None:
    if not __debug__:
        raise SystemExit("REFUSED: assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("model", "inno"), default="model")
    parser.add_argument("--inno-compiler", type=Path)
    parser.add_argument("--inno-sha256")
    args = parser.parse_args()
    full_probe(args.mode, args.inno_compiler, args.inno_sha256)


if __name__ == "__main__":
    main()
