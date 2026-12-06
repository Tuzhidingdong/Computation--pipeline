from __future__ import annotations

from copy import deepcopy
import hashlib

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
            "builder_operation_id": "build_molecule_conformer_from_smiles",
            "parameter_fields": ["smiles", "random_seed"],
            "required_parameters": ["smiles", "random_seed"],
            "structure_import": {"status": "AVAILABLE", "operation_id": "load_structure_model"},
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


def test_mismatched_finite_cluster_provider_surfaces_source_backed_shape_decision_without_builder_step():
    planning_input = _finite_cluster_input()
    planning_input["model_requirements"].append(
        _claim("model_requirements.shape", "decahedron", "ev-model-shape-alternative")
    )
    planning_input["evidence_refs"].append(_evidence("ev-model-shape-alternative"))

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes={
            "FINITE_CLUSTER": {
                "status": "SUPPORTED",
                "plugin_id": "synthetic-finite-cluster",
                "provider": "synthetic test provider",
                "entrypoint": "build_finite_metal_cluster",
            }
        },
    )

    assert result["status"] == "DECISION_REQUIRED"
    assert result["model_recipe"] is not None
    assert result["model_recipe"]["status"] == "DRAFT"
    assert result["model_recipe"]["construction_steps"] == []
    proposal = next(
        item for item in result["decision_proposals"]
        if item["subject"] == "model_recipe.construction_steps.parameters.shape"
    )
    assert proposal["recommended_option_id"] is None
    assert {item["value"] for item in proposal["options"]} == {"icosahedron", "decahedron"}
    assert any(
        item["code"] == "MODEL_BUILDER_ROUTE_IDENTITY_MISMATCH"
        for item in result["evidence_gaps"]
    )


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
    # The Owner-decision gap explains why coordinates may not be inferred; it
    # must never carry actual coordinate data or a fabricated atom graph.
    assert "positions" not in str(recipe).casefold()
    assert "cartesian" not in str(recipe).casefold()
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


def test_missing_random_seed_uses_versioned_operation_default_without_inventing_smiles():
    planning_input = _planning_input()
    planning_input["model_requirements"] = [_claim("model_requirements.smiles", "CCO")]

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
    )

    assert result["status"] == "READY"
    recipe = result["model_recipe"]
    assert recipe["status"] == "READY_FOR_REVIEW"
    step = recipe["construction_steps"][0]
    assert step["parameters"]["smiles"] == "CCO"
    assert step["parameters"]["random_seed"] == 0
    seed_source = next(row for row in step["parameter_sources"] if row["parameter_path"] == "random_seed")
    assert seed_source["source_kind"] == "OPERATION_DEFAULT"
    assert seed_source["default_id"] == "rdkit_conformer.random_seed.v1"


def test_blocked_builder_step_never_promotes_unconfirmed_parameter_values():
    planning_input = _planning_input()
    smiles = _claim("model_requirements.smiles", "CCO")
    unconfirmed_seed = _claim("model_requirements.random_seed", 271828)
    unconfirmed_seed["claim_status"] = "UNCONFIRMED"
    planning_input["model_requirements"] = [smiles, unconfirmed_seed]

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
    )

    assert result["status"] == "BLOCKED"
    recipe = result["model_recipe"]
    assert recipe["status"] == "BLOCKED"
    assert len(recipe["construction_steps"]) == 1
    step = recipe["construction_steps"][0]
    assert step["parameters"] == {"smiles": "CCO"}
    assert [row["parameter_path"] for row in step["parameter_sources"]] == ["smiles"]
    assert any(
        gap["code"] == "MODEL_CONSTRUCTION_INPUT_MISSING"
        and gap["field_path"].endswith("random_seed")
        for gap in result["evidence_gaps"]
    )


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

def test_supplied_structure_artifact_selects_import_and_skips_builder_inputs():
    planning_input = _planning_input()
    planning_input["systems"] = [_claim("systems.model_type", "MOLECULE")]
    planning_input["model_requirements"] = [_claim("model_requirements.model_origin", "SUPPLIED")]
    planning_input["input_artifact_refs"] = [{
        "object_type": "DataAnalysisArtifact",
        "object_id": "ART-STRUCTURE-SYNTHETIC-001",
        "schema_version": "1.0.0",
        "sha256": "6" * 64,
    }]
    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
    )
    assert result["status"] == "READY"
    recipe = result["model_recipe"]
    assert recipe["target_definition"]["model_origin"] == "SUPPLIED"
    assert [step["operation_id"] for step in recipe["construction_steps"]] == ["load_structure_model"]
    assert recipe["construction_steps"][0]["inputs"] == ["registered_input_artifact_refs"]
    assert recipe["construction_steps"][0]["parameters"] == {
        "structure_type": "MOLECULE",
        "artifact_id": "ART-STRUCTURE-SYNTHETIC-001",
    }


def test_custom_model_family_resolves_from_registered_plugin_route(monkeypatch):
    from pipeline_contracts.model_plugins.structure import adapters
    from pipeline_contracts.scientific_planning.model_recipe_planner import _normalise_model_type

    route = {
        "status": "SUPPORTED",
        "plugin_id": "custom_atomistic_plugin",
        "entrypoint": "build_custom_atomistic_model",
        "builder_operation_id": "build_custom_atomistic_model",
        "parameter_fields": ["custom_parameter"],
        "required_parameters": ["custom_parameter"],
        "operations": [{
            "capability_id": "custom_atomistic_plugin.structure",
            "capability_version": "1.0.0",
            "operation_id": "build_custom_atomistic_model",
            "operation_version": "1.0.0",
            "operation_type": "structure_construction",
            "provider_id": "custom_atomistic_plugin",
            "model_families": ["CUSTOM_ATOMISTIC_MODEL"],
        }],
    }
    monkeypatch.setattr(adapters, "plugin_routes", lambda: {
        "custom_atomistic_model": route,
    })

    assert adapters.get_model_plugin_route("CUSTOM_ATOMISTIC_MODEL")["plugin_id"] == "custom_atomistic_plugin"
    assert _normalise_model_type("CUSTOM_ATOMISTIC_MODEL") == "CUSTOM_ATOMISTIC_MODEL"
    descriptors = adapters.structure_operation_descriptors("CUSTOM_ATOMISTIC_MODEL")
    assert [item["operation_id"] for item in descriptors] == ["build_custom_atomistic_model"]


