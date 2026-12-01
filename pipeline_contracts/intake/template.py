"""Schema-driven, deterministic TOML Intake template rendering.

This module deliberately consumes the public Task Schema Pack contract by read-only
structural access. It does not import the schema registry, Project adapters, or
project-specific code.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

INTAKE_SCHEMA_VERSION = "1.0.0"
_RESERVED_ROOT_KEYS = {
    "intake_schema_version", "schema_pack_id", "schema_pack_version",
    "project_id", "profile_version",
}
_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


def _get(value: Any, *names: str, default: Any = None) -> Any:
    """Read a mapping key or an attribute without mutating the supplied object."""
    for name in names:
        if isinstance(value, Mapping) and name in value:
            return value[name]
        if value is not None and hasattr(value, name):
            return getattr(value, name)
    return default


def _toml_key(value: str) -> str:
    if _BARE_KEY.fullmatch(value):
        return value
    return json.dumps(value, ensure_ascii=False)


def _toml_path(parts: Sequence[str]) -> str:
    return ".".join(_toml_key(part) for part in parts)


def _comment(value: Any) -> str:
    """Return one line of safe comment text (including protection from newlines)."""
    text = str(value).replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return text.strip()


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _field_entries(schema_pack: Any) -> list[dict[str, Any]]:
    raw_fields = _get(schema_pack, "fields", "field_specs")
    if isinstance(raw_fields, Mapping):
        source = []
        names = (
            "field_path", "path", "type", "description", "description_zh", "unit",
            "allowed_values", "enum", "constraints", "validation", "items",
            "scope_dimensions", "applicability", "applicability_predicate", "applies_when",
            "stage", "missing_behavior", "owner_confirmation_required",
            "object_schema", "object_schema_status", "schema",
        )
        for path, spec in raw_fields.items():
            if isinstance(spec, Mapping):
                item = dict(spec)
            else:
                item = {name: getattr(spec, name) for name in names if hasattr(spec, name)}
            if not item:
                raise TypeError(f"schema field {path!r} must be a mapping or field-spec object")
            item.setdefault("field_path", str(path))
            source.append(item)
    elif isinstance(raw_fields, Sequence) and not isinstance(raw_fields, (str, bytes)):
        source = list(raw_fields)
    else:
        raise TypeError("schema_pack.fields must be a mapping or an iterable of field specs")

    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in source:
        path = _get(raw, "field_path", "path")
        if not isinstance(path, str) or not path.strip():
            raise ValueError("every schema field must declare a non-empty canonical field_path")
        path = path.strip()
        parts = path.split(".")
        if any(not part.strip() for part in parts):
            raise ValueError(f"invalid canonical field path: {path!r}")
        if len(parts) == 1 and parts[0] in _RESERVED_ROOT_KEYS:
            raise ValueError(f"schema field {path!r} collides with generic Intake metadata")
        if path in seen:
            raise ValueError(f"duplicate canonical field path: {path!r}")
        seen.add(path)
        if isinstance(raw, Mapping):
            item = dict(raw)
        else:
            names = (
                "type", "description", "description_zh", "unit", "allowed_values", "enum",
                "constraints", "validation", "items", "scope_dimensions", "applicability",
                "applicability_predicate", "applies_when", "stage", "missing_behavior",
                "owner_confirmation_required", "object_schema", "object_schema_status", "schema",
            )
            item = {name: getattr(raw, name) for name in names if hasattr(raw, name)}
        item["field_path"] = path
        field_type = _get(item, "type")
        if not isinstance(field_type, str) or not field_type.strip():
            raise ValueError(f"field {path!r} must declare a type")
        item["type"] = field_type.strip().lower()
        result.append(item)

    result.sort(key=lambda item: item["field_path"])
    _validate_path_tree(result)
    return result


def _validate_path_tree(fields: Sequence[Mapping[str, Any]]) -> None:
    """Reject scalar/object path collisions that cannot be represented in TOML."""
    types = {item["field_path"]: item["type"] for item in fields}
    for path in types:
        parts = path.split(".")
        for index in range(1, len(parts)):
            parent = ".".join(parts[:index])
            if parent in types and types[parent] not in {"object", "dict", "mapping"}:
                raise ValueError(
                    f"canonical path conflict: scalar field {parent!r} is a parent of {path!r}"
                )


def _lookup_path(root: Any, path: str) -> tuple[bool, Any]:
    current = root
    for part in path.split(".") if path else ():
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        elif current is not None and hasattr(current, part):
            current = getattr(current, part)
        else:
            return False, None
    return True, current


def _predicate_value(predicate: Any, task_context: Any, project_profile: Any) -> bool | None:
    """Evaluate a small declarative predicate language; never execute pack code."""
    if isinstance(predicate, bool):
        return predicate
    if not isinstance(predicate, Mapping):
        raise ValueError("applicability predicates must use booleans or declarative mappings")

    if "all" in predicate:
        values = [_predicate_value(item, task_context, project_profile) for item in predicate["all"]]
        return False if False in values else (True if all(item is True for item in values) else None)
    if "any" in predicate:
        values = [_predicate_value(item, task_context, project_profile) for item in predicate["any"]]
        return True if True in values else (False if all(item is False for item in values) else None)
    if "not" in predicate:
        value = _predicate_value(predicate["not"], task_context, project_profile)
        return None if value is None else not value

    path = predicate.get("path", predicate.get("context_path", predicate.get("field")))
    if not isinstance(path, str) or not path:
        raise ValueError("applicability predicate requires path/context_path")
    if path.startswith("task_context."):
        found, actual = _lookup_path(task_context, path[len("task_context."):])
    elif path.startswith("profile."):
        found, actual = _lookup_path(project_profile, path[len("profile."):])
    else:
        found, actual = _lookup_path(task_context, path)
        if not found:
            found, actual = _lookup_path(project_profile, path)
    if not found:
        return None

    operators = [name for name in ("equals", "not_equals", "in", "exists") if name in predicate]
    if len(operators) != 1:
        raise ValueError("applicability predicate must declare exactly one comparison operator")
    operator = operators[0]
    expected = predicate[operator]
    if operator == "equals":
        return actual == expected
    if operator == "not_equals":
        return actual != expected
    if operator == "in":
        return actual in expected if isinstance(expected, (list, tuple, set, frozenset)) else False
    return (actual is not None) == bool(expected)


def _is_applicable(field: Mapping[str, Any], task_context: Any, profile: Any) -> bool:
    predicate = _get(field, "applicability_predicate", "applies_when")
    applicability = _get(field, "applicability")
    if predicate is None and isinstance(applicability, bool):
        return applicability
    if predicate is None and isinstance(applicability, Mapping):
        predicate = applicability
    # A list/string here describes applicable scopes or tags, not a predicate.
    if predicate is None:
        return True
    return _predicate_value(predicate, task_context, profile) is True


def _expand_object_schemas(fields: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Expand only explicitly declared object members; retain pending schemas intact."""
    expanded: list[dict[str, Any]] = []
    known_paths = {item["field_path"] for item in fields}

    def add_children(parent_path: str, schema: Any) -> bool:
        properties = _get(schema, "properties")
        if not isinstance(properties, Mapping) or not properties:
            return False
        for name, raw_child in sorted(properties.items(), key=lambda pair: str(pair[0])):
            child_path = f"{parent_path}.{name}"
            if child_path in known_paths:
                continue
            if not isinstance(raw_child, Mapping):
                raise ValueError(f"object schema property {child_path!r} must be a mapping")
            child = dict(raw_child)
            child["field_path"] = child_path
            child.setdefault("description", child.get("description", ""))
            child.setdefault("type", "object" if "properties" in child else "string")
            expanded.append(child)
            known_paths.add(child_path)
            if child["type"] == "object":
                child_schema = child.get("object_schema", child.get("schema", child))
                add_children(child_path, child_schema)
        return True

    for field in fields:
        if field["type"] not in {"object", "dict", "mapping"}:
            expanded.append(field)
            continue
        schema = field.get("object_schema", field.get("schema"))
        if schema is None:
            expanded.append(field)
            continue
        had_properties = add_children(field["field_path"], schema)
        parent = dict(field)
        parent["__object_container__"] = had_properties
        expanded.append(parent)

    # Schema-derived children may have been appended before their parent. Sorting
    # restores a stable order while table emission handles parent-before-child.
    expanded.sort(key=lambda item: (item["field_path"].count("."), item["field_path"]))
    return expanded


