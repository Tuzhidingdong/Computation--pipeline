from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from ase import Atoms
from ase.io import read, write

from pipeline_contracts.model_plugins.structure.packmol_mixture import (
    DEFAULT_RANDOM_SEED,
    DEFAULT_TOLERANCE_ANGSTROM,
    _AMU_ANGSTROM3_PER_G_CM3,
    build_packed_mixture,
)
from pipeline_contracts.model_plugins.structure.operation_policy import (
    load_operation_descriptor,
)
from pipeline_contracts.model_plugins.structure.structure_plugin_registry import (
    StructurePluginRegistry,
)


CAPABILITY_ID = "structure.packmol.multicomponent_mixture"
ENTRYPOINT = (
    "pipeline_contracts.model_plugins.structure.packmol_mixture:build_packed_mixture"
)


class MockPackmolRunner:
    """Controlled Packmol stand-in that writes only explicitly supplied test coordinates."""

    def __init__(self, symbols: list[str], positions: list[list[float]]) -> None:
        self.symbols = symbols
        self.positions = positions
        self.calls: list[dict] = []

    def __call__(self, command, **kwargs):
        cwd = Path(kwargs["cwd"])
        input_path = Path(command[-1])
        script = input_path.read_text(encoding="utf-8")
        self.calls.append({"command": list(command), "script": script, **kwargs})
        output = cwd / "packed.xyz"
        atoms = Atoms(symbols=self.symbols, positions=self.positions)
        write(str(output), atoms, format="xyz")
        return SimpleNamespace(returncode=0, stdout="mock Packmol completed", stderr="")


class InvalidAtomCountRunner:
    def __call__(self, command, **kwargs):
        output = Path(kwargs["cwd"]) / "packed.xyz"
        write(str(output), Atoms("Ar", positions=[[1.0, 1.0, 1.0]]), format="xyz")
        return SimpleNamespace(returncode=0, stdout="mock completed", stderr="")


def test_multicomponent_packmol_input_seed_tolerance_and_outputs_are_reproducible(tmp_path):
    argon = Atoms("Ar", positions=[[0.0, 0.0, 0.0]])
    neon = Atoms("Ne", positions=[[0.0, 0.0, 0.0]])
    recipe = {
        "components": [
            {"id": "argon", "structure": argon, "molecule_count": 2},
            {"id": "neon", "structure": neon, "molecule_count": 1},
        ],
        "box_lengths_angstrom": [10.0, 10.0, 10.0],
        "pbc": [False, False, False],
    }
    runner_a = MockPackmolRunner(
        ["Ar", "Ar", "Ne"],
        [[1.0, 1.0, 1.0], [4.0, 1.0, 1.0], [7.0, 1.0, 1.0]],
    )
    runner_b = MockPackmolRunner(
        ["Ar", "Ar", "Ne"],
        [[1.0, 1.0, 1.0], [4.0, 1.0, 1.0], [7.0, 1.0, 1.0]],
    )

    first = build_packed_mixture(
        recipe, tmp_path / "first", packmol_executable="packmol", runner=runner_a
    )
    second = build_packed_mixture(
        recipe, tmp_path / "second", packmol_executable="packmol", runner=runner_b
    )

    assert first["status"] == "VALIDATED_INITIAL_STRUCTURE"
    assert first["validation"]["status"] == "PASS"
    assert first["validation"]["atom_count"] == 3
    assert first["validation"]["molecule_counts"] == {"argon": 2, "neon": 1}
    assert first["packmol"]["random_seed"] == DEFAULT_RANDOM_SEED
    assert first["packmol"]["tolerance_angstrom"] == DEFAULT_TOLERANCE_ANGSTROM
    assert "tolerance 2" in runner_a.calls[0]["script"]
    assert f"seed {DEFAULT_RANDOM_SEED}" in runner_a.calls[0]["script"]
    assert "number 2" in runner_a.calls[0]["script"]
    assert "number 1" in runner_a.calls[0]["script"]
    assert runner_a.calls[0]["script"] == runner_b.calls[0]["script"]

    extxyz = read(str(tmp_path / "first" / "mixture.extxyz"), index=0)
    assert extxyz.get_chemical_symbols() == ["Ar", "Ar", "Ne"]
    np.testing.assert_allclose(extxyz.cell.lengths(), [10.0, 10.0, 10.0])
    assert extxyz.pbc.tolist() == [False, False, False]
    assert extxyz.arrays["molecule_id"].tolist() == [0, 1, 2]

    metadata = json.loads(
        (tmp_path / "first" / "cell_metadata.json").read_text(encoding="utf-8")
    )
    assert metadata["cell_angstrom"] == [
        [10.0, 0.0, 0.0],
        [0.0, 10.0, 0.0],
        [0.0, 0.0, 10.0],
    ]
    assert metadata["lammps"]["boundary"] == "f f f"
    assert metadata["cp2k"]["periodic"] == "NONE"
    assert first["engine_handoff"]["supported_engines"] == ["cp2k", "lammps"]


