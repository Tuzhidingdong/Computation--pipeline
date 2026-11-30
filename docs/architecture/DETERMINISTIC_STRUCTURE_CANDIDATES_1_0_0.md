# Deterministic structure candidate engine 1.0.0

## Purpose and ownership

The module pipeline_contracts.scientific_planning.structure_candidates fills the topology gap between a validated ComponentPlan and the reviewed coordination-complex Builder. It emits bounded, explicit, unapproved topology candidates. It does not build geometry, optimize coordinates, calculate energy, validate a scientific hypothesis, or approve a model.

The public output contract is structure_candidate_set/1.0.0 at docs/architecture/schemas/structure-candidate-set.schema.json. The stable import/API is:

    from pipeline_contracts.scientific_planning.structure_candidates import (
        generate_structure_candidates,
        StructureCandidateSetModel,
    )

    result = generate_structure_candidates(
        component_plan,
        verified_fragment_records,
        candidate_space=component_plan_bound_candidate_space,
        approved_decision_records=approved_decision_records,
        limits={"max_candidates": 16},
    )

ComponentPlan is owned by Issue #96. The input is the exact ComponentPlan v1.0.0 contract, not an ad-hoc alias: identity is `plan_id` + `plan_sha256`, target identity is `target.target_id`, and only `PLANNED_UNAPPROVED` plans may proceed. The engine recomputes and verifies the canonical body SHA-256 before generating candidates. The consumed upstream schema is pinned by Git blob SHA-1 `5b2ae65e2dab4daca66061388e26fb28637db321`; the byte-for-byte test snapshot is `tests/fixtures/contracts/component_plan.schema.json`. The engine deliberately does not create a competing ComponentPlan schema or mutate #96.

ComponentPlan v1.0.0 does not contain atom-level topology. candidate_space/1.0.0 is therefore a separate, explicit input with `parent_component_plan_id` and `parent_component_plan_sha256` matching the exact validated plan. Its schema is `docs/architecture/schemas/candidate-space.schema.json`, pinned by Git blob SHA-1 `651bd6da50ea416e89496b5bc8e3dc1091c6ee93`. Every topology option must cite EvidenceRefs that are also bound to a ComponentPlan source fact / constraint / parameter-source field whose path explicitly concerns topology, coordination, connectivity, bonds, donors, fragments or structure. A generic source EvidenceRef cannot be repurposed as authority for a new coordination edge. Approved DecisionRecords are supplied separately, and may be used only when their IDs are listed in `ComponentPlan.decision_record_refs` and the existing DecisionRecord schema validates them. A mismatch or absent topology authority blocks generation. Free text, operation intent and an LLM summary are never compiled into atom-level facts.

## FragmentRecord input contract

The source-normalized FragmentRecord input uses fragment_record/1.0.0. Its schema is `docs/architecture/schemas/fragment-record.schema.json`, pinned by Git blob SHA-1 `cd60ea6808ea6d671a947076f885cd338ea7bde6`. Each record includes:
- stable fragment ID and role (metal or ligand);
- locally materialized derived Fragment Artifact path, Artifact ID and exact SHA-256, which must match the ComponentPlan source Artifact ref;
- the exact upstream EvidenceRef object from ComponentPlan (identity and fields must match). The EvidenceRef's `source_sha256` is the hash of its cited upstream document / source; it is not required to equal the SHA of a derived MOL/SDF/fragment Artifact;
- parser name/version and extraction method/version;
- atom IDs in parser/file order and explicit per-atom element identity;
- an explicit connectivity status and internal bond list;
- explicitly known bond order and its provenance, or UNKNOWN when not established;
- explicit ligand donor atom IDs or an explicit metal anchor atom ID.

The engine hashes derived fragment bytes before use and verifies the Artifact ID/SHA against ComponentPlan. It verifies exact EvidenceRef equality and source evidence ID; it does not incorrectly compare an upstream document SHA with a derived fragment-file SHA. Formal-charge, bond and protonation values require their own explicit provenance; the parent fragment EvidenceRef is not used as a blanket fallback for atom-level chemistry. It rejects missing files, hash drift, unknown references, duplicated or missing atom IDs, invalid bond endpoints, missing connectivity, and donor IDs not present in the source fragment.

