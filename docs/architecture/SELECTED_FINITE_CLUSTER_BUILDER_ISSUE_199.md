# Selected finite-cluster Builder and independent read-back boundary

## Purpose and status

This module connects one already-selected finite-cluster geometry candidate to the existing public ASE Builder and an independent read-back Validator. It is not a candidate generator, geometry selector, scientific decision maker, or second ASE implementation.

The normalized boundary is versioned as:

- `selected_finite_cluster_build_request/1.0.0`
- `finite_cluster_build_parameters/1.0.0`
- input schema: `docs/architecture/schemas/selected-finite-cluster-build-request.schema.json`

The published `FiniteClusterCandidateSet/1.0.0` and `CandidateResolutionResult/1.0.0` are consumed without changing their schemas. The raw adapter from the parameter engine / ComponentPlan interface remains `PENDING_UPSTREAM_SCHEMA_PUBLICATION`; no unpublished #197/#198 fields are guessed. Once those owners publish stable typed interfaces, an adapter can project them into this normalized request without changing Builder or Validator semantics.

## Required inputs

1. A schema-valid, SHA-valid finite-cluster candidate set.
2. The resolver's schema-valid result with the exact parent candidate-set ID and SHA.
3. Exactly one selected candidate ID; the same candidate must occur exactly once in the parent set and resolver output.
4. An existing `APPROVED_BY_USER` DecisionRecord already consumed and pinned by the Resolver. Advisory ranking, a model preference, or a pending DecisionRecord is not a selection.
5. One geometry scale with a positive finite value, explicit angstrom unit, exact geometry-appropriate meaning, and a typed EvidenceRef also present byte-for-byte in the request.
6. Exactly one candidate-bound provenance row for every generated constructor parameter. The candidate SHA and candidate field path must match exactly.
7. All source EvidenceRefs carried by the candidate set, plus any additional scale EvidenceRefs.

No Cartesian coordinate payload is accepted as an input. The count-probe's dimensionless/nonphysical ASE scale is never passed to the Builder.

## Executable applicability scope in this change

Only these two real ASE constructor paths are declared:

| Element / composition | Geometry family | ASE constructor | Scale meaning |
|---|---|---|---|
| Cu13 | icosahedron | `ase.cluster.Icosahedron` | Source-backed nearest-neighbor distance (Å) |
| Au13 | cuboctahedron | `ase.cluster.Octahedron` | Source-backed FCC lattice constant (Å) |

The declaration is a tested software integration envelope, not a scientific endorsement of either structure or parameter value. No other element, composition, count, constructor, or shape is enabled. Unsupported scope is rejected before the Builder writes output.

## Construction and provenance

The dispatcher calls `build_selected_finite_cluster_candidate` through `MODEL_PLUGIN_REGISTRY`. The adapter then dispatches the recipe to the pre-existing `build_finite_metal_cluster` operation through that same Registry; ASE's existing Icosahedron/Octahedron implementations remain the only coordinate constructors.

Per-side vacuum is materialized from the checked-in `finite_cluster_construct_cluster.v1.0.1` operation descriptor and labeled `OPERATION_DEFAULT`. It is operational padding, not scientific evidence or a bulk/periodic/CP2K setting.

The extxyz is stamped with the parent set ID/SHA, selected candidate ID/SHA, constructor and exact constructor parameters, parameter provenance, scale meaning and EvidenceRef, vacuum descriptor reference, ASE version, full source EvidenceRefs, build-request SHA, PBC semantics, and explicit not-approved / not-frozen lifecycle state. A stable candidate-derived atom ID array is written. The exact bytes are hashed after metadata is serialized.

## Independent validation

The validator is a separate registry operation. It reopens the exact extxyz output bytes, computes SHA-256 itself, and checks byte size, format, atom count, exact composition, finite Cartesian coordinates, PBC=false, embedded candidate and parent lineage, stable atom IDs, geometry-family signature, parameter units/provenance, and read-back consistency. A failed check returns `FAIL`; missing/invalid inputs return `BLOCKED`.

A successful receipt is only a structure-integrity/read-back result. It does not approve an Artifact, scientific structure, or DecisionRecord and does not Freeze anything. Lifecycle remains `PENDING_REVIEW`.

## Current integration limitation

The request boundary is intentionally explicit while the upstream parameter-candidate adapter is pending. End-to-end synthetic tests exercise the currently published candidate-set and resolver contracts against this normalized boundary; they do not claim that an unpublished #197/#198 raw object is already wired. The issue's broader source-backed parameter producer must publish its typed fields before this adapter status can be upgraded.


## CI acceptance completed

The dedicated GitHub Actions acceptance run on the PR branch completed successfully on Linux: both real ASE paths, the independent exact-byte Validator, fail-closed parameter/selection cases, changed output SHA, altered PBC, and wrong atom count/composition passed (15 pytest cases). The Registry advertises `VERIFIED_FOR_SCOPE` only for Cu13 icosahedron and Au13 cuboctahedron on Linux. This does not claim Windows/macOS acceptance or general element/shape support.

The remaining upstream adapter boundary is unchanged: the raw parameter-engine / ComponentPlan projection is still pending publication of its owned typed schema. No unpublished upstream interface is assumed.
