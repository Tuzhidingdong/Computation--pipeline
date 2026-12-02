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
            "parameter_sources": [],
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
        "source_evidence_refs": [],
        "decision_records": [],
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
    result = plan_model_recipe_from_context(
        _planning_input(),
        target_id="synthetic-target-255",
        structure_plugin_registry=registry,
    )
    recipe = result["model_recipe"]

    observed_registration = {}

    def registrar(artifact, validation_report, run_binding):
        observed_registration.update({
            "artifact_sha256": artifact.sha256,
            "validation": dict(validation_report),
            "run_binding": dict(run_binding),
        })
        return {
            "object_type": "DataAnalysisArtifact",
            "object_id": "ART-SYNTHETIC-255",
            "schema_version": "1.0.0",
            "sha256": artifact.sha256,
            "project_id": run_binding["project_id"],
            "project_run_id": run_binding["project_run_id"],
            "target_id": run_binding["target_id"],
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
    assert observed_registration["run_binding"] == {
        "project_id": "synthetic-project",
        "project_run_id": "synthetic-run-255",
        "target_id": "synthetic-target-255",
    }
    assert result["provenance"]["scientific_boundary"].find("not") >= 0


def test_exact_registry_scope_keeps_cu13_narrow_and_does_not_substitute(tmp_path):
    exact = builder_scope_candidates(
        STRUCTURE_PLUGIN_REGISTRY,
        "FINITE_CLUSTER",
        {"Cu": 13},
        "icosahedron",
        platform="linux",
    )
    assert [row["plugin_id"] for row in exact] == ["cu13_icosahedron_cartesian_seed"]

    assert builder_scope_candidates(
        STRUCTURE_PLUGIN_REGISTRY,
        "FINITE_CLUSTER",
        {"Cu": 12, "Ni": 1},
        "icosahedron",
        platform="linux",
    ) == []
    assert builder_scope_candidates(
        STRUCTURE_PLUGIN_REGISTRY,
        "FINITE_CLUSTER",
        {"Cu": 13},
        "cuboctahedron",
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


def test_registrar_wrong_run_or_target_binding_fails_closed(tmp_path):
    registry = _registry()
    descriptor = registry.descriptors("BUILDER")[0]
    recipe = _valid_recipe(descriptor)

    def wrong_binding_registrar(artifact, validation_report, run_binding):
        return {
            "object_type": "DataAnalysisArtifact",
            "object_id": "ART-WRONG-BINDING",
            "schema_version": "1.0.0",
            "sha256": artifact.sha256,
            "project_id": run_binding["project_id"],
            "project_run_id": "different-run",
            "target_id": "different-target",
        }

    result = execute_model_recipe(
        recipe,
        output_dir=tmp_path / "wrong-binding-output",
        structure_plugin_registry=registry,
        structure_artifact_registrar=wrong_binding_registrar,
    )
    assert result["status"] == FAILED_VALIDATION
    assert result["diagnostics"][0]["code"] == "STRUCTURE_BUILDER_DISPATCH_FAILED"
