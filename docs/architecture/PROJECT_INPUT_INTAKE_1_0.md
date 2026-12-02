# Project Input Intake 1.0

## Purpose

The ProjectInputIntake service creates or resumes a normal Project Run when a caller has an original structure file, optionally accompanied by already-authored calculation inputs. It is an intake boundary, not a calculation launcher.

The public entrypoints are:

- intake_structure(...): structure-only source intake.
- intake_structure_with_inputs(...): structure plus one or more existing CP2K input decks.
- resume(project_run_id, ...): re-read a completed receipt only after checking retained custody and Artifact bytes.

The caller supplies the Project ID and the existing Data_analysis API/project workspace. The service uses the existing WorkflowStore and ProjectLifecycle ledger. It does not add a second Project or Artifact database.

## Structure-only path

1. Hash and size the original structure bytes.
2. Create or resume one Project Run with an incomplete, provenance-bound input manifest.
3. Call the existing Structure user-supplied importer and validator. If the caller omits target_id, the service creates an opaque intake-scope token derived from the source SHA-256. This is not a geometry, model-family or scientific identity.
4. Register through the existing StructureDataAnalysisArtifactRegistrar and verify the four-field DataAnalysisArtifact ObjectRef by reading its registry record and resolved file independently.
5. Store only parsed technical facts exposed by the structure validator. Scientific validity remains NOT_ASSESSED; Owner approval remains NOT_REQUESTED.
6. Submit the registered structure to the existing source-neutral ModelRecipe Planner with model origin SUPPLIED. No Builder is called. The Planner result is persisted as the current next-step frontier.

The intake does not infer a scientific goal, model type, role, geometry identity, charge, spin, method, resources or approval.

## Structure plus existing inputs

The initial package adapter intentionally supports the existing USER_SUPPLIED CP2K .inp package contract. It reuses the existing Structure importer and canonical Data_analysis registrar, UserSuppliedPackage immutable package custody and per-deck dependency resolver, the registered CP2K CalculationInput backend parser and validator, and the neutral CalculationInput record.

The package resolver preserves exact bytes and records a separate include / coordinate / BASIS / POTENTIAL dependency manifest for each deck. An unresolved or ambiguous dependency remains unresolved; candidate files are not selected automatically. Each deck receives its own case ID and CalculationInput ID, all scoped to the same Project Run and structure target. The service does not merge decks or choose one on the caller's behalf.

A deck's technical status is independent from scientific approval and execution readiness. When no CP2K runtime observation or linter is provided, the corresponding technical checks remain BLOCKED; the service does not report an unverified deck as passed. No CalculationPlan is synthesized from incomplete input and no execution target is assumed.

## Resumption and idempotency

The intake identity binds Project ID, mode, target scope, source inventory, selected structure/deck paths and the declared importer identity. The source folder supplied to the multi-file entrypoint should contain only the material intended for that intake; its regular files are fingerprinted without copying unrelated data into the package.

An exact repeat locates the same Project Run. A completed receipt is returned only after independently re-verifying its manifest SHA, original structure custody, Data_analysis Artifact records and stored bytes. A matching unfinished run is resumed. Changed bytes or a changed scope produce a distinct intake identity. Conflicting duplicate manifests, packages or Artifact records fail closed.

The declared imported_by value is provenance text, not cryptographic identity authentication.

## Receipt and gates

Each completed run stores:

- manifest.json: the incomplete scientific manifest plus source, StructureArtifact, exact ObjectRef, technical facts and any per-deck inputs;
- planning_input.json: a source-neutral planning envelope with the original structure Artifact as the SUPPLIED source;
- model_recipe_planner_result.json: the existing Planner's evidence and implementation frontier;
- source_intake_receipt.json: stable Project/Run/target identity, source SHA/size, Artifact references, validation states, per-case CalculationInputs and next-step status.

The receipt always declares builder_invocations=0, execution_authorized=false, scientifically_approved=false, workflow_created=false, and hpc_submission_attempted=false.

The Planner result reports missing scientific input and software capability blockers separately. This intake does not generate clarification questions itself; optional Project Profile and Next-Step policy integrations remain owned by their respective workstreams and can be connected after their public contracts stabilize.

## API sketch

~~~python
from pipeline_contracts.integrations.data_analysis import build_data_analysis_integration
from pipeline_contracts.project_input_intake import ProjectInputIntake

integration = build_data_analysis_integration(
    project_root=run_root,
    run_root=run_root,
    source_root=data_analysis_checkout,
    data_analysis_project_root=data_analysis_project,
)

with ProjectInputIntake(state_db, output_root) as intake:
    receipt = intake.intake_structure(
        structure_path,
        project_id="caller-provided-project-id",
        data_analysis_api=integration["data_analysis_api"],
        data_analysis_project_root=integration["data_analysis_project_root"],
    )
~~~

For an existing package, use intake_structure_with_inputs with a source folder, the relative structure filename, one or more relative .inp paths, a caller-declared imported_by, and an explicit backend/format selection. A caller may supply technical CP2K version/linter information; execution authorization and execution targets are not accepted by this interface.

## Verification

Focused synthetic-contract tests:

~~~text
python -m pytest -q tests/test_project_input_intake.py
python -m compileall -q pipeline_contracts/project_input_intake.py tests/test_project_input_intake.py
~~~

The CI workflow runs the focused tests and dependency regressions on Linux and native Windows (legacy UTF-8 mode disabled). It separately attempts the pinned Data_analysis checkout at 1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11. The workflow uses the optional repository Actions secret DATA_ANALYSIS_ACCESS_TOKEN (read-only access to Tuzhidingdong/Data_analysis); without that secret, the local GITHUB_TOKEN cannot read the private repository and the real-integration test is reported as BLOCKED/NOT_RUN. The synthetic API double is never used to claim real Data_analysis integration.

No calculations, HPC submission, scientific review/approval, Model Freeze or merge are part of this intake.
