# PRISM-like provider-free evaluation

The workbench adapts PRISM's reproducibility principle without copying its
benchmark results or adding a provider dependency. The local suite evaluates
four deterministic contracts over a committed 1C fixture:

- exact BSL symbol navigation;
- evidence found inside a procedure body;
- caller-to-callee graph preservation;
- `ConfigDumpInfo.xml` manifest value plus a fixture citation.

Every result must include a repository-relative source citation with a valid
line range containing the asserted evidence. For symbols and calls, the
runner compares the actual indexed path and line range to the fixture's
expected coordinates before checking the source text. Manifest rows do not
contain coordinates: their citation is flagged `fixture-only` and does not
verify navigation. The runner creates a temporary
copy, builds a fresh index, reads no provider credentials, and makes no network
requests.

```powershell
python .\scripts\26_run_prism_eval.py `
  --json-report .\dist\prism-1c-eval.json `
  --markdown-report .\dist\prism-1c-eval.md
```

Acceptance is all-or-nothing: `4/4` is PASS; any missing symbol, edge, manifest
row, source file, line range, or evidence token fails the process. The optional
provider profile is disabled, denies network access, requires explicit opt-in,
and caps a future approved experiment at USD 0.20.

This suite does not measure unassisted search, model responses, end-user
navigation in 1C, or the time to verify a result. A 20-question pilot journal
is scored separately by `scripts/29_score_pilot_journal.py` (see
`docs/PILOT_JOURNAL_SCORE.md`). Passing PRISM is not a passing pilot.
