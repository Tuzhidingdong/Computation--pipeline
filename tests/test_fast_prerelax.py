from __future__ import annotations

import builtins
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import pipeline_contracts.model_plugins.structure.fast_prerelax as plugin
from pipeline_contracts.model_plugins.structure.fast_prerelax import FastPrerelaxError

STRUCTURE = {
    "schema_version": "1.0.0",
    "species": ["Cu", "O", "H"],
    "positions_angstrom": [[0.0, 0.0, 0.0], [1.85, 0.0, 0.0], [2.65, 0.0, 0.0]],
    "cell_angstrom": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]],
    "periodic_boundary_conditions": [False, False, False],
    "arrays": {"role": ["core", "ligand", "ligand"]},
    "bonds": [[0, 1], [1, 2]],
}


def _write_gradient(path: Path, scale: float, energy_hartree: float) -> None:
    path.write_text("\n".join([
        "$grad",
        f"cycle = 1 SCF energy = {energy_hartree:.8f}   |dE/dxyz| = {scale:.6f}",
        "0.0 0.0 0.0",
        "1.0 0.0 0.0",
        "2.0 0.0 0.0",
        f"{scale} 0.0 0.0",
        f"0.0 {scale} 0.0",
        f"0.0 0.0 {scale}",
        "$end", "",
    ]), encoding="utf-8")


def test_xtb_gfn2_charge_uhf_alpb_fixed_core_and_audit(monkeypatch):
    monkeypatch.setattr(plugin.shutil, "which", lambda _: "/mock/bin/xtb")
    calls = []

    def fake_run(command, *, cwd, capture_output, text, check):
        work = Path(cwd)
        calls.append((list(command), (work / "xtb.inp").read_text() if (work / "xtb.inp").exists() else ""))
        if "--grad" in command:
            count = sum("--grad" in row[0] for row in calls)
            _write_gradient(work / "gradient", 0.01 if count == 1 else 0.001, -10.0 - count)
            # xTB --grad's energy is taken from the Turbomole $grad header, not
            # from a guessed stdout "TOTAL ENERGY" line.
            return SimpleNamespace(returncode=0, stdout="xTB gradient completed", stderr="")
        (work / "xtbopt.xyz").write_text(
            "3\noptimized\nCu 0.0 0.0 0.0\nO 1.90 0.0 0.0\nH 2.70 0.0 0.0\n",
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="GEOMETRY OPTIMIZATION CONVERGED", stderr="")

    monkeypatch.setattr(plugin.subprocess, "run", fake_run)
    result = plugin.fast_prerelax_geometry(STRUCTURE, {
        "backend": "xtb", "method": "GFN2-xTB", "charge": 1, "uhf": 2,
        "alpb_solvent": "water", "fixed_core_atom_indices": [0], "max_steps": 80,
        "topology": {"bonds": [[0, 1], [1, 2]]},
    })
    assert result["status"] == "COMPLETED"
    assert result["backend"] == "xtb"
    assert result["structure"]["species"] == STRUCTURE["species"]
    assert result["structure"]["arrays"] == STRUCTURE["arrays"]
    assert result["metrics"]["energy_change_ev"] < 0
    assert result["metrics"]["fmax_after_ev_per_angstrom"] < result["metrics"]["fmax_before_ev_per_angstrom"]
    assert result["metrics"]["rmsd_angstrom"] > 0
    assert result["topology_summary"]["status"] == "PASS"
    assert result["fixed_atom_indices"] == [0]
    command, control = next((cmd, cfg) for cmd, cfg in calls if "--opt" in cmd)
    for option, value in (("--gfn", "2"), ("--chrg", "1"), ("--uhf", "2"), ("--alpb", "water")):
        assert command[command.index(option) + 1] == value
    assert "--input" in command and "xtb.inp" in command
    assert "atoms: 1" in control


def test_xtb_accepts_all_three_method_names():
    assert plugin._xtb_options({"method": "GFN2-xTB", "charge": 0})[:2] == ["--gfn", "2"]
    assert plugin._xtb_options({"method": "GFN1-xTB", "charge": 0})[:2] == ["--gfn", "1"]
    assert plugin._xtb_options({"method": "GFN-FF", "charge": -1})[:1] == ["--gfnff"]
    with pytest.raises(FastPrerelaxError):
        plugin._xtb_options({"method": "GFN0"})
    assert plugin._xtb_opt_level({"opt_level": "verytight"}) == "verytight"
    assert plugin._xtb_opt_level({"opt_level": "vtight"}) == "verytight"


def test_xtb_gradient_parser_reads_turbomole_header_and_gradient_rows(tmp_path):
    gradient = tmp_path / "gradient"
    _write_gradient(gradient, 0.02, -15.25)
    energy_ev, gradients = plugin._gradient_section(gradient, 3)
    assert energy_ev == pytest.approx(-15.25 * plugin.EV_PER_HARTREE)
    assert gradients.shape == (3, 3)
    assert plugin._gradient_fmax(gradient, 3, [0]) == pytest.approx(
        0.02 * plugin.EV_PER_HARTREE * plugin.BOHR_PER_ANGSTROM
    )


