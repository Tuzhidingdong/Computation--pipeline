"""Generic synthetic-fixture tests for CP2K runtime health and bounded remediation."""
from __future__ import annotations

import json

import pytest

from pipeline_contracts import cp2k_input_policy
from pipeline_contracts.cp2k_input_policy import apply_cp2k_runtime_overrides
from pipeline_contracts.cp2k_runtime_watchdog import (
    Cp2kRuntimeHealthReport,
    RemediationAuditRecord,
    inspect_cp2k_runtime_health,
    plan_cp2k_remediation,
)


def _energy(value: float) -> str:
    return f"ENERGY| Total FORCE_EVAL ( QS ) energy (a.u.): {value:.8f}"


def _charge(value: float) -> str:
    return f"Total charge density on r-space grids: {value:.8E}"


def _rspace_output() -> str:
    return "\n".join([
        "SLURM_JOB_ID=synthetic-001",
        _charge(1e-8), _energy(-10.0),
        _charge(0.05), _energy(-9.0),
        _charge(1.2), _energy(-8.0),
        _charge(4.3), _energy(-7.0),
    ])


def _slosh_output(count: int = 300, residual: float = 0.01) -> str:
    lines = [
        "OPTIMIZATION STEP: 1",
        " Step     Update method      Time    Convergence         Total energy    Change",
    ]
    lines.extend(
        f"{index:6d} OT DIIS 0.15E+00 {residual:.8f} -10.00000000 0.0"
        for index in range(1, count + 1)
    )
    return "\n".join(lines)


def _deck() -> str:
    return "\n".join([
        "&GLOBAL", "  PROJECT synthetic", "  RUN_TYPE GEO_OPT", "&END GLOBAL",
        "&FORCE_EVAL", "  METHOD QS", "  &DFT", "    UKS .TRUE.",
        "    &PRINT", "      &MULLIKEN", "      &END MULLIKEN",
        "      &HIRSHFELD", "      &END HIRSHFELD", "    &END PRINT",
        "  &END DFT", "  &SCF", "    SCF_GUESS ATOMIC", "    MAX_SCF 100",
        "    &DIAGONALIZATION", "      ALGORITHM STANDARD",
        "    &END DIAGONALIZATION", "    &MIXING", "      METHOD ANDERSON_MIXING",
        "      ALPHA 0.2", "    &END MIXING", "    &SMEAR ON",
        "      METHOD FERMI_DIRAC", "      ELECTRONIC_TEMPERATURE [K] 300",
        "    &END SMEAR", "  &END SCF", "&END FORCE_EVAL", "",
    ])


def test_rspace_charge_leakage_requires_energy_rise_and_is_json_serializable():
    report = inspect_cp2k_runtime_health(_rspace_output())
    assert isinstance(report, Cp2kRuntimeHealthReport)
    assert report.status == "ABORT_AND_REMEDIATE"
    assert report.pathology_code == "RSPACE_CHARGE_LEAKAGE"
    assert report.recommended_action == "ABORT_AND_REMEDIATE"
    assert report.job_id == "synthetic-001"
    assert len(report.evidence_lines) >= 4
    assert json.loads(json.dumps(report))["metrics"]["rspace_energy_delta_ha"] > 0.5

    decreasing_energy = "\n".join([
        _charge(0.01), _energy(-10.0),
        _charge(0.1), _energy(-10.1),
        _charge(0.2), _energy(-10.2),
        _charge(0.3), _energy(-10.3),
    ])
    assert inspect_cp2k_runtime_health(decreasing_energy).pathology_code is None


def test_single_rspace_charge_spike_uses_latest_two_energy_records():
    output = "\n".join([
        _energy(-10.0),
        _charge(0.6),
        _energy(-9.0),
    ])
    report = inspect_cp2k_runtime_health(output)
    assert report.pathology_code == "RSPACE_CHARGE_LEAKAGE"
    assert report.status == "ABORT_AND_REMEDIATE"
    assert report.metrics["rspace_energy_delta_ha"] == 1.0


