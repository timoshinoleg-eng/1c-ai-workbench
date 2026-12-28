[CmdletBinding()]
param(
  [Parameter(Mandatory)][string]$InstallerPath,
  [Parameter(Mandatory)][string]$IndexerSha256,
  [string]$UpgradeIndexerSha256,
  [string]$UpgradeInstallerPath,
  [string]$TestRoot,
  [string]$ReleaseEvidenceDir,
  [switch]$RequireReleaseEvidence,
  [switch]$SkipOfflineSetup,
  [switch]$UsePythonFreshSetup,
  [switch]$RequireSignature,
  [switch]$KeepArtifacts
)

$ErrorActionPreference = "Stop"
if ($IndexerSha256 -notmatch '^[0-9a-fA-F]{64}$') { throw "Provide the approved build SHA256 as -IndexerSha256." }
if (-not [string]::IsNullOrWhiteSpace($UpgradeInstallerPath) -and $UpgradeIndexerSha256 -notmatch '^[0-9a-fA-F]{64}$') {
  throw "Provide the approved upgrade build SHA256 as -UpgradeIndexerSha256."
}
$releaseEvidenceNames = @(
  "THIRD_PARTY_RUST.json",
  "THIRD_PARTY_RUST.txt",
  "RELEASE_SBOM.cdx.json",
  "RELEASE_SBOM.cdx.json.sha256"
)
if ($RequireReleaseEvidence) {
  if ([string]::IsNullOrWhiteSpace($ReleaseEvidenceDir)) {
    throw "RequireReleaseEvidence requires -ReleaseEvidenceDir."
  }
  $ReleaseEvidenceDir = (Resolve-Path -LiteralPath $ReleaseEvidenceDir).Path
  foreach ($name in $releaseEvidenceNames) {
    if (-not (Test-Path -LiteralPath (Join-Path $ReleaseEvidenceDir $name) -PathType Leaf)) {
      throw "Release evidence missing: $name"
    }
  }
}
$InstallerPath = (Resolve-Path -LiteralPath $InstallerPath).Path
if (-not [string]::IsNullOrWhiteSpace($UpgradeInstallerPath)) {
  $UpgradeInstallerPath = (Resolve-Path -LiteralPath $UpgradeInstallerPath).Path
}
$tempRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
if ([string]::IsNullOrWhiteSpace($TestRoot)) {
  $TestRoot = Join-Path $tempRoot ("1c-ai-installer-test-" + [guid]::NewGuid().ToString("N"))
}
$TestRoot = [System.IO.Path]::GetFullPath($TestRoot)
$testLeaf = Split-Path -Leaf $TestRoot
if (-not $TestRoot.StartsWith($tempRoot, [System.StringComparison]::OrdinalIgnoreCase) -or $testLeaf -notlike "1c-ai-installer-test-*") {
  throw "TestRoot must be a dedicated 1c-ai-installer-test-* directory under $tempRoot`: $TestRoot"
}

$installDir = Join-Path $TestRoot "installed"
$logDir = Join-Path $TestRoot "logs"
$sentinelRelative = "generated\installer-upgrade-preservation.txt"
$sentinelPath = Join-Path $installDir $sentinelRelative

function Invoke-Installer {
  param([string]$Path, [string]$LogName)
  $logPath = Join-Path $logDir $LogName
  $arguments = @(
    "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-",
    "/DIR=`"$installDir`"", "/LOG=`"$logPath`""
  )
  $process = Start-Process -FilePath $Path -ArgumentList $arguments -Wait -PassThru
  if ($process.ExitCode -ne 0) { throw "Installer failed with exit code $($process.ExitCode). Log: $logPath" }
}

function Assert-DowngradeBlocked {
  param([string]$Path)
  $logPath = Join-Path $logDir "downgrade-blocked.log"
  $process = Start-Process -FilePath $Path -ArgumentList @(
    "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-",
    "/DIR=`"$installDir`"", "/LOG=`"$logPath`""
  ) -Wait -PassThru
  if ($process.ExitCode -eq 0) { throw "Downgrade unexpectedly succeeded. Log: $logPath" }
}

