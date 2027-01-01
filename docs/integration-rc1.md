# RC1 scope and coordination

Base bff0d8ba38ea01bf9bf65d0f5fe127cb980b3be9 (PR #5). This branch is the sole integration candidate. Work is coordinated by the batch 0/1 integration thread. Keep other experimental branches and frozen protocols unchanged. Check this branch head before writing. Do not force push.

* Batch 0 reviews source evidence, snapshot reuse and price writeback. Freeze the baseline and compare identical mappings.
* Batch 1 is limited to quantity boundaries, explicit price headers, blank-exclusion evidence, unresolved conflicts and separation of archive and scoring tools. Only fictional tests in git.
* Defer heuristic routing, expanded retries and document release changes. No merge to main. No customer data, approvals, fixture prices or answers in production. Keep mail and shipment shadow checks separate.
