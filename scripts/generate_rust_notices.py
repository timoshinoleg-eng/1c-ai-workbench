#!/usr/bin/env python3
"""Generate Rust third-party notices from cargo metadata plus a selected tree.

The selected component set comes from the real ``cargo tree --package
bsl-indexer --no-default-features --edges normal,build`` output for the release
target. ``cargo metadata`` supplies declared license expressions and actual
package license files. The older metadata-only non-dev closure may be larger;
its extra packages are listed separately and are not presented as selected.

No license is inferred from a package name. Packages whose declared license has
no license text file are recorded as ``missing``; TEST-ONLY may explicitly allow
that state, while the default is fail-closed for a production candidate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections import deque
from pathlib import Path
from typing import Any

import rust_license_evidence as evidence
import tomllib

SCHEMA_VERSION = 2
INVENTORY_NAME = "THIRD_PARTY_RUST.json"
TEXT_NAME = "THIRD_PARTY_RUST.txt"
LICENSE_FILE = re.compile(r"^(?:licen[cs]e|copying|notice|unlicense)(?:[._-].*)?$", re.IGNORECASE)
LICENSE_TEXT_SEARCH = "package-root LICENSE*/COPYING*/NOTICE*/UNLICENSE* files"


class GeneratorError(RuntimeError):
    """The real graph or its license evidence is not complete."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise GeneratorError(f"cannot read JSON {path}: {exc}") from exc


def load_profile(path: Path) -> dict[str, Any]:
    payload = load_json(path)
    if not isinstance(payload, dict):
        raise GeneratorError("release profile must be a JSON object")
    features = payload.get("indexer_features")
    if (
        payload.get("schema_version") != 1
        or not isinstance(payload.get("name"), str)
        or not payload["name"].strip()
        or not isinstance(payload.get("package"), str)
        or not payload["package"].strip()
        or not isinstance(payload.get("target"), str)
        or not payload["target"].strip()
        or not isinstance(features, list)
        or any(not isinstance(item, str) or not item.strip() for item in features)
        or len(features) != len(set(features))
    ):
        raise GeneratorError(f"invalid release profile: {path}")
    return payload


def load_lock(path: Path) -> tuple[bytes, dict[tuple[str, str], dict[str, Any]]]:
    try:
        raw = path.read_bytes()
        payload = tomllib.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise GeneratorError(f"cannot read Cargo.lock {path}: {exc}") from exc
    entries: dict[tuple[str, str], dict[str, Any]] = {}
    for package in payload.get("package", []):
        if isinstance(package, dict) and isinstance(package.get("name"), str) and isinstance(package.get("version"), str):
            key = (package["name"], package["version"])
            if key in entries:
                raise GeneratorError(f"Cargo.lock has duplicate package: {key[0]} {key[1]}")
            entries[key] = package
    if not entries:
        raise GeneratorError(f"Cargo.lock has no packages: {path}")
    return raw, entries


