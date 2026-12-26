#!/usr/bin/env python3
"""Generate or verify the deterministic offline-MVP release SBOM.

The CycloneDX document is assembled from the real wheelhouse inventory and the
Rust notice inventory. It deliberately has no timestamp or random serial so
the same inputs produce the same bytes. A ``.sha256`` sidecar is written and
can be checked without Python via ``Get-FileHash -Algorithm SHA256``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

import rust_license_evidence as evidence
import tomllib

PROPERTY_PREFIX = "1c-ai-workbench:"
SBOM_FORMAT = "CycloneDX"
SBOM_SPEC_VERSION = "1.5"
REQUIRED_WHEELHOUSE_FILES = (
    "wheelhouse-metadata.json",
    "THIRD_PARTY_PYTHON.json",
    "THIRD_PARTY_NOTICES.txt",
)


class SbomError(RuntimeError):
    """The inputs cannot support a complete, checkable SBOM."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SbomError(f"cannot read JSON {path}: {exc}") from exc


def sha_file(path: Path) -> str:
    try:
        return sha256(path.read_bytes())
    except OSError as exc:
        raise SbomError(f"cannot read {path}: {exc}") from exc


def load_cargo_lock_entries(raw: bytes) -> dict[tuple[str, str], dict[str, Any]]:
    try:
        payload = tomllib.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise SbomError(f"cannot read Cargo.lock: {exc}") from exc
    entries: dict[tuple[str, str], dict[str, Any]] = {}
    for package in payload.get("package", []):
        if not isinstance(package, dict):
            continue
        name, version = package.get("name"), package.get("version")
        if not isinstance(name, str) or not isinstance(version, str):
            continue
        key = (name, version)
        if key in entries:
            raise SbomError(f"Cargo.lock has a duplicate package entry: {name} {version}")
        entries[key] = package
    if not entries:
        raise SbomError("Cargo.lock has no packages")
    return entries


def _assert_locked_package(
    package: dict[str, Any], lock_entries: dict[tuple[str, str], dict[str, Any]], *, context: str
) -> None:
    name, version = package.get("name"), package.get("version")
    if not isinstance(name, str) or not name or not isinstance(version, str) or not version:
        raise SbomError(f"{context}: package has no name or version")
    entry = lock_entries.get((name, version))
    if entry is None:
        raise SbomError(f"{context}: unknown package absent from Cargo.lock: {name} {version}")
    for field in ("source", "checksum"):
        expected = entry.get(field)
        actual = package.get(field)
        if not isinstance(expected, str) or not expected or actual != expected:
            raise SbomError(f"{context}: {field} does not match Cargo.lock for {name} {version}")
    if not re.fullmatch(r"[0-9a-f]{64}", str(package.get("checksum", ""))):
        raise SbomError(f"{context}: invalid checksum for {name} {version}")


def load_profile(path: Path) -> dict[str, Any]:
    payload = load_json(path)
    features = payload.get("indexer_features") if isinstance(payload, dict) else None
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != 1
        or not isinstance(payload.get("name"), str)
        or not payload["name"].strip()
        or not isinstance(payload.get("package"), str)
        or not payload["package"].strip()
        or not isinstance(payload.get("target"), str)
        or not payload["target"].strip()
        or not isinstance(features, list)
        or any(not isinstance(item, str) or not item.strip() for item in features)
        or len(features) != len(set(features))
        or not isinstance(payload.get("python_abi"), str)
        or not isinstance(payload.get("python_architecture"), str)
    ):
        raise SbomError(f"invalid release profile: {path}")
    return payload


def feature_label(features: list[str]) -> str:
    return ",".join(features) if features else "none"


def parse_manifest(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeError) as exc:
        raise SbomError(f"cannot read wheelhouse manifest {path}: {exc}") from exc
    entries: dict[str, str] = {}
    for line in lines:
        match = re.fullmatch(r"([0-9a-f]{64})  ([^/\\]+)", line)
        if not match:
            raise SbomError(f"invalid wheelhouse manifest line: {line!r}")
        digest, name = match.groups()
        if name in entries:
            raise SbomError(f"duplicate wheelhouse manifest entry: {name}")
        entries[name] = digest
    return entries


