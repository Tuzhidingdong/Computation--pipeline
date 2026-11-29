# Development Status — coordination-dft-publication-pipeline

> Audited snapshot: **2026-11-29**. This is a repository/code status, not a production-acceptance statement.
> Audit branch: `audit/pipeline-three-stage-20261129`, based on `main` @ `cf5adb90cd2e1fc24da2d08fcff160d63cf3574a`.
> Governing plan: `TASK_PLAN_v1.0.0.md`. This audit did not modify any existing PR branch.

## Executive conclusion

The three requested stages are **not yet an automatically connected, real-execution pipeline**.

| Stage | Verified implementation | Current connection/status | Acceptance boundary |
|---|---|---|---|
| 1. Frozen Word DOCX → Project Manifest | DOCX paragraph/table reader, generic and CORR v4.1 compilers, evidence IDs/source locations, source SHA-256, diagnostics and profile reconciliation exist in PR #3; ProjectPipeline invokes the compiler in PR #5/#6. | **INTEGRATED** at the DOCX-to-Manifest boundary; **IMPLEMENTED_IN_PR** and **HOSTED_TESTED**. | **LOCAL_ACCEPTANCE_PENDING** for the owner's complete Frozen DOCX binary. PR #3's run_04 regressions reconstruct real extracted blocks from evidence reports; they do not re-run the complete original DOCX binary through the reader. |
| 2. Manifest → create new real structure files → registered/reviewed model | The v4.1 Builder writes new ASE `.extxyz` structures plus topology/metadata; its pipeline validates, registers candidate Artifacts, builds review package and stops for explicit approval. | **INTEGRATED** only when the caller supplies a complete, explicit `model_specs` bundle. **BLOCKED** for automatic Manifest → ModelSpec → structure creation: ProjectPipeline still requires external `model_specs`; no general Manifest-to-complete-ModelSpec generator is present. | Synthetic explicit two-atom E2E is **HOSTED_TESTED**. Real CORR topology/coordinates and local Data_analysis Artifact registration remain **LOCAL_ACCEPTANCE_PENDING**. |
| 3. approved model Artifact → CP2K input Artifact → HPC Skill handoff | PR #1 contains a RealCP2KWorkflowAdapter path that calls the existing CST adapter / CP2K finite-system builder, writes/registers a CP2K input Artifact, and SHA-verifies the resolved input. PR #6/#8 provide planning and CalculationPlan projection contracts. | **IMPLEMENTED_IN_PR**, but **BLOCKED** as a continuation of the current ProjectPipeline: PR #5/#6/#10's ProjectPipeline run path constructs `MockCP2KWorkflowAdapter`, not PR #1's real adapter. There is no verified automatic handoff from the newly approved v4.1 candidate Artifact into the real input builder. | **HOSTED_TESTED** with injected/fake CST, HPC and Data_analysis APIs only. **LOCAL_ACCEPTANCE_PENDING** for real CST/Data_analysis API/input creation. No live HPC or production calculation was performed. |

**Key distinction:** “create structure” means constructing a new coordinate-bearing model file from an explicit chemical graph/specification. `load_structure_model` means reading and canonicalising an already existing structure file. These are different operations and must not be reported as equivalent.

**Execution ownership:** per the current owner instruction in PR #10's 2026-11-29 continuation comment, Pipeline's target responsibility is to generate and validate CP2K input decks, geometry and task manifest. The existing `UCAS_hpc` / `Beilong_HPC` Skills own remote module/version checks, scheduler-script creation, submission and monitoring. PR #1's wider Slurm coordinator is an existing separate/legacy route, not proof that the new approved-structure ProjectPipeline is connected to that target handoff.

## Status vocabulary

- `IMPLEMENTED_IN_PR`: code/API exists on an open PR; it is not implied to be merged.
- `HOSTED_TESTED`: GitHub Actions or committed hosted regression evidence exists. Mock/fake tests stay explicitly Mock/fake.
- `INTEGRATED`: the described components are called in the same code path. It does not imply real-environment acceptance.
- `LOCAL_ACCEPTANCE_PENDING`: owner-side real input, real upstream API, host or cluster acceptance has not been evidenced.
- `BLOCKED`: a required automatic edge or prerequisite is absent, unresolved or deliberately gated.

All PRs below remain **Draft / Open / Unmerged** in the reviewed snapshots. A successful CI run does not convert a Draft PR into a merged or production-ready module.

