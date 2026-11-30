from __future__ import annotations

from collections import Counter
import json

import pytest


def _binary_b2_primitive():
    ase = pytest.importorskip("ase")
    return ase.Atoms(
        symbols=["Cu", "Ni"],
        scaled_positions=[[0.0, 0.0, 0.0], [0.5, 0.5, 0.5]],
        cell=[3.0, 3.0, 3.0],
        pbc=True,
    )


def _provider():
    pytest.importorskip("wulffpack")
    pytest.importorskip("spglib")
    pytest.importorskip("numpy")
    from pipeline_contracts.model_plugins.structure.wulffpack_provider import (
        BASIS_ID_ARRAY,
        PINNED_RUNTIME_VERSIONS,
        REGISTRATION_STATUS,
        build_wulffpack_single_crystal_seed,
    )

    return (
        BASIS_ID_ARRAY,
        PINNED_RUNTIME_VERSIONS,
        REGISTRATION_STATUS,
        build_wulffpack_single_crystal_seed,
    )


def test_real_wulffpack_binary_basis_roundtrip_and_repeatability(tmp_path):
    basis_array, pinned_versions, not_registered, build = _provider()
    import numpy as np
    from ase.io import read

    primitive = _binary_b2_primitive()
    original_positions = primitive.positions.copy()
    original_cell = primitive.cell.array.copy()
    original_symbols = primitive.get_chemical_symbols()
    surface_energies = {(1, 0, 0): 1.0, (1, 1, 0): 1.15}

    first = build(
        primitive, surface_energies, target_natoms=120, output_dir=tmp_path / "first"
    )
    second = build(
        primitive, surface_energies, target_natoms=120, output_dir=tmp_path / "second"
    )

    assert first["status"] == "PROTOTYPE_CANDIDATE_ONLY"
    assert first["registration_status"] == not_registered
    assert first["scientific_approval"] is False
    assert first["package_versions"] == pinned_versions
    assert first["actual_natoms"] > 0
    assert set(first["species_counts"]) == {"Cu", "Ni"}
    assert all(first["species_counts"][symbol] > 0 for symbol in ("Cu", "Ni"))
    assert set(first["basis_identity_counts"]) == {"0", "1"}
    assert all(first["basis_identity_counts"][key] > 0 for key in ("0", "1"))

    output = read(first["seed_path"], format="extxyz")
    manifest = json.loads((tmp_path / "first" / "manifest.json").read_text("utf-8"))
    assert set(output.get_chemical_symbols()) == {"Cu", "Ni"}
    assert not any(output.pbc)
    assert np.allclose(output.cell.array, 0.0, rtol=0.0, atol=1e-12)
    assert np.isfinite(output.positions).all()
    assert basis_array in output.arrays
    identities = output.arrays[basis_array].tolist()
    assert set(identities) == {0, 1}
    assert Counter(identities) == Counter(
        {int(key): value for key, value in first["basis_identity_counts"].items()}
    )

    # The caller's primitive Atoms object must remain unchanged.
    assert primitive.get_chemical_symbols() == original_symbols
    assert np.array_equal(primitive.positions, original_positions)
    assert np.array_equal(primitive.cell.array, original_cell)

    # No RNG is exposed by this public API; identical inputs/runtime must replay.
    assert first["seed_sha256"] == second["seed_sha256"]
    assert first["primitive_sha256"] == second["primitive_sha256"]
    assert first["manifest_sha256"] == second["manifest_sha256"]
    assert manifest["output"]["actual_natoms"] == first["actual_natoms"]
    assert manifest["input"]["basis_identity_map"] == [
        {"basis_id": 0, "element": "Cu", "input_fractional_position": [0.0, 0.0, 0.0]},
        {"basis_id": 1, "element": "Ni", "input_fractional_position": [0.5, 0.5, 0.5]},
    ]


def test_same_element_multiple_basis_sites_fail_closed_before_wulffpack(tmp_path):
    _, _, _, build = _provider()
    ase = pytest.importorskip("ase")
    primitive = ase.Atoms(
        symbols=["Cu", "Cu", "Ni"],
        scaled_positions=[[0, 0, 0], [0.5, 0.5, 0], [0.5, 0.5, 0.5]],
        cell=[3.0, 3.0, 3.0],
        pbc=True,
    )
    target = tmp_path / "must-not-exist"
    with pytest.raises(ValueError, match="one-to-one basis-site identity map"):
        build(
            primitive,
            {(1, 0, 0): 1.0, (1, 1, 0): 1.15},
            target_natoms=120,
            output_dir=target,
        )
    assert not target.exists()


def test_invalid_surface_energy_rejected_before_output(tmp_path):
    _, _, _, build = _provider()
    target = tmp_path / "must-not-exist"
    with pytest.raises(ValueError, match="finite and positive"):
        build(
            _binary_b2_primitive(),
            {(1, 0, 0): float("nan")},
            target_natoms=120,
            output_dir=target,
        )
    assert not target.exists()


def test_nonperiodic_primitive_rejected_before_output(tmp_path):
    _, _, _, build = _provider()
    primitive = _binary_b2_primitive()
    primitive.pbc = False
    target = tmp_path / "must-not-exist"
    with pytest.raises(ValueError, match="periodic in all three axes"):
        build(
            primitive,
            {(1, 0, 0): 1.0, (1, 1, 0): 1.15},
            target_natoms=120,
            output_dir=target,
        )
    assert not target.exists()


def test_provider_is_not_exported_or_registered_by_structure_package():
    _provider()
    import pipeline_contracts.model_plugins.structure as structure_package

    assert not hasattr(structure_package, "build_wulffpack_single_crystal_seed")
    assert "build_wulffpack_single_crystal_seed" not in structure_package.__all__
