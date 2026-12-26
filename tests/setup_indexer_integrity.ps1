# Windows-only test of the actual setup function declarations. No pip, network,
# installed Workbench, or external binaries are used.
param([Parameter(Mandatory)][string]$SetupPath)
$ErrorActionPreference = "Stop"
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($SetupPath, [ref]$tokens, [ref]$errors)
if ($errors.Count -ne 0) { throw "setup.ps1 has parser errors" }
foreach ($decl in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $false)) {
  . ([scriptblock]::Create($decl.Extent.Text))
}

function Assert-Fails([scriptblock]$Action, [string]$Expected) {
  $caughtMessage = $null
  try { & $Action } catch { $caughtMessage = $_.Exception.Message }
  if ($null -eq $caughtMessage -or $caughtMessage -notlike "*$Expected*") {
    throw "Expected failure '$Expected'; got '$caughtMessage'."
  }
}

$oldProbe = $env:WB_SETUP_TEST_PROBE
$oldVersion = $env:WB_SETUP_TEST_VERSION
$sandbox = Join-Path $env:TEMP ("wb-setup-integrity-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $sandbox | Out-Null
try {
  $stubPath = Join-Path $sandbox "probe.exe"
  $probe = Join-Path $sandbox "ran.txt"
  $env:WB_SETUP_TEST_PROBE = $probe
  $expectedIndexerVersion = "code-index 0.45.0"
  $env:WB_SETUP_TEST_VERSION = $expectedIndexerVersion
  Add-Type -TypeDefinition @'
using System;
using System.IO;
public static class SetupIndexerProbe {
    public static void Main(string[] args) {
        File.AppendAllText(Environment.GetEnvironmentVariable("WB_SETUP_TEST_PROBE"), "executed\n");
        Console.WriteLine(Environment.GetEnvironmentVariable("WB_SETUP_TEST_VERSION"));
    }
}
'@ -Language CSharp -OutputAssembly $stubPath -OutputType ConsoleApplication
  $releaseDir = Join-Path $sandbox "release"
  New-Item -ItemType Directory -Path $releaseDir | Out-Null
  $binaryPath = Join-Path $releaseDir "bsl-indexer.exe"
  Copy-Item -LiteralPath $stubPath -Destination $binaryPath
  $approved = (Get-FileHash -LiteralPath $stubPath -Algorithm SHA256).Hash
  $wrong = "0" * 64
  if ($approved -eq $wrong) { throw "Fixture must differ from wrong hash." }
  # Fake downloader never contacts the network. A tested download is a copy of the
  # local synthetic executable. Count all calls, including unexpected ones.
  $script:downloads = 0
  function Invoke-WebRequest {
    param($Uri, $OutFile, [switch]$UseBasicParsing)
    $script:downloads++
    Copy-Item -LiteralPath $stubPath -Destination $OutFile
  }

  $Offline = $false
  $SkipBinaryDownload = $false
  $ReleaseTag = ""
  $IndexerSha256 = $wrong
  Assert-Fails { Ensure-BslIndexer } "SHA256 mismatch"
  if (Test-Path -LiteralPath $probe) { throw "Wrong-pin executable was run" }
  if ((Get-FileHash -LiteralPath $binaryPath -Algorithm SHA256).Hash -ne $approved) { throw "Wrong-pin executable was modified" }

  $IndexerSha256 = ""
  Assert-Fails { Ensure-BslIndexer } "requires -IndexerSha256"
  $IndexerSha256 = " "
  Assert-Fails { Ensure-BslIndexer } "requires -IndexerSha256"
  if (Test-Path -LiteralPath $probe) { throw "Unpinned executable was run" }

  $SkipBinaryDownload = $true
  $IndexerSha256 = $wrong
  Assert-Fails { Ensure-BslIndexer } "SHA256 mismatch"
  $IndexerSha256 = ""
  Ensure-BslIndexer # Python-only no digest: never probe or download.
  $ReleaseTag = "test-tag"
  Assert-Fails { Ensure-BslIndexer } "requires -IndexerSha256"
  if (Test-Path -LiteralPath $probe) { throw "SkipBinaryDownload bypassed explicit pin requirement" }
  if ($script:downloads -ne 0) { throw "Unexpected downloader call" }

  $Offline = $true
  $SkipBinaryDownload = $true
  $IndexerSha256 = $wrong
  Assert-Fails { Ensure-BslIndexer } "SHA256 mismatch"
  if (Test-Path -LiteralPath $probe) { throw "Offline wrong pin executed" }
  $IndexerSha256 = $approved
  Ensure-BslIndexer
  if (@(Get-Content -LiteralPath $probe).Count -ne 1) { throw "Offline verified binary was not probed exactly once" }
  Remove-Item -LiteralPath $probe
  if ($script:downloads -ne 0) { throw "Offline downloader called" }

  $Offline = $false
  $SkipBinaryDownload = $false
  $ReleaseTag = ""
  $IndexerSha256 = $approved
  Ensure-BslIndexer
  if (@(Get-Content -LiteralPath $probe).Count -ne 1) { throw "Online verified binary was not probed exactly once" }
  Remove-Item -LiteralPath $probe
  $env:WB_SETUP_TEST_VERSION = "unexpected-version"
  Assert-Fails { Ensure-BslIndexer } "version mismatch"
  if (@(Get-Content -LiteralPath $probe).Count -ne 1) { throw "Verified wrong version not probed" }
  Remove-Item -LiteralPath $probe
  $env:WB_SETUP_TEST_VERSION = $expectedIndexerVersion

  Remove-Item -LiteralPath $binaryPath
  Assert-Fails { Ensure-BslIndexer } "No approved release tag"
  $Offline = $true
  Assert-Fails { Ensure-BslIndexer } "Verified indexer required"
  $Offline = $false
  $ReleaseTag = "test-tag"
  $IndexerSha256 = $wrong
  Assert-Fails { Ensure-BslIndexer } "SHA256 mismatch"
  if (Test-Path -LiteralPath $probe) { throw "Wrong-pin download was run" }
  if (Test-Path -LiteralPath $binaryPath) { throw "Wrong-pin download was installed" }
  $IndexerSha256 = $approved
  Ensure-BslIndexer
  if (@(Get-Content -LiteralPath $probe).Count -ne 1) { throw "Verified download not probed exactly once" }
  if ((Get-FileHash -LiteralPath $binaryPath -Algorithm SHA256).Hash -ne $approved) { throw "Verified download not installed" }
  if ($script:downloads -ne 2) { throw "Unexpected downloader count" }
  Write-Host "SETUP_INDEXER_INTEGRITY_PASS"
} finally {
  $env:WB_SETUP_TEST_PROBE = $oldProbe
  $env:WB_SETUP_TEST_VERSION = $oldVersion
  Remove-Item -LiteralPath $sandbox -Recurse -Force
}
