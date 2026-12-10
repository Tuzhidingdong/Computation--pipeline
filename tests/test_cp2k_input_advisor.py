from __future__ import annotations

from copy import deepcopy

import pytest

from pipeline_contracts.cp2k_input_advisor import (
    audit_cp2k_draft,
    refine_cp2k_draft_once,
)
from pipeline_contracts.cp2k_coordinate_guard import (
    parse_cp2k_coordinates,
    validate_cp2k_coordinate_bounds,
)


def _geometry(symbols, positions):
    return {
        "elements": list(symbols),
        "positions": [list(point) for point in positions],
        "atom_count": len(symbols),
        "cell": {"a": 30.0, "b": 30.0, "c": 30.0, "alpha": 90.0, "beta": 90.0, "gamma": 90.0},
        "boundary_conditions": "NONE",
        "system_type": "finite_cluster",
        "charge": 0,
        "multiplicity": 1,
        # Explicit, source-backed large-gap evidence for the closed-shell
        # nonmetal molecule cases. The OT route must never infer this value.
        "band_gap_ev": 5.0,
        "center_coordinates": True,
    }


def _deck(*, include_smearing=False):
    smear = (
        "      &SMEAR ON\n"
        "        METHOD FERMI_DIRAC\n"
        "        ELECTRONIC_TEMPERATURE 300\n"
        "      &END SMEAR\n"
        if include_smearing else ""
    )
    return (
        "&GLOBAL\n"
        "  PROJECT advisor_regression\n"
        "  RUN_TYPE ENERGY\n"
        "&END GLOBAL\n"
        "&FORCE_EVAL\n"
        "  METHOD QS\n"
        "  &DFT\n"
        "    BASIS_SET_FILE_NAME BASIS_MOLOPT\n"
        "    POTENTIAL_FILE_NAME GTH_POTENTIALS\n"
        "    CUTOFF 500\n"
        "    REL_CUTOFF 60\n"
        "    &SCF\n"
        "      EPS_SCF 1.0E-6\n"
        "      &DIAGONALIZATION\n"
        "        ALGORITHM STANDARD\n"
        "      &END DIAGONALIZATION\n"
        f"{smear}"
        "    &END SCF\n"
        "    &POISSON\n"
        "      PERIODIC NONE\n"
        "      PSOLVER MT\n"
        "    &END POISSON\n"
        "  &END DFT\n"
        "  &SUBSYS\n"
        "    &CELL\n"
        "      ABC 30 30 30\n"
        "      PERIODIC NONE\n"
        "    &END CELL\n"
        "  &END SUBSYS\n"
        "&END FORCE_EVAL\n"
    )


def _resources():
    return {"total_mem_gb": 16.0, "mpi_ranks": 64}


def _advisor_failure_summary(result):
    def audit_summary(audit):
        if not isinstance(audit, dict):
            return None
        return {
            "status": audit.get("status"),
            "diagnostics": [
                {"code": item.get("code"), "severity": item.get("severity")}
                for item in audit.get("diagnostics", [])
            ],
            "revision_fields": [
                item.get("field") for item in audit.get("revision_advice", [])
            ],
        }
    return {
        "rewrite_summary": [
            str(item)[:180] for item in result.get("change_summary", [])
        ],
        "owner_options": [
            {
                "decision": item.get("decision"),
                "issue": str(item.get("issue", ""))[:180],
            }
            for item in result.get("owner_options", [])
        ],
        "audit_before": audit_summary(result.get("audit_before")),
        "audit_after": audit_summary(result.get("audit_after")),
        "cell": result.get("geometry", {}).get("cell") if isinstance(result.get("geometry"), dict) else None,
        "resources": result.get("resources"),
    }


