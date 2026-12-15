from __future__ import annotations

import hashlib
import json
import math
import re

import pytest

from pipeline_contracts import (
    CP2KVibrationalWorkflowError,
    build_cp2k_vibrational_input,
    compute_harmonic_thermochemistry,
    parse_cp2k_vibrational_output,
)
from pipeline_contracts.cp2k_ast_builder import parse_to_ast


def _geo_opt_template() -> str:
    return """&GLOBAL
  PROJECT generic_frozen_geometry
  RUN_TYPE GEO_OPT
&END GLOBAL
&FORCE_EVAL
  &DFT
    BASIS_SET_FILE_NAME BASIS_MOLOPT
    POTENTIAL_FILE_NAME GTH_POTENTIALS
    &MGRID
      CUTOFF 500
      REL_CUTOFF 60
    &END MGRID
    &QS
      METHOD GPW
    &END QS
    &SCF
      SCF_GUESS ATOMIC
      &OT
        MINIMIZER DIIS
        PRECONDITIONER FULL_ALL
      &END OT
      &OUTER_SCF
        EPS_SCF 1.0E-6
        MAX_SCF 20
      &END OUTER_SCF
    &END SCF
    &POISSON
      POISSON_SOLVER WAVELET
      PERIODIC NONE
    &END POISSON
    &XC
      &XC_FUNCTIONAL PBE
      &END XC_FUNCTIONAL
      &VDW_POTENTIAL
        POTENTIAL_TYPE PAIR_POTENTIAL
        &PAIR_POTENTIAL
          TYPE DFTD3(BJ)
          PARAMETER_FILE_NAME dftd3.dat
        &END PAIR_POTENTIAL
      &END VDW_POTENTIAL
    &END XC
  &END DFT
  &SUBSYS
    &CELL
      ABC 20.0 20.0 20.0
      PERIODIC NONE
    &END CELL
    &TOPOLOGY
      &CENTER_COORDINATES T
      &END CENTER_COORDINATES
    &END TOPOLOGY
    &COORD
      UNIT ANGSTROM
      C 0.000 0.000 0.000
      O 1.200 0.000 0.000
      H 0.000 1.000 0.000
      H 0.000 0.000 1.000
    &END COORD
    &KIND C
      ELEMENT C
      BASIS_SET DZVP-MOLOPT-SR-GTH
      POTENTIAL GTH-PBE-q4
    &END KIND
    &KIND O
      ELEMENT O
      BASIS_SET DZVP-MOLOPT-SR-GTH
      POTENTIAL GTH-PBE-q6
    &END KIND
    &KIND H
      ELEMENT H
      BASIS_SET DZVP-MOLOPT-SR-GTH
      POTENTIAL GTH-PBE-q1
    &END KIND
  &END SUBSYS
&END FORCE_EVAL
&MOTION
  &GEO_OPT
    TYPE MINIMIZATION
  &END GEO_OPT
&END MOTION
"""


_FINAL_FRAME_XYZ = """4
generic optimized final frame
C 0.100 0.200 0.300
O 1.250 0.200 0.300
H 0.100 1.100 0.300
H 0.100 0.200 1.100
"""


def _oscillator_terms(frequency_cm1: float, temperature_k: float) -> tuple[float, float, float]:
    planck = 6.62607015e-34
    boltzmann = 1.380649e-23
    light_cm = 299792458.0 * 100.0
    electron_volt = 1.602176634e-19
    quantum = planck * light_cm * frequency_cm1
    x = quantum / (boltzmann * temperature_k)
    occupation = 1.0 / math.expm1(x)
    zpe = 0.5 * quantum
    delta_h = quantum * occupation
    entropy = boltzmann * (x * occupation - math.log(-math.expm1(-x)))
    return zpe / electron_volt, temperature_k * entropy / electron_volt, delta_h / electron_volt


