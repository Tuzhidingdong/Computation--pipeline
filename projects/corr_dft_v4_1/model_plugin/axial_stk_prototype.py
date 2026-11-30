"""Synthetic-only STK prototype for an evidence-driven axial H2O site.

This module is deliberately NOT wired into the CORR production Builder.  It
uses documented STK extension points and refuses missing/ambiguous site data.
The example geometry and molecular building blocks are synthetic API fixtures.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import hashlib
import json
import math

STK_VERSION = "2026.10.25.0"
STK_WHEEL_SHA256 = "a7eb6c42debb72d21e3889dc8a8a759e6ff76c6b47ff67d9504e1fa2b8ab1201"
STK_GIT_COMMIT = "40224afeb9ecabfcbb4c420235d5171cd2b2e086"
PROTOTYPE_CLASSIFICATION = "SYNTHETIC_TEST_ONLY_NOT_CORR"
AXIAL_LIGAND_VERTEX_INDEX = 4
AXIAL_LIGAND_VERTEX_ID = 6


class AxialPrototypeInputError(ValueError):
    """Missing or contradictory source-driven topology/geometry input."""


def _finite_vector(value, label):
    try:
        vector = tuple(float(item) for item in value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise AxialPrototypeInputError(f"{label} must be a finite 3-vector") from exc
    if len(vector) != 3 or not all(math.isfinite(item) for item in vector):
        raise AxialPrototypeInputError(f"{label} must be a finite 3-vector")
    return vector


def validate_site_inputs(geometry):
    """Validate explicit coordinates; never derive an axial site from formula."""
    required = (
        "metal_positions_angstrom",
        "equatorial_ligand_positions_angstrom",
        "axial_metal_vertex",
        "axial_direction_unit_vector",
        "axial_site_position_angstrom",
    )
    missing = [key for key in required if key not in geometry]
    if missing:
        raise AxialPrototypeInputError(
            "source-driven geometry is incomplete; missing " + ", ".join(missing)
        )

    metals = tuple(
        _finite_vector(value, f"metal_positions_angstrom[{index}]")
        for index, value in enumerate(geometry["metal_positions_angstrom"])
    )
    ligands = tuple(
        _finite_vector(value, f"equatorial_ligand_positions_angstrom[{index}]")
        for index, value in enumerate(geometry["equatorial_ligand_positions_angstrom"])
    )
    if len(metals) != 2 or len(ligands) != 4:
        raise AxialPrototypeInputError(
            "exactly two metal positions and four equatorial ligand positions are required"
        )
    target = geometry["axial_metal_vertex"]
    if isinstance(target, bool) or target not in (0, 1):
        raise AxialPrototypeInputError("axial_metal_vertex must explicitly select metal vertex 0 or 1")

    direction = _finite_vector(
        geometry["axial_direction_unit_vector"], "axial_direction_unit_vector"
    )
    norm = math.sqrt(sum(value * value for value in direction))
    if not math.isclose(norm, 1.0, rel_tol=0.0, abs_tol=1e-8):
        raise AxialPrototypeInputError("axial_direction_unit_vector must already be unit-normalized")

    site = _finite_vector(geometry["axial_site_position_angstrom"], "axial_site_position_angstrom")
    delta = tuple(site[i] - metals[target][i] for i in range(3))
    distance = math.sqrt(sum(value * value for value in delta))
    if distance <= 0:
        raise AxialPrototypeInputError("axial site must be distinct from the selected metal position")
    observed_direction = tuple(value / distance for value in delta)
    if any(not math.isclose(a, b, rel_tol=0.0, abs_tol=1e-8)
           for a, b in zip(observed_direction, direction)):
        raise AxialPrototypeInputError(
            "axial site position and explicitly declared direction do not identify the same site"
        )
    return {
        "metal_positions_angstrom": metals,
        "equatorial_ligand_positions_angstrom": ligands,
        "axial_metal_vertex": target,
        "axial_direction_unit_vector": direction,
        "axial_site_position_angstrom": site,
        "axial_metal_site_distance_angstrom": distance,
    }


def _make_metal_block(stk, element, charge, functional_group_count):
    atom_type = getattr(stk, element, None)
    if atom_type is None:
        raise AxialPrototypeInputError(f"STK has no public atom class for metal element {element!r}")
    smiles = f"[{element}+{charge}]" if charge > 0 else f"[{element}]"
    block = stk.BuildingBlock(
        smiles=smiles,
        functional_groups=(
            stk.SingleAtom(atom_type(0, charge=charge))
            for _ in range(functional_group_count)
        ),
        position_matrix=[[0.0, 0.0, 0.0]],
    )
    if block.get_num_atoms() != 1 or block.get_num_functional_groups() != functional_group_count:
        raise AxialPrototypeInputError(f"{element} synthetic metal BuildingBlock does not match its site degree")
    return block


def _make_donor_block(stk, smiles, atomic_number, expected_donors):
    source = stk.BuildingBlock(smiles=smiles)
    donor_atoms = tuple(atom for atom in source.get_atoms()
                        if atom.get_atomic_number() == atomic_number)
    if len(donor_atoms) != expected_donors:
        raise AxialPrototypeInputError(
            f"synthetic BuildingBlock {smiles!r} has {len(donor_atoms)} donor atoms; "
            f"expected {expected_donors}"
        )
    groups = tuple(
        stk.GenericFunctionalGroup(
            atoms=(atom,), bonders=(atom,), deleters=(), placers=(atom,)
        )
        for atom in donor_atoms
    )
    return stk.BuildingBlock.init_from_molecule(molecule=source, functional_groups=groups)


def _source_atom_labels(prefix, block):
    return [f"{prefix}:atom-{atom.get_id():03d}" for atom in block.get_atoms()]


def _make_topology(stk, geometry, metal_blocks, ligand_blocks, water_block):
    """Build a MetalComplex subclass using STK's documented custom-topology API."""
    metal0 = stk.metal_complex.MetalVertex(0, geometry["metal_positions_angstrom"][0])
    metal1 = stk.metal_complex.MetalVertex(1, geometry["metal_positions_angstrom"][1])
    ligand_vertices = tuple(
        stk.metal_complex.BiDentateLigandVertex(index + 2, position)
        for index, position in enumerate(geometry["equatorial_ligand_positions_angstrom"])
    )
    axial_ligand_vertex_index = AXIAL_LIGAND_VERTEX_INDEX
    axial_vertex_id = AXIAL_LIGAND_VERTEX_ID
    axial_vertex = stk.metal_complex.MonoDentateLigandVertex(
        axial_vertex_id, geometry["axial_site_position_angstrom"]
    )
    metals = (metal0, metal1)
    edges = []
    edge_id = 0
    for ligand_vertex in ligand_vertices:
        for metal_vertex in metals:
            edges.append(stk.Edge(edge_id, metal_vertex, ligand_vertex))
            edge_id += 1
    target_metal = metals[geometry["axial_metal_vertex"]]
    edges.append(stk.Edge(edge_id, target_metal, axial_vertex))

    # These class-level prototype attributes are the documented STK extension
    # points shown in its "Creating New Topology Graphs with Existing Vertices"
    # example; no Paddlewheel class or private implementation is modified.
    class SourceDrivenAxialMetalComplex(stk.metal_complex.MetalComplex):
        _metal_vertex_prototypes = metals
        _ligand_vertex_prototypes = (*ligand_vertices, axial_vertex)
        _edge_prototypes = tuple(edges)

    metal_map = {
        metal_blocks["Cu"]: (0,),
        metal_blocks["Sn"]: (1,),
    }
    ligand_map = {
        ligand_blocks[0]: (0,),
        ligand_blocks[1]: (1,),
        ligand_blocks[2]: (2,),
        ligand_blocks[3]: (3,),
        water_block: (axial_ligand_vertex_index,),
    }
    reaction_factory = stk.DativeReactionFactory(
        stk.GenericReactionFactory(
            bond_orders={
                frozenset({stk.GenericFunctionalGroup, stk.SingleAtom}): 9,
            },
        ),
    )
    topology = SourceDrivenAxialMetalComplex(
        metals=metal_map,
        ligands=ligand_map,
        reaction_factory=reaction_factory,
        num_processes=1,
    )
    return topology


