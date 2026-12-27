# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Stage and verify public, test-only Windows acceptance inputs.

No dependencies beyond the standard library; installed-version query requires
Windows and the installed CPython 3.11 environment. A successful query does not
prove that the VM was disconnected, or that a real 1C export was tested.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

SOURCE_FIXTURE = "tests/fixtures/passport-demo-dump"
SOURCE_HARNESS = "tests/windows_acceptance_handoff.py"
INSTALLED_SCRIPTS = (
    "scripts/setup.ps1",
    "scripts/local_path_safety.ps1",
    "scripts/29_render_document_passport.py",
    "scripts/30_import_passport_draft.py",
    "scripts/31_check_passport_links.py",
    "scripts/32_profile_to_module_map.py",
    "scripts/33_collect_passport_review.py",
    "scripts/34_collect_passport_review.ps1",
    "scripts/35_export_preflight.py",
    "scripts/35_finalize_operator_passport.py",
    "scripts/export_safety.py",
    "scripts/passport_procedure_identity.py",
    "scripts/register_declaration_evidence.py",
    "START_HERE.md",
    "prototypes/workbench-desktop/decision-core.js",
    "prototypes/workbench-desktop/review-core.js",
    "prototypes/workbench-desktop/review.js",
    "prototypes/workbench-desktop/review.html",
)
PACKAGE_NAMES = (
    "1c-ai-workbench-setup-0.9.0.1.exe",
    "1c-ai-workbench-setup-0.9.0.2.exe",
)
RELEASE_EVIDENCE = (
    "THIRD_PARTY_RUST.json",
    "THIRD_PARTY_RUST.txt",
    "RELEASE_SBOM.cdx.json",
    "RELEASE_SBOM.cdx.json.sha256",
)
OBJECT = "Document.ПеремещениеПроб"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def file_identity(path: Path) -> dict[str, str]:
    data = path.read_bytes()
    # Git blob SHA-1 is a source locator, not the integrity security digest.
    git_blob = hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()
    return {"sha256": hashlib.sha256(data).hexdigest(), "git_blob": git_blob}


def check_identity(path: Path, expected: dict[str, str]) -> None:
    if not path.is_file() or path.is_symlink() or file_identity(path) != expected:
        raise ValueError(f"Content identity mismatch: {path}")


def check_installed_scripts(root: Path, manifest: dict) -> None:
    if set(manifest) != set(INSTALLED_SCRIPTS):
        raise ValueError("Incomplete or unexpected installed script manifest")
    for rel in INSTALLED_SCRIPTS:
        check_identity(root / rel, manifest[rel])


def check_fixture(root: Path, manifest: dict) -> None:
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    if not manifest or "Configuration.xml" not in manifest or actual != set(manifest):
        raise ValueError("Fixture file set mismatch")
    for rel in actual:
        check_identity(root / rel, manifest[rel])


def check_release_evidence(root: Path, manifest: object) -> None:
    if not isinstance(manifest, dict) or set(manifest) != set(RELEASE_EVIDENCE):
        raise ValueError("Incomplete or unexpected release evidence manifest")
    for name in RELEASE_EVIDENCE:
        path = root / name
        if not path.is_file() or sha256(path) != manifest[name]:
            raise ValueError(f"Release evidence mismatch: {name}")


def git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(repo), *args])


def source_identity(repo: Path, rel: str) -> dict[str, str]:
    identity = file_identity(repo / rel)
    blob = git(repo, "rev-parse", f"HEAD:{rel}").decode("ascii").strip()
    if identity["git_blob"] != blob:
        raise ValueError(f"Checkout bytes differ from Git source blob: {rel}")
    return identity