The parser/extractor remains the producer of FragmentRecords. This engine does not parse CIF, infer covalent graphs from CIF distances, infer ligand graphs from formulae, or derive donors from element proximity. A CIF distance screen remains a discovery descriptor, not a bond or donor assignment.

## Deterministic candidate space

candidate_space/1.0.0 contains a non-empty topology_options list. Each option has:
- a stable option ID;
- EvidenceRef or approved DecisionRecord provenance;
- one or more explicit edge slots;
- for every slot, a metal fragment and its explicit anchor atom, a ligand fragment, and an explicit allowed_donor_atom_ids list;
- an optional source-backed coordination mode label.

The engine enumerates only the listed donor alternatives. It never invents whether a coordination edge exists or which donor is chemically correct. Distinct terminal/bridging/denticity options must be represented as separate permitted topology options by the upstream policy/compiler. An option without provenance is rejected.

Electronic-state options are optional. If absent, formal charge, multiplicity, oxidation state and protonation remain UNKNOWN. Any supplied values require EvidenceRef or approved DecisionRecord provenance. This engine does not use electron-count parity to validate or choose multiplicity.

## Atom identity, candidate identity and provenance

Candidate atom IDs are stable content-derived IDs from the pair (fragment ID, source atom ID). Each output atom keeps its source Artifact ID, source atom ID, element and formal-charge status. Every internal bond keeps its two mapped candidate atom IDs, source fragment, explicit bond order if supplied, UNKNOWN bond-order status otherwise, and provenance. Every coordination edge keeps candidate and source atom IDs, slot ID and provenance.

Candidate identity is derived from canonical JSON content and SHA-256, including the parent ComponentPlan SHA, source Artifact IDs/hashes, atom maps, internal connectivity, coordination graph and supported/unknown electronic-state values. Candidate-set identity also includes the parent plan, source Artifact hashes, generator version and configured limits. The JSON serializer sorts keys, uses stable separators and rejects non-finite numeric values.

Equivalent graph plus atom map plus electronic-state records are deduplicated. Distinct donor mappings or distinct electronic-state hypotheses remain distinct. No RMSD comparison or geometry-based merging occurs in this layer.

The output includes the frozen ComponentPlan and CandidateSpace schema digests, the original source EvidenceRefs and stable Artifact metadata, generation method/version, deterministic seed status (no randomness is used), configured bounds, rejected-candidate reasons and unresolved slots. Every candidate and candidate set is unapproved. The local geometry seed path is excluded from the portable candidate-set content hash; the seed bytes' SHA-256 remains included in the Builder request.

## Bounds and status semantics

Default limits are:
- 16 retained candidates;
- 128 expanded combinations;
- 32 topology options;
- 500 total atoms.

Callers may lower or raise limits up to the hard caps in the API. A reached limit produces PARTIAL_CANDIDATES_READY plus a CANDIDATE_SPACE_TRUNCATED unresolved slot. It is not represented as exhaustive. Invalid source custody, atom graphs, donor mappings or topology options return a specific blocker status and reason; they do not terminate the host pipeline or ask an LLM to repair the graph.

Important blocker codes include SOURCE_SHA_MISSING, SOURCE_SHA_MISMATCH, UNKNOWN_SOURCE_ARTIFACT, UNKNOWN_EVIDENCE_REF, FRAGMENT_GRAPH_UNRESOLVED, ATOM_LINEAGE_INVALID, DONOR_MAPPING_UNRESOLVED, TOPOLOGY_UNSUPPORTED, DECISION_NOT_APPROVED and CANDIDATE_LIMIT_EXCEEDED.

## Existing Builder handoff