def load_wheelhouse(wheelhouse: Path, profile: dict[str, Any], python_lock: Path) -> dict[str, Any]:
    manifest_path = wheelhouse / "SHA256SUMS.txt"
    manifest = parse_manifest(manifest_path)
    actual = {path.name for path in wheelhouse.iterdir() if path.is_file()}
    if actual != set(manifest) | {"SHA256SUMS.txt"}:
        raise SbomError(f"wheelhouse file set does not exactly match its manifest: {wheelhouse}")
    if any(path.is_dir() for path in wheelhouse.iterdir()):
        raise SbomError("wheelhouse must not contain subdirectories")
    for name, expected in manifest.items():
        if sha_file(wheelhouse / name) != expected:
            raise SbomError(f"wheelhouse checksum mismatch: {name}")
    for required in REQUIRED_WHEELHOUSE_FILES:
        if required not in manifest:
            raise SbomError(f"wheelhouse manifest does not cover {required}")
    metadata = load_json(wheelhouse / "wheelhouse-metadata.json")
    inventory = load_json(wheelhouse / "THIRD_PARTY_PYTHON.json")
    if (
        not isinstance(metadata, dict)
        or metadata.get("python_abi") != profile["python_abi"]
        or metadata.get("architecture") != profile["python_architecture"]
        or metadata.get("lock_sha256") != sha_file(python_lock)
        or not isinstance(metadata.get("wheel_count"), int)
    ):
        raise SbomError("wheelhouse metadata does not match the release profile or Python lock")
    if not isinstance(inventory, dict) or inventory.get("source_lock_sha256") != sha_file(python_lock):
        raise SbomError("Python notice inventory is not bound to the production lock")
    packages = inventory.get("packages") if isinstance(inventory, dict) else None
    if not isinstance(packages, list) or len(packages) != metadata["wheel_count"] or len(packages) == 0:
        raise SbomError("Python notice inventory package count disagrees with wheelhouse metadata")
    wheel_files = {name for name in manifest if name.endswith(".whl")}
    if len(packages) != sum(name.endswith(".whl") for name in manifest):
        raise SbomError("wheelhouse manifest wheel count disagrees with Python notice inventory")
    seen_wheels: set[str] = set()
    for package in packages:
        if not isinstance(package, dict):
            raise SbomError("invalid Python package record")
        wheel = package.get("wheel")
        if not isinstance(wheel, str) or wheel not in wheel_files or wheel in seen_wheels:
            raise SbomError(f"Python package wheel is not uniquely covered by the manifest: {wheel!r}")
        seen_wheels.add(wheel)
        if package.get("wheel_sha256") != manifest[wheel]:
            raise SbomError(f"Python package SHA-256 disagrees with the wheelhouse manifest: {wheel}")
        if not isinstance(package.get("name"), str) or not package["name"]:
            raise SbomError(f"Python package name is missing for {wheel}")
        if not isinstance(package.get("version"), str) or not package["version"]:
            raise SbomError(f"Python package version is missing for {wheel}")
        if not isinstance(package.get("detected_license"), str) or not package["detected_license"]:
            raise SbomError(f"Python package license is missing for {wheel}")
    if seen_wheels != wheel_files:
        raise SbomError("Python notice inventory does not cover every wheel")
    return {
        "metadata": metadata,
        "inventory": inventory,
        "manifest_sha256": sha_file(manifest_path),
        "inventory_sha256": sha_file(wheelhouse / "THIRD_PARTY_PYTHON.json"),
        "notices_sha256": sha_file(wheelhouse / "THIRD_PARTY_NOTICES.txt"),
        "wheel_files": wheel_files,
        "metadata_sha256": sha_file(wheelhouse / "wheelhouse-metadata.json"),
    }