def test_density_uses_total_explicit_molecular_mass_to_compute_cubic_box(tmp_path):
    argon = Atoms("Ar", positions=[[0.0, 0.0, 0.0]])
    density = 1.25
    runner = MockPackmolRunner(["Ar"], [[2.0, 2.0, 2.0]])
    result = build_packed_mixture(
        {
            "components": [
                {"id": "argon", "structure": argon, "molecule_count": 1}
            ],
            "target_density_g_cm3": density,
        },
        tmp_path / "density",
        packmol_executable="packmol",
        runner=runner,
    )

    assert result["status"] == "VALIDATED_INITIAL_STRUCTURE"
    mass_amu = float(argon.get_masses().sum())
    expected_volume = mass_amu * _AMU_ANGSTROM3_PER_G_CM3 / density
    expected_length = expected_volume ** (1.0 / 3.0)
    assert result["box"]["volume_angstrom3"] == pytest.approx(expected_volume)
    assert result["box"]["lengths_angstrom"] == pytest.approx(
        [expected_length, expected_length, expected_length]
    )
    assert result["box"]["actual_mass_density_g_cm3"] == pytest.approx(density)
    assert result["validation"]["pbc"] == [True, True, True]
    assert "pbc " in runner.calls[0]["script"]


def test_fixed_slab_keeps_coordinates_and_fills_only_above_surface(tmp_path):
    slab = Atoms("Ar", positions=[[5.0, 5.0, 2.0]])
    solvent = Atoms("Ne", positions=[[0.0, 0.0, 0.0]])
    runner = MockPackmolRunner(
        ["Ar", "Ne"], [[5.0, 5.0, 2.0], [5.0, 5.0, 8.0]]
    )
    result = build_packed_mixture(
        {
            "components": [
                {"id": "solvent", "structure": solvent, "molecule_count": 1}
            ],
            "box_lengths_angstrom": [10.0, 10.0, 12.0],
            "pbc": [True, True, False],
            "slab_or_solute_fixed": {"kind": "slab", "structure": slab},
        },
        tmp_path / "slab",
        packmol_executable="packmol",
        runner=runner,
    )

    assert result["status"] == "VALIDATED_INITIAL_STRUCTURE"
    assert result["validation"]["fixed_structure_unchanged"] is True
    assert result["validation"]["pbc"] == [True, True, False]
    script = runner.calls[0]["script"]
    assert "fixed 0.0 0.0 0.0 0.0 0.0 0.0" in script
    # Packmol cannot model XY-only PBC directly. Keep one tolerance-width
    # guard band at both periodic faces so opposite-side images cannot overlap.
    assert "inside box 2 2 4 8 8 12" in script
    metadata = json.loads(
        (tmp_path / "slab" / "cell_metadata.json").read_text(encoding="utf-8")
    )
    assert metadata["lammps"]["boundary"] == "p p f"
    assert metadata["cp2k"]["periodic"] == "XY"


