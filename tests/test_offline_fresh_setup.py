# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
# SPDX-License-Identifier: MIT
"""Fresh-only Python setup: tests do not execute a Windows binary."""

import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "scripts/setup_offline_fresh.py"


def sha(data):
    return hashlib.sha256(data).hexdigest()


class FreshSetup(unittest.TestCase):
    def setUp(self):
        if not ENTRY.exists():
            self.fail("Native offline fresh setup entry is absent")
        spec = importlib.util.spec_from_file_location("setup_offline_fresh", ENTRY)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        # Hosted Windows TEMP can use an 8.3 alias. Use the verified checkout
        # spelling for fixtures, not a relaxed production path policy.
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT, prefix="wb-fresh-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "work bench"
        self.root.mkdir()
        self.lock = b"example==1.0 \\\n    --hash=sha256:" + b"a" * 64 + b"\n"
        self.binary = self.root / "tools/code-index-mcp/target/release/bsl-indexer.exe"
        self.binary.parent.mkdir(parents=True)
        self.binary.write_bytes(b"test only")
        self.pin = sha(b"test only")
        self.payload()
        # Prove the baseline is valid before any negative mutation; otherwise
        # a malformed fixture can falsely pass every refusal test.
        self.assertEqual(self.mod.verify_payload(self.root, self.pin)["generation"], self.gen)
        self.mod.assert_fresh(self.root)

    def payload(self):
        root = self.root
        (root / "requirements-production.lock").write_bytes(self.lock)
        files = {
            "example-1.0-py3-none-any.whl": b"test",
            "THIRD_PARTY_PYTHON.json": b"{}",
            "THIRD_PARTY_NOTICES.txt": b"notice",
            "wheelhouse-metadata.json": json.dumps(
                {
                    "schema_version": 1,
                    "python_abi": "cp311",
                    "architecture": "windows-x64",
                    "python": "3.11.9",
                    "lock_file": "requirements-production.lock",
                    "lock_sha256": sha(self.lock),
                    "wheel_count": 1,
                }
            ).encode(),
        }
        manifest = "".join(f"{sha(value)}  {name}\n" for name, value in sorted(files.items())).encode()
        self.gen = sha(manifest)
        self.generation = root / "offline-payloads" / self.gen
        self.wheels = self.generation / "wheelhouse"
        self.wheels.mkdir(parents=True)
        for name, value in files.items():
            (self.wheels / name).write_bytes(value)
        (self.wheels / "SHA256SUMS.txt").write_bytes(manifest)
        (self.generation / "requirements-production.lock").write_bytes(self.lock)
        (root / "offline-payload-request.json").write_text(
            json.dumps(
                {
                    "kind": "1c-workbench-offline-payload-request",
                    "schema_version": 1,
                    "generation": self.gen,
                    "production_lock_sha256": sha(self.lock),
                }
            ),
            encoding="utf-8",
        )

    def test_preflight_accepts_bound_generation(self):
        result = self.mod.verify_payload(self.root, self.pin)
        self.assertEqual(result["generation"], self.gen)
        self.assertEqual(result["lock_sha256"], sha(self.lock))

    def test_short_alias_spelling_refused(self):
        with self.assertRaisesRegex(ValueError, "Unsafe local path component"):
            self.mod.ordinary(self.root / "ALIAS~1", absent=True)

    def test_extra_wheel_rejected(self):
        (self.wheels / "extra.whl").write_bytes(b"extra")
        with self.assertRaises(ValueError):
            self.mod.verify_payload(self.root, self.pin)

    def test_bad_pin_rejected_before_process(self):
        with patch.object(self.mod.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                self.mod.verify_payload(self.root, "0" * 64)
            run.assert_not_called()

    def test_wrong_request_rejected(self):
        (self.root / "offline-payload-request.json").write_text("{}")
        with self.assertRaises(ValueError):
            self.mod.verify_payload(self.root, self.pin)

    def test_direct_url_or_unhashed_lock_rejected(self):
        for lock in (
            b"example @ https://example.invalid/file.whl\n",
            b"example==1.0\n",
            b"--extra-index-url https://example.invalid\n",
        ):
            with self.subTest(lock=lock), self.assertRaises(ValueError):
                self.mod.validate_lock(lock)
        self.mod.validate_lock((ROOT / "requirements-production.lock").read_bytes())

    def test_existing_runtime_or_pending_refused(self):
        for name in (".venv", ".setup-runtime.pending.json", ".setup-runtime-active.json"):
            path = self.root / name
            path.touch()
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.mod.assert_fresh(self.root)
            path.unlink()

    def test_cli_help_works_isolated(self):
        result = subprocess.run([sys.executable, "-I", str(ENTRY), "--help"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--indexer-sha256", result.stdout)

    def fake_command(self, argv, root, *, capture=False):
        if capture:
            return subprocess.CompletedProcess(argv, 0, stdout="code-index 0.45.0\n")
        if "venv" in argv:
            runtime = root / ".venv" / "Scripts"
            runtime.mkdir(parents=True)
            (runtime / "python.exe").write_bytes(b"synthetic")
        return subprocess.CompletedProcess(argv, 0)

    def test_fresh_transaction_commits_only_after_checks(self):
        with patch.object(self.mod, "command", side_effect=self.fake_command) as commands:
            self.mod.execute_fresh(self.root, self.pin, Path(sys.executable))
        self.assertEqual(commands.call_count, 4)
        active = json.loads((self.root / ".setup-runtime-active.json").read_bytes())
        self.assertEqual(active["generation"], self.gen)
        self.assertTrue((self.root / active["committed_journal"]).is_file())
        self.assertFalse((self.root / ".setup-runtime.pending.json").exists())
        with self.assertRaises(ValueError):
            self.mod.execute_fresh(self.root, self.pin, Path(sys.executable))

    def test_mid_transaction_error_retains_pending_without_active(self):
        def fail_pip(argv, root, *, capture=False):
            if "pip" in argv:
                raise subprocess.CalledProcessError(1, argv)
            return self.fake_command(argv, root, capture=capture)

        with patch.object(self.mod, "command", side_effect=fail_pip), self.assertRaises(subprocess.CalledProcessError):
            self.mod.execute_fresh(self.root, self.pin, Path(sys.executable))
        self.assertTrue((self.root / ".setup-runtime.pending.json").is_file())
        self.assertFalse((self.root / ".setup-runtime-active.json").exists())
        self.assertTrue((self.root / ".venv").exists())
        self.assertEqual(self.mod.verify_payload(self.root, self.pin)["generation"], self.gen)

    def test_changed_payload_before_pip_never_invokes_pip(self):
        def mutate_after_venv(argv, root, *, capture=False):
            result = self.fake_command(argv, root, capture=capture)
            if "venv" in argv:
                (self.generation / "requirements-production.lock").write_bytes(b"changed")
            return result

        with patch.object(self.mod, "command", side_effect=mutate_after_venv) as commands, self.assertRaises(ValueError):
            self.mod.execute_fresh(self.root, self.pin, Path(sys.executable))
        self.assertEqual(commands.call_count, 2)
        self.assertFalse((self.root / ".setup-runtime-active.json").exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows exclusive lock")
    def test_lock_is_exclusive(self):
        with self.mod.exclusive_lock(self.root), self.assertRaises(OSError), self.mod.exclusive_lock(self.root):
            self.fail("Second lock was acquired")
        with self.mod.exclusive_lock(self.root):
            self.assertTrue((self.root / ".setup-runtime.lock").is_file())

    def test_manifest_tampering_rejected(self):
        (self.wheels / "example-1.0-py3-none-any.whl").write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            self.mod.verify_payload(self.root, self.pin)


if __name__ == "__main__":
    unittest.main()
