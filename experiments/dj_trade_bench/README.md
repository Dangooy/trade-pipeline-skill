# DJ Trade Bench 0.2.1

Offline benchmark for trusted, frozen inputs. From this directory, run
`python -m unittest -v test_bench` with Python 3.11+ for the public synthetic
tests. The private regression also needs openpyxl and the skill dependencies.
No external credentials or real shipments are required.

```sh
python bench.py --old "$OLD_SOURCE" --base "$BASE_SOURCE" \
  --candidate "$CANDIDATE_SOURCE" --label "$CANDIDATE_REV" \
  --rfq "$RFQ_ARCHIVE" --opm "$REPLAY_ARCHIVE" --lock "$LOCK" \
  --out "$NEW_RESULT"
```

Use trusted source directories containing trade_pipeline, separate from the
runner. This branch adds evaluation code only. Keep archives, locks, logs and
outputs outside the repository. The lock pins two archive SHA256 values under
archives.rfq and archives.opm, plus first/cross/second summaries under summaries.
Use a new output path on every run. Files are never replaced.

The worker re-executes the frozen plans, never an LLM. First uses the older
engine, cross reuses those plans on the reference engine, second uses the
reviewed plans. The candidate repeats both plan sets. Results are compared per
case, including exact source rows, typed units, counted inferred units and
output digests. Changed outputs require inspection even if scores improve.
Hold counts do not measure reason quality. Intentional historical misses are
preserved. The candidate review function is checked against six archived
reports and two in-memory negative controls. Stage statistics compare sealed
JSON to historical labels, with selected PI and PL workbook checks. These
statistics do not evaluate a new document generator.

REPRODUCED means this narrow regression passed. REVIEW means drift or a
failed control. INVALID means a run could not be trusted. No result grants
authorization. Temporary working directories and minimal environments reduce
accidental context sharing, but provide no OS sandbox. Only run trusted code.
Do not use the historical fixtures as unseen tests.
