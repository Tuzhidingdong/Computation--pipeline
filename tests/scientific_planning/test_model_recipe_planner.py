from __future__ import annotations

from copy import deepcopy

import pytest

jsonschema = pytest.importorskip("jsonschema")

from pipeline_contracts.scientific_planning.contracts import validate_object
from pipeline_contracts.scientific_planning.model_recipe_planner import (
    plan_model_recipe_from_context,
)


MANIFEST_SHA = "1" * 64
DOCX_SHA = "2" * 64
SOURCE_SHA = "3" * 64


def _evidence(evidence_id: str = "ev-model", *, sha: str = SOURCE_SHA) -> dict:
    return {
        "evidence_id": evidence_id,
        "source_type": "document",
        "source_uri": "synthetic://frozen-manifest.docx",
        "source_sha256": sha,
        "locator": {"kind": "paragraph", "value": "word/document.xml#paragraph=12"},
        "scope": "SYNTHETIC TEST FIXTURE ONLY",
        "notes": "Synthetic test evidence; not a scientific source.",
    }


def _claim(field_path: str, value, evidence_id: str = "ev-model", *, status: str = "CONFIRMED") -> dict:
    return {
        "field_path": field_path,
        "value": value,
        "claim_id": "claim-" + field_path.replace(".", "-"),
        "claim_status": status,
        "evidence_ids": [evidence_id],
    }


def _planning_input() -> dict:
    evidence = _evidence()
    return {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "synthetic-project",
            "project_run_id": "synthetic-run-001",
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": DOCX_SHA,
        },
        "scientific_goals": [
            _claim("scientific_goals.scientific_role", "Generate a reviewable molecular conformer."),
        ],
        "systems": [
            _claim("systems.model_type", "MOLECULE"),
        ],
        "task_intents": [
            _claim("task_intents.task_family", "STRUCTURE"),
        ],
        "model_requirements": [
            _claim("model_requirements.smiles", "CCO"),
            _claim("model_requirements.random_seed", 314159),
        ],
        "scientific_constraints": [],
        "method_requirements": [],
        "evidence_refs": [evidence],
        "unresolved_or_unmapped": [],
    }


def _supported_molecule_route() -> dict:
    return {
        "MOLECULE": {
            "status": "SUPPORTED",
            "plugin_id": "rdkit_conformer",
            "provider": "RDKit ETKDG + ASE I/O",
            "entrypoint": "build_molecule_conformer_from_smiles",
        }
    }


def test_high_level_input_without_coordinates_or_atom_graph_plans_valid_recipe():
    planning_input = _planning_input()

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
    )

    assert result["status"] == "READY"
    recipe = result["model_recipe"]
    assert recipe is not None
    validate_object(recipe, "ModelRecipe")
    assert recipe["model_type"] == "MOLECULE"
    assert recipe["status"] == "READY_FOR_REVIEW"
    assert recipe["composition"] is None
    assert recipe["topology"] is None
    assert recipe["construction_steps"][0]["operation_id"] == "build_molecule_conformer_from_smiles"
    assert recipe["construction_steps"][0]["parameters"] == {
        "smiles": "CCO",
        "random_seed": 314159,
    }
    serialized = str(recipe)
    assert "coordinates" not in serialized
    assert "atom_graph" not in serialized
    assert "ModelSpec" not in serialized
    assert result["provenance"]["builder_derived_data"].startswith("NONE")
    assert recipe["validation_contract"]["geometry_status"] == "NOT_GENERATED"
    assert recipe["validation_contract"]["topology_evidence_status"] == "NOT_ESTABLISHED"


def test_two_evidence_backed_model_families_require_a_scientific_decision():
    planning_input = _planning_input()
    planning_input["systems"] = [
        _claim("systems.model_type", "MOLECULE"),
        _claim("systems.model_type", "SURFACE"),
    ]

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
    )

    assert result["status"] == "DECISION_REQUIRED"
    assert result["model_recipe"] is None
    assert len(result["decision_proposals"]) == 1
    proposal = result["decision_proposals"][0]
    assert proposal["classification"] == "GENUINE_SCIENTIFIC_DECISION"
    assert proposal["recommended_option_id"] is None
    assert len(proposal["options"]) == 2
    assert all(option["evidence_refs"] for option in proposal["options"])
    assert all("advantages" in option and "disadvantages" in option and "impact" in option for option in proposal["options"])
    validate_object(proposal["decision_record"], "DecisionRecord")
    assert proposal["decision_record"]["selected_value"] is None
    assert proposal["decision_record"]["requires_user_approval"] is True