def _assert_advisor_status(result, expected, label):
    if result.get("status") == expected:
        return
    audit = result.get("audit_after") or {}
    diagnostics = [
        {
            "code": item.get("code"),
            "severity": item.get("severity"),
            "metrics": item.get("metrics"),
            "message": str(item.get("message", ""))[:100],
        }
        for item in audit.get("diagnostics", [])
    ] if isinstance(audit, dict) else str(audit)
    owner = [
        {
            "decision": item.get("decision"),
            "issue": str(item.get("issue", ""))[:100],
        }
        for item in result.get("owner_options", [])
    ]
    draft = result.get("draft")
    if isinstance(draft, dict):
        draft = draft.get("input_text", draft.get("text", str(draft)))
    draft_text = str(draft)
    start = draft_text.find("&SCF")
    end = draft_text.find("&END SCF", start + 4) if start >= 0 else -1
    scf_excerpt = draft_text[start:end + len("&END SCF")] if start >= 0 and end >= 0 else "SCF block not found"
    raise AssertionError(
        f"{label}: status={result.get('status')}; "
        f"audit_after_status={audit.get('status') if isinstance(audit, dict) else audit}; "
        f"audit_after_diagnostics={diagnostics}; "
        f"audit_after_revision_fields={[item.get('field') for item in audit.get('revision_advice', [])] if isinstance(audit, dict) else []}; "
        f"owner={owner}; rewrite={result.get('change_summary')}; "
        f"scf={scf_excerpt[:700]}"
    )


def _run_case(symbols, positions, *, group_policy=None, include_smearing=False):
    return refine_cp2k_draft_once(
        _deck(include_smearing=include_smearing),
        _geometry(symbols, positions),
        _resources(),
        group_policy=group_policy,
    )


def _cell_from_deck(deck):
    import re

    match = re.search(r"(?im)^\s*ABC\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)", deck)
    assert match
    return [float(value) for value in match.groups()]


def test_h2_single_rewrite_compacts_box_reduces_ranks_and_switches_to_ot():
    result = _run_case(
        ["H", "H"],
        [[-0.37, 0.0, 0.0], [0.37, 0.0, 0.0]],
    )

    _assert_advisor_status(result, "PASS_AFTER_REWRITE", "H2 molecular OT rewrite")
    assert result["revision_count"] == 1
    assert result["audit_after"]["status"] == "PASS"
    cell = _cell_from_deck(result["draft"])
    assert all(12.0 <= value <= 15.0 for value in cell)
    assert result["resources"]["mpi_ranks"] == 9
    assert "&OT" in result["draft"]
    assert "&DIAGONALIZATION" not in result["draft"]
    scf_lines = [line.strip() for line in result["draft"].splitlines()]
    ot_end = scf_lines.index("&END OT")
    assert next(line for line in scf_lines[ot_end + 1:] if line) == "&OUTER_SCF"
    outer_end = scf_lines.index("&END OUTER_SCF")
    assert next(line for line in scf_lines[outer_end + 1:] if line) == "&END SCF"
    scf_end = scf_lines.index("&END SCF")
    assert next(line for line in scf_lines[scf_end + 1:] if line) == "&POISSON"
    assert result["audit_before"]["metrics"]["mt_fft_volume_factor"] == 8
    assert result["audit_before"]["metrics"]["fft_grid_points"] == 8 * result["audit_before"]["metrics"]["base_grid_points"]


def test_h2cco_independent_small_molecule_single_rewrite_switches_to_ot():
    positions = [
        [-1.9, 0.0, 0.0],
        [-0.7, 0.0, 0.0],
        [0.6, 0.0, 0.0],
        [1.8, 0.0, 0.0],
        [-2.5, 0.8, 0.0],
    ]
    result = _run_case(["H", "C", "C", "O", "H"], positions)

    _assert_advisor_status(result, "PASS_AFTER_REWRITE", "CP2K advisor rewrite")
    assert result["revision_count"] == 1
    assert result["audit_after"]["status"] == "PASS"
    assert all(12.0 <= value <= 15.0 for value in _cell_from_deck(result["draft"]))
    assert result["resources"]["mpi_ranks"] == 9
    assert "&OT" in result["draft"]
    assert "&DIAGONALIZATION" not in result["draft"]


