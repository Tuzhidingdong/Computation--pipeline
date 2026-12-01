"""Focused tests for the versioned, source-neutral TOML Intake renderer.

All non-CORR values in this module are synthetic test fixtures. They are not
research facts, evidence, approvals or execution requests.
"""
from __future__ import annotations

import json
import tomllib
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import pytest

from pipeline_contracts.intake.template import generate_intake_template


def _field(path, field_type, description, **kwargs):
    result = {
        "field_path": path,
        "type": field_type,
        "description": description,
        "unit": kwargs.pop("unit", None),
        "scope_dimensions": kwargs.pop("scope_dimensions", ["task"]),
        "applicability": kwargs.pop("applicability", {"all": []}),
        "target_stage": kwargs.pop("target_stage", "intake"),
        "missing_behavior": kwargs.pop("missing_behavior", "pending"),
        "owner_confirmation_required": kwargs.pop("owner_confirmation_required", True),
        "evidence_policy": kwargs.pop(
            "evidence_policy", {"required": False, "accepted_sources": []}
        ),
    }
    result.update(kwargs)
    return result


def _synthetic_pack():
    return {
        "schema_pack_id": "example.synthetic-geometry-task",
        "schema_pack_version": "1.2.0",
        "fields": [
            _field(
                "task.kind", "string",
                "Synthetic fixture: computation class label.",
                owner_confirmation_required=False,
            ),
            _field(
                "geometry.algorithm", "string",
                "Synthetic fixture: algorithm label supplied by the task owner.",
                scope_dimensions=["task"],
            ),
            _field(
                "geometry.tolerance", "number",
                "Synthetic fixture: stopping tolerance.",
                unit="synthetic-unit",
                constraints={"minimum": 0},
            ),
            _field(
                "geometry.constraints", "object",
                "Synthetic fixture: opaque constraints with no established member schema.",
                object_schema={"status": "unspecified"},
                missing_behavior="stage_blocker",
            ),
            _field(
                "execution.resources", "object",
                "Synthetic fixture: resource request with an exact referenced member schema.",
                object_schema={
                    "status": "referenced",
                    "schema_id": "example.synthetic-resources",
                    "schema_version": "1.0.0",
                },
            ),
            _field(
                "execution.gpu_count", "integer",
                "Synthetic fixture: optional accelerator count.",
                applicability={
                    "all": [{
                        "field_path": "task.use_accelerator",
                        "operator": "equals",
                        "value": True,
                    }]
                },
            ),
            _field(
                "output.formats", "string_array",
                "Synthetic fixture: requested output formats.",
                allowed_values=["synthetic-format-a", "synthetic-format-b"],
            ),
            _field(
                "irrelevant.statistics.bootstrap_samples", "integer",
                "Synthetic fixture: not applicable to this selected task.",
                applicability={
                    "all": [{
                        "field_path": "task.include_statistics",
                        "operator": "equals",
                        "value": True,
                    }]
                },
            ),
        ],
        "object_schemas": [
            {
                "schema_id": "example.synthetic-resources",
                "schema_version": "1.0.0",
                "label": "Synthetic resource request",
                "description": "Test-only member schema.",
                "fields": [
                    {
                        "field_path": "cpu_count",
                        "type": "integer",
                        "description": "Synthetic CPU count.",
                        "unit": None,
                        "constraints": {"minimum": 1},
                    },
                    {
                        "field_path": "queue_name",
                        "type": "string",
                        "description": "Synthetic queue identifier.",
                        "unit": None,
                        "allowed_values": ["synthetic-queue"],
                    },
                ],
                "required_fields": ["cpu_count"],
            }
        ],
    }


