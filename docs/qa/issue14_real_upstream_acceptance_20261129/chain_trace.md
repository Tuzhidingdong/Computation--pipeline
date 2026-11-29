# Issue #14 — Three-stage chain trace (Issue #11 definition)

Read-only local investigation. Workspace root: `<WORKSPACE>\outputs\audit_real_upstream_20261129`.
No production code/checkout modified; no CP2K / HPC / Slurm invoked; no network or cookies. Paths are absolute. Line numbers refer to the exact HEADs below (verified with `git rev-parse HEAD`).

Status legend: **IMPLEMENTED_IN_PR** = code exists in the PR checkout; **INTEGRATED** = callable entrypoints connect the stages in code; **TESTED** = locally executed with evidence (fixture type stated explicitly); **BLOCKED** = cannot reach real acceptance for the reason given. Mock/synthetic runs are NEVER counted as real integration.

## 0. Verified HEADs

| Checkout | Full SHA (verified) | Short |
|---|---|---|
| `checkouts\pr3` | `58d3b06be63b7d9fd778ae39522908e0df6391a4` | 58d3b06 |
| `checkouts\pr5` | `23e664acaae01ee55f77e252bfa6eb838bd35db1` | 23e664a |
| `checkouts\pr6` | `54a8a942773fbbb31421181ae23b04e11e6a3f2f` | 54a8a94 |
| `checkouts\pr7` | `79d421b2d0d2290f9f37848cd04d3858e6e2ce67` | 79d421b |
| `checkouts\pr8` | `bd441d6a13e000480a5a56589ca4dea9efa07fb0` | bd441d6 |
| `checkouts\pr10` | `097dedba00f3f6c562ca8df57ca06ff639a3794f` | 097dedb |
| `checkouts\agentb` | `19e86b85a81da9dab0f8e065effdbb5e01a40a21` | 19e86b8 |
| `repos\chem-scitoolkit` | `dc1290a6c58aa9291b1b5d28503ac9a95ffbc4ba` | dc1290a6 (PR #1) |
| `repos\data_analysis` | `489ac0da2999e002add50d8181d8cb92274c7d05` | 489ac0d (PR #11) |

---

## 1. Stage 1 — Real DOCX -> Manifest compilation

| Fact | Exact code reference | Actual call entrypoint | Status |
|---|---|---|---|
| DOCX binary reader, preserves order/style/list/table coordinates | `checkouts\agentb\pipeline_contracts\plan_compiler\docx_reader.py:62-100` (`read_frozen_docx`), validation at `:65-71`, table cells at `:88-99` | called by `compile_docx` | IMPLEMENTED_IN_PR (PR #3 base; unchanged in agentb) |
| Evidence record retains source location + original text + stable ID | `checkouts\agentb\pipeline_contracts\plan_compiler\manifest.py:129-137` (`_evidence`, `docx-block-NNNNNN`, `source`, `text`); claim creation `:403-424`; table-row multi-cell evidence `:439-469` | `build_project_manifest` (`:593-894`) | IMPLEMENTED_IN_PR |
| Conflict detection / fail-closed status | `manifest.py:196-267` (`detect_conflicts`); `manifest.py:891-893` (`BLOCKED` if `blocks_execution`, else `NEEDS_REVIEW`) | `compile_docx` / `resolve-v41-planning` | INTEGRATED |
| Source SHA/size/parser recorded | `checkouts\agentb\pipeline_contracts\plan_compiler\compiler.py:26-48`, specifically `:33` (read bytes), `:42-47` (`source_document`) | `compile_docx` | IMPLEMENTED_IN_PR |
| **No auto-conversion** DOCX -> CalculationPlan/ModelSpec | `compiler.py:48` returns `CompilationResult(manifest, None, ...)`; `compiler.py:82-100` `compile_confirmed_manifest()` requires an external complete `calculation_plan_data` plus approved Artifact ID/SHA (`:96-99`) | `compile-calculation-plan` CLI | BLOCKED by design (external plan required) |
| CORR-specific opt-in adapter | `checkouts\agentb\projects\corr_dft_v4_1\plan_compiler.py:268` calls `compile_docx(...)` with callbacks; `checkouts\agentb\projects\corr_dft_v4_1\docx_adapter.py:12` imports `ExtractedBlock`; generic manifest `manifest.py` has no project-ID switch | `compile_v41_docx` | INTEGRATED |
| CLI entrypoints | `checkouts\pr3\pipeline_contracts\cli.py:69-78` (`compile-docx`, `compile-v41-docx`), `:93` (`resolve-v41-planning`); `checkouts\agentb\pipeline_contracts\cli.py:283-290`, `:299-312` | real CLI commands | TESTED (real DOCX, see below) |
| Newer branch real-input entrypoint (`agentb` only) | `checkouts\agentb\pipeline_contracts\cli.py:37-47` + `:180-193` (`project start-resolved`); `checkouts\agentb\pipeline_contracts\project_pipeline.py:374-729` (`start_from_resolved_manifest`); lineage at `:593-656` | real CLI/API | TESTED (7 synthetic tests pass) + real-input run executed locally by parent acceptance |

**Real DOCX verification evidence (local, produced by the parent acceptance session, not by PR tests):**
- `reports\stage1\manifest.json`: `source_document.file_name = CORR_DFT_Computational_Plan_v4.1_Frozen.docx`, `size_bytes = 330696`, `sha256 = eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6`, `evidence` = 160 blocks, `claims` = 205, `compilation_status = BLOCKED`.
- The DOCX SHA was independently re-computed locally from `<WORKSPACE>\hyy\CORR_DFT_Computational_Plan_v4.1_Frozen.docx` (and the two copies under `...\real_docx_data_analysis_acceptance_20261128\...`) and matches exactly.
- Blocking diagnostics: `WP1_ORIENTATION_SCOPE_UNRESOLVED` and `WP1_FRAGMENT_SPIN_COUNT_MISMATCH` (6 detailed vs 4 summary spin candidates). `resolve-v41-planning` (`per_catalyst` + `retain_all_six`) produced `reports\stage1\manifest_resolved.json` with `compilation_status = NEEDS_REVIEW`, no blockers.
- `project start-resolved` on real inputs created Project Run `project-cbc1ecdc733642ec` (`reports\stage1_real_run\`), `source_lineage_sha256 = 976ec3bf5f1947fb1c1658bec0b2cfd4b2c698b22d02556aea13e09ecd7f4834`. It only transitions `DOCX_INGEST`/`PLAN_COMPILE`/`EVIDENCE_REVIEW`; no model approval or CalculationPlan.
- Caveat: PR-owned `STATUS.md:197` explicitly states no full binary-DOCX acceptance was claimed by the PRs; the real acceptance above came from the separate local audit run, not from PR CI.

**Stage 1 verdict: IMPLEMENTED_IN_PR + INTEGRATED; TESTED with the real binary locally; downstream still NEEDS_REVIEW/BLOCKED.**

---

## 2. Stage 2 — Manifest -> ModelSpec -> Builder creates a REAL structure file and registers Artifact

| Fact | Exact code reference | Status |
|---|---|---|
| Manifest does **not** auto-convert to ModelSpec; caller must supply `model_specs` | `checkouts\agentb\pipeline_contracts\project_pipeline.py:809-852`; required non-empty list at `:818-820`; evidence IDs must be confirmed Manifest evidence at `:821-830` | INTEGRATED, BLOCKED on real inputs |
| ModelSpec requires complete explicit atom graph/bonds/transforms (no inference) | `checkouts\agentb\projects\corr_dft_v4_1\model_plugin\spec.py:20-92` (required keys `:24`, finite 3D positions `:43-52`, bond/distance ranges `:53-70`, counts `:71-74`, transforms/random seed `:78-81`) | IMPLEMENTED_IN_PR (PR #3/#5) |
| **CREATES a real structure file** (ASE extxyz) from explicit graph, writes topology/metadata + SHA | `checkouts\agentb\projects\corr_dft_v4_1\model_plugin\builder.py:51-64` (`_ase_writer`, `ase.io.write(...format="extxyz")`), `:71-149` (`build_candidates`), file at `:126-130`, topology/metadata `:131-146`, SHA `:147-148` | IMPLEMENTED_IN_PR; real creation BLOCKED (no approved inputs) |
| **READS an existing structure** (distinct from creation) | `checkouts\agentb\pipeline_contracts\model_plugins\structure\adapters.py:95-108` (`load_structure_model`, SHA-pinned source via ASE); creation routes: `:171-218` `build_supercell`, `:457-533` RDKit conformer (writes extxyz at `:508-510`), `adapters.py:24-81` routes | IMPLEMENTED_IN_PR; distinction explicit in code |
| Validation / topology / constraint checks | `checkouts\agentb\projects\corr_dft_v4_1\model_plugin\validation.py:16-174`: ASE readback `:21-29`, composition/formula `:39-44`, topology mapping `:46-74`, charge/electron parity `:79-99`, overlaps `:101-109`, bond/donor ranges `:111-154`, read-back determinism `:156-162`, SHA `:164-173` | IMPLEMENTED_IN_PR |
| Artifact registration with SHA verification (before and after resolver) | `checkouts\agentb\projects\corr_dft_v4_1\model_plugin\artifacts.py:16-41` (`_register_file`), `:55-87` (`register_candidate_package`; requires PASS + matching structure SHA at `:61-65`) | INTEGRATED (calls real Data_analysis `register_derived_artifact`) |
| Review -> approval callable chain | `checkouts\agentb\projects\corr_dft_v4_1\model_plugin\pipeline.py:15-104` (`generate_validate_review`; validator `:58-59`, registration `:66-70`, review `:87-100`, AWAITING_APPROVAL `:101-104`), `:107-125` (`approve_candidate`); `review.py:8,39`; `approval.py:11-36,53-72` | INTEGRATED; TESTED with synthetic fixtures only |
| Planning-core real structure-plugin path (newer branches PR #6/#8/agentb) | `checkouts\agentb\pipeline_contracts\scientific_planning\planning_orchestrator.py:688-771`: plugin invoke `:701`, derived Artifact registration + SHA verification `:737-754`, read back via `load_structure_model` `:755-761`, blocks without Data_analysis API `:767-771`; `plugin_registry.py:29-34,57-81` | IMPLEMENTED_IN_PR; real plugin run FAILED locally (Packmol 18.169 `PACKING_FAILED`) |

**Stage 2 blockers:** no confirmed/approved model for the real project — real run `project-1020e2056fa24f06` has `PLAN_COMPILE = BLOCKED` and every downstream stage `PENDING`; no `.extxyz` structure files in the workspace; no `model_approval_records` rows; no explicit Cu-20/SnCu-20 atom-graph ModelSpec bundle; local Packmol plugin produced `PACKING_FAILED`, so PR #6 and PR #7 real-structure tests fail. The passing `test_project_pipeline_e2e.py` (3 passed) uses synthetic DOCX and a test-only Data_analysis fake — NOT real integration.

**Stage 2 verdict: interfaces INTEGRATED and IMPLEMENTED_IN_PR; real structure creation + Artifact chain BLOCKED.**

---

## 3. Stage 3 — Approved structure Artifact -> chem-scitoolkit Builder -> CP2K input on disk

| Fact | Exact code reference | Status |
|---|---|---|
| Real Workflow Adapter exists, real mode, no Mock fallback | `checkouts\agentb\pipeline_contracts\real_workflow.py:77-183` (`RealCP2KWorkflowAdapter`, `execution_mode="real"` at `:80`), `:915-926` (`build_real_workflow_adapter` returns `UnavailableWorkflowAdapter`, never Mock) | IMPLEMENTED_IN_PR |
| Preflight requires basis + potential and cp2klint | `real_workflow.py:185-261`, specifically `:138-158` (basis/potential must exist, same dir, basenames match plan method), `:194-207` (builder callable + validator/validate functions + cp2klint) | BLOCKED locally (no q14 files; cp2klint not installed) |
| Approved/structure Artifact enters real adapter with ID + SHA continuously | `real_workflow.py:263-271` (`resolve_plan_input`), `:273-334` (`_register_structure`), `:336-352` (`_artifact_from_task_input`, SHA mismatch rejected), `:580-597` (`structure_artifact_id/sha256` + `cp2k_input_artifact_id/sha256` + `registered_input_artifacts`) | INTEGRATED in the real adapter; not reached from approved-model chain |
| chem-scitoolkit builder actually called | `checkouts\agentb\pipeline_contracts\real_adapters.py:791-800` (`_load_components` imports `my_sci_toolkit.simulation.cp2k.builder.CP2KInputBuilder`), `:867-877` (`builder_cls(**builder_options).build_finite_system(**arguments)`); mock Artifacts refused at `:806-807` | IMPLEMENTED_IN_PR (chem PR #1), INTEGRATED |
| Input file persisted on disk and registered as Artifact | `real_workflow.py:456-466` (`CSTTaskRequest`), `:467-472` (input text), `:494-498` (`_atomic_new_file` writes `input.inp` to Data_analysis `data/derived`), `:500-516` (`register_derived_artifact`, `format_id="cp2k_input"`, provenance names builder), `:517-519` (SHA re-verification), `:521-532` (cp2klint QC) | INTEGRATED; BLOCKED locally (no approved structure/plan) |
| Builder itself returns **text**, not a file | `repos\chem-scitoolkit\my_sci_toolkit\simulation\cp2k\builder.py:86-110` (class + constructor), `:224-253` (`build_finite_system(...)-> str`) — persistence is the pipeline's job (`real_workflow.py:498`) | IMPLEMENTED_IN_PR; 27 chem tests passed locally (synthetic) |
| HPC submission stays behind the HPC adapter boundary | `real_workflow.py:15-18,164-179` (BeiLong/UCAS adapters), `:552-579` (job script rendering), `:681-698` (stage_inputs + submit), `:645+` execute | INTEGRATED; no Slurm/CP2K executed in this audit |
| **Approved model Artifact does NOT enter a real Workflow Adapter in the integrated project chain** | `checkouts\agentb\pipeline_contracts\project_pipeline.py:1259-1264` (`resume_mock` docstring: "production execution is not exposed here"), `:1430` (`WorkflowController(self.store, MockCP2KWorkflowAdapter())`), `:1455-1459` (`_RegisteredMockAdapter(MockCP2KWorkflowAdapter(), ...)`), `:1460-1462` (`execution_mode: "mock"`); no `build_real_workflow_adapter` reference anywhere in `project_pipeline.py` | BLOCKED (mock-only by design) |
| Real adapter is reachable only from the standalone CLI with a pre-existing plan | `checkouts\agentb\pipeline_contracts\cli.py:320-351` (`plan/validate/preflight/run`, `plan_file` required; `:343` selects Mock if `--mock`, else `build_real_workflow_adapter`), `:353-375` (`status/resume/report`) | INTEGRATED; not connected to `project start*` chain |

**Stage 3 blockers:** no approved structure Artifact ID/SHA; no complete CalculationPlan (`compiler.py:82-100` requires both); missing Sn-q14 pseudopotential and matching DZVP-MOLOPT-SR-GTH-q14 basis (`checkouts\pr10\TASK_PLAN_v1.0.0.md:179,378`); no `runtime.local.json`/HPC backend configuration in workspace; no real `.inp` on disk; no cp2klint run. Relationship to PR #1: chem-scitoolkit `dc1290a6` supplies the real `build_finite_system` implementation that `RealCSTAdapter` calls; this is upstream reuse, not an end-to-end real run. The `MockCP2KWorkflowAdapter` path in `workflow.py:273` copies approved bytes and labels outputs `not_scientific_result` (`project_pipeline.py:96-199`) and must not be reported as real integration.

**Stage 3 verdict: builder IMPLEMENTED_IN_PR; real adapter INTEGRATED (standalone CLI only); approved-artifact -> real-adapter linkage BLOCKED; local acceptance BLOCKED.**

---

## 4. Cross-stage summary

| Stage | IMPLEMENTED_IN_PR | INTEGRATED | TESTED | BLOCKED |
|---|---|---|---|---|
| 1 DOCX -> Manifest | yes (PR #3, all checkouts) | yes (`compile-v41-docx`, `resolve-v41-planning`, agentb `start-resolved`) | yes, real DOCX SHA `eaa40442...` -> `reports\stage1\manifest.json`; real-input Project Run `project-cbc1ecdc733642ec` | real run remains `NEEDS_REVIEW`; two WP1 diagnostics resolved only by owner decision |
| 2 Manifest -> ModelSpec -> real structure + Artifact | yes (PR #3/#5/#6/#7) | yes (`generate_models`, model_plugin pipeline, planning plugins) | synthetic/fake E2E only (3 passed); PR #6/#7 real plugin tests fail on Packmol 18.169 | no approved model, no real `.extxyz`, no approval record, no explicit topology bundle |
| 3 Approved Artifact -> CST builder -> `.inp` | yes (chem PR #1 `dc1290a6`; `real_workflow.py`) | yes only from standalone `cli.py run/preflight` with a plan file | chem unit tests synthetic; no real `.inp`, no cp2klint/CP2K run | no approved Artifact/CalculationPlan, missing Sn-q14 basis/potential, Mock-only project chain |

## 5. Explicitly unresolved / not claimed

- No real Cu-20 / SnCu-20 explicit atom-graph ModelSpec bundle was found; no real approved structure Artifact or `model_approval_records` row exists.
- No real CalculationPlan for v4.1 q11/q14 exists, so no real CP2K input file was generated and no cp2klint/CP2K/HPC action was performed.
- PR #10 (`097dedb`) has **no** `project start-resolved`; only agentb (`19e86b8`) has it (`cli.py:37-47,180-193`; `project_pipeline.py:374-729`). PR #10's `tests\integration\test_data_analysis_pr11_artifact_chain.py:55-160` is a synthetic literature/PDF Artifact test (real Data_analysis API, but not the CP2K chain) and currently fails at a negative-assertion regex; it does not prove Stage 2/3.
- Whether the missing Sn-q14 basis/potential files can be sourced locally remains unresolved (`reports\stage1_real_run\` contains no such data files).
- All PR checkouts remained clean after the parent acceptance runs; this trace itself wrote only this file.

## 6. Code reference index (>=10 concrete file:line references)

1. `checkouts\agentb\pipeline_contracts\plan_compiler\docx_reader.py:62` — `read_frozen_docx` real DOCX parser entrypoint.
2. `checkouts\agentb\pipeline_contracts\plan_compiler\manifest.py:129` — `_evidence` preserves source location/evidence ID/text.
3. `checkouts\agentb\pipeline_contracts\plan_compiler\manifest.py:593` — `build_project_manifest`; `:891-893` BLOCKED/NEEDS_REVIEW.
4. `checkouts\agentb\pipeline_contracts\plan_compiler\compiler.py:26-48` — `compile_docx`; source SHA at `:42-47`; no plan at `:48`.
5. `checkouts\agentb\pipeline_contracts\plan_compiler\compiler.py:82-100` — `compile_confirmed_manifest` external-plan + approved Artifact requirement.
6. `checkouts\agentb\projects\corr_dft_v4_1\plan_compiler.py:268` — `compile_v41_docx` opt-in adapter call.
7. `checkouts\pr3\pipeline_contracts\cli.py:76-78,93` — real compile/resolve CLI entrypoints.
8. `checkouts\agentb\pipeline_contracts\cli.py:37-47,180-193` — `project start-resolved` (agentb only).
9. `checkouts\agentb\pipeline_contracts\project_pipeline.py:374-729` — `start_from_resolved_manifest` real-input entry.
10. `checkouts\agentb\projects\corr_dft_v4_1\model_plugin\spec.py:20-92` — explicit ModelSpec contract.
11. `checkouts\agentb\projects\corr_dft_v4_1\model_plugin\builder.py:51-64,126-148` — real extxyz creation + SHA.
12. `checkouts\agentb\projects\corr_dft_v4_1\model_plugin\validation.py:16-174` — topology/constraint/validation checks.
13. `checkouts\agentb\projects\corr_dft_v4_1\model_plugin\artifacts.py:16-41,55-87` — Artifact registration + SHA verification.
14. `checkouts\agentb\projects\corr_dft_v4_1\model_plugin\pipeline.py:15-125` — generate/validate/review/approve chain.
15. `checkouts\agentb\pipeline_contracts\project_pipeline.py:809-852` — `generate_models` requires external `model_specs`.
16. `checkouts\agentb\pipeline_contracts\model_plugins\structure\adapters.py:95-108` — READ existing structure (not create).
17. `checkouts\agentb\pipeline_contracts\scientific_planning\planning_orchestrator.py:688-771` — real structure plugin -> Artifact registration.
18. `checkouts\agentb\pipeline_contracts\real_workflow.py:77-183` — `RealCP2KWorkflowAdapter`.
19. `checkouts\agentb\pipeline_contracts\real_workflow.py:456-519` — builder call, `.inp` persistence, input Artifact registration + SHA.
20. `checkouts\agentb\pipeline_contracts\real_workflow.py:580-597` — continuous structure/input Artifact ID and SHA payload.
21. `checkouts\agentb\pipeline_contracts\real_workflow.py:915-926` — no Mock fallback in real adapter factory.
22. `checkouts\agentb\pipeline_contracts\real_adapters.py:791-800,867-877` — chem-scitoolkit `CP2KInputBuilder.build_finite_system` call.
23. `repos\chem-scitoolkit\my_sci_toolkit\simulation\cp2k\builder.py:86-110,224-253` — upstream builder returns input text.
24. `checkouts\agentb\pipeline_contracts\project_pipeline.py:1259-1264,1430,1455-1462` — project chain uses Mock adapter only.
25. `checkouts\agentb\pipeline_contracts\cli.py:320-351` — standalone real/Mock adapter selection.
26. `checkouts\pr10\TASK_PLAN_v1.0.0.md:179,378` — Cu-q11 / Sn-q14 basis/potential requirement (missing locally).