def test_h2cco_in_locked_comparison_group_uses_variational_equivalent_ot():
    # A compact, representative H2CCO geometry with a 4.3 Å effective molecular extent.
    positions = [
        [-1.9, 0.0, 0.0],
        [-0.7, 0.0, 0.0],
        [0.6, 0.0, 0.0],
        [1.8, 0.0, 0.0],
        [-2.5, 0.8, 0.0],
    ]
    policy = {
        "comparison_group": "Cu13 adsorption-energy set",
        "locked_solver": "DIAGONALIZATION",
        "locked_smearing": True,
        "reason": "All group members must retain the same SCF solver and occupation protocol.",
    }
    result = _run_case(
        ["H", "C", "C", "O", "H"],
        positions,
        group_policy=policy,
        include_smearing=True,
    )

    assert result["status"] == "PASS_AFTER_REWRITE"
    assert result["revision_count"] == 1
    assert result["audit_after"]["status"] == "PASS"
    cell = _cell_from_deck(result["draft"])
    assert all(12.0 <= value <= 15.0 for value in cell)
    assert result["resources"]["mpi_ranks"] == 9
    assert "&OT" in result["draft"]
    # Explicit OT minimizers are frozen input settings; fill only missing defaults.
    assert "MINIMIZER CG" in result["draft"]
    assert "PRECONDITIONER FULL_ALL" in result["draft"]
    assert "&OUTER_SCF" in result["draft"]
    assert "&DIAGONALIZATION" not in result["draft"]
    assert "&SMEAR" not in result["draft"]
    assert "ADDED_MOS" not in result["draft"]
    assert any(item["code"] == "VARIATIONAL_EQUIVALENT_CLOSED_SHELL_OT" for item in result["audit_before"]["diagnostics"])


def test_small_system_advisor_uses_square_mpi_counts_within_total_task_ceiling():
    h2_audit = audit_cp2k_draft(
        _deck(), _geometry(["H", "H"], [[-0.37, 0, 0], [0.37, 0, 0]]),
        {"total_mem_gb": 64, "mpi_ranks": 64},
    )
    h2_target = next(
        item["target_value"] for item in h2_audit["revision_advice"]
        if item["diagnostic_code"] == "MPI_OVERSUBSCRIBED_FOR_SMALL_SYSTEM"
    )
    assert h2_target == 9
    assert h2_target * 1 <= 64

    seven_positions = [[float(index), 0.0, 0.0] for index in range(7)]
    seven_geometry = _geometry(["H"] * 7, seven_positions)
    standard_audit = audit_cp2k_draft(
        _deck(), seven_geometry,
        {"total_mem_gb": 64, "mpi_ranks": 64, "cpus_per_task": 1},
    )
    standard_target = next(
        item["target_value"] for item in standard_audit["revision_advice"]
        if item["diagnostic_code"] == "MPI_OVERSUBSCRIBED_FOR_SMALL_SYSTEM"
    )
    assert standard_target == 16
    assert standard_target * 1 <= 64

    capped_audit = audit_cp2k_draft(
        _deck(), seven_geometry,
        {"total_mem_gb": 64, "mpi_ranks": 64, "cpus_per_task": 8},
    )
    capped_target = next(
        item["target_value"] for item in capped_audit["revision_advice"]
        if item["diagnostic_code"] == "MPI_OVERSUBSCRIBED_FOR_SMALL_SYSTEM"
    )
    assert capped_target == 4
    assert capped_target * 8 <= 64


