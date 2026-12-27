# Windows EXE Installer

The production Windows package is a per-user Inno Setup installer. Its default
location is `%LOCALAPPDATA%\1c-ai-workbench`; administrator privileges are not
required.

## Production boundary

The installer contains the workbench, `bsl-indexer.exe`, the exact Python
dependency lock, and an optional verified offline wheelhouse. It never bundles
proprietary 1C binaries, writes to a live 1C database, or installs optional
integration packs.

The target computer must already have 64-bit CPython 3.11. A production package
with the wheelhouse can create its virtual environment without network access:

```powershell
# Obtain this value from the approved release/build manifest, independently of the installed file.
$approvedIndexerSha256 = '<64 hex digits from verified build/release>'
.\scripts\setup.ps1 -Offline -SkipBinaryDownload -IndexerSha256 $approvedIndexerSha256
```

### First launch and shortcuts

The Start-menu and optional desktop shortcuts open the installation folder.
Read `START_HERE.md` (not the script `START_HERE.ps1`) in an approved viewer.
Without an editor or Markdown association, `type START_HERE.md` in Command
Prompt in that folder displays the guide without executing it. The optional
Finish action opens the same folder; it is unchecked and skipped during
silent installation. None of these entries runs Workbench scripts. The separate
PowerShell menu shortcut uses the existing policy, without a policy override;
if it is blocked, do not weaken the policy. The offline setup command above
is for a machine where these scripts are already approved.

### Fresh installation without PowerShell scripts

Clean Windows Sandbox testing of the earlier candidate found a real blocker:
the installer and host CPython installed successfully, but Windows Restricted
prevented `setup.ps1` from loading. Do not change execution policy or run a
script via a different PowerShell invocation to bypass that restriction.

An optional native CPython entry is provided for a **fresh installed package**
with the versioned bundled wheelhouse. From Command Prompt, use the absolute
path to approved, separately installed CPython 3.11 x64 outside Workbench:

```cmd
"C:\ApprovedPython\python.exe" -I "C:\Workbench\scripts\setup_offline_fresh.py" --workbench-root "C:\Workbench" --indexer-sha256 <approved-64-hex-digest>
```

Replace the example locations and digest with verified local values. This is
ordinary Python application code; it does not invoke PowerShell, enable
script execution, download anything or grant trust to any binary. Ensure
the machine's application-control policy permits the Python application and
verified binaries. The same installer selection, wheel hashes, pinned lock
and indexer version are checked. Existing runtimes and transaction history
are refused; failed setup retains its pending marker for manual recovery.
No upgrades, automatic recovery, arbitrary wheelhouse paths or online
installation are supported by this entry. Use a short private local path.

A successful fresh setup is not evidence of an isolated network, a live
query or a production release. The PowerShell menu remains a separate
entry and cannot be assumed to run under Restricted. Hosted installer CI
exercises the Python fresh setup, then the existing upgrade path; independent
disconnected Windows acceptance is still required. Use the native Python
collector directly for laboratory testing only after its runtime is verified
and the host policy permits it.

A new installer stages its dependency payload under
`offline-payloads/<manifest-sha256>/wheelhouse` with the matching
`requirements-production.lock` alongside it. The generation name is the exact
SHA-256 of the wheelhouse manifest, whose metadata also binds the lock bytes.
The installer never overlays a different generation and skips an already
existing generation instead of overwriting it. An existing corrupted
generation is not repaired automatically. Old generations and prior active
runtime records remain for controlled recovery; no automatic cleanup.

The managed `offline-payload-request.json` records the pending installer
selection, not the active runtime. Default offline setup validates the
request, generation manifest, generation-local lock, installed root lock,
exact wheel set and ABI before changing a runtime. A malformed or inconsistent
request fails closed, without choosing old wheels. Only successful runtime
verification atomically updates `.setup-runtime-active.json` (including exact
installed root-lock and raw request SHA-256); a failed setup
keeps the previous record and generation as well as restoring the prior runtime
path as-is. Source checkouts without a request file retain the legacy
`offline-wheelhouse` default; an explicit verified `-Wheelhouse` uses the
installed root lock and is recorded as an explicit source.

Offline mode verifies every wheel against the selected `SHA256SUMS.txt`,
uses the hash-locked `requirements-production.lock`, passes `--no-index` to pip,
does not upgrade pip, and does not download the indexer. Both the host and
runtime interpreter must be CPython 3.11 x64; wheelhouse metadata must match
the ABI and production lock. The approved indexer digest is checked before
executing it, even with `-SkipBinaryDownload`. Never derive the expected digest
from the installed file or use one from an unrelated build.

Close all Workbench clients and deactivate Python environments before setup.
Setup now always builds a fresh runtime at the final `.venv` path, including
same-lock reruns. It never executes or trusts the previous runtime. Existing
runtime directories are retained under unique `.venv-backup-*` names; on a
known failed setup, the failed candidate is retained as `.venv-failed-*` and
the previous runtime is restored **as-is, not newly verified**. The legacy
`-RecreateVenv` switch is accepted but no longer deletes a runtime.