## Three-stage audit evidence

### Stage 1 — Frozen Word DOCX → Manifest

**Existing implementation (do not reimplement):**

- `pipeline_contracts/plan_compiler/docx_reader.py` — `ExtractedBlock` preserves kind, source location, paragraph style and list metadata (lines 18–28); `read_frozen_docx()` reads the DOCX body, paragraphs and tables in order (lines 62–101).
- `pipeline_contracts/plan_compiler/compiler.py` — `compile_docx()` reads bytes, calls the reader and Manifest builder, and records filename/size/SHA-256/parser in `source_document` (lines 26–48). Compilation intentionally returns `calculation_plan=None`; it is not model creation or CP2K input generation.
- `pipeline_contracts/plan_compiler/manifest.py` — per-block evidence IDs `docx-block-NNNNNN`, original source location, block kind/style/list/text (lines 129–137); conflict diagnostics are blocking rather than silently selecting one value (around lines 257–265); field provenance and evidence are retained in the Manifest (around lines 847–893).
- `projects/corr_dft_v4_1/docx_adapter.py` adds the opt-in CORR v4.1-specific evidence/claim and unresolved-field extraction. It does not infer missing atom-indexed topology.
- PR #5 ProjectPipeline selects `compile_v41_docx` or generic `compile_docx`, then persists the compilation result through `start_from_compilation()` (PR #5 branch, `pipeline_contracts/project_pipeline.py`, lines 230–250).
- PR #4's separate Manifest/Profile evidence reconciler is **not wired into the compiler execution flow**; its own PR body explicitly states that boundary.

**Evidence / limits:**

- PR #3's run_04 report at code/test HEAD `d66570408fb3682bfc36c029bc9c5e645657bcfd` records 39 Profile fields as consistent, 44 needs_review and 21 profile_only, each with evidence references where present. It traces ADDED_MOS=80 to table 6, row 5, column 2 and documents the CHARGE / ASE summary-detail / distinct-output conflict corrections.
- `docs/reports/AGENT_B_RUN04_EVIDENCE_DRIVEN_PR3_FIX_20261128.md`, especially lines 9–21 and 104–139, explicitly says the original Frozen DOCX binary and complete 160-block extraction package were not available to that regression run. The regression constructs source-derived `ExtractedBlock` records from the published evidence snippets/locations. This is useful real-source regression evidence, but **not complete-binary DOCX acceptance**.
- PR #5's E2E-A uses the extracted run_04 evidence-block fixture; E2E-B uses a synthetic DOCX and FakeDataAnalysis API. Its report explicitly disclaims full original DOCX and live Data_analysis acceptance.
- Reported hosted checks: PR #3 Actions #517/#518 — 126 passed, 2 optional upstream tests skipped, compileall passed; PR #5 follow-up Actions #587 — targeted Project Pipeline E2E 3 passed, full pytest 134 passed, 2 skipped, 108 subtests passed, compileall passed.

**Disposition:** reader/compiler/Manifest code is **IMPLEMENTED_IN_PR** and compiler→ProjectPipeline is **INTEGRATED**; the source-derived and synthetic regressions are **HOSTED_TESTED**. Full owner Frozen DOCX binary execution is **LOCAL_ACCEPTANCE_PENDING**.

### Stage 2 — Manifest → create new model structures → validation/Artifact/review/approval

**Existing structure-creation path (do not reimplement):**

- `projects/corr_dft_v4_1/model_plugin/builder.py` — `build_candidates(spec, ...)` requires a full `ModelSpec` and exactly the declared number of explicit candidate transforms (lines 71–80). It writes a new `structure.extxyz`, `topology.json` and `metadata.json`, then hashes the structure (lines 126–149). The ASE writer constructs new `Atoms` and writes extxyz (lines 51–63).
- `projects/corr_dft_v4_1/model_plugin/pipeline.py` — `generate_validate_review(model_specs, ...)` takes the ModelSpec list as an input (lines 15–26), builds candidates (lines 32–45), validates (lines 56–65), registers candidate packages in the supplied Data_analysis API (lines 66–77), creates the review package (lines 87–100) and moves to `AWAITING_APPROVAL` (lines 101–104). `approve_candidate()` checks the pending review and creates the explicit approval record (lines 107–118 onward).
- PR #5 ProjectPipeline checks the Manifest's blocking diagnostics/unresolved definitions, then explicitly requires a non-empty `model_config["model_specs"]` list of complete ModelSpec mappings and validates their evidence IDs against the source/confirmed Manifest evidence (PR #5 branch, `pipeline_contracts/project_pipeline.py`, lines 364–395). PR #6 and current PR #10 code retain this same requirement (PR #10 branch, lines 406–445).

