from __future__ import annotations

from copy import deepcopy

import pytest

from pipeline_contracts.scientific_planning.finite_cluster_parameter_engine import (
    MAGIC_NUMBER_SIZE_POLICY_V1,
    FiniteClusterIntentAdapter,
    ParameterCandidateIntegrityError,
    ParameterEngineInputError,
    ParentArtifactRef,
    SizeEnumerationPolicy,
    SourceBoundValue,
    assert_candidate_not_builder_ready,
    build_finite_cluster_parameter_candidates,
    validate_finite_cluster_parameter_candidate_set,
)

ASE_LIMITS = {
    "max_icosahedron_shells": 4,
    "max_decahedron_p": 2,
    "max_decahedron_q": 2,
    "max_decahedron_r": 0,
    "max_octahedron_length": 5,
    "max_octahedron_cutoff": 2,
    "max_candidates": 64,
    "max_constructor_calls": 64,
    "max_target_atoms": 1000,
}


def evidence(name: str, char: str) -> dict:
    return {
        "evidence_id": f"SYNTHETIC_TEST-{name}",
        "source_sha256": char * 64,
        "locator": {"kind": "paragraph", "value": f"paragraph-{name}"},
    }


def claim(value, name: str, char: str, *, unit=None) -> SourceBoundValue:
    return SourceBoundValue(
        value=value,
        evidence_ref=evidence(name, char),
        source_field=name,
        unit=unit,
    )


def parent_refs():
    return ParentArtifactRef("COMPONENT_PLAN", "component-plan-synthetic", "f" * 64),


def make_intent(**kwargs) -> FiniteClusterIntentAdapter:
    return FiniteClusterIntentAdapter(
        component_plan_ref=parent_refs()[0],
        **kwargs,
    )


def build(intent: FiniteClusterIntentAdapter, **kwargs):
    return build_finite_cluster_parameter_candidates(
        intent,
        ase_limits=ASE_LIMITS,
        **kwargs,
    )


def test_explicit_cu13_parses_and_returns_all_count_matching_shapes():
    result = build(make_intent(formula=claim("Cu13", "cu13-formula", "a")))

    assert result["status"] == "CANDIDATES_READY"
    assert result["source_composition"]["formula_literal"] == "Cu13"
    assert result["source_composition"]["element"] == "Cu"
    assert result["source_composition"]["source_atom_count"] == 13
    assert result["source_composition"]["source_atom_count_provenance"]["source_kind"] == "EVIDENCE_REF"
    assert result["candidate_selection"] == {"status": "NOT_SELECTED", "selected_candidate_ids": []}
    assert result["generation"]["llm_calls"] == 0
    assert result["generation"]["builder_invoked"] is False
    assert result["generation"]["coordinates_generated"] is False

    constructors = {row["constructor_shape"] for row in result["geometry_candidates"]}
    assert "icosahedron" in constructors
    assert "octahedron" in constructors
    assert all(row["actual_atom_count"] == row["atom_count"] == 13 for row in result["geometry_candidates"])
    validate_finite_cluster_parameter_candidate_set(result)


def test_missing_count_requires_an_explicit_versioned_size_policy():
    intent = make_intent(element=claim("Cu", "cu-element", "b"))
    result = build(intent)

    assert result["status"] == "PENDING_ATOM_COUNT"
    assert result["size_candidates"] == []
    assert result["geometry_candidates"] == []
    assert any(row["field_path"] == "atom_count" for row in result["unresolved_slots"])


def test_magic_number_policy_emits_only_policy_provenance_not_evidence_refs():
    intent = make_intent(element=claim("Cu", "cu-element-policy", "c"))
    result = build(intent, size_enumeration_policy=MAGIC_NUMBER_SIZE_POLICY_V1)

    assert [row["atom_count"] for row in result["size_candidates"]] == [13, 38, 55]
    assert result["size_enumeration_policy"]["policy_id"] == "finite_cluster_magic_number_sizes"
    for row in result["size_candidates"]:
        assert row["provenance"]["source_kind"] == "ENUMERATION_POLICY"
        assert row["provenance"]["evidence_ref"] is None
    for row in result["geometry_candidates"]:
        assert row["atom_count_provenance"]["source_kind"] == "ENUMERATION_POLICY"
        assert row["atom_count_provenance"]["evidence_ref"] is None
        assert row["formula_hypothesis"] == f"Cu{row['atom_count']}"
    assert not any(
        ref["evidence_id"].startswith("ENGINE_INTERNAL")
        for ref in result["source_composition"]["source_evidence_refs"]
    )
    validate_finite_cluster_parameter_candidate_set(result)