def stage(repo: Path, handoff: Path) -> None:
    evidence_path = handoff / "installer-evidence.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8-sig"))
    checkout = git(repo, "rev-parse", "HEAD").decode("ascii").strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").decode("ascii").strip()
    if (checkout, tree) != (evidence["tested_checkout"], evidence["tested_tree"]):
        raise ValueError("Stage source checkout/tree differs from installer evidence")
    if "acceptance" in evidence:
        raise ValueError("Acceptance inputs already staged")
    dest = handoff / "acceptance"
    dest.mkdir()
    manifest = {}
    files = git(repo, "ls-tree", "-r", "--name-only", "-z", "HEAD", "--", SOURCE_FIXTURE).decode("utf-8")
    for rel in filter(None, files.split("\0")):
        short = rel.removeprefix(SOURCE_FIXTURE + "/")
        identity = source_identity(repo, rel)
        target = dest / "fixture" / short
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(repo / rel, target)
        check_identity(target, identity)
        manifest[short] = identity
    check_fixture(dest / "fixture", manifest)
    identity = source_identity(repo, SOURCE_HARNESS)
    shutil.copyfile(repo / SOURCE_HARNESS, dest / Path(SOURCE_HARNESS).name)
    check_identity(dest / Path(SOURCE_HARNESS).name, identity)
    evidence["acceptance"] = {
        "source_fixture": SOURCE_FIXTURE,
        "source_harness": SOURCE_HARNESS,
        "harness": identity,
        "fixture": manifest,
        "installed_scripts": {rel: source_identity(repo, rel) for rel in INSTALLED_SCRIPTS},
    }
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def verify(handoff: Path, head: str, tree: str, run_id: str) -> dict:
    evidence = json.loads((handoff / "installer-evidence.json").read_text(encoding="utf-8-sig"))
    if (
        evidence["schema_version"] != 1
        or evidence["purpose"] != "unsigned-test-only-not-production"
        or evidence["intended_head"] != head
        or evidence["tested_tree"] != tree
        or str(evidence["run_id"]) != run_id
        or evidence["python_abi"] != "cp311"
        or evidence["architecture"] != "windows-x64"
        or evidence["runner_install_upgrade_uninstall_pass"] is not True
        or evidence["independent_disconnected_install"] != "NOT_RUN"
        or evidence["real_1c"] != "NOT_RUN"
    ):
        raise ValueError("Unexpected installer evidence")
    packages = {package["name"]: package["sha256"] for package in evidence["packages"]}
    if len(evidence["packages"]) != 2 or set(packages) != set(PACKAGE_NAMES):
        raise ValueError("Unexpected installer package set")
    for filename, digest in packages.items():
        if sha256(handoff / filename) != digest:
            raise ValueError(f"Installer digest mismatch: {filename}")
    if sha256(handoff / "wheelhouse-SHA256SUMS.txt") != evidence["wheelhouse_manifest_sha256"]:
        raise ValueError("Wheelhouse manifest digest mismatch")
    metadata_path = handoff / "wheelhouse-metadata.json"
    metadata_lines = [
        line.split("  ", 1)[0]
        for line in (handoff / "wheelhouse-SHA256SUMS.txt").read_text(encoding="ascii").splitlines()
        if line.endswith("  wheelhouse-metadata.json")
    ]
    if metadata_lines != [sha256(metadata_path)]:
        raise ValueError("Transferred wheelhouse metadata is not bound by the verified manifest")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8-sig"))
    if (
        metadata["python_abi"] != "cp311"
        or metadata["architecture"] != "windows-x64"
        or metadata["lock_sha256"] != evidence["production_lock_sha256"]
    ):
        raise ValueError("Wheelhouse metadata mismatch")
    section = evidence["acceptance"]
    if (section["source_fixture"], section["source_harness"]) != (SOURCE_FIXTURE, SOURCE_HARNESS):
        raise ValueError("Unexpected acceptance input source")
    check_identity(handoff / "acceptance" / Path(SOURCE_HARNESS).name, section["harness"])
    check_fixture(handoff / "acceptance" / "fixture", section["fixture"])
    if "release_evidence" in evidence:
        check_release_evidence(handoff / "release-evidence", evidence["release_evidence"])
    return evidence


def verify_installed_wheelhouse_generation(installed: Path, evidence: dict) -> None:
    if (installed / ".setup-runtime.pending.json").exists():
        raise ValueError("Unfinished runtime transaction")
    request = json.loads((installed / "offline-payload-request.json").read_text(encoding="utf-8-sig"))
    active = json.loads((installed / ".setup-runtime-active.json").read_text(encoding="utf-8-sig"))
    generation = evidence["wheelhouse_manifest_sha256"].lower()
    lock_sha = evidence["production_lock_sha256"].lower()
    if not re.fullmatch(r"[0-9a-f]{64}", generation):
        raise ValueError("Invalid expected generation digest")
    if (
        request.get("schema_version") != 1
        or request.get("kind") != "1c-workbench-offline-payload-request"
        or request.get("generation") != generation
        or request.get("production_lock_sha256") != lock_sha
        or active.get("schema_version") != 1
        or active.get("kind") != "1c-workbench-active-runtime"
        or active.get("mode") != "offline-versioned"
        or active.get("generation") != generation
        or active.get("lock_sha256") != lock_sha
        or active.get("installed_root_lock_sha256") != lock_sha
        or active.get("installer_request_sha256") != sha256(installed / "offline-payload-request.json")
        or active.get("wheelhouse_manifest_sha256") != generation
    ):
        raise ValueError("Installed pending/active offline generation does not match acceptance evidence")
    payload = installed / "offline-payloads" / generation
    if sha256(payload / "wheelhouse/SHA256SUMS.txt") != generation:
        raise ValueError("Installed wheelhouse manifest mismatch")
    if sha256(payload / "requirements-production.lock") != lock_sha:
        raise ValueError("Installed generation lock mismatch")
    if sha256(installed / "requirements-production.lock") != lock_sha:
        raise ValueError("Installed production lock mismatch")


