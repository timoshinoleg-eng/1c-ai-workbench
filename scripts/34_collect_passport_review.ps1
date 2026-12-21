[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)]
  [string]$ExportRoot,

  [Parameter(Mandatory = $true)]
  [string]$Document,

  [Parameter(Mandatory = $true)]
  [string]$Binary,

  [Parameter(Mandatory = $true)]
  [string]$Output,

  # Явный фильтр grep_code. Если оператор его не передал, скрипт не добавляет
  # --pattern, и сборщик применяет свой общий поиск.
  [string]$Pattern,

  [string]$SnapshotId = "windows-pilot",

  [string]$SnapshotDate = ""
)

$ErrorActionPreference = "Stop"
$collector = Join-Path $PSScriptRoot "33_collect_passport_review.py"
if (-not $SnapshotDate) {
  $SnapshotDate = Get-Date -Format "yyyy-MM-dd"
}

function Save-ExitCode([int]$Code) {
  $sidecar = "$Output.exit-code.txt"
  $parent = Split-Path -Parent $Output
  if ($parent -and -not (Test-Path -LiteralPath $parent)) {
    New-Item -ItemType Directory -Force -Path $parent | Out-Null
  }
  [System.IO.File]::WriteAllText($sidecar, ([string]$Code + [Environment]::NewLine))
}

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
  Save-ExitCode 1
  Write-Error "python не найден в PATH."
  exit 1
}

$argumentList = @(
  $collector,
  "--document", $Document,
  "--export-root", $ExportRoot,
  "--binary", $Binary,
  "--binary-origin", "windows-pilot",
  "--snapshot-id", $SnapshotId,
  "--snapshot-date", $SnapshotDate,
  "--output", $Output
)
if ($PSBoundParameters.ContainsKey("Pattern")) {
  $argumentList += @("--pattern", $Pattern)
}

& $python.Source @argumentList
$code = $LASTEXITCODE
if ($null -eq $code) { $code = 1 }
Save-ExitCode $code

$review = Join-Path $Output "review.md"
Write-Output "REVIEW=$review"
Write-Output "EXIT=$code"
if (($code -eq 0 -or $code -eq 2) -and -not (Test-Path -LiteralPath $review)) {
  Write-Error "Сборщик завершился с кодом $code, но review.md не создан."
  exit 1
}
exit $code
