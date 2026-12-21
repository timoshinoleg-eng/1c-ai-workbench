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

function Resolve-OperatorPath([string]$Path) {
  $location = (Get-Location).ProviderPath
  if (-not [System.IO.Path]::IsPathRooted($Path)) {
    $Path = Join-Path $location $Path
  }
  return [System.IO.Path]::GetFullPath($Path).TrimEnd("\")
}

function Test-SameOrInside([string]$Child, [string]$Parent) {
  $parentFull = $Parent.TrimEnd("\")
  $childFull = $Child.TrimEnd("\")
  if ($childFull.Equals($parentFull, [System.StringComparison]::OrdinalIgnoreCase)) {
    return $true
  }
  return $childFull.StartsWith($parentFull + "\", [System.StringComparison]::OrdinalIgnoreCase)
}

function Save-ExitCode([int]$Code, [string]$Sidecar, [string]$ExportFull) {
  if (Test-SameOrInside $Sidecar $ExportFull) {
    return
  }
  $parent = Split-Path -Parent $Sidecar
  if ($parent -and (Test-SameOrInside $parent $ExportFull)) {
    return
  }
  if ($parent -and -not (Test-Path -LiteralPath $parent)) {
    New-Item -ItemType Directory -Force -Path $parent | Out-Null
  }
  $text = [string]$Code + [Environment]::NewLine
  [System.IO.File]::WriteAllText($Sidecar, $text)
}

function Write-Result([int]$Code, [string]$ReviewPath) {
  if ($ReviewPath) {
    Write-Output "REVIEW=$ReviewPath"
  }
  Write-Output "EXIT=$Code"
  exit $Code
}

function Invoke-Collector([string]$Python, [string[]]$Arguments) {
  $start = New-Object System.Diagnostics.ProcessStartInfo
  $start.FileName = $Python
  $start.UseShellExecute = $false
  $start.RedirectStandardOutput = $true
  $start.RedirectStandardError = $true
  $start.CreateNoWindow = $true
  $utf8 = New-Object System.Text.UTF8Encoding $false
  $start.StandardOutputEncoding = $utf8
  $start.StandardErrorEncoding = $utf8
  $start.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8"
  $start.EnvironmentVariables["PYTHONUTF8"] = "1"
  $quoted = New-Object System.Collections.Generic.List[string]
  foreach ($arg in $Arguments) {
    if ($arg -match '[\s"]') {
      $quoted.Add('"' + ($arg -replace '"', '\"') + '"')
    } else {
      $quoted.Add($arg)
    }
  }
  $start.Arguments = [string]::Join(" ", $quoted.ToArray())
  $process = New-Object System.Diagnostics.Process
  $process.StartInfo = $start
  [void]$process.Start()
  # Оба потока читаются сразу: в PowerShell 5.1 stderr сборщика не должен
  # становиться завершающей ошибкой и подменять код 2.
  $stdoutTask = $process.StandardOutput.ReadToEndAsync()
  $stderrTask = $process.StandardError.ReadToEndAsync()
  $process.WaitForExit()
  $stdoutTask.Wait()
  $stderrTask.Wait()
  $stdout = $stdoutTask.Result
  $stderr = $stderrTask.Result
  if ($stdout) {
    [Console]::Out.WriteLine($stdout.TrimEnd("`r", "`n"))
  }
  if ($stderr) {
    [Console]::Error.WriteLine($stderr.TrimEnd("`r", "`n"))
  }
  return $process.ExitCode
}

$exportFull = Resolve-OperatorPath $ExportRoot
$outputFull = Resolve-OperatorPath $Output
$sidecar = $outputFull + ".exit-code.txt"
$binaryFull = Resolve-OperatorPath $Binary
$reviewPath = Join-Path $outputFull "review.md"

if ((Test-SameOrInside $outputFull $exportFull) -or (Test-SameOrInside $sidecar $exportFull)) {
  [Console]::Error.WriteLine("Отказ: каталог результатов внутри корня выгрузки не создаётся.")
  Write-Result 1 $null
}

if (Test-Path -LiteralPath $outputFull) {
  [Console]::Error.WriteLine("Отказ: каталог уже существует и не изменён: $Output.")
  Write-Result 1 $null
}

if (-not (Test-Path -LiteralPath $exportFull -PathType Container)) {
  [Console]::Error.WriteLine("Отказ: путь выгрузки должен быть существующей папкой.")
  Save-ExitCode 1 $sidecar $exportFull
  Write-Result 1 $null
}

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
  Save-ExitCode 1 $sidecar $exportFull
  [Console]::Error.WriteLine("python не найден в PATH.")
  Write-Result 1 $null
}

$argumentList = @(
  $collector,
  "--document", $Document,
  "--export-root", $exportFull,
  "--binary", $binaryFull,
  "--binary-origin", "windows-pilot",
  "--snapshot-id", $SnapshotId,
  "--snapshot-date", $SnapshotDate,
  "--output", $outputFull
)
if ($PSBoundParameters.ContainsKey("Pattern")) {
  $argumentList += @("--pattern", $Pattern)
}

$code = Invoke-Collector $python.Source $argumentList
if ($null -eq $code) { $code = 1 }

$hasReview = Test-Path -LiteralPath $reviewPath
if ($hasReview) {
  Save-ExitCode $code $sidecar $exportFull
  Write-Result $code $reviewPath
}

if ($code -eq 0) {
  [Console]::Error.WriteLine("Сборщик завершился с кодом 0, но review.md не создан.")
  Save-ExitCode 1 $sidecar $exportFull
  Write-Result 1 $null
}

Save-ExitCode $code $sidecar $exportFull
Write-Result $code $null
