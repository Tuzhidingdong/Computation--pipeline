# T4-FIX follow-up — Agent C findings F1/F2 closure

Date: 2026-11-29  
Repository: `Tuzhidingdong/Computation--pipeline`  
PR: [#30 — Reject cross-Run Decision Dossier ownership](https://github.com/Tuzhidingdong/Computation--pipeline/pull/30)  
Code branch: `fix/t4-dossier-run-ownership-20261129`  
Base: `parallel/project-pipeline-model-flow-20261129` @ `571b8f051d047babdae1b49aa1ad2dc598db2522`  
Exact tested HEAD: `c4cf18089ce9c66f4965ccdd377f934fd07f159b`  
GitHub Actions: [run 46259129801 — success](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46259129801)  
Raw full job log: [ci-run-46259129801-success.log](artifacts/ci-run-46259129801-success.log)

## Changes

### F1 — strict raw ownership equality

Updated both ownership gates:

- `pipeline_contracts/project_pipeline.py::ProjectPipeline.scientific_decisions`
- `pipeline_contracts/scientific_planning/planning_orchestrator.py::_lifecycle_decision_to_task2_record`

Both now require the stored value to be a string, non-empty, non-whitespace-only, and exactly equal to the expected Run ID. No normalization is applied before equality. Missing, non-string, empty, whitespace-only, leading-space, trailing-space, and foreign-Run values are rejected.

### F2 — regression coverage

Updated `tests/scientific_planning/test_project_model_flow.py`:

- Directly exercise both the public Dossier read gate and Lifecycle→Task-2 helper for missing, non-string, empty, whitespace-only, leading/trailing-space, and foreign-Run ownership values. The malformed Dossier is rejected before digest/DecisionRecord conversion.
- Add a public `ProjectPipeline.generate_models()` negative-path test using a cross-Run Lifecycle approval. It asserts BLOCKED at `APPROVED_DECISION_VALIDATION`, no Task 1/Task 2 adapter or Task 3 Builder resolver calls, no planning input/candidate directory, no Data_analysis Artifact registration, and no WorkflowRun creation.
- The test explicitly permits the intended `manifest_model_flow_status.json` BLOCKED diagnostic and Lifecycle event. It does not claim zero writes.

Only the two T4 implementation modules and their focused test file changed. No T1/T2/T3 schema, Builder, or unrelated workflow changes.

## Validation

Environment: GitHub-hosted `ubuntu-latest`, CPython `3.11.18`. Dependencies installed by the checked-in workflow using `python -m pip install pytest ase jsonschema` and `python -m pip install -r requirements-literature-acquisition.txt`.

Commands and results from the exact tested HEAD:

| Command | Result |
|---|---:|
| `python -m pytest -q tests/integration/test_data_analysis_pr11_artifact_chain.py` | 1 skipped — this test requires the owner-approved local Data_analysis checkout, as explicitly logged by the workflow |
| `python -m pytest -q tests/test_scientific_planning_e2e.py` | 6 passed |
| `python -m pytest -q tests/test_source_preprocessor.py tests/test_preprocessing_pipeline.py` | 4 passed |
| `python -m pytest -q tests/test_literature_acquisition.py` | 33 passed |
| `python -m pytest -q tests/test_scientific_reasoning_engine.py` | 24 passed |
| `python -m unittest discover -s tests -v` | 203 tests; OK; 2 skipped |
| `python -m pytest -q tests/test_project_pipeline_e2e.py` | 3 passed |
| `python -m pytest -q` | **323 passed, 6 skipped, 126 subtests passed** |
| `python -m compileall -q pipeline_contracts tests examples` | passed |

The new full-suite result has 323 passing tests and 126 passing subtests. GitHub Actions run 46259129801 reports job conclusion `success` and its `head_sha` is exactly `c4cf18089ce9c66f4965ccdd377f934fd07f159b`.

## Handoff

F1 and F2 code/test findings are addressed in this commit. PR #30 remains Draft/open/unmerged. Do not self-approve or merge. The next gate is an independent Agent C review of this exact HEAD; integration into PR #24 must wait for Agent C to report PASS.
