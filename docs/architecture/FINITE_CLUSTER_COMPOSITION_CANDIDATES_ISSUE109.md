# Finite-cluster composition and ASE candidate registry — Issue #109

## Purpose and boundary

This module supplies the deterministic Python layer between an explicit source claim and finite-cluster geometry alternatives. It does not infer missing science, generate coordinates, select a preferred shape, assign alloy sites, assemble a supported catalyst, or run a calculator.

The code is additive on the integration baseline and leaves the existing finite-cluster Builder and the PR #103 branches unchanged.

## Public API

Module: **pipeline_contracts.scientific_planning.finite_cluster_candidates**

### 1. Parse one source-backed formula claim

~~~python
from pipeline_contracts.scientific_planning.finite_cluster_candidates import parse_source_formula_claim

claim = parse_source_formula_claim({
    "formula": "Cu13",
    "scope": "cluster",
    "source_field": "cluster_formula",
    "evidence_ref": {
        "evidence_id": "evidence-001",
        "source_sha256": "<64-character SHA-256 of source bytes>",
        "locator": {"kind": "paragraph", "value": "paragraph=17"},
    },
})
~~~

The formula literal is retained verbatim. Parsing is delegated to pymatgen.core.Composition(..., strict=True); each parsed symbol is checked through pymatgen.core.Element. Counts must be positive integers. A parsed record preserves normalized composition, total count, atomic-number-ordered element symbols, evidence ID, source SHA, source locator, source field and parser version.

The scope is required and normalized only to one of:

- **cluster** — the finite cluster component;
- **support** — a support component;
- **complete_model** — the complete supported model.

These scopes are independent records. The module never merges the complete Cu-20 / SnCu-20 model composition into a Cu13 cluster claim. Only a record explicitly scoped as cluster can enter geometry enumeration.

Element-only mentions such as Cu remain PENDING / ATOM_COUNT_NOT_EXPLICIT. Conflicting or multiple formula-like tokens in a source text remain pending rather than selecting one. Invalid symbols, malformed formula syntax, duplicate element groups, malformed EvidenceRefs and absent source hashes are reported as invalid/pending with a reason; they do not produce counts.

For text extraction, use extract_source_formula_claim(source_text, scope=..., evidence_ref=...). The extractor intentionally accepts only a single unambiguous formula-like token. The caller must supply an upstream EvidenceRef with exact source SHA-256 and a locator (paragraph, table cell, TOML line, etc.); the function does not invent a source location or claim to hash a source file it did not read.

### 2. Enumerate exact-count ASE candidates

~~~python
from pipeline_contracts.scientific_planning.finite_cluster_candidates import enumerate_ase_cluster_candidates

result = enumerate_ase_cluster_candidates(claim)
candidate_set = result["candidate_set"]
~~~

The bounded parameter spaces call the public ASE APIs directly:

| ASE constructor | Bounded parameters | Candidate geometry family |
|---|---|---|
| ase.cluster.Icosahedron | number_of_shells | icosahedron |
| ase.cluster.Decahedron | p, q, r | decahedron |
| ase.cluster.Octahedron | length, cutoff, alloy=False | octahedron, cuboctahedron or truncated-octahedron family |
| ase.cluster.wulff.wulff_construction | explicit surfaces, surface energies, target count, lattice structure and rounding | Wulff |

Each attempted ASE constructor is inspected after it returns. A candidate is retained only when both the actual returned atom count and the exact unary composition match the source formula. Rejected constructor parameter tuples and reason codes remain in the candidate-set record. Enumeration limits are explicit, bounded and recorded; reaching a cap marks the result truncated rather than claiming the unvisited parameter space is empty.

For fixed-count constructor probing without an approved lattice reference, ASE receives a clearly labelled unit lattice scale of 1.0 solely to evaluate the constructor's atom-count parameterization. No coordinates are exported, and this scale is never projected as a physical lattice constant or ModelRecipe parameter. If a source-backed lattice reference is supplied, its EvidenceRef and SHA are retained. Wulff enumeration requires complete explicit surface/energy/structure/rounding inputs plus a source-backed lattice reference, because its atom count depends on those physical settings; no Wulff default is guessed.

### 3. Shape and alloy behavior

