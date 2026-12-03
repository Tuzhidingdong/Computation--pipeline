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


---

## Phase B canonical DecisionRecord binding repair — final verification

**Implementation/test exact HEAD:** `2b0cbec8275b23f0938cf6c3400c284efe3af38e`  
**Branch:** `integration/t1-t4-evidence-dossier-20261129`  
**PR:** #31 — remains Draft / open / unmerged.  
**Exact-HEAD hosted CI:** [46269790540 — SUCCESS](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46269790540)

### Root cause and corrected data contract

The original projection used the proposal-attached `decision_record` before the ModelRecipe index. The first repair attempt also exposed an important real Planner contract: when more than one model-family candidate remains, Task 2 correctly returns `model_recipe: null` while retaining pending DecisionRecord proposals. Therefore, requiring a Task 2 executable ModelRecipe at that point would break a legitimate `DECISION_REQUIRED` path.

The final implementation preserves that behavior and closes the authority gap:

1. Task 2 now returns its canonical `decision_records` list independently of the proposal display copies.
2. When Task 2 has no executable ModelRecipe because a scientific choice is pending, Task 4 inserts those records into its run-owned ModelRecipe placeholder, marks that non-executable object `DRAFT`, and seals both `decision_records` and `planning_metadata.selection_records` with the ModelRecipe SHA-256.
3. The PlanningBundle seals the resulting ModelRecipe. The Literature Engine requires a verified PlanningBundle and verified ModelRecipe, and checks that Task 2's independent canonical list and ModelRecipe body records are byte-for-byte canonical-JSON equivalent. The redundant `selection_records` index must also exactly mirror the hash-protected `decision_records`.
4. Dossier projection uses only the verified ModelRecipe records. Proposal-attached DecisionRecords and option/source EvidenceRefs are consistency witnesses, never authoritative inputs. The Dossier's question, subject, raw candidate values, canonical DecisionRecord and candidate EvidenceRefs are taken from the verified record.
5. Source EvidenceRefs remain source provenance only. They are not converted into supporting/challenging evidence; status remains pending/unassessed and no winner or recommendation is synthesized.

Canonical checks now reject malformed records, blank/ambiguous or duplicate decision IDs, missing canonical records, duplicate proposal IDs, changed DecisionRecord copies, subject/question mismatches, changed proposal-level source EvidenceRefs, missing/extra/duplicate option candidate IDs, raw-value differences and per-candidate EvidenceRef differences. Candidate IDs are indexed only after duplicate checks; no dictionary overwrite can silently hide ambiguity.

### Changed files and exact blobs at implementation HEAD

| File | Blob SHA | Change |
|---|---|---|
| `pipeline_contracts/scientific_planning/model_recipe_planner.py` | `7e8ab0cb3287134823b36a5f1c0ecc1d456fc6a2` | Expose canonical Task 2 DecisionRecords independently of proposal copies |
| `pipeline_contracts/scientific_planning/planning_orchestrator.py` | `1c742dea2e2730d2f5e15071c35c31d98c187c1c` | Validate IDs/schema/copies and persist canonical records in the sealed Task 4 ModelRecipe |
| `pipeline_contracts/scientific_planning/literature_engine.py` | `09309a1b8e57d2597a3acf9d4d04b7065882fea2` | Resolve the canonical ModelRecipe from the verified PlanningBundle and project only its records |
| `tests/scientific_planning/test_task4b_joint_e2e.py` | `b721e215cf83dd84669465db8b0f40411496143b` | Add 11 production-path negative subcases and update positive/missing-EvidenceRef regressions |
| `.github/workflows/contract-tests.yml` | `8fa3f0f05223263f2a8808a06fcf870b591da285` | Run the two requested regression groups as separate CI steps and retain full pytest/compileall |

### Required commands and exit codes

All commands below were run by hosted GitHub Actions on exact implementation HEAD `2b0cbec8275b23f0938cf6c3400c284efe3af38e`. Each corresponding workflow step completed successfully (process exit code **0**).

| Command | Result | Exit code |
|---|---:|---:|
| `python -m pytest -q tests/scientific_planning/test_task4b_joint_e2e.py` | 6 passed, 11 subtests passed (1.60 s) | 0 |
| `python -m pytest -q tests/scientific_planning/test_model_recipe_planner.py tests/scientific_planning/test_project_model_flow.py` | 39 passed, 1 warning, 14 subtests passed (0.79 s) | 0 |
| `python -m pytest -q` | 376 passed, 3 skipped, 6 warnings, 140 subtests passed (13.64 s) | 0 |
| `python -m compileall -q pipeline_contracts tests examples` | success | 0 |

All other workflow stages also succeeded: Scientific Planning E2E, MAIN/SI SourcePreprocessor regressions, literature acquisition mock E2E, scientific reasoning mock E2E, mock contract tests and Project Pipeline E2E.

### Negative-test side-effect boundary

The 11 negative subcases traverse the production Task 1/Task 2/Task 4 generation path, persist the altered Task 2 copies and, for canonical-record cases, re-seal the altered ModelRecipe/PlanningBundle so the intended canonical-binding validation is reached. Each rejected case asserts that no Dossier is written or persisted, Task 3 Builder is not called, Data_analysis events and Artifact registrations remain empty, and the child-Run / decision-approval / workflow database row counts do not change.

The retained positive production E2E also verifies the pending Dossier projection, source-only evidence semantics, public approval round-trip, child Task 2 conversion and eventual Task 3 Builder path.

### CI skips and unverified live boundaries

The three skips are unchanged environment boundaries, not synthetic replacements:

1. Real Data_analysis PR11 Artifact custody requires the owner-approved checkout `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`; the hosted workflow skips this integration rather than replacing it with a mock.
2. `test_live_cst_finite_builder_without_running_cp2k` requires `CHEM_SCI_TOOLKIT_SOURCE_ROOT`.
3. `test_live_data_analysis_synthetic_force_table_path` requires `DATA_ANALYSIS_SOURCE_ROOT`.

These three live integrations remain **NOT VERIFIED**. No local Windows Agent, live Data_analysis integration, real CORR scientific decision, Cu/Sn structure build, ASE/HPC/CP2K execution, CalculationPlan or WorkflowRun was performed or created by this repair.

### First-attempt failure and correction record

The first commit `31443dcd17a117a0899626da28be528559e5f675` failed its exact-HEAD full suite (373 passed, 3 skipped, 3 failed). The logs showed that the real pending model-family path has `model_recipe: null`; the first attempt had incorrectly assumed an executable Task 2 ModelRecipe already existed. That attempt was not accepted. The implementation was corrected to persist Task 2's canonical record list into the Task 4 SHA-protected ModelRecipe placeholder, and the final exact-HEAD CI above then passed. The intermediate failure is retained here for auditability.

### Disposition and next owner

The requested Phase B canonical-binding repair and hosted verification are complete. **Do not merge PR #31.** Stop here and obtain an independent read-only Agent C review of exact implementation HEAD `2b0cbec8275b23f0938cf6c3400c284efe3af38e`, including the four production/test blobs and the workflow changes. Phase C Manifest-confirmation work and Phase D runtime-schema hardening remain paused until that review is complete.
