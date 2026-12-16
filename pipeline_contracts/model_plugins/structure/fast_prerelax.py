"""Explicit xTB/MACE geometry pre-relaxation with auditable metrics.

Optional engines are loaded only when selected. Missing runtimes and backend
failures return BLOCKED; this operation never silently substitutes a force field.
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

OPERATION_ID = "fast_prerelax_geometry"
EV_PER_HARTREE = 27.211386245988
BOHR_PER_ANGSTROM = 1.8897261246


class FastPrerelaxError(ValueError):
    """Invalid input to the fast geometry pre-relaxation operation."""


def _blocked(backend: str, code: str, message: str, **details: Any) -> dict[str, Any]:
    return {
        "operation_id": OPERATION_ID, "backend": backend, "status": "BLOCKED",
        "blockers": [{"code": code, "message": message, **details}],
        "approval": {"scientific_approval": False, "production_ready": False},
    }


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        row = deepcopy(dict(value))
        species = row.get("species", row.get("elements"))
        positions = row.get("positions_angstrom", row.get("positions"))
        cell = row.get("cell_angstrom", row.get("cell", np.zeros((3, 3))))
        pbc = row.get("periodic_boundary_conditions", row.get("pbc", [False] * 3))
    elif hasattr(value, "get_chemical_symbols") and hasattr(value, "get_positions"):
        species = list(value.get_chemical_symbols())
        positions = value.get_positions()
        cell = np.asarray(getattr(value, "cell", np.zeros((3, 3))), dtype=float)
        pbc = getattr(value, "pbc", [False] * 3)
        row = {
            "schema_version": "1.0.0", "structure_type": "atomic_structure",
            "arrays": {str(k): np.asarray(v).tolist() for k, v in value.arrays.items()
                       if k not in {"numbers", "positions"}},
        }
    else:
        raise FastPrerelaxError("structure must be a StructureMapping or ASE Atoms")
    if not isinstance(species, Sequence) or isinstance(species, (str, bytes)) or not species:
        raise FastPrerelaxError("structure.species must be a non-empty sequence")
    symbols = [str(x).strip() for x in species]
    if any(not x for x in symbols):
        raise FastPrerelaxError("chemical symbols must be non-empty")
    coords = np.asarray(positions, dtype=float)
    cell_array = np.asarray(cell, dtype=float)
    pbc_array = np.asarray(pbc, dtype=bool)
    if coords.shape != (len(symbols), 3) or not np.isfinite(coords).all():
        raise FastPrerelaxError("structure positions must be a finite N x 3 array")
    if cell_array.shape != (3, 3) or not np.isfinite(cell_array).all():
        raise FastPrerelaxError("structure cell must be a finite 3 x 3 array")
    if pbc_array.shape == ():
        pbc_array = np.repeat(bool(pbc_array), 3)
    if pbc_array.shape != (3,):
        raise FastPrerelaxError("periodic boundary conditions must contain three booleans")
    arrays = row.get("arrays", {})
    if not isinstance(arrays, Mapping):
        raise FastPrerelaxError("structure.arrays must be an object")
    arrays = deepcopy(dict(arrays))
    for key, data in arrays.items():
        if isinstance(data, list) and len(data) != len(symbols):
            raise FastPrerelaxError("arrays.%s must contain one item per atom" % key)
    row.update({
        "schema_version": row.get("schema_version", "1.0.0"),
        "structure_type": row.get("structure_type", "atomic_structure"),
        "atom_count": len(symbols), "species": symbols,
        "positions_angstrom": coords.tolist(), "cell_angstrom": cell_array.tolist(),
        "periodic_boundary_conditions": pbc_array.tolist(), "arrays": arrays,
    })
    for key in ("elements", "positions", "cell", "pbc"):
        row.pop(key, None)
    return row


def _indices(value: Any, count: int, label: str) -> list[int]:
    if value is None:
        return []
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise FastPrerelaxError("%s must be a sequence of zero-based atom indices" % label)
    result = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or item < 0 or item >= count:
            raise FastPrerelaxError("%s contains an invalid atom index" % label)
        result.append(item)
    if len(set(result)) != len(result):
        raise FastPrerelaxError("%s must not contain duplicate indices" % label)
    return sorted(result)


def _rmsd(a: Any, b: Any) -> float:
    left, right = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    if left.shape != right.shape or left.ndim != 2 or left.shape[1] != 3:
        raise FastPrerelaxError("RMSD requires matching N x 3 positions")
    x, y = left - left.mean(axis=0), right - right.mean(axis=0)
    u, _, vt = np.linalg.svd(x.T @ y)
    fix = np.eye(3)
    fix[2, 2] = 1.0 if np.linalg.det(u @ vt) >= 0 else -1.0
    d = x @ u @ fix @ vt - y
    return float(np.sqrt(np.mean(np.sum(d * d, axis=1))))


_FALLBACK_RADII = {
    "H": 0.31, "C": 0.76, "N": 0.71, "O": 0.66, "F": 0.57,
    "P": 1.07, "S": 1.05, "Cl": 1.02, "Br": 1.20, "I": 1.39,
    "Si": 1.11, "Na": 1.66, "Mg": 1.41, "Al": 1.21, "K": 2.03,
    "Ca": 1.76, "Ti": 1.60, "V": 1.53, "Cr": 1.39, "Mn": 1.39,
    "Fe": 1.32, "Co": 1.26, "Ni": 1.24, "Cu": 1.32, "Zn": 1.22,
    "Zr": 1.75, "Nb": 1.64, "Mo": 1.54, "Ru": 1.46, "Rh": 1.42,
    "Pd": 1.39, "Ag": 1.45, "Cd": 1.44, "Sn": 1.39, "W": 1.62,
    "Pt": 1.36, "Au": 1.36, "Hg": 1.32, "Pb": 1.46,
}


def _pairs(species: Sequence[str], positions: Any, cell: Any, pbc: Any) -> set[tuple[int, int]] | None:
    try:
        from ase.data import atomic_numbers, covalent_radii
        radii = [float(covalent_radii[atomic_numbers[s]]) for s in species]
    except Exception:
        radii = [_FALLBACK_RADII.get(s) for s in species]
    if any(r is None or not math.isfinite(float(r)) or float(r) <= 0 for r in radii):
        return None
    xyz, c, periodic = np.asarray(positions), np.asarray(cell), np.asarray(pbc, dtype=bool)
    minimum_image = None
    if periodic.any():
        # Component-wise fractional rounding is not reliable for skewed cells.
        # ASE's general MIC implementation uses Minkowski reduction and also
        # supports partially periodic cells with an incomplete third vector.
        try:
            from ase.geometry import find_mic
            minimum_image = find_mic
        except Exception:
            # Do not silently downgrade periodic topology checks to a
            # potentially incorrect orthogonal-cell approximation.
            return None
    found = set()
    for i in range(len(species)):
        for j in range(i + 1, len(species)):
            delta = xyz[j] - xyz[i]
            if minimum_image is not None:
                try:
                    _, distance_value = minimum_image(delta, c, pbc=periodic)
                    distance = float(distance_value)
                except Exception:
                    return None
            else:
                distance = float(np.linalg.norm(delta))
            if 0.1 < distance <= 1.2 * (float(radii[i]) + float(radii[j])):
                found.add((i, j))
    return found


def _explicit_bonds(recipe: Mapping[str, Any], structure: Mapping[str, Any]) -> set[tuple[int, int]] | None:
    raw = recipe.get("topology", {})
    raw = raw.get("bonds") if isinstance(raw, Mapping) else None
    if raw is None:
        raw = recipe.get("bonds", structure.get("bonds"))
    if raw is None:
        return None
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise FastPrerelaxError("topology.bonds must be a sequence of atom-index pairs")
    result = set()
    for pair in raw:
        if isinstance(pair, Mapping):
            i, j = pair.get("i", pair.get("atom_i")), pair.get("j", pair.get("atom_j"))
        elif isinstance(pair, Sequence) and not isinstance(pair, (str, bytes)) and len(pair) == 2:
            i, j = pair
        else:
            raise FastPrerelaxError("each topology bond must contain two atom indices")
        if (any(isinstance(v, bool) or not isinstance(v, int) for v in (i, j))
                or i == j or min(i, j) < 0 or max(i, j) >= len(structure["species"])):
            raise FastPrerelaxError("topology bond contains an invalid atom index")
        result.add(tuple(sorted((i, j))))
    return result


def _topology(before: Mapping[str, Any], after: Mapping[str, Any],
              recipe: Mapping[str, Any]) -> dict[str, Any]:
    explicit = _explicit_bonds(recipe, before)
    inferred_before = _pairs(before["species"], before["positions_angstrom"], before["cell_angstrom"],
                             before["periodic_boundary_conditions"])
    inferred_after = _pairs(after["species"], after["positions_angstrom"], after["cell_angstrom"],
                            after["periodic_boundary_conditions"])
    if inferred_after is None or (explicit is None and inferred_before is None):
        return {"status": "NOT_ASSESSED", "method": "explicit_input_bonds_or_covalent_radii_distance",
                "reason": "covalent radii or periodic minimum-image geometry unavailable",
                "bond_count_before": len(explicit) if explicit is not None else None,
                "bond_count_after": None, "conserved_bond_count": None,
                "broken_bonds": [], "formed_bonds": []}
    left = explicit if explicit is not None else inferred_before
    right = inferred_after
    broken, formed = sorted(left - right), sorted(right - left)
    return {"status": "PASS" if not broken and not formed else "CHANGED",
            "method": "explicit_input_bonds_vs_post_relaxation_geometry" if explicit is not None
                      else "covalent_radii_distance_inference",
            "bond_count_before": len(left), "bond_count_after": len(right),
            "conserved_bond_count": len(left & right),
            "broken_bonds": [list(x) for x in broken], "formed_bonds": [list(x) for x in formed]}

def _result(before: dict[str, Any], after: dict[str, Any], backend: str,
            energy0: float, energy1: float, f0: float, f1: float,
            fixed: Sequence[int], converged: bool, recipe: Mapping[str, Any]) -> dict[str, Any]:
    if before["species"] != after["species"]:
        return _blocked(backend, "ATOM_ORDER_CHANGED", "backend changed atom identity/order")
    topo = _topology(before, after, recipe)
    return {"operation_id": OPERATION_ID, "backend": backend,
            "status": "COMPLETED" if converged else "NOT_CONVERGED",
            "structure": after,
            "metrics": {"energy_before_ev": energy0, "energy_after_ev": energy1,
                        "energy_change_ev": energy1 - energy0,
                        "fmax_before_ev_per_angstrom": f0,
                        "fmax_after_ev_per_angstrom": f1,
                        "rmsd_angstrom": _rmsd(before["positions_angstrom"], after["positions_angstrom"])},
            "topology_summary": topo, "fixed_atom_indices": list(fixed),
            "converged": bool(converged),
            "approval": {"scientific_approval": False, "production_ready": False}}


def _xyz(mapping: Mapping[str, Any]) -> str:
    lines = [str(len(mapping["species"])), "generated by fast_prerelax_geometry"]
    for s, xyz in zip(mapping["species"], mapping["positions_angstrom"]):
        lines.append("%s %.12f %.12f %.12f" % (s, *xyz))
    return "\n".join(lines) + "\n"


def _xtb_method(recipe: Mapping[str, Any]) -> list[str]:
    method = str(recipe.get("method", "GFN2-xTB")).strip().casefold()
    if method in {"gfn2-xtb", "gfn2", "2"}:
        return ["--gfn", "2"]
    if method in {"gfn1-xtb", "gfn1", "1"}:
        return ["--gfn", "1"]
    if method in {"gfn-ff", "gfnff"}:
        return ["--gfnff"]
    raise FastPrerelaxError("method must be GFN2-xTB, GFN1-xTB, or GFN-FF")


def _xtb_opt_level(recipe: Mapping[str, Any]) -> str:
    level = str(recipe.get("opt_level", "normal")).strip().casefold()
    if level == "vtight":
        level = "verytight"
    if level not in {"crude", "sloppy", "loose", "lax", "normal", "tight", "verytight", "extreme"}:
        raise FastPrerelaxError("unsupported xTB opt_level")
    return level


def _xtb_options(recipe: Mapping[str, Any]) -> list[str]:
    args = _xtb_method(recipe)
    charge = recipe.get("charge", 0)
    uhf = recipe.get("uhf")
    if isinstance(charge, bool) or not isinstance(charge, int):
        raise FastPrerelaxError("charge must be an integer")
    args += ["--chrg", str(charge)]
    if uhf is not None:
        if isinstance(uhf, bool) or not isinstance(uhf, int) or uhf < 0:
            raise FastPrerelaxError("uhf must be a non-negative integer")
        args += ["--uhf", str(uhf)]
    solvent = recipe.get("alpb_solvent", recipe.get("solvent"))
    if solvent:
        if not isinstance(solvent, str) or not solvent.strip():
            raise FastPrerelaxError("ALPB solvent must be a non-empty name")
        args += ["--alpb", solvent.strip()]
    return args


def _read_xyz(path: Path, species: Sequence[str]) -> np.ndarray:
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) < len(species) + 2 or int(lines[0].strip()) != len(species):
        raise RuntimeError("xTB output XYZ is truncated or changes atom count")
    symbols, positions = [], []
    for line in lines[2:2 + len(species)]:
        row = line.split()
        if len(row) < 4:
            raise RuntimeError("invalid xTB coordinate row")
        symbols.append(row[0])
        positions.append([float(v) for v in row[1:4]])
    if symbols != list(species):
        raise RuntimeError("xTB changed chemical species or atom order")
    xyz = np.asarray(positions, dtype=float)
    if not np.isfinite(xyz).all():
        raise RuntimeError("xTB returned non-finite coordinates")
    return xyz


def _gradient_section(path: Path, atom_count: int) -> tuple[float, np.ndarray]:
    """Read the current Turbomole-style $grad section written by xTB --grad."""
    lines = path.read_text(encoding="utf-8").splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip().lower() in {"$grad", "$gradient"}), None)
    if start is None:
        raise RuntimeError("xTB gradient file has no $grad section")
    if start + 2 + 2 * atom_count > len(lines):
        raise RuntimeError("xTB gradient file has incomplete coordinate/gradient rows")
    header = lines[start + 1]
    energy_match = re.search(
        r"(?:SCF\s+)?energy\s*=\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][-+]?\d+)?)",
        header, re.I,
    )
    if energy_match is None:
        raise RuntimeError("xTB $grad header has no parseable energy")
    energy_hartree = float(energy_match.group(1).replace("D", "E").replace("d", "e"))
    gradient_rows = lines[start + 2 + atom_count:start + 2 + 2 * atom_count]
    gradients = []
    for line in gradient_rows:
        values = [float(x.replace("D", "E").replace("d", "e")) for x in line.split()[:3]]
        if len(values) != 3 or not np.isfinite(values).all():
            raise RuntimeError("malformed xTB gradient row")
        gradients.append(values)
    return energy_hartree * EV_PER_HARTREE, np.asarray(gradients, dtype=float)


def _gradient_fmax(path: Path, atom_count: int, fixed: Sequence[int]) -> float:
    _, gradients = _gradient_section(path, atom_count)
    norms = np.linalg.norm(gradients, axis=1)
    if fixed:
        norms[list(fixed)] = 0.0
    return float(norms.max(initial=0.0) * EV_PER_HARTREE * BOHR_PER_ANGSTROM)


def _xtb_run(exe: str, xyz: Path, work: Path, args: list[str], fixed: Sequence[int]) -> subprocess.CompletedProcess:
    cmd = [exe]
    if fixed:
        cmd += ["--input", "xtb.inp"]
    cmd += [str(xyz.name)] + args
    return subprocess.run(cmd, cwd=work, capture_output=True, text=True, check=False)


def _xTB(before: dict[str, Any], recipe: Mapping[str, Any], fixed: list[int]) -> dict[str, Any]:
    if any(before["periodic_boundary_conditions"]):
        return _blocked("xtb", "XTB_PERIODIC_GEOMETRY_UNSUPPORTED",
                        "xTB backend in this operation is restricted to non-periodic molecules and finite clusters")
    executable = str(recipe.get("xtb_executable") or shutil.which("xtb") or "")
    if not executable:
        return _blocked("xtb", "MISSING_XTB_EXECUTABLE", "xtb CLI was not found; install xTB or set xtb_executable")
    try:
        args = _xtb_options(recipe)
        cycles = recipe.get("max_steps", 200)
        level = _xtb_opt_level(recipe)
        if isinstance(cycles, bool) or not isinstance(cycles, int) or cycles < 1:
            raise FastPrerelaxError("max_steps must be a positive integer")
        with tempfile.TemporaryDirectory(prefix="pipeline-fast-prerelax-xtb-") as tmp:
            work = Path(tmp)
            inp = work / "input.xyz"
            inp.write_text(_xyz(before), encoding="utf-8")
            if fixed:
                (work / "xtb.inp").write_text("$fix\n  atoms: " +
                    ", ".join(str(i + 1) for i in fixed) + "\n$end\n", encoding="utf-8")
            first = _xtb_run(executable, inp, work, ["--grad"] + args, fixed)
            if first.returncode != 0:
                return _blocked("xtb", "XTB_INITIAL_GRADIENT_FAILED", first.stderr[-2000:])
            e0, _ = _gradient_section(work / "gradient", len(before["species"]))
            f0 = _gradient_fmax(work / "gradient", len(before["species"]), fixed)
            opt = _xtb_run(executable, inp, work, ["--opt", level, "--cycles", str(cycles)] + args, fixed)
            text = opt.stdout or ""
            if opt.returncode != 0 or not (work / "xtbopt.xyz").is_file():
                return _blocked("xtb", "XTB_OPTIMIZATION_FAILED", (opt.stderr or text)[-2000:])
            if "GEOMETRY OPTIMIZATION CONVERGED" not in text.upper():
                return _blocked("xtb", "XTB_NOT_CONVERGED", "xTB did not report geometry optimization convergence")
            optimized = _read_xyz(work / "xtbopt.xyz", before["species"])
            after = deepcopy(before)
            after["positions_angstrom"] = optimized.tolist()
            grad = _xtb_run(executable, work / "xtbopt.xyz", work, ["--grad"] + args, fixed)
            if grad.returncode != 0:
                return _blocked("xtb", "XTB_FINAL_GRADIENT_FAILED", (grad.stderr or "")[-2000:])
            e1, _ = _gradient_section(work / "gradient", len(before["species"]))
            f1 = _gradient_fmax(work / "gradient", len(before["species"]), fixed)
        if fixed and not np.allclose(np.asarray(before["positions_angstrom"])[fixed],
                                     np.asarray(after["positions_angstrom"])[fixed], rtol=0, atol=1e-8):
            return _blocked("xtb", "FIXED_ATOM_CONSTRAINT_VIOLATION", "xTB moved a fixed core atom")
        return _result(before, after, "xtb", e0, e1, f0, f1, fixed, True, recipe)
    except FastPrerelaxError:
        raise
    except Exception as exc:
        return _blocked("xtb", "XTB_EXECUTION_FAILED", str(exc))


def _mace(before: dict[str, Any], recipe: Mapping[str, Any], fixed: list[int]) -> dict[str, Any]:
    try:
        from ase import Atoms
        from ase.constraints import FixAtoms
        from ase.optimize import LBFGS, BFGS
        from mace.calculators import mace_mp
    except ImportError as exc:
        return _blocked("mace", "MISSING_MACE_OR_ASE",
                        "MACE and ASE are required; no alternative calculator fallback is attempted",
                        missing_dependency=getattr(exc, "name", None))
    optimizer_name = str(recipe.get("optimizer", "LBFGS")).upper()
    if optimizer_name not in {"LBFGS", "BFGS"}:
        raise FastPrerelaxError("optimizer must be LBFGS or BFGS")
    fmax = recipe.get("fmax", 0.05)
    steps = recipe.get("max_steps", 200)
    if isinstance(fmax, bool) or not isinstance(fmax, (int, float)) or not math.isfinite(float(fmax)) or fmax <= 0:
        raise FastPrerelaxError("fmax must be a positive finite number")
    if isinstance(steps, bool) or not isinstance(steps, int) or steps < 1:
        raise FastPrerelaxError("max_steps must be a positive integer")
    try:
        atoms = Atoms(symbols=before["species"], positions=before["positions_angstrom"],
                      cell=before["cell_angstrom"], pbc=before["periodic_boundary_conditions"])
        if fixed:
            atoms.set_constraint(FixAtoms(indices=fixed))
        calc_args = {
            "default_dtype": recipe.get("default_dtype", "float64"),
            "dispersion": bool(recipe.get("dispersion", False)),
        }
        # Let current MACE-MP choose its own default checkpoint unless the
        # caller explicitly pins a model name/path.
        if recipe.get("model") is not None:
            calc_args["model"] = recipe["model"]
        if recipe.get("device") is not None:
            calc_args["device"] = str(recipe["device"])
        atoms.calc = mace_mp(**calc_args)
        e0 = float(atoms.get_potential_energy())
        f0 = float(np.linalg.norm(atoms.get_forces(), axis=1).max(initial=0.0))
        opt_class = LBFGS if optimizer_name == "LBFGS" else BFGS
        opt = opt_class(atoms, logfile=None)
        converged = bool(opt.run(fmax=float(fmax), steps=steps))
        e1 = float(atoms.get_potential_energy())
        f1 = float(np.linalg.norm(atoms.get_forces(), axis=1).max(initial=0.0))
        after = deepcopy(before)
        after["positions_angstrom"] = np.asarray(atoms.get_positions(), dtype=float).tolist()
    except Exception as exc:
        return _blocked("mace", "MACE_EXECUTION_FAILED", str(exc))
    if fixed and not np.allclose(np.asarray(before["positions_angstrom"])[fixed],
                                 np.asarray(after["positions_angstrom"])[fixed], rtol=0, atol=1e-8):
        return _blocked("mace", "FIXED_ATOM_CONSTRAINT_VIOLATION", "ASE/MACE moved one or more fixed atoms")
    return _result(before, after, "mace", e0, e1, f0, f1, fixed, converged, recipe)


def fast_prerelax_geometry(structure: Any, recipe: Mapping[str, Any]) -> dict[str, Any]:
    """Run xTB or MACE pre-relaxation for a StructureMapping or ASE Atoms."""
    if not isinstance(recipe, Mapping):
        raise FastPrerelaxError("recipe must be a mapping")
    backend = str(recipe.get("backend", "")).strip().casefold()
    if backend not in {"xtb", "mace"}:
        raise FastPrerelaxError("recipe.backend must be xtb or mace")
    before = _mapping(structure)
    fixed_key = "fixed_core_atom_indices" if backend == "xtb" else "fixed_atom_indices"
    fixed = _indices(recipe.get(fixed_key), len(before["species"]), fixed_key)
    if backend == "xtb":
        return _xTB(before, recipe, fixed)
    return _mace(before, recipe, fixed)


__all__ = ["FastPrerelaxError", "fast_prerelax_geometry"]
