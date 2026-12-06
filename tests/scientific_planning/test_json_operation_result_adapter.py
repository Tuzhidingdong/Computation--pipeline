from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pipeline_contracts.scientific_planning.model_recipe_dag_dispatch import (
    _json_pointer_value,
    _registry_operation_runner,
)
from pipeline_contracts.scientific_planning.structure_validators import (
    validate_structure_operation_output,
)


class _FakeRegistry:
    def __init__(self):
        self.calls = []

    def invoke(self, operation, arguments, output_dir=None):
        self.calls.append((operation, dict(arguments), Path(output_dir)))
        if operation == "synthetic.source":
            return {
                "status": "SOURCE_READY",
                "structure": {
                    "schema_version": "structure-mapping/1.0.0",
                    "species": ["X", "Y"],
                    "positions_angstrom": [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]],
                    "approval": {"scientific_approval": False},
                },
                "approval": {"scientific_approval": False, "production_ready": False},
            }
        if operation == "synthetic.consume":
            assert arguments["structure"]["species"] == ["X", "Y"]
            return {
                "status": "CONSUMED",
                "consumed_atom_count": len(arguments["structure"]["species"]),
                "approval": {"scientific_approval": False},
            }
        raise AssertionError(f"unexpected operation: {operation}")


def _output_binding(name: str) -> dict:
    return {
        "output_name": name,
        "artifact_role": "intermediate",
        "data_type": "json_operation_result",
        "format_id": "json",
        "schema_version": "1.0.0",
        "validator_operation_id": "validate_structure_operation_output",
        "candidate_state": "INTERMEDIATE",
        "provenance_requirements": ["output_adapter_id", "operation_id", "operation_result_sha256"],
        "output_adapter_id": "json_operation_result.v1",
    }


def test_registry_json_result_adapter_emits_sha_bound_typed_output_and_accepts_independent_validator(tmp_path):
    registry = _FakeRegistry()
    model_recipe = {
        "recipe_id": "synthetic-recipe",
        "project_run_id": "synthetic-run",
        "data_classification": "SYNTHETIC_TEST_ONLY",
    }
    runner = _registry_operation_runner(registry, model_recipe)

    source_step = {
        "step_id": "source",
        "operation_id": "synthetic.source",
        "parameters": {},
        "input_bindings": [],
        "output_bindings": [_output_binding("result")],
    }
    attempt = tmp_path / "source-attempt"
    attempt.mkdir()
    provider_result = runner(source_step, {}, attempt)

    assert provider_result["status"] == "SUCCEEDED"
    record = provider_result["outputs"]["result"]
    assert record["data_type"] == "json_operation_result"
    assert record["format_id"] == "json"
    assert record["provenance"]["output_adapter_id"] == "json_operation_result.v1"
    assert record["provenance"]["operation_id"] == "synthetic.source"
    assert record["provenance"]["scientific_approval"] is False

    output_path = Path(record["path"])
    expected_sha = hashlib.sha256(output_path.read_bytes()).hexdigest()
    assert expected_sha
    report = validate_structure_operation_output({
        "output_record": record,
        "expected_operation_id": "synthetic.source",
    })
    assert report["status"] == "PASS"
    assert report["verified_operation_id"] == "synthetic.source"
    assert report["verified_output_sha256"] == expected_sha

    # The next step receives only the declared JSON Pointer value, not the
    # wrapper envelope or an inferred artifact-list/file-name mapping.
    consumer_step = {
        "step_id": "consumer",
        "operation_id": "synthetic.consume",
        "parameters": {},
        "input_bindings": [{
            "binding_id": "source-structure",
            "input_name": "structure",
            "source_kind": "STEP_OUTPUT",
            "source_ref": "source.result",
            "data_type": "json_operation_result",
            "value_path": "/payload/structure",
        }],
        "output_bindings": [_output_binding("result")],
    }
    consumer_attempt = tmp_path / "consumer-attempt"
    consumer_attempt.mkdir()
    consumer_result = runner(
        consumer_step,
        {"structure": record},
        consumer_attempt,
    )
    assert consumer_result["status"] == "SUCCEEDED"
    assert registry.calls[-1][1]["structure"]["species"] == ["X", "Y"]

    # A byte change after provider execution invalidates the independent receipt.
    output_path.write_bytes(output_path.read_bytes() + b" ")
    tampered = validate_structure_operation_output({
        "output_record": record,
        "expected_operation_id": "synthetic.source",
    })
    assert tampered["status"] == "FAIL"


def test_declared_json_pointer_is_explicit_and_fail_closed():
    value = {"payload": {"fragments": [{"id": "support"}, {"id": "adsorbate"}]}}
    assert _json_pointer_value(value, "/payload/fragments/1/id") == "adsorbate"
    try:
        _json_pointer_value(value, "/payload/missing")
    except Exception as exc:
        assert getattr(exc, "code", None) == "INPUT_VALUE_PATH_MISSING"
    else:
        raise AssertionError("missing JSON Pointer fields must fail closed")