With no shape constraint, all exact-count candidates found inside the declared ASE parameter bounds are retained and shape_resolution.status = UNRESOLVED. The registry has an empty selected_candidate_ids list; it does not rank, approve or pick a first candidate.

A supplied shape constraint must itself have an EvidenceRef. It filters the supported ASE candidates to the named constructor/family but still leaves selection unresolved. An unsupported or unproven shape is returned as an input issue.

A multielement formula such as Cu12Sn is parsed and retained as an alloy composition with an atomic-number-ordered element set. The unary ASE geometry route is not called. The result is ALLOY_ORDERING_UNRESOLVED with an explicit alloy_site_ordering uncertainty slot. No Cu/Sn occupancy, surface segregation or site assignment is generated.

### 4. Candidate-set identity and handoff

The serialized finite_cluster_candidate_set/1.0.0 includes:

- composition literal, normalized formula/composition and atom count;
- source EvidenceRefs, source SHA-256 and source locator;
- ASE and pymatgen versions;
- constructor names, exact parameters, geometry family and actual ASE atom count;
- candidate IDs and content SHA-256 fingerprints, plus the candidate-set identity;
- enumeration limits, rejected constructor attempts, truncation and unresolved slots;
- explicit scientific_approval: false.

validate_finite_cluster_candidate_set validates the schema and recomputes the candidate and registry fingerprints.

build_planning_handoff provides:
- strict-schema-compatible ComponentPlan source_facts, parameter_sources and uncertainty_slots;
- a separate typed reference with semantic role FINITE_CLUSTER_GEOMETRY_CANDIDATES;
- a ModelRecipe DAG input reference carrying candidate IDs but an empty selected-ID list.

**Contract separation:** PR #103's CandidateSpace v1.0.0 contains topology options and electronic-state options, not geometry-shape alternatives. This implementation intentionally does not insert geometry candidates into topology_options or mutate PR #103. The geometry registry remains a separately versioned sidecar for #112 to connect as a typed DAG input/output. The existing ModelRecipe schema and unary ASE Builder remain unchanged.

## Reuse and dependencies

- pymatgen.core.Composition and pymatgen.core.Element perform strict formula and element validation. Pymatgen was already an optional dependency in pipeline_contracts/model_plugins/structure/requirements.txt; no new chemistry parser or dependency family is introduced.
- ASE's existing native Icosahedron, Decahedron, Octahedron and wulff_construction APIs perform cluster shape construction/count evaluation. No geometry algorithm is copied or reimplemented.
- The existing build_finite_metal_cluster Builder remains unary and still requires a separately provided source/approved lattice constant and explicit construction parameters. This issue does not make the Builder accept an alloy.
- Focused CI pins ASE to 3.30.0, uses the project's existing pymatgen minimum (at least 2024.1), and records the exact installed package versions in the acceptance artifact.

## Validation

The focused test suite covers two project-neutral, real-ASE geometry fixtures: Cu13 icosahedron candidates and Au13 cuboctahedron candidates (ASE Octahedron length=3, cutoff=1). The Au13 fixture verifies a second element, a different geometry family, exact constructor output count/composition, source provenance, deterministic IDs/fingerprints, shape filtering without selection, and schema read-back. Additional tests cover invalid symbols/formulas; element-only and ambiguous source text; explicit source scopes and scope separation; Cu/Sn alloy handling; evidence SHA/locator preservation; bounded unsupported counts; version-sensitive fingerprints; and ComponentPlan/ModelRecipe handoff projection.

The hosted acceptance workflow writes both the synthetic Cu13 icosahedron candidate registry and the Au13 cuboctahedron candidate registry, alongside exact dependency-version evidence. These fixtures validate API behavior only and do not represent a real CORR geometry or scientific decision.

## Explicit non-goals

- No coordinates or full structure are emitted by this candidate-count registry.
- No Cu/Sn site ordering, atom-indexed support topology, FragmentRecord extraction or catalyst assembly.
- No physical lattice constant or vacuum default is supplied by this module.
- No geometry is selected, scientifically approved, or frozen.
- No DFT, CP2K, calculator, HPC or Slurm job is run.
- No Artifact registration or real Frozen DOCX acceptance is claimed.
