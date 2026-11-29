# Issue #34 integration acceptance record

## Branch and provenance

- Draft PR: https://github.com/Tuzhidingdong/Computation--pipeline/pull/37
- Integration branch: `integration/manifest-prepared-input-handoff-20261130`
- Explicit base: `integration/t1-t4-evidence-dossier-20261129`
- Parent DFT profile branch HEAD (PR #33): `ec9b67ec6e521f07eb939fc91ff8d0edbbff95a2`
- Manifest-first T1–T4 integration HEAD (PR #31): `29bb11cbf6ab20f5ca8857ff85f3fdf5d13515b4`
- Prepared-input source HEAD (PR #21): `86cca4a219dd642e2e4c18819b3a4d204eaba4f2`
- Dossier ownership source PR #30 HEAD: `c4cf18089ce9c66f4965ccdd377f934fd07f159b`; the strict ownership/early-validation safeguards were already present in the PR #33 parent and are retained.
- PR #37 initial integration HEAD: `00b0f0731b53c3affd34b52b0fbeb82dd36e4f2b` (will be superseded by follow-up commits on this same branch).

## Integrated changes

- Ported prepared-input schema, validator, immutable registration receipt and report hashes, Project CLI, WorkflowStore handoff persistence, prepared-input Real adapter path and synthetic tests from PR #21.
- Fixed PR #33 resolver scope bug by defining `supported_versions` and `actual_version` from the selected profile before constructing `plan_metadata`.
- Fixed Inventory spin leakage: parent supported-model multiplicity no longer falls back to support-fragment multiplicity. The test now requires `None` where the fixture provides no explicit complete-model spin.
- Restored legacy `plugin_config` ModelSpec compiler/build behavior by keeping the Inventory/Selection early gate only on the default Manifest-first ModelRecipe path.
- Retained existing strict cross-Run Dossier ownership checks and early approval validation before Task 1 side effects.

## Hosted CI

At the time of this initial report, these PR #37 runs had been created and were still in progress:
- Contract tests: https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46325442397
- DFT profile validation: https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46325442412

The previous source-branch failures are not accepted as integrated-branch validation. The PR #37 result and exact final HEAD must be recorded after the runs finish.

## Exact override approval contract

A Project DFT override is accepted only when the approval binds the complete canonical override mapping via `approved_override_set_sha256 = canonical_sha256(project_overrides)`, and the approval carries a retained EvidenceRef or a valid DecisionRecord reference. A DecisionRecord reference or Evidence ID without the exact override-set SHA cannot authorize a changed parameter value. The focused tests now model this contract explicitly; the resolver remains fail-closed.

## Safety and evidence boundary

- No `sbatch`, CP2K calculation, SSH/SCP, real HPC allocation or output retrieval was executed.
- PR #21's local preflight command is designed to report `PREFLIGHT_READY`, `ssh_or_scp_opened=false`, `scheduler_submission=NOT_REQUESTED` and `workflow_run_created=false`.
- The execute command requires explicit `--authorize-submit`; it is not invoked by this integration.
- Hosted tests are synthetic/recording/fake-adapter checks. They do not verify the user's Windows paths, private runtime config, real Data_analysis checkout/API, installed CP2K executable, HPC Skill files or real cluster access. Those remain a separate Windows local acceptance task, followed by a separately authorized HPC execution task.

## Deferred source PR

PR #32 ACAT multi-element ordering is deferred and untouched. Its head is not a direct child of the current integration base and its current hosted tests fail two Task-4 exception/status contract tests. It is optional and must not enter the core branch until that regression is fixed and Pipeline 002's real adapter boundary is audited.

## Remaining gates

- PR #37 Hosted CI must pass on its final head.
- The chem-scitoolkit adapter/interface contract still needs its parallel independent audit.
- Then run the Windows local-only prepared-input preflight using a real Project Run, real Data_analysis artifact resolver and exact dependency files; do not edit source code during that acceptance.
- Only after reviewing that report may the user separately authorize HPC execution.