def test_builder_freezes_final_geometry_removes_centering_and_preserves_physics():
    deck, receipt = build_cp2k_vibrational_input(
        _geo_opt_template(),
        _FINAL_FRAME_XYZ,
        active_atom_indices_0based=[0, 2],
    )

    assert "&CENTER_COORDINATES" not in deck
    assert "TYPE DFTD3(BJ)" in deck
    assert "POISSON_SOLVER WAVELET" in deck
    assert "MINIMIZER DIIS" in deck
    assert "PRECONDITIONER FULL_ALL" in deck
    assert "CUTOFF 500" in deck
    assert re.search(r"(?m)^      EPS_SCF 1e-06$", deck)
    assert re.search(r"(?m)^        EPS_SCF 1e-06$", deck)
    assert not re.search(r"(?m)^    EPS_SCF\b", deck)
    assert "RUN_TYPE VIBRATIONAL_ANALYSIS" in deck
    # Unit-bearing vibrational keywords are normalized by the pinned
    # cp2k-input-tools schema. Assert values from the AST, not optional unit
    # annotations in emitted text.
    vib_ast = parse_to_ast(deck)["vibrational_analysis"]
    assert float(vib_ast["dx"]) == pytest.approx(0.01)  # DEFAULT_UNIT=bohr
    assert "FULLY_ANALYTIC" not in deck
    assert float(vib_ast["tc_temperature"]) == pytest.approx(298.15)  # K
    assert float(vib_ast["tc_pressure"]) == pytest.approx(101325.0)  # Pa
    assert "&GEO_OPT" not in deck
    assert "&VIBRATIONAL_ANALYSIS" in deck
    assert "LIST 2 4" in deck
    assert "COMPONENTS_TO_FIX XYZ" in deck
    coord_ast = parse_to_ast(deck)["force_eval"]["subsys"]["coord"]
    raw_coord_records = coord_ast["*"]
    coord_records = (
        [raw_coord_records] if isinstance(raw_coord_records, str)
        else [str(row) for row in raw_coord_records]
    )
    emitted_coordinates = [
        [float(value) for value in row.split()[1:4]]
        for row in coord_records
    ]
    expected_coordinates = [
        [0.100, 0.200, 0.300],
        [1.250, 0.200, 0.300],
        [0.100, 1.100, 0.300],
        [0.100, 0.200, 1.100],
    ]
    assert len(emitted_coordinates) == len(expected_coordinates)
    for emitted, expected in zip(emitted_coordinates, expected_coordinates):
        assert emitted == pytest.approx(expected)
    assert receipt["mode"] == "partial_hessian"
    assert receipt["active_atom_count"] == 2
    assert receipt["fixed_atom_count"] == 2
    assert receipt["fixed_atoms_1based"] == [2, 4]
    assert receipt["expected_force_evaluations"] == 13


@pytest.mark.parametrize(
    ("parallel_strategy", "expected_source"),
    [
        ({"mpi_ranks": 64, "replica_groups": 2}, "parallel_strategy.mpi_ranks"),
        (
            {"total_mpi_ranks": 64, "replica_groups": 4},
            "parallel_strategy.total_mpi_ranks",
        ),
    ],
)
def test_builder_defaults_nproc_rep_to_total_job_mpi_ranks(
    parallel_strategy, expected_source
):
    template = _geo_opt_template() + """&VIBRATIONAL_ANALYSIS
  NPROC_REP 8
&END VIBRATIONAL_ANALYSIS
"""
    deck, receipt = build_cp2k_vibrational_input(
        template,
        _FINAL_FRAME_XYZ,
        parallel_strategy=parallel_strategy,
    )

    assert re.search(r"(?m)^  NPROC_REP 64$", deck)
    assert len(re.findall(r"(?im)^\s*NPROC_REP\s+", deck)) == 1
    assert receipt["nproc_rep"] == 64
    assert receipt["nproc_rep_source"] == expected_source


def test_builder_explicit_nproc_rep_overrides_job_mpi_ranks():
    deck, receipt = build_cp2k_vibrational_input(
        _geo_opt_template(),
        _FINAL_FRAME_XYZ,
        nproc_rep=16,
        parallel_strategy={"total_mpi_ranks": 64, "replica_groups": 4},
    )

    assert re.search(r"(?m)^  NPROC_REP 16$", deck)
    assert receipt["nproc_rep"] == 16
    assert receipt["nproc_rep_source"] == "explicit"


