from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

pytest.importorskip("ase")
pytest.importorskip("pymatgen")
pytest.importorskip("jsonschema")

from pipeline_contracts.model_plugins.structure import (
    OperationDescriptorNotFound,
    materialize_operation_parameters,
    structure_operation_descriptors,
    validate_operation_descriptor_provenance,
)
from pipeline_contracts.model_plugins.structure import operation_policy
from pipeline_contracts.scientific_planning.finite_cluster_candidates import (
    build_planning_handoff,
    enumerate_ase_cluster_candidates,
    parse_source_formula_claim,
    extract_source_formula_claim,
    validate_finite_cluster_candidate_set,
)
from pipeline_contracts.scientific_planning.model_recipe_dag import build_finite_cluster_steps
from pipeline_contracts.scientific_planning.model_recipe_planner import plan_model_recipe_from_context
from pipeline_contracts.scientific_planning.structure_sources.lattice_reference import (
    LatticeReferenceRequest,
    resolve_lattice_reference,
    validate_lattice_reference_result,
)


def _evidence(evidence_id: str, digest: str) -> dict:
    return {
        "evidence_id": evidence_id,
        "source_type": "document",
        "source_uri": f"synthetic://{evidence_id}",
        "source_sha256": digest * 64,
        "locator": {"kind": "paragraph", "value": f"paragraph={len(evidence_id)}"},
        "scope": "SYNTHETIC_TEST_ONLY",
        "notes": "Synthetic fixture; not a scientific source or approval.",
    }


def _claim(formula: str, evidence_id: str, digest: str) -> dict:
    return parse_source_formula_claim({
        "formula": formula,
        "scope": "cluster",
        "source_field": "components.cluster.formula",
        "evidence_ref": _evidence(evidence_id, digest),
    })


def _project_lattice_reference(record_id: str, digest: str, a: float) -> dict:
    return {
        "source_type": "PROJECT_REGISTRY_REFERENCE",
        "record_id": record_id,
        "element": "Ag",
        "crystal_structure": "fcc",
        "phase": "alpha",
        "lattice_parameters": {
            "a": a, "b": a, "c": a,
            "alpha": 90.0, "beta": 90.0, "gamma": 90.0,
        },
        "length_unit": "angstrom",
        "angle_unit": "degree",
        "source_sha256": digest * 64,
        "source_uri": f"synthetic://lattice/{record_id}",
    }


