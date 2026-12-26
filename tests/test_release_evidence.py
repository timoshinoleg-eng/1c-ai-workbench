# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT
"""Synthetic tests for the Rust notice inventory and the reproducible SBOM."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parents[1]
RUST_SCRIPT = ROOT / "scripts" / "generate_rust_notices.py"
SBOM_SCRIPT = ROOT / "scripts" / "generate_release_sbom.py"
VERIFY_SCRIPT = ROOT / "scripts" / "verify_release_evidence.py"
PYTHON_SCRIPT = ROOT / "scripts" / "generate_python_wheel_notices.py"
SOURCE = "f" * 40


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write(path: Path, data: str | bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8", newline="\n")
    return path


def profile() -> dict:
    return {
        "schema_version": 1,
        "name": "offline-mvp",
        "package": "bsl-indexer",
        "indexer_features": [],
        "target": "x86_64-pc-windows-msvc",
        "python_abi": "cp311",
        "python_architecture": "windows-x64",
    }


def write_rust_fixture(root: Path) -> tuple[Path, Path, Path, Path, Path]:
    """Build a metadata JSON whose graph has normal, build and dev edges."""

    def package(
        package_id: str,
        name: str,
        version: str,
        *,
        source: str | None = None,
        license_expression: str | None = "MIT OR Apache-2.0",
        directory: str | None = None,
    ) -> dict:
        manifest = root / (directory or f"vendor/{name}-{version}") / "Cargo.toml"
        write(manifest, '[package]\nname = "fixture"\nversion = "0.0.0"\n')
        return {
            "id": package_id,
            "name": name,
            "version": version,
            "source": source,
            "license": license_expression,
            "manifest_path": str(manifest),
        }

    registry = "registry+https://github.com/rust-lang/crates.io-index"
    packages = [
        package("path+bsl-indexer", "bsl-indexer", "0.45.0", license_expression="MIT", directory="source/bsl-indexer"),
        package("path+demo-lib", "demo-lib", "0.1.0", license_expression="MIT", directory="source/demo-lib"),
        package("registry+demo-crate", "demo-crate", "1.0.0", source=registry),
        package("registry+build-helper", "build-helper", "0.2.0", source=registry, license_expression="Apache-2.0"),
        package("registry+dev-only", "dev-only", "9.9.9", source=registry),
    ]
    write(
        root / "vendor" / "demo-crate-1.0.0" / "LICENSE-MIT",
        "Synthetic MIT license fixture for demo-crate.\n",
    )
    write(
        root / "vendor" / "demo-crate-1.0.0" / "LICENSE-APACHE",
        "Synthetic Apache-2.0 license fixture for demo-crate.\n",
    )
    write(
        root / "vendor" / "build-helper-0.2.0" / "LICENSE",
        "Synthetic Apache license fixture for build-helper.\n",
    )
    nodes = [
        {
            "id": "path+bsl-indexer",
            "deps": [
                {"name": "demo-lib", "pkg": "path+demo-lib", "dep_kinds": [{"kind": None, "target": None}]},
                {
                    "name": "build-helper",
                    "pkg": "registry+build-helper",
                    "dep_kinds": [{"kind": "build", "target": None}],
                },
                {"name": "dev-only", "pkg": "registry+dev-only", "dep_kinds": [{"kind": "dev", "target": None}]},
            ],
        },
        {
            "id": "path+demo-lib",
            "deps": [{"name": "demo-crate", "pkg": "registry+demo-crate", "dep_kinds": [{"kind": None, "target": None}]}],
        },
        {"id": "registry+demo-crate", "deps": []},
        {"id": "registry+build-helper", "deps": []},
        {"id": "registry+dev-only", "deps": []},
    ]
    metadata = write(
        root / "fixtures" / "cargo-metadata.json", json.dumps({"packages": packages, "resolve": {"nodes": nodes}})
    )
    write(
        root / "fixtures" / "cargo-tree.txt",
        "\n".join(
            (
                "bsl-indexer v0.45.0 (source/bsl-indexer)",
                "demo-lib v0.1.0 (source/demo-lib)",
                "demo-crate v1.0.0",
                "build-helper v0.2.0",
            )
        )
        + "\n",
    )
    lock = write(
        root / "fixtures" / "Cargo.lock",
        "version = 4\n\n"
        '[[package]]\nname = "demo-crate"\nversion = "1.0.0"\n'
        f"source = \"{registry}\"\nchecksum = \"{'a' * 64}\"\n\n"
        '[[package]]\nname = "build-helper"\nversion = "0.2.0"\n'
        f"source = \"{registry}\"\nchecksum = \"{'b' * 64}\"\n\n"
        '[[package]]\nname = "dev-only"\nversion = "9.9.9"\n'
        f"source = \"{registry}\"\nchecksum = \"{'c' * 64}\"\n",
    )
    profile_path = write(root / "fixtures" / "profile.json", json.dumps(profile()))
    binary = write(root / "fixtures" / "bsl-indexer.exe", b"synthetic binary only; never executed")
    return metadata, lock, profile_path, binary, root / "release-evidence"


def run_rust(
    root: Path,
    metadata: Path,
    lock: Path,
    profile_path: Path,
    binary: Path,
    out: Path,
    *,
    allow_incomplete: bool = False,
    source_commit: str = SOURCE,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(RUST_SCRIPT),
            "--root",
            str(root),
            "--profile",
            str(profile_path),
            "--cargo-lock",
            str(lock),
            "--binary",
            str(binary),
            "--output-dir",
            str(out),
            "--metadata-json",
            str(metadata),
            "--cargo-tree-output",
            str(metadata.parent / "cargo-tree.txt"),
            "--source-commit",
            source_commit,
        ]
        + (["--allow-incomplete-license-text"] if allow_incomplete else []),
        capture_output=True,
        text=True,
        check=False,
    )


def write_wheel(wheelhouse: Path, *, name: str, version: str, license_text: str) -> Path:
    wheel = write(wheelhouse / f"{name}-{version}-py3-none-any.whl", b"")
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(
            f"{name}-{version}.dist-info/METADATA",
            "\n".join(["Metadata-Version: 2.4", f"Name: {name}", f"Version: {version}", "License-Expression: MIT"]) + "\n",
        )
        archive.writestr(f"{name}-{version}.dist-info/licenses/LICENSE", license_text)
    return wheel


def write_wheelhouse(root: Path) -> Path:
    wheelhouse = root / "wheelhouse"
    wheel = write_wheel(wheelhouse, name="demo_py", version="1.0", license_text="Synthetic Python license fixture.\n")
    lock = root / "requirements-production.lock"
    lock.write_bytes(b"synthetic production lock\n")
    result = subprocess.run(
        [sys.executable, str(PYTHON_SCRIPT), str(wheelhouse), "--lock", str(lock)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    del wheel  # Its SHA is already in THIRD_PARTY_PYTHON.json and the manifest.
    write(
        wheelhouse / "wheelhouse-metadata.json",
        json.dumps(
            {
                "schema_version": 1,
                "python": "3.11.9",
                "python_abi": "cp311",
                "architecture": "windows-x64",
                "lock_file": "requirements-production.lock",
                "lock_sha256": sha(lock.read_bytes()),
                "wheel_count": 1,
            }
        ),
    )
    names = sorted(path for path in wheelhouse.iterdir() if path.name != "SHA256SUMS.txt")
    write(
        wheelhouse / "SHA256SUMS.txt",
        "".join(f"{sha(path.read_bytes())}  {path.name}\n" for path in names),
    )
    return wheelhouse


def run_sbom(
    root: Path,
    profile_path: Path,
    wheelhouse: Path,
    inventory: Path,
    lock: Path,
    binary: Path,
    out: Path,
    *,
    allow_incomplete: bool = False,
    source_commit: str = SOURCE,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(SBOM_SCRIPT),
            "--root",
            str(root),
            "--profile",
            str(profile_path),
            "--wheelhouse",
            str(wheelhouse),
            "--rust-inventory",
            str(inventory),
            "--cargo-lock",
            str(lock),
            "--indexer",
            str(binary),
            "--output",
            str(out),
            "--source-commit",
            source_commit,
        ]
        + (["--allow-incomplete-license-text"] if allow_incomplete else []),
        capture_output=True,
        text=True,
        check=False,
    )


def write_aho_corasick_inventory(
    path: Path,
    *,
    real_lock: Path,
    binary: Path,
    checksum: str | None = None,
    name: str | None = None,
    duplicate: bool = False,
) -> None:
    """Build a minimal otherwise-valid inventory from the real aho-corasick lock record."""

    lock_data = tomllib.loads(real_lock.read_text(encoding="utf-8"))
    aho = next(item for item in lock_data["package"] if item["name"] == "aho-corasick" and item["version"] == "1.1.4")
    text = b"Synthetic notice fixture; this is not a license text from a crates.io package.\n"
    write(path.parent / "THIRD_PARTY_RUST.txt", text)
    package = {
        "name": name or aho["name"],
        "version": aho["version"],
        "license": "MIT OR Apache-2.0",
        "license_declared_from": "cargo metadata packages[].license",
        "license_text_status": "included",
        "source": aho["source"],
        "checksum": checksum if checksum is not None else aho["checksum"],
        "license_files": [{"name": "LICENSE-MIT", "sha256": sha(b"synthetic fixture only")}],
    }
    packages = [package, dict(package)] if duplicate else [package]
    inventory = {
        "schema_version": 2,
        "kind": "1c-ai-workbench-rust-license-inventory",
        "package": "bsl-indexer",
        "release_profile": "offline-mvp",
        "indexer_features": [],
        "target": "x86_64-pc-windows-msvc",
        "source_commit": SOURCE,
        "cargo_lock_sha256": sha(real_lock.read_bytes()),
        "binary_sha256": sha(binary.read_bytes()),
        "selection": {
            "method": "cargo-tree-normal-build",
            "edges": ["normal", "build"],
            "target": "x86_64-pc-windows-msvc",
            "tree_output_sha256": "e" * 64,
            "selected_package_count": len(packages),
            "selected_package_keys": [f"{item['name']}@{item['version']}" for item in packages],
            "metadata_nondev_package_count": len(packages),
            "metadata_only_package_count": 0,
        },
        "package_count": len(packages),
        "packages": packages,
        "metadata_only_packages": [],
        "license_text_complete": True,
        "license_text_missing_count": 0,
        "license_text_missing": [],
        "text_file": "THIRD_PARTY_RUST.txt",
        "text_sha256": sha(text),
    }
    write(path, json.dumps(inventory))


class ReleaseEvidenceTests(unittest.TestCase):
    def test_offline_license_pins_and_notice_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata, lock, profile_path, binary, out = write_rust_fixture(root)
            scripts = root / "scripts"
            scripts.mkdir()
            shutil.copy(RUST_SCRIPT, scripts)
            shutil.copy(ROOT / "scripts/rust_license_evidence.py", scripts)
            store = scripts / "license-evidence"
            shutil.copytree(ROOT / "scripts/license-evidence", store)
            entry = next(row for row in json.loads((store / "index.json").read_bytes()) if row["name"] == "tree-sitter")
            tree = metadata.parent / "cargo-tree.txt"
            originals = {path: path.read_text(encoding="utf-8") for path in (metadata, lock, tree)}

            def generate(version=entry["version"], checksum=entry["checksum"]):
                for path, text in originals.items():
                    text = text.replace("build-helper", "tree-sitter").replace("0.2.0", version)
                    path.write_text(text.replace("b" * 64, checksum), encoding="utf-8")
                return run_rust(root, metadata, lock, profile_path, binary, out)

            for bad in ({"checksum": "0" * 64}, {"version": "0.25.11"}):
                self.assertIn("identity mismatch", generate(**bad).stderr)
            result = generate()
            self.assertEqual(result.returncode, 0, result.stderr)
            inventory = out / "THIRD_PARTY_RUST.json"
            notice = out / "THIRD_PARTY_RUST.txt"
            document = json.loads(inventory.read_bytes())
            package = next(p for p in document["packages"] if p["name"] == "tree-sitter")
            self.assertEqual([item["name"] for item in package["license_files"]], ["LICENSE", "lib/src/unicode/LICENSE"])
            wheelhouse = write_wheelhouse(root)
            output = out / "RELEASE_SBOM.cdx.json"

            def build():
                return run_sbom(root, profile_path, wheelhouse, inventory, lock, binary, output)

            built = build()
            self.assertEqual(built.returncode, 0, built.stderr)
            original = notice.read_bytes()
            unicode_text = (store / "tree-sitter/lib/src/unicode/LICENSE").read_bytes()
            self.assertIn(unicode_text, original)
            notice.unlink()
            check = subprocess.run(
                [
                    sys.executable,
                    str(SBOM_SCRIPT),
                    "--verify-only",
                    "--output",
                    str(output),
                    "--cargo-lock",
                    str(lock),
                    "--profile",
                    str(profile_path),
                ],
                capture_output=True,
            )
            self.assertNotEqual(check.returncode, 0)
            for replacement in (b"", unicode_text + unicode_text, b"X" + unicode_text[1:]):
                notice.write_bytes(original.replace(unicode_text, replacement))
                document["text_sha256"] = sha(notice.read_bytes())
                inventory.write_bytes(json.dumps(document).encode())
                self.assertIn("notice bytes mismatch", build().stderr)
            notice.write_bytes(original)
            document["text_sha256"] = sha(original)
            package["license_files"][0]["sha256"] = "0" * 64
            inventory.write_bytes(json.dumps(document).encode())
            self.assertIn("license files mismatch", build().stderr)

            for path in (store / "tree-sitter/LICENSE", store / "index.json"):
                path.write_bytes(path.read_bytes() + b"X")
                result = subprocess.run(
                    [
                        sys.executable,
                        str(scripts / RUST_SCRIPT.name),
                        "--metadata-json",
                        str(metadata),
                        "--cargo-tree-output",
                        str(tree),
                        "--cargo-lock",
                        str(lock),
                        "--binary",
                        str(binary),
                        "--output-dir",
                        str(out),
                        "--profile",
                        str(profile_path),
                        "--source-commit",
                        SOURCE,
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertIn("mismatch", result.stderr)
                path.write_bytes(path.read_bytes()[:-1])

    def test_rust_notices_come_from_the_resolved_metadata_and_are_reproducible(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata, lock, profile_path, binary, out = write_rust_fixture(root)
            first = run_rust(root, metadata, lock, profile_path, binary, out)
            self.assertEqual(first.returncode, 0, first.stderr)
            inventory = json.loads((out / "THIRD_PARTY_RUST.json").read_text(encoding="utf-8"))
            names = {item["name"] for item in inventory["packages"]}
            self.assertEqual(names, {"demo-crate", "build-helper"})
            self.assertEqual(inventory["package_count"], 2)
            self.assertEqual(inventory["schema_version"], 2)
            self.assertEqual(inventory["selection"]["method"], "cargo-tree-normal-build")
            self.assertEqual(inventory["selection"]["selected_package_count"], 2)
            self.assertEqual(inventory["selection"]["metadata_nondev_package_count"], 2)
            self.assertEqual(inventory["selection"]["metadata_only_package_count"], 0)
            self.assertTrue(inventory["license_text_complete"])
            self.assertEqual(inventory["indexer_features"], [])
            self.assertEqual(inventory["binary_sha256"], sha(binary.read_bytes()))
            self.assertEqual(inventory["cargo_lock_sha256"], sha(lock.read_bytes()))
            crate = next(item for item in inventory["packages"] if item["name"] == "demo-crate")
            self.assertEqual(crate["checksum"], "a" * 64)
            self.assertEqual({entry["name"] for entry in crate["license_files"]}, {"LICENSE-APACHE", "LICENSE-MIT"})
            notices = (out / "THIRD_PARTY_RUST.txt").read_text(encoding="utf-8")
            self.assertIn("demo-crate 1.0.0", notices)
            self.assertIn("Synthetic MIT license fixture for demo-crate.", notices)
            self.assertNotIn("dev-only", notices)
            self.assertEqual(sha((out / "THIRD_PARTY_RUST.txt").read_bytes()), inventory["text_sha256"])

            first_json = (out / "THIRD_PARTY_RUST.json").read_bytes()
            first_text = (out / "THIRD_PARTY_RUST.txt").read_bytes()
            second = run_rust(root, metadata, lock, profile_path, binary, out)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual((out / "THIRD_PARTY_RUST.json").read_bytes(), first_json)
            self.assertEqual((out / "THIRD_PARTY_RUST.txt").read_bytes(), first_text)

    def test_rust_notices_fail_closed_without_actual_license_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata, lock, profile_path, binary, out = write_rust_fixture(root)
            payload = json.loads(metadata.read_text(encoding="utf-8"))
            crate = next(item for item in payload["packages"] if item["name"] == "demo-crate")
            crate["license"] = None
            (Path(crate["manifest_path"]).parent / "LICENSE-MIT").unlink()
            (Path(crate["manifest_path"]).parent / "LICENSE-APACHE").unlink()
            metadata.write_text(json.dumps(payload), encoding="utf-8")
            result = run_rust(root, metadata, lock, profile_path, binary, out)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("no license evidence", result.stderr)
            self.assertFalse((out / "THIRD_PARTY_RUST.json").exists())

    def test_incomplete_license_text_is_explicit_and_requires_test_only_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata, lock, profile_path, binary, evidence = write_rust_fixture(root)
            payload = json.loads(metadata.read_text(encoding="utf-8"))
            helper = next(item for item in payload["packages"] if item["name"] == "build-helper")
            (Path(helper["manifest_path"]).parent / "LICENSE").unlink()
            metadata.write_text(json.dumps(payload), encoding="utf-8")

            denied = run_rust(root, metadata, lock, profile_path, binary, evidence)
            self.assertNotEqual(denied.returncode, 0)
            self.assertIn("incomplete license text", denied.stderr)
            self.assertFalse((evidence / "THIRD_PARTY_RUST.json").exists())

            allowed = run_rust(root, metadata, lock, profile_path, binary, evidence, allow_incomplete=True)
            self.assertEqual(allowed.returncode, 0, allowed.stderr)
            inventory = json.loads((evidence / "THIRD_PARTY_RUST.json").read_text(encoding="utf-8"))
            self.assertFalse(inventory["license_text_complete"])
            self.assertEqual(inventory["license_text_missing_count"], 1)
            missing = inventory["license_text_missing"][0]
            self.assertEqual((missing["name"], missing["version"]), ("build-helper", "0.2.0"))
            self.assertEqual(missing["declared_license"], "Apache-2.0")
            self.assertIn("cargo metadata", missing["declared_by"])
            self.assertIn("LICENSE", missing["searched"])
            helper_record = next(item for item in inventory["packages"] if item["name"] == "build-helper")
            self.assertEqual(helper_record["license_text_status"], "missing")
            self.assertEqual(helper_record["license_files"], [])
            notices = (evidence / "THIRD_PARTY_RUST.txt").read_text(encoding="utf-8")
            self.assertIn("License text: MISSING (no full text file found; text not invented)", notices)
            self.assertIn("License text complete: false", notices)
            self.assertIn("Selected packages without full license text: 1", notices)

            wheelhouse = write_wheelhouse(root)
            output = evidence / "RELEASE_SBOM.cdx.json"
            denied_sbom = run_sbom(root, profile_path, wheelhouse, evidence / "THIRD_PARTY_RUST.json", lock, binary, output)
            self.assertNotEqual(denied_sbom.returncode, 0)
            self.assertIn("incomplete license text", denied_sbom.stderr)
            allowed_sbom = run_sbom(
                root,
                profile_path,
                wheelhouse,
                evidence / "THIRD_PARTY_RUST.json",
                lock,
                binary,
                output,
                allow_incomplete=True,
            )
            self.assertEqual(allowed_sbom.returncode, 0, allowed_sbom.stderr)
            sbom = json.loads(output.read_text(encoding="utf-8"))
            properties = {item["name"]: item["value"] for item in sbom["metadata"]["properties"]}
            self.assertEqual(properties["1c-ai-workbench:license_text_complete"], "false")
            self.assertEqual(properties["1c-ai-workbench:license_text_missing_count"], "1")
            helper_component = next(
                item for item in sbom["components"] if item["name"] == "build-helper" and item["version"] == "0.2.0"
            )
            component_properties = {item["name"]: item["value"] for item in helper_component["properties"]}
            self.assertEqual(component_properties["1c-ai-workbench:license_text_status"], "missing")
            production_check = subprocess.run(
                [
                    sys.executable,
                    str(SBOM_SCRIPT),
                    "--verify-only",
                    "--cargo-lock",
                    str(lock),
                    "--profile",
                    str(profile_path),
                    "--output",
                    str(output),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(production_check.returncode, 0)
            self.assertIn("incomplete license text", production_check.stderr)
            test_only_check = subprocess.run(
                [
                    sys.executable,
                    str(SBOM_SCRIPT),
                    "--verify-only",
                    "--cargo-lock",
                    str(lock),
                    "--profile",
                    str(profile_path),
                    "--output",
                    str(output),
                    "--allow-incomplete-license-text",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(test_only_check.returncode, 0, test_only_check.stderr)

    def test_metadata_only_packages_are_marked_not_selected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata, lock, profile_path, binary, out = write_rust_fixture(root)
            payload = json.loads(metadata.read_text(encoding="utf-8"))
            payload["packages"].append(
                {
                    "id": "registry+meta-extra",
                    "name": "meta-extra",
                    "version": "3.0.0",
                    "source": "registry+https://github.com/rust-lang/crates.io-index",
                    "license": "MIT",
                    "manifest_path": str(root / "vendor" / "meta-extra-3.0.0" / "Cargo.toml"),
                }
            )
            root_node = next(node for node in payload["resolve"]["nodes"] if node["id"] == "path+bsl-indexer")
            root_node["deps"].append(
                {
                    "name": "meta-extra",
                    "pkg": "registry+meta-extra",
                    "dep_kinds": [{"kind": None, "target": None}],
                }
            )
            payload["resolve"]["nodes"].append({"id": "registry+meta-extra", "deps": []})
            metadata.write_text(json.dumps(payload), encoding="utf-8")
            lock.write_text(
                lock.read_text(encoding="utf-8")
                + '\n[[package]]\nname = "meta-extra"\nversion = "3.0.0"\n'
                + 'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
                + f"checksum = \"{'d' * 64}\"\n",
                encoding="utf-8",
            )
            result = run_rust(root, metadata, lock, profile_path, binary, out)
            self.assertEqual(result.returncode, 0, result.stderr)
            inventory = json.loads((out / "THIRD_PARTY_RUST.json").read_text(encoding="utf-8"))
            self.assertEqual(inventory["package_count"], 2)
            self.assertEqual(inventory["selection"]["metadata_nondev_package_count"], 3)
            self.assertEqual(inventory["selection"]["metadata_only_package_count"], 1)
            self.assertEqual(
                inventory["metadata_only_packages"],
                [
                    {
                        "name": "meta-extra",
                        "version": "3.0.0",
                        "source": "registry+https://github.com/rust-lang/crates.io-index",
                        "checksum": "d" * 64,
                        "selected": False,
                        "reason": "outside cargo tree selection (normal,build)",
                    }
                ],
            )
            self.assertNotIn("meta-extra", {item["name"] for item in inventory["packages"]})
            notices = (out / "THIRD_PARTY_RUST.txt").read_text(encoding="utf-8")
            self.assertIn("Metadata-only packages outside the selected cargo-tree graph", notices)
            self.assertIn("meta-extra 3.0.0", notices)

    def test_sbom_rejects_real_aho_corasick_checksum_substitution_without_lock_change(self) -> None:
        real_lock = ROOT / "tools" / "code-index-mcp" / "Cargo.lock"
        lock_data = tomllib.loads(real_lock.read_text(encoding="utf-8"))
        aho = next(item for item in lock_data["package"] if item["name"] == "aho-corasick" and item["version"] == "1.1.4")
        self.assertEqual(aho["checksum"], "ddd31a130427c27518df266943a5308ed92d4b226cc639f5a8f1002816174301")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile_path = write(root / "profile.json", json.dumps(profile()))
            wheelhouse = write_wheelhouse(root)
            binary = write(root / "bsl-indexer.exe", b"synthetic binary only; never executed")
            evidence = root / "release-evidence"
            inventory_path = evidence / "THIRD_PARTY_RUST.json"
            write_aho_corasick_inventory(inventory_path, real_lock=real_lock, binary=binary, checksum="0" * 64)
            result = run_sbom(
                root, profile_path, wheelhouse, inventory_path, real_lock, binary, evidence / "RELEASE_SBOM.cdx.json"
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Cargo.lock", result.stderr)
            self.assertIn("checksum", result.stderr)
            self.assertFalse((evidence / "RELEASE_SBOM.cdx.json").exists())

    def test_sbom_rejects_unknown_and_duplicate_rust_package_records(self) -> None:
        real_lock = ROOT / "tools" / "code-index-mcp" / "Cargo.lock"
        for label, changes in (
            ("unknown", {"name": "package-not-in-cargo-lock"}),
            ("duplicate", {"duplicate": True}),
        ):
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                profile_path = write(root / "profile.json", json.dumps(profile()))
                wheelhouse = write_wheelhouse(root)
                binary = write(root / "bsl-indexer.exe", b"synthetic binary only; never executed")
                evidence = root / "release-evidence"
                inventory_path = evidence / "THIRD_PARTY_RUST.json"
                write_aho_corasick_inventory(inventory_path, real_lock=real_lock, binary=binary, **changes)
                result = run_sbom(
                    root, profile_path, wheelhouse, inventory_path, real_lock, binary, evidence / "RELEASE_SBOM.cdx.json"
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Cargo.lock" if label == "unknown" else "duplicate", result.stderr)

    def test_sbom_binds_actual_wheels_and_rust_inventory_and_has_a_checked_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata, lock, profile_path, binary, evidence = write_rust_fixture(root)
            rust = run_rust(root, metadata, lock, profile_path, binary, evidence)
            self.assertEqual(rust.returncode, 0, rust.stderr)
            wheelhouse = write_wheelhouse(root)
            output = evidence / "RELEASE_SBOM.cdx.json"
            result = run_sbom(root, profile_path, wheelhouse, evidence / "THIRD_PARTY_RUST.json", lock, binary, output)
            self.assertEqual(result.returncode, 0, result.stderr)
            sbom = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(sbom["bomFormat"], "CycloneDX")
            self.assertEqual(sbom["specVersion"], "1.5")
            properties = {item["name"]: item["value"] for item in sbom["metadata"]["properties"]}
            self.assertEqual(properties["1c-ai-workbench:release_profile"], "offline-mvp")
            self.assertEqual(properties["1c-ai-workbench:indexer_features"], "none")
            self.assertEqual(properties["1c-ai-workbench:target"], "x86_64-pc-windows-msvc")
            self.assertEqual(properties["1c-ai-workbench:source_commit"], SOURCE)
            self.assertEqual(properties["1c-ai-workbench:cargo_lock_sha256"], sha(lock.read_bytes()))
            self.assertEqual(properties["1c-ai-workbench:indexer_sha256"], sha(binary.read_bytes()))
            self.assertEqual(properties["1c-ai-workbench:license_text_complete"], "true")
            self.assertEqual(properties["1c-ai-workbench:license_text_missing_count"], "0")
            names = {(item["name"], item["version"]) for item in sbom["components"]}
            self.assertEqual(names, {("demo-crate", "1.0.0"), ("build-helper", "0.2.0"), ("demo_py", "1.0")})
            self.assertTrue(all(len(item["hashes"][0]["content"]) == 64 for item in sbom["components"]))
            sidecar = output.with_name(output.name + ".sha256")
            self.assertEqual(sidecar.read_text(encoding="ascii"), f"{sha(output.read_bytes())}  {output.name}\n")
            self.assertEqual(sha(output.read_bytes()), sha(output.read_bytes()))

            before = output.read_bytes()
            checked = subprocess.run(
                [
                    sys.executable,
                    str(SBOM_SCRIPT),
                    "--verify-only",
                    "--cargo-lock",
                    str(lock),
                    "--profile",
                    str(profile_path),
                    "--output",
                    str(output),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(checked.returncode, 0, checked.stderr)
            self.assertEqual(output.read_bytes(), before)
            sidecar.write_text("0" * 64 + f"  {output.name}\n", encoding="ascii")
            invalid = subprocess.run(
                [
                    sys.executable,
                    str(SBOM_SCRIPT),
                    "--verify-only",
                    "--cargo-lock",
                    str(lock),
                    "--profile",
                    str(profile_path),
                    "--output",
                    str(output),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(invalid.returncode, 0)

    def test_sbom_refuses_a_changed_distributed_wheel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata, lock, profile_path, binary, evidence = write_rust_fixture(root)
            rust = run_rust(root, metadata, lock, profile_path, binary, evidence)
            self.assertEqual(rust.returncode, 0, rust.stderr)
            wheelhouse = write_wheelhouse(root)
            wheel = next(wheelhouse.glob("*.whl"))
            wheel.write_bytes(wheel.read_bytes() + b"tamper")
            result = run_sbom(
                root,
                profile_path,
                wheelhouse,
                evidence / "THIRD_PARTY_RUST.json",
                lock,
                binary,
                evidence / "RELEASE_SBOM.cdx.json",
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("wheelhouse", result.stderr.lower())

    def test_publication_verifier_binds_sbom_hashes_to_candidate_and_frozen_blobs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata, lock, profile_path, binary, evidence = write_rust_fixture(root)
            wheelhouse = write_wheelhouse(root)
            config_dir = root / "configs"
            config_dir.mkdir()
            shutil.copyfile(profile_path, config_dir / "offline-mvp-release.json")
            tools_dir = root / "tools" / "code-index-mcp"
            tools_dir.mkdir(parents=True)
            scripts = root / "scripts"
            scripts.mkdir()
            shutil.copy(VERIFY_SCRIPT, scripts)
            shutil.copy(SBOM_SCRIPT, scripts)
            store = scripts / "license-evidence"
            shutil.copytree(ROOT / "scripts/license-evidence", store)
            index = store / "index.json"
            rows = json.loads(index.read_bytes())
            entry = next(row for row in rows if row["name"] == "tree-sitter" and row["path"] == "LICENSE")
            for path in (metadata, lock, metadata.parent / "cargo-tree.txt"):
                text = path.read_text(encoding="utf-8").replace("build-helper", "tree-sitter")
                path.write_bytes(text.replace("0.2.0", entry["version"]).replace("b" * 64, entry["checksum"]).encode())
            shutil.copyfile(lock, tools_dir / "Cargo.lock")
            module = scripts / "rust_license_evidence.py"
            module_source = (ROOT / "scripts" / module.name).read_bytes()
            module.write_bytes(module_source + b'\nraise RuntimeError("candidate module must never execute")\n')
            write(root / ".gitattributes", "scripts/license-evidence/** -text\n")
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "add",
                    ".gitattributes",
                    "scripts/license-evidence",
                    "scripts/rust_license_evidence.py",
                    "requirements-production.lock",
                    "tools/code-index-mcp/Cargo.lock",
                    "configs/offline-mvp-release.json",
                ],
                check=True,
            )
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "-q",
                    "-m",
                    "frozen fixture",
                ],
                check=True,
            )
            commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
            rust = run_rust(root, metadata, lock, profile_path, binary, evidence, source_commit=commit)
            self.assertEqual(rust.returncode, 0, rust.stderr)
            sbom = evidence / "RELEASE_SBOM.cdx.json"
            built = run_sbom(
                root,
                profile_path,
                wheelhouse,
                evidence / "THIRD_PARTY_RUST.json",
                lock,
                binary,
                sbom,
                source_commit=commit,
            )
            self.assertEqual(built.returncode, 0, built.stderr)
            candidate = root / "candidate"
            candidate.mkdir()
            for source in (
                binary,
                evidence / "THIRD_PARTY_RUST.json",
                evidence / "THIRD_PARTY_RUST.txt",
                evidence / "RELEASE_SBOM.cdx.json",
                evidence / "RELEASE_SBOM.cdx.json.sha256",
                wheelhouse / "THIRD_PARTY_PYTHON.json",
                wheelhouse / "THIRD_PARTY_NOTICES.txt",
                wheelhouse / "SHA256SUMS.txt",
                wheelhouse / "wheelhouse-metadata.json",
            ):
                shutil.copyfile(source, candidate / source.name)

            def check(commit_sha: str = commit) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [
                        sys.executable,
                        str(scripts / VERIFY_SCRIPT.name),
                        "--candidate-dir",
                        str(candidate),
                        "--repo-root",
                        str(root),
                        "--commit",
                        commit_sha,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )

            # X is historical. Run current policy code at Y, then corrupt the working copy.
            pin = sha(index.read_bytes())
            data = b"Synthetic replacement in Y"
            license_file = scripts / entry["local_file"]
            license_file.write_bytes(data)
            entry["sha256"] = sha(data)
            entry["git_blob_sha1"] = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
            index.write_bytes(json.dumps(rows).encode())
            module.write_bytes(module_source.replace(pin.encode(), sha(index.read_bytes()).encode()))
            subprocess.run(
                ["git", "add", "scripts/license-evidence", "scripts/rust_license_evidence.py"], cwd=root, check=True
            )
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "-qm",
                    "review Y",
                ],
                cwd=root,
                check=True,
            )
            review_y = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
            current = check()
            self.assertEqual(current.returncode, 0, current.stderr)
            license_file.write_bytes(b"uncommitted tampering")
            index.write_bytes(b"[]")
            accepted = check()
            self.assertEqual(accepted.returncode, 0, accepted.stderr)
            for filename, expected_error in (
                ("bsl-indexer.exe", "indexer_sha256"),
                ("THIRD_PARTY_RUST.txt", "rust_notices_sha256"),
                ("THIRD_PARTY_NOTICES.txt", "python_notices_sha256"),
            ):
                with self.subTest(filename):
                    path = candidate / filename
                    original = path.read_bytes()
                    path.write_bytes(original + b"tampered")
                    rejected = check()
                    self.assertNotEqual(rejected.returncode, 0)
                    self.assertIn(expected_error, rejected.stderr)
                    path.write_bytes(original)

            # A later frozen Python lock is not the lock the SBOM was generated
            # against, even if the SBOM's own source_commit is rewritten.
            subprocess.run(
                ["git", "restore", "--source", commit, "--staged", "--worktree", "scripts/license-evidence"],
                cwd=root,
                check=True,
            )
            subprocess.run(
                ["git", "restore", "--source", commit, "--staged", "scripts/rust_license_evidence.py"], cwd=root, check=True
            )
            (root / "requirements-production.lock").write_bytes(b"later frozen lock\n")
            subprocess.run(
                ["git", "-C", str(root), "add", "requirements-production.lock"],
                check=True,
            )
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "-q",
                    "-m",
                    "later lock",
                ],
                check=True,
            )
            later_commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
            # Even if all outer hashes are recomputed, X cannot be presented as Y.
            for target, error in ((review_y, "Rust license provenance mismatch"), (later_commit, "python_lock_sha256")):
                candidate_sbom = candidate / "RELEASE_SBOM.cdx.json"
                document = json.loads(candidate_sbom.read_text(encoding="utf-8"))
                candidate_inventory = candidate / "THIRD_PARTY_RUST.json"
                inventory = json.loads(candidate_inventory.read_bytes())
                inventory["source_commit"] = target
                candidate_inventory.write_bytes(json.dumps(inventory).encode())
                for item in document["metadata"]["properties"]:
                    if item["name"] == "1c-ai-workbench:rust_inventory_sha256":
                        item["value"] = sha(candidate_inventory.read_bytes())
                    if item["name"] == "1c-ai-workbench:source_commit":
                        item["value"] = target
                candidate_sbom.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                candidate_sbom.with_name(candidate_sbom.name + ".sha256").write_text(
                    f"{sha(candidate_sbom.read_bytes())}  {candidate_sbom.name}\n", encoding="ascii"
                )
                mismatch = check(target)
                self.assertNotEqual(mismatch.returncode, 0)
                self.assertIn(error, mismatch.stderr)


if __name__ == "__main__":
    unittest.main()
