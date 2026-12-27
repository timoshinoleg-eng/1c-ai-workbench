"""Static guardrails for setup runtime replacement; not Windows execution."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SETUP = (ROOT / "scripts/setup.ps1").read_text(encoding="utf-8-sig")


class RuntimeTransactionContract(unittest.TestCase):
    def test_fresh_runtime_no_legacy_recursive_delete_or_reuse(self):
        entry = SETUP.split('Write-Host "=== 1C AI Workbench Setup ==="', 1)[1]
        self.assertNotIn("Remove-Item -LiteralPath $venvDir", entry)
        self.assertNotIn("if (-not (Test-Path -LiteralPath $venvPython)) {\n  Write-Step", entry)
        self.assertIn("Invoke-FreshRuntimeTransaction", entry)

    def test_exclusive_lock_and_pending_marker_before_preflight(self):
        entry = SETUP.split('Write-Host "=== 1C AI Workbench Setup ==="', 1)[1]
        self.assertIn("Open-SetupLock", entry)
        self.assertIn("Assert-NoPendingSetup", entry)
        self.assertLess(entry.index("Open-SetupLock"), entry.index("Ensure-BslIndexer"))
        self.assertLess(entry.index("Assert-NoPendingSetup"), entry.index("Ensure-BslIndexer"))
        self.assertIn("[IO.FileShare]::None", SETUP)
        self.assertIn("[IO.FileMode]::CreateNew", SETUP)
        self.assertIn(".Flush($true)", SETUP)

    def test_preflight_before_transaction(self):
        entry = SETUP.split('Write-Host "=== 1C AI Workbench Setup ==="', 1)[1]
        self.assertIn("Invoke-FreshRuntimeTransaction", entry)
        self.assertLess(entry.index("Assert-Wheelhouse"), entry.index("Invoke-FreshRuntimeTransaction"))
        self.assertLess(entry.index("$pythonSpec = Find-Python"), entry.index("Invoke-FreshRuntimeTransaction"))


if __name__ == "__main__":
    unittest.main()
