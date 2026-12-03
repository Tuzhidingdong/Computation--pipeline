# Data_analysis Canonical Artifact Read-back Facade v1.0.0

**Pipeline facade:** pipeline_contracts.data_analysis_artifact_readback.read_data_analysis_artifact  
**Provider owner:** Tuzhidingdong/Data_analysis  
**Authoritative Provider implementation reference:** 2a167cd0a432e1925b657e34d9be0e27ad15d0f3  
**Provider PR:** https://github.com/Tuzhidingdong/Data_analysis/pull/25  
**Pipeline baseline:** #176 exact HEAD 58d4ec28dc9e6775768e0125db36214556ce5cbb

## Pin discrepancy resolved

The two revisions cited by the downstream work are not equivalent:

- #176 records Data_analysis PR #25 at 2a167cd0a432e1925b657e34d9be0e27ad15d0f3.
- #287 cites 1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11.

At 1edf2d28, data_analysis.artifact_store exposes resolve_artifact_path(project_root, artifact_id), but it does not expose load_artifact_record or open_artifact. At 2a167cd0, all three public operations exist. The current Data_analysis #25 branch head observed during this task is 7db1b0ab9ecc3270603f5456c7f554475ec98f1a; it is three commits ahead of 2a167cd0 and retains the same three operations. The canonical compatibility pin for the #176 stack is therefore 2a167cd0, not 1edf2d28.

This is a source/interface audit, not a claim that the Provider PR is merged or that a private live checkout is available. The existing Pipeline dynamic import does not prove which Git SHA is installed at runtime. Environments must install the declared Provider revision explicitly; missing API functions are reported as a typed capability blocker.

## Provider-owned public API

The authoritative module is data_analysis.artifact_store:

    load_artifact_record(project_root: str | Path, artifact_id: str) -> dict
    resolve_artifact_path(project_root: str | Path, artifact_id: str) -> Path
    open_artifact(project_root: str | Path, artifact_id: str) -> Iterator[BinaryIO]

The Provider owns Artifact ID validation, canonical record lookup, managed storage resolution, path containment, symlink checks, read-only opening, and registered SHA/size verification. open_artifact loads the canonical record, resolves the path through the Provider resolver, opens with read-only/no-follow flags where supported, checks file identity/size/SHA, rewinds, and yields the binary stream. For external_managed_reference, the Provider requires an explicitly read-only access mode and resolves the relative path under its declared storage root.

Pipeline must not inspect registry/artifacts/*.json, query a Provider database, reconstruct a path from an Artifact ID, or fall back to an ArtifactRef URI when an official API rejects an Artifact.

## Pipeline facade

    read_data_analysis_artifact(
        artifact_id,
        *,
        project_root,
        api=None,
        expected_sha256=None,
        expected_size_bytes=None,
        expected_format_id=None,
        expected_source_class=None,
        expected_parent_artifact_ids=None,
    ) -> DataAnalysisArtifactReadBack

The facade uses the Provider's canonical record reader, read-only byte stream and path resolver. It verifies:

- exact Artifact ID and schema version;
- canonical SHA-256 and byte size against the independently streamed original bytes;
- format ID and source class;
- parent Artifact IDs, including conflicts between Provider parentage fields;
- safe local project containment or Provider-declared read-only external storage containment;
- a stable record across the read-back transaction;
- optional consumer-supplied SHA/size/format/source-class/parentage expectations.

The typed result exposes the canonical record, digest/size evidence, resolved path, safe locator evidence, open_bytes(), and explicit read_bytes(). Large files should be streamed; read_bytes(max_bytes=...) is available when the caller intentionally needs an in-memory copy.

Missing Provider callables raise DataAnalysisArtifactCapabilityError with status BLOCKED_CAPABILITY and the missing capability names. Unknown IDs, malformed records, unsafe locators, changed records, metadata mismatches and corrupted bytes raise DataAnalysisArtifactVerificationError with a stable code. No fallback registry or local metadata store is created.

## Downstream coordination

- #286 / PR #297: use this facade for both already-registered Artifact intake and register -> independent read-back of new local results. Keep standalone imported results JobRecord-free.
- #287 / PR #292: use the same facade for input, derived output, visualization and report Artifact re-resolution before bundling.
- #288: keep a typed BLOCKED_CAPABILITY when the configured runtime does not expose the required official Provider APIs. Do not treat a synthetic adapter double as live acceptance.

This PR does not modify those branches. It publishes the common adapter contract for their owners to consume.

## Verification boundary

The focused tests in tests/test_data_analysis_artifact_readback.py use a synthetic API double to exercise the Pipeline contract, expected metadata checks, path escape, corrupted bytes, read-only external locators, changed records, and missing methods. They are synthetic contract tests only.

The opt-in live Provider test must actually import and call the exact pinned private Data_analysis checkout. If that checkout or revision is unavailable, live acceptance is BLOCKED/NOT_RUN. Hosted CI cannot claim a live Provider pass from these synthetic tests.
