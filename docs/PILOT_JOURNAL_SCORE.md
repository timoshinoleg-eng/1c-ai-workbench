# Pilot journal score

`scripts/26_run_prism_eval.py` checks four indexer citations on the committed
fixture. It does not score a 20-question pilot. This scorer reads a journal
after `rg`/IDE, Workbench, and Regsorm have already been run. It does not
launch MCP, open a dump, or verify a real 1C run.

The official total uses one declared list of 20 question IDs. A skip, a
duplicate, a missing time, or a malformed row cannot pass. Wrong answers stay
in the accuracy count and in the full time. Full time is search plus manual
review plus correction. If a wrong answer has no measured correction time, the
comparison is incomplete and the savings ratio is not produced. EDT and a
Configurator export are separate journals; a passing EDT journal does not pass
the Configurator threshold.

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
