# Reusable Structure / Model Plugins

This package contains **independent structure-preparation functions**. It does not import or modify ProjectPipeline, schemas, the CLI, scientific method planning, or HPC execution. Functions accept JSON-compatible Mapping inputs and return JSON-compatible Mapping results that Agent B can bind to ModelRecipe after interface review.

## Public API

~~~python
from pipeline_contracts.model_plugins.structure import (
    build_explicit_solvent_box,
    build_neb_initial_path,
    get_model_plugin_route,
    load_structure_model,
)

route = get_model_plugin_route("explicit solvation")
~~~

The functions are not connected to the Pipeline workflow automatically. They create local files only when explicit inputs pass preflight.

Source records accept the legacy required pair `{path, sha256}`. Data_analysis-backed sources may additionally carry `artifact_id` and `artifact_sha256`; these two optional fields must be supplied together, the ID must be non-empty, and the Artifact SHA must exactly match the verified local file bytes. The source reader preserves both fields. Structure mappings, Packmol run manifests and NEB path manifests retain the upstream references; legacy local-file callers do not need Artifact IDs.

## 1. Explicit solvent packing — Packmol + ASE

### Required Mapping

~~~python
recipe = {
    "solute": {
        "path": "inputs/solute.extxyz",
        "sha256": "<64-char SHA-256 of exact source bytes>",
    },
    "solvents": [
        {
            "id": "water",
            "path": "inputs/water.xyz",
            "sha256": "<64-char SHA-256>",
            "count": 40,
        }
    ],
    "box": {
        "bounds_angstrom": [[0.0, 0.0, 0.0], [18.0, 18.0, 18.0]],
        "pbc": [True, True, True],
    },
    "distance_tolerance_angstrom": 1.2,
    "random_seed": 20261128,
    "output_format": "extxyz",
    "validation": {
        "minimum_inter_molecular_distance_angstrom": 0.7,
    },
}
result = build_explicit_solvent_box(recipe, "runs/solvent_box")
~~~

Supported output targets are xyz, pdb, and extxyz. Packmol writes an XYZ intermediate; ASE writes the requested final format. XYZ cell/PBC values are also recorded in run_manifest.json.

The solute is placed as one fixed structure and every solvent template is packed as a molecular species. Source coordinates are never guessed or regenerated. For fully periodic boxes with a non-zero lower bound, the plugin explicitly translates input templates into a zero-origin cell and records coordinate_origin_shift_angstrom. Only all-periodic or all-nonperiodic boxes are accepted; partial periodicity is returned as NEEDS_DECISION because the Packmol cell contract is three-dimensional.

Every input structure requires an exact source path and matching SHA-256. Every solvent species requires a positive integer count, unless a single-solvent density recipe is explicitly supplied:

~~~python
"box": {
    "bounds_angstrom": [[0, 0, 0], [20, 20, 20]],
    "pbc": [True, True, True],
    "target_density_g_cm3": 0.997,
    "accessible_volume_angstrom3": 8000.0,
    "molecule_count_rounding": "nearest",
}
~~~

Density-based mode accepts one solvent species only. The accessible volume and rounding policy (floor, nearest, or ceil) are explicit inputs. The module computes the molecule count from the actual template molecular mass; it does not guess composition or accessible volume. Multi-component mixtures must specify each exact molecule count.

Preflight failures such as missing count/density, missing SHA, missing seed, unknown output format, partial PBC, or missing QC threshold return NEEDS_DECISION before creating the output directory.

### Output

The successful result uses:

- status = VALIDATED_INITIAL_STRUCTURE
- structure_state = VALIDATED_INITIAL_STRUCTURE
- equilibration_status = PACKED_NOT_EQUILIBRATED

The output directory retains original source copies under inputs/, normalized Packmol templates, packmol.inp, packmol.log, packed.xyz, the requested output structure, and run_manifest.json. Every listed artifact has a SHA-256. Provenance includes source digests, Packmol version/probe, ASE version, tolerance and random seed.

The overlap check uses ASE's neighbour-list implementation and the explicitly supplied minimum_inter_molecular_distance_angstrom. It excludes atom pairs belonging to the same molecule. A successful result means no inter-molecular pair was found below the declared severe-overlap threshold; it does not claim a full minimum-distance distribution beyond that threshold.

