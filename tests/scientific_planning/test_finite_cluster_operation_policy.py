from __future__ import annotations
from copy import deepcopy
import pytest
from pipeline_contracts.model_plugins.structure.operation_policy import (
 OperationDescriptorNotFound,list_operation_descriptors,load_operation_descriptor,
 materialize_operation_parameters,operation_descriptor_ref,validate_operation_descriptor_provenance)
from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.structure_generation_adapter import _map_builder_arguments

def source(path,value):
 return {"parameter_path":path,"source_kind":"MANIFEST_EVIDENCE","evidence_ids":["SYNTHETIC_TEST"],
         "value_sha256":canonical_sha256(value)}

def test_descriptor_is_discoverable_schema_valid_and_versioned():
 rows=list_operation_descriptors("build_finite_metal_cluster")
 assert [row["descriptor_version"] for row in rows]==["1.0.0","1.0.1","1.0.2"]
 current=load_operation_descriptor("build_finite_metal_cluster")
 assert current["descriptor_version"]=="1.0.2" and current["schema_version"]=="1.1.0"
 assert current["default_parameters"]["vacuum_padding_per_side_angstrom"]["provenance_class"]=="OPERATION_DEFAULT"
 assert current["operation_name"]=="construct_cluster"
 assert operation_descriptor_ref(current)["descriptor_sha256"]

def test_existing_registry_query_exposes_finite_cluster_capability_contract():
 from pipeline_contracts.model_plugins.structure import structure_operation_descriptors
 descriptors=structure_operation_descriptors("FINITE_CLUSTER")
 matches=[x for x in descriptors if x.get("operation_id")=="build_finite_metal_cluster"]
 assert len(matches)>=1
 descriptor=max(matches,key=lambda x: tuple(int(part) for part in x["descriptor_version"].split(".")))
 assert descriptor["descriptor_version"]=="1.0.2"
 assert descriptor["capability_id"]=="structure.finite_cluster.ase_builder"
 assert descriptor["capability_version"]=="2.0.0"
 assert descriptor["operation_version"]=="2.0.0"
 assert descriptor["model_families"]==["FINITE_CLUSTER"]
 assert [row["input_name"] for row in descriptor["input_contract"]]==["model_recipe","owner_decision_records","project_run_binding"]
 assert descriptor["output_contract"][0]["output_name"]=="candidate_structure"
 assert descriptor["default_parameters"]["vacuum_padding_per_side_angstrom"]["provenance_class"]=="OPERATION_DEFAULT"
 assert "CP2K POISSON/PERIODIC or POISSON_SOLVER settings, including MT" in descriptor["excluded_scopes"]
 assert not any(x.get("operation_id")=="build_finite_metal_cluster" for x in structure_operation_descriptors("SLAB"))


def test_generic_builder_descriptor_matches_registered_extxyz_output_and_handoff_receipt():
 from pipeline_contracts.model_plugins.structure import structure_operation_descriptors

 descriptors=structure_operation_descriptors("FINITE_CLUSTER")
 matches=[item for item in descriptors if item.get("operation_id")=="build_finite_metal_cluster"]
 assert len(matches)==1
 output=matches[0]["output_contract"][0]
 assert output["format_id"].endswith("extxyz")
 assert output["validator_operation_id"] in {
  "validate_finite_metal_cluster_readback", "validate_finite_cluster_build_readback",
 }
 assert {
  "model_recipe_sha256", "constructor_parameters",
  "composition_readback", "output_structure_sha256",
  "independent_validation_receipt",
 }.issubset(set(output["provenance_requirements"]))
 assert "scientific_approval" not in output["provenance_requirements"]
 assert "artifact_registration" not in output["provenance_requirements"]


def test_missing_padding_uses_registered_default_and_distinct_source():
 r=materialize_operation_parameters("build_finite_metal_cluster",
  {"shape":"icosahedron","element":"Cu","lattice_constant_angstrom":3.615},
  {"shape":[source("shape","icosahedron")],"element":[source("element","Cu")],
   "lattice_constant_angstrom":[source("lattice_constant_angstrom",3.615)]})
 assert r["status"]=="READY" and r["parameters"]["vacuum_padding_per_side_angstrom"]==15.0
 row=r["parameter_sources"]["vacuum_padding_per_side_angstrom"][0]
 assert row["source_kind"]=="OPERATION_DEFAULT"
 assert row["operation_descriptor_version"]=="1.0.2"
 assert row["operation_descriptor_sha256"]==r["operation_descriptor_ref"]["descriptor_sha256"]
 assert row["value_sha256"]==canonical_sha256(r["parameters"]["vacuum_padding_per_side_angstrom"])

