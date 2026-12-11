# Project Result Intake Contract v1.0.0

**Module:** pipeline_contracts.project_result_intake  
**Issue:** #286  
**Artifact Registry / Readers / Operations:** Data_analysis  
**Parent integration:** Pipeline PR #176, exact base 58d4ec28dc9e6775768e0125db36214556ce5cbb  
**Data_analysis API pin:** exact main commit 805a9cb657d6ad222c1ada6926179aafc5f4987e (tree b7d64918336af77bf298b477828a5308d8f91ead)

## Purpose and ownership

This service accepts one existing result Artifact ID or one original local result file. It does not create a scheduler Job, JobRecord, CalculationPlan, model reference, second Artifact registry, parser, visualization, or report.

Data_analysis remains authoritative for immutable input registration, canonical Artifact records and bytes, format and Reader discovery, registered DFT Operations, Analysis Runs, derived Artifacts and Evidence.

Pipeline reuses RealDataAnalysisAdapter, PipelineRunner, AnalysisRequest, and the #176 job-scoped caller.

## API

The Python entry point is ProjectResultIntakeService().intake(ProjectResultIntakeRequest(...)).
Supply project_root and exactly one of artifact_id or input_path. Preserve the caller's Project identity using project_id and project_run_id. For registered Artifact IDs, optional expected_sha256 and format_id are checked against the official canonical record.

For a new local file, source_type is explicit and currently restricted to Data_analysis's supported computational_output source class. The service does not infer a source class from a file extension or name.

## Intake state machine

1. Validate the request and resolve the configured Data_analysis project root.
2. Load only the configured Data_analysis public APIs. Production mode verifies the API source belongs to the pinned Git checkout; unavailable or mismatched checkouts return BLOCKED_ENVIRONMENT.
3. For a local file, hash its original bytes, derive an idempotent registration identity from source SHA, source class, recognized/declared format, Project ID and Project Run ID, and call the official register_inputs(..., source_class="computational_output"). The original file is not edited.
4. Independently read the canonical Artifact record and bytes. Verify Artifact ID, schema, source class, SHA-256, size, exact format, locator containment, read-only external-reference constraints (when applicable), parentage, and any registered Project/Run scope. Re-hash after registration to catch source mutation.
5. Check the registered Reader and the existing dft.artifact.read and dft.normalized_result.package Operations. A well-custodied Artifact without an available Reader is BLOCKED_CAPABILITY, not an invalid input.
6. With a Project Run, dispatch via the existing PipelineRunner and non-job AnalysisRequest when no JobRecord context is supplied. The metadata explicitly records analysis_job_context="absent".
7. A job-scoped request must name an existing job_record_id and the service must read it through the existing WorkflowStore.get_job_record() API. It accepts only a durable record with job_record_ready=true, manifest_ready=true and a frozen complete manifest. It then validates the exact canonical Job reference, full same-Job members/digest, selection, every Artifact record/byte/format/size/parent, Project Run scope and producer provenance before using only run_job_analysis(). A caller-supplied Job manifest is not accepted as proof of a JobRecord. An unavailable store, missing/unready record, or mismatched context is blocked; there is no fallback to the non-job API.
8. Return a typed receipt with the original source SHA/size, canonical ArtifactRef, independent read-back facts, analysis request/response IDs, analysis status, and actionable blockers.

If no Project Run is supplied, the service returns INTAKE_VERIFIED with the canonical Artifact and a PROJECT_RUN_REQUIRED blocker. It does not start analysis or invent a Run. For a Job-scoped handoff, pass the existing WorkflowStore instance to ProjectResultIntakeService and supply job_context={"job_record_id": "...", "selected_input_artifact_ids": [...]}; the module obtains the canonical JobRecord from WorkflowStore itself rather than trusting a manifest supplied by the caller.

## Idempotency and integrity

The local intake key is SHA-256 over canonical JSON of the contract ID/version, original byte SHA, source class, declared format (or provider-detected format), Project ID and Project Run ID. A project-level lock serializes lookup and registration on Windows and POSIX. The key is stored in Data_analysis's existing received_from custody field. A matching Artifact is reused only after official record and byte read-back; multiple matches are a conflict. A different Project/Run scope gets a different key and a distinct intake. No registered Artifact is overwritten.

Existing Artifact IDs are explicit identity references, not filename lookups. A scope marker created by this service cannot be reused under a different Project/Run. Existing records with explicit mismatching Project/Run metadata are rejected.

## Failure semantics

- BLOCKED_INPUT: malformed request/format, wrong Artifact ID/SHA/source type/size/locator/parentage/scope, changed source bytes, or incomplete/mismatched Job manifest.
- BLOCKED_CAPABILITY: official API, registered Reader, or required Operation is absent or unavailable.
- BLOCKED_ENVIRONMENT: configured provider checkout or Data_analysis workspace cannot be verified or reached.
- ANALYSIS_WARNING / ANALYSIS_FAILED: preserve the real adapter diagnostics and AnalysisRun/Reader/QC/Evidence state. Reader success is not scientific QC or Owner approval.

No blocker switches to Mock.

## Synthetic versus live acceptance

tests/test_project_result_intake.py uses an explicitly named SyntheticDataAnalysisPublicAPI. These tests prove Pipeline request validation, API boundary call ordering, exact SHA/size checks, idempotency, failure states, and correct handoff routing. They are synthetic contract tests only; they do not claim a real provider invocation.

A live acceptance run must use the exact Data_analysis pin above, a clean checkout and a disposable Data_analysis project workspace. It must exercise the real register_inputs → load_artifact_record / resolve_artifact_path → Reader / Operation / AnalysisRun route, and publish the actual response/blocker. If the pinned private provider is unavailable, report BLOCKED/NOT_RUN; do not substitute this synthetic suite.


The opt-in live acceptance is tests/integration/test_project_result_intake_live.py. Set PIPELINE_DATA_ANALYSIS_SOURCE_ROOT to a clean checkout at the pinned commit. It creates its own disposable temporary Data_analysis project workspace and runs a one-row synthetic force-result file through the actual Data_analysis public API. With no checkout configured, pytest reports the test as BLOCKED/NOT_RUN via an explicit skip reason.
