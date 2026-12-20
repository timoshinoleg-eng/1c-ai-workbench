# Pilot journal score

`scripts/26_run_prism_eval.py` checks four indexer citations on the committed
fixture. It does not score a 20-question pilot. This scorer reads a journal
after `rg`/IDE, Workbench, and Regsorm have already been run. It does not
launch MCP, open a dump, or verify a real 1C run.

The official total uses the fixed manifest
`tests/fixtures/pilot-journal/question-manifest.json`, not the ID list inside
the journal. Replacing an ID in the journal and in every mode is
`INVALID_INPUT`. The collector `scripts/30_collect_pilot_journal.py` must be
given that run's own manifest and will not rewrite it to the synthetic ids.
`score_journal` and the scorer CLI accept the same file through `manifest_path`
and `--manifest`. If `--manifest` is omitted, the scorer still uses only the
committed synthetic manifest, so a real journal is `INVALID_INPUT` until the
real file is passed. EDT stays in its own CSV. The same number
of rows is not enough: each mode must contain
exactly the manifest set. Wrong answers stay in the denominator and in the
full time. A skip, a duplicate, an extra ID, or a different ID set is
`INVALID_INPUT`, not a scored `FAIL`. Missing, negative, non-numeric, and
non-finite times are `INVALID_INPUT` too, as is a zero `rg` total.
A missing measurement stays missing: it is not replaced with zero.
`FAIL` is only a complete journal that misses 18/20, has a critical error, or
saves less than 30 percent before rounding. Exactly 18/20, zero critical
errors, and exactly 30 percent is `PASS`.

Three expected EDT ids are listed separately. A repeated or unexpected EDT id
is an EDT `INVALID_INPUT` and does not change the Configurator score. No trace
is reported as «причина неизвестна». A missing control call is not labeled as
an agent miss; the missing call is recorded separately and the cause stays
«данных недостаточно». This scorer always marks the real 1C benchmark `NOT_RUN`.

When a row records both a direct indexer call and an agent trace, the summary
uses only that record: the index missed, the agent did not call it, the agent
distorted the answer, or the record is incomplete. A later `rg` hit does not
clear an indexer miss. Rows without a trace do not get a guessed cause.

Synthetic check, not a 1C run:

```bash
python scripts/29_score_pilot_journal.py --self-check
```

One synthetic journal that meets the numeric threshold:

```bash
python scripts/29_score_pilot_journal.py --journal tests/fixtures/pilot-journal/synthetic-honest-pass.json
```

Threshold inside one source format: Workbench has at least 18 of 20 correct,
no critical error, and at least 30 percent less full time than `rg`. Regsorm
is reported on the same IDs and does not grant the Workbench threshold.
