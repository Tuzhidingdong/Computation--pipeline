"""Fast, optional xTB/MACE geometry pre-relaxation with auditable receipts.

The operation never substitutes a different calculator when an optional backend
is missing. Input structures are copied and their atom ordering/metadata is
preserved in the returned StructureMapping.
"""
from __future__ import annotations

from copy import deepcopy
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

SCHEMA_VERSION = "1.0.0"
OPERATION_ID = "fast_prerelax_geometry"
_HARTREE_TO_EV = 27.211386245988
_HARTREE_PER_BOHR_TO_EV_PER_ANGSTROM = 51.4220674763

# Covalent radii (angstrom) for common molecular and transition-metal elements.
# ASE's complete periodic-table values are used when ASE is present.
_COVALENT_RADII = {
    "H": 0.31, "He": 0.28, "Li": 1.28, "Be": 0.96, "B": 0.84,
    "C": 0.76, "N": 0.71, "O": 0.66, "F": 0.57, "Ne": 0.58,
    "Na": 1.66, "Mg": 1.41, "Al": 1.21, "Si": 1.11, "P": 1.07,
    "S": 1.05, "Cl": 1.02, "Ar": 1.06, "K": 2.03, "Ca": 1.76,
    "Ti": 1.60, "V": 1.53, "Cr": 1.39, "Mn": 1.39, "Fe": 1.32,
    "Co": 1.26, "Ni": 1.24, "Cu": 1.32, "Zn": 1.22, "Ga": 1.22,
    "Ge": 1.20, "As": 1.19, "Se": 1.20, "Br": 1.20, "Kr": 1.16,
    "Rb": 2.20, "Sr": 1.95, "Zr": 1.75, "Nb": 1.64, "Mo": 1.54,
    "Ru": 1.46, "Rh": 1.42, "Pd": 1.39, "Ag": 1.45, "Cd": 1.44,
    "Sn": 1.39, "Sb": 1.39, "Te": 1.38, "I": 1.39, "Cs": 2.44,
    "Ba": 2.15, "W": 1.62, "Re": 1.51, "Os": 1.44, "Ir": 1.41,
    "Pt": 1.36, "Au": 1.36, "Hg": 1.32, "Pb": 1.46,
}


class FastPrerelaxError(ValueError):
    """Invalid structure or recipe supplied to fast_prerelax_geometry."""


def _blocked(backend: str, code: str, message: str, **details: Any) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "operation_id": OPERATION_ID,
        "backend": backend,
        "status": "BLOCKED",
        "blockers": [{"code": code, "message": message, **details}],
        "approval": {"scientific_approval": False, "production_ready": False},
    }


def _as_float_matrix(value: Any, shape: tuple[int, ...], label: str) -> np.ndarray:
    try:
        array = np.asarray(value, dtype=float)
    except (TypeError, ValueError) as exc:
        raise FastPrerelaxError(f"{label} must contain finite numbers") from exc
    if array.shape != shape or not np.isfinite(array).all():
        raise FastPrerelaxError(f"{label} must have shape {shape} and finite values")
    return array


