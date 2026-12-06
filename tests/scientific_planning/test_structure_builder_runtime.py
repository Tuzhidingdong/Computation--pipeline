from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

pytest.importorskip("ase")
pytest.importorskip("jsonschema")

from pipeline_contracts.model_plugins.structure import (
    STRUCTURE_PLUGIN_REGISTRY,
    StructurePluginRegistry,
)
from pipeline_contracts.scientific_planning.contracts import validate_object
from pipeline_contracts.scientific_planning.model_recipe_planner import (
    plan_model_recipe_from_context,
)
from pipeline_contracts.scientific_planning.structure_builder_runtime import (
    _canonical_sha,
    builder_scope_candidates,
    make_builder_capability_ref,
    select_structure_builder,
)
from pipeline_contracts.scientific_planning.structure_generation_adapter import (
    FAILED_VALIDATION,
    STRUCTURES_BUILT,
    execute_model_recipe,
)


ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC_CAPABILITY_DIR = ROOT / "fixtures" / "structure_plugin_capabilities"
SYNTHETIC_DESCRIPTOR = SYNTHETIC_CAPABILITY_DIR / "synthetic_mixed_pair.v1.json"


def _registry() -> StructurePluginRegistry:
    return StructurePluginRegistry(descriptor_dir=SYNTHETIC_CAPABILITY_DIR)


def _evidence() -> dict:
    return {
        "evidence_id": "ev-structure-builder",
        "source_type": "document",
        "source_uri": "synthetic://manifest.docx",
        "source_sha256": "3" * 64,
        "locator": {"kind": "paragraph", "value": "word/document.xml#paragraph=17"},
        "scope": "SYNTHETIC TEST FIXTURE ONLY",
        "notes": "Synthetic source-backed parameter fixture; not a scientific claim.",
    }


def _claim(path: str, value) -> dict:
    return {
        "field_path": path,
        "value": value,
        "claim_id": "claim-" + path.replace(".", "-"),
        "claim_status": "CONFIRMED",
        "evidence_ids": ["ev-structure-builder"],
    }


def _planning_input(*, geometry: str = "synthetic_pair", bond_distance: float = 2.1) -> dict:
    return {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "synthetic-project",
            "project_run_id": "synthetic-run-255",
            "manifest_sha256": "1" * 64,
            "frozen_docx_sha256": "2" * 64,
        },
        "scientific_goals": [
            _claim("scientific_goals.scientific_role", "Create a synthetic two-element structure fixture."),
        ],
        "systems": [
            _claim("systems.model_type", "SYNTHETIC_MIXED_CLUSTER"),
        ],
        "task_intents": [
            _claim("task_intents.task_family", "STRUCTURE"),
        ],
        "model_requirements": [
            _claim("model_requirements.composition", {"Ni": 1, "Co": 1}),
            _claim("model_requirements.geometry_type", geometry),
            _claim("model_requirements.bond_distance_angstrom", bond_distance),
        ],
        "scientific_constraints": [],
        "method_requirements": [],
        "evidence_refs": [_evidence()],
        "unresolved_or_unmapped": [],
    }