def test_custom_registered_model_family_is_accepted_without_planner_allowlist():
    planning_input = _planning_input()
    planning_input["systems"] = [
        _claim("systems.model_type", "CUSTOM_ATOMISTIC_MODEL"),
    ]
    planning_input["model_requirements"] = [
        _claim("model_requirements.custom_parameter", "explicit-owner-value"),
    ]
    capability = {
        "CUSTOM_ATOMISTIC_MODEL": {
            "status": "SUPPORTED",
            "plugin_id": "custom_atomistic_plugin",
            "builder_operation_id": "build_custom_atomistic_model",
            "entrypoint": "build_custom_atomistic_model",
            "parameter_fields": ["custom_parameter"],
            "required_parameters": ["custom_parameter"],
        }
    }

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=capability,
    )

    assert result["status"] == "READY"
    recipe = result["model_recipe"]
    assert recipe["model_type"] == "CUSTOM_ATOMISTIC_MODEL"
    step = recipe["construction_steps"][0]
    assert step["operation_id"] == "build_custom_atomistic_model"
    assert step["parameters"] == {"custom_parameter": "explicit-owner-value"}


def test_required_inputs_come_from_selected_capability_and_report_exact_missing_field():
    planning_input = _planning_input()
    planning_input["systems"] = [_claim("systems.model_type", "CRYSTAL")]
    planning_input["model_requirements"] = [
        _claim("model_requirements.source_artifact_ref", "ART-CRYSTAL-SOURCE"),
    ]
    capability = {
        "CRYSTAL": {
            "status": "SUPPORTED",
            "plugin_id": "test_crystal_builder",
            "entrypoint": "build_supercell",
            "parameter_fields": ["source_artifact_ref", "supercell_matrix"],
            "required_parameters": ["source_artifact_ref", "supercell_matrix"],
        }
    }
    result = plan_model_recipe_from_context(planning_input, capability_routes=capability)
    assert result["status"] == "BLOCKED"
    assert any(
        item["code"] == "MODEL_CONSTRUCTION_INPUT_MISSING"
        and item["field_path"].endswith(".supercell_matrix")
        for item in result["evidence_gaps"]
    )
    assert any(
        item["code"] == "MODEL_BUILDER_ROUTE_IDENTITY_MISMATCH"
        for item in result["evidence_gaps"]
    )
    assert result["model_recipe"]["construction_steps"] == []


def test_unmapped_fields_are_kept_and_consumed_only_by_matching_capability():
    planning_input = _planning_input()
    planning_input["systems"] = [_claim("systems.model_type", "MOLECULE")]
    planning_input["unresolved_or_unmapped"] = [{
        "raw_value": {"field": "model_requirements.smiles", "value": "CCO", "status": "CONFIRMED"},
        "evidence_ids": ["ev-model"],
    }]
    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
    )
    assert result["status"] == "READY"
    assert result["model_recipe"]["construction_steps"][0]["parameters"]["smiles"] == "CCO"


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
            "provider": "registered finite-cluster capability",
            "entrypoint": "build_finite_metal_cluster",
            "builder_operation_id": "build_finite_metal_cluster",
            "parameter_fields": [
                "shape", "element", "lattice_constant_angstrom", "vacuum_angstrom",
                "number_of_shells", "p", "q", "r", "length", "cutoff",
                "surfaces", "surface_energies_ev_angstrom2", "target_atom_count",
                "lattice_structure", "rounding",
            ],
            "required_parameters": ["shape", "lattice_constant_angstrom", "vacuum_angstrom"],
            "conditional_required_parameters": {"shape": {"icosahedron": ["number_of_shells"]}},
            "structure_import": {"status": "AVAILABLE", "operation_id": "load_structure_model"},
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


FINITE_CLUSTER_TARGET_ID = "synthetic-finite-cluster-target"


def _finite_cluster_owner_decision(planning_input, *, target_id=FINITE_CLUSTER_TARGET_ID) -> dict:
    """Schema-valid, Project/Run/target-bound Owner construction-mode DecisionRecord."""
    subject = "model_recipe.construction_mode"
    decision_id = "owner-finite-cluster-construction-mode"
    digest = hashlib.sha256(f"{subject}|{target_id}".encode("utf-8")).hexdigest()
    return {
        "decision_id": decision_id,
        "subject": subject,
        "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
        "status": "APPROVED_BY_USER",
        "selected_value": "OWNER_APPROVED_BUILDER_GENERATION",
        "source_evidence_refs": [],
        "policy_ref": None,
        "applicable_scope": (
            f"Project {planning_input['project']['project_id']} / "
            f"Run {planning_input['project']['project_run_id']} / target {target_id}"
        ),
        "target_id": target_id,
        "project_id": planning_input["project"]["project_id"],
        "project_run_id": planning_input["project"]["project_run_id"],
        "owner_identity": "SYNTHETIC_TEST owner",
        "owner_authority": "PROJECT_OWNER",
        "candidates": [],
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [],
        "requires_user_approval": False,
        "approval_ref": {
            "object_type": "LifecycleOwnerDecisionRecord",
            "object_id": decision_id,
            "schema_version": "1.0.0",
            "sha256": digest,
        },
        "missing_information": [],
        "minimum_questions": [],
    }


def _finite_cluster_registry_geometry_claims() -> list[dict]:
    """Source-backed fields the registered generic Builder needs in addition to shape.

    The registered Builder declares its exact geometry field as ``geometry_type`` and
    its vacuum padding as a versioned parameter. Supplying both explicitly keeps this
    fixture independent of the descriptor default while preserving source provenance.
    """
    return [
        _claim("model_requirements.geometry_type", "icosahedron"),
        _claim("model_requirements.vacuum_padding_per_side_angstrom", 5.0),
    ]


