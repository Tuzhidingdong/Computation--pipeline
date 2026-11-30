# Source Artifact Custody Bridge (Issue #104)

## Purpose and ownership

This is a Pipeline-side adapter over the existing Data_analysis Artifact APIs. It does not create an Artifact registry, local Artifact store, event ledger, or evidence database. **Data_analysis remains the sole owner of Artifact IDs, Artifact records, original-byte storage, and registry integrity checks.**

The adapter's only Pipeline-owned persistence is the source descriptor and ArtifactRef linkage in the existing Project Run directory:

- `source_artifact_refs.json`
- each source descriptor has a canonical JSON SHA-256;
- the sidecar has a canonical JSON SHA-256;
- records bind the source record ID + original byte SHA-256 to the Data_analysis Artifact ID and the existing EvidenceRef.

The sidecar is Project Run provenance, not a second Artifact registry. It does not assign Artifact IDs or store source bytes.

## Pinned Data_analysis API

The production factory `production_data_analysis_api()` only binds the reviewed public API after verifying the installed source files' Git blob SHA-1 values and public signatures.

| Item | Pinned value |
|---|---|
| Repository | `Tuzhidingdong/Data_analysis` |
| Branch at review | `integration/003-unified-baseline-20261130` |
| Commit | `613fcf6d0e6fad5d78b158d813c8ffa9a0e8d764` |
| `src/data_analysis/register.py` blob | `1fb0c439335934825f66d269a3d675258a671a24` |
| `src/data_analysis/artifact_store.py` blob | `925a565290801633bb861b6e9546446529307f49` |
| Python module `data_analysis.__version__` | `0.1.0` |
| Distribution `scientific-data-analysis` | `0.3.0` |
| Adapter API contract | `public-artifact-api/1.0.0` |

The public functions used are:

```python
data_analysis.register.register_inputs(
    project_root, input_path, *, source_class="unknown", received_from=None
)
data_analysis.artifact_store.load_artifact_record(project_root, artifact_id)
data_analysis.artifact_store.resolve_artifact_path(project_root, artifact_id)
data_analysis.artifact_store.open_artifact(project_root, artifact_id)
```

The code requires the public call signatures:

- `register_inputs(project_root, input_path, *, source_class, received_from)`
- `load_artifact_record(project_root, artifact_id)`
- `resolve_artifact_path(project_root, artifact_id)`
- `open_artifact(project_root, artifact_id)`

The distribution version and module version are both reported; they are not silently treated as the same version. The factory rejects missing modules, source-blob mismatches, or changed signatures. Tests may inject a `DataAnalysisAPI`; that seam is marked synthetic and does not satisfy the production API verification.

## Callable contract

Public module:

```python
from pipeline_contracts.scientific_planning.structure_sources.artifact_custody import (
    ProjectRunContext,
    production_data_analysis_api,
    register_cod_entry,
    register_source_bytes,
    read_verified_source_artifact,
)
```

### Project context

`ProjectRunContext` requires:

- the existing Pipeline `project_id` and `project_run_id`;
- the owning Data_analysis project root;
- the existing Pipeline Project Run root, including its retained `manifest.json`.

Both roots must exist and must not be symlinks. The Data_analysis project root is passed only to Data_analysis APIs. The Pipeline Project Run root is where source descriptor references are stored.

### Register COD source bytes

`register_cod_entry(entry, query_context=..., project_context=..., api=...)` consumes the existing COD `CODEntry` shape and registers **the original `entry.cif_bytes`**. It does not serialize ASE atoms, parse/rewrite the CIF, or substitute `structure_bytes`.

The source descriptor retains:

- COD record ID and original CIF URL;
- query ID, canonical filter hash, and query URL when present;
- retrieval timestamp and CIF HTTP receipt;
- original byte SHA-256 and byte count;
- CC0 license name, SPDX identifier and license URL;
- COD source metadata / bibliography;
- the original COD EvidenceRef candidate ID, locator and candidate source hashes (kept explicitly as a candidate, not misrepresented as the post-registration EvidenceRef);
- Data_analysis Artifact ID, format and source class;
- exact pinned Data_analysis repository / commit / API and blob identifiers.

After Data_analysis returns the authoritative Artifact ID, the adapter constructs the existing `pipeline_contracts.models.EvidenceRef/1.0.0` shape with `source_artifact_ids=[artifact_id]`, `source_hashes={artifact_id: original_cif_sha256}`, and the original `source_locator`. The sidecar stores both the upstream candidate and this Artifact-bound EvidenceRef; the latter is what `as_fragment_evidence_ref()` returns.

Generic source entries may use `register_source_bytes(...)` with explicit source URI, filename, format, record ID, retrieval timestamp, license, query context and Project Run context.

### Register -> resolve -> open -> independently verify

The sequence is:

