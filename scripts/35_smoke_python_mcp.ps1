param(
  [string]$WorkbenchRoot = $(if ($PSScriptRoot) { Split-Path -Parent $PSScriptRoot } else { $PWD.Path }),
  [int]$TimeoutSec = 30
)

$ErrorActionPreference = "Stop"

$root = (Resolve-Path -LiteralPath $WorkbenchRoot).Path
$python = Join-Path $root ".venv\Scripts\python.exe"
$script = Join-Path $PSScriptRoot "35_smoke_python_mcp.py"

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
  Write-Host "FAIL .venv interpreter not found: $python. Run scripts\setup.ps1 first."
  exit 1
}
if (-not (Test-Path -LiteralPath $script -PathType Leaf)) {
  Write-Host "FAIL smoke script not found: $script"
  exit 1
}

& $python $script --root $root --python $python --timeout $TimeoutSec
exit $LASTEXITCODE