def test_finite_cluster_planner_emits_exact_registered_ase_contract_from_confirmed_inputs():
    from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY

    planning_input = _finite_cluster_input()
    planning_input["model_requirements"].extend(_finite_cluster_registry_geometry_claims())

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_finite_cluster_route(),
        approved_decisions=[_finite_cluster_owner_decision(planning_input)],
        target_id=FINITE_CLUSTER_TARGET_ID,
        structure_plugin_registry=STRUCTURE_PLUGIN_REGISTRY,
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
    assert recipe["plugin_id"] == "ase_parameterized_finite_cluster"
    assert recipe["composition"] == {"Cu": 13}
    assert recipe["validation_contract"]["construction_scope"] == "ISOLATED_FINITE_METAL_CLUSTER_INTERMEDIATE_ONLY"
    assert recipe["validation_contract"]["support_assembly_status"] == "NOT_PROVIDED_BY_FINITE_CLUSTER_BUILDER"
    assert recipe["validation_contract"]["execution_status"] == "NOT_EXECUTED"
    assert recipe["validation_contract"]["geometry_status"] == "NOT_GENERATED"
    parameter_evidence = recipe["validation_contract"]["builder_parameter_evidence_refs"]
    assert set(parameter_evidence) == {
        "shape", "composition", "lattice_constant_angstrom",
        "number_of_shells", "vacuum_padding_per_side_angstrom",
    }
    assert all(
        [item["evidence_id"] for item in refs] == ["ev-model"]
        for refs in parameter_evidence.values()
    )
    assert len(recipe["construction_steps"]) == 1
    step = recipe["construction_steps"][0]
    assert step["operation_id"] == "invoke_registered_structure_builder"
    assert step["inputs"] == [
        "confirmed_high_level_requirements", "source_artifacts_when_required",
    ]
    assert step["expected_artifacts"] == [
        "candidate_structure", "builder_provenance", "readback_validation",
    ]
    assert step["parameters"] == {
        "shape": "icosahedron",
        "composition": {"Cu": 13},
        "lattice_constant_angstrom": 3.615,
        "vacuum_padding_per_side_angstrom": 5.0,
        "number_of_shells": 2,
    }
    pin = step["builder_capability_ref"]
    assert pin["plugin_id"] == "ase_parameterized_finite_cluster"
    assert pin["capability_id"] == "structure.builder.parameterized_finite_cluster"
    assert pin["capability_version"] == "1.0.0"
    assert len(pin["implementation_sha256"]) == 64
    assert len(pin["parameter_schema_sha256"]) == 64
    owner = next(
        item for item in recipe["decision_records"]
        if item["subject"] == "model_recipe.construction_mode"
    )
    assert owner["selected_value"] == "OWNER_APPROVED_BUILDER_GENERATION"
    assert owner["requires_user_approval"] is False
    assert result["provenance"]["pipeline_decision_ids"] == [owner["decision_id"]]
    assert "model_spec" not in str(recipe).casefold()
    assert "atom_graph" not in str(recipe).casefold()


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


def test_finite_cluster_multielement_composition_is_checked_against_capability_scope():
    from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY

    planning_input = _finite_cluster_input({"Ni": 12, "Co": 1})
    planning_input["model_requirements"].extend(_finite_cluster_registry_geometry_claims())
    alloy_ordering = ["Ni"] * 12 + ["Co"]
    planning_input["model_requirements"].append(
        _claim("model_requirements.alloy_site_ordering", alloy_ordering)
    )

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_finite_cluster_route(),
        approved_decisions=[_finite_cluster_owner_decision(planning_input)],
        target_id=FINITE_CLUSTER_TARGET_ID,
        structure_plugin_registry=STRUCTURE_PLUGIN_REGISTRY,
    )

    # Multi-element compositions are explicitly supported by the registered
    # generic ASE Builder once the exact alloy ordering is declared.
    assert result["status"] == "READY", {
        "evidence_gaps": result["evidence_gaps"],
        "implementation_gaps": result["implementation_gaps"],
    }
    assert not any(
        item["code"] == "MODEL_BUILDER_SCOPE_UNAVAILABLE"
        for item in result["implementation_gaps"]
    )
    recipe = result["model_recipe"]
    assert recipe["status"] == "READY_FOR_REVIEW"
    assert recipe["composition"] == {"Ni": 12, "Co": 1}
    assert len(recipe["construction_steps"]) == 1
    step = recipe["construction_steps"][0]
    assert step["parameters"]["composition"] == {"Ni": 12, "Co": 1}
    assert step["parameters"]["alloy_site_ordering"] == alloy_ordering
    assert step["builder_capability_ref"]["capability_id"] == "structure.builder.parameterized_finite_cluster"
    validate_object(recipe, "ModelRecipe")


def test_finite_cluster_element_composition_conflict_blocks_builder_route():
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
    from pipeline_contracts.model_plugins.structure.adapters import build_finite_metal_cluster

    planning_input = _finite_cluster_input()
    planning_input["model_requirements"].extend(_finite_cluster_registry_geometry_claims())
    planning_input["model_requirements"].append(
        _claim("model_requirements.element", "Sn")
    )

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_finite_cluster_route(),
        approved_decisions=[_finite_cluster_owner_decision(planning_input)],
        target_id=FINITE_CLUSTER_TARGET_ID,
        structure_plugin_registry=STRUCTURE_PLUGIN_REGISTRY,
    )

    assert result["status"] == "READY", result.get("evidence_gaps")
    recipe = result["model_recipe"]
    validate_object(recipe, "ModelRecipe")
    assert len(recipe["construction_steps"]) == 1
    parameters = recipe["construction_steps"][0]["parameters"]
    # The Planner retains both values verbatim; it never silently resolves the
    # element/composition conflict by choosing one of them.
    assert parameters["composition"] == {"Cu": 13}
    assert parameters["element"] == "Sn"

    # The exact registered ASE gate refuses the conflicting Builder route.
    with TemporaryDirectory() as temp:
        attempt = build_finite_metal_cluster(
            parameters, output_path=Path(temp) / "conflict.extxyz",
        )
    assert attempt["status"] == "NEEDS_DECISION"
    assert any(
        "element" in item and "composition" in item
        for item in attempt["decision_required"]
    ), attempt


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


