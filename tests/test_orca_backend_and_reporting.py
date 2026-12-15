from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline_contracts.calculation_input import CalculationInputError
from pipeline_contracts.input_backends.orca import OrcaCalculationInputBackend
from pipeline_contracts.orca_reporting import OrcaParser
from pipeline_contracts.orca_runtime_watchdog import inspect_orca_runtime_health
from pipeline_contracts.reporting_registry import default_parser_registry

ROOT = Path(__file__).parent
FIXTURES = ROOT / "fixtures" / "orca"


def _plan(*, dialect="orca_5", charge=0, multiplicity=1, family="MOLECULE", pbc=False):
    structure = {
        "model_family": family,
        "elements": ["H", "H"],
        "positions": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.74]],
        "pbc": [pbc, pbc, pbc],
    }
    method = {
        "functional": "B3LYP",
        "basis_set": "def2-SVP",
        "charge": charge,
        "multiplicity": multiplicity,
        "solvent": "none",
    }
    if dialect is not None:
        method["orca_version_dialect"] = dialect
    return SimpleNamespace(
        model_family=family,
        structure=structure,
        method=method,
        execution={"resources": {"nprocs": 2, "maxcore_mb": 1200}},
        metadata={"model_family": family},
        calculations=[
            {"id": "sp", "operation": "orca.sp", "tool_version": dialect or ""}
        ],
    )


def test_orca_5_0_4_synthetic_output_and_registry_fixture():
    output = (FIXTURES / "orca_5_0_4_sp.out").read_text(encoding="utf-8")
    input_text = "! B3LYP def2-SVP SP TightSCF\n"
    report = default_parser_registry().parse("ORCA", output, input_text)

    assert report.source_engine == "ORCA"
    assert report.physics_core.geometry_health["orca_version"] == "5.0.4"
    assert report.physics_core.geometry_health["version_dialect"] == "orca_5"
    assert report.physics_core.total_energy.value == pytest.approx(-1.123456789012)
    assert report.completion_marker_seen is True
    assert report.converged is True
    assert report.status == "COMPLETED_CONVERGED"


def test_orca_6_1_0_synthetic_frequency_and_thermochemistry_fixture():
    output = (FIXTURES / "orca_6_1_0_freq.out").read_text(encoding="utf-8")
    input_text = "! B3LYP def2-SVP Freq TightSCF\n"
    report = OrcaParser().parse(output, input_text)

    assert report.physics_core.geometry_health["orca_version"] == "6.1.0"
    assert report.physics_core.geometry_health["version_dialect"] == "orca_6"
    section = report.sections[0]
    assert section.family == "VIBRATIONAL_ANALYSIS"
    assert section.imaginary_frequency_count.value == 1
    assert section.imaginary_frequencies.value == pytest.approx([-123.45])
    assert section.zpe.value == pytest.approx(0.123456)
    assert section.enthalpy.value == pytest.approx(-39.8765)
    assert section.gibbs_free_energy.value == pytest.approx(-39.9123)
    assert report.converged is True


@pytest.mark.parametrize("dialect", ["orca_5", "orca_6"])
def test_orca_input_generation_parse_and_validation_for_explicit_dialect(tmp_path, dialect):
    backend = OrcaCalculationInputBackend()
    plan = _plan(dialect=dialect)
    stage = plan.calculations[0]
    deck = backend.generate_input(plan, stage, context={})

    assert f"# pipeline_orca_version_dialect={dialect}" in deck
    assert "! B3LYP def2-SVP SP TightSCF" in deck
    assert "%pal" in deck and "nprocs 2" in deck
    assert "%maxcore 1200" in deck
    assert "* xyz 0 1" in deck

    path = tmp_path / "orca.inp"
    path.write_text(deck, encoding="utf-8")
    context = {
        "orca_version_dialect": dialect,
        "method": plan.method,
        "structure": plan.structure,
        "model_family": "MOLECULE",
        "resources": {"nprocs": 2},
        "operation": "orca.sp",
    }
    parsed = backend.parse_input(path, format_id="orca_input", context=context)
    assert parsed["status"] == "PASS"
    validated = backend.validate_input(
        path, format_id="orca_input", parsed=parsed, context=context
    )
    assert validated["status"] == "PASS"
    assert validated["electron_count"] == 2
    assert validated["nonperiodic_coordinates"] is True


