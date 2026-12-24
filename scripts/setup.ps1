[CmdletBinding()]
param(
  [string]$WorkbenchRoot = $(if ($PSScriptRoot) { Split-Path -Parent $PSScriptRoot } else { $PWD.Path }),
  [string]$ReleaseTag = "",
  [string]$IndexerSha256 = "",
  [switch]$RecreateVenv,
  [switch]$SkipBinaryDownload,
  [switch]$Offline,
  [string]$Wheelhouse
)

$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "local_path_safety.ps1")
$root = Resolve-WorkbenchLocalPath $WorkbenchRoot
$venvDir = Join-Path $root ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
$setupLockPath = Join-Path $root ".setup-runtime.lock"
$setupPendingPath = Join-Path $root ".setup-runtime.pending.json"
$activeRecordPath = Join-Path $root ".setup-runtime-active.json"
$offlineRequestPath = Join-Path $root "offline-payload-request.json"
$releaseDir = Join-Path $root "tools\code-index-mcp\target\release"
$binaryPath = Join-Path $releaseDir "bsl-indexer.exe"
$rootProductionLock = Join-Path $root "requirements-production.lock"
$productionLock = $rootProductionLock
$defaultWheelhouse = [string]::IsNullOrWhiteSpace($Wheelhouse)
$payloadGeneration = $null
$wheelhouseManifestSha = $null
$payloadMode = "online"
$expectedIndexerVersion = "code-index 0.45.0"

function Write-Step([string]$Message) { Write-Host "  [INFO] $Message" }
function Write-Ok([string]$Message) { Write-Host "  [OK] $Message" }

function Assert-TrustedHostPythonPath([string]$Path) {
  $full = Resolve-WorkbenchLocalPath $Path
  if (Test-WorkbenchSameOrInside $full $root) {
    throw "Host Python must be outside WorkbenchRoot. Deactivate the existing environment and use approved host CPython; no old runtime executed."
  }
  Assert-WorkbenchLocalFile $full -MustExist
  return $full
}

function Find-Python {
  if (-not [string]::IsNullOrWhiteSpace($env:VIRTUAL_ENV)) {
    throw "Deactivate the active Python environment before setup. Use approved host CPython outside WorkbenchRoot."
  }
  $python = Get-Command python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($python) { return @{ Command = (Assert-TrustedHostPythonPath $python.Source); Args = @() } }

  $py = Get-Command py -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($py) { return @{ Command = (Assert-TrustedHostPythonPath $py.Source); Args = @("-3") } }

  throw "Python 3.10+ not found. Install approved host Python and rerun scripts\setup.ps1."
}

function Invoke-HostPython {
  param(
    [hashtable]$PythonSpec,
    [string[]]$Arguments
  )
  & $PythonSpec.Command @($PythonSpec.Args + @("-I") + $Arguments)
}

function Assert-OfflineHostPython([hashtable]$PythonSpec) {
  $probe = Invoke-HostPython -PythonSpec $PythonSpec -Arguments @(
    "-c",
    "import json, struct, sys; print(json.dumps({'major': sys.version_info.major, 'minor': sys.version_info.minor, 'bits': struct.calcsize('P') * 8, 'platform': sys.platform, 'implementation': sys.implementation.name}))"
  )
  if ($LASTEXITCODE -ne 0) { throw "Unable to inspect host Python for offline setup." }
  $info = $probe | ConvertFrom-Json
  if ($info.major -ne 3 -or $info.minor -ne 11 -or $info.bits -ne 64 -or $info.platform -ne "win32" -or $info.implementation -ne "cpython") {
    throw "Offline setup requires 64-bit CPython 3.11 on Windows; got Python $($info.major).$($info.minor), $($info.bits)-bit, $($info.platform)."
  }
}

function Get-InstallerSelectionIdentity {
  Assert-WorkbenchLocalFile $rootProductionLock -MustExist -Writable
  $requestSha = $null
  if ($null -ne (Get-WorkbenchLocalAttributes $offlineRequestPath)) {
    Assert-WorkbenchLocalFile $offlineRequestPath -MustExist -Writable
    $requestSha = (Get-FileHash -LiteralPath $offlineRequestPath -Algorithm SHA256).Hash.ToLowerInvariant()
  }
  return @{
    RootLockSha = (Get-FileHash -LiteralPath $rootProductionLock -Algorithm SHA256).Hash.ToLowerInvariant()
    RequestSha = $requestSha
  }
}

