# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT
# Only synthetic fresh TEMP subdirs on Windows. No real robocopy or indexer:
# the mock fails BEFORE potentially destructive native calls even on baseline.
[CmdletBinding()]
param([string]$Repository = (Split-Path -Parent $PSScriptRoot))

$ErrorActionPreference = "Stop"
if ($env:OS -ne "Windows_NT") { throw "NOT_RUN: Windows only." }
$script:indexer = Join-Path $Repository "scripts\04_index_1c_dump.ps1"
$script:launcher = Join-Path $Repository "START_HERE.ps1"
$testRoot = Join-Path ([IO.Path]::GetTempPath()) ("wb-mirror-safety-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $testRoot | Out-Null
$script:junctions = New-Object 'System.Collections.Generic.List[string]'
$script:robocopyCalled = $false

function robocopy {
  $script:robocopyCalled = $true
  throw "MOCK_ROBOCOPY_REACHED"
}

function Make-Directory([string]$PathValue) {
  New-Item -ItemType Directory -Force -Path $PathValue | Out-Null
}
function Make-Junction([string]$PathValue, [string]$Target) {
  Make-Directory (Split-Path -Parent $PathValue)
  New-Item -ItemType Junction -Path $PathValue -Target $Target | Out-Null
  $script:junctions.Add($PathValue)
}
function New-Case([string]$Name) {
  $root = Join-Path $testRoot $Name
  $workbench = Join-Path $root "workbench"
  $dump = Join-Path $root "dump"
  $external = Join-Path $root "outside"
  $placeholder = Join-Path $workbench "tools\code-index-mcp\target\release\bsl-indexer.exe"
  Make-Directory (Split-Path -Parent $placeholder)
  Make-Directory $dump
  Make-Directory $external
  [IO.File]::WriteAllText($placeholder, "NOT AN EXECUTABLE")
  [IO.File]::WriteAllText((Join-Path $workbench "opencode.jsonc"), "{}")
  [IO.File]::WriteAllText((Join-Path $dump "Configuration.xml"), "<Configuration/>")
  [IO.File]::WriteAllText((Join-Path $external "sentinel.txt"), "keep")
  return [pscustomobject]@{ Root=$root; Workbench=$workbench; Dump=$dump; Outside=$external }
}
function Assert-NoMutation($Case, [switch]$ExistingDb) {
  if (Test-Path -LiteralPath (Join-Path $Case.Workbench "logs\04_index_1c_dump.log")) {
    throw "Transcript created before refusal"
  }
  if (Test-Path -LiteralPath (Join-Path $Case.Workbench "generated\configs\opencode.jsonc")) {
    throw "Generated config created before refusal"
  }
  $dbPath = Join-Path $Case.Workbench "generated\index\index.db"
  if ($ExistingDb) {
    if ((Get-Content -LiteralPath $dbPath -Raw) -ne "keep") { throw "Existing convenience DB changed" }
  } elseif (Test-Path -LiteralPath $dbPath) {
    throw "Convenience DB created before refusal"
  }
  if ((Get-Content -LiteralPath (Join-Path $Case.Outside "sentinel.txt") -Raw) -ne "keep") {
    throw "Outside sentinel changed"
  }
  if ((Get-Content -LiteralPath (Join-Path $Case.Dump "Configuration.xml") -Raw) -ne "<Configuration/>") {
    throw "Source sentinel changed"
  }
}
function Assert-IndexRefusal($Case, [string]$Expected, [string]$DumpOverride="", [string]$RootOverride="", [switch]$ExistingDb) {
  if (-not $DumpOverride) { $DumpOverride = $Case.Dump }
  if (-not $RootOverride) { $RootOverride = $Case.Workbench }
  $script:robocopyCalled = $false
  $oldLogExists = Test-Path -LiteralPath (Join-Path $Case.Workbench "logs")
  $oldGeneratedExists = Test-Path -LiteralPath (Join-Path $Case.Workbench "generated")
  $errorText = ""
  try { & $script:indexer -WorkbenchRoot $RootOverride -DumpRoot $DumpOverride -Force }
  catch { $errorText = $_.Exception.Message }
  if ($script:robocopyCalled -or $errorText -notmatch $Expected) {
    throw "Refusal not reached as expected: $errorText"
  }
  if ((Test-Path -LiteralPath (Join-Path $Case.Workbench "logs")) -ne $oldLogExists -or
      (Test-Path -LiteralPath (Join-Path $Case.Workbench "generated")) -ne $oldGeneratedExists) {
    throw "Directory created before refusal"
  }
  Assert-NoMutation $Case -ExistingDb:$ExistingDb
  Write-Host "PASS: $(Split-Path -Leaf $Case.Root)"
}
try {
  $case = New-Case "source-root"
  $sourceAlias = Join-Path $case.Root "source-alias"
  Make-Junction $sourceAlias $case.Dump
  Assert-IndexRefusal $case "reparse|junction" -DumpOverride $sourceAlias

  $case = New-Case "source-nested"
  Make-Junction (Join-Path $case.Dump "nested") $case.Outside
  Assert-IndexRefusal $case "reparse|junction"

  $case = New-Case "mirror-root"
  Make-Junction (Join-Path $case.Workbench "generated\index\source-mirror") $case.Outside
  Assert-IndexRefusal $case "reparse|junction"

  $case = New-Case "mirror-nested"
  Make-Junction (Join-Path $case.Workbench "generated\index\source-mirror\nested") $case.Outside
  Assert-IndexRefusal $case "reparse|junction"

  $case = New-Case "workbench-ancestor"
  $workbenchAlias = Join-Path $case.Root "workbench-alias"
  Make-Junction $workbenchAlias $case.Workbench
  Assert-IndexRefusal $case "reparse|junction" -RootOverride $workbenchAlias

  $case = New-Case "generated-ancestor"
  Make-Junction (Join-Path $case.Workbench "generated") $case.Outside
  Assert-IndexRefusal $case "reparse|junction"

  $case = New-Case "logs-ancestor"
  Make-Junction (Join-Path $case.Workbench "logs") $case.Outside
  Assert-IndexRefusal $case "reparse|junction"

  $case = New-Case "code-index-home-nested"
  Make-Junction (Join-Path $case.Workbench "generated\code-index-home\nested") $case.Outside
  Assert-IndexRefusal $case "reparse|junction"

  $case = New-Case "equal-or-nested"
  Assert-IndexRefusal $case "equal or nested" -DumpOverride $case.Workbench

  $case = New-Case "missing-export"
  Assert-IndexRefusal $case "Directory not found" -DumpOverride (Join-Path $case.Root "missing")
  if (Test-Path -LiteralPath (Join-Path $case.Root "missing")) { throw "Created missing export" }

  $case = New-Case "alternate-stream"
  Assert-IndexRefusal $case "ambiguous" -DumpOverride ($case.Dump + ":stream")

  $case = New-Case "hardlinked-mirror"
  $mirror = Join-Path $case.Workbench "generated\index\source-mirror"
  Make-Directory $mirror
  New-Item -ItemType HardLink -Path (Join-Path $mirror "sentinel.txt") -Target (Join-Path $case.Outside "sentinel.txt") | Out-Null
  Assert-IndexRefusal $case "Hard.link"

  $case = New-Case "hardlinked-convenience-db"
  $db = Join-Path $case.Workbench "generated\index\index.db"
  Make-Directory (Split-Path -Parent $db)
  New-Item -ItemType HardLink -Path $db -Target (Join-Path $case.Outside "sentinel.txt") | Out-Null
  Assert-IndexRefusal $case "Hard.link" -ExistingDb

  $case = New-Case "launcher-generated"
  Make-Junction (Join-Path $case.Workbench "generated") $case.Outside
  $previousLocation = Get-Location
  try {
    # Explicitly terminate at first input if guard fails on old code; do not
    # enter interactive menu or start explorer. This test must see a refusal.
    function Read-Host { throw "MOCK_MENU_REACHED" }
    $errorText = ""
    try { & $script:launcher -WorkbenchRoot $case.Workbench -DumpPath $case.Dump }
    catch { $errorText = $_.Exception.Message }
    if ($errorText -notmatch "reparse|junction") { throw "Launcher refusal not reached: $errorText" }
    if (Test-Path -LiteralPath (Join-Path $case.Outside "configs")) { throw "Launcher wrote outside workspace" }
    Assert-NoMutation $case
    Write-Host "PASS: launcher-generated"
  } finally { Set-Location -LiteralPath $previousLocation }

  $case = New-Case "ordinary local путь"
  $reachedMock = $false
  try { & $script:indexer -WorkbenchRoot $case.Workbench -DumpRoot $case.Dump -Force }
  catch {
    if ($_.Exception.Message -ne "MOCK_ROBOCOPY_REACHED") { throw }
    $reachedMock = $true
  }
  if (-not $reachedMock) { throw "Ordinary paths failed before mocked copy" }
  if ((Get-Content -LiteralPath (Join-Path $case.Dump "Configuration.xml") -Raw) -ne "<Configuration/>") {
    throw "Ordinary source changed"
  }
  Write-Host "PASS: ordinary path reached mock copy; no real indexer or robocopy"
} finally {
  # Remove junctions themselves BEFORE recursively deleting scratch. Never
  # recursively remove a junction. Directory.Delete(path, false) is a
  # nonrecursive removal; if it fails, keep all remaining fixture paths.
  foreach ($junction in $script:junctions) {
    [IO.Directory]::Delete($junction, $false)
  }
  Remove-Item -LiteralPath $testRoot -Recurse -Force
}
