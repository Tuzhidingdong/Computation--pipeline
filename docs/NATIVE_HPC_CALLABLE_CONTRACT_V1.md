# Native HPC Callable Contract v1.0.0
## External backend CI baselines (checked 2026-12-03)

| Backend | Draft PR | Current PR head | Exact-head workflow evidence | Status |
|---|---|---|---|---|
| BeiLong_HPC | [#5](https://github.com/Tuzhidingdong/BeiLong_HPC/pull/5) | `8920acc228e1bc11c059500ba3aced8e35b686fd` | Run [`47026789164`](https://github.com/Tuzhidingdong/BeiLong_HPC/actions/runs/47026789164) queued | Full callable lifecycle is advertised; exact-head CI and native Windows acceptance are pending |
| UCAS_hpc | [#2](https://github.com/Tuzhidingdong/UCAS_hpc/pull/2) | `37bd1c28783408026e8d9a8428c5dfa5a58c4d52` | Run [`47031705705`](https://github.com/Tuzhidingdong/UCAS_hpc/actions/runs/47031705705) passed | Full shared 8-operation callable lifecycle; CI uses mocked transport; native Windows/live-cluster acceptance remains separate |

**Status:** Pipeline's native adapter uses the shared `pipeline-hpc-call/1.0.0` request/response contract for UCAS and retains the historical `ucas_hpc_cli_v1` local-config selector as a compatibility alias. UCAS PR #2 advertises the complete `capabilities`, `preflight`, `validate_input`, `prepare`, `submit`, `status`, `reconcile` and `collect` lifecycle. Its exact-head CI passed 40 unit/contract tests on Python 3.11 and 3.12 with SSH/SCP/Slurm transport mocked; that is not live-cluster or native-Windows acceptance. BeiLong PR #5 also advertises its full callable lifecycle, but its exact-head CI and native Windows acceptance remain separate checks. **Both calculation backends remain disabled** in the example runtime profile and this integration work does not enable either one.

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

UCAS PR #2 now publishes the complete native callable lifecycle at HEAD `37bd1c28783408026e8d9a8428c5dfa5a58c4d52` (exact-head CI run `47031705705` passed). Its CLI accepts the shared Pipeline request envelope:

```powershell
python <installed-UCAS-Skill>\\scripts\\ucas_hpc_cli.py <operation> --request <private-json-file>
```

The request uses `contract_id: "pipeline-hpc-call"`, `contract_version: "1.0.0"`, and `backend_id: "ucas"`; it carries the operation, invocation/idempotency keys, pipeline reference, immutable package, exact authorization reference and opaque lifecycle references. The response is normalized to the same shared contract, including `backend_interface_version`, `backend_workflow_revision`, `prepared_reference`, `job_reference`, and byte-verifiable output descriptors. Configure the existing local selector `protocol: "ucas_hpc_cli_v1"` for compatibility; Pipeline now appends the operation argument and `--request` for this selector too.

UCAS owns local project/profile resolution, CP2K runtime checks, Slurm template rendering, staging, the durable invocation/job-record ledger, one-time authorization consumption, submission, reconciliation and selected-output collection. `preflight` is read-only and resolves the installed backend profile/template; `validate_input` checks exact input/dependency bytes and CP2K `--check` in a temporary workspace; `prepare` stages explicitly declared files without submitting; `submit` requires the backend-issued one-time credential bound to the exact `package_sha256` and calculation operation; `reconcile` never resubmits; and `collect` returns only declared outputs with SHA-256 and a same-workstation `local_path` / `file://` URI. Pipeline independently re-hashes those output bytes before Artifact registration.

The upstream CI run used mocked SSH/SCP/Slurm transport and did not connect to a real cluster. Keep the backend disabled until the installed CLI, private local profile and native Windows workflow have been accepted in the user's environment; published capabilities and CI do not establish local readiness or scientific calculation success.

### BeiLong

The native contract is published in [BeiLong_HPC Draft PR #5](https://github.com/Tuzhidingdong/BeiLong_HPC/pull/5), branch `feat/direct-callable-interface-issue-4`. The current head is `8920acc228e1bc11c059500ba3aced8e35b686fd`; its exact-head workflow run [`47026789164`](https://github.com/Tuzhidingdong/BeiLong_HPC/actions/runs/47026789164) was queued when checked on 2026-12-03. Do not report this head as CI-green until that run completes. The PR remains Draft/open/unmerged, and native Windows acceptance with the installed Skill and private local profile is a separate pending check.

Its documented invocation is:

```powershell
python <installed-project>\.agents\skills\bscc-a-hpc-workflow\scripts\bscc_a_interface.py <operation> --request <private-request.json>
```

Configure Pipeline with protocol `beilong_hpc_cli_v1` and an argv array containing the local Python executable and installed script path. Pipeline appends the operation and `--request` arguments with `shell=False`. The backend resolves project root, its resource profile, SSH configuration, remote paths, batch script and job-record store locally; Pipeline sends only the shared immutable package manifest, selected output roles and invocation references. It does not send Slurm directives or connection settings.

BeiLong's capability response uses `capabilities.supported_operations`; its opaque `job_reference` is a typed string such as `beilong-job:…`, which Pipeline normalizes internally and converts back to the string on later calls. PR #5 now advertises the complete callable operation set, including **`validate_input`**. That operation verifies the exact deck/dependency bytes, stages them into a private disposable workspace, runs the configured CP2K `--version` and `--check -i`, returns a `VALIDATED` receipt containing the CP2K version/executable identity and check result, and cleans the temporary workspace without creating a job record or submitting work.

The submit path is now headless but remains fail-closed: it requires the existing persisted USER_SUPPLIED authorization record and validation report, verifies their digest bindings to the exact package, operation, selected case, deck/dependencies, CP2K executable, backend and resource profile, and rejects missing, stale, tampered or mismatched evidence before remote access/submission. The receipt declares a local actor identity that is **not cryptographically authenticated**; do not describe it as a digital signature or a new authenticated Owner identity. Caller booleans, free-form approval strings and TTY phrases are not authorization substitutes.

For `collect`, PR #5 retains the opaque `beilong-output:` reference and also returns a same-workstation `local_path`, byte size and SHA-256. The backend verifies that the path is a regular non-symlink file and re-hashes it; Pipeline must independently re-hash the file before Data_analysis Artifact registration. This supersedes the earlier description that BeiLong returned no locally resolvable path.

Keep BeiLong disabled pending exact-head CI success and native Windows acceptance with the user's installed Skill/private profile. The callable lifecycle is now advertised, but documentation/CI and synthetic fixtures do not establish that the user's local configuration is installed, that a live backend is reachable, or that a calculation is authorized and ready. Pipeline does not invoke OpenCode or reproduce the BeiLong workflow.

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
  "engine_name": "cp2k",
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

Keep both backends disabled. UCAS now publishes the complete eight-operation callable lifecycle, but its CI is mocked and native Windows/local-profile acceptance remains separate. BeiLong PR #5 also publishes `validate_input`, headless submission gated by verified persisted USER_SUPPLIED authorization evidence, and `collect.local_path` plus SHA-256; its exact-head CI and native Windows acceptance remain separate checks. Configure only each backend's documented local CLI after installation, and do not enable either calculation backend or substitute an OpenCode/Agent or SSH command.

## Acceptance boundary

CI uses synthetic callable fixtures only. Acceptance must prove no shell concatenation, no SSH/SCP/Slurm helpers in Pipeline, identity/digest/auth validation, idempotent recovery, unknown-submit reconciliation and output SHA validation. A CI pass is not evidence of backend CLI availability, credentials, cluster access or a real CP2K calculation. The existing authorized GEO_OPT and M2 `SUBMISSION_UNKNOWN` in Pipeline issue #225 must not be retried or modified by this integration work.


## ORCA / LAMMPS real workflow adapter

build_real_workflow_adapter(..., engine_name="orca"|"lammps") dispatches to RealMultiEngineWorkflowAdapter; CP2K continues to use the existing RealCP2KWorkflowAdapter. The factory cross-checks the explicit engine against the frozen CalculationPlan input backend and every calculation operation. Missing, unknown or conflicting engine declarations return UNAVAILABLE; there is no engine-to-CP2K fallback.

For each ORCA/LAMMPS Workflow task, Pipeline calls get_calculation_input_backend(engine_name).generate_input() and creates a plan/task-scoped generated-input workspace. ORCA produces input.inp. LAMMPS produces in.lammps, structure.data, and every declared potential sidecar. Every generated file gets a local SHA-256 receipt and stable package descriptor. LAMMPS sidecars are dependencies in the same immutable pipeline-hpc-call/1.0.0 package; the backend callable receives their local paths only in the private request file and independently re-hashes them.

The real adapter first checks callable capabilities, then invokes the package-bound preflight and engine-specific validate_input. A missing callable operation, unavailable executable, invalid input, or target LAMMPS package is a fail-closed block before scheduler submission. Only after prepare succeeds can submit be called, and the caller must supply the existing backend-issued owner authorization bound to the exact package SHA-256 and calculation operation. Pipeline never synthesizes an authorization credential. It then uses the same native callable for status and selected collect, independently verifies every collected output SHA-256, and returns an execution result with scientific QC set to NOT_ASSESSED. Scientific acceptance remains a separate gate.

Generated input receipts are retained beside their files so a restarted Workflow can re-open the same frozen-plan package only after re-hashing all files. Existing files are never silently overwritten.

tests/test_multi_engine_real_workflow.py exercises the real Pipeline callable client using an offline mock process runner. It covers ORCA 5.0.1 / 6.1.0, LAMMPS 7 Aug 2019 / 22 Jul 2025, prepare-submit-status-collect, persisted input recovery, owner-authorization blocking, and target LAMMPS MISSING_LAMMPS_PACKAGE rejection before submit. These tests do not claim a live HPC submission or real engine calculation.


Backend-specific ORCA/LAMMPS validation boundary: UCAS exposes engine-specific `validate_input` for ORCA/LAMMPS and Pipeline invokes it before prepare. BeiLong's shared `validate_input` remains CP2K-specific. For ORCA/LAMMPS, BeiLong's native submit verifier instead requires its persisted USER_SUPPLIED validation report with matching engine version/executable identity and owner authorization. Pipeline therefore does not run CP2K validation against an ORCA/LAMMPS deck and does not fabricate or relabel an authorization receipt. Without a matching existing BeiLong report/authorization, the BeiLong native submit gate remains BLOCKED. The offline BeiLong test covers this routing boundary, not an accepted live submission.
