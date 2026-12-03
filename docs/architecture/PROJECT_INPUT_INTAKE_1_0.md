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
5. Store only the structure validator's parsed technical facts in the `parsed_facts` projection: atom count, species/composition, positions, cell and PBC where present. Do not project a normalized geometry fingerprint or derive a geometry identity; the original source SHA-256 is the byte-integrity anchor. Scientific validity remains NOT_ASSESSED; Owner approval remains NOT_REQUESTED.
6. Submit the registered structure to the existing source-neutral ModelRecipe Planner with model origin SUPPLIED. No Builder is called. The Planner result is persisted as the current next-step frontier.

The intake does not infer a scientific goal, model type, role, geometry identity, charge, spin, method, resources or approval.

## Structure plus existing inputs

The initial package adapter intentionally supports the existing USER_SUPPLIED CP2K .inp package contract. It reuses the existing Structure importer and canonical Data_analysis registrar, UserSuppliedPackage immutable package custody and per-deck dependency resolver, the registered CP2K CalculationInput backend parser and validator, and the neutral CalculationInput record.

The package resolver preserves exact bytes and records a separate include / coordinate / BASIS / POTENTIAL dependency manifest for each deck. An unresolved or ambiguous dependency remains unresolved; candidate files are not selected automatically. Each deck receives its own case ID and CalculationInput ID, all scoped to the same Project Run and structure target. The service does not merge decks or choose one on the caller's behalf.

A deck's technical status is independent from scientific approval and execution readiness. When no CP2K runtime observation or linter is provided, the corresponding technical checks remain BLOCKED; the service does not report an unverified deck as passed. No CalculationPlan is synthesized from incomplete input and no execution target is assumed.

## Resumption and idempotency

The intake identity binds Project ID, mode, target scope, source inventory, selected structure/deck paths and the declared importer identity. The source folder supplied to the multi-file entrypoint should contain only the material intended for that intake; its regular files are fingerprinted without copying unrelated data into the package.

An exact repeat locates the same Project Run. A completed receipt is returned only after independently re-verifying its manifest SHA, original structure custody, Data_analysis Artifact records and stored bytes. A matching unfinished run is resumed. Changed bytes or a changed scope produce a distinct intake identity. Conflicting duplicate manifests, packages or Artifact records fail closed.

`resume(project_run_id, ..., replan=True)` first verifies the completed receipt, Manifest, planning input, Planner/Profile/policy frontier files, Artifact records and USER_SUPPLIED package. When optional orchestration interfaces are available, it then reevaluates the existing Run's next-step frontier in place. It never creates a second Run or package. If an earlier #267 session exists, it builds a digest-bound replan request, reads active #270/#274 USER_ANSWER records through #279, and hands only validated, same-Run records to the Planner. `replan=False` verifies custody and returns the current receipt without advancing the frontier.

The declared imported_by value is provenance text, not cryptographic identity authentication.

## Receipt and gates

Each completed run stores:

- manifest.json: the incomplete scientific manifest plus source, StructureArtifact, exact ObjectRef, technical facts and any per-deck inputs;
- planning_input.json: a source-neutral planning envelope with the original structure Artifact as the SUPPLIED source;
- model_recipe_planner_result.json: the existing Planner's evidence and implementation frontier;
- project_profile_resolution.json: Profile source/status/digest metadata only (never the raw Profile values);
- next_step_policy_result.json: the optional #284 scoped decision and current/deferred field paths;
- information_gap_result.json: the #267 question/session summary when a current-step policy explicitly permits clarification;
- source_intake_receipt.json: stable Project/Run/target identity, source SHA/size, Artifact references, validation states, per-case CalculationInputs, frontier status, blockers and USER_ANSWER record IDs/status (not answer payloads).

The receipt always declares builder_invocations=0, execution_authorized=false, scientifically_approved=false, workflow_created=false, and hpc_submission_attempted=false.

The Planner result reports missing scientific input and software capability blockers separately. The service consumes the adjacent public contracts only through optional callables; it does not copy or reimplement their storage, question, policy, or Planner code.