def query(handoff: Path, installed: Path, output: Path, evidence: dict) -> None:
    if sys.platform != "win32":
        raise ValueError("Installed query requires Windows; no query has been run")
    installed = installed.resolve(strict=True)
    output = output.resolve()
    if output.is_relative_to(installed) or output.is_relative_to(handoff.resolve()):
        raise ValueError("Choose a new output directory outside installation and acceptance inputs")
    section = evidence["acceptance"]
    check_installed_scripts(installed, section["installed_scripts"])
    binary = installed / "tools/code-index-mcp/target/release/bsl-indexer.exe"
    if sha256(binary) != evidence["indexer_sha256"]:
        raise ValueError("Installed inner indexer SHA-256 mismatch")
    verify_installed_wheelhouse_generation(installed, evidence)
    python = installed / ".venv/Scripts/python.exe"
    if not python.is_file():
        raise ValueError("Run verified offline setup before the query")
    probe = subprocess.check_output(
        [str(python), "-c", "import sys,struct; print(sys.implementation.name,sys.version_info[:2],struct.calcsize('P'))"],
        text=True,
    ).strip()
    if probe != "cpython (3, 11) 8":
        raise ValueError("Installed venv is not CPython 3.11 x64")
    fixture = handoff / "acceptance" / "fixture"
    output.mkdir(parents=True, exist_ok=False)
    declaration = output / "declaration.json"
    declaration.write_text(
        json.dumps(
            {
                "schema": "1c-export-preflight-declaration",
                "schema_version": 1,
                "platform_version": "8.3.27",
                "configuration_version": "synthetic",
                "active_extensions": [
                    {"name": "Расш_Пробы", "version": "synthetic", "path": "extensions/Расш_Пробы"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    capture = output / "capture.json"
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    env["PATH"] = str(python.parent) + os.pathsep + env.get("PATH", "")
    subprocess.run(
        [
            str(python),
            str(installed / "scripts/35_export_preflight.py"),
            "capture",
            "--export-root",
            str(fixture),
            "--declaration",
            str(declaration),
            "--output",
            str(capture),
        ],
        cwd=installed,
        env=env,
        check=True,
        timeout=180,
    )
    materials = output / "materials"
    subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(installed / "scripts/34_collect_passport_review.ps1"),
            "-Document",
            OBJECT,
            "-ExportRoot",
            str(fixture),
            "-Binary",
            str(binary),
            "-Preflight",
            str(capture),
            "-Output",
            str(materials),
        ],
        cwd=installed,
        env=env,
        check=True,
        timeout=180,
    )
    baseline = json.loads(capture.read_bytes())
    findings = json.loads((materials / "findings.json").read_bytes())
    report = json.loads((materials / "link-check.json").read_bytes())
    run = json.loads((materials / "run.json").read_bytes())
    linked = {row["id"]: row for row in report["results"]}
    rows = [
        row
        for row in findings["findings"]
        if row.get("path") == "Documents/ПеремещениеПроб/Ext/ObjectModule.bsl"
        and "Движения.ОстаткиПроб.Добавить()" in row.get("quote", "")
        and row.get("owner") == "base"
        and row.get("procedure") == "ОбработкаПроведения"
        and row.get("status") == "draft"
    ]
    if (
        baseline["completeness_confirmed"] is not True
        or run["mode"] != "live-stdio"
        or run["automatic_confirmations"] != 0
        or run["binary_sha256"].lower() != evidence["indexer_sha256"]
        or report["evidence_binding"]["preflight_sha256"] != sha256(capture)
        or not rows
        or not any(all(linked[row["id"]][area]["status"] == "match" for area in ("text", "files", "owner")) for row in rows)
    ):
        raise ValueError("Installed qualified synthetic query evidence failed")
    check_fixture(fixture, section["fixture"])
    (output / "installed-query-evidence.json").write_text(
        json.dumps(
            {
                "tested_tree": evidence["tested_tree"],
                "indexer_sha256": evidence["indexer_sha256"],
                "installed_query": "PASS_SYNTHETIC",
                "network_isolation": "OPERATOR_ATTESTATION_REQUIRED",
                "real_1c": "NOT_RUN",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    stage_parser = actions.add_parser("stage")
    stage_parser.add_argument("--repo", type=Path, required=True)
    stage_parser.add_argument("--handoff", type=Path, required=True)
    for action in ("verify", "query"):
        sub = actions.add_parser(action)
        sub.add_argument("--handoff", type=Path, required=True)
        sub.add_argument("--expected-head", required=True)
        sub.add_argument("--expected-tree", required=True)
        sub.add_argument("--expected-run-id", required=True)
        if action == "query":
            sub.add_argument("--installed-root", type=Path, required=True)
            sub.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "stage":
        stage(args.repo, args.handoff)
    else:
        for digest in (args.expected_head, args.expected_tree):
            if not re.fullmatch(r"[0-9a-f]{40}", digest):
                raise ValueError("Provide independently verified Git SHA")
        evidence = verify(args.handoff.resolve(), args.expected_head, args.expected_tree, args.expected_run_id)
        if args.action == "query":
            query(args.handoff.resolve(), args.installed_root, args.output, evidence)
    print(f"{args.action}: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