def _valid_recipe(descriptor: dict, pin: dict | None = None) -> dict:
    parameters = {
        "geometry_type": "synthetic_pair",
        "bond_distance_angstrom": 2.1,
    }
    # The registered dispatch requires every exact Builder parameter to resolve
    # to a same-Run source fact; the synthetic fixture supplies that provenance.
    evidence_id = "SYNTHETIC_TEST-mixed-pair-parameters"
    evidence_ref = {
        "evidence_id": evidence_id,
        "source_type": "document",
        "source_uri": "synthetic://mixed-pair-parameters",
        "source_sha256": "a" * 64,
        "locator": {"kind": "fixture", "value": "synthetic mixed pair"},
    }
    parameter_sources = [{
        "parameter_path": name,
        "source_kind": "MANIFEST_EVIDENCE",
        "evidence_ids": [evidence_id],
        "value_sha256": hashlib.sha256(
            json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
    } for name, value in parameters.items()]
    reference = pin or make_builder_capability_ref(descriptor)
    recipe = {
        "schema_version": "1.0.0",
        "recipe_id": "synthetic-model-recipe-255",
        "project_id": "synthetic-project",
        "project_run_id": "synthetic-run-255",
        "target_id": "synthetic-target-255",
        "model_type": "SYNTHETIC_MIXED_CLUSTER",
        "plugin_id": descriptor["plugin_id"],
        "plugin_version": descriptor["capability_version"],
        "input_artifact_refs": [],
        "source_artifact_refs": [],
        "target_definition": {
            "scientific_role": "Synthetic registry dispatch regression only.",
            "model_origin": "GENERATED",
        },
        "composition": {"Ni": 1, "Co": 1},
        "topology": None,
        "electronic_state": {
            "charge": None,
            "multiplicity": None,
            "spin_label": None,
            "source_evidence_refs": [],
        },
        "construction_steps": [{
            "step_id": "construct-model-001",
            "operation_id": "invoke_registered_structure_builder",
            "inputs": ["confirmed_high_level_requirements"],
            "parameters": parameters,
            "parameter_sources": deepcopy(parameter_sources),
            "builder_capability_ref": deepcopy(reference),
            "expected_artifacts": ["candidate_structure", "builder_provenance", "readback_validation"],
        }],
        "constraints": [],
        "validation_contract": {
            "execution_status": "NOT_EXECUTED",
            "geometry_status": "NOT_GENERATED",
            "data_classification": "SYNTHETIC",
            "required_capabilities": [{
                "capability_id": descriptor["capability_id"],
                "model_type": "SYNTHETIC_MIXED_CLUSTER",
                "entrypoint": "invoke_registered_structure_builder",
            }],
        },
        "source_evidence_refs": [evidence_ref],
        "decision_records": [{
            "decision_id": "synthetic-owner-construction-mode",
            "subject": "model_recipe.construction_mode",
            "status": "APPROVED_BY_USER",
            "selected_value": "OWNER_APPROVED_BUILDER_GENERATION",
            "project_id": "synthetic-project",
            "project_run_id": "synthetic-run-255",
            "target_id": "synthetic-target-255",
            "owner_identity": "synthetic-owner",
            "owner_authority": "PROJECT_OWNER",
            "requires_user_approval": False,
            "applicable_scope": "synthetic-target-255",
            "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
            "source_evidence_refs": [evidence_ref],
            "candidates": [],
            "excluded_candidates": [],
            "assumptions": [],
            "uncertainties": [],
            "approval_ref": {
                "object_type": "LifecycleOwnerDecisionRecord",
                "object_id": "synthetic-owner-construction-mode",
                "schema_version": "1.0.0",
                "sha256": "c" * 64,
            },
        }],
        "evidence_gaps": [],
        "status": "READY_FOR_REVIEW",
        "provenance": {
            "source_evidence_refs": [],
            "generated_by": {
                "component_id": "tests.structure_builder_runtime",
                "version": "1.0.0",
            },
            "transform_sha256": "0" * 64,
        },
    }
    validate_object(recipe, "ModelRecipe")
    return recipe


def test_planner_selects_and_pins_synthetic_multi_element_builder_from_manifest():
    registry = _registry()
    result = plan_model_recipe_from_context(
        _planning_input(),
        target_id="synthetic-target-255",
        structure_plugin_registry=registry,
    )

    assert result["status"] == "READY", result.get("implementation_gaps")
    recipe = result["model_recipe"]
    validate_object(recipe, "ModelRecipe")
    step = recipe["construction_steps"][0]
    assert recipe["plugin_id"] == "synthetic_mixed_pair_builder"
    assert recipe["plugin_version"] == "1.0.0"
    assert step["operation_id"] == "invoke_registered_structure_builder"
    assert step["parameters"] == {
        "geometry_type": "synthetic_pair",
        "bond_distance_angstrom": 2.1,
    }
    pin = step["builder_capability_ref"]
    assert pin["plugin_id"] == "synthetic_mixed_pair_builder"
    assert pin["capability_id"] == "structure.builder.synthetic_mixed_pair"
    assert len(pin["implementation_sha256"]) == 64
    assert len(pin["parameter_schema_sha256"]) == 64
    assert recipe["project_run_id"] == "synthetic-run-255"
    assert recipe["target_id"] == "synthetic-target-255"


def test_selected_synthetic_builder_is_invoked_and_output_is_independently_read_back(tmp_path):
    registry = _registry()
    owner_decision = {
        "decision_id": "synthetic-owner-construction-mode",
        "subject": "model_recipe.construction_mode",
        "status": "APPROVED_BY_USER",
        "selected_value": "OWNER_APPROVED_BUILDER_GENERATION",
        "project_id": "synthetic-project",
        "project_run_id": "synthetic-run-255",
        "target_id": "synthetic-target-255",
        "owner_identity": "synthetic-owner",
        "owner_authority": "PROJECT_OWNER",
        "requires_user_approval": False,
        "applicable_scope": "synthetic-target-255",
        "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
        "source_evidence_refs": [],
        "candidates": [], "excluded_candidates": [],
        "assumptions": [], "uncertainties": [],
        "approval_ref": {
            "object_type": "LifecycleOwnerDecisionRecord",
            "object_id": "synthetic-owner-construction-mode",
            "schema_version": "1.0.0",
            "sha256": "c" * 64,
        },
    }
    result = plan_model_recipe_from_context(
        _planning_input(),
        target_id="synthetic-target-255",
        approved_decisions=[owner_decision],
        structure_plugin_registry=registry,
    )
    recipe = result["model_recipe"]

    observed_registration = {}

    def registrar(artifact, validation_report, run_binding):
        observed_registration.update({
            "artifact_sha256": artifact["sha256"],
            "validation": dict(validation_report),
            "run_binding": dict(run_binding),
        })
        return {
            "object_type": "DataAnalysisArtifact",
            "object_id": "ART-SYNTHETIC-255",
            "schema_version": "1.0.0",
            "sha256": artifact["sha256"],
        }

    result = execute_model_recipe(
        recipe,
        output_dir=tmp_path / "structure-output",
        structure_plugin_registry=registry,
        structure_artifact_registrar=registrar,
    )

    assert result["status"] == STRUCTURES_BUILT, result.get("diagnostics")
    assert len(result["candidate_structures"]) == 1
    candidate = result["candidate_structures"][0]
    output = Path(candidate["path"])
    assert output.is_file()
    assert hashlib.sha256(output.read_bytes()).hexdigest() == candidate["sha256"]
    assert candidate["composition"] == {"Co": 1, "Ni": 1}
    assert candidate["atom_count"] == 2
    assert candidate["builder_id"] == "synthetic_mixed_pair_builder"
    assert candidate["validation"]["status"] == "PASS"
    assert candidate["validation"]["readback"] == "PASS"
    assert candidate["validation"]["independent_report"]["validator_id"] == "structure_builder_runtime.ase_readback"
    assert candidate["data_analysis_artifact_ref"]["object_id"] == "ART-SYNTHETIC-255"
    assert observed_registration["artifact_sha256"] == candidate["sha256"]
    assert observed_registration["run_binding"]["schema_version"] == "structure_binding/1.0.0"
    assert observed_registration["run_binding"]["binding_status"] == "BOUND_TO_EXACT_RUN_TARGET"
    assert observed_registration["run_binding"]["project_id"] == "synthetic-project"
    assert observed_registration["run_binding"]["project_run_id"] == "synthetic-run-255"
    assert observed_registration["run_binding"]["target_id"] == "synthetic-target-255"
    assert observed_registration["validation"]["schema_version"] == "structure_validation_report/1.0.0"
    assert observed_registration["validation"]["artifact_sha256"] == candidate["sha256"]
    assert observed_registration["validation"]["derived_structure_sha256"] != candidate["sha256"]
    assert result["provenance"]["scientific_boundary"].find("not") >= 0


def test_exact_registry_scope_keeps_cu13_narrow_and_does_not_substitute(tmp_path):
    exact = builder_scope_candidates(
        STRUCTURE_PLUGIN_REGISTRY,
        "FINITE_CLUSTER",
        {"Cu": 13},
        "icosahedron",
        platform="linux",
    )
    # The Cu13-specific capability was deliberately removed. The generic
    # registered Builder covers any valid element/composition and every
    # declared geometry, while unsupported geometry still has no candidate.
    assert [row["plugin_id"] for row in exact] == ["ase_parameterized_finite_cluster"]
    exact_plugin_ids = {row["plugin_id"] for row in exact}
    assert exact_plugin_ids == {
        "ase_finite_metal_cluster_builder",
        "cu13_icosahedron_cartesian_seed",
    }
    generic_builder = next(row for row in exact if row["plugin_id"] == "ase_finite_metal_cluster_builder")
    assert generic_builder["composition_scope_policy"] == "UNARY_RUNTIME_COMPOSITION"
    exact_seed = next(row for row in exact if row["plugin_id"] == "cu13_icosahedron_cartesian_seed")
    assert exact_seed["supported_compositions"] == [{"Cu": 13}]

    assert [row["plugin_id"] for row in builder_scope_candidates(
        STRUCTURE_PLUGIN_REGISTRY,
        "FINITE_CLUSTER",
        {"Cu": 12, "Ni": 1},
        "icosahedron",
        platform="linux",
    )] == ["ase_parameterized_finite_cluster"]
    assert [row["plugin_id"] for row in builder_scope_candidates(
        STRUCTURE_PLUGIN_REGISTRY,
        "FINITE_CLUSTER",
        {"Cu": 13},
        "cuboctahedron",
        platform="linux",
    )] == ["ase_parameterized_finite_cluster"]
    assert builder_scope_candidates(
        STRUCTURE_PLUGIN_REGISTRY,
        "FINITE_CLUSTER",
        {"Cu": 13},
        "unsupported_geometry",
        platform="linux",
    ) == []


def test_incompatible_geometry_returns_a_capability_blocker_not_a_fallback():
    result = plan_model_recipe_from_context(
        _planning_input(geometry="unsupported_geometry"),
        target_id="synthetic-target-255",
        structure_plugin_registry=_registry(),
    )
    assert result["model_recipe"] is None
    codes = {
        item["code"]
        for item in result.get("implementation_gaps", [])
        + result.get("evidence_gaps", [])
    }
    assert "MODEL_BUILDER_SCOPE_UNAVAILABLE" in codes


def test_parameter_schema_failure_is_a_planner_input_gap():
    result = plan_model_recipe_from_context(
        _planning_input(bond_distance=-1.0),
        target_id="synthetic-target-255",
        structure_plugin_registry=_registry(),
    )
    assert result["model_recipe"] is None
    assert any(
        item["code"] == "MODEL_BUILDER_PARAMETERS_INCOMPLETE"
        for item in result.get("evidence_gaps", [])
    )


def test_tampered_implementation_pin_blocks_before_builder_invocation(tmp_path):
    registry = _registry()
    descriptor = registry.descriptors("BUILDER")[0]
    recipe = _valid_recipe(descriptor)
    recipe["construction_steps"][0]["builder_capability_ref"]["implementation_sha256"] = "f" * 64
    output = tmp_path / "must-not-be-created"

    result = execute_model_recipe(
        recipe,
        output_dir=output,
        structure_plugin_registry=registry,
    )
    assert result["status"] == "IMPLEMENTATION_GAP"
    assert result["diagnostics"][0]["code"] == "STRUCTURE_BUILDER_CAPABILITY_REF_INVALID"
    assert not output.exists()


def test_builder_output_sha_lie_fails_closed(tmp_path):
    descriptor = json.loads(SYNTHETIC_DESCRIPTOR.read_text(encoding="utf-8"))
    descriptor["plugin_id"] = "synthetic_corrupting_builder"
    descriptor["capability_id"] = "structure.builder.synthetic_corrupting_pair"
    descriptor["entrypoint"] = (
        "pipeline_contracts.model_plugins.structure.testing.synthetic_mixed_builder:"
        "build_synthetic_corrupting_pair"
    )
    corrupt_dir = tmp_path / "corrupt-plugin-catalogue"
    corrupt_dir.mkdir()
    (corrupt_dir / "corrupting.v1.json").write_text(
        json.dumps(descriptor, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    registry = StructurePluginRegistry(descriptor_dir=corrupt_dir)
    selected = registry.descriptors("BUILDER")[0]
    recipe = _valid_recipe(selected)
    output = tmp_path / "corrupt-output"

    result = execute_model_recipe(
        recipe,
        output_dir=output,
        structure_plugin_registry=registry,
    )
    assert result["status"] == FAILED_VALIDATION
    assert result["diagnostics"][0]["code"] == "STRUCTURE_BUILDER_DISPATCH_FAILED"
    assert not list(output.rglob("candidate-records/*.extxyz"))


def test_registrar_object_ref_with_wrong_source_sha_fails_closed(tmp_path):
    registry = _registry()
    descriptor = registry.descriptors("BUILDER")[0]
    recipe = _valid_recipe(descriptor)

    def wrong_binding_registrar(artifact, validation_report, run_binding):
        return {
            "object_type": "DataAnalysisArtifact",
            "object_id": "ART-WRONG-BINDING",
            "schema_version": "1.0.0",
            "sha256": "0" * 64,
        }

    result = execute_model_recipe(
        recipe,
        output_dir=tmp_path / "wrong-binding-output",
        structure_plugin_registry=registry,
        structure_artifact_registrar=wrong_binding_registrar,
    )
    assert result["status"] == FAILED_VALIDATION
    assert result["diagnostics"][0]["code"] == "STRUCTURE_BUILDER_DISPATCH_FAILED"


def test_real_cu13_plugin_is_invoked_only_through_its_exact_registered_scope(tmp_path):
    from pipeline_contracts.scientific_planning.finite_cluster_candidates import (
        DEFAULT_LIMITS,
        _build_candidate_record,
        _candidate_set_result,
    )
    from pipeline_contracts.scientific_planning.structure_builder_runtime import (
        invoke_registered_structure_builder,
    )

    formula_ref = {
        "evidence_id": "ev-cu13-formula",
        "source_type": "document",
        "source_uri": "synthetic://issue255/cu13-formula",
        "source_sha256": "a" * 64,
        "locator": {"kind": "paragraph", "value": "paragraph=13"},
    }
    shape_ref = {
        "evidence_id": "ev-cu13-shape",
        "source_type": "document",
        "source_uri": "synthetic://issue255/cu13-shape",
        "source_sha256": "b" * 64,
        "locator": {"kind": "paragraph", "value": "paragraph=14"},
    }
    composition_record = {
        "status": "PARSED",
        "scope": "cluster",
        "raw_formula": "Cu13",
        "normalized_formula": "Cu13",
        "normalized_composition": {"Cu": 13},
        "total_atom_count": 13,
        "element": "Cu",
        "ordered_elements": ["Cu"],
        "is_alloy": False,
        "source_evidence_ref": formula_ref,
        "source_sha256": formula_ref["source_sha256"],
        "source_location": formula_ref["locator"],
        "parser": {
            "name": "pymatgen.core.Composition",
            "element_validator": "pymatgen.core.Element",
            "version": "1.0.0",
            "strict": True,
        },
    }
    candidate = _build_candidate_record(
        constructor="ase.cluster.Icosahedron",
        ase_version="3.30.0",
        constructor_shape="icosahedron",
        parameters={"number_of_shells": 2},
        geometry_family="icosahedron",
        formula="Cu13",
        composition={"Cu": 13},
        target_atom_count=13,
        actual_atom_count=13,
        source_sha256=formula_ref["source_sha256"],
        evidence_id=formula_ref["evidence_id"],
        count_probe={
            "lattice_constant_angstrom": 1.0,
            "meaning": "NON_PHYSICAL_UNIT_SCALE_FOR_ATOM_COUNT_ONLY",
            "coordinates_exported": False,
            "lattice_reference_evidence_id": None,
            "lattice_reference_source_sha256": None,
        },
    )
    geometry_candidate_set = _candidate_set_result(
        status="CANDIDATES_READY_SHAPE_CONSTRAINED",
        composition_record=composition_record,
        ase_version="3.30.0",
        shape="icosahedron",
        shape_evidence=shape_ref,
        limits=DEFAULT_LIMITS,
        candidates=[candidate],
        rejected=[],
        constructor_calls=1,
        truncated=False,
        unresolved=[],
    )
    candidate_id = candidate["candidate_id"]

    run_id = "synthetic-run-cu13-255"
    target_id = "synthetic-target-cu13-255"
    run_binding = {
        "project_run_id": run_id,
        "manifest": {
            "manifest_id": "synthetic-manifest-cu13",
            "sha256": "1" * 64,
            "project_run_id": run_id,
        },
        "inventory": {
            "inventory_id": "synthetic-inventory-cu13",
            "sha256": "2" * 64,
            "project_run_id": run_id,
            "selected_target_id": target_id,
        },
        "selection": {
            "selection_id": "synthetic-selection-cu13",
            "sha256": "3" * 64,
            "project_run_id": run_id,
            "selected_target_id": target_id,
            "selected_candidate_id": candidate_id,
        },
    }
    center_ref = {
        "evidence_id": "ev-cu13-center-distance",
        "source_type": "document",
        "source_uri": "synthetic://issue255/cu13-center-distance",
        "source_sha256": "c" * 64,
        "locator": {"kind": "table", "value": "table=3,row=7"},
    }
    edge_ref = {
        "evidence_id": "ev-cu13-shell-distance",
        "source_type": "document",
        "source_uri": "synthetic://issue255/cu13-shell-distance",
        "source_sha256": "d" * 64,
        "locator": {"kind": "table", "value": "table=3,row=8"},
    }
    # The Cu13-specific Cartesian-seed capability was removed. This regression
    # now verifies exact dispatch through the generic registered ASE Builder.
    construction_parameters = {
        "shape": "icosahedron",
        "element": "Cu",
        "composition": {"Cu": 13},
        "lattice_constant_angstrom": 3.615,
        "number_of_shells": 2,
        "vacuum_padding_per_side_angstrom": 10.0,
    }
    recipe = {
        "schema_version": "1.0.0",
        "recipe_id": "synthetic-cu13-model-recipe-255",
        "model_type": "FINITE_CLUSTER",
        "project_id": "synthetic-project-cu13",
        "project_run_id": run_id,
        "target_id": target_id,
        "composition": {"Cu": 13},
        "target_definition": {
            "scientific_role": "Synthetic runtime integration regression only.",
            "model_origin": "GENERATED",
            "geometry_type": "icosahedron",
        },
        "model_family": "FINITE_CLUSTER",
        "geometry_candidate_set": geometry_candidate_set,
        "selected_candidate_id": candidate_id,
        "project_run_binding": run_binding,
        "construction_parameters": construction_parameters,
        "source_evidence_refs": [formula_ref, shape_ref, center_ref, edge_ref],
        "decision_records": [{
            "decision_id": "synthetic-cu13-construction-mode",
            "subject": "model_recipe.construction_mode",
            "status": "APPROVED_BY_USER",
            "selected_value": "OWNER_APPROVED_BUILDER_GENERATION",
            "project_id": "synthetic-project-cu13",
            "project_run_id": run_id,
            "target_id": target_id,
            "owner_identity": "synthetic-owner",
            "owner_authority": "PROJECT_OWNER",
            "requires_user_approval": False,
            "applicable_scope": target_id,
            "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
            "source_evidence_refs": [formula_ref],
            "candidates": [], "excluded_candidates": [],
            "assumptions": [], "uncertainties": [],
            "approval_ref": {
                "object_type": "LifecycleOwnerDecisionRecord",
                "object_id": "synthetic-cu13-construction-mode",
                "schema_version": "1.0.0",
                "sha256": "e" * 64,
            },
        }],
    }
    descriptor = next(
        row for row in STRUCTURE_PLUGIN_REGISTRY.descriptors("BUILDER")
        if row["plugin_id"] == "ase_parameterized_finite_cluster"
    )
    step_parameters = dict(construction_parameters)
    parameter_sources = [{
        "parameter_path": name,
        "source_kind": "MANIFEST_EVIDENCE",
        "evidence_ids": [shape_ref["evidence_id"] if name in {"shape", "geometry_type"} else formula_ref["evidence_id"]],
        "value_sha256": _canonical_sha(value),
    } for name, value in step_parameters.items()]
    pin = make_builder_capability_ref(descriptor)
    outcome = invoke_registered_structure_builder(
        recipe,
        {
            "step_id": "build-cu13-from-registered-structure-plugin",
            "parameters": step_parameters,
            "builder_capability_ref": pin,
            "parameter_sources": parameter_sources,
        },
        output_dir=tmp_path / "registered-cu13",
        registry=STRUCTURE_PLUGIN_REGISTRY,
    )

    artifact = outcome["artifact"]
    assert outcome["descriptor"]["plugin_id"] == "ase_parameterized_finite_cluster"
    assert outcome["descriptor"]["capability_id"] == "structure.builder.parameterized_finite_cluster"
    assert artifact["source_type"] == "PIPELINE_GENERATED"
    assert artifact["format"] == "extxyz"
    assert outcome["validation_report"]["composition"] == {"Cu": 13}
    assert outcome["validation_report"]["atom_count"] == 13
    assert hashlib.sha256(Path(outcome["builder_output_path"]).read_bytes()).hexdigest() == artifact["sha256"]
    assert outcome["binding"]["project_run_id"] == run_id
    assert outcome["binding"]["target_id"] == target_id
    assert outcome["validation_report"]["schema_version"] == "structure_validation_report/1.0.0"
    assert outcome["validation_report"]["builder_provenance"]["plugin_id"] == "ase_parameterized_finite_cluster"
    assert outcome["validation_report"]["status"] == "PASS"
    assert outcome["validation_report"]["project_id"] == "synthetic-project-cu13"
    assert outcome["validation_report"]["project_run_id"] == run_id
    assert outcome["validation_report"]["target_id"] == target_id
    # The generic Builder records its ASE entrypoint and never grants approval;
    # run binding is asserted through the custody report above.
    assert outcome["builder_result"]["provenance"]["builder_api"]
    assert outcome["builder_result"]["provenance"].get("scientific_approval", False) is False


def test_typed_dag_operation_runner_uses_the_same_pinned_registry_dispatch(tmp_path):
    from pipeline_contracts.scientific_planning.model_recipe_dag_dispatch import (
        _registry_operation_runner,
    )

    registry = _registry()
    descriptor = registry.descriptors("BUILDER")[0]
    recipe = _valid_recipe(descriptor)
    handoffs = {}
    operation_runner = _registry_operation_runner(
        registry=None,
        model_recipe=recipe,
        calculator_bindings=None,
        structure_plugin_registry=registry,
        handoffs=handoffs,
    )
    step = {
        "step_id": "typed-dag-synthetic-builder",
        "parameters": {
            "geometry_type": "synthetic_pair",
            "bond_distance_angstrom": 2.1,
        },
        "builder_capability_ref": recipe["construction_steps"][0]["builder_capability_ref"],
        "parameter_sources": deepcopy(
            recipe["construction_steps"][0]["parameter_sources"]
        ),
        "output_bindings": [{
            "output_name": "candidate_structure",
            "data_type": "structure_candidate",
            "format_id": "extxyz",
            "schema_version": "1.0.0",
            "provenance_requirements": [
                "builder_plugin_id",
                "builder_capability_id",
                "builder_capability_version",
                "builder_implementation_sha256",
                "builder_parameter_schema_sha256",
                "builder_structure_sha256",
                "independent_readback_status",
            ],
        }],
    }

    result = operation_runner(
        step,
        resolved_inputs={},
        attempt_root=tmp_path / "dag-attempt",
    )

    assert result["status"] == "SUCCEEDED"
    output = result["outputs"]["candidate_structure"]
    assert Path(output["path"]).is_file()
    assert output["format_id"] == "extxyz"
    assert output["provenance"]["builder_plugin_id"] == "synthetic_mixed_pair_builder"
    assert output["provenance"]["independent_readback_status"] == "PASS"
    assert output["provenance"]["builder_structure_sha256"] == hashlib.sha256(
        Path(output["path"]).read_bytes()
    ).hexdigest()
    assert handoffs["typed-dag-synthetic-builder"]["validation_report"]["status"] == "PASS"


def test_typed_dag_registers_builder_custody_report_not_the_public_validator_report(tmp_path):
    from pipeline_contracts.scientific_planning.model_recipe_dag_dispatch import (
        _public_validator_runner,
        _registry_operation_runner,
    )

    registry = _registry()
    descriptor = registry.descriptors("BUILDER")[0]
    recipe = _valid_recipe(descriptor)
    handoffs = {}
    attempt_root = tmp_path / "typed-dag-registration"
    operation_runner = _registry_operation_runner(
        registry=None,
        model_recipe=recipe,
        calculator_bindings=None,
        structure_plugin_registry=registry,
        handoffs=handoffs,
    )
    step_id = "typed-dag-registrar-contract"
    step = {
        "step_id": step_id,
        "parameters": {
            "geometry_type": "synthetic_pair",
            "bond_distance_angstrom": 2.1,
        },
        "builder_capability_ref": recipe["construction_steps"][0]["builder_capability_ref"],
        "parameter_sources": deepcopy(
            recipe["construction_steps"][0]["parameter_sources"]
        ),
        "output_bindings": [{
            "output_name": "candidate_structure",
            "data_type": "structure_candidate",
            "format_id": "extxyz",
            "schema_version": "1.0.0",
            "provenance_requirements": ["builder_structure_sha256", "independent_readback_status"],
        }],
    }
    operation_runner(step, resolved_inputs={}, attempt_root=attempt_root)
    observed = {}

    def registrar(artifact, validation_report, run_binding):
        observed["artifact"] = dict(artifact)
        observed["validation_report"] = dict(validation_report)
        observed["binding"] = dict(run_binding)
        return {
            "object_type": "DataAnalysisArtifact",
            "object_id": "ART-TYPED-DAG-255",
            "schema_version": "1.0.0",
            "sha256": artifact["sha256"],
        }

    class Validators:
        def validate_candidate_geometry(self, request, *, output_dir):
            return {
                "schema_version": "candidate_geometry_report/1.0.0",
                "status": "PASS",
                "validator_id": "issue115_public_validator",
            }

    validator_runner = _public_validator_runner(
        Validators(),
        model_recipe=recipe,
        structure_artifact_registrar=registrar,
        handoffs=handoffs,
    )
    validator_output = validator_runner(
        {"validator_operation_id": "validate_candidate_geometry"},
        {"path": "candidate.extxyz", "sha256": "c" * 64,
         "provenance": {"step_id": step_id}},
        attempt_root / "validator",
    )

    assert validator_output["status"] == "PASS"
    assert validator_output["data_analysis_artifact_ref"]["object_id"] == "ART-TYPED-DAG-255"
    assert observed["validation_report"]["schema_version"] == "structure_validation_report/1.0.0"
    assert observed["validation_report"]["validator_id"] == "structure_builder_runtime.ase_readback"
    assert observed["binding"]["schema_version"] == "structure_binding/1.0.0"
    assert observed["artifact"]["source_type"] == "PIPELINE_GENERATED"
