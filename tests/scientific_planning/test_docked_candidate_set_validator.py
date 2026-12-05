from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pipeline_contracts.model_plugins.structure.controlled_docking import (
    dock_finite_cluster_on_support,
)
from pipeline_contracts.scientific_planning.structure_validators import (
    validate_docked_candidate_set,
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _source_inputs(tmp_path: Path):
    support = {
        "schema_version": "structure-mapping/1.0.0",
        "species": ["C", "C", "C"],
        "positions_angstrom": [[0.0, 0.0, 0.0], [1.2, 0.0, 0.0], [0.0, 1.2, 0.0]],
        "cell_angstrom": [[20.0, 0.0, 0.0], [0.0, 20.0, 0.0], [0.0, 0.0, 20.0]],
        "periodic_boundary_conditions": [False, False, False],
        "arrays": {
            "atom_id": ["support-atom-000", "support-atom-001", "support-atom-002"],
            "fragment_id": ["support", "support", "support"],
            "role": ["support", "support", "support"],
        },
    }
    cluster = {
        "schema_version": "structure-mapping/1.0.0",
        "species": ["Ni", "Ni"],
        "positions_angstrom": [[2.0, 2.0, 2.0], [2.0, 2.0, 3.0]],
        "cell_angstrom": [[20.0, 0.0, 0.0], [0.0, 20.0, 0.0], [0.0, 0.0, 20.0]],
        "periodic_boundary_conditions": [False, False, False],
        "arrays": {
            "atom_id": ["cluster-atom-000", "cluster-atom-001"],
            "fragment_id": ["finite-cluster", "finite-cluster"],
            "role": ["cluster", "cluster"],
        },
    }
    paths = {}
    for name, value in (("support_structure", support), ("cluster_structure", cluster)):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        paths[name] = {
            "path": str(path),
            "sha256": _sha(path),
            "data_type": "structure_mapping",
            "format_id": "application/json",
            "schema_version": "1.0.0",
            "source_kind": "DATA_ANALYSIS_ARTIFACT",
            "source_ref": f"SYNTHETIC_TEST-{name}",
            "value_path": "",
        }
    return support, cluster, paths


def _make_candidate_output(tmp_path: Path):
    support, cluster, input_records = _source_inputs(tmp_path)
    expected = {
        "n_candidates": 1,
        "distance_range_angstrom": [4.0, 5.0],
        "forbidden_pair_min_distance": [{
            "group_a": "role:support",
            "group_b": "element:Ni",
            "min_angstrom": 2.0,
        }],
        "minimum_interfragment_distance_angstrom": 1.0,
        "random_seed": 413,
        "max_attempts_per_candidate": 100,
        "duplicate_rmsd_tolerance_angstrom": 0.05,
    }
    result = dock_finite_cluster_on_support(
        support,
        cluster,
        expected["n_candidates"],
        distance_range_angstrom=expected["distance_range_angstrom"],
        forbidden_pair_min_distance=expected["forbidden_pair_min_distance"],
        minimum_interfragment_distance_angstrom=expected["minimum_interfragment_distance_angstrom"],
        random_seed=expected["random_seed"],
        max_attempts_per_candidate=expected["max_attempts_per_candidate"],
        duplicate_rmsd_tolerance_angstrom=expected["duplicate_rmsd_tolerance_angstrom"],
    )
    assert result["candidate_count"] == 1
    envelope = {
        "schema_version": "1.0.0",
        "operation_id": "dock_finite_cluster_on_support",
        "operation_status": result["status"],
        "scientific_approval": False,
        "expected_parameters": expected,
        "payload": result,
    }
    output_path = tmp_path / "docked-candidate-set.json"
    output_path.write_text(json.dumps(envelope, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    output_record = {
        "path": str(output_path),
        "sha256": _sha(output_path),
        "data_type": "structure_candidate_set",
        "format_id": "application/vnd.pipeline.structure-candidate-set+json",
        "schema_version": "1.0.0",
        "provenance": {
            "output_adapter_id": "json_operation_result.v1",
            "operation_id": "dock_finite_cluster_on_support",
            "source_input_sha256s": {
                name: record["sha256"] for name, record in input_records.items()
            },
            "verification_parameters_sha256": hashlib.sha256(
                json.dumps(expected, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest(),
            "scientific_approval": False,
            "artifact_registration": "NOT_PERFORMED",
        },
        "input_records": input_records,
    }
    return output_path, output_record, input_records, envelope


def test_docked_candidate_validator_reopens_sources_and_recomputes_rigid_geometry(tmp_path: Path):
    _path, output_record, input_records, _envelope = _make_candidate_output(tmp_path)
    report = validate_docked_candidate_set({
        "output_record": output_record,
        "input_records": input_records,
        "expected_operation_id": "dock_finite_cluster_on_support",
    })
    assert report["status"] == "PASS", report["violations"]
    assert report["operation_id"] == "validate_docked_candidate_set"
    assert report["verified_candidate_count"] == 1
    assert report["scientific_approval"] is False
    assert set(report["input_sha256s"]) == {"support_structure", "cluster_structure"}
    assert set(report["output_sha256s"]) == {"docked_candidate_set"}


def test_docked_candidate_validator_rejects_candidate_geometry_tampering_even_with_new_output_sha(tmp_path: Path):
    output_path, output_record, input_records, envelope = _make_candidate_output(tmp_path)
    candidate = envelope["payload"]["candidates"][0]["structure"]
    candidate["positions_angstrom"][-1][0] += 0.35
    output_path.write_text(json.dumps(envelope, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    output_record["sha256"] = _sha(output_path)

    report = validate_docked_candidate_set({
        "output_record": output_record,
        "input_records": input_records,
        "expected_operation_id": "dock_finite_cluster_on_support",
    })
    assert report["status"] == "FAIL"
    assert any(
        item["code"] == "DOCKED_CANDIDATE_INDEPENDENT_GEOMETRY"
        for item in report["violations"]
    )


def test_docked_candidate_validator_rejects_source_mapping_sha_mismatch(tmp_path: Path):
    _output_path, output_record, input_records, _envelope = _make_candidate_output(tmp_path)
    support_path = Path(input_records["support_structure"]["path"])
    support = json.loads(support_path.read_text(encoding="utf-8"))
    support["positions_angstrom"][0][0] += 0.5
    support_path.write_text(json.dumps(support, ensure_ascii=False, sort_keys=True), encoding="utf-8")

    report = validate_docked_candidate_set({
        "output_record": output_record,
        "input_records": input_records,
        "expected_operation_id": "dock_finite_cluster_on_support",
    })
    assert report["status"] == "FAIL"
    assert any(
        "support_structure" in item["code"].lower()
        for item in report["violations"]
    )



def test_registered_dag_json_adapter_passes_exact_source_receipts_to_docking_validator(tmp_path: Path):
    from pipeline_contracts.model_plugins.structure.controlled_docking import dock_finite_cluster_on_support as provider
    from pipeline_contracts.scientific_planning.model_recipe_dag_dispatch import (
        _public_validator_runner,
        _registry_operation_runner,
    )
    from pipeline_contracts.scientific_planning import structure_validators

    _support, _cluster, input_records = _source_inputs(tmp_path)

    class Registry:
        def invoke(self, operation, arguments, output_dir=None):
            assert operation == "dock_finite_cluster_on_support"
            return provider(
                arguments["support_structure"],
                arguments["cluster_structure"],
                arguments["n_candidates"],
                distance_range_angstrom=arguments["distance_range_angstrom"],
                forbidden_pair_min_distance=arguments["forbidden_pair_min_distance"],
                minimum_interfragment_distance_angstrom=arguments["minimum_interfragment_distance_angstrom"],
                random_seed=arguments["random_seed"],
                max_attempts_per_candidate=arguments["max_attempts_per_candidate"],
                duplicate_rmsd_tolerance_angstrom=arguments["duplicate_rmsd_tolerance_angstrom"],
            )

    model_recipe = {
        "recipe_id": "SYNTHETIC_TEST-docking-dag",
        "project_run_id": "SYNTHETIC_TEST-run",
        "data_classification": "SYNTHETIC_TEST_ONLY",
    }
    parameters = {
        "n_candidates": 1,
        "distance_range_angstrom": [4.0, 5.0],
        "forbidden_pair_min_distance": [{
            "group_a": "role:support",
            "group_b": "element:Ni",
            "min_angstrom": 2.0,
        }],
        "minimum_interfragment_distance_angstrom": 1.0,
        "random_seed": 413,
        "max_attempts_per_candidate": 100,
        "duplicate_rmsd_tolerance_angstrom": 0.05,
    }
    provenance_requirements = [
        "output_adapter_id",
        "operation_id",
        "operation_result_sha256",
        "source_input_sha256s",
        "verification_parameters_sha256",
        "scientific_approval",
        "artifact_registration",
    ]
    step = {
        "step_id": "dock-support-cluster",
        "operation_id": "dock_finite_cluster_on_support",
        "parameters": parameters,
        "input_bindings": [
            {
                "binding_id": "support",
                "input_name": "support_structure",
                "source_kind": "STEP_OUTPUT",
                "source_ref": "make-support.structure",
                "data_type": "structure_mapping",
                "value_path": "",
            },
            {
                "binding_id": "cluster",
                "input_name": "cluster_structure",
                "source_kind": "STEP_OUTPUT",
                "source_ref": "make-cluster.structure",
                "data_type": "structure_mapping",
                "value_path": "",
            },
        ],
        "output_bindings": [{
            "output_name": "candidate_set",
            "artifact_role": "rigid_docked_candidate_set",
            "data_type": "structure_candidate_set",
            "format_id": "application/vnd.pipeline.structure-candidate-set+json",
            "schema_version": "1.0.0",
            "validator_operation_id": "validate_docked_candidate_set",
            "candidate_state": "CANDIDATE",
            "provenance_requirements": provenance_requirements,
            "output_adapter_id": "json_operation_result.v1",
        }],
    }
    resolved_inputs = {}
    for name, record in input_records.items():
        resolved_inputs[name] = {
            "path": record["path"],
            "sha256": record["sha256"],
            "data_type": record["data_type"],
            "format_id": "json",
            "schema_version": "1.0.0",
            "output_id": f"SYNTHETIC_TEST-{name}-output",
            "project_run_id": model_recipe["project_run_id"],
        }

    attempt_root = tmp_path / "dag-attempt"
    attempt_root.mkdir()
    runner = _registry_operation_runner(Registry(), model_recipe)
    result = runner(step, resolved_inputs, attempt_root)
    assert result["status"] == "SUCCEEDED"
    raw_output = result["outputs"]["candidate_set"]
    assert raw_output["sha256"] == _sha(Path(raw_output["path"]))
    assert set(raw_output["provenance"]["source_input_sha256s"]) == {
        "cluster_structure", "support_structure",
    }

    # The orchestrator adds the exact resolved STEP_OUTPUT paths/SHA/value-path
    # records to its output record before calling the public validator.
    output_record = {
        **raw_output,
        "input_records": {
            name: {
                **{
                    key: record.get(key)
                    for key in ("path", "sha256", "data_type", "format_id", "schema_version", "output_id", "project_run_id")
                    if record.get(key) is not None
                },
                "source_kind": "STEP_OUTPUT",
                "source_ref": f"synthetic-source.{name}",
                "value_path": "",
            }
            for name, record in resolved_inputs.items()
        },
    }
    binding = {
        **step["output_bindings"][0],
        "validator_parameters": {},
    }
    validate = _public_validator_runner(structure_validators, model_recipe=model_recipe)
    report = validate(binding, output_record, attempt_root)
    assert report["status"] == "PASS", report["violations"]
    assert report["operation_id"] == "validate_docked_candidate_set"
    assert report["input_sha256s"] == {
        "support_structure": input_records["support_structure"]["sha256"],
        "cluster_structure": input_records["cluster_structure"]["sha256"],
    }
