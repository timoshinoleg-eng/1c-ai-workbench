#!/usr/bin/env python3
"""Verify release SBOM hashes against downloaded artifacts and frozen blobs.

Read-only: it never runs cargo, a build, signtool, or any candidate executable.
The Git blobs are read from the candidate commit, not from a later working
tree. The default is fail-closed when the Rust inventory declares missing
license text; only an explicit TEST-ONLY call may opt out.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

from generate_release_sbom import PROPERTY_PREFIX, SbomError, verify_existing


class EvidenceError(RuntimeError):
    """The downloaded candidate is not bound to its SBOM or frozen source."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    try:
        return sha256(path.read_bytes())
    except OSError as exc:
        raise EvidenceError(f"cannot read artifact {path}: {exc}") from exc


def git_blob(repo: Path, commit: str, relative: str) -> bytes:
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise EvidenceError("candidate commit must be a lowercase 40-character Git SHA")
    result = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "blob", f"{commit}:{relative}"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise EvidenceError(f"frozen blob is missing: {commit}:{relative}: {detail}")
    return result.stdout


def parse_wheelhouse_manifest(text: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in text.splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([^/\\]+)", line)
        if match is None:
            raise EvidenceError(f"invalid wheelhouse manifest line: {line!r}")
        digest, name = match.groups()
        if name in entries:
            raise EvidenceError(f"duplicate wheelhouse manifest entry: {name}")
        entries[name] = digest
    if not entries:
        raise EvidenceError("wheelhouse manifest is empty")
    return entries


def verify(
    candidate_dir: Path,
    *,
    repo: Path,
    commit: str,
    allow_incomplete_license_text: bool,
) -> dict[str, str]:
    candidate_dir = candidate_dir.resolve()
    sbom_path = candidate_dir / "RELEASE_SBOM.cdx.json"
    profile_path = "configs/offline-mvp-release.json"
    profile_blob = git_blob(repo, commit, profile_path)
    try:
        profile = json.loads(profile_blob.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"invalid frozen release profile: {exc}") from exc
    cargo_lock = git_blob(repo, commit, "tools/code-index-mcp/Cargo.lock")
    verify_existing(
        sbom_path,
        profile,
        cargo_lock=cargo_lock,
        frozen=lambda path: git_blob(repo, commit, path),
        allow_incomplete_license_text=allow_incomplete_license_text,
    )
    sbom = json.loads(sbom_path.read_text(encoding="utf-8"))
    properties = {item["name"]: item["value"] for item in sbom["metadata"]["properties"]}
    if properties.get(PROPERTY_PREFIX + "source_commit") != commit:
        raise EvidenceError("SBOM source_commit does not match the frozen candidate commit")

    rust_path = candidate_dir / "THIRD_PARTY_RUST.json"
    rust_text_path = candidate_dir / "THIRD_PARTY_RUST.txt"
    python_path = candidate_dir / "THIRD_PARTY_PYTHON.json"
    python_text_path = candidate_dir / "THIRD_PARTY_NOTICES.txt"
    wheel_manifest_path = candidate_dir / "SHA256SUMS.txt"
    wheel_metadata_path = candidate_dir / "wheelhouse-metadata.json"
    for path in (rust_path, rust_text_path, python_path, python_text_path, wheel_manifest_path, wheel_metadata_path):
        if not path.is_file():
            raise EvidenceError(f"required release-evidence artifact is missing: {path.name}")
    cargo_lock_sha = sha256(cargo_lock)
    python_lock_sha = sha256(git_blob(repo, commit, "requirements-production.lock"))
    profile_sha = sha256(profile_blob)
    expected = {
        "indexer_sha256": sha_file(candidate_dir / "bsl-indexer.exe"),
        "cargo_lock_sha256": cargo_lock_sha,
        "python_lock_sha256": python_lock_sha,
        "release_profile_sha256": profile_sha,
        "rust_inventory_sha256": sha_file(rust_path),
        "rust_notices_sha256": sha_file(rust_text_path),
        "python_inventory_sha256": sha_file(python_path),
        "python_notices_sha256": sha_file(python_text_path),
        "wheelhouse_manifest_sha256": sha_file(wheel_manifest_path),
    }
    for name, actual in expected.items():
        if properties.get(PROPERTY_PREFIX + name) != actual:
            raise EvidenceError(f"SBOM {name} does not match the candidate artifact or frozen blob")

    try:
        rust = json.loads(rust_path.read_text(encoding="utf-8"))
        python = json.loads(python_path.read_text(encoding="utf-8"))
        wheel_metadata = json.loads(wheel_metadata_path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"invalid notice metadata: {exc}") from exc
    if (
        rust.get("binary_sha256") != expected["indexer_sha256"]
        or rust.get("cargo_lock_sha256") != cargo_lock_sha
        or rust.get("text_sha256") != expected["rust_notices_sha256"]
    ):
        raise EvidenceError("Rust notice inventory is not bound to candidate/frozen hashes")
    if not allow_incomplete_license_text and rust.get("license_text_complete") is not True:
        raise EvidenceError("Rust notice inventory reports incomplete license text")
    if python.get("source_lock_sha256") != python_lock_sha or wheel_metadata.get("lock_sha256") != python_lock_sha:
        raise EvidenceError("Python notice/wheelhouse metadata is not bound to the frozen production lock")
    wheel_entries = parse_wheelhouse_manifest(wheel_manifest_path.read_text(encoding="ascii"))
    for name, digest in {
        "THIRD_PARTY_PYTHON.json": expected["python_inventory_sha256"],
        "THIRD_PARTY_NOTICES.txt": expected["python_notices_sha256"],
        "wheelhouse-metadata.json": sha_file(wheel_metadata_path),
    }.items():
        if wheel_entries.get(name) != digest:
            raise EvidenceError(f"wheelhouse manifest does not bind {name}")
    return expected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-dir", type=Path, required=True)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--commit", required=True)
    parser.add_argument(
        "--allow-incomplete-license-text",
        action="store_true",
        help="TEST-ONLY opt-in; production publication must not pass this flag",
    )
    args = parser.parse_args(argv)
    try:
        expected = verify(
            args.candidate_dir,
            repo=args.repo_root.resolve(),
            commit=args.commit,
            allow_incomplete_license_text=args.allow_incomplete_license_text,
        )
    except (EvidenceError, SbomError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"verified {len(expected)} artifact/frozen hash bindings")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