**Scientific boundary:** Packmol creates an initial geometric packing. It does not equilibrate solvent, minimize a force field, establish stable solvent structure, run AIMD, or validate thermodynamics. PACKED_NOT_EQUILIBRATED remains recorded even when the initial geometry passes QC.

## 2. NEB initial path — ASE NEB + IDPP

### Required Mapping

Both endpoint arguments are source records with path and exact sha256. The recipe must carry:

~~~python
recipe = {
    "atom_mapping_initial_to_final": [0, 1, 2],
    "number_of_images": 5,
    "endpoint_context": {
        "initial": {
            "charge": 0,
            "spin_multiplicity": 1,
            "constraints": [],
            "method_fingerprint": {"engine": "CP2K", "xc": "PBE", "cutoff_ry": 500},
        },
        "final": {
            "charge": 0,
            "spin_multiplicity": 1,
            "constraints": [],
            "method_fingerprint": {"engine": "CP2K", "xc": "PBE", "cutoff_ry": 500},
        },
    },
    "idpp": {
        "steps": 100,
        "fmax_angstrom_per_step": 0.05,
        "mic": False,
    },
    "validation": {
        "minimum_pair_distance_angstrom": 0.55,
    },
}
result = build_neb_initial_path(
    {"path": "inputs/initial.extxyz", "sha256": "<initial SHA-256>"},
    {"path": "inputs/final.extxyz", "sha256": "<final SHA-256>"},
    recipe,
    "runs/neb_initial_path",
)
~~~

atom_mapping_initial_to_final is a complete bijection from each initial atom index to its corresponding final-source atom index. The plugin validates the bijection and each mapped element pair first, then reorders the final endpoint strictly with that mapping. Initial and final source files are preserved byte-for-byte with their original SHA-256 values. No distance-based atom matching, element sorting, or automatic mapping is attempted.

Endpoint atom counts, cell and PBC must match. Charge, spin multiplicity and the non-empty method fingerprint must be explicitly supplied and identical. Each source endpoint's ASE constraints must match its own endpoint_context record. For a non-identity mapping, the plugin deep-copies every final constraint and calls its ASE index_shuffle implementation with the explicit permutation. It then requires the remapped final constraints to match the initial constraints. If a constraint does not implement a safe remap, remapping raises, or the canonical constraints differ, the function returns NEEDS_DECISION before creating the output directory; no constraint is dropped or silently changed. Identity mapping preserves constraints without invoking a reordering operation.

Missing mapping/image count/context/IDPP controls/geometry threshold, ambiguous scope, or endpoint mismatch returns NEEDS_DECISION before creating the output directory.

### Output and boundary

A successful path has status = INITIAL_PATH_READY_FOR_REVIEW. It stores the original endpoint files, ASE IDPP trajectory/log, each images/image_NNN.extxyz, initial_path.extxyz, and path_manifest.json, with file hashes and source hashes.

The interpolation method is ase.mep.neb.idpp_interpolate, with the NEB force-projection method explicitly pinned to improvedtangent (not an ASE default), plus ASE version, image count, atom map, settings, cell/PBC and method fingerprint.

**Scientific boundary:** this is only an IDPP-improved initial guess. It is not a converged NEB, transition state, Dimer result, frequency result, or IRC pathway. No production calculator or HPC task is invoked.

## 3. Shared ASE / pymatgen / RDKit route

load_structure_model({"path": ..., "sha256": ...}) returns a canonical Mapping:

- species
- positions_angstrom
- cell_angstrom
- periodic_boundary_conditions
- arrays
- constraints
- source path and SHA-256

atoms_from_mapping, ase_to_pymatgen, and pymatgen_to_ase provide explicit conversion entry points. Pymatgen conversion to a periodic Structure requires all three PBC axes and a nonzero cell.

Reusable routes:

| Model type | Provider | Entry point / status |
|---|---|---|
| molecule/conformer | RDKit ETKDG + ASE | build_molecule_conformer_from_smiles |
| crystal/supercell | pymatgen + ASE | build_supercell |
| slab/surface | pymatgen SlabGenerator | generate_slabs |
| adsorption sites | pymatgen AdsorbateSiteFinder | find_adsorption_sites |
| adsorbate placement | pymatgen AdsorbateSiteFinder.add_adsorbate | build_adsorbate_candidates |
| interface | no registered algorithm/policy | UNSUPPORTED |
| implicit solvation | engine-specific, outside structure preparation | UNSUPPORTED |
| explicit solvation | Packmol + ASE | build_explicit_solvent_box |
| transition-state initial path | ASE NEB + IDPP | build_neb_initial_path |

