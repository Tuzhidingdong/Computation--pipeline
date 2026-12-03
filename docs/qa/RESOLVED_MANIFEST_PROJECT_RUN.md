# Resolved Manifest → Project Run

## Purpose

\`project start-resolved\` creates a new immutable Project Run from an already-resolved v4.1 Manifest, its original parent Manifest, the Frozen DOCX and the exact v4.1 Project Profile.

It does not compile the DOCX again and does not pretend the resolved Manifest is a \`CompilationResult\`.

Python API:

\`\`\`python
ProjectPipeline.start_from_resolved_manifest(
    resolved_manifest_path,
    parent_manifest_path=...,
    frozen_docx_path=...,
    project_id="corr_dft_v4_1",
    project_profile_path=...,
    expected_resolved_manifest_sha256=...,
    expected_parent_manifest_sha256=...,
    expected_frozen_docx_sha256=...,
)
\`\`\`

## Verified input set for the supplied WP1 resolution

- Parent Manifest SHA-256: \`89cc15f4e1dcebc5bb336073b509d0fb0cd1eecb91368b2089d956c472d896fa\`
- Resolved Manifest SHA-256: \`b0b0ee8da94f54eb9b1dfd9179fe5d7c34a40742a08537f66ec2f980195f183c\`
- Frozen DOCX SHA-256: \`eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6\`
- Approved WP1 values:
  - \`wp1_orientation_scope=per_catalyst\`
  - \`wp1_fragment_spin_count_resolution=retain_all_six\`

The entrypoint revalidates the JSON Schema, Project/Profile identity, DOCX SHA and size, exact v4.1 Profile overlay, unique six-candidate list and original Evidence ID sequence. It then replays \`confirm_v41_resolutions()\` against the supplied parent Manifest using the recorded confirmer/rationale and requires an exact object match with the supplied resolved Manifest. This proves the parent/resolved relation by content, not by file name.

## CLI

Run from the Computation--pipeline repository root in PowerShell. Replace the three input paths with the files in the local WP1 output directory.

\`\`\`powershell
python -m pipeline_contracts.cli project start-resolved \`
  "E:\\CORR_DFT\\resolved_manifest.json" \`
  --parent-manifest-file "E:\\CORR_DFT\\original_manifest.json" \`
  --docx-file "E:\\CORR_DFT\\Frozen_source.docx" \`
  --project-id corr_dft_v4_1 \`
  --project-profile ".\\projects\\corr_dft_v4_1\\project_profile.json" \`
  --expected-resolved-manifest-sha256 b0b0ee8da94f54eb9b1dfd9179fe5d7c34a40742a08537f66ec2f980195f183c \`
  --expected-parent-manifest-sha256 89cc15f4e1dcebc5bb336073b509d0fb0cd1eecb91368b2089d956c472d896fa \`
  --expected-frozen-docx-sha256 eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6 \`
  --state-db ".\\data\\corr_dft_v4_1\\workflow.sqlite" \`
  --output-root ".\\data\\corr_dft_v4_1\\project_runs"
\`\`\`

The command emits JSON including \`project_run_id\`, \`project_id\`, the three verified SHA-256 values, \`project_run_root\`, \`compilation_status\`, review-stage status and blocking diagnostics.

Query the created Run through the existing interface:

\`\`\`powershell
python -m pipeline_contracts.cli project status <PROJECT_RUN_ID> --state-db <STATE_DB> --output-root <OUTPUT_ROOT>
python -m pipeline_contracts.cli project review <PROJECT_RUN_ID> --state-db <STATE_DB> --output-root <OUTPUT_ROOT>
python -m pipeline_contracts.cli project report <PROJECT_RUN_ID> --state-db <STATE_DB> --output-root <OUTPUT_ROOT>
\`\`\`

## Immutable Run layout

- \`manifest.json\`: active resolved Manifest, copied byte-for-byte; its SHA equals the supplied resolved Manifest SHA.
- \`source/parent_manifest.json\`: exact original parent Manifest copy.
- \`source/resolved_manifest.json\`: independent exact resolved Manifest source copy.
- \`source/<Frozen DOCX filename>\`: independent Frozen DOCX copy.
- \`source/project_profile.json\`: exact Project Profile copy.
- \`source_lineage.json\`: original/copy paths and hashes, Project ID/Run ID, Pipeline Git commit, WP1 confirmation records and ordered Evidence IDs.
- \`compile_diagnostics.json\`: resolved Manifest diagnostics.

Original input files are read-only from the entrypoint's perspective. A fresh random Project Run ID and a new non-existing Run directory are used for every creation; existing Runs and source files are never overwritten. Incomplete creation is rolled back from the same WorkflowStore and its newly-created Run directory is removed.

## Review and execution boundaries

The resolved Manifest's \`compilation_status\` is never changed by this command. For the supplied input it must remain \`NEEDS_REVIEW\`.

- \`DOCX_INGEST\`: completed after all independent copies pass SHA checks.
- \`PLAN_COMPILE\`: completed only if the resolved Manifest has no blocking diagnostic; otherwise it remains \`BLOCKED\`.
- \`EVIDENCE_REVIEW\`: enters \`RUNNING\` only after an unblocked compile stage, preserving Profile reconciliation, unresolved definitions and all remaining diagnostics for review.
- \`MODEL_GENERATE\`, \`MODEL_VALIDATE\`, \`MODEL_REVIEW\`, \`MODEL_APPROVAL\`, \`MODEL_ARTIFACT_FREEZE\`, \`CALCULATION_PLAN\`, \`WORKFLOW_EXECUTION\` and \`RESULT_DELIVERY\`: remain \`PENDING\`.

No acceptance status is inferred; no model is approved; no CalculationPlan or fake freeze record is created; no WorkflowStore execution run is created. A request for \`project report\` while the Run is under review writes a report snapshot but does not transition RESULT_DELIVERY.

## Test classification

The tests in \`tests/test_resolved_manifest_project_run.py\` construct manifests and DOCX bytes labelled \`SYNTHETIC_TEST\`. They exercise the API, CLI, WorkflowStore and source-copy rules; they are not the supplied production CORR DFT project input. Local Agent must separately run the entrypoint against the actual three input files on Windows and attach output hashes, Project Run ID, status/review/report JSON and source-lineage SHA evidence.

No CP2K input generation, model generation, approval, CalculationPlan creation, HPC connection or Slurm submission is part of this entrypoint.