1. Stage the exact input bytes into a unique temporary directory outside the Data_analysis project root and reserved registry/derived paths. The staging file is bounded and the temporary directory is cleaned on exit, including exceptions.
2. Call Data_analysis `register_inputs` with the supported source class. Original data is not registered via `register_derived_artifact`.
3. Require exactly one Artifact ID and no registration failures for this single-file call.
4. Call `load_artifact_record(project_root, artifact_id)` and verify record identity, recorded SHA and size.
5. Call `resolve_artifact_path(project_root, artifact_id)` only as a consistency/safety check.
6. Re-open the bytes with Data_analysis `open_artifact(project_root, artifact_id)`, then independently recompute SHA-256 and byte count and compare both with the record and caller's optional expected SHA.
7. Return `VerifiedSourceArtifact`, including the exact bytes and explicit read-back verification fields.

The resolved path is never returned as the Artifact identity and is never used as the byte-reading authority. Consumers must carry the Artifact ID + SHA and call the Data_analysis API again when they need to open it.

### Existing downstream references

`VerifiedSourceArtifact.as_model_recipe_object_ref()` emits the existing strict `DataAnalysisArtifact` ObjectRef fields:

```json
{
  "object_type": "DataAnalysisArtifact",
  "object_id": "ART-...",
  "schema_version": "1.0.0",
  "sha256": "..."
}
```

`as_fragment_source_ref()` emits the #97 FragmentRecord source shape. Its `path` is obtained only from Data_analysis `resolve_artifact_path(project_root, artifact_id)`, after checking that the result is a regular path contained in the owning Data_analysis project; it is never accepted from the caller. The adapter then reopens by Artifact ID through `open_artifact` and verifies the record SHA/size and returned bytes before exposing the path. #97 can therefore perform its own SHA-256 file read while Artifact identity remains the Artifact ID + SHA-256, not the path.

The typed `VerifiedSourceArtifact` exposes `artifact_id`, `data` / `content_bytes`, `sha256`, `byte_size` / `size_bytes`, `format_id`, `format_metadata` / `format`, `source_class`, `resolved_artifact_path` / `path`, the actual verified `artifact_record` / `verified_record_metadata`, `artifact_ref`, `source_evidence_ref`, the source descriptor and explicit read-back receipt. The `as_structure_candidate_artifact_ref()`, `as_fragment_source_ref()`, `as_fragment_evidence_ref()` and `as_candidate_fragment_source_ref()` helpers emit the existing #97 source/evidence shapes separately (the Candidate fragment source schema is narrower than FragmentRecord.source).
 
The callable is available to the existing source resolution route without editing the resolver, Planner, Registry, Manifest or shared Builder files in this isolated lane. The integration hook is: pass the raw CODEntry and its exact query context to `register_cod_entry`; use the returned verified path only as the #97 FragmentRecord source locator, and pass the Artifact ID + SHA and EvidenceRef through the existing `source_artifact_refs` / FragmentRecord handoff. No ModelRecipe production status is promoted by successful custody registration.

## Idempotency and failure behavior

The source-reference key is the canonical SHA-256 of `{source_record_id, source_sha256}`. Within one Project Run, a repeated identical pair re-opens and re-verifies the existing Artifact ID rather than registering another Artifact. Immutable identity conflicts (record type/ID, source URI, format, license, byte SHA/size, source class or incompatible EvidenceRef identity) are rejected. A changed query/filter or retrieval observation with the same immutable source identity is appended to that same sidecar entry with its own canonical SHA-256; the original descriptor and first retrieval receipt remain intact.

The adapter fails closed for malformed metadata, a missing Project Run, symlinked roots, oversized source bytes, unsafe filenames, failed/partial registrations, unknown Artifact IDs, wrong expected SHA, tampered data and invalid/tampered sidecar hashes. It never modifies Data_analysis registry records. If Data_analysis registration succeeds but the Pipeline sidecar write fails, the error explicitly reports the orphaned verified Artifact ID so an operator can reconcile it; it is not disguised as a complete handoff.

## Verification

`tests/scientific_planning/structure_sources/test_artifact_custody.py` contains explicitly labelled `SYNTHETIC_TEST` tests using an injected file-backed API shim. It covers exact byte preservation, ModelRecipe / FragmentRecord reference shapes, hashed sidecar provenance, idempotent re-entry, COD metadata handoff, unknown ID, wrong SHA, tampering, symlink rejection, malformed query/EvidenceRef/source metadata, missing Project Run context and interrupted staging cleanup.

An optional real-API test runs only when the exact pinned Data_analysis source blobs and public signatures are installed. Otherwise it reports a `REAL_API_ENVIRONMENT_BLOCKER` skip; synthetic tests are not represented as real API acceptance. No Data_analysis repository files are changed by this Pipeline PR.

No chemistry inference, fragment extraction, geometry building, energy calculation, scientific approval, DFT/HPC/Slurm execution, or operation promotion is performed by this adapter.