def test_xtb_gradient_parser_accepts_non_scf_energy_header(tmp_path):
    gradient = tmp_path / "gradient"
    _write_gradient(gradient, 0.01, -7.5)
    gradient.write_text(
        gradient.read_text(encoding="utf-8").replace("SCF energy", "energy"),
        encoding="utf-8",
    )
    energy_ev, _ = plugin._gradient_section(gradient, 3)
    assert energy_ev == pytest.approx(-7.5 * plugin.EV_PER_HARTREE)


def test_xtb_missing_cli_returns_blocked_without_fallback(monkeypatch):
    monkeypatch.setattr(plugin.shutil, "which", lambda _: None)
    result = plugin.fast_prerelax_geometry(STRUCTURE, {"backend": "xtb"})
    assert result["status"] == "BLOCKED"
    assert result["blockers"][0]["code"] == "MISSING_XTB_EXECUTABLE"


def test_xtb_backend_rejects_periodic_slabs(monkeypatch):
    monkeypatch.setattr(plugin.shutil, "which", lambda _: "/mock/bin/xtb")
    slab = {**STRUCTURE, "periodic_boundary_conditions": [True, True, False]}
    result = plugin.fast_prerelax_geometry(slab, {"backend": "xtb"})
    assert result["status"] == "BLOCKED"
    assert result["blockers"][0]["code"] == "XTB_PERIODIC_GEOMETRY_UNSUPPORTED"


def test_xtb_cli_failure_returns_blocked(monkeypatch):
    monkeypatch.setattr(plugin.shutil, "which", lambda _: "/mock/bin/xtb")
    monkeypatch.setattr(plugin.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=2, stdout="", stderr="mock xTB failure"))
    result = plugin.fast_prerelax_geometry(STRUCTURE, {"backend": "xtb"})
    assert result["status"] == "BLOCKED"
    assert result["blockers"][0]["code"] == "XTB_INITIAL_GRADIENT_FAILED"


def _install_fake_mace(monkeypatch):
    state = {"optimized": False, "fixed": [], "calculator_kwargs": None, "optimizer": None, "move_fixed": False}

    class FakeAtoms:
        def __init__(self, symbols, positions, cell, pbc):
            self.symbols = list(symbols)
            self.positions = np.asarray(positions, dtype=float).copy()
            self.cell, self.pbc, self.constraint, self.calc = cell, pbc, None, None

        def set_constraint(self, constraint):
            self.constraint = constraint
            state["fixed"] = list(constraint.indices)

        def get_potential_energy(self):
            return -12.0 if state["optimized"] else -10.0

        def get_forces(self):
            values = np.full((len(self.symbols), 3), 0.1 if not state["optimized"] else 0.005)
            if self.constraint is not None:
                values[self.constraint.indices] = 0.0
            return values

        def get_positions(self):
            return self.positions.copy()

    class FakeFixAtoms:
        def __init__(self, indices):
            self.indices = list(indices)

    class FakeOptimizer:
        def __init__(self, atoms, logfile=None):
            self.atoms = atoms

        def run(self, fmax, steps):
            state["optimizer"] = (fmax, steps)
            movable = [i for i in range(len(self.atoms.symbols)) if i not in state["fixed"]]
            target = state["fixed"][0] if state["move_fixed"] else movable[0]
            self.atoms.positions[target, 0] += 0.05
            state["optimized"] = True
            return True

    def fake_mace_mp(**kwargs):
        state["calculator_kwargs"] = dict(kwargs)
        return object()

    modules = {
        "ase": types.ModuleType("ase"),
        "ase.constraints": types.ModuleType("ase.constraints"),
        "ase.optimize": types.ModuleType("ase.optimize"),
        "mace": types.ModuleType("mace"),
        "mace.calculators": types.ModuleType("mace.calculators"),
    }
    modules["ase"].Atoms = FakeAtoms
    modules["ase.constraints"].FixAtoms = FakeFixAtoms
    modules["ase.optimize"].LBFGS = FakeOptimizer
    modules["ase.optimize"].BFGS = FakeOptimizer
    modules["mace.calculators"].mace_mp = fake_mace_mp
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    return state


def test_mace_lbfgs_freezes_slab_atoms_and_records_metrics(monkeypatch):
    state = _install_fake_mace(monkeypatch)
    slab = {
        **STRUCTURE, "species": ["Cu", "Cu", "O"],
        "positions_angstrom": [[0, 0, 0], [2.5, 0, 0], [2.5, 0, 1.8]],
        "cell_angstrom": [[5, 0, 0], [0, 5, 0], [0, 0, 15]],
        "periodic_boundary_conditions": [True, True, False],
    }
    result = plugin.fast_prerelax_geometry(slab, {
        "backend": "mace", "model": "medium", "optimizer": "LBFGS",
        "fixed_atom_indices": [0, 1], "fmax": 0.04, "max_steps": 40,
        "topology": {"bonds": [[1, 2]]},
    })
    assert result["status"] == "COMPLETED"
    assert result["fixed_atom_indices"] == [0, 1]
    assert state["fixed"] == [0, 1]
    assert state["optimizer"] == (0.04, 40)
    assert state["calculator_kwargs"]["model"] == "medium"
    assert result["metrics"]["energy_change_ev"] == pytest.approx(-2.0)
    assert result["metrics"]["fmax_after_ev_per_angstrom"] < result["metrics"]["fmax_before_ev_per_angstrom"]
    assert result["structure"]["periodic_boundary_conditions"] == [True, True, False]