def test_element_only_formula_and_separate_source_count_preserve_both_sources():
    intent = make_intent(
        formula=claim("Cu", "cu-element-formula", "d"),
        atom_count=claim(13, "cu-count", "e"),
    )
    result = build(intent)

    assert result["source_composition"]["formula_literal"] == "Cu"
    assert result["source_composition"]["source_atom_count"] == 13
    assert result["source_composition"]["source_atom_count_provenance"]["evidence_ref_id"] == (
        "SYNTHETIC_TEST-cu-count"
    )
    assert {row["formula_hypothesis"] for row in result["geometry_candidates"]} == {"Cu13"}
    assert {
        ref["evidence_id"] for ref in result["source_composition"]["source_evidence_refs"]
    } == {"SYNTHETIC_TEST-cu-element-formula", "SYNTHETIC_TEST-cu-count"}


def test_formula_count_conflict_is_rejected():
    intent = make_intent(
        formula=claim("Cu13", "cu13-formula-conflict", "a"),
        atom_count=claim(14, "cu-count-conflict", "b"),
    )
    with pytest.raises(ParameterEngineInputError, match="conflicts"):
        build(intent)


def test_missing_shape_retains_all_applicable_geometry_families_without_selection():
    result = build(make_intent(formula=claim("Cu13", "cu13-all-shapes", "a")))

    assert result["source_composition"]["alloy_site_ordering"]["status"] == "UNRESOLVED"
    assert result["candidate_selection"]["selected_candidate_ids"] == []
    assert any(row["field_path"] == "shape" for row in result["unresolved_slots"])
    families = {row["constructor_shape"] for row in result["geometry_candidates"]}
    assert {"icosahedron", "octahedron"}.issubset(families)


def test_missing_crystal_context_returns_lattice_resolver_pending_not_fcc_guess():
    intent = make_intent(
        formula=claim("Cu13", "cu13-octa", "a"),
        shape=claim("octahedron", "octa-shape", "b"),
    )
    result = build(intent)

    assert result["lattice_reference_resolution"]["status"] == "PENDING"
    assert result["lattice_reference_resolution"]["request"]["crystal_structure"] is None
    assert result["lattice_reference_resolution"]["request"]["phase"] is None
    assert "EXPLICIT_CRYSTAL_STRUCTURE_OR_PHASE_CONTEXT_REQUIRED" in (
        result["lattice_reference_resolution"]["pending_reasons"]
    )
    assert any(row["field_path"] == "crystal_structure_or_phase" for row in result["unresolved_slots"])


def test_icosahedron_uses_source_backed_geometry_length_without_bulk_lattice_lookup():
    scale = claim(
        {"kind": "nearest_neighbor_distance", "value": 2.441},
        "cu-ico-nearest-neighbor",
        "c",
        unit="angstrom",
    )
    intent = make_intent(
        formula=claim("Cu13", "cu13-ico-scale", "a"),
        shape=claim("icosahedron", "cu-ico-shape", "b"),
        geometry_scale_claims=(scale,),
    )
    result = build(intent)

    assert result["lattice_reference_resolution"] is None
    assert result["geometry_scale_resolution"]["status"] == "SOURCE_BACKED"
    candidate = result["geometry_candidates"][0]
    assert candidate["geometry_scale"]["status"] == "SOURCE_BACKED"
    assert candidate["geometry_scale"]["values_angstrom"]["nearest_neighbor_distance"]["value"] == 2.441
    assert candidate["geometry_scale"]["source_evidence_ids"] == [
        "SYNTHETIC_TEST-cu-ico-nearest-neighbor"
    ]


