# SCI-PIPELINE-DECISION Phase B — Task 2 to Literature Decision Dossier

Date: 2026-11-29  
Branch: `integration/t1-t4-evidence-dossier-20261129`  
Final Phase B implementation HEAD: `3cbc9e5b5a6690b8c3b44daa9352f3391f67211f`  
Exact-HEAD hosted CI: [run 46263125633](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46263125633) — **SUCCESS**  
Status: **Phase B implementation and hosted tests pass; independent Agent C review required before Phase C**

## Scope

Phase B connects the real Task 2 ModelRecipe planner result to the existing
`ScientificResearchEngine` and the existing immutable Literature Decision
Dossier / WorkflowStore / Lifecycle approval path. It does not create a second
Dossier store, schema family, approval database, or decision workflow.

The integration reads the Task 2 result via the Task 4 planner context and the
same Project Run's `MODEL_GENERATE` / `manifest_model_flow_status.json`
records. It verifies the Task 2 result Run ID, Manifest SHA, Frozen DOCX SHA,
ModelRecipe canonical object SHA when present, PlanningBundle canonical object
SHA, upstream Manifest / DOCX lineage when present, and equality of the
duplicated Task 2 result / decision-proposal records. Unavailable canonical
hashes remain explicitly `NOT_VERIFIED`; they are not guessed.

## Decision and evidence mapping

For every pending Task 2 proposal, the Dossier projection verifies:

- Decision ID and subject match the canonical Task 2 DecisionRecord.
- The DecisionRecord is `AWAITING_USER_APPROVAL`, has no selected value, and
  explicitly requires user approval.
- Every option ID and raw candidate value exactly matches the canonical
  DecisionRecord candidate.
- Each option's EvidenceRefs exactly match those in the proposal view and pass
  the existing EvidenceRef schema validator.
- Duplicate Evidence IDs cannot refer to conflicting source hashes or locators.

The Dossier retains exact candidate EvidenceRefs and values. Candidate-source
provenance is **not** represented as scientific support or challenge:
`source_evidence_ids` / `source_evidence_refs` carry provenance;
`supporting_evidence_ids` and `challenging_evidence_ids` remain empty;
option polarity and assessment status remain `UNASSESSED` /
`NOT_ASSESSED`; the decision remains `PROPOSED/PENDING`; and no winner,
ranking, or recommendation is selected.

The Dossier evidence matrix stores each exact source EvidenceRef alongside
the Frozen DOCX source SHA and locator. Explicitly unassessed fields include
publication reliability, study design, method applicability, direct
applicability, and independence. A Manifest source reference is not described
as acquired journal full text.

## Approval round trip

