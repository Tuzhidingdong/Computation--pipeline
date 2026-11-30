"""Isolated WulffPack SingleCrystal multi-species seed prototype.

Not imported from the structure package __init__ and not registered in any
production capability or plugin registry.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any, Mapping, Sequence


PINNED_RUNTIME_VERSIONS = {
    "wulffpack": "1.5",
    "ase": "3.30.0",
    "spglib": "2.8.0",
    "numpy": "2.3.5",
}
BASIS_ID_ARRAY = "pipeline_wulffpack_basis_id"
PROTOTYPE_STATUS = "PROTOTYPE_CANDIDATE_ONLY"
REGISTRATION_STATUS = "PROTOTYPE_NOT_REGISTERED"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _load_pinned_runtime():
    """Import real optional dependencies and reject an unpinned runtime."""
    from ase import Atoms
    from ase.io import read, write
    import numpy as np
    from wulffpack import SingleCrystal

    versions: dict[str, str] = {}
    for distribution, expected in PINNED_RUNTIME_VERSIONS.items():
        try:
            actual = importlib.metadata.version(distribution)
        except importlib.metadata.PackageNotFoundError as exc:
            raise RuntimeError(
                f"Required prototype dependency is missing: {distribution}=={expected}"
            ) from exc
        versions[distribution] = actual
        if actual != expected:
            raise RuntimeError(
                f"Unpinned prototype runtime: {distribution}=={actual}; "
                f"expected exactly {expected}"
            )
    return Atoms, read, write, np, SingleCrystal, versions


def _validate_surface_energies(surface_energies: Mapping[Sequence[int], float]):
    if not isinstance(surface_energies, Mapping) or not surface_energies:
        raise ValueError("surface_energies must be a non-empty Miller-index mapping")
    normalized: dict[tuple[int, int, int], float] = {}
    for raw_index, raw_energy in surface_energies.items():
        if not isinstance(raw_index, (tuple, list)) or len(raw_index) != 3:
            raise ValueError("Each surface-energy key must be a 3-index Miller tuple")
        try:
            if any(isinstance(value, bool) or int(value) != value for value in raw_index):
                raise ValueError("Miller indices must be integers")
            index = tuple(int(value) for value in raw_index)
            energy = float(raw_energy)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Invalid Miller index or surface energy") from exc
        if index == (0, 0, 0):
            raise ValueError("(0, 0, 0) is not a valid Miller index")
        if not math.isfinite(energy) or energy <= 0:
            raise ValueError("SingleCrystal surface energies must be finite and positive")
        normalized[index] = energy
    return normalized


def _validate_primitive(primitive_structure: Any, np: Any, Atoms: Any):
    if not isinstance(primitive_structure, Atoms):
        raise TypeError("primitive_structure must be an ase.Atoms instance")
    if len(primitive_structure) < 2:
        raise ValueError("The prototype requires an explicit multi-site primitive basis")
    if not all(bool(value) for value in primitive_structure.pbc):
        raise ValueError("primitive_structure must be periodic in all three axes")
    cell = np.asarray(primitive_structure.cell.array, dtype=float)
    positions = np.asarray(primitive_structure.positions, dtype=float)
    if cell.shape != (3, 3) or not np.isfinite(cell).all():
        raise ValueError("primitive cell must be a finite 3x3 matrix")
    if abs(float(np.linalg.det(cell))) <= 1e-10:
        raise ValueError("primitive cell must be non-singular")
    if positions.shape != (len(primitive_structure), 3) or not np.isfinite(positions).all():
        raise ValueError("primitive positions must be finite")
    symbols = primitive_structure.get_chemical_symbols()
    counts = Counter(symbols)
    if len(counts) < 2:
        raise ValueError("The ordered primitive basis must contain at least two elements")
    # Standardization may reorder basis rows. A symbol can identify a source
    # basis row only when each source row has a unique element. Repeated
    # same-element basis rows are rejected rather than assigned fake IDs.
    if any(count != 1 for count in counts.values()):
        raise ValueError(
            "Cannot establish a one-to-one basis-site identity map: "
            "each element must occur once in this prototype basis"
        )
    if BASIS_ID_ARRAY in primitive_structure.arrays:
        raise ValueError(f"Input already uses reserved ASE array {BASIS_ID_ARRAY!r}")
    basis_id_by_symbol = {symbol: index for index, symbol in enumerate(symbols)}
    return symbols, basis_id_by_symbol


def build_wulffpack_single_crystal_seed(
    primitive_structure: Any,
    surface_energies: Mapping[Sequence[int], float],
    target_natoms: int,
    output_dir: str | os.PathLike[str],
    *,
    symprec: float = 1e-5,
    tol: float = 1e-5,
) -> dict[str, Any]:
    """Build and read back a WulffPack 1.5 binary seed from an explicit basis.

    Calls the real public SingleCrystal API. It creates a local candidate only:
    no Artifact registration, topology validation, model approval or plan.
    """
    if isinstance(target_natoms, bool) or not isinstance(target_natoms, int) or target_natoms < 2:
        raise ValueError("target_natoms must be an integer >= 2")
    if not math.isfinite(float(symprec)) or float(symprec) <= 0:
        raise ValueError("symprec must be finite and positive")
    if not math.isfinite(float(tol)) or float(tol) <= 0:
        raise ValueError("tol must be finite and positive")
    energies = _validate_surface_energies(surface_energies)

    Atoms, ase_read, ase_write, np, SingleCrystal, versions = _load_pinned_runtime()
    source_symbols, basis_id_by_symbol = _validate_primitive(
        primitive_structure, np, Atoms
    )

    target = Path(output_dir).expanduser().absolute()
    if target.exists():
        raise FileExistsError(f"Refusing to overwrite existing prototype output: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)

    primitive_for_build = primitive_structure.copy()
    primitive_for_build.set_array(
        BASIS_ID_ARRAY, np.arange(len(primitive_for_build), dtype=np.int32)
    )
    source_fractional_positions = np.asarray(
        primitive_for_build.get_scaled_positions(wrap=True), dtype=float
    )

    with tempfile.TemporaryDirectory(
        prefix=f".{target.name}.wulffpack-", dir=str(target.parent)
    ) as temporary_directory:
        stage = Path(temporary_directory)
        primitive_path = stage / "primitive_input.extxyz"
        seed_path = stage / "seed.extxyz"
        manifest_path = stage / "manifest.json"

        ase_write(str(primitive_path), primitive_for_build, format="extxyz")
        primitive_sha256 = _sha256(primitive_path)

        # Real upstream algorithm call. No local Wulff implementation/fallback.
        particle = SingleCrystal(
            surface_energies=energies,
            primitive_structure=primitive_for_build,
            natoms=target_natoms,
            symprec=float(symprec),
            tol=float(tol),
        )

        standardized = particle.standardized_structure
        standardized_symbols = standardized.get_chemical_symbols()
        standardized_counts = Counter(standardized_symbols)
        source_fractions = {
            symbol: count / len(source_symbols)
            for symbol, count in Counter(source_symbols).items()
        }
        standardized_fractions = {
            symbol: count / len(standardized_symbols)
            for symbol, count in standardized_counts.items()
        }
        if set(standardized_fractions) != set(source_fractions):
            raise RuntimeError("spglib standardization changed the primitive element set")
        if any(
            abs(source_fractions[symbol] - standardized_fractions[symbol]) > 1e-8
            for symbol in source_fractions
        ):
            raise RuntimeError("spglib standardization changed the ordered basis composition")
        try:
            standardized_ids = np.asarray(
                [basis_id_by_symbol[symbol] for symbol in standardized_symbols],
                dtype=np.int32,
            )
        except KeyError as exc:
            raise RuntimeError(
                f"Standardized basis contains an unmapped element: {exc.args[0]}"
            ) from exc
        standardized.set_array(BASIS_ID_ARRAY, standardized_ids)

        standardized_cell = np.asarray(standardized.cell.array, dtype=float)
        if not np.isfinite(standardized_cell).all() or abs(
            float(np.linalg.det(standardized_cell))
        ) <= 1e-10:
            raise RuntimeError("WulffPack returned an invalid standardized primitive cell")

        generated = particle.atoms
        if len(generated) == 0:
            raise RuntimeError("WulffPack SingleCrystal returned an empty particle")
        if BASIS_ID_ARRAY not in generated.arrays:
            raise RuntimeError("WulffPack tiling did not preserve the basis identity array")
        generated_ids = np.asarray(generated.arrays[BASIS_ID_ARRAY], dtype=np.int32)
        if generated_ids.shape != (len(generated),):
            raise RuntimeError("WulffPack returned malformed basis identity data")
        if not np.isfinite(np.asarray(generated.positions, dtype=float)).all():
            raise RuntimeError("WulffPack returned non-finite coordinates")
        if any(bool(value) for value in generated.pbc):
            raise RuntimeError("A finite WulffPack particle must be non-periodic")
        if not np.allclose(generated.cell.array, 0.0, rtol=0.0, atol=1e-12):
            raise RuntimeError("A finite WulffPack particle must not retain a periodic cell")

        identity_to_symbol = {
            basis_id_by_symbol[symbol]: symbol for symbol in source_symbols
        }
        generated_counts = Counter(generated.get_chemical_symbols())
        identity_counts = Counter(int(value) for value in generated_ids.tolist())
        if set(identity_counts) != set(identity_to_symbol):
            raise RuntimeError("WulffPack output does not contain every declared basis identity")
        for atom_index, identity in enumerate(generated_ids.tolist()):
            if generated[atom_index].symbol != identity_to_symbol[int(identity)]:
                raise RuntimeError("Generated atom element disagrees with its basis identity")

        ase_write(str(seed_path), generated, format="extxyz")
        readback = ase_read(str(seed_path), format="extxyz")
        if readback.get_chemical_symbols() != generated.get_chemical_symbols():
            raise RuntimeError("ASE extxyz read-back changed output species order")
        if not np.allclose(readback.positions, generated.positions, rtol=0.0, atol=1e-10):
            raise RuntimeError("ASE extxyz read-back changed generated coordinates")
        if not np.allclose(readback.cell.array, generated.cell.array, rtol=0.0, atol=1e-12):
            raise RuntimeError("ASE extxyz read-back changed output cell")
        if not np.array_equal(readback.pbc, generated.pbc):
            raise RuntimeError("ASE extxyz read-back changed output PBC")
        if BASIS_ID_ARRAY not in readback.arrays or not np.array_equal(
            readback.arrays[BASIS_ID_ARRAY], generated_ids
        ):
            raise RuntimeError("ASE extxyz read-back changed basis identity mapping")
        if not np.isfinite(readback.positions).all():
            raise RuntimeError("ASE extxyz read-back contains non-finite coordinates")

        seed_sha256 = _sha256(seed_path)
        basis_map = [
            {
                "basis_id": index,
                "element": symbol,
                "input_fractional_position": [
                    float(value) for value in source_fractional_positions[index]
                ],
            }
            for index, symbol in enumerate(source_symbols)
        ]
        manifest = {
            "schema_version": "wulffpack-single-crystal-prototype-v1",
            "status": PROTOTYPE_STATUS,
            "registration_status": REGISTRATION_STATUS,
            "scientific_approval": False,
            "provider": "wulffpack.SingleCrystal",
            "package_versions": versions,
            "license": "MPL-2.0",
            "input": {
                "primitive_file": primitive_path.name,
                "primitive_sha256": primitive_sha256,
                "primitive_atom_count": len(primitive_for_build),
                "primitive_cell_angstrom": primitive_for_build.cell.array.tolist(),
                "primitive_pbc": primitive_for_build.pbc.tolist(),
                "basis_identity_map": basis_map,
            },
            "parameters": {
                "surface_energies": [
                    {"miller_index": list(index), "energy": energy}
                    for index, energy in sorted(energies.items())
                ],
                "target_natoms_approximate": target_natoms,
                "symprec": float(symprec),
                "tol": float(tol),
            },
            "output": {
                "seed_file": seed_path.name,
                "seed_sha256": seed_sha256,
                "actual_natoms": len(readback),
                "actual_species_counts": dict(sorted(generated_counts.items())),
                "actual_basis_identity_counts": {
                    str(key): value for key, value in sorted(identity_counts.items())
                },
                "cell_angstrom": readback.cell.array.tolist(),
                "pbc": readback.pbc.tolist(),
                "coordinates_finite": True,
                "ase_extxyz_readback_verified": True,
            },
            "scope_limits": [
                "natoms is an approximate volume target, not an exact atom-count promise",
                "basis identity currently requires one input basis site per element",
                "output is a geometry candidate only; no topology, energy, relaxation, or approval is implied",
                "surface energies and crystal prototype are caller-supplied scientific inputs",
            ],
        }
        manifest_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        manifest_sha256 = _sha256(manifest_path)

        # Publish atomically only after read-back and provenance checks pass.
        os.replace(stage, target)

    return {
        "status": PROTOTYPE_STATUS,
        "registration_status": REGISTRATION_STATUS,
        "scientific_approval": False,
        "output_dir": str(target),
        "seed_path": str(target / "seed.extxyz"),
        "manifest_path": str(target / "manifest.json"),
        "primitive_sha256": primitive_sha256,
        "seed_sha256": seed_sha256,
        "manifest_sha256": manifest_sha256,
        "target_natoms_approximate": target_natoms,
        "actual_natoms": len(readback),
        "species_counts": dict(sorted(generated_counts.items())),
        "basis_identity_counts": {
            str(key): value for key, value in sorted(identity_counts.items())
        },
        "package_versions": versions,
    }
