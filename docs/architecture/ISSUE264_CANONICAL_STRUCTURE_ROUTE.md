# Issue 264 — ProjectPipeline canonical structure route

Status: integration draft. The ProjectPipeline consumer path is wired to the published #258 registrar contract. Full end-to-end completion remains gated on the producer-side #263 handoff implementation and the USER_SUPPLIED entry route being delivered by the related intake/integration work.

## Dependency stack

The independent integration branch is `feat/issue264-projectpipeline-canonical-route-20261202`; its review PR is Draft #268 and targets the #259 Builder dispatch branch.

The integration history consumes these exact upstream revisions:

1. PR #259 Builder dispatch base: `b1c40d18dd2f650e4a03075904fd492059b7efeb`
2. PR #251 ProjectAdapter dependency: `9ce470cd51b39498e2c9eccf207bc822e378aa6e`
3. PR #258 Structure-to-DataAnalysis registrar dependency: `48ded9500619dbcd9a8290bbe0f6fbe1d4a024f3`
4. PR #269 / Issue #263 immutable Builder handoff: `dedbbdfb912f0af0dd535cde1be6b7dda238633a`

The #251 SHA above is the 40-character SHA reported by GitHub PR metadata; the original Issue #264 body omitted its final `e`. PR #269 is carried as an explicit parent/dependency and its own branch remains untouched.

## Canonical generated-structure flow

For a Builder-generated structure, ProjectPipeline now creates the published #258 callable using:

- `custody_root = execute_model_recipe output_dir`
- the existing Data_analysis project API
- the already configured Data_analysis project root

The callable is passed to the #255 `execute_model_recipe(..., structure_artifact_registrar=...)` boundary. The #263 producer is expected to place the original-byte StructureArtifact record, validation report, normalized mapping and exact Run/target binding under that custody root, using the versioned Mapping envelopes from #258. The #263 producer must call the registrar only after technical validation passes.

The only accepted registration result is the exact four-field ObjectRef:

- `object_type`
- `object_id`
- `schema_version`
- `sha256`

ProjectPipeline validates the ObjectRef against the Builder structure SHA, calls Data_analysis `read_artifact_record` and `resolve_artifact_path` using that same object ID, and rechecks the registry record ID/schema/SHA/size plus the resolved file's containment, size and SHA. The resolved canonical bytes become the downstream candidate path.

The legacy ProjectPipeline path that copied candidate structure bytes into a second staging directory, called `register_derived_artifact`, and wrote its own structure-registration marker has been removed from this handoff. Retained source-document intake remains separate source lineage; it is not a second structure registration.

A missing ObjectRef, unsupported legacy dataclass, mismatched scope, stale registry record or non-matching resolved bytes fails closed. No CandidateSet, Owner DecisionRecord, Model Approval, Freeze, Workflow or calculation result is created by technical structure custody.

## ProjectAdapter boundary

The ProjectPipeline review path consumes the Run-pinned `review_package_builder@1.0.0` capability through #251's `ProjectAdapter`. Generic orchestration does not import or mention the CORR v4.1 module or project path. A missing or incompatible Run-pinned adapter remains a blocking error; there is no CORR fallback.

## USER_SUPPLIED ProjectPipeline route

An explicit public `generate_models` configuration is supported:

```python
result = pipeline.generate_models(
    project_run_id,
    {"user_supplied_structure": {
        "source_path": r"D:\\inputs\\structure.extxyz",
        "format": "extxyz",
        # Optional exact source-byte digest:
        "expected_sha256": "<sha256>",
    }},
    data_analysis_api=data_analysis_api,
    data_analysis_project_root=existing_data_analysis_project,
    preview_renderer=None,
)
```

The input mapping accepts only source path/path alias, optional format, expected SHA-256,
original filename, importer identity and the input schema version. It does not accept a
caller-selected project, Run or target. Project ID is read from the active Run Manifest;
the target ID is read from the current immutable Structure Inventory and Selection. The
route fails closed unless exactly one READY target exists and is selected by that same
Run. The #250 public `intake_validate_and_bind_structure` helper performs exact-byte
intake → format/structure integrity validation → Run/target binding and reports
`builder_invocations=0`. The #258 canonical registrar then registers the original
bytes in the existing Data_analysis Artifact Registry and ProjectPipeline independently
reads back the exact four-field ObjectRef and the resolved bytes.

The route returns `USER_SUPPLIED_STRUCTURE_READY` with the same ObjectRef, Artifact
record, validation report, binding and resolved structure path. It explicitly returns
`builder_invocations=0`, `workflow_created=false`, and
`calculation_plan_created=false`; it does not invent a CandidateSet, Owner Decision,
Model Approval, Freeze or workflow. Those are subsequent, separately authorized stages,
not side effects of importing a structure. The synthetic regression proves Planner and
Builder dispatch are not called and that exactly one structure registration occurs.

## Generated-structure route

The generated route passes the #258 registrar callable to #263's
`execute_model_recipe(..., structure_artifact_registrar=...)` entry point and uses the
Builder output directory as its custody root. The #263 implementation calls the selected
registered Builder once, writes the exact original bytes and complete versioned custody
Mapping envelopes, independently validates them, and calls the registrar exactly once.
ProjectPipeline consumes the Builder's returned ObjectRef and confirms the same
registry record/path/bytes before downstream candidate processing. Before invoking the
Builder it also requires the ModelRecipe's Project ID, Run ID and target ID to exactly
match the active Run Manifest and current immutable one-target Selection; a mismatch
blocks before Builder invocation or Artifact registration. No second structure
staging/copy or `register_derived_artifact` path is used.

## Verification

The focused Issue #264 workflow runs adapter, registrar and ProjectPipeline synthetic regressions on Linux and native Windows (legacy UTF-8 mode), and compiles the affected modules. Passing status is claimed only from workflow evidence on the final integrated HEAD.