def _cargo_result(command: list[str], root: Path, label: str) -> str:
    try:
        result = subprocess.run(
            command,
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as exc:
        raise GeneratorError(f"cannot run {label}: {exc}") from exc
    if result.returncode != 0:
        raise GeneratorError(f"{label} failed with exit {result.returncode}: {result.stderr.strip()}")
    return result.stdout


def cargo_metadata(root: Path, profile: dict[str, Any], cargo_manifest: Path) -> dict[str, Any]:
    command = [
        "cargo",
        "metadata",
        "--format-version",
        "1",
        "--locked",
        "--no-default-features",
        "--filter-platform",
        profile["target"],
        "--manifest-path",
        str(cargo_manifest),
    ]
    if profile["indexer_features"]:
        command.extend(["--features", ",".join(profile["indexer_features"])])
    output = _cargo_result(command, root, "cargo metadata")
    try:
        payload = json.loads(output)
    except json.JSONDecodeError as exc:
        raise GeneratorError(f"cargo metadata did not return JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise GeneratorError("cargo metadata did not return an object")
    return payload


def cargo_tree(root: Path, profile: dict[str, Any], cargo_manifest: Path) -> str:
    """Return the exact selected graph used by the inventory builder."""

    command = [
        "cargo",
        "tree",
        "--manifest-path",
        str(cargo_manifest),
        "--locked",
        "--no-default-features",
        "--target",
        profile["target"],
        "--package",
        profile["package"],
        "--edges",
        "normal,build",
        "--prefix",
        "none",
        "--no-dedupe",
        "--format",
        "{p}",
        "--color",
        "never",
    ]
    if profile["indexer_features"]:
        command.extend(["--features", ",".join(profile["indexer_features"])])
    return _cargo_result(command, root, "cargo tree")


def parse_cargo_tree(text: str) -> set[tuple[str, str]]:
    """Parse the selected (name, version) set from ``cargo tree --prefix none``."""

    keys: set[tuple[str, str]] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            continue
        if line.endswith(" (*)"):
            line = line[:-4].rstrip()
        match = re.fullmatch(r"(?P<name>\S+) v(?P<version>[^\s(]+)(?: \(.+\))?", line)
        if match is None:
            raise GeneratorError(f"unrecognized cargo tree line: {raw_line!r}")
        keys.add((match.group("name"), match.group("version")))
    if not keys:
        raise GeneratorError("cargo tree returned no packages")
    return keys


def _dependency_ids(node: dict[str, Any]) -> list[str]:
    """Return candidates for the metadata non-dev closure; not the selection."""

    result: list[str] = []
    seen: set[str] = set()
    for dependency in node.get("deps", []):
        if not isinstance(dependency, dict) or not isinstance(dependency.get("pkg"), str):
            continue
        kinds = dependency.get("dep_kinds") or []
        if kinds and all(isinstance(item, dict) and item.get("kind") == "dev" for item in kinds):
            continue
        if dependency["pkg"] not in seen:
            seen.add(dependency["pkg"])
            result.append(dependency["pkg"])
    return result


def _package_sort_key(package: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(package.get("name", "")).casefold(),
        str(package.get("version", "")),
        str(package.get("id", "")),
    )


def selected_packages(
    metadata: dict[str, Any], package_name: str, tree_keys: set[tuple[str, str]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Return (selected third-party, metadata-only extras, metadata external count)."""

    packages = metadata.get("packages")
    resolve = metadata.get("resolve")
    if not isinstance(packages, list) or not isinstance(resolve, dict):
        raise GeneratorError("cargo metadata has no packages/resolve graph")
    by_id: dict[str, dict[str, Any]] = {}
    for package in packages:
        if isinstance(package, dict) and isinstance(package.get("id"), str):
            by_id[package["id"]] = package
    nodes = resolve.get("nodes")
    if not isinstance(nodes, list):
        raise GeneratorError("cargo metadata has no resolve.nodes graph")
    node_by_id = {node.get("id"): node for node in nodes if isinstance(node, dict)}
    roots = [
        package["id"] for package in by_id.values() if package.get("name") == package_name and package.get("source") is None
    ]
    if len(roots) != 1:
        raise GeneratorError(f"expected exactly one local package {package_name!r}, found {len(roots)}")

    reachable: set[str] = set(roots)
    queue: deque[str] = deque(roots)
    while queue:
        package_id = queue.popleft()
        node = node_by_id.get(package_id)
        if not isinstance(node, dict):
            raise GeneratorError(f"resolve graph lacks node {package_id}")
        for dependency_id in _dependency_ids(node):
            if dependency_id in by_id and dependency_id not in reachable:
                reachable.add(dependency_id)
                queue.append(dependency_id)

    by_key: dict[tuple[str, str], list[str]] = {}
    for package_id in reachable:
        package = by_id[package_id]
        key = (str(package.get("name", "")), str(package.get("version", "")))
        by_key.setdefault(key, []).append(package_id)

    if not any(name == package_name for name, _ in tree_keys):
        raise GeneratorError(f"cargo tree output does not contain the local package {package_name!r}")
    selected_ids: set[str] = set()
    for name, version in sorted(tree_keys):
        matches = by_key.get((name, version), [])
        if not matches:
            raise GeneratorError(f"cargo tree package is outside the metadata non-dev graph: {name} {version}")
        if len(matches) != 1:
            raise GeneratorError(f"cargo tree package is ambiguous in metadata: {name} {version}")
        selected_ids.add(matches[0])

    external_ids = {package_id for package_id in reachable if by_id[package_id].get("source") is not None}
    metadata_only_ids = external_ids - selected_ids
    selected = [by_id[package_id] for package_id in external_ids if package_id in selected_ids]
    metadata_only = [by_id[package_id] for package_id in metadata_only_ids]
    selected.sort(key=_package_sort_key)
    metadata_only.sort(key=_package_sort_key)
    selected_keys = [(item.get("name"), item.get("version")) for item in selected]
    if len(selected_keys) != len(set(selected_keys)):
        raise GeneratorError("cargo tree selected two packages with the same name/version")
    return selected, metadata_only, len(external_ids)


def _license_files(package: dict[str, Any]) -> list[tuple[str, bytes]]:
    manifest = package.get("manifest_path")
    if not isinstance(manifest, str) or not manifest:
        raise GeneratorError(f"no manifest_path for {package.get('name')} {package.get('version')}")
    directory = Path(manifest).parent
    if not directory.is_dir():
        raise GeneratorError(f"package source directory is missing: {directory}")
    candidates: dict[str, Path] = {}
    explicit = package.get("license_file")
    if isinstance(explicit, str) and explicit:
        path = (directory / explicit).resolve()
        if path.is_relative_to(directory.resolve()) and path.is_file() and not path.is_symlink():
            candidates[path.name] = path
    for path in directory.iterdir():
        if path.is_file() and not path.is_symlink() and LICENSE_FILE.match(path.name):
            candidates[path.name] = path
    files: list[tuple[str, bytes]] = []
    for name in sorted(candidates, key=str.casefold):
        raw = candidates[name].read_bytes()
        text: str | None = None
        for encoding in ("utf-8-sig", "utf-8", "latin-1"):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise GeneratorError(f"cannot decode license file {candidates[name]}")
        # Normalize newlines for a platform-independent notice text. The source
        # file name and normalized byte hash remain recorded.
        normalized = text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n") + "\n"
        files.append((name, normalized.encode("utf-8")))
    return files


def _locked_identity(
    package: dict[str, Any], lock_entries: dict[tuple[str, str], dict[str, Any]]
) -> tuple[str, str, str, str]:
    name, version = str(package.get("name")), str(package.get("version"))
    lock_entry = lock_entries.get((name, version))
    if lock_entry is None:
        raise GeneratorError(f"package is absent from Cargo.lock: {name} {version}")
    source = package.get("source")
    if not isinstance(source, str) or not source:
        raise GeneratorError(f"third-party package has no source: {name} {version}")
    if lock_entry.get("source") != source:
        raise GeneratorError(f"Cargo.lock source disagrees with metadata for {name} {version}")
    checksum = lock_entry.get("checksum")
    if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", checksum):
        raise GeneratorError(f"Cargo.lock has no SHA-256 checksum for {name} {version}")
    return name, version, source, checksum.lower()


def build_inventory(
    metadata: dict[str, Any],
    *,
    profile: dict[str, Any],
    cargo_lock_raw: bytes,
    lock_entries: dict[tuple[str, str], dict[str, Any]],
    binary_sha256: str,
    source_commit: str,
    cargo_tree_text: str,
    allow_incomplete_license_text: bool = False,
) -> tuple[dict[str, Any], bytes]:
    tree_keys = parse_cargo_tree(cargo_tree_text)
    selected, metadata_only, metadata_count = selected_packages(metadata, profile["package"], tree_keys)
    records: list[dict[str, Any]] = []
    metadata_only_records: list[dict[str, Any]] = []
    missing_text: list[dict[str, Any]] = []
    notice_parts: list[str] = [
        "Third-party Rust components for 1C AI Workbench (offline MVP)",
        f"Package: {profile['package']}",
        f"Target: {profile['target']}",
        f"Features: {', '.join(profile['indexer_features']) if profile['indexer_features'] else 'none'}",
        f"Source commit: {source_commit}",
        f"Cargo.lock SHA-256: {sha256(cargo_lock_raw)}",
        f"Indexer SHA-256: {binary_sha256}",
        f"Selected cargo tree packages: {len(selected)}",
        f"Metadata-only packages not included as selected: {len(metadata_only)}",
        "Declared licenses come from cargo metadata; no license text is invented.",
    ]
    reviewed = evidence.load_evidence()
    for package in selected:
        name, version, source, checksum = _locked_identity(package, lock_entries)
        license_expression = package.get("license")
        if license_expression is not None and not isinstance(license_expression, str):
            raise GeneratorError(f"invalid license field for {name} {version}")
        files, provenance = evidence.pinned(reviewed, name, version, source, checksum)
        if not files:
            files = _license_files(package)
        elif name == "sse-stream":
            directory = Path(package["manifest_path"]).parent
            for filename, data in files:
                if (directory / filename).read_bytes() != data:
                    raise GeneratorError(f"packaged license mismatch: {name}/{filename}")
        if not license_expression and not files:
            raise GeneratorError(f"no license evidence for {name} {version}: set license or include a license file")
        license_text_status = "included" if files else "missing"
        records.append(
            {
                "name": name,
                "version": version,
                "license": license_expression or None,
                "license_declared_from": "cargo metadata packages[].license" if license_expression else None,
                "license_text_status": license_text_status,
                "source": source,
                "checksum": checksum,
                **({"license_evidence": provenance} if provenance else {}),
                "license_files": [{"name": filename, "sha256": sha256(data)} for filename, data in files],
            }
        )
        if not files:
            missing_text.append(
                {
                    "name": name,
                    "version": version,
                    "declared_license": license_expression,
                    "declared_by": "cargo metadata packages[].license",
                    "license_text_status": "missing",
                    "searched": LICENSE_TEXT_SEARCH,
                }
            )
        notice_parts.extend(
            [
                "",
                "=" * 80,
                f"{name} {version}",
                "=" * 80,
                f"Declared license: {license_expression or '(not declared in Cargo metadata; see license files)'}",
                f"License text: {'included below' if files else 'MISSING (no full text file found; text not invented)'}",
                f"Source: {source}",
                f"Checksum: {checksum}",
            ]
        )
        for filename, data in files:
            block = evidence.notice(filename, data)
            notice_parts.extend(["", block if provenance else block.rstrip("\n")])

    for package in metadata_only:
        name, version, source, checksum = _locked_identity(package, lock_entries)
        metadata_only_records.append(
            {
                "name": name,
                "version": version,
                "source": source,
                "checksum": checksum,
                "selected": False,
                "reason": "outside cargo tree selection (normal,build)",
            }
        )
    if metadata_only:
        notice_parts.extend(
            [
                "",
                "=" * 80,
                f"Metadata-only packages outside the selected cargo-tree graph ({len(metadata_only)}); no notice claim here",
                "=" * 80,
            ]
        )
        for package in metadata_only_records:
            notice_parts.append(f"- {package['name']} {package['version']} (checksum {package['checksum']})")

    if missing_text and not allow_incomplete_license_text:
        sample = ", ".join(f"{item['name']} {item['version']}" for item in missing_text[:5])
        raise GeneratorError(
            f"incomplete license text for {len(missing_text)} selected package(s): {sample}; "
            "pass --allow-incomplete-license-text only for TEST-ONLY"
        )
    notice_parts.extend(
        [
            "",
            "=" * 80,
            f"License text complete: {'false' if missing_text else 'true'}",
            f"Selected packages without full license text: {len(missing_text)}",
            "=" * 80,
        ]
    )
    text_bytes = ("\n".join(notice_parts) + "\n").encode("utf-8")
    inventory: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": "1c-ai-workbench-rust-license-inventory",
        "package": profile["package"],
        "release_profile": profile["name"],
        "indexer_features": list(profile["indexer_features"]),
        "target": profile["target"],
        "source_commit": source_commit,
        "cargo_lock_sha256": sha256(cargo_lock_raw),
        "binary_sha256": binary_sha256,
        "selection": {
            "method": "cargo-tree-normal-build",
            "edges": ["normal", "build"],
            "target": profile["target"],
            "cargo_manifest": "tools/code-index-mcp/Cargo.toml",
            "tree_output_sha256": sha256(cargo_tree_text.encode("utf-8")),
            "selected_package_count": len(records),
            "selected_package_keys": [f"{record['name']}@{record['version']}" for record in records],
            "metadata_nondev_package_count": metadata_count,
            "metadata_only_package_count": len(metadata_only_records),
        },
        "package_count": len(records),
        "packages": records,
        "metadata_only_packages": metadata_only_records,
        "license_text_complete": not missing_text,
        "license_text_missing_count": len(missing_text),
        "license_text_missing": missing_text,
        "text_file": TEXT_NAME,
        "text_sha256": sha256(text_bytes),
    }
    return inventory, text_bytes


def main(argv: list[str] | None = None) -> int:
    root_default = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=root_default)
    parser.add_argument("--profile", type=Path, default=None)
    parser.add_argument("--cargo-manifest", type=Path, default=None)
    parser.add_argument("--cargo-lock", type=Path, default=None)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--metadata-json", type=Path, default=None, help="Use saved cargo metadata JSON instead of running cargo"
    )
    parser.add_argument(
        "--cargo-tree-output", type=Path, default=None, help="Use saved cargo tree output instead of running cargo tree"
    )
    parser.add_argument("--source-commit", default=None)
    parser.add_argument(
        "--allow-incomplete-license-text",
        action="store_true",
        help="Explicit TEST-ONLY opt-in; production candidate builds must not pass this flag",
    )
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    profile_path = args.profile or root / "configs" / "offline-mvp-release.json"
    cargo_manifest = args.cargo_manifest or root / "tools" / "code-index-mcp" / "Cargo.toml"
    cargo_lock = args.cargo_lock or root / "tools" / "code-index-mcp" / "Cargo.lock"
    binary = args.binary.resolve()
    output_dir = args.output_dir.resolve()
    try:
        profile = load_profile(profile_path)
        lock_raw, lock_entries = load_lock(cargo_lock)
        if args.metadata_json is not None and args.cargo_tree_output is None:
            raise GeneratorError("--metadata-json requires --cargo-tree-output saved from the real cargo tree")
        metadata = (
            load_json(args.metadata_json.resolve())
            if args.metadata_json is not None
            else cargo_metadata(root, profile, cargo_manifest.resolve())
        )
        if args.cargo_tree_output is not None:
            cargo_tree_text = args.cargo_tree_output.read_text(encoding="utf-8-sig")
        else:
            cargo_tree_text = cargo_tree(root, profile, cargo_manifest.resolve())
        if not binary.is_file():
            raise GeneratorError(f"indexer binary is missing: {binary}")
        source_commit = args.source_commit
        if source_commit is None:
            try:
                source_commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
            except (OSError, subprocess.CalledProcessError) as exc:
                raise GeneratorError("unable to resolve source commit; pass --source-commit") from exc
        if not re.fullmatch(r"[0-9a-f]{40}", source_commit):
            raise GeneratorError("source commit must be a lowercase 40-character Git SHA")
        inventory, text = build_inventory(
            metadata,
            profile=profile,
            cargo_lock_raw=lock_raw,
            lock_entries=lock_entries,
            binary_sha256=sha256(binary.read_bytes()),
            source_commit=source_commit,
            cargo_tree_text=cargo_tree_text,
            allow_incomplete_license_text=args.allow_incomplete_license_text,
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / TEXT_NAME).write_bytes(text)
        (output_dir / INVENTORY_NAME).write_bytes(
            (json.dumps(inventory, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
        )
    except (GeneratorError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {len(inventory['packages'])} Rust licence records to {output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
