# Export Preflight Implementation Plan

> **For agentic workers:** execute inline in the current session; subagents are disabled for this task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a standalone stdlib-Python CLI that captures a privacy-safe completeness manifest for hierarchical 1C Designer XML exports and later verifies that the same files are unchanged.

**Architecture:** One new script owns declaration validation, safe filesystem traversal, canonical hashing, report creation, and baseline comparison. `capture` writes only a new JSON report outside the export; `verify` reads that report and writes a separate comparison report. The existing link checker, passport collector, UI, main branch, CI, and installer remain untouched.

**Tech Stack:** Python 3.10+ standard library (`argparse`, `hashlib`, `json`, `os`, `pathlib`, `stat`), `unittest`, synthetic local fixtures.

## Global Constraints

- Support only hierarchical Designer XML dumps rooted at `Configuration.xml`; do not claim EDT, `.dt`, `.cf`, or `.cfe` support.
- Never infer extension activity from directories. Missing declaration means `extension_activity_unknown`; an explicit empty list means the operator declared no active extensions.
- Reports contain only normalized relative POSIX paths, file metadata, operator declarations, hashes, counts, issues, and evidence limits; no BSL contents or absolute paths.
- Do not follow symlinks, junctions, or other reparse points. Do not modify source exports.
- Output creation is exclusive (`O_EXCL`), outside the export root, and never replaces an earlier report.
- SHA-256 proves byte identity only, not metadata truth, extension activity, export freshness, or configuration semantics.
- First push completeness and overwrite protection; then implement and push drift verification.

### Task 1: Capture completeness and protect reports

**Files:**
- Create: `scripts/35_export_preflight.py`
- Create: `tests/test_export_preflight.py`
- Create: `docs/EXPORT_PREFLIGHT.md`
- Create: `tests/fixtures/export-preflight/declaration.json`
- Create: `tests/fixtures/export-preflight/capture.example.json`

**Interfaces:**
- `capture(export_root: Path, declaration_path: Path | None) -> dict`: scan and return a capture report.
- `scan_snapshot(export_root: Path) -> tuple[list[dict], list[dict]]`: return sorted file records and safe-path issues.
- `main(argv: list[str] | None = None) -> int`: return `0` for `ok`, `2` for a completed negative/unconfirmed check, and `1` for CLI, declaration, or output failures.

- [ ] Write failing `unittest` cases for valid capture, absent declaration, absent main/extension `Configuration.xml`, unsupported EDT, unavailable files, safe declaration paths, symlink/junction rejection, Cyrillic and spaces, deterministic canonical SHA-256, no absolute paths/BSL text, report-inside-export rejection, and repeat-output preservation.
- [ ] Run `python -m unittest tests.test_export_preflight -v` and confirm failure because the CLI does not exist.
- [ ] Implement declaration parsing, safe scanning, status precedence, canonical serialization `json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(",", ":"))`, and exclusive UTF-8 report creation.
- [ ] Add the client memo: full main export plus each operator-declared active extension and its version; safe mode is recorded as operator context, never inferred; obtain the active-extension table before capture or retain `extension_activity_unknown`; all processing stays local.
- [ ] Generate the synthetic example without real client data and rerun the unit tests until green.
- [ ] Commit only Task 1 files and push `feat/pilot-export-preflight-2026-12-22`.

### Task 2: Verify snapshot drift

**Files:**
- Modify: `scripts/35_export_preflight.py`
- Modify: `tests/test_export_preflight.py`
- Modify: `docs/EXPORT_PREFLIGHT.md`
- Create: `tests/fixtures/export-preflight/verify-unchanged.example.json`
- Create: `tests/fixtures/export-preflight/verify-changed.example.json`

**Interfaces:**
- `verify(export_root: Path, baseline_path: Path) -> dict`: validate a v1 capture baseline and compare its manifest with a fresh scan.
- Comparison report fields: `status` (`unchanged`, `snapshot_changed`, `file_unavailable`), `baseline_manifest_sha256`, `current_manifest_sha256`, and `changes` (`added`, `removed`, `modified`).

- [ ] Write failing tests for unchanged repeat, added, removed, modified files, unavailable current files, malicious baseline paths, schema rejection, no baseline/report mutation, new output on every run, and stable ordering with Cyrillic paths.
- [ ] Run the new tests and confirm failure because `verify` is absent.
- [ ] Implement strict baseline validation, current scanning, digest-independent per-path comparisons, and the three change lists containing relative paths only.
- [ ] Regenerate synthetic verification examples, document commands and exit codes, and rerun all preflight tests plus existing passport link/collection tests as regression checks.
- [ ] Commit Task 2 files and push the same branch; open a draft PR with both SHAs, commands, tests, examples, and evidence limits.
