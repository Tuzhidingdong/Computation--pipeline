from __future__ import annotations

import re
from types import SimpleNamespace

from pipeline_contracts.input_backends import cp2k as cp2k_backend
from pipeline_contracts.input_backends.cp2k import CP2KCalculationInputBackend


def _method(**overrides):
    method = {
        "xc": "PBE",
        "basis_set": "DZVP-MOLOPT-SR-GTH",
        "pseudopotential": "GTH-PBE",
        "cutoff_ry": 400,
        "rel_cutoff_ry": 50,
        "charge": 0,
        "multiplicity": 1,
        "uks": False,
        "center_coordinates": True,
        "cell_periodicity": "NONE",
        "poisson_periodicity": "NONE",
        "poisson_solver": "MT",
        "basis_file_name": "BASIS_MOLOPT",
        "potential_file_name": "GTH_POTENTIALS",
        "kind_definitions": {
            "H": {
                "element": "H",
                "basis_set": "DZVP-MOLOPT-SR-GTH",
                "potential": "GTH-PBE-q1",
            },
        },
        "scf": {"method": "DIAGONALIZATION", "eps_scf": 1.0e-6, "max_scf": 80},
    }
    method.update(overrides)
    return method


def _stage(operation):
    return {
        "id": "single-point" if operation == "cp2k.energy" else "geometry",
        "operation": operation,
        "tool_version": "2025.2",
        "depends_on": [],
        "outputs": ["cp2k_output"],
        "output_files": {"cp2k_output": "cp2k.out"},
    }


def _plan(method):
    return SimpleNamespace(
        method=method,
        structure={
            "cell": {
                "a": 20.0, "b": 20.0, "c": 20.0,
                "alpha": 90.0, "beta": 90.0, "gamma": 90.0,
            },
        },
    )


class _Builder:
    def __init__(self):
        self.arguments = None

    def build_finite_system(self, **kwargs):
        self.arguments = dict(kwargs)
        lines = [
            "&GLOBAL",
            "  PROJECT generated",
            f"  RUN_TYPE {kwargs['run_type']}",
            "&END GLOBAL",
            "&FORCE_EVAL",
            "  METHOD QS",
            "  &DFT",
            "    BASIS_SET_FILE_NAME BASIS_MOLOPT",
            "    POTENTIAL_FILE_NAME GTH_POTENTIALS",
            "    &XC",
            "      &XC_FUNCTIONAL PBE",
            "      &END XC_FUNCTIONAL",
            "    &END XC",
            "    &SCF",
            "      EPS_SCF 1.0E-6",
            "      &DIAGONALIZATION",
            "      &END DIAGONALIZATION",
            "    &END SCF",
            "    &POISSON",
            "      PERIODIC NONE",
            "      PSOLVER MT",
            "    &END POISSON",
            "  &END DFT",
            "  &SUBSYS",
            "    &CELL",
            "      ABC 20 20 20",
            "      PERIODIC NONE",
            "    &END CELL",
        ]
        if kwargs["center_coordinates"]:
            lines.extend([
                "    &TOPOLOGY",
                "      &CENTER_COORDINATES T",
                "      &END CENTER_COORDINATES",
                "    &END TOPOLOGY",
            ])
        lines.append("    &COORD")
        for kind, x, y, z in kwargs["atoms"]:
            lines.append(f"      {kind} {x:.6f} {y:.6f} {z:.6f}")
        lines.extend([
            "    &END COORD",
            "    &KIND H",
            "      BASIS_SET DZVP-MOLOPT-SR-GTH",
            "      POTENTIAL GTH-PBE-q1",
            "    &END KIND",
            "  &END SUBSYS",
            "&END FORCE_EVAL",
        ])
        if kwargs["run_type"] == "GEO_OPT":
            lines.extend([
                "&MOTION",
                "  &GEO_OPT",
                "  &END GEO_OPT",
                "&END MOTION",
            ])
        return "\n".join(lines) + "\n"


def _generate(monkeypatch, operation, method):
    monkeypatch.setattr(
        cp2k_backend,
        "refine_cp2k_generated_input",
        lambda draft, **kwargs: {
            "draft": draft,
            "status": "PASS",
            "cp2k_advisor_receipt": {"status": "PASS"},
            "resources": kwargs.get("resources", {}),
        },
    )
    builder = _Builder()
    plan = _plan(method)
    atoms = [("H", 9.63, 10.0, 10.0), ("H", 10.37, 10.0, 10.0)]
    draft = CP2KCalculationInputBackend().generate_input(
        plan,
        _stage(operation),
        context={"cp2k_builder": builder, "atoms": atoms},
    )
    return str(draft), builder


def test_d3bj_is_translated_to_a_complete_idempotent_vdw_block(monkeypatch):
    method = _method(dispersion={"model": "D3(BJ)"})
    draft, builder = _generate(monkeypatch, "cp2k.energy", method)

    assert builder.arguments["dispersion_model"] == "D3(BJ)"
    assert builder.arguments["dispersion_reference_functional"] == "PBE"
    assert builder.arguments["dispersion_parameter_file"] == "dftd3.dat"
    assert len(re.findall(r"(?m)^\s*&VDW_POTENTIAL\b", draft)) == 1
    assert "&VDW_POTENTIAL\n" in draft
    assert "POTENTIAL_TYPE PAIR_POTENTIAL" in draft
    assert "TYPE DFTD3(BJ)" in draft
    assert "REFERENCE_FUNCTIONAL PBE" in draft
    assert "PARAMETER_FILE_NAME dftd3.dat" in draft
    assert "R_CUTOFF 15" in draft
    config = cp2k_backend._cp2k_dispersion_configuration(method)
    assert cp2k_backend._inject_cp2k_d3bj(draft, config) == draft


def test_energy_builder_disables_centering_and_preserves_absolute_coordinates(monkeypatch):
    draft, builder = _generate(monkeypatch, "cp2k.energy", _method())

    assert builder.arguments["center_coordinates"] is False
    assert "CENTER_COORDINATES" not in draft
    assert re.search(r"(?m)^\s*H\s+9\.630000\s+10\.000000\s+10\.000000$", draft)
    assert re.search(r"(?m)^\s*H\s+10\.370000\s+10\.000000\s+10\.000000$", draft)


def test_geo_opt_keeps_existing_coordinate_centering_behavior(monkeypatch):
    draft, builder = _generate(monkeypatch, "cp2k.geo_opt", _method())

    assert builder.arguments["center_coordinates"] is True
    assert "&CENTER_COORDINATES" in draft
