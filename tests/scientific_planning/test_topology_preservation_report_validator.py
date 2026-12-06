from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pipeline_contracts.model_plugins.structure.controlled_docking import (
    pre_relax_and_filter_candidates,
)
from pipeline_contracts.scientific_planning.structure_validators import (
    validate_topology_preservation_report,
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _source_candidate_set() -> dict:
    def structure(cluster_y: float) -> dict:
        return {
            "schema_version": "structure-mapping/1.0.0",
            "species": ["X", "X", "Y", "Y"],
            "positions_angstrom": [
                [0.0, 0.0, 0.0],
                [1.0, 0.0, 0.0],
                [4.0, cluster_y, 0.0],
                [4.0, cluster_y + 0.5, 0.0],
            ],
            "cell_angstrom": [[20.0, 0.0, 0.0], [0.0, 20.0, 0.0], [0.0, 0.0, 20.0]],
            "periodic_boundary_conditions": [False, False, False],
            "arrays": {
                "atom_id": ["s0", "s1", "c0", "c1"],
                "fragment_id": ["support-fragment", "support-fragment", "cluster-fragment", "cluster-fragment"],
                "role": ["support", "support", "cluster", "cluster"],
            },
        }

    return {
        "schema_version": "structure-candidate-set/1.0.0",
        "candidates": [
            {"candidate_id": "near-support", "structure": structure(0.0), "energy_ev": 20.0},
            {"candidate_id": "far-support", "structure": structure(2.0), "energy_ev": -999.0},
        ],
    }


def _topology() -> dict:
    return {
        "scope": None,
        "bonds": [
            {"atom1_id": "s0", "atom2_id": "s1", "distance_range_angstrom": [0.9, 1.1]},
            {"atom1_id": "c0", "atom2_id": "c1", "distance_range_angstrom": [0.45, 0.55]},
        ],
        "new_bond_cutoffs_angstrom": {"X-Y": 0.5},
        "mobile_proton_atom_ids": [],
    }


def _write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def _make_result(tmp_path: Path):
    candidate_set = _source_candidate_set()
    topology = _topology()
    candidate_path = tmp_path / "source-candidate-set.json"
    topology_path = tmp_path / "explicit-topology.json"
    _write_json(candidate_path, candidate_set)
    _write_json(topology_path, topology)
    input_records = {
        "candidate_set": {
            "path": str(candidate_path),
            "sha256": _sha(candidate_path),
            "data_type": "structure_candidate_set",
            "format_id": "application/vnd.pipeline.structure-candidate-set+json",
            "schema_version": "1.0.0",
            "source_kind": "STEP_OUTPUT",
            "source_ref": "dock.candidate_set",
            "value_path": "",
        },
        "topology": {
            "path": str(topology_path),
            "sha256": _sha(topology_path),
            "data_type": "explicit_topology_graph",
            "format_id": "application/vnd.pipeline.explicit-topology-graph+json",
            "schema_version": "1.0.0",
            "source_kind": "MANIFEST_EVIDENCE",
            "source_ref": "SYNTHETIC_TEST-explicit-topology",
            "value_path": "",
        },
    }
    expected = {
        "fmax": 0.05,
        "max_steps": 20,
        "n_keep": 2,
        "selection_policy": "structural_diversity",
        "rmsd_threshold_angstrom": 0.1,
        "coordination_fingerprint_cutoff_angstrom": 3.0,
        "bond_stretch_factor": 1.6,
        "bond_tolerance_angstrom": 0.35,
        "topology_failure_policy": "reject",
        "min_interatomic_distance_angstrom": 0.3,
    }
    result = pre_relax_and_filter_candidates(
        candidate_set,
        topology=topology,
        fmax=expected["fmax"],
        max_steps=expected["max_steps"],
        n_keep=expected["n_keep"],
        selection_policy=expected["selection_policy"],
        rmsd_threshold_angstrom=expected["rmsd_threshold_angstrom"],
        coordination_fingerprint_cutoff_angstrom=expected["coordination_fingerprint_cutoff_angstrom"],
        bond_stretch_factor=expected["bond_stretch_factor"],
        bond_tolerance_angstrom=expected["bond_tolerance_angstrom"],
        topology_failure_policy=expected["topology_failure_policy"],
        min_interatomic_distance_angstrom=expected["min_interatomic_distance_angstrom"],
    )
    envelope = {
        "schema_version": "1.0.0",
        "operation_id": "pre_relax_and_filter_candidates",
        "operation_status": result["status"],
        "scientific_approval": False,
        "expected_parameters": expected,
        "payload": result,
    }
    output_path = tmp_path / "filtered-candidate-set.json"
    _write_json(output_path, envelope)
    output_record = {
        "path": str(output_path),
        "sha256": _sha(output_path),
        "data_type": "structure_candidate_set",
        "format_id": "application/vnd.pipeline.structure-candidate-set+json",
        "schema_version": "1.0.0",
        "provenance": {
            "output_adapter_id": "json_operation_result.v1",
            "operation_id": "pre_relax_and_filter_candidates",
            "source_input_sha256s": {
                name: record["sha256"] for name, record in input_records.items()
            },
            "verification_parameters_sha256": hashlib.sha256(
                json.dumps(expected, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest(),
            "calculator_identity": result["calculator"]["name"],
            "scientific_approval": False,
            "artifact_registration": "NOT_PERFORMED",
        },
        "input_records": input_records,
    }
    return output_path, output_record, input_records, envelope


def test_topology_preservation_validator_reopens_inputs_and_replays_diversity_selection(tmp_path: Path):
    _path, output_record, input_records, _envelope = _make_result(tmp_path)
    report = validate_topology_preservation_report({
        "output_record": output_record,
        "input_records": input_records,
        "expected_operation_id": "pre_relax_and_filter_candidates",
    })
    assert report["status"] == "PASS", report["violations"]
    assert report["operation_id"] == "validate_topology_preservation_report"
    assert report["verified_candidate_count"] == 2
    assert report["scientific_approval"] is False
    assert set(report["input_sha256s"]) == {"candidate_set", "topology"}


def test_topology_preservation_validator_rejects_broken_bond_even_when_output_sha_is_recomputed(tmp_path: Path):
    output_path, output_record, input_records, envelope = _make_result(tmp_path)
    selected = envelope["payload"]["selected_candidates"][0]
    selected["structure"]["positions_angstrom"][1][0] += 0.5
    output_path.write_text(json.dumps(envelope, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    output_record["sha256"] = _sha(output_path)

    report = validate_topology_preservation_report({
        "output_record": output_record,
        "input_records": input_records,
        "expected_operation_id": "pre_relax_and_filter_candidates",
    })
    assert report["status"] == "FAIL"
    assert any(item["code"] == "PRE_RELAX_INDEPENDENT_TOPOLOGY_FORCE_GATES" for item in report["violations"])


def test_topology_preservation_validator_rejects_tampered_topology_source(tmp_path: Path):
    _output_path, output_record, input_records, _envelope = _make_result(tmp_path)
    topology_path = Path(input_records["topology"]["path"])
    topology = json.loads(topology_path.read_text(encoding="utf-8"))
    topology["new_bond_cutoffs_angstrom"]["X-Y"] = 0.01
    _write_json(topology_path, topology)

    report = validate_topology_preservation_report({
        "output_record": output_record,
        "input_records": input_records,
        "expected_operation_id": "pre_relax_and_filter_candidates",
    })
    assert report["status"] == "FAIL"
    assert any("topology" in item["code"].lower() for item in report["violations"])



def test_registered_dag_json_adapter_passes_topology_and_candidate_sha_records_to_public_validator(tmp_path: Path):
    from pipeline_contracts.model_plugins.structure.controlled_docking import (
        pre_relax_and_filter_candidates as provider,
    )
    from pipeline_contracts.scientific_planning import structure_validators
    from pipeline_contracts.scientific_planning.model_recipe_dag_dispatch import (
        _public_validator_runner,
        _registry_operation_runner,
    )

    candidate_set = _source_candidate_set()
    topology = _topology()
    candidate_path = tmp_path / "candidate-input.json"
    topology_path = tmp_path / "topology-input.json"
    _write_json(candidate_path, candidate_set)
    _write_json(topology_path, topology)
    input_records = {
        "candidate_set": {
            "path": str(candidate_path), "sha256": _sha(candidate_path),
            "data_type": "structure_candidate_set", "format_id": "application/vnd.pipeline.structure-candidate-set+json", "schema_version": "1.0.0",
            "output_id": "SYNTHETIC_TEST-dock-candidate-set", "project_run_id": "SYNTHETIC_TEST-run",
            "source_kind": "STEP_OUTPUT", "source_ref": "dock.candidate_set", "value_path": "",
        },
        "topology": {
            "path": str(topology_path), "sha256": _sha(topology_path),
            "data_type": "explicit_topology_graph", "format_id": "application/vnd.pipeline.explicit-topology-graph+json", "schema_version": "1.0.0",
            "output_id": "SYNTHETIC_TEST-topology", "project_run_id": "SYNTHETIC_TEST-run",
            "source_kind": "STEP_OUTPUT", "source_ref": "intake.topology", "value_path": "",
        },
    }
    parameters = {
        "fmax": 0.05,
        "max_steps": 20,
        "n_keep": 2,
        "selection_policy": "structural_diversity",
        "rmsd_threshold_angstrom": 0.1,
        "coordination_fingerprint_cutoff_angstrom": 3.0,
        "bond_stretch_factor": 1.6,
        "bond_tolerance_angstrom": 0.35,
        "topology_failure_policy": "reject",
        "min_interatomic_distance_angstrom": 0.3,
    }

    class Registry:
        def invoke(self, operation, arguments, output_dir=None):
            assert operation == "pre_relax_and_filter_candidates"
            return provider(
                arguments["candidate_set"],
                topology=arguments["topology"],
                fmax=arguments["fmax"],
                max_steps=arguments["max_steps"],
                n_keep=arguments["n_keep"],
                selection_policy=arguments["selection_policy"],
                rmsd_threshold_angstrom=arguments["rmsd_threshold_angstrom"],
                coordination_fingerprint_cutoff_angstrom=arguments["coordination_fingerprint_cutoff_angstrom"],
                bond_stretch_factor=arguments["bond_stretch_factor"],
                bond_tolerance_angstrom=arguments["bond_tolerance_angstrom"],
                topology_failure_policy=arguments["topology_failure_policy"],
                min_interatomic_distance_angstrom=arguments["min_interatomic_distance_angstrom"],
            )

    recipe = {
        "recipe_id": "SYNTHETIC_TEST-pre-relax-dag",
        "project_run_id": "SYNTHETIC_TEST-run",
        "data_classification": "SYNTHETIC_TEST_ONLY",
    }
    step = {
        "step_id": "pre-relax",
        "operation_id": "pre_relax_and_filter_candidates",
        "parameters": parameters,
        "input_bindings": [
            {
                "binding_id": "candidate-set",
                "input_name": "candidate_set",
                "source_kind": "STEP_OUTPUT",
                "source_ref": "dock.candidate_set",
                "data_type": "structure_candidate_set",
                "value_path": "",
            },
            {
                "binding_id": "explicit-topology",
                "input_name": "topology",
                "source_kind": "STEP_OUTPUT",
                "source_ref": "intake.topology",
                "data_type": "explicit_topology_graph",
                "value_path": "",
            },
        ],
        "output_bindings": [{
            "output_name": "filtered_candidate_set",
            "artifact_role": "topology_guarded_candidate_set",
            "data_type": "structure_candidate_set",
            "format_id": "application/vnd.pipeline.structure-candidate-set+json",
            "schema_version": "1.0.0",
            "validator_operation_id": "validate_topology_preservation_report",
            "candidate_state": "CANDIDATE",
            "provenance_requirements": [
                "output_adapter_id", "operation_id", "operation_result_sha256",
                "source_input_sha256s", "verification_parameters_sha256",
                "scientific_approval", "artifact_registration",
            ],
            "output_adapter_id": "json_operation_result.v1",
        }],
    }
    resolved = {
        name: {
            key: record[key]
            for key in ("path", "sha256", "data_type", "format_id", "schema_version", "output_id", "project_run_id")
        }
        for name, record in input_records.items()
    }
    attempt_root = tmp_path / "dag-attempt"
    attempt_root.mkdir()
    result = _registry_operation_runner(Registry(), recipe)(step, resolved, attempt_root)
    assert result["status"] == "SUCCEEDED"
    raw_output = result["outputs"]["filtered_candidate_set"]
    assert raw_output["sha256"] == _sha(Path(raw_output["path"]))
    assert set(raw_output["provenance"]["source_input_sha256s"]) == {"candidate_set", "topology"}
    output_record = {
        **raw_output,
        "input_records": {
            name: {
                **{
                    key: record.get(key)
                    for key in ("path", "sha256", "data_type", "format_id", "schema_version", "output_id", "project_run_id")
                },
                "source_kind": source["source_kind"],
                "source_ref": source["source_ref"],
                "value_path": source["value_path"],
            }
            for name, record in resolved.items()
            for source in (input_records[name],)
        },
    }
    report = _public_validator_runner(structure_validators, model_recipe=recipe)(
        step["output_bindings"][0], output_record, attempt_root,
    )
    assert report["status"] == "PASS", report["violations"]
    assert report["input_sha256s"] == {
        name: record["sha256"] for name, record in input_records.items()
    }