A cooperative exclusive setup lock and a flushed
`.setup-runtime.pending.json` journal protect setup operations. An unfinished
or ambiguous journal prevents a subsequent setup attempt and blocks
START_HERE menu actions (checked on entry and before actions). Direct MCP
client/config/CLI paths bypass this launcher; do not start them or run `.venv` until an operator inspects the recorded paths, confirms
the correct state, and explicitly resolves recovery. Do not delete the
journal blindly or execute retained candidates/backups. Setup never performs
automatic cleanup of backups; retained directories and journal history may
consume disk space and survive uninstall. They are ignored by Git to reduce
accidental staging, not intended for source or release archives. Review them manually only after
successful independent verification and preservation of needed data.

This is runtime replacement, not an atomic installer/payload transaction.
The versioned dependency payload avoids stale wheel overlay; it is not a full
application rollback. Root application files and the root lock may have
changed even when an older runtime and its active-generation record are
restored. For an installed payload request, START_HERE refuses normal runtime,
indexing, diagnostics and config actions unless the committed active record
matches the current request bytes and root lock. Explicit setup/recovery
choices 1 and 12 and read-only reports/docs remain available; a source checkout
without an installer request keeps its legacy behavior. This is a menu gate,
not protection against a direct client bypass or concurrent uncooperative
writer. A preserved generation is evidence/recovery material, not automatic
permission to run mismatched code. The installer does not delete old
generations or rewrite them; use a separately approved recovery procedure if
the pending payload is corrupt. Setup lock coordinates setup only,
not independently launched clients or a hostile concurrent writer; close
clients before setup and keep the workspace private. A clean installer
upgrade between genuinely different payload generations remains a separate
acceptance gate.

The installer includes the offline review UI at
`prototypes/workbench-desktop/review.html` and the synthetic example at
`prototypes/workbench-desktop/index.html`, with their runtime JavaScript and
stylesheets only. Open either in a local browser; development fixtures and
screenshots are not required. This does not install a native desktop shell.

For air-gap acceptance, use an independent Windows VM with its network adapter
disabled; pip's `--no-index` and disabling the binary download are not evidence
of OS-level network isolation.

## Reproducible build

Install Inno Setup 6.7.3, build the Rust release binary, then run:

```powershell
.\scripts\23_prepare_offline_wheelhouse.ps1
.\scripts\19_build_windows_installer.ps1 `
  -AppVersion "0.9.0-rc1" `
  -OfflineWheelhouse ".\dist\offline-wheelhouse" `
  -RequireOfflineWheelhouse
```

The wheelhouse builder accepts only 64-bit CPython 3.11 on Windows, downloads
binary wheels from the hash-locked requirements, and writes wheel and lock
metadata. Generated wheels remain under `dist` and are not committed.
Preparation refuses to delete an existing output directory; specify a new
`-OutputDir` for a subsequent build. Installer generation staging uses the
verified wheelhouse manifest and lock.

The build produces:

```text
dist\installer\1c-ai-workbench-setup-<version>.exe
dist\installer\1c-ai-workbench-setup-<version>.exe.sha256
```

## Authenticode signing

Unsigned builds are supported for local testing. Production publication is
fail-closed and requires a real code-signing certificate available in the
Windows certificate store:

```powershell
.\scripts\19_build_windows_installer.ps1 `
  -AppVersion "0.9.0" `
  -OfflineWheelhouse ".\dist\offline-wheelhouse" `
  -RequireOfflineWheelhouse `
  -SignCertificateThumbprint "<real certificate thumbprint>" `
  -RequireSignature
```

The build uses SHA-256 for the file digest, RFC 3161 timestamping, and validates
the resulting Authenticode signature before returning success. No placeholder
certificate or self-signed production substitute is accepted.

The signed-candidate workflow signs standalone `bsl-indexer.exe` before
packaging the installer and signs the installer afterwards. Both signatures
must be valid with RFC 3161 timestamps and must match the non-empty
repository allow-list `release/allowed-signers.json`; the check uses the actual
certificate subject, issuer and thumbprint rather than values copied from the
candidate manifest. The selected Windows-store certificate is checked against
that policy **before** either `signtool` invocation, and the publisher also
requires the current `origin/main` policy to allow both actual signatures.
See `docs/RELEASE_SIGNING_AND_REVOCATION.md`.

The GitHub release workflow additionally requires encrypted repository secrets
`WINDOWS_SIGNING_CERT_PFX_BASE64` and
`WINDOWS_SIGNING_CERT_PFX_PASSWORD`. It imports the certificate only on the
ephemeral runner, verifies the signed installer, publishes checksums, and removes
the temporary PFX and certificate afterward.

## Upgrade and uninstall policy

The production AppId is stable and `UsePreviousAppDir=yes`, so an installer with
a newer version upgrades the existing per-user installation in place.

An older numeric version is rejected by default. An approved emergency rollback
can explicitly pass `/ALLOWDOWNGRADE=1`; this must be treated as a controlled
operator action, not as the normal update path.