- #282 Project Profile: when `project_root` is supplied, the service imports `pipeline_contracts.project_profile_resolution.resolve_project_profile_for_run` unless an explicit `project_profile_resolver` is injected. It verifies the returned FOUND profile's exact Project/Run binding and canonical content digest. MISSING/CONFLICT/INVALID/STALE/UNAVAILABLE are retained as typed status; there is no template/default fallback. The Profile payload itself is not copied into the intake receipt; only its source reference and digest are retained.
- #284 Next-Step policy: the service imports the typed `NextStepExecutionPolicy` and `scope_planner_result_for_information_gap_loop()` from `pipeline_contracts.scientific_planning.next_step_policy`. A Project-owned `workflow_plan_adapter` must return actual #284 `WorkflowPlan` and exact-Run `RunStageState` instances; arbitrary precomputed decision mappings are not accepted. In `NEXT_STEP`, a conservative generic two-stage adapter is supplied (ModelRecipe definition, then Builder-parameter readiness); it does not invent later calculation/analysis stages. `FULL_WORKFLOW` requires a caller-owned complete `workflow_plan_adapter`. The service evaluates the typed decision and calls #267 only when #284's `scope_planner_result_for_information_gap_loop()` returns a `should_evaluate=True` view with a scoped Planner result. The original Planning Input digest and Profile digest are retained, while only current-step Planner gaps are exposed to #267. If the typed #284 module is absent, or a FULL_WORKFLOW adapter is missing, the service reports a typed blocker; it never persists future-stage questions. A gap-free Planner result with no Owner decisions or capability blockers can report `READY_TO_EXECUTE_NEXT_STEP`.
- #267 InformationGapLoop: a caller may inject `information_gap_loop` and the shared `context_store`; otherwise the service imports the public #267 class when the Context Store is supplied. The loop must share this intake's existing WorkflowStore SQLite connection. Clarification evaluation is gated on a FOUND verified Project Profile and a #284-scoped Planner result. Run-scoped source inheritance is disabled by default; callers must explicitly set `allow_run_scoped_sources=True` to opt in.
- #279 USER_ANSWER: on resume, an existing #267 session is read through `build_replan_request`. When it returns READY, the service obtains and validates the public #279 `user_answer_context` via the existing builder/validator callables, and passes the separate typed context to the Planner only if the active Planner accepts that optional argument. Answers remain USER_ANSWER records; they are not converted into Evidence or Owner approvals. If an interface is missing, stale, cross-scoped, or incompatible, the service fails closed and does not promote the answer.

The service does not generate questions by itself or invent defaults. It only coordinates these public interfaces when they are available.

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

with ProjectInputIntake(
    state_db,
    output_root,
    project_root=project_root,                 # required only for #282 profile resolution
    context_store=scientific_context_store,    # optional #270 store
    workflow_plan_adapter=None,                # #284 typed WorkflowPlan/RunStageState; required for FULL_WORKFLOW
    request_mode="NEXT_STEP",                 # or explicit "FULL_WORKFLOW"
) as intake:
    receipt = intake.intake_structure(
        structure_path,
        project_id="caller-provided-project-id",
        data_analysis_api=integration["data_analysis_api"],
        data_analysis_project_root=integration["data_analysis_project_root"],
    )

# On the same Project Run, verify custody and advance the current frontier.
resumed = intake.resume(
    receipt["project_run_id"],
    data_analysis_api=integration["data_analysis_api"],
    data_analysis_project_root=integration["data_analysis_project_root"],
    replan=True,
)
~~~

For an existing package, use intake_structure_with_inputs with a source folder, the relative structure filename, one or more relative .inp paths, a caller-declared imported_by, and an explicit backend/format selection. A caller may supply technical CP2K version/linter information; execution authorization and execution targets are not accepted by this interface.

## Verification

Focused synthetic-contract tests:

~~~text
python -m pytest -q tests/test_project_input_intake.py
python -m pytest -q -k "not modified_calculation_input_blocks_before_user_adapter_preflight and not workflow_executes_three_decks_without_generated_geo_opt_energy_expansion" tests/test_project_input_intake.py tests/test_calculation_input_backend.py tests/test_user_supplied.py tests/model_plugins/structure/test_user_supplied_structure_generic.py tests/model_plugins/structure/test_data_analysis_artifact_bridge.py
python -m compileall -q pipeline_contracts/project_input_intake.py tests/test_project_input_intake.py
~~~

The CI workflow runs the focused tests and dependency regressions on Linux and native Windows (legacy UTF-8 mode disabled). It separately attempts the pinned Data_analysis checkout at 1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11. The workflow uses the optional repository Actions secret DATA_ANALYSIS_ACCESS_TOKEN (read-only access to Tuzhidingdong/Data_analysis); without that secret, the local GITHUB_TOKEN cannot read the private repository and the real-integration test is reported as BLOCKED/NOT_RUN. The synthetic API double is never used to claim real Data_analysis integration.

No calculations, HPC submission, scientific review/approval, Model Freeze or merge are part of this intake.
