# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT
# These checks protect ordinary frozen local workspaces from static links and
# ambiguous Win32 paths. They are not a sandbox against concurrent replacement
# or an attacker who can write the workspace. Use a private workspace.

function Resolve-WorkbenchLocalPath([string]$PathValue) {
  if ([string]::IsNullOrWhiteSpace($PathValue) -or
      $PathValue -match '^[A-Za-z]:(?:[^\\/]|$)' -or
      $PathValue -match '^[\\/]') {
    throw "Unsafe or ambiguous local path: $PathValue"
  }
  if (-not [IO.Path]::IsPathRooted($PathValue)) {
    $location = (Get-Location).ProviderPath
    $PathValue = Join-Path $location $PathValue
  }
  if ($PathValue -notmatch '^[A-Za-z]:[\\/]') {
    throw "Only local drive paths are supported: $PathValue"
  }
  # Check original spelling, before Win32/.NET normalizes it.
  foreach ($part in ($PathValue -split '[\\/]')) {
    if ($part -eq ".." -or ($part -and $part -ne "." -and
        ($part -match '[. ]$' -or $part -match '~[0-9]+(?:\.|$)' -or
         $part -match '^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)' -or
         ($part.Contains(":") -and $part -notmatch '^[A-Za-z]:$')))) {
      throw "Unsafe or ambiguous local path component: $PathValue"
    }
  }
  $full = [IO.Path]::GetFullPath($PathValue)
  $drive = [IO.Path]::GetPathRoot($full)
  if ($full.TrimEnd("\", "/").Equals($drive.TrimEnd("\", "/"), [StringComparison]::OrdinalIgnoreCase)) {
    throw "Drive root is not an allowed workspace or export: $full"
  }
  if ([IO.DriveInfo]::new($drive).DriveType -eq [IO.DriveType]::Network) {
    throw "Mapped network drives are not supported: $full"
  }
  return $full.TrimEnd("\", "/")
}

# The same ancestor/reparse approach as 34_collect_passport_review.ps1.
# GetAttributes inspects the final component; recurse into parents first.
function Get-WorkbenchLocalAttributes([string]$PathValue) {
  $parent = [IO.Path]::GetDirectoryName($PathValue)
  $parentAttributes = $null
  if ($parent) {
    $parentAttributes = Get-WorkbenchLocalAttributes $parent
    if ($null -ne $parentAttributes -and -not ($parentAttributes -band [IO.FileAttributes]::Directory)) {
      throw "Path parent is not a directory: $PathValue"
    }
  }
  try {
    $attributes = [IO.File]::GetAttributes($PathValue)
  } catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] {
    # Dangling links can masquerade as missing paths. Check the directory
    # entry without traversing it before allowing a new path.
    if ($parent -and $null -ne $parentAttributes) {
      $leaf = [IO.Path]::GetFileName($PathValue)
      foreach ($entry in [IO.Directory]::EnumerateFileSystemEntries($parent)) {
        if ([IO.Path]::GetFileName($entry).Equals($leaf, [StringComparison]::OrdinalIgnoreCase)) {
          throw "Unverifiable existing path: $PathValue"
        }
      }
    }
    return $null
  }
  if ($attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw "Links, junctions and reparse points are not supported: $PathValue"
  }
  return $attributes
}

function Assert-WorkbenchLocalDirectory([string]$PathValue, [switch]$MustExist) {
  $attributes = Get-WorkbenchLocalAttributes $PathValue
  if ($null -eq $attributes) {
    if ($MustExist) { throw "Directory not found: $PathValue" }
    return
  }
  if (-not ($attributes -band [IO.FileAttributes]::Directory)) {
    throw "Expected a directory: $PathValue"
  }
}

function Assert-WorkbenchLocalFile([string]$PathValue, [switch]$MustExist, [switch]$Writable) {
  $attributes = Get-WorkbenchLocalAttributes $PathValue
  if ($null -eq $attributes) {
    if ($MustExist) { throw "File not found: $PathValue" }
    return
  }
  if ($attributes -band [IO.FileAttributes]::Directory) {
    throw "Expected a file: $PathValue"
  }
  if ($Writable -and (Get-Item -LiteralPath $PathValue -Force -ErrorAction Stop).LinkType -eq "HardLink") {
    throw "Hard-linked writable files are not supported: $PathValue"
  }
}

function Test-WorkbenchSameOrInside([string]$Child, [string]$Parent) {
  return ($Child.Equals($Parent, [StringComparison]::OrdinalIgnoreCase) -or
    $Child.StartsWith($Parent.TrimEnd("\") + "\", [StringComparison]::OrdinalIgnoreCase))
}

function Assert-WorkbenchDisjoint([string]$Source, [string]$Destination) {
  if ((Test-WorkbenchSameOrInside $Source $Destination) -or
      (Test-WorkbenchSameOrInside $Destination $Source)) {
    throw "Source and writable workspace paths must not be equal or nested: $Source ; $Destination"
  }
}

function Assert-WorkbenchLocalTree([string]$Root, [switch]$Writable) {
  $attributes = Get-WorkbenchLocalAttributes $Root
  if ($null -eq $attributes) { return }
  if (-not ($attributes -band [IO.FileAttributes]::Directory)) {
    throw "Expected a directory: $Root"
  }
  $pending = New-Object 'System.Collections.Generic.Stack[string]'
  $pending.Push($Root)
  while ($pending.Count -gt 0) {
    $directory = $pending.Pop()
    # Recheck each directory's ancestors before enumerating. Never recurse
    # through a reparse point. Access failures are terminating errors.
    Assert-WorkbenchLocalDirectory $directory -MustExist
    foreach ($entry in [IO.Directory]::EnumerateFileSystemEntries($directory)) {
      [void](Resolve-WorkbenchLocalPath $entry)
      $entryAttributes = Get-WorkbenchLocalAttributes $entry
      if ($null -eq $entryAttributes) { throw "Entry disappeared: $entry" }
      if ($entryAttributes -band [IO.FileAttributes]::Directory) {
        $pending.Push($entry)
      } elseif ($Writable) {
        Assert-WorkbenchLocalFile $entry -MustExist -Writable
      }
    }
  }
}