- Managed application files are replaced during upgrade.
- `generated` and `logs` are treated as user data and are preserved during both
  upgrade and uninstall.
- The reproducible `.venv` and Python cache directories are removed by
  uninstall.
- Installed application files, shortcuts, and registry registration are removed
  by Inno Setup.

The remaining `generated`/`logs` directory can be archived or deleted manually
after the user confirms that its indexes, reports, and diagnostics are no longer
needed.

## Automated acceptance

The following test uses an isolated temporary directory and a non-production
AppId, so it cannot overwrite an existing installation:

```powershell
.\scripts\24_test_windows_installer.ps1 `
  -InstallerPath ".\dist\installer-ci1\1c-ai-workbench-setup-0.9.0.1.exe" `
  -IndexerSha256 $approvedIndexerSha256 `
  -UpgradeInstallerPath ".\dist\installer-ci2\1c-ai-workbench-setup-0.9.0.2.exe" `
  -UpgradeIndexerSha256 $approvedIndexerSha256
```

For these two packages built from the same independently verified binary,
the expected digests are identical. For different binaries, provide separate
approved digests. The test checks silent install, offline dependency installation, managed payload
presence (including UI assets), verified indexer digest, upgrade preservation, default downgrade rejection, runtime cleanup,
user-data preservation, and silent uninstall. CI also proves that
`-RequireSignature` rejects missing certificate material.

Release builds also pass `-ReleaseEvidenceDir <dir> -RequireReleaseEvidence`.
The directory contains `THIRD_PARTY_RUST.json`, `THIRD_PARTY_RUST.txt`,
`RELEASE_SBOM.cdx.json`, and `RELEASE_SBOM.cdx.json.sha256`; the installer
places them under `release-evidence/`. `-RequireReleaseEvidence` checks their
presence and the SBOM sidecar, and the smoke test compares installed bytes with
the source evidence. The installer also carries the exact
`tools/cc-1c-skills/LICENSE` alongside the existing upstream notices.

## External production prerequisite

The repository can prove all unsigned behavior and the fail-closed signing path.
Actual CA trust, timestamp availability, and Microsoft SmartScreen reputation
can only be verified after a real production Authenticode certificate is
provisioned. A production release must not be published until that signed run is
green.

## Transfer to a disconnected acceptance VM

The CI job uploads `workbench-windows-ci-test-only` only after its installer
smoke, upgrade and uninstall succeed. This is an unsigned, short-lived test
artifact, not a signed release. Its `installer-evidence.json` records the
intended branch head, actual checkout and tree, run/attempt, Windows version,
CPython ABI, wheelhouse manifest digest, expected indexer digest, and each
installer SHA-256.

Before using the package, match the intended head and tested tree to the
accepted candidate, and independently compute each installer SHA-256 against
the CI evidence. Transfer the exact package and evidence to a separate clean
Windows VM with CPython 3.11 x64 already installed. Disable its network
adapter as part of the controlled test environment, not the production
computer, then exercise the local installer, verified indexer and a meaningful
synthetic query. Do not disable endpoint protection to obtain a pass.

The CI JSON records independent disconnected install and real 1C as
`NOT_RUN`; update these only in a separate acceptance record based on the
actual independent test. Do not publish the unsigned installer as a release.

The test-only artifact includes the public qualified synthetic export in
`acceptance/fixture` and a standard-library test harness in
`acceptance/windows_acceptance_handoff.py`. The CI evidence identifies the
source paths, exact Git blob IDs and SHA-256 of the transferred files; it also
identifies the scripts expected inside the installed package. Get the artifact
from the verified run/attempt, and independently check the evidence's head,
checkout/tree, hashes and run ID before executing either the test installer or
the harness. In particular, check the harness SHA-256 against
`installer-evidence.json` before running it.

On the disconnected VM (CPython 3.11 x64 already installed), substitute the
independently verified head/tree/run ID and paths below. The first command
validates transfer integrity, not install or query success. Install the first
test-only package to a fresh isolated directory using the approved installer
digest; do not install over a production copy. Run verified offline setup with
the indexer digest from CI, then run the installed query:

```powershell
python .\acceptance\windows_acceptance_handoff.py verify `
  --handoff . --expected-head $expectedHead --expected-tree $expectedTree `
  --expected-run-id $expectedRun
# After isolated test installation and verified offline setup:
python .\acceptance\windows_acceptance_handoff.py query `
  --handoff . --expected-head $expectedHead --expected-tree $expectedTree `
  --expected-run-id $expectedRun --installed-root $installed `
  --output C:\workbench-acceptance-new
```

The query uses the actual installed, hash-checked PowerShell wrapper and Python
scripts (not a repository copy), the installed indexer's approved SHA-256 and
the transferred public fixture. It runs qualified preflight, collects live
local MCP findings, checks a known procedure and matched evidence, and verifies
the fixture is unchanged. It does not require pytest, Node.js or Git on the
acceptance VM. A successful result is `PASS_SYNTHETIC`; network isolation is
an independent operator attestation and real 1C remains `NOT_RUN`.