def test_scf_table_uses_convergence_column_not_energy_column():
    output = "\n".join([
        "OPTIMIZATION STEP: 1",
        "Step     Update method      Time    Convergence         Total energy    Change",
        "1        Broyden mixing      0.15    2.0E-2              -10.0           0.0",
        "2        Broyden mixing      0.15    2.0E-4              -10.1          -0.1",
    ])
    report = inspect_cp2k_runtime_health(output, max_slosh_scf_steps=2)
    assert report.pathology_code is None
    assert report.metrics["recent_50_min_residual"] == pytest.approx(2.0e-4)

    short_nonconverged_excerpt = _slosh_output(count=2, residual=0.02)
    assert inspect_cp2k_runtime_health(
        short_nonconverged_excerpt, max_slosh_scf_steps=2
    ).pathology_code is None


def test_monotonic_rspace_drift_uses_full_aligned_energy_window():
    output = "\n".join([
        _charge(0.01), _energy(-10.0),
        _charge(0.1), _energy(-9.0),
        _charge(0.2), _energy(-9.1),
        _charge(0.6), _energy(-8.8),
    ])
    report = inspect_cp2k_runtime_health(output)
    assert report.pathology_code == "RSPACE_CHARGE_LEAKAGE"
    assert report.metrics["rspace_energy_delta_ha"] == pytest.approx(1.2)


def test_single_charge_spike_requires_latest_adjacent_energy_rise():
    output = "\n".join([
        _energy(-10.0), _charge(0.1),
        _energy(-9.0), _charge(0.2),
        _energy(-9.4), _charge(0.6),
    ])
    report = inspect_cp2k_runtime_health(output)
    assert report.pathology_code is None
    assert report.metrics["rspace_energy_delta_ha"] == pytest.approx(-0.4)


def test_scf_charge_sloshing_is_scoped_to_latest_geometry_step():
    report = inspect_cp2k_runtime_health(_slosh_output())
    assert report.pathology_code == "SCF_CHARGE_SLOSHING"
    assert report.metrics["same_geometry_scf_steps"] == 300
    assert report.metrics["recent_50_min_residual"] > 1e-3
    assert inspect_cp2k_runtime_health(_slosh_output(residual=1e-5)).pathology_code is None

    first_geometry = _slosh_output(150)
    second_geometry = _slosh_output(150).replace(
        "OPTIMIZATION STEP: 1", "OPTIMIZATION STEP: 2", 1
    )
    split = first_geometry + "\n" + second_geometry
    assert inspect_cp2k_runtime_health(split).pathology_code is None


def test_ot_slow_monotonic_convergence_after_350_scf_steps_is_healthy():
    lines = [
        "OPTIMIZATION STEP: 1",
        " Step     Update method      Time    Convergence         Total energy    Change",
    ]
    start_residual = 1.0e-2
    end_residual = 7.0e-6
    for index in range(350):
        fraction = index / 349
        residual = start_residual * (end_residual / start_residual) ** fraction
        energy = -10.0 - index * 1.0e-4
        lines.append(
            f"{index + 1:6d} OT DIIS 0.15E+00 {residual:.8E} {energy:.8f} 0.0"
        )
    report = inspect_cp2k_runtime_health("\\n".join(lines))
    assert report.status == "HEALTHY"
    assert report.pathology_code is None
    assert report.metrics["same_geometry_scf_steps"] == 350
    assert report.metrics["current_solver"] == "OT"
    assert report.metrics["tail_residual"] == pytest.approx(7.0e-6)
    assert report.metrics["ot_convergence_guard"] == "HEALTHY_MONOTONIC_OT"
    plan = plan_cp2k_remediation(report, {})
    assert plan["decision"] == "CONTINUE_MONITORING"
    assert plan["parameter_diff"] == {}


