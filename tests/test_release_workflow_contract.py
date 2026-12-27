# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
CANDIDATE = WORKFLOWS / "build-candidate.yml"
PUBLISH = WORKFLOWS / "publish-verified.yml"
CI = WORKFLOWS / "ci.yml"
PROFILE = ROOT / "configs" / "offline-mvp-release.json"
ALLOWED_SIGNERS = ROOT / "release" / "allowed-signers.json"


def workflow_text(path: Path) -> str:
    assert path.is_file(), f"Required release workflow is missing: {path.name}"
    return path.read_text(encoding="utf-8")


def test_monolithic_release_workflow_is_retired() -> None:
    assert not (WORKFLOWS / "release.yml").exists()


def test_candidate_build_does_not_publish_or_create_tags() -> None:
    candidate = workflow_text(CANDIDATE)

    assert "workflow_dispatch:" in candidate
    assert "environment: release-candidate" in candidate
    assert "actions/upload-artifact" in candidate
    assert "candidate-manifest.json" in candidate
    assert "checksums.txt" in candidate
    assert "gh release create" not in candidate
    assert "git tag " not in candidate
    assert "refs/tags/" not in candidate


def test_publisher_uses_verified_artifact_without_rebuilding() -> None:
    publish = workflow_text(PUBLISH)

    assert "environment: production-release" in publish
    assert "candidate_run_id:" in publish
    assert "verification_record:" in publish
    assert "gh run download" in publish
    assert "candidate-manifest.json" in publish
    assert "Get-AuthenticodeSignature" in publish
    assert "git merge-base --is-ancestor" in publish
    assert "gh release create" in publish

    forbidden_rebuild_commands = (
        "cargo build",
        "19_build_windows_installer.ps1",
        "Import-PfxCertificate",
        "signtool sign",
        "generate_rust_notices.py",
        "generate_release_sbom.py",
        "generate_python_wheel_notices.py",
    )
    for command in forbidden_rebuild_commands:
        assert command not in publish


def test_release_actions_are_pinned_to_full_commits() -> None:
    action_reference = re.compile(r"^\s*-\s+uses:\s+(\S+)", re.MULTILINE)

    for workflow in (CANDIDATE, PUBLISH):
        for reference in action_reference.findall(workflow_text(workflow)):
            assert re.search(r"@[0-9a-f]{40}$", reference), f"{workflow.name} contains an unpinned action: {reference}"


def test_standalone_indexer_attributions_are_frozen_and_required() -> None:
    candidate = workflow_text(CANDIDATE)
    publish = workflow_text(PUBLISH)
    expected_mapping = {
        "NOTICE.txt": "NOTICE",
        "CODE-INDEX-MCP-LICENSE.txt": "tools/code-index-mcp/LICENSE",
        "WORKBENCH-LICENSE.txt": "LICENSE",
    }
    for text in (candidate, publish):
        mapping = text.split("$attributionAssets = [ordered]@{", 1)[1].split("}", 1)[0]
        assert dict(re.findall(r"'([^']+)' = '([^']+)'", mapping)) == expected_mapping
        assert "git hash-object --no-filters" in text
        assert "+ @($attributionAssets.Keys)" in text
        assert "-band [System.IO.FileAttributes]::ReparsePoint" in text
    assert "git archive --format=zip" in candidate
    assert "$env:CANDIDATE_COMMIT" in candidate
    assert "$manifest.commit_sha" in publish
    assert "-cnotcontains $entry.Name" in candidate
    assert "-cnotcontains $Matches.name" in publish
    assert "if (-not $checksummedNames.Add($Matches.name))" in publish
    assert "-cnotcontains $entry.Name" in publish
    assert "candidate-manifest.json" in publish
    assert "checksums.txt" in publish
    assert publish.index("git merge-base --is-ancestor") < publish.index("git hash-object --no-filters")
    assert publish.index("git hash-object --no-filters") < publish.index("Create or validate immutable annotated tag")
    assert "VERIFIED_ASSET_NAMES: ${{ steps.candidate.outputs.asset_names }}" in publish
    assert "ConvertFrom-Json -InputObject $env:VERIFIED_ASSET_NAMES" in publish
    assert "if ($checksummedNames.Count -ne $required.Count)" in publish
    assert "CANDIDATE_ARTIFACT_NAME: ${{ steps.run.outputs.artifact_name }}" in publish


def test_offline_mvp_feature_set_is_fixed_and_candidate_matches_ci() -> None:
    profile = json.loads(PROFILE.read_text(encoding="utf-8"))
    assert profile["schema_version"] == 1
    assert profile["name"] == "offline-mvp"
    assert profile["package"] == "bsl-indexer"
    assert profile["indexer_features"] == []
    assert profile["target"] == "x86_64-pc-windows-msvc"
    assert profile["crt_linkage"] == "static-msvc"
    assert profile["python_abi"] == "cp311"
    assert profile["python_architecture"] == "windows-x64"

    candidate = workflow_text(CANDIDATE)
    ci = workflow_text(CI)
    command = "cargo build --release --locked -p bsl-indexer --no-default-features --target x86_64-pc-windows-msvc"
    assert command in candidate
    assert command in ci
    for text in (candidate, ci):
        assert 'RUSTFLAGS: "-C target-feature=+crt-static"' in text
        assert "verify_indexer_pe_imports.py" in text
        assert "target/x86_64-pc-windows-msvc/release/bsl-indexer.exe" in text
        assert text.index("verify_indexer_pe_imports.py") < text.index(
            "Copy-Item -LiteralPath", text.index("verify_indexer_pe_imports.py")
        )
    assert "verify_indexer_pe_imports.py $indexerPath" in workflow_text(PUBLISH)
    assert "--features enrichment" not in candidate
    assert "offline-mvp-release.json" in candidate
    assert "offline-mvp-release.json" in ci


