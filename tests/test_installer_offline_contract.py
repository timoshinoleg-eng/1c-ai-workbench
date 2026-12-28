"""Static package contract checks (not an Inno/Windows execution test)."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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


def windows_powershell_test_env():
    # CI runs pytest in PowerShell 7; its module path is incompatible with
    # Windows PowerShell 5.1. Let the child reconstruct its own default path.
    return {key: value for key, value in os.environ.items() if key.lower() != "psmodulepath"}


class InstallerOfflineContract(unittest.TestCase):
    def test_child_powershell_uses_default_module_path(self):
        parent = {"PSModulePath": "incompatible-parent-path", "PATH": "preserved"}
        with patch.dict(os.environ, parent, clear=True):
            self.assertEqual(windows_powershell_test_env(), {"PATH": "preserved"})
            self.assertEqual(os.environ["PSModulePath"], parent["PSModulePath"])  # noqa: SIM112 - intentionally mixed-case

    def test_default_installed_shortcuts_open_folder_without_editor_or_policy_override(self):
        iss = read("installer/1c-ai-workbench.iss")
        icons = iss.split("[Icons]", 1)[1].split("[Run]", 1)[0]
        run = iss.split("[Run]", 1)[1].split("[UninstallDelete]", 1)[0]
        for section in (icons, run):
            self.assertNotRegex(section, r"(?i)-ExecutionPolicy\b|Unblock-File|Set-ExecutionPolicy")
        for name in (r"{group}\1C AI Workbench", r"{autodesktop}\1C AI Workbench"):
            entries = [line for line in icons.splitlines() if line.startswith(f'Name: "{name}";')]
            self.assertEqual(1, len(entries))
            self.assertIn('Filename: "{app}";', entries[0])
            self.assertIn('WorkingDir: "{app}"', entries[0])
            self.assertNotIn("Parameters:", entries[0])
            self.assertIn("START_HERE.md", entries[0])
        actions = [line for line in run.splitlines() if line.startswith("Filename:")]
        self.assertEqual(1, len(actions))
        self.assertTrue(actions[0].startswith('Filename: "{app}";'))
        self.assertNotIn("Parameters:", actions[0])
        self.assertIn('Verb: "open"', actions[0])
        self.assertIn("START_HERE.md", actions[0])
        flags = actions[0].split("Flags:", 1)[1].split()
        self.assertLessEqual({"postinstall", "shellexec", "skipifsilent", "unchecked"}, set(flags))
        menus = [line for line in icons.splitlines() if "START_HERE.ps1" in line]
        self.assertEqual(1, len(menus))
        self.assertIn("approved policy", menus[0])
        self.assertIn("-NoProfile -File", menus[0])

    def test_first_launch_guides_do_not_request_execution_policy_changes(self):
        for path in (
            "README.md",
            "START_HERE.md",
            "docs/TECHNICAL_SETUP.md",
            "docs/TROUBLESHOOTING_WINDOWS.md",
            "docs/WINDOWS_EXE_INSTALLER.md",
        ):
            with self.subTest(path=path):
                text = read(path)
                self.assertNotRegex(text, r"(?im)^\s*(?:Set-ExecutionPolicy|Unblock-File)\b")
                self.assertNotRegex(text, r"(?i)-ExecutionPolicy\s+Bypass")
        start = read("START_HERE.md")
        self.assertIn("Restricted", start)
        self.assertIn("setup_offline_fresh.py", start)
        self.assertIn("WINDOWS_EXE_INSTALLER.md", start)

    def test_passive_guide_is_required_and_verified_in_the_installer(self):
        required = ("START_HERE.md", r"docs\WINDOWS_EXE_INSTALLER.md")
        build = read("scripts/19_build_windows_installer.ps1")
        smoke = read("scripts/24_test_windows_installer.ps1")
        for guide in required:
            self.assertIn(f'"{guide}"', build)
            self.assertIn(f'"{guide}"', smoke)
        self.assertIn("Installed first-launch guide SHA256 mismatch", smoke)
        self.assertIn("Get-FileHash -LiteralPath $sourceGuide", smoke)
        self.assertIn("Get-FileHash -LiteralPath $installedGuide", smoke)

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

    def test_regsorm_license_is_complete_and_packaged(self):
        vendor_license = read("tools/code-index-mcp/LICENSE")
        notice = read("NOTICE")
        self.assertIn("Copyright (c) 2026 Regsorm", vendor_license)
        self.assertIn(vendor_license, notice)
        self.assertIn("a0869e71767207aafa18e9d6c6abaddfb0555589", notice)
        self.assertIn("Regsorm", read("AUTHORS.md"))
        self.assertIn("Regsorm/code-index-mcp", read("docs/legal/BORROWING_MAP.md"))

        iss = read("installer/1c-ai-workbench.iss")
        for name, destination in (
            ("NOTICE", "{app}"),
            ("LICENSE", "{app}"),
            (r"tools\code-index-mcp\LICENSE", r"{app}\tools\code-index-mcp"),
        ):
            self.assertIn(f'Source: "{{#SourceRoot}}\\{name}"; DestDir: "{destination}"; Flags: ignoreversion', iss)
        vendor = r"tools\code-index-mcp\LICENSE"
        for script in ("19_build_windows_installer.ps1", "24_test_windows_installer.ps1"):
            text = read(f"scripts/{script}")
            self.assertIn(f'"{vendor}"', text)
            self.assertIn('"NOTICE"', text)
        smoke = read("scripts/24_test_windows_installer.ps1")
        self.assertIn("$installedLicenseSha256 -ne $sourceLicenseSha256", smoke)
        self.assertIn("$installedNotice.Contains($sourceLicense)", smoke)

    def test_cc_skills_license_is_exact_and_packaged(self):
        license_text = read("tools/cc-1c-skills/LICENSE")
        self.assertIn("Copyright (c) 2025-2026 Nick Shirokov", license_text)
        self.assertIn("Permission is hereby granted", license_text)
        iss = read("installer/1c-ai-workbench.iss")
        self.assertIn(
            r'Source: "{#SourceRoot}\tools\cc-1c-skills\LICENSE"; DestDir: "{app}\tools\cc-1c-skills"; Flags: ignoreversion',
            iss,
        )
        for script in ("19_build_windows_installer.ps1", "24_test_windows_installer.ps1"):
            text = read(f"scripts/{script}")
            self.assertIn(r'"tools\cc-1c-skills\LICENSE"', text)
        smoke = read("scripts/24_test_windows_installer.ps1")
        self.assertIn("$installedCcLicenseSha256 -ne $sourceCcLicenseSha256", smoke)

    def test_release_evidence_is_required_and_verified(self):
        iss = read("installer/1c-ai-workbench.iss")
        self.assertIn('GetEnv("RELEASE_EVIDENCE_DIR")', iss)
        names = (
            "THIRD_PARTY_RUST.json",
            "THIRD_PARTY_RUST.txt",
            "RELEASE_SBOM.cdx.json",
            "RELEASE_SBOM.cdx.json.sha256",
        )
        for name in names:
            self.assertIn(
                f'Source: "{{#ReleaseEvidenceDir}}\\{name}"; DestDir: "{{app}}\\release-evidence"; Flags: ignoreversion',
                iss,
            )
        for script in ("19_build_windows_installer.ps1", "24_test_windows_installer.ps1"):
            text = read(f"scripts/{script}")
            self.assertIn("$RequireReleaseEvidence", text)
            self.assertIn("$ReleaseEvidenceDir", text)
            self.assertIn("RELEASE_SBOM.cdx.json.sha256", text)
        build = read("scripts/19_build_windows_installer.ps1")
        self.assertIn("RequireReleaseEvidence requires -ReleaseEvidenceDir", build)
        smoke = read("scripts/24_test_windows_installer.ps1")
        self.assertIn("$installedEvidenceSha256 -ne $sourceEvidenceSha256", smoke)

    def test_offline_sha_verified_before_executing_binary(self):
        setup = read("scripts/setup.ps1")
        pin = setup.split("function Assert-IndexerPin", 1)[1].split("function ", 1)[0]
        self.assertIn("$IndexerSha256 -notmatch", pin)
        body = setup.split("function Assert-VerifiedIndexer", 1)[1].split("function ", 1)[0]
        self.assertLess(body.index("Assert-IndexerPin"), body.index("Get-FileHash"))
        self.assertLess(body.index("Get-FileHash"), body.index("& $Path"))
        self.assertLess(body.index("$actual -ne $IndexerSha256"), body.index("& $Path"))
        ensure = setup.split("function Ensure-BslIndexer", 1)[1].split("if ($SkipBinaryDownload)", 1)[0]
        self.assertIn("if ($Offline)", ensure)
        self.assertIn("Assert-VerifiedIndexer -Path $binaryPath", ensure)
        self.assertIn("return", ensure)

    def test_online_existing_exe_uses_verified_digest_and_never_version_only(self):
        setup = read("scripts/setup.ps1")
        body = setup.split("function Ensure-BslIndexer", 1)[1].split('Write-Host "=== 1C AI Workbench Setup ==="', 1)[0]
        self.assertNotIn("& $binaryPath", body)
        self.assertNotIn("& $tmpFile", body)
        self.assertIn("Assert-VerifiedIndexer -Path $binaryPath", body)
        self.assertIn("Assert-VerifiedIndexer -Path $tmpFile", body)

    def test_online_verification_precedes_python_preparation(self):
        setup = read("scripts/setup.ps1")
        entry = setup.split('Write-Host "=== 1C AI Workbench Setup ==="', 1)[1]
        self.assertLess(entry.index("Ensure-BslIndexer"), entry.index("$pythonSpec = Find-Python"))

    def test_launcher_online_passes_approved_pin_and_optional_tag(self):
        launcher = read("START_HERE.ps1")
        item = launcher.split('      "1" {', 1)[1].split('      "2" {', 1)[0]
        self.assertIn("Read-Host", item)
        self.assertIn("-IndexerSha256 $approvedSha256", item)
        self.assertIn("-ReleaseTag $releaseTag", item)
        self.assertIn("No setup started.", item)

    @unittest.skipUnless(sys.platform == "win32" and shutil.which("powershell.exe"), "requires Windows PowerShell")
    def test_indexer_integrity_behavior_windows(self):
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(ROOT / "tests/setup_indexer_integrity.ps1"),
                "-SetupPath",
                str(ROOT / "scripts/setup.ps1"),
            ],
            capture_output=True,
            text=True,
            errors="replace",
            env=windows_powershell_test_env(),
            timeout=90,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SETUP_INDEXER_INTEGRITY_PASS", result.stdout)

    def test_launcher_refuses_pending_runtime_and_ignores_retained_artifacts(self):
        launcher = read("START_HERE.ps1")
        self.assertIn(".setup-runtime.pending.json", launcher)
        self.assertIn("Assert-LauncherRuntimeSettled", launcher)
        self.assertLess(launcher.index("Assert-LauncherRuntimeSettled\n"), launcher.index("Set-Location"))
        command = launcher.split("function Invoke-WorkbenchCommand", 1)[1].split("function ", 1)[0]
        self.assertLess(command.index("Assert-LauncherRuntimeSettled"), command.index("& $Command"))
        menu = launcher.split('Read-Host "Choose item"', 1)[1]
        self.assertLess(menu.index("Assert-LauncherRuntimeSettled"), menu.index("switch ($choice)"))
        ignores = read(".gitignore")
        for pattern in (
            "/.venv-backup-*/",
            "/.venv-failed-*/",
            "/.setup-runtime.lock",
            "/.setup-runtime-*.json",
            "/.setup-runtime.pending.json",
        ):
            self.assertIn(pattern, ignores)

    @unittest.skipUnless(
        sys.platform == "win32"
        and shutil.which("powershell.exe")
        and os.getenv("GITHUB_ACTIONS") == "true"
        and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted",
        "requires GitHub-hosted Windows PowerShell",
    )
    def test_pending_launcher_refuses_before_input_or_mutation(self):
        # The hosted runner's default TEMP can use an 8.3 alias (RUNNER~1).
        # Use the resolved checkout, not an ambiguous test path, so the
        # intended pending-journal guard is reached.
        with tempfile.TemporaryDirectory(prefix="wb-launch-pending-", dir=ROOT) as tmp:
            root = Path(tmp).resolve(strict=True)
            journal = root / ".setup-runtime.pending.json"
            original = b'{"synthetic_pending":true}\n'
            journal.write_bytes(original)
            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-File",
                    str(ROOT / "START_HERE.ps1"),
                    "-WorkbenchRoot",
                    str(root),
                    "-DumpPath",
                    str(root / "dump"),
                ],
                capture_output=True,
                text=True,
                errors="replace",
                env=windows_powershell_test_env(),
                timeout=20,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unfinished or ambiguous runtime transaction", (result.stdout + result.stderr).lower())
            self.assertEqual(journal.read_bytes(), original)
            self.assertEqual({p.name for p in root.iterdir()}, {journal.name})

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