function Assert-InstallerSelectionIdentity([hashtable]$Expected) {
  $current = Get-InstallerSelectionIdentity
  if ($current.RootLockSha -ne $Expected.RootLockSha -or $current.RequestSha -ne $Expected.RequestSha) {
    throw "Installed root lock or offline payload request changed during setup. No new runtime activation."
  }
}

# The installed selector is a pending request, never proof of activation.
# Only absence permits the source-checkout legacy path. A malformed request
# must fail closed; never guess a generation or fall back to old wheels.
function Select-OfflinePayload {
  if (-not $defaultWheelhouse) {
    return @{ Mode = "offline-explicit"; Generation = $null; Wheelhouse = $Wheelhouse; Lock = $productionLock }
  }
  if ($null -eq (Get-WorkbenchLocalAttributes $offlineRequestPath)) {
    return @{ Mode = "offline-legacy"; Generation = $null; Wheelhouse = (Join-Path $root "offline-wheelhouse"); Lock = $productionLock }
  }

  Assert-WorkbenchLocalFile $offlineRequestPath -MustExist -Writable
  $request = Get-Content -LiteralPath $offlineRequestPath -Raw | ConvertFrom-Json
  if ($request.schema_version -isnot [int] -and $request.schema_version -isnot [long]) {
    throw "Invalid offline payload request schema."
  }
  if ($request.schema_version -ne 1 -or $request.kind -cne "1c-workbench-offline-payload-request" -or
      $request.production_lock_sha256 -isnot [string] -or
      $request.production_lock_sha256 -cnotmatch '^[0-9a-f]{64}\z') {
    throw "Invalid offline payload request identity."
  }
  if ($null -eq $request.generation) {
    throw "Installer has no bundled offline payload. Supply an explicitly verified -Wheelhouse matching the production lock."
  }
  if ($request.generation -isnot [string] -or $request.generation -cnotmatch '^[0-9a-f]{64}\z') {
    throw "Invalid offline payload generation."
  }
  if ((Get-FileHash -LiteralPath $productionLock -Algorithm SHA256).Hash -ne $request.production_lock_sha256) {
    throw "Offline payload request does not match the installed production lock."
  }
  $generationRoot = Join-Path (Join-Path $root "offline-payloads") $request.generation
  Assert-WorkbenchLocalDirectory $generationRoot -MustExist
  $generationLock = Join-Path $generationRoot "requirements-production.lock"
  $generationWheels = Join-Path $generationRoot "wheelhouse"
  Assert-WorkbenchLocalFile $generationLock -MustExist -Writable
  Assert-WorkbenchLocalDirectory $generationWheels -MustExist
  Assert-WorkbenchLocalTree $generationRoot -Writable
  $members = @(Get-ChildItem -LiteralPath $generationRoot -Force | ForEach-Object Name)
  if (@(Compare-Object @("requirements-production.lock", "wheelhouse") $members).Count -ne 0) {
    throw "Offline payload generation has unlisted root entries."
  }
  if ((Get-FileHash -LiteralPath $generationLock -Algorithm SHA256).Hash -ne $request.production_lock_sha256) {
    throw "Offline payload generation lock mismatch."
  }
  $manifest = Join-Path $generationWheels "SHA256SUMS.txt"
  Assert-WorkbenchLocalFile $manifest -MustExist -Writable
  if ((Get-FileHash -LiteralPath $manifest -Algorithm SHA256).Hash -ne $request.generation) {
    throw "Offline payload generation manifest mismatch."
  }
  return @{ Mode = "offline-versioned"; Generation = $request.generation; Wheelhouse = $generationWheels; Lock = $generationLock }
}