def test_sbom_and_rust_notices_are_candidate_assets_and_not_published_by_rebuild() -> None:
    candidate = workflow_text(CANDIDATE)
    publish = workflow_text(PUBLISH)
    names = (
        "THIRD_PARTY_RUST.json",
        "THIRD_PARTY_RUST.txt",
        "RELEASE_SBOM.cdx.json",
        "RELEASE_SBOM.cdx.json.sha256",
        "THIRD_PARTY_PYTHON.json",
        "THIRD_PARTY_NOTICES.txt",
        "SHA256SUMS.txt",
        "wheelhouse-metadata.json",
    )
    for name in names:
        assert name in candidate
        assert name in publish
    assert "generate_rust_notices.py" in candidate
    assert "generate_release_sbom.py" in candidate
    assert "generate_rust_notices.py" not in publish
    assert "generate_release_sbom.py" not in publish
    assert "release_sbom_sha256" in publish
    assert "verify_release_evidence.py" in publish


def test_test_only_ci_allows_incomplete_notices_but_signed_candidate_stays_fail_closed() -> None:
    ci = workflow_text(CI)
    candidate = workflow_text(CANDIDATE)
    publish = workflow_text(PUBLISH)
    assert ci.count("--allow-incomplete-license-text") >= 3
    assert "--allow-incomplete-license-text" not in candidate
    assert "--allow-incomplete-license-text" not in publish


def test_signer_policy_is_checked_before_signtool_and_publication_checks_current_policy() -> None:
    signer = (ROOT / "scripts" / "sign_release_executable.ps1").read_text(encoding="utf-8")
    builder = (ROOT / "scripts" / "19_build_windows_installer.ps1").read_text(encoding="utf-8")
    candidate = workflow_text(CANDIDATE)
    publish = workflow_text(PUBLISH)
    assert signer.index("Assert-ReleaseCertificate") < signer.index("& $signTool sign")
    assert builder.index("Assert-ReleaseCertificate") < builder.index("& $signTool sign")
    assert "-RequireSignature requires -SignerPolicyPath" in builder
    assert "-SignerPolicyPath '.\\release\\allowed-signers.json'" in candidate
    assert "origin/main:release/allowed-signers.json" in publish
    assert "installer (current policy)" in publish
    assert "bsl-indexer.exe (current policy)" in publish
    assert "verify_release_evidence.py --candidate-dir $dir --repo-root . --commit $manifest.commit_sha" in publish


def test_release_signer_identity_is_repo_policy_independent_of_manifest() -> None:
    policy = json.loads(ALLOWED_SIGNERS.read_text(encoding="utf-8"))
    assert policy["schema_version"] == 1
    assert isinstance(policy["allowed_signers"], list)
    for signer in policy["allowed_signers"]:
        assert set(signer) == {"subject", "issuer", "thumbprint"}
        assert re.fullmatch(r"[0-9A-Fa-f]{40}", signer["thumbprint"])
    candidate = workflow_text(CANDIDATE)
    publish = workflow_text(PUBLISH)
    for text in (candidate, publish):
        assert "release_signer_policy.ps1" in text
        assert "release\\allowed-signers.json" in text or "release/allowed-signers.json" in text
        assert "Assert-ReleaseSigner" in text
    assert "sign_release_executable.ps1" in candidate
    assert "Sign standalone release indexer" in candidate
    assert "$indexersignature" in publish.lower()


def test_release_hash_inputs_preserve_frozen_blob_bytes_with_autocrlf(tmp_path: Path) -> None:
    """Windows producer and installer must hash identical tracked bytes."""
    repo = tmp_path / "release-inputs"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitattributes").write_bytes((ROOT / ".gitattributes").read_bytes())
    inputs = (
        "tools/code-index-mcp/Cargo.lock",
        "requirements-production.lock",
        "configs/offline-mvp-release.json",
    )
    data = b"first line\nsecond line\n"
    blob = subprocess.check_output(["git", "-C", str(repo), "hash-object", "-w", "--stdin"], input=data).decode().strip()
    for name in inputs:
        subprocess.run(
            ["git", "-C", str(repo), "update-index", "--add", "--cacheinfo", f"100644,{blob},{name}"],
            check=True,
        )
    subprocess.run(["git", "-C", str(repo), "-c", "core.autocrlf=true", "checkout-index", "--all"], check=True)
    for name in inputs:
        assert (repo / name).read_bytes() == data, f"{name} differs from the frozen Git blob on Windows checkout"
