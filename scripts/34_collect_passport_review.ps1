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

  # Не подменяем отсутствующую декларацию расширений фиктивным отчётом.
  [string]$Preflight,

  [string]$SnapshotId = "windows-pilot",

  [string]$SnapshotDate = "",

  [ValidateRange(1, 3600)]
  [int]$DaemonTimeoutSeconds,

  [ValidateRange(1, 600)]
  [int]$RpcTimeoutSeconds
)

$ErrorActionPreference = "Stop"
$collector = Join-Path $PSScriptRoot "33_collect_passport_review.py"
if (-not $SnapshotDate) {
  $SnapshotDate = Get-Date -Format "yyyy-MM-dd"
}

function Resolve-OperatorPath([string]$Path) {
  # Не допускаем drive-relative, device, ADS и неоднозначные имена Win32.
  if (-not $Path -or $Path -match '^[A-Za-z]:(?:[^\\/]|$)' -or
      $Path -match '^[\\/](?![\\/])' -or $Path -match '^[\\/]{2}[?.][\\/]') {
    throw "Неоднозначный путь."
  }
  $location = (Get-Location).ProviderPath
  if (-not [System.IO.Path]::IsPathRooted($Path)) {
    $Path = Join-Path $location $Path
  }
  # Проверяем до GetFullPath, который может сам нормализовать конечные точки.
  foreach ($part in ($Path -split '[\\/]')) {
    if ($part -and $part -ne "." -and $part -ne ".." -and
        ($part -match '[. ]$' -or $part -match '~[0-9]+(?:\.|$)' -or
         $part -match '^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)' -or
         ($part.Contains(":") -and $part -notmatch '^[A-Za-z]:$'))) {
      throw "Неоднозначный компонент пути."
    }
  }
  $full = [System.IO.Path]::GetFullPath($Path)
  $root = [System.IO.Path]::GetPathRoot($full)
  if ($full.TrimEnd("\", "/").Equals($root.TrimEnd("\", "/"), [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Корень диска или общего ресурса не поддерживается."
  }
  return $full.TrimEnd("\", "/")
}

function Test-SameOrInside([string]$Child, [string]$Parent) {
  $parentFull = $Parent.TrimEnd("\")
  $childFull = $Child.TrimEnd("\")
  if ($childFull.Equals($parentFull, [System.StringComparison]::OrdinalIgnoreCase)) {
    return $true
  }
  return $childFull.StartsWith($parentFull + "\", [System.StringComparison]::OrdinalIgnoreCase)
}

function ConvertTo-Win32ExtendedPath([string]$Path) {
  if (-not $Path) { return $Path }
  if ($Path.StartsWith('\\?\')) { return $Path }
  if ($Path.StartsWith('\\')) { return '\\?\UNC\' + $Path.Substring(2) }
  if ($Path -match '^[A-Za-z]:\\') { return '\\?\' + $Path }
  throw "Ожидается абсолютный локальный путь."
}

function Get-SafePathAttributes([string]$Path) {
  # GetAttributes не следует за ссылкой последнего компонента; обходим также
  # каждый предок. При неоднозначной/недоступной записи отказываем.
  $ioPath = ConvertTo-Win32ExtendedPath $Path
  $parent = [IO.Path]::GetDirectoryName($Path)
  if ($parent) {
    $parentAttributes = Get-SafePathAttributes $parent
    if ($null -ne $parentAttributes -and -not ($parentAttributes -band [IO.FileAttributes]::Directory)) {
      throw "Родитель пути не является папкой."
    }
  }
  try {
    $attributes = [IO.File]::GetAttributes($ioPath)
  } catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] {
    # У висячей ссылки Test-Path может вернуть false. Проверяем запись
    # напрямую в существующей папке, не обходя её содержимое рекурсивно.
    if ($parent -and $null -ne $parentAttributes) {
      $leaf = [IO.Path]::GetFileName($Path)
      foreach ($entry in [IO.Directory]::EnumerateFileSystemEntries((ConvertTo-Win32ExtendedPath $parent))) {
        if ([IO.Path]::GetFileName($entry).Equals($leaf, [StringComparison]::OrdinalIgnoreCase)) {
          throw "Нельзя безопасно проверить существующую запись пути."
        }
      }
    }
    return $null
  }
  if ($attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw "Путь через ссылку, junction или reparse point не поддерживается."
  }
  return $attributes
}

function Assert-NewResultPaths([string]$Result, [string]$Sidecar, [string]$ExportFull) {
  if ((Test-SameOrInside $Result $ExportFull) -or (Test-SameOrInside $Sidecar $ExportFull)) {
    throw "Каталог результатов и файл кода не могут находиться внутри корня выгрузки."
  }
  if ($null -ne (Get-SafePathAttributes $Result)) {
    throw "Каталог результата уже существует и не изменён."
  }
  if ($null -ne (Get-SafePathAttributes $Sidecar)) {
    throw "Файл кода уже существует и не изменён."
  }
}

function Save-ExitCode([int]$Code, [string]$Sidecar, [string]$ExportFull) {
  if (Test-SameOrInside $Sidecar $ExportFull) {
    throw "Отказ записи файла кода внутрь выгрузки."
  }
  [void](Get-SafePathAttributes $ExportFull)
  if ($null -ne (Get-SafePathAttributes $Sidecar)) {
    throw "Файл кода уже существует и не изменён."
  }
  $parent = [IO.Path]::GetDirectoryName($Sidecar)
  [void][IO.Directory]::CreateDirectory((ConvertTo-Win32ExtendedPath $parent))
  # Повторная проверка после создания предков и CreateNew (не перезапись).
  if ($null -ne (Get-SafePathAttributes $Sidecar)) {
    throw "Файл кода уже существует и не изменён."
  }
  $bytes = [Text.Encoding]::UTF8.GetBytes([string]$Code + [Environment]::NewLine)
  $stream = [IO.File]::Open(
    (ConvertTo-Win32ExtendedPath $Sidecar),
    [IO.FileMode]::CreateNew,
    [IO.FileAccess]::Write,
    [IO.FileShare]::None
  )
  try {
    $stream.Write($bytes, 0, $bytes.Length)
  } finally {
    $stream.Dispose()
  }
}

# Правила Windows CRT/CommandLineToArgvW: перед кавычкой удвоить обратные
# слэши и экранировать кавычку, перед закрывающей кавычкой удвоить хвост.
# ProcessStartInfo.ArgumentList отсутствует в .NET Framework (PS 5.1).
function Quote-WindowsArgument([AllowEmptyString()][string]$Argument) {
  $quoted = New-Object System.Text.StringBuilder
  [void]$quoted.Append([char]34)
  $slashes = 0
  foreach ($character in $Argument.ToCharArray()) {
    if ($character -eq [char]92) {
      $slashes++
      continue
    }
    if ($character -eq [char]34) {
      [void]$quoted.Append([char]92, (2 * $slashes + 1))
    } else {
      [void]$quoted.Append([char]92, $slashes)
    }
    [void]$quoted.Append($character)
    $slashes = 0
  }
  [void]$quoted.Append([char]92, (2 * $slashes))
  [void]$quoted.Append([char]34)
  return $quoted.ToString()
}

function Write-Result([int]$Code, [string]$ReviewPath) {
  if ($ReviewPath) {
    Write-Output "REVIEW=$ReviewPath"
  }
  Write-Output "EXIT=$Code"
  exit $Code
}

function Complete-Run([int]$Code, [string]$ReviewPath) {
  try {
    Save-ExitCode $Code $sidecar $exportFull
  } catch {
    [Console]::Error.WriteLine("Файл кода не сохранён: " + $_.Exception.Message)
    [Console]::Error.WriteLine("COLLECTOR_EXIT=$Code")
    # Не маскируем диагностический код сборщика, но успех без sidecar
    # не выдаём как успешное завершение всего запуска.
    if ($Code -eq 0) { $Code = 1 }
  }
  Write-Result $Code $ReviewPath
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
    $quoted.Add((Quote-WindowsArgument $arg))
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

try {
  $exportFull = Resolve-OperatorPath $ExportRoot
  $outputFull = Resolve-OperatorPath $Output
  $sidecar = $outputFull + ".exit-code.txt"
  $binaryFull = Resolve-OperatorPath $Binary
  $reviewPath = Join-Path $outputFull "review.md"
  $exportAttributes = Get-SafePathAttributes $exportFull
  [void](Get-SafePathAttributes $binaryFull)
  Assert-NewResultPaths $outputFull $sidecar $exportFull
  $inputs = @($binaryFull)
  if ($PSBoundParameters.ContainsKey("Preflight")) {
    $preflightFull = Resolve-OperatorPath $Preflight
    [void](Get-SafePathAttributes $preflightFull)
    $inputs += $preflightFull
  }
  foreach ($inputPath in $inputs) {
    if ((Test-SameOrInside $inputPath $outputFull) -or (Test-SameOrInside $sidecar $inputPath)) {
      throw "Выходной путь совпадает с входом или содержит его."
    }
  }
} catch {
  [Console]::Error.WriteLine("Отказ: " + $_.Exception.Message)
  Write-Result 1 $null
}

if ($null -eq $exportAttributes -or -not ($exportAttributes -band [IO.FileAttributes]::Directory)) {
  [Console]::Error.WriteLine("Отказ: путь выгрузки должен быть существующей папкой.")
  Complete-Run 1 $null
}

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
  [Console]::Error.WriteLine("python не найден в PATH.")
  Complete-Run 1 $null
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
if ($PSBoundParameters.ContainsKey("DaemonTimeoutSeconds")) {
  $argumentList += @("--daemon-timeout-seconds", [string]$DaemonTimeoutSeconds)
}
if ($PSBoundParameters.ContainsKey("RpcTimeoutSeconds")) {
  $argumentList += @("--rpc-timeout-seconds", [string]$RpcTimeoutSeconds)
}
if ($PSBoundParameters.ContainsKey("Preflight")) {
  $argumentList += @("--preflight", $preflightFull)
} else {
  Write-Output "MODE=EXPLORATORY (без preflight)"
}

try {
  $code = Invoke-Collector $python.Source $argumentList
} catch {
  [Console]::Error.WriteLine("Сборщик не запущен: " + $_.Exception.Message)
  Complete-Run 1 $null
}
if ($null -eq $code) { $code = 1 }

$reviewAttributes = $null
try {
  $reviewAttributes = Get-SafePathAttributes $reviewPath
} catch {
  [Console]::Error.WriteLine("Отчёт недоступен: " + $_.Exception.Message)
}
$hasReview = ($null -ne $reviewAttributes) -and (-not ($reviewAttributes -band [IO.FileAttributes]::Directory))
if ($hasReview) {
  Complete-Run $code $reviewPath
}

if ($code -eq 0) {
  [Console]::Error.WriteLine("Сборщик завершился с кодом 0, но review.md не создан.")
  Complete-Run 1 $null
}

Complete-Run $code $null