def test_approved_existing_decision_record_resolves_matching_candidate():
    planning_input = _planning_input()
    planning_input["systems"] = [
        _claim("systems.model_type", "MOLECULE"),
        _claim("systems.model_type", "SURFACE"),
    ]
    approval = {
        "decision_id": "approved-model-type",
        "subject": "model_recipe.model_type",
        "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
        "status": "APPROVED_BY_USER",
        "selected_value": "MOLECULE",
        "source_evidence_refs": [_evidence()],
        "policy_ref": None,
        "applicable_scope": "SYNTHETIC TEST ONLY",
        "candidates": [
            {"candidate_id": "molecule", "value": "MOLECULE", "evidence_refs": [_evidence()], "compatibility_status": "EVIDENCE_BACKED"},
            {"candidate_id": "surface", "value": "SURFACE", "evidence_refs": [_evidence()], "compatibility_status": "EVIDENCE_BACKED"},
        ],
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [],
        "requires_user_approval": True,
        "approval_ref": {
            "object_type": "UserApproval",
            "object_id": "approval-synthetic-001",
            "schema_version": "1.0.0",
            "sha256": "4" * 64,
        },
        "missing_information": [],
        "minimum_questions": [],
    }

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
        approved_decisions=[approval],
    )

    assert result["status"] == "READY"
    assert result["model_recipe"]["model_type"] == "MOLECULE"
    assert result["decision_proposals"] == []
    assert result["model_recipe"]["decision_records"][0]["decision_id"] == "approved-model-type"
    assert result["provenance"]["pipeline_decision_ids"] == ["approved-model-type"]


def test_finite_cluster_without_registered_builder_is_typed_and_tool_unavailable_not_user_decision():
    planning_input = _planning_input()
    planning_input["systems"] = [_claim("systems.model_type", "FINITE_CLUSTER")]

    result = plan_model_recipe_from_context(planning_input)

    expected_status = "BLOCKED" if _finite_cluster_route_registered() else "TOOL_UNAVAILABLE"
    assert result["status"] == expected_status
    assert result["decision_proposals"] == []
    if expected_status == "TOOL_UNAVAILABLE":
        assert result["implementation_gaps"][0]["code"] == "FINITE_CLUSTER_BUILDER_UNAVAILABLE"
    else:
        assert result["model_recipe"]["construction_steps"] == []
        assert any(item["code"] == "FINITE_CLUSTER_COMPOSITION_MISSING" for item in result["evidence_gaps"])
    assert result["required_capabilities"][0]["capability_id"] == "structure_builder.finite_cluster"
    recipe = result["model_recipe"]
    validate_object(recipe, "ModelRecipe")
    assert recipe["model_type"] == "FINITE_CLUSTER"
    assert recipe["status"] == "BLOCKED"
    assert recipe["construction_steps"] == []
    assert recipe["composition"] is None
    assert recipe["topology"] is None
    assert recipe["validation_contract"]["geometry_status"] == "NOT_GENERATED"
    assert "coordinates" not in str(recipe).casefold()
    assert "atom_graph" not in str(recipe).casefold()
    assert "ModelSpec" not in str(recipe)


def test_finite_metal_cluster_alias_is_normalized_without_guessing_a_builder():
    planning_input = _planning_input()
    planning_input["systems"] = [_claim("systems.model_type", "FINITE_METAL_CLUSTER")]

    result = plan_model_recipe_from_context(planning_input)

    expected_status = "BLOCKED" if _finite_cluster_route_registered() else "TOOL_UNAVAILABLE"
    assert result["status"] == expected_status
    assert result["model_recipe"]["model_type"] == "FINITE_CLUSTER"
    assert result["model_recipe"]["construction_steps"] == []


