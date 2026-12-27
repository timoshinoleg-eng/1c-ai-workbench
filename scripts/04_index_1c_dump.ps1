[CmdletBinding()]
param(
  [string]$WorkbenchRoot = $(if ($PSScriptRoot) { Split-Path -Parent $PSScriptRoot } else { $PWD.Path }),
  [Alias("DumpPath")]
  [string]$DumpRoot = "C:\1c-ai-client\dump",
  [switch]$Force
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "local_path_safety.ps1")
$WorkbenchRoot = Resolve-WorkbenchLocalPath $WorkbenchRoot
$safeDumpRoot = Resolve-WorkbenchLocalPath $DumpRoot
$logDir = Join-Path $WorkbenchRoot "logs"
$transcriptPath = Join-Path $logDir "04_index_1c_dump.log"
$indexRoot = Join-Path $WorkbenchRoot "generated\index"
$safeMirrorRoot = Join-Path $indexRoot "source-mirror"
$codeIndexHome = Join-Path $WorkbenchRoot "generated\code-index-home"
$convenienceDb = Join-Path $indexRoot "index.db"
$binary = Join-Path $WorkbenchRoot "tools\code-index-mcp\target\release\bsl-indexer.exe"

# Fail closed before mkdir, transcript, copy, recursive deletion or indexer.
Assert-WorkbenchLocalDirectory $WorkbenchRoot -MustExist
Assert-WorkbenchLocalDirectory $safeDumpRoot -MustExist
foreach ($mutableRoot in @($logDir, $indexRoot, $codeIndexHome)) {
  Assert-WorkbenchDisjoint $safeDumpRoot $mutableRoot
  Assert-WorkbenchLocalDirectory $mutableRoot
}
Assert-WorkbenchLocalFile $transcriptPath -Writable
Assert-WorkbenchLocalFile $convenienceDb -Writable
Assert-WorkbenchLocalFile $binary -MustExist
Assert-WorkbenchLocalTree $safeDumpRoot
Assert-WorkbenchLocalTree $safeMirrorRoot -Writable
Assert-WorkbenchLocalTree $codeIndexHome -Writable
$files = @(Get-ChildItem -LiteralPath $safeDumpRoot -Recurse -File -ErrorAction Stop | Select-Object -First 1)
if ($files.Count -eq 0) { throw "Dump folder is empty: $safeDumpRoot. Put 1C XML/BSL dump files there and rerun." }

New-Item -ItemType Directory -Force -Path $logDir,$indexRoot | Out-Null
Assert-WorkbenchLocalFile $transcriptPath -Writable
Start-Transcript -Path $transcriptPath -Append | Out-Null
try {
  Write-Host "[INFO] Mirroring dump to generated index workspace. Source dump remains untouched."
  Write-Host "[INFO] Source: $safeDumpRoot"
  Write-Host "[INFO] Mirror: $safeMirrorRoot"
  New-Item -ItemType Directory -Force -Path $safeMirrorRoot | Out-Null
  robocopy $safeDumpRoot $safeMirrorRoot /MIR /XJ /XD ".code-index" /R:2 /W:1 /NFL /NDL /NP | Out-Host
  $rc = $LASTEXITCODE
  if ($rc -ge 8) { throw "robocopy failed with exit code $rc" }
  # Recheck copied paths before recursive deletion or invoking the indexer.
  Assert-WorkbenchLocalTree $safeMirrorRoot -Writable
  if ($Force) {
    $codeIndexDir = Join-Path $safeMirrorRoot ".code-index"
    if (Test-Path -LiteralPath $codeIndexDir) {
      Write-Host "[INFO] Force enabled: removing stale code-index workspace: $codeIndexDir"
      Remove-Item -LiteralPath $codeIndexDir -Recurse -Force
    }
  }

  $env:CODE_INDEX_HOME = $codeIndexHome
  $env:NO_COLOR = "1"
  $env:RUST_LOG_STYLE = "never"
  New-Item -ItemType Directory -Force -Path $env:CODE_INDEX_HOME | Out-Null
  # bsl-indexer writes INFO logs to stderr. With $ErrorActionPreference=Stop,
  # PowerShell 5.1 promotes those writes to NativeCommandError, which kills
  # the script even when the binary's actual exit code is 0. Temporarily
  # relax the preference for the native calls; restore it after.
  $prevEAP = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    $initOut = & $binary init --path $safeMirrorRoot 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) { throw "init command failed with exit code $LASTEXITCODE. Output: $initOut" }
    $indexArgs = @("index", $safeMirrorRoot)
    if ($Force) { $indexArgs += "--force" }
    Write-Host "[OK] Running: $binary $($indexArgs -join ' ')"
    $indexOut = & $binary @indexArgs 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) { throw "index command failed with exit code $LASTEXITCODE. Output: $indexOut" }
  } finally {
    $ErrorActionPreference = $prevEAP
  }
  $db = Join-Path $safeMirrorRoot ".code-index\index.db"
  if (-not (Test-Path -LiteralPath $db)) { throw "Index DB not found after indexing: $db. Output: $indexOut" }
  Assert-WorkbenchLocalFile $db -MustExist
  Assert-WorkbenchLocalFile $convenienceDb -Writable
  Copy-Item -LiteralPath $db -Destination $convenienceDb -Force
  Write-Host "[OK] Index DB: $db"
  Write-Host "[OK] Convenience copy: $(Join-Path $indexRoot 'index.db')"
} finally {
  Stop-Transcript | Out-Null
}
