# Provenance-backed lattice reference resolver 1.0.0

## Scope

The resolver supplies a deterministic elemental bulk-lattice reference for finite-cluster planning. It does not construct a cluster, assemble a catalyst, approve scientific parameters, or run a calculator. A returned value is a source-backed reference, not automatically a project DFT-optimized value.

Public module:

`pipeline_contracts.scientific_planning.structure_sources.lattice_reference`

Public API:

```python
from pipeline_contracts.scientific_planning.structure_sources.lattice_reference import (
    LatticeReferenceRequest,
    resolve_lattice_reference,
    cache_cod_lattice_entry,
    load_cod_lattice_cache,
    refresh_cod_lattice_cache,
    validate_lattice_reference_result,
)
```

## Planner-facing request

`LatticeReferenceRequest` accepts:

| Field | Meaning |
|---|---|
| `element` | Explicit elemental symbol, e.g. `Cu`; compounds are not accepted by this elemental resolver |
| `crystal_structure` | Explicit structure/prototype, e.g. `fcc`, `bcc`, `hcp`; exact match required |
| `phase` | Explicit named phase/polymorph; exact normalized match required |
| `temperature_kelvin` | Optional requested temperature; a source must record a compatible temperature |
| `temperature_tolerance_kelvin` | Explicit numeric tolerance, default 2 K |
| `method_context` | Optional method identity map; computed bulk values must match it when supplied |
| `target_constructor` | Optional downstream constructor identifier; an ASE default is accepted only for an explicitly registered constructor/structure pair |
| `requires_single_lattice` | Whether the downstream constructor requires a single cubic scalar; non-cubic cells remain candidates only when false |

The element is not enough to resolve a lattice. When neither `crystal_structure` nor `phase` is supplied, the result is `PENDING` with `EXPLICIT_CRYSTAL_STRUCTURE_OR_PHASE_CONTEXT_REQUIRED`. The resolver does not assume the common/ambient phase. The request contract has no lattice-value field; unknown keys such as `lattice_constant_angstrom` are rejected.

## Source priority

Candidates are retained with source priority and complete provenance. The selected result is the sole candidate at the highest available priority; ties are never broken by record order or numeric value.

| Priority | Source type | Meaning |
|---:|---|---|
| 10 | `PROJECT_REGISTRY_REFERENCE` | Existing explicit project Registry entry with source SHA |
| 10 | `APPROVED_PROJECT_DECISION` | Project decision with explicit approved status and approval reference |
| 10 | `COMPUTED_BULK_REFERENCE` | Already computed compatible bulk structure with Artifact ID, structure SHA and method context |
| 20 | `COD_EXPERIMENTAL_REFERENCE` | Experimental COD record, not a DFT result |
| 30 | `ASE_REFERENCE_STATE_DEFAULT` | Versioned ASE elemental reference-state data, only when the requested structure matches exactly |

Project-reference input records must contain `source_type`, `record_id`, `element`, `crystal_structure` and/or `phase`, a full `lattice_parameters` map, explicit `length_unit` and `angle_unit`, and `source_sha256`. Existing `evidence_ref`, `evidence_ref_id` and `source_artifact_ids` fields are retained in the resulting source provenance; the resolver does not create replacement evidence identities. A computed reference additionally requires `artifact_id`, `structure_sha256`, and method context when the request is method-scoped. An approved decision additionally requires `decision_status=APPROVED` (or `FINAL_APPROVED`) and `approval_ref`. A decision field being present is not approval.

Any project reference marked with an LLM origin is rejected. The resolver never accepts an LLM-generated lattice value as authoritative.

## COD qualification

The explicit `refresh_cod_lattice_cache(element, cache_dir, max_records<=20)` operation reuses the existing `CODDiscoveryClient` and `CODClient`; their bounded HTTP behavior and request spacing remain the transport implementation. Refresh is not called from the Planner.

A COD record is retained as a lattice candidate only when:

1. the record is a COD experimental structure with the original CIF bytes available;
2. the CIF SHA-256 and byte count match the source descriptor;
3. the parsed composition contains only the requested element;
4. the CIF formula check is not `MISMATCH`;
5. the existing parser reports `disorder_status=ORDERED`;
6. the full cell is finite and valid; and
7. requested structure, phase and temperature fields are explicitly present and compatible.

The resolver does not infer a crystal prototype from a space-group number alone. COD space-group metadata is retained, but it is not a substitute for an explicit structure/prototype field. Missing phase/structure metadata is therefore not a match. A requested temperature cannot match a source whose temperature is unknown.

COD attribution is retained from the source descriptor, including database, COD record ID, canonical CIF URI, retrieval receipt/time, CC0 license metadata, original CIF SHA-256, parser version and optional verified external Artifact reference. The query receipt is also retained when the cache refresh operation supplied one.

## ASE reference-state behavior

ASE is consulted lazily and only after the project and COD source tiers. The requested `crystal_structure` must match ASE's recorded elemental `reference_states` symmetry. ASE reference states do not identify a named thermodynamic phase or reference temperature; requests containing either constraint are not matched by ASE. The ASE package version and exact reference-state data are included in provenance.

For hcp reference-state entries, both `a` and the recorded `c/a` ratio are required and are represented as `a=b`, `c=a(c/a)`, and `alpha=beta=90°`, `gamma=120°`. No ideal `c/a` is inserted when the dataset lacks one. Unsupported symmetry metrics remain unresolved rather than guessed.

## Constructor compatibility