def test_broyden_oscillation_with_rising_energy_remains_charge_sloshing():
    lines = [
        "OPTIMIZATION STEP: 1",
        " Step     Update method      Time    Convergence         Total energy    Change",
    ]
    residuals = (1.2e-3, 5.0e-2, 2.0e-3, 4.0e-2)
    for index in range(350):
        residual = residuals[index % len(residuals)]
        energy = -10.0 + index * 1.0e-4
        lines.append(
            f"{index + 1:6d} Broyden mixing 0.15E+00 {residual:.8E} {energy:.8f} 0.0"
        )
    report = inspect_cp2k_runtime_health("\\n".join(lines))
    assert report.pathology_code == "SCF_CHARGE_SLOSHING"
    assert report.status == "ABORT_AND_REMEDIATE"
    assert report.metrics["current_solver"] == "DIAGONALIZATION"
    plan = plan_cp2k_remediation(report, {})
    assert plan["parameter_diff"]["solver"] == "DIAGONALIZATION"


def test_ot_outer_scf_exhaustion_adds_outer_rounds_and_prefers_lineage_bound_wfn():
    output = "\\n".join([
        "OPTIMIZATION STEP: 1",
        "1 OT DIIS 0.15E+00 2.6E-6 -10.00000000 0.0",
        "RMS gradient = 2.6E-6",
        "Total charge density on r-space grids: 2.4E-8",
        "outer SCF loop FAILED to converge",
    ])
    report = inspect_cp2k_runtime_health(output)
    assert report.pathology_code == "OT_OUTER_SCF_EXHAUSTED"
    assert report.status == "ABORT_AND_REMEDIATE"
    assert report.metrics["rms_gradient_ha_bohr"] == pytest.approx(2.6e-6)

    first = plan_cp2k_remediation(report, {}, attempt_index=0)
    assert first["decision"] == "APPLY_RUNTIME_POLICY_OVERRIDE"
    assert first["parameter_diff"] == {"solver": "OT", "outer_scf_max_scf": 50}
    assert first["restart_directive"]["preferred_artifact_role"] == "wfn"
    assert first["restart_directive"]["prefer_existing_wfn"] is True
    repaired = apply_cp2k_runtime_overrides(_deck(), first["parameter_diff"])
    assert "&OT" in repaired and "&DIAGONALIZATION" not in repaired
    assert "&MIXING" not in repaired and "MAX_SCF 50" in repaired

    second = plan_cp2k_remediation(report, {}, attempt_index=1)
    assert second["parameter_diff"] == {
        "solver": "OT", "outer_scf_max_scf": 80,
        "linesearch": "3PNT", "energy_gap": 0.05,
    }
    repaired_second = apply_cp2k_runtime_overrides(_deck(), second["parameter_diff"])
    assert "&OT" in repaired_second and "&DIAGONALIZATION" not in repaired_second
    assert "&MIXING" not in repaired_second and "MAX_SCF 80" in repaired_second
    assert "LINESEARCH 3PNT" in repaired_second
    assert "ENERGY_GAP 0.05" in repaired_second


def test_large_and_multi_transition_metal_ot_systems_get_larger_outer_scf_default():
    large = cp2k_input_policy.resolve_scf_strategy(
        {"system_type": "molecule", "atom_count": 60}, {}
    )
    metal_rich = cp2k_input_policy.resolve_scf_strategy(
        {"system_type": "molecule", "elements": {"Cu": 2}}, {}
    )
    small = cp2k_input_policy.resolve_scf_strategy(
        {"system_type": "molecule", "atom_count": 12}, {}
    )
    assert large["outer_scf_max_scf"] == 50
    assert metal_rich["outer_scf_max_scf"] == 50
    assert small["outer_scf_max_scf"] == 20
    large_deck, _ = cp2k_input_policy.ensure_ot_solver(_deck(), large)
    assert "MAX_SCF 50" in large_deck


