# Finite-cluster Builder integration (Task 3B)

## Delivered scope

The T3 structure-plugin registry now exposes the finite metal cluster capability
through the build_finite_metal_cluster operation. It reuses ASE's public cluster
constructors and does not implement particle geometry, crystallographic cutting,
atom placement, alloy ordering, topology inference, or relaxation itself.

The current callable route is intentionally **unary and isolated**: one explicit
element, one explicit shape, a source-backed lattice constant supplied by the
ModelRecipe, and explicit vacuum. It creates a review candidate, not an approved
scientific model.

## Native APIs and accepted inputs

| Recipe shape | ASE API invoked | Required shape parameters |
|---|---|---|
| icosahedron | ase.cluster.Icosahedron | number_of_shells |
| decahedron | ase.cluster.Decahedron | p, q, r |
| octahedron | ase.cluster.Octahedron (alloy=False) | length, cutoff |
| wulff | ase.cluster.wulff.wulff_construction | surfaces, surface_energies_ev_angstrom2, target_atom_count, lattice_structure, rounding |

Every route additionally requires element, lattice_constant_angstrom, and
vacuum_angstrom. Lattice constants are never silently taken from ASE's element
table. Wulff accepts only cubic fcc, bcc, or sc structures, requires one explicit
surface-energy value per Miller surface, and makes the rounding behavior
(closest, above, or below) explicit. The requested Wulff atom count is
approximate by ASE design; the receipt records the actual count.

The standard T3 call shape is the existing ModelRecipe contract:

~~~json
{
  "model_type": "FINITE_CLUSTER",
  "target_definition": {
    "structure_type": "FINITE_CLUSTER",
    "expected_composition": {"Cu": 13}
  },
  "construction_steps": [{
    "step_id": "cluster-candidate",
    "operation_id": "build_finite_metal_cluster",
    "inputs": ["confirmed_high_level_requirements"],
    "parameters": {
      "shape": "icosahedron",
      "element": "Cu",
      "number_of_shells": 2,
      "lattice_constant_angstrom": 3.615,
      "vacuum_angstrom": 5.0
    },
    "expected_artifacts": [
      "candidate_structure", "builder_provenance", "readback_validation"
    ]
  }]
}
~~~

This is a **SYNTHETIC API smoke-test example only**. It is not a recommendation
that Cu-20 is icosahedral. For the fixed-size constructors, the expected
composition is checked against the actual ASE result before the Builder writes
its structure file. The Wulff route can accept an expected composition where an
exact resulting count is known; if the rounding result does not match it, the
route fails closed.

Unsupported input—including missing shape parameters, a missing lattice
constant, malformed Miller indices, missing Wulff surface energies, non-positive
energies, unknown shapes, or multi-element expected composition—returns before
candidate-file creation. A generated candidate is re-read by ASE and checked
for atom count, element order, finite Cartesian coordinates, exact coordinates
within read/write tolerance, and non-periodic PBC.

The T3 outer adapter records the output SHA-256, actual atom count and
composition, ASE version, exact constructor API and parameters, cell/PBC, and
source Artifact refs when supplied by the ModelRecipe. It assigns deterministic
IDs scoped to the generated candidate (candidate_id:atom:index); these are
builder-local IDs, not source atom IDs. No bond graph or coordination topology
is inferred. topology_status remains NOT_EVALUATED_BY_BUILDER,
relaxation_status remains NOT_PERFORMED, and scientific_approval is false.

## Tool / Skill assessment

| Candidate | Callable scope / license | Decision for this task |
|---|---|---|
| **ASE native cluster module** | Icosahedron, Decahedron, Octahedron, and wulff_construction; ASE is already a required structure dependency (ase>=3.23) and CI installs ASE. ASE is under the GNU LGPL. | **Integrated** as the first available geometry route. The adapter only validates explicit parameters, invokes ASE, serializes, and checks read-back. |
| **ACAT 2.0.3** | SymmetricClusterOrderingGenerator(atoms, elements, ..., composition=...) accepts an already-built ase.Atoms nanoparticle template and generates symmetric chemical orderings. PyPI declares LGPLv3. | **Not integrated**. It is a possible future chemical-ordering adapter, not a seed-geometry builder. ACAT is not declared in the repository requirements or CI, and was not installed in the current execution environment. No dependency was added and no ACAT call is claimed. |
| **molSimplify 2.0.0** | Documentation describes molecular 3D objects and templates for transition-metal coordination complexes; the current conda-forge package metadata declares GPL-3.0-or-later. | **Not added**. Its demonstrated scope is coordination-complex generation rather than a general nanocluster geometry route, and the GPL-3.0-or-later license conflicts with the requested dependency boundary. |
| **Repository Skills** | The repository has no top-level skills directory or registered finite-cluster Skill manifest at the inspected branch head. | No existing Skill callable for this operation was found. |

References:
- ASE cluster API: https://docs.ase-lib.org/ase/cluster/cluster.html
- ASE license: https://docs.ase-lib.org/development/licenseinfo.html
- ACAT 2.0.3 API: https://asm-dtu.gitlab.io/acat/build.html#generate-alloy-chemical-orderings
- ACAT package/license: https://pypi.org/project/acat/
- molSimplify scope: https://molsimplify.readthedocs.io/en/latest/
- molSimplify package/license: https://anaconda.org/conda-forge/molsimplify

No third-party source code was copied. No package was installed or upgraded by this task.

## Current runtime and CI boundary

The existing contract workflow uses Python 3.11, installs ase for pull requests
touching pipeline_contracts/** or tests/**, and runs the test suite. The current
ChatGPT execution container does not have ASE, ACAT, or pymatgen installed, so
no local ASE geometry call is claimed. The new tests make actual calls to the
ASE constructors in CI; their warnings include the SHA-256 and atom count of
the generated SYNTHETIC output. The CI run for this commit is the runtime
evidence to report. A Windows-local Agent acceptance remains advisable for the
user's environment; do not install optional packages just to satisfy the check—
report TOOL_UNAVAILABLE when ASE is absent.

## Task 2 / Planner boundary

The independent Task 2 PR #25 at its inspected head
9beca7dce5e44a5e4f86c36d35947a05f0748765 does not yet support this route:
its planner model-type allow-list omits FINITE_CLUSTER and its unsupported
model-family set includes FINITE_CLUSTER. Therefore a schema-valid Planner
recipe cannot yet be produced by that PR for this route. This PR does not modify
PR #25, add a private Recipe format, or claim a combined Planner-to-Builder
integration. The upstream Task 2 change must add an evidence-backed finite
cluster proposal/route using the existing ModelRecipe schema before the
combined integration test can be completed.

## CORR scientific boundary

The current Profile's Cu-20 Cu13/13 atoms entry does not provide a cluster
shape, 3D coordinates, parent crystal, surface sites, or complete support
coordinates. SnCu-20 does not establish a separate cluster composition or
atom count. Accordingly:

- The synthetic Cu13 smoke test only proves that ASE can construct a
  13-atom icosahedral example from explicit synthetic parameters.
- It does **not** select an icosahedron for the real Cu-20 system.
- It does not determine whether Sn belongs in the cluster, how Cu/Sn atoms are
  distributed, or any support coordination, docking site, anchor, or relative
  orientation.
- An isolated ASE cluster is not the complete 83/84-atom supported model.
  Support geometry and scientific decisions remain upstream evidence/decision
  gaps; no full supported structure is claimed.

The route performs no DFT, force-field relaxation, calculator evaluation,
surface-energy derivation, global optimization, or Data_analysis Artifact
registration. It is a reusable geometric intermediate only.