def test_grid_audit_reports_exact_mt_x8_complex_fft_memory_and_rank_headroom():
    audit = audit_cp2k_draft(
        _deck(),
        _geometry(["H", "H"], [[-0.37, 0, 0], [0.37, 0, 0]]),
        _resources(),
    )
    metrics = audit["metrics"]

    assert metrics["grid_spacing_angstrom"] > 0
    assert metrics["fft_grid_points"] == metrics["base_grid_points"] * 8
    assert metrics["fft_array_gb_global"] == pytest.approx(
        metrics["fft_grid_points"] * 16 / 1_000_000_000, rel=1e-6
    )
    assert metrics["available_mem_gb_per_rank"] == pytest.approx(0.25)
    assert any(item["code"] == "LOW_MEMORY_PER_MPI_RANK" for item in audit["diagnostics"])


def test_solver_lock_alone_does_not_disable_closed_shell_molecular_ot():
    policy = {"locked": {"scf_solver": "DIAGONALIZATION", "smearing": True}}
    audit = audit_cp2k_draft(
        _deck(include_smearing=True),
        _geometry(["H", "H"], [[-0.37, 0, 0], [0.37, 0, 0]]),
        _resources(),
        group_policy=policy,
    )
    assert any(item["field"] == "scf.solver" and item["target_value"] == "OT" for item in audit["revision_advice"])
    assert any(item["code"] == "VARIATIONAL_EQUIVALENT_CLOSED_SHELL_OT" for item in audit["diagnostics"])


def test_rewriter_is_invoked_at_most_once_and_failure_becomes_owner_decision():
    calls = []

    def broken_rewriter(draft, revision_advice):
        calls.append(list(revision_advice))
        raise RuntimeError("simulated rewrite failure")

    result = refine_cp2k_draft_once(
        _deck(),
        _geometry(["H", "H"], [[-0.37, 0, 0], [0.37, 0, 0]]),
        _resources(),
        rewriter=broken_rewriter,
    )
    assert len(calls) == 1
    assert result["revision_count"] == 1
    assert result["status"] == "NEEDS_OWNER_DECISION"
    assert result["owner_options"]


def test_custom_rewriter_can_return_revised_deck_and_resources():
    calls = []

    def rewriter(draft, geometry, resources, revision_advice, group_policy=None):
        calls.append(1)
        return {
            "draft": draft.replace("ABC 30 30 30", "ABC 12 12 12"),
            "resources": {**resources, "mpi_ranks": 8},
            "geometry": {**geometry, "cell": {"a": 12, "b": 12, "c": 12}},
        }

    result = refine_cp2k_draft_once(
        _deck(),
        _geometry(["H", "H"], [[-0.37, 0, 0], [0.37, 0, 0]]),
        _resources(),
        rewriter=rewriter,
    )
    assert len(calls) == 1
    # This custom rewriter deliberately leaves the solver unchanged, so the second audit
    # remains unresolved and the owner receives an explicit decision state.
    assert result["status"] == "NEEDS_OWNER_DECISION"
    assert result["audit_after"]["status"] == "REVISION_REQUIRED"


def test_already_clean_input_passes_without_calling_rewriter():
    clean_deck = _deck().replace("ABC 30 30 30", "ABC 12 12 12")
    clean_deck = clean_deck.replace(
        "      &DIAGONALIZATION\n"
        "        ALGORITHM STANDARD\n"
        "      &END DIAGONALIZATION\n",
        "      &OT\n"
        "        MINIMIZER DIIS\n"
        "        PRECONDITIONER FULL_ALL\n"
        "      &END OT\n"
        "      &OUTER_SCF\n"
        "        EPS_SCF 1.0E-6\n"
        "        MAX_SCF 20\n"
        "      &END OUTER_SCF\n",
    )
    clean_deck = clean_deck.replace(
        "  &SUBSYS\n",
        "  &SUBSYS\n    &TOPOLOGY\n      &CENTER_COORDINATES\n      &END CENTER_COORDINATES\n    &END TOPOLOGY\n",
    )
    calls = []

    def rewriter(**kwargs):
        calls.append(kwargs)
        return kwargs["draft"]

    clean_geometry = _geometry(["H", "H"], [[5.63, 6.0, 6.0], [6.37, 6.0, 6.0]])
    clean_geometry["cell"] = {"a": 12.0, "b": 12.0, "c": 12.0}
    result = refine_cp2k_draft_once(
        clean_deck,
        clean_geometry,
        {"total_mem_gb": 128, "mpi_ranks": 8},
        rewriter=rewriter,
    )
    _assert_advisor_status(result, "PASS", "already clean CP2K input")
    assert result["revision_count"] == 0
    assert calls == []


