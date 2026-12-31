# Trade Bench v0.4 · offline policy comparison

Experimental only. Never use this evaluator to authorize pricing or send documents.
Use Python 3.11+, the dependencies in the repository and a trusted isolated directory.
Put the repository root on PYTHONPATH. No model endpoint is used here.

1. Place private original inspection workbooks in input/ under a data directory.
   Supply same-stem frozen model proposals in first/ and last/. The model outputs
   are for replay only. Never pass history, labels or a second strategy to the
   independent first reader. Keep all inputs and evaluation outputs outside Git.
2. Run python experiments/hl/run.py DATA NEW_DIR. This computes B from each workbook,
   decides C before opening model plans, and replays A. A and B run the same checks.
   When both piece and weight columns coexist, this trial targets pieces in explicit
   piece layouts. This is an experiment setting, not evidence of customer intent.
   Mixed units, unclear groups and unconfirmed omissions must not be released.
3. Run python experiments/hl/score.py DATA NEW_DIR with the private 57-file suite.
   The sidecar gold/ directory contains arrays of source row, description, quantity,
   unit and optional standard number. JSON null means the workbook should be held.
   The primary comparison requires a full match AND preparation. The preview
   is secondary. C uses B on successful preparation, otherwise the last A attempt.
   C measures routing under a replay assumption, never measured model cost.
4. Run python experiments/hl/stress.py for synthetic perturbations. Keep the
   regression set separate from prospective unseen evidence. Use after_freeze.py
   only on private verified v1 archives, with matching workbook bytes. Run the
   original archive check first. Constrained tasks need a separate comparison.
   Never supply the experimental strategy to the model before its freeze.