def test_builder_rejects_conflicting_total_and_legacy_mpi_rank_values():
    with pytest.raises(CP2KVibrationalWorkflowError, match="disagree"):
        build_cp2k_vibrational_input(
            _geo_opt_template(),
            _FINAL_FRAME_XYZ,
            parallel_strategy={"total_mpi_ranks": 64, "mpi_ranks": 32},
        )


def test_builder_supports_custom_cp2k_kind_labels():
    template = _geo_opt_template().replace("      C 0.000", "      C_site 0.000")
    template = template.replace("&KIND C\n", "&KIND C_site\n")
    deck, receipt = build_cp2k_vibrational_input(template, _FINAL_FRAME_XYZ)

    assert "C_site" in deck
    assert "CUTOFF 500" in deck
    assert receipt["mode"] == "full_hessian"


def test_builder_full_hessian_and_repeated_call_are_idempotent():
    first, receipt = build_cp2k_vibrational_input(_geo_opt_template(), _FINAL_FRAME_XYZ)
    second, second_receipt = build_cp2k_vibrational_input(first, _FINAL_FRAME_XYZ)

    assert first == second
    assert receipt["mode"] == "full_hessian"
    assert receipt["fixed_atom_count"] == 0
    assert receipt["fixed_atoms_1based"] == []
    assert receipt["expected_force_evaluations"] == 2 * 3 * 4 + 1
    assert second_receipt["mode"] == "full_hessian"
    assert second.count("&VIBRATIONAL_ANALYSIS") == 1
    assert "&MOTION" not in second


@pytest.mark.parametrize(
    "indices",
    [
        [],
        [0, 0],
        [-1],
        [4],
        [True],
        [0, 1.5],
    ],
)
def test_builder_fails_closed_for_invalid_active_atom_indices(indices):
    with pytest.raises(CP2KVibrationalWorkflowError):
        build_cp2k_vibrational_input(
            _geo_opt_template(), _FINAL_FRAME_XYZ,
            active_atom_indices_0based=indices,
        )


def test_builder_fails_closed_for_coordinate_count_or_element_mismatch():
    with pytest.raises(CP2KVibrationalWorkflowError, match="coordinate mismatch"):
        build_cp2k_vibrational_input(
            _geo_opt_template(),
            "3\ngeneric\nC 0 0 0\nO 1 0 0\nH 0 1 0\n",
        )
    wrong_element = _FINAL_FRAME_XYZ.replace("O 1.250", "N 1.250")
    with pytest.raises(CP2KVibrationalWorkflowError, match="coordinate mismatch"):
        build_cp2k_vibrational_input(_geo_opt_template(), wrong_element)


def test_parser_reads_native_multiline_cp2k_frequencies_and_hashes_source():
    output = (
        " SCF run converged\n"
        " VIB| Frequency (cm^-1) [ 1] = -412.500\n"
        " VIB| Frequency (cm^-1) [ 2] = -12.0\n"
        " VIB| Frequency (cm^-1) [ 3] = 125.0\n"
        " VIB| Frequency (cm^-1) [ 4] = 238.0\n"
    )
    parsed = parse_cp2k_vibrational_output(output)

    assert parsed["frequencies_cm1"] == [-412.5, -12.0, 125.0, 238.0]
    assert parsed["imaginary_frequencies_cm1"] == [-412.5, -12.0]
    assert parsed["imaginary_modes_count"] == 2
    assert parsed["has_significant_imaginary_mode"] is True
    assert parsed["source_sha256"] == hashlib.sha256(output.encode("utf-8")).hexdigest()


def test_adsorbate_harmonic_thermochemistry_matches_single_mode_analytic_solution():
    temperature = 298.15
    zpe_expected, ts_expected, delta_h_expected = _oscillator_terms(1000.0, temperature)
    result = compute_harmonic_thermochemistry(
        [1000.0],
        system_type="adsorbate",
        temperature_k=temperature,
    )
    thermo = result["thermochemistry"]["harmonic_untruncated"]
    g_expected = zpe_expected + delta_h_expected - ts_expected

    assert abs(thermo["zpe"]["ev"] - zpe_expected) < 1.0e-12
    assert abs(thermo["ts_vib"]["ev"] - ts_expected) < 1.0e-12
    assert abs(thermo["delta_h_vib"]["ev"] - delta_h_expected) < 1.0e-12
    assert abs(thermo["g_corr"]["ev"] - g_expected) < 1.0e-12
    assert abs(thermo["g_corr"]["hartree"] * 27.211386245988 - g_expected) < 1.0e-6
    assert result["system_type"] == "adsorbate"


