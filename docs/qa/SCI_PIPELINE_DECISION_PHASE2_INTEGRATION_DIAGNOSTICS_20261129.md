# SCI-PIPELINE-DECISION Phase 2 — integration diagnostics

**Snapshot:** 2026-11-29  
**PR:** [#31](https://github.com/Tuzhidingdong/Computation--pipeline/pull/31)  
**Integration branch:** `integration/t1-t4-evidence-dossier-20261129`  
**Final PR #31 HEAD recorded here:** `e0dab9cadc5ef2f60b5587253c917b6418d08333`  
**Task 4 fixed base:** `571b8f051d047babdae1b49aa1ad2dc598db2522`  
**Disposition:** Phase A PASS; Stage 0 transplanted; Phase B exact-current-HEAD hosted CI PASS; independent Agent C Phase-B review pending. PR #31 remains Draft/open/unmerged.

## 1. Phase A — source integration and provenance

The independent Phase-A review comment [6102823562](https://github.com/Tuzhidingdong/Computation--pipeline/pull/31#issuecomment-6102823562) returned **PASS WITH FINDINGS; Phase A disposition PASS** for exact commit `2ca08e77e9670830171f05f67f1ce09cdf8e9737`.

The reviewer independently compared every one of the 13 imported production/schema/test blobs against its pinned Task 1/2/3 source commit and the integration target. Result: **13/13 exact blob matches**, no missing source path or provenance mismatch.

Full per-path provenance remains in:
- [Imported source provenance record](https://github.com/Tuzhidingdong/Computation--pipeline/blob/integration/t1-t4-evidence-dossier-20261129/docs/qa/SCI_PIPELINE_DECISION_PHASE2_IMPORTED_PROVENANCE_20261129.md)
- Machine-readable copy in this diagnostics branch: `SCI_PIPELINE_DECISION_PHASE2_PROVENANCE_20261129.json`

Phase-A exact-HEAD hosted CI run [46260182155](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46260182155) passed: **368 passed, 3 skipped, 6 warnings, 115 subtests passed**, followed by successful `python -m compileall -q pipeline_contracts tests examples`. The three skipped gates are live Data_analysis/CST environment requirements and remain **NOT VERIFIED**, not passed.

## 2. Stage 0 — reviewed T4 Run-ownership patch

After PR #30 review [comment 7255507825](https://github.com/Tuzhidingdong/Computation--pipeline/pull/30#issuecomment-7255507825) recorded PASS at PR #30 exact HEAD `c4cf18089ce9c66f4965ccdd377f934fd07f159b`, its exact three-file patch was imported in separate Stage-0 commit:

`feb52f266ea3fa16144fc91708d3eb7e0818bde0`

The three source blobs matched the Stage-0 target blobs exactly:

| Path | PR #30 source blob = Stage-0 blob |
|---|---|
| `pipeline_contracts/project_pipeline.py` | `011be9c0e42e78aadf7ba9a438f74d44b68fef71` |
| `pipeline_contracts/scientific_planning/planning_orchestrator.py` | `e44c23787454a9b411c9c46e5015d9926bd2318a` |
| `tests/scientific_planning/test_project_model_flow.py` | `80ee9c68d9552d0e7c6cf19e1e52a46d84e9f128` |

This was a three-file transplant, not a merge/cherry-pick of PR #30 history. Phase B subsequently made narrowly scoped additive changes in the first two files to carry Task 2's source-only evidence IDs through the existing approval/child-revision contract. The strict Run-ownership guards were retained. Because those two current files differ from the original Stage-0 blobs, the integrated current versions require fresh independent review.

## 3. Phase B — Task 2 to production Literature Decision Dossier

The production bridge is in the existing `ScientificResearchEngine` / Dossier / WorkflowStore / Lifecycle path; it does not introduce a second store, schema family, or approval system.

The Task 2 result is loaded from the same Project Run's Task 4 planner context and immutable flow status. The bridge checks Run identity, persisted duplicate-result/proposal consistency, Manifest and Frozen DOCX SHA lineage, ModelRecipe and PlanningBundle canonical object SHA where declared, and upstream lineage. A missing hash is retained as **NOT_VERIFIED**, not inferred.

For every Task 2 candidate decision, the adapter verifies canonical DecisionRecord ID/subject and pending approval state, exact candidate ID/value, and exact option-to-DecisionRecord EvidenceRefs. It rejects missing or conflicting EvidenceRefs and conflicting reuse of an Evidence ID. Candidate source provenance is kept separate from scientific assessment:

- `source_evidence_ids` / `source_evidence_refs` preserve origin provenance.
- `supporting_evidence_ids=[]` and `challenging_evidence_ids=[]` unless a real assessment supplied them.
- Polarity and assessment remain `UNASSESSED` / `NOT_ASSESSED`.
- Decision remains `PROPOSED/PENDING`; no winning option, ranking, or recommendation is invented.
- Publication reliability, study design, method applicability, direct applicability and independence remain unassessed.
- Frozen DOCX references are not represented as acquired journal full text.

The existing public `approve_scientific_decision()` collects source IDs separately and validates the exact selected Dossier option. The existing Dossier-to-Task2 lifecycle conversion carries the exact stored EvidenceRefs, including per-candidate EvidenceRefs, into the formal `APPROVED_BY_USER` DecisionRecord for the child revision. The source-only references are not relabelled as support/challenge.

Production acceptance is in `tests/scientific_planning/test_task4b_joint_e2e.py`. It exercises real Task 1, Task 2, ProjectPipeline `generate_models()`, ProjectPipeline `research_scientific()`, the real Literature Engine, public explicit approval, child revision, Task 2 approval conversion and Task 3 acceptance. Only the external literature provider and Data_analysis custody boundary are recording fakes. A separate negative case rejects missing/changed Task 2 EvidenceRefs before Dossier/Task3/Artifact side effects; stale approval is rejected before Task 1 as well as before later effects.

## 4. Current Phase-B files and blob identities

The exact blobs at the recorded integration HEAD are:

| Path | Blob SHA |
|---|---|
| `pipeline_contracts/project_pipeline.py` | `0634c1776aa225654b3c814d9b7d36f15cd15802` |
| `pipeline_contracts/scientific_planning/planning_orchestrator.py` | `0121faef328d1756a62024e7409c550654e8ac15` |
| `pipeline_contracts/scientific_planning/literature_engine.py` | `a1eb157526c143014dc01c3c4e701fd2d6469a8d` |
| `tests/scientific_planning/test_task4b_joint_e2e.py` | `35a80e4b5aafa209de0032d35557421fa51eb227` |
| `docs/qa/SCI_PIPELINE_DECISION_PHASE2_IMPORTED_PROVENANCE_20261129.md` | `d19561ba698d34124d03b3596dd07c644813d93a` |
| `docs/qa/SCI_PIPELINE_DECISION_PHASE2_PHASE_B_DOSSIER_BRIDGE_20261129.md` | `3b1eeab32a3f08d689b3285f06bd6ae2ef7e7e57` |

The implementation report in the PR branch records Phase-B design, exact Stage-0 blobs and earlier failed attempts. This diagnostics report supersedes its status statement with the exact HEAD and CI status recorded below.

## 5. Exact-HEAD CI status at report creation

The current recorded integration HEAD is `3cbc9e5b5a6690b8c3b44daa9352f3391f67211f`. Its hosted Actions run is:

[CI run 46263125633](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46263125633) — **completed successfully on this exact HEAD**.

The `contract-tests` job ran the complete full-suite command and compileall. Full pytest: **375 passed, 3 skipped, 6 warnings, 129 subtests passed in 13.87s**. Then `python -m compileall -q pipeline_contracts tests examples` completed successfully. The full 1,005-line/116,124-character raw job log is preserved in [CONTRACT_TESTS_RUN_46263125633_JOB_141347041033.log](ci_logs/CONTRACT_TESTS_RUN_46263125633_JOB_141347041033.log).

This closes the hosted Phase-B exact-HEAD CI gate. The three environment-only live Data_analysis/CST skips remain **NOT VERIFIED** and must not be represented as passes. Earlier Phase-B runs on older heads failed; their findings were repaired and this exact later head is green.

## 6. Explicitly deferred / not claimed

- **Phase C** Manifest claim user-confirmation hardening: deferred pending independent Phase-B review.
- **Phase D** broader Dossier provenance / runtime-schema hardening: deferred pending independent review.
- The Phase-C/D experimental code and tests were removed from the current integration branch before this Phase-B handoff.
- Live Data_analysis and CST gates remain **NOT VERIFIED** where the hosted environment skips them.
- No real CORR structure, scientific option approval, CalculationPlan, CP2K input, HPC/SSH/Slurm job or Windows-local test was created or run.
- Synthetic Task 3 acceptance does not establish the chemistry, topology or geometry of Cu13/Cu-20/SnCu-20.

## 7. Required next gate

1. Confirm the exact-HEAD CI run above completes successfully; preserve the full raw job log or a stable downloadable link and exact test counts.
2. Have independent Agent C review the current Phase-B HEAD, especially source-only EvidenceRef handling in the approval API/child-Run conversion and whether Stage-0 Run-ownership guards remain intact.
3. Only after an explicit Phase-B review PASS should Phase C begin. Keep PR #31 Draft/open/unmerged until separately authorized.


## 8. Phase-B CI completion addendum

- Exact tested PR #31 HEAD: `3cbc9e5b5a6690b8c3b44daa9352f3391f67211f`.
- Workflow run: [46263125633](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46263125633), conclusion `success`.
- Job: `contract-tests`, conclusion `success`.
- Full pytest: `375 passed, 3 skipped, 6 warnings, 129 subtests passed in 13.87s`.
- Compileall: `python -m compileall -q pipeline_contracts tests examples`, success.
- Raw job log: `docs/qa/ci_logs/CONTRACT_TESTS_RUN_46263125633_JOB_141347041033.log`.
- The PR remains Draft/open/unmerged. Independent Agent C Phase-B review is now requested against this exact SHA; Phase C/D are not started.


## 9. Independent Phase-B review handoff

A read-only Agent C review has been requested against the exact CI-tested Phase-B HEAD `3cbc9e5b5a6690b8c3b44daa9352f3391f67211f` in [PR #31 comment 7255968318](https://github.com/Tuzhidingdong/Computation--pipeline/pull/31#issuecomment-7255968318). It specifically covers production Research/Dossier consumption, exact candidate EvidenceRefs, no fabricated assessment, Manifest/DOCX/Task4 SHA lineage, public approval to child Task2 round trip, and re-validation of Stage-0 F1/F2 Run-ownership guards after Phase-B additions.

The Phase-2 report has been posted back on the original Task 4 PR #24 in [comment 7255970495](https://github.com/Tuzhidingdong/Computation--pipeline/pull/24#issuecomment-7255970495). **Execution is stopped after Phase B pending Agent C's verdict.** No Phase C/D changes are authorized or present in the integration snapshot.


## 10. Final PR-head CI and review target update

After the Phase-B code HEAD `3cbc9e5b5a6690b8c3b44daa9352f3391f67211f` passed CI run 46263125633, PR #31 advanced to `e0dab9cadc5ef2f60b5587253c917b6418d08333` with a documentation-only commit updating the Phase-B implementation report. The commit changes only `docs/qa/SCI_PIPELINE_DECISION_PHASE2_PHASE_B_DOSSIER_BRIDGE_20261129.md`; no production or test code changed.

The current exact PR HEAD was then tested by [workflow run 46263362450](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46263362450) and **passed**. Full suite: **375 passed, 3 skipped, 6 warnings, 129 subtests passed in 13.12s**. Compileall `python -m compileall -q pipeline_contracts tests examples` also succeeded. The full 1,005-line/116,120-character job log is preserved in [CONTRACT_TESTS_RUN_46263362450_JOB_141347774709.log](ci_logs/CONTRACT_TESTS_RUN_46263362450_JOB_141347774709.log).

The independent review target was updated to the current PR HEAD in [PR #31 comment 7255973353](https://github.com/Tuzhidingdong/Computation--pipeline/pull/31#issuecomment-7255973353). Agent C's verdict is still pending. No Phase C/D implementation was started.
