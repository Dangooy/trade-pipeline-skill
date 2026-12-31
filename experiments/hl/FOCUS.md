# Selective RFQ review · offline post-freeze only

Preserve the original A, B and C records. This additional path never changes a
signed document, source, earlier hold, template, or model-generated amount.
The protected evidence is the full ordered list of B preview items, including
source cells, group and quantity. Missing previews remain unresolved.
A second opinion cannot replace previously verified items.

Run only on trusted local snapshots in an isolated temporary workspace. Set
PYTHONPATH to the repository root. Run a single process per review. The
opt-in validators must not share a Python process with production work.
headers4.py and fixture4.py are from the separate repair experiment at
6147bfee8ced173e3d9cf19a3fb875120e9c22eb, unchanged.

    python focus.py input.xlsx result.json DIGEST q --question-only
    python focus.py input.xlsx result.json DIGEST result --response answer.json

Use the original result from after_freeze.py, and its independently recorded
digest. Share only q/question.json and the minimum necessary redacted source
cells with the reviewer. Use a fresh output folder per attempt. Only a JSON
object containing ticket and action is accepted. Allowed actions depend on
the question. hold preserves the original. adjacent checks the immediate
heading, parent can also check the preceding DIN heading. Neither can
supply quantities, unit choices, new rows or approval. Never expose model
answers or test labels to the original reader. Do not turn technical success
into clearance. Unclear units, missing scope, conflicting evidence or a prior
hold require separate resolution. Store only private copies of the results.

Without --response, use a deterministic comparison with at most two evidence
attempts. This path is for offline ablation and does not measure fresh model
decisions. A failed or changed repair leaves the existing preview intact.
replay_focus.py DATA PRIOR NEW uses the output of run.py before scoring.
verify_fixtures.py DATA NEW uses the test-only SAMPLE_CONFIG from tests/conftest.py
on PYTHONPATH, dummy prices and temporary test documents. It exercises even
disputed technical candidates for diagnostics. It must not be used on live mail.
