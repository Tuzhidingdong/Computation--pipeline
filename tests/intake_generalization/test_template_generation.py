"""Focused tests for generic, source-neutral TOML Intake rendering.

All non-CORR values in this module are clearly synthetic test fixtures; they are
not research facts, evidence, approvals or execution requests.
"""
from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from pipeline_contracts.intake.template import generate_intake_template


def _synthetic_pack():
    return {
        "schema_pack_id": "synthetic_geometry_job",
        "schema_pack_version": "1.2.0",
        "fields": [
            {
                "field_path": "geometry.algorithm",
                "type": "string",
                "description": "Synthetic fixture: algorithm label supplied by the task owner.",
                "scope_dimensions": ["job"],
                "stage": "planning",
                "missing_behavior": "pending",
                "owner_confirmation_required": True,
            },
            {
                "field_path": "geometry.tolerance",
                "type": "number",
                "description": "Synthetic fixture: stopping tolerance.",
                "unit": "synthetic-unit",
                "constraints": {"minimum": 0},
                "missing_behavior": "pending",
                "owner_confirmation_required": True,
            },
            {
                "field_path": "geometry.constraints",
                "type": "object",
                "description": "Synthetic fixture: constraint bundle with no established member schema.",
                "object_schema_status": "unspecified_pending",
                "missing_behavior": "stage_blocker",
            },
            {
                "field_path": "execution.resources",
                "type": "object",
                "description": "Synthetic fixture: explicitly defined resource request.",
                "object_schema": {
                    "type": "object",
                    "properties": {
                        "cpu_count": {
                            "type": "integer",
                            "description": "Synthetic fixture: requested CPU count.",
                        },
                        "queue_name": {
                            "type": "string",
                            "description": "Synthetic fixture: queue identifier.",
                        },
                    },
                },
            },
            {
                "field_path": "execution.gpu_count",
                "type": "integer",
                "description": "Synthetic fixture: optional accelerator count.",
                "applicability_predicate": {
                    "path": "task_context.use_accelerator",
                    "equals": True,
                },
            },
            {
                "field_path": "output.formats",
                "type": "string_array",
                "description": "Synthetic fixture: requested output formats.",
                "allowed_values": ["synthetic-format-a", "synthetic-format-b"],
            },
            {
                "field_path": "irrelevant.statistics.bootstrap_samples",
                "type": "integer",
                "description": "Must not appear when the task context excludes this field.",
                "applicability_predicate": {
                    "path": "task_context.include_statistics",
                    "equals": True,
                },
            },
        ],
    }


def test_synthetic_non_domain_pack_renders_only_applicable_fields_and_parses():
    profile = {
        "project_id": "synthetic_geometry_project",
        "profile_version": "0.3.0",
        "geometry": {"tolerance": 99.0, "profile_only_marker": "PROFILE_FACT_NOT_OWNER_INPUT"},
    }
    rendered = generate_intake_template(
        schema_pack=_synthetic_pack(),
        project_profile=profile,
        task_context={"task_kind": "synthetic_geometry", "use_accelerator": False},
    )

    parsed = tomllib.loads(rendered)
    assert parsed["intake_schema_version"] == "1.0.0"
    assert parsed["schema_pack_id"] == "synthetic_geometry_job"
    assert parsed["schema_pack_version"] == "1.2.0"
    assert parsed["project_id"] == "synthetic_geometry_project"
    assert parsed["profile_version"] == "0.3.0"
    assert parsed["geometry"] == {"constraints": {}}
    assert parsed["execution"] == {"resources": {}}
    assert parsed["output"] == {}

    assert "geometry.algorithm" in rendered
    assert "unit=synthetic-unit" in rendered
    assert "Allowed values:" in rendered
    assert "object_schema_status=unspecified_pending" in rendered
    assert "PROFILE_FACT_NOT_OWNER_INPUT" not in rendered
    assert "99.0" not in rendered
    assert "gpu_count" not in rendered
    assert "bootstrap_samples" not in rendered
    assert "[systems." not in rendered
    assert "WP1" not in rendered


def test_explicit_applicability_predicate_includes_field_when_true():
    rendered = generate_intake_template(
        schema_pack=_synthetic_pack(),
        task_context={"use_accelerator": True, "include_statistics": False},
    )
    assert "gpu_count" in rendered
    assert "bootstrap_samples" not in rendered


def test_generation_is_byte_identical_for_identical_inputs():
    kwargs = {
        "schema_pack": _synthetic_pack(),
        "project_profile": {"project_id": "synthetic_project", "profile_version": "1.0.0"},
        "task_context": {"use_accelerator": True},
    }
    first = generate_intake_template(**kwargs)
    second = generate_intake_template(**kwargs)
    assert first.encode("utf-8") == second.encode("utf-8")
    tomllib.loads(first)


def test_schema_pack_mapping_form_and_quoted_toml_keys_are_supported():
    pack = {
        "id": "synthetic_key_pack",
        "version": "1.0.0",
        "fields": {
            "records.sample-name.value": {
                "type": "string",
                "description": "Synthetic key containing a hyphen.",
            }
        },
    }
    rendered = generate_intake_template(schema_pack=pack)
    parsed = tomllib.loads(rendered)
    assert parsed["records"]["sample-name"] == {}
    assert '[records."sample-name"]' in rendered


def test_duplicate_paths_and_metadata_collisions_are_rejected():
    duplicate = {
        "schema_pack_id": "synthetic_bad_pack",
        "schema_pack_version": "1.0.0",
        "fields": [
            {"field_path": "geometry.value", "type": "string"},
            {"field_path": "geometry.value", "type": "number"},
        ],
    }
    with pytest.raises(ValueError, match="duplicate canonical field path"):
        generate_intake_template(schema_pack=duplicate)

    collision = {
        "schema_pack_id": "synthetic_bad_pack",
        "schema_pack_version": "1.0.0",
        "fields": [{"field_path": "project_id", "type": "string"}],
    }
    with pytest.raises(ValueError, match="collides with generic Intake metadata"):
        generate_intake_template(schema_pack=collision)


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
        if entry["path"] in {"intake_schema_version", "schema_pack_id", "schema_pack_version",
                             "project_id", "profile_version"}:
            continue
        field = {
            "field_path": entry["path"],
            "type": entry["type"],
            "description": entry.get("description_zh", ""),
            "unit": entry.get("unit"),
            "allowed_values": entry.get("allowed_values"),
            "scope_dimensions": entry.get("scope_dimensions"),
            "applicability": entry.get("applicability"),
            "stage": entry.get("stage"),
            "missing_behavior": entry.get("missing_behavior"),
            "owner_confirmation_required": entry.get("owner_confirmation_required"),
        }
        if entry["type"] == "object":
            field["object_schema_status"] = "unspecified_pending"
        fields.append(field)

    pack = {
        "schema_pack_id": "corr_dft_v4_1",
        "schema_pack_version": catalog["intake_schema_version"],
        "fields": fields,
    }
    rendered = generate_intake_template(
        schema_pack=pack,
        project_profile=profile,
        task_context={"project_id": profile["project_id"]},
    )
    parsed = tomllib.loads(rendered)

    assert len(fields) == 188  # the two generic metadata fields are excluded
    assert parsed["schema_pack_id"] == "corr_dft_v4_1"
    assert parsed["project_id"] == "corr_dft_v4_1"
    assert parsed["profile_version"] == profile["schema_version"]
    assert '[systems."Cu-20"]' in rendered
    assert '[systems."SnCu-20"]' in rendered
    assert rendered.count("object_schema_status=unspecified_pending") == 41
    assert "CP2K Quickstep / GPW" not in rendered