def test_finite_cluster_planner_recipe_runs_unchanged_through_real_ase_builder_when_combined():
    try:
        from pipeline_contracts.scientific_planning.structure_generation_adapter import execute_model_recipe
        from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY
        from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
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

    # No route fixture: the Planner must discover the actual registered T3
    # capability from this combined checkout's existing plugin registry. The
    # Owner construction-mode DecisionRecord is the mandatory execution receipt.
    planning_input = _finite_cluster_input()
    planning_input["model_requirements"].extend(_finite_cluster_registry_geometry_claims())
    result = plan_model_recipe_from_context(
        planning_input,
        approved_decisions=[_finite_cluster_owner_decision(planning_input)],
        target_id=FINITE_CLUSTER_TARGET_ID,
        structure_plugin_registry=STRUCTURE_PLUGIN_REGISTRY,
    )
    assert result["status"] == "READY", {
        "evidence_gaps": result["evidence_gaps"],
        "implementation_gaps": result["implementation_gaps"],
    }
    recipe = result["model_recipe"]
    validate_object(recipe, "ModelRecipe")

    # Pass the Planner's original schema-valid Recipe directly to T3. No test-side
    # field patching or parallel recipe wrapper is permitted.
    with TemporaryDirectory() as temp:
        execution = execute_model_recipe(recipe, output_dir=Path(temp) / "candidate")
        assert execution["status"] == "STRUCTURES_BUILT", execution["diagnostics"]
        candidate = execution["candidate_structures"][0]
        output = Path(candidate["path"])
        assert output.is_file()
        assert hashlib.sha256(output.read_bytes()).hexdigest() == candidate["sha256"]
        assert candidate["data_classification"] == "SYNTHETIC"
        assert candidate["builder_id"] == "ase_parameterized_finite_cluster"
        assert candidate["atom_count"] == 13
        assert candidate["composition"] == {"Cu": 13}
        assert candidate["validation"]["readback"] == "PASS"
        assert candidate["validation"]["pbc"] == [False, False, False]
        assert candidate["validation"]["scientific_approval"] is False
        assert execution["provenance"]["builder_executions"][0]["operation_id"] == "invoke_registered_structure_builder"
        assert candidate["builder_version"]
        assert len(candidate["implementation_sha256"]) == 64
        receipt_line = (
            "SYNTHETIC_T2_TO_T3_FINITE_CLUSTER "
            f"operation_id=invoke_registered_structure_builder "
            f"builder={candidate['builder_id']} "
            f"atom_count={candidate['atom_count']} "
            f"composition={candidate['composition']} "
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


def _user_answer_record(planning_input, *, value, record_id="scr-answer-001",
                        field_path="model_recipe.construction_steps.parameters.random_seed",
                        target_id="target-1"):
    from pipeline_contracts.scientific_planning.bundle import canonical_sha256

    payload = {
        "record_id": record_id,
        "schema_version": "1.0.0",
        "project_id": planning_input["project"]["project_id"],
        "project_run_id": planning_input["project"]["project_run_id"],
        "target_id": target_id,
        "field_path": field_path,
        "value": value,
        "original_answer": f"The user explicitly answered: {value}",
        "unit": None,
        "data_type": None,
        "source_kind": "USER_ANSWER",
        "source_ref": None,
        "source_refs": [{"kind": "clarification_question", "ref": "question-synthetic"}],
        "source_sha256": None,
        "locator": None,
        "source_metadata": {"question_id": "question-synthetic"},
        "trust_level": "UNVERIFIED",
        "confirmation_status": "UNCONFIRMED",
        "generated_by": None,
        "stage": None,
        "created_at": "2026-12-02T00:00:00Z",
        "created_by": None,
        "dependencies": {
            "parent_manifest_sha256": MANIFEST_SHA,
            "parent_planning_input_sha256": canonical_sha256(planning_input),
            "profile_sha256": "5" * 64,
            "target_id": target_id,
        },
        "dependency_summary": None,
        "version": 1,
        "supersedes_record_id": None,
    }
    return {
        **payload,
        "record_sha256": canonical_sha256(payload),
        "lifecycle_state": "ACTIVE",
    }


def test_valid_user_answer_closes_only_the_exact_missing_builder_parameter():
    from pipeline_contracts.scientific_planning.user_answer_context import (
        build_user_answer_context,
    )

    planning_input = _planning_input()
    planning_input["model_requirements"] = [
        _claim("model_requirements.smiles", "CCO"),
    ]
    record = _user_answer_record(planning_input, value=2718)
    user_answer_context = build_user_answer_context(
        planning_input,
        target_id="target-1",
        records=[record],
    )

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
        target_id="target-1",
        user_answer_context=user_answer_context,
    )

    assert result["status"] == "READY", {
        "evidence_gaps": result.get("evidence_gaps"),
        "implementation_gaps": result.get("implementation_gaps"),
        "decision_proposals": result.get("decision_proposals"),
        "user_answer_context": result.get("user_answer_context"),
        "model_recipe": result.get("model_recipe"),
    }
    recipe = result["model_recipe"]
    assert recipe["construction_steps"][0]["parameters"] == {
        "smiles": "CCO",
        "random_seed": 2718,
    }
    answer_source = next(
        row for row in recipe["construction_steps"][0]["parameter_sources"]
        if row["source_kind"] == "USER_ANSWER"
    )
    assert answer_source["parameter_path"] == "random_seed"
    assert answer_source["user_answer_record_id"] == record["record_id"]
    assert answer_source["user_answer_record_sha256"] == record["record_sha256"]
    assert answer_source["original_answer"] == record["original_answer"]
    assert answer_source["normalized_value"] == 2718
    assert answer_source["responder_trust_level"] == "UNVERIFIED"
    assert answer_source["confirmation_status"] == "UNCONFIRMED"
    assert answer_source["responder_id"] is None
    assert result["user_answer_context"]["status"] == "CONSUMED"
    assert result["user_answer_context"]["user_answers_are_not_evidence"] is True
    assert result["user_answer_context"]["user_answers_are_not_owner_approval"] is True


def test_distinct_active_user_answers_return_conflict_with_all_record_provenance():
    from pipeline_contracts.scientific_planning.user_answer_context import (
        build_user_answer_context,
    )

    planning_input = _planning_input()
    planning_input["model_requirements"] = [
        _claim("model_requirements.smiles", "CCO"),
    ]
    records = [
        _user_answer_record(planning_input, value=11, record_id="scr-answer-a"),
        _user_answer_record(planning_input, value=12, record_id="scr-answer-b"),
    ]
    context = build_user_answer_context(
        planning_input, target_id="target-1", records=records,
    )

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
        target_id="target-1",
        user_answer_context=context,
    )

    assert result["status"] == "BLOCKED"
    assert result["user_answer_context"]["status"] == "CONFLICT"
    conflict = result["user_answer_context"]["conflicts"][0]
    assert conflict["status"] == "CONFLICT"
    assert {
        source["user_answer_record_id"]
        for source in conflict["sources"]
        if source["source_kind"] == "USER_ANSWER"
    } == {"scr-answer-a", "scr-answer-b"}
    assert result["decision_proposals"] == []


def test_user_answer_conflicting_with_manifest_value_is_not_selected():
    from pipeline_contracts.scientific_planning.user_answer_context import (
        build_user_answer_context,
    )

    planning_input = _planning_input()
    record = _user_answer_record(planning_input, value=999)
    context = build_user_answer_context(
        planning_input, target_id="target-1", records=[record],
    )

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
        target_id="target-1",
        user_answer_context=context,
    )

    assert result["status"] == "BLOCKED"
    assert result["user_answer_context"]["status"] == "CONFLICT"
    assert result["user_answer_context"]["conflicts"]
    conflict_sources = result["user_answer_context"]["conflicts"][0]["sources"]
    assert any(row["source_kind"] == "USER_ANSWER" for row in conflict_sources)
    assert any(row["source_kind"] == "MANIFEST_EVIDENCE" for row in conflict_sources)
    assert result["decision_proposals"] == []


