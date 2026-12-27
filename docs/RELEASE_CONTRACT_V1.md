# Release contract v1

This contract separates production signing from publication so that a GitHub
Release contains the exact binaries tested on a clean Windows host. No build is
allowed between verification and publication.

## Baseline

The implementation baseline is pull request 1 at commit `9e30b3e`, where all
eleven CI and CodeQL checks passed. The baseline includes:

- 64 Python tests and the full Rust suite;
- `code-index` 0.45.0 golden and incremental/full parity contracts;
- provider-free evidence evaluation with four passing cases;
- offline installer, upgrade, downgrade rejection, and uninstall acceptance.

This baseline is suitable for controlled read-only pilots. Public production
publication remains blocked until the signed-candidate path below is completed.

## Release version

Use `v0.10.0` for the first signed technical release unless the maintainer
separately approves the product commitments associated with `v1.0.0`. The
workflows accept any stable semantic version and do not make that product
decision automatically.

## Protected GitHub environments

Repository administrators must configure two environments:

1. `release-candidate`
   - stores `WINDOWS_SIGNING_CERT_PFX_BASE64`;
   - stores `WINDOWS_SIGNING_CERT_PFX_PASSWORD`;
   - restricts deployment to the protected `main` branch;
   - requires an approved maintainer before signing.
2. `production-release`
   - has required reviewers;
   - grants publication approval only after clean-Windows evidence has been
     reviewed.

The initial release path supports an exportable OV Authenticode PFX. An EV or
hardware-backed signer requires a separately reviewed Key Vault, cloud signing,
or self-hosted-runner integration.

## Phase A: build signed candidate

Run `.github/workflows/build-candidate.yml` manually with:

- `version`: semantic version without a `v` prefix;
- `commit_sha`: the full SHA currently at `origin/main`.

The workflow fails closed unless the requested commit is the current main head.
It then:

1. parses all PowerShell entrypoints;
2. builds and tests the Rust indexer;
3. runs the golden index and provider-free evaluation contracts;
4. creates a verified offline wheelhouse and a Rust license inventory bound to
   the `cargo tree -p bsl-indexer --edges normal,build` selection; packages
   present only in the wider non-dev metadata closure are listed separately as
   metadata-only, not as selected notices;
5. imports the environment-protected signing certificate;
6. checks the actual signing certificate against the allowed signer policy
   before `signtool`, signs the standalone indexer, and generates the
   CycloneDX SBOM;
7. builds and tests the signed installer;
8. emits one `release-candidate-*` artifact with:
   - the signed installer and the signed standalone `bsl-indexer.exe` with its
     accompanying `NOTICE.txt`,
     `CODE-INDEX-MCP-LICENSE.txt`, and `WORKBENCH-LICENSE.txt`, extracted from
     the frozen source commit (respectively `NOTICE`, `tools/code-index-mcp/LICENSE`,
     and `LICENSE`); keep these files together when redistributing the binary;
   - `THIRD_PARTY_RUST.json`, `THIRD_PARTY_RUST.txt`;
   - `THIRD_PARTY_PYTHON.json`, `THIRD_PARTY_NOTICES.txt`,
     `SHA256SUMS.txt`, and `wheelhouse-metadata.json` for the evidence
     binding;
   - `RELEASE_SBOM.cdx.json` and its `RELEASE_SBOM.cdx.json.sha256` sidecar;
   - evaluation reports;
   - `candidate-manifest.json`;
   - `checksums.txt`.

Candidate artifacts expire after 14 days. The signing PFX is removed in an
`always()` cleanup step and is never included in an artifact.

## Phase B: clean-Windows verification

Download the candidate artifact from the successful workflow run and test it
on clean Windows 10 and Windows 11 x64 virtual machines without developer tools
or prior workbench installations.

Record:

- candidate workflow run ID, commit, version, and SHA-256;
- `signtool verify /pa /v /all` output and timestamp result for **both** the
  installer and standalone `bsl-indexer.exe`;
- allowed-signer policy check for both executables;
- SBOM SHA-256 sidecar result and `release_profile=offline-mvp` with
  `indexer_features=none`;