@pytest.mark.parametrize("route_status,expected_status", [
    ("UNSUPPORTED", "TOOL_UNAVAILABLE"),
    ("NOT_INTEGRATED", "IMPLEMENTATION_GAP"),
])
def test_builder_route_failure_is_not_converted_to_a_scientific_decision(route_status, expected_status):
    planning_input = _planning_input()
    routes = {
        "MOLECULE": {
            "status": route_status,
            "reason": "Synthetic route deliberately unavailable.",
            "plugin_id": "rdkit_conformer",
        }
    }

    result = plan_model_recipe_from_context(planning_input, capability_routes=routes)

    assert result["status"] == expected_status
    assert result["decision_proposals"] == []
    assert result["implementation_gaps"]
    assert result["model_recipe"]["status"] == "BLOCKED"
    assert result["required_capabilities"][0]["route_status"] == route_status


def test_unconfirmed_claim_is_not_promoted_to_a_model_fact():
    planning_input = _planning_input()
    planning_input["systems"] = [
        _claim("systems.model_type", "MOLECULE", status="EXTRACTED"),
    ]

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
    )

    assert result["status"] == "BLOCKED"
    assert result["model_recipe"] is None
    assert result["evidence_gaps"][0]["code"] == "MODEL_FAMILY_UNRESOLVED"


def test_missing_builder_parameters_block_execution_without_inventing_values():
    planning_input = _planning_input()
    planning_input["model_requirements"] = [_claim("model_requirements.smiles", "CCO")]

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
    )

    assert result["status"] == "BLOCKED"
    assert result["model_recipe"]["status"] == "BLOCKED"
    assert any(item["field_path"].endswith("random_seed") for item in result["evidence_gaps"])
    assert "random_seed" not in result["model_recipe"]["construction_steps"][0]["parameters"]


def test_recipe_provenance_separates_source_decisions_and_builder_derivatives():
    result = plan_model_recipe_from_context(
        _planning_input(),
        capability_routes=_supported_molecule_route(),
    )

    recipe = result["model_recipe"]
    assert recipe["provenance"]["source_evidence_refs"][0]["evidence_id"] == "ev-model"
    assert recipe["provenance"]["generated_by"]["component_id"] == "pipeline.model_recipe_planner"
    assert result["provenance"]["pipeline_decision_ids"] == []
    assert result["provenance"]["builder_derived_data"].startswith("NONE")
    assert recipe["validation_contract"]["execution_status"] == "NOT_EXECUTED"


def test_bad_manifest_or_evidence_hash_is_blocked():
    bad_identity = _planning_input()
    bad_identity["project"]["manifest_sha256"] = "not-a-sha"

    identity_result = plan_model_recipe_from_context(
        bad_identity,
        capability_routes=_supported_molecule_route(),
    )
    assert identity_result["status"] == "BLOCKED"
    assert identity_result["model_recipe"] is None

    bad_evidence = _planning_input()
    bad_evidence["evidence_refs"][0]["source_sha256"] = "bad"
    evidence_result = plan_model_recipe_from_context(
        bad_evidence,
        capability_routes=_supported_molecule_route(),
    )
    assert evidence_result["status"] == "BLOCKED"
    assert evidence_result["model_recipe"] is None
    assert evidence_result["evidence_gaps"][0]["code"] == "PLANNING_INPUT_EVIDENCE_INVALID"


def test_scientific_role_must_be_source_backed():
    planning_input = _planning_input()
    planning_input["scientific_goals"] = []

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
    )

    assert result["status"] == "BLOCKED"
    assert result["model_recipe"]["status"] == "BLOCKED"
    assert any(item["code"] == "MODEL_SCIENTIFIC_ROLE_MISSING" for item in result["evidence_gaps"])