def test_explicit_manifest_value_overrides_default_without_relabeling():
 r=materialize_operation_parameters("build_finite_metal_cluster",
  {"vacuum_padding_per_side_angstrom":8.0},
  {"vacuum_padding_per_side_angstrom":[source("vacuum_padding_per_side_angstrom",8.0)]})
 assert r["status"]=="READY" and r["parameters"]["vacuum_padding_per_side_angstrom"]==8.0
 assert r["parameter_sources"]["vacuum_padding_per_side_angstrom"][0]["source_kind"]=="MANIFEST_EVIDENCE"

def test_legacy_alias_normalizes_and_preserves_manifest_source():
 r=materialize_operation_parameters("build_finite_metal_cluster",{"vacuum_angstrom":6.0},
  {"vacuum_angstrom":[source("vacuum_angstrom",6.0)]})
 assert r["parameters"]["vacuum_padding_per_side_angstrom"]==6.0
 assert "vacuum_angstrom" not in r["parameters"]
 row=r["parameter_sources"]["vacuum_padding_per_side_angstrom"][0]
 assert row["parameter_path"]=="vacuum_padding_per_side_angstrom" and row["source_kind"]=="MANIFEST_EVIDENCE"

def test_conflicting_old_and_canonical_parameters_are_rejected():
 with pytest.raises(ValueError,match="conflicts"):
  materialize_operation_parameters("build_finite_metal_cluster",
   {"vacuum_angstrom":5.0,"vacuum_padding_per_side_angstrom":8.0},{})

def test_missing_descriptor_is_pending_and_does_not_invent_default(monkeypatch):
 from pipeline_contracts.model_plugins.structure import operation_policy
 def missing(*args,**kwargs): raise OperationDescriptorNotFound("SYNTHETIC_TEST no descriptor")
 monkeypatch.setattr(operation_policy,"load_operation_descriptor",missing)
 r=operation_policy.materialize_operation_parameters("build_finite_metal_cluster",{"shape":"icosahedron"},{})
 assert r["status"]=="PENDING_DESCRIPTOR"
 assert "vacuum_padding_per_side_angstrom" not in r["parameters"]
 assert r["operation_descriptor_ref"] is None

def test_descriptor_change_changes_default_and_pinned_recipe_identity(monkeypatch):
 from pipeline_contracts.model_plugins.structure import operation_policy
 v1=load_operation_descriptor("build_finite_metal_cluster","1.0.2")
 latest=load_operation_descriptor("build_finite_metal_cluster","1.0.2")
 v2=deepcopy(latest); v2["descriptor_version"]="1.0.3"
 v2["default_parameters"]["vacuum_padding_per_side_angstrom"]["value"]=16.0
 def load(op,version=None):
  if version=="1.0.3": return deepcopy(v2)
  if version=="1.0.2": return deepcopy(v1)
  return deepcopy(latest)
 monkeypatch.setattr(operation_policy,"load_operation_descriptor",load)
 a=operation_policy.materialize_operation_parameters("build_finite_metal_cluster",{}, {})
 b=operation_policy.materialize_operation_parameters("build_finite_metal_cluster",{}, {},descriptor_version="1.0.3")
 assert a["parameters"]["vacuum_padding_per_side_angstrom"]==15.0
 assert b["parameters"]["vacuum_padding_per_side_angstrom"]==16.0
 assert a["operation_descriptor_ref"]!=b["operation_descriptor_ref"]

def test_recipe_descriptor_default_hash_is_verified():
 r=materialize_operation_parameters("build_finite_metal_cluster",{}, {})
 recipe={"schema_version":"1.0.0","decision_records":[],"construction_steps":[{
  "step_id":"cluster","operation_id":"build_finite_metal_cluster","parameters":r["parameters"],
  "operation_descriptor_ref":r["operation_descriptor_ref"],
  "parameter_sources":[x for rows in r["parameter_sources"].values() for x in rows]}]}
 validate_operation_descriptor_provenance(recipe)
 changed=deepcopy(recipe)
 changed["construction_steps"][0]["parameters"]["vacuum_padding_per_side_angstrom"]=12.0
 with pytest.raises(ValueError,match="SHA-256"): validate_operation_descriptor_provenance(changed)