def test_orca_requires_explicit_solvent_declaration():
    backend = OrcaCalculationInputBackend()
    plan = _plan()
    del plan.method["solvent"]
    with pytest.raises(CalculationInputError) as error:
        backend.generate_input(plan, plan.calculations[0], context={})
    assert error.value.code == "ORCA_SOLVENT_CONFIGURATION_REQUIRED"


def test_orca_requires_explicit_version_dialect():
    backend = OrcaCalculationInputBackend()
    plan = _plan(dialect=None)
    with pytest.raises(CalculationInputError) as error:
        backend.generate_input(plan, plan.calculations[0], context={})
    assert error.value.code == "ORCA_VERSION_DIALECT_REQUIRED"


def test_supplied_orca_deck_cannot_authorize_its_own_method_or_electronic_state(tmp_path):
    backend = OrcaCalculationInputBackend()
    plan = _plan()
    deck = backend.generate_input(plan, plan.calculations[0], context={})
    path = tmp_path / "supplied.inp"
    path.write_text(deck, encoding="utf-8")
    context = {
        "orca_version_dialect": "orca_5",
        "structure": plan.structure,
        "model_family": "MOLECULE",
        "operation": "orca.sp",
    }
    parsed = backend.parse_input(path, format_id="orca_input", context=context)
    result = backend.validate_input(
        path, format_id="orca_input", parsed=parsed, context=context
    )
    assert result["status"] == "BLOCKED"
    assert "explicit CalculationPlan method fields" in result["reason"]


def test_electron_count_multiplicity_parity_is_fail_closed():
    backend = OrcaCalculationInputBackend()
    plan = _plan(multiplicity=2)
    with pytest.raises(CalculationInputError) as error:
        backend.generate_input(plan, plan.calculations[0], context={})
    assert error.value.code == "ORCA_CHARGE_MULTIPLICITY_PARITY"


@pytest.mark.parametrize("family", ["PERIODIC_SLAB", "PERIODIC_BULK"])
def test_periodic_model_families_are_rejected(family):
    backend = OrcaCalculationInputBackend()
    plan = _plan(family=family)
    with pytest.raises(CalculationInputError) as error:
        backend.generate_input(plan, plan.calculations[0], context={})
    assert error.value.code == "UNSUPPORTED_ENGINE_CAPABILITY"


@pytest.mark.parametrize("pbc", [True, 1, "TRUE"])
def test_periodic_coordinates_are_rejected_even_for_finite_family(pbc):
    backend = OrcaCalculationInputBackend()
    plan = _plan(family="FINITE_CLUSTER", pbc=pbc)
    with pytest.raises(CalculationInputError) as error:
        backend.generate_input(plan, plan.calculations[0], context={})
    assert error.value.code == "ORCA_PERIODIC_COORDINATES_UNSUPPORTED"


def test_explicit_cpcm_solvent_and_optional_multiwfn_outputs():
    backend = OrcaCalculationInputBackend()
    plan = _plan()
    plan.method["solvent"] = {"model": "CPCM", "name": "water"}
    deck = backend.generate_input(plan, plan.calculations[0], context={})
    assert "CPCM(water)" in deck

    declarations = backend.optional_output_declarations(
        {"optional_outputs": ["gbw", "orca_2mkl"]}
    )
    assert {item["role"] for item in declarations} == {
        "orca_gbw", "orca_2mkl_molden"
    }
    assert all(item["optional"] for item in declarations)


def test_watchdog_captures_scf_memory_and_error_termination():
    scf = inspect_orca_runtime_health("SCF NOT CONVERGED")
    assert scf["pathology_code"] == "ORCA_SCF_NOT_CONVERGED"

    memory = inspect_orca_runtime_health("Not enough memory for integral buffer")
    assert memory["pathology_code"] == "ORCA_OUT_OF_MEMORY"

    error = inspect_orca_runtime_health("ORCA finished by error termination")
    assert error["pathology_code"] == "ORCA_ERROR_TERMINATION"