function Assert-Wheelhouse([string]$Path) {
  if (-not (Test-Path -LiteralPath $Path -PathType Container)) {
    throw "Offline wheelhouse not found: $Path"
  }
  $manifest = Join-Path $Path "SHA256SUMS.txt"
  if (-not (Test-Path -LiteralPath $manifest -PathType Leaf)) {
    throw "Offline wheelhouse checksum manifest not found: $manifest"
  }
  $manifestNames = @()
  foreach ($line in Get-Content -LiteralPath $manifest) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    if ($line -notmatch '^(?<hash>[0-9a-fA-F]{64})\s{2}(?<name>[^\\/]+)$') {
      throw "Invalid wheelhouse checksum line: $line"
    }
    $wheel = Join-Path $Path $Matches.name
    $manifestNames += $Matches.name
    if (-not (Test-Path -LiteralPath $wheel -PathType Leaf)) {
      throw "Wheelhouse file listed in manifest is missing: $wheel"
    }
    $actual = (Get-FileHash -LiteralPath $wheel -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $Matches.hash.ToLowerInvariant()) {
      throw "Wheelhouse checksum mismatch for $($Matches.name)"
    }
  }
  $actualNames = @(
    Get-ChildItem -LiteralPath $Path -File -Force |
      Where-Object Name -ne "SHA256SUMS.txt" |
      ForEach-Object Name
  )
  if (@(Compare-Object $manifestNames $actualNames).Count -ne 0) {
    throw "Offline wheelhouse manifest does not exactly cover its files: $Path"
  }

  foreach ($required in @("wheelhouse-metadata.json", "THIRD_PARTY_PYTHON.json", "THIRD_PARTY_NOTICES.txt")) {
    if ($manifestNames -notcontains $required) { throw "Wheelhouse manifest omits $required" }
  }
  foreach ($name in $manifestNames) {
    if ($name -notlike "*.whl" -and $name -notin @("wheelhouse-metadata.json", "THIRD_PARTY_PYTHON.json", "THIRD_PARTY_NOTICES.txt")) {
      throw "Unexpected wheelhouse payload: $name"
    }
  }
  $wheelMetadata = Get-Content -LiteralPath (Join-Path $Path "wheelhouse-metadata.json") -Raw | ConvertFrom-Json
  if ($wheelMetadata.schema_version -ne 1 -or $wheelMetadata.python_abi -ne "cp311" -or
      $wheelMetadata.architecture -ne "windows-x64" -or
      $wheelMetadata.python -notmatch '^3\.11\.' -or
      $wheelMetadata.lock_file -ne "requirements-production.lock" -or
      $wheelMetadata.lock_sha256 -ne (Get-FileHash -LiteralPath $productionLock -Algorithm SHA256).Hash) {
    throw "Offline wheelhouse metadata does not match the Windows-x64 CPython 3.11 production lock."
  }
  if (@(Get-ChildItem -LiteralPath $Path -Directory -Force).Count -ne 0) {
    throw "Offline wheelhouse cannot contain subdirectories."
  }
  if ($wheelMetadata.wheel_count -ne @(Get-ChildItem -LiteralPath $Path -File -Filter "*.whl").Count -or
      $wheelMetadata.wheel_count -lt 1) {
    throw "Offline wheelhouse wheel count mismatch."
  }
}

function Assert-IndexerPin {
  if ($IndexerSha256 -notmatch '^[0-9a-fA-F]{64}\z') {
    throw "Setup requires -IndexerSha256 from the independently verified build/release manifest (or approved source-build record). No indexer executed."
  }
}

function Assert-VerifiedIndexer([string]$Path) {
  Assert-IndexerPin
  if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
    throw "Verified indexer required at: $Path"
  }
  $actual = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
  if ($actual -ne $IndexerSha256) {
    throw "Indexer SHA256 mismatch. Expected $IndexerSha256, got $actual. No indexer executed."
  }
  $version = (& $Path --version 2>$null | Out-String).Trim()
  if ($LASTEXITCODE -ne 0 -or $version -ne $expectedIndexerVersion) {
    throw "Verified indexer version mismatch. Expected $expectedIndexerVersion, got $version."
  }
}

function Install-Requirements([string]$PythonExe) {
  if (-not (Test-Path -LiteralPath $productionLock -PathType Leaf)) {
    throw "Production requirements lock not found: $productionLock"
  }
  $installArgs = @(
    "-I", "-m", "pip", "install", "--disable-pip-version-check",
    "--require-hashes", "-r", $productionLock
  )
  if ($Offline) {
    $installArgs += @("--no-index", "--find-links", $Wheelhouse, "--only-binary=:all:", "--no-cache-dir")
    Write-Step "Installing locked requirements from verified offline wheelhouse: $Wheelhouse"
  } else {
    Write-Step "Installing locked production requirements from package index"
  }
  $oldPipConfig = $env:PIP_CONFIG_FILE
  try {
    if ($Offline) {
      # Use exact Windows os.devnull spelling; pip compares the string.
      $env:PIP_CONFIG_FILE = "nul" # pip disables config-file loading with os.devnull.
      $installArgs = @("-I", "-m", "pip", "--isolated") + @($installArgs[3..($installArgs.Count - 1)])
    }
    & $PythonExe @installArgs
    if ($LASTEXITCODE -ne 0) { throw "pip install failed for production requirements lock." }
  } finally {
    if ($Offline) { $env:PIP_CONFIG_FILE = $oldPipConfig }
  }
}

