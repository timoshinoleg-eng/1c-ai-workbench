"""Versioned-wheelhouse static tests; actual Inno acceptance is separate."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8-sig")


class WheelhouseGenerationContract(unittest.TestCase):
    def test_installer_no_flat_overlay_and_no_generation_overwrite(self):
        iss = read("installer/1c-ai-workbench.iss")
        self.assertNotIn('DestDir: "{app}\\offline-wheelhouse"', iss)
        self.assertIn('DestDir: "{app}\\offline-payloads\\{#OfflineWheelhouseGeneration}\\wheelhouse"', iss)
        self.assertIn("onlyifdoesntexist uninsneveruninstall", iss)
        self.assertIn("Check: ShouldStageOfflineGeneration", iss)
        self.assertIn("offline-payload-request.json", iss)

    def test_builder_binds_generation_to_manifest_and_lock(self):
        builder = read("scripts/19_build_windows_installer.ps1")
        self.assertIn("Get-FileHash -LiteralPath (Join-Path $OfflineWheelhouse \"SHA256SUMS.txt\")", builder)
        self.assertIn("production_lock_sha256", builder)
        self.assertIn("OFFLINE_WHEELHOUSE_GENERATION", builder)
        self.assertIn("OFFLINE_PAYLOAD_REQUEST", builder)

    def test_setup_selector_and_active_record_are_separate(self):
        setup = read("scripts/setup.ps1")
        self.assertIn("Select-OfflinePayload", setup)
        self.assertIn(".setup-runtime-active.json", setup)
        self.assertIn("offline-payload-request.json", setup)
        entry = setup.split('Write-Host "=== 1C AI Workbench Setup ==="', 1)[1]
        self.assertLess(entry.index("Select-OfflinePayload"), entry.index("Invoke-FreshRuntimeTransaction"))
        transaction = setup.split("function Invoke-FreshRuntimeTransaction", 1)[1]
        self.assertLess(transaction.index("foreach ($pkg"), transaction.index("Publish-ActiveRuntime"))
        self.assertLess(transaction.index("Publish-ActiveRuntime"), transaction.index("Resolve-PendingSetup $committed"))

    def test_setup_rechecks_root_and_request_before_committing_active(self):
        setup = read("scripts/setup.ps1")
        self.assertIn("Get-InstallerSelectionIdentity", setup)
        self.assertIn("Assert-InstallerSelectionIdentity", setup)
        self.assertIn("installed_root_lock_sha256", setup)
        self.assertIn("installer_request_sha256", setup)
        transaction = setup.split("function Invoke-FreshRuntimeTransaction", 1)[1]
        self.assertLess(transaction.index("Assert-InstallerSelectionIdentity"), transaction.index("Write-PendingSetup"))
        self.assertGreaterEqual(transaction.count("Assert-InstallerSelectionIdentity"), 3)

    def test_launcher_rejects_mismatch_but_allows_explicit_setup(self):
        launcher = read("START_HERE.ps1")
        self.assertIn("Assert-LauncherActiveSelection", launcher)
        self.assertIn("installer_request_sha256", launcher)
        self.assertIn("installed_root_lock_sha256", launcher)
        self.assertIn('$choice -in @("2", "3", "4", "5", "6", "7", "10")', launcher)
        menu = launcher.split('Read-Host "Choose item"', 1)[1]
        self.assertLess(menu.index("Assert-LauncherActiveSelection"), menu.index("switch ($choice)"))

    def test_wheelhouse_preparation_never_recursively_deletes(self):
        prepare = read("scripts/23_prepare_offline_wheelhouse.ps1")
        self.assertNotIn("Remove-Item -LiteralPath $OutputDir -Recurse", prepare)
        self.assertIn("already exists", prepare)


if __name__ == "__main__":
    unittest.main()
