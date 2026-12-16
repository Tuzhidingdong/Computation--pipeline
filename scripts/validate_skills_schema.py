#!/usr/bin/env python3
"""Validate every repository SKILL.md YAML frontmatter against its bounded schema."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

try:
    import yaml
    from jsonschema import Draft202012Validator
    from yaml.constructor import ConstructorError
    from yaml.tokens import AliasToken, AnchorToken
except ImportError as exc:  # pragma: no cover - exercised by the CLI in minimal envs
    raise SystemExit(
        "Missing validator dependency. Install PyYAML and jsonschema before running this script."
    ) from exc


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCHEMA = REPOSITORY_ROOT / "schemas" / "skill_frontmatter.schema.json"
MAX_FRONTMATTER_BYTES = 16 * 1024
PRUNED_DIRECTORY_NAMES = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".pipeline",
    ".opencode",
    "build",
    "dist",
}

# These are the only SKILL.md files present before this standard was introduced.
# Their content is intentionally left untouched; new files never inherit this waiver.
LEGACY_COMPATIBILITY_PATHS = frozenset(
    {
        "skills/computation-pipeline/SKILL.md",
        "skills/finite-cluster-construction/SKILL.md",
        "pipeline_contracts/scientific_planning/_vendor/kdense/skills/hypothesis-generation/SKILL.md",
        "pipeline_contracts/scientific_planning/_vendor/kdense/skills/literature-review/SKILL.md",
        "pipeline_contracts/scientific_planning/_vendor/kdense/skills/paper-lookup/SKILL.md",
        "pipeline_contracts/scientific_planning/_vendor/kdense/skills/scientific-brainstorming/SKILL.md",
        "pipeline_contracts/scientific_planning/_vendor/kdense/skills/scientific-critical-thinking/SKILL.md",
    }
)


class FrontmatterError(ValueError):
    """Raised when a SKILL.md does not contain safe, unambiguous YAML frontmatter."""


class UniqueKeySafeLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects duplicate and non-string mapping keys."""


