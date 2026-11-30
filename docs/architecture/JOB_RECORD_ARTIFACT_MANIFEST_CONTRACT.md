# Pipeline Job Record and Same-Job Artifact Manifest Contract

**Schema:** `1.0.0`  
**Owner:** Pipeline 001 / `WorkflowStore`  
**Registry owner:** Data_analysis  
**Scope:** one durable record for each real scheduler Job. This contract does not implement or modify Data_analysis APIs.

## Identity model

The following identifiers are distinct and must not be substituted for one another:

| Field | Meaning | Source |
|---|---|---|
| `project_run_id` | Project-level execution | `ProjectLifecycle` run primary key |
| `manifest_id` | Stable identity of the exact source Manifest | Persisted Project Manifest/stage reference, only when supplied |
| `manifest_sha256` | Exact Manifest bytes | `PLAN_COMPILE.outputs.manifest_sha256` or `DOCX_INGEST.outputs.resolved_manifest_sha256` |
| `source_document_sha256` | Original Word/DOCX bytes | `DOCX_INGEST.outputs.source_sha256` / `frozen_docx_sha256`, then persisted Manifest `source_document.sha256` |
| `calculation_plan_id` | Frozen calculation plan identity | `CalculationPlan.plan_id` |
| `calculation_plan_sha256` | Frozen calculation plan digest | `CalculationPlan.sha256` |
| `model_artifact_id` | Exact approved/frozen structure Artifact | `MODEL_ARTIFACT_FREEZE.outputs.artifact_id`, fallback to approval output |
| `model_artifact_sha256` | Exact approved/frozen structure bytes | Freeze output `sha256` / `structure_sha256` |
| `workflow_run_id` | One execution DAG | `WorkflowStore.workflow_runs.run_id` |
| `task_id` / `stage_id` | Pipeline Task and stage | Compiled CalculationPlan task |
| `job_record_id` | Stable Pipeline identity for one physical scheduler Job | Created durably at submission-intent time |
| `scheduler_job_id` | Scheduler-issued Job identifier | HPC adapter submit/reconcile result |
| `backend_id` | Scheduler/backend identity | Real adapter configuration |

The current Project Manifest schema does not require a `manifest_id`. If neither a persisted Manifest field nor a Project stage provides one, Pipeline stores `NULL`; this is **not** missing lineage and does not block readiness. The content-addressed source identity is `project_run_id + manifest_sha256`; Pipeline never derives an ID from a path or substitutes a hash into `manifest_id`.

The original DOCX digest is mandatory. When DOCX ingest exposes `source_sha256` and/or `frozen_docx_sha256), and the persisted Manifest exposes `source_document.sha256`, Pipeline compares every available value. A disagreement is recorded as a lineage conflict, suppresses `source_document_sha256`, and keeps `job_record_ready=false`. Matching values are normalized to lowercase and retained as the source-document SHA.

## SQLite persistence and migration

Opening `WorkflowStore` applies the idempotent additive migration `001_job_record_artifact_manifest_v1`. It creates:

- `workflow_schema_migrations`: applied migration IDs.
- `workflow_run_job_contexts`: immutable-per-Run source identity snapshot and missing-lineage report.
- `workflow_job_records`: one row per real physical Job, including producer provenance, scheduler binding, status, diagnostics, manifest digest and freeze flag.
- `workflow_job_record_artifacts`: the complete normalized member list and the canonical descriptor JSON.

Existing Workflow Run, Task, Attempt and Event tables are not rebuilt or deleted. Existing Runs are backfilled only with the already persisted Workflow Run ID and CalculationPlan ID/SHA. All other unavailable source references stay null and are listed as missing.

Public query points:

- `WorkflowStore.get_job_record(job_record_id)`
- `WorkflowStore.job_record_for_task(workflow_run_id, task_id)`
- `WorkflowStore.job_records_for_task(workflow_run_id, task_id)`

The last API returns every historical physical Job for one Task. Ordinary recovery reuses the original record and scheduler binding. A new submission requires an explicit call to `WorkflowStore.authorize_new_job_submission(run_id, task_id)`; it is accepted only after the prior Job is terminal and retains the previous Job Record unchanged.

## Job lifecycle

```mermaid
flowchart TD
    A[Real adapter stages inputs] --> B[Persist submission intent]
    B --> C[Create stable job_record_id in SQLite]
    C --> D[Submit scheduler Job]
    D --> E[Bind scheduler_job_id and backend_id]
    E --> F[Poll / recover the same Job]
    F --> G[Retrieve and register all declared outputs]
    G --> H[Read official Artifact Registry records]
    H --> I[Verify ID, SHA, exact format, size and bytes]
    I --> J[Build complete input + output manifest]
    J --> K[Canonicalize and persist digest]
    K --> L[Freeze manifest]
    L --> M{Source lineage complete?}
    M -->|Yes| N[job_record_ready]
    M -->|No| O[Not consumable; report missing lineage]