@pytest.mark.parametrize("output", [
    "SCF residual became NaN",
    "Infinity detected in density matrix",
    "Cholesky decompose failed in overlap matrix",
])
def test_non_finite_and_cholesky_markers_are_terminal(output):
    report = inspect_cp2k_runtime_health(output)
    assert report.status == "FAILED_TERMINAL"
    assert report.pathology_code == "SCF_NUMERICAL_EXPLOSION"
    assert report.recommended_action == "STOP_AND_ESCALATE"


def test_adjacent_energy_jump_above_50_ha_is_numerical_explosion():
    report = inspect_cp2k_runtime_health("\n".join([_energy(-20.0), _energy(31.0)]))
    assert report.pathology_code == "SCF_NUMERICAL_EXPLOSION"
    assert report.status == "FAILED_TERMINAL"
    assert report.recommended_action == "STOP_AND_ESCALATE"
    assert report.metrics["energy_jump_ha"] == 51.0


def test_geo_opt_stall_counts_distinct_geometry_steps_when_step_markers_exist():
    repeated_same_step = ["OPTIMIZATION STEP: 1"] + [
        f"Max. gradient = {0.08 + index * 0.0001:.6f} (a.u.)"
        for index in range(20)
    ]
    assert inspect_cp2k_runtime_health("\n".join(repeated_same_step)).pathology_code is None

    distinct_steps = []
    for index in range(15):
        distinct_steps.extend([
            f"OPTIMIZATION STEP: {index + 1}",
            f"Max. gradient = {0.08 + index * 0.0001:.6f} (a.u.)",
        ])
    assert inspect_cp2k_runtime_health("\n".join(distinct_steps)).pathology_code == "GEO_OPT_STALL"


def test_geo_opt_stall_and_spin_collapse_are_warning_only():
    force_output = "\n".join(
        f"Max. gradient = {0.08 + index * 0.0001:.6f} (a.u.)" for index in range(15)
    )
    force = inspect_cp2k_runtime_health(force_output)
    assert force.pathology_code == "GEO_OPT_STALL"
    assert force.status == "WARNING"

    spin_output = "UKS .TRUE.\nSCF run converged in 12 steps\nTotal magnetization : 0.02"
    spin = inspect_cp2k_runtime_health(spin_output, expected_multiplicity=3, has_bs=True)
    assert spin.pathology_code == "SPIN_COLLAPSE_WARNING"
    assert spin.status == "WARNING"


def test_broken_symmetry_spin_check_uses_declared_multiplicity_without_uks_echo():
    output = "SCF run converged in 10 steps\nTotal magnetization : 1.0"
    report = inspect_cp2k_runtime_health(
        output, expected_multiplicity=3, has_bs=True
    )
    assert report.pathology_code == "SPIN_COLLAPSE_WARNING"
    assert report.metrics["expected_spin_density"] == 2.0
    assert report.metrics["uks_detected"] is True


def test_soft_walltime_timeout_resumes_without_consuming_retry_budget():
    output = "\n".join([
        "*** GEO run terminated - exceeded requested execution time: 1200.000 seconds.",
        "*** Execution time now: 1200.010 seconds.",
        "Writing restart file",
    ])
    report = inspect_cp2k_runtime_health(output)
    plan = plan_cp2k_remediation(report, {}, attempt_index=0, max_auto_remediations=2)
    assert report.pathology_code == "SOFT_WALLTIME_TIMEOUT"
    assert report.status == "SOFT_TIMEOUT_RESUME"
    assert plan["decision"] == "RESUME_FROM_RESTART"
    assert plan["consumes_retry_budget"] is False
    assert isinstance(plan["audit_record"], RemediationAuditRecord)
    assert json.loads(json.dumps(plan))["audit_record"]["decision"] == "RESUME_FROM_RESTART"