For pymatgen surface generation, Miller index, slab/vacuum thicknesses, centering, primitive setting, lattice reduction, orientation and symmetry policy are required explicitly. Adsorption site class, height/distance, symmetry/near-site reductions, adsorbate coordinates, translation/reorientation and repeat are also explicit. Candidate records retain source SHA and construction metadata. Unsupported route types are never silently mapped to another plugin.


## 4. Source-backed fragment assembly and constrained global search — STK + ASE

This route is independent and opt-in. It is not wired into ProjectPipeline, does not register an Artifact, does not submit work to a calculator queue, and never changes a candidate into an approved structure.

### Inputs and exact source format

The assembly adapter accepts at least two local, SHA-256-verified MDL V3000 MOL/SDF fragments. Each fragment declares:

- A stable fragment ID and role (metal or ligand).
- A source record with exact local path and sha256.
- A source evidence_ref containing a non-empty evidence_id, URI, and the same SHA-256 as the bytes parsed.
- A source atom ID for every source-file atom, in file order.
- An explicit three-dimensional topology site position.
- For a metal fragment, one explicit metal anchor atom ID. For a ligand fragment, one or two ordered donor atom IDs.

Every ligand donor must map to exactly one explicit metal coordination edge. Each edge names both fragment IDs, both source atom IDs, and a declared distance interval. Every fragment-internal bond is compared against its source-file connectivity and bond order; the recipe must give an explicit internal-bond distance tolerance. Missing or ambiguous atom, donor, topology, or EvidenceRef mappings fail closed before the output directory is created.

STK's documented file loader accepts MDL V3000 MOL/SDF. It is not claimed to infer a bond graph from CIF, MOL2, or plain XYZ. Those formats must first pass through an audited upstream converter that preserves a source-to-converted atom map and both byte hashes.

### Example recipe shape

~~~python
recipe = {
    "random_seed": 20261130,
    "internal_bond_distance_tolerance_angstrom": 0.25,
    "fragments": [
        {
            "fragment_id": "metal-cu",
            "role": "metal",
            "source": {"path": "fragments/cu.mol", "sha256": "<source SHA-256>"},
            "evidence_ref": {
                "evidence_id": "evidence:cu-source",
                "uri": "file-or-provider URI",
                "sha256": "<same source SHA-256>",
            },
            "atom_ids": ["cu:atom-0"],
            "metal_anchor_atom_id": "cu:atom-0",
            "site_position_angstrom": [-1.05, 0.0, 0.0],
        },
        {
            "fragment_id": "ligand-a",
            "role": "ligand",
            "source": {"path": "fragments/ligand-a.mol", "sha256": "<source SHA-256>"},
            "evidence_ref": {
                "evidence_id": "evidence:ligand-a",
                "uri": "file-or-provider URI",
                "sha256": "<same source SHA-256>",
            },
            "atom_ids": ["a:0", "a:1", "a:2", "a:3"],
            "donor_atom_ids": ["a:0", "a:3"],
            "site_position_angstrom": [0.0, 2.1, 0.0],
        },
    ],
    "coordination_edges": [
        {
            "metal_fragment_id": "metal-cu",
            "metal_atom_id": "cu:atom-0",
            "ligand_fragment_id": "ligand-a",
            "ligand_atom_id": "a:0",
            "distance_range_angstrom": [1.7, 2.5],
        },
        # One explicit edge is required for every other declared ligand donor.
    ],
}

assembly = assemble_source_backed_fragments(recipe, "runs/fragment-assembly")
~~~

The function builds a custom STK MetalComplex topology graph from the caller-declared metal vertices, mono-/bidentate ligand vertices, and edges. It uses STK BuildingBlocks, FunctionalGroups, AtomInfo, and DativeReactionFactory; it does not fork STK or copy its implementation. Metal and ligand vertex slot indices are stored separately from global vertex IDs. For a bidentate source whose non-donor core centroid lies exactly on the donor axis, the adapter uses STK's vertex API with a deterministic perpendicular fallback rather than passing a zero vector into STK's default orientation routine; the donor axis remains aligned to the two declared metal-edge positions.

