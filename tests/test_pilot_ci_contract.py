# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github" / "workflows" / "ci.yml"
RELEASE = ROOT / ".github" / "workflows" / "build-candidate.yml"


def section(text: str, name: str, next_name: str) -> str:
    return text.split(f"  {name}:\n", 1)[1].split(f"  {next_name}:\n", 1)[0]


def test_passport_regressions_run_on_both_os_without_providers() -> None:
    job = section(CI.read_text(encoding="utf-8"), "passport-regressions", "review-ui")
    for literal in (
        "ubuntu-latest",
        "windows-latest",
        "pytest==9.1.1",
        "core.autocrlf false",
        "tests/test_passport_links.py",
        "tests/test_export_preflight.py",
        "tests/test_safe_passport_collection.py",
        "tests/test_passport_review_materials.py",
        "tests/test_provider_contract.py",
        "tests/test_document_passport.py",
    ):
        assert literal in job
    assert "continue-on-error" not in job
    assert "secrets." not in job


def test_ui_browser_tests_are_a_required_gate() -> None:
    job = section(CI.read_text(encoding="utf-8"), "review-ui", "rust-build")
    for literal in (
        "actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce",
        'node-version: "22"',
        "npm ci --ignore-scripts",
        "playwright install --with-deps chromium",
        "npm test",
        "npm run test:browser",
    ):
        assert literal in job
    assert "continue-on-error" not in job


def test_live_synthetic_passport_uses_built_binary() -> None:
    job = section(CI.read_text(encoding="utf-8"), "rust-build", "powershell-smoke")
    assert "BSL_INDEXER" in job
    assert "WORKBENCH_REQUIRE_LIVE_PASSPORT" in job
    assert "test_live_passport_candidate.py" in job
    assert "test_serve_path_owned_daemon.py" in job
    assert "tests/34_collect_passport_review_local.ps1" in job
    assert "pytest==9.1.1" in job
    assert job.index("Build release indexer") < job.index("test_live_passport_candidate.py")


def test_installer_expected_binary_sha_is_pinned_to_build_not_installed_copy() -> None:
    ci = section(CI.read_text(encoding="utf-8"), "windows-installer", "license-check")
    assert "APPROVED_INDEXER_SHA256=$expected" in ci
    assert "-IndexerSha256 $env:APPROVED_INDEXER_SHA256" in ci
    assert "-UpgradeIndexerSha256 $env:APPROVED_INDEXER_SHA256" in ci
    release = RELEASE.read_text(encoding="utf-8")
    assert "APPROVED_INDEXER_SHA256=$digest" in release
    assert "-IndexerSha256 $env:APPROVED_INDEXER_SHA256" in release


def test_installed_launcher_exposes_offline_review_and_verified_setup() -> None:
    launch = (ROOT / "START_HERE.ps1").read_text(encoding="utf-8-sig")
    assert "Open offline passport review" in launch
    assert 'Open-WorkbenchPath "prototypes\\workbench-desktop\\review.html"' in launch
    assert "Run offline setup (approved SHA-256)" in launch
    assert "-Offline -SkipBinaryDownload -IndexerSha256 $approvedSha256" in launch
    assert "-match" in launch or "-notmatch" in launch
