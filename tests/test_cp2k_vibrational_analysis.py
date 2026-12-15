from __future__ import annotations

from types import SimpleNamespace

import pytest

from pipeline_contracts.calculation_input import CalculationInputError
from pipeline_contracts.input_backends.cp2k import (
    CP2KCalculationInputBackend,
    _parse_cp2k_text,
    add_cp2k_vibrational_analysis_section,
    cp2k_vibrational_analysis_settings,
)


def _vibrational_plan(*, settings=None):
    stage = {
        "id": "frequencies",
        "operation": "cp2k.vibrational_analysis",
        "depends_on": [],
        "tool_version": "2025.1",
        "outputs": ["cp2k_output", "vibrational_analysis"],
        "output_files": {
            "cp2k_output": "cp2k.out",
            "vibrational_analysis": "vibrations.vibLog",
        },
        "vibrational_analysis": settings or {
            "dx_angstrom": 0.01,
            "thermochemistry": {
                "temperature_k": 298.15,
                "pressure_pa": 101325.0,
            },
        },
    }
    return SimpleNamespace(
        method={"xc": "PBE"},
        calculations=[stage],
        execution={"backend": "ucas", "resources": {"profile": "cpu"}},
        structure={"path": "approved-structure.extxyz"},
        sha256="frozen-plan-sha256",
    ), stage


def _base_deck(run_type="ENERGY"):
    return (
        "&GLOBAL\n"
        "  PROJECT vibrational-test\n"
        f"  RUN_TYPE {run_type}\n"
        "&END GLOBAL\n"
        "&FORCE_EVAL\n"
        "  &DFT\n"
        "  &END DFT\n"
        "  &SUBSYS\n"
        "    &CELL\n"
        "      ABC 20 20 20\n"
        "      PERIODIC NONE\n"
        "    &END CELL\n"
        "    &TOPOLOGY\n"
        "      &CENTER_COORDINATES T\n"
        "      &END CENTER_COORDINATES\n"
        "    &END TOPOLOGY\n"
        "    &COORD\n"
        "    &END COORD\n"
        "  &END SUBSYS\n"
        "&END FORCE_EVAL\n"
    )


def test_vibrational_analysis_is_a_declared_cp2k_operation_and_compiles_vib_task():
    backend = CP2KCalculationInputBackend()
    plan, stage = _vibrational_plan()

    assert "cp2k.vibrational_analysis" in backend.capability.operations
    assert backend._stage_run_type(stage) == "VIBRATIONAL_ANALYSIS"

    task = backend.compile_initial_tasks(plan)[0]
    assert task["operation"] == "cp2k.vibrational_analysis"
    assert task["task_id"].startswith("vib-")
    assert task["expected_outputs"] == ["cp2k_output", "vibrational_analysis"]


def test_backend_uses_pinned_builder_energy_baseline_then_promotes_vibrational_run_type(monkeypatch):
    from pipeline_contracts.input_backends import cp2k as cp2k_backend_module

    backend = CP2KCalculationInputBackend()
    plan, stage = _vibrational_plan()
    plan.method = {
        "xc": "PBE",
        "cutoff_ry": 500,
        "rel_cutoff_ry": 60,
        "cell_periodicity": "NONE",
        "poisson_periodicity": "NONE",
        "poisson_solver": "MT",
        "center_coordinates": True,
        "basis_file_name": "BASIS_MOLOPT",
        "potential_file_name": "GTH_POTENTIALS",
        "kind_definitions": {
            "H": {
                "element": "H",
                "basis_set": "DZVP-MOLOPT-SR-GTH",
                "potential": "GTH-PBE",
            },
        },
        "charge": 0,
        "multiplicity": 1,
        "uks": False,
        "scf": {"method": "OT", "eps_scf": 1.0e-6, "max_scf": 100},
    }
    plan.structure = {
        "cell": {
            "a": 20.0, "b": 20.0, "c": 20.0,
            "alpha": 90.0, "beta": 90.0, "gamma": 90.0,
        },
    }

    class _PinnedBuilder:
        def __init__(self):
            self.arguments = None

        def build_finite_system(self, **kwargs):
            run_type = str(kwargs["run_type"]).upper()
            if run_type not in {"ENERGY", "ENERGY_FORCE", "GEO_OPT"}:
                raise ValueError(f"unsupported pinned Builder run_type: {run_type}")
            self.arguments = dict(kwargs)
            return _base_deck(run_type=run_type)

    builder = _PinnedBuilder()
    monkeypatch.setattr(
        cp2k_backend_module,
        "refine_cp2k_generated_input",
        lambda draft, **_kwargs: {
            "draft": draft,
            "status": "PASS_AFTER_REWRITE",
            "cp2k_advisor_receipt": {"status": "PASS_AFTER_REWRITE"},
        },
    )
    generated = backend.generate_input(
        plan,
        stage,
        context={
            "cp2k_builder": builder,
            "atoms": [("H", 0.0, 0.0, 0.0)],
        },
    )

    assert builder.arguments["run_type"] == "ENERGY"
    assert "RUN_TYPE VIBRATIONAL_ANALYSIS" in str(generated)
    assert "&VIBRATIONAL_ANALYSIS" in str(generated)
    assert "&MOTION" not in str(generated)
    assert "&GEO_OPT" not in str(generated)


