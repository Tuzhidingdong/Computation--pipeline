from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

pytest.importorskip("rdkit")
pytest.importorskip("ase")
pytest.importorskip("jsonschema")

from pipeline_contracts.scientific_planning.contracts import validate_object
from pipeline_contracts.scientific_planning.molecule_conformer_execution import (
    CAPABILITY_ID,
    OPERATION_ID,
    execute_molecule_conformer_step,
)
from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY


def _sha(value):
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")).hexdigest()


def _lp(path):
    """Windows MAX_PATH-safe spelling for reading pytest's deep temp receipts."""
    text = str(path)
    if os.name == "nt" and len(os.path.abspath(text)) >= 240:
        return "\\\\?\\" + os.path.abspath(text)
    return text


def _recipe(smiles="CCO", constraint=None, parameter_sources=None, target_id="synthetic-target-298"):
    from rdkit import Chem
    explicit = Chem.AddHs(Chem.MolFromSmiles(smiles))
    symbols = [atom.GetSymbol() for atom in explicit.GetAtoms()]
    composition = {symbol: symbols.count(symbol) for symbol in sorted(set(symbols))}
    evidence = {
        "evidence_id": "ev-molecule-identity",
        "source_type": "user_statement",
        "source_uri": "synthetic://confirmed-molecule",
        "source_sha256": "a" * 64,
        "locator": {"kind": "field", "value": "confirmed_smiles"},
        "scope": "synthetic acceptance fixture only",
    }
    decision = {
        "decision_id": "decision-molecule-identity",
        "subject": "model_recipe.construction_steps.parameters.smiles",
        "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
        "status": "APPROVED_BY_USER",
        "selected_value": smiles,
        "source_evidence_refs": [],
        "approval_ref": {
            "object_type": "LifecycleOwnerDecisionRecord",
            "object_id": "owner-decision-molecule-identity",
            "schema_version": "1.0.0",
            "sha256": "c" * 64,
        },
        "applicable_scope": "synthetic-test",
        "project_id": "synthetic-project",
        "project_run_id": "synthetic-run-298",
        "target_id": "synthetic-target-298",
        "owner_identity": "synthetic-owner",
        "owner_authority": "PROJECT_OWNER",
        "candidates": [],
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [],
        "requires_user_approval": True,
    }
    step = {
        "step_id": "build-conformer-001",
        "operation_id": OPERATION_ID,
        "inputs": ["confirmed_molecular_identity"],
        "parameters": {"smiles": smiles},
        "parameter_sources": parameter_sources if parameter_sources is not None else [{
            "parameter_path": "smiles",
            "source_kind": "APPROVED_DECISION",
            "decision_id": decision["decision_id"],
            "value_sha256": _sha(smiles),
        }],
        "expected_artifacts": ["candidate_structure"],
    }
    recipe = {
        "schema_version": "1.0.0",
        "recipe_id": "recipe-molecule-298",
        "project_id": "synthetic-project",
        "project_run_id": "synthetic-run-298",
        **({"target_id": target_id} if isinstance(target_id, str) and target_id else {}),
        "model_type": "MOLECULE",
        "plugin_id": "rdkit_conformer",
        "plugin_version": "1.0.0",
        "input_artifact_refs": [],
        "source_artifact_refs": [],
        "target_definition": {
            "scientific_role": "Create an idealized molecular starting conformer for review.",
            "model_origin": "GENERATED",
        },
        "composition": composition,
        "topology": None,
        "electronic_state": {
            "charge": Chem.GetFormalCharge(Chem.MolFromSmiles(smiles)),
            "multiplicity": None,
            "spin_label": None,
            "source_evidence_refs": [],
        },
        "construction_steps": [step],
        "constraints": [constraint] if constraint else [],
        "validation_contract": {"execution_status": "NOT_EXECUTED"},
        "source_evidence_refs": [evidence],
        "decision_records": [decision],
        "evidence_gaps": [],
        "status": "READY_FOR_REVIEW",
        "provenance": {
            "source_evidence_refs": [evidence],
            "generated_by": {"component_id": "tests.molecule_conformer_execution", "version": "1.0.0"},
            "transform_sha256": "b" * 64,
        },
    }
    validate_object(recipe, "ModelRecipe")
    return recipe


class CountingRegistry:
    def __init__(self):
        self.invocations = 0

    def operation_descriptors(self, model_type):
        return MODEL_PLUGIN_REGISTRY.operation_descriptors(model_type)

    def invoke(self, operation, arguments, output_dir=None):
        assert operation == OPERATION_ID
        self.invocations += 1
        return MODEL_PLUGIN_REGISTRY.invoke(operation, arguments, output_dir=output_dir)


