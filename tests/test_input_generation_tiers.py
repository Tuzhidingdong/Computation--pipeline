from __future__ import annotations

import pytest

from pipeline_contracts.input_generation_tiers import (
    apply_cp2k_optimization_parameters,
    build_input_generation_tiers,
    resolve_input_generation_selection,
    validate_input_generation_overrides,
)


def _context(boundary="NONE", atom_count=13):
    return {
        "atom_count": atom_count,
        "elements": ["Cu"] * atom_count,
        "boundary_conditions": boundary,
        "center_coordinates": True,
        "system_type": "finite_cluster" if boundary == "NONE" else "periodic_bulk",
        "cell": {
            "a": 20.0, "b": 20.0, "c": 20.0,
            "alpha": 90.0, "beta": 90.0, "gamma": 90.0,
        },
        "positions": [[0.0, 0.0, 0.0], [2.0, 3.0, 4.0]],
        "base_parameters": {
            "cutoff_ry": 400,
            "rel_cutoff_ry": 60,
            "scf": {"method": "OT", "eps_scf": 1e-6, "max_scf": 100},
            "max_opt_steps": 200,
            "max_force_hartree_per_bohr": 4.5e-4,
        },
    }


def test_builds_three_deterministic_tiers_from_plan_and_structure():
    context = _context()
    tiers = build_input_generation_tiers(context)

    assert list(tiers["tiers"]) == ["Fast", "Balanced", "High-Accuracy"]
    assert tiers["system"]["atom_count"] == 13
    assert tiers["system"]["elements"] == ["Cu"]
    assert tiers["system"]["element_counts"] == {"Cu": 13}
    assert tiers["baseline_parameters"]["vacuum_margin_angstrom"] == 8.0
    assert tiers["tiers"]["Fast"]["parameters"]["cutoff_ry"] < 400
    assert tiers["tiers"]["Balanced"]["parameters"]["cutoff_ry"] == 400
    assert tiers["tiers"]["High-Accuracy"]["parameters"]["cutoff_ry"] > 400
    assert tiers["tiers"]["Fast"]["parameters"]["eps_scf"] > 1e-6
    assert tiers["tiers"]["High-Accuracy"]["parameters"]["eps_scf"] < 1e-6
    assert tiers["tiers"]["Balanced"]["recommended"] is True


def test_target_identity_is_preserved_in_tier_catalog_and_selection_record():
    context = _context()
    context["target_id"] = "target-001"
    catalog = build_input_generation_tiers(context)
    selection = resolve_input_generation_selection(
        catalog, "Balanced", {}, system_context=context,
    )
    assert catalog["system"]["target_id"] == "target-001"
    assert selection["system"]["target_id"] == "target-001"


def test_periodic_system_does_not_fabricate_vacuum_margin():
    tiers = build_input_generation_tiers(_context(boundary="XYZ"))
    assert tiers["system"]["system_type"] == "periodic_bulk"
    assert tiers["baseline_parameters"]["vacuum_margin_angstrom"] is None
    assert tiers["tiers"]["Balanced"]["parameters"]["vacuum_margin_angstrom"] is None


def test_missing_optimization_fields_remain_unresolved():
    context = _context()
    context["base_parameters"].pop("max_opt_steps")
    context["base_parameters"].pop("max_force_hartree_per_bohr")
    tier = build_input_generation_tiers(context)["tiers"]["Balanced"]
    assert tier["parameters"]["max_opt_steps"] is None
    assert tier["parameters"]["max_force_hartree_per_bohr"] is None
    assert len(tier["unresolved_fields"]) == 2


def test_explicit_overrides_are_recorded_and_applied_to_cell_and_scf():
    context = _context()
    tiers = build_input_generation_tiers(context)
    result = resolve_input_generation_selection(
        tiers,
        "Balanced",
        {"vacuum_margin_angstrom": 10.0, "cutoff_ry": 500, "eps_scf": 1e-7},
        system_context=context,
    )

    effective = result["effective_parameters"]
    assert result["overrides"] == {
        "vacuum_margin_angstrom": 10.0, "cutoff_ry": 500, "eps_scf": 1e-7,
    }
    assert effective["cell"]["a"] == 22.0
    assert effective["cell"]["b"] == 23.0
    assert effective["cell"]["c"] == 24.0
    assert effective["cutoff_ry"] == 500
    assert effective["eps_scf"] == 1e-7
    assert result["requires_scientific_revalidation"] is True
    assert result["scientific_approval"] == "NOT_GRANTED_BY_TIER_SELECTION"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"cutoff_ry": 10}, "within"),
        ({"rel_cutoff_ry": 1001}, "within"),
        ({"eps_scf": 0}, "within"),
        ({"max_scf": 10.5}, "integer"),
        ({"max_opt_steps": 6000}, "within"),
        ({"unknown_parameter": 1}, "unsupported"),
        ({"cutoff_ry": 50, "rel_cutoff_ry": 80}, "cannot exceed"),
        ({"vacuum_margin_angstrom": 10, "cell_a_angstrom": 30}, "conflicts"),
        ({"cell_a_angstrom": 7}, "less than 3.0 angstrom vacuum"),
    ],
)
def test_rejects_invalid_or_contradictory_parameter_overrides(overrides, message):
    context = _context()
    tiers = build_input_generation_tiers(context)
    with pytest.raises(ValueError, match=message):
        validate_input_generation_overrides(
            tiers["tiers"]["Balanced"], overrides, system_context=context,
        )


