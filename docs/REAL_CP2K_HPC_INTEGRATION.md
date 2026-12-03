# Real CP2K → Native HPC Backend → Data_analysis integration

## Current integration state

The Pipeline-side adapter now calls a configured native local command for the selected backend through the versioned [Native HPC Callable Contract](NATIVE_HPC_CALLABLE_CONTRACT_V1.md).

UCAS has a real native CLI in [UCAS_hpc Draft PR #2](https://github.com/Tuzhidingdong/UCAS_hpc/pull/2), and Pipeline can translate its published v1.0 capabilities request. However, that CLI explicitly blocks `prepare`, `submit`, and `collect`, does not expose `validate_input`, and its current preflight expects a Slurm script that Pipeline must not generate. The CLI is therefore a safe read-only first slice, not a calculation-capable backend. BeiLong's callable entrypoint/schema is still pending in [BeiLong_HPC issue #4](https://github.com/Tuzhidingdong/BeiLong_HPC/issues/4).

This branch does **not** claim live BeiLong/UCAS end-to-end calculation connectivity. Keep both backends disabled for calculation execution until their complete native lifecycle is published and accepted. Do not guess a command, invoke OpenCode/Agent as a production intermediary, or fall back to Pipeline-owned SSH/Slurm code.

## Ownership and execution flow

The production flow is:

`Computation--pipeline → selected backend's native local CLI/API → existing backend workflow → HPC`

Pipeline owns Project/Workflow/Task state, local package identity and SHA verification, structured invocation, normalized response mapping, and Data_analysis Artifact registration. The selected backend owns all cluster operations and implementation details: authentication, SSH/SCP, host aliases, remote paths, account/QoS, resource policy, script generation, scheduler lifecycle, job records, reconciliation and output collection.

The real calculation path remains:
1. Resolve the source structure through Data_analysis and verify registered bytes.
2. Build the CP2K input with the existing chem-scitoolkit workflow, then locally validate it.
3. Register the derived CP2K input through Data_analysis with its source structure as parent.
4. Construct an immutable backend package from the registered input, basis/potential dependencies, selected resource-profile ID and requested output roles. Pipeline hashes the local bytes and excludes machine-local paths from the package digest.
5. Call backend `capabilities` and read-only `preflight`; backend must advertise all required operations. Current UCAS returns missing capabilities and therefore blocks here, before any stage or submission.
6. Call backend `prepare`; it validates/stages through its own workflow and returns an opaque preparation reference. This operation cannot submit.
7. Call `submit` only after an explicit backend-issued authorization reference is present and bound to the exact package digest and calculation operation.
8. Persist only the idempotency key, backend identity/revision, package digest and opaque backend Job reference. Query/reconcile the same reference; never blindly resubmit an uncertain submission.
9. Backend `collect` returns declared completed output references and SHA-256. Pipeline verifies the local output bytes, registers them with Data_analysis, then invokes the existing CST CP2K output validator.
10. GEO_OPT advances to ENERGY only after backend application completion, output integrity, CST normal termination/SCF convergence/geometry-optimization confirmation and registration of the optimized-structure Artifact. Data_analysis remains responsible for its Analysis Run and Evidence Package.

No Pipeline SSH/SCP client, Slurm script renderer, `sbatch`/`squeue`/`sacct` polling loop, remote work-directory ledger or backend Job Record mutator is retained.

## USER_SUPPLIED input validation

The original user package and its authorization remain immutable. Before execution:
- Pipeline runs the local chem-scitoolkit CP2K parser/linter.
- The selected backend must expose a read-only `validate_input` callable operation to check exact deck/dependencies with its own CP2K executable/version and `--check` workflow, then clean its temporary workspace. UCAS PR #2 does not yet expose this operation, so USER_SUPPLIED target validation currently blocks there.
- The response must bind the expected CP2K version, executable path/SHA, and a passing `cp2k_check_status`.
- The later `submit` call uses the backend-issued authorization reference bound to the exact package digest and operation.

Pipeline does not create a remote directory, copy a script, invoke a Skill helper or perform the remote CP2K `--check` itself.

## Local runtime configuration

For UCAS v1 capability/status checks, set `protocol` to `ucas_hpc_cli_v1`. The command array points to the installed native CLI (do not copy or reconstruct its SSH/Slurm implementation). Known-job status also requires `job_record_project_root` and `connection_alias`, which are local-only backend workspace settings; do not put them in plans or public artifacts. These read-only operations do not make UCAS calculation submission available.

The repository contains `.pipeline/runtime.local.example.json`. Copy it to the Data_analysis project root:

~~~powershell
$ProjectRoot = "D:\path\to\your\Data_analysis_project"
New-Item -ItemType Directory -Force -Path (Join-Path $ProjectRoot ".pipeline") | Out-Null
Copy-Item ".pipeline\runtime.local.example.json" (Join-Path $ProjectRoot ".pipeline\runtime.local.json")
notepad (Join-Path $ProjectRoot ".pipeline\runtime.local.json")
~~~

The local-only config contains:
- the active local project root and existing Data_analysis/chem-scitoolkit source roots;
- local basis and potential file paths;
- one explicit argv array and timeout for each backend;
- backend-owned resource-profile IDs.

Example shape (the command arrays are deliberately empty until the backend's real callable is published):

~~~json
{
  "hpc_backends": {
    "beilong": {"enabled": false, "command": [], "timeout_seconds": 120},
    "ucas": {"enabled": false, "command": [], "timeout_seconds": 120}
  },
  "resource_profiles": {
    "beilong-cpu": {"backend_id": "beilong"},
    "ucas-cpu": {"backend_id": "ucas"}
  }
}
~~~

Keep `.pipeline/runtime.local.json` git-ignored. Do not put credentials, SSH configs, host aliases, account/QoS, remote paths, Slurm templates, or private cluster directories in Git or in the public plan. Only add the exact command after it is documented and tested in the corresponding backend repository.

## States and safety

The callable envelope is versioned as `pipeline-hpc-call/1.0.0`. Operations are `capabilities`, `preflight`, `prepare`, `validate_input`, `submit`, `status`, `reconcile` and `collect`.

- `preflight`, `prepare`, `validate_input`, `status`, `reconcile` and `collect` are non-submitting operations.
- A lost/malformed submit receipt becomes `SUBMISSION_UNKNOWN`. Resume calls `reconcile` with the same idempotency key; it never repeats `submit` blindly.
- Backend `COMPLETED` is not by itself a Pipeline success. Output hashes and CST application checks still apply.
- Missing CLI, capability, schema, digest or authorization fails closed; there is no automatic Mock or old SSH/Slurm fallback.

The code and CI in this branch use synthetic callable responses only. No live HPC connection or calculation has been executed here. CI success will validate the invocation contract and control flow, not local installations, credentials, cluster availability or scientific results.

The authorized GEO_OPT and M2 `SUBMISSION_UNKNOWN` records in Pipeline issue #225 remain untouched. This work must not resubmit or otherwise mutate those jobs.