def test_large_system_memory_pressure_returns_owner_options_not_exception():
    geometry = _geometry(["Cu"] * 13, [[float(index), 0.0, 0.0] for index in range(13)])
    geometry["system_type"] = "finite_cluster"
    deck = _deck().replace("&DIAGONALIZATION", "&OT").replace("&END DIAGONALIZATION", "&END OT")
    result = refine_cp2k_draft_once(
        deck,
        geometry,
        {"total_mem_gb": 2.0, "mpi_ranks": 64},
        group_policy={"locked_solver": "OT"},
    )
    assert result["status"] == "NEEDS_OWNER_DECISION"
    assert result["owner_options"]
    assert result["revision_count"] <= 1


def test_geometry_mapping_draft_is_preserved_and_revised_copy_is_returned():
    original = {"input_text": _deck(), "metadata": {"source": "builder"}}
    original_copy = deepcopy(original)
    result = refine_cp2k_draft_once(
        original,
        _geometry(["H", "H"], [[-0.37, 0, 0], [0.37, 0, 0]]),
        _resources(),
    )
    _assert_advisor_status(result, "PASS_AFTER_REWRITE", "geometry mapping rewrite")
    assert result["draft"]["metadata"] == {"source": "builder"}
    assert "ABC 30 30 30" in original["input_text"]
    assert original == original_copy


def test_strict_diagonalization_opt_in_preserves_smearing_and_adds_added_mos():
    policy = {
        "locked": {"scf_solver": "DIAGONALIZATION", "smearing": True},
        "strict_diagonalization": True,
    }
    result = _run_case(
        ["H", "H"],
        [[-0.37, 0, 0], [0.37, 0, 0]],
        group_policy=policy,
        include_smearing=True,
    )
    assert result["status"] == "PASS_AFTER_REWRITE"
    assert "&DIAGONALIZATION" in result["draft"]
    assert "&OT" not in result["draft"]
    assert "&SMEAR ON" in result["draft"]
    assert "ADDED_MOS 100" in result["draft"]


def test_strict_diagonalization_without_smearing_does_not_add_metallic_occupations():
    result = _run_case(
        ["H", "H"],
        [[-0.37, 0, 0], [0.37, 0, 0]],
        group_policy={"strict_diagonalization": True},
        include_smearing=False,
    )
    assert result["status"] == "PASS_AFTER_REWRITE"
    assert "&DIAGONALIZATION" in result["draft"]
    assert "&OT" not in result["draft"]
    assert "&SMEAR" not in result["draft"]
    assert "ADDED_MOS" not in result["draft"]


def test_shrinking_30_angstrom_cell_centers_real_coord_block_and_adds_topology():
    deck = _deck().replace(
        "  &END SUBSYS\n",
        "    &COORD\n"
        "      H 15.35 15.0 15.0\n"
        "      H 15.65 15.0 15.0\n"
        "    &END COORD\n"
        "  &END SUBSYS\n",
    )
    geometry = _geometry(["H", "H"], [[15.35, 15.0, 15.0], [15.65, 15.0, 15.0]])
    result = refine_cp2k_draft_once(deck, geometry, {"total_mem_gb": 128, "mpi_ranks": 8})
    assert result["status"] == "PASS_AFTER_REWRITE"
    assert "ABC 12 12 12" in result["draft"]
    assert "&TOPOLOGY" in result["draft"]
    assert "&CENTER_COORDINATES" in result["draft"]
    deck_lines = [line.strip() for line in result["draft"].splitlines()]
    coord_end = deck_lines.index("&END COORD")
    assert next(line for line in deck_lines[coord_end + 1:] if line) == "&TOPOLOGY"
    topology_end = deck_lines.index("&END TOPOLOGY")
    assert next(line for line in deck_lines[topology_end + 1:] if line) == "&END SUBSYS"
    coords = parse_cp2k_coordinates(result["draft"])
    assert len(coords) == 2
    assert [sum(point[axis] for point in coords) / len(coords) for axis in range(3)] == pytest.approx([6.0, 6.0, 6.0])
    receipt = validate_cp2k_coordinate_bounds(result["draft"])
    assert receipt["status"] == "PASS", receipt