$requiredPayload = @(
    "AUTHORS.md",
    "LICENSE",
    "NOTICE",
    "tools\cc-1c-skills\LICENSE",
    "tools\code-index-mcp\LICENSE",
    "START_HERE.ps1",
    "START_HERE.md",
    "docs\WINDOWS_EXE_INSTALLER.md",
    "requirements-production.lock",
    "scripts\setup.ps1",
    "scripts\setup_offline_fresh.py",
    "scripts\export_safety.py",
    "tools\code-index-mcp\target\release\bsl-indexer.exe",
    "prototypes\workbench-desktop\index.html",
    "prototypes\workbench-desktop\review.html",
    "prototypes\workbench-desktop\shell-theme.css",
    "prototypes\workbench-desktop\shell-theme.js",
    "prototypes\workbench-desktop\review.css",
    "prototypes\workbench-desktop\review-core.js",
    "prototypes\workbench-desktop\decision-core.js",
    "prototypes\workbench-desktop\review.js"
  )
if ($RequireReleaseEvidence) {
  $requiredPayload += $releaseEvidenceNames | ForEach-Object { "release-evidence\$_" }
}

function Assert-InstalledPayload {
  param([string]$ExpectedSha256)
  foreach ($relativePath in $requiredPayload) {
    $path = Join-Path $installDir $relativePath
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Installed payload missing: $path" }
  }
  foreach ($relative in @("START_HERE.md", "docs\WINDOWS_EXE_INSTALLER.md")) {
    $sourceGuide = Join-Path (Split-Path -Parent $PSScriptRoot) $relative
    $installedGuide = Join-Path $installDir $relative
    if ((Get-FileHash -LiteralPath $sourceGuide -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $installedGuide -Algorithm SHA256).Hash) {
      throw "Installed first-launch guide SHA256 mismatch: $relative"
    }
  }
  # Check the original license accompanies the binary and the packaged NOTICE
  # includes the entire upstream text, not only a reference to it.
  $sourceLicensePath = Join-Path $PSScriptRoot "..\tools\code-index-mcp\LICENSE"
  $installedLicensePath = Join-Path $installDir "tools\code-index-mcp\LICENSE"
  $sourceLicenseSha256 = (Get-FileHash -LiteralPath $sourceLicensePath -Algorithm SHA256).Hash
  $installedLicenseSha256 = (Get-FileHash -LiteralPath $installedLicensePath -Algorithm SHA256).Hash
  if ($installedLicenseSha256 -ne $sourceLicenseSha256) { throw "Installed code-index-mcp LICENSE differs from source." }
  $sourceCcLicensePath = Join-Path $PSScriptRoot "..\tools\cc-1c-skills\LICENSE"
  $installedCcLicensePath = Join-Path $installDir "tools\cc-1c-skills\LICENSE"
  $sourceCcLicenseSha256 = (Get-FileHash -LiteralPath $sourceCcLicensePath -Algorithm SHA256).Hash
  $installedCcLicenseSha256 = (Get-FileHash -LiteralPath $installedCcLicensePath -Algorithm SHA256).Hash
  if ($installedCcLicenseSha256 -ne $sourceCcLicenseSha256) { throw "Installed cc-1c-skills LICENSE differs from source." }
  $sourceLicense = [IO.File]::ReadAllText($sourceLicensePath).Replace("`r`n", "`n")
  $installedNotice = [IO.File]::ReadAllText((Join-Path $installDir "NOTICE")).Replace("`r`n", "`n")
  if (-not $installedNotice.Contains($sourceLicense)) { throw "Installed NOTICE lacks the complete code-index-mcp license." }
  $indexer = Join-Path $installDir "tools\code-index-mcp\target\release\bsl-indexer.exe"
  $actual = (Get-FileHash -LiteralPath $indexer -Algorithm SHA256).Hash
  if ($actual -ne $ExpectedSha256) { throw "Installed indexer SHA256 mismatch: expected $ExpectedSha256, got $actual." }
  foreach ($forbidden in @("tests", "fixtures", "package.json", "package-lock.json", "review-light.png", "review-dark.png")) {
    if (Test-Path -LiteralPath (Join-Path $installDir "prototypes\workbench-desktop\$forbidden")) {
      throw "Unexpected desktop development payload: $forbidden"
    }
  }
  $indexerVersion = (& $indexer --version 2>$null | Out-String).Trim()
  if ($LASTEXITCODE -ne 0 -or $indexerVersion -ne "code-index 0.45.0") {
    throw "Installed indexer version mismatch. Expected 'code-index 0.45.0', got '$indexerVersion'."
  }
  if ($RequireReleaseEvidence) {
    foreach ($name in $releaseEvidenceNames) {
      $installedEvidence = Join-Path $installDir "release-evidence\$name"
      $sourceEvidence = Join-Path $ReleaseEvidenceDir $name
      if (-not (Test-Path -LiteralPath $installedEvidence -PathType Leaf)) {
        throw "Installed release evidence missing: $name"
      }
      $installedEvidenceSha256 = (Get-FileHash -LiteralPath $installedEvidence -Algorithm SHA256).Hash.ToLowerInvariant()
      $sourceEvidenceSha256 = (Get-FileHash -LiteralPath $sourceEvidence -Algorithm SHA256).Hash.ToLowerInvariant()
      if ($installedEvidenceSha256 -ne $sourceEvidenceSha256) {
        throw "Installed release evidence differs from source: $name"
      }
    }
  }
}