The builder request names the existing operation build_explicit_coordination_complex and pins the reviewed PR #84 input schema:
- schema path: schemas/coordination_complex_recipe.schema.json;
- PR #84 reviewed head: e39e746d2c4d6eabc89408fdb88e97a19c521bff;
- schema blob SHA-256 reference: ef1b919507e72dc77cccdc91758388faec6f9755.

The engine emits a READY_FOR_EXISTING_BUILDER request only when the exact reviewed contract can be populated:
- at least two metal placements and one ligand placement;
- one explicit, charged metal atom per metal BuildingBlock;
- complete source atom maps and source-backed SMILES for each BuildingBlock;
- explicit formal charges for every BuildingBlock atom;
- source-backed ligand protonation state and a supported role/denticity pair (equatorial bidentate or axial monodentate);
- exact axial target metal vertex and edge when axial;
- an SHA-verified geometry seed and a one-to-one, globally unique seed atom ID mapping for every source fragment atom;
- known formal charge and multiplicity tied to input evidence / approved DecisionRecords, with total charge matching the explicit atom charge sum.

When any required item is absent, the Builder request remains BLOCKED with field-level reasons. It does not fill required PR #84 charge, multiplicity, protonation, SMILES or geometry fields with defaults. The emitted arguments use the reviewed provider's expected mapping: coordination_recipe, source_evidence_refs, decision_records, model_electronic_state and model_composition. The test suite validates the generated coordination_recipe against a byte-for-byte schema snapshot fetched from PR #84; it does not import or modify PR #84 code. Builder requests include source EvidenceRefs from ComponentPlan and approved DecisionRecords supplied by the caller; they do not manufacture those records.

This is a handoff contract, not Builder execution. PR #87's current parent branch does not integrate the unmerged PR #84 provider. The request remains a typed reference until the provider is deliberately integrated by the existing ModelRecipe / registry / executor lifecycle.

## Upstream capability and adapter table