def _type_label(field_type: str) -> str:
    return {
        "str": "string", "int": "integer", "float": "number",
        "bool": "boolean", "dict": "object", "mapping": "object",
        "string_array": "array[string]", "integer_array": "array[integer]",
        "number_array": "array[number]", "boolean_array": "array[boolean]",
    }.get(field_type, field_type)


def _placeholder(field: Mapping[str, Any]) -> str | None:
    field_type = field["type"]
    aliases = {"str": "string", "int": "integer", "float": "number", "bool": "boolean"}
    normal = aliases.get(field_type, field_type)
    if normal == "string":
        return '"<owner-provided string>"'
    if normal == "integer":
        return "<integer>"
    if normal == "number":
        return "<number>"
    if normal == "boolean":
        return "<true-or-false>"
    if field_type.endswith("_array"):
        item_type = field_type[:-6]
    elif normal == "array":
        items = _get(field, "items", default={})
        item_type = _get(items, "type", default="value")
    else:
        item_type = None
    if item_type is not None:
        item_type = aliases.get(str(item_type).lower(), str(item_type).lower())
        item_placeholder = {
            "string": '"<string>"', "integer": "<integer>",
            "number": "<number>", "boolean": "<true-or-false>",
        }.get(item_type, "<value>")
        return f"[{item_placeholder}, ...]"
    if normal == "object":
        return None
    raise ValueError(f"unsupported TOML field type {field_type!r} for {field['field_path']!r}")


