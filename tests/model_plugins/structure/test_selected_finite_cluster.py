"""Synthetic integration tests for selected finite-cluster Builder + independent Validator."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import math
from pathlib import Path

import pytest
from ase.io import read, write

from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.candidate_resolver import resolve_candidate_ids
from pipeline_contracts.scientific_planning.finite_cluster_candidates import (
    enumerate_ase_cluster_candidates,
    parse_source_formula_claim,
)
from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY
from pipeline_contracts.model_plugins.structure.selected_finite_cluster import (
    PARAMETER_CANDIDATE_SCHEMA_VERSION,
    VALIDATOR_OPERATION_ID,
)


def _ref(name: str, token: str) -> dict:
    return {
        "evidence_id": f"SYNTHETIC_TEST-{name}",
        "source_type": "document",
        "source_uri": f"synthetic://issue199/{name}",
        "source_sha256": token * 64,
        "locator": {"kind": "paragraph", "value": f"SYNTHETIC_TEST:{name}"},
    }


def _candidate_set(element: str, shape: str, count: int = 13) -> dict:
    formula_ref = _ref(f"{element}-formula", "a" if element == "Cu" else "d")
    shape_ref = _ref(f"{element}-{shape}-shape", "b" if element == "Cu" else "e")
    composition = parse_source_formula_claim({
        "formula": f"{element}{count}",
        "scope": "cluster",
        "source_field": "cluster_formula",
        "evidence_ref": formula_ref,
    })
    assert composition["status"] == "PARSED", composition
    result = enumerate_ase_cluster_candidates(
        composition,
        shape_constraint={"value": shape, "evidence_ref": shape_ref},
    )
    assert result["candidate_set"] is not None, result
    return result["candidate_set"]


def _resolution(candidate_set: dict) -> dict:
    candidate_rows = []
    candidate_refs = candidate_set["source_evidence_refs"]
    candidate_ids = []
    for candidate in candidate_set["geometry_candidates"]:
        content = {
            key: deepcopy(value)
            for key, value in candidate.items()
            if key not in {"candidate_id", "candidate_sha256", "fingerprint"}
        }
        candidate_rows.append({
            "candidate_id": candidate["candidate_id"],
            "content": content,
            "content_sha256": canonical_sha256(content),
        })
        candidate_ids.append(candidate["candidate_id"])
    assert candidate_ids

    selected_id = candidate_ids[0]
    decision_id = f"SYNTHETIC_TEST-approved-{candidate_set['candidate_set_id'][-8:]}"
    decision = {
        "decision_id": decision_id,
        "subject": "finite_cluster_candidate_selection",
        "selection_mode": "A_EVIDENCE_OR_APPROVED_FACT",
        "status": "APPROVED_BY_USER",
        "selected_value": selected_id,
        "project_id": "SYNTHETIC_TEST_PROJECT",
        "project_run_id": "SYNTHETIC_TEST_RUN",
        "target_id": "SYNTHETIC_TEST_TARGET",
        "owner_identity": "SYNTHETIC_TEST_OWNER",
        "owner_authority": "PROJECT_OWNER",
        "source_evidence_refs": deepcopy(candidate_refs),
        "policy_ref": None,
        "applicable_scope": f"CandidateSet {candidate_set['candidate_set_id']}",
        "candidates": [{
            "candidate_id": item,
            "value": item,
            "evidence_refs": deepcopy(candidate_refs),
            "compatibility_status": "ESTABLISHED" if item == selected_id else "NOT_ASSESSED",
        } for item in candidate_ids],
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [],
        "requires_user_approval": False,
        "approval_ref": {
            "object_type": "LifecycleOwnerDecisionRecord",
            "object_id": decision_id,
            "schema_version": "1.0.0",
            "sha256": hashlib.sha256(decision_id.encode("utf-8")).hexdigest(),
        },
        "missing_information": [],
        "minimum_questions": [],
    }
    policy = {
        "policy_id": "finite-cluster-selected-candidate-test-policy",
        "policy_version": "1.0.0",
        "allowed_operations": ["rank_candidate_ids"],
        "model_ranking_enabled": False,
        "max_candidates": 16,
        "max_unresolved_slots": 8,
        "timeout_seconds": 5,
        "deterministic_selection": {
            "decision_id": decision_id,
            "decision_subject": "finite_cluster_candidate_selection",
            "candidate_id": selected_id,
            "applicable_scope": f"CandidateSet {candidate_set['candidate_set_id']}",
        },
    }
    result = resolve_candidate_ids(
        component_plan_id="SYNTHETIC_TEST-component-plan",
        component_plan_sha256="1" * 64,
        candidate_set_id=candidate_set["candidate_set_id"],
        candidate_set_sha256=candidate_set["candidate_set_sha256"],
        candidate_records=candidate_rows,
        evidence_refs=deepcopy(candidate_refs),
        approved_decision_records=[decision],
        unresolved_scientific_slots=[],
        resolver_policy=policy,
    )
    assert result["selected_candidate_ids"] == [selected_id]
    return result, decision


def _request(element: str, shape: str, count: int = 13) -> dict:
    candidate_set = _candidate_set(element, shape, count=count)
    selection, owner_decision = _resolution(candidate_set)
    selected_id = selection["selected_candidate_ids"][0]
    candidate = next(row for row in candidate_set["geometry_candidates"] if row["candidate_id"] == selected_id)
    scale_ref = _ref(f"{element}-{shape}-scale", "c" if element == "Cu" else "9")
    scope_meaning = "FCC_LATTICE_CONSTANT"
    parameter_sources = [{
        "parameter_path": name,
        "source_kind": "CANDIDATE_FIELD",
        "candidate_id": selected_id,
        "candidate_sha256": candidate["candidate_sha256"],
        "candidate_field_path": f"parameters.{name}",
        "unit": "1",
    } for name in candidate["parameters"]]
    return {
        "schema_version": "selected_finite_cluster_build_request/1.0.0",
        "candidate_set": candidate_set,
        "approved_decision_records": [owner_decision],
        "target_id": "SYNTHETIC_TEST_TARGET",
        "selection_result": selection,
        "selected_candidate_id": selected_id,
        "parameter_candidate": {
            "schema_version": PARAMETER_CANDIDATE_SCHEMA_VERSION,
            "candidate_id": selected_id,
            "candidate_sha256": candidate["candidate_sha256"],
            "geometry_family": candidate["geometry_family"],
            "scale_parameter": {
                "parameter_name": "ase_length_scale_angstrom",
                "value": 2.56 if element == "Cu" else 4.08,
                "unit": "angstrom",
                "meaning": scope_meaning,
                "source_kind": "EVIDENCE_REF",
                "evidence_ref": scale_ref,
            },
            "constructor_parameter_sources": parameter_sources,
        },
        "source_evidence_refs": deepcopy(candidate_set["source_evidence_refs"]) + [scale_ref],
        "output_format": "extxyz",
    }


@pytest.mark.parametrize("element,shape,count", [("Cu", "icosahedron", 13), ("Au", "cuboctahedron", 13), ("Ni", "icosahedron", 55)])
def test_registered_builder_and_independent_validator_cover_generic_ase_geometry_paths(tmp_path, element, shape, count):
    request = _request(element, shape, count=count)
    built = MODEL_PLUGIN_REGISTRY.invoke(
        "build_selected_finite_cluster_candidate",
        {"build_request": request},
        output_dir=tmp_path / "build",
    )
    assert built["status"] == "STRUCTURE_BUILT_FOR_REVIEW", built
    assert built["validation"]["status"] == "PENDING_INDEPENDENT_VALIDATOR"
    assert built["validation"]["validator_operation_id"] == VALIDATOR_OPERATION_ID
    assert built["provenance"]["scientific_approval"] is False
    assert built["provenance"]["artifact_approval"] == "NOT_APPROVED"
    assert built["provenance"]["freeze_status"] == "NOT_FROZEN"
    path = Path(built["output_record"]["path"])
    assert path.is_file()
    atoms = read(path, format="extxyz")
    assert len(atoms) == count
    assert atoms.get_chemical_symbols() == [element] * count
    assert atoms.pbc.tolist() == [False, False, False]
    pair_distances = atoms.get_all_distances()
    for index in range(len(atoms)):
        pair_distances[index, index] = float("inf")
    nearest_neighbor = float(pair_distances.min())
    # The generic ASE constructor uses the exact declared scale semantics;
    # do not assert one chemistry-specific nearest-neighbor distance here.
    assert math.isfinite(nearest_neighbor) and nearest_neighbor > 0
    assert built["provenance"]["minimum_interatomic_distance"]["status"] == "PASS"
    scale_validation = built["provenance"]["nearest_neighbor_distance_validation"]
    assert scale_validation["status"] == "PASS"
    assert scale_validation["expected_nearest_neighbor_distance_angstrom"] > 0
    assert scale_validation["observed_nearest_neighbor_distance_angstrom"] == pytest.approx(nearest_neighbor, abs=1e-5)
    assert scale_validation["absolute_difference_angstrom"] <= scale_validation["tolerance_angstrom"]
    assert built["output_record"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()

    report = MODEL_PLUGIN_REGISTRY.invoke(
        VALIDATOR_OPERATION_ID,
        {"build_request": request, "output_record": built["output_record"]},
        output_dir=tmp_path / "validation",
    )
    assert report["status"] == "PASS", report
    assert report["selected_candidate_id"] == request["selected_candidate_id"]
    assert report["candidate_set_sha256"] == request["candidate_set"]["candidate_set_sha256"]
    assert report["output_sha256"] == built["output_record"]["sha256"]
    assert {row["check_id"] for row in report["checks"]} >= {
        "output_file_sha256",
        "exact_atom_count_and_composition",
        "finite_cartesian_coordinates",
        "isolated_cluster_pbc",
        "candidate_and_parent_set_lineage",
        "stable_atom_metadata",
        "declared_geometry_family",
        "nearest_neighbor_distance",
        "per_side_vacuum_padding",
        "parameter_units_and_provenance",
        "readback_consistency",
    }
    assert report["scientific_approval"] is False
    assert report["artifact_approval"] == "NOT_APPROVED"
    assert report["freeze_status"] == "NOT_FROZEN"


def test_registry_selects_generic_finite_cluster_builder_and_selected_candidate_dispatch():
    descriptors = MODEL_PLUGIN_REGISTRY.operation_descriptors("FINITE_CLUSTER")
    selected_builder_rows = [
        row for row in descriptors
        if row["operation_id"] == "build_selected_finite_cluster_candidate"
    ]
    selected_validator_rows = [
        row for row in descriptors
        if row["operation_id"] == VALIDATOR_OPERATION_ID
    ]
    assert len(selected_builder_rows) == 1
    assert len(selected_validator_rows) == 1
    builder, validator = selected_builder_rows[0], selected_validator_rows[0]
    for descriptor in (builder, validator):
        assert descriptor["integration_status"] == "VERIFIED_FOR_SCOPE"
        assert descriptor["execution_status"] == "AVAILABLE"
        assert descriptor["output_contract"][0]["validator_status"] == "VERIFIED"
        assert descriptor["platforms"] == ["linux", "win32", "darwin"]
    assert builder["supported_elements"]["status"] == "VERIFIED"
    assert builder["geometry_types"] == [
        "icosahedron", "decahedron", "octahedron", "cuboctahedron", "wulff",
    ]
    assert builder.get("supported_compositions") is None

    # The selected-candidate dispatcher is a separate execution edge, not an
    # alternative geometry provider. Generic model route discovery sees only
    # the parameterized ASE Builder and retains no Cu/atom-count whitelist.
    for platform in ("linux", "win32"):
        for elements, composition, geometry in (
            (["Cu"], {"Cu": 13}, "icosahedron"),
            (["Au"], {"Au": 13}, "cuboctahedron"),
            (["Ni"], {"Ni": 55}, "icosahedron"),
            (["Au", "Pt"], {"Au": 4, "Pt": 3}, "octahedron"),
        ):
            result = MODEL_PLUGIN_REGISTRY.query_operations(
                "FINITE_CLUSTER", platform=platform, elements=elements,
                geometry=geometry, composition=composition,
            )
            selected = {row["operation_id"] for row in result["selected"]}
            # The generic planning-only enumerator is registered through the
            # same facade; it is visible for planning but never executable.
            assert selected == {
                "build_finite_metal_cluster", "enumerate_ase_cluster_candidates",
            }, (platform, composition, geometry, result)
            enumerator = next(
                row for row in result["selected"]
                if row["operation_id"] == "enumerate_ase_cluster_candidates"
            )
            assert enumerator["execution_status"] == "PLANNABLE_ONLY"


@pytest.mark.parametrize("mutation", [
    "no_selection", "altered_candidate_sha", "missing_scale", "wrong_unit", "wrong_scale_meaning",
    "missing_constructor_source", "unsupported_shape",
])
def test_builder_fails_closed_before_writing_for_invalid_selected_candidate_or_parameters(tmp_path, mutation):
    request = _request("Cu", "icosahedron")
    if mutation == "no_selection":
        request["selection_result"]["selected_candidate_ids"] = []
        request["selected_candidate_id"] = "not-selected"
    elif mutation == "altered_candidate_sha":
        request["parameter_candidate"]["candidate_sha256"] = "0" * 64
    elif mutation == "missing_scale":
        request["parameter_candidate"].pop("scale_parameter")
    elif mutation == "wrong_unit":
        request["parameter_candidate"]["scale_parameter"]["unit"] = "nm"
    elif mutation == "wrong_scale_meaning":
        request["parameter_candidate"]["scale_parameter"]["meaning"] = "NEAREST_NEIGHBOR_DISTANCE"
    elif mutation == "missing_constructor_source":
        request["parameter_candidate"]["constructor_parameter_sources"] = []
    elif mutation == "unsupported_shape":
        request["parameter_candidate"]["geometry_family"] = "decahedron"
    result = MODEL_PLUGIN_REGISTRY.invoke(
        "build_selected_finite_cluster_candidate",
        {"build_request": request},
        output_dir=tmp_path / "blocked",
    )
    assert result["status"] == "NEEDS_DECISION", result
    assert not (tmp_path / "blocked" / "selected_finite_cluster.extxyz").exists()


def test_independent_validator_rejects_mismatched_output_sha(tmp_path):
    request = _request("Cu", "icosahedron")
    built = MODEL_PLUGIN_REGISTRY.invoke(
        "build_selected_finite_cluster_candidate",
        {"build_request": request},
        output_dir=tmp_path / "build",
    )
    assert built["status"] == "STRUCTURE_BUILT_FOR_REVIEW", built
    record = deepcopy(built["output_record"])
    record["sha256"] = "0" * 64
    report = MODEL_PLUGIN_REGISTRY.invoke(
        VALIDATOR_OPERATION_ID,
        {"build_request": request, "output_record": record},
        output_dir=tmp_path / "validation",
    )
    assert report["status"] == "FAIL", report
    assert any(row["check_id"] == "output_file_sha256" and row["status"] == "FAIL" for row in report["checks"])


def test_readback_validator_detects_altered_boundary_conditions(tmp_path):
    request = _request("Cu", "icosahedron")
    built = MODEL_PLUGIN_REGISTRY.invoke(
        "build_selected_finite_cluster_candidate",
        {"build_request": request},
        output_dir=tmp_path / "build",
    )
    assert built["status"] == "STRUCTURE_BUILT_FOR_REVIEW", built
    path = Path(built["output_record"]["path"])
    atoms = read(path, format="extxyz")
    atoms.set_pbc(True)
    write(path, atoms, format="extxyz")
    record = deepcopy(built["output_record"])
    record["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    record["size_bytes"] = path.stat().st_size
    report = MODEL_PLUGIN_REGISTRY.invoke(
        VALIDATOR_OPERATION_ID,
        {"build_request": request, "output_record": record},
        output_dir=tmp_path / "validation",
    )
    assert report["status"] == "FAIL", report
    assert any(row["check_id"] == "isolated_cluster_pbc" and row["status"] == "FAIL" for row in report["checks"])


def test_readback_validator_detects_wrong_atom_count_and_composition(tmp_path):
    request = _request("Cu", "icosahedron")
    built = MODEL_PLUGIN_REGISTRY.invoke(
        "build_selected_finite_cluster_candidate",
        {"build_request": request},
        output_dir=tmp_path / "build",
    )
    assert built["status"] == "STRUCTURE_BUILT_FOR_REVIEW", built
    path = Path(built["output_record"]["path"])
    atoms = read(path, format="extxyz")
    del atoms[-1]
    write(path, atoms, format="extxyz")
    record = deepcopy(built["output_record"])
    record["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    record["size_bytes"] = path.stat().st_size
    report = MODEL_PLUGIN_REGISTRY.invoke(
        VALIDATOR_OPERATION_ID,
        {"build_request": request, "output_record": record},
        output_dir=tmp_path / "validation",
    )
    assert report["status"] == "FAIL", report
    assert any(row["check_id"] == "exact_atom_count_and_composition" and row["status"] == "FAIL" for row in report["checks"])


def test_selected_builder_unicode_path_and_metadata_survive_utf8_round_trip(tmp_path):
    request = _request("Cu", "icosahedron")
    unicode_locator = "铜团簇最近邻距离证据：原始资料第13段"
    scale_ref = request["parameter_candidate"]["scale_parameter"]["evidence_ref"]
    scale_ref["locator"]["value"] = unicode_locator
    output_dir = tmp_path / "铜团簇-候选结构输出"

    built = MODEL_PLUGIN_REGISTRY.invoke(
        "build_selected_finite_cluster_candidate",
        {"build_request": request},
        output_dir=output_dir,
    )
    assert built["status"] == "STRUCTURE_BUILT_FOR_REVIEW", built
    output_path = Path(built["output_record"]["path"])
    assert output_path.parent == output_dir.resolve()
    assert output_path.is_file()

    report = MODEL_PLUGIN_REGISTRY.invoke(
        VALIDATOR_OPERATION_ID,
        {"build_request": request, "output_record": built["output_record"]},
        output_dir=tmp_path / "铜团簇-独立回读报告",
    )
    assert report["status"] == "PASS", report

    from io import StringIO
    from json import loads
    atoms = read(StringIO(output_path.read_bytes().decode("utf-8")), format="extxyz")
    embedded = loads(atoms.info["pipeline_finite_cluster_build"])
    assert embedded["scale_parameter"]["evidence_ref"]["locator"]["value"] == unicode_locator
    assert report["output_sha256"] == built["output_record"]["sha256"]