def test_core_shell_scale_normalizes_explicit_units_and_retains_provenance():
    scale = claim(
        {
            "kind": "core_shell_distance",
            "values": {"core_to_shell": 0.2322, "shell_to_shell": 0.2441},
        },
        "cu-core-shell",
        "d",
        unit="nm",
    )
    result = build(make_intent(
        formula=claim("Cu13", "cu13-core-shell", "a"),
        shape=claim("icosahedron", "cu-ico-core-shell-shape", "b"),
        geometry_scale_claims=(scale,),
    ))

    values = result["geometry_scale_resolution"]["resolved"]["core_shell_distance"]
    assert values["core_to_shell"] == pytest.approx(2.322)
    assert values["shell_to_shell"] == pytest.approx(2.441)
    assert result["geometry_scale_resolution"]["claims"][0]["original_unit"] == "nm"


def test_conflicting_geometry_scale_sources_remain_unresolved():
    first = claim(
        {"kind": "nearest_neighbor_distance", "value": 2.40},
        "scale-source-a", "a", unit="angstrom",
    )
    second = claim(
        {"kind": "nearest_neighbor_distance", "value": 2.50},
        "scale-source-b", "b", unit="angstrom",
    )
    result = build(make_intent(
        formula=claim("Cu13", "cu13-conflicting-scale", "c"),
        shape=claim("icosahedron", "cu-ico-conflicting-scale", "d"),
        geometry_scale_claims=(first, second),
    ))

    assert result["geometry_scale_resolution"]["status"] == "CONFLICTING_SOURCES"
    assert result["geometry_scale_resolution"]["conflicts"][0]["reason_code"] == (
        "CONFLICTING_SOURCE_BACKED_SCALE_VALUES"
    )
    assert any(
        row["field_path"] == "geometry_scale" and row["status"] == "CONFLICT"
        for row in result["unresolved_slots"]
    )


def test_invalid_evidence_ref_fails_closed():
    invalid = SourceBoundValue(
        value="Cu13",
        evidence_ref={
            "evidence_id": "SYNTHETIC_TEST-invalid",
            "source_sha256": "not-a-sha",
            "locator": {"kind": "paragraph", "value": "1"},
        },
        source_field="formula",
    )
    with pytest.raises(ParameterEngineInputError, match="SHA-256"):
        build(make_intent(formula=invalid))


def test_alloy_site_ordering_is_never_inferred():
    result = build(make_intent(formula=claim("Cu6Pd7", "cu6pd7", "a")))

    assert result["status"] == "ALLOY_ORDERING_UNRESOLVED"
    assert result["source_composition"]["is_alloy"] is True
    assert result["geometry_candidates"] == []
    assert any(row["field_path"] == "alloy_site_ordering" for row in result["unresolved_slots"])


def test_source_backed_alloy_order_is_retained_but_unary_route_still_fails_closed():
    order = claim(
        {"site_order": ["Cu", "Pd"], "basis": "source-defined"},
        "cu6pd7-order",
        "b",
    )
    result = build(make_intent(
        formula=claim("Cu6Pd7", "cu6pd7-backed", "a"),
        alloy_site_ordering=order,
    ))

    assert result["status"] == "ALLOY_GEOMETRY_ENUMERATION_UNSUPPORTED"
    assert result["source_composition"]["alloy_site_ordering"]["status"] == "SOURCE_BACKED"
    assert result["geometry_candidates"] == []


def test_vacuum_default_comes_from_pinned_descriptor_with_per_side_semantics():
    result = build(make_intent(formula=claim("Cu13", "cu13-vacuum", "a")))

    vacuum = result["operation_defaults"]
    assert vacuum["status"] == "READY"
    assert vacuum["operation_descriptor_ref"]["descriptor_version"] == "1.0.1"
    assert vacuum["parameters"]["vacuum_padding_per_side_angstrom"] == 15.0
    source = vacuum["parameter_sources"]["vacuum_padding_per_side_angstrom"][0]
    assert source["source_kind"] == "OPERATION_DEFAULT"
    assert source["operation_descriptor_sha256"] == vacuum["operation_descriptor_ref"]["descriptor_sha256"]
    assert "both negative and positive" in vacuum["semantics"]
    assert "30.0 Å" in vacuum["semantics"]


