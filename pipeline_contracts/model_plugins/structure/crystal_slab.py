"""Crystallographic slab and periodic-surface adsorption builders."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any, Mapping


def _jsonable(value: Any) -> Any:
    if hasattr(value, "tolist"):
        return value.tolist()
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if hasattr(value, "as_dict"):
        return _jsonable(value.as_dict())
    return str(value)


def _digest(value: Any) -> str:
    payload = json.dumps(_jsonable(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _decision(message: str, plugin: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "plugin": plugin,
        "status": "NEEDS_DECISION",
        "decision_required": [str(message)],
    }


def _version(distribution: str) -> str:
    try:
        return importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return "not-installed"


def _source_record(source: Any, digest: str | None = None) -> dict[str, Any]:
    if isinstance(source, Mapping):
        record = source.get("source")
        if isinstance(record, Mapping):
            return _jsonable(record)
        if source.get("path"):
            result = {"path": str(source["path"])}
            if digest:
                result["sha256"] = digest
            elif source.get("sha256"):
                result["sha256"] = str(source["sha256"])
            return result
    return {"kind": type(source).__name__, "sha256": digest or _digest(source)}


def _atoms_from_pymatgen(structure: Any):
    from ase import Atoms

    symbols = []
    for site in structure:
        if not getattr(site, "is_ordered", True):
            raise ValueError("disordered crystallographic sites must be ordered before slab construction")
        specie = getattr(site, "specie", None)
        if specie is None:
            specie = next(iter(site.species))
        symbols.append(str(specie.symbol))
    return Atoms(symbols=symbols, positions=structure.cart_coords, cell=structure.lattice.matrix, pbc=True)


def _pymatgen_from_atoms(atoms: Any):
    import numpy as np
    from pymatgen.core import Lattice, Structure

    if len(atoms) == 0 or not all(bool(flag) for flag in atoms.pbc):
        raise ValueError("crystal input must contain atoms and be periodic along all three axes")
    cell = np.asarray(atoms.cell.array, dtype=float)
    if abs(float(np.linalg.det(cell))) < 1e-8:
        raise ValueError("crystal input requires a nonsingular 3D cell")
    return Structure(
        Lattice(cell),
        atoms.get_chemical_symbols(),
        np.asarray(atoms.positions, dtype=float),
        coords_are_cartesian=True,
        to_unit_cell=True,
    )


def _load_pymatgen_source(source: Any):
    from pymatgen.core import Structure

    if isinstance(source, Structure) or (
        hasattr(source, "lattice") and hasattr(source, "sites") and hasattr(source, "cart_coords")
    ):
        structure = source.copy()
        return structure, _source_record(source, _digest(structure.as_dict()))

    from ase import Atoms
    if isinstance(source, Atoms):
        structure = _pymatgen_from_atoms(source)
        return structure, _source_record(source, _digest({
            "symbols": source.get_chemical_symbols(),
            "positions": source.positions,
            "cell": source.cell.array,
        }))

    if isinstance(source, Mapping):
        if "structure" in source and source["structure"] is not source:
            structure, record = _load_pymatgen_source(source["structure"])
            supplied = source.get("sha256")
            if supplied and record.get("sha256") and str(supplied).lower() != str(record["sha256"]).lower():
                raise ValueError("source.sha256 does not match the supplied structure")
            return structure, dict(source.get("source") or record)
        if "path" in source:
            path = Path(str(source["path"])).expanduser()
            if not path.is_file():
                raise FileNotFoundError(f"crystal source does not exist: {path}")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            expected = source.get("sha256")
            if expected and str(expected).lower() != digest:
                raise ValueError("crystal source SHA-256 mismatch")
            structure = Structure.from_file(str(path))
            if len(structure) == 0:
                raise ValueError("crystal source contains zero sites")
            record = {"path": str(path.resolve()), "sha256": digest, "size_bytes": path.stat().st_size}
            for key in ("artifact_id", "artifact_sha256"):
                if source.get(key) is not None:
                    record[key] = source[key]
            if record.get("artifact_sha256") and str(record["artifact_sha256"]).lower() != digest:
                raise ValueError("artifact_sha256 does not match the exact crystal source bytes")
            return structure, record
        if isinstance(source.get("species"), list) and isinstance(source.get("positions_angstrom"), list):
            from .core import atoms_from_mapping
            atoms = atoms_from_mapping(source)
            structure = _pymatgen_from_atoms(atoms)
            return structure, _source_record(source, _digest({
                "species": source["species"],
                "positions": source["positions_angstrom"],
                "cell": source.get("cell_angstrom"),
            }))
    if isinstance(source, (str, Path)):
        return _load_pymatgen_source({"path": str(source)})
    raise TypeError("source must be a CIF/POSCAR path or source mapping, ASE Atoms, pymatgen Structure, or resolved COD Structure")


def _load_ase_source(source: Any):
    from ase import Atoms
    from ase.io import read

    if isinstance(source, Atoms):
        atoms = source.copy()
        record = _source_record(source, _digest({
            "symbols": source.get_chemical_symbols(),
            "positions": source.positions,
            "cell": source.cell.array,
            "pbc": source.pbc,
        }))
        return atoms, record
    if hasattr(source, "lattice") and hasattr(source, "cart_coords"):
        atoms = _atoms_from_pymatgen(source)
        return atoms, _source_record(source, _digest(source.as_dict()))
    if isinstance(source, Mapping):
        if "structure" in source and source["structure"] is not source:
            return _load_ase_source(source["structure"])
        if isinstance(source.get("species"), list) and isinstance(source.get("positions_angstrom"), list):
            from .core import atoms_from_mapping
            atoms = atoms_from_mapping(source)
            record = _source_record(source, _digest({
                "species": source["species"],
                "positions": source["positions_angstrom"],
                "cell": source.get("cell_angstrom"),
            }))
            return atoms, record
        if "path" in source:
            path = Path(str(source["path"])).expanduser()
            if not path.is_file():
                raise FileNotFoundError(f"structure source does not exist: {path}")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if source.get("sha256") and str(source["sha256"]).lower() != digest:
                raise ValueError("structure source SHA-256 mismatch")
            atoms = read(str(path), index=0)
            record = {"path": str(path.resolve()), "sha256": digest, "size_bytes": path.stat().st_size}
            return atoms, record
    if isinstance(source, (str, Path)):
        return _load_ase_source({"path": str(source)})
    raise TypeError("slab_source must be ASE Atoms, a Structure mapping, pymatgen Structure, or a file source")


def _surface_normal(atoms: Any):
    import numpy as np

    a, b, c = np.asarray(atoms.cell.array, dtype=float)
    normal = np.cross(a, b)
    norm = float(np.linalg.norm(normal))
    if norm < 1e-10:
        raise ValueError("slab surface vectors a and b are degenerate")
    normal /= norm
    if float(np.dot(c, normal)) < 0:
        normal *= -1.0
    return normal


def _layer_groups(atoms: Any, tolerance: float):
    import numpy as np

    normal = _surface_normal(atoms)
    z = np.asarray(atoms.positions, dtype=float) @ normal
    order = np.argsort(z)
    groups: list[list[int]] = []
    centers: list[float] = []
    for index in order:
        value = float(z[index])
        if not groups or abs(value - centers[-1]) > tolerance:
            groups.append([int(index)])
            centers.append(value)
        else:
            groups[-1].append(int(index))
            centers[-1] = float(np.mean(z[groups[-1]]))
    return groups, centers, z, normal


def _stoichiometric(slab: Any, bulk: Any, tolerance: float = 1e-6) -> bool:
    slab_comp = slab.composition
    bulk_comp = bulk.composition
    slab_total = float(slab_comp.num_atoms)
    bulk_total = float(bulk_comp.num_atoms)
    if slab_total <= 0 or bulk_total <= 0:
        return False
    slab_amounts = slab_comp.get_el_amt_dict()
    bulk_amounts = bulk_comp.get_el_amt_dict()
    names = set(slab_amounts) | set(bulk_amounts)
    for name in names:
        left = float(slab_amounts.get(name, 0.0)) / slab_total
        right = float(bulk_amounts.get(name, 0.0)) / bulk_total
        if abs(left - right) > tolerance:
            return False
    return True


def _polar_flag(slab: Any) -> tuple[bool, str]:
    method = getattr(slab, "is_polar", None)
    if not callable(method):
        raise RuntimeError("installed pymatgen Slab API does not expose is_polar()")
    value = bool(method())
    has_oxidation_states = any(
        getattr(getattr(site, "specie", None), "oxi_state", None) not in (None, 0)
        for site in slab
    )
    elements = {str(getattr(getattr(site, "specie", None), "symbol", "")) for site in slab}
    if has_oxidation_states:
        assessment = "FORMAL_OXIDATION_STATE_DIPOLE"
    elif len(elements - {""}) == 1:
        value = False
        assessment = "ELEMENTAL_ZERO_FORMAL_CHARGE_NONPOLAR"
    else:
        assessment = "PYMATGEN_ZERO_CHARGE_FALLBACK_NO_OXIDATION_STATES"
    return value, assessment


def _orthogonalize_and_center(atoms: Any, vacuum: float) -> Any:
    import numpy as np

    normal = _surface_normal(atoms)
    z = np.asarray(atoms.positions, dtype=float) @ normal
    z_min, z_max = float(z.min()), float(z.max())
    thickness = z_max - z_min
    if thickness <= 0:
        raise ValueError("slab has no finite thickness along its surface normal")
    cell = np.asarray(atoms.cell.array, dtype=float).copy()
    cell[2] = normal * (thickness + vacuum)
    atoms.set_cell(cell, scale_atoms=False)
    atoms.positions += normal * (vacuum / 2.0 - z_min)
    return atoms


def _site_termination(atoms: Any, groups: list[list[int]]) -> dict[str, Any]:
    symbols = atoms.get_chemical_symbols()
    bottom, top = groups[0], groups[-1]
    return {
        "bottom": {
            "elements": sorted({symbols[i] for i in bottom}),
            "element_counts": dict(sorted(Counter(symbols[i] for i in bottom).items())),
            "atom_count": len(bottom),
        },
        "top": {
            "elements": sorted({symbols[i] for i in top}),
            "element_counts": dict(sorted(Counter(symbols[i] for i in top).items())),
            "atom_count": len(top),
        },
    }


def _validate_repeat(recipe: Mapping[str, Any], atoms: Any) -> tuple[int, int, int]:
    explicit = recipe.get("supercell_repeat")
    minimum = recipe.get("min_lateral_length_angstrom")
    if explicit is not None and minimum is not None:
        raise ValueError("choose supercell_repeat or min_lateral_length_angstrom, not both")
    if explicit is not None:
        if (
            not isinstance(explicit, (list, tuple)) or len(explicit) != 3
            or any(isinstance(x, bool) or not isinstance(x, int) or x < 1 for x in explicit)
            or explicit[2] != 1
        ):
            raise ValueError("supercell_repeat must be [nx, ny, 1] with positive integer nx and ny")
        return tuple(int(x) for x in explicit)
    if minimum is not None:
        target = float(minimum)
        if not math.isfinite(target) or target <= 0:
            raise ValueError("min_lateral_length_angstrom must be finite and positive")
        lengths = [float(atoms.cell.lengths()[i]) for i in (0, 1)]
        return (
            max(1, math.ceil(target / lengths[0])),
            max(1, math.ceil(target / lengths[1])),
            1,
        )
    return (1, 1, 1)



def _exact_atomic_layer_crops(pmg_slab: Any, n_layers: int, tolerance: float):
    """Return consecutive Pymatgen Slab crops containing exactly n_layers atomic z planes.

    SlabGenerator's in_unit_planes counts oriented-unit-cell repeats. A repeat can
    contain multiple atomic planes (e.g. conventional fcc (100)), so exact
    atom-plane semantics require cropping after pymatgen enumerates terminations.
    """
    import numpy as np
    from pymatgen.core.surface import Slab

    source_atoms = _atoms_from_pymatgen(pmg_slab)
    groups, _, _, _ = _layer_groups(source_atoms, tolerance)
    if len(groups) < n_layers:
        return []

    result = []
    for start in range(len(groups) - n_layers + 1):
        selected = sorted(index for group in groups[start : start + n_layers] for index in group)
        if not selected:
            continue
        site_properties = {
            name: [values[index] for index in selected]
            for name, values in pmg_slab.site_properties.items()
        }
        cropped = Slab(
            lattice=pmg_slab.lattice,
            species=[pmg_slab[index].species for index in selected],
            coords=np.asarray(pmg_slab.frac_coords, dtype=float)[selected],
            miller_index=tuple(pmg_slab.miller_index),
            oriented_unit_cell=pmg_slab.oriented_unit_cell,
            shift=float(pmg_slab.shift),
            scale_factor=np.asarray(pmg_slab.scale_factor, dtype=float),
            reorient_lattice=bool(pmg_slab.reorient_lattice),
            reconstruction=getattr(pmg_slab, "reconstruction", None),
            site_properties=site_properties,
            energy=getattr(pmg_slab, "energy", None),
        )
        result.append((
            cropped,
            {
                "start_layer_index": int(start),
                "end_layer_index_exclusive": int(start + n_layers),
                "generated_atomic_layer_count": int(len(groups)),
            },
        ))
    return result

def build_crystal_slab(source: Any, recipe: Mapping[str, Any]) -> dict[str, Any]:
    """Build layer-controlled crystal terminations and bottom-layer constraints."""
    plugin = "pymatgen_crystal_slab_builder"
    if not isinstance(recipe, Mapping):
        return _decision("recipe must be a mapping", plugin)
    if "miller_index" not in recipe:
        return _decision("miller_index must be explicit", plugin)
    n_layers = recipe.get("n_layers")
    min_size = recipe.get("min_slab_size_angstrom")
    if (n_layers is None) == (min_size is None):
        return _decision("provide exactly one of n_layers or min_slab_size_angstrom", plugin)
    if n_layers is not None and (
        isinstance(n_layers, bool) or not isinstance(n_layers, int) or n_layers < 2
    ):
        return _decision("n_layers must be an integer >= 2", plugin)
    if min_size is not None and (not math.isfinite(float(min_size)) or float(min_size) <= 0):
        return _decision("min_slab_size_angstrom must be finite and positive", plugin)

    miller = recipe.get("miller_index")
    if (
        not isinstance(miller, (list, tuple)) or len(miller) != 3
        or any(isinstance(x, bool) or not isinstance(x, int) for x in miller)
        or not any(miller)
    ):
        return _decision("miller_index must be a non-zero three-integer (hkl) tuple", plugin)

    try:
        import numpy as np
        from ase.constraints import FixAtoms
        from pymatgen.core.surface import SlabGenerator

        bulk, source_info = _load_pymatgen_source(source)
        vacuum = float(recipe.get("vacuum_angstrom", recipe.get("min_vacuum_size_angstrom", 15.0)))
        if not math.isfinite(vacuum) or vacuum <= 0:
            return _decision("vacuum_angstrom must be finite and positive", plugin)
        tolerance = float(recipe.get("layer_tolerance_angstrom", 0.20))
        if not math.isfinite(tolerance) or tolerance <= 0:
            return _decision("layer_tolerance_angstrom must be finite and positive", plugin)

        if n_layers is not None:
            d_hkl = float(bulk.lattice.d_hkl(tuple(miller)))
            if d_hkl <= 0:
                return _decision("bulk lattice returned a non-positive d(hkl)", plugin)
            slab_size = int(n_layers)
            vacuum_size = max(1, int(math.ceil(vacuum / d_hkl)))
            in_unit_planes = True
        else:
            slab_size = float(min_size)
            vacuum_size = vacuum
            in_unit_planes = False

        generator = SlabGenerator(
            initial_structure=bulk,
            miller_index=tuple(miller),
            min_slab_size=slab_size,
            min_vacuum_size=vacuum_size,
            lll_reduce=bool(recipe.get("lll_reduce", False)),
            center_slab=True,
            in_unit_planes=in_unit_planes,
            primitive=bool(recipe.get("primitive", False)),
            reorient_lattice=bool(recipe.get("reorient_lattice", True)),
        )
        import inspect
        get_slabs_parameters = inspect.signature(generator.get_slabs).parameters
        get_slabs_options = {}
        if "symmetrically_distinct" in get_slabs_parameters:
            get_slabs_options["symmetrically_distinct"] = bool(
                recipe.get("symmetrically_distinct", True)
            )
        elif "filter_out_sym_slabs" in get_slabs_parameters:
            get_slabs_options["filter_out_sym_slabs"] = bool(
                recipe.get("symmetrically_distinct", True)
            )
        slabs = generator.get_slabs(**get_slabs_options)
        candidates = []
        rejected = []
        repeat = None

        # Convert Pymatgen's oriented-unit-cell repeats into exact atom-plane
        # windows. This matters when one oriented repeat contains multiple
        # atomic z planes, such as conventional fcc (100).
        expanded_slabs = []
        for parent_slab_index, parent_slab in enumerate(slabs):
            if n_layers is None:
                expanded_slabs.append((parent_slab, parent_slab_index, None))
                continue
            crops = _exact_atomic_layer_crops(parent_slab, n_layers, tolerance)
            if not crops:
                generated_atoms = _atoms_from_pymatgen(parent_slab)
                generated_groups, _, _, _ = _layer_groups(generated_atoms, tolerance)
                rejected.append({
                    "candidate_index": int(parent_slab_index),
                    "reason": (
                        f"termination has {len(generated_groups)} atomic layers; "
                        f"cannot crop exactly {n_layers}"
                    ),
                })
                continue
            for cropped_slab, crop_window in crops:
                expanded_slabs.append((cropped_slab, parent_slab_index, crop_window))

        for slab_index, (pmg_slab, parent_slab_index, crop_window) in enumerate(expanded_slabs):
            atoms = _atoms_from_pymatgen(pmg_slab)
            _orthogonalize_and_center(atoms, vacuum)
            groups, centers, _, _ = _layer_groups(atoms, tolerance)
            actual_layers = len(groups)
            if n_layers is not None and actual_layers != n_layers:
                rejected.append({
                    "candidate_index": slab_index,
                    "reason": f"termination has {actual_layers} distinct atomic layers; requested exactly {n_layers}",
                })
                continue

            try:
                is_symmetric = bool(pmg_slab.is_symmetric())
            except Exception:
                is_symmetric = False
            is_polar, polar_assessment = _polar_flag(pmg_slab)
            is_stoichiometric = _stoichiometric(pmg_slab, bulk)
            if recipe.get("require_symmetric") is True and not is_symmetric:
                rejected.append({"candidate_index": slab_index, "reason": "termination is not symmetric"})
                continue
            if recipe.get("reject_polar") is True and polar_assessment.startswith("PYMATGEN_ZERO_CHARGE"):
                rejected.append({"candidate_index": slab_index, "reason": "cannot assess polarity without oxidation states"})
                continue
            if recipe.get("reject_polar") is True and is_polar:
                rejected.append({"candidate_index": slab_index, "reason": "polar termination rejected by recipe"})
                continue

            repeat = _validate_repeat(recipe, atoms)
            if repeat != (1, 1, 1):
                atoms = atoms.repeat(repeat)
                groups, centers, _, _ = _layer_groups(atoms, tolerance)
            fixed_layers = recipe.get("fixed_bottom_layers", 0)
            if isinstance(fixed_layers, bool) or not isinstance(fixed_layers, int) or fixed_layers < 0:
                return _decision("fixed_bottom_layers must be a non-negative integer", plugin)
            if fixed_layers > len(groups):
                return _decision("fixed_bottom_layers cannot exceed the actual atomic layer count", plugin)
            fixed_indices = sorted(index for group in groups[:fixed_layers] for index in group)
            if fixed_indices:
                atoms.set_constraint(FixAtoms(indices=fixed_indices))

            terminations = _site_termination(atoms, groups)
            metadata = {
                "builder": "pymatgen.SlabGenerator+ASE",
                "miller_index": [int(x) for x in miller],
                "candidate_index": int(slab_index),
                "parent_termination_index": int(parent_slab_index),
                "exact_layer_crop": crop_window,
                "n_layers": int(len(groups)),
                "requested_n_layers": int(n_layers) if n_layers is not None else None,
                "layer_positions_angstrom": [float(x) for x in centers],
                "layer_tolerance_angstrom": tolerance,
                "is_symmetric": is_symmetric,
                "is_polar": is_polar,
                "polar_assessment": polar_assessment,
                "is_stoichiometric": is_stoichiometric,
                "top_termination_elements": terminations["top"]["elements"],
                "bottom_termination_elements": terminations["bottom"]["elements"],
                "terminations": terminations,
                "supercell_repeat": list(repeat),
                "fixed_bottom_layers": fixed_layers,
                "fixed_atom_indices": fixed_indices,
                "vacuum_angstrom": vacuum,
                "c_axis_orthogonal_to_surface": True,
                "centered_in_vacuum": True,
                "pymatgen_version": _version("pymatgen"),
                "ase_version": _version("ase"),
            }
            from .core import ase_structure_mapping
            mapping = ase_structure_mapping(
                atoms,
                structure_type="slab/surface",
                source=source_info,
                metadata=metadata,
            )
            candidate_id = _digest(mapping)[:20]
            candidates.append({
                "candidate_id": candidate_id,
                "candidate_index": slab_index,
                "structure": mapping,
                "metadata": metadata,
            })

        return {
            "schema_version": "1.0.0",
            "plugin": plugin,
            "status": "SLABS_READY" if candidates else "NO_CANDIDATES",
            "source": source_info,
            "candidates": candidates,
            "rejected_terminations": rejected,
            "provenance": {
                "pymatgen_version": _version("pymatgen"),
                "ase_version": _version("ase"),
                "source_sha256": source_info.get("sha256"),
            },
        }
    except Exception as exc:
        return {
            "schema_version": "1.0.0",
            "plugin": plugin,
            "status": "FAILED",
            "errors": [f"{type(exc).__name__}: {exc}"],
        }


def _rotation_from_to(vector: Any, target: Any):
    import numpy as np

    source = np.asarray(vector, dtype=float)
    destination = np.asarray(target, dtype=float)
    source_norm = float(np.linalg.norm(source))
    target_norm = float(np.linalg.norm(destination))
    if source_norm < 1e-12 or target_norm < 1e-12:
        raise ValueError("orientation_vector and target normal must be non-zero")
    source /= source_norm
    destination /= target_norm
    cross = np.cross(source, destination)
    sine = float(np.linalg.norm(cross))
    cosine = float(np.clip(np.dot(source, destination), -1.0, 1.0))
    if sine < 1e-12:
        if cosine > 0:
            return np.eye(3)
        basis = np.array([1.0, 0.0, 0.0]) if abs(source[0]) < 0.8 else np.array([0.0, 1.0, 0.0])
        axis = np.cross(source, basis)
        axis /= np.linalg.norm(axis)
        return 2.0 * np.outer(axis, axis) - np.eye(3)
    axis = cross / sine
    skew = np.array([
        [0.0, -axis[2], axis[1]],
        [axis[2], 0.0, -axis[0]],
        [-axis[1], axis[0], 0.0],
    ])
    return np.eye(3) + skew * sine + (skew @ skew) * (1.0 - cosine)


def _axis_rotation(axis: Any, angle_degrees: float):
    import numpy as np

    axis = np.asarray(axis, dtype=float)
    axis = axis / np.linalg.norm(axis)
    angle = math.radians(float(angle_degrees))
    skew = np.array([
        [0.0, -axis[2], axis[1]],
        [axis[2], 0.0, -axis[0]],
        [-axis[1], axis[0], 0.0],
    ])
    return np.eye(3) + math.sin(angle) * skew + (1.0 - math.cos(angle)) * (skew @ skew)


def _azimuth_trials(max_angle: float, step: float) -> list[float]:
    if not math.isfinite(max_angle) or not math.isfinite(step) or max_angle < 0 or step <= 0:
        raise ValueError("azimuth adjustment controls must be non-negative and positive")
    values = [0.0]
    count = int(math.floor(max_angle / step))
    for index in range(1, count + 1):
        values.extend([index * step, -index * step])
    return values


def _covalent_radii(symbols: list[str]):
    from ase.data import atomic_numbers, covalent_radii

    radii = []
    for symbol in symbols:
        number = atomic_numbers.get(symbol, 0)
        if not number or float(covalent_radii[number]) <= 0:
            raise ValueError(f"no ASE covalent radius is available for element {symbol!r}")
        radii.append(float(covalent_radii[number]))
    return radii


def _has_periodic_collision(slab: Any, ads_positions: Any, ads_symbols: list[str], scale: float) -> bool:
    import numpy as np
    from ase.geometry import find_mic

    slab_radii = _covalent_radii(slab.get_chemical_symbols())
    ads_radii = _covalent_radii(ads_symbols)
    cell = np.asarray(slab.cell.array, dtype=float)
    slab_positions = np.asarray(slab.positions, dtype=float)
    ads_positions = np.asarray(ads_positions, dtype=float)

    displacement = ads_positions[:, None, :] - slab_positions[None, :, :]
    _, distances = find_mic(displacement.reshape((-1, 3)), cell, pbc=[True, True, False])
    distances = np.asarray(distances, dtype=float).reshape((len(ads_symbols), len(slab_positions)))
    slab_radii_array = np.asarray(slab_radii, dtype=float)
    for index, radius in enumerate(ads_radii):
        if bool(np.any(distances[index] < scale * (radius + slab_radii_array))):
            return True

    a, b = cell[0], cell[1]
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            if dx == 0 and dy == 0:
                continue
            image = ads_positions + dx * a + dy * b
            pair_distances = np.linalg.norm(ads_positions[:, None, :] - image[None, :, :], axis=2)
            for i, radius_i in enumerate(ads_radii):
                for j, radius_j in enumerate(ads_radii):
                    if pair_distances[i, j] < scale * (radius_i + radius_j):
                        return True
    return False


def _adsorbate_atoms(adsorbate: Any):
    from ase import Atoms

    if isinstance(adsorbate, Atoms):
        atoms = adsorbate.copy()
    elif isinstance(adsorbate, Mapping):
        if "species" in adsorbate and "positions_angstrom" in adsorbate:
            atoms = Atoms(
                symbols=list(adsorbate["species"]),
                positions=adsorbate["positions_angstrom"],
                pbc=False,
            )
        elif "path" in adsorbate:
            atoms, _ = _load_ase_source(adsorbate)
        else:
            raise ValueError("adsorbate mapping requires species/positions_angstrom or a path")
    else:
        raise TypeError("adsorbate must be ASE Atoms or a Cartesian structure mapping")
    if len(atoms) == 0:
        raise ValueError("adsorbate must contain at least one atom")
    return atoms


def _ensure_remaining_vacuum(combined: Any, slab_count: int, minimum: float):
    import numpy as np

    normal = _surface_normal(combined)
    z = np.asarray(combined.positions, dtype=float) @ normal
    slab_bottom = float(z[:slab_count].min())
    cell_height = float(np.dot(np.asarray(combined.cell[2], dtype=float), normal))
    remaining = slab_bottom + cell_height - float(z.max())
    added = max(0.0, minimum - remaining)
    if added > 1e-8:
        cell = np.asarray(combined.cell.array, dtype=float).copy()
        cell[2] = cell[2] + normal * added
        combined.positions += normal * (added / 2.0)
        combined.set_cell(cell, scale_atoms=False)
    new_z = np.asarray(combined.positions, dtype=float) @ normal
    new_height = float(np.dot(np.asarray(combined.cell[2], dtype=float), normal))
    final_remaining = float(new_z[:slab_count].min() + new_height - new_z.max())
    return final_remaining, added


def adsorb_on_crystal_slab(slab_source: Any, adsorbate: Any, recipe: Mapping[str, Any]) -> dict[str, Any]:
    """Place a molecular adsorbate on top/bridge/hollow sites with periodic QC."""
    plugin = "pymatgen_slab_adsorbate_builder"
    if not isinstance(recipe, Mapping):
        return _decision("recipe must be a mapping", plugin)
    try:
        import numpy as np
        from ase import Atoms
        from ase.constraints import FixAtoms
        from pymatgen.core import Lattice, Structure
        from pymatgen.core.adsorption import AdsorbateSiteFinder

        slab, source_info = _load_ase_source(slab_source)
        if len(slab) == 0 or not all(bool(flag) for flag in slab.pbc):
            return _decision("slab_source must be a non-empty 3D-periodic slab", plugin)
        if abs(float(np.linalg.det(slab.cell.array))) < 1e-8:
            return _decision("slab_source requires a nonsingular periodic cell", plugin)
        molecule = _adsorbate_atoms(adsorbate)

        anchor = recipe.get("anchor_index")
        if isinstance(anchor, bool) or not isinstance(anchor, int) or not 0 <= anchor < len(molecule):
            return _decision("anchor_index must explicitly identify an adsorbate atom", plugin)
        if "binding_height_angstrom" not in recipe:
            return _decision("binding_height_angstrom must be explicit", plugin)
        binding_height = float(recipe["binding_height_angstrom"])
        if not math.isfinite(binding_height) or binding_height < 0:
            return _decision("binding_height_angstrom must be finite and non-negative", plugin)
        minimum_vacuum = float(recipe.get("min_remaining_vacuum_angstrom", 10.0))
        if not math.isfinite(minimum_vacuum) or minimum_vacuum < 0:
            return _decision("min_remaining_vacuum_angstrom must be finite and non-negative", plugin)

        site_types = recipe.get("positions", ["ontop", "bridge", "hollow"])
        if not isinstance(site_types, (list, tuple)) or not site_types:
            return _decision("positions must select at least one of ontop/bridge/hollow", plugin)
        site_types = [str(value).casefold() for value in site_types]
        unsupported = sorted(set(site_types) - {"ontop", "bridge", "hollow"})
        if unsupported:
            return _decision("unsupported adsorption site classes: " + ", ".join(unsupported), plugin)

        normal = _surface_normal(slab)
        pmg_slab = Structure(
            Lattice(np.asarray(slab.cell.array, dtype=float)),
            slab.get_chemical_symbols(),
            np.asarray(slab.positions, dtype=float),
            coords_are_cartesian=True,
            to_unit_cell=True,
        )
        finder = AdsorbateSiteFinder(pmg_slab, height=float(recipe.get("height_angstrom", 1.0)))
        sites = finder.find_adsorption_sites(
            distance=float(recipe.get("distance_angstrom", 0.0)),
            positions=site_types,
            symm_reduce=float(recipe.get("symm_reduce", 0.01)),
            near_reduce=float(recipe.get("near_reduce", 0.01)),
        )

        ads_symbols = molecule.get_chemical_symbols()
        ads_anchor = np.asarray(molecule.positions[anchor], dtype=float)
        relative = np.asarray(molecule.positions, dtype=float) - ads_anchor
        orientation = recipe.get("orientation_vector")
        alignment = _rotation_from_to(orientation, normal) if orientation is not None else np.eye(3)
        azimuth_origin = float(recipe.get("azimuth_angle_degrees", 0.0))
        azimuth_step = float(recipe.get("azimuth_step_degrees", 15.0))
        max_azimuth = float(recipe.get("max_azimuth_angle_degrees", 90.0))
        if not math.isfinite(azimuth_origin):
            return _decision("azimuth_angle_degrees must be finite", plugin)
        azimuths = [azimuth_origin + value for value in _azimuth_trials(max_azimuth, azimuth_step)]
        height_step = float(recipe.get("height_step_angstrom", 0.15))
        max_height = float(recipe.get("max_height_adjustment_angstrom", 0.9))
        if not math.isfinite(height_step) or not math.isfinite(max_height) or height_step <= 0 or max_height < 0:
            return _decision("height adjustment step/range must be finite and positive/non-negative", plugin)
        height_trials = [i * height_step for i in range(int(math.floor(max_height / height_step)) + 1)]
        collision_scale = float(recipe.get("collision_scale", 0.72))
        if not math.isfinite(collision_scale) or not 0 < collision_scale <= 1.5:
            return _decision("collision_scale must be finite and in (0, 1.5]", plugin)

        slab_mapping = slab_source.get("structure") if isinstance(slab_source, Mapping) and isinstance(slab_source.get("structure"), Mapping) else slab_source
        slab_metadata = dict(slab_mapping.get("metadata") or {}) if isinstance(slab_mapping, Mapping) else {}
        fixed_indices = list(slab_metadata.get("fixed_atom_indices") or [])
        if any(isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(slab) for i in fixed_indices):
            return _decision("slab metadata contains invalid fixed_atom_indices", plugin)
        max_candidates = recipe.get("max_candidates", 100)
        if isinstance(max_candidates, bool) or not isinstance(max_candidates, int) or max_candidates < 1:
            return _decision("max_candidates must be a positive integer", plugin)

        candidates = []
        rejected = []
        for site_type in site_types:
            for site_index, coordinate in enumerate(sites.get(site_type, [])):
                if len(candidates) >= max_candidates:
                    break
                site = np.asarray(coordinate, dtype=float)
                selected_positions = None
                selected_adjustment = None
                for height_delta in height_trials:
                    for azimuth in azimuths:
                        rotation = _axis_rotation(normal, azimuth) @ alignment
                        placed = relative @ rotation.T + site + normal * (binding_height + height_delta)
                        if not _has_periodic_collision(slab, placed, ads_symbols, collision_scale):
                            selected_positions = placed
                            selected_adjustment = {
                                "height_adjustment_angstrom": float(height_delta),
                                "azimuth_angle_degrees": float(azimuth),
                            }
                            break
                    if selected_positions is not None:
                        break
                if selected_positions is None:
                    rejected.append({
                        "site_type": site_type,
                        "site_index": int(site_index),
                        "reason": "PBC covalent-radius collision persisted after bounded normal/azimuth adjustment",
                    })
                    continue

                ads_atoms = Atoms(symbols=ads_symbols, positions=selected_positions, pbc=False)
                combined = slab.copy()
                prior_constraints = list(combined.constraints)
                combined += ads_atoms
                if fixed_indices and not any(isinstance(value, FixAtoms) for value in prior_constraints):
                    prior_constraints.append(FixAtoms(indices=fixed_indices))
                combined.set_constraint(prior_constraints)
                remaining, vacuum_added = _ensure_remaining_vacuum(combined, len(slab), minimum_vacuum)
                metadata = {
                    "builder": "pymatgen.AdsorbateSiteFinder+ASE",
                    "site_type": site_type,
                    "site_index": int(site_index),
                    "adsorption_site_angstrom": [float(x) for x in (site + normal * (vacuum_added / 2.0))],
                    "anchor_index": int(anchor),
                    "orientation_vector": _jsonable(orientation) if orientation is not None else None,
                    "binding_height_angstrom": binding_height,
                    "placement_adjustments": selected_adjustment,
                    "pbc_collision_check": "ASE minimum-image + adjacent in-plane adsorbate images",
                    "collision_scale_covalent_radii": collision_scale,
                    "minimum_remaining_vacuum_angstrom": minimum_vacuum,
                    "remaining_vacuum_angstrom": remaining,
                    "vacuum_added_angstrom": vacuum_added,
                    "fixed_atom_indices": fixed_indices,
                    "source_sha256": source_info.get("sha256"),
                    "pymatgen_version": _version("pymatgen"),
                    "ase_version": _version("ase"),
                }
                from .core import ase_structure_mapping
                mapping = ase_structure_mapping(
                    combined,
                    structure_type="adsorption",
                    source=source_info,
                    metadata=metadata,
                )
                candidate_id = _digest(mapping)[:20]
                candidates.append({
                    "candidate_id": candidate_id,
                    "site_type": site_type,
                    "site_index": int(site_index),
                    "structure": mapping,
                    "metadata": metadata,
                })

        return {
            "schema_version": "1.0.0",
            "plugin": plugin,
            "status": "ADSORPTION_CANDIDATES_READY" if candidates else "NO_CANDIDATES",
            "source": source_info,
            "candidates": candidates,
            "rejected_sites": rejected,
            "provenance": {
                "pymatgen_version": _version("pymatgen"),
                "ase_version": _version("ase"),
                "source_sha256": source_info.get("sha256"),
            },
        }
    except Exception as exc:
        return {
            "schema_version": "1.0.0",
            "plugin": plugin,
            "status": "FAILED",
            "errors": [f"{type(exc).__name__}: {exc}"],
        }


__all__ = ["build_crystal_slab", "adsorb_on_crystal_slab"]
