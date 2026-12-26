# Production Release Checklist

## Repository and CI

- [ ] Release commit is reviewed and the pull request head is fully green.
- [ ] CodeQL, Gitleaks, Python, Markdown, REUSE, pre-commit, Rust, PowerShell,
  full integration, and Windows installer jobs pass on the same head SHA.
- [ ] The merged `main` head is frozen before `build-candidate.yml` starts.
- [ ] Hardening work continues on a separate branch and does not change the
  candidate commit.

## Installer payload

- [ ] `requirements-production.lock` was regenerated intentionally and reviewed.
- [ ] Offline wheelhouse metadata reports CPython 3.11 / Windows x64.
- [ ] The wheelhouse contains `THIRD_PARTY_PYTHON.json` and
  `THIRD_PARTY_NOTICES.txt`; its build rejected unresolved or GPL-family licenses.
- [ ] `THIRD_PARTY_RUST.json`/`.txt` were generated from the exact `cargo tree`
  `normal,build` selection, with every selected name/version/source/checksum
  matched to `Cargo.lock` (no unknown, duplicate or substituted record; no
  invented licenses). Wider metadata-only packages are explicitly marked
  `selected=false`, not counted as selected, and license-file hashes are
  included. `tools/cc-1c-skills/LICENSE` is installed verbatim.
- [ ] For production candidate generation, every selected Rust package has
  confirmed license text. Packages recorded as `license_text_status=missing`
  fail closed; TEST-ONLY CI may explicitly use `--allow-incomplete-license-text`
  and its SBOM must carry `license_text_complete=false`.
- [ ] `configs/offline-mvp-release.json` fixes the offline MVP feature set
  (`indexer_features=[]`, Windows x64); CI and the signed-candidate build use
  the same `--locked --no-default-features` command. `enrichment` is not
  enabled without a separately proven requirement.
- [ ] `RELEASE_SBOM.cdx.json` is deterministic, has a matching
  `.sha256` sidecar, records the actual Python/Rust inventories and lock hashes,
  and passes `verify_release_evidence.py` against downloaded artifacts and
  frozen blobs at the candidate commit.
- [ ] If distributed commercially, Inno Setup terms were reviewed and the required
  commercial license was obtained.
- [ ] Every wheel and both release executables have SHA-256 manifests.
- [ ] `scripts/setup.ps1` pins the published release tag and SHA-256 for the
  exact `code-index 0.45.0` asset; an absent or stale pin fails closed.
- [ ] The installed payload reports exactly `code-index 0.45.0` before offline
  setup, upgrade, downgrade, and uninstall acceptance continue.
- [ ] Offline setup, upgrade preservation, and uninstall acceptance pass.
- [ ] Default downgrade rejection passes; any `/ALLOWDOWNGRADE=1` rollback is
  separately approved and recorded.
- [ ] `generated` and `logs` preservation is communicated to the operator.

## Mandatory external signing gate

- [ ] The protected `release-candidate` environment contains a valid production
  Authenticode certificate and private key.
- [ ] The installer has a valid SHA-256 Authenticode signature and RFC 3161
  timestamp.
- [ ] The signer identity and certificate chain match the publishing entity.
- [ ] The actual `SignerCertificate.Subject`, `Issuer`, and `Thumbprint` of
  both installer and standalone `bsl-indexer.exe` match the non-empty
  repository policy `release/allowed-signers.json` at the candidate commit.
  Before `signtool`, the selected store certificate itself is checked against
  the policy. The publisher must not rely on signer fields copied into
  candidate-manifest, and the current `origin/main` policy must also allow both
  actual signatures.
- [ ] The standalone `bsl-indexer.exe` was signed before installer packaging;
  both signatures have a valid RFC 3161 timestamp and pass `signtool verify`.
- [ ] `build-candidate.yml` completed for the exact frozen `main` commit.
- [ ] Its exact downloaded artifact is tested on clean Windows 10 and Windows 11
  x64 hosts without developer tools or a prior workbench installation.
- [ ] SmartScreen behavior is recorded; reputation warnings are not represented
  as a code defect, but they must be understood before broad distribution.
- [ ] The durable verification record identifies the candidate run, commit,
  version, hashes, install/smoke results, and uninstall result.

## Publication

- [ ] The protected `production-release` environment approval references the
  clean-Windows verification record.
- [ ] `publish-verified.yml` accepts the candidate run ID and publishes without
  any build or signing step.
- [ ] The release tag is annotated, points to the candidate commit, and was
  never force-updated.
- [ ] The signed installer, `bsl-indexer.exe`, its accompanying `NOTICE.txt`,
  `CODE-INDEX-MCP-LICENSE.txt` and `WORKBENCH-LICENSE.txt`, reports, manifest,
  `THIRD_PARTY_RUST.*`, `THIRD_PARTY_PYTHON.json`, `THIRD_PARTY_NOTICES.txt`,
  `SHA256SUMS.txt`, `wheelhouse-metadata.json`, `RELEASE_SBOM.cdx.json`, its
  `.sha256`, and checksums are the exact files downloaded from the verified
  candidate run. SBOM hash bindings to indexer, locks, profile and notices
  match those artifacts and frozen candidate-commit blobs.
- [ ] `publish-verified.yml` does not build, sign, regenerate notices/SBOM, or
  otherwise change immutable artifacts before publication.
- [ ] The three standalone attribution assets are covered by SHA-256 checksums
  and match their source blobs in the frozen candidate commit; keep them with
  the binary when redistributing it.
- [ ] The final release tag and `bsl-indexer.exe` checksum are written back to
  `scripts/setup.ps1` on the next development commit, without moving the tag.
- [ ] Release notes describe supported Python/Windows versions, offline behavior,
  upgrade behavior, uninstall preservation, and known limitations.
- [ ] Rollback installer and previous signed release remain available.