@pytest.mark.parametrize("pathology,level_one,level_two", [
    (
        "RSPACE_CHARGE_LEAKAGE",
        {"solver": "OT", "preconditioner": "FULL_SINGLE_INVERSE",
         "energy_gap": 0.05, "linesearch": "3PNT", "outer_scf_max_scf": 40},
        {"solver": "DIAGONALIZATION", "smear_temperature_k": 300,
         "broyden_alpha": 0.1, "broyden_beta": 1.5, "nbroyden": 8},
    ),
    (
        "SCF_CHARGE_SLOSHING",
        {"solver": "DIAGONALIZATION", "broyden_alpha": 0.1,
         "broyden_beta": 1.5, "nbroyden": 8, "smear_temperature_k": 600,
         "added_mos": 150, "max_scf": 300},
        {"solver": "DIAGONALIZATION", "broyden_alpha": 0.05,
         "broyden_beta": 1.5, "nbroyden": 8, "smear_temperature_k": 1000,
         "added_mos": 200},
    ),
])
def test_two_level_escalation_ladders(pathology, level_one, level_two):
    report = {
        "pathology_code": pathology, "job_id": "synthetic-job",
        "evidence_lines": ["12: synthetic evidence"],
    }
    first = plan_cp2k_remediation(report, {}, attempt_index=0)
    second = plan_cp2k_remediation(report, {}, attempt_index=1)
    assert first["decision"] == second["decision"] == "APPLY_RUNTIME_POLICY_OVERRIDE"
    assert first["parameter_diff"] == level_one
    assert second["parameter_diff"] == level_two
    assert first["consumes_retry_budget"] is True
    assert first["audit_record"]["job_id"] == "synthetic-job"
    assert first["audit_record"]["evidence_lines"] == ["12: synthetic evidence"]


def test_automatic_remediation_cap_cannot_be_raised_above_two():
    with pytest.raises(ValueError, match="hard cap of 2"):
        plan_cp2k_remediation(
            {"pathology_code": "SOFT_WALLTIME_TIMEOUT", "evidence_lines": []},
            {}, attempt_index=2, max_auto_remediations=3,
        )


def test_attempt_index_two_is_a_hard_fuse_for_every_action():
    for code in ("RSPACE_CHARGE_LEAKAGE", "SOFT_WALLTIME_TIMEOUT",
                 "OT_OUTER_SCF_EXHAUSTED", None):
        plan = plan_cp2k_remediation(
            {"pathology_code": code, "evidence_lines": []}, {},
            attempt_index=2, max_auto_remediations=2,
        )
        assert plan["decision"] == "STOP_AND_ESCALATE"
        assert plan["reason"] == "MAX_AUTO_REMEDIATIONS_REACHED"


def test_warning_and_terminal_numerical_failure_do_not_auto_retry():
    warning = plan_cp2k_remediation(
        {"pathology_code": "GEO_OPT_STALL", "evidence_lines": []}, {}
    )
    terminal = plan_cp2k_remediation(
        {"pathology_code": "SCF_NUMERICAL_EXPLOSION", "evidence_lines": []}, {}
    )
    assert warning["decision"] == "WARNING_ONLY"
    assert terminal["decision"] == "STOP_AND_ESCALATE"


def test_apply_cp2k_input_policy_accepts_runtime_overrides_without_changing_authorization():
    receipt = cp2k_input_policy.apply_cp2k_input_policy(
        _deck(), system={"atom_count": 3}, task_type="SP",
        runtime_overrides={"solver": "OT", "preconditioner": "FULL_SINGLE_INVERSE",
                           "energy_gap": 0.05, "linesearch": "3PNT"},
    )
    assert "runtime_overrides" in receipt
    assert receipt["execution_authorization"] == "NOT_GRANTED_BY_INPUT_POLICY"
    assert "PRECONDITIONER FULL_SINGLE_INVERSE" in receipt["deck"]