**The key missing edge:**

There is no implemented generic compiler that converts Manifest claims/evidence/profile into all of the ModelSpec information needed by the Builder (atom identities, elements, coordinates, bonds, fragment membership, donor atoms, charge/spin/topology and deterministic candidate transforms). The call chain from an externally supplied complete ModelSpec through file creation, validation, Artifact registration and review is integrated; the preceding Manifest → complete ModelSpec edge is not. PR #5's synthetic two-atom model deliberately supplies the full graph and transforms in the test fixture; it does not demonstrate automatic scientific model construction from the Manifest.

**Do not confuse structure reading with structure creation:**

- PR #6's generic `pipeline_contracts/model_plugins/structure/core.py` and `pipeline_contracts/scientific_planning/plugin_registry.py` expose `load_structure_model` / `run_structure_plugin`. The former reads an existing path+SHA-pinned structure into an ASE-backed mapping; it is not a builder that derives a real geometry from the plan.
- PR #6 also exposes structure-generation routes (molecule conformer, supercell, slab, adsorption candidates, solvent and NEB entry points). These are reusable plug-ins, not proof that the CORR Manifest is automatically converted to the required ModelRecipe/ModelSpec and called from the project model-generation stage.
- PR #7 implements real Packmol initial explicit-solvent packing and ASE IDPP initial-path generation. Its PR body explicitly says it is **not connected to ProjectPipeline or the ModelRecipe schema**. Its state labels remain `PACKED_NOT_EQUILIBRATED` and `INITIAL_PATH_READY_FOR_REVIEW`; neither means equilibrated solvent or converged NEB/transition state.
- PR #6 and PR #7 are sibling PR branches based on the same PR #5 baseline and both change the same seven `pipeline_contracts/model_plugins/structure/` paths (`README.md`, `__init__.py`, `adapters.py`, `core.py`, `neb.py`, `requirements.txt`, `solvent.py`). Their interfaces/patches require an explicit rebase/reconciliation review before either is treated as the integrated canonical implementation; do not merge blindly.

**Evidence / limits:**

- PR #5 E2E-B: synthetic two-atom graph, explicit ModelSpec, ASE validation, FakeDataAnalysis Artifact registration, review preview, explicit approval, Mock GEO_OPT/QC/ENERGY and Mock Analysis Run/Evidence Package. This establishes workflow mechanics only.
- PR #5 E2E-A retains the two WP1 blockers and creates no model candidates.
- PR #7's final documented HEAD `79d421b2d0d2290f9f37848cd04d3858e6e2ce67` reports actual Packmol and ASE IDPP E2E passes; full pytest 154 passed, 2 skipped, 112 subtests, compileall passed. The result labels are preparation/review-only and the plugin is not ProjectPipeline-wired.
- The owner-authorised WP1 values in PR #10 comment `7242359465` are `orientation_scope=per_catalyst` and `isolated_fragment_spin_candidate_count=retain_all_six` with six named candidates. That comment requests a new immutable `start_resolved_manifest` / `project start-resolved` bridge. **The current PR #10 branch code reviewed here does not contain `start_resolved_manifest` or `start-resolved`** (searched `pipeline_contracts/project_pipeline.py` and `pipeline_contracts/cli.py`). Until that bridge is implemented and tested, a resolved Manifest cannot be assumed to seed a new child Project Run through the requested CLI path.

**Disposition:** explicit-ModelSpec creation/review is **IMPLEMENTED_IN_PR**, **INTEGRATED** and **HOSTED_TESTED** with synthetic input. Automatic Manifest→ModelSpec/model construction is **BLOCKED**. Real project geometry/Artifact acceptance remains **LOCAL_ACCEPTANCE_PENDING**. PR #6/#7 structure plug-in file overlap needs reconciliation.

### Stage 3 — approved structure Artifact → CP2K input Artifact → HPC Skill handoff

**Existing code (do not reimplement):**