- SmartScreen result with screenshot and text;
- install and launch result without an elevation prompt;
- `START_HERE.ps1` launch;
- `meta_info` and `form_info` responses on the committed demo fixture;
- uninstall result and preservation policy.

A new-certificate SmartScreen reputation warning is recorded and explicitly
accepted or rejected. It does not invalidate a cryptographically valid
Authenticode signature by itself.

Any functional, integrity, or signature failure requires a new commit, a fresh
review and CI run, and a new candidate. Candidate files must never be patched
in place.

## Phase C: publish verified candidate

Run `.github/workflows/publish-verified.yml` manually with:

- `candidate_run_id`: successful Phase A run;
- `tag`: stable semantic tag such as `v0.10.0`;
- `verification_record`: durable URL or repository reference to Phase B
  evidence.

The `production-release` environment approval is the human verification gate.
The workflow:

1. proves the run was produced by `build-candidate.yml` in this repository;
2. downloads its only non-expired release-candidate artifact;
3. validates the candidate manifest, exact asset and checksum-entry sets,
   every SHA-256, both Authenticode signers, their RFC 3161 timestamps, the
   repository-allowed signer policy at the candidate commit and at current
   `origin/main`, the SBOM sidecar, and the SBOM indexer/lock/notice hashes
   against the downloaded artifacts and the frozen blobs at the candidate
   commit;
4. proves the frozen commit is in `main` and checks that each downloaded
   attribution file matches the exact corresponding Git blob at that commit;
5. creates an annotated tag without force-updating an existing tag;
6. publishes the exact downloaded files without compiling, generating
   evidence, or signing again.

Existing GitHub Releases are never overwritten by this workflow. Earlier
candidate artifacts that lack any of the three named attribution files cannot
be published by this contract; build and verify a new candidate instead.

## Allowed signer identity and standalone executable

`release/allowed-signers.json` is the repository-controlled list of expected
`subject`, `issuer`, and `thumbprint` values. It starts empty and therefore
fails closed; it is populated only from the maintainer-approved real
code-signing certificate. It is deliberately separate from
`candidate-manifest.json`: `build-candidate.yml` and `publish-verified.yml`
use `scripts/release_signer_policy.ps1` to check the actual
`Get-AuthenticodeSignature` result against the policy. Before invoking
`signtool`, the build resolves the requested certificate from the protected
Windows certificate store and checks its subject, issuer and thumbprint
against that policy. The publisher reads the policy from the candidate commit,
not from the downloaded manifest, and also requires that the current
`origin/main` policy still allows both actual signatures.

The standalone `bsl-indexer.exe` is signed before it is packaged, and the
installer is signed after packaging. Both signatures, timestamps, and the
allowed signer identity are checked before publication. The full procedure,
including revocation, is in `docs/RELEASE_SIGNING_AND_REVOCATION.md`.

## Offline MVP feature set and release evidence

`configs/offline-mvp-release.json` fixes the offline MVP build to the default
`bsl-indexer` feature set (`indexer_features=[]`, Windows x64 target). Both
CI and the signed-candidate workflow build with the same explicit target
(`cargo build --release --locked -p bsl-indexer --no-default-features --target
x86_64-pc-windows-msvc`) and `RUSTFLAGS="-C target-feature=+crt-static"`.
The explicit target keeps these flags off host-only build tools. The resulting
binary must pass the PE import gate (ordinary and delay imports) before it is
copied to the existing `target/release` artifact path. Publication repeats
the gate on the signed standalone binary without rebuilding it.

This is a controlled loader-dependency experiment after the independent
offline Sandbox returned 0xC0000135 at daemon start. The specific missing DLL
was not confirmed; prior PE binaries import VCRUNTIME140.dll and UCRT API sets.
The VCRUNTIME import is a non-inbox redistributable dependency; the UCRT
API sets are normally OS components on Windows 10/11. The gate intentionally
rejects both as an implementation check for this **static CRT** profile,
not as a claim that the UCRT is missing. The check covers PE ordinary and
delay-load descriptors, not arbitrary runtime `LoadLibrary` calls or transitive
dependencies of Windows system DLLs.
A successful import gate is not evidence of standalone installation or a
live query: repeat exact independent Windows acceptance. Do not bundle or
fetch runtime DLLs silently.

