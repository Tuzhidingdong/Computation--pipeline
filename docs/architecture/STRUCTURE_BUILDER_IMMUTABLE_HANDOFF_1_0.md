# Structure Builder immutable handoff 1.0

## Purpose and dependency pins

This change closes the boundary between the registered Structure Builders introduced by
Issue #255 and the existing Structure-to-Data_analysis Artifact bridge from Issue #256.
It does not create a second Artifact registry, copy a second Data_analysis registration
implementation, change ProjectPipeline orchestration, or change scientific planning.

The implementation is based on these exact source revisions:

- Issue #250 Structure contracts and input import, carried by the Issue #255 baseline:
  **b1c40d18dd2f650e4a03075904fd492059b7efeb**.
- Issue #255 Builder registry/runtime baseline:
  **b1c40d18dd2f650e4a03075904fd492059b7efeb**.
- Issue #256 public Structure-to-Data_analysis bridge:
  **48ded9500619dbcd9a8290bbe0f6fbe1d4a024f3**.
- Pinned Data_analysis API revision used by the bridge:
  **1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11**.

Issue #263 is stacked on the exact Issue #255 head, and includes the exact Issue #256
bridge source snapshot as a second parent/dependency. Merge order remains the upstream
Issue #250 structure contract and Issue #256 bridge before integrating this handoff into
the Issue #255 Builder dispatch branch. No source branch is modified by this change.

## Public handoff objects

A successful registered Builder execution creates the same three versioned Mapping
contracts consumed by the Issue #256 bridge:

1. **StructureArtifact (structure_artifact/1.0.0)** records the original
   Builder output file. Its **sha256** and **size_bytes** are calculated
   from the exact original file bytes. **source_type** is **PIPELINE_GENERATED**.
2. **StructureValidationReport (structure_validation_report/1.0.0)** is an
   independent technical read-back report. It identifies the same original artifact and
   stores the ASE-normalized structure Mapping separately. **derived_structure_sha256**
   hashes the serialized Mapping file; **structure_fingerprint_sha256** hashes the
   normalized structure identity. These are not substitutes for the original byte hash.
3. **StructureBinding (structure_binding/1.0.0)** binds the source type,
   artifact identity, report identity, derived Mapping and fingerprint to exactly one
   Project, Project Run and target.

Each record is written once under the existing Structure custody root. Its digest excludes
only its own digest field. The raw file is copied byte-for-byte; Builder output is never
rewritten in place to create the normalized Mapping. The Pipeline reopens the raw file,
checks its size and SHA-256, checks the immutable artifact/report/binding JSON records,
checks the Mapping file digest and contents, and checks every cross-object identity link
before calling the registrar.

All technical reports retain
**scientific_validity_status=NOT_ASSESSED** and
**owner_approval_status=NOT_REQUESTED**. A successful technical read-back is
not scientific validation, approval, Owner authorization, Freeze, or permission to launch
a calculator.

## Registrar boundary

**structure_builder_runtime.register_structure_artifact** accepts only the
three complete Mapping objects and an explicit custody root. It fails closed when any
object is incomplete, stale, tampered, bound to another Run/target, or does not identify
the exact original bytes.

When passed the public Issue #256
**StructureDataAnalysisArtifactRegistrar**, it calls
**register_with_provenance** once, validates the returned provenance against
the exact artifact/report/binding, and extracts the canonical ObjectRef. The returned
ObjectRef must contain exactly these four fields:

- **object_type**: **DataAnalysisArtifact**
- **object_id**
- **schema_version**
- **sha256**: the original StructureArtifact byte SHA-256

The existing #256 registrar is still the sole registration authority. It calls the
existing Data_analysis **register_inputs** API, then independently reads back
the canonical Artifact record and resolved file. This Builder-side layer additionally
rechecks the public read-back API when it is exposed by the registrar; it never creates
or repairs registry records itself.

## Execution paths

### Sequential ModelRecipe execution

**execute_model_recipe** invokes the pinned Builder, validates the exact output
path and Builder-declared digest, independently reads the structure back, writes the
three immutable custody objects, and passes those exact mappings to the Issue #256
registrar callback. The candidate receipt records both the original StructureArtifact
identity and the separate normalized Mapping/fingerprint identities.

### ModelRecipe v1.1 DAG execution

The DAG operation runner uses the same Builder runtime and immutable custody writer.
It carries the artifact, Structure validation report, binding and custody root in an
internal handoff. The public #115 Validator remains an additional execution gate; after
it returns PASS, the registrar receives the Builder custody writer's
**structure_validation_report/1.0.0** and binding. The #115 Validator report is
not misrepresented as the Structure validation report.

### USER_SUPPLIED input

The existing Issue #250 **intake_validate_and_bind_structure** route is unchanged.
It continues to custody exact user file bytes, normalize and validate them, and bind
them to the same Project/Run/target contract with
**builder_invocations=0**. Both USER_SUPPLIED and PIPELINE_GENERATED sources
therefore use the same #256 registrar callback and canonical DataAnalysisArtifact ObjectRef
shape without regenerating or overwriting user input.

## Focused regression coverage

The focused Issue #263 tests cover:

- A generated synthetic structure entering exact-byte custody with independent source,
  normalized Mapping and fingerprint digests, followed by the real public bridge class
  and a Data_analysis API double.
- USER_SUPPLIED intake through the unchanged #250 importer with zero Builder invocations,
  using the same registrar and ObjectRef checks.
- Tampered original bytes, missing artifact fields, stale reports, altered Run/target
  bindings, modified normalized Mapping bytes and a mismatched canonical ObjectRef.
- The v1.1 DAG handoff: an unrelated public Validator PASS does not replace the versioned
  Structure validation report passed to #256.
- Existing registered synthetic Builder dispatch and the exact Cu13 descriptor scope.

The Linux and native-Windows workflow also attempts to check out the pinned private
Data_analysis source before running the focused tests. The existing Issue #256 workflow
run showed that the repository-scoped GitHub Actions token cannot read that private
repository (Repository not found on both runners). The workflow does not skip or fake
the checkout: when the dependency is inaccessible it records the checkout failure,
runs available focused regressions/compile diagnostics, and the job remains failed.
The real pinned integration test only runs when the exact checkout is present.

## Explicit non-goals

This handoff change does not repair unrelated Planner evidence-gap behavior, add generic
scientific defaults, expand any Builder's declared composition/geometry scope, execute
DFT/CP2K/HPC work, change user decisions, approve a candidate, or merge this branch.