def load_rust_inventory(
    inventory_path: Path,
    *,
    profile: dict[str, Any],
    cargo_lock: bytes,
    indexer_sha256: str,
    source_commit: str,
    frozen: evidence.BlobReader | None = None,
    allow_incomplete_license_text: bool = False,
) -> dict[str, Any]:
    inventory = load_json(inventory_path)
    if not isinstance(inventory, dict):
        raise SbomError("Rust notice inventory must be a JSON object")
    if (
        inventory.get("schema_version") != 2
        or inventory.get("kind") != "1c-ai-workbench-rust-license-inventory"
        or inventory.get("package") != profile["package"]
        or inventory.get("release_profile") != profile["name"]
        or inventory.get("indexer_features") != profile["indexer_features"]
        or inventory.get("target") != profile["target"]
        or inventory.get("cargo_lock_sha256") != sha256(cargo_lock)
        or inventory.get("binary_sha256") != indexer_sha256
        or inventory.get("source_commit") != source_commit
    ):
        raise SbomError("Rust notice inventory does not match profile, lock, indexer or source commit")
    packages = inventory.get("packages")
    metadata_only = inventory.get("metadata_only_packages")
    selection = inventory.get("selection")
    if (
        not isinstance(packages, list)
        or not packages
        or inventory.get("package_count") != len(packages)
        or not isinstance(metadata_only, list)
        or not isinstance(selection, dict)
        or selection.get("method") != "cargo-tree-normal-build"
        or selection.get("edges") != ["normal", "build"]
        or selection.get("target") != profile["target"]
        or selection.get("selected_package_count") != len(packages)
        or selection.get("selected_package_keys") != [f"{package['name']}@{package['version']}" for package in packages]
        or selection.get("metadata_only_package_count") != len(metadata_only)
        or selection.get("metadata_nondev_package_count") != len(packages) + len(metadata_only)
        or not isinstance(selection.get("tree_output_sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", selection["tree_output_sha256"])
    ):
        raise SbomError("Rust notice inventory has invalid package count")
    lock_entries = load_cargo_lock_entries(cargo_lock)
    text_name = inventory.get("text_file")
    if not isinstance(text_name, str) or Path(text_name).name != text_name:
        raise SbomError("Rust notice text_file must be a simple filename")
    text_path = inventory_path.parent / text_name
    if sha_file(text_path) != inventory.get("text_sha256"):
        raise SbomError("Rust notice text SHA-256 does not match the inventory")
    seen: set[tuple[str, str]] = set()
    for package in packages:
        if not isinstance(package, dict):
            raise SbomError("invalid Rust package record")
        name, version = package.get("name"), package.get("version")
        if not isinstance(name, str) or not name or not isinstance(version, str) or not version:
            raise SbomError("Rust package has no name or version")
        if (name, version) in seen:
            raise SbomError(f"duplicate Rust package record: {name} {version}")
        seen.add((name, version))
        _assert_locked_package(package, lock_entries, context="Rust selected package")
        if package.get("license_text_status") not in {"included", "missing"}:
            raise SbomError(f"Rust package has invalid license_text_status: {name} {version}")
        if not isinstance(package.get("license_files"), list):
            raise SbomError(f"Rust package license_files is not a list: {name} {version}")
        if package["license_text_status"] == "included" and not package["license_files"]:
            raise SbomError(f"Rust package claims included license text without license_files: {name} {version}")
        if package["license_text_status"] == "missing" and package["license_files"]:
            raise SbomError(f"Rust package claims missing license text but has license_files: {name} {version}")
    extra_seen: set[tuple[str, str]] = set()
    for package in metadata_only:
        if not isinstance(package, dict):
            raise SbomError("invalid metadata-only package record")
        name, version = package.get("name"), package.get("version")
        key = (name, version)
        if key in seen:
            raise SbomError(f"metadata-only package overlaps the selected graph: {name} {version}")
        if key in extra_seen:
            raise SbomError(f"duplicate metadata-only package record: {name} {version}")
        extra_seen.add(key)
        _assert_locked_package(package, lock_entries, context="Rust metadata-only package")
        if package.get("selected") is not False:
            raise SbomError(f"metadata-only package is not clearly marked selected=false: {name} {version}")

    missing = inventory.get("license_text_missing")
    missing_count = inventory.get("license_text_missing_count")
    complete = inventory.get("license_text_complete")
    if not isinstance(complete, bool) or not isinstance(missing, list) or not isinstance(missing_count, int):
        raise SbomError("Rust notice inventory has invalid license_text completeness metadata")
    selected_missing = {
        (str(package["name"]), str(package["version"]))
        for package in packages
        if package.get("license_text_status") == "missing"
    }
    declared_missing: set[tuple[str, str]] = set()
    by_key = {(str(package["name"]), str(package["version"])): package for package in packages}
    for item in missing:
        if not isinstance(item, dict):
            raise SbomError("invalid license_text_missing record")
        name, version = item.get("name"), item.get("version")
        key = (name, version)
        if not isinstance(name, str) or not isinstance(version, str) or key in declared_missing:
            raise SbomError(f"duplicate or invalid license_text_missing record: {name} {version}")
        declared_missing.add(key)
        if key not in selected_missing:
            raise SbomError(f"license_text_missing names a package not marked missing: {name} {version}")
        package = by_key[key]
        if item.get("license_text_status") != "missing" or item.get("declared_license") != package.get("license"):
            raise SbomError(f"license_text_missing disagrees with package metadata: {name} {version}")
        for field in ("declared_by", "searched"):
            if not isinstance(item.get(field), str) or not item[field]:
                raise SbomError(f"license_text_missing lacks provenance field {field}: {name} {version}")
    if declared_missing != selected_missing or missing_count != len(selected_missing) or complete != (not selected_missing):
        raise SbomError("Rust notice inventory license_text completeness counters disagree")
    if selected_missing and not allow_incomplete_license_text:
        sample = ", ".join(f"{name} {version}" for name, version in sorted(selected_missing)[:5])
        raise SbomError(f"incomplete license text for {len(selected_missing)} selected package(s): {sample}")
    evidence.validate(packages, text_path.read_bytes(), frozen)
    return {
        "inventory": inventory,
        "inventory_sha256": sha_file(inventory_path),
        "text_sha256": sha_file(text_path),
    }


def rust_component(package: dict[str, Any]) -> dict[str, Any]:
    name, version = package["name"], package["version"]
    return {
        "type": "library",
        "bom-ref": f"rust:{name}@{version}",
        "name": name,
        "version": version,
        "purl": f"pkg:cargo/{quote(name, safe='._-')}@{quote(version, safe='._-+')}",
        "hashes": [{"alg": "SHA-256", "content": package["checksum"]}],
        "licenses": _component_license(package.get("license")),
        "properties": [
            {"name": PROPERTY_PREFIX + "license_files", "value": json.dumps(package["license_files"], sort_keys=True)},
            {
                "name": PROPERTY_PREFIX + "license_evidence",
                "value": json.dumps(package.get("license_evidence", []), sort_keys=True),
            },
            {"name": "1c-ai-workbench:ecosystem", "value": "rust"},
            {"name": "1c-ai-workbench:source", "value": package["source"]},
            {
                "name": "1c-ai-workbench:license_text_status",
                "value": package["license_text_status"],
            },
        ],
    }


def _component_license(value: str | None) -> list[dict[str, Any]]:
    return [{"license": {"name": value}}] if value else []


def build_sbom(
    *,
    profile: dict[str, Any],
    profile_sha256: str,
    source_commit: str,
    wheel: dict[str, Any],
    rust: dict[str, Any],
    python_lock: Path,
    cargo_lock: Path,
    indexer: Path,
) -> dict[str, Any]:
    components: list[dict[str, Any]] = []
    refs: set[str] = set()

    def add(component: dict[str, Any]) -> None:
        ref = component["bom-ref"]
        if ref in refs:
            raise SbomError(f"duplicate SBOM component reference: {ref}")
        refs.add(ref)
        components.append(component)

    for package in wheel["inventory"]["packages"]:
        name, version = package["name"], package["version"]
        add(
            {
                "type": "library",
                "bom-ref": f"python:{name}@{version}",
                "name": name,
                "version": version,
                "purl": f"pkg:pypi/{quote(name.lower(), safe='._-')}@{quote(version, safe='._-')}",
                "hashes": [{"alg": "SHA-256", "content": package["wheel_sha256"]}],
                "licenses": _component_license(package["detected_license"]),
                "properties": [
                    {"name": "1c-ai-workbench:ecosystem", "value": "python"},
                    {"name": "1c-ai-workbench:wheel", "value": package["wheel"]},
                ],
            }
        )
    for package in rust["inventory"]["packages"]:
        add(rust_component(package))
    components.sort(key=lambda component: component["bom-ref"])
    metadata_properties = [
        ("release_profile", profile["name"]),
        ("indexer_features", feature_label(profile["indexer_features"])),
        ("target", profile["target"]),
        ("source_commit", source_commit),
        ("license_text_complete", "true" if rust["inventory"]["license_text_complete"] else "false"),
        ("license_text_missing_count", str(rust["inventory"]["license_text_missing_count"])),
        ("release_profile_sha256", profile_sha256),
        ("python_lock_sha256", sha_file(python_lock)),
        ("cargo_lock_sha256", sha_file(cargo_lock)),
        ("indexer_sha256", sha_file(indexer)),
        ("wheelhouse_manifest_sha256", wheel["manifest_sha256"]),
        ("rust_inventory_sha256", rust["inventory_sha256"]),
        ("rust_notices_sha256", rust["text_sha256"]),
        ("python_inventory_sha256", wheel["inventory_sha256"]),
        ("python_notices_sha256", wheel["notices_sha256"]),
    ]
    return {
        "bomFormat": SBOM_FORMAT,
        "specVersion": SBOM_SPEC_VERSION,
        "version": 1,
        "metadata": {
            "tools": [
                {
                    "vendor": "1C AI Workbench contributors",
                    "name": "generate_release_sbom.py",
                    "version": "1",
                }
            ],
            "component": {
                "type": "application",
                "name": "1c-ai-workbench",
                "bom-ref": "application:1c-ai-workbench",
                "properties": [
                    {"name": "1c-ai-workbench:release_profile", "value": profile["name"]},
                    {"name": "1c-ai-workbench:indexer_features", "value": feature_label(profile["indexer_features"])},
                    {"name": "1c-ai-workbench:target", "value": profile["target"]},
                ],
            },
            "properties": [{"name": PROPERTY_PREFIX + name, "value": value} for name, value in metadata_properties],
        },
        "components": components,
        "dependencies": [
            {
                "ref": "application:1c-ai-workbench",
                "dependsOn": [component["bom-ref"] for component in components],
            }
        ],
    }


def property_map(document: dict[str, Any]) -> dict[str, str]:
    try:
        properties = document["metadata"]["properties"]
    except (KeyError, TypeError) as exc:
        raise SbomError("SBOM has no metadata properties") from exc
    if not isinstance(properties, list):
        raise SbomError("SBOM metadata properties are not a list")
    result: dict[str, str] = {}
    for item in properties:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not isinstance(item.get("value"), str):
            raise SbomError("invalid SBOM metadata property")
        if item["name"] in result:
            raise SbomError(f"duplicate SBOM metadata property: {item['name']}")
        result[item["name"]] = item["value"]
    return result


def verify_existing(
    output: Path,
    profile: dict[str, Any],
    *,
    cargo_lock: bytes,
    frozen: evidence.BlobReader | None = None,
    allow_incomplete_license_text: bool = False,
) -> None:
    sidecar = output.with_name(output.name + ".sha256")
    lines = sidecar.read_text(encoding="ascii").splitlines()
    if len(lines) != 1:
        raise SbomError("SBOM sidecar must contain exactly one line")
    match = re.fullmatch(r"([0-9a-f]{64})  (.+)", lines[0])
    if match is None or match.group(2) != output.name or match.group(1) != sha_file(output):
        raise SbomError("SBOM sidecar SHA-256 mismatch")
    document = load_json(output)
    if (
        not isinstance(document, dict)
        or document.get("bomFormat") != SBOM_FORMAT
        or document.get("specVersion") != SBOM_SPEC_VERSION
    ):
        raise SbomError("not a supported CycloneDX document")
    props = property_map(document)
    expected = {
        PROPERTY_PREFIX + "release_profile": profile["name"],
        PROPERTY_PREFIX + "indexer_features": feature_label(profile["indexer_features"]),
        PROPERTY_PREFIX + "target": profile["target"],
    }
    for name, value in expected.items():
        if props.get(name) != value:
            raise SbomError(f"SBOM does not match release profile: {name}")
    completion = props.get(PROPERTY_PREFIX + "license_text_complete")
    if completion not in {"true", "false"}:
        raise SbomError("SBOM does not state license_text_complete")
    missing_count = props.get(PROPERTY_PREFIX + "license_text_missing_count")
    if not isinstance(missing_count, str) or not missing_count.isdigit():
        raise SbomError("SBOM does not state license_text_missing_count")
    if completion == "false" and not allow_incomplete_license_text:
        raise SbomError("SBOM records incomplete license text; production verification is fail-closed")
    components = document.get("components")
    if not isinstance(components, list) or not components:
        raise SbomError("SBOM has no components")
    for component in components:
        if (
            not isinstance(component, dict)
            or not isinstance(component.get("bom-ref"), str)
            or not isinstance(component.get("name"), str)
            or not isinstance(component.get("version"), str)
            or not isinstance(component.get("hashes"), list)
            or not component["hashes"]
        ):
            raise SbomError("SBOM component is incomplete")
        if any(
            not isinstance(item, dict) or not re.fullmatch(r"[0-9a-f]{64}", str(item.get("content", "")))
            for item in component["hashes"]
        ):
            raise SbomError("SBOM component has an invalid SHA-256")

    inventory_path = output.with_name("THIRD_PARTY_RUST.json")
    notice_path = output.with_name("THIRD_PARTY_RUST.txt")
    for key, path in (("rust_inventory_sha256", inventory_path), ("rust_notices_sha256", notice_path)):
        if props.get(PROPERTY_PREFIX + key) != sha_file(path):
            raise SbomError(f"{key} mismatch")
    if sha256(cargo_lock) != props.get(PROPERTY_PREFIX + "cargo_lock_sha256"):
        raise SbomError("cargo_lock_sha256 mismatch")
    inventory = load_rust_inventory(
        inventory_path,
        profile=profile,
        cargo_lock=cargo_lock,
        indexer_sha256=props[PROPERTY_PREFIX + "indexer_sha256"],
        source_commit=props[PROPERTY_PREFIX + "source_commit"],
        frozen=frozen,
        allow_incomplete_license_text=allow_incomplete_license_text,
    )["inventory"]
    packages = inventory["packages"]
    if (
        inventory["text_file"] != notice_path.name
        or str(inventory["license_text_complete"]).lower() != completion
        or str(inventory["license_text_missing_count"]) != missing_count
    ):
        raise SbomError("inconsistent Rust inventory")
    expected_rust = sorted(map(rust_component, packages), key=lambda item: item["bom-ref"])
    if [item for item in components if item["bom-ref"].startswith("rust:")] != expected_rust:
        raise SbomError("Rust SBOM components disagree with license inventory")


def main(argv: list[str] | None = None) -> int:
    root_default = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=root_default)
    parser.add_argument("--profile", type=Path, default=None)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument(
        "--allow-incomplete-license-text",
        action="store_true",
        help="Explicit TEST-ONLY opt-in; production verification must not pass this flag",
    )
    parser.add_argument("--wheelhouse", type=Path)
    parser.add_argument("--rust-inventory", type=Path)
    parser.add_argument("--cargo-lock", type=Path)
    parser.add_argument("--indexer", type=Path)
    parser.add_argument("--source-commit", default=None)
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    profile_path = (args.profile or root / "configs" / "offline-mvp-release.json").resolve()
    try:
        profile = load_profile(profile_path)
        cargo_lock = (args.cargo_lock or root / "tools" / "code-index-mcp" / "Cargo.lock").resolve()
        if args.verify_only:
            verify_existing(
                args.output.resolve(),
                profile,
                cargo_lock=cargo_lock.read_bytes(),
                allow_incomplete_license_text=args.allow_incomplete_license_text,
            )
            print("SBOM hash and release profile verified")
            return 0
        if args.wheelhouse is None or args.rust_inventory is None:
            raise SbomError("--wheelhouse and --rust-inventory are required to generate an SBOM")
        wheelhouse = args.wheelhouse.resolve()
        inventory_path = args.rust_inventory.resolve()
        indexer = (args.indexer or root / "tools" / "code-index-mcp" / "target" / "release" / "bsl-indexer.exe").resolve()
        source_commit = args.source_commit
        if source_commit is None:
            source_commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
        if not re.fullmatch(r"[0-9a-f]{40}", source_commit):
            raise SbomError("source commit must be a lowercase 40-character Git SHA")
        python_lock = (root / "requirements-production.lock").resolve()
        wheel = load_wheelhouse(wheelhouse, profile, python_lock)
        rust = load_rust_inventory(
            inventory_path,
            profile=profile,
            cargo_lock=cargo_lock.read_bytes(),
            indexer_sha256=sha_file(indexer),
            source_commit=source_commit,
            allow_incomplete_license_text=args.allow_incomplete_license_text,
        )
        document = build_sbom(
            profile=profile,
            profile_sha256=sha_file(profile_path),
            source_commit=source_commit,
            wheel=wheel,
            rust=rust,
            python_lock=python_lock,
            cargo_lock=cargo_lock,
            indexer=indexer,
        )
        output = args.output.resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        data = (json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
        output.write_bytes(data)
        output.with_name(output.name + ".sha256").write_text(
            f"{sha256(data)}  {output.name}\n",
            encoding="ascii",
            newline="\n",
        )
    except (SbomError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {len(document['components'])} SBOM components to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
