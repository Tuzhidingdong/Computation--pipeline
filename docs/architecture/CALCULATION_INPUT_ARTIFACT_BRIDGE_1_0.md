# CalculationInput → Data_analysis Artifact bridge 1.0

## Ownership

The CalculationInput backend owns technical parsing, linting, deck generation,
input identity and its SHA-256. The prepared-input package writer freezes those
bytes together with the CalculationInput record, plan digest and dependency
files. Artifact custody remains owned by the existing Data_analysis Artifact
Registry.

This bridge is the only Pipeline-side adapter between a prepared calculation
input package and the existing Data_analysis public registration/read-back API.
It does not create a second registry or a parallel custody store.

## Registration contract

Call `register_prepared_calculation_input_handoff` with the immutable writer
result, explicit Project/Run/target identifiers, the existing Data_analysis
API facade and its project workspace.

Before the first registry write the bridge:

1. Reopens `handoff_manifest.json` and checks its file SHA and canonical
   `manifest_sha256`.
2. Confirms the supplied manifest equals the immutable manifest file and that
   the handoff still says `PREPARED_NOT_REGISTERED`.
3. Reopens and hashes the CP2K `.inp`, `calculation_input.json`, every
   dependency file, and the full package inventory. Missing, extra, symlinked,
   stale or modified files fail closed.
4. Verifies the referenced source-structure Artifact by calling the existing
   Data_analysis `read_artifact_record` and `resolve_artifact_path`; it does
   not register a duplicate structure.
5. Calls Data_analysis `register_inputs` once for the package directory.
   Every package member becomes an Artifact under the existing Data_analysis
   registry. The source class is `other`, because the pinned upstream
   source-class vocabulary has no dedicated calculation-input class; package
   role, Plan SHA, handoff id, Project/Run/target and source-structure identity
   are retained in explicit metadata/provenance.
6. Reads every returned Artifact record and resolves its stored path again.
   The bridge requires exact relative-path inventory, size and SHA equality
   with the immutable package files before it returns an ObjectRef.

The bridge uses a namespaced `received_from` marker that is deterministic for
the Project/Run/target, handoff id, manifest SHA, Plan SHA, input SHA, source
Structure Artifact and dependency SHA list. Repeating the exact registration
reuses the existing Artifacts only after read-back verification. An incomplete
or conflicting registration is reported as a conflict; it is never silently
overwritten.

## Returned projection

The result contains canonical four-field Data_analysis ObjectRefs for the
input deck, CalculationInput JSON record, package manifest and each dependency.
It also returns a CalculationInput projection whose `file.artifact_id` points
to the newly registered input Artifact, and whose file SHA/size remain those of
the prepared bytes.

The immutable package is never rewritten after registration. Its on-disk
manifest remains `PREPARED_NOT_REGISTERED`; the bridge result separately
reports `REGISTERED` or `REUSED` and includes the Artifact ObjectRefs.

## Safety boundary

Registration proves technical byte custody only. It does not:

- assert that the calculation method or scientific model is scientifically valid;
- create Owner approval, ModelApproval or Freeze;
- set `execution_authorized` to true;
- request user confirmation or submit to Slurm/HPC;
- change the input backend's parser/linter result.

The returned projection always keeps `execution_authorized=false`,
`scientifically_approved=false` and `owner_approval_status=NOT_REQUESTED`.
Submission remains with the existing authorized execution lifecycle.

## Live upstream acceptance

The dedicated Issue 256 Linux/Windows workflow checks out the exact pinned
Data_analysis commit `6a970132ae2c64e5d939970b5bd49bfb1af5480d` and runs both the
existing Structure Artifact bridge tests and the CalculationInput handoff
tests against that real public API. Because Data_analysis is a separate
private repository, the Pipeline repository must provide a read-only Actions
secret named `DATA_ANALYSIS_READ_TOKEN` with contents-read access to
`Tuzhidingdong/Data_analysis`. The workflow fails explicitly when this
credential is absent; it does not silently replace the live integration with
the directory-capable test double.