def _registrar(artifact, report, binding):
    return {
        "object_type": "DataAnalysisArtifact",
        "object_id": "ART-SYNTHETIC-MOLECULE-298",
        "schema_version": "1.0.0",
        "sha256": artifact["sha256"],
    }


def _execute(tmp_path, recipe, registry, **kwargs):
    return execute_molecule_conformer_step(
        project_id="synthetic-project",
        project_run_id="synthetic-run-298",
        target_id="synthetic-target-298",
        model_recipe=recipe,
        run_root=tmp_path,
        capability_registry=registry,
        operation_registry=registry,
        artifact_registrar=_registrar,
        **kwargs,
    )


def test_registered_molecule_builder_and_existing_artifact_boundary(tmp_path):
    registry = CountingRegistry()
    result = _execute(tmp_path, _recipe(), registry)
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
    assert result["artifact_registration"] == "REGISTERED"
    assert result["data_analysis_artifact_ref"]["object_type"] == "DataAnalysisArtifact"
    assert result["data_analysis_artifact_ref"]["sha256"] == result["structure_sha256"]
    assert result["scientific_state"] == "IDEALIZED_UNRELAXED_NOT_APPROVED"
    assert result["scientific_validity_status"] == "NOT_ASSESSED"
    assert result["owner_approval_status"] == "NOT_REQUESTED"
    assert result["independent_validation"]["non_periodic"] is True
    assert registry.invocations == 1



def test_stale_registered_capability_reference_blocks_before_builder(tmp_path):
    registry = CountingRegistry()
    recipe = _recipe()
    recipe["construction_steps"][0]["capability_ref"] = {
        "capability_id": CAPABILITY_ID,
        "capability_version": "0.9.0",
        "operation_id": OPERATION_ID,
        "operation_version": "1.0.0",
        "provider_id": "rdkit_etkdg_v3_ase_extxyz",
    }
    validate_object(recipe, "ModelRecipe")

    result = _execute(tmp_path, recipe, registry)

    assert result["status"] == "BLOCKED_CAPABILITY"
    assert registry.invocations == 0


def test_stale_builder_implementation_reference_blocks_before_builder(tmp_path):
    registry = CountingRegistry()
    recipe = _recipe()
    recipe["construction_steps"][0]["builder_capability_ref"] = {
        "schema_version": "structure_builder_capability_ref/1.0.0",
        "plugin_id": "rdkit_conformer",
        "capability_id": CAPABILITY_ID,
        "capability_version": "1.0.0",
        "implementation_version": "1.0.0",
        "implementation_sha256": "0" * 64,
        "parameter_schema_sha256": "0" * 64,
    }
    validate_object(recipe, "ModelRecipe")

    result = _execute(tmp_path, recipe, registry)

    assert result["status"] == "BLOCKED_CAPABILITY"
    assert registry.invocations == 0


def test_same_run_resume_reuses_only_exact_bytes_and_does_not_rebuild(tmp_path):
    registry = CountingRegistry()
    recipe = _recipe()
    first = _execute(tmp_path, recipe, registry)
    second = _execute(tmp_path, recipe, registry)
    assert first["status"] == second["status"] == "STRUCTURE_BUILT_FOR_REVIEW"
    assert first["structure_sha256"] == second["structure_sha256"]
    assert second["builder_invocations"] == 0
    assert registry.invocations == 1


def test_tampered_resume_is_rejected_without_second_builder_invocation(tmp_path):
    registry = CountingRegistry()
    first = _execute(tmp_path, _recipe(), registry)
    Path(_lp(first["structure_path"])).write_bytes(b"tampered")
    second = _execute(tmp_path, _recipe(), registry)
    assert second["status"] == "FAILED_VALIDATION"
    assert second["diagnostics"][0]["code"] == "MOLECULE_RESUME_READBACK_FAILED"
    assert registry.invocations == 1


def test_changed_recipe_uses_a_separate_attempt_without_overwriting(tmp_path):
    registry = CountingRegistry()
    first = _execute(tmp_path, _recipe(), registry)
    changed = _recipe()
    changed["recipe_id"] = "recipe-molecule-298-revised"
    validate_object(changed, "ModelRecipe")
    second = _execute(tmp_path, changed, registry)
    assert first["attempt_path"] != second["attempt_path"]
    assert registry.invocations == 2