def test_approved_decision_is_not_relabelled_as_default():
 r=materialize_operation_parameters("build_finite_metal_cluster",{"vacuum_padding_per_side_angstrom":9.0},
  {"vacuum_padding_per_side_angstrom":[{"parameter_path":"vacuum_padding_per_side_angstrom",
   "source_kind":"APPROVED_DECISION","decision_id":"synthetic-decision","value_sha256":canonical_sha256(9.0)}]})
 assert r["status"]=="READY"
 assert r["parameter_sources"]["vacuum_padding_per_side_angstrom"][0]["source_kind"]=="APPROVED_DECISION"


def test_approved_decision_must_match_parameter_subject_and_selected_value():
 r=materialize_operation_parameters(
  "build_finite_metal_cluster",
  {"vacuum_padding_per_side_angstrom":9.0},
  {"vacuum_padding_per_side_angstrom":[{"parameter_path":"vacuum_padding_per_side_angstrom",
   "source_kind":"APPROVED_DECISION","decision_id":"approved-vacuum","value_sha256":canonical_sha256(9.0)}]})
 recipe={"schema_version":"1.0.0","decision_records":[{
  "decision_id":"approved-vacuum","status":"APPROVED_BY_USER",
  "subject":"model_recipe.construction_steps.parameters.vacuum_padding_per_side_angstrom",
  "selected_value":9.0}],"construction_steps":[{
  "step_id":"cluster","operation_id":"build_finite_metal_cluster",
  "parameters":r["parameters"],"operation_descriptor_ref":r["operation_descriptor_ref"],
  "parameter_sources":[x for rows in r["parameter_sources"].values() for x in rows]}]}
 validate_operation_descriptor_provenance(recipe)
 for field,value in (("subject","model_recipe.construction_steps.parameters.shape"),("selected_value",8.0)):
  changed=deepcopy(recipe)
  changed["decision_records"][0][field]=value
  with pytest.raises(ValueError,match="matching approved DecisionRecord"):
   validate_operation_descriptor_provenance(changed)


@pytest.mark.parametrize("descriptor_version", ["1.0.0", "1.0.1", "1.0.2"])
def test_pinned_descriptor_maps_canonical_recipe_parameter_to_existing_builder_keyword(descriptor_version):
 descriptor = load_operation_descriptor("build_finite_metal_cluster", descriptor_version)
 contract = descriptor["parameter_contract"]["vacuum_padding_per_side_angstrom"]
 assert contract["builder_parameter"] == "vacuum_padding_per_side_angstrom"
 ref = operation_descriptor_ref(descriptor)

 mapped, error = _map_builder_arguments(
  "build_finite_metal_cluster",
  {"shape":"icosahedron","vacuum_padding_per_side_angstrom":15.0},
  ref,
 )
 assert error is None
 assert mapped["vacuum_padding_per_side_angstrom"] == 15.0
 assert "vacuum_angstrom" not in mapped

 _, unpinned_error = _map_builder_arguments(
  "build_finite_metal_cluster",
  {"vacuum_padding_per_side_angstrom":15.0},
 )
 assert unpinned_error and "pinned operation_descriptor_ref" in unpinned_error

 tampered_ref = dict(ref)
 tampered_ref["descriptor_sha256"] = "0" * 64
 _, tampered_error = _map_builder_arguments(
  "build_finite_metal_cluster",
  {"vacuum_padding_per_side_angstrom":15.0},
  tampered_ref,
 )
 assert tampered_error and "does not match" in tampered_error



def test_user_answer_is_accepted_as_distinct_non_evidence_operation_parameter_source():
    descriptor = load_operation_descriptor("build_finite_metal_cluster")
    record_sha = "a" * 64
    value = "icosahedron"
    answer_source = {
        "parameter_path": "shape",
        "source_kind": "USER_ANSWER",
        "value_sha256": canonical_sha256(value),
        "user_answer_record_id": "scr-synthetic-answer",
        "user_answer_record_sha256": record_sha,
        "original_answer": "Use the explicitly requested shape",
        "normalized_value": value,
        "unit": None,
        "responder_trust_level": "UNVERIFIED",
        "confirmation_status": "UNCONFIRMED",
        "responder_id": None,
        "source_refs": [{"kind": "clarification_question", "ref": "question-synthetic"}],
        "dependencies": {
            "parent_manifest_sha256": "1" * 64,
            "parent_planning_input_sha256": "2" * 64,
            "profile_sha256": "3" * 64,
            "target_id": "target-synthetic",
        },
    }
    recipe = {
        "schema_version": "1.0.0",
        "decision_records": [],
        "construction_steps": [{
            "step_id": "synthetic-step",
            "operation_id": "build_finite_metal_cluster",
            "parameters": {"shape": value},
            "operation_descriptor_ref": operation_descriptor_ref(descriptor),
            "parameter_sources": [answer_source],
        }],
    }

    validate_operation_descriptor_provenance(recipe)

    malformed = deepcopy(recipe)
    malformed["construction_steps"][0]["parameter_sources"][0].pop(
        "user_answer_record_sha256"
    )
    with pytest.raises(ValueError, match="USER_ANSWER provenance"):
        validate_operation_descriptor_provenance(malformed)


