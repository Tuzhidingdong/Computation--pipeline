"""Real STK public-API Paddlewheel compatibility probe (synthetic CuNi-free labelled test).

No Mock, no CORR structure, no chemistry approval. Exports to ASE Atoms using
public STK Molecule APIs and verifies extxyz read-back.
"""
import hashlib
import json
import os
from collections import Counter
from pathlib import Path

import numpy as np
import stk
from ase import Atoms
from ase.data import chemical_symbols
from ase.io import read, write

ROOT = Path(r"F:\cp2k practical\outputs\cp_issue71_20261130")
OUT = ROOT / "artifacts"
OUT.mkdir(parents=True, exist_ok=True)

LIGAND_FGS = [
    stk.SmartsFunctionalGroupFactory(smarts="[#6]~[#7X2]~[#35]", bonders=(1,), deleters=()),
    stk.SmartsFunctionalGroupFactory(smarts="[#6]~[#7X2]~[#6]", bonders=(1,), deleters=()),
]
LIGAND_SMILES = [
    "C=NC/C=N/Br",
    "C=NC(C)/C=N/Br",
    "C=NC/C(C)=N/Br",
    "C=NC(C)/C(C)=N/Br",
]


def metal(symbol, charge=2):
    cls = {"Fe": stk.Fe, "Cu": stk.Cu}[symbol]
    return stk.BuildingBlock(
        smiles=f"[{symbol}+{charge}]",
        functional_groups=(stk.SingleAtom(cls(0, charge=charge)) for _ in range(4)),
        position_matrix=[[0, 0, 0]],
    )


def ligand(smiles):
    return stk.BuildingBlock(smiles, functional_groups=LIGAND_FGS)


def symbol_of(atom):
    return chemical_symbols[atom.get_atomic_number()]


def ase_export(mol, path):
    atoms = [a for a in mol.get_atoms()]
    symbols = [symbol_of(a) for a in atoms]
    positions = np.asarray(mol.get_position_matrix(), dtype=float)
    ase_atoms = Atoms(symbols=symbols, positions=positions, cell=[0, 0, 0], pbc=False)
    canonical = mol.get_canonical_atom_ids()
    bb_ids = []
    for info in mol.get_atom_infos():
        bb_ids.append(int(info.get_building_block_id()))
    stk_ids = []
    for atom in atoms:
        aid = atom.get_id()
        if atom in canonical:
            stk_ids.append(int(canonical[atom]))
        elif aid in canonical:
            stk_ids.append(int(canonical[aid]))
        else:
            stk_ids.append(-1)
    ase_atoms.set_array("stk_canonical_atom_id", np.asarray(stk_ids, dtype=np.int64))
    ase_atoms.set_array("stk_building_block_id", np.asarray(bb_ids, dtype=np.int64))
    write(str(path), ase_atoms, format="extxyz")
    return ase_atoms, stk_ids


def describe(label, mol, dest):
    atoms = [a for a in mol.get_atoms()]
    symbols = [symbol_of(a) for a in atoms]
    bonds = list(mol.get_bonds())
    dative = [
        (symbol_of(b.get_atom1()), symbol_of(b.get_atom2()), b.get_order())
        for b in bonds if abs(float(b.get_order()) - 9.0) < 1e-9
    ]
    metal_indices = [i for i, s in enumerate(symbols) if s in {"Fe", "Cu"}]
    ase_atoms, stk_ids = ase_export(mol, dest / "seed.extxyz")
    back = read(str(dest / "seed.extxyz"), format="extxyz")
    delta = float(np.max(np.abs(back.get_positions() - ase_atoms.get_positions())))
    result = {
        "label": label,
        "classification": "SYNTHETIC_TEST_FIXTURE_NOT_CORR",
        "num_atoms": mol.get_num_atoms(),
        "num_bonds": mol.get_num_bonds(),
        "element_counts": dict(Counter(symbols)),
        "metal_atom_indices": metal_indices,
        "dative_bond_count": len(dative),
        "dative_orders": sorted({x[2] for x in dative}),
        "dative_metal_to_N_count": sum(1 for a, b, _ in dative if (a in {"Fe", "Cu"} and b == "N") or (b in {"Fe", "Cu"} and a == "N")),
        "canonical_atom_ids_unique": len(set(stk_ids)) == len(stk_ids) and -1 not in stk_ids,
        "canonical_atom_id_range": [min(stk_ids), max(stk_ids)],
        "ase_readback": {
            "atom_count": len(back),
            "symbols_match": back.get_chemical_symbols() == symbols,
            "pbc": back.pbc.tolist(),
            "cell_zero": bool(np.allclose(back.cell.array, 0.0, atol=1e-12)),
            "finite_positions": bool(np.isfinite(back.positions).all()),
            "max_coordinate_delta_angstrom": delta,
            "stk_id_array_present": "stk_canonical_atom_id" in back.arrays,
            "stk_id_readback_match": bool(np.array_equal(
                np.asarray(back.arrays.get("stk_canonical_atom_id", []), dtype=np.int64), np.asarray(stk_ids))),
            "bb_id_array_present": "stk_building_block_id" in back.arrays,
        },
        "seed_sha256": hashlib.sha256((dest / "seed.extxyz").read_bytes()).hexdigest(),
    }
    return result