Rust's [linkage reference](https://doc.rust-lang.org/reference/linkage.html)
documents the static CRT target feature; the
[Microsoft CRT documentation](https://learn.microsoft.com/en-us/cpp/c-runtime-library/crt-library-features)
describes static runtime libraries. Static CRT code is not a Cargo package,
so the existing Cargo-derived notices/SBOM are not a complete record of
Microsoft runtime components. Before production promotion, verify the applicable
Microsoft distribution terms, capture the exact toolchain/runtime version
and any required notices, and plan rebuilds when static CRT security fixes
ship. CI success alone does not authorize production distribution.
Optional `enrichment` is not automatically enabled; any future enabled feature
needs a separately reviewed profile, SBOM, signing, and acceptance cycle.

`scripts/generate_rust_notices.py` records declared Rust package licenses and
actual license-file hashes for the exact `cargo tree` `normal,build` selection.
It verifies every selected name/version/source/checksum against the actual
`Cargo.lock`; packages in the wider metadata-only non-dev closure are recorded
separately with `selected=false`, never counted as selected notices. Packages
whose declared license has no actual license text file are recorded as
`license_text_status=missing`; TEST-ONLY CI may explicitly pass
`--allow-incomplete-license-text`, while production candidate generation and SBOM
verification fail closed on that state.

For reviewed crates, `scripts/license-evidence/index.json` pins the exact
crates.io version and checksum, upstream commit, Git blob and file SHA-256.
Update the index digest in `rust_license_evidence.py` only after reviewing
the replacement source bytes. The nine upstream fallbacks are offline.
For sse-stream 0.2.6 both packaged licenses must also match the reviewed
archive bytes. Its blob IDs are computed over the archive files.
The rmcp and rmcp-macros notices preserve the MIT to Apache-2.0 transition
and CC-BY-4.0 documentation terms. Tree-sitter includes the separate Unicode
notice alongside the root MIT license. Cargo declarations remain metadata.
SBOM `--verify-only` requires both Rust notice files next to the SBOM and
checks the workspace Cargo.lock (or an explicit `--cargo-lock`).
Publication reads the index, its SHA-256 pin and all reviewed license bytes
as Git blobs from the candidate commit. Keep the single literal
`INDEX_SHA256` assignment in the existing format. Missing or ambiguous
pins fail verification. Only the current verifier runs. Signer and
revocation checks remain governed by the publication workflow.

The wheelhouse's `THIRD_PARTY_PYTHON.json` and `THIRD_PARTY_NOTICES.txt` stay
the Python source of truth. `scripts/generate_release_sbom.py` builds a
timestamp-free deterministic CycloneDX 1.5 SBOM from those two inventories
and the actual wheelhouse manifest, then writes and verifies its SHA-256
sidecar. The installer carries `THIRD_PARTY_RUST.json`, `THIRD_PARTY_RUST.txt`,
`RELEASE_SBOM.cdx.json`, and `RELEASE_SBOM.cdx.json.sha256` under
`release-evidence/` when built with `-RequireReleaseEvidence`.
`scripts/verify_release_evidence.py` rechecks, without building or signing,
the SBOM indexer/lock/profile and Rust/Python notice hashes against candidate
artifacts and Git blobs at the frozen candidate commit; the publisher runs it
before publication.

## Parallel hardening

Hardening work uses a separate `hardening/*` branch. It must not be merged into
the frozen candidate commit after review. If a hardening change is required for
the release, it becomes a new release commit and restarts CI, review, signing,
and clean-Windows verification.

The first hardening slice is:

1. make mypy blocking in measured increments;
2. extend the offline-MVP CycloneDX SBOM work with a pinned dependency audit
   and broader compliance review;
3. record coverage baselines before setting percentage targets;
4. classify production `unwrap()` and `expect()` calls, using `INVARIANT`
   comments only where a panic is demonstrably unreachable;
5. expand configured-boundary, corrupt-input, and MCP transport contract tests;
6. keep all `ibcmd` writes disabled in the public release.

Portable ZIP, performance budgets, status UX, log rotation, and broader
platform matrices remain post-publication reliability work. They do not block
the first signed installer.
