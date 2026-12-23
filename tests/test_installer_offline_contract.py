"""Static package contract checks (not an Inno/Windows execution test)."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI_FOLDER = r"prototypes\workbench-desktop"
UI_FILES = {
    "index.html",
    "review.html",
    "shell-theme.css",
    "shell-theme.js",
    "review.css",
    "review-core.js",
    "decision-core.js",
    "review.js",
}


def read(path):
    return (ROOT / path).read_text(encoding="utf-8-sig")


class InstallerOfflineContract(unittest.TestCase):
    def test_runtime_ui_is_explicit_and_complete(self):
        iss = read("installer/1c-ai-workbench.iss")
        paths = set(re.findall(r'Source: "\{#SourceRoot\}\\' + re.escape(UI_FOLDER) + r'\\([^"]+)"', iss))
        self.assertEqual(paths, UI_FILES)
        for filename in ("index.html", "review.html"):
            html = read(f"prototypes/workbench-desktop/{filename}")
            links = set(re.findall(r'(?:src|href)="([\w.-]+)"', html))
            self.assertTrue(links <= UI_FILES, links - UI_FILES)
        for filename in UI_FILES:
            self.assertTrue((ROOT / "prototypes/workbench-desktop" / filename).is_file())
            for script in ("19_build_windows_installer.ps1", "24_test_windows_installer.ps1"):
                self.assertIn(f"{UI_FOLDER}\\{filename}", read(f"scripts/{script}"))

    def test_offline_sha_verified_before_executing_binary(self):
        setup = read("scripts/setup.ps1")
        body = setup.split("function Assert-OfflineIndexer", 1)[1].split("function ", 1)[0]
        self.assertIn("$IndexerSha256 -notmatch", body)
        self.assertLess(body.index("Get-FileHash"), body.index("& $binaryPath"))
        self.assertIn("$actual -ne $IndexerSha256", body)
        self.assertIn("if ($Offline) { Assert-OfflineIndexer }", setup)
        self.assertLess(setup.index("if ($Offline) { Assert-OfflineIndexer }"), setup.index("$pythonSpec = Find-Python"))

    def test_smoke_accepts_external_hash_for_install_and_upgrade(self):
        smoke = read("scripts/24_test_windows_installer.ps1")
        self.assertIn("[Parameter(Mandatory)][string]$IndexerSha256", smoke)
        self.assertIn("$UpgradeIndexerSha256 -notmatch", smoke)
        self.assertIn("-IndexerSha256 $ExpectedSha256", smoke)
        self.assertIn("Assert-InstalledPayload -ExpectedSha256 $IndexerSha256", smoke)
        self.assertEqual(smoke.count("Assert-InstalledPayload -ExpectedSha256 $UpgradeIndexerSha256"), 2)
        body = smoke.split("function Assert-InstalledPayload", 1)[1].split("function ", 1)[0]
        self.assertLess(body.index("Get-FileHash"), body.index("& $indexer"))
        self.assertIn("$actual -ne $ExpectedSha256", body)

    def test_cp311_metadata_is_required_at_build_and_setup(self):
        prepare = read("scripts/23_prepare_offline_wheelhouse.ps1")
        self.assertIn('python_abi = "cp311"', prepare)
        for script in ("setup.ps1", "19_build_windows_installer.ps1"):
            content = read(f"scripts/{script}")
            self.assertIn('$wheelMetadata.python_abi -ne "cp311"', content)
            self.assertIn("$wheelMetadata.lock_sha256", content)
            self.assertIn('$wheelMetadata.architecture -ne "windows-x64"', content)


if __name__ == "__main__":
    unittest.main()