Outputs include assembled.extxyz, topology.json, assembly_result.json, and byte-identical copies of every source fragment. The ASE file retains the output atom ID, fragment ID, source atom ID, source local index, role, and source BuildingBlock index arrays. The topology sidecar stores the exact internal/coordination edges, source EvidenceRefs, source hashes, recipe hash, declared distance bounds, observed assembled distances, and STK version/commit/wheel checksum. The STK geometry is an idealized construction, not an optimized or chemically approved result.

### Bounded topology-preserving placement ensemble

~~~python
topology = json.load(open("runs/fragment-assembly/topology.json", encoding="utf-8"))
seed_result = generate_rigid_body_placement_seeds(
    {"path": "runs/fragment-assembly/assembled.extxyz", "sha256": "<exact file SHA-256>"},
    topology,
    "runs/fragment-seeds",
    placement_count=12,  # bounded at 50
    random_seed=20261130,
    minimum_nonbonded_distance_angstrom=0.6,
)
~~~

The seed generator rotates each complete ligand fragment around its explicit donor axis. Mono-dentate fragments rotate around the declared metal-donor axis; bidentate fragments rotate around the two-donor axis. Donor coordinates stay fixed, so all internal and coordination edge lengths remain unchanged. A caller-supplied nonbonded overlap threshold filters colliding placements. Rejected overlaps and duplicate placements are counted; each retained seed has its own transforms and checksum.

This is a bounded placement ensemble, not a stochastic molecular dynamics engine, and it does not assign chemical energies.

### ASE constrained global search with injected calculator

~~~python
from ase.calculators.emt import EMT
import hashlib
import json

parameters = {"calculator": "EMT", "elements": ["Cu", "Pt"]}
parameters_sha256 = hashlib.sha256(
    json.dumps(parameters, sort_keys=True, separators=(",", ":")).encode("utf-8")
).hexdigest()

search = run_constrained_minima_hopping(
    {"path": "runs/fragment-assembly/assembled.extxyz", "sha256": "<exact file SHA-256>"},
    topology,
    {
        "total_steps": 10,
        "T0_kelvin": 1500.0,
        "Ediff0_ev": 1.0,
        "mdmin": 2,
        "fmax_ev_per_angstrom": 0.05,
        "minima_threshold_angstrom": 0.5,
        "hookean_force_constant_ev_per_angstrom2": 5.0,
        "minimum_nonbonded_distance_angstrom": 0.6,
        "cluster_rmsd_threshold_angstrom": 0.1,
        "random_seed": 42,
        "fixed_atom_ids": [],
        "plane_upper_bounds": [],
    },
    "runs/constrained-search",
    calculator=EMT(),
    calculator_provenance={
        "name": "ASE EMT",
        "version": "3.30.0",
        "parameters": parameters,
        "parameters_sha256": parameters_sha256,
    },
)
~~~

A real ASE Calculator-compatible object and its versioned parameter fingerprint are mandatory inputs. No built-in placement score or default chemistry model is substituted. ASE MinimaHopping supplies NVE hopping and its default QuasiNewton local relaxation. Hookean upper-distance restraints are generated for every explicitly declared internal and coordination edge; optional fixed atom IDs and plane restraints are also explicit. The adapter checks the declared lower/upper intervals and nonbonded-overlap gate after every accepted minimum. Since Hookean is an upper-distance restraint, short-distance repulsion remains the responsibility of the injected physical calculator and the lower-bound post-check.

Every ASE minimum is retained as an extxyz plus a JSON record with energy, maximum force, convergence, fixed-atom preservation, individual bond distances, overlap results, an identity-mapped topology fingerprint, and aligned RMSD cluster. ASE trajectory files do not reliably serialize arbitrary per-atom custom arrays, so the adapter verifies atom count, element order, cell and PBC against the input, then reattaches source identity arrays by the unchanged ASE atom-index order before writing each extxyz; it rejects any index-order mismatch. Clustering is only performed among candidates with the exact same atom identity map and topology fingerprint; it does not claim full graph-isomorphism or symmetry handling. ASE's raw hop log, minima trajectory, and per-hop trajectories are retained.

All results are explicitly marked UNAPPROVED_REVIEW_ONLY. No approval, Artifact registration, CP2K/DFT calculation, HPC submission, or CORR production task is performed.

## 5. Dependencies and licenses

Install the optional structure dependency set from this directory:

~~~bash
python -m pip install -r pipeline_contracts/model_plugins/structure/requirements.txt
~~~

