# Generic explicit coordination-complex Builder (Issue #80)

## Scope and architecture

This is an additive structure-provider operation in the existing Pipeline path:

`Manifest planning input -> ModelRecipe -> construction_steps -> ModelPluginRegistry -> T3 candidate normalisation -> review candidate`.

It does not create a second recipe registry, bypass ModelRecipe validation, or register Data_analysis Artifacts. The new ModelRecipe model type is `COORDINATION_COMPLEX`; its one construction step calls `build_explicit_coordination_complex`.

The provider uses the documented public STK custom-topology API:
- `stk.metal_complex.MetalComplex` subclass with explicit `MetalVertex`, `BiDentateLigandVertex`, and `MonoDentateLigandVertex` prototypes;
- explicit `stk.Edge` records and explicit BuildingBlock-to-vertex placement maps;
- `ConstructedMolecule.get_atom_infos()` to preserve the originating BuildingBlock and local atom identity for every generated atom;
- ASE extxyz for a stable structure handoff and read-back.

The STK dependency is optional and isolated from the default Pipeline install. The acceptance environment pins `stk==2026.10.25.0` and `ase==3.30.0`; the STK wheel SHA-256 and upstream commit are recorded in the provider.

## Explicit input contract

The operation-specific schema lives at `schemas/coordination_complex_recipe.schema.json` and is embedded under the existing ModelRecipe step's `parameters.coordination_complex_recipe`. It requires:

- every metal placement, vertex ID, element, metal atom identity, BuildingBlock and either an explicit Cartesian anchor or a seed-atom identity map;
- every ligand placement, role (equatorial or axial), denticity, BuildingBlock SMILES, complete local atom map, donor atom IDs, formal charge, protonation-state label and either an explicit Cartesian anchor or a seed-atom identity map;
- every metal-ligand edge, including the donor atom local ID;
- exact atom count and element counts, total formal charge and multiplicity;
- EvidenceRef or approved DecisionRecord identifiers for the recipe, topology, geometry, inventory, electronic state and every placement.

Geometry has two mutually exclusive input modes. `EXPLICIT_COORDINATES` supplies an Angstrom anchor for each placement. `FRAGMENT_ASSEMBLY_SEED` supplies a local structure path plus SHA-256 and an ordered `seed_atom_ids` mapping for every BuildingBlock atom. The provider verifies the seed bytes and element identity, then obtains each STK vertex anchor as the centroid of that placement's mapped seed atoms. This is deterministic handoff logic only: it performs no fragment search, alignment search or global optimization, leaving those responsibilities to Issue #81 and allowing Issue #82 to pass a prior operation's seed artifact.

The current provider implements explicitly bidentate equatorial ligands and explicitly monodentate axial ligands. An axial ligand must identify its exact target metal vertex and have exactly one matching topology edge. The provider does not add an axial ligand automatically.

Before output directories are created, T3 validates the nested schema, all evidence references, DecisionRecord approval status, atom-map completeness, vertex/placement uniqueness, graph incidence, donor coverage, atom inventory, formal charge, enclosing ModelRecipe electronic state and enclosing composition. Missing or inconsistent information fails closed.

## Output and safety boundary

A successful call returns a `STRUCTURE_BUILT_FOR_REVIEW` mapping. The existing T3 adapter creates the canonical candidate extxyz, SHA-256, deterministic candidate atom IDs and read-back validation. The provider additionally records:

- the explicit coordination graph and provider API identity;
- full output-atom to BuildingBlock / placement / source-local-atom mapping;
- source EvidenceRefs and approved DecisionRecords;
- input sub-recipe SHA-256, structure SHA-256 and topology-sidecar SHA-256;
- ASE/STK version and STK wheel/Git provenance.

The candidate and topology sidecar are derived structure outputs, not source Evidence. The provider sets scientific approval to false and Artifact registration to `NOT_PERFORMED`. It performs no topology inference, donor selection, fragment search, coordinate optimization, alloy ordering, support placement, calculator setup, relaxation, DFT validation, approval, or Data_analysis registration. Its geometric construction is limited to deterministic STK assembly from the supplied placement anchors.

The synthetic test uses a two-metal, four-bidentate-ligand, one-axial-monodentate graph solely to exercise generic STK API routing and provenance. It is not a CORR structure and is not scientific validation.

## Acceptance

Hosted workflow: `.github/workflows/coordination-complex-builder.yml`.

The workflow verifies the pinned STK wheel SHA-256, then runs the real-STK Planner-to-Builder end-to-end test plus the existing ModelRecipe planner and T3 adapter regression suites. The test checks candidate read-back, explicit graph equality, complete source atom mapping, EvidenceRef lineage, sidecar hashes, deterministic replay, seed-to-placement mapping, geometry mismatch, and pre-output rejection of malformed donor/vertex, missing evidence, inconsistent inventory, or charge inputs.

The workflow uploads synthetic structure, topology sidecar and an acceptance receipt. No production Artifact is registered.