def test_generic_builder_is_visible_for_semantic_planning_without_composition_but_not_executable():
    from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY

    result = MODEL_PLUGIN_REGISTRY.query_operations("FINITE_CLUSTER")
    generic = [
        row for row in result["selected"]
        if row.get("operation_id") == "build_finite_metal_cluster"
    ]
    assert len(generic) == 1
    assert generic[0]["operation_id"] == "build_finite_metal_cluster"
    assert generic[0]["execution_status"] == "AVAILABLE"


def test_generic_finite_cluster_builder_scope_accepts_unary_composition_and_rejects_alloys():
    from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
    from pipeline_contracts.scientific_planning.structure_builder_runtime import (
        builder_scope_candidates,
        select_structure_builder,
    )

    pytest.importorskip("ase")
    scope = builder_scope_candidates(
        STRUCTURE_PLUGIN_REGISTRY,
        "FINITE_CLUSTER",
        {"Ag": 13},
        "icosahedron",
        platform="linux",
    )
    assert {row["plugin_id"] for row in scope} == {
        "ase_finite_metal_cluster_builder", "ase_parameterized_finite_cluster",
    }

    selected, pin = select_structure_builder(
        STRUCTURE_PLUGIN_REGISTRY,
        model_type="FINITE_CLUSTER",
        composition={"Ag": 13},
        geometry="icosahedron",
        parameters={
            "shape": "icosahedron",
            "element": "Ag",
            "number_of_shells": 2,
            "lattice_constant_angstrom": 4.09,
            "vacuum_padding_per_side_angstrom": 15.0,
            "expected_composition": {"Ag": 13},
        },
        platform="linux",
    )
    assert selected["plugin_id"] == "ase_finite_metal_cluster_builder"
    assert pin["capability_id"] == "structure.finite_cluster.ase_builder"

    # Multi-element alloy is admitted through the generic Builder; alloy site
    # ordering must be explicit at execution, never inferred from composition.
    alloy_candidates = builder_scope_candidates(
        STRUCTURE_PLUGIN_REGISTRY,
        "FINITE_CLUSTER",
        {"Ag": 12, "Au": 1},
        "icosahedron",
        platform="linux",
    )
    assert "ase_parameterized_finite_cluster" in {
        row["plugin_id"] for row in alloy_candidates
    }


def test_generic_unary_extxyz_readback_validator_checks_bytes_composition_and_nonperiodicity(tmp_path: Path):
    pytest.importorskip("ase")
    from ase import Atoms
    from ase.io import write
    from pipeline_contracts.model_plugins.structure.adapters import (
        validate_finite_metal_cluster_readback,
    )

    atoms = Atoms("Ag13", positions=[
        [float(index), 0.25 * (index % 3), 0.5 * (index % 2)]
        for index in range(13)
    ], cell=[30.0, 30.0, 30.0], pbc=False)
    output = tmp_path / "generic-unary-cluster.extxyz"
    write(output, atoms, format="extxyz")
    from hashlib import sha256
    record = {
        "path": str(output),
        "format_id": "extxyz",
        "size_bytes": output.stat().st_size,
        "sha256": sha256(output.read_bytes()).hexdigest(),
    }

    receipt = validate_finite_metal_cluster_readback(record, {"Ag": 13})
    assert receipt["status"] == "PASS"
    assert receipt["composition"] == {"Ag": 13}
    assert receipt["atom_count"] == 13
    assert receipt["pbc"] == [False, False, False]
    assert receipt["scientific_approval"] is False

    assert validate_finite_metal_cluster_readback(record, {"Ag": 12})["status"] == "FAIL"
    assert validate_finite_metal_cluster_readback(record, {"Ag": 12, "Au": 1})["status"] == "FAIL"
    tampered = dict(record)
    tampered["sha256"] = "0" * 64
    assert validate_finite_metal_cluster_readback(tampered, {"Ag": 13})["status"] == "FAIL"