def test_quasi_harmonic_cutoff_replaces_positive_soft_modes_and_keeps_raw_values():
    result = compute_harmonic_thermochemistry(
        [25.0, 100.0],
        system_type="adsorbate",
        low_frequency_cutoff_cm1=50.0,
    )
    assert result["frequencies_cm1"] == [25.0, 100.0]
    assert result["low_frequency_modes_count"] == 1
    assert result["thermochemistry"]["harmonic_untruncated"]["zpe"]["ev"] < (
        result["thermochemistry"]["quasi_harmonic_cutoff"]["zpe"]["ev"]
    )
    assert "25" in result["vibrational_modes_csv"]


def test_gas_phase_diatomic_removes_five_external_modes_and_adds_translation_rotation():
    frequencies = [0.1, 0.2, -0.4, 1.0, 2.0, 1000.0]
    result = compute_harmonic_thermochemistry(
        frequencies,
        system_type="gas_phase",
        atom_count=2,
        is_linear=True,
        molecular_mass_amu=2.0,
        principal_moments_amu_angstrom2=[0.0, 1.0, 1.0],
        rotational_symmetry_number=2,
    )
    assert result["vibrational_mode_count"] == 1
    assert result["external_translation_rotation_frequencies_cm1"] == frequencies[:5]
    assert result["thermochemistry"]["quasi_harmonic_cutoff"]["s_translation_j_mol_k"] > 0
    assert result["thermochemistry"]["quasi_harmonic_cutoff"]["s_rotation_j_mol_k"] > 0


def test_gas_phase_nonlinear_triatomic_removes_six_external_modes():
    frequencies = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 300.0, 500.0, 1000.0]
    result = compute_harmonic_thermochemistry(
        frequencies,
        system_type="gas_phase",
        atom_count=3,
        is_linear=False,
        molecular_mass_amu=44.0,
        principal_moments_amu_angstrom2=[2.0, 3.0, 4.0],
    )
    assert result["vibrational_mode_count"] == 3
    assert result["external_translation_rotation_frequencies_cm1"] == frequencies[:6]
    assert result["thermochemistry"]["quasi_harmonic_cutoff"]["s_rotation_j_mol_k"] > 0


def test_imaginary_modes_are_reported_but_do_not_block_thermochemistry():
    result = compute_harmonic_thermochemistry(
        [-120.0, 350.0, 700.0],
        system_type="adsorbate",
        significant_imaginary_threshold_cm1=-50.0,
    )
    assert result["imaginary_frequencies_cm1"] == [-120.0]
    assert result["has_significant_imaginary_mode"] is True
    assert result["g_corr_ev"] is not None


def test_imaginary_only_spectrum_is_diagnostic_and_does_not_raise():
    result = compute_harmonic_thermochemistry(
        [-120.0, -240.0, -360.0],
        system_type="adsorbate",
    )

    assert result["imaginary_modes_count"] == 3
    assert result["has_significant_imaginary_mode"] is True
    assert result["vibrational_mode_count"] == 0
    assert result["thermochemistry_status"] == "unavailable_no_positive_vibrational_modes"
    assert result["g_corr_ev"] is None
    assert result["thermochemistry"]["quasi_harmonic_cutoff"]["g_corr"]["ev"] is None


def test_zero_mode_has_finite_quasi_harmonic_result_and_untruncated_entropy_diagnostic():
    result = compute_harmonic_thermochemistry(
        [0.0, 120.0],
        system_type="adsorbate",
        low_frequency_cutoff_cm1=50.0,
    )
    assert result["zero_frequency_modes_count"] == 1
    assert result["thermochemistry"]["harmonic_untruncated"]["g_corr"]["ev"] is None
    assert result["thermochemistry"]["quasi_harmonic_cutoff"]["g_corr"]["ev"] is not None


