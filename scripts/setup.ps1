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

$root = (Resolve-Path -LiteralPath $WorkbenchRoot).Path
$venvDir = Join-Path $root ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
$releaseDir = Join-Path $root "tools\code-index-mcp\target\release"
$binaryPath = Join-Path $releaseDir "bsl-indexer.exe"
$productionLock = Join-Path $root "requirements-production.lock"
if ([string]::IsNullOrWhiteSpace($Wheelhouse)) {
  $Wheelhouse = Join-Path $root "offline-wheelhouse"
}
$expectedIndexerVersion = "code-index 0.45.0"

function Write-Step([string]$Message) { Write-Host "  [INFO] $Message" }
function Write-Ok([string]$Message) { Write-Host "  [OK] $Message" }

function Find-Python {
  $python = Get-Command python -ErrorAction SilentlyContinue
  if ($python) { return @{ Command = $python.Source; Args = @() } }

  $py = Get-Command py -ErrorAction SilentlyContinue
  if ($py) { return @{ Command = $py.Source; Args = @("-3") } }

  throw "Python 3.10+ not found. Install Python and rerun scripts\setup.ps1."
}

function Invoke-HostPython {
  param(
    [hashtable]$PythonSpec,
    [string[]]$Arguments
  )
  & $PythonSpec.Command @($PythonSpec.Args + $Arguments)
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
    "-m", "pip", "install", "--disable-pip-version-check",
    "--require-hashes", "-r", $productionLock
  )
  if ($Offline) {
    $installArgs += @("--no-index", "--find-links", $Wheelhouse, "--only-binary=:all:", "--no-cache-dir")
    Write-Step "Installing locked requirements from verified offline wheelhouse: $Wheelhouse"
  } else {
    Write-Step "Installing locked production requirements from package index"
  }
  & $PythonExe @installArgs
  if ($LASTEXITCODE -ne 0) { throw "pip install failed for production requirements lock." }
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

Write-Host "=== 1C AI Workbench Setup ==="
Write-Host "Root: $root"

Ensure-BslIndexer
$pythonSpec = Find-Python
Write-Ok "Host Python: $($pythonSpec.Command) $($pythonSpec.Args -join ' ')"
if ($Offline) {
  Assert-OfflineHostPython $pythonSpec
  Assert-Wheelhouse $Wheelhouse
}

if ($RecreateVenv -and (Test-Path -LiteralPath $venvDir)) {
  Write-Step "Removing existing .venv"
  Remove-Item -LiteralPath $venvDir -Recurse -Force
}

if (-not (Test-Path -LiteralPath $venvPython)) {
  Write-Step "Creating .venv"
  Invoke-HostPython -PythonSpec $pythonSpec -Arguments @("-m", "venv", $venvDir)
  if ($LASTEXITCODE -ne 0) { throw "python -m venv failed" }
}

if (-not (Test-Path -LiteralPath $venvPython)) { throw ".venv creation failed: $venvPython" }
Write-Ok "Using .venv: $venvPython"
if ($Offline) { Assert-OfflineHostPython @{ Command = $venvPython; Args = @() } }

if ($Offline) {
  Write-Step "Offline mode: no pip upgrade, package index or binary download. Network isolation must be enforced by the host."
} else {
  Write-Step "Upgrading pip"
  & $venvPython -m pip install --disable-pip-version-check --upgrade pip
  if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed" }
}

Install-Requirements -PythonExe $venvPython

foreach ($pkg in @("fastmcp", "pydantic", "httpx", "lxml")) {
  & $venvPython -c "import $pkg; print('$pkg OK')" 2>&1 | ForEach-Object { Write-Host "  $_" }
  if ($LASTEXITCODE -ne 0) { throw "$pkg import failed" }
}

Write-Host "=== Setup complete ==="
