# Cu13 ModelRecipe → CP2K input preview handoff

## Files
- `cu13_model_recipe_draft.json`: canonical repository `ModelRecipe` shape (`schema_version=1.0.0`), explicitly `DRAFT`.
- `cu13_cp2k_spin_preflight_profile.json`: v4.1 project settings for three separate isolated-Cu13 spin single-point input previews.
- This handoff does **not** contain an approved `CalculationPlan`, Owner DecisionRecord, Artifact registration, or Freeze.

## Scope
Reuse only the exact 13-Cu unrelaxed non-periodic extxyz created in original Run `project-df70061a019647ea`. The exact path, source Run, Manifest/Inventory/CandidateSet identities, file SHA and original Validator receipt SHA are embedded in both JSON files.

The original candidate selection was only `LOCAL_EXECUTION_BINDING_ONLY`, not an official candidate Selection Artifact. The Validator receipt is bound to the original producer-run bytes only. Do not claim either item is a new consumer-run binding.

The v4.1 Word-derived project plan lists isolated Cu13 spin candidates M=2/4/6. Therefore the requested downstream preview is three independent CP2K `ENERGY` input decks on the same unmodified geometry. No ground state is selected. The charge 0 setting is provisional and must be reviewed before any actual calculation.

## Local Agent task
1. Tester-only. Check out the QA branch and verify file hashes plus official `validate_object(model_recipe, "ModelRecipe")` against the branch's existing Scientific Planning schema.
2. Reuse the existing structure file; do not invoke ASE Builder or rewrite the extxyz.
3. Attempt the existing CP2K input generation/parser/linter path in preview mode. Produce `cu13_M2_energy.inp`, `cu13_M4_energy.inp`, `cu13_M6_energy.inp` only if the installed/pinned Builder can represent all required settings exactly.
4. Do not guess `MAX_SCF` or SCF diagonalization settings. The source plan does not pin them; if the generator requires them, report the exact unmet field and stop that deck rather than inventing a value.
5. If formal input preparation stops because no Owner DecisionRecord, approved Artifact, CalculationPlan readiness or Freeze exists, record that blocker accurately. Do not bypass it by fabricating approvals or registering Artifacts.
6. Run the CP2K input parser/linter, not CP2K itself. No energy calculation, optimization, MACE, xTB, DFT runtime, HPC, SSH/SCP, Slurm, Workflow Run, Data_analysis registration, scientific approval or Freeze.
7. Publish the QA report and any generated input decks on a separate `qa/` evidence branch, with repository, branch, commit SHA, exact commands, input SHA, linter result and links. Do not modify main or any product PR/branch.

## Scientific boundary
This is only an isolated Cu13 spin-input preflight. It is not the completed Cu-20 or SnCu-20 supported catalyst. The support fragments (70/71 atoms), support connectivity and cluster/support placement must be handled separately. The older pasted draft's 25 Å cell conflicts with the later v4.1 `TASK_PLAN_v1.0.0.md`; this preview uses the later 30 Å finite non-periodic cell. The 34 Å comparison in the frozen plan is defined for a representative supported model and is not silently added to this isolated-Cu13 spin preview.
