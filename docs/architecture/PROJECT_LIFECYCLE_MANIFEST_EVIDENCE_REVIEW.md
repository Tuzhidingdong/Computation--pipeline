# ProjectLifecycle Integration: Manifest Evidence Review

This document describes the ProjectPipeline integration of the read-only Manifest Evidence Review Planner from PR #61.

## Lifecycle contract

    retained source + active Manifest
            |
            v
    DOCX_INGEST -> PLAN_COMPILE
            |
            v
    EVIDENCE_REVIEW (RUNNING / BLOCKED)
            |
            +-- project evidence-review RUN_ID
            |       +-- verify exact active Manifest bytes
            |       +-- verify retained retained source SHA-256
            |       +-- adapt existing Manifest records to manifest-planning-input/v1
            |       +-- validate Run-bound owner approvals
            |       +-- validate attached Lifecycle DecisionRecords and Dossier lineage
            |       +-- persist immutable PR #61 Evidence Review package in this Lifecycle stage
            |
            +-- EVIDENCE_REVIEW_READY -> COMPLETED
            +-- EVIDENCE_REVIEW_BLOCKED -> BLOCKED
            |
            v
    MODEL_GENERATE -> MODEL_VALIDATE -> MODEL_REVIEW -> MODEL_APPROVAL

The package is persisted below the existing Project Run directory:

- `evidence_review_packages/<package_id>.json`
- `evidence_review_packages/<package_id>.md`

The existing EVIDENCE_REVIEW Lifecycle stage stores package ID, canonical package SHA-256, package-file SHA-256, JSON/Markdown paths, exact Manifest SHA-256, exact retained source SHA-256, blockers and downstream implementation blockers. No second approval/evidence registry is introduced.

## CLI

Build or refresh the package for one exact Run:

    computation-pipeline project evidence-review <PROJECT_RUN_ID> --state-db <WORKFLOW_SQLITE> --output-root <PROJECT_RUN_ROOT>

The returned JSON contains package_path, markdown_path, package_id, package_sha256, gate and diagnostics. A read-only refresh is deterministic for unchanged Run inputs.

An owner approval must be an explicit decision about exactly one blocking OWNER_CONFIRMATION_REQUIRED item in the latest package. Copy that item's raw_value without editing it:

    computation-pipeline project approve-evidence-owner <PROJECT_RUN_ID> --state-db <WORKFLOW_SQLITE> --output-root <PROJECT_RUN_ROOT> --field-path source_document.identity --selected-value-json '{"file_name":"source.docx","sha256":"<exact-sha256>"}' --approved-by "<owner>" --rationale "<explicit rationale>"

--evidence-id may be repeated when the selected review item requires exact EvidenceRefs. Approval records are stored in EVIDENCE_REVIEW.outputs.owner_approvals and bound to the current project_run_id, Manifest SHA-256 and retained source SHA-256. An approval from an unrelated Run is ignored even when its source hashes happen to match.

The existing project confirm command still records explicit source-claim confirmations. It no longer treats an empty unresolved_definitions list as proof that Evidence Review is ready; it rebuilds the integrated gate after writing the changed Manifest.

project generate-models always refreshes the gate before model generation. A blocked package returns a structured BLOCKED result with no_builder_invoked, no_artifact_registered, workflow_created and calculation_plan_created set to false. The normal path and Manifest-first path both enforce this guard.

## Decision and target scope

An attached scientific DecisionRecord is accepted only through the existing Lifecycle approval lineage validator. It must be attached to the exact child Run, retain the direct parent Run, immutable Dossier ID/SHA, selected option and exact source EvidenceRefs. The package's DecisionRecord scope is then bound to the child Run currently being reviewed.

When a scientific decision is the only remaining Evidence Review blocker, approve-decision may create its immutable child revision. Source conflicts, missing EvidenceRefs, unconfirmed source claims and owner-confirmation blockers must be resolved first. The child package is rebuilt after the approval is attached; Planning is not invoked unless that child gate is ready.

Each target-scoped child Run evaluates its own projected Manifest and local EvidenceRefs before Builder invocation. The parent can pass only a source_document.identity owner approval after verifying identical retained source bytes and the direct parent-child relationship; that approval is re-bound to the child Run and child Manifest SHA. Target-specific scientific choices and other owner approvals are not inherited. A child with a blocked review does not invoke its Builder or register an Artifact.

## Safety properties

- The package is tied to exact Manifest file bytes, the ProjectLifecycle Manifest snapshot and retained retained source bytes.
- Missing/duplicate/stale EvidenceRefs and cross-Run DecisionRecords remain blocking.
- Owner approvals are bound to the exact Run and source hashes; source identity inheritance is explicit and narrow.
- Unconfirmed source claims and conflicting values remain blocking; the gate does not select a scientific alternative.
- Missing Builder or software capability remains a downstream implementation/tool blocker, not a scientific decision.
- No MODEL_GENERATE, Builder, structure write, Data_analysis Artifact registration, CalculationPlan or Workflow is initiated by a blocked Evidence Review.

## Owner Intake source identity

For #167 Owner Intake Runs, the Evidence Review API consumes the source-aware Manifest Adapter output with `source_type=owner_intake`. The lifecycle wrapper resolves `DOCX_INGEST.outputs.source_intake` via the existing retained-source resolver, verifies `intake_source.sha256`, and records `source_type=owner_intake` plus `source_sha256` in Review package and lifecycle lineage. It never labels TOML as Frozen DOCX. The explicit owner identity item is `intake_source.identity` and includes the exact filename, source SHA-256 and source type. Existing DOCX Runs retain the legacy document identity path and `frozen_docx_sha256` field.

Both public and Manifest-first generation entry points refresh Evidence Review before Builder invocation. A blocked gate returns `no_builder_invoked=true` and `no_artifact_registered=true`.
