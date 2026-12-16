"""Deterministic multi-component molecular packing through the Packmol CLI.

Packmol creates an initial geometric arrangement; it does not equilibrate it.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Mapping

from .core import (
    PLUGIN_SCHEMA_VERSION,
    artifact_record,
    atoms_from_mapping,
    dependency_version,
    executable_version,
    read_ase_source,
    sha256_file,
    write_json,
)

PLUGIN_ID = "packmol_mixture_builder"
DEFAULT_TOLERANCE_ANGSTROM = 2.0
DEFAULT_RANDOM_SEED = 20261216
_AMU_ANGSTROM3_PER_G_CM3 = 1.66053906660


def _finite_positive(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
        and float(value) > 0.0
    )


def _needs_decision(*issues: str) -> dict[str, Any]:
    return {
        "schema_version": PLUGIN_SCHEMA_VERSION,
        "plugin": PLUGIN_ID,
        "status": "NEEDS_DECISION",
        "decision_required": list(issues),
        "artifacts": [],
        "provenance": {},
    }


def _blocked_packmol() -> dict[str, Any]:
    return {
        "schema_version": PLUGIN_SCHEMA_VERSION,
        "plugin": PLUGIN_ID,
        "status": "BLOCKED",
        "blockers": ["Packmol executable was not found; no structure coordinates were generated."],
        "required_dependency": "Packmol 21.2.3 or a separately verified Packmol executable",
        "install_guidance": [
            'python -m pip install "packmol==21.2.3"',
            "conda install -c conda-forge packmol",
            "Alternatively, pass packmol_executable pointing to a verified Packmol binary.",
        ],
        "coordinate_artifacts_created": False,
        "artifacts": [],
        "provenance": {},
    }


def _geometry_sha256(atoms: Any) -> str:
    payload = {
        "symbols": list(atoms.get_chemical_symbols()),
        "positions_angstrom": [
            [float(value) for value in row] for row in atoms.get_positions()
        ],
        "cell_angstrom": [
            [float(value) for value in row] for row in atoms.cell.array
        ],
        "pbc": [bool(value) for value in atoms.pbc],
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _load_structure(source: Any, label: str) -> tuple[Any, dict[str, Any]]:
    """Load ASE Atoms, a StructureMapping, or an XYZ path with source identity."""
    from ase import Atoms
    from ase.io import read

    if isinstance(source, Atoms) or (
        hasattr(source, "get_positions") and hasattr(source, "get_chemical_symbols")
    ):
        atoms = source.copy()
        source_record = {"kind": "ase_atoms", "sha256": _geometry_sha256(atoms)}
    elif isinstance(source, (str, Path)):
        path = Path(source).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f"{label} path does not exist or is not a file: {source}")
        atoms = read(str(path), index=0)
        source_record = {
            "kind": "file", "path": str(path), "sha256": sha256_file(path),
            "size_bytes": path.stat().st_size,
        }
    elif isinstance(source, Mapping) and isinstance(source.get("path"), str):
        if source.get("sha256") is not None:
            atoms, verified = read_ase_source(source, label)
            source_record = {"kind": "sha_pinned_file", **verified}
        else:
            path = Path(str(source["path"])).expanduser().resolve()
            if not path.is_file():
                raise ValueError(f"{label}.path does not exist or is not a file")
            atoms = read(str(path), index=0)
            source_record = {
                "kind": "file", "path": str(path), "sha256": sha256_file(path),
                "size_bytes": path.stat().st_size,
            }
    elif isinstance(source, Mapping) and {
        "species", "positions_angstrom"
    }.issubset(source):
        atoms = atoms_from_mapping(source)
        source_record = {
            "kind": "structure_mapping", "sha256": _geometry_sha256(atoms)
        }
    else:
        raise ValueError(
            f"{label} must be ASE Atoms, a StructureMapping, an XYZ path, "
            "or a path/SHA-256 source object"
        )

    if len(atoms) == 0:
        raise ValueError(f"{label} contains zero atoms")
    positions = atoms.get_positions()
    if not all(math.isfinite(float(value)) for row in positions for value in row):
        raise ValueError(f"{label} contains non-finite Cartesian coordinates")
    if not all(str(symbol).strip() for symbol in atoms.get_chemical_symbols()):
        raise ValueError(f"{label} contains an empty chemical symbol")
    mass = float(atoms.get_masses().sum())
    if not _finite_positive(mass):
        raise ValueError(f"{label} has no positive finite molecular mass")
    return atoms, source_record


def _safe_id(value: Any, index: int) -> str:
    token = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or f"component_{index}"))
    token = token.strip("._-")
    return (token or f"component_{index}")[:48]


def _box_lengths(
    recipe: Mapping[str, Any], total_mass_amu: float,
) -> tuple[list[float] | None, float | None, list[str]]:
    has_density = "target_density_g_cm3" in recipe
    has_lengths = "box_lengths_angstrom" in recipe
    if has_density == has_lengths:
        return None, None, [
            "provide exactly one of target_density_g_cm3 or box_lengths_angstrom"
        ]
    if has_density:
        density = recipe.get("target_density_g_cm3")
        if not _finite_positive(density):
            return None, None, ["target_density_g_cm3 must be a finite positive number"]
        volume = total_mass_amu * _AMU_ANGSTROM3_PER_G_CM3 / float(density)
        length = volume ** (1.0 / 3.0)
        if not math.isfinite(length) or length <= 0.0:
            return None, None, ["density-derived cubic box length is not finite and positive"]
        return [length, length, length], float(density), []

    raw = recipe.get("box_lengths_angstrom")
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        return None, None, ["box_lengths_angstrom must contain exactly three lengths"]
    lengths: list[float] = []
    for axis, value in enumerate(raw):
        if not _finite_positive(value):
            return None, None, [
                f"box_lengths_angstrom[{axis}] must be a finite positive number"
            ]
        lengths.append(float(value))
    return lengths, None, []


def _normalised_template(atoms: Any, path: Path, *, centre: bool) -> Any:
    from ase.io import write

    template = atoms.copy()
    template.set_constraint()
    template.set_cell([0.0, 0.0, 0.0])
    template.set_pbc(False)
    if centre:
        template.set_positions(
            template.get_positions() - template.get_positions().mean(axis=0)
        )
    write(str(path), template, format="xyz")
    return template


def _bounds_text(bounds: list[float]) -> str:
    return " ".join(f"{float(value):.10g}" for value in bounds)


def _region(
    fixed: Mapping[str, Any] | None,
    fixed_atoms: Any | None,
    lengths: list[float],
    tolerance: float,
    pbc: list[bool],
) -> tuple[list[float], list[float], list[str]]:
    if fixed is None:
        lower, upper = [0.0, 0.0, 0.0], list(lengths)
    else:
        explicit = fixed.get("fill_region_angstrom")
        if explicit is not None:
            if (
                not isinstance(explicit, (list, tuple)) or len(explicit) != 2
                or any(not isinstance(row, (list, tuple)) or len(row) != 3 for row in explicit)
            ):
                return [], [], [
                    "slab_or_solute_fixed.fill_region_angstrom must be [[xmin,ymin,zmin],[xmax,ymax,zmax]]"
                ]
            raw_bounds = list(explicit[0]) + list(explicit[1])
            if any(
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                for value in raw_bounds
            ):
                return [], [], ["fixed fill-region bounds must be finite numeric values"]
            lower = [float(value) for value in explicit[0]]
            upper = [float(value) for value in explicit[1]]
        elif str(fixed.get("kind", "solute")).casefold() == "slab":
            lower = [0.0, 0.0, float(fixed_atoms.get_positions()[:, 2].max()) + tolerance]
            upper = list(lengths)
        else:
            lower, upper = [0.0, 0.0, 0.0], list(lengths)

    if not all(math.isfinite(value) for value in lower + upper):
        return [], [], ["fixed fill-region bounds must be finite"]

    # Packmol's native pbc keyword defines a fully periodic orthorhombic
    # cell and does not express partial PBC. Fixed structure blocks are also
    # excluded from Packmol's global PBC handling. Reserve one tolerance-width
    # margin at each periodic face whenever either limitation applies, so
    # partial-PBC images and fixed solute/slab images cannot overlap.
    if any(pbc) and (not all(pbc) or fixed is not None):
        for axis, periodic in enumerate(pbc):
            if periodic:
                lower[axis] = max(lower[axis], tolerance)
                upper[axis] = min(upper[axis], lengths[axis] - tolerance)

    if any(
        lower[i] < 0.0 or upper[i] > lengths[i] or upper[i] <= lower[i]
        for i in range(3)
    ):
        return [], [], [
            "fixed fill region must have positive volume and lie within the simulation box after periodic-face safety margins"
        ]
    return lower, upper, []


def _cell_metadata(lengths: list[float], pbc: list[bool]) -> dict[str, Any]:
    matrix = [
        [lengths[0], 0.0, 0.0],
        [0.0, lengths[1], 0.0],
        [0.0, 0.0, lengths[2]],
    ]
    axes = "".join(letter for letter, enabled in zip("XYZ", pbc) if enabled) or "NONE"
    boundary = " ".join("p" if enabled else "f" for enabled in pbc)
    return {
        "schema_version": "pipeline_cell_metadata/1.0.0",
        "coordinate_unit": "angstrom",
        "cell_angstrom": matrix,
        "box_bounds_angstrom": [[0.0, 0.0, 0.0], list(lengths)],
        "pbc": list(pbc),
        "lammps": {
            "boundary": boundary,
            "box_bounds_angstrom": [
                [0.0, lengths[0]], [0.0, lengths[1]], [0.0, lengths[2]]
            ],
            "coordinate_unit": "angstrom",
        },
        "cp2k": {
            "A_angstrom": matrix[0],
            "B_angstrom": matrix[1],
            "C_angstrom": matrix[2],
            "periodic": axes,
            "coordinate_unit": "angstrom",
        },
    }


def build_packed_mixture(
    recipe: Mapping[str, Any],
    output_dir: str | Path,
    *,
    packmol_executable: str | None = None,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Build a deterministic multi-component Packmol mixture and validate read-back.

    Recipe:
      components: [{id, structure, molecule_count}, ...]
      target_density_g_cm3 OR box_lengths_angstrom
      optional pbc, tolerance (default 2.0; tolerance_angstrom is an alias), random_seed (fixed default)
      optional slab_or_solute_fixed: {structure, kind, fill_region_angstrom}

    structure accepts ASE Atoms, a StructureMapping, an XYZ path, or
    {path, sha256}. runner follows subprocess.run's call signature and is
    intended for controlled tests.
    """
    if not isinstance(recipe, Mapping):
        return _needs_decision("recipe must be a Mapping")
    components_raw = recipe.get("components")
    if not isinstance(components_raw, list) or not components_raw:
        return _needs_decision(
            "components must explicitly list at least one molecular component"
        )

    component_ids: list[str] = []
    component_atoms: list[Any] = []
    component_sources: list[dict[str, Any]] = []
    counts: list[int] = []
    issues: list[str] = []
    for index, item in enumerate(components_raw):
        if not isinstance(item, Mapping):
            issues.append(f"components[{index}] must be an object")
            continue
        component_id = _safe_id(item.get("id"), index)
        if component_id in component_ids:
            issues.append(f"components[{index}].id collides after safe-name normalisation")
            continue
        count = item.get("molecule_count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            issues.append(f"components[{index}].molecule_count must be a positive integer")
            continue
        if "structure" not in item:
            issues.append(f"components[{index}].structure is required")
            continue
        try:
            atoms, source_record = _load_structure(
                item["structure"], f"components[{index}].structure"
            )
        except Exception as exc:
            issues.append(
                f"components[{index}].structure could not be read: {type(exc).__name__}: {exc}"
            )
            continue
        component_ids.append(component_id)
        component_atoms.append(atoms)
        component_sources.append(source_record)
        counts.append(count)
    if issues:
        return _needs_decision(*issues)
    if len(component_ids) != len(components_raw):
        return _needs_decision(
            "every component must have one valid unique id, structure, and molecule_count"
        )

    fixed_spec = recipe.get("slab_or_solute_fixed")
    fixed_atoms = None
    fixed_source: dict[str, Any] | None = None
    fixed_kind: str | None = None
    if fixed_spec is not None:
        if not isinstance(fixed_spec, Mapping) or "structure" not in fixed_spec:
            return _needs_decision(
                "slab_or_solute_fixed must contain an explicit structure"
            )
        fixed_kind = str(fixed_spec.get("kind", "solute")).casefold()
        if fixed_kind not in {"solute", "slab"}:
            return _needs_decision(
                "slab_or_solute_fixed.kind must be solute or slab"
            )
        try:
            fixed_atoms, fixed_source = _load_structure(
                fixed_spec["structure"], "slab_or_solute_fixed.structure"
            )
        except Exception as exc:
            return _needs_decision(
                f"slab_or_solute_fixed.structure could not be read: {type(exc).__name__}: {exc}"
            )

    total_mass_amu = sum(
        float(atoms.get_masses().sum()) * count
        for atoms, count in zip(component_atoms, counts)
    )
    if fixed_atoms is not None:
        total_mass_amu += float(fixed_atoms.get_masses().sum())
    lengths, target_density, box_issues = _box_lengths(recipe, total_mass_amu)
    if box_issues:
        return _needs_decision(*box_issues)
    assert lengths is not None

    if (
        "tolerance" in recipe and "tolerance_angstrom" in recipe
        and recipe["tolerance"] != recipe["tolerance_angstrom"]
    ):
        return _needs_decision(
            "tolerance and tolerance_angstrom were both supplied with different values"
        )
    tolerance = recipe.get(
        "tolerance", recipe.get("tolerance_angstrom", DEFAULT_TOLERANCE_ANGSTROM)
    )
    if (
        not _finite_positive(tolerance)
        or float(tolerance) < DEFAULT_TOLERANCE_ANGSTROM
    ):
        return _needs_decision(
            f"tolerance must be finite and at least {DEFAULT_TOLERANCE_ANGSTROM:.1f} Å"
        )
    tolerance = float(tolerance)
    seed = recipe.get("random_seed", DEFAULT_RANDOM_SEED)
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 1:
        return _needs_decision("random_seed must be a positive integer")
    timeout = recipe.get("timeout_seconds", 300)
    if not _finite_positive(timeout):
        return _needs_decision("timeout_seconds must be a finite positive number")

    raw_pbc = recipe.get("pbc")
    if raw_pbc is None:
        pbc = [True, True, False] if fixed_kind == "slab" else [True, True, True]
    elif (
        not isinstance(raw_pbc, (list, tuple)) or len(raw_pbc) != 3
        or any(type(flag) is not bool for flag in raw_pbc)
    ):
        return _needs_decision("pbc must contain exactly three booleans")
    else:
        pbc = list(raw_pbc)

    fixed_positions: list[list[float]] = []
    if fixed_atoms is not None:
        fixed_positions = [
            [float(value) for value in row] for row in fixed_atoms.get_positions()
        ]
        for axis, length in enumerate(lengths):
            coords = fixed_atoms.get_positions()[:, axis]
            if (coords < -1e-6).any() or (coords > length + 1e-6).any():
                return _needs_decision(
                    "fixed slab/solute coordinates must lie inside the zero-origin simulation box"
                )
            if pbc[axis] and (
                (coords < tolerance - 1e-6).any()
                or (coords > length - tolerance + 1e-6).any()
            ):
                return _needs_decision(
                    f"fixed slab/solute atoms must be at least tolerance={tolerance:g} Å "
                    f"from periodic {('x', 'y', 'z')[axis]} faces because Packmol fixed blocks "
                    "are not translated through periodic images"
                )

    region_lower, region_upper, region_issues = _region(
        fixed_spec, fixed_atoms, lengths, tolerance, pbc
    )
    if region_issues:
        return _needs_decision(*region_issues)

    target = Path(output_dir).expanduser().resolve()
    if target.exists() and (
        not target.is_dir() or any(target.iterdir())
    ):
        return _needs_decision(
            "output_dir must be a directory that is empty; refusing to overwrite pre-existing paths"
        )

    executable = packmol_executable or shutil.which("packmol")
    if not executable:
        return _blocked_packmol()

    target.mkdir(parents=True, exist_ok=True)
    inputs_dir = target / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)

    template_records: list[dict[str, Any]] = []
    expected_symbols: list[str] = []
    molecule_ids: list[int] = []
    molecule_types: list[str] = []
    component_atom_ranges: list[tuple[str, int, int]] = []
    next_molecule_id = 0

    if fixed_atoms is not None:
        fixed_template_path = inputs_dir / "fixed_structure.xyz"
        fixed_template = _normalised_template(
            fixed_atoms, fixed_template_path, centre=False
        )
        fixed_symbols = fixed_template.get_chemical_symbols()
        expected_symbols.extend(fixed_symbols)
        molecule_ids.extend([next_molecule_id] * len(fixed_template))
        molecule_types.extend(["fixed_structure"] * len(fixed_template))
        template_records.append({
            "role": "fixed_structure",
            "kind": fixed_kind,
            "path": "inputs/fixed_structure.xyz",
            "sha256": sha256_file(fixed_template_path),
            "atom_count": len(fixed_template),
            "molecule_count": 1,
            "source": fixed_source,
        })
        next_molecule_id += 1

    for index, (component_id, atoms, count, source_record) in enumerate(
        zip(component_ids, component_atoms, counts, component_sources)
    ):
        template_path = inputs_dir / f"component_{index:02d}_{component_id}.xyz"
        template = _normalised_template(atoms, template_path, centre=True)
        symbols = template.get_chemical_symbols()
        component_start = len(expected_symbols)
        for _ in range(count):
            expected_symbols.extend(symbols)
            molecule_ids.extend([next_molecule_id] * len(template))
            molecule_types.extend([component_id] * len(template))
            next_molecule_id += 1
        component_atom_ranges.append(
            (component_id, component_start, len(expected_symbols))
        )
        template_records.append({
            "role": "component",
            "component_id": component_id,
            "path": f"inputs/component_{index:02d}_{component_id}.xyz",
            "sha256": sha256_file(template_path),
            "atom_count": len(template),
            "molecule_count": count,
            "molecular_mass_amu": float(template.get_masses().sum()),
            "source": source_record,
        })

    bounds = [0.0, 0.0, 0.0, *lengths]
    lines = [
        f"tolerance {tolerance:.10g}",
        "filetype xyz",
        "output packed.xyz",
        f"seed {seed}",
    ]
    if all(pbc):
        lines.append("pbc " + _bounds_text(lengths))

    if fixed_atoms is not None:
        lines.extend([
            "structure inputs/fixed_structure.xyz",
            "  number 1",
            "  fixed 0.0 0.0 0.0 0.0 0.0 0.0",
            "  inside box " + _bounds_text(bounds),
            "end structure",
        ])

    for index, component_id in enumerate(component_ids):
        lines.extend([
            f"structure inputs/component_{index:02d}_{component_id}.xyz",
            f"  number {counts[index]}",
            "  inside box " + _bounds_text([*region_lower, *region_upper]),
            "end structure",
        ])
    input_path = target / "packmol.inp"
    input_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    log_path = target / "packmol.log"
    packed_path = target / "packed.xyz"
    command = [str(executable), "-i", str(input_path)]
    try:
        if runner is None:
            completed = subprocess.run(
                command, cwd=str(target), capture_output=True, text=True,
                timeout=float(timeout), check=False,
            )
            version = executable_version(str(executable), "packmol")
        else:
            completed = runner(
                command, cwd=str(target), capture_output=True, text=True,
                timeout=float(timeout), check=False,
            )
            version = {
                "version": "injected-runner",
                "package_version": dependency_version("packmol"),
                "probe": {
                    "command": command, "returncode": None,
                    "output": "test runner injected",
                },
            }
        log_text = (getattr(completed, "stdout", "") or "") + (
            "\n" + getattr(completed, "stderr", "")
            if getattr(completed, "stderr", "") else ""
        )
        log_path.write_text(log_text, encoding="utf-8")
    except Exception as exc:
        log_path.write_text(
            f"Packmol invocation failed: {type(exc).__name__}: {exc}\n",
            encoding="utf-8",
        )
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": PLUGIN_ID,
            "status": "PACKING_FAILED",
            "errors": [f"Packmol invocation failed: {type(exc).__name__}: {exc}"],
            "random_seed": seed,
            "packmol_version": locals().get("version", {"version": "unknown"}),
            "artifacts": [
                artifact_record(input_path, target),
                artifact_record(log_path, target),
            ],
            "provenance": {
                "source_sha256": [
                    item["sha256"] for item in component_sources
                ] + ([fixed_source["sha256"]] if fixed_source else []),
            },
        }

    returncode = getattr(completed, "returncode", None)
    if returncode != 0 or not packed_path.is_file():
        artifacts = [artifact_record(input_path, target), artifact_record(log_path, target)]
        if packed_path.is_file():
            artifacts.append(artifact_record(packed_path, target))
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": PLUGIN_ID,
            "status": "PACKING_FAILED",
            "errors": [
                "Packmol returned a non-zero status or did not create packed.xyz"
            ],
            "packmol_returncode": returncode,
            "random_seed": seed,
            "packmol_version": version,
            "artifacts": artifacts,
            "provenance": {
                "source_sha256": [
                    item["sha256"] for item in component_sources
                ] + ([fixed_source["sha256"]] if fixed_source else []),
            },
        }

    try:
        import numpy as np
        from ase.io import read, write
        from ase.neighborlist import neighbor_list

        packed = read(str(packed_path), format="xyz", index=0)
        if len(packed) != len(expected_symbols):
            raise ValueError(
                f"atom count {len(packed)} differs from expected {len(expected_symbols)}"
            )
        if packed.get_chemical_symbols() != expected_symbols:
            raise ValueError(
                "Packmol output atom order/elements differ from the declared template block order"
            )
        if not all(
            math.isfinite(float(value))
            for row in packed.get_positions() for value in row
        ):
            raise ValueError("Packmol output contains non-finite coordinates")

        packed.set_cell(lengths)
        packed.set_pbc(pbc)
        coords = packed.get_positions()
        for axis, length in enumerate(lengths):
            if (coords[:, axis] < -1e-4).any() or (coords[:, axis] > length + 1e-4).any():
                raise ValueError(
                    "one or more output atoms lie outside the declared simulation box"
                )

        if fixed_atoms is not None:
            observed_fixed = packed.get_positions()[:len(fixed_positions)]
            if not np.allclose(
                observed_fixed, np.asarray(fixed_positions, dtype=float),
                atol=1e-6, rtol=0.0,
            ):
                raise ValueError(
                    "Packmol output moved or rotated the fixed slab/solute structure"
                )

        for component_id, start, stop in component_atom_ranges:
            component_positions = coords[start:stop]
            if (
                (component_positions < np.asarray(region_lower) - 1e-4).any()
                or (component_positions > np.asarray(region_upper) + 1e-4).any()
            ):
                raise ValueError(
                    f"Packmol output for component {component_id!r} lies outside its declared fill region"
                )

        if len(molecule_ids) != len(packed) or len(molecule_types) != len(packed):
            raise ValueError(
                "internal molecule identity inventory does not match output atom count"
            )
        packed.new_array("molecule_id", np.asarray(molecule_ids, dtype=int))
        packed.new_array(
            "molecule_type",
            np.asarray(
                molecule_types, dtype=f"U{max(1, max(map(len, molecule_types)))}"
            ),
        )
        atom_i, atom_j, distances = neighbor_list(
            "ijd", packed, tolerance + 1e-6, self_interaction=False
        )
        molecule_id_array = packed.arrays["molecule_id"]
        violations = [
            float(distance)
            for i, j, distance in zip(atom_i, atom_j, distances)
            if molecule_id_array[int(i)] != molecule_id_array[int(j)]
            and float(distance) < tolerance - 1e-6
        ]
        if violations:
            raise ValueError(
                f"inter-molecular overlap: minimum {min(violations):.6g} Å "
                f"is below tolerance {tolerance:.6g} Å"
            )

        cell_metadata = _cell_metadata(lengths, pbc)
        packed.info["pipeline_cell_metadata"] = json.dumps(
            cell_metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        xyz_path = target / "mixture.xyz"
        extxyz_path = target / "mixture.extxyz"
        cell_path = target / "cell_metadata.json"
        write(str(xyz_path), packed, format="xyz")
        write(str(extxyz_path), packed, format="extxyz")
        write_json(cell_path, cell_metadata)

        # Validate the deliverable files themselves, not only Packmol's raw
        # packed.xyz. A successful writer call is not accepted as read-back.
        plain_readback = read(str(xyz_path), format="xyz", index=0)
        extxyz_readback = read(str(extxyz_path), format="extxyz", index=0)
        expected_positions = packed.get_positions()
        for label, readback in (
            ("XYZ", plain_readback),
            ("extended XYZ", extxyz_readback),
        ):
            if readback.get_chemical_symbols() != packed.get_chemical_symbols():
                raise ValueError(f"{label} output read-back changed element ordering")
            if not np.allclose(
                readback.get_positions(), expected_positions, atol=1e-8, rtol=0.0
            ):
                raise ValueError(f"{label} output read-back changed Cartesian coordinates")
        if not np.allclose(
            extxyz_readback.cell.array, packed.cell.array, atol=1e-8, rtol=0.0
        ):
            raise ValueError("extended XYZ read-back changed the simulation cell")
        if extxyz_readback.pbc.tolist() != packed.pbc.tolist():
            raise ValueError("extended XYZ read-back changed PBC flags")
        for array_name in ("molecule_id", "molecule_type"):
            if (
                array_name not in extxyz_readback.arrays
                or not np.array_equal(
                    extxyz_readback.arrays[array_name], packed.arrays[array_name]
                )
            ):
                raise ValueError(
                    f"extended XYZ read-back changed or omitted {array_name}"
                )
        saved_cell_metadata = json.loads(cell_path.read_text(encoding="utf-8"))
        if saved_cell_metadata != cell_metadata:
            raise ValueError("cell metadata JSON read-back differs from the generated cell/PBC record")

        volume = math.prod(lengths)
        actual_density = total_mass_amu * _AMU_ANGSTROM3_PER_G_CM3 / volume
        molecule_counts = {
            component_ids[index]: counts[index]
            for index in range(len(component_ids))
        }
        if fixed_atoms is not None:
            molecule_counts["fixed_structure"] = 1
        validation = {
            "status": "PASS",
            "readback": "PASS",
            "atom_count": len(packed),
            "molecule_count": next_molecule_id,
            "molecule_counts": molecule_counts,
            "composition": {
                symbol: packed.get_chemical_symbols().count(symbol)
                for symbol in sorted(set(packed.get_chemical_symbols()))
            },
            "box_lengths_angstrom": list(lengths),
            "box_volume_angstrom3": volume,
            "cell_angstrom": packed.cell.array.tolist(),
            "pbc": packed.pbc.tolist(),
            "tolerance_angstrom": tolerance,
            "no_inter_molecular_pairs_below_tolerance": True,
            "fixed_structure_unchanged": True,
        }
    except Exception as exc:
        # Remove incomplete deliverables on any failed post-pack validation;
        # retain packed.xyz, the input and log as diagnostic evidence.
        for partial_name in (
            "mixture.xyz", "mixture.extxyz", "cell_metadata.json", "run_manifest.json"
        ):
            (target / partial_name).unlink(missing_ok=True)
        artifacts = [artifact_record(input_path, target), artifact_record(log_path, target)]
        if packed_path.is_file():
            artifacts.append(artifact_record(packed_path, target))
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": PLUGIN_ID,
            "status": "PACKING_FAILED",
            "validation": {"status": "FAIL", "error": f"{type(exc).__name__}: {exc}"},
            "random_seed": seed,
            "packmol_version": version,
            "artifacts": artifacts,
            "provenance": {
                "source_sha256": [
                    item["sha256"] for item in component_sources
                ] + ([fixed_source["sha256"]] if fixed_source else []),
            },
        }

    source_records = [
        {"component_id": component_ids[index], "source": component_sources[index]}
        for index in range(len(component_ids))
    ]
    if fixed_source is not None:
        source_records.insert(0, {"role": fixed_kind, "source": fixed_source})
    manifest = {
        "schema_version": PLUGIN_SCHEMA_VERSION,
        "plugin": PLUGIN_ID,
        "status": "VALIDATED_INITIAL_STRUCTURE",
        "structure_state": "VALIDATED_INITIAL_STRUCTURE",
        "equilibration_status": "PACKED_NOT_EQUILIBRATED",
        "validation": validation,
        "packmol": {
            "executable": str(executable),
            "version": version,
            "returncode": returncode,
            "random_seed": seed,
            "tolerance_angstrom": tolerance,
            "input_file": "packmol.inp",
            "log_file": "packmol.log",
        },
        "box": {
            "lengths_angstrom": list(lengths),
            "volume_angstrom3": math.prod(lengths),
            "target_density_g_cm3": target_density,
            "actual_mass_density_g_cm3": actual_density,
            "pbc": list(pbc),
            "component_fill_region_angstrom": [region_lower, region_upper],
        },
        "components": [
            {
                "id": component_ids[index],
                "molecule_count": counts[index],
                "atom_count_per_molecule": len(component_atoms[index]),
                "molecular_mass_amu": float(component_atoms[index].get_masses().sum()),
            }
            for index in range(len(component_ids))
        ],
        "fixed_structure": (
            {
                "kind": fixed_kind, "atom_count": len(fixed_atoms),
                "source": fixed_source,
            }
            if fixed_atoms is not None else None
        ),
        "molecule_templates": template_records,
        "cell_metadata": "cell_metadata.json",
        "engine_handoff": {
            "supported_engines": ["cp2k", "lammps"],
            "metadata_file": "cell_metadata.json",
            "extended_xyz_file": "mixture.extxyz",
            "coordinate_unit": "angstrom",
        },
        "source_inputs": source_records,
        "artifacts": [],
        "provenance": {
            "ase_version": dependency_version("ase", "ase"),
            "packmol_version": version,
            "random_seed": seed,
            "source_sha256": [
                item["sha256"] for item in component_sources
            ] + ([fixed_source["sha256"]] if fixed_source else []),
            "packmol_input_sha256": sha256_file(input_path),
            "cell_metadata_sha256": sha256_file(cell_path),
            "scientific_approval": False,
            "artifact_registration": "NOT_PERFORMED",
        },
        "scientific_limit": (
            "Packmol provides a deterministic initial geometric packing only. "
            "This output is not force-field-relaxed, thermally equilibrated, or an AIMD-ready validated state."
        ),
    }
    manifest["artifacts"] = [
        artifact_record(input_path, target),
        artifact_record(log_path, target),
        artifact_record(packed_path, target),
        artifact_record(xyz_path, target),
        artifact_record(extxyz_path, target),
        artifact_record(cell_path, target),
    ]
    manifest_path = target / "run_manifest.json"
    write_json(manifest_path, manifest)
    manifest["artifacts"].append(artifact_record(manifest_path, target))
    manifest["run_manifest_sha256"] = sha256_file(manifest_path)
    return manifest


__all__ = ["build_packed_mixture"]
