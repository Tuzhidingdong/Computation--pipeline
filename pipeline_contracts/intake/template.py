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
_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]*$")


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


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"schema metadata is not JSON-compatible: {type(value).__name__}")


def _json_text(value: Any) -> str:
    return json.dumps(
        _jsonable(value), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


def _field_entries(schema_pack: Any) -> list[dict[str, Any]]:
    raw_fields = _get(schema_pack, "fields", "field_specs")
    if isinstance(raw_fields, Mapping):
        source = []
        names = (
            "field_path", "path", "type", "description", "description_zh", "unit",
            "allowed_values", "enum", "constraints", "validation", "items", "items_type",
            "scope_dimensions", "applicability", "applicability_predicate", "applies_when",
            "stage", "target_stage", "missing_behavior", "owner_confirmation_required",
            "evidence_policy", "object_schema", "object_schema_status", "schema",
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
        if any(not _PATH_SEGMENT.fullmatch(part) for part in parts):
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
                "constraints", "validation", "items", "items_type", "scope_dimensions",
                "applicability", "applicability_predicate", "applies_when", "stage", "target_stage",
                "missing_behavior", "owner_confirmation_required", "evidence_policy",
                "object_schema", "object_schema_status", "schema",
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
    if isinstance(root, Mapping) and path in root:
        return True, root[path]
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
    """Evaluate the versioned pack's declarative all/any predicate contract."""
    if isinstance(predicate, bool):
        return predicate
    if not isinstance(predicate, Mapping):
        raise ValueError("applicability predicates must use declarative mappings")

    if "all" in predicate or "any" in predicate:
        operator = "all" if "all" in predicate else "any"
        children = predicate[operator]
        if not isinstance(children, (list, tuple)):
            raise ValueError(f"applicability {operator} must be an array")
        values = [_predicate_value(item, task_context, project_profile) for item in children]
        if operator == "all":
            return False if False in values else (True if all(item is True for item in values) else None)
        return True if True in values else (False if all(item is False for item in values) else None)

    path = predicate.get("field_path", predicate.get("path", predicate.get("context_path")))
    operator = predicate.get("operator")
    if operator is None:
        operator = next(
            (name for name in ("equals", "not_equals", "in", "not_in", "exists", "not_exists")
             if name in predicate),
            None,
        )
    if not isinstance(path, str) or not path:
        raise ValueError("applicability predicate requires field_path")
    if path.startswith("task_context."):
        found, actual = _lookup_path(task_context, path[len("task_context."):])
    elif path.startswith("profile."):
        found, actual = _lookup_path(project_profile, path[len("profile."):])
    else:
        found, actual = _lookup_path(task_context, path)
        if not found:
            found, actual = _lookup_path(project_profile, path)

    if operator == "exists":
        return found
    if operator == "not_exists":
        return not found
    if not found:
        return None
    expected = predicate.get("value", predicate.get(operator))
    if operator == "equals":
        return actual == expected
    if operator == "not_equals":
        return actual != expected
    if operator == "in":
        return actual in expected if isinstance(expected, (list, tuple, set, frozenset)) else False
    if operator == "not_in":
        return actual not in expected if isinstance(expected, (list, tuple, set, frozenset)) else False
    raise ValueError(f"unsupported applicability operator: {operator!r}")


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


def _find_object_schema(schema_pack: Any, schema_id: str, schema_version: str) -> Any:
    schemas = _get(schema_pack, "object_schemas", default=())
    candidates = schemas.values() if isinstance(schemas, Mapping) else schemas
    for candidate in candidates or ():
        if (
            _get(candidate, "schema_id") == schema_id
            and _get(candidate, "schema_version") == schema_version
        ):
            return candidate
    return None


def _expand_object_schemas(
    fields: Sequence[dict[str, Any]], schema_pack: Any
) -> list[dict[str, Any]]:
    """Expand members only from the exact, separately versioned object schema."""
    expanded: list[dict[str, Any]] = []
    known_paths = {item["field_path"] for item in fields}

    for field in fields:
        field_type = field["type"]
        ref = field.get("object_schema")
        needs_object_schema = field_type == "object" or (
            field_type == "array" and _get(field, "items_type") == "object"
        )
        if not needs_object_schema:
            expanded.append(field)
            continue

        if not isinstance(ref, Mapping):
            raise ValueError(
                f"object field {field['field_path']!r} must declare object_schema status"
            )
        status = _get(ref, "status")
        if status == "unspecified":
            if set(ref) != {"status"}:
                raise ValueError(
                    f"unspecified object schema for {field['field_path']!r} must contain only status"
                )
            expanded.append(field)
            continue
        if status != "referenced":
            raise ValueError(
                f"unsupported object schema status {status!r} for {field['field_path']!r}"
            )
        if set(ref) != {"status", "schema_id", "schema_version"}:
            raise ValueError(
                f"referenced object schema for {field['field_path']!r} requires exact ID and version"
            )

        schema_id = _get(ref, "schema_id")
        schema_version = _get(ref, "schema_version")
        object_schema = _find_object_schema(schema_pack, str(schema_id), str(schema_version))
        if object_schema is None:
            raise ValueError(
                f"referenced object schema {schema_id!r}@{schema_version!r} is not present in the selected pack"
            )

        required = set(_get(object_schema, "required_fields", default=()) or ())
        members = _get(object_schema, "fields", default=()) or ()
        member_summaries: list[dict[str, Any]] = []
        for member in members:
            member_name = _get(member, "field_path")
            if not isinstance(member_name, str) or not member_name:
                raise ValueError(f"object schema {schema_id!r} contains an invalid member path")
            member_summaries.append({
                "field_path": member_name,
                "type": _get(member, "type"),
                "description": _get(member, "description"),
                "unit": _get(member, "unit"),
                "allowed_values": _get(member, "allowed_values"),
                "constraints": _get(member, "constraints"),
                "required": member_name in required,
            })
            if field_type != "object":
                continue
            child_path = f"{field['field_path']}.{member_name}"
            if child_path in known_paths:
                continue
            child = {
                "field_path": child_path,
                "type": _get(member, "type"),
                "description": _get(member, "description"),
                "unit": _get(member, "unit"),
                "allowed_values": _get(member, "allowed_values"),
                "constraints": _get(member, "constraints"),
                "scope_dimensions": field.get("scope_dimensions", ()),
                "stage": field.get("target_stage", field.get("stage")),
                "missing_behavior": field.get("missing_behavior", "pending"),
                "owner_confirmation_required": field.get("owner_confirmation_required"),
                "__required_object_member__": member_name in required,
            }
            expanded.append(child)
            known_paths.add(child_path)

        parent = dict(field)
        parent["__object_container__"] = field_type == "object" and bool(members)
        parent["__object_schema_summary__"] = {
            "schema_id": schema_id,
            "schema_version": schema_version,
            "label": _get(object_schema, "label"),
            "description": _get(object_schema, "description"),
            "required_fields": sorted(required),
            "members": member_summaries,
        }
        expanded.append(parent)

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
        item_type = _get(field, "items_type")
        if item_type is None:
            items = _get(field, "items", default={})
            item_type = _get(items, "type", default="value")
    else:
        item_type = None
    if item_type is not None:
        item_type = aliases.get(str(item_type).lower(), str(item_type).lower())
        item_placeholder = {
            "string": '"<string>"', "integer": "<integer>",
            "number": "<number>", "boolean": "<true-or-false>", "object": "<object>",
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
    stage = _get(field, "target_stage", "stage")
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
    items_type = _get(field, "items_type")
    if items_type:
        details.append(f"items_type={_comment(items_type)}")
    lines.append(f"{indent}{'; '.join(details)}")
    allowed = _get(field, "allowed_values", "enum")
    if allowed not in (None, "", [], ()):
        lines.append(f"{indent}Allowed values: {_json_text(allowed)}")
    constraints = _get(field, "constraints", "validation")
    if constraints not in (None, {}, []):
        lines.append(f"{indent}Constraints: {_json_text(constraints)}")
    evidence_policy = _get(field, "evidence_policy")
    if evidence_policy not in (None, {}, []):
        lines.append(f"{indent}Evidence policy: {_json_text(evidence_policy)}")
    if field.get("__required_object_member__") is not None:
        lines.append(
            f"{indent}required_object_member={str(bool(field['__required_object_member__'])).lower()}"
        )

    object_array = field["type"] == "array" and items_type == "object"
    if field["type"] in {"object", "dict", "mapping"} or object_array:
        schema_ref = _get(field, "object_schema", "schema")
        status = _get(
            field, "object_schema_status",
            default=_get(schema_ref, "status"),
        )
        if status:
            lines.append(f"{indent}object_schema_status={_comment(status)}")
        summary = field.get("__object_schema_summary__")
        if summary is not None:
            lines.append(f"{indent}Object schema definition: {_json_text(summary)}")
        elif schema_ref is not None:
            lines.append(f"{indent}Object schema reference preserved: {_json_text(schema_ref)}")
        if status in {"unspecified", "unspecified_pending", "unsupported", "pending"}:
            lines.append(f"{indent}Object members are intentionally unspecified; do not invent them.")
        elif status == "referenced" and summary is not None:
            lines.append(f"{indent}Only members from this exact schema ID/version are expanded.")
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
    applicable = _expand_object_schemas(applicable, schema_pack)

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