- PR #8's Agent A planner supplies capability/method/resource/QC contracts with provenance. Its CP2K method contract includes explicit `basis_file_name`, `potential_file_name`, `kind_definitions`, `center_coordinates`, `periodicity` and `poisson_periodicity` fields (latest documented head `0779d89e0dfd3cbcd3e080af7b063422f1875192`, `pipeline_contracts/scientific_planning/engines/method_planner.py`, lines 9–20). Missing required values remain blocked; status ordering is in lines 292–303. PR #8 does not itself write CP2K input files or execute CP2K.
- PR #6 integrates Planning Bundle / MethodPlan / ExecutionPlan / QCPlan into the Planning Core and provides CalculationPlan projection. It verifies independent runtime-version evidence before allowing Real preflight. The complete E2E described by PR #6 is still Mock execution; PR body states Real HPC/CP2K/scheduler acceptance is not complete.
- PR #1's `pipeline_contracts/real_workflow.py` contains a separate `RealCP2KWorkflowAdapter` (class begins around line 77). It resolves an existing structure Artifact or registers an existing structure path through Data_analysis `register_inputs()` and then resolves/verifies it (around lines 309–334). It calls the CST adapter to obtain CP2K input text (around lines 470–490), writes a derived `.inp` file and calls Data_analysis `register_derived_artifact()` with the source structure Artifact ID, `format_id="cp2k_input"` and builder provenance `chem-scitoolkit.CP2KInputBuilder.build_finite_system` (lines 496–519). The returned input Artifact ID/SHA is resolved and checked against file bytes.
- PR #1's `build_real_workflow_adapter()` returns a Real adapter or an explicit `UNAVAILABLE` adapter; it does not silently fall back to Mock (lines 915–926). Its PR body documents UCAS/BeiLong adapter routes and scheduler/job-record handling.
- This PR #1 route accepts an existing structure Artifact/path. It does **not** prove that the v4.1 model plugin's newly generated and owner-approved candidate Artifact is passed into it from the PR #5/#6 ProjectPipeline.

**Current missing connection / changed ownership boundary:**

- Current PR #10 `ProjectPipeline.resume_mock()` explicitly documents “Mock workflow only” (around lines 851–855); it constructs `WorkflowController(self.store, MockCP2KWorkflowAdapter())` (around line 1022) and then wraps the Mock adapter (around lines 1047–1051). The same Mock-only execution model is documented by PR #5/#6. Thus the new ProjectPipeline does not call PR #1's real adapter after candidate approval.
- There is a separate new requirement in PR #10 comment `7242359465`: Pipeline prepares/validates CP2K decks, geometry and task manifest locally; existing `UCAS_hpc` and `Beilong_HPC` Skills own remote CP2K version/module checks and scheduler submission/monitoring. No local Windows CP2K binary, duplicate scheduler, SSH connection or Slurm submission is authorised for that preparation route.
- The PR #1 adapter proves code-level input generation and Artifact custody under injected/fake dependencies. PR #1's own PR description says its 74-test suite (72 passed, 2 optional skipped) uses fake HPC/CST/Data_analysis APIs and has not run live SSH/SCP, cluster preflight, sbatch, CP2K, or a remote Analysis Run.

**Data_analysis cross-repository acceptance:**

- PR #9/10 pin the Data_analysis PR #11 checkout at `489ac0da2999e002add50d8181d8cb92274c7d05`. Hosted CI deliberately skips the real API integration test because it cannot check out that repository; a skip is not a pass.
- PR #9 comment `7240813446` records an actual local integration failure on the earlier Pipeline baseline: Data_analysis source/SI Artifact registration and Evidence Package registration worked, but the Pipeline package-ref return omitted `package_id`, causing a `KeyError` before Dossier registration. PR #10 adds the narrow `package_id` return fix and assertion. There is no post-fix real-API local acceptance result in the reviewed PR #10 evidence; it remains pending.
- PR #10 reports hosted full pytest 275 passed, 3 skipped, 112 subtests and a synthetic vertical-slice artifact. The synthetic artifact manifest explicitly marks real literature, real Data_analysis API, real host Skill executor and real scientific assessment false. The trusted scientific-assessment host executor was not found; no-executor path remains UNASSESSED/abstains.

**Disposition:** Real adapter/input Artifact code is **IMPLEMENTED_IN_PR**; fake/injected contract tests are **HOSTED_TESTED**. Approved candidate Artifact → real input-builder handoff in the current ProjectPipeline is **BLOCKED**. Real Data_analysis/CST input creation is **LOCAL_ACCEPTANCE_PENDING**. HPC Skill execution is a separate downstream owner-controlled step and was not exercised.