def test_12_angstrom_cell_out_of_bounds_atom_is_detected_and_recentered():
    deck = _deck().replace("ABC 30 30 30", "ABC 12 12 12").replace(
        "  &END SUBSYS\n",
        "    &COORD\n      H 15.35 15.0 15.0\n      H 15.65 15.0 15.0\n    &END COORD\n  &END SUBSYS\n",
    )
    before = validate_cp2k_coordinate_bounds(deck)
    assert before["status"] == "FAIL"
    result = refine_cp2k_draft_once(
        deck,
        _geometry(["H", "H"], [[15.35, 15.0, 15.0], [15.65, 15.0, 15.0]]),
        {"total_mem_gb": 128, "mpi_ranks": 8},
    )
    assert result["status"] == "PASS_AFTER_REWRITE"
    assert validate_cp2k_coordinate_bounds(result["draft"])["status"] == "PASS"


def test_metallic_smearing_without_added_mos_is_rewritten_with_safe_default():
    geometry = _geometry(["Cu"] * 13, [[float(i), 0.0, 0.0] for i in range(13)])
    geometry["system_type"] = "finite_cluster"
    result = refine_cp2k_draft_once(
        _deck(include_smearing=True),
        geometry,
        {"total_mem_gb": 128, "mpi_ranks": 16},
    )
    assert result["status"] == "PASS_AFTER_REWRITE"
    assert "&DIAGONALIZATION" in result["draft"]
    assert "&SMEAR ON" in result["draft"]
    assert "ADDED_MOS 100" in result["draft"]


def test_metallic_ot_without_smearing_is_routed_to_diagonalization_smear_and_added_mos():
    geometry = _geometry(["Cu"] * 13, [[float(i), 0.0, 0.0] for i in range(13)])
    geometry["system_type"] = "finite_cluster"
    source = _deck(include_smearing=False).replace(
        "      &DIAGONALIZATION\n"
        "        ALGORITHM STANDARD\n"
        "      &END DIAGONALIZATION\n",
        "      &OT\n"
        "        MINIMIZER DIIS\n"
        "        PRECONDITIONER FULL_ALL\n"
        "      &END OT\n",
    )
    result = refine_cp2k_draft_once(
        source,
        geometry,
        {"total_mem_gb": 128, "mpi_ranks": 16},
    )
    assert result["status"] == "PASS_AFTER_REWRITE"
    assert "&DIAGONALIZATION" in result["draft"]
    assert "&OT" not in result["draft"]
    assert "&SMEAR ON" in result["draft"]
    assert "METHOD FERMI_DIRAC" in result["draft"]
    assert "ADDED_MOS 100" in result["draft"]