def test_packmol_missing_is_blocked_without_creating_coordinates(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "pipeline_contracts.model_plugins.structure.packmol_mixture.shutil.which",
        lambda _name: None,
    )
    output = tmp_path / "blocked-output"
    result = build_packed_mixture(
        {
            "components": [
                {"id": "argon", "structure": Atoms("Ar"), "molecule_count": 1}
            ],
            "box_lengths_angstrom": [10.0, 10.0, 10.0],
        },
        output,
    )

    assert result["status"] == "BLOCKED"
    assert result["coordinate_artifacts_created"] is False
    assert result["install_guidance"]
    assert not output.exists()


def test_invalid_packmol_readback_is_rejected_and_not_exported(tmp_path):
    result = build_packed_mixture(
        {
            "components": [
                {"id": "argon", "structure": Atoms("Ar"), "molecule_count": 2}
            ],
            "box_lengths_angstrom": [10.0, 10.0, 10.0],
            "pbc": [False, False, False],
        },
        tmp_path / "invalid-output",
        packmol_executable="packmol",
        runner=InvalidAtomCountRunner(),
    )
    assert result["status"] == "PACKING_FAILED"
    assert result["validation"]["status"] == "FAIL"
    assert "atom count" in result["validation"]["error"]
    assert not (tmp_path / "invalid-output" / "mixture.extxyz").exists()


def test_default_structure_registry_discovers_packmol_capability_and_operation():
    registry = StructurePluginRegistry()
    parameters = {
        "components": [
            {
                "id": "argon",
                "structure": {"path": "argon.xyz", "sha256": "a" * 64},
                "molecule_count": 1,
            }
        ],
        "box_lengths_angstrom": [10.0, 10.0, 10.0],
    }
    capability = registry.resolve_capability(
        CAPABILITY_ID, parameters=parameters, platform="linux"
    )
    assert capability["entrypoint"] == ENTRYPOINT
    assert registry.supports_operation(
        "build_packed_mixture",
        capability_ref={
            "operation_id": "build_packed_mixture",
            "capability_id": CAPABILITY_ID,
            "capability_version": "1.0.0",
        },
    )

    descriptor = load_operation_descriptor("build_packed_mixture", "1.0.0")
    assert descriptor["capability_id"] == CAPABILITY_ID
    assert descriptor["output_contract"][0]["validator_status"] == "NOT_REGISTERED"
    assert "CP2K" in descriptor["reason"]
    assert "LAMMPS" in descriptor["reason"]


def test_packmol_native_tolerance_field_is_honoured_and_alias_conflicts_fail(tmp_path):
    runner = MockPackmolRunner(["Ar"], [[1.0, 1.0, 1.0]])
    result = build_packed_mixture(
        {
            "components": [
                {"id": "argon", "structure": Atoms("Ar"), "molecule_count": 1}
            ],
            "box_lengths_angstrom": [8.0, 8.0, 8.0],
            "tolerance": 2.4,
        },
        tmp_path / "native-tolerance",
        packmol_executable="packmol",
        runner=runner,
    )
    assert result["status"] == "VALIDATED_INITIAL_STRUCTURE"
    assert result["packmol"]["tolerance_angstrom"] == pytest.approx(2.4)
    assert "tolerance 2.4" in runner.calls[0]["script"]

    conflict = build_packed_mixture(
        {
            "components": [
                {"id": "argon", "structure": Atoms("Ar"), "molecule_count": 1}
            ],
            "box_lengths_angstrom": [8.0, 8.0, 8.0],
            "tolerance": 2.2,
            "tolerance_angstrom": 2.4,
        },
        tmp_path / "conflicting-tolerance",
        packmol_executable="packmol",
        runner=runner,
    )
    assert conflict["status"] == "NEEDS_DECISION"
    assert any("different values" in row for row in conflict["decision_required"])