| Dependency | Use | License / note |
|---|---|---|
| STK 2026.10.25.0 | Source-backed fragments, custom metal topology graph, donor/anchor mapping and constructed atom lineage | MIT. Python >=3.11. V3000 MOL/SDF reader; wheel SHA-256 a7eb6c42debb72d21e3889dc8a8a759e6ff76c6b47ff67d9504e1fa2b8ab1201. |
| ASE 3.30.0 | Atoms/file I/O, Hookean/FixAtoms constraints, MinimaHopping and QuasiNewton local minimization | LGPL-2.1-or-later. Python >=3.11. CI wheel SHA-256 09b3d209e8da4304af1102e1b9a5a62a12fb973e6a4cc2f5b4dec553e37301b2. |
| Packmol 21.2.3 | Molecular packing executable | MIT. The m3g/packmol GitHub repository was archived read-only on 2026-11-17; its README points to a complete rewrite as Packmol.jl. This adapter pins the Python-distributed legacy executable 21.2.3; review maintenance/security status before future upgrades. |
| ASE >=3.23 | Atom model, file I/O, neighbour-list QC, NEB and IDPP | GNU LGPL. |
| pymatgen >=2024.1 | Structures, supercells, slab generation and adsorption-site finding | MIT. |
| RDKit >=2024.3 | Optional organic SMILES/conformer conversion | BSD 3-Clause. |

Packmol version and executable probe are stored in the solvent provenance. ASE and pymatgen/RDKit versions are stored in the corresponding plugin result. No third-party algorithm source is copied into this package. The fragment-search optional pins are installed separately with pipeline_contracts/model_plugins/structure/requirements-fragment-search.txt. The audited alternatives and their licensing/API limits are summarized in docs/qa/FRAGMENT_ASSEMBLY_CONSTRAINED_SEARCH_ISSUE_81.md.

## 6. Tests

The real Packmol test executes the packmol command; under GitHub Actions, the test bootstraps the pinned packmol==21.2.3 wheel when the executable is not preinstalled. It is not a mocked process. The ASE IDPP tests use real ASE NEB and idpp_interpolate, including a mixed-element endpoint whose source atom order differs and whose FixAtoms constraint index is remapped by ASE.

~~~bash
python -m unittest discover -s tests -p "test_structure_plugins.py" -v
python -m pytest -q tests/model_plugins/structure
python -m unittest discover -s tests -v
python -m compileall -q pipeline_contracts tests examples
~~~

The Packmol test may be skipped in an offline local environment without Packmol installed. For a local real run, install requirements.txt first. The pymatgen and RDKit routes are optional dependencies and return explicit UNSUPPORTED status when unavailable.


## Model-neutral supported-cluster and fragment geometry transforms

The following builders are implemented in `supported_cluster.py` and registered
as model-neutral `BUILDER` capabilities. They operate on role-tagged ASE
`Atoms` structures and caller-supplied templates/configuration; they do not
select elements, adsorbates, molecular identities, or project-specific models.

- `classify_cluster_sites(structure, *, coordination_cutoff_angstrom=3.2, interface_height_angstrom=2.6, interface_contact_angstrom=2.8, top_height_tolerance_angstrom=1.0, edge_max_coordination=5) -> list[dict]`
- `adsorb_on_supported_cluster(structure, adsorbate_template, *, anchor_index=None, orientation_vector=None, required_site_classes=None, max_candidates=None, bond_length_angstrom=1.8, ...) -> AdsorptionBuildResult`
- `derive_adsorbate_variant(optimized_structure, adsorbate_indices, target_atom, functional_group, *, anchor_index=None, orientation_vector=None, bond_length_angstrom=1.1, bond_angle_degrees=109.5, reference_atom_index=None, ...) -> AdsorbateVariantResult`
- `slice_fragments_fixed_grid(structure, *, group_by=None, grid_parameters, include_groups=None) -> dict[str, FragmentSlice]`
- `export_sub_hessian_mask(structure, *, adsorbate_role="adsorbate", output_path=None) -> dict`

For adsorption, `role` must identify `support` and `cluster`; the template
supplies coordinates and an anchor atom. Required site-class counts are checked
before and after collision filtering. Derivation accepts an integer atom index
or a unique `atom_label`, `label`, or `atom_id` string and never moves the
optimized parent coordinates. Fragment slices preserve source coordinates and
carry `center_coordinates: false`, the exact source cell, the caller's CP2K
MGRID parameters, and a common grid-lock digest. The Sub-Hessian export uses
zero-based atom indices and a `true`-means-frozen mask.