def test_user_answer_cannot_replace_model_family_or_other_non_parameter_decisions():
    from pipeline_contracts.scientific_planning.user_answer_context import (
        build_user_answer_context,
    )

    planning_input = _planning_input()
    record = _user_answer_record(
        planning_input,
        value="SURFACE",
        field_path="model_recipe.model_type",
    )
    context = build_user_answer_context(
        planning_input, target_id="target-1", records=[record],
    )

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
        target_id="target-1",
        user_answer_context=context,
    )

    assert result["model_recipe"]["model_type"] == "MOLECULE"
    assert result["user_answer_context"]["consumed_record_ids"] == []
    assert result["user_answer_context"]["status"] == "VALIDATED_NOT_APPLIED"


def test_user_answer_does_not_clear_registered_builder_implementation_blocker():
    from pipeline_contracts.scientific_planning.user_answer_context import (
        build_user_answer_context,
    )

    planning_input = _planning_input()
    planning_input["model_requirements"] = [
        _claim("model_requirements.smiles", "CCO"),
    ]
    record = _user_answer_record(planning_input, value=2718)
    context = build_user_answer_context(
        planning_input, target_id="target-1", records=[record],
    )
    unavailable = _supported_molecule_route()
    unavailable["MOLECULE"]["status"] = "UNSUPPORTED"

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=unavailable,
        target_id="target-1",
        user_answer_context=context,
    )

    assert result["status"] in {"IMPLEMENTATION_GAP", "TOOL_UNAVAILABLE"}
    assert result["implementation_gaps"]
    assert result["user_answer_context"]["status"] == "CONSUMED"


def test_user_statement_remains_a_distinct_primary_upstream_source():
    planning_input = _planning_input()
    planning_input["provenance"] = {
        "manifest_sha256": MANIFEST_SHA,
        "source_type": "user_statement",
        "source_document_sha256": "6" * 64,
    }

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
    )

    assert result["status"] == "READY"
    assert result["provenance"]["source_type"] == "user_statement"
    upstream = result["model_recipe"]["planning_metadata"]["upstream_sha256s"]
    assert upstream["user_statement"] == "6" * 64
    assert "owner_intake" not in upstream


def test_semantic_intent_keyword_is_additive_and_must_match_input_sidecar():
    planning_input = _planning_input()
    planning_input["semantic_intent"] = {
        "intent_id": "intent-input",
        "intent_sha256": "a" * 64,
    }
    supplied = {
        "intent_id": "intent-different",
        "intent_sha256": "b" * 64,
    }

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
        semantic_intent=supplied,
    )

    assert result["status"] == "BLOCKED"
    assert any(
        item["code"] == "SEMANTIC_INTENT_PROVENANCE_MISMATCH"
        for item in result["evidence_gaps"]
    )


def test_valid_typed_semantic_intent_sidecar_is_accepted_with_exact_input_evidence():
    from pipeline_contracts.scientific_planning.semantic_intent_frontend import (
        compile_semantic_intent,
    )

    planning_input = _planning_input()
    evidence_ref = planning_input["evidence_refs"][0]
    prompt = "Please plan from the supplied context."
    quote = "plan from the supplied context"
    proposal = {
        "component_roles": [],
        "source_facts": [{
            "field_path": "structure.intent",
            "raw_value": quote,
            "evidence_quote": quote,
            "evidence_ids": [evidence_ref["evidence_id"]],
        }],
        "interpretations": [{
            "field_path": "target.role",
            "candidate_value": "general planning role",
            "rationale": "This remains an interpretation rather than a source fact.",
            "evidence_ids": [evidence_ref["evidence_id"]],
        }],
        "constraints": [],
        "declared_unknowns": [],
        "unresolved_slots": [],
    }
    semantic_result = compile_semantic_intent(
        [{"evidence_ref": evidence_ref, "excerpt": prompt}],
        intent_request=prompt,
        transport=lambda _request: proposal,
    )
    assert semantic_result["intent"] is not None, semantic_result
    semantic_intent = semantic_result["intent"]
    planning_input["semantic_intent"] = semantic_intent

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
        semantic_intent=semantic_intent,
    )

    assert result["status"] == "READY", result
    assert result["semantic_intent"]["intent_id"] == semantic_intent["intent_id"]
    assert result["semantic_intent"]["intent_sha256"] == semantic_intent["intent_sha256"]
    assert result["provenance"]["semantic_intent_status"] == semantic_intent["status"]


def test_text_intake_run_adapter_consumes_exact_information_gap_replan_envelope():
    from pipeline_contracts.scientific_planning.bundle import canonical_sha256
    from pipeline_contracts.scientific_planning.user_answer_context import (
        USER_ANSWER_CONTEXT_SCHEMA,
        build_user_answer_context_for_run,
    )

    planning_input = _planning_input()
    planning_input["model_requirements"] = [
        _claim("model_requirements.smiles", "CCO"),
    ]
    record = _user_answer_record(planning_input, value=314159)

    class Store:
        def get_records(
            self, *, project_id, project_run_id, target_id,
            source_kind, field_paths=None, include_superseded=True,
        ):
            assert project_id == "synthetic-project"
            assert project_run_id == "synthetic-run-001"
            assert target_id == "target-1"
            assert source_kind == "USER_ANSWER"
            assert field_paths is None
            assert include_superseded is True
            return (record,)

    information_gap_result = {
        "schema_version": "information-gap-replan/v1",
        "status": "READY",
        "planning_input": deepcopy(planning_input),
        "planning_input_sha256": canonical_sha256(planning_input),
        "user_answer_context": [{
            "record_id": record["record_id"],
            "record_sha256": record["record_sha256"],
            "source_kind": "USER_ANSWER",
            "field_path": record["field_path"],
            "original_answer": record["original_answer"],
            "normalized_value": record["value"],
            "unit": record["unit"],
            "target_id": record["target_id"],
            "dependencies": deepcopy(record["dependencies"]),
        }],
        "preserve_manifest_and_evidence_bytes": True,
        "user_answers_are_not_evidence": True,
        "user_answers_are_not_owner_approval": True,
    }
    context = build_user_answer_context_for_run(
        project_id="synthetic-project",
        project_run_id="synthetic-run-001",
        target_id="target-1",
        planning_input=planning_input,
        planning_input_sha256=canonical_sha256(planning_input),
        context_store=Store(),
        information_gap_result=information_gap_result,
    )

    assert context["status"] == "READY"
    assert context["schema"] == USER_ANSWER_CONTEXT_SCHEMA
    assert context["schema_version"] == 1
    assert context["records"][0]["record_id"] == record["record_id"]
    assert context["records"][0]["trust_level"] == "UNVERIFIED"
    assert context["records"][0]["created_by"] is None


