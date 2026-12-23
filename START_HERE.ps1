[CmdletBinding()]
param(
  [string]$WorkbenchRoot = $(if ($PSScriptRoot) { $PSScriptRoot } else { $PWD.Path }),
  [string]$DumpPath = $(if ($env:ONEC_DUMP_PATH) { $env:ONEC_DUMP_PATH } else { "C:\1c-ai-client\dump" })
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "scripts\local_path_safety.ps1")
$WorkbenchRoot = Resolve-WorkbenchLocalPath $WorkbenchRoot
$DumpPath = Resolve-WorkbenchLocalPath $DumpPath
Assert-WorkbenchLocalDirectory $WorkbenchRoot -MustExist
Assert-WorkbenchLocalDirectory $DumpPath
# First launch itself is read-only. Reject unsafe managed parents before the
# user can select a menu action that writes there.
foreach ($managed in @("generated", "logs")) {
  Assert-WorkbenchLocalDirectory (Join-Path $WorkbenchRoot $managed)
}
# This gate protects this launcher only. External MCP clients can invoke paths
# directly and must remain closed while setup is running or pending recovery.
function Assert-LauncherRuntimeSettled {
  $pending = Join-Path $WorkbenchRoot ".setup-runtime.pending.json"
  if ($null -ne (Get-WorkbenchLocalAttributes $pending)) {
    throw "Unfinished or ambiguous runtime transaction: $pending. Close Workbench clients and inspect the retained runtime paths before explicit recovery. Do not run the runtime or delete the journal blindly."
  }
}
Assert-LauncherRuntimeSettled
Set-Location -LiteralPath $WorkbenchRoot

function Write-Info([string]$Message) { Write-Host $Message -ForegroundColor Cyan }
function Write-Warn([string]$Message) { Write-Host $Message -ForegroundColor Yellow }
function Write-Bad([string]$Message) { Write-Host $Message -ForegroundColor Red }
function Wait-Menu { [void](Read-Host "Press Enter to return to menu") }

function Resolve-WorkbenchPath([string]$RelativePath) {
  return Join-Path $WorkbenchRoot $RelativePath
}

function Invoke-WorkbenchCommand([string]$Title, [scriptblock]$Command) {
  Assert-LauncherRuntimeSettled
  Write-Host ""
  Write-Info $Title
  $global:LASTEXITCODE = 0
  & $Command
  if ($LASTEXITCODE -ne 0) {
    throw "$Title failed with exit code $LASTEXITCODE"
  }
}

function Open-WorkbenchPath([string]$RelativePath) {
  $path = Resolve-WorkbenchPath $RelativePath
  if (-not (Test-Path -LiteralPath $path)) {
    throw "Path not found: $path"
  }
  Start-Process -FilePath $path
}

