# HPC Adapter Mapping — BeiLong_HPC and UCAS_hpc

**Audit date:** 2026-11-29  
**Scope:** Source-level, read-only interface audit and Pipeline-side adapter mapping.  
**Decision:** Reuse both existing HPC Skills. No upstream Skill changes are proposed.

## 1. Purpose and boundaries

This document maps the seven internal Pipeline operations to the actual operational entry points found in the two private HPC Skill repositories:

- `preflight()`
- `stage_inputs(task_manifest)`
- `submit(task_manifest)`
- `get_status(job_reference)`
- `get_record(job_reference)`
- `retrieve_selected_outputs(job_reference, output_selection)`
- `verify_hashes(manifest)`

These names describe the **Pipeline adapter contract**. Neither HPC Skill exports a Python class with these seven method names. Each Skill instead provides a documented operational workflow, shell helpers, and a local Job Record utility. The Pipeline adapter is responsible for translating the common contract into those existing entry points; it must not turn a documented command sequence into a claim that an upstream callable API exists.

The audit used GitHub source inspection only. No cluster login, SSH/SCP connection, remote preflight, upload, Slurm submission, job monitoring, or result retrieval was performed. The two HPC repositories and their working trees were not modified. Private hostnames, identities, accounts, paths, connection settings, credentials, and other cluster-specific configuration are intentionally excluded.

## 2. Audited source revisions

The default branches and Skill entry points were read at these exact revisions:

| Skill repository | Skill entry point | Default-branch commit | Entry-point blob SHA |
|---|---|---|---|
| `Tuzhidingdong/BeiLong_HPC` (private) | `.agents/skills/bscc-a-hpc-workflow/SKILL.md` | `40ce15a9285e94f4abf1418361387e90e850a899` | `86fd58a21ed041f611ebb47442e66e4d11300cb4` |
| `Tuzhidingdong/UCAS_hpc` (private) | `.agents/skills/hpc-remote-workflow/SKILL.md` | `ebde5c1e76432d7e0d6728da804fb62dc5f84583` | `e6afa4de5a9fc9401ade53fc1edc4935158974d7` |

The revisions match the HPC snapshots recorded in the existing Pipeline capability audit and remediation tracker. The sources below were also inspected; links are pinned to the audited commits:

| Evidence area | BeiLong_HPC | UCAS_hpc |
|---|---|---|
| Operational contract | [SKILL.md](https://github.com/Tuzhidingdong/BeiLong_HPC/blob/40ce15a9285e94f4abf1418361387e90e850a899/.agents/skills/bscc-a-hpc-workflow/SKILL.md) | [SKILL.md](https://github.com/Tuzhidingdong/UCAS_hpc/blob/ebde5c1e76432d7e0d6728da804fb62dc5f84583/.agents/skills/hpc-remote-workflow/SKILL.md) |
| Advanced operations and Job Record usage | [advanced-operations.md](https://github.com/Tuzhidingdong/BeiLong_HPC/blob/40ce15a9285e94f4abf1418361387e90e850a899/.agents/skills/bscc-a-hpc-workflow/references/advanced-operations.md) | [advanced-operations.md](https://github.com/Tuzhidingdong/UCAS_hpc/blob/ebde5c1e76432d7e0d6728da804fb62dc5f84583/.agents/skills/hpc-remote-workflow/references/advanced-operations.md) |
| Scheduler and transfer guidance | [slurm-and-storage.md](https://github.com/Tuzhidingdong/BeiLong_HPC/blob/40ce15a9285e94f4abf1418361387e90e850a899/.agents/skills/bscc-a-hpc-workflow/references/slurm-and-storage.md) | [slurm-and-storage.md](https://github.com/Tuzhidingdong/UCAS_hpc/blob/ebde5c1e76432d7e0d6728da804fb62dc5f84583/.agents/skills/hpc-remote-workflow/references/slurm-and-storage.md) |
| Read-only discovery helper | [bscc_a_probe.sh](https://github.com/Tuzhidingdong/BeiLong_HPC/blob/40ce15a9285e94f4abf1418361387e90e850a899/.agents/skills/bscc-a-hpc-workflow/scripts/bscc_a_probe.sh) | [hpc_probe.sh](https://github.com/Tuzhidingdong/UCAS_hpc/blob/ebde5c1e76432d7e0d6728da804fb62dc5f84583/.agents/skills/hpc-remote-workflow/scripts/hpc_probe.sh) |
| Job Record helper | [bscc_a_job_record.py](https://github.com/Tuzhidingdong/BeiLong_HPC/blob/40ce15a9285e94f4abf1418361387e90e850a899/.agents/skills/bscc-a-hpc-workflow/scripts/bscc_a_job_record.py) | [hpc_job_record.py](https://github.com/Tuzhidingdong/UCAS_hpc/blob/ebde5c1e76432d7e0d6728da804fb62dc5f84583/.agents/skills/hpc-remote-workflow/scripts/hpc_job_record.py) |
| Status / checksum helpers | No separate status or checksum-manifest CLI; documented Slurm and SHA-256 commands are used. | [job_status.sh](https://github.com/Tuzhidingdong/UCAS_hpc/blob/ebde5c1e76432d7e0d6728da804fb62dc5f84583/.agents/skills/hpc-remote-workflow/scripts/job_status.sh); [checksum_manifest.py](https://github.com/Tuzhidingdong/UCAS_hpc/blob/ebde5c1e76432d7e0d6728da804fb62dc5f84583/.agents/skills/hpc-remote-workflow/scripts/checksum_manifest.py) |
| Unit-level record evidence | [test_bscc_a_job_record.py](https://github.com/Tuzhidingdong/BeiLong_HPC/blob/40ce15a9285e94f4abf1418361387e90e850a899/tests/unit/test_bscc_a_job_record.py) | [test_hpc_job_record.py](https://github.com/Tuzhidingdong/UCAS_hpc/blob/ebde5c1e76432d7e0d6728da804fb62dc5f84583/tests/unit/test_hpc_job_record.py) |

## 3. Operation-by-operation mapping

The status column distinguishes an existing Skill entry point from a Pipeline wrapper. “Procedural” means the Skill documents a safe command sequence but does not provide a dedicated callable function or structured response.

| Pipeline operation | BeiLong_HPC source capability | UCAS_hpc source capability | Mapping status |
|---|---|---|---|
| `preflight()` | `scripts/bscc_a_probe.sh`; documented targeted read-only inspection in `SKILL.md` | `scripts/hpc_probe.sh`; documented targeted read-only inspection in `SKILL.md` | Discovery helper exists in both; structured Pipeline result is an adapter responsibility |
| `stage_inputs(task_manifest)` | Explicit input inventory, path-boundary checks, staged-copy normalization, SCP transfer and remote SHA-256 comparison are specified in `SKILL.md` and `references/slurm-and-storage.md` | Explicit input inventory, configured project destination, script normalization, SCP and SHA-256 comparison are specified in `SKILL.md` | Procedural in both; no dedicated generic upload API |
| `submit(task_manifest)` | Documented remote `sbatch` invocation after review of inputs, resources and privacy constraints | Documented remote `sbatch` invocation after review of inputs, resources and software/module setup | Procedural in both; no separate submission helper |
| `get_status(job_reference)` | Targeted `squeue`, `scontrol show job`, and allocation `sacct` queries in `SKILL.md` | `scripts/job_status.sh [JOB_ID]`, plus the same documented Slurm sources | Native helper in UCAS; command sequence in BeiLong; output is text, not a shared JSON schema |
| `get_record(job_reference)` | `bscc_a_job_record.py`: `create`, `update`, `list`, `sync`, `show` | `hpc_job_record.py`: same subcommands and schema version | Existing local ledger in both; Pipeline translates its JSON/text output |
| `retrieve_selected_outputs(job_reference, output_selection)` | Explicit selected-file SCP retrieval, local collision handling and local SHA-256 verification are documented | Explicit selected-file SCP retrieval, local collision handling and local SHA-256 verification are documented | Procedural in both; no dedicated generic retrieval API |
| `verify_hashes(manifest)` | Job Record hashes explicitly named local inputs/results; transfer instructions compare local and remote SHA-256 | Same Job Record hashing; additionally `checksum_manifest.py` emits a local JSON manifest | Partial native helpers; end-to-end local/remote comparison is an adapter/transport responsibility |

### 3.1 Preflight and capability discovery

**BeiLong_HPC**

- Entry point: `scripts/bscc_a_probe.sh`, no positional arguments.
- Behavior: read-only text probe for execution identity/context, Slurm availability and state, filesystem capacity/quota, and module initialization.
- Output: labelled text sections ending in `PROBE_COMPLETE`; no JSON schema or typed capability object.
- Error/unavailable behavior: missing commands and module initialization problems are printed. Several discovery commands are guarded with `|| true`, so the process exit status alone is not a complete capability verdict.
- Normal operation: the Skill instructs users to prefer the smallest targeted read-only query instead of repeating full discovery.

**UCAS_hpc**

- Entry point: `scripts/hpc_probe.sh`, no positional arguments.
- Behavior: read-only text probe for execution context, Slurm/account/partition discovery, storage, module environment, and selected executable availability.
- Output: labelled text; no JSON schema or typed capability object.
- Error/unavailable behavior: missing commands and module initialization issues are reported as text; some individual checks are deliberately non-fatal.
- Status helper `scripts/job_status.sh` is separate from the broad probe and is preferable for routine one-job status checks.

**Pipeline mapping:** Pipeline `preflight()` should return `ready`, a declared capability set, and typed diagnostics. It must derive readiness from explicit local configuration checks and bounded remote read-only checks. It must not parse a printed “probe complete” marker as proof that every optional capability is available. A missing SSH/SCP executable, Skill helper, required scheduler command, configured module or application executable must remain an explicit unavailable/failure diagnostic.

### 3.2 Stage and upload inputs

Neither Skill contains a general callable `stage_inputs()` API. Both define a procedural transfer contract:

1. Resolve the intended local project and exact primary input.
2. Inventory only the files explicitly referenced by that input/task.
3. Validate the configured remote destination and avoid path traversal or unintended reuse.
4. Normalize a staged copy of Linux-executed scripts where required; do not rewrite the user's original files.
5. Create or select a unique job directory and transfer only the declared files with SCP.
6. Compare local and remote SHA-256 before the job is submitted; refuse to proceed on mismatch.
7. Do not silently overwrite existing remote inputs.

The backend-specific boundary must remain intact:

- **BeiLong_HPC:** the Skill imposes a strict approved-workspace boundary, opaque run-directory naming, private directory permissions, and restrictions on scheduler-visible names/log locations. These are mandatory backend invariants, not optional Pipeline defaults.
- **UCAS_hpc:** the Skill uses its own project configuration and remote-directory policy, with explicit input selection and overwrite protection. Do not apply BeiLong-specific path or scheduler-privacy rules as if they were UCAS requirements.

The Pipeline wrapper accepts explicit `local_files` entries (local path plus staged filename) and returns a Pipeline `HpcStageResult` containing the task identity, declared Artifact references and opaque staging reference. That structured result is **Pipeline-owned**; neither Skill emits it. No recursive upload is permitted by the generic adapter.

### 3.3 Submit job

Neither Skill provides a dedicated generic submit script or Python submission function. Both document SSH execution of Slurm `sbatch` against the staged job script.

- Required input: a staged task directory, an explicit batch-script name, and a reviewed resource/script configuration.
- Success evidence: the `sbatch` response must contain a valid Slurm Job ID. The Pipeline creates a `JobReference` containing the Pipeline task ID, backend identifier and raw Job ID.
- Failure/unavailable: command/transport failure or an unparseable response must not be represented as a submitted job. If the response is lost and existence cannot be established by the existing bounded reconciliation path, preserve `SUBMISSION_UNKNOWN` and stop; do not issue another `sbatch` automatically.
- Record lifecycle: after a real Job ID is obtained, create the Skill-owned local Job Record. A failure to create that local record must not cause a second scheduler submission.
- Authorization: these are submission instructions, not permission to submit. A user-authorized task is required before any real job is submitted.

BeiLong-specific scheduler privacy invariants must be applied only by the BeiLong adapter/template. The UCAS adapter must retain the UCAS Skill's own account, path, module and resource configuration rather than borrowing BeiLong settings.

### 3.4 Get job status

**BeiLong_HPC:** use targeted Slurm commands described in `SKILL.md`: `squeue` for live queue state, `scontrol show job` for detailed live metadata, and allocation-level `sacct` for terminal state and exit code. There is no dedicated one-job status script in the audited tree.

**UCAS_hpc:** `scripts/job_status.sh` accepts zero or one argument. With no argument it reports the current user's queue. With one Job ID it queries live queue state, allocation accounting and detailed job information. It rejects invalid Job ID syntax with exit code 2 and reports a missing `squeue` executable with exit code 127; unavailable accounting/detail commands are reported in its text output.

Both Skills treat Slurm as scheduler source of truth. A job disappearing from the live queue is not success. The adapter should normalize raw scheduler states while retaining the original state and exit code. In particular, scheduler `COMPLETED` maps to `awaiting_validation`, not scientific success.

### 3.5 Get and reconcile job record

Both repositories contain a near-parallel local helper:

- BeiLong: `scripts/bscc_a_job_record.py`
- UCAS: `scripts/hpc_job_record.py`

Both expose these CLI subcommands:

| Subcommand | Required / optional input | Observable output and behavior |
|---|---|---|
| `create` | Project root, numeric Job ID, software/module labels, primary input, batch script, remote directory, memory and wall-time values; explicit inputs repeatable; node/task/thread counts are positive integers; purpose is a declared enum | Writes a local JSON Job Record, schema version 1; refuses to overwrite an existing record; hashes the explicitly named regular input/script files |
| `update` | Project root and Job ID; optional scheduler state/exit code, application outcome `yes/no/unknown`, marker/log references, repeated result files and selected resource observations | Updates the existing JSON record, hashes explicitly named regular result files, and recalculates the record status |
| `list` | Project root; optional software filter | Tabular list of local records |
| `show` | Project root and Job ID | One JSON record |
| `sync` | Project root and Job ID; backend connection options differ as noted below | Reads Slurm accounting and updates scheduler fields in the existing record; does not invent application success |

The common schema includes a version, Job ID, timestamps, purpose/software/module labels, primary input and input hashes, batch-script hash, remote reference, requested resources, scheduler state/elapsed/node/exit-code observations, application normal-termination evidence, selected result paths/hashes and notes. Local absolute paths and detailed operational metadata remain in the Skill-owned local store; Pipeline must retain only the references/fields it needs and must not copy that store into its own competing ledger.

**Sync semantics:** both helpers perform an allocation-only accounting query and a separate step-level query for utilization. They record allocation state, elapsed time, node list and exit code, plus the largest observed per-task MaxRSS. Per-task MaxRSS must not be mistaken for aggregate MPI-job memory. If the allocation row has not yet appeared in accounting, sync reports that condition and does not fabricate a state. Sync does not mark application normal termination: the application marker must be checked independently and recorded through `update`.

**Errors:** invalid Job ID/arguments, missing or unreadable local record, unsupported record schema, failed SSH/accounting command, malformed/no allocation row, or local file/hash error remain explicit non-success outcomes. `COMPLETED` with zero exit code but no application confirmation is `AWAITING_APPLICATION_CHECK`; a failed terminal scheduler state is `FAIL`; a record becomes `PASS` only when scheduler completion, zero exit code and application normal-termination evidence all agree.

**Backend difference:** the BeiLong sync CLI accepts explicit SSH configuration and executable options. The UCAS helper relies on the connection configuration already selected for that Skill and does not expose the same SSH-config arguments. Keep this difference in the backend adapter; do not invent a shared upstream CLI.

### 3.6 Selective output retrieval

Neither Skill exposes a standalone generic retrieval function. Both specify explicit-file SCP retrieval:

- Select only the declared outputs/logs requested by the task; do not download a whole job directory.
- Keep large trajectories, restarts and checkpoints remote unless explicitly requested.
- Place retrieved files according to that Skill's documented local destination convention (normally beside the primary local input).
- Compare hashes before replacing or reusing a local basename. Never silently overwrite a differing file; preserve the existing file and use a collision-safe name for the retrieved copy.
- Verify the retrieved file against the remote SHA-256 value before registering it as a Pipeline-visible output.

In the Pipeline adapter, the task manifest's output-role allow-list is authoritative. An undeclared role must be rejected. The adapter may stage downloaded bytes in its own temporary intake area and return Artifact references only after integrity verification. The staging directory and Artifact ID are Pipeline-side implementation details, not upstream Skill contracts.

### 3.7 Checksum and hash verification

**BeiLong_HPC**

- The Job Record helper hashes explicit regular files during create/update using SHA-256 and stores path, size and digest metadata.
- The Skill's transfer instructions require comparing local and remote SHA-256 for each explicitly transferred file.
- There is no separate checksum-manifest CLI in the audited repository. Remote checksum comparison is a documented shell operation within the transfer workflow.

**UCAS_hpc**

- The Job Record helper provides the same explicit-file SHA-256 records.
- `scripts/checksum_manifest.py FILE [FILE ...]` hashes only explicitly named local regular files; it does not traverse directories and does not contact the cluster.
- On success it prints JSON shaped as `{"files":[{"path":"...","size_bytes":0,"sha256":"..."}],"errors":[]}`. Missing, non-regular or unreadable files are listed in `errors` and produce exit code 1.
- Remote SHA-256 is obtained separately through the documented remote checksum command; the local manifest alone is not proof of transfer integrity.

**Pipeline rule:** compare the local digest with the digest computed for the exact remote file after upload, and compare the downloaded file's local digest with the remote digest before accepting a retrieved output. Keep the manifest, selected file identity and mismatch diagnostics. Missing digest, malformed digest, missing file or mismatch is a failed verification, never an implicit pass. The label `verified` must identify which side(s) were actually checked.

## 4. Normalized Pipeline-side input/output contract

The following is the thin translation layer. It does not prescribe a new interface inside either HPC Skill.

| Pipeline operation | Minimal input | Normalized output |
|---|---|---|
| `preflight()` | Selected backend ID and local runtime configuration reference | `HpcPreflight{backend_id, ready, capabilities[], diagnostics[]}` |
| `stage_inputs(task_manifest)` | Pipeline task ID; explicit input ArtifactRefs and local staging-file references; execution payload with approved script/output roles | `HpcStageResult{task_id, staged_inputs[], opaque_staging_reference}`; each staged input retains its known SHA-256 and verification state |
| `submit(task_manifest)` | Successfully staged task manifest and explicit submission authorization | `JobReference{task_id, backend_id, job_id}`; no reference is created without a parsed Job ID |
| `get_status(job_reference)` | Opaque JobReference | `HpcStatus{state, scheduler_state, application_state, hashes_verified, diagnostics[]}` |
| `get_record(job_reference)` | Opaque JobReference | `HpcJobRecord{scheduler_state, application_state, application_exit_code?, completion_evidence?, output_artifacts[]}` plus the Skill record's preserved source metadata |
| `retrieve_selected_outputs(job_reference, selection)` | JobReference and allow-listed output roles | Only selected, SHA-256-verified ArtifactRefs |
| `verify_hashes(manifest)` | Explicit Artifact/output manifest with expected digests | `HashVerification{verified, checked_artifact_ids[], failures[], verification_mode}`; unknown or unchecked files remain unverified |

Contract invariants:

1. Pipeline task IDs and upstream Slurm Job IDs are different identifiers; preserve both.
2. Keep the backend ID on every JobReference and reject a reference passed to the wrong backend.
3. Retain raw scheduler state, exit code, application marker and known hashes alongside normalized state.
4. Scheduler completion, application normal termination and file integrity are independent checks. All required checks must pass before the Pipeline considers an execution task successful.
5. Missing/unknown records and submission ambiguity remain unknown or blocked; do not infer success and do not automatically resubmit.
6. Pipeline may own its orchestration state and staging metadata, but the upstream Skill Job Record remains the authoritative Skill-owned operational record. Do not duplicate the full upstream record store.
7. Do not place credentials, connection configuration, private cluster paths or account data in task manifests, ArtifactRefs, public logs or this repository.

## 5. Backend-specific invariants to preserve

| Concern | BeiLong_HPC | UCAS_hpc |
|---|---|---|
| Connection invocation | Explicit dedicated SSH configuration is required for both SSH and SCP operations by the Skill contract | Uses the Skill's preconfigured connection profile; Job Record sync has no corresponding explicit SSH-config argument |
| Remote workspace policy | Strict approved-workspace containment, opaque job-directory identifiers, restrictive file permissions and privacy rules for scheduler-visible metadata | Destination is determined by the Skill's project configuration and path-safety rules; do not transplant BeiLong's workspace policy |
| Scheduler script policy | Use the Skill's privacy header/template and preserve its generic scheduler naming/logging restrictions | Use the UCAS Skill's scheduler template and resource/account conventions from its local configuration |
| Discovery/status helpers | Broad read-only probe plus targeted direct Slurm commands | Broad read-only probe plus a dedicated one-job status helper |
| Hash manifest | Job Record hashing and documented explicit local/remote checksum comparison | Job Record hashing, a local JSON checksum-manifest helper and separate remote checksum comparison |
| Output retrieval | Explicit SCP file list; retain the Skill's local collision and verification policy | Explicit SCP file list; retain the Skill's local collision and verification policy |

The values behind these policies remain in their respective private repositories and local runtime configuration. This public mapping deliberately records only the type of constraint, not its sensitive values.

## 6. Existing Pipeline implementation and reuse decision

The Pipeline-side method contract is already documented in the existing adapter-contract work, and the open [Draft PR #1](https://github.com/Tuzhidingdong/Computation--pipeline/pull/1) contains the real backend adapter implementation in `pipeline_contracts/hpc_runtime.py`:

- `SkillSlurmBackend.preflight`, `stage_inputs`, `submit`, `get_status`, `get_record`, `retrieve_selected_outputs` and `verify_hashes` implement the normalized surface.
- `BeiLongHPCAdapter` preserves the explicit SSH-configuration and stricter workspace/privacy behavior.
- `UCASHPCAdapter` preserves the Skill's configured connection behavior and its separate preflight rules.
- The adapter calls the existing upstream Job Record scripts; it does not implement a second Slurm ledger.
- The real adapter uses explicit input lists, pre/post-transfer SHA-256 checks, output-role allow-listing, durable submission intent and known-Job-ID reconciliation.
- Existing mock/contract tests exercise adapter request/response and recovery behavior. They are not evidence of a live connection or real cluster execution.

This mapping supplements that implementation with an auditable source-to-contract trace. It does not introduce another HPC executor, another Job Record format, or another transfer system.

## 7. No-change conclusion and validation boundary

**No changes to `BeiLong_HPC` or `UCAS_hpc` are required by this audit.** The necessary operational capabilities already exist in the two Skills as helpers or documented procedures. The missing common interface is a cross-backend orchestration responsibility and is therefore correctly implemented in `Computation--pipeline`.

The stage, submit and retrieve flows are not exposed as uniform upstream Python APIs, but this is not an unavoidable capability gap: their explicit-file transport and Slurm command procedures are documented and can be wrapped by the Pipeline adapter. UCAS's additional checksum-manifest helper is useful but not a reason to force both Skills into the same implementation.

Validation performed for this task:

- Read the complete Issue #12 requirements.
- Read both current Skill entry points and the relevant reference files, helper scripts and local record tests at the revisions in §2.
- Inspected the existing Pipeline adapter contract and real HPC adapter implementation in Draft PR #1.
- Checked that the audited HPC revisions match the previously recorded baseline revisions.
- Did not run SSH, SCP, cluster preflight, Slurm commands, uploads, retrievals or production jobs.
- Did not modify either HPC repository.

Source-level adapter mapping is complete. Live connectivity, current queue/account availability, file-transfer execution and production scientific validation remain deliberately untested and must be performed only under a separately authorized execution task.