def test_runtime_overrides_replace_sections_and_are_idempotent():
    deck = _deck()
    ot = {
        "solver": "OT", "preconditioner": "FULL_SINGLE_INVERSE",
        "energy_gap": 0.05, "linesearch": "3PNT", "outer_scf_max_scf": 40,
    }
    once = apply_cp2k_runtime_overrides(deck, ot)
    twice = apply_cp2k_runtime_overrides(once, ot)
    assert twice == once
    assert once.count("&OT") == 1
    assert once.count("&OUTER_SCF") == 1
    assert "&DIAGONALIZATION" not in once
    assert "&MIXING" not in once
    assert "PRECONDITIONER FULL_SINGLE_INVERSE" in once
    assert "ENERGY_GAP 0.05" in once
    assert "LINESEARCH 3PNT" in once
    assert "MAX_SCF 40" in once
    assert "&MULLIKEN" in once and "&HIRSHFELD" in once

    diagonal = {
        "solver": "DIAGONALIZATION", "smear_temperature_k": 300,
        "broyden_alpha": 0.1, "broyden_beta": 1.5, "nbroyden": 8,
    }
    recovered = apply_cp2k_runtime_overrides(once, diagonal)
    assert apply_cp2k_runtime_overrides(recovered, diagonal) == recovered
    assert recovered.count("&DIAGONALIZATION") == 1
    assert recovered.count("&SMEAR") == 1
    assert recovered.count("&MIXING") == 1
    assert "&OT" not in recovered
    assert "ELECTRONIC_TEMPERATURE [K] 300" in recovered
    assert "ALPHA 0.1" in recovered
    assert "&MULLIKEN" in recovered and "&HIRSHFELD" in recovered


def test_sloshing_override_preserves_minimum_added_mos_and_replaces_blocks():
    overrides = {
        "solver": "DIAGONALIZATION", "broyden_alpha": 0.05,
        "broyden_beta": 1.5, "nbroyden": 8, "smear_temperature_k": 1000,
        "added_mos": 200, "max_scf": 300,
    }
    once = apply_cp2k_runtime_overrides(_deck(), overrides)
    assert apply_cp2k_runtime_overrides(once, overrides) == once
    assert once.count("&MIXING") == 1 and once.count("&SMEAR") == 1
    assert "MAX_SCF 300" in once and "ADDED_MOS 200" in once
    assert "ALPHA 0.05" in once and "BETA 1.5" in once and "NBROYDEN 8" in once


def test_unknown_and_contradictory_runtime_overrides_fail_closed():
    with pytest.raises(cp2k_input_policy.CP2KInputPolicyError):
        apply_cp2k_runtime_overrides(_deck(), {"solver": "OT", "smear_temperature_k": 300})
    with pytest.raises(cp2k_input_policy.CP2KInputPolicyError):
        apply_cp2k_runtime_overrides(_deck(), {"untrusted_parameter": 1})


def test_healthy_and_completed_states_are_distinct():
    completed = inspect_cp2k_runtime_health("SCF run converged in 9 steps\nPROGRAM ENDED AT 12:00:00")
    healthy = inspect_cp2k_runtime_health("SCF run converged in 9 steps")
    assert completed.status == "COMPLETED"
    assert healthy.status == "HEALTHY"


def test_cli_emits_structured_json(tmp_path, capsys):
    from pipeline_contracts.cli import main

    output_file = tmp_path / "synthetic.out"
    output_file.write_text(_rspace_output(), encoding="utf-8")
    exit_code = main([
        "inspect-cp2k-health", "--output-file", str(output_file),
        "--attempt-index", "0", "--max-remediations", "2", "--json",
    ])
    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert payload["health_report"]["pathology_code"] == "RSPACE_CHARGE_LEAKAGE"
    assert payload["remediation_plan"]["decision"] == "APPLY_RUNTIME_POLICY_OVERRIDE"
