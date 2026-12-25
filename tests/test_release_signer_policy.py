# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT
"""Exercise the allowed-signer policy with synthetic identities only."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "release_signer_policy.ps1"


def ps_quote(value: Path) -> str:
    return "'" + str(value).replace("'", "''") + "'"


@unittest.skipUnless(sys.platform == "win32" and shutil.which("powershell.exe"), "requires Windows PowerShell")
class ReleaseSignerPolicyTests(unittest.TestCase):
    def run_probe(self, policy: dict) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            policy_path = root / "allowed-signers.json"
            policy_path.write_text(json.dumps(policy), encoding="utf-8")
            probe = root / "probe.ps1"
            probe.write_text(
                "\n".join(
                    [
                        "$ErrorActionPreference = 'Stop'",
                        f". {ps_quote(HELPER)}",
                        f"$policy = Read-ReleaseSignerPolicy -Path {ps_quote(policy_path)}",
                        "$sig = [pscustomobject]@{",
                        "  Status = 'Valid'",
                        "  SignerCertificate = [pscustomobject]@{",
                        "    Subject = 'CN=Approved Fixture'; Issuer = 'CN=Fixture CA'; Thumbprint = '" + "A" * 40 + "'",
                        "  }",
                        "  TimeStamperCertificate = [pscustomobject]@{ Subject = 'CN=Fixture TSA' }",
                        "}",
                        "$certResult = Assert-ReleaseCertificate -Certificate $sig.SignerCertificate -Policy $policy -Label 'fixture certificate'",
                        "if ($certResult.thumbprint -ne '" + "A" * 40 + "') { throw 'Wrong matched certificate' }",
                        "$result = Assert-ReleaseSigner -Signature $sig -Policy $policy -Label 'fixture'",
                        "if ($result.thumbprint -ne '" + "A" * 40 + "') { throw 'Wrong matched signer' }",
                        "Write-Output 'SIGNER_ALLOWED'",
                        "Write-Output 'CERTIFICATE_ALLOWED'",
                    ]
                )
                + "\n",
                encoding="utf-8-sig",
            )
            return subprocess.run(
                ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(probe)],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=30,
                check=False,
            )

    def test_empty_policy_and_unknown_identity_fail_closed(self) -> None:
        empty = self.run_probe({"schema_version": 1, "allowed_signers": []})
        self.assertNotEqual(empty.returncode, 0)
        other = self.run_probe(
            {
                "schema_version": 1,
                "allowed_signers": [
                    {
                        "subject": "CN=Somebody Else",
                        "issuer": "CN=Fixture CA",
                        "thumbprint": "B" * 40,
                    }
                ],
            }
        )
        self.assertNotEqual(other.returncode, 0)

    def test_exact_policy_identity_is_accepted(self) -> None:
        result = self.run_probe(
            {
                "schema_version": 1,
                "allowed_signers": [
                    {
                        "subject": "CN=Approved Fixture",
                        "issuer": "CN=Fixture CA",
                        "thumbprint": "A" * 40,
                    }
                ],
            }
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SIGNER_ALLOWED", result.stdout)
        self.assertIn("CERTIFICATE_ALLOWED", result.stdout)


if __name__ == "__main__":
    unittest.main()
