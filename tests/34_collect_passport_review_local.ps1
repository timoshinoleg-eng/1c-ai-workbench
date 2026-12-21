# Локальная проверка scripts\34_collect_passport_review.ps1.
# В CI не входит: workflows этот файл не запускают.
[CmdletBinding()]
param(
  [string]$Binary = "",
  [string]$WorkRoot = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Launcher = Join-Path $RepoRoot "scripts\34_collect_passport_review.ps1"
$Fixture = Join-Path $RepoRoot "tests\fixtures\document-passport\export"
$Collector = Join-Path $RepoRoot "scripts\33_collect_passport_review.py"
if (-not $Binary) {
  $Binary = Join-Path $RepoRoot "tools\code-index-mcp\target\release\bsl-indexer.exe"
}
if (-not $WorkRoot) {
  $WorkRoot = Join-Path $env:TEMP "1с пилот lf"
}

function Assert-True([bool]$Condition, [string]$Message) {
  if (-not $Condition) {
    throw $Message
  }
}

function Read-Utf8([string]$Path) {
  return [System.IO.File]::ReadAllText($Path, [System.Text.UTF8Encoding]::new($false))
}

function Get-FileSha256([string]$Path) {
  $sha = [System.Security.Cryptography.SHA256]::Create()
  $stream = [System.IO.File]::Open($Path, "Open", "Read", "Read")
  try {
    return ([BitConverter]::ToString($sha.ComputeHash($stream))).Replace("-", "")
  } finally {
    $stream.Dispose()
    $sha.Dispose()
  }
}

function Get-TreeHashes([string]$Root) {
  $map = @{}
  Get-ChildItem -LiteralPath $Root -Recurse -File | Sort-Object FullName | ForEach-Object {
    $rel = $_.FullName.Substring($Root.Length).TrimStart("\").Replace("\", "/")
    $map[$rel] = Get-FileSha256 $_.FullName
  }
  return $map
}

function Assert-SameTree([hashtable]$Before, [hashtable]$After, [string]$Label) {
  Assert-True ($Before.Count -eq $After.Count) "$Label : число файлов изменилось ($($Before.Count) -> $($After.Count))"
  foreach ($key in $Before.Keys) {
    Assert-True ($After.ContainsKey($key)) "$Label : исчез файл $key"
    Assert-True ($Before[$key] -eq $After[$key]) "$Label : изменился файл $key"
  }
}

function Invoke-Launcher {
  param(
    [Parameter(Mandatory = $true)][string]$ExportRoot,
    [Parameter(Mandatory = $true)][string]$Document,
    [Parameter(Mandatory = $true)][string]$BinaryPath,
    [Parameter(Mandatory = $true)][string]$Output,
    [string]$Pattern,
    [switch]$PassPattern
  )
  $invokeArgs = @{
    ExportRoot = $ExportRoot
    Document = $Document
    Binary = $BinaryPath
    Output = $Output
    SnapshotDate = "2026-12-21"
  }
  if ($PassPattern) {
    $invokeArgs["Pattern"] = $Pattern
  }
  $stdout = @()
  $code = $null
  try {
    $stdout = @(& $Launcher @invokeArgs 2>&1 | ForEach-Object { "$_" })
    $code = $LASTEXITCODE
  } catch {
    $stdout += "$_"
    $code = $LASTEXITCODE
  }
  return @{
    Code = $code
    Stdout = ($stdout -join "`n")
  }
}

Assert-True (Test-Path -LiteralPath $Launcher) "Нет лаунчера: $Launcher"
Assert-True (Test-Path -LiteralPath $Fixture) "Нет публичной фикстуры: $Fixture"
Assert-True (Test-Path -LiteralPath $Binary) "Нет штатного bsl-indexer.exe: $Binary"

$launcherText = Read-Utf8 $Launcher
Assert-True (-not $launcherText.Contains("ОстаткиПроб|ЦеныПроб")) "Лаунчер всё ещё содержит демо-фильтр по умолчанию."
Assert-True ($launcherText.Contains('ContainsKey("Pattern")')) "Лаунчер не отличает явный -Pattern от его отсутствия."

$collectorText = Read-Utf8 $Collector
Assert-True ($collectorText -match '--pattern", default="([^"]+)"') "В сборщике не найден общий шаблон поиска."
$generalPattern = $Matches[1]
Assert-True ($generalPattern -ne "ОстаткиПроб|ЦеныПроб|Выполнить") "Общий шаблон сборщика совпал с демо-фильтром."

$version = (& $Binary --version 2>&1 | ForEach-Object { "$_" }) -join "`n"
Assert-True ($version -match "0\.45\.0") "Ожидался штатный Workbench 0.45.0, получено: $version"

$sourceHashes = Get-TreeHashes $Fixture
$export = Join-Path $WorkRoot "выгрузка приход"
$plainOutput = Join-Path $WorkRoot "результаты без фильтра"
$filteredOutput = Join-Path $WorkRoot "результаты явный фильтр"
if (Test-Path -LiteralPath $WorkRoot) {
  Remove-Item -LiteralPath $WorkRoot -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $export | Out-Null
Get-ChildItem -LiteralPath $Fixture -Force | Copy-Item -Destination $export -Recurse -Force
$copiedModule = Join-Path $export "Documents\ПриходТовара\Ext\ObjectModule.bsl"
Assert-True (Test-Path -LiteralPath $copiedModule) "Публичный модуль не скопирован в $copiedModule"
$exportHashes = Get-TreeHashes $export

$candidate = "Движения.ОстаткиТоваров.Добавить"
$reviewPath = $null
$promoted = $false
foreach ($attempt in 1..12) {
  $output = Join-Path $WorkRoot ("результаты без фильтра {0}" -f $attempt)
  $plain = Invoke-Launcher -ExportRoot $export -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $output
  $grepPath = Join-Path $output "raw\grep_code.stdio.json"
  $runPath = Join-Path $output "run.json"
  Assert-True (Test-Path -LiteralPath $grepPath) "Попытка $attempt не сохранила grep_code"
  $grepText = Read-Utf8 $grepPath
  Assert-True ($grepText.Contains($candidate)) "Попытка $attempt : общий поиск не нашёл $candidate"
  Assert-True ($grepText.Contains("Documents/ПриходТовара/Ext/ObjectModule.bsl")) "Попытка $attempt : grep не указывает модуль ПриходТовара"
  $run = (Read-Utf8 $runPath) | ConvertFrom-Json
  Assert-True ($run.pattern -eq $generalPattern) "Попытка $attempt : pattern='$($run.pattern)', ожидался '$generalPattern'"
  $review = Read-Utf8 (Join-Path $output "review.md")
  Assert-True ($review.Contains("Document.ПриходТовара")) "Попытка $attempt : отчёт не называет документ"
  Assert-True (-not $review.Contains("ПеремещениеПроб")) "Попытка $attempt подмешала демо-документ"
  Assert-True (-not $review.Contains("ОстаткиПроб")) "Попытка $attempt подмешала демо-регистр"
  if ($review.Contains($candidate)) {
    $reviewPath = Join-Path $output "review.md"
    $promoted = $true
    Write-Output "ATTEMPT $attempt promoted candidate"
    break
  }
  Write-Output "ATTEMPT $attempt grep found candidate; review waits for profile tools"
}
Assert-True $promoted "Двенадцать запусков без -Pattern нашли строку в grep_code, но review.md так и не показал код-кандидат."
Assert-SameTree $exportHashes (Get-TreeHashes $export) "Копия публичной фикстуры"
Assert-SameTree $sourceHashes (Get-TreeHashes $Fixture) "Исходная публичная фикстура"

$explicit = "ТокенКоторогоНетВФикстуре"
$filtered = Invoke-Launcher -ExportRoot $export -Document "Document.ПриходТовара" -BinaryPath $Binary -Output $filteredOutput -Pattern $explicit -PassPattern
$filteredGrep = Read-Utf8 (Join-Path $filteredOutput "raw\grep_code.stdio.json")
$filteredRun = (Read-Utf8 (Join-Path $filteredOutput "run.json")) | ConvertFrom-Json
Assert-True ($filteredRun.pattern -eq $explicit) "Явный фильтр не записан в run.json: '$($filteredRun.pattern)'"
Assert-True (-not $filteredGrep.Contains($candidate)) "Явный фильтр не отключил общий поиск: grep всё ещё содержит код-кандидат"
Assert-SameTree $exportHashes (Get-TreeHashes $export) "Копия публичной фикстуры после явного фильтра"

Write-Output "SEARCH_OK pattern=$generalPattern review=$reviewPath"
exit 0