def test_user_answer_cannot_satisfy_a_formal_owner_model_family_decision():
    from pipeline_contracts.scientific_planning.user_answer_context import (
        build_user_answer_context,
    )

    planning_input = _planning_input()
    planning_input["systems"] = []
    record = _user_answer_record(
        planning_input,
        value="MOLECULE",
        field_path="model_recipe.model_type",
    )
    context = build_user_answer_context(
        planning_input,
        target_id="target-1",
        records=[record],
    )

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
        target_id="target-1",
        user_answer_context=context,
    )

    assert result["model_recipe"] is None
    assert result["user_answer_context"]["consumed_record_ids"] == []
    assert result["user_answer_context"]["status"] == "VALIDATED_NOT_APPLIED"
    assert any(
        item["decision_key"] == "model_recipe.model_type"
        and item["status"] == "NEEDS_OWNER_DECISION"
        for item in result["owner_decision_requirements"]
    )
    assert result["decision_records"] == []
    assert result["decision_proposals"] == []


def test_molecule_formula_and_atom_count_are_normalized_to_an_element_inventory():
    pytest.importorskip("pymatgen")
    planning_input = _planning_input()
    planning_input["model_requirements"] = [
        _claim("model_requirements.smiles", "[H][H]"),
        _claim("model_requirements.composition.formula", "H2"),
        _claim("model_requirements.composition.atom_count", 2),
        _claim("model_requirements.random_seed", 314159),
    ]

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
        target_id="target-1",
    )

    assert result["status"] == "READY"
    recipe = result["model_recipe"]
    assert recipe["composition"] == {"H": 2}
    assert recipe["status"] == "READY_FOR_REVIEW"
    validate_object(recipe, "ModelRecipe")


def test_molecule_formula_conflicting_with_the_declared_atom_count_blocks_normalization():
    pytest.importorskip("pymatgen")
    planning_input = _planning_input()
    planning_input["model_requirements"] = [
        _claim("model_requirements.smiles", "[H][H]"),
        _claim("model_requirements.composition.formula", "H2"),
        _claim("model_requirements.composition.atom_count", 3),
        _claim("model_requirements.random_seed", 314159),
    ]

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
        target_id="target-1",
    )

    assert result["status"] == "BLOCKED"
    assert any(
        item["code"] == "MOLECULE_COMPOSITION_ATOM_COUNT_MISMATCH"
        for item in result["evidence_gaps"]
    )


def test_molecule_h2cco_formula_is_normalized_without_choosing_an_isomer():
    pytest.importorskip("pymatgen")
    planning_input = _planning_input()
    planning_input["model_requirements"] = [
        _claim("model_requirements.smiles", "CCO"),
        _claim("model_requirements.composition.formula", "H2CCO"),
        _claim("model_requirements.composition.atom_count", 5),
        _claim("model_requirements.random_seed", 314159),
    ]

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
        target_id="target-1",
    )

    assert result["status"] == "READY"
    recipe = result["model_recipe"]
    # Element counts only: the formula does not pick ketene vs. another H2C2O
    # connectivity, and the Planner never converts it into a topology.
    assert recipe["composition"] == {"C": 2, "H": 2, "O": 1}
    assert recipe["topology"] is None
    assert "isomer" not in str(recipe["construction_steps"]).casefold()
    validate_object(recipe, "ModelRecipe")


def test_formula_and_its_own_normalized_inventory_are_not_a_scientific_choice():
    pytest.importorskip("pymatgen")
    planning_input = _planning_input()
    planning_input["model_requirements"] = [
        _claim("model_requirements.smiles", "CCO"),
        _claim("model_requirements.composition.formula", "H2CCO"),
        _claim("model_requirements.composition", {"H": 2, "C": 2, "O": 1}),
        _claim("model_requirements.composition.atom_count", 5),
        _claim("model_requirements.random_seed", 314159),
    ]

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes=_supported_molecule_route(),
        target_id="target-1",
    )

    assert result["status"] == "READY", result.get("decision_proposals")
    assert result["decision_proposals"] == []
    assert result["model_recipe"]["composition"] == {"C": 2, "H": 2, "O": 1}


def test_rdkit_random_seed_uses_versioned_operation_default_without_owner_question():
    planning_input = _planning_input()
    planning_input["model_requirements"] = [
        _claim("model_requirements.smiles", "CCO"),
    ]
    route = _supported_molecule_route()
    route["MOLECULE"]["required_parameters"] = ["smiles", "random_seed"]

    result = plan_model_recipe_from_context(
        planning_input, capability_routes=route, target_id="target-1",
    )

    assert result["status"] == "READY", result
    step = result["model_recipe"]["construction_steps"][0]
    assert step["parameters"]["random_seed"] == 0
    seed_source = next(row for row in step["parameter_sources"] if row["parameter_path"] == "random_seed")
    assert seed_source["source_kind"] == "OPERATION_DEFAULT"
    assert seed_source["default_id"] == "rdkit_conformer.random_seed.v1"


