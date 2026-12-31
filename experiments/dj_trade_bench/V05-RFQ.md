# Independent RFQ arms v0.5

This branch extends 6147bfee8ced173e3d9cf19a3fb875120e9c22eb. For the pinned trade_pipeline
and tests/conftest.py use bff0d8ba38ea01bf9bf65d0f5fe127cb980b3be9 in a second checkout.
Use trusted inputs and a disposable HOME per process. Run pytest test_loop4.py
test_experiment5.py from this folder with that checkout on PYTHONPATH. Never run in production.

Supply separate model contexts the same shuffled workbooks and mapping protocol, no
answers or history. Seal the initial JSON before feedback. submit accepts the source Path,
raw mapping, unused case directory, test config and arm. A uses the reference validator.
B, C and D use precheck and extended validators. Only C accepts a revised full plan or
hold from the same model, based on its own evidence and error. D uses policy only.
resume allows two repair attempts and rejects altered evidence, reused output and later
stages. Post-run scoring uses the prior strict judge. Do not optimize on the held-out labels.

Count the seven explicit call sites in experiment5 separately from shell invocations.
Trace times cover validator and fixture work only. Independent generations introduce
sampling variability. paired5 runs matched controls and a post-hoc separator experiment
on frozen mappings, with no extra model queries. This is exploratory only.

The private live protocol is separate. live5 begin requires a verified v1 archive,
the external digest, matching native workbook and four independently recorded plans.
Correct only the C preview with live5 correct. No quotation, price, PI, send, approval,
or label in this path. A manifest cannot authenticate model identity. Verify that
separately. No business data or answers in git. No background worker in this branch.