def test_orca_opt_parser_marks_optimizer_convergence():
    output = """Program Version 5.0.4
SCF CONVERGED AFTER 5 CYCLES
THE OPTIMIZATION HAS CONVERGED
ORCA TERMINATED NORMALLY
"""
    report = OrcaParser().parse(output, "! B3LYP def2-SVP Opt\n")
    assert report.sections[0].family == "OPTIMIZATION"
    assert report.sections[0].converged is True
    assert report.converged is True



_ORCA_504_SP_BANNER_OUTPUT = """                         Program Version 5.0.4
ORCA 5.0.4 reference and acknowledgements
The Optimizer implementation is described in the original paper.
The cited method discusses TS optimization and CI-OPT.
Related work includes an ML-optimized search procedure.
INPUT FILE
--------------------------------
|  1> ! B3LYP def2-SVP SP TightSCF
|  2> * xyz 0 1
|  3> H 0.0 0.0 0.0
|  4> H 0.0 0.0 0.74
|  5> *
SCF CONVERGED AFTER 8 CYCLES
FINAL SINGLE POINT ENERGY      -1.123456789012
ORCA TERMINATED NORMALLY
"""


def test_orca_sp_ignores_reference_banner_when_input_text_is_supplied():
    report = OrcaParser().parse(
        _ORCA_504_SP_BANNER_OUTPUT,
        "! B3LYP def2-SVP SP TightSCF\n",
    )

    assert report.sections[0].family == "STATIC_SINGLE_POINT"
    assert report.completion_marker_seen is True
    assert report.converged is True
    assert report.status == "COMPLETED_CONVERGED"


def test_orca_sp_ignores_reference_banner_when_using_echoed_input_file_route():
    report = OrcaParser().parse(_ORCA_504_SP_BANNER_OUTPUT)

    assert report.sections[0].family == "STATIC_SINGLE_POINT"
    assert report.completion_marker_seen is True
    assert report.converged is True
    assert report.status == "COMPLETED_CONVERGED"



@pytest.mark.parametrize("dialect", ["orca_5", "orca_6"])
def test_structured_orca_builder_emits_opt_freq_ri_grid_blocks_and_smd(tmp_path, dialect):
    backend = OrcaCalculationInputBackend()
    plan = _plan(dialect=dialect)
    plan.method.update({
        "dispersion": "D3BJ",
        "ri_type": "RIJCOSX",
        "auxiliary_basis": "def2/J",
        "integration_grid": 5,
        "solvent": {"name": "water", "model": "SMD"},
        "scf": {"maxiter": 80, "guess": "PAtom"},
        "geom": {"maxiter": 180, "tolenergy": 1.0e-7},
        "freq": {"temperature": 298.15},
    })
    plan.calculations[0]["operation"] = "orca.opt_freq"
    deck = backend.generate_input(plan, plan.calculations[0], context={})

    assert "! B3LYP def2-SVP Opt Freq TightSCF D3BJ RIJCOSX def2/J Grid5" in deck
    assert "%scf" in deck and "MaxIter 80" in deck
    assert "%geom" in deck and "MaxIter 180" in deck
    assert "%freq" in deck and "temperature 298.15" in deck
    assert "%cpcm" in deck and "smd true" in deck and "smdsolvent water" in deck
    assert "SMD(water)" not in deck

    path = tmp_path / "orca-opt-freq.inp"
    path.write_text(deck, encoding="utf-8")
    context = {
        "orca_version_dialect": dialect,
        "method": plan.method,
        "structure": plan.structure,
        "model_family": "MOLECULE",
        "resources": {"nprocs": 2},
        "operation": "orca.opt_freq",
    }
    parsed = backend.parse_input(path, format_id="orca_input", context=context)
    assert parsed["status"] == "PASS"
    assert parsed["operation"] == "orca.opt_freq"
    validated = backend.validate_input(
        path, format_id="orca_input", parsed=parsed, context=context
    )
    assert validated["status"] == "PASS"