def test_count_probe_unit_scale_is_not_a_physical_builder_parameter():
    result = build(make_intent(formula=claim("Cu13", "cu13-count-probe", "a")))

    assert result["geometry_candidates"]
    for candidate in result["geometry_candidates"]:
        assert candidate["count_probe"]["probe_scale_angstrom"] == 1.0
        assert candidate["count_probe"]["physical_scale"] is False
        assert candidate["count_probe"]["coordinates_exported"] is False
        assert "lattice_constant_angstrom" not in candidate["constructor_parameters"]
        assert candidate["builder_handoff_allowed"] is False
        with pytest.raises(ParameterEngineInputError, match="cannot be passed to Builder"):
            assert_candidate_not_builder_ready(candidate)


def test_size_policy_bounds_and_candidate_limits_are_enforced():
    outside = SizeEnumerationPolicy(
        policy_id="invalid-policy",
        version="1.0.0",
        candidate_atom_counts=(13, 38, 55),
        minimum_atom_count=13,
        maximum_atom_count=38,
        rationale="synthetic invalid bounds",
    )
    with pytest.raises(ParameterEngineInputError, match="within its declared bounds"):
        build(
            make_intent(element=claim("Cu", "cu-policy-bounds", "a")),
            size_enumeration_policy=outside,
        )

    with pytest.raises(ParameterEngineInputError, match="max_size_candidates"):
        build(
            make_intent(element=claim("Cu", "cu-policy-limit", "b")),
            size_enumeration_policy=MAGIC_NUMBER_SIZE_POLICY_V1,
            limits={"max_size_candidates": 2},
        )


def test_source_backed_atom_count_and_size_policy_cannot_be_mixed():
    with pytest.raises(ParameterEngineInputError, match="must be omitted"):
        build(
            make_intent(formula=claim("Cu13", "cu13-policy-conflict", "a")),
            size_enumeration_policy=MAGIC_NUMBER_SIZE_POLICY_V1,
        )


def test_parent_adapter_requires_exact_hashes_and_roles():
    bad_parent = ParentArtifactRef("SEMANTIC_INTENT", "wrong-role", "f" * 64)
    intent = FiniteClusterIntentAdapter(component_plan_ref=bad_parent)
    with pytest.raises(ParameterEngineInputError, match="component_plan_ref"):
        build(intent)


def test_candidate_and_candidate_set_sha_are_deterministic_and_tamper_evident():
    intent = make_intent(
        element=claim("Cu", "cu-element-sha", "a"),
        geometry_scale_claims=(
            claim(
                {"kind": "nearest_neighbor_distance", "value": 2.441},
                "cu-scale-sha", "b", unit="angstrom",
            ),
        ),
    )
    first = build(intent, size_enumeration_policy=MAGIC_NUMBER_SIZE_POLICY_V1)
    second = build(intent, size_enumeration_policy=MAGIC_NUMBER_SIZE_POLICY_V1)

    assert first["candidate_set_sha256"] == second["candidate_set_sha256"]
    assert [row["candidate_id"] for row in first["geometry_candidates"]] == [
        row["candidate_id"] for row in second["geometry_candidates"]
    ]
    changed_policy = SizeEnumerationPolicy(
        policy_id=MAGIC_NUMBER_SIZE_POLICY_V1.policy_id,
        version="1.0.1",
        candidate_atom_counts=(13, 38, 55),
        minimum_atom_count=13,
        maximum_atom_count=55,
        rationale=MAGIC_NUMBER_SIZE_POLICY_V1.rationale,
    )
    third = build(intent, size_enumeration_policy=changed_policy)
    assert third["candidate_set_sha256"] != first["candidate_set_sha256"]

    tampered = deepcopy(first)
    tampered["geometry_candidates"][0]["constructor_parameters"]["number_of_shells"] = 999
    with pytest.raises(ParameterCandidateIntegrityError, match="candidate SHA mismatch"):
        validate_finite_cluster_parameter_candidate_set(tampered)