function Assert-Signature([string]$Path) {
  $signature = Get-AuthenticodeSignature -LiteralPath $Path
  if ($RequireSignature -and $signature.Status -ne "Valid") {
    throw "Production signature required but invalid: $($signature.Status) $($signature.StatusMessage)"
  }
  Write-Host "[INFO] Authenticode status for $(Split-Path -Leaf $Path): $($signature.Status)"
}

function Invoke-OfflineSetup {
  param([string]$ExpectedSha256, [switch]$Fresh)
  if (-not $SkipOfflineSetup) {
    $requestPath = Join-Path $installDir "offline-payload-request.json"
    $request = Get-Content -LiteralPath $requestPath -Raw | ConvertFrom-Json
    if ($request.generation -isnot [string] -or $request.generation -cnotmatch '^[0-9a-f]{64}\z') {
      throw "Offline setup requested but installer has no valid versioned wheelhouse selection."
    }
    $generationRoot = Join-Path (Join-Path $installDir "offline-payloads") $request.generation
    if (-not (Test-Path -LiteralPath (Join-Path $generationRoot "wheelhouse") -PathType Container)) {
      throw "Installed offline payload missing: $generationRoot"
    }
    Write-Host "[INFO] Creating runtime from bundled wheels with --no-index" -ForegroundColor Cyan
    if ($Fresh -and $UsePythonFreshSetup) {
      foreach ($relative in @("scripts\setup_offline_fresh.py", "scripts\export_safety.py")) {
        $source = Join-Path (Split-Path -Parent $PSScriptRoot) $relative
        $installed = Join-Path $installDir $relative
        if ((Get-FileHash -LiteralPath $source).Hash -ne (Get-FileHash -LiteralPath $installed).Hash) {
          throw "Installed Python setup source mismatch: $relative"
        }
      }
      & python -I (Join-Path $installDir "scripts\setup_offline_fresh.py") --workbench-root $installDir --indexer-sha256 $ExpectedSha256
    } else {
      & (Join-Path $installDir "scripts\setup.ps1") -WorkbenchRoot $installDir -Offline -SkipBinaryDownload -IndexerSha256 $ExpectedSha256
    }
    if ($LASTEXITCODE -ne 0) { throw "Offline setup failed with exit code $LASTEXITCODE" }
    $active = Get-Content -LiteralPath (Join-Path $installDir ".setup-runtime-active.json") -Raw | ConvertFrom-Json
    if ($active.mode -cne "offline-versioned" -or $active.generation -cne $request.generation -or
        $active.lock_sha256 -ne $request.production_lock_sha256) {
      throw "Offline setup did not commit the requested generation."
    }
  }
}