def _field_comments(field: Mapping[str, Any], *, indent: str = "# ") -> list[str]:
    path = field["field_path"]
    field_type = _type_label(field["type"])
    lines: list[str] = []
    description = _get(field, "description") or _get(field, "description_zh")
    if description:
        lines.append(f"{indent}{_comment(description)}")
    details = [f"path={path}", f"type={field_type}"]
    unit = _get(field, "unit")
    if unit not in (None, ""):
        details.append(f"unit={_comment(unit)}")
    stage = _get(field, "stage")
    if stage not in (None, ""):
        details.append(f"stage={_comment(stage)}")
    missing = _get(field, "missing_behavior") or "pending"
    details.append(f"missing_behavior={_comment(missing)}")
    confirmation = _get(field, "owner_confirmation_required")
    if confirmation is not None:
        details.append(f"owner_confirmation_required={str(bool(confirmation)).lower()}")
    scope = _get(field, "scope_dimensions")
    if scope not in (None, "", []):
        details.append(f"scope_dimensions={_json_text(scope)}")
    lines.append(f"{indent}{'; '.join(details)}")
    allowed = _get(field, "allowed_values", "enum")
    if allowed is not None:
        lines.append(f"{indent}Allowed values: {_json_text(allowed)}")
    constraints = _get(field, "constraints", "validation")
    if constraints not in (None, {}, []):
        lines.append(f"{indent}Constraints: {_json_text(constraints)}")
    if field["type"] in {"object", "dict", "mapping"}:
        schema = _get(field, "object_schema", "schema")
        status = _get(field, "object_schema_status", default=_get(schema, "schema_status", "status"))
        if status:
            lines.append(f"{indent}object_schema_status={_comment(status)}")
        if schema is not None:
            # Keep the source schema visible without fabricating member definitions.
            compact = _json_text(schema)
            lines.append(f"{indent}Object schema preserved: {compact}")
        elif status in {"unspecified_pending", "unsupported", "pending"}:
            lines.append(f"{indent}Object members are intentionally unspecified; do not invent them.")
        else:
            lines.append(f"{indent}Object members are not defined; keep this field pending.")
    return lines


def _profile_metadata(project_profile: Any, task_context: Any) -> tuple[str | None, str | None]:
    profile_project = _get(project_profile, "project_id")
    context_project = _get(task_context, "project_id")
    if profile_project and context_project and profile_project != context_project:
        raise ValueError("task_context.project_id conflicts with project_profile.project_id")
    project_id = profile_project or context_project
    profile_version = _get(
        project_profile, "profile_version", "version", "schema_version"
    )
    return (
        str(project_id) if project_id not in (None, "") else None,
        str(profile_version) if profile_version not in (None, "") else None,
    )