def test_h2_and_h2cco_runtime_readiness_flows_to_input_generation_options_without_inventory_mutation(tmp_path, monkeypatch):
    from pipeline_contracts.project_pipeline import ProjectPipeline
    from pipeline_contracts.scientific_planning.bundle import canonical_sha256
    from pipeline_contracts.scientific_planning.user_answer_context import build_user_answer_context
    from pipeline_contracts.input_generation_tiers import build_input_generation_tiers, resolve_input_generation_selection

    target_id = "target-readiness-e2e"
    route = _supported_molecule_route()
    route["MOLECULE"]["required_parameters"] = ["smiles", "random_seed"]

    # H2: an exact, target-bound, formally approved DecisionRecord supplies SMILES.
    h2_input = _planning_input()
    h2_input["project"]["target_id"] = target_id
    h2_input["model_requirements"] = [_claim("model_requirements.smiles", "[H][H]")]
    h2_evidence = _evidence()
    h2_decision = {
        "decision_id": "approved-h2-smiles",
        "subject": "model_recipe.construction_steps.parameters.smiles",
        "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
        "status": "APPROVED_BY_USER",
        "selected_value": "[H][H]",
        "source_evidence_refs": [h2_evidence],
        "policy_ref": None,
        "applicable_scope": "Project synthetic-project / Run synthetic-run-001 / target-readiness-e2e",
        "target_id": target_id,
        "project_id": h2_input["project"]["project_id"],
        "project_run_id": h2_input["project"]["project_run_id"],
        "owner_identity": "SYNTHETIC_TEST owner",
        "owner_authority": "PROJECT_OWNER",
        "candidates": [
            {"candidate_id": "h2", "value": "[H][H]", "evidence_refs": [h2_evidence], "compatibility_status": "EVIDENCE_BACKED"},
            {"candidate_id": "other", "value": "O", "evidence_refs": [h2_evidence], "compatibility_status": "EVIDENCE_BACKED"},
        ],
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [],
        "requires_user_approval": True,
        "approval_ref": {
            "object_type": "LifecycleOwnerDecisionRecord",
            "object_id": "owner-decision-h2-smiles",
            "schema_version": "1.0.0",
            "sha256": "4" * 64,
        },
        "missing_information": [],
        "minimum_questions": [],
    }
    h2_plan = plan_model_recipe_from_context(
        h2_input, capability_routes=route, target_id=target_id,
        approved_decisions=[h2_decision],
    )
    assert h2_plan["status"] == "READY", h2_plan
    h2_recipe = h2_plan["model_recipe"]
    assert h2_recipe["construction_steps"][0]["parameters"]["smiles"] == "[H][H]"
    assert any(
        row["source_kind"] == "APPROVED_DECISION"
        for row in h2_recipe["construction_steps"][0]["parameter_sources"]
    )

    # H2CCO: a validated ordinary answer supplies only the exact missing SMILES;
    # it remains UNVERIFIED/UNCONFIRMED and is not converted into EvidenceRef.
    h2cco_input = _planning_input()
    h2cco_input["project"]["target_id"] = target_id
    h2cco_input["model_requirements"] = []
    h2cco_answer = _user_answer_record(
        h2cco_input,
        value="C=C=O",
        record_id="scr-answer-h2cco",
        field_path="model_recipe.construction_steps.parameters.smiles",
        target_id=target_id,
    )
    h2cco_context = build_user_answer_context(
        h2cco_input, target_id=target_id, records=[h2cco_answer],
    )
    h2cco_plan = plan_model_recipe_from_context(
        h2cco_input, capability_routes=route, target_id=target_id,
        user_answer_context=h2cco_context,
    )
    assert h2cco_plan["status"] == "READY", h2cco_plan
    h2cco_recipe = h2cco_plan["model_recipe"]
    h2cco_step = h2cco_recipe["construction_steps"][0]
    assert h2cco_step["parameters"]["smiles"] == "C=C=O"
    assert h2cco_step["parameters"]["random_seed"] == 0
    answer_source = next(row for row in h2cco_step["parameter_sources"] if row["source_kind"] == "USER_ANSWER")
    assert answer_source["user_answer_record_id"] == "scr-answer-h2cco"
    assert answer_source["responder_trust_level"] == "UNVERIFIED"
    assert answer_source["confirmation_status"] == "UNCONFIRMED"
    assert h2cco_plan["user_answer_context"]["user_answers_are_not_evidence"] is True
    assert h2cco_plan["user_answer_context"]["user_answers_are_not_owner_approval"] is True
    assert not any(ref.get("source_type") == "USER_ANSWER" for ref in h2cco_recipe["source_evidence_refs"])

    cases = [
        (h2_recipe, {"H": 2}, 2, ["H", "H"], "[H][H]"),
        (h2cco_recipe, {"C": 2, "H": 2, "O": 1}, 5, ["C", "C", "H", "H", "O"], "C=C=O"),
    ]
    for recipe, composition, atom_count, elements, smiles in cases:
        inventory_target = {
            "target_id": target_id,
            "model_family": "MOLECULE",
            "status": "MISSING_SOURCE_EVIDENCE",
            "blocking_reasons": ["SOURCE_EVIDENCE_NOT_VERIFIABLE", "REQUIRED_BUILDER_PARAMETERS_MISSING"],
            "parameter_completeness": {"missing": ["random_seed", "smiles"]},
            "parameters": {},
            "composition": composition,
            "atom_count": atom_count,
            "source_evidence_ids": [],
            "source_evidence_refs": [],
        }
        original_inventory_target = deepcopy(inventory_target)
        inventory_sha = "a" * 64

        class SelectionStub:
            def validate_structure_selection(self, run_id):
                return {
                    "inventory": {
                        "inventory_sha256": inventory_sha,
                        "targets": [inventory_target],
                    },
                    "selection": {
                        "selected_target_ids": [target_id],
                        "selection_sha256": "b" * 64,
                    },
                }

        gate = ProjectPipeline._single_target_structure_selection_gate(
            SelectionStub(), "synthetic-run-001",
            expected_model_family="MOLECULE",
            target_id=target_id,
            model_recipe=recipe,
        )
        assert gate["status"] == "READY", gate.get("diagnostics")
        assert gate["target"]["parameters"]["smiles"] == smiles
        assert gate["target"]["parameters"]["random_seed"] == 0
        assert gate["runtime_readiness"]["inventory_sha256"] == inventory_sha
        assert gate["runtime_readiness"]["inventory_mutated"] is False
        assert canonical_sha256(inventory_target) == canonical_sha256(original_inventory_target)

        # Exercise the public generate_models() entrypoint as well as the isolated
        # readiness gate. The fake Builder returns a deliberate downstream stop;
        # reaching it proves that target readiness no longer blocks generation.
        from pathlib import Path
        from types import SimpleNamespace
        from pipeline_contracts.project_pipeline import ProjectPipeline
        from pipeline_contracts.scientific_planning import planning_orchestrator
        import pipeline_contracts.project_pipeline as project_pipeline_module
        import pipeline_contracts.model_plugins.structure as structure_module

        run_root_parent = tmp_path / ("generate-models-" + target_id + "-" + canonical_sha256(smiles)[:8])
        output_root = run_root_parent / "runs"
        run_root = output_root / "synthetic-run-001"
        run_root.mkdir(parents=True)
        (run_root / "manifest.json").write_text("{}\n", encoding="utf-8")
        data_root = run_root_parent / "Data_analysis_project"
        data_root.mkdir(parents=True)
        run_manifest = {
            "project": {"project_id": h2_input["project"]["project_id"]},
            "diagnostics": [],
        }
        frozen_scope = {
            "inventory": {
                "inventory_sha256": inventory_sha,
                "targets": [original_inventory_target],
            },
            "selection": {
                "selected_target_ids": [target_id],
                "selection_sha256": "b" * 64,
            },
        }

        class LifecycleStub:
            def manifest(self, run_id):
                assert run_id == "synthetic-run-001"
                return deepcopy(run_manifest)

            def stage(self, run_id, stage_name):
                if stage_name == "MODEL_APPROVAL":
                    return {"status": "PENDING", "outputs": {}}
                if stage_name in {"DOCX_INGEST", "EVIDENCE_REVIEW"}:
                    return {"status": "COMPLETED", "outputs": {}}
                return {"status": "PENDING", "outputs": {}}

        class StoreStub:
            def event(self, *args, **kwargs):
                return None

        class PipelineHarness(ProjectPipeline):
            def __init__(self):
                self.lifecycle = LifecycleStub()
                self.store = StoreStub()
                self.output_root = output_root

            def validate_structure_selection(self, run_id):
                assert run_id == "synthetic-run-001"
                return deepcopy(frozen_scope)

        api = SimpleNamespace(
            register_inputs=lambda *args, **kwargs: None,
            read_artifact_record=lambda *args, **kwargs: {},
            resolve_artifact_path=lambda *args, **kwargs: None,
        )
        planning_flow = {
            "status": "READY",
            "planning": {},
            "planning_input": h2cco_input if smiles == "C=C=O" else h2_input,
            "model_recipe": recipe,
            "model_recipe_sha256": (recipe.get("planning_metadata") or {}).get("object_sha256"),
            "model_recipe_planner_result": {"status": "READY", "model_recipe": recipe},
        }
        builder_calls = []

        def fake_builder(builder_recipe, **kwargs):
            builder_calls.append({
                "recipe": builder_recipe,
                "parameters": deepcopy(builder_recipe["construction_steps"][0]["parameters"]),
                "output_dir": str(kwargs["output_dir"]),
            })
            return {
                "status": "IMPLEMENTATION_GAP",
                "diagnostics": [{"code": "SYNTHETIC_TEST_STOP_AFTER_READINESS"}],
            }

        monkeypatch.setattr(
            project_pipeline_module, "_legacy_docx_review_is_complete",
            lambda *args, **kwargs: True,
        )
        monkeypatch.setattr(
            planning_orchestrator, "prepare_manifest_model_planning",
            lambda *args, **kwargs: planning_flow,
        )
        monkeypatch.setattr(
            planning_orchestrator, "_load_required_model_flow_function",
            lambda *args, **kwargs: fake_builder,
        )
        monkeypatch.setattr(
            structure_module, "make_structure_artifact_registrar",
            lambda **kwargs: SimpleNamespace(),
        )
        generated = PipelineHarness().generate_models(
            "synthetic-run-001",
            model_config={"capability_routes": route},
            data_analysis_api=api,
            preview_renderer=None,
            data_analysis_project_root=data_root,
        )
        assert generated["status"] == "IMPLEMENTATION_GAP", generated
        assert generated["stage"] == "STRUCTURE_BUILDER"
        assert len(builder_calls) == 1
        assert builder_calls[0]["parameters"]["smiles"] == smiles
        assert builder_calls[0]["parameters"]["random_seed"] == 0
        assert not any(
            item.get("code") == "SELECTED_TARGET_NOT_READY"
            for item in generated.get("diagnostics", [])
        )
        assert canonical_sha256(original_inventory_target) == canonical_sha256(inventory_target)

        options_context = {
            "atom_count": atom_count,
            "elements": elements,
            "target_id": target_id,
            "boundary_conditions": "NONE",
            "center_coordinates": True,
            "system_type": "finite_cluster",
            "cell": {"a": 20.0, "b": 20.0, "c": 20.0, "alpha": 90.0, "beta": 90.0, "gamma": 90.0},
            "positions": [[float(i), 0.0, 0.0] for i in range(atom_count)],
            "base_parameters": {
                "cutoff_ry": 400,
                "rel_cutoff_ry": 60,
                "scf": {"method": "OT", "eps_scf": 1e-6, "max_scf": 100},
                "max_opt_steps": 200,
                "max_force_hartree_per_bohr": 4.5e-4,
            },
        }
        catalog = build_input_generation_tiers(options_context)
        selected_options = resolve_input_generation_selection(
            catalog, "Balanced", {}, system_context=options_context,
        )
        assert catalog["system"]["target_id"] == target_id
        assert selected_options["system"]["target_id"] == target_id

        # Exercise the actual ProjectPipeline input-generation-options method,
        # including its frozen CalculationPlan SHA and pre-execution stage gates.
        import hashlib
        import json
        from pipeline_contracts.project_pipeline import CalculationPlan

        plan_file = tmp_path / f"{target_id}.calculation-plan.json"
        plan_file.write_text("{}\n", encoding="utf-8")
        plan_file_sha = hashlib.sha256(plan_file.read_bytes()).hexdigest()

        class PlanStub:
            plan_id = "synthetic-frozen-plan"
            sha256 = "d" * 64
            calculations = [{
                "operation": "cp2k.geo_opt",
                "optimization": {
                    "max_opt_steps": 200,
                    "max_force_hartree_per_bohr": 4.5e-4,
                },
            }]
            method = {
                "scf": {"method": "OT", "eps_scf": 1e-6, "max_scf": 100},
                "cell_periodicity": "NONE",
                "center_coordinates": True,
                "cutoff_ry": 400,
                "rel_cutoff_ry": 60,
                "optimization": {
                    "max_opt_steps": 200,
                    "max_force_hartree_per_bohr": 4.5e-4,
                },
            }
            structure = {
                "cell": {
                    "a": 20.0, "b": 20.0, "c": 20.0,
                    "alpha": 90.0, "beta": 90.0, "gamma": 90.0,
                },
            }

            def require_valid(self):
                return None

        monkeypatch.setattr(CalculationPlan, "from_mapping", staticmethod(lambda _raw: PlanStub()))

        xyz_path = tmp_path / f"{target_id}.xyz"
        xyz_rows = [f"{atom_count}", "SYNTHETIC_TEST target structure"]
        xyz_rows.extend(
            f"{symbol} {float(i):.4f} 0.0000 0.0000"
            for i, symbol in enumerate(elements)
        )
        xyz_path.write_text("\n".join(xyz_rows) + "\n", encoding="utf-8")

        class LifecycleStub:
            def stage(self, run_id, stage_name):
                if stage_name == "WORKFLOW_EXECUTION":
                    return {"status": "PENDING", "outputs": {}}
                if stage_name == "CALCULATION_PLAN":
                    return {
                        "status": "COMPLETED",
                        "outputs": {
                            "plan_path": str(plan_file),
                            "plan_file_sha256": plan_file_sha,
                            "plan_id": PlanStub.plan_id,
                            "plan_sha256": PlanStub.sha256,
                        },
                    }
                return {"status": "COMPLETED", "outputs": {}}

        class PipelineStub:
            lifecycle = LifecycleStub()

            def _approved_model_inputs(self, run_id, data_analysis_api, data_analysis_project_root):
                return (
                    {"status": "APPROVED"},
                    {"target_id": target_id},
                    xyz_path,
                    tmp_path,
                )

        command_result = ProjectPipeline.input_generation_tier_options(
            PipelineStub(),
            "synthetic-run-001",
            data_analysis_api=object(),
            data_analysis_project_root=tmp_path,
        )
        assert command_result["system"]["target_id"] == target_id
        assert list(command_result["tiers"]) == ["Fast", "Balanced", "High-Accuracy"]
