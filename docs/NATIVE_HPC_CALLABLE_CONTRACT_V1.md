# Native HPC Callable Contract v1.0.0
## External backend CI baselines (checked 2026-12-03)

| Backend | Draft PR | Latest CI-passed baseline | Workflow evidence | Current PR head at check |
|---|---:|---|---|---|
| BeiLong_HPC | [#5](https://github.com/Tuzhidingdong/BeiLong_HPC/pull/5) | `dbd8b12a51c8fce0ac610c179e39df05d3c132e0` | Run `47022467081` completed successfully | `8afc05954c1661e8d2169d910966e454ce2537ac`; newer run `47023033541` was queued |
| UCAS_hpc | [#2](https://github.com/Tuzhidingdong/UCAS_hpc/pull/2) | `a824b4e03d8d4b62b3c2a10529107a9f50e0366d` | Run `47015110584` completed successfully | Same as latest CI-passed baseline |

The earlier supplied BeiLong baseline `813d486e7ec406d456dcb03f79ae01a680f02969` also passed run `47020697334`, but it was superseded by the later green baseline shown above. The current PR #5 head is `8afc05954c1661e8d2169d910966e454ce2537ac`; do not infer that head is green until its queued run completes.


**Status:** Pipeline's generic adapter now includes native translators for UCAS CLI v1.0 and BeiLong CLI v1.0.0. UCAS [Draft PR #2](https://github.com/Tuzhidingdong/UCAS_hpc/pull/2) remains a read-only first slice: its `prepare`, `submit` and `collect` are blocked and it does not expose `validate_input`. BeiLong [Draft PR #5](https://github.com/Tuzhidingdong/BeiLong_HPC/pull/5) publishes `scripts/bscc_a_interface.py` and the `pipeline-hpc-call/1.0.0` envelope; it supports `capabilities`, `preflight`, `prepare`, `submit`, `status`, `reconcile` and `collect`, but not `validate_input`. Its `submit` additionally requires a local interactive digest confirmation, while its collected output reference is not yet a local file URI that this Pipeline adapter can resolve. Both calculation backends therefore remain disabled. This document is not evidence of a live cluster connection.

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

## Backend-native protocols

The Pipeline client translates each backend's own published process contract; it does not force both backends to ship the same CLI schema.

### UCAS

The current UCAS native interface is documented in [UCAS_hpc PR #2](https://github.com/Tuzhidingdong/UCAS_hpc/pull/2) at HEAD `a824b4e03d8d4b62b3c2a10529107a9f50e0366d` (CI run `47015110584` passed). Its invocation is:

```powershell
python <installed-UCAS-Skill>\\scripts\\ucas_hpc_cli.py --request <private-json-file>
```

Its request uses `contract_version: "1.0"`, `backend_id: "ucas_hpc"`, `operation`, `invocation_ref`, and `pipeline.{task_ref,run_ref}`; its response uses `interface_version`, `workflow_revision`, and `backend_job_ref`. Configure `protocol: "ucas_hpc_cli_v1"` in the local-only Pipeline runtime profile. The Pipeline translator currently probes the real `capabilities` operation and supports the safe known-job `status` / `reconcile` request mapping. UCAS status additionally requires a local-only `job_record_project_root` and connection alias.

The current UCAS `preflight` expects a complete supplied Slurm script, which Pipeline must not generate. `prepare`, `submit`, and `collect` are currently advertised as unsupported; invocation-only reconciliation remains `SUBMISSION_UNKNOWN`; and no `validate_input` capability is published. Consequently Pipeline's real calculation preflight returns `BACKEND_CAPABILITY_MISSING` and no calculation can enter prepare/submit. UCAS must own script construction and complete the missing safe lifecycle before the backend is usable for new calculations.

### BeiLong

The exact native contract is now published in [BeiLong_HPC Draft PR #5](https://github.com/Tuzhidingdong/BeiLong_HPC/pull/5), branch `feat/direct-callable-interface-issue-4`. Its latest CI-passed baseline is `dbd8b12a51c8fce0ac610c179e39df05d3c132e0` (run `47022467081` passed); the earlier supplied baseline `813d486e7ec406d456dcb03f79ae01a680f02969` also passed run `47020697334`. The PR has since advanced to `8afc05954c1661e8d2169d910966e454ce2537ac`, whose newer run `47023033541` was queued when checked on 2026-12-03. Its documented invocation is:

```powershell
python <installed-project>\.agents\skills\bscc-a-hpc-workflow\scripts\bscc_a_interface.py <operation> --request <private-request.json>
```

Configure Pipeline with protocol `beilong_hpc_cli_v1` and an argv array containing the local Python executable and installed script path. Pipeline appends the operation and `--request` arguments with `shell=False`. The backend resolves project root, its resource profile, SSH configuration, remote paths, batch script and job-record store locally; Pipeline sends only the shared immutable package manifest, selected output roles and invocation references. It does not send Slurm directives or connection settings.

BeiLong's capability response uses `capabilities.supported_operations`; its opaque `job_reference` is a typed string such as `beilong-job:…`, which Pipeline normalizes internally and converts back to the string on later calls. The current PR supports `capabilities`, `preflight`, `prepare`, `submit`, `status`, `reconcile` and `collect`, but does **not** advertise `validate_input`. Therefore the required lifecycle gate remains closed.

The current authorization gate requires both a digest-bound authorization object and a local TTY confirmation phrase; the backend advertises `noninteractive_submission: DENIED`. The Pipeline subprocess currently captures stdout/stderr, so this prompt is not yet a supported unattended/interactive approval handoff. In addition, BeiLong returns collected output URIs with an opaque `beilong-output:` scheme and omits a local path; the Pipeline collector deliberately accepts only a local path or `file://` URI so it can re-hash real bytes before Data_analysis registration. These are explicit integration blockers, not reasons to weaken authorization or integrity checks.

Keep BeiLong disabled until it exposes `validate_input`, an approval flow usable by the Pipeline caller, and an output reference the local caller can resolve to bytes. Native Windows acceptance is also pending. Pipeline does not invoke OpenCode or reproduce the BeiLong workflow.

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
    "beilong": {"enabled": false, "protocol": "beilong_hpc_cli_v1", "command": [], "timeout_seconds": 120},
    "ucas": {"enabled": false, "protocol": "ucas_hpc_cli_v1", "command": [], "timeout_seconds": 120, "job_record_project_root": "", "connection_alias": "hpc"}
  },
  "resource_profiles": {
    "beilong-cpu": {"backend_id": "beilong"},
    "ucas-cpu": {"backend_id": "ucas"}
  }
}
```

Keep both backends disabled until each native backend can execute the full required lifecycle. For UCAS, the published protocol supports only the safe first slice and does not meet `validate_input`/`prepare`/submit/collect requirements. For BeiLong, configure only the exact documented `beilong_hpc_cli_v1` command after local installation; PR #5 currently lacks `validate_input`, has a noninteractive-submit denial, and does not yet return a locally resolvable output URI. Do not enable either calculation backend or substitute an OpenCode/Agent or SSH command.

## Acceptance boundary

CI uses synthetic callable fixtures only. Acceptance must prove no shell concatenation, no SSH/SCP/Slurm helpers in Pipeline, identity/digest/auth validation, idempotent recovery, unknown-submit reconciliation and output SHA validation. A CI pass is not evidence of backend CLI availability, credentials, cluster access or a real CP2K calculation. The existing authorized GEO_OPT and M2 `SUBMISSION_UNKNOWN` in Pipeline issue #225 must not be retried or modified by this integration work.
