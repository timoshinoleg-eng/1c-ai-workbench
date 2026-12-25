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
        "tests/test_export_long_paths.py",
        "tests/test_export_powershell_long_paths.py",
        "tests/test_register_declaration_evidence.py",
        "tests/test_collector_live_deadlines.py",
        "tests/test_collector_temporary_cleanup.py",
        "tests/test_provider_contract.py",
        "tests/test_document_passport.py",
    ):
        assert literal in job
    assert "continue-on-error" not in job
    assert "secrets." not in job


def test_ui_browser_tests_are_a_required_gate() -> None:
    job = section(CI.read_text(encoding="utf-8"), "review-ui", "rust-build")
    assert "runs-on: ubuntu-24.04" in job  # Playwright 1.58.2 rejects the 26.04 latest image.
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


def test_test_only_installer_artifact_is_exported_after_successful_smoke() -> None:
    job = section(CI.read_text(encoding="utf-8"), "windows-installer", "license-check")
    evidence_step = "Attest test-only installer packages"
    upload_step = "Upload test-only Windows acceptance package"
    assert job.index("Exercise offline setup, upgrade and uninstall") < job.index(evidence_step)
    assert job.index(evidence_step) < job.index(upload_step)
    for literal in (
        "HEAD^{tree}",
        "github.event.pull_request.head.sha",
        "GITHUB_RUN_ID",
        "GITHUB_RUN_ATTEMPT",
        "APPROVED_INDEXER_SHA256",
        "wheelhouse-metadata.json",
        "installer-evidence.json",
        "workbench-windows-ci-test-only",
        "if-no-files-found: error",
    ):
        assert literal in job
    assert "if: always()" not in job


def test_installer_transfer_contains_attested_fixture_and_harness_before_upload() -> None:
    job = section(CI.read_text(encoding="utf-8"), "windows-installer", "license-check")
    assert job.index("Preserve exact package and synthetic acceptance source bytes") < job.index("actions/checkout")
    assert job.index("Attest test-only installer packages") < job.index("tests/windows_acceptance_handoff.py stage")
    assert job.index("tests/windows_acceptance_handoff.py stage") < job.index("Upload test-only Windows acceptance package")


def test_legacy_powershell_argv_probe_decodes_object_envelope_and_checks_every_value() -> None:
    smoke = (ROOT / "tests/34_collect_passport_review_local.ps1").read_text(encoding="utf-8-sig")
    assert 'json.dumps({"argv":sys.argv[2:]}' in smoke
    assert "$received = $decoded.argv" in smoke
    assert "$received.Count -eq $probeArguments.Count" in smoke
    assert "$received[$i] -ceq $probeArguments[$i]" in smoke
    assert "'', 'quoted\"word'" in smoke


def test_windows_wrapper_ci_uses_explicit_long_path_without_relaxing_alias_refusal() -> None:
    job = section(CI.read_text(encoding="utf-8"), "rust-build", "powershell-smoke")
    assert "$workRoot = Join-Path $env:RUNNER_TEMP" in job
    assert "-WorkRoot $workRoot" in job
    smoke = (ROOT / "tests/34_collect_passport_review_local.ps1").read_text(encoding="utf-8-sig")
    assert "CASE short-alias exit=1" in smoke
    assert "alias~1" in smoke


def test_combined_candidate_runs_durable_windows_and_cockpit_gates() -> None:
    ci = CI.read_text(encoding="utf-8")
    for filename in (
        "tests/test_mirror_safety_contract.py",
        "tests/test_setup_runtime_transaction.py",
        "tests/test_wheelhouse_generation_contract.py",
        "tests/windows_setup_upgrade_probe.py --mode fixed",
        "tests/windows_wheelhouse_generation_probe.py --mode inno",
        "index_mirror_safety_windows.ps1",
        "setup_indexer_integrity.ps1",
        "setup.ps1 -SkipBinaryDownload -IndexerSha256 $expected",
    ):
        assert filename in ci
    cockpit = ci.split("  cockpit-native:", 1)[1]
    assert "needs: rust-build" in cockpit
    assert "bsl-indexer-windows-x64" in cockpit
    assert "Indexer artifact integrity mismatch" in cockpit
    assert "cargo +stable test --locked --all-targets --no-fail-fast" in cockpit
    assert "Existing Workbench data found" in cockpit
    assert "github-hosted" in cockpit
    assert "wip/cockpit-security-" not in ci
