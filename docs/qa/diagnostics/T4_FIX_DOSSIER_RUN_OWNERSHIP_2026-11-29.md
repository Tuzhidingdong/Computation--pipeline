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

**Status: PENDING for exact code HEAD `b2efe62f658dc46f82274f1c8cb74b7eb8631c93`.**

### First exact-HEAD run and corrective follow-up

GitHub Actions run `46255974211` (run number 869) tested the prior HEAD `3a4d2ffdf927bd350d7f63bbdb9bc006b115d446`. The full test step reported:

```text
2 failed, 320 passed, 6 skipped, 112 subtests passed in 12.56s
Process completed with exit code 1.
```

The two failures and their causes were confirmed from the job log:

1. `DecisionRecordBridgeTests.test_stale_dossier_digest_blocks_conversion`: the legacy negative fixture omitted `project_run_id`, so the new owner check correctly rejected the fixture before its intended stale-digest assertion. The fixture now declares `project_run_id = parent`, preserving the original digest test.
2. `ManifestPlanningAdapterTests.test_missing_task2_returns_implementation_gap_after_persisting_task1_input`: moving the planning-input write too late broke the established Task-2-missing contract. The write is restored immediately after Task 1 schema/identity/SHA validation and before Task 2 adapter lookup. Crucially, attached Lifecycle approvals are validated earlier than Task 1, so invalid cross-Run approvals still cause no planning-file write.

A focused log excerpt is stored at [ci-run-46255974211-failures.log](artifacts/ci-run-46255974211-failures.log).

### Current rerun

The corrected exact HEAD is `b2efe62f658dc46f82274f1c8cb74b7eb8631c93`. GitHub Actions run `46256125179` (run number 870) has started for this commit and is pending final results. The previous failing run is not treated as validation of this corrected HEAD.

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

Pending exact-HEAD test evidence. Do not merge PR #30 until the focused test command has passed on the exact HEAD and the result is appended to this report.