def test_periodic_box_rejects_vacuum_margin_override():
    context = _context(boundary="XYZ")
    tiers = build_input_generation_tiers(context)
    with pytest.raises(ValueError, match="non-periodic direction"):
        validate_input_generation_overrides(
            tiers["tiers"]["Balanced"], {"vacuum_margin_angstrom": 12.0},
            system_context=context,
        )


def test_optimization_overrides_patch_only_geo_opt_section():
    original = (
        "&MOTION\n"
        "  &GEO_OPT\n"
        "    OPTIMIZER BFGS\n"
        "  &END GEO_OPT\n"
        "&END MOTION\n"
    )
    patched = apply_cp2k_optimization_parameters(
        original,
        {"max_opt_steps": 300, "max_force_hartree_per_bohr": 2.25e-4},
    )
    assert "MAX_ITER 300" in patched
    assert "MAX_FORCE 0.000225" in patched
    assert "&END MOTION" in patched
    assert original != patched


def test_selection_record_is_reproducible_and_balanced_default_is_unchanged():
    context = _context()
    catalog = build_input_generation_tiers(context)
    first = resolve_input_generation_selection(
        catalog, "Balanced", {}, system_context=context,
    )
    second = resolve_input_generation_selection(
        catalog, "Balanced", {}, system_context=context,
    )
    assert first == second
    assert first["requires_scientific_revalidation"] is False
    assert first["execution_authorization"] == "NOT_GRANTED_BY_TIER_SELECTION"

def test_non_orthogonal_cell_does_not_claim_or_allow_axis_vacuum_override():
    context = _context()
    context["cell"]["gamma"] = 75.0
    tiers = build_input_generation_tiers(context)
    assert tiers["baseline_parameters"]["vacuum_margin_angstrom"] is None
    with pytest.raises(ValueError, match="orthogonal cell"):
        validate_input_generation_overrides(
            tiers["tiers"]["Balanced"], {"vacuum_margin_angstrom": 10.0},
            system_context=context,
        )


def test_selection_blocks_when_scientific_optimizer_limits_are_missing():
    context = _context()
    context["base_parameters"].pop("max_opt_steps")
    context["base_parameters"].pop("max_force_hartree_per_bohr")
    tiers = build_input_generation_tiers(context)
    with pytest.raises(ValueError, match="explicit max_opt_steps"):
        resolve_input_generation_selection(
            tiers, "Balanced", {}, system_context=context,
        )
    resolved = resolve_input_generation_selection(
        tiers, "Balanced",
        {"max_opt_steps": 250, "max_force_hartree_per_bohr": 4e-4},
        system_context=context,
    )
    assert resolved["unresolved_fields"] == []


def test_vacuum_margin_is_not_inferred_when_coordinates_are_not_centered():
    context = _context()
    context["center_coordinates"] = False
    tiers = build_input_generation_tiers(context)
    assert tiers["baseline_parameters"]["vacuum_margin_angstrom"] is None
    with pytest.raises(ValueError, match="center_coordinates=true"):
        validate_input_generation_overrides(
            tiers["tiers"]["Balanced"], {"vacuum_margin_angstrom": 10.0},
            system_context=context,
        )


def test_runtime_comparison_reports_atom_scale_and_boundary_without_fake_walltime():
    small = build_input_generation_tiers(_context(boundary="NONE", atom_count=13))
    runtime = small["tiers"]["Balanced"]["estimated_runtime"]
    assert "小型体系" in runtime["system_size_context"]
    assert "有限团簇" in runtime["boundary_context"]
    assert "不可估算" in runtime["absolute_estimate"]

    large = build_input_generation_tiers(_context(boundary="XYZ", atom_count=180))
    large_runtime = large["tiers"]["High-Accuracy"]["estimated_runtime"]
    assert "大型体系" in large_runtime["system_size_context"]
    assert "完全周期" in large_runtime["boundary_context"]