```

A submission intent is committed before the adapter invokes scheduler submission. The returned scheduler ID is then bound to that same record. On process recovery, the existing ID and submission intent are reconciled; Pipeline does not allocate a second Job Record or issue a duplicate submission.

A pre-migration submission whose old Task row has a durable intent but no Job Record ID is recorded as `LEGACY_SUBMISSION_RECOVERED` only when recovery obtains the scheduler ID. This is explicitly post-submit recovery, is never represented as having a pre-submit stable ID, and can never become manifest-ready.

Mock and recording execution modes do not create real Job Records.

## Same-Job Artifact Manifest

Top-level shape:

```json
{
  "schema_version": "1.0.0",
  "job_reference": {
    "job_record_id": "jobrec-...",
    "scheduler_job_id": "12345",
    "workflow_run_id": "wf-...",
    "project_run_id": "project-...",
    "task_id": "...",
    "stage_id": "...",
    "backend_id": "..."
  },
  "artifacts": [
    {
      "artifact_id": "ART-...",
      "sha256": "<64 lowercase hexadecimal characters>",
      "format_id": "cp2k_input",
      "role": "cp2k_input",
      "size_bytes": 1234,
      "parent_artifact_ids": ["ART-PARENT-..."],
      "direction": "input",
      "job_reference": { "...": "the exact top-level job_reference" }
    }
  ]
}
```

Controlled roles are currently `structure`, `optimized_structure`, `cp2k_input`, `cp2k_output`, `restart`, `energy`, `energy_trajectory`, `position_trajectory`, `force_trajectory`, `stdout`, and `stderr`. A role is explicit adapter/contract metadata, never inferred from an extension or filename.

The manifest contains all registered task inputs and all outputs declared for that Job. Analysis selection is separate: `selected_input_artifact_ids` / `AnalysisRequest.input_artifacts` must be a subset of those full members. A selected analysis input may be an output of the producer Job (for example CP2K output consumed by the parser).

For each descriptor, Pipeline uses the input `ArtifactRef` or the official Data_analysis `load_artifact_record(project_root, artifact_id)` response and the existing Pipeline `resolve_artifact_path(ArtifactRef(artifact_id=...))` resolver. It verifies the exact Registry ID, SHA, format, size, resolved file size, and bytes SHA, and rejects any conflict with metadata already present on the Pipeline Artifact reference. Parent IDs are copied from the Registry record. No directory traversal, extension inference, filename matching, or reconstructed Job membership is used.

If the installed Data_analysis version does not expose the official read-only record lookup, or any field/byte verification fails, the scientific execution result is not relabelled as a successful manifest: the record receives `ARTIFACTS_INCOMPLETE` and diagnostics. A real completed Job without a ready full Job Record is blocked from downstream analysis.

## Canonical digest and immutability

1. Normalize each descriptor and sort `parent_artifact_ids` lexicographically.
2. Require unique Artifact IDs and validate every member against the one top-level Job reference.
3. Sort `artifacts` by `(direction, role, artifact_id)`.
4. Serialize the complete object using UTF-8 JSON with recursive key sorting, `ensure_ascii=false`, separators `(",", ":")`, and `allow_nan=false`.
5. Set `job_artifact_manifest_sha256 = SHA256(canonical_json_bytes)`.

Dictionary key order therefore does not affect the digest; membership or metadata changes do. Once frozen, a subsequent manifest with a different digest is rejected. Missing identity, duplicate IDs, invalid SHA, missing format/role/size/parents, cross-Job references, missing required outputs, or selected inputs not in the complete member list fail closed.

Two readiness fields are intentionally separate:

- `manifest_ready`: complete, Registry-verified, same-Job Artifact Manifest is frozen.
- `job_record_ready`: `manifest_ready` **and** the complete Project/Manifest/Word/CalculationPlan/model source chain is present.

The Controller only permits Data_analysis consumption when `job_record_ready=true`.

## Data_analysis Job-scoped Analysis handoff

The caller contract is `pipeline-job-analysis` v1.0.0, with public entry point
`data_analysis.pipeline_api.run_job_analysis(request, *, project_root)`.
See [JOB_SCOPED_DATA_ANALYSIS_V1.0.0.md](JOB_SCOPED_DATA_ANALYSIS_V1.0.0.md)
for the request/response mapping and Task result receipt. A real Job Record never
falls back to the legacy unscoped DFT API.

## Data_analysis handoff boundary

The Pipeline-side `AnalysisRequest` reserves `job_record_id`, complete `job_artifacts`, `job_artifact_manifest_sha256`, `job_reference`, and `producer_provenance`. It verifies the supplied canonical digest, complete input/output membership, same-Job identity, selected input Artifact SHA/format/size/parent IDs, and all required upstream source fields before a job-scoped request is valid.

No Data_analysis source, API, Registry schema, or Issue #20 implementation is changed by this Pipeline task. Data_analysis remains the Artifact Registry owner.

## Tests and verification boundary

The added GitHub Actions tests exercise real SQLite tables and synthetic Artifact metadata. They cover old-schema migration/read-write preservation, close/reopen persistence, separate Job IDs for one Task, explicit retry authorization, manifest completeness and canonical digest, immutable freeze, duplicate/cross-Job/missing-field rejection, official Registry-record/byte verification, and no-ready behavior for missing source lineage or incomplete members.

These tests do not claim to perform CP2K science or a real HPC submission. No local Agent, SSH/SCP, scheduler submission, user database mutation, scientific parameter change, or Data_analysis source change is part of this phase.
