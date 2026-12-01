from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from pipeline_contracts.intake import (
    SchemaPackRegistry,
    SchemaPackValidationError,
    get_field_spec,
    load_schema_pack,
    validate_field_value,
    validate_field_values,
    validate_schema_pack,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_PATH = (
    REPO_ROOT
    / "pipeline_contracts"
    / "intake"
    / "schemas"
    / "synthetic_non_corr.schema-pack.json"
)


def _sample_document():
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


def _field(document, field_path):
    return next(item for item in document["fields"] if item["field_path"] == field_path)


def test_synthetic_non_corr_pack_loads_and_registry_requires_exact_version():
    document = _sample_document()
    assert validate_schema_pack(document) == ()

    pack = load_schema_pack(SAMPLE_PATH)
    assert pack.schema_pack_id == "example.synthetic-computational-task"
    assert pack.schema_pack_version == "1.0.0"
    assert get_field_spec(pack, "task.label").field_path == "task.label"
    assert get_field_spec(pack, "TASK.label") is None

    registry = SchemaPackRegistry.from_directory(SAMPLE_PATH.parent)
    assert len(registry) == 1
    registered = registry.get(pack.schema_pack_id, "1.0.0")
    assert registered is not None
    assert registered.schema_pack_id == pack.schema_pack_id
    assert registry.get(pack.schema_pack_id, "1.0") is None
    assert registry.get(pack.schema_pack_id.upper(), "1.0.0") is None
    assert registry.versions(pack.schema_pack_id) == ("1.0.0",)


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda doc: doc.__setitem__("schema_pack_version", "v1"), "schema_pack_version"),
        (
            lambda doc: doc["fields"].append(copy.deepcopy(doc["fields"][0])),
            "duplicate canonical field path",
        ),
        (
            lambda doc: _field(doc, "task.label").__setitem__("field_id", "task-kind"),
            "duplicate field ID",
        ),
        (
            lambda doc: _field(doc, "task.label").__setitem__("type", "python_expression"),
            "unsupported field type",
        ),
        (
            lambda doc: _field(doc, "task.label").__setitem__("unit", 17),
            "/unit",
        ),
        (
            lambda doc: _field(doc, "task.kind").__setitem__("allowed_values", [{"not": "scalar"}]),
            "does not match field type",
        ),
        (
            lambda doc: _field(doc, "task.metadata")["object_schema"].__setitem__(
                "schema_version", "9.0.0"
            ),
            "incompatible object schema version",
        ),
        (
            lambda doc: doc.__setitem__("project_id", "must-not-live-in-a-pack"),
            "unsupported property 'project_id'",
        ),
    ],
)
def test_invalid_pack_definitions_are_rejected_with_stable_diagnostics(mutate, expected):
    document = _sample_document()
    mutate(document)
    errors = validate_schema_pack(document)
    assert any(expected in error for error in errors)
    with pytest.raises(SchemaPackValidationError):
        load_schema_pack(document)


def test_required_metadata_is_not_silently_defaulted():
    document = _sample_document()
    del document["fields"][0]["description"]
    errors = validate_schema_pack(document)
    assert any("required metadata 'description' is missing" in error for error in errors)


def test_duplicate_field_path_and_duplicate_field_id_are_distinct_failures():
    duplicate_path = _sample_document()
    duplicate_path["fields"].append(copy.deepcopy(duplicate_path["fields"][0]))
    assert any("duplicate canonical field path" in e for e in validate_schema_pack(duplicate_path))

    duplicate_id = _sample_document()
    _field(duplicate_id, "task.label")["field_id"] = "task-kind"
    assert any("duplicate field ID" in e for e in validate_schema_pack(duplicate_id))


def test_immutability_and_read_only_lookup():
    pack = load_schema_pack(SAMPLE_PATH)
    spec = get_field_spec(pack, "task.retry_limit")

    with pytest.raises((AttributeError, TypeError)):
        spec.description = "changed"
    with pytest.raises(TypeError):
        spec.constraints["maximum"] = 99
    with pytest.raises(TypeError):
        spec.applicability["all"] = ()
    with pytest.raises(AttributeError):
        pack.fields.append(spec)

    assert spec.constraints["maximum"] == 3
    assert get_field_spec(pack, "not.a.field") is None


def test_object_schema_unspecified_state_does_not_guess_members():
    pack = load_schema_pack(SAMPLE_PATH)
    opaque = get_field_spec(pack, "task.context")
    assert opaque.object_schema["status"] == "unspecified"
    assert validate_field_value(pack, "task.context", {}) == ()
    assert validate_field_value(pack, "task.context", {"arbitrary": {"opaque": True}}) == ()


def test_referenced_object_schema_validates_known_members():
    pack = load_schema_pack(SAMPLE_PATH)
    assert validate_field_value(pack, "task.metadata", {"label": "sample"}) == ()
    assert validate_field_value(pack, "task.metadata", {}) == (
        "task.metadata: missing required object member 'label'",
    )
    assert validate_field_value(pack, "task.metadata", {"label": "sample", "other": 1}) == (
        "task.metadata: unknown object member 'other'",
    )


def test_value_constraints_and_unknown_paths_have_deterministic_messages():
    pack = load_schema_pack(SAMPLE_PATH)
    assert validate_field_value(pack, "task.retry_limit", 4) == (
        "task.retry_limit: value must be <= 3",
    )
    assert validate_field_value(pack, "task.kind", "not-declared") == (
        "task.kind: value must be one of the declared allowed_values",
    )
    assert validate_field_values(pack, {
        "z.unknown": 1,
        "task.retry_limit": 4,
        "a.unknown": 2,
    }) == (
        "task.retry_limit: value must be <= 3",
        "a.unknown: unknown field path",
        "z.unknown: unknown field path",
    )


def test_registry_rejects_duplicate_exact_pack_identity():
    pack = load_schema_pack(SAMPLE_PATH)
    registry = SchemaPackRegistry([pack])
    with pytest.raises(ValueError, match="already registered"):
        registry.register(pack)


def test_json_duplicate_keys_are_rejected(tmp_path):
    path = tmp_path / "duplicate.schema-pack.json"
    path.write_text('{"schema_pack_id":"one","schema_pack_id":"two"}', encoding="utf-8")
    with pytest.raises(SchemaPackValidationError, match="duplicate JSON object key"):
        load_schema_pack(path)


def test_loader_refuses_non_json_file_paths(tmp_path):
    path = tmp_path / "schema_pack.py"
    path.write_text("raise RuntimeError('must never execute')", encoding="utf-8")
    with pytest.raises(SchemaPackValidationError, match="schema packs must be loaded from a .json file"):
        load_schema_pack(path)


def test_json_schema_artifact_accepts_the_synthetic_pack():
    jsonschema = pytest.importorskip("jsonschema")
    schema_path = SAMPLE_PATH.parent / "task_schema_pack.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.Draft202012Validator(schema).validate(_sample_document())
