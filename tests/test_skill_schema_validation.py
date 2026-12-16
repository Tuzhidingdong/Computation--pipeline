from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from scripts.validate_skills_schema import (
    FrontmatterError,
    LEGACY_COMPATIBILITY_PATHS,
    discover_skill_files,
    extract_frontmatter,
    validate_frontmatter,
    validate_repository,
)


ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "schemas" / "skill_frontmatter.schema.json"
SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
VALID_FRONTMATTER = {
    "name": "example-task",
    "description": "A bounded example task Skill used by the schema validation tests.",
    "license": "MIT",
    "compatibility": "Python 3.11+ with the repository CLI and configured local tools.",
    "scope": {
        "kind": "task",
        "include": ["single-point energy calculation"],
        "exclude": ["geometry optimization", "molecular dynamics"],
    },
}


def test_schema_is_valid_draft_2020_12() -> None:
    Draft202012Validator.check_schema(SCHEMA)


@pytest.mark.parametrize("field", ["name", "description", "license", "compatibility", "scope"])
def test_all_five_standard_fields_are_required(field: str) -> None:
    payload = dict(VALID_FRONTMATTER)
    payload.pop(field)
    violations = validate_frontmatter(payload, SCHEMA, "skills/new-skill/SKILL.md")
    assert any("required property" in message and field in message for message in violations)


def test_valid_bounded_frontmatter_passes() -> None:
    assert validate_frontmatter(VALID_FRONTMATTER, SCHEMA, "skills/new-skill/SKILL.md") == []


def test_scope_rejects_unbounded_lists_and_unknown_keys() -> None:
    too_many = dict(VALID_FRONTMATTER)
    too_many["scope"] = {"kind": "task", "include": [f"task-{i}" for i in range(13)]}
    assert any("is too long" in message for message in validate_frontmatter(too_many, SCHEMA, "new/SKILL.md"))

    unknown = dict(VALID_FRONTMATTER)
    unknown["scope"] = {"kind": "task", "include": ["single point"], "wildcard": "*"}
    assert validate_frontmatter(unknown, SCHEMA, "new/SKILL.md")


def test_unknown_top_level_and_metadata_keys_are_rejected() -> None:
    payload = {**VALID_FRONTMATTER, "arbitrary": "unbounded"}
    assert validate_frontmatter(payload, SCHEMA, "new/SKILL.md")

    payload = {**VALID_FRONTMATTER, "metadata": {"unrestricted": {"nested": "value"}}}
    assert validate_frontmatter(payload, SCHEMA, "new/SKILL.md")


def test_frontmatter_rejects_duplicate_keys_and_yaml_aliases() -> None:
    with pytest.raises(FrontmatterError, match="duplicate frontmatter key"):
        extract_frontmatter("---\nname: first\nname: second\n---\n# Skill\n")

    with pytest.raises(FrontmatterError, match="anchors and aliases"):
        extract_frontmatter("---\nname: &skill example\ndescription: *skill\n---\n")


def test_existing_finite_cluster_skill_passes_legacy_compatibility() -> None:
    relative = "skills/finite-cluster-construction/SKILL.md"
    payload = extract_frontmatter((ROOT / relative).read_text(encoding="utf-8"))
    assert "license" not in payload
    assert "scope" not in payload
    assert validate_frontmatter(payload, SCHEMA, relative) == []


def test_all_pre_standardization_skills_are_explicitly_allowlisted() -> None:
    for relative in LEGACY_COMPATIBILITY_PATHS:
        path = ROOT / relative
        assert path.is_file(), f"stale legacy compatibility path: {relative}"
        payload = extract_frontmatter(path.read_text(encoding="utf-8"))
        assert validate_frontmatter(payload, SCHEMA, relative) == [], relative


def test_new_skill_cannot_use_legacy_compatibility_by_omitting_required_fields() -> None:
    payload = {
        "name": "new-skill",
        "description": "A newly added Skill without its standard required scope metadata.",
        "compatibility": "Python 3.11+ and repository CLI.",
    }
    assert validate_frontmatter(payload, SCHEMA, "skills/new-skill/SKILL.md")


def test_repository_scan_covers_root_and_vendored_skills() -> None:
    count, violations = validate_repository(ROOT, SCHEMA_PATH)
    assert count >= 7
    assert violations == []

def test_repository_scan_ignores_local_skill_directories(tmp_path: Path) -> None:
    valid_skill = tmp_path / "skills" / "valid" / "SKILL.md"
    valid_skill.parent.mkdir(parents=True)
    valid_skill.write_text(
        """---
name: temporary-valid-skill
description: A valid Skill used to verify local directories are ignored.
license: MIT
compatibility: Python 3.11+ with the repository CLI and configured local tools.
scope:
  kind: task
  include:
    - single-point energy calculation
  exclude:
    - geometry optimization
    - molecular dynamics
---
# Temporary valid Skill
""",
        encoding="utf-8",
    )

    pipeline_local_skill = (
        tmp_path / ".pipeline" / "local_preflight" / "bad" / "SKILL.md"
    )
    pipeline_local_skill.parent.mkdir(parents=True)
    pipeline_local_skill.write_text("This file has no YAML frontmatter.\n", encoding="utf-8")

    opencode_local_skill = tmp_path / ".opencode" / "skills" / "bad" / "SKILL.md"
    opencode_local_skill.parent.mkdir(parents=True)
    opencode_local_skill.write_text(
        "---\nname: [unterminated\n---\n", encoding="utf-8"
    )

    assert discover_skill_files(tmp_path) == [valid_skill]
    count, violations = validate_repository(tmp_path, SCHEMA_PATH)
    assert count == 1
    assert violations == []
