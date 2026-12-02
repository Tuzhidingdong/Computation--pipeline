# Issue 264 — ProjectPipeline canonical structure route

Status: integration draft. The ProjectPipeline consumer path is wired to the published #258 registrar contract. Full end-to-end completion remains gated on the producer-side #263 handoff implementation and the USER_SUPPLIED entry route being delivered by the related intake/integration work.

## Dependency stack

The independent integration branch is `feat/issue264-projectpipeline-canonical-route-20261202`.

Its initial integration commit has the following exact Git parent order:

1. PR #259 Builder dispatch base: `b1c40d18dd2f650e4a03075904fd492059b7efeb`
2. PR #251 ProjectAdapter dependency: `9ce470cd51b39498e2c9eccf207bc822e378aa6e`
3. PR #258 Structure-to-DataAnalysis registrar dependency: `48ded9500619dbcd9a8290bbe0f6fbe1d4a024f3`

The PR #251 commit is the 40-character SHA reported by GitHub PR metadata. The Issue #264 body had omitted its last `e`.

The #263 branch exists but, at the time this draft integration was prepared, it still pointed to the unchanged #259 parent `b1c40d18dd2f650e4a03075904fd492059b7efeb` and had no implementation commit/PR. Therefore #263 is not represented as an integrated parent here. It must be added as an explicit stack dependency before claiming the complete Builder handoff.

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

## USER_SUPPLIED route and remaining prerequisites

The shared #248 intake API already defines `intake_validate_and_bind_structure` with a source-type distinction between `USER_SUPPLIED` and `PIPELINE_GENERATED`; both use the same #258 registrar and preserve original bytes. A USER_SUPPLIED pipeline path must call intake → validation → Run/target binding → registrar directly and must not invoke a Builder.

That no-Builder route is not yet claimed as complete by this draft: the #260 USER_SUPPLIED package/Workflow integration and the public ProjectPipeline entry point that hands its exact ObjectRef into planning must be reconciled before final acceptance. It must not be simulated by inventing an ObjectRef or fabricating a Builder output.

## Verification

The focused Issue #264 workflow runs adapter, registrar and ProjectPipeline synthetic regressions on Linux and native Windows (legacy UTF-8 mode), and compiles the affected modules. This document intentionally does not claim a passing result until the workflow has run on the final integrated HEAD.