def test_deterministic_json_and_csv_are_written(tmp_path):
    result = compute_harmonic_thermochemistry(
        [100.0, 200.0, 300.0],
        system_type="adsorbate",
        output_dir=tmp_path,
    )
    json_path = tmp_path / "vibrational_thermochemistry.json"
    csv_path = tmp_path / "vibrational_modes.csv"

    assert json.loads(json_path.read_text(encoding="utf-8"))["schema_version"] == (
        "cp2k_vibrational_thermochemistry.v1.0.0"
    )
    assert json_path.read_text(encoding="utf-8") == result["vibrational_thermochemistry_json"]
    assert csv_path.read_text(encoding="utf-8") == result["vibrational_modes_csv"]
    assert result["output_files"]["vibrational_modes_csv"] == "vibrational_modes.csv"


def test_gas_phase_requires_explicit_mass_and_rotational_inertia():
    with pytest.raises(CP2KVibrationalWorkflowError, match="molecular_mass_amu"):
        compute_harmonic_thermochemistry(
            [0.0, 0.1, 0.2, 0.3, 0.4, 1000.0],
            system_type="gas_phase",
            atom_count=2,
            is_linear=True,
        )



@pytest.mark.parametrize(
    ("atom_count", "is_linear", "frequencies", "expected_modes"),
    [
        (2, True, [1000.0], 1),
        (5, False, [180.0, 220.0, 300.0, 420.0, 510.0, 630.0, 720.0, 850.0, 980.0], 9),
    ],
)
def test_gas_phase_accepts_cp2k_preprojected_pure_vibrational_modes(
    atom_count, is_linear, frequencies, expected_modes,
):
    result = compute_harmonic_thermochemistry(
        frequencies,
        system_type="gas_phase",
        atom_count=atom_count,
        is_linear=is_linear,
        molecular_mass_amu=2.0 if atom_count == 2 else 50.0,
        principal_moments_amu_angstrom2=[0.0, 1.0, 1.0] if is_linear else [2.0, 3.0, 4.0],
    )
    assert result["cp2k_tr_modes_pre_projected"] is True
    assert result["external_translation_rotation_frequencies_cm1"] == []
    assert result["vibrational_mode_count"] == expected_modes
    assert result["thermochemistry_status"] == "available"
    assert result["thermochemistry"]["harmonic_untruncated"]["g_corr"]["ev"] is not None
    assert result["thermochemistry"]["quasi_harmonic_cutoff"]["g_corr"]["ev"] is not None


@pytest.mark.parametrize(
    ("atom_count", "is_linear", "frequencies", "expected_modes"),
    [
        (2, True, [0.1, 0.2, -0.4, 1.0, 2.0, 1000.0], 1),
        (5, False, [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 180.0, 220.0, 300.0, 420.0, 510.0, 630.0, 720.0, 850.0, 980.0], 9),
    ],
)
def test_gas_phase_full_3n_spectra_keep_external_mode_projection(
    atom_count, is_linear, frequencies, expected_modes,
):
    result = compute_harmonic_thermochemistry(
        frequencies,
        system_type="gas_phase",
        atom_count=atom_count,
        is_linear=is_linear,
        molecular_mass_amu=2.0 if atom_count == 2 else 50.0,
        principal_moments_amu_angstrom2=[0.0, 1.0, 1.0] if is_linear else [2.0, 3.0, 4.0],
    )
    assert result["cp2k_tr_modes_pre_projected"] is False
    assert result["vibrational_mode_count"] == expected_modes
    assert result["thermochemistry_status"] == "available"


def test_gas_phase_rejects_mode_counts_that_are_neither_full_nor_projected():
    with pytest.raises(CP2KVibrationalWorkflowError, match="expected either 3\\*N=6 full modes or 3\\*N-5=1"):
        compute_harmonic_thermochemistry(
            [100.0, 200.0, 300.0],
            system_type="gas_phase",
            atom_count=2,
            is_linear=True,
            molecular_mass_amu=2.0,
            principal_moments_amu_angstrom2=[0.0, 1.0, 1.0],
        )