def _structure_mapping(structure: Any) -> dict[str, Any]:
    if isinstance(structure, Mapping):
        result = deepcopy(dict(structure))
        species = result.get("species", result.get("elements"))
        positions = result.get("positions_angstrom", result.get("positions"))
        cell = result.get("cell_angstrom", result.get("cell", np.zeros((3, 3))))
        pbc = result.get("periodic_boundary_conditions", result.get("pbc", [False, False, False]))
    elif all(hasattr(structure, key) for key in ("get_chemical_symbols", "get_positions")):
        species = list(structure.get_chemical_symbols())
        positions = structure.get_positions()
        cell = np.asarray(getattr(structure, "cell", np.zeros((3, 3))), dtype=float)
        pbc = np.asarray(getattr(structure, "pbc", [False, False, False]), dtype=bool)
        arrays = getattr(structure, "arrays", {})
        result = {
            "schema_version": SCHEMA_VERSION,
            "structure_type": "atomic_structure",
            "arrays": {
                str(key): np.asarray(value).tolist()
                for key, value in arrays.items()
                if key not in {"numbers", "positions"}
            },
        }
    else:
        raise FastPrerelaxError("structure must be a StructureMapping or ASE Atoms object")

    if not isinstance(species, (list, tuple)) or not species:
        raise FastPrerelaxError("structure.species must be a non-empty sequence")
    symbols = [str(item).strip() for item in species]
    if any(not item for item in symbols):
        raise FastPrerelaxError("structure species must be non-empty chemical symbols")
    coords = _as_float_matrix(positions, (len(symbols), 3), "structure.positions_angstrom")
    cell_array = _as_float_matrix(cell, (3, 3), "structure.cell_angstrom")
    pbc_array = np.asarray(pbc, dtype=bool)
    if pbc_array.shape == ():
        pbc_array = np.repeat(bool(pbc_array), 3)
    if pbc_array.shape != (3,):
        raise FastPrerelaxError("structure.periodic_boundary_conditions must contain three booleans")
    arrays = result.get("arrays", {})
    if not isinstance(arrays, Mapping):
        raise FastPrerelaxError("structure.arrays must be an object")
    normalized_arrays = deepcopy(dict(arrays))
    for key, value in normalized_arrays.items():
        if isinstance(value, list) and len(value) != len(symbols):
            raise FastPrerelaxError(f"structure.arrays.{key} must contain one value per atom")
    result.update({
        "schema_version": result.get("schema_version", SCHEMA_VERSION),
        "structure_type": result.get("structure_type", "atomic_structure"),
        "atom_count": len(symbols),
        "species": symbols,
        "positions_angstrom": coords.tolist(),
        "cell_angstrom": cell_array.tolist(),
        "periodic_boundary_conditions": pbc_array.tolist(),
        "arrays": normalized_arrays,
    })
    result.pop("elements", None)
    result.pop("positions", None)
    result.pop("cell", None)
    result.pop("pbc", None)
    return result


def _validate_indices(value: Any, count: int, label: str) -> list[int]:
    if value is None:
        return []
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise FastPrerelaxError(f"{label} must be a sequence of zero-based atom indices")
    indices = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int):
            raise FastPrerelaxError(f"{label} must contain integer atom indices")
        if item < 0 or item >= count:
            raise FastPrerelaxError(f"{label} contains out-of-range atom index {item}")
        indices.append(item)
    if len(indices) != len(set(indices)):
        raise FastPrerelaxError(f"{label} must not contain duplicate atom indices")
    return sorted(indices)


def _pair_distance(left: np.ndarray, right: np.ndarray, cell: np.ndarray, pbc: np.ndarray) -> float:
    delta = right - left
    if pbc.any():
        if abs(float(np.linalg.det(cell))) < 1.0e-10:
            raise FastPrerelaxError("periodic structure requires a non-singular 3x3 cell")
        fractional = delta @ np.linalg.inv(cell)
        fractional[pbc] -= np.round(fractional[pbc])
        delta = fractional @ cell
    return float(np.linalg.norm(delta))


def _covalent_radius(symbol: str) -> float | None:
    if symbol in _COVALENT_RADII:
        return _COVALENT_RADII[symbol]
    try:
        from ase.data import atomic_numbers, covalent_radii
        number = atomic_numbers.get(symbol)
        if number:
            radius = float(covalent_radii[number])
            if math.isfinite(radius) and radius > 0:
                return radius
    except Exception:
        pass
    return None


def _explicit_bonds(structure: Mapping[str, Any], recipe: Mapping[str, Any], count: int) -> set[tuple[int, int]] | None:
    raw: Any = recipe.get("topology")
    if isinstance(raw, Mapping):
        raw = raw.get("bonds")
    if raw is None:
        raw = structure.get("bonds")
    if raw is None:
        return None
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise FastPrerelaxError("explicit topology bonds must be a sequence")
    pairs: set[tuple[int, int]] = set()
    for item in raw:
        if isinstance(item, Mapping):
            left = item.get("i", item.get("atom_i", item.get("source_index")))
            right = item.get("j", item.get("atom_j", item.get("target_index")))
        elif isinstance(item, Sequence) and not isinstance(item, (str, bytes)) and len(item) >= 2:
            left, right = item[0], item[1]
        else:
            raise FastPrerelaxError("each explicit bond must provide two zero-based atom indices")
        if any(isinstance(index, bool) or not isinstance(index, int) for index in (left, right)):
            raise FastPrerelaxError("explicit bond atom indices must be integers")
        if left < 0 or right < 0 or left >= count or right >= count or left == right:
            raise FastPrerelaxError("explicit bond contains invalid atom indices")
        pairs.add(tuple(sorted((left, right))))
    return pairs


