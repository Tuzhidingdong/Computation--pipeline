# ProjectAdapter boundary (API 1.0.0)

## Responsibility split

`ProjectPipeline` owns the Project Run lifecycle, immutable source custody, stage ordering, Run identity, Artifact references, validation receipts, workflow gates and report assembly. It does not import a project package, select a project based on a directory name, or invent a provider fallback.

Project-owned implementations expose a versioned `ProjectAdapter` through the neutral `pipeline_contracts.project_adapters` contract. A trusted repository catalog at `projects/project_adapters.toml` maps adapter IDs to explicit Python entry points. Adapters are loaded lazily and must match both the core API version and the catalog-declared implementation version.

## Registered capabilities

| Capability | Adapter method | Purpose |
|---|---|---|
| `document_compiler` | `compile_document` | Compile a source document into the common CompilationResult |
| `owner_intake_compiler` | `compile_owner_intake` | Compile a project-owned TOML Owner Intake into the common CompilationResult |
| `manifest_resolution_confirmation` | `confirm_manifest_resolutions` | Apply explicit, project-owned Manifest resolution decisions |
| `resolved_profile_validation` | `validate_resolved_profile` | Validate a project's own Profile overlay and project decisions |
| `model_spec_validation` | `validate_model_spec` | Parse/validate the project's ModelSpec |
| `model_generation_review` | `generate_validate_review` | Run the project's model generation and validation pipeline, stopping at review |
| `review_package_builder` | `build_review_package` | Build a human-review package |
| `approval_record_creation` | `create_approval_record` | Create the project's immutable approval record |
| `legacy_candidate_approval` | `approve_candidate` | Preserve an existing project approval path |
| `approval_record_integrity` | `verify_approval_record_integrity` | Verify the immutable approval record |
| `approved_structure_verification` | `verify_approval_record` | Verify the exact approved structure bytes |

Capability versions are checked independently from adapter implementation versions. A declared capability without its required callable method is treated as incompatible.

## Run binding and fail-closed rules

A Project Run records its adapter ID/version in Manifest metadata and the DOCX_INGEST stage when it is created from a registered compiler. Resolved-Manifest imports bind the adapter from an explicit CLI/API argument or a matching declaration in the supplied Project Profile; the selected adapter is also copied into Run-local lineage and stage metadata.

Later stages resolve the adapter only from that Run-bound identity. The Run must pin the adapter implementation version and core API version; older unpinned Runs are not silently upgraded. Conflicting IDs/versions, missing adapters, missing capabilities, catalog errors, entry-point failures and API/version mismatches stop the requested project stage. There is no implicit fallback to CORR v4.1.

Generic document compilation remains available without a project adapter. The `project start --project-adapter-id` option binds a project capability provider independently of `--compiler`, so a generic DOCX compiler can still feed explicitly selected project-owned lifecycle capabilities. A later stage such as ModelSpec validation or approval requires that bound adapter to declare the relevant capability. A generic parse, validator PASS, report request or mock run is not an Owner decision and does not create scientific approval.

## CORR DFT v4.1 migration

`projects/corr_dft_v4_1/project_adapter.py` delegates to the existing v4.1 implementation modules. The exact v4.1 WP1 resolved-Manifest reconstruction, ModelSpec validation, candidate generation/validation, review package, approval record creation and approval integrity checks remain project-owned. The previous core-side v4.1 checks were moved without changing their decision content or the approval trust root.

The v4.1 Profile declares adapter `corr_dft_v4_1`, implementation version `4.1.0` and core API `1.0.0`. The general CLI now defaults to the generic compiler; project-specific compilation requires an explicit registered adapter ID.

## Synthetic contract evidence

`tests/test_project_adapter_contract.py` registers a minimal non-CORR compiler adapter and sends its result through the same ProjectPipeline source-ingest and plan-compile lifecycle. The fixture deliberately stops at EVIDENCE_REVIEW: it creates no ModelApproval record, Artifact, Selection, scientific evidence or Workflow Run.

Negative coverage verifies missing adapter, missing capability, incompatible API and mismatched implementation version. Existing CORR v4.1 model-flow tests continue to exercise the v4.1 adapter explicitly.