def test_mapping_valued_composition_topology_and_builder_parameters_are_preserved():
    planning_input = _planning_input()
    planning_input["systems"] = [_claim("systems.model_type", "SURFACE")]
    planning_input["model_requirements"] = [
        _claim("model_requirements.source_artifact_ref", {
            "object_type": "DataAnalysisArtifact",
            "object_id": "synthetic-bulk-artifact",
            "schema_version": "1.0.0",
            "sha256": "5" * 64,
        }),
        _claim("model_requirements.miller_index", [1, 1, 1]),
        _claim("model_requirements.min_slab_size_angstrom", 12.0),
        _claim("model_requirements.min_vacuum_size_angstrom", 15.0),
        _claim("model_requirements.center_slab", True),
        _claim("model_requirements.primitive", True),
        _claim("model_requirements.lll_reduce", False),
        _claim("model_requirements.reorient_lattice", True),
        _claim("model_requirements.symmetrically_distinct", True),
        _claim("model_requirements.composition", {"Cu": 1, "Sn": 1}),
        _claim("model_requirements.topology", {"description": "source-backed bulk connectivity not yet normalized"}),
    ]
    routes = {
        "SURFACE": {
            "status": "SUPPORTED",
            "plugin_id": "pymatgen_slab_generator",
            "provider": "pymatgen SlabGenerator",
            "entrypoint": "generate_slabs",
        }
    }

    result = plan_model_recipe_from_context(planning_input, capability_routes=routes)

    assert result["status"] == "READY"
    recipe = result["model_recipe"]
    assert recipe["composition"] == {"Cu": 1, "Sn": 1}
    assert recipe["topology"] == {"description": "source-backed bulk connectivity not yet normalized"}
    parameters = recipe["construction_steps"][0]["parameters"]
    assert parameters["source_artifact_ref"]["object_id"] == "synthetic-bulk-artifact"
    assert parameters["miller_index"] == [1, 1, 1]
    assert parameters["center_slab"] is True
    validate_object(recipe, "ModelRecipe")


def test_claim_with_unknown_or_unlinked_evidence_ids_is_not_eligible():
    planning_input = _planning_input()
    planning_input["systems"] = [{
        "field_path": "systems.model_type",
        "value": "MOLECULE",
        "claim_id": "claim-model-type",
        "claim_status": "CONFIRMED",
        "evidence_ids": ["ev-model", "ev-not-in-adapter-evidence-index"],
    }]

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
    )

    assert result["status"] == "BLOCKED"
    assert result["model_recipe"] is None
    assert result["evidence_gaps"][0]["code"] == "MODEL_FAMILY_UNRESOLVED"


def test_unmapped_adapter_context_is_retained_without_being_promoted_to_fact():
    planning_input = _planning_input()
    unresolved = {
        "field_path": "systems.unclassified_system_detail",
        "raw_value": "SYNTHETIC-UNMAPPED",
        "reason": "No canonical field mapping.",
    }
    planning_input["unresolved_or_unmapped"] = [unresolved]

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
    )

    assert result["status"] == "READY"
    assert unresolved in result["model_recipe"]["validation_contract"]["unresolved_or_unmapped"]
    assert "SYNTHETIC-UNMAPPED" not in str(result["model_recipe"]["composition"])


def test_accepts_actual_manifest_adapter_record_shape_and_provenance_layout():
    planning_input = _planning_input()
    planning_input["project"] = {
        "project_id": "synthetic-project",
        "project_run_id": "synthetic-run-001",
        "manifest_project_id": "synthetic-project",
    }
    planning_input["provenance"] = {
        "manifest_sha256": MANIFEST_SHA,
        "frozen_docx_sha256": DOCX_SHA,
    }
    planning_input["scientific_goals"] = [{
        "record_kind": "field_claim",
        "source_manifest_path": "claims[0]",
        "source_field": "purpose",
        "raw_value": "Generate a molecular conformer for review.",
        "claim_id": "claim-purpose",
        "claim_status": "USER_CONFIRMED",
        "evidence_ids": ["ev-model"],
        "docx_locators": [{"evidence_id": "ev-model", "locator": _evidence()["locator"]}],
    }]
    planning_input["systems"] = []
    planning_input["model_requirements"] = []
    planning_input["unresolved_or_unmapped"] = [
        {
            "source_manifest_path": "claims[1]",
            "raw_value": {
                "field": "structure",
                "value": "MOLECULE",
                "claim_id": "claim-structure",
                "status": "USER_CONFIRMED",
                "evidence_ids": ["ev-model"],
            },
            "reason": "The upstream adapter preserves this exact field for downstream mapping.",
            "evidence_ids": ["ev-model"],
        },
        {
            "source_manifest_path": "claims[2]",
            "raw_value": {
                "field": "smiles",
                "value": "CCO",
                "claim_id": "claim-smiles",
                "status": "USER_CONFIRMED",
                "evidence_ids": ["ev-model"],
            },
            "reason": "The upstream adapter preserves this exact field for downstream mapping.",
            "evidence_ids": ["ev-model"],
        },
        {
            "source_manifest_path": "claims[3]",
            "raw_value": {
                "field": "random_seed",
                "value": 314159,
                "claim_id": "claim-seed",
                "status": "USER_CONFIRMED",
                "evidence_ids": ["ev-model"],
            },
            "reason": "The upstream adapter preserves this exact field for downstream mapping.",
            "evidence_ids": ["ev-model"],
        },
    ]

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
    )

    assert result["status"] == "READY"
    recipe = result["model_recipe"]
    assert recipe["model_type"] == "MOLECULE"
    assert recipe["construction_steps"][0]["parameters"] == {
        "smiles": "CCO",
        "random_seed": 314159,
    }
    assert recipe["validation_contract"]["unresolved_or_unmapped"] == planning_input["unresolved_or_unmapped"]

