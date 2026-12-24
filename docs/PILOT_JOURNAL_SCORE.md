# Pilot journal score

`scripts/26_run_prism_eval.py` checks four indexer citations on the committed
fixture. It does not score a 20-question pilot. This scorer reads a journal
after `rg`/IDE, Workbench, and Regsorm have already been run. It does not
launch MCP, open a dump, or verify a real 1C run.

## Frozen set and first attempts

The official total uses a manifest, not the ID list inside the journal.
`score_journal` and the scorer CLI accept that file through `manifest_path`
and `--manifest`. If `--manifest` is omitted, only the committed synthetic
manifest is used; a journal with other IDs is `INVALID_INPUT`. Each of the
three search modes must contain exactly the same 20 manifest IDs: a duplicate,
a skip, an extra ID, a wrong ID in only one mode, or a different declared set
is `INVALID_INPUT`, not a scored `FAIL`. Wrong answers stay in the denominator
and in the full time.

The collector records the SHA-256 of the exact manifest bytes in
`manifest_sha256`. The scorer recomputes it from the manifest passed with
`--manifest` and rejects a different file even when its ID list happens to be
the same. The digest is a consistency binding, not a signature: for a real
run the verifier must freeze and sign the manifest separately (see
`docs/BLIND_LOCAL_RUN.md`).

Journal schema 2 makes the first-attempt rule explicit. Every configurator row
contains `attempt: 1` and the same non-empty `run_id` as the top-level journal.
`attempt` other than integer `1`, a missing attempt, `first_attempt` other than
`true`, a non-null `retry_of`, or a row from another run is `INVALID_INPUT`.
The collector fills `attempt=1` in the template and requires `--run-id` for
`--export`. This is a data-consistency rule, not proof that a human did not
repeat an unmarked measurement: qualifying evidence needs the separate
first-attempt protocol described in `docs/BLIND_LOCAL_RUN.md` after this patch
is applied.

## Time and thresholds

Every row needs `search_seconds`, `review_seconds`, and `fix_seconds`.
Missing, negative, non-numeric, non-finite, boolean, or out-of-range values
are `INVALID_INPUT`. A missing measurement stays missing; it is never replaced
with zero. `fix_seconds` is measured only after an incorrect first answer and
includes the repeat search/correction; a positive `fix_seconds` on a correct
answer is `INVALID_INPUT` (`unexpected_fix_time`). Each individual attempt
in all three methods must have positive full time; an all-zero row is
`INVALID_INPUT` (`zero_row_time`). Full time is the sum of all three fields over all rows,
including wrong answers. Savings are `(rg - Workbench) / rg` computed from
the raw totals before rounding. Exactly 18/20 correct, zero Workbench critical
errors, and exactly 30 percent savings pass; fewer correct answers, a critical
answer, or less than 30 percent fail. A critical answer cannot also be correct.
The threshold constants are fixed in code and are not read from the journal.

The expected three EDT IDs are checked separately. Each submitted EDT case
must be one of those IDs, occur exactly once, carry `attempt: 1`, and have all
three times. An EDT case with a positive `fix_seconds` on a correct answer is
also EDT `INVALID_INPUT`. A repeated, missing, or unexpected EDT ID is an EDT
`INVALID_INPUT`; it does not change the Configurator threshold. Absence of EDT
cases is reported as `ABSENT`, not as three measured cases. EDT is not
included in the 20-question threshold.

The three modes use the same phase boundaries defined in
`docs/BLIND_LOCAL_RUN.md`: question shown → first answer sealed for
`search_seconds`; sealed answer → `correct`/`critical` recorded for
`review_seconds`; verdict → corrected location sealed for `fix_seconds`.
Cold preparation of an index or of the tool itself is a separate per-mode
measurement in the operator sheet (`cold_prepare_seconds`), not a fourth CSV
column and not part of the numeric `full_seconds` formula. It is reported
separately so that a per-question saving is not presented as total cost of
ownership.

## Synthetic marker and real-run status

`synthetic` is required and must be a JSON boolean. `threshold_met` and
`threshold_scope=numeric_formula_only` mean that the arithmetic conditions
were met by the submitted numbers; they do not confirm a real run. This
scorer never verifies a real 1C run, so it always emits
`real_1c_run_verified=false`, `real_1c_benchmark=NOT_RUN`,
`counts_as_configurator_threshold=false`, and `counts_as_edt_threshold=false`.
The 18/20, zero-critical, and 30-percent values are acceptance targets, not
achieved real-pilot results. Removing or flipping the `synthetic` label
cannot make this tool certify a run as real.

A later diagnostic does not rewrite `correct` or times. If a control call was
not recorded, the cause stays `причина не установлена`; no trace is
`причина неизвестна`. A later `rg` hit does not clear an indexer miss. Rows
without a trace do not get a guessed cause.

Synthetic check, not a 1C run:

```bash
python scripts/29_score_pilot_journal.py --self-check
```

The committed synthetic journal (schema 2):

```bash
python scripts/29_score_pilot_journal.py \
  --journal tests/fixtures/pilot-journal/synthetic-honest-pass.json
```

That check can report arithmetic `verdict=PASS`; the same output always says
the real benchmark is `NOT_RUN` and that this is not a 1C run.

Collection of a real journal requires one shared manifest and run identifier:

```bash
python scripts/30_collect_pilot_journal.py \
  --manifest path/to/manifest.json --template pilot-journal.csv
python scripts/30_collect_pilot_journal.py \
  --manifest path/to/manifest.json --csv pilot-journal.csv \
  --export pilot-journal.json --run-id 2026-12-24-hp-01
python scripts/29_score_pilot_journal.py \
  --journal pilot-journal.json --manifest path/to/manifest.json
```

The scorer still cannot validate a closed real-world reference or prove
independence by reading a JSON file. Those controls belong to the blind local
run scheme in `docs/BLIND_LOCAL_RUN.md`.
