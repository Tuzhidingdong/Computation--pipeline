# Finite-cluster ModelRecipe contract

The formal `ModelRecipe.model_type` enum accepts `FINITE_CLUSTER`. The Planner normalizes the explicit high-level aliases `CLUSTER`, `METAL_CLUSTER`, `FINITE_METAL_CLUSTER`, `ATOM_CLUSTER`, and `FINITE_ATOM_CLUSTER` to that canonical model type. No parallel Recipe schema is introduced.

## Verified T3 route

Task 3B is implemented in Computation--pipeline PR #23 at
`666d8cfe70eba8d719bb9b23bc56f3fcc641cdac`.

| Contract item | Verified value |
|---|---|
| Capability registry key | `finite metal cluster` |
| Provider | `ASE native ase.cluster constructors (unary isolated clusters only)` |
| Plugin ID | `ase_finite_metal_cluster` |
| Operation ID | `build_finite_metal_cluster` |
| Callable API | `pipeline_contracts.model_plugins.structure.build_finite_metal_cluster(recipe, *, output_path)` |
| Runtime dependency | Existing `ase>=3.23` structure dependency; no new dependency |
| Output | Non-periodic isolated cluster extxyz, ASE read-back, provenance and output SHA |
| Scientific status | Review candidate only; no topology, alloy ordering, support assembly, relaxation or approval |

The adapter invokes ASE's public `Icosahedron`, `Decahedron`, `Octahedron(alloy=False)`, or `wulff_construction` APIs. The accepted shape parameters are:

| Shape | Explicit shape parameters |
|---|---|
| `icosahedron` | `number_of_shells` |
| `decahedron` | `p`, `q`, `r` |
| `octahedron` | `length`, `cutoff` |
| `wulff` | `surfaces`, `surface_energies_ev_angstrom2`, `target_atom_count`, `lattice_structure`, `rounding` |

All shapes require explicit `element`, `lattice_constant_angstrom`, and
`vacuum_angstrom`. The lattice constant is not taken from ASE's elemental
defaults. Wulff surface energies are not supplied or inferred by the Pipeline.
For Wulff, the Planner can derive `target_atom_count` only from an already
confirmed, normalized unary composition map; no formula parsing is performed.

The standard top-level ModelRecipe `composition` is the expected element/count
map. It is passed by the T3 adapter as the constructor's `expected_composition`
and checked against the generated ASE output. The Planner requires an exact
source-backed map such as `{"Cu": 13}`; it will not parse descriptive formula
text or substitute a complete supported-system formula for cluster composition.
A source-backed unary composition may losslessly supply the required `element`
parameter when no separate element claim exists. A conflicting explicit element
blocks the recipe.

## Planner behavior

When the T3 route is available, the Planner maps source-backed or explicitly
approved inputs into the existing construction-step contract:

```json
{
  "model_type": "FINITE_CLUSTER",
  "plugin_id": "ase_finite_metal_cluster",
  "composition": {"Cu": 13},
  "construction_steps": [{
    "step_id": "construct-model-001",
    "operation_id": "build_finite_metal_cluster",
    "inputs": [
      "confirmed_high_level_requirements",
      "source_artifacts_when_required"
    ],
    "parameters": {
      "shape": "icosahedron",
      "element": "Cu",
      "number_of_shells": 2,
      "lattice_constant_angstrom": 3.615,
      "vacuum_angstrom": 5.0
    },
    "expected_artifacts": [
      "candidate_structure",
      "builder_provenance",
      "readback_validation"
    ]
  }]
}
```

This is a **SYNTHETIC contract example**, not a proposal to make real Cu-20
icosahedral. Every numeric/shape parameter shown is illustrative and must be
replaced by confirmed Manifest evidence or an approved DecisionRecord.

The Planner's gates are:

- **READY**: exactly one confirmed/approved value exists for every required
  parameter, the cluster composition is a normalized unary map, and the
  registered route is available. The Recipe is schema-valid and contains the
  exact T3 operation/parameters.
- **DECISION_REQUIRED**: multiple source-backed values exist for a scientific
  parameter such as shape. The Planner emits a DecisionRecord proposal without
  recommending an option and leaves `construction_steps` empty until approval.
- **BLOCKED**: a required parameter, normalized cluster composition, or
  consistent element mapping is missing or conflicting. No executable step is
  emitted.
- **TOOL_UNAVAILABLE**: the registered route is absent, or the requested
  composition requires unsupported alloy ordering. No executable step is
  emitted.
- **IMPLEMENTATION_GAP**: the software route/contract cannot be resolved for
  reasons other than an unavailable Builder.

