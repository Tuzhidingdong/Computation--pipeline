# T4-FIX — Decision Dossier cross-Run ownership

**Date:** 2026-11-29  
**Requested by:** PR #24 comment [7254797940](https://github.com/Tuzhidingdong/Computation--pipeline/pull/24#issuecomment-7254797940)  
**Code PR:** [#30 — Reject cross-Run Decision Dossier ownership](https://github.com/Tuzhidingdong/Computation--pipeline/pull/30)  
**Code branch:** `fix/t4-dossier-run-ownership-20261129`  
**Exact code HEAD at report creation:** `3a4d2ffdf927bd350d7f63bbdb9bc006b115d446`  
**Diagnostics branch:** `diagnostics/t4-dossier-run-ownership-20261129`

## 1. Confirmed root cause

Two Dossier consumption paths verified immutable file SHA / Lifecycle row linkage, but did not verify the Dossier JSON's own `project_run_id` against the Run that owns or consumes it:

1. `ProjectPipeline.scientific_decisions(run_id)` read the latest Dossier registered against a Run and validated its digest, without checking `dossier["project_run_id"] == run_id`.
2. `_lifecycle_decision_to_task2_record(pipeline, child_run_id, row)` resolved the Dossier registered against the Lifecycle approval's parent Run, but did not independently confirm the JSON's `project_run_id` equals that parent Run ID.

This left an internally hash-consistent Dossier from another Run eligible to enter approval processing / Lifecycle-to-Task-2 conversion.

## 2. Code changes

Only three code/test paths are changed:

- `pipeline_contracts/project_pipeline.py`
  - Require a non-empty exact `project_run_id` match before digest acceptance in `scientific_decisions()`.
  - Missing, blank, and mismatched values raise a clear `ValueError`.

- `pipeline_contracts/scientific_planning/planning_orchestrator.py`
  - Independently require the loaded Dossier's `project_run_id` to match the parent Run ID taken from the Lifecycle approval row.
  - Move Lifecycle approval lineage validation ahead of Task 1 adapter resolution and ahead of writing `manifest_planning_input.json`.
  - Invalid approval returns `BLOCKED / APPROVED_DECISION_VALIDATION`, with explicit no-Builder / no-Artifact / no-WorkflowRun flags. The invalid path creates no planning input file.

- `tests/scientific_planning/test_project_model_flow.py`
  - Add four synthetic negative regression cases: foreign Dossier owner, missing `project_run_id`, empty `project_run_id`, and Lifecycle approval whose Dossier claims a different parent Run.
  - Assert the invalid paths do not create a child Run or approval, do not write Run files, do not resolve Task 1 / Task 2 adapters, and do not create Artifact / WorkflowRun side effects.
  - Existing valid same-Run bridge tests remain in the same test module.

No T1/T2/T3 schemas, Builder algorithms, Artifact APIs, or unrelated pipeline paths were changed.

## 3. Commit and diff evidence

- Base: `571b8f051d047babdae1b49aa1ad2dc598db2522` (PR #24 HEAD when work began).
- Code HEAD: `3a4d2ffdf927bd350d7f63bbdb9bc006b115d446`.
- Three changed files only: `project_pipeline.py`, `planning_orchestrator.py`, and `test_project_model_flow.py`.
- Change set: two ownership guards, validation-order adjustment, and four focused tests.
- No merge performed. PR #30 remains Draft/open.

## 4. Test execution evidence

**Status: PASS for exact code HEAD `b2efe62f658dc46f82274f1c8cb74b7eb8631c93`.**

### First exact-HEAD run and corrective follow-up

GitHub Actions run `46255974211` (run number 869) tested the prior HEAD `3a4d2ffdf927bd350d7f63bbdb9bc006b115d446`. It found two compatibility regressions: a stale-digest test fixture omitted its legitimate parent `project_run_id`, and moving Task 1 input persistence after Task 2 lookup broke the established Task-2-missing behavior. Both were corrected:
- the stale-digest fixture now declares `project_run_id = parent`, so it reaches its intended SHA-256 assertion;
- Task 1 input persistence now occurs after T1 schema/identity/SHA validation but before Task 2 adapter lookup. Invalid Lifecycle approvals are still checked before Task 1 and before any planning file is written.

The first-run failure excerpt remains archived at [ci-run-46255974211-failures.log](artifacts/ci-run-46255974211-failures.log).

### Final exact-HEAD validation

GitHub Actions run `46256125179` (run number 870) completed successfully against exact code HEAD `b2efe62f658dc46f82274f1c8cb74b7eb8631c93`.

Observed successful steps include dependency setup, Scientific Planning E2E, Literature / Decision Dossier mock E2E, mock contract tests, Project Pipeline E2E regressions, the complete pytest suite, and module compilation.

Test evidence from the run:
- Python: `3.11.18` (GitHub-hosted runner).
- `python -m pytest -q tests/test_project_pipeline_e2e.py`: **3 passed in 0.61s**.
- `python -m pytest -q`: **322 passed, 6 skipped, 112 subtests passed in 11.30s**.
- `python -m compileall -q pipeline_contracts tests examples`: completed successfully.
- Workflow job conclusion: `success`.

The raw command and summary excerpt is archived at [ci-run-46256125179-success.log](artifacts/ci-run-46256125179-success.log).

No test command has been executed in the GitHub editing environment. Do not mark tests passed based on the earlier SHA.

**Required focused command on the exact code HEAD:**

```powershell
python -m pytest -q tests/scientific_planning/test_project_model_flow.py
```

Record the following here after execution:
- exact `git rev-parse HEAD`;
- Python / pytest versions and relevant environment;
- exact command;
- full stdout/stderr or saved log link;
- process exit code;
- per-test summary;
- any failure with the first causal traceback (do not mask dependency or environment errors).

## 5. Final acceptance

Hosted full-suite and compile validation pass on the exact code HEAD. The invalid-owner negative paths are covered by the added synthetic tests. PR #30 remains Draft/open and is not merged.