def test_already_ot_closed_shell_deck_removes_smearing_and_preserves_explicit_ot():
    geometry = _geometry(["H", "H"], [[5.8, 6.0, 6.0], [6.2, 6.0, 6.0]])
    geometry["cell"] = {"a": 12.0, "b": 12.0, "c": 12.0}
    geometry["boundary_conditions"] = "NONE"
    deck = _deck(include_smearing=True).replace(
        "      &DIAGONALIZATION\n"
        "        ALGORITHM STANDARD\n"
        "      &END DIAGONALIZATION\n",
        "      &OT\n"
        "        MINIMIZER CG\n"
        "      &END OT\n",
    )
    result = refine_cp2k_draft_once(
        deck,
        geometry,
        {"total_mem_gb": 64, "mpi_ranks": 8},
    )
    assert result["status"] == "PASS_AFTER_REWRITE"
    assert "&OT" in result["draft"]
    assert "MINIMIZER DIIS" in result["draft"]
    assert "PRECONDITIONER FULL_ALL" in result["draft"]
    assert "&OUTER_SCF" in result["draft"]
    scf_lines = [line.strip() for line in result["draft"].splitlines()]
    ot_end = scf_lines.index("&END OT")
    assert next(line for line in scf_lines[ot_end + 1:] if line) == "&OUTER_SCF"
    outer_end = scf_lines.index("&END OUTER_SCF")
    assert next(line for line in scf_lines[outer_end + 1:] if line) == "&END SCF"
    scf_end = scf_lines.index("&END SCF")
    assert next(line for line in scf_lines[scf_end + 1:] if line) == "&POISSON"
    assert "&SMEAR" not in result["draft"]
    assert "ADDED_MOS" not in result["draft"]


def test_energy_single_point_does_not_request_coordinate_centering():
    geometry = _geometry(["H", "H"], [[9.63, 10.0, 10.0], [10.37, 10.0, 10.0]])
    audit = audit_cp2k_draft(_deck(), geometry, _resources(), task_type="ENERGY")

    revision_fields = {item["field"] for item in audit["revision_advice"]}
    diagnostic_codes = {item["code"] for item in audit["diagnostics"]}
    assert "subsys.topology.center_coordinates" not in revision_fields
    assert "geometry.center_coordinates" not in revision_fields
    assert "NONPERIODIC_TOPOLOGY_CENTERING_MISSING" not in diagnostic_codes


def test_energy_out_of_cell_coordinates_require_owner_review_without_translation():
    geometry = _geometry(["H", "H"], [[1.0, 1.0, 1.0], [7.0, 7.0, 7.0]])
    geometry["cell"] = {
        "a": 8.0, "b": 8.0, "c": 8.0,
        "alpha": 90.0, "beta": 90.0, "gamma": 90.0,
    }
    deck = _deck().replace(
        "  &SUBSYS\n",
        "  &SUBSYS\n    &COORD\n      H 1.0 1.0 1.0\n      H 7.0 7.0 7.0\n    &END COORD\n",
    )
    result = refine_cp2k_draft_once(
        deck, geometry, _resources(), task_type="ENERGY",
    )

    assert result["status"] == "NEEDS_OWNER_DECISION"
    codes = {item["code"] for item in result["audit_before"]["diagnostics"]}
    assert "ENERGY_COORDINATES_OUTSIDE_CELL" in codes
    assert "geometry.center_coordinates" not in {
        item["field"] for item in result["audit_before"]["revision_advice"]
    }
    assert "H 1.0 1.0 1.0" in result["draft"]
    assert "H 7.0 7.0 7.0" in result["draft"]


def test_energy_task_type_does_not_override_vibrational_analysis_deck():
    geometry = _geometry(["H", "H"], [[1.0, 1.0, 1.0], [15.0, 15.0, 15.0]])
    deck = _deck().replace(
        "RUN_TYPE ENERGY",
        "RUN_TYPE VIBRATIONAL_ANALYSIS",
    )
    deck = deck.replace(
        "&END FORCE_EVAL",
        "&END FORCE_EVAL\n&VIBRATIONAL_ANALYSIS\n&END VIBRATIONAL_ANALYSIS",
    )

    audit = audit_cp2k_draft(
        deck, geometry, _resources(), task_type="ENERGY",
    )

    codes = {item["code"] for item in audit["diagnostics"]}
    assert "ENERGY_COORDINATES_OUTSIDE_CELL" not in codes
    assert "NONPERIODIC_TOPOLOGY_CENTERING_MISSING" in codes