The existing public `approve_scientific_decision()` now accepts the
Dossier option's `source_evidence_ids` in addition to any genuinely assessed
support/challenge IDs. The selected option is resolved by its exact Dossier
option ID and raw value. The existing child-Run Lifecycle conversion preserves
the exact stored EvidenceRefs (including each candidate's separate refs) into
the formal Task 2 `APPROVED_BY_USER` DecisionRecord. The source-only IDs are
not relabelled as support/challenge evidence.

The production synthetic E2E in
`tests/scientific_planning/test_task4b_joint_e2e.py` runs real Task 1, Task 2,
ProjectPipeline `generate_models()`, ProjectPipeline `research_scientific()`,
the real Literature Engine, public decision approval, child revision, Task 2
approval conversion, and Task 3 acceptance. Only the external literature
provider and Data_analysis custody boundary are recording fakes. The older
manual Dossier lifecycle helper remains a separate test and is not counted as
production-bridge acceptance.

Negative acceptance covers missing / changed EvidenceRefs and stale option
IDs before Builder, child-Run, or Artifact side effects. The stale attached
Dossier test now asserts rejection before Task 1 as well as before Task 2/T3.

## Reviewed T4 ownership patch and Phase B additive changes

The reviewed T4 Run-ownership patch was imported from PR #30 exact HEAD
`c4cf18089ce9c66f4965ccdd377f934fd07f159b`. The separate Stage 0 commit is
`feb52f266ea3fa16144fc91708d3eb7e0818bde0`. At that commit, the three
imported file blobs matched PR #30 exactly:

| Path | PR #30 reviewed blob | Stage 0 imported blob |
|---|---|---|
| `pipeline_contracts/project_pipeline.py` | `011be9c0e42e78aadf7ba9a438f74d44b68fef71` | same |
| `pipeline_contracts/scientific_planning/planning_orchestrator.py` | `e44c23787454a9b411c9c46e5015d9926bd2318a` | same |
| `tests/scientific_planning/test_project_model_flow.py` | `80ee9c68d9552d0e7c6cf19e1e52a46d84e9f128` | same |

Phase B subsequently added the source-only evidence handoff to the existing
approval API and child-revision conversion. Therefore the current blobs of
`project_pipeline.py` and `planning_orchestrator.py` are additive Phase B
versions, not byte-identical to the original PR #30 blobs. The strict
Run-ownership guards and F1/F2 tests were not intentionally changed. This
material additive change requires a fresh independent Agent C review of the
current integrated files before Phase B is accepted.

Current Phase B blobs at the recorded implementation HEAD:

| Path | Current blob |
|---|---|
| `pipeline_contracts/project_pipeline.py` | `0634c1776aa225654b3c814d9b7d36f15cd15802` |
| `pipeline_contracts/scientific_planning/planning_orchestrator.py` | `0121faef328d1756a62024e7409c550654e8ac15` |
| `pipeline_contracts/scientific_planning/literature_engine.py` | `a1eb157526c143014dc01c3c4e701fd2d6469a8d` |
| `tests/scientific_planning/test_task4b_joint_e2e.py` | `35a80e4b5aafa209de0032d35557421fa51eb227` |
| `tests/scientific_planning/test_project_model_flow.py` | `80ee9c68d9552d0e7c6cf19e1e52a46d84e9f128` |

## Test status and boundaries

Exact-final-HEAD hosted workflow `46263125633` tested
`3cbc9e5b5a6690b8c3b44daa9352f3391f67211f` and completed **SUCCESS**.

The workflow completed every required stage:
- Scientific Planning E2E and generated Planning Bundle export — success
- Original migrated MAIN/SI SourcePreprocessor regressions — success
- Native literature acquisition and Source Package mock E2E — success
- Scientific reasoning and Literature Decision Dossier E2E — success
- Mock contract tests — success
- Project Pipeline E2E regressions — success
- Full `python -m pytest -q` — **375 passed, 3 skipped, 6 warnings, 129 subtests passed in 13.87s**
- `python -m compileall -q pipeline_contracts tests examples` — success

The three skips remain explicit environment-only boundaries:
1. `tests/integration/test_data_analysis_pr11_artifact_chain.py`: real Data_analysis Artifact custody acceptance requires a local clean checkout at `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`; hosted Actions cannot access that checkout. It was skipped, not replaced by Mock.
2. `test_live_cst_finite_builder_without_running_cp2k`: requires an owner-approved `CHEM_SCI_TOOLKIT_SOURCE_ROOT`.
3. `test_live_data_analysis_synthetic_force_table_path`: requires an owner-approved `DATA_ANALYSIS_SOURCE_ROOT`.

All three live integrations therefore remain **NOT VERIFIED**. Six warnings are emitted by synthetic builder/read-back receipt tests; they are warnings, not test failures.

CI artifacts:
- [Scientific Planning synthetic example](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46263125633/artifacts/15310662741)
- [Scientific Reasoning vertical-slice synthetic artifacts](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46263125633/artifacts/15310787503)
- [Literature acquisition / Dossier mock E2E](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46263125633/artifacts/15311320777)
- [Scientific Decision Dossier mock demo](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46263125633/artifacts/15311032113)

No local Windows Agent, HPC, CP2K, real CORR geometry, chemistry approval, CalculationPlan, or WorkflowRun was used or created by this Phase B bridge.

Phase C source-confirmation work and Phase D runtime-schema hardening are
explicitly deferred. Stop after Phase B and obtain independent Agent C review
of the exact final commit before starting Phase C.