def test_vibrational_section_uses_explicit_angstrom_dx_and_thermochemistry_metadata():
    plan, stage = _vibrational_plan()
    settings = cp2k_vibrational_analysis_settings(plan, stage)
    assert settings["dx_angstrom"] == pytest.approx(0.01)
    assert settings["temperature_k"] == pytest.approx(298.15)
    assert settings["pressure_pa"] == pytest.approx(101325.0)
    assert settings["thermochemistry"] is True

    deck = add_cp2k_vibrational_analysis_section(_base_deck(), plan, stage)
    assert "&VIBRATIONAL_ANALYSIS" in deck
    assert "DX [angstrom] 0.01" in deck
    assert "DX 0.01 [angstrom]" not in deck
    assert any(line.strip() in {"THERMOCHEMISTRY", "THERMOCHEMISTRY .TRUE.", "THERMOCHEMISTRY TRUE"} for line in deck.splitlines())
    assert "TC_TEMPERATURE [K] 298.15" in deck
    assert "TC_PRESSURE [Pa] 101325" in deck
    assert "&PRINT" in deck
    assert "&PROGRAM_RUN_INFO ON" in deck
    assert "FILENAME =vibrations.vibLog" in deck
    assert "&CENTER_COORDINATES T" in deck
    assert "&MOTION" not in deck
    assert "&GEO_OPT" not in deck
    assert _parse_cp2k_text(deck)["run_type"] == "VIBRATIONAL_ANALYSIS"


@pytest.mark.parametrize(
    ("keyword", "unit", "value"),
    [
        ("DX", "angstrom", "0.01"),
        ("TC_TEMPERATURE", "K", "298.15"),
        ("TC_PRESSURE", "Pa", "101325"),
    ],
)
def test_vibrational_parser_accepts_unit_prefix_and_rejects_unit_suffix(keyword, unit, value):
    plan, stage = _vibrational_plan()
    deck = add_cp2k_vibrational_analysis_section(_base_deck(), plan, stage)

    valid_directive = f"  {keyword} [{unit}] {value}"
    assert valid_directive in deck
    assert _parse_cp2k_text(deck)["status"] == "PASS"

    legacy_directive = f"  {keyword} {value} [{unit}]"
    invalid_deck = deck.replace(valid_directive, legacy_directive)
    parsed = _parse_cp2k_text(invalid_deck)
    assert parsed["status"] == "FAIL"
    assert any(
        f"{keyword} must use [{unit}] before its numeric value" in error
        for error in parsed["errors"]
    )


def test_vibrational_thermochemistry_requires_both_temperature_and_pressure():
    plan, stage = _vibrational_plan(settings={
        "dx_angstrom": 0.01,
        "thermochemistry": True,
        "temperature_k": 298.15,
    })
    with pytest.raises(CalculationInputError) as exc:
        cp2k_vibrational_analysis_settings(plan, stage)
    assert exc.value.code == "CP2K_VIBRATIONAL_PARAMETER_MISSING"


@pytest.mark.parametrize("dx", [0, -0.01, float("nan"), True])
def test_vibrational_dx_must_be_finite_and_positive(dx):
    plan, stage = _vibrational_plan(settings={"dx_angstrom": dx})
    with pytest.raises(CalculationInputError) as exc:
        cp2k_vibrational_analysis_settings(plan, stage)
    assert exc.value.code == "CP2K_VIBRATIONAL_PARAMETER_INVALID"


def test_vibrational_generator_refuses_motion_and_duplicate_vibrational_sections():
    plan, stage = _vibrational_plan()
    with pytest.raises(CalculationInputError) as motion_error:
        add_cp2k_vibrational_analysis_section(
            _base_deck() + "&MOTION\n&END MOTION\n", plan, stage,
        )
    assert motion_error.value.code == "CP2K_GENERATED_DECK_INVALID"

    with pytest.raises(CalculationInputError) as duplicate_error:
        add_cp2k_vibrational_analysis_section(
            _base_deck() + "&VIBRATIONAL_ANALYSIS\n&END VIBRATIONAL_ANALYSIS\n",
            plan, stage,
        )
    assert duplicate_error.value.code == "CP2K_GENERATED_DECK_INVALID"


def test_unsupported_cp2k_operation_still_fails_closed():
    backend = CP2KCalculationInputBackend()
    assert "cp2k.vibrational" not in backend.capability.operations
    with pytest.raises(CalculationInputError) as exc:
        backend._stage_run_type({"operation": "cp2k.vibrational"})
    assert exc.value.code == "CP2K_OPERATION_UNSUPPORTED"


def test_cp2k_lookup_filename_tokens_reject_whitespace_duplicates_and_nul():
    from pipeline_contracts.input_backends.cp2k import _cp2k_file_name_tokens
    from pipeline_contracts.project_pipeline import _normalise_cp2k_lookup_names

    assert _cp2k_file_name_tokens(
        ["BASIS_MOLOPT", "BASIS_MOLOPT_UCL"], "basis",
    ) == ["BASIS_MOLOPT", "BASIS_MOLOPT_UCL"]
    with pytest.raises(ValueError):
        _cp2k_file_name_tokens(["BASIS_MOLOPT", "BASIS_MOLOPT"], "basis")
    with pytest.raises(ValueError):
        _cp2k_file_name_tokens("BASIS MOLOPT", "basis")
    with pytest.raises(ValueError):
        _cp2k_file_name_tokens("BASIS\x00MOLOPT", "basis")

    assert _normalise_cp2k_lookup_names(
        ["BASIS_MOLOPT", "BASIS_MOLOPT_UCL"], "basis",
    ) == ["BASIS_MOLOPT", "BASIS_MOLOPT_UCL"]
    with pytest.raises(ValueError):
        _normalise_cp2k_lookup_names("BASIS\x00MOLOPT", "basis")