def test_synthetic_non_domain_pack_renders_only_applicable_fields_and_parses():
    profile = {
        "project_id": "synthetic_geometry_project",
        "profile_version": "0.3.0",
        "geometry": {
            "tolerance": 99.0,
            "profile_only_marker": "PROFILE_FACT_NOT_OWNER_INPUT",
        },
    }
    rendered = generate_intake_template(
        schema_pack=_synthetic_pack(),
        project_profile=profile,
        task_context={
            "task": {
                "kind": "synthetic_geometry",
                "use_accelerator": False,
                "include_statistics": False,
            }
        },
    )

    parsed = tomllib.loads(rendered)
    assert parsed["intake_schema_version"] == "1.0.0"
    assert parsed["schema_pack_id"] == "example.synthetic-geometry-task"
    assert parsed["schema_pack_version"] == "1.2.0"
    assert parsed["project_id"] == "synthetic_geometry_project"
    assert parsed["profile_version"] == "0.3.0"
    assert parsed["geometry"] == {"constraints": {}}
    assert parsed["execution"] == {"resources": {}}
    assert parsed["output"] == {}

    assert "geometry.algorithm" in rendered
    assert "unit=synthetic-unit" in rendered
    assert "Allowed values:" in rendered
    assert "object_schema_status=unspecified" in rendered
    assert "schema_id" in rendered and "example.synthetic-resources" in rendered
    assert "cpu_count" in rendered and "required_object_member=true" in rendered
    assert "PROFILE_FACT_NOT_OWNER_INPUT" not in rendered
    assert "99.0" not in rendered
    assert "gpu_count" not in rendered
    assert "bootstrap_samples" not in rendered
    assert "[systems." not in rendered
    assert "WP1" not in rendered


def test_pack_applicability_supports_the_registry_operators_and_unknown_context_fails_closed():
    task_context = {"task": {"kind": "synthetic_geometry", "use_accelerator": True}}
    rendered = generate_intake_template(
        schema_pack=_synthetic_pack(),
        task_context=task_context,
    )
    assert "gpu_count" in rendered
    assert "bootstrap_samples" not in rendered

    not_in_pack = {
        "schema_pack_id": "example.synthetic-applicability",
        "schema_pack_version": "1.0.0",
        "fields": [
            _field(
                "task.enabled", "boolean", "Synthetic applicability switch.",
                owner_confirmation_required=False,
            ),
            _field(
                "task.optional_value", "string", "Synthetic not-in predicate.",
                applicability={
                    "any": [{
                        "field_path": "task.enabled",
                        "operator": "not_in",
                        "value": [True],
                    }]
                },
            ),
            _field(
                "task.when_absent", "string", "Synthetic not-exists predicate.",
                applicability={
                    "all": [{
                        "field_path": "task.missing",
                        "operator": "not_exists",
                    }]
                },
            ),
        ],
    }
    omitted = generate_intake_template(schema_pack=not_in_pack, task_context={})
    assert "optional_value" not in omitted  # referenced field is unknown
    assert "when_absent" in omitted


def test_generation_is_byte_identical_for_identical_inputs():
    kwargs = {
        "schema_pack": _synthetic_pack(),
        "project_profile": {"project_id": "synthetic_project", "profile_version": "1.0.0"},
        "task_context": {"task": {"kind": "synthetic_geometry", "use_accelerator": True}},
    }
    first = generate_intake_template(**kwargs)
    second = generate_intake_template(**kwargs)
    assert first.encode("utf-8") == second.encode("utf-8")
    tomllib.loads(first)


def test_schema_pack_mapping_form_and_toml_bare_keys_with_hyphens_are_supported():
    pack = {
        "schema_pack_id": "example.synthetic-key-pack",
        "schema_pack_version": "1.0.0",
        "fields": {
            "records.sample-name.value": _field(
                "records.sample-name.value", "string",
                "Synthetic key containing a hyphen.",
            )
        },
    }
    rendered = generate_intake_template(schema_pack=pack)
    parsed = tomllib.loads(rendered)
    assert parsed["records"]["sample-name"] == {}
    assert '[records.sample-name]' in rendered


def test_immutable_dataclass_shaped_pack_and_mappingproxy_metadata_are_supported():
    field = SimpleNamespace(
        field_path="task.context",
        field_id="task-context",
        type="object",
        description="Synthetic opaque object.",
        unit=None,
        allowed_values=(),
        constraints=MappingProxyType({}),
        scope_dimensions=("task",),
        applicability=MappingProxyType({"all": ()}),
        target_stage="intake",
        missing_behavior="pending",
        owner_confirmation_required=True,
        evidence_policy=MappingProxyType({
            "required": True,
            "locator_required": True,
            "accepted_sources": ("owner_intake",),
        }),
        items_type=None,
        object_schema=MappingProxyType({"status": "unspecified"}),
    )
    pack = SimpleNamespace(
        schema_pack_id="example.synthetic-immutable-pack",
        schema_pack_version="1.0.0",
        fields=(field,),
        object_schemas=(),
    )
    rendered = generate_intake_template(schema_pack=pack)
    assert "scope_dimensions=[\"task\"]" in rendered
    assert "accepted_sources" in rendered
    assert "object_schema_status=unspecified" in rendered
    tomllib.loads(rendered)