def _finite_cluster_input(composition=None):
    planning_input = _planning_input()
    planning_input["data_classification"] = "SYNTHETIC"
    planning_input["systems"] = [
        _claim("systems.model_type", "FINITE_CLUSTER"),
    ]
    planning_input["model_requirements"] = [
        _claim("model_requirements.composition", composition or {"Cu": 13}),
        _claim("model_requirements.shape", "icosahedron"),
        _claim("model_requirements.lattice_constant_angstrom", 3.615),
        _claim("model_requirements.vacuum_angstrom", 5.0),
        _claim("model_requirements.number_of_shells", 2),
    ]
    return planning_input


def _supported_finite_cluster_route():
    return {
        "FINITE_CLUSTER": {
            "status": "SUPPORTED",
            "plugin_id": "ase_finite_metal_cluster",
            "provider": "ASE native ase.cluster constructors (unary isolated clusters only)",
            "entrypoint": "build_finite_metal_cluster",
        }
    }


def _finite_cluster_route_registered():
    try:
        from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY
        route = MODEL_PLUGIN_REGISTRY.route("finite metal cluster")
    except Exception:
        return False
    entrypoints = {item.strip() for item in str(route.get("entrypoint") or "").split("/")}
    return (
        str(route.get("status") or "").upper() in {"SUPPORTED", "AVAILABLE", "READY", "INTEGRATED"}
        and "build_finite_metal_cluster" in entrypoints
    )


def test_finite_cluster_planner_emits_exact_registered_ase_contract_from_confirmed_inputs():
    planning_input = _finite_cluster_input()

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_finite_cluster_route(),
    )

    assert result["status"] == "READY", {
        "evidence_gaps": [
            (item.get("code"), item.get("field_path"), item.get("message"))
            for item in result["evidence_gaps"]
        ],
        "implementation_gaps": result["implementation_gaps"],
        "decision_proposals": result["decision_proposals"],
    }
    recipe = result["model_recipe"]
    validate_object(recipe, "ModelRecipe")
    assert recipe["model_type"] == "FINITE_CLUSTER"
    assert recipe["plugin_id"] == "ase_finite_metal_cluster"
    assert recipe["composition"] == {"Cu": 13}
    assert recipe["validation_contract"]["construction_scope"] == "ISOLATED_FINITE_METAL_CLUSTER_INTERMEDIATE_ONLY"
    assert recipe["validation_contract"]["support_assembly_status"] == "NOT_PROVIDED_BY_FINITE_CLUSTER_BUILDER"
    parameter_evidence = recipe["validation_contract"]["builder_parameter_evidence_refs"]
    assert set(parameter_evidence) == {
        "shape", "lattice_constant_angstrom", "vacuum_padding_per_side_angstrom",
        "number_of_shells", "element",
    }
    assert all(
        [item["evidence_id"] for item in refs] == ["ev-model"]
        for refs in parameter_evidence.values()
    )
    assert len(recipe["construction_steps"]) == 1
    step = recipe["construction_steps"][0]
    assert step["operation_id"] == "build_finite_metal_cluster"
    assert step["inputs"] == [
        "confirmed_high_level_requirements", "source_artifacts_when_required",
    ]
    assert step["expected_artifacts"] == [
        "candidate_structure", "builder_provenance", "readback_validation",
    ]
    assert step["parameters"] == {
        "shape": "icosahedron",
        "lattice_constant_angstrom": 3.615,
        "vacuum_padding_per_side_angstrom": 5.0,
        "number_of_shells": 2,
        "element": "Cu",
    }
    assert "model_spec" not in str(recipe).casefold()
    assert "atom_graph" not in str(recipe).casefold()