When `target_constructor` is supplied, constructor compatibility is checked against the requested/reference crystal structure before any source can be selected. The initial explicit map follows the ASE constructor documentation:

| Constructor | Accepted bulk structure |
|---|---|
| `FaceCenteredCubic` / `FaceCenteredCubicFactory` | `fcc` |
| `BodyCenteredCubic` / `BodyCenteredCubicFactory` | `bcc` |
| `SimpleCubic` / `SimpleCubicFactory` | `sc` |
| `Octahedron` | `fcc` |
| `wulff_construction` | `fcc`, `bcc`, `sc` |

Unknown constructor names (including `Icosahedron` and `Decahedron` until a source-backed mapping is agreed) do not receive ASE reference-state defaults. This is intentional: a constructor accepting a numeric `latticeconstant` does not, by itself, establish which bulk prototype/phase that value represents. Higher-priority project/COD sources are also checked against any registered constructor map.

If `requires_single_lattice=true`, a candidate is usable only when its complete cell is conventionally cubic and yields a scalar `lattice_constant_angstrom`. Non-cubic cells are recorded as rejected with an explicit reason; they are never averaged or collapsed.

## Cell representation and units

Every candidate carries the complete cell:

`a,b,c` in Å and `alpha,beta,gamma` in degrees.

The only accepted explicit length conversions are Å/angstrom, nm, pm and bohr; angle units are degree or radian. The unit is supplied by the source record and is never guessed. Non-cubic cells are not collapsed into one scalar. `lattice_constant_angstrom` is populated only when all three lengths agree within numerical tolerance and all three angles are 90 degrees; otherwise it is null.

ASE's own lattice documentation distinguishes cubic, tetragonal, orthorhombic, triclinic, monoclinic and hexagonal parameter sets. The result preserves those metrics for downstream constructor compatibility checks instead of coercing them into one number.

## Result contract: LatticeReferenceResult/1.0.0

The JSON Schema is `docs/architecture/schemas/lattice-reference-result.schema.json`.

Top-level fields:

- `status`: `RESOLVED`, `AMBIGUOUS`, or `PENDING`;
- `selected_reference`: non-null only for one candidate at the highest available source priority;
- `candidates`: deterministic source-priority / candidate-ID ordered candidate set;
- `rejected_candidates`: source IDs and machine-readable mismatch/quality reasons;
- `pending_reasons`: unresolved context/source/ambiguity reasons;
- `requires_explicit_resolution`: true only when the result is ambiguous and the request says a single lattice is required;
- `provenance`: resolver version, source priority rule, input/source/pinned snapshot SHA-256s, COD cache record hashes, ASE version, `network_accessed=false`, cache mode and result SHA-256.

When several candidates share the highest available priority, status is `AMBIGUOUS` and no value is selected. With `requires_single_lattice=false`, the full candidate pool remains usable for planning without forcing a decision; when true, `requires_explicit_resolution=true`. Construction code must still check whether its selected operation can consume the complete cell or requires a cubic scalar.

`validate_lattice_reference_result` checks the schema identity, state/selection consistency and result SHA-256.

## Offline cache and immutable provenance

`cache_cod_lattice_entry` writes:

- original CIF bytes at `cif/<cif_sha256>.cif`;
- an immutable source/provenance record at `records/<cod_id>-<cif_sha256>-<cache_record_sha256>.json`.

Both are content-addressed and immutable: an existing path is reused only when the exact bytes match; differing content raises an integrity error. Re-fetching identical CIF bytes with a different retrieval/query receipt adds a separate immutable provenance record instead of overwriting the earlier observation. Cache read-back rechecks record SHA, CIF SHA and byte count. Local absolute paths are not used as data identities. If a verified Artifact reference is already available, it may be passed as `artifact_ref`; an existing Pipeline `EvidenceRef` can be passed as `evidence_ref`. The latter is checked against the original CIF SHA and Artifact ID, then preserved in the candidate source record. For the #104 custody adapter, pass `verified.as_structure_candidate_artifact_ref()` and `verified.as_fragment_evidence_ref()`. The cache remains a cache, not a second Artifact registry.

`resolve_lattice_reference` reads only explicit input records and/or this cache. It never makes a network call. No cache or unavailable COD records produce a pending/rejected-source result, not a fabricated lattice value. Reproducibility is bound to the request, source snapshot and optional caller-pinned data snapshot SHA.

## Limitations and remaining science decisions

- This resolver handles elemental bulk references only; alloy ordering and compound prototypes are outside scope.
- COD records without explicit phase/structure context cannot be promoted to a matching prototype merely from composition or space group.
- A COD experimental value, an ASE reference-state value and a project-computed value retain distinct semantics; none is silently relabeled as a project PBE value.
- A project owner must supply and approve project Registry/decision records; this code does not create approvals.
- The finite-cluster constructor must decide which complete cell metrics it supports. A non-cubic cell is returned intact, but is not automatically converted for a constructor that only accepts one cubic lattice constant.
- This issue provides no cluster building, complete catalyst assembly, DFT, HPC, approval or freeze.

## Upstream references

- COD REST API: https://wiki.crystallography.net/RESTful_API/
- ASE lattice parameters and crystal families: https://docs.ase-lib.org/ase/lattice.html
- ASE bulk reference-state construction: https://docs.ase-lib.org/ase/build/build.html
- ASE nanoparticle/cluster constructor structure contracts: https://docs.ase-lib.org/ase/cluster/cluster.html