def test_mace_supports_bfgs_and_uses_upstream_default_model_when_unpinned(monkeypatch):
    state = _install_fake_mace(monkeypatch)
    assert plugin.fast_prerelax_geometry(STRUCTURE, {"backend": "mace", "optimizer": "BFGS"})["status"] == "COMPLETED"
    assert "model" not in state["calculator_kwargs"]
    with pytest.raises(FastPrerelaxError):
        plugin.fast_prerelax_geometry(STRUCTURE, {"backend": "mace", "optimizer": "FIRE"})


def test_mace_fixed_atom_violation_is_blocked(monkeypatch):
    state = _install_fake_mace(monkeypatch)
    state["move_fixed"] = True
    result = plugin.fast_prerelax_geometry(STRUCTURE, {"backend": "mace", "fixed_atom_indices": [0]})
    assert result["status"] == "BLOCKED"
    assert result["blockers"][0]["code"] == "FIXED_ATOM_CONSTRAINT_VIOLATION"


def test_mace_missing_dependency_is_blocked(monkeypatch):
    original_import = builtins.__import__

    def missing_mace(name, *args, **kwargs):
        if name == "mace.calculators":
            raise ImportError("MACE missing")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", missing_mace)
    result = plugin.fast_prerelax_geometry(STRUCTURE, {"backend": "mace"})
    assert result["status"] == "BLOCKED"
    assert result["blockers"][0]["code"] == "MISSING_MACE_OR_ASE"


def test_topology_summary_detects_bond_breaking():
    before = plugin._mapping(STRUCTURE)
    after = plugin._mapping(STRUCTURE)
    after["positions_angstrom"][1] = [8.0, 0.0, 0.0]
    result = plugin._topology(before, after, {"topology": {"bonds": [[0, 1], [1, 2]]}})
    assert result["method"] == "explicit_input_bonds_vs_post_relaxation_geometry"
    assert result["status"] == "CHANGED"
    assert result["broken_bonds"]


def test_periodic_topology_uses_general_minimum_image_for_skewed_partial_pbc_cell():
    pytest.importorskip("ase.geometry")
    slab = {
        "species": ["Cu", "Cu"],
        "positions_angstrom": [[0.0, 0.0, 0.0], [9.31, 0.98, 0.0]],
        "cell_angstrom": [[10.0, 0.0, 0.0], [9.2, 2.0, 0.0], [0.0, 0.0, 0.0]],
        "periodic_boundary_conditions": [True, True, False],
    }
    # The nearest periodic image is delta - b = (0.11, -1.02, 0).
    # Independent fractional-coordinate rounding misses this image in a
    # highly skewed cell and would incorrectly report no Cu-Cu neighbour.
    assert plugin._pairs(
        slab["species"], slab["positions_angstrom"], slab["cell_angstrom"],
        slab["periodic_boundary_conditions"],
    ) == {(0, 1)}


def test_invalid_fixed_indices_and_backend_are_rejected():
    with pytest.raises(FastPrerelaxError):
        plugin.fast_prerelax_geometry(STRUCTURE, {"backend": "xtb", "fixed_core_atom_indices": [3]})
    with pytest.raises(FastPrerelaxError):
        plugin.fast_prerelax_geometry(STRUCTURE, {"backend": "unknown"})


def test_structure_registry_discovers_capability_and_existing_engines():
    from pipeline_contracts.model_plugins.structure import structure_plugin_registry as registry_module
    registry = registry_module.StructurePluginRegistry()
    capability = registry.resolve_capability("structure.fast_prerelax_geometry", platform="linux")
    assert capability["entrypoint"].endswith(":fast_prerelax_geometry")
    assert registry.supports_operation("fast_prerelax_geometry")
    query = registry.query_geometry_builders(
        "PERIODIC_SLAB", parameters={"backend": "mace"}, platform="linux")
    assert [row["capability_id"] for row in query["selected"]] == ["structure.fast_prerelax_geometry"]
    from pipeline_contracts.calculation_input import list_calculation_input_backends
    ids = {item.backend_id for item in list_calculation_input_backends()}
    assert {"cp2k", "orca", "lammps"} <= ids


def test_operation_descriptor_is_versioned():
    from pipeline_contracts.model_plugins.structure.operation_policy import load_operation_descriptor
    descriptor = load_operation_descriptor("fast_prerelax_geometry", "1.0.0")
    assert descriptor["capability_id"] == "structure.fast_prerelax_geometry"
    assert descriptor["descriptor_version"] == "1.0.0"