def test_two_elements_multiple_shapes_stable_readback_and_typed_modelrecipe_handoff(tmp_path):
    au_claim = _claim("Au13", "SYNTHETIC_TEST_AU13", "a")
    ag_claim = _claim("Ag13", "SYNTHETIC_TEST_AG13", "b")
    assert au_claim["status"] == ag_claim["status"] == "PARSED"

    unresolved = enumerate_ase_cluster_candidates(au_claim)
    assert unresolved["status"] == "CANDIDATES_READY_SHAPE_UNRESOLVED"
    au_set = unresolved["candidate_set"]
    assert au_set["composition"] == {"Au": 13}
    assert au_set["shape_resolution"]["selected_candidate_ids"] == []
    assert au_set["scientific_approval"] is False
    families = {item["geometry_family"] for item in au_set["geometry_candidates"]}
    assert len(families) >= 2, f"Expected multiple supported ASE geometry families, observed {families}"

    explicit = enumerate_ase_cluster_candidates(
        ag_claim,
        shape_constraint={
            "value": "icosahedron",
            "evidence_ref": _evidence("SYNTHETIC_TEST_AG13_SHAPE", "c"),
        },
    )
    assert explicit["status"] == "CANDIDATES_READY_SHAPE_CONSTRAINED"
    ag_set = explicit["candidate_set"]
    assert ag_set["composition"] == {"Ag": 13}
    assert {item["constructor_shape"] for item in ag_set["geometry_candidates"]} == {"icosahedron"}
    assert ag_set["shape_resolution"]["selected_candidate_ids"] == []

    serialized = json.dumps(au_set, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    path = tmp_path / "au13-candidate-set.json"
    path.write_text(serialized + "\n", encoding="utf-8")
    readback = json.loads(path.read_text(encoding="utf-8"))
    validate_finite_cluster_candidate_set(readback)
    readback_serialized = json.dumps(readback, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert serialized == readback_serialized
    assert sha256(serialized.encode("utf-8")).hexdigest() == sha256(readback_serialized.encode("utf-8")).hexdigest()

    handoff = build_planning_handoff(ag_claim, ag_set)
    dag_input = handoff["model_recipe_dag_input"]
    assert dag_input["operation_id"] == "build_finite_metal_cluster"
    assert dag_input["candidate_set_ref"]["candidate_set_sha256"] == ag_set["candidate_set_sha256"]
    assert dag_input["selected_candidate_ids"] == []
    assert dag_input["scientific_approval"] is False
    assert handoff["candidate_space_sidecar_ref"]["semantic_role"] == "FINITE_CLUSTER_GEOMETRY_CANDIDATES"

    operation = materialize_operation_parameters(
        "build_finite_metal_cluster", {}, {}, descriptor_version="1.0.0"
    )
    assert operation["status"] == "READY"
    assert operation["operation_descriptor_ref"]["descriptor_version"] == "1.0.0"
    default_rows = operation["parameter_sources"]["vacuum_padding_per_side_angstrom"]
    assert len(default_rows) == 1
    assert default_rows[0]["source_kind"] == "OPERATION_DEFAULT"
    assert default_rows[0]["operation_descriptor_sha256"] == operation["operation_descriptor_ref"]["descriptor_sha256"]

    plan = build_finite_cluster_steps(
        operation_descriptors=structure_operation_descriptors("FINITE_CLUSTER"),
        formula_evidence_id=ag_claim["source_evidence_ref"]["evidence_id"],
        builder_parameters=operation["parameters"],
        builder_parameter_sources=[row for rows in operation["parameter_sources"].values() for row in rows],
        builder_operation_descriptor_ref=operation["operation_descriptor_ref"],
        candidate_set_ref=dag_input["candidate_set_ref"],
        unresolved_reasons=["Synthetic conformance case leaves geometry candidate selection unresolved."],
    )
    assert plan["status"] == "PLANNABLE_WITH_UNRESOLVED_CANDIDATES"
    assert [item["step_id"] for item in plan["construction_steps"]] == [
        "enumerate-finite-cluster-candidates", "build-finite-cluster"
    ]
    assert all(item["execution_status"] == "PLANNABLE_ONLY" for item in plan["construction_steps"])

    artifact_dir = os.environ.get("FINITE_CLUSTER_SKILL_ARTIFACT_DIR")
    if artifact_dir:
        root = Path(artifact_dir)
        root.mkdir(parents=True, exist_ok=True)
        (root / "au13-candidate-set.json").write_text(serialized + "\n", encoding="utf-8")
        report = {
            "result_type": "SYNTHETIC_SKILL_CONFORMANCE",
            "skill_version": "1.0.0",
            "composition_schema": au_set["source_composition"]["schema_version"] if "schema_version" in au_set["source_composition"] else au_set["schema_version"],
            "candidate_set_sha256": au_set["candidate_set_sha256"],
            "elements": ["Au", "Ag"],
            "geometry_families": sorted(families),
            "explicit_shape": "icosahedron",
            "selected_candidate_ids": [],
            "operation_descriptor_ref": operation["operation_descriptor_ref"],
            "scientific_approval": False,
        }
        (root / "conformance-report.json").write_text(
            json.dumps(report, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )


def test_formula_shape_and_alloy_errors_remain_pending_or_rejected():
    missing = parse_source_formula_claim({
        "scope": "cluster",
        "evidence_ref": _evidence("SYNTHETIC_TEST_MISSING_FORMULA", "d"),
    })
    assert missing["status"] == "PENDING"
    assert missing["code"] == "FORMULA_NOT_EXPLICIT"

    ambiguous = extract_source_formula_claim(
        "The source mentions both Ag13 and Au13 as candidate clusters.",
        scope="cluster",
        evidence_ref=_evidence("SYNTHETIC_TEST_AMBIGUOUS_FORMULA", "e"),
    )
    assert ambiguous["status"] == "PENDING"
    assert ambiguous["code"] == "FORMULA_TEXT_AMBIGUOUS"

    unsupported_element = _claim("Xx13", "SYNTHETIC_TEST_BAD_ELEMENT", "f")
    assert unsupported_element["status"] == "INVALID"

    alloy = _claim("Ag12Au", "SYNTHETIC_TEST_ALLOY", "a")
    assert alloy["status"] == "PARSED"
    assert alloy["normalized_composition"] == {"Ag": 12, "Au": 1}
    alloy_result = enumerate_ase_cluster_candidates(alloy)
    assert alloy_result["status"] == "ALLOY_ORDERING_UNRESOLVED"
    assert alloy_result["unresolved_slots"][0]["field_path"] == "alloy_site_ordering"

    valid = _claim("Ag13", "SYNTHETIC_TEST_SHAPE", "b")
    unsupported_shape = enumerate_ase_cluster_candidates(
        valid,
        shape_constraint={
            "value": "unsupported-polyhedron",
            "evidence_ref": _evidence("SYNTHETIC_TEST_UNSUPPORTED_SHAPE", "c"),
        },
    )
    assert unsupported_shape["status"] == "INVALID_SHAPE_CONSTRAINT"


def test_lattice_context_ambiguity_and_offline_absence_are_explicit(tmp_path):
    no_phase = resolve_lattice_reference(
        LatticeReferenceRequest(element="Ag"),
        include_ase_reference_state=True,
    )
    assert no_phase["status"] == "PENDING"
    assert no_phase["selected_reference"] is None
    assert "EXPLICIT_CRYSTAL_STRUCTURE_OR_PHASE_CONTEXT_REQUIRED" in no_phase["pending_reasons"]

    ambiguous = resolve_lattice_reference(
        LatticeReferenceRequest(
            element="Ag", crystal_structure="fcc", phase="alpha", requires_single_lattice=True
        ),
        project_references=[
            _project_lattice_reference("SYNTHETIC_REGISTRY_A", "a", 4.08),
            _project_lattice_reference("SYNTHETIC_REGISTRY_B", "b", 4.10),
        ],
        include_ase_reference_state=False,
    )
    assert ambiguous["status"] == "AMBIGUOUS"
    assert ambiguous["selected_reference"] is None
    assert len(ambiguous["candidates"]) == 2
    validate_lattice_reference_result(ambiguous)

    offline = resolve_lattice_reference(
        LatticeReferenceRequest(element="Ag", crystal_structure="fcc", phase="alpha"),
        cod_cache_dir=tmp_path / "empty-offline-cache",
        include_ase_reference_state=False,
    )
    assert offline["status"] == "PENDING"
    assert offline["provenance"]["network_accessed"] is False
    assert offline["provenance"]["cache_mode"] == "OFFLINE_READ_ONLY"

    tampered = deepcopy(offline)
    tampered["pending_reasons"].append("SYNTHETIC_TAMPER")
    with pytest.raises(ValueError):
        validate_lattice_reference_result(tampered)


def _planner_evidence(evidence_id: str, digest: str) -> dict:
    return {
        "evidence_id": evidence_id,
        "source_type": "document",
        "source_uri": f"synthetic://planner/{evidence_id}",
        "source_sha256": digest * 64,
        "locator": {"kind": "paragraph", "value": "paragraph=17"},
        "scope": "SYNTHETIC_TEST_ONLY",
        "notes": "Competing synthetic claims; not scientific evidence.",
    }


def _planner_claim(field_path: str, value, evidence_id: str) -> dict:
    return {
        "field_path": field_path,
        "value": value,
        "claim_id": "SYNTHETIC_TEST_" + field_path.replace(".", "_") + "_" + evidence_id,
        "claim_status": "CONFIRMED",
        "evidence_ids": [evidence_id],
    }


def test_competing_source_backed_cluster_parameters_require_a_decision():
    evidence_a = _planner_evidence("SYNTHETIC_SHAPE_A", "a")
    evidence_b = _planner_evidence("SYNTHETIC_SHAPE_B", "b")
    planning_input = {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "SYNTHETIC_TEST_PROJECT",
            "project_run_id": "SYNTHETIC_TEST_RUN",
            "manifest_sha256": "1" * 64,
            "frozen_docx_sha256": "2" * 64,
        },
        "scientific_goals": [
            _planner_claim("scientific_goals.scientific_role", "Plan an isolated finite-cluster component.", "SYNTHETIC_SHAPE_A")
        ],
        "systems": [_planner_claim("systems.model_type", "FINITE_CLUSTER", "SYNTHETIC_SHAPE_A")],
        "task_intents": [_planner_claim("task_intents.task_family", "STRUCTURE", "SYNTHETIC_SHAPE_A")],
        "model_requirements": [
            _planner_claim("model_requirements.composition", {"Ag": 13}, "SYNTHETIC_SHAPE_A"),
            _planner_claim("model_requirements.shape", "icosahedron", "SYNTHETIC_SHAPE_A"),
            _planner_claim("model_requirements.shape", "decahedron", "SYNTHETIC_SHAPE_B"),
        ],
        "scientific_constraints": [],
        "method_requirements": [],
        "evidence_refs": [evidence_a, evidence_b],
        "unresolved_or_unmapped": [],
    }
    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes={
            "FINITE_CLUSTER": {
                "status": "SUPPORTED",
                "plugin_id": "synthetic-finite-cluster",
                "provider": "ASE native constructors",
                "entrypoint": "build_finite_metal_cluster",
            }
        },
    )
    assert result["status"] == "DECISION_REQUIRED"
    # Parameter conflicts keep a non-executable DRAFT ModelRecipe shell; no
    # construction step or selected parameter is emitted before the decision.
    recipe = result["model_recipe"]
    assert recipe is not None
    assert recipe["status"] == "DRAFT"
    assert recipe["construction_steps"] == []
    assert recipe["validation_contract"]["execution_status"] == "NOT_EXECUTED"
    proposal = next(
        item for item in result["decision_proposals"]
        if item["field_path"] == "model_recipe.construction_steps.parameters.shape"
    )
    assert proposal["recommended_option_id"] is None
    assert len(proposal["options"]) == 2


def test_missing_descriptor_conflicting_aliases_and_stale_parameter_hashes(monkeypatch):
    def missing_descriptor(*args, **kwargs):
        raise OperationDescriptorNotFound("SYNTHETIC_TEST_DESCRIPTOR_UNAVAILABLE")

    monkeypatch.setattr(operation_policy, "load_operation_descriptor", missing_descriptor)
    pending = operation_policy.materialize_operation_parameters(
        "build_finite_metal_cluster", {}, {}
    )
    assert pending["status"] == "PENDING_DESCRIPTOR"
    assert pending["operation_descriptor_ref"] is None
    assert "vacuum_padding_per_side_angstrom" not in pending["parameters"]

    monkeypatch.undo()
    with pytest.raises(ValueError, match="conflicts"):
        materialize_operation_parameters(
            "build_finite_metal_cluster",
            {"vacuum_angstrom": 5.0, "vacuum_padding_per_side_angstrom": 8.0},
            {},
            descriptor_version="1.0.0",
        )

    operation = materialize_operation_parameters(
        "build_finite_metal_cluster", {}, {}, descriptor_version="1.0.0"
    )
    rows = [row for values in operation["parameter_sources"].values() for row in values]
    recipe = {
        "schema_version": "1.0.0",
        "decision_records": [],
        "construction_steps": [{
            "step_id": "SYNTHETIC_TEST_CLUSTER",
            "operation_id": "build_finite_metal_cluster",
            "parameters": deepcopy(operation["parameters"]),
            "operation_descriptor_ref": deepcopy(operation["operation_descriptor_ref"]),
            "parameter_sources": deepcopy(rows),
        }],
    }
    validate_operation_descriptor_provenance(recipe)
    changed = deepcopy(recipe)
    changed["construction_steps"][0]["parameters"]["vacuum_padding_per_side_angstrom"] += 1.0
    with pytest.raises(ValueError, match="SHA-256"):
        validate_operation_descriptor_provenance(changed)

    valid_candidate = enumerate_ase_cluster_candidates(
        _claim("Ag13", "SYNTHETIC_TEST_HASH_GUARD", "c")
    )["candidate_set"]
    stale_candidate = deepcopy(valid_candidate)
    stale_candidate["formula"] = "Ag14"
    with pytest.raises(ValueError):
        validate_finite_cluster_candidate_set(stale_candidate)