def generate_intake_template(
    *,
    schema_pack: Any,
    project_profile: Any = None,
    task_context: Any = None,
) -> str:
    """Render a task-specific, comment-only TOML template from a schema pack.

    Project Profile values are used only for applicability/context and the explicit
    project/profile identity pointers. They are never copied into owner data fields.
    """
    pack_id = _get(schema_pack, "schema_pack_id", "id")
    pack_version = _get(schema_pack, "schema_pack_version", "version")
    if not isinstance(pack_id, str) or not pack_id.strip():
        raise ValueError("schema_pack must declare schema_pack_id")
    if not isinstance(pack_version, str) or not pack_version.strip():
        raise ValueError("schema_pack must declare schema_pack_version")

    project_id, profile_version = _profile_metadata(project_profile, task_context)
    fields = _field_entries(schema_pack)
    applicable = [
        field for field in fields
        if _is_applicable(field, task_context, project_profile)
    ]
    applicable = _expand_object_schemas(applicable)

    lines = [
        "# Generated computational Intake template. Edit only from owner-confirmed sources.",
        "# This file is TOML; commented placeholders are guidance, not values or defaults.",
        "# Never infer missing facts. Leave unsupported, contradictory or pending items explicit.",
        "",
        "# Generic Intake metadata (separate from the selected Task Schema Pack fields).",
        f"intake_schema_version = {json.dumps(INTAKE_SCHEMA_VERSION)}",
        f"schema_pack_id = {json.dumps(pack_id)}",
        f"schema_pack_version = {json.dumps(pack_version)}",
    ]
    if project_id:
        lines.append(f"project_id = {json.dumps(project_id)}")
    else:
        lines.append("# project_id = \"<project-id; omit when the task has no project identity>\"")
    if profile_version:
        lines.append(f"profile_version = {json.dumps(profile_version)}")
    else:
        lines.append("# profile_version = \"<separately versioned Project Profile; omit when absent>\"")

    lines.extend([
        "",
        "# Profile values remain in the separately versioned Project Profile with their",
        "# original provenance. No Profile fact is copied into an owner-populated field.",
        "# The identity/version pointers above do not assert owner confirmation.",
        "",
        "# Pack-specific fields follow. Only fields applicable to this task are rendered.",
        "# TOML typing: strings use double quotes; integers/numbers are unquoted; booleans",
        "# are true/false; arrays use [item, ...]; nested objects use TOML tables.",
        "# Every value placeholder below is a comment. Replace it with a source-backed value",
        "# and uncomment only after checking the declared type, unit, scope and allowed values.",
        "",
    ])

    root_fields: list[dict[str, Any]] = []
    table_fields: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    table_paths: set[tuple[str, ...]] = set()
    for field in applicable:
        parts = tuple(field["field_path"].split("."))
        is_object = field["type"] in {"object", "dict", "mapping"}
        if is_object:
            # An object is represented by a table, including a root-level object.
            table_paths.add(parts)
            table_fields.setdefault(parts, []).append(field)
        elif len(parts) == 1:
            root_fields.append(field)
        else:
            parent = parts[:-1]
            table_fields.setdefault(parent, []).append(field)
            table_paths.add(parent)
        # TOML creates intermediate parent tables implicitly. Explicitly listing
        # them in parent-first order makes the resulting layout predictable.
        for index in range(1, len(parts)):
            table_paths.add(parts[:index])
            table_fields.setdefault(parts[:index], [])

    for field in root_fields:
        lines.extend(_field_comments(field))
        placeholder = _placeholder(field)
        if placeholder is not None:
            lines.append(f"# {_toml_key(field['field_path'])} = {placeholder}")
        lines.append("")

    for table_path in sorted(table_paths, key=lambda item: (len(item), item)):
        lines.append(f"[{_toml_path(table_path)}]")
        for field in sorted(table_fields.get(table_path, []), key=lambda item: item["field_path"]):
            lines.extend(_field_comments(field))
            if field["type"] in {"object", "dict", "mapping"}:
                if field.get("__object_container__"):
                    lines.append("# Object members are listed only when explicitly defined by the pack.")
                else:
                    lines.append("# Object value intentionally remains empty/pending until its member schema is defined.")
            else:
                placeholder = _placeholder(field)
                if placeholder is not None:
                    lines.append(f"# {_toml_key(field['field_path'].split('.')[-1])} = {placeholder}")
            lines.append("")

    lines.extend([
        "# Source evidence: retain the original source, SHA-256, locator (page/line/table/",
        "# cell or equivalent) and extraction uncertainty. Do not invent EvidenceRefs or hashes.",
        "# DecisionRecords are independent owner choices: a populated field is not approval.",
        "# A confirmed decision requires its own actor, rationale and valid evidence references.",
        "# Pending, rejected, contradictory and inapplicable states must remain distinguishable.",
        "",
    ])
    return "\n".join(lines).rstrip() + "\n"


__all__ = ["INTAKE_SCHEMA_VERSION", "generate_intake_template"]