def test_missing_identity_confirmation_returns_question_before_builder(tmp_path):
    registry = CountingRegistry()
    recipe = _recipe()
    recipe["construction_steps"][0]["parameter_sources"] = []
    validate_object(recipe, "ModelRecipe")
    result = _execute(tmp_path, recipe, registry)
    assert result["status"] == "NEEDS_USER_DECISION"
    assert result["diagnostics"][0]["code"] == "MOLECULAR_IDENTITY_CONFIRMATION_REQUIRED"
    assert registry.invocations == 0


@pytest.mark.parametrize("source_kind,source_type", [
    ("MANIFEST_EVIDENCE", "document"),
    ("PROJECT_PROFILE", "project_profile"),
    ("ARTIFACT_METADATA", "artifact"),
])
def test_all_planner_source_kinds_require_independent_resolver_readback(tmp_path, source_kind, source_type):
    registry = CountingRegistry()
    recipe = _recipe()
    row = recipe["construction_steps"][0]["parameter_sources"][0]
    row["source_kind"] = source_kind
    row["evidence_ids"] = ["ev-molecule-identity"]
    row.pop("decision_id")
    recipe["source_evidence_refs"][0]["source_type"] = source_type

    def resolver(ref):
        return {
            "status": "VERIFIED",
            "evidence_id": ref["evidence_id"],
            "source_sha256": ref["source_sha256"],
            "source_readback_sha256": ref["source_sha256"],
            "locator": ref["locator"],
            "identity_type": "SMILES",
            "identity_status": "UNAMBIGUOUS",
            "identity_value": "CCO",
        }

    result = _execute(tmp_path, recipe, registry, evidence_resolver=resolver)
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
    assert result["builder_invocations"] == 1
    assert registry.invocations == 1


def test_unverified_source_identity_does_not_invoke_builder(tmp_path):
    registry = CountingRegistry()
    recipe = _recipe()
    row = recipe["construction_steps"][0]["parameter_sources"][0]
    row["source_kind"] = "MANIFEST_EVIDENCE"
    row["evidence_ids"] = ["ev-molecule-identity"]
    row.pop("decision_id")

    def resolver(ref):
        return {
            "status": "VERIFIED",
            "evidence_id": ref["evidence_id"],
            "source_sha256": ref["source_sha256"],
            "source_readback_sha256": "0" * 64,
            "locator": ref["locator"],
            "identity_type": "SMILES",
            "identity_status": "UNAMBIGUOUS",
            "identity_value": "CCO",
        }

    result = _execute(tmp_path, recipe, registry, evidence_resolver=resolver)
    assert result["status"] == "NEEDS_USER_DECISION"
    assert registry.invocations == 0



def test_missing_identity_provenance_returns_resumable_question_not_generic_blocker(tmp_path):
    registry = CountingRegistry()
    recipe = _recipe()
    # The shared ModelRecipe schema has no UNRESOLVED source_kind. Planner
    # uncertainty is represented by the absence of a trusted parameter source.
    recipe["construction_steps"][0]["parameter_sources"] = []
    validate_object(recipe, "ModelRecipe")

    result = _execute(tmp_path, recipe, registry)

    assert result["status"] == "NEEDS_USER_DECISION"
    assert result["diagnostics"][0]["code"] == "MOLECULAR_IDENTITY_CONFIRMATION_REQUIRED"
    assert result["clarification"]["question_id"] == "confirm-molecular-connectivity"
    assert registry.invocations == 0

def test_wrong_composition_blocks_generation(tmp_path):
    registry = CountingRegistry()
    recipe = _recipe()
    recipe["composition"] = {"C": 2, "H": 6, "O": 2}
    validate_object(recipe, "ModelRecipe")
    result = _execute(tmp_path, recipe, registry)
    assert result["status"] == "FAILED_VALIDATION"
    assert registry.invocations == 0


def test_unverifiable_constraint_blocks_before_builder(tmp_path):
    registry = CountingRegistry()
    result = _execute(tmp_path, _recipe("CCO", "must remain planar"), registry)
    assert result["status"] == "BLOCKED_PROVENANCE"
    assert registry.invocations == 0




def test_explicit_unverifiable_topology_blocks_before_builder(tmp_path):
    registry = CountingRegistry()
    recipe = _recipe()
    recipe["topology"] = {"bonds": [{"atom_a": 1, "atom_b": 2, "order": 1}]}
    validate_object(recipe, "ModelRecipe")

    result = _execute(tmp_path, recipe, registry)

    assert result["status"] == "BLOCKED_PROVENANCE"
    assert result["diagnostics"][0]["code"] == "MOLECULE_CONSTRAINT_VALIDATOR_REQUIRED"
    assert registry.invocations == 0


