"""Static checks only: Windows behavioral fixture test is separate."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return (ROOT / path).read_text(encoding="utf-8-sig")


def test_first_index_mutation_follows_all_path_checks():
    text = read("scripts/04_index_1c_dump.ps1")
    first_write = text.index("New-Item -ItemType Directory")
    before = text[:first_write]
    for gate in (
        "Assert-WorkbenchLocalDirectory $WorkbenchRoot -MustExist",
        "Assert-WorkbenchLocalDirectory $safeDumpRoot -MustExist",
        "Assert-WorkbenchDisjoint $safeDumpRoot $mutableRoot",
        "Assert-WorkbenchLocalFile $transcriptPath -Writable",
        "Assert-WorkbenchLocalFile $convenienceDb -Writable",
        "Assert-WorkbenchLocalTree $safeDumpRoot",
        "Assert-WorkbenchLocalTree $safeMirrorRoot -Writable",
        "Assert-WorkbenchLocalTree $codeIndexHome -Writable",
    ):
        assert gate in before
    assert "Start-Transcript" not in before
    assert "/MIR /XJ" in text


def test_launcher_checks_before_generated_config_and_dump_creation():
    text = read("START_HERE.ps1")
    first = text.index("Set-Location")
    assert "Assert-WorkbenchLocalDirectory $WorkbenchRoot -MustExist" in text[:first]
    assert "Assert-WorkbenchLocalDirectory $DumpPath" in text[:first]
    assert "\nUpdate-OpencodeConfig\n" not in text
    assert '"10" {\n        Update-OpencodeConfig' in text
    config = text.split("function Update-OpencodeConfig", 1)[1].split("function Show-DumpFolder", 1)[0]
    assert config.index("Assert-WorkbenchDisjoint $DumpPath $generatedDir") < config.index("New-Item")
    assert config.index("Assert-WorkbenchLocalFile $generatedPath -Writable") < config.index("Set-Content")
    dump = text.split("function Show-DumpFolder", 1)[1].split("function Show-Reports", 1)[0]
    assert dump.index("Assert-WorkbenchLocalDirectory $fullDumpPath") < dump.index("New-Item")


def test_tree_checks_attributes_before_descending_and_file_overwrite():
    helper = read("scripts/local_path_safety.ps1")
    attrs = helper.split("function Get-WorkbenchLocalAttributes", 1)[1].split(
        "function Assert-WorkbenchLocalDirectory", 1
    )[0]
    assert attrs.index("Get-WorkbenchLocalAttributes $parent") < attrs.index("[IO.File]::GetAttributes")
    assert "[IO.FileAttributes]::ReparsePoint" in attrs
    tree = helper.split("function Assert-WorkbenchLocalTree", 1)[1]
    assert tree.index("Assert-WorkbenchLocalDirectory $directory -MustExist") < tree.index("EnumerateFileSystemEntries")
    assert tree.index("Get-WorkbenchLocalAttributes $entry") < tree.index("$pending.Push($entry)")
    assert "HardLink" in helper