The current ASE route only supports **unary isolated clusters**. A composition
such as `{"Cu": 12, "Sn": 1}` is not passed to ASE as a unary request; Planner
returns `TOOL_UNAVAILABLE` until a separately verified alloy-ordering route
exists. The Planner never selects a shape, element occupancy, Sn location, or
surface energy by choosing the first option or using an unapproved default.

A generated cluster is marked in the Recipe validation contract as
`ISOLATED_FINITE_METAL_CLUSTER_INTERMEDIATE_ONLY`; support assembly remains
`NOT_PROVIDED_BY_FINITE_CLUSTER_BUILDER`. If the target scientific system
requires a molecular support, support geometry and its anchor/orientation
remain separate upstream evidence/decision and Builder requirements. The
isolated cluster must not be represented as a complete supported model.

## Tool assessment

- **ASE**: already part of the repository's structure toolchain and CI. The
  cluster API is under the GNU LGPL. It is the selected initial-geometry
  backend; no ASE code is copied and no dependency was added.
- **ACAT 2.0.3**: its public
  `SymmetricClusterOrderingGenerator(atoms, elements, ..., composition=...)`
  accepts an existing `ase.Atoms` nanoparticle template and produces symmetric
  nanoalloy chemical orderings. It is an alloy-ordering tool, not the selected
  seed-shape constructor. PyPI identifies ACAT as LGPLv3. ACAT is not declared
  in this repository's dependencies and is not installed in the current
  execution container, so this PR does not claim an ACAT execution or integrate
  its optional route.
- **molSimplify 2.0.0**: its documented scope centers on transition-metal
  coordination complexes, complex functionalization, and placing structures on
  slabs. Its current package metadata declares GPL-3.0-or-later. It is not a
  general finite-metal-cluster seed Builder and is not added.
- **Repository Skills**: no registered finite-cluster Skill exposes a callable
  Builder contract.

References:
- ASE cluster API: https://docs.ase-lib.org/ase/cluster/cluster.html
- ASE license: https://docs.ase-lib.org/development/licenseinfo.html
- ACAT 2.0.3 API: https://asm-dtu.gitlab.io/acat/build.html
- ACAT 2.0.3 license metadata: https://pypi.org/project/acat/
- molSimplify scope: https://molsimplify.mit.edu/about.html
- molSimplify license metadata: https://anaconda.org/conda-forge/molsimplify

No third-party source code was copied. No package was installed or upgraded.

## Versioned operation defaults

The current isolated finite-cluster operation descriptor is
pipeline.structure.finite_cluster_construction/1.0.1. Its typed capability
contract is discoverable through the existing
structure_operation_descriptors("FINITE_CLUSTER") registry query. The earlier
descriptor 1.0.0 remains available for exact-version Recipe replay.

When no explicit source-backed padding or matching approved DecisionRecord is
available, descriptor 1.0.1 materializes
vacuum_padding_per_side_angstrom=15.0 with provenance class OPERATION_DEFAULT.
This is 15 Å on both the positive and negative face of every Cartesian axis,
not 15 Å total: each cell dimension equals the atomic coordinate extent plus
30 Å. The Recipe pins descriptor ID/version/SHA-256. The legacy input name
vacuum_angstrom remains accepted and is normalized.

The default is a generic, versioned operational fallback for isolated cluster
geometry construction. It is not a scientific constant, CORR-specific value,
source evidence, or approval. It does not affect periodic supercells, slab
vacuum, CP2K CELL, or CP2K MT Poisson settings. See
FINITE_CLUSTER_OPERATION_DEFAULTS_1_0_1.md for the full current contract and
FINITE_CLUSTER_OPERATION_DEFAULTS_1_0_0.md for the historical descriptor.

## CORR boundary

The known Profile information does not establish Cu13 shape, parent crystal,
surface sites, support atom coordinates, Cu/Sn cluster composition, alloy
ordering, anchor or relative orientation. Therefore:

- An ASE Cu13 synthetic smoke test is evidence that the API can produce one
  explicitly parameterized geometry, not evidence for the real Cu-20 shape.
- A complete Cu14Sn formula does not determine whether Sn belongs in the
  cluster or where it resides.
- An isolated cluster is not the complete 83/84-atom supported model.
- T3 performs no topology inference, relaxation, calculator evaluation, DFT,
  scientific approval, or Data_analysis Artifact registration.

The T2 Planner test uses synthetic EvidenceRefs only. The combined test is
expected to call the original Planner output unchanged through the original T3
`execute_model_recipe()` function and verify a SYNTHETIC ASE output/read-back.
It does not validate a real CORR geometry or scientific decision.