def test_explicit_spin_state_requires_an_independent_validator(tmp_path):
    registry = CountingRegistry()
    recipe = _recipe()
    recipe["electronic_state"]["multiplicity"] = 2
    validate_object(recipe, "ModelRecipe")

    result = _execute(tmp_path, recipe, registry)

    assert result["status"] == "BLOCKED_PROVENANCE"
    assert result["diagnostics"][0]["code"] == "MOLECULE_CONSTRAINT_VALIDATOR_REQUIRED"
    assert registry.invocations == 0


def test_write_synthetic_end_to_end_execution_transcript_for_ci(tmp_path):
    import os
    registry = CountingRegistry()
    result = _execute(tmp_path, _recipe(), registry)
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result

    receipt_path = Path(_lp(result["generation_receipt_path"]))
    generation_receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    transcript = {
        "schema_version": "issue298_synthetic_execution_transcript/1.0.0",
        "test_scope": "SYNTHETIC_ACCEPTANCE_ONLY",
        "artifact_registration_scope": "SYNTHETIC_REGISTRAR_CONTRACT_ONLY",
        "live_data_analysis_registration": "NOT_RUN_PRIVATE_API_NOT_AVAILABLE_IN_HOSTED_CI",
        "builder_invocation_count": registry.invocations,
        "service_builder_invocation_count": result["builder_invocations"],
        "execution_status": result["status"],
        "artifact_registration_result": result["artifact_registration"],
        "synthetic_object_ref": result["data_analysis_artifact_ref"],
        "structure_sha256": result["structure_sha256"],
        "independent_readback": result["independent_validation"],
        "generation_receipt": generation_receipt,
    }
    output_dir = Path(os.environ.get("ISSUE298_DIAGNOSTICS_DIR", "artifacts"))
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "issue298-execution-transcript.json").write_text(
        json.dumps(transcript, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    assert transcript["builder_invocation_count"] == 1
    assert transcript["independent_readback"]["status"] == "PASS"
    assert transcript["live_data_analysis_registration"] == "NOT_RUN_PRIVATE_API_NOT_AVAILABLE_IN_HOSTED_CI"


def test_seed_is_derived_and_optimization_remains_off_by_default(tmp_path):
    registry = CountingRegistry()
    result = _execute(tmp_path, _recipe(), registry)
    receipt = json.loads(Path(_lp(result["generation_receipt_path"])).read_text(encoding="utf-8"))
    assert receipt["seed_derivation"]["algorithm"] == "SHA256_RUN_TARGET_RECIPE_MOLECULAR_GRAPH_V1"
    assert receipt["seed_derivation"]["random_seed"] > 0
    assert receipt["builder_parameters"]["optimize"] is False
    assert receipt["independent_validation"]["pbc"] == [False, False, False]
    assert receipt["independent_validation"]["connectivity_reconstructed_from_coordinates"] is False
    assert receipt["capability"]["capability_id"] == CAPABILITY_ID
    assert receipt["capability"]["operation_id"] == OPERATION_ID


def test_missing_official_registrar_keeps_verified_structure_but_says_not_registered(tmp_path):
    registry = CountingRegistry()
    result = execute_molecule_conformer_step(
        project_id="synthetic-project", project_run_id="synthetic-run-298",
        target_id="synthetic-target-298", model_recipe=_recipe(), run_root=tmp_path,
        capability_registry=registry, operation_registry=registry, artifact_registrar=None,
    )
    assert result["status"] == "ARTIFACT_REGISTRATION_BLOCKED"
    assert Path(_lp(result["structure_path"])).is_file()
    assert registry.invocations == 1


def _user_answer_sources(smiles, target_id="synthetic-target-298", **overrides):
    row = {
        "parameter_path": "smiles",
        "source_kind": "USER_ANSWER",
        "value_sha256": _sha(smiles),
        "user_answer_record_id": "scr-3864dcf031364e53a6dbe4a22a888c5a",
        "user_answer_record_sha256": "12d09ff37fbe292af10dd1b334614f8e9aedec362e2b421556d3fc2b23703c4d",
        "original_answer": smiles,
        "normalized_value": smiles,
        "unit": None,
        "responder_trust_level": "UNVERIFIED",
        "confirmation_status": "UNCONFIRMED",
        "responder_id": None,
        "source_refs": [],
        "dependencies": {
            "parent_manifest_sha256": "1" * 64,
            "parent_planning_input_sha256": "2" * 64,
            "profile_sha256": "3" * 64,
            "target_id": target_id,
        },
    }
    row.update(overrides)
    return [row]


def test_user_answer_smiles_builds_but_is_never_evidence_or_approval(tmp_path):
    registry = CountingRegistry()
    recipe = _recipe(smiles="[H][H]", parameter_sources=_user_answer_sources("[H][H]"))
    result = _execute(tmp_path, recipe, registry)

    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
    assert result["scientific_state"] == "IDEALIZED_UNRELAXED_NOT_APPROVED"
    assert result["owner_approval_status"] == "NOT_REQUESTED"
    assert result["independent_validation"]["atom_count"] == 2
    receipt = json.loads(Path(_lp(result["generation_receipt_path"])).read_text(encoding="utf-8"))
    provenance = receipt["user_answer_provenance"]
    assert len(provenance) == 1
    assert provenance[0]["source_kind"] == "USER_ANSWER"
    assert provenance[0]["trust_level"] == "UNVERIFIED"
    assert provenance[0]["confirmation_status"] == "UNCONFIRMED"
    assert provenance[0]["is_evidence"] is False
    assert provenance[0]["is_owner_approval"] is False
    assert receipt["resolved_identity_evidence"] == []
    assert recipe["evidence_gaps"] == []


def test_user_answer_with_a_foreign_responder_is_blocked(tmp_path):
    registry = CountingRegistry()
    recipe = _recipe(
        smiles="[H][H]",
        parameter_sources=_user_answer_sources("[H][H]", responder_id="someone"),
    )
    result = _execute(tmp_path, recipe, registry)

    assert result["status"] == "BLOCKED_PROVENANCE"
    assert result["diagnostics"][0]["code"] == "IDENTITY_USER_ANSWER_PROVENANCE_INVALID"
    assert registry.invocations == 0


def test_user_answer_with_source_refs_is_not_evidence(tmp_path):
    registry = CountingRegistry()
    recipe = _recipe(
        smiles="[H][H]",
        parameter_sources=_user_answer_sources("[H][H]", source_refs=[{"source_id": "literature"}]),
    )
    result = _execute(tmp_path, recipe, registry)

    assert result["status"] == "BLOCKED_PROVENANCE"
    assert result["diagnostics"][0]["code"] == "IDENTITY_USER_ANSWER_PROVENANCE_INVALID"
    assert registry.invocations == 0


def test_user_answer_mismatched_normalized_value_is_blocked(tmp_path):
    registry = CountingRegistry()
    recipe = _recipe(
        smiles="[H][H]",
        parameter_sources=_user_answer_sources("[H][H]", normalized_value="O"),
    )
    result = _execute(tmp_path, recipe, registry)

    assert result["status"] == "BLOCKED_PROVENANCE"
    assert result["diagnostics"][0]["code"] == "IDENTITY_USER_ANSWER_PROVENANCE_INVALID"
    assert registry.invocations == 0


def test_user_answer_out_of_run_target_scope_is_blocked(tmp_path):
    registry = CountingRegistry()
    recipe = _recipe(
        smiles="[H][H]",
        parameter_sources=_user_answer_sources("[H][H]", target_id="another-target"),
    )
    result = _execute(tmp_path, recipe, registry)

    assert result["status"] == "BLOCKED_PROVENANCE"
    assert result["diagnostics"][0]["code"] == "IDENTITY_USER_ANSWER_PROVENANCE_INVALID"
    assert registry.invocations == 0


def test_run_level_execution_only_when_the_recipe_declares_no_target(tmp_path):
    from pipeline_contracts.scientific_planning.molecule_conformer_execution import (
        RUN_LEVEL_TARGET_ID,
    )
    registry = CountingRegistry()
    recipe = _recipe(smiles="[H][H]", parameter_sources=_user_answer_sources("[H][H]", target_id=None), target_id=None)
    result = execute_molecule_conformer_step(
        project_id="synthetic-project", project_run_id="synthetic-run-298",
        target_id=None, model_recipe=recipe, run_root=tmp_path,
        capability_registry=registry, operation_registry=registry,
        artifact_registrar=_registrar,
    )
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
    assert result["target_id"] == RUN_LEVEL_TARGET_ID
    assert result["independent_validation"]["composition"] == {"H": 2}
    assert result["scientific_state"] == "IDEALIZED_UNRELAXED_NOT_APPROVED"

    targeted = _recipe(smiles="[H][H]", parameter_sources=_user_answer_sources("[H][H]"))
    blocked = execute_molecule_conformer_step(
        project_id="synthetic-project", project_run_id="synthetic-run-298",
        target_id=None, model_recipe=targeted, run_root=tmp_path,
        capability_registry=registry, operation_registry=registry,
        artifact_registrar=_registrar,
    )
    assert blocked["status"] == "BLOCKED_RECIPE"
    assert blocked["diagnostics"][0]["code"] == "MODEL_RECIPE_SCOPE_MISMATCH"