function Ensure-BslIndexer {
  if ($Offline) {
    Assert-VerifiedIndexer -Path $binaryPath
    return # Offline mode never downloads an indexer.
  }
  if ($SkipBinaryDownload) {
    if (-not [string]::IsNullOrEmpty($IndexerSha256) -or -not [string]::IsNullOrEmpty($ReleaseTag)) {
      Assert-VerifiedIndexer -Path $binaryPath
      Write-Ok "Existing indexer verified; download skipped."
    } else {
      Write-Step "Python-only setup requested: indexer not verified, downloaded, or executed."
    }
    return
  }

  Assert-IndexerPin
  if (Test-Path -LiteralPath $binaryPath) {
    Assert-VerifiedIndexer -Path $binaryPath
    Write-Ok "Existing bsl-indexer.exe verified: $binaryPath"
    return
  }

  if ([string]::IsNullOrWhiteSpace($ReleaseTag)) {
    throw "No approved release tag for the missing indexer. Pre-stage the exact verified binary or pass -ReleaseTag and -IndexerSha256."
  }

  New-Item -ItemType Directory -Force -Path $releaseDir | Out-Null
  $indexerUrl = "https://github.com/timoshinoleg-eng/1c-ai-workbench/releases/download/$ReleaseTag/bsl-indexer.exe"
  $tmpFile = Join-Path $env:TEMP ("bsl-indexer-{0}.exe" -f ([guid]::NewGuid().ToString("N")))
  try {
    Write-Step "Downloading bsl-indexer.exe from $ReleaseTag"
    Invoke-WebRequest -Uri $indexerUrl -OutFile $tmpFile -UseBasicParsing
    Assert-VerifiedIndexer -Path $tmpFile
    Move-Item -LiteralPath $tmpFile -Destination $binaryPath
    Write-Ok "bsl-indexer.exe downloaded and verified: $binaryPath"
  } finally {
    if (Test-Path -LiteralPath $tmpFile) { Remove-Item -LiteralPath $tmpFile -Force }
  }
}