def test_duplicate_paths_and_metadata_collisions_are_rejected():
    duplicate = {
        "schema_pack_id": "example.synthetic-bad-pack",
        "schema_pack_version": "1.0.0",
        "fields": [
            _field("geometry.value", "string", "Synthetic duplicate A."),
            _field("geometry.value", "number", "Synthetic duplicate B."),
        ],
    }
    with pytest.raises(ValueError, match="duplicate canonical field path"):
        generate_intake_template(schema_pack=duplicate)

    collision = {
        "schema_pack_id": "example.synthetic-bad-pack",
        "schema_pack_version": "1.0.0",
        "fields": [_field("project_id", "string", "Conflicting metadata field.")],
    }
    with pytest.raises(ValueError, match="collides with generic Intake metadata"):
        generate_intake_template(schema_pack=collision)


def test_scalar_parent_collision_is_rejected():
    pack = {
        "schema_pack_id": "example.synthetic-bad-pack",
        "schema_pack_version": "1.0.0",
        "fields": [
            _field("task.value", "string", "Scalar parent."),
            _field("task.value.child", "string", "Impossible nested scalar child."),
        ],
    }
    with pytest.raises(ValueError, match="scalar field"):
        generate_intake_template(schema_pack=pack)


def test_missing_referenced_object_schema_fails_closed():
    pack = {
        "schema_pack_id": "example.synthetic-missing-object-schema",
        "schema_pack_version": "1.0.0",
        "fields": [
            _field(
                "task.payload", "object", "Synthetic missing referenced object schema.",
                object_schema={
                    "status": "referenced",
                    "schema_id": "example.missing-object",
                    "schema_version": "1.0.0",
                },
            )
        ],
        "object_schemas": [],
    }
    with pytest.raises(ValueError, match="not present in the selected pack"):
        generate_intake_template(schema_pack=pack)


def test_profile_and_task_context_project_identity_conflict_is_rejected():
    with pytest.raises(ValueError, match="project_id conflicts"):
        generate_intake_template(
            schema_pack=_synthetic_pack(),
            project_profile={"project_id": "profile-project"},
            task_context={"project_id": "different-project"},
        )


def test_corr_catalog_adapter_fixture_preserves_paths_and_pending_object_definitions():
    root = Path(__file__).resolve().parents[2]
    catalog_path = root / "projects" / "corr_dft_v4_1" / "intake_field_catalog.json"
    profile_path = root / "projects" / "corr_dft_v4_1" / "project_profile.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    profile = json.loads(profile_path.read_text(encoding="utf-8"))

    # Test-only structural adapter for the existing CORR catalog. This is not a
    # production adapter and does not migrate or change the project catalog.
    fields = []
    for entry in catalog["fields"]:
        if entry["path"] in {"intake_schema_version", "project_id"}:
            continue
        field = _field(
            entry["path"],
            entry["type"],
            entry.get("description_zh", ""),
            unit=entry.get("unit"),
            allowed_values=entry.get("allowed_values"),
            scope_dimensions=entry.get("scope_dimensions") or [],
            target_stage=entry.get("stage") or "intake",
            missing_behavior=entry.get("missing_behavior") or "pending",
            owner_confirmation_required=bool(entry.get("owner_confirmation_required")),
            applicability={"all": []},
            evidence_policy={"required": False, "accepted_sources": []},
        )
        if entry["type"] == "object":
            field["object_schema"] = {"status": "unspecified"}
        fields.append(field)

    pack = {
        "schema_pack_id": "example.corr-v41-test-mapping",
        "schema_pack_version": "1.0.0",
        "fields": fields,
        "object_schemas": [],
    }
    rendered = generate_intake_template(
        schema_pack=pack,
        project_profile=profile,
        task_context={"project_id": profile["project_id"]},
    )
    tomllib.loads(rendered)

    assert len(fields) == 188  # the two CORR catalog identity fields are represented as generic metadata
    assert "example.corr-v41-test-mapping" in rendered
    assert "corr_dft_v4_1" in rendered
    assert '[systems.Cu-20]' in rendered
    assert '[systems.SnCu-20]' in rendered
    assert rendered.count("object_schema_status=unspecified") == 41
    assert "CP2K Quickstep / GPW" not in rendered