def run_synthetic_axial_prototype(output_dir):
    """Construct a synthetic Cu/Sn + four chelates + one axial H2O with real STK."""
    from importlib import metadata
    import numpy as np
    import stk
    from ase import Atoms
    from ase.data import chemical_symbols
    from ase.io import read, write

    installed = metadata.version("stk")
    if installed != STK_VERSION:
        raise RuntimeError(f"requires stk=={STK_VERSION}; found {installed}")

    geometry_input = {
        # Synthetic-only coordinates, in Angstrom. They are deliberately explicit.
        "metal_positions_angstrom": [[-1.05, 0.0, 0.0], [1.05, 0.0, 0.0]],
        "equatorial_ligand_positions_angstrom": [
            [0.0, 2.10, 0.0], [0.0, 0.0, 2.10],
            [0.0, -2.10, 0.0], [0.0, 0.0, -2.10],
        ],
        "axial_metal_vertex": 1,
        "axial_direction_unit_vector": [1.0, 0.0, 0.0],
        "axial_site_position_angstrom": [3.15, 0.0, 0.0],
    }
    geometry = validate_site_inputs(geometry_input)

    # Cu is the four-coordinate test site; Sn is the selected five-coordinate
    # site. Each is a distinct metal BuildingBlock with its own formal charge.
    metal_blocks = {
        "Cu": _make_metal_block(stk, "Cu", charge=2, functional_group_count=4),
        "Sn": _make_metal_block(stk, "Sn", charge=2, functional_group_count=5),
    }
    # Two intentionally different donor/protonation variants, each used twice.
    neutral = _make_donor_block(stk, "NCCN", atomic_number=7, expected_donors=2)
    deprotonated = _make_donor_block(stk, "[NH-]CC[NH-]", atomic_number=7, expected_donors=2)
    # Build a distinct BuildingBlock object for each placement; do not share
    # one mutable placement object across topology vertices.
    ligand_blocks = (
        neutral,
        deprotonated,
        _make_donor_block(stk, "NCCN", atomic_number=7, expected_donors=2),
        _make_donor_block(stk, "[NH-]CC[NH-]", atomic_number=7, expected_donors=2),
    )
    # A separate H2O BuildingBlock with the oxygen explicitly selected as donor.
    water = _make_donor_block(stk, "O", atomic_number=8, expected_donors=1)

    placements = {}
    for name, block in metal_blocks.items():
        placements[id(block)] = {
            "placement_id": f"metal-{name}-vertex-{0 if name == 'Cu' else 1}",
            "building_block_id": f"metal-{name}",
            "role": "metal",
            "vertex_index": 0 if name == "Cu" else 1,
            "vertex_id": 0 if name == "Cu" else 1,
            "source_atom_ids": _source_atom_labels(name, block),
        }
    ligand_roles = (
        ("L-neutral", "neutral_ethylenediamine", "neutral; formal charge 0"),
        ("L-deprotonated", "deprotonated_ethylenediamide", "both N donors deprotonated; formal charge -2"),
        ("L-neutral-repeat", "neutral_ethylenediamine", "neutral; formal charge 0"),
        ("L-deprotonated-repeat", "deprotonated_ethylenediamide", "both N donors deprotonated; formal charge -2"),
    )
    for index, (block, labels) in enumerate(zip(ligand_blocks, ligand_roles)):
        placement_id, block_id, protonation = labels
        placements[id(block)] = {
            "placement_id": placement_id,
            "building_block_id": block_id,
            "role": "equatorial_ligand",
            "protonation_state": protonation,
            "vertex_index": index,
            "vertex_id": index + 2,
            "source_atom_ids": _source_atom_labels(block_id, block),
        }
    placements[id(water)] = {
        "placement_id": "axial-water-at-sn-site",
        "building_block_id": "H2O",
        "role": "axial_ligand",
        "vertex_index": AXIAL_LIGAND_VERTEX_INDEX,
        "vertex_id": AXIAL_LIGAND_VERTEX_ID,
        "donor_element": "O",
        "source_atom_ids": _source_atom_labels("H2O", water),
    }

    topology = _make_topology(stk, geometry, metal_blocks, ligand_blocks, water)
    constructed = stk.ConstructedMolecule(topology_graph=topology)
    atoms = tuple(constructed.get_atoms())
    infos = tuple(constructed.get_atom_infos())
    if not atoms or len(atoms) != len(infos):
        raise AssertionError("STK did not return one AtomInfo per constructed atom")
    info_by_atom = {info.get_atom().get_id(): info for info in infos}
    if len(info_by_atom) != len(atoms):
        raise AssertionError("constructed atom IDs are not unique")

    mapping = {}
    source_block_by_atom = {}
    numbers, positions, bb_indices, local_indices = [], [], [], []
    for atom in atoms:
        info = info_by_atom[atom.get_id()]
        source_block = info.get_building_block()
        source_atom = info.get_building_block_atom()
        if source_block is None or source_atom is None:
            raise AssertionError(f"atom {atom.get_id()} lacks source BuildingBlock identity")
        placement = placements.get(id(source_block))
        if placement is None:
            raise AssertionError(f"atom {atom.get_id()} maps to an undeclared BuildingBlock")
        local_id = int(source_atom.get_id())
        labels = placement["source_atom_ids"]
        if not 0 <= local_id < len(labels):
            raise AssertionError(f"source local atom {local_id} has no declared identity")
        output_id = f"{placement['placement_id']}:{labels[local_id]}"
        if output_id in mapping:
            raise AssertionError(f"duplicate output atom identity {output_id}")
        mapping[output_id] = {
            "output_atom_index": int(atom.get_id()),
            "source_atom_id": labels[local_id],
            "source_local_atom_index": local_id,
            "building_block_id": placement["building_block_id"],
            "placement_id": placement["placement_id"],
            "role": placement["role"],
            "vertex_index": placement.get("vertex_index"),
            "vertex_id": placement.get("vertex_id"),
            "element": chemical_symbols[atom.get_atomic_number()],
            "formal_charge": int(atom.get_charge()),
        }
        source_block_by_atom[atom.get_id()] = placement
        numbers.append(atom.get_atomic_number())
        positions.append(np.asarray(constructed.get_position_matrix()[atom.get_id()], dtype=float))
        bb_indices.append(int(info.get_building_block_id()))
        local_indices.append(local_id)

    if len(mapping) != sum(len(record["source_atom_ids"]) for record in placements.values()):
        raise AssertionError("not every input BuildingBlock atom has exactly one output identity")
    if not np.isfinite(np.asarray(positions, dtype=float)).all():
        raise AssertionError("STK returned non-finite coordinates")

    coordination_edges = []
    for bond in constructed.get_bonds():
        if int(bond.get_order()) != 9:
            continue
        left_id = int(bond.get_atom1().get_id())
        right_id = int(bond.get_atom2().get_id())
        left = source_block_by_atom[left_id]
        right = source_block_by_atom[right_id]
        if left["role"] == "metal" and right["role"] != "metal":
            metal_side, ligand_side = left, right
            metal_atom_id, ligand_atom_id = left_id, right_id
        elif right["role"] == "metal" and left["role"] != "metal":
            metal_side, ligand_side = right, left
            metal_atom_id, ligand_atom_id = right_id, left_id
        else:
            raise AssertionError("dative edge does not connect exactly one metal and one ligand")
        metal_map = mapping[next(key for key, value in mapping.items()
                                  if value["output_atom_index"] == metal_atom_id)]
        ligand_map = mapping[next(key for key, value in mapping.items()
                                   if value["output_atom_index"] == ligand_atom_id)]
        coordination_edges.append({
            "metal_building_block": metal_side["building_block_id"],
            "metal_placement_id": metal_side["placement_id"],
            "metal_atom_id": metal_map["source_atom_id"],
            "ligand_building_block": ligand_side["building_block_id"],
            "ligand_placement_id": ligand_side["placement_id"],
            "ligand_atom_id": ligand_map["source_atom_id"],
            "bond_order": 9,
        })

    axial_edges = [edge for edge in coordination_edges
                   if edge["ligand_building_block"] == "H2O"]
    if len(coordination_edges) != 9 or len(axial_edges) != 1:
        raise AssertionError(
            f"expected eight equatorial plus one axial dative edge; got {len(coordination_edges)}"
        )
    if axial_edges[0]["metal_building_block"] != "metal-Sn":
        raise AssertionError("axial water was not attached to the explicitly selected Sn vertex")

    symbols = [chemical_symbols[atom.get_atomic_number()] for atom in atoms]
    composition = dict(Counter(symbols))
    formula = Atoms(numbers=numbers).get_chemical_formula(mode="hill")
    total_charge = sum(int(atom.get_charge()) for atom in atoms)

    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    xyz_path = root / "synthetic_axial_h2o.extxyz"
    sidecar_path = root / "synthetic_axial_h2o_topology.json"
    ase_atoms = Atoms(
        numbers=numbers, positions=np.asarray(positions, dtype=float),
        cell=np.zeros((3, 3)), pbc=False,
    )
    ase_atoms.set_array("output_atom_index", np.arange(len(atoms), dtype=np.int64))
    ase_atoms.set_array("source_building_block_index", np.asarray(bb_indices, dtype=np.int64))
    ase_atoms.set_array("source_local_atom_index", np.asarray(local_indices, dtype=np.int64))
    write(str(xyz_path), ase_atoms, format="extxyz")
    readback = read(str(xyz_path), format="extxyz")
    if len(readback) != len(atoms):
        raise AssertionError("ASE extxyz read-back changed atom count")
    if readback.get_chemical_symbols() != ase_atoms.get_chemical_symbols():
        raise AssertionError("ASE extxyz read-back changed element identities")
    if not np.array_equal(readback.arrays["output_atom_index"], ase_atoms.arrays["output_atom_index"]):
        raise AssertionError("ASE extxyz read-back lost output atom IDs")
    if not np.array_equal(readback.arrays["source_building_block_index"], ase_atoms.arrays["source_building_block_index"]):
        raise AssertionError("ASE extxyz read-back lost BuildingBlock identity")
    if not np.array_equal(readback.arrays["source_local_atom_index"], ase_atoms.arrays["source_local_atom_index"]):
        raise AssertionError("ASE extxyz read-back lost source local atom IDs")
    if readback.pbc.tolist() != [False, False, False] or not np.allclose(readback.cell.array, 0.0):
        raise AssertionError("ASE extxyz read-back did not preserve non-periodic zero-cell semantics")
    if not np.isfinite(readback.positions).all():
        raise AssertionError("ASE extxyz read-back contains non-finite coordinates")

    sidecar = {
        "classification": PROTOTYPE_CLASSIFICATION,
        "provider": {
            "name": "stk",
            "version": STK_VERSION,
            "git_commit": STK_GIT_COMMIT,
            "wheel_sha256": STK_WHEEL_SHA256,
            "license": "MIT",
        },
        "topology": {
            "kind": "documented_custom_stk_metal_complex_subclass",
            "metal_vertices": [{"vertex_id": 0, "element": "Cu"}, {"vertex_id": 1, "element": "Sn"}],
            "equatorial_ligand_vertex_indices": [0, 1, 2, 3],
            "equatorial_ligand_vertex_ids": [2, 3, 4, 5],
            "axial_ligand_vertex_index": AXIAL_LIGAND_VERTEX_INDEX,
            "axial_ligand_vertex_id": AXIAL_LIGAND_VERTEX_ID,
            "axial_target_metal_vertex": geometry["axial_metal_vertex"],
            "axial_direction_unit_vector": geometry["axial_direction_unit_vector"],
            "axial_site_position_angstrom": geometry["axial_site_position_angstrom"],
            "axial_metal_site_distance_angstrom": geometry["axial_metal_site_distance_angstrom"],
        },
        "ligand_variants": [
            {"building_block_id": "neutral_ethylenediamine", "smiles": "NCCN", "formal_charge": 0,
             "protonation_state": "neutral"},
            {"building_block_id": "deprotonated_ethylenediamide", "smiles": "[NH-]CC[NH-]",
             "formal_charge": -2, "protonation_state": "both N donors deprotonated"},
        ],
        "composition": composition,
        "formula": formula,
        "total_formal_charge": total_charge,
        "coordination_edge_count": len(coordination_edges),
        "coordination_edges": coordination_edges,
        "atom_mapping_count": len(mapping),
        "source_atom_mapping": mapping,
        "ase_extxyz": {
            "file": xyz_path.name,
            "sha256": hashlib.sha256(xyz_path.read_bytes()).hexdigest(),
            "readback_atom_count": len(readback),
            "pbc": readback.pbc.tolist(),
            "cell_angstrom": readback.cell.array.tolist(),
            "finite_coordinates": bool(np.isfinite(readback.positions).all()),
            "max_position_delta_angstrom": float(np.max(np.abs(readback.positions - ase_atoms.positions))),
        },
        "production_ready": False,
        "scientific_validity": "NOT_ASSESSED_SYNTHETIC_API_TEST_ONLY",
        "real_CORR_source_evidence": "NOT_PROVIDED",
    }
    sidecar_path.write_text(json.dumps(sidecar, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Repeat the same API call. The check records deterministic output or a
    # bounded positional deviation; no optimizer or stochastic search is used.
    repeated = stk.ConstructedMolecule(
        topology_graph=_make_topology(stk, geometry, metal_blocks, ligand_blocks, water)
    )
    repeat_delta = float(np.max(np.abs(
        np.asarray(repeated.get_position_matrix(), dtype=float) -
        np.asarray(constructed.get_position_matrix(), dtype=float)
    )))
    if not math.isfinite(repeat_delta) or repeat_delta > 1e-7:
        raise AssertionError(f"identical synthetic inputs were not reproducible: max delta {repeat_delta}")

    result = {
        "status": "PASS",
        "classification": PROTOTYPE_CLASSIFICATION,
        "stk_version": installed,
        "atom_count": len(atoms),
        "formula": formula,
        "element_composition": composition,
        "total_formal_charge": total_charge,
        "equatorial_bidentate_ligand_placements": 4,
        "distinct_ligand_protonation_variants": 2,
        "metal_building_blocks": ["Cu", "Sn"],
        "axial_h2o_placement_count": 1,
        "axial_target_metal": "Sn",
        "coordination_edge_count": len(coordination_edges),
        "atom_mapping_count": len(mapping),
        "extxyz_readback": sidecar["ase_extxyz"],
        "repeatability_max_position_delta_angstrom": repeat_delta,
        "production_ready": False,
    }
    (root / "acceptance.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return result


__all__ = [
    "AxialPrototypeInputError",
    "PROTOTYPE_CLASSIFICATION",
    "run_synthetic_axial_prototype",
    "validate_site_inputs",
]