## PR inventory and status (reviewed PR #1–#10)

| PR | Scope / relevant result | Reviewed revision/evidence | Status |
|---|---|---|---|
| [#1](https://github.com/Tuzhidingdong/Computation--pipeline/pull/1) | Real CP2K → CST/HPC Skills/Data_analysis adapter and scheduler control path. Separate from current ProjectPipeline Mock route. | Branch `agent-b/pipeline-mock-contracts-20261127`; PR body: 74 tests, 72 passed, 2 optional skipped; fake/injected dependencies only. | IMPLEMENTED_IN_PR; HOSTED_TESTED; LOCAL_ACCEPTANCE_PENDING |
| [#2](https://github.com/Tuzhidingdong/Computation--pipeline/pull/2) | Windows portability fixes to tests only; no production workflow changes. | PR body: 139 passed, 2 optional skipped; compileall passed. | HOSTED_TESTED |
| [#3](https://github.com/Tuzhidingdong/Computation--pipeline/pull/3) | Frozen DOCX compiler, CORR v4.1 adapter, ModelSpec builder/review/approval. | Run_04 report/test HEAD `d66570408fb3682bfc36c029bc9c5e645657bcfd`; Actions #517/#518; source-derived ExtractedBlock tests, not complete DOCX binary. | IMPLEMENTED_IN_PR; HOSTED_TESTED; LOCAL_ACCEPTANCE_PENDING |
| [#4](https://github.com/Tuzhidingdong/Computation--pipeline/pull/4) | Conservative Profile ↔ Manifest evidence reconciliation. | HEAD `c99c25159018254703de96c644a04e2cafe29c1b`; 24 focused tests; run #415 full suite 139 passed, 2 skipped. PR itself says module is not wired into compiler flow. | IMPLEMENTED_IN_PR; HOSTED_TESTED; BLOCKED (not wired) |
| [#5](https://github.com/Tuzhidingdong/Computation--pipeline/pull/5) | Persistent ProjectPipeline / WorkflowStore sequence; explicit ModelSpec to review/approval; Mock CalculationPlan DAG. | Branch `agent-b/pipeline-e2e-orchestration-20261128`; report code HEAD `6e3018a3c9f492e3705aa14a85ddb2c09054a12d`; Actions #587 targeted E2E 3 passed; full pytest 134 passed, 2 skipped, 108 subtests. | INTEGRATED; HOSTED_TESTED; LOCAL_ACCEPTANCE_PENDING |
| [#6](https://github.com/Tuzhidingdong/Computation--pipeline/pull/6) | Scientific Planning Core runtime, Agent A normalization, structure plug-in routes and synthetic Mock closed loop. | Final HEAD `54a8a942773fbbb31421181ae23b04e11e6a3f2f`; push/PR Actions #46115936485/#46115940593; full pytest 211 passed, 2 skipped, 112 subtests. | IMPLEMENTED_IN_PR; HOSTED_TESTED; LOCAL_ACCEPTANCE_PENDING |
| [#7](https://github.com/Tuzhidingdong/Computation--pipeline/pull/7) | Standalone Packmol solvent and ASE IDPP structure plug-ins; no ProjectPipeline/ModelRecipe connection. | Final HEAD `79d421b2d0d2290f9f37848cd04d3858e6e2ce67`; Actions #611; full pytest 154 passed, 2 skipped, 112 subtests; real Packmol/ASE IDPP E2E. | IMPLEMENTED_IN_PR; HOSTED_TESTED; BLOCKED (not wired) |
| [#8](https://github.com/Tuzhidingdong/Computation--pipeline/pull/8) | Capability/method/resource/QC planner APIs; no input deck builder. | Latest documented HEAD `0779d89e0dfd3cbcd3e080af7b063422f1875192`; hosted run #46103002281 on this documented HEAD succeeded; PR body reports full pytest 178 passed, 2 skipped, 108 subtests. | IMPLEMENTED_IN_PR; HOSTED_TESTED |
| [#9](https://github.com/Tuzhidingdong/Computation--pipeline/pull/9) | Scientific Reasoning / literature Dossier and child Run architecture; real API integration skipped in hosted CI. | HEAD `885df9eee2d3233b99de807474bdf190afafd05c`; hosted full pytest 267 passed, 3 skipped, 112 subtests; local pre-fix Data_analysis failure documented in comment #7240813446. | IMPLEMENTED_IN_PR; HOSTED_TESTED (synthetic); LOCAL_ACCEPTANCE_PENDING |
| [#10](https://github.com/Tuzhidingdong/Computation--pipeline/pull/10) | Follow-up fixes + synthetic reasoning vertical slice; no real host executor. Current PR10 branch lacks the newly requested resolved-Manifest start API. | Branch `agent-b/scientific-reasoning-vertical-slice-20261129`; code head tested `ac1484aa1a9c89db363f3a9c8cba97e90acc18d1`, report head `097dedba00f3f6c562ca8df57ca06ff639a3794f`; Actions #46164949211/#46164954362; full pytest 275 passed, 3 skipped, 112 subtests. | IMPLEMENTED_IN_PR; HOSTED_TESTED (synthetic); BLOCKED (resolved Manifest bridge absent); LOCAL_ACCEPTANCE_PENDING |

## Integration hazards and decisions

1. **Do not duplicate** the DOCX reader/compiler, ProjectLifecycle/WorkflowStore, CORR v4.1 Builder/approval flow, Planning Core/Agent A planners, PR #1 Real adapter, or PR #6/#7 generic structure plugins. The missing work is in the edges, not in recreating those modules.
2. PR #6 and #7 have overlapping structure-plugin paths on sibling branches from PR #5's baseline. Require a single reviewed/reconciled interface before treating them as a common merged tree.
3. PR #4 evidence reconciliation is optional/separate and not part of the compiler path today.
4. PR #9/#10 scientific-reasoning vertical E2E is a separate synthetic side-chain; it does not demonstrate structure generation or real CP2K execution.
5. PR #10's requested `start_resolved_manifest` is a new unresolved bridge on the existing branch. It is not present in the code inspected for this audit.
6. No real Frozen DOCX full-binary acceptance, real Data_analysis API post-fix acceptance, real host-assessor invocation, real CORR topology generation, real CP2K input acceptance against the owner toolchain, or live HPC Skill job has been evidenced by the reviewed PRs.

## Current delivery state / next gates

| Gate | State | Evidence required to close |
|---|---|---|
| Full Frozen DOCX binary → Manifest | LOCAL_ACCEPTANCE_PENDING | Run current compiler against the owner's exact Frozen DOCX; retain source SHA, block/evidence index, Manifest and diagnostics; compare expected claims and source positions. |
| WP1 resolved Manifest → immutable child Project Run | BLOCKED | Complete PR #10's requested `start_resolved_manifest` + CLI bridge and fail-closed tests; preserve source/evidence/claims and parent immutability. |
| Manifest → explicit full ModelSpec | BLOCKED | Supply/author a reviewed, source-grounded structure-construction specification; do not derive atoms/bonds/coordinates/donors from formula or incomplete prose. |
| ModelSpec → new structure files → Data_analysis Artifact → approval | HOSTED_TESTED / LOCAL_ACCEPTANCE_PENDING | Run real CORR spec only after full explicit topology is available; use real ASE and owner Data_analysis API; verify output structure/topology hashes, validation and explicit approval record. |
| Approved Artifact → CP2K input file + registered input Artifact | BLOCKED / LOCAL_ACCEPTANCE_PENDING | Add/verify the narrow handoff on the existing input-preparation path; use exact artifact ID+SHA; run actual chem-scitoolkit builder and verify registered bytes. |
| CP2K input → UCAS/BeiLong HPC Skills | Separate downstream handoff | Pass the prepared input Artifact/manifest to the existing Skill and let the Skill own module/version checks, script, submission and monitoring. No work in this audit submits a job. |
| Real Data_analysis API #11 integration | LOCAL_ACCEPTANCE_PENDING | Re-run the pinned Data_analysis checkout after PR #10's `package_id` fix; capture exact Data_analysis SHA, integration output and Artifact/Dossier/child Run references. |
| Scientific reasoning host executor | BLOCKED / LOCAL_ACCEPTANCE_PENDING | Identify an already-approved synchronous host callback and permission/data-egress contract; otherwise preserve UNASSESSED/abstention. Do not fabricate an executor. |

## Safety

- No PR was merged, retargeted or modified by this audit.
- No scientific setting, Frozen DOCX, Profile value, ModelSpec, structure, CalculationPlan or runtime gate was changed.
- No local CP2K, SSH/SCP, HPC, Slurm, publisher/WebVPN or production DFT task was executed.
- This document reports repository implementation and available hosted evidence only; it is not scientific validation or production sign-off.