def _infer_bonds(mapping: Mapping[str, Any]) -> set[tuple[int, int]] | None:
    species = mapping["species"]
    radii = [_covalent_radius(item) for item in species]
    if any(value is None for value in radii):
        return None
    positions = np.asarray(mapping["positions_angstrom"], dtype=float)
    cell = np.asarray(mapping["cell_angstrom"], dtype=float)
    pbc = np.asarray(mapping["periodic_boundary_conditions"], dtype=bool)
    bonds: set[tuple[int, int]] = set()
    for i in range(len(species)):
        for j in range(i + 1, len(species)):
            distance = _pair_distance(positions[i], positions[j], cell, pbc)
            cutoff = 1.20 * (float(radii[i]) + float(radii[j]))
            if 0.1 < distance <= cutoff:
                bonds.add((i, j*))
    return bonds


def _topology_summary(before: Mapping[str, Any], after: Mapping[str, Any], recipe: Mapping[str, Any]) -> dict[str, Any]:
    explicit = _explicit_bonds(before, recipe, len(before["species"]))
    method = "explicit_input_bonds_vs_post_relaxation_geometry" if explicit is not None else "covalent_radius_distance_inference"
    before_bonds = explicit if explicit is not None else _infer_bonds(before)
    after_bonds = _infer_bonds(after)
    if before_bonds is None or after_bonds is None:
        return {
            "status": "NOT_ASSESSED",
            "method": method,
            "reason": "no covalent-radius data for at least one element; supply recipe.topology.bonds for an explicit topology check",
            "bond_count_before": None,
            "bond_count_after": None,
            "conserved_bond_count": None,
            "broken_bonds": [],
            "formed_bonds": [],
            "preserved": None,
        }
    conserved = sorted(before_bonds & after_bonds)
    broken = sorted(before_bonds - after_bonds)
    formed = sorted(after_bonds - before_bonds)
    return {
        "status": "PASS" if not broken and not formed else "CHANGED",
        "method": method,
        "bond_count_before": len(before_bonds),
        "bond_count_after": len(after_bonds),
        "conserved_bond_count": len(conserved),
        "broken_bonds": [list(item) for item in broken],
        "formed_bonds": [list(item) for item in formed],
        "preserved": not broken and not formed,
    }


def _aligned_rmsd(left: Any, right: Any) -> float:
    a = np.asarray(left, dtype=float)
    b = np.asarray(right, dtype=float)
    if a.shape != b.shape or a.ndim != 2 or a.shape[1] != 3:
        raise FastPrerelaxError("RMSD requires matching N x 3 coordinate arrays")
    a0 = a - a.mean(axis=0)
    b0 = b - b.mean(axis=0)
    u, _, vt = np.linalg.svd(a0.T @ b0)
    correction = np.eye(3)
    correction[2, 2] = 1.0 if np.linalg.det(u @ vt) >= 0 else -1.0
    rotation = u @ correction @ vt
    return float(np.sqrt(np.mean(np.sum((a0 @ rotation - b0) ** 2, axis=1))))


def _xyz_text(mapping: Mapping[str, Any]) -> str:
    lines = [str(len(mapping["species"])), "generated by fast_prerelax_geometry"]
    for symbol, xyz in zip(mapping["species"], mapping["positions_angstrom"]):
        lines.append(f"{symbol:2s} {xyz[0]: .12f} {xyz[1]: .12f} {xyz[2]: .12f}")
    return "\n".join(lines) + "\n"