report = {"classification": "SYNTHETIC_STK_PADDLEWHEEL_API_COMPATIBILITY_NOT_CORR", "cases": {}}

# Case 1: two metal BuildingBlocks (Fe on both vertices) and four identical bidentate ligands.
lig = [ligand(LIGAND_SMILES[0]) for _ in range(4)]
mol1 = stk.ConstructedMolecule(topology_graph=stk.metal_complex.Paddlewheel(
    metals={metal("Fe"): (0, 1)},
    ligands={lig[i]: (i,) for i in range(4)},
))
d1 = OUT / "homogeneous"
d1.mkdir(exist_ok=True)
report["cases"]["homogeneous_fe_fe"] = describe("homogeneous Fe/Fe + 4 identical bidentate ligands", mol1, d1)

# Repeat identical inputs to verify stable identity and deterministic output.
d1b = OUT / "homogeneous_repeat"
d1b.mkdir(exist_ok=True)
mol1b = stk.ConstructedMolecule(topology_graph=stk.metal_complex.Paddlewheel(
    metals={metal("Fe"): (0, 1)},
    ligands={ligand(LIGAND_SMILES[0]): (i,) for i in range(4)},
))
report["cases"]["homogeneous_repeat"] = describe("repeat of case 1", mol1b, d1b)
report["repeatability"] = {
    "sha_equal": report["cases"]["homogeneous_fe_fe"]["seed_sha256"] == report["cases"]["homogeneous_repeat"]["seed_sha256"],
    "id_range_equal": report["cases"]["homogeneous_fe_fe"]["canonical_atom_id_range"] == report["cases"]["homogeneous_repeat"]["canonical_atom_id_range"],
}

# Case 2: heterogeneous metals Fe(0)/Cu(1) and four different ligands.
ligs = [ligand(s) for s in LIGAND_SMILES]
mol2 = stk.ConstructedMolecule(topology_graph=stk.metal_complex.Paddlewheel(
    metals={metal("Fe"): (0,), metal("Cu"): (1,)},
    ligands={ligs[i]: (i,) for i in range(4)},
))
d2 = OUT / "heterogeneous"
d2.mkdir(exist_ok=True)
report["cases"]["heterogeneous_fe_cu"] = describe("heterogeneous Fe/Cu + 4 distinct bidentate ligands", mol2, d2)
report["heterogeneous_ligands"] = {"ligand_smiles": LIGAND_SMILES, "metal_vertices": {"Fe": 0, "Cu": 1}}

# Case 3: attempt an explicitly attached axial H2O ligand using only the public vertex map.
axial = {"error": None, "status": "NOT_TESTED"}
try:
    water = stk.BuildingBlock("O", functional_groups=[stk.SingleAtom(stk.O(0))])
    ligand_map = {ligand(LIGAND_SMILES[0]): (i,) for i in range(4)}
    ligand_map[water] = (4,)
    stk.ConstructedMolecule(topology_graph=stk.metal_complex.Paddlewheel(
        metals={metal("Fe"): (0, 1)},
        ligands=ligand_map,
    ))
    axial["status"] = "UNEXPECTED_SUCCESS"
except Exception as exc:
    axial["status"] = "API_LIMITATION_CONFIRMED"
    axial["error"] = f"{type(exc).__name__}: {exc}"
report["axial_h2o"] = axial

p = ROOT / "reports" / "stk_probe_results.json"
p.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(json.dumps({
    "case1": {k: report["cases"]["homogeneous_fe_fe"][k] for k in ("num_atoms", "element_counts", "dative_bond_count", "dative_metal_to_N_count", "ase_readback", "seed_sha256")},
    "repeatability": report["repeatability"],
    "case2": {k: report["cases"]["heterogeneous_fe_cu"][k] for k in ("num_atoms", "element_counts", "dative_bond_count", "dative_metal_to_N_count", "seed_sha256")},
    "axial_h2o": axial,
}, indent=2)[:12000])