New-Item -ItemType Directory -Path $TestRoot,$logDir | Out-Null
$uninstaller = $null
try {
  Assert-Signature $InstallerPath
  Write-Host "[INFO] No network isolation is established by this test; enforce it on a dedicated VM for air-gap acceptance."
  Write-Host "[INFO] Silent offline payload installation" -ForegroundColor Cyan
  Invoke-Installer -Path $InstallerPath -LogName "install.log"
  $uninstaller = Join-Path $installDir "unins000.exe"
  Assert-InstalledPayload -ExpectedSha256 $IndexerSha256

  Invoke-OfflineSetup -ExpectedSha256 $IndexerSha256 -Fresh

  New-Item -ItemType Directory -Force -Path (Split-Path -Parent $sentinelPath) | Out-Null
  "preserve-across-upgrade-and-uninstall" | Set-Content -LiteralPath $sentinelPath -Encoding utf8

  if (-not [string]::IsNullOrWhiteSpace($UpgradeInstallerPath)) {
    Assert-Signature $UpgradeInstallerPath
    Write-Host "[INFO] In-place upgrade using the same isolated AppId" -ForegroundColor Cyan
    Invoke-Installer -Path $UpgradeInstallerPath -LogName "upgrade.log"
    Assert-InstalledPayload -ExpectedSha256 $UpgradeIndexerSha256
    Invoke-OfflineSetup -ExpectedSha256 $UpgradeIndexerSha256
    if ((Get-Content -LiteralPath $sentinelPath -Raw).Trim() -ne "preserve-across-upgrade-and-uninstall") {
      throw "Upgrade did not preserve user-generated data: $sentinelPath"
    }
    Write-Host "[INFO] Verifying downgrade is blocked by default" -ForegroundColor Cyan
    Assert-DowngradeBlocked -Path $InstallerPath
    Assert-InstalledPayload -ExpectedSha256 $UpgradeIndexerSha256
  }

  $uninstaller = Join-Path $installDir "unins000.exe"
  if (-not (Test-Path -LiteralPath $uninstaller -PathType Leaf)) { throw "Uninstaller missing: $uninstaller" }
  Write-Host "[INFO] Silent uninstall" -ForegroundColor Cyan
  $uninstallLog = Join-Path $logDir "uninstall.log"
  $process = Start-Process -FilePath $uninstaller -ArgumentList @(
    "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/LOG=`"$uninstallLog`""
  ) -Wait -PassThru
  if ($process.ExitCode -ne 0) { throw "Uninstaller failed with exit code $($process.ExitCode). Log: $uninstallLog" }
  $uninstaller = $null

  foreach ($relativePath in $requiredPayload) {
    if (Test-Path -LiteralPath (Join-Path $installDir $relativePath)) { throw "Uninstall left a managed application file behind: $relativePath" }
  }
  if (Test-Path -LiteralPath (Join-Path $installDir ".venv")) {
    throw "Uninstall left the reproducible Python runtime behind."
  }
  if (-not (Test-Path -LiteralPath $sentinelPath -PathType Leaf) -or
      (Get-Content -LiteralPath $sentinelPath -Raw).Trim() -ne "preserve-across-upgrade-and-uninstall") {
    throw "Uninstall removed user-generated data contrary to the preservation policy."
  }
  Write-Host "[OK] install and uninstall policy verified (offline setup skipped: $SkipOfflineSetup; upgrade tested: $(-not [string]::IsNullOrWhiteSpace($UpgradeInstallerPath)))" -ForegroundColor Green
} finally {
  if ($uninstaller -and (Test-Path -LiteralPath $uninstaller -PathType Leaf)) {
    Start-Process -FilePath $uninstaller -ArgumentList @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART") -Wait | Out-Null
  }
  if (-not $KeepArtifacts -and (Test-Path -LiteralPath $TestRoot)) {
    Remove-Item -LiteralPath $TestRoot -Recurse -Force
  } elseif ($KeepArtifacts) {
    Write-Host "[INFO] Test artifacts retained: $TestRoot"
  }
}