def test_partial_pbc_face_margin_is_enforced_during_output_readback(tmp_path):
    runner = MockPackmolRunner(["Ar"], [[1.0, 5.0, 5.0]])
    result = build_packed_mixture(
        {
            "components": [
                {"id": "argon", "structure": Atoms("Ar"), "molecule_count": 1}
            ],
            "box_lengths_angstrom": [10.0, 10.0, 10.0],
            "pbc": [True, True, False],
        },
        tmp_path / "partial-pbc",
        packmol_executable="packmol",
        runner=runner,
    )

    assert "inside box 2 2 0 8 8 10" in runner.calls[0]["script"]
    assert result["status"] == "PACKING_FAILED"
    assert result["validation"]["status"] == "FAIL"
    assert "declared fill region" in result["validation"]["error"]
    assert not (tmp_path / "partial-pbc" / "mixture.extxyz").exists()


def test_fixed_solute_in_full_periodic_cell_reserves_images_at_periodic_faces(tmp_path):
    solute = Atoms("Ar", positions=[[5.0, 5.0, 5.0]])
    solvent = Atoms("Ne", positions=[[0.0, 0.0, 0.0]])
    runner = MockPackmolRunner(["Ar", "Ne"], [[5.0, 5.0, 5.0], [2.5, 5.0, 5.0]])
    result = build_packed_mixture(
        {
            "components": [
                {"id": "solvent", "structure": solvent, "molecule_count": 1}
            ],
            "box_lengths_angstrom": [10.0, 10.0, 10.0],
            "pbc": [True, True, True],
            "slab_or_solute_fixed": {"kind": "solute", "structure": solute},
        },
        tmp_path / "periodic-fixed-solute",
        packmol_executable="packmol",
        runner=runner,
    )

    assert result["status"] == "VALIDATED_INITIAL_STRUCTURE"
    script = runner.calls[0]["script"]
    assert "pbc 10 10 10" in script
    assert "inside box 2 2 2 8 8 8" in script


def test_fixed_structure_near_periodic_face_is_rejected_before_packmol(tmp_path):
    fixed = Atoms("Ar", positions=[[0.5, 5.0, 5.0]])
    solvent = Atoms("Ne", positions=[[0.0, 0.0, 0.0]])
    runner = MockPackmolRunner(["Ar", "Ne"], [[0.5, 5.0, 5.0], [5.0, 5.0, 5.0]])
    result = build_packed_mixture(
        {
            "components": [
                {"id": "solvent", "structure": solvent, "molecule_count": 1}
            ],
            "box_lengths_angstrom": [10.0, 10.0, 10.0],
            "pbc": [True, True, True],
            "slab_or_solute_fixed": {"kind": "solute", "structure": fixed},
        },
        tmp_path / "fixed-periodic-face",
        packmol_executable="packmol",
        runner=runner,
    )
    assert result["status"] == "NEEDS_DECISION"
    assert any("periodic x faces" in issue for issue in result["decision_required"])
    assert not runner.calls
    assert not (tmp_path / "fixed-periodic-face").exists()


def test_output_dir_existing_file_returns_decision_instead_of_raising(tmp_path):
    output_file = tmp_path / "not-a-directory"
    output_file.write_text("preserve me", encoding="utf-8")
    result = build_packed_mixture(
        {
            "components": [
                {"id": "argon", "structure": Atoms("Ar"), "molecule_count": 1}
            ],
            "box_lengths_angstrom": [10.0, 10.0, 10.0],
        },
        output_file,
        packmol_executable="packmol",
        runner=MockPackmolRunner(["Ar"], [[5.0, 5.0, 5.0]]),
    )
    assert result["status"] == "NEEDS_DECISION"
    assert "directory that is empty" in result["decision_required"][0]
    assert output_file.read_text(encoding="utf-8") == "preserve me"