def test_finite_cluster_missing_vacuum_uses_registered_operation_default():
    planning_input = _finite_cluster_input()
    planning_input["model_requirements"] = [
        item for item in planning_input["model_requirements"]
        if not item["field_path"].endswith("vacuum_angstrom")
    ]
    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_finite_cluster_route(),
    )
    assert result["status"] == "READY", result
    step = result["model_recipe"]["construction_steps"][0]
    assert step["parameters"]["vacuum_padding_per_side_angstrom"] == 15.0
    assert "vacuum_angstrom" not in step["parameters"]
    assert step["operation_descriptor_ref"]["descriptor_version"] == "1.0.1"
    source = next(
        row for row in step["parameter_sources"]
        if row["parameter_path"] == "vacuum_padding_per_side_angstrom"
    )
    assert source["source_kind"] == "OPERATION_DEFAULT"
    assert source["default_id"] == "finite_cluster.vacuum_padding_per_side_angstrom"


def test_finite_cluster_legacy_vacuum_alias_is_canonicalized_and_explicit_value_wins():
    result = plan_model_recipe_from_context(
        _finite_cluster_input(),
        capability_routes=_supported_finite_cluster_route(),
    )
    step = result["model_recipe"]["construction_steps"][0]
    assert step["parameters"]["vacuum_padding_per_side_angstrom"] == 5.0
    assert "vacuum_angstrom" not in step["parameters"]
    source = next(
        row for row in step["parameter_sources"]
        if row["parameter_path"] == "vacuum_padding_per_side_angstrom"
    )
    assert source["source_kind"] == "MANIFEST_EVIDENCE"


def test_finite_cluster_shape_ambiguity_requires_decision_and_emits_no_builder_step():
    planning_input = _finite_cluster_input()
    alternative = _claim("model_requirements.shape", "decahedron")
    alternative["claim_id"] = "claim-shape-alternative"
    planning_input["model_requirements"].append(alternative)

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_finite_cluster_route(),
    )

    assert result["status"] == "DECISION_REQUIRED"
    proposal = next(
        item for item in result["decision_proposals"]
        if item["decision_record"]["subject"] == "model_recipe.construction_steps.parameters.shape"
    )
    assert proposal["classification"] == "GENUINE_SCIENTIFIC_DECISION"
    assert proposal["recommended_option_id"] is None
    assert {item["value"] for item in proposal["options"]} == {"icosahedron", "decahedron"}
    recipe = result["model_recipe"]
    assert recipe["status"] == "DRAFT"
    assert recipe["construction_steps"] == []
    validate_object(recipe, "ModelRecipe")


def test_finite_cluster_missing_source_backed_shape_parameters_blocks_recipe():
    planning_input = _finite_cluster_input()
    planning_input["model_requirements"] = [
        item for item in planning_input["model_requirements"]
        if not item["field_path"].endswith("number_of_shells")
    ]

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_finite_cluster_route(),
    )

    assert result["status"] == "BLOCKED"
    assert result["model_recipe"]["status"] == "BLOCKED"
    assert result["model_recipe"]["construction_steps"] == []
    assert any(
        item["field_path"].endswith("number_of_shells")
        for item in result["evidence_gaps"]
    ), [
        (item.get("code"), item.get("field_path"), item.get("message"))
        for item in result["evidence_gaps"]
    ]


