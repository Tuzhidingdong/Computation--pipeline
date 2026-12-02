# Project Result Delivery contract 1.0.0

## Purpose and ownership

pipeline_contracts.project_result_delivery assembles results already held by the
Data_analysis Artifact Registry into one immutable delivery bundle and one
human-readable Project report. It is usable with both a Pipeline calculation
Job and an imported result intake that has no JobRecord.

Data_analysis remains the authority for Artifact custody, readers, analysis
operations, QC and Evidence. This service verifies registered outputs, packages
provenance and registers presentation deliverables back into that same registry.
It does not parse source files, recalculate scientific values, make plots itself,
approve a model, freeze a model or run HPC.

## Public API

deliver_project_result(request, *, data_analysis_api, project_root,
visualization_executor=None) returns ResultDeliveryResult.

The request is a ProjectResultDeliveryRequest or equivalent mapping:
- project_id and project_run_id are mandatory.
- target_id, workflow_run_id, job_record_id and scheduler_job_id are optional
  and remain absent for imported results without a known Job.
- analysis_receipt contains status, AnalysisRun ID/locator, operation ID/version
  and effective parameters, reader receipts, consumed input Artifact references,
  derived output Artifact references, independent QC, Evidence Package identity,
  digest and locator, warnings, blockers and provenance.
- stage_records, source_provenance, requested visualizations, unresolved fields
  and diagnostics are retained in the bundle and report.

A Data_analysis DataAnalysisArtifact ObjectRef is exactly four fields:
object_type, object_id, schema_version and sha256. The service separately reads
the canonical Artifact record through the Data_analysis record-reader API and
independently resolves the bytes through resolve_artifact_path. It checks record
ID/schema/SHA/size/format/parentage, locator containment, regular-file status
and byte SHA. The record reader may be read_artifact_record or
load_artifact_record; when neither public adapter method is available, delivery
blocks rather than reading a private registry or inferring metadata.

## Visualization capability boundary

The service accepts a RegisteredVisualizationExecutor only as an adapter over
Data_analysis operations/renderers that are already registered and implemented.
The adapter must expose the operation descriptor and invoke the registered
renderer; each output must identify its actual path, format and semantic role.
The service registers each actual output with the existing
register_derived_artifact API, using the exact source Artifact IDs as parents,
then independently reads the new record and resolved bytes back.

The pinned Data_analysis operations registry at the baseline has no generic
visualization dispatcher and does not list the standalone eis.plot helper as an
implemented registered operation. Therefore, without an adapter exposing an
actually registered renderer, requested figures return
VISUALIZATION_EXECUTOR_UNAVAILABLE or a more specific capability blocker.
No synthetic series, geometry preview, placeholder scientific plot or fallback
matplotlib implementation is produced by the service. A report may still be
issued as PARTIAL, with the precise missing capability recorded.

## Result identity and immutability

The delivery identity is a SHA-256 over canonical JSON containing:
- Project / Project Run / optional target, Workflow and Job scope;
- AnalysisRun ID/locator, exact operation and reader receipts, effective parameters;
- every consumed and output Artifact reference plus independently read registry
  metadata and source bytes hashes;
- QC, Evidence, warning/blocker state, stage records, source provenance,
  visualization requests/capabilities, unresolved fields and diagnostics.

The delivery ID is a stable prefix of that digest. Identical verified input,
analysis, QC, provenance and visualization capability returns the indexed
existing delivery only after every registered output Artifact is independently
read back. A changed identity receives a new directory and new immutable
Artifacts. An incomplete delivery directory without a durable index is not
overwritten or treated as reusable.

All generated bundle/report/manifest files are stored below the existing
Data_analysis data/derived/project_result_delivery area and registered with the
official register_derived_artifact function. The manifest parents are all
verified analysis inputs/outputs and generated figures; report and bundle
parents include the exact manifest/report Artifact IDs as well. No other
Artifact ledger is created.

## Completion semantics

A partial report is useful and can be emitted, but it always returns
result_delivery_complete=false. Completion requires a completed AnalysisRun,
all referenced inputs/outputs independently verified, independent QC passed,
Evidence Package bytes/ID/schema/digest independently verified, and every
visualization/export explicitly requested by the actual workflow to be present
and registered/read back. Data_analysis parser success is not QC or scientific
validation. Only the caller that owns ProjectLifecycle may transition
RESULT_DELIVERY to COMPLETED, and only when this result flag is true.

The module intentionally does not mutate ProjectLifecycle or WorkflowStore.
This preserves the separate ownership expected by the final #288 integration.

## Validation boundary

Focused tests use explicitly synthetic Artifact records/bytes and a test-only
visualization adapter to verify the Pipeline-side contract, tamper detection,
scope mismatch, derived registration parentage, Evidence/QC gates, idempotent
read-back and partial status. They are not live Data_analysis provider
acceptance. A live-provider test must use the configured pinned Data_analysis
checkout and project workspace and report BLOCKED/NOT_RUN when that workspace
or the public record-reader API is unavailable.
