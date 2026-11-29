# Prepared CP2K Artifact → Existing Real HPC Executor Acceptance

This integration consumes the exact `cp2k_input` Artifact registered by `project prepare-inputs`. It does not call the CST input Builder and does not register a second CP2K input Artifact.

## Fixed dependencies

- Pipeline integration branch: `feat/prepared-cp2k-input-handoff-20261129`
- Input producer: PR #19 branch `agent-b/manifest-model-real-input-20261129`
- Existing executor: PR #1 branch `agent-b/pipeline-mock-contracts-20261127`
- Data_analysis source: `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`
- chem-scitoolkit source: `fcdb0405b0336a50bab46947039a700505a2a00a`

The integration branch is based on PR #19 HEAD, which already contains the exact PR #1 executor HEAD. It adds only the prepared-input consumer, ProjectPipeline/CLI handoff, tests and this runbook.

## Runtime requirements

Use the same existing Data_analysis project workspace used by candidate approval and CP2K input preparation. The local-only runtime JSON must specify:

- `data_analysis.project_root`: that exact workspace;
- `data_analysis.source_root`: a clean Data_analysis checkout at the fixed PR #11 commit above;
- `chem_scitoolkit.source_root`: the clean CST checkout at its fixed PR #1 commit;
- `input_files.basis` and `input_files.potential`: the exact local files named in the frozen CalculationPlan;
- the existing explicit `ucas` or `beilong` backend and resource profile, with its already configured Skill paths.

Keep `.pipeline/runtime.local.json` private and Git-ignored. Do not put credentials, SSH config contents or access tokens in the run report.

## 1. Produce the input once

Complete model approval and Plan freeze, then run the existing command:

```powershell
python -m pipeline_contracts.cli project prepare-inputs <PROJECT_RUN_ID> --state-db .pipeline\workflow.sqlite --output-root runs --integration-factory pipeline_contracts.integrations.data_analysis:build_data_analysis_integration --data-analysis-source-root ..\Data_analysis_PR11 --chem-scitoolkit-source-root ..\chem-scitoolkit_PR1
```

The resulting `runs/<PROJECT_RUN_ID>/cp2k_input_preparation.json` must contain `PREPARED_AND_REGISTERED`, the input Artifact ID/SHA, the exact parent structure Artifact ID, the Data_analysis registration receipt, and a passing pinned CST parser/linter result. This preparation report is an immutable execution input; do not edit it.

## 2. Windows local acceptance — no SSH/SCP/HPC connection

Run the local-only verification command:

```powershell
python -m pipeline_contracts.cli project preflight-prepared-inputs <PROJECT_RUN_ID> --state-db .pipeline\workflow.sqlite --output-root runs --runtime-config .pipeline\runtime.local.json --integration-factory pipeline_contracts.integrations.data_analysis:build_data_analysis_integration --data-analysis-source-root ..\Data_analysis_PR11
```

This command checks the frozen Plan ID/canonical SHA/file SHA, source and input Artifact IDs/SHA through the pinned Data_analysis official resolver, the immutable registration receipt and parent Artifact relationship, the input format, the pinned parser/linter result, selected backend/profile and the exact basis/pseudopotential bytes (path, basename, size, SHA-256). It must report `PREFLIGHT_READY`, `ssh_or_scp_opened=false`, `scheduler_submission=NOT_REQUESTED`, and `workflow_run_created=false`.

This local-only command does not call HPC `preflight`, `stage_inputs`, `submit` or `sbatch`. It also does not invoke `CP2KInputBuilder.build_finite_system()` or `register_derived_artifact(format_id="cp2k_input")`.

## 3. Explicitly authorized remote execution

Only after reviewing the local acceptance report and explicitly authorizing the selected backend/resource profile, run:

```powershell
python -m pipeline_contracts.cli project execute-prepared-inputs <PROJECT_RUN_ID> --state-db .pipeline\workflow.sqlite --output-root runs --runtime-config .pipeline\runtime.local.json --integration-factory pipeline_contracts.integrations.data_analysis:build_data_analysis_integration --data-analysis-source-root ..\Data_analysis_PR11 --authorize-submit
```

The command revalidates the handoff, then uses the existing RealCP2KWorkflowAdapter/HPC Skill path. The adapter resolves the same input Artifact by ID again, verifies its bytes and dependencies, constructs one HPC staging manifest, invokes one `stage_inputs`, then uses the existing submission-intent/Job-ID/reconciliation path. The UCAS and BeiLong backend configurations remain separate. No automatic backend switch is allowed.

The WorkflowStore persists the handoff before execution. If submission outcome is uncertain, status becomes `SUBMISSION_UNKNOWN`; repeat the same command only to enter the existing reconciliation/resume path. Do not manually resubmit with sbatch.

## 4. Scientific completion gate

A scheduler `COMPLETED` state alone is not scientific success. The existing adapter still requires allocation exit code, verified retrieved-output hashes, CST output validation/QC and Data_analysis output registration. GEO_OPT convergence remains the gate for adding the ENERGY stage.

## 5. Acceptance evidence and boundary

Retain:

- Project Run ID and Workflow Run ID;
- frozen Plan ID, canonical SHA and on-disk file SHA;
- source structure Artifact ID/SHA;
- consumed `cp2k_input` Artifact ID/SHA and registration-receipt SHA;
- dependency paths, basenames, sizes and SHA values;
- backend/resource-profile reference;
- WorkflowStore task events, submission intent, remote workdir and Job ID when authorized;
- workflow report and output Artifact hashes.

Hosted/unit tests use a recording/fake HPC boundary and do not assert a live cluster connection. The Windows local-only check uses the real pinned Data_analysis resolver and actual files, but deliberately opens no SSH/SCP connection. No CP2K executable or Slurm job is run by the development/acceptance tests.