def _construct_unique_mapping(
    loader: UniqueKeySafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[str, Any]:
    mapping: dict[str, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str):
            raise ConstructorError(
                "while constructing frontmatter mapping",
                node.start_mark,
                "frontmatter mapping keys must be strings",
                key_node.start_mark,
            )
        if key in mapping:
            raise ConstructorError(
                "while constructing frontmatter mapping",
                node.start_mark,
                f"duplicate frontmatter key {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def extract_frontmatter(markdown: str) -> dict[str, Any]:
    """Parse a bounded YAML block at the beginning of a Markdown Skill file."""
    if markdown.startswith("\ufeff"):
        markdown = markdown[1:]
    lines = markdown.splitlines()
    if not lines or lines[0].strip() != "---":
        raise FrontmatterError("missing opening YAML frontmatter delimiter '---'")

    closing_index = next(
        (index for index in range(1, len(lines)) if lines[index].strip() == "---"),
        None,
    )
    if closing_index is None:
        raise FrontmatterError("missing closing YAML frontmatter delimiter '---'")

    source = "\n".join(lines[1:closing_index])
    if len(source.encode("utf-8")) > MAX_FRONTMATTER_BYTES:
        raise FrontmatterError(
            f"YAML frontmatter exceeds the {MAX_FRONTMATTER_BYTES}-byte safety limit"
        )

    try:
        for token in yaml.scan(source, Loader=UniqueKeySafeLoader):
            if isinstance(token, (AliasToken, AnchorToken)):
                raise FrontmatterError("YAML anchors and aliases are not allowed in frontmatter")
        payload = yaml.load(source, Loader=UniqueKeySafeLoader)
    except FrontmatterError:
        raise
    except yaml.YAMLError as exc:
        raise FrontmatterError(f"invalid YAML frontmatter: {exc}") from exc

    if not isinstance(payload, dict):
        raise FrontmatterError("YAML frontmatter must be a mapping")
    return payload


def discover_skill_files(root: Path) -> list[Path]:
    """Recursively discover SKILL.md files, including vendored skills."""
    discovered: list[Path] = []
    for directory, child_directories, filenames in os.walk(root, followlinks=False):
        child_directories[:] = sorted(
            name
            for name in child_directories
            if name not in PRUNED_DIRECTORY_NAMES
            and not (Path(directory) / name).is_symlink()
        )
        if "SKILL.md" in filenames:
            discovered.append(Path(directory) / "SKILL.md")
    return sorted(discovered, key=lambda path: path.relative_to(root).as_posix())


def _schema_for_path(schema: dict[str, Any], relative_path: str) -> dict[str, Any]:
    if relative_path in LEGACY_COMPATIBILITY_PATHS:
        return schema["$defs"]["legacyFrontmatter"]
    return schema


def validate_frontmatter(
    payload: dict[str, Any], schema: dict[str, Any], relative_path: str
) -> list[str]:
    """Return readable schema violations for one Skill's parsed frontmatter."""
    selected_schema = _schema_for_path(schema, relative_path)
    if selected_schema is not schema:
        # Keep the complete root $defs registry available to references used by
        # the legacy sub-schema (jsonschema resolves local refs from its root).
        selected_schema = {
            "$schema": schema.get("$schema"),
            "$defs": schema.get("$defs", {}),
            **selected_schema,
        }
    validator = Draft202012Validator(selected_schema)
    errors = sorted(
        validator.iter_errors(payload),
        key=lambda error: (list(map(str, error.absolute_path)), error.message),
    )
    violations: list[str] = []
    for error in errors:
        field = ".".join(str(part) for part in error.absolute_path) or "<frontmatter>"
        violations.append(f"{field}: {error.message}")
    return violations


def load_schema(schema_path: Path) -> dict[str, Any]:
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FrontmatterError(f"cannot load JSON Schema {schema_path}: {exc}") from exc
    try:
        Draft202012Validator.check_schema(schema)
    except Exception as exc:  # jsonschema exposes several concrete schema error types
        raise FrontmatterError(f"invalid JSON Schema {schema_path}: {exc}") from exc
    return schema


def validate_repository(root: Path, schema_path: Path) -> tuple[int, list[str]]:
    """Validate all discovered Skills and enforce globally unique Skill names."""
    try:
        schema = load_schema(schema_path)
    except FrontmatterError as exc:
        return 0, [str(exc)]

    skill_files = discover_skill_files(root)
    if not skill_files:
        return 0, [f"no SKILL.md files found under {root}"]

    violations: list[str] = []
    names: dict[str, str] = {}
    for path in skill_files:
        relative_path = path.relative_to(root).as_posix()
        try:
            payload = extract_frontmatter(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, FrontmatterError) as exc:
            violations.append(f"{relative_path}: {exc}")
            continue

        file_violations = validate_frontmatter(payload, schema, relative_path)
        violations.extend(
            f"{relative_path}: {message}" for message in file_violations
        )

        name = payload.get("name")
        if isinstance(name, str):
            previous = names.get(name)
            if previous is not None:
                violations.append(
                    f"{relative_path}: duplicate Skill name {name!r}; also declared by {previous}"
                )
            else:
                names[name] = relative_path

    return len(skill_files), violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate every repository SKILL.md frontmatter against the bounded JSON Schema."
    )
    parser.add_argument(
        "--root", type=Path, default=REPOSITORY_ROOT, help="repository root to scan"
    )
    parser.add_argument(
        "--schema", type=Path, default=DEFAULT_SCHEMA, help="frontmatter JSON Schema path"
    )
    args = parser.parse_args(argv)

    count, violations = validate_repository(args.root.resolve(), args.schema.resolve())
    if violations:
        print(f"Skill frontmatter validation failed ({len(violations)} issue(s), {count} file(s) scanned):")
        for violation in violations:
            print(f"- {violation}")
        return 1

    legacy_count = sum(
        1
        for path in discover_skill_files(args.root.resolve())
        if path.relative_to(args.root.resolve()).as_posix() in LEGACY_COMPATIBILITY_PATHS
    )
    print(
        f"Skill frontmatter validation passed: {count} SKILL.md file(s) scanned; "
        f"{legacy_count} existing path(s) used the temporary legacy compatibility schema."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