function Update-OpencodeConfig {
  $templatePath = Resolve-WorkbenchPath "opencode.jsonc"
  if (-not (Test-Path -LiteralPath $templatePath)) { return }

  $generatedDir = Resolve-WorkbenchPath "generated\configs"
  $generatedPath = Join-Path $generatedDir "opencode.jsonc"
  Assert-WorkbenchDisjoint $DumpPath $generatedDir
  Assert-WorkbenchLocalFile $templatePath -MustExist
  Assert-WorkbenchLocalDirectory $generatedDir
  Assert-WorkbenchLocalFile $generatedPath -Writable
  New-Item -ItemType Directory -Force -Path $generatedDir | Out-Null

  $jsonRoot = $WorkbenchRoot.Replace('\', '\\')
  $content = Get-Content -LiteralPath $templatePath -Raw
  $content = $content.Replace('${WORKBENCH_ROOT}', $jsonRoot)
  Set-Content -LiteralPath $generatedPath -Value $content -Encoding UTF8
  Write-Info "Resolved OpenCode config: $generatedPath"
}

function Show-DumpFolder {
  $fullDumpPath = Resolve-WorkbenchLocalPath $DumpPath
  foreach ($mutableRoot in @("generated", "logs")) {
    Assert-WorkbenchDisjoint $fullDumpPath (Resolve-WorkbenchPath $mutableRoot)
  }
  Assert-WorkbenchLocalDirectory $fullDumpPath
  New-Item -ItemType Directory -Force -Path $fullDumpPath | Out-Null
  Write-Info "1C dump folder: $fullDumpPath"
  Write-Host "Export the 1C configuration files into this folder, then run menu item 4."
  Start-Process explorer.exe $fullDumpPath
}

function Show-Reports {
  $reportsDir = Resolve-WorkbenchPath "generated\reports"
  if (-not (Test-Path -LiteralPath $reportsDir)) {
    throw "Reports folder not found. Run healthcheck or E2E first: $reportsDir"
  }
  Get-ChildItem -LiteralPath $reportsDir -File | Sort-Object Name | ForEach-Object {
    Write-Host ("  {0}" -f $_.FullName)
  }
  Start-Process explorer.exe $reportsDir
}

function Show-Menu {
  Clear-Host
  Write-Host "1C AI Workbench - Start Here" -ForegroundColor Cyan
  Write-Host "Root: $WorkbenchRoot"
  Write-Host "Dump: $DumpPath"
  Write-Host ""
  Write-Host "1. Run online setup (approved indexer SHA-256; may use network)"
  Write-Host "2. Run bridge smoke checks"
  Write-Host "3. Show/create dump folder"
  Write-Host "4. Index 1C dump"
  Write-Host "5. Run healthcheck"
  Write-Host "6. Run E2E smoke"
  Write-Host "7. Run pytest"
  Write-Host "8. Show reports"
  Write-Host "9. Open First 10 Minutes"
  Write-Host "10. Open MCP setup assistant"
  Write-Host "11. Open offline passport review"
  Write-Host "12. Run offline setup (approved SHA-256)"
  Write-Host "0. Exit"
  Write-Host ""
}

while ($true) {
  Show-Menu
  $choice = Read-Host "Choose item"
  try {
    # Recheck because setup may have started while the menu was idle.
    if ($choice -notin @("0", "q", "Q")) { Assert-LauncherRuntimeSettled }
    switch ($choice) {
      "1" {
        $approvedSha256 = (Read-Host "Enter the indexer SHA-256 from your verified build manifest").Trim()
        if ($approvedSha256 -notmatch '^[0-9a-fA-F]{64}\z') {
          throw "An approved 64-character SHA-256 is required. No setup started."
        }
        $releaseTag = (Read-Host "Approved release tag (leave empty for an already staged indexer)").Trim()
        Invoke-WorkbenchCommand "setup.ps1" {
          & (Resolve-WorkbenchPath "scripts\setup.ps1") -WorkbenchRoot $WorkbenchRoot -IndexerSha256 $approvedSha256 -ReleaseTag $releaseTag
        }
        Wait-Menu
      }
      "2" {
        Invoke-WorkbenchCommand "skills bridge smoke" {
          & (Resolve-WorkbenchPath "scripts\16_check_skills_bridge.ps1") -WorkbenchRoot $WorkbenchRoot
        }
        Invoke-WorkbenchCommand "ibcmd bridge smoke" {
          & (Resolve-WorkbenchPath "scripts\17_check_ibcmd_bridge.ps1") -WorkbenchRoot $WorkbenchRoot
        }
        Invoke-WorkbenchCommand "prompt gallery smoke" {
          & (Resolve-WorkbenchPath "scripts\18_check_prompt_gallery.ps1") -WorkbenchRoot $WorkbenchRoot
        }
        Wait-Menu
      }
      "3" {
        Show-DumpFolder
        Wait-Menu
      }
      "4" {
        Invoke-WorkbenchCommand "index 1C dump" {
          & (Resolve-WorkbenchPath "scripts\04_index_1c_dump.ps1") -WorkbenchRoot $WorkbenchRoot -DumpRoot $DumpPath -Force
        }
        Wait-Menu
      }
      "5" {
        Invoke-WorkbenchCommand "healthcheck" {
          & (Resolve-WorkbenchPath "scripts\06_healthcheck.ps1") -WorkbenchRoot $WorkbenchRoot -OpenReport
        }
        Wait-Menu
      }
      "6" {
        Invoke-WorkbenchCommand "E2E smoke" {
          & (Resolve-WorkbenchPath "scripts\22_run_e2e_smoke.ps1") -WorkbenchRoot $WorkbenchRoot -DumpRoot $DumpPath -SkipIndex -OpenReport
        }
        Wait-Menu
      }
      "7" {
        $venvPython = Resolve-WorkbenchPath ".venv\Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython)) {
          throw ".venv not found. Run menu item 1 first."
        }
        Invoke-WorkbenchCommand "pytest" {
          & $venvPython -m pytest -q
        }
        Wait-Menu
      }
      "8" {
        Show-Reports
        Wait-Menu
      }
      "9" {
        Open-WorkbenchPath "docs\FIRST_10_MINUTES.md"
        Wait-Menu
      }
      "10" {
        Update-OpencodeConfig
        Open-WorkbenchPath "docs\MCP_SETUP_ASSISTANT.md"
        Wait-Menu
      }
      "11" {
        Open-WorkbenchPath "prototypes\workbench-desktop\review.html"
        Wait-Menu
      }
      "12" {
        $approvedSha256 = (Read-Host "Enter the indexer SHA-256 from your verified build manifest").Trim()
        if ($approvedSha256 -notmatch '^[0-9a-fA-F]{64}$') {
          throw "An approved 64-character SHA-256 is required. No setup started."
        }
        Invoke-WorkbenchCommand "Offline setup" {
          & (Resolve-WorkbenchPath "scripts\setup.ps1") -WorkbenchRoot $WorkbenchRoot -Offline -SkipBinaryDownload -IndexerSha256 $approvedSha256
        }
        Wait-Menu
      }
      "0" { return }
      "q" { return }
      "Q" { return }
      default {
        Write-Warn "Unknown item: $choice"
        Wait-Menu
      }
    }
  } catch {
    Write-Bad $_.Exception.Message
    Write-Warn "Resolve any pending setup before menu diagnostics; inspect logs under: $(Resolve-WorkbenchPath 'logs')"
    Wait-Menu
  }
}