def test_finite_cluster_multielement_composition_is_tool_unavailable_not_guessed():
    planning_input = _finite_cluster_input({"Cu": 12, "Sn": 1})

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_finite_cluster_route(),
    )

    assert result["status"] == "TOOL_UNAVAILABLE"
    assert any(
        item["code"] == "FINITE_CLUSTER_ALLOY_ORDERING_UNAVAILABLE"
        for item in result["implementation_gaps"]
    )
    recipe = result["model_recipe"]
    assert recipe["status"] == "BLOCKED"
    assert recipe["construction_steps"] == []
    assert recipe["composition"] == {"Cu": 12, "Sn": 1}
    validate_object(recipe, "ModelRecipe")


def test_finite_cluster_element_composition_conflict_blocks_builder_route():
    planning_input = _finite_cluster_input()
    planning_input["model_requirements"].append(
        _claim("model_requirements.element", "Sn")
    )

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_finite_cluster_route(),
    )

    assert result["status"] == "BLOCKED"
    assert result["model_recipe"]["construction_steps"] == []
    assert any(
        item["code"] == "FINITE_CLUSTER_ELEMENT_COMPOSITION_MISMATCH"
        for item in result["evidence_gaps"]
    ), [
        (item.get("code"), item.get("field_path"), item.get("message"))
        for item in result["evidence_gaps"]
    ]


def test_finite_cluster_stale_shape_approval_is_not_applied():
    planning_input = _finite_cluster_input()
    alternative = _claim("model_requirements.shape", "decahedron")
    alternative["claim_id"] = "claim-shape-alternative"
    planning_input["model_requirements"].append(alternative)
    stale = {
        "decision_id": "stale-cluster-shape",
        "subject": "model_recipe.construction_steps.parameters.shape",
        "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
        "status": "APPROVED_BY_USER",
        "selected_value": "octahedron",
        "source_evidence_refs": [_evidence()],
        "policy_ref": None,
        "applicable_scope": "SYNTHETIC TEST ONLY",
        "candidates": [],
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [],
        "requires_user_approval": True,
        "approval_ref": {
            "object_type": "UserApproval",
            "object_id": "approval-stale-cluster-shape",
            "schema_version": "1.0.0",
            "sha256": "4" * 64,
        },
        "missing_information": [],
        "minimum_questions": [],
    }

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_finite_cluster_route(),
        approved_decisions=[stale],
    )

    assert result["status"] == "DECISION_REQUIRED"
    assert any(
        item["code"] == "APPROVED_DECISION_OPTION_MISMATCH"
        for item in result["evidence_gaps"]
    )
    assert result["model_recipe"]["construction_steps"] == []