def _read_xyz(path: Path, expected_species: Sequence[str]) -> np.ndarray:
    if not path.is_file():
        raise FastPrerelaxError(f"xTB did not create optimized geometry {path.name}")
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) < len(expected_species) + 2:
        raise FastPrerelaxError("xTB optimized XYZ is truncated")
    try:
        count = int(lines[0].strip())
    except ValueError as exc:
        raise FastPrerelaxError("xTB optimized XYZ has an invalid atom-count line") from exc
    if count != len(expected_species):
        raise FastPrerelaxError("xTB changed the atom count during optimization")
    symbols, coords = [], []
    for line in lines[2:2 + count]:
        fields = line.split()
        if len(fields) < 4:
            raise FastPrerelaxError("xTB optimized XYZ contains an invalid coordinate row")
        symbols.append(fields[0])
        coords.append([float(value) for value in fields[1:4]])
    if symbols != list(expected_species):
        raise FastPrerelaxError("xTB changed chemical species order during optimization")
    result = np.array(coords, dtype=float)
    if result.shape != (count, 3) or not np.isfinite(result).all():
        raise FastPrerelaxError("xTB optimized XYZ contains non-finite coordinates")
    return result


def _xtb_energy_ev(stdout: str) -> float:
    matches = re.findall(r"TOTAL\\s+ENERGY\s+([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Eedd][-+]?\d+)?)", stdout, re.I)
    if not matches:
        raise FastPrerelaxError("xTB output does not contain a parseable TOTAL ENERGY")
    return float(matches[-1].replace("D", "E").replace("d", "e")) * _HARTREE_TO_EV


def _xtb_fmax_ev_angstrom(gradient_path: Path, atom_count: int, fixed_indices: Sequence[int] = ()) -> float:
    if not gradient_path.is_file():
        raise FastPrerelaxError("xTB --grad did not create the Turbomole gradient file")
    lines = gradient_path.read_text(encoding="utf-8").splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip().lower() in {"$grad", "$gradient"}), None)
    if start is None:
        raise FastPrerelaxError("xTB gradient file is missing its $grad section")
    # Turbomole $grad stores one header, N coordinate rows, then N gradient rows.
    gradient_start = start + 2 + atom_count
    rows = lines[gradient_start:gradient_start + atom_count]
    if len(rows) != atom_count:
        raise FastPrerelaxError("xTB gradient file does not contain one gradient row per atom")
    vectors = []
    for row in rows:
        fields = row.replace("D", "E").replace("d", "e").split()
        try:
            vector = [float(value) for value in fields-3:
        except (ValueError, IndexError) as exc:
            raise FastPrerelaxError("xTB gradient file contains a malformed gradient row") from exc
        if len(vector) != 3 or not np.isfinite(vector).all():
            raise FastPrerelaxError("xTB gradient file contains non-finite values")
        vectors.append(vector)
    norms = np.linalg.norm(np.array(vectors, dtype=float), axis=1)
    if fixed_indices: norms[list(fixed_indices)] = 0.0
    return float(norms.max(initial=0.0) * _HARTREE_PER_BOHR_TO_EV_PER_ANGSTROM)


def _xtb_common_args(recipe: Mapping[str, Any]) -> list[str]:
    method = str(recipe.get("method", "GFN2-xTB")).strip().casefold()
    if method in {"gfn2-xtb", "gfn2", "2"}:
        args = ["--gfn", "2"]
    elif method in {"gfn1-xtb", "gfn1", "1"}:
        args = ["--gfn", "1"]
    elif method in {"gfn-ff", "gnfff"}:
        args = ["--gfnff"]
    else:
        raise FastPrerelaxError(recipe.method must be GFN2-xTB, GFN1-xTB, or GFN-FF)
    charge = recipe.get("charge", 0)
    if isinstance(charge, bool) or not isinstance(charge, int):
        raise FastPrerelaxError(recipe.charge must be an integer)
    args.extend(["--chrg", str(charge)])
    uhf = recipe.get("uhf")
    if uhf is not None:
        if isinstance(uhf, bool) or not isinstance(uhf, int) or uhf < 0:
            raise FastPrerelaxError(recipe.uhf must be a non-negative integer)
        args.extend(["--uhf", str(uhf)])
    solvent = recipe.get("alpb_solvent", recipe.get("solvent"))
    if solvent:
        if not isinstance(solvent, str) or not solvent.strip():
            raise FastPrerelaxError(recipe.alpb_solvent must be a non-empty solvent name)
        args.extend(["--alpb", solvent.strip()])
    return args


