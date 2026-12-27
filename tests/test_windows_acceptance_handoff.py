# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Artifact identity contract. Does not launch Windows processes."""

import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("handoff", Path(__file__).with_name("windows_acceptance_handoff.py"))
handoff = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(handoff)


class AcceptanceHandoffTests(unittest.TestCase):
    def test_file_identity_rejects_changed_bytes_even_when_name_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "fixture.xml"
            file.write_bytes(b"original")
            identity = handoff.file_identity(file)
            self.assertEqual(identity["sha256"], handoff.sha256(file))
            file.write_bytes(b"modified")
            with self.assertRaises(ValueError):
                handoff.check_identity(file, identity)

    def test_installed_script_identity_is_checked_not_only_inner_binary(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            installed = root / "scripts"
            installed.mkdir()
            manifest = {}
            for rel in handoff.INSTALLED_SCRIPTS:
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(rel.encode("utf-8"))
                manifest[rel] = handoff.file_identity(target)
            handoff.check_installed_scripts(root, manifest)
            for rel in (
                "scripts/passport_procedure_identity.py",
                "scripts/register_declaration_evidence.py",
                "scripts/35_finalize_operator_passport.py",
                "START_HERE.md",
                "prototypes/workbench-desktop/decision-core.js",
                "prototypes/workbench-desktop/review-core.js",
                "prototypes/workbench-desktop/review.js",
                "prototypes/workbench-desktop/review.html",
            ):
                self.assertIn(rel, manifest)
                missing = dict(manifest)
                missing.pop(rel)
                with self.assertRaises(ValueError):
                    handoff.check_installed_scripts(root, missing)
            (root / "scripts/34_collect_passport_review.ps1").write_text("modified")
            with self.assertRaises(ValueError):
                handoff.check_installed_scripts(root, manifest)

    def test_fixture_rejects_unlisted_file(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            root.joinpath("Configuration.xml").write_text("fixture")
            manifest = {"Configuration.xml": handoff.file_identity(root / "Configuration.xml")}
            handoff.check_fixture(root, manifest)
            root.joinpath("unexpected.xml").write_text("unlisted")
            with self.assertRaises(ValueError):
                handoff.check_fixture(root, manifest)

    def test_release_evidence_if_present_is_checked_by_name_and_hash(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            manifest = {}
            for name in handoff.RELEASE_EVIDENCE:
                root.joinpath(name).write_bytes(name.encode("utf-8"))
                manifest[name] = handoff.sha256(root / name)
            handoff.check_release_evidence(root, manifest)
            root.joinpath(handoff.RELEASE_EVIDENCE[0]).write_bytes(b"changed")
            with self.assertRaises(ValueError):
                handoff.check_release_evidence(root, manifest)

    def test_installed_generation_requires_committed_matching_runtime(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            lock = b"synthetic lock"
            manifest = b"synthetic manifest"
            (root / "lock.tmp").write_bytes(lock)
            (root / "manifest.tmp").write_bytes(manifest)
            lock_sha = handoff.sha256(root / "lock.tmp")
            generation = handoff.sha256(root / "manifest.tmp")
            payload = root / "offline-payloads" / generation
            (payload / "wheelhouse").mkdir(parents=True)
            (payload / "wheelhouse/SHA256SUMS.txt").write_bytes(manifest)
            (payload / "requirements-production.lock").write_bytes(lock)
            (root / "requirements-production.lock").write_bytes(lock)
            request = {
                "schema_version": 1,
                "kind": "1c-workbench-offline-payload-request",
                "generation": generation,
                "production_lock_sha256": lock_sha,
            }
            active = {
                "schema_version": 1,
                "kind": "1c-workbench-active-runtime",
                "mode": "offline-versioned",
                "generation": generation,
                "lock_sha256": lock_sha,
                "wheelhouse_manifest_sha256": generation,
            }
            (root / "offline-payload-request.json").write_text(json.dumps(request))
            active["installed_root_lock_sha256"] = lock_sha
            active["installer_request_sha256"] = handoff.sha256(root / "offline-payload-request.json")
            (root / ".setup-runtime-active.json").write_text(json.dumps(active))
            evidence = {"wheelhouse_manifest_sha256": generation, "production_lock_sha256": lock_sha}
            handoff.verify_installed_wheelhouse_generation(root, evidence)
            active["generation"] = "f" * 64
            (root / ".setup-runtime-active.json").write_text(json.dumps(active))
            with self.assertRaises(ValueError):
                handoff.verify_installed_wheelhouse_generation(root, evidence)

    def test_stage_and_verify_binds_exact_git_blobs_and_package_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            work = Path(d)
            repo = work / "repo"
            repo.mkdir()
            paths = [
                *handoff.INSTALLED_SCRIPTS,
                handoff.SOURCE_HARNESS,
                f"{handoff.SOURCE_FIXTURE}/Configuration.xml",
            ]
            for rel in paths:
                target = repo / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(rel.encode("utf-8"))
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "core.autocrlf", "false"], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo),
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "commit",
                    "-qm",
                    "fixture",
                ],
                check=True,
            )
            head = handoff.git(repo, "rev-parse", "HEAD").decode().strip()
            tree = handoff.git(repo, "rev-parse", "HEAD^{tree}").decode().strip()
            artifact = work / "handoff"
            artifact.mkdir()
            packages = []
            for filename in handoff.PACKAGE_NAMES:
                package = artifact / filename
                package.write_bytes(b"NOT AN EXECUTABLE")
                packages.append({"name": filename, "sha256": handoff.sha256(package)})
            wheel_metadata = artifact / "wheelhouse-metadata.json"
            wheel_metadata.write_text(
                json.dumps(
                    {
                        "python_abi": "cp311",
                        "architecture": "windows-x64",
                        "lock_sha256": "a" * 64,
                    }
                )
            )
            wheel_manifest = artifact / "wheelhouse-SHA256SUMS.txt"
            wheel_manifest.write_text(f"{handoff.sha256(wheel_metadata)}  wheelhouse-metadata.json\n")
            evidence = {
                "schema_version": 1,
                "purpose": "unsigned-test-only-not-production",
                "intended_head": head,
                "tested_checkout": head,
                "tested_tree": tree,
                "run_id": "123",
                "python_abi": "cp311",
                "architecture": "windows-x64",
                "runner_install_upgrade_uninstall_pass": True,
                "independent_disconnected_install": "NOT_RUN",
                "real_1c": "NOT_RUN",
                "packages": packages,
                "production_lock_sha256": "a" * 64,
                "wheelhouse_manifest_sha256": handoff.sha256(wheel_manifest),
            }
            (artifact / "installer-evidence.json").write_text(json.dumps(evidence))
            handoff.stage(repo, artifact)
            saved = handoff.verify(artifact, head, tree, "123")
            self.assertIn("Configuration.xml", saved["acceptance"]["fixture"])
            with self.assertRaises(ValueError):
                handoff.verify(artifact, head, tree, "wrong-run")
            (artifact / packages[0]["name"]).write_bytes(b"CHANGED")
            with self.assertRaises(ValueError):
                handoff.verify(artifact, head, tree, "123")


if __name__ == "__main__":
    unittest.main()
