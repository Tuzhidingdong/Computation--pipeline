# CORR optional STK Paddlewheel builder

## Scope

This is an optional project-specific provider for the public STK
`stk.metal_complex.Paddlewheel` topology. It is a separate backend selected
with `builder_backend: "stk"`; the existing explicit-coordinate transform
Builder remains unchanged.

The provider never infers a Paddlewheel from a formula, elemental composition,
metal pair, or ligand count. A source-backed recipe must contain either
`assembly_recipe.topology_evidence_refs` or an approved, hash-pinned
`assembly_recipe.topology_decision_record`. Component-level EvidenceRefs are
also required for each metal and ligand BuildingBlock.

## Input contract

The STK path uses a 2D molecular definition plus donor identities. The caller
does not provide 3D coordinates.

At the project recipe level, provide:

- `schema_version: "1.0.0"`, `project_id`, `model_id`, and
  `builder_backend: "stk"`.
- `expected.atom_count`, `expected.formula`,
  `expected.composition`, `expected.charge`,
  `expected.multiplicity`, and `expected.candidate_count`.
- `build_constraints.candidate_variants`, with one unique
  `candidate_id` per expected candidate and an explicit optional
  `scale_multiplier`. No undocumented coordinate transforms are accepted.
- Top-level source `evidence` and an `assembly_recipe`.

The Paddlewheel assembly recipe must specify:

- `topology: "Paddlewheel"`, source topology EvidenceRefs or an approved
  DecisionRecord, and component EvidenceRefs.
- Two metal BuildingBlock definitions and assignments to metal vertices 0
  and 1. Every metal definition includes element, stable source atom ID,
  formal charge, oxidation state, and EvidenceRefs.
- Four ligand assignments to ligand vertices 0, 1, 2 and 3. Each ligand
  BuildingBlock definition includes a SMILES string, explicit protonation
  state, formal charge, exactly two donor atom IDs, source EvidenceRefs,
  atom IDs, distance constraints for every covalent bond, and a coordination
  distance range.
- `axial_ligands` and `required_axial_ligands` explicitly. Both must be
  present even when empty; omitting either is an error. Any non-empty list is
  currently unsupported and blocks the recipe.

STK expands SMILES with explicit hydrogens before generating coordinates.
Therefore `atom_ids` must map every resulting STK atom, including the
hydrogens, in the exact BuildingBlock atom order. The builder checks this
cardinality and rejects incomplete mappings. SMILES, formal charge,
protonation state, donor identity and source EvidenceRefs remain caller-owned
chemical inputs; the provider does not infer them.

A minimal metal/ligand recipe skeleton is:

```json
{
  "schema_version": "1.0.0",
  "project_id": "corr_dft_v4_1",
  "model_id": "source-backed-model-id",
  "builder_backend": "stk",
  "synthetic_test_only": false,
  "expected": {
    "atom_count": 1,
    "formula": "Cu",
    "composition": {"Cu": 1},
    "charge": 2,
    "multiplicity": 1,
    "candidate_count": 1
  },
  "build_constraints": {
    "candidate_variants": [{"candidate_id": "candidate-001", "scale_multiplier": 1.0}]
  },
  "evidence": ["complete source EvidenceRef objects required here"],
  "assembly_recipe": {
    "topology": "Paddlewheel",
    "topology_evidence_refs": ["complete source EvidenceRef objects required here"],
    "evidence_refs": ["complete source EvidenceRef objects required here"],
    "metal_building_blocks": {},
    "metals": [],
    "ligand_building_blocks": {},
    "ligands": [],
    "axial_ligands": [],
    "required_axial_ligands": []
  }
}
```

The skeleton is intentionally incomplete and is not a runnable chemical
recipe. It does not prescribe a CORR topology, metal oxidation state,
protonation state, ligand, donor atom, or 3D structure.

## Construction and provenance

The provider calls the real public STK APIs:

- `stk.BuildingBlock` to parse the molecular graph and generate initial
  coordinates.
- `stk.GenericFunctionalGroup` for the two explicit ligand donor atoms.
- `stk.SingleAtom` for each metal coordination site.
- `stk.metal_complex.Paddlewheel` with per-vertex BuildingBlock mappings,
  allowing heterogeneous metals and ligands.
- `stk.DativeReactionFactory` and `stk.GenericReactionFactory` for
  metal-donor coordination edges.

Every output atom is mapped through STK `AtomInfo` back to its source
BuildingBlock, local atom index, source atom ID, placement ID and topology
vertex. Missing or ambiguous provenance aborts the build.

The output package contains:

- `structure.extxyz`: non-periodic ASE structure with stable atom, source
  atom, placement, BuildingBlock and vertex arrays.
- `topology.json`: atom/bond graph, coordination edges, donor atoms,
  explicit distance ranges, and complete source atom mapping.
- `metadata.json`: exact recipe, recipe SHA-256, source EvidenceRefs,
  provider version/license/checksum, and extxyz read-back result.

The existing Pipeline validation, Data_analysis Artifact registration,
review preview and user approval stages remain downstream. The STK provider
does not bypass them.

## Axial water limitation

This provider currently supports the Paddlewheel core only. Both `axial_ligands` and `required_axial_ligands` must be explicitly
declared. Any non-empty list fails closed with an
explicit unsupported-axial-ligand error. In particular, a SnCu-20 recipe
requiring an axial H2O component must remain blocked until an evidenced
axial-water extension is implemented and tested. The builder also compares
the complete constructed elemental composition against the expected
composition, so missing H2O cannot be silently ignored.

## Dependency provenance

- Package: `stk==2026.10.25.0`
- Python requirement from the upstream project metadata: Python >= 3.11
- Upstream tag: `v2026.10.25.0`
- Upstream tag commit: `40224afeb9ecabfcbb4c420235d5171cd2b2e086`
- License: MIT
- PyPI wheel: `stk-2026.10.25.0-py3-none-any.whl`
- Published wheel SHA-256:
  `a7eb6c42debb72d21e3889dc8a8a759e6ff76c6b47ff67d9504e1fa2b8ab1201`

The workflow downloads the pinned wheel and verifies this checksum before
installation. PyPI did not publish a build attestation for this release;
the checksum establishes downloaded-byte integrity only and is not claimed as
a reproducible-build or publisher attestation.

## Acceptance boundary

`tests/test_corr_stk_builder.py` uses the installed STK package for a
synthetic mixed-metal/mixed-ligand Paddlewheel API acceptance case, checks
the eight coordination edges, all atom mappings, the extxyz read-back, and
the optional provider metadata. The fixture is explicitly marked
`synthetic_test_only`; the project pipeline rejects such recipes before
Artifact registration or review.

This acceptance does not establish that Cu-20 or SnCu-20 has a Paddlewheel
topology, does not provide a source-backed CORR atom graph, and does not
approve any scientific model. No CP2K input, DFT execution, HPC submission,
or real CORR target approval is part of this integration.