| Tool / upstream | Actual capability reused or considered | Required inputs and limits | Version, license and verification |
|---|---|---|---|
| COD discovery (Issue #79 / PR #83) | Bounded COD query, exact raw-CIF bytes/SHA, retrieval receipts, ASE-derived structure and source metadata. Distance descriptors are discovery aids only. | Query filters and source EvidenceRefs. CIF distances do not establish covalent bonds, donors or coordination topology. | PR #83 head 137aec3df32a89b969efaf91f4b8b6c49226ff53; adapter is upstream-owned and not invoked by this topology enumerator. |
| STK fragment assembly (Issue #81 / PR #86) | Public BuildingBlock, MetalComplex, vertex/edge and atom-info mapping APIs for source MDL V3000 MOL/SDF fragments; bounded seed generation. | Source MOL/SDF bytes, exact atom IDs, donor/metal-anchor IDs and explicit topology edges. No CIF graph recovery. | STK 2026.10.25.0, MIT. Provider is optional and not imported or invoked here. |
| ASE | Structure read/write, stable atom arrays and constraints; the upstream PR #81 adapter uses MinimaHopping for constrained geometry search. | Coordinates, atom IDs, explicit graph constraints and caller-injected calculator for search. ASE does not infer coordination chemistry. | ASE 3.30.0, LGPL-2.1-or-later. Downstream geometry/search only; not invoked by this layer. |
| RDKit | Source-SMILES molecular graph parsing and SMARTS conversion. | Requires an explicitly source-backed SMILES or molecular graph; empirical formula alone is insufficient. | Not invoked and no dependency added here. |
| pymatgen | Periodic structure representation, supercell, surface and adsorption adapters elsewhere in the repository. | Explicit periodic Structure, lattice/PBC and source atom map. It is not a donor-site resolver. | Not invoked by this layer; no version/license claim is made here. |
| Architector | Separate coordination-complex construction and conformer tooling considered as an adapter option. | Requires supported ligand representations and explicit metal/coordination inputs; does not replace this repository's EvidenceRef/atom-lineage contract. | Not selected or invoked; no version/license claim is made here. |
| molSimplify | Metal-complex generation and ligand analysis; upstream audit notes useful mononuclear generation/analysis. | Reviewed public Builder API does not establish the per-metal-vertex heterometal Builder contract required by this handoff. | PR #86 audit inspected molSimplify 2.0.0, GPL-3.0. Not invoked and no dependency added. |
| Reviewed explicit Builder (Issue #80 / PR #84) | Existing STK-backed operation validates explicit metal/ligand placements, coordination edges, evidence, atom maps and seed references; materializes review-only geometry. | CoordinationComplexRecipe 1.0.0, complete maps, source-backed SMILES/charges, total charge/multiplicity and SHA-pinned geometry seed. | PR #84 head e39e746d2c4d6eabc89408fdb88e97a19c521bff; STK 2026.10.25.0 / ASE 3.30.0. Contract snapshot only; provider is not copied into this branch. |

No upstream algorithm is vendored or reimplemented. Candidate enumeration uses Python standard-library canonical serialization, SHA-256, identity mapping and bounded Cartesian expansion. Source parsing, fragment construction, geometry and optimization remain owned by their registered providers. Since the candidate engine has no optional runtime dependency, missing optional tools are reported by the provider that invokes them rather than being hidden behind a fallback.

## Test scope and safety boundary

Tests validate exact frozen ComponentPlan, CandidateSpace, FragmentRecord, StructureCandidateSet and PR #84 schema snapshots. A source-backed regression uses the immutable RDKit fixture `1XP0_ligand.sdf` (RDKit commit `b7bd112ceaa1c6b3dcbf001f42751dca7c47f5e9`, Git blob `0673de52d93f4a5bd5d4df9132d9c78fcf8ae29a`), whose header identifies PDB 1XP0 chain A residue 201 and whose V2000 table contains 34 atoms / 37 bonds. The test's Cu partner and one-N donor selection are explicitly synthetic/test-only; they are not a scientifically asserted coordination complex. The fixture retains its upstream BSD 3-Clause notice in `tests/fixtures/source-backed/RDKit_LICENSE.txt`. A separate synthetic-only fixture exercises repeatability and heterometal graph cases. The suite covers source-byte SHA verification, exact EvidenceRef identity, source atom lineage, topology-evidence authority, graph and donor blockers, unknown bond orders, unknown electronic states, approved DecisionRecord scope, deterministic candidate hashes, topology deduplication, configured limits and Builder schema conformance.

All candidates remain topology-only and unapproved. No geometry is generated, no calculator or energy ranking is run, no Data_analysis Artifact is registered, no Review/Approval transition occurs, and no DFT/HPC/Slurm work is submitted.



## Real-source conformance fixture

The focused acceptance suite includes the offline snapshot `tests/fixtures/real_sources/2hb1_B_512.sdf`, sourced from the version-pinned CarsiDock CASF2016 dataset file for PDB entry 2HB1 (ligand model 512, chain B, auth residue 800). The file's V2000 atom/bond tables contain 14 atoms and 14 bonds. A test-only parser preserves atom order and explicit bond orders, computes the exact source-byte SHA-256, and binds it to the ComponentPlan EvidenceRef and source Artifact ref. The fixture has a provenance README alongside the source file.

This real-source fixture is deliberately not a real metal-complex validation case. The Cu anchor and the one selected Cu–O edge are synthetic test inputs; the option is labelled `SYNTHETIC_TEST_ONLY_UNVALIDATED`. Oxygen rows are possible donor-site inputs only, not experimentally established donor assignments. The generated candidate remains `UNAPPROVED_TOPOLOGY_ONLY`, has `geometry.status = NOT_GENERATED`, and its request is blocked from PR #84 because the topology does not meet the Builder's minimum supported metal-placement contract. No PDB connectivity or metal coordination is inferred from a distance.

The separate all-synthetic fixture continues to test deterministic replay, alternate donor enumeration, unknown bond order/electronic state, approval-reference handling, truncation, and exact PR #84 schema conformance. Both kinds of fixture are marked as test inputs; neither is promoted to experimental evidence or a scientific model.
