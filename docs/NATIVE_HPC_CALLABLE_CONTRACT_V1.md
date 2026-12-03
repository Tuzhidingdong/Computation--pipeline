# Native HPC Callable Contract v1.0.0

**Status:** Pipeline-side contract proposal implemented in the `hpc_callable.py`; exact native CLI entrypoints and backend response implementations remain pending in [BeiLong_HPC#4](https://github.com/Tuzhidingdong/BeiLong_HPC/issues/4) and [UCAS_hpc#1](https://github.com/Tuzhidingdong/UCAS_hpc/issues/1). This document is not evidence of a live cluster connection.

## Ownership boundary

The production path is:

`Computation--pipeline → selected backend's configured local CLI → backend's existing workflow → HPC`

Pipeline owns task identity, immutable input/package references, a thin callable invocation, normalized task state and Data_analysis Artifact registration. Each backend remains the authority for its own credentials, SSH/SCP, cluster aliases, paths, account/QoS, Slurm policies and scripts, scheduler lifecycle, job records, reconciliation and collection.

Pipeline must not invoke OpenCode/Agent as a runtime intermediary, nor implement SSH, SCP, `sbatch`, `squeue`, `sacct`, script rendering, backend Job Record mutation or a second scheduler engine.

## Invocation

Each repository publishes its own exact callable command and keeps its executable workflow. Pipeline stores the configured command as an argv array; it never concatenates a shell command.

Proposed invocation shape:

```text
<configured-command argv...> <operation> --request <private-json-file>
```

- `shell=False`; each argv item remains a separate argument.
- Request JSON is written to a temporary local file and removed after invocation.
- One response JSON object is written to stdout; diagnostics are written to stderr.
- Backend-specific executable names, module paths, subcommands, flags and API details must be published by that backend. Pipeline does not guess them.

## Operations

| Operation | Purpose | Scheduler submission allowed? |
|---|---|---:|
| `capabilities` | Return advertised operations and interface version | No |
| `preflight` | Read-only backend readiness and CP2K runtime identity | No |
| `prepare` | Validate immutable package, stage through the backend's own workflow and return opaque preparation reference | No |
| `validate_input` | Backend-owned CP2K version check and `--check` for the exact user-supplied deck/dependencies; clean temporary workspace | No |
| `submit` | Submit the already prepared, explicitly authorized package | Yes |
| `status` | Read status for one opaque backend Job reference | No |
| `reconcile` | Resolve a prior submit using its stable idempotency key; never create a new job | No |
| `collect` | Return only declared completed outputs with checksums and owner-resolvable references | No |

A backend must advertise each supported operation in `capabilities`. Pipeline fails closed for a missing operation or unsupported contract version.

## Request envelope

Contract identifier: `pipeline-hpc-call`; version: `1.0.0`.

```json
{
  "contract_id": "pipeline-hpc-call",
  "contract_version": "1.0.0",
  "backend_id": "ucas",
  "operation": "prepare",
  "invocation_id": "opaque invocation id",
  "idempotency_key": "stable package/task/backend key",
  "pipeline_reference": {
    "project_run_id": "opaque Project Run",
    "workflow_run_id": "opaque Workflow Run",
    "task_id": "opaque Task",
    "stage_id": "opaque Stage"
  },
  "package": {
    "package_id": "opaque immutable package id",
    "package_sha256": "64 lowercase hex",
    "calculation_operation": "cp2k.geo_opt",
    "resource_profile": "backend-owned profile id",
    "inputs": [
      {
        "artifact_id": "Data_analysis Artifact ID",
        "sha256": "64 lowercase hex",
        "format_id": "cp2k_input",
        "role": "primary_input",
        "local_path": "private local source path"
      }
    ],
    "dependencies": [],
    "requested_outputs": ["cp2k_output", "optimized_structure"]
  },
  "authorization": null,
  "prepared_reference": null,
  "backend_job_reference": null
}
```

The `package_sha256` covers stable identity, operation, backend resource-profile identifier, Artifact IDs/digests/formats/roles, dependency references/digests and requested output roles. Machine-local paths are excluded from the digest. Pipeline re-hashes each local input before it is sent to the backend.

For `validate_input`, the package operation is `cp2k.validate_input`; the backend must run its existing CP2K executable/version gate and CP2K `--check` for the exact deck and dependency bytes.

For `submit`, authorization is mandatory and must contain:
- `authorization_ref`: opaque authorization issued by the backend's existing approval flow;
- `package_sha256`: exact digest of the immutable package being submitted;
- `calculation_operation`: exact operation being authorized.

Pipeline does not synthesize a backend credential or turn a boolean confirmation into authorization. Missing, expired, mismatched or rejected authorization blocks submission.

## Response envelope

```json
{
  "contract_id": "pipeline-hpc-call",
  "contract_version": "1.0.0",
  "backend_id": "ucas",
  "operation": "submit",
  "invocation_id": "same invocation id",
  "state": "SUBMITTED",
  "backend_interface_version": "1.0.0",
  "backend_workflow_revision": "opaque revision",
  "package_sha256": "64 lowercase hex",
  "prepared_reference": "opaque backend preparation reference",
  "job_reference": {"opaque_id": "opaque backend Job reference"},
  "outputs": [],
  "diagnostics": []
}
```

Supported lifecycle states:

`READY`, `PREPARED`, `VALIDATED`, `SUBMITTED`, `QUEUED`, `RUNNING`, `SUBMISSION_UNKNOWN`, `COMPLETED`, `FAILED`, `BLOCKED`, `UNAVAILABLE`.

A `validate_input` success uses `VALIDATED` and includes a `validation` object with:
- `cp2k_version` and `cp2k_version_evidence`;
- `cp2k_executable_path` and `cp2k_executable_sha256`;
- `cp2k_check_status` (`passed` only) and `cp2k_check_output`.

A collected output entry contains `artifact_id`, `sha256`, `format_id`, `role` and an owner-resolvable URI/reference. If the local Pipeline process must register the file through Data_analysis, that reference must resolve to a local file without exposing the path outside the local invocation. Output bytes are re-hashed before registration.

`COMPLETED` means the backend reports its scheduler and application completion evidence. Pipeline still verifies the output digest and runs the existing CST output validation before advancing GEO_OPT → ENERGY or marking its own task complete.

## Idempotency and failure handling

- The same `idempotency_key` must return or reconcile the existing preparation/job, never create another job.
- A submit timeout, malformed receipt or lost response is `SUBMISSION_UNKNOWN`; Pipeline persists the invocation/idempotency reference and calls `reconcile`. It never blindly retries `submit`.
- If reconciliation remains uncertain, state stays `SUBMISSION_UNKNOWN` and stops.
- `preflight`, `prepare`, `validate_input`, `status`, `reconcile` and `collect` never submit.
- Unsupported operations, mismatching schema/version/backend/invocation/digest, unavailable command or failed authorization fail closed.
- Pipeline persists backend identity/revision, digest, opaque preparation/job references, normalized state and downstream Artifact references only. It does not copy backend job-ledger internals.

## Local configuration

`.pipeline/runtime.local.json` is local-only and git-ignored. It contains the native command argv, timeout, enable flag and backend-owned resource-profile identifiers only. Do not add SSH configs, credentials, private remote paths, account/QoS or scheduler templates.

```json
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
```

Keep both backends disabled and command arrays empty until each backend issue publishes its tested native CLI and exact argument contract. Do not fill in a guessed OpenCode/Agent or SSH command.

## Acceptance boundary

CI uses synthetic callable fixtures only. Acceptance must prove no shell concatenation, no SSH/SCP/Slurm helpers in Pipeline, identity/digest/auth validation, idempotent recovery, unknown-submit reconciliation and output SHA validation. A CI pass is not evidence of backend CLI availability, credentials, cluster access or a real CP2K calculation. The existing authorized GEO_OPT and M2 `SUBMISSION_UNKNOWN` in Pipeline issue #225 must not be retried or modified by this integration work.