# Cooperative setup lock. A persistent empty file is intentional. Never delete
# a lock path (another setup could acquire it between close and deletion).
function Open-SetupLock {
  try {
    Assert-WorkbenchLocalFile $setupLockPath -Writable
    return [IO.File]::Open($setupLockPath, [IO.FileMode]::OpenOrCreate,
      [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
  } catch {
    throw "Setup lock unavailable (another setup may be running): $setupLockPath ; $_"
  }
}

function Assert-NoPendingSetup {
  if ($null -ne (Get-WorkbenchLocalAttributes $setupPendingPath)) {
    throw "Unfinished or ambiguous runtime transaction: $setupPendingPath. Close Workbench clients, do not run the runtime, and inspect the journal and retained paths before explicitly resolving recovery. Setup will not guess or delete anything."
  }
}

function Assert-SetupPathAbsent([string]$Path) {
  if ($null -ne (Get-WorkbenchLocalAttributes $Path)) {
    throw "Expected an unused transaction path; refusing to overwrite: $Path"
  }
}

function Write-PendingSetup([hashtable]$Transaction) {
  Assert-NoPendingSetup
  # CreateNew never overwrites an existing journal. The immutable record names
  # every path before the first rename. Flush data to disk before mutation.
  $bytes = [Text.UTF8Encoding]::new($false).GetBytes(($Transaction | ConvertTo-Json -Depth 4))
  $journal = [IO.File]::Open($setupPendingPath, [IO.FileMode]::CreateNew,
    [IO.FileAccess]::Write, [IO.FileShare]::None)
  try {
    $journal.Write($bytes, 0, $bytes.Length)
    $journal.Flush($true)
  } finally {
    $journal.Dispose()
  }
}

function Resolve-PendingSetup([string]$Destination) {
  Assert-WorkbenchLocalFile $setupPendingPath -MustExist -Writable
  Assert-SetupPathAbsent $Destination
  # Retain the exact journal under a status-specific, unique history filename.
  # Same-volume exact rename; no Force and no destination-directory semantics.
  [IO.File]::Move($setupPendingPath, $Destination)
}

function Get-ActiveRuntimeDigest {
  if ($null -eq (Get-WorkbenchLocalAttributes $activeRecordPath)) { return $null }
  Assert-WorkbenchLocalFile $activeRecordPath -MustExist -Writable
  $previous = Get-Content -LiteralPath $activeRecordPath -Raw | ConvertFrom-Json
  if ($previous.kind -cne "1c-workbench-active-runtime" -or $previous.schema_version -ne 1 -or
      $previous.lock_sha256 -isnot [string] -or $previous.lock_sha256 -notmatch '^[0-9a-fA-F]{64}\z') {
    throw "Unexpected active runtime record. Preserve it for explicit recovery; no overwrite attempted."
  }
  return (Get-FileHash -LiteralPath $activeRecordPath -Algorithm SHA256).Hash
}

function Publish-ActiveRuntime([string]$NewRecord, [string]$PriorRecord, [string]$PreviousDigest,
                              [string]$TransactionId, [string]$LockSha, [string]$Journal, [hashtable]$InstallerIdentity) {
  Assert-SetupPathAbsent $NewRecord
  Assert-SetupPathAbsent $PriorRecord
  if ([string](Get-ActiveRuntimeDigest) -ne $PreviousDigest) {
    throw "Active runtime record changed during setup. No overwrite attempted."
  }
  $recordBytes = [Text.UTF8Encoding]::new($false).GetBytes(([ordered]@{
    schema_version = 1; kind = "1c-workbench-active-runtime"; transaction_id = $TransactionId
    mode = $payloadMode; generation = $payloadGeneration
    lock_sha256 = $LockSha.ToLowerInvariant(); wheelhouse_manifest_sha256 = $wheelhouseManifestSha
    installed_root_lock_sha256 = $InstallerIdentity.RootLockSha; installer_request_sha256 = $InstallerIdentity.RequestSha
    committed_journal = (Split-Path -Leaf $Journal); verified_utc = [DateTime]::UtcNow.ToString("o")
  } | ConvertTo-Json))
  $stream = [IO.File]::Open($NewRecord, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
  try { $stream.Write($recordBytes, 0, $recordBytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
  Assert-InstallerSelectionIdentity $InstallerIdentity
  if ([string]::IsNullOrEmpty($PreviousDigest)) {
    Assert-SetupPathAbsent $activeRecordPath
    [IO.File]::Move($NewRecord, $activeRecordPath)
  } else {
    if ([string](Get-ActiveRuntimeDigest) -ne $PreviousDigest) { throw "Active runtime record changed before commit." }
    Assert-SetupPathAbsent $PriorRecord
    [IO.File]::Replace($NewRecord, $activeRecordPath, $PriorRecord)
  }
}

function Invoke-FreshRuntimeTransaction([hashtable]$PythonSpec, [string]$ExpectedLockSha, [hashtable]$InstallerIdentity) {
  $previousAttributes = Get-WorkbenchLocalAttributes $venvDir
  $hadPrevious = $null -ne $previousAttributes
  if ($hadPrevious) {
    Assert-WorkbenchLocalDirectory $venvDir -MustExist
    # Do not move an unrelated/incomplete directory merely named .venv.
    Assert-WorkbenchLocalFile (Join-Path $venvDir "pyvenv.cfg") -MustExist -Writable
    Assert-WorkbenchLocalFile $venvPython -MustExist -Writable
    Assert-WorkbenchLocalTree $venvDir -Writable
  }

  $id = [guid]::NewGuid().ToString("N")
  $backup = Join-Path $root (".venv-backup-" + $id)
  $failed = Join-Path $root (".venv-failed-" + $id)
  $committed = Join-Path $root (".setup-runtime-" + $id + "-committed.json")
  $rolledBack = Join-Path $root (".setup-runtime-" + $id + "-rolledback.json")
  $newActive = Join-Path $root (".setup-runtime-" + $id + "-new-active.json")
  $priorActive = Join-Path $root (".setup-runtime-" + $id + "-prior-active.json")
  $previousActiveDigest = Get-ActiveRuntimeDigest
  foreach ($path in @($backup, $failed, $committed, $rolledBack, $newActive, $priorActive)) {
    Assert-SetupPathAbsent $path
  }
  $lockSha = (Get-FileHash -LiteralPath $productionLock -Algorithm SHA256).Hash
  if ($lockSha -ne $ExpectedLockSha) { throw "Production lock changed after setup preflight." }
  Assert-InstallerSelectionIdentity $InstallerIdentity
  Write-PendingSetup @{
    schema_version = 1; transaction_id = $id; started_utc = [DateTime]::UtcNow.ToString("o")
    runtime = $venvDir; had_previous = $hadPrevious; backup = $backup; failed_candidate = $failed
    committed_journal = $committed; rolledback_journal = $rolledBack
    requested_lock_sha256 = $lockSha; offline = [bool]$Offline
    requested_generation = $payloadGeneration; requested_wheelhouse_manifest_sha256 = $wheelhouseManifestSha
    installed_root_lock_sha256 = $InstallerIdentity.RootLockSha; installer_request_sha256 = $InstallerIdentity.RequestSha
    active_record = $activeRecordPath; previous_active_sha256 = $previousActiveDigest
    new_active_record = $newActive; retained_prior_active_record = $priorActive
  }

  $previousMoved = $false
  $creationStarted = $false
  try {
    if ($hadPrevious) {
      # Root was checked recursively above; recheck rename endpoints immediately.
      Assert-WorkbenchLocalDirectory $venvDir -MustExist
      Assert-SetupPathAbsent $backup
      [IO.Directory]::Move($venvDir, $backup)
      $previousMoved = $true
      Write-Step "Previous runtime retained, not executed or verified: $backup"
    }
    Assert-SetupPathAbsent $venvDir
    $creationStarted = $true
    Write-Step "Creating fresh .venv at its permanent path"
    Invoke-HostPython -PythonSpec $PythonSpec -Arguments @("-m", "venv", $venvDir)
    if ($LASTEXITCODE -ne 0) { throw "python -m venv failed" }

    Assert-WorkbenchLocalFile $venvPython -MustExist -Writable
    Assert-WorkbenchLocalTree $venvDir -Writable
    Write-Ok "Using fresh .venv: $venvPython"
    if ($Offline) { Assert-OfflineHostPython @{ Command = $venvPython; Args = @() } }

    if ($Offline) {
      Write-Step "Offline mode: no pip upgrade, package index or binary download. Network isolation must be enforced by the host."
    } else {
      Write-Step "Upgrading pip"
      & $venvPython -I -m pip install --disable-pip-version-check --upgrade pip
      if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed" }
    }

    Install-Requirements -PythonExe $venvPython
    Assert-WorkbenchLocalTree $venvDir -Writable
    if ((Get-FileHash -LiteralPath $productionLock -Algorithm SHA256).Hash -ne $lockSha) {
      throw "Production lock changed during setup."
    }
    foreach ($pkg in @("fastmcp", "pydantic", "httpx", "lxml")) {
      & $venvPython -I -c "import $pkg; print('$pkg OK')" 2>&1 | ForEach-Object { Write-Host "  $_" }
      if ($LASTEXITCODE -ne 0) { throw "$pkg import failed" }
    }
    Assert-WorkbenchLocalFile $productionLock -MustExist -Writable
    if ((Get-FileHash -LiteralPath $productionLock -Algorithm SHA256).Hash -ne $lockSha) {
      throw "Production lock changed during runtime verification."
    }
    if ($Offline) {
      Assert-Wheelhouse $Wheelhouse
      if ((Get-FileHash -LiteralPath (Join-Path $Wheelhouse "SHA256SUMS.txt") -Algorithm SHA256).Hash -ne $wheelhouseManifestSha) {
        throw "Wheelhouse manifest changed during runtime verification."
      }
    }
    Assert-InstallerSelectionIdentity $InstallerIdentity
  } catch {
    $originalError = $_
    # Roll back only known states. Never delete trees, overwrite endpoints or
    # attempt a guessed recovery. A failed rollback leaves the pending journal.
    try {
      Assert-WorkbenchLocalFile $setupPendingPath -MustExist -Writable
      Assert-SetupPathAbsent $failed
      $activeAttributes = Get-WorkbenchLocalAttributes $venvDir
      if ($creationStarted -and $null -ne $activeAttributes) {
        Assert-WorkbenchLocalTree $venvDir -Writable
        [IO.Directory]::Move($venvDir, $failed)
        Write-Warning "Failed candidate retained, do not execute it: $failed"
      }
      if ($previousMoved) {
        Assert-SetupPathAbsent $venvDir
        Assert-WorkbenchLocalDirectory $backup -MustExist
        Assert-WorkbenchLocalTree $backup -Writable
        [IO.Directory]::Move($backup, $venvDir)
        Write-Warning "Previous .venv restored as-is; its integrity is not verified."
      } elseif ($hadPrevious) {
        # Failed first rename is recoverable only if old path demonstrably remains
        # and backup never appeared. Otherwise leave all paths for manual recovery.
        Assert-SetupPathAbsent $backup
        Assert-WorkbenchLocalDirectory $venvDir -MustExist
        Assert-WorkbenchLocalTree $venvDir -Writable
      } else {
        Assert-SetupPathAbsent $venvDir
        Assert-SetupPathAbsent $backup
      }
      Resolve-PendingSetup $rolledBack
    } catch {
      throw "Runtime setup failed and recovery is incomplete; do not execute .venv. Inspect $setupPendingPath and retained paths. Original: $originalError ; Recovery: $_"
    }
    throw $originalError
  }

  # Once the new runtime is verified, a journal-rename failure is ambiguous.
  # Do not start a second implicit rollback; leave pending evidence for recovery.
  try {
    Assert-InstallerSelectionIdentity $InstallerIdentity
    Publish-ActiveRuntime -NewRecord $newActive -PriorRecord $priorActive -PreviousDigest $previousActiveDigest -TransactionId $id -LockSha $lockSha -Journal $committed -InstallerIdentity $InstallerIdentity
    Resolve-PendingSetup $committed
  } catch {
    throw "Fresh runtime checks passed but transaction commit could not be confirmed. Do not start Workbench; inspect $setupPendingPath and retained paths. $_"
  }
}

Write-Host "=== 1C AI Workbench Setup ==="
Write-Host "Root: $root"

Assert-WorkbenchLocalDirectory $root -MustExist
$setupLock = Open-SetupLock
try {
  Assert-NoPendingSetup
  Assert-WorkbenchLocalDirectory $venvDir
  Assert-WorkbenchLocalFile $binaryPath -Writable
  Assert-WorkbenchLocalFile $productionLock -MustExist -Writable
  $installerIdentity = Get-InstallerSelectionIdentity
  if ($Offline) {
    $selection = Select-OfflinePayload
    $Wheelhouse = Resolve-WorkbenchLocalPath $selection.Wheelhouse
    $productionLock = $selection.Lock
    $payloadMode = $selection.Mode
    $payloadGeneration = $selection.Generation
    Assert-WorkbenchDisjoint $venvDir $Wheelhouse
    Assert-WorkbenchLocalDirectory $Wheelhouse -MustExist
    Assert-WorkbenchLocalTree $Wheelhouse -Writable
  }
  Assert-InstallerSelectionIdentity $installerIdentity
  $preflightLockSha = (Get-FileHash -LiteralPath $productionLock -Algorithm SHA256).Hash
  Ensure-BslIndexer
  $pythonSpec = Find-Python
  Write-Ok "Host Python: $($pythonSpec.Command) $($pythonSpec.Args -join ' ')"
  if ($Offline) {
    Assert-OfflineHostPython $pythonSpec
    Assert-Wheelhouse $Wheelhouse
    $wheelhouseManifestSha = (Get-FileHash -LiteralPath (Join-Path $Wheelhouse "SHA256SUMS.txt") -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($null -ne $payloadGeneration -and $wheelhouseManifestSha -ne $payloadGeneration) {
      throw "Offline payload generation manifest changed after selection."
    }
  }
  if ($RecreateVenv) { Write-Step "-RecreateVenv retained for compatibility; setup now always builds fresh without deleting old runtime." }
  Write-Step "Close all Workbench clients before setup. The lock serializes setup operations only."
  Invoke-FreshRuntimeTransaction -PythonSpec $pythonSpec -ExpectedLockSha $preflightLockSha -InstallerIdentity $installerIdentity
  Write-Host "=== Setup complete ==="
} finally {
  $setupLock.Dispose()
}