@pytest.mark.parametrize(
    ("use_operation_default", "expected_vacuum"),
    [(False, 5.0), (True, 15.0)],
)
def test_finite_cluster_planner_recipe_runs_unchanged_through_real_ase_builder_when_combined(
    use_operation_default, expected_vacuum, monkeypatch
):
    try:
        from pipeline_contracts.scientific_planning.structure_generation_adapter import execute_model_recipe
        from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY
        route = MODEL_PLUGIN_REGISTRY.route("finite metal cluster")
    except ImportError as exc:
        pytest.skip(f"Task 3 finite-cluster adapter is not present in this isolated checkout: {exc}")
    entrypoints = {item.strip() for item in str(route.get("entrypoint") or "").split("/")}
    if (
        str(route.get("status") or "").upper() not in {"SUPPORTED", "AVAILABLE", "READY", "INTEGRATED"}
        or "build_finite_metal_cluster" not in entrypoints
    ):
        pytest.skip("The Task 3 finite-cluster operation is not registered in this isolated checkout.")
    pytest.importorskip("ase")
    from pathlib import Path
    from tempfile import TemporaryDirectory
    import hashlib
    import numpy as np
    from ase.io import read

    planning_input = _finite_cluster_input()
    if use_operation_default:
        planning_input["model_requirements"] = [
            item for item in planning_input["model_requirements"]
            if not item["field_path"].endswith("vacuum_angstrom")
        ]

    # No route fixture: the Planner must discover the actual registered T3
    # capability from this combined checkout's existing plugin registry.
    result = plan_model_recipe_from_context(planning_input)
    assert result["status"] == "READY", result
    recipe = result["model_recipe"]
    validate_object(recipe, "ModelRecipe")
    step = recipe["construction_steps"][0]
    assert step["parameters"]["vacuum_padding_per_side_angstrom"] == expected_vacuum
    source = next(
        row for row in step["parameter_sources"]
        if row["parameter_path"] == "vacuum_padding_per_side_angstrom"
    )
    if use_operation_default:
        descriptor_ref = step["operation_descriptor_ref"]
        assert source["source_kind"] == "OPERATION_DEFAULT"
        assert source["operation_descriptor_id"] == descriptor_ref["descriptor_id"]
        assert source["operation_descriptor_version"] == descriptor_ref["descriptor_version"] == "1.0.1"
        assert source["operation_descriptor_sha256"] == descriptor_ref["descriptor_sha256"]
        assert source["default_id"] == "finite_cluster.vacuum_padding_per_side_angstrom"
    else:
        assert source["source_kind"] == "MANIFEST_EVIDENCE"

    # Observe the real Registry invocation, while still calling the registered
    # Builder. The Recipe keeps its canonical key; the Builder must receive the
    # legacy keyword declared by the pinned operation descriptor.
    observed_builder_arguments = []
    original_invoke = MODEL_PLUGIN_REGISTRY.invoke

    def record_builder_arguments(operation_id, parameters, **kwargs):
        if operation_id == "build_finite_metal_cluster":
            observed_builder_arguments.append(dict(parameters))
        return original_invoke(operation_id, parameters, **kwargs)

    monkeypatch.setattr(MODEL_PLUGIN_REGISTRY, "invoke", record_builder_arguments)

    # Pass the Planner's original schema-valid Recipe directly to T3. No test-side
    # field patching or parallel recipe wrapper is permitted.
    with TemporaryDirectory() as temp:
        execution = execute_model_recipe(recipe, output_dir=Path(temp) / "candidate")
        assert execution["status"] == "STRUCTURES_BUILT", execution["diagnostics"]
        assert len(observed_builder_arguments) == 1
        builder_arguments = observed_builder_arguments[0]
        assert builder_arguments["vacuum_angstrom"] == expected_vacuum
        assert "vacuum_padding_per_side_angstrom" not in builder_arguments

        candidate = execution["candidate_structures"][0]
        output = Path(candidate["path"])
        assert output.is_file()
        assert hashlib.sha256(output.read_bytes()).hexdigest() == candidate["sha256"]
        assert candidate["data_classification"] == "SYNTHETIC"
        assert candidate["builder_id"] == "ase_finite_metal_cluster"
        assert candidate["atom_count"] == 13
        assert candidate["composition"] == {"Cu": 13}
        assert candidate["validation"]["readback"] == "PASS"
        assert candidate["validation"]["pbc"] == [False, False, False]
        assert candidate["validation"]["scientific_approval"] is False
        assert execution["provenance"]["builder_executions"][0]["operation_id"] == "build_finite_metal_cluster"
        assert "ase_version=" in candidate["builder_version"]

        # Confirm the actual Builder output carries the selected padding on both
        # sides of every Cartesian axis, not merely the expected argument value.
        atoms = read(str(output), format="extxyz")
        positions = atoms.get_positions()
        cell = np.asarray(atoms.cell.array)
        for axis in range(3):
            extent = float(positions[:, axis].max() - positions[:, axis].min())
            assert abs(float(positions[:, axis].min()) - expected_vacuum) < 1e-7
            assert abs(float(cell[axis, axis]) - extent - 2.0 * expected_vacuum) < 1e-7

        receipt_line = (
            "SYNTHETIC_T2_TO_T3_FINITE_CLUSTER "
            f"operation_id=build_finite_metal_cluster "
            f"builder={candidate['builder_id']} "
            f"atom_count={candidate['atom_count']} "
            f"composition={candidate['composition']} "
            f"vacuum_angstrom={builder_arguments['vacuum_angstrom']} "
            f"sha256={candidate['sha256']} "
            f"readback={candidate['validation']['readback']}"
        )
        print(receipt_line)
        import os
        import warnings
        warnings.warn(receipt_line, UserWarning, stacklevel=1)
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            with Path(summary_path).open("a", encoding="utf-8") as summary:
                summary.write("### Synthetic finite-cluster Planner to ASE Builder\n\n" + receipt_line + "\n")
