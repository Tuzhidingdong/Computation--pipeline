# Pipeline → Data_analysis Job-scoped Analysis Contract

**Contract:** `pipeline-job-analysis` **v1.0.0**  
**Public Data_analysis entry point:** `data_analysis.pipeline_api.run_job_analysis(request, *, project_root)`  
**Pipeline caller:** `RealDataAnalysisAdapter`  
**Producer baseline:** Job Record / same-Job Artifact Manifest schema `1.0.0`

## Request identity and membership

The caller sends one JSON request with:

- `contract_id`, `contract_version`, deterministic `request_id`, and deterministic `idempotency_key`.
- Project Run, Workflow Run, Task and Stage IDs.
- One complete `job_reference` (Job Record ID, scheduler Job ID, backend, and Run/Task identity).
- The complete canonical `job_artifacts` array plus `job_artifact_manifest_sha256`. Each member retains Artifact ID, SHA-256, format, semantic role, size, parents, direction, and the same Job reference.
- `selected_input_artifact_ids`, a non-empty subset of the complete manifest. The selected IDs identify actual inputs to this operation; they do not replace or truncate the full Job manifest.
- `producer_provenance`: Pipeline repository/branch/commit/schema, Project Run, Manifest SHA, source DOCX SHA, frozen CalculationPlan ID/SHA, and approved model Artifact ID/SHA. `manifest_id` is optional. The content-addressed source identity is `project_run_id + manifest_sha256`.
- Operation ID/version, parameters, confirmed metadata, and output policy.

The request fingerprint is deterministic over Job Record ID, complete-manifest digest, operation/version, selected Artifact IDs/SHA, parameters, confirmed metadata, and output policy. Repeating an identical request therefore retains the same request and idempotency keys.

## Caller behavior

A real request carrying a Job Record ID is dispatched only to `run_job_analysis`. If the entry point is unavailable, the caller returns a failure; it never falls back to the legacy unscoped DFT API.

Operation selection is explicit. The current CP2K `dft.artifact.read` path may select its unique registered CP2K output member by default. MD operations such as `md.rdf` and `md.msd` must provide `analysis.selected_input_artifact_ids`; Pipeline does not infer trajectory selection from filenames or extensions. Operation version is taken from the plan or the registered Data_analysis operation descriptor; a missing version blocks the handoff.

Data_analysis remains responsible for resolving every Artifact from its own registry, verifying the complete manifest and selected inputs, dispatching registered Readers/Operations, creating AnalysisRun/Derived Artifact/QC/Evidence records, and applying idempotency policy.

## Successful response

A `status=completed` response must correlate to the exact request ID, contract/version, Job Record, Manifest digest, Project Run and Task. It must include:

- AnalysisRun ID and durable locator.
- Actual consumed input Artifact IDs/SHA/format/role.
- At least one Derived Artifact ID/SHA/format/role/parent lineage.
- Operation ID/version and effective parameters.
- Independent QC status and checks.
- Evidence Package ID/SHA/schema version/locator.
- Warnings, blocking reasons and provenance.

A correlation mismatch, missing locator, incomplete Artifact identity, missing independent QC state, or incomplete Evidence identity is rejected. Non-completed statuses remain failures to the Pipeline workflow and retain their blockers.

## Persistence

The complete validated request/response, producer provenance, full Job reference, full manifest digest, consumed inputs, derived Artifacts, QC state, AnalysisRun locator and Evidence Package are placed in the existing Workflow Task `result_json` under `analysis_receipt`. This uses the existing SQLite JSON field and does not create a second registry or a destructive schema migration.
