"""Deterministic structural and value validation for Task Schema Packs."""
from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any


SUPPORTED_TYPES = frozenset({
    "string", "integer", "number", "boolean", "object", "array",
    "string_array", "integer_array", "number_array", "boolean_array",
})
SCALAR_TYPES = frozenset({"string", "integer", "number", "boolean"})
MISSING_BEHAVIORS = frozenset({
    "input_error", "pending", "stage_blocker", "optional", "omit",
})
PREDICATE_OPERATORS = frozenset({
    "equals", "not_equals", "in", "not_in", "exists", "not_exists",
})
_VERSION_RE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")
_PACK_ID_RE = re.compile(r"[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*\Z")
_TOKEN_RE = re.compile(r"[a-z][a-z0-9_.-]*\Z")
_FIELD_PATH_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_][A-Za-z0-9_-]*)*\Z")
_FIELD_ID_RE = re.compile(r"[a-z][a-z0-9_-]*\Z")
_MEMBER_PATH_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*\Z")

_TOP_LEVEL_KEYS = {
    "schema_format_version", "schema_pack_id", "schema_pack_version",
    "label", "description", "scope_dimensions", "fields", "object_schemas",
}
_TOP_LEVEL_REQUIRED = (
    "schema_format_version", "schema_pack_id", "schema_pack_version",
    "label", "description", "scope_dimensions", "fields", "object_schemas",
)
_FIELD_KEYS = {
    "field_path", "field_id", "type", "description", "unit", "allowed_values",
    "constraints", "scope_dimensions", "applicability", "target_stage",
    "missing_behavior", "owner_confirmation_required", "evidence_policy",
    "items", "object_schema",
}
_FIELD_REQUIRED = (
    "field_path", "type", "description", "unit", "scope_dimensions",
    "applicability", "target_stage", "missing_behavior",
    "owner_confirmation_required", "evidence_policy",
)
_MEMBER_KEYS = {
    "field_path", "type", "description", "unit", "allowed_values", "constraints",
    "items",
}
_MEMBER_REQUIRED = ("field_path", "type", "description", "unit")
_CONSTRAINT_KEYS = {
    "minimum", "maximum", "min_length", "max_length",
    "min_items", "max_items", "min_properties", "max_properties",
}
_OBJECT_SCHEMA_KEYS = {
    "schema_id", "schema_version", "label", "description",
    "fields", "required_fields",
}
_EVIDENCE_POLICY_KEYS = {"required", "locator_required", "accepted_sources"}
_SCALAR_BY_ARRAY_TYPE = {
    "string_array": "string",
    "integer_array": "integer",
    "number_array": "number",
    "boolean_array": "boolean",
}


def _nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _json_scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _matches_scalar_type(value: Any, type_name: str) -> bool:
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return (
            isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value)
        )
    if type_name == "boolean":
        return isinstance(value, bool)
    return False


def _valid_identifier_list(
    value: Any, location: str, errors: list[str], *, allowed: set[str] | None = None,
    require_nonempty: bool = False,
) -> tuple[str, ...]:
    if not isinstance(value, list):
        errors.append(f"{location}: must be an array of identifiers")
        return ()
    if require_nonempty and not value:
        errors.append(f"{location}: must contain at least one identifier")
    seen: set[str] = set()
    result: list[str] = []
    for index, item in enumerate(value):
        item_location = f"{location}/{index}"
        if not _nonempty_string(item) or not _TOKEN_RE.fullmatch(item):
            errors.append(f"{item_location}: must be a lowercase identifier token")
            continue
        if item in seen:
            errors.append(f"{item_location}: duplicate identifier {item!r}")
        else:
            seen.add(item)
        if allowed is not None and item not in allowed:
            errors.append(f"{item_location}: scope dimension {item!r} is not declared by the pack")
        result.append(item)
    return tuple(result)


def _validate_constraints(
    constraints: Any, type_name: str, location: str, errors: list[str]
) -> None:
    if not isinstance(constraints, Mapping):
        errors.append(f"{location}: constraints must be an object")
        return
    unknown = sorted(set(constraints) - _CONSTRAINT_KEYS)
    for key in unknown:
        errors.append(f"{location}: unsupported constraint {key!r}")

    if type_name in {"integer", "number"}:
        allowed = {"minimum", "maximum"}
    elif type_name == "string":
        allowed = {"min_length", "max_length"}
    elif type_name == "object":
        allowed = {"min_properties", "max_properties"}
    elif type_name == "array" or type_name in _SCALAR_BY_ARRAY_TYPE:
        allowed = {"min_items", "max_items"}
    else:
        allowed = set()
    for key in sorted(set(constraints) & _CONSTRAINT_KEYS - allowed):
        errors.append(f"{location}: constraint {key!r} is incompatible with type {type_name!r}")

    numeric_keys = {"minimum", "maximum"} & set(constraints)
    for key in sorted(numeric_keys):
        value = constraints[key]
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
            errors.append(f"{location}/{key}: must be a finite number")
    if "minimum" in constraints and "maximum" in constraints:
        low, high = constraints["minimum"], constraints["maximum"]
        if (
            isinstance(low, (int, float)) and not isinstance(low, bool)
            and isinstance(high, (int, float)) and not isinstance(high, bool)
            and low > high
        ):
            errors.append(f"{location}: minimum must not exceed maximum")

    for key in sorted({"min_length", "max_length", "min_items", "max_items",
                       "min_properties", "max_properties"} & set(constraints)):
        value = constraints[key]
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            errors.append(f"{location}/{key}: must be a non-negative integer")
    for low_key, high_key in (
        ("min_length", "max_length"), ("min_items", "max_items"),
        ("min_properties", "max_properties"),
    ):
        if low_key in constraints and high_key in constraints:
            low, high = constraints[low_key], constraints[high_key]
            if (
                isinstance(low, int) and not isinstance(low, bool)
                and isinstance(high, int) and not isinstance(high, bool)
                and low > high
            ):
                errors.append(f"{location}: {low_key} must not exceed {high_key}")


def _validate_allowed_values(
    item: Mapping[str, Any], type_name: str, location: str, errors: list[str]
) -> None:
    if "allowed_values" not in item or item["allowed_values"] is None:
        return
    values = item["allowed_values"]
    if not isinstance(values, list) or not values:
        errors.append(f"{location}/allowed_values: must be a non-empty array or null")
        return
    if type_name not in SCALAR_TYPES:
        errors.append(f"{location}/allowed_values: enums are supported only for scalar fields")
        return
    seen: set[tuple[str, str]] = set()
    for index, value in enumerate(values):
        value_location = f"{location}/allowed_values/{index}"
        if not _matches_scalar_type(value, type_name):
            errors.append(f"{value_location}: value does not match field type {type_name!r}")
            continue
        marker = (type(value).__name__, repr(value))
        if marker in seen:
            errors.append(f"{value_location}: duplicate enum value")
        seen.add(marker)


def _validate_unit(item: Mapping[str, Any], location: str, errors: list[str]) -> None:
    unit = item.get("unit")
    if unit is not None:
        if (
            not _nonempty_string(unit) or len(unit) > 64
            or any(ord(char) < 32 for char in unit)
        ):
            errors.append(f"{location}/unit: must be null or a trimmed non-empty unit string of at most 64 characters")


def _validate_items(
    item: Mapping[str, Any], type_name: str, location: str, errors: list[str]
) -> str | None:
    if type_name == "array":
        items = item.get("items")
        if not isinstance(items, Mapping) or set(items) != {"type"}:
            errors.append(f"{location}/items: array fields require an object containing only type")
            return None
        item_type = items.get("type")
        if not isinstance(item_type, str) or item_type not in SCALAR_TYPES | {"object"}:
            errors.append(f"{location}/items/type: unsupported array item type {item_type!r}")
            return None
        return item_type
    if "items" in item:
        errors.append(f"{location}/items: is permitted only when type is 'array'")
    return _SCALAR_BY_ARRAY_TYPE.get(type_name)


def _needs_object_schema(type_name: str, items_type: str | None) -> bool:
    return type_name == "object" or (type_name == "array" and items_type == "object")


def _validate_object_schema_ref(
    item: Mapping[str, Any], needs_ref: bool, location: str, errors: list[str]
) -> Mapping[str, Any] | None:
    if not needs_ref:
        if "object_schema" in item:
            errors.append(f"{location}/object_schema: is permitted only for object fields or object arrays")
        return None
    ref = item.get("object_schema")
    if not isinstance(ref, Mapping):
        errors.append(f"{location}/object_schema: object fields require an explicit schema state")
        return None
    status = ref.get("status")
    if status == "unspecified":
        if set(ref) != {"status"}:
            errors.append(f"{location}/object_schema: unspecified state must contain only status")
        return ref
    if status == "referenced":
        if set(ref) != {"status", "schema_id", "schema_version"}:
            errors.append(f"{location}/object_schema: referenced state requires schema_id and schema_version only")
        if not _nonempty_string(ref.get("schema_id")) or not _TOKEN_RE.fullmatch(str(ref.get("schema_id", ""))):
            errors.append(f"{location}/object_schema/schema_id: must be a lowercase identifier token")
        if not _nonempty_string(ref.get("schema_version")) or not _VERSION_RE.fullmatch(str(ref.get("schema_version", ""))):
            errors.append(f"{location}/object_schema/schema_version: must be MAJOR.MINOR.PATCH")
        return ref
    errors.append(f"{location}/object_schema/status: must be 'unspecified' or 'referenced'")
    return ref


def _validate_applicability_shape(
    applicability: Any, location: str, errors: list[str]
) -> list[Mapping[str, Any]]:
    if not isinstance(applicability, Mapping) or len(applicability) != 1:
        errors.append(f"{location}: must contain exactly one of 'all' or 'any'")
        return []
    key = next(iter(applicability))
    if key not in {"all", "any"}:
        errors.append(f"{location}: operator must be 'all' or 'any'")
        return []
    predicates = applicability[key]
    if not isinstance(predicates, list):
        errors.append(f"{location}/{key}: must be an array")
        return []
    if key == "any" and not predicates:
        errors.append(f"{location}/any: must contain at least one predicate")
    result: list[Mapping[str, Any]] = []
    for index, predicate in enumerate(predicates):
        predicate_location = f"{location}/{key}/{index}"
        if not isinstance(predicate, Mapping):
            errors.append(f"{predicate_location}: must be an object")
            continue
        op = predicate.get("operator")
        expected_keys = {"field_path", "operator"}
        if isinstance(op, str) and op in {"exists", "not_exists"}:
            if set(predicate) != expected_keys:
                errors.append(f"{predicate_location}: exists predicates require field_path and operator only")
        else:
            if set(predicate) != expected_keys | {"value"}:
                errors.append(f"{predicate_location}: comparison predicates require field_path, operator and value")
        path = predicate.get("field_path")
        if not _nonempty_string(path) or not _FIELD_PATH_RE.fullmatch(str(path)):
            errors.append(f"{predicate_location}/field_path: must be a canonical field path")
        if not isinstance(op, str) or op not in PREDICATE_OPERATORS:
            errors.append(f"{predicate_location}/operator: unsupported applicability operator {op!r}")
        if isinstance(op, str) and op in {"in", "not_in"}:
            value = predicate.get("value")
            if not isinstance(value, list) or not value or any(not _json_scalar(v) for v in value):
                errors.append(f"{predicate_location}/value: in/not_in requires a non-empty array of scalar values")
        elif (not isinstance(op, str) or op not in {"exists", "not_exists"}) and "value" in predicate:
            if not _json_scalar(predicate["value"]):
                errors.append(f"{predicate_location}/value: must be a JSON scalar")
        result.append(predicate)
    return result


def _validate_field_definition(
    item: Any, location: str, pack_scopes: set[str], errors: list[str],
    *, object_member: bool = False,
) -> dict[str, Any] | None:
    if not isinstance(item, Mapping):
        errors.append(f"{location}: field definition must be an object")
        return None
    keys = _MEMBER_KEYS if object_member else _FIELD_KEYS
    required = _MEMBER_REQUIRED if object_member else _FIELD_REQUIRED
    for key in sorted(set(item) - keys):
        errors.append(f"{location}: unsupported property {key!r}")
    for key in required:
        if key not in item:
            errors.append(f"{location}: required metadata {key!r} is missing")

    path = item.get("field_path")
    path_pattern = _MEMBER_PATH_RE if object_member else _FIELD_PATH_RE
    if not _nonempty_string(path) or not path_pattern.fullmatch(str(path)):
        errors.append(f"{location}/field_path: must be a canonical field path")
        path = None

    field_id = item.get("field_id")
    if not object_member and field_id is not None and (
        not _nonempty_string(field_id) or not _FIELD_ID_RE.fullmatch(str(field_id))
    ):
        errors.append(f"{location}/field_id: must be a lowercase stable identifier")

    type_name = item.get("type")
    if not isinstance(type_name, str) or type_name not in SUPPORTED_TYPES:
        errors.append(f"{location}/type: unsupported field type {type_name!r}")
        type_name = None
    if object_member and type_name == "object":
        errors.append(f"{location}/type: nested object members are not supported by this schema format")

    if not _nonempty_string(item.get("description")):
        errors.append(f"{location}/description: must be a trimmed non-empty string")
    if "unit" in item:
        _validate_unit(item, location, errors)

    if not object_member:
        scopes = _valid_identifier_list(
            item.get("scope_dimensions"), f"{location}/scope_dimensions", errors,
            allowed=pack_scopes,
        )
    else:
        scopes = ()

    if object_member:
        if type_name is not None and type_name not in SCALAR_TYPES:
            errors.append(f"{location}/type: object member types must be scalar, got {type_name!r}")
        items_type = _validate_items(item, type_name or "", location, errors)
    else:
        items_type = _validate_items(item, type_name or "", location, errors)

    if "allowed_values" in item:
        _validate_allowed_values(item, type_name or "", location, errors)
    if "constraints" in item:
        _validate_constraints(item["constraints"], type_name or "", f"{location}/constraints", errors)

    object_ref = None
    if not object_member:
        _validate_applicability_shape(
            item.get("applicability"), f"{location}/applicability", errors
        )
        stage = item.get("target_stage")
        if not _nonempty_string(stage) or not _TOKEN_RE.fullmatch(str(stage)):
            errors.append(f"{location}/target_stage: must be a lowercase stage identifier")
        missing = item.get("missing_behavior")
        if not isinstance(missing, str) or missing not in MISSING_BEHAVIORS:
            errors.append(f"{location}/missing_behavior: unsupported behavior {missing!r}")
        if not isinstance(item.get("owner_confirmation_required"), bool):
            errors.append(f"{location}/owner_confirmation_required: must be boolean")
        policy = item.get("evidence_policy")
        if not isinstance(policy, Mapping):
            errors.append(f"{location}/evidence_policy: must be an object")
        else:
            for key in sorted(set(policy) - _EVIDENCE_POLICY_KEYS):
                errors.append(f"{location}/evidence_policy: unsupported property {key!r}")
            for key in ("required", "accepted_sources"):
                if key not in policy:
                    errors.append(f"{location}/evidence_policy: required property {key!r} is missing")
            if "required" in policy and not isinstance(policy["required"], bool):
                errors.append(f"{location}/evidence_policy/required: must be boolean")
            if "locator_required" in policy and not isinstance(policy["locator_required"], bool):
                errors.append(f"{location}/evidence_policy/locator_required: must be boolean")
            sources = _valid_identifier_list(
                policy.get("accepted_sources"), f"{location}/evidence_policy/accepted_sources",
                errors, require_nonempty=policy.get("required") is True,
            )
        needs_ref = _needs_object_schema(type_name or "", items_type)
        object_ref = _validate_object_schema_ref(item, needs_ref, location, errors)
    else:
        if _needs_object_schema(type_name or "", items_type):
            errors.append(f"{location}/object_schema: object member schemas cannot nest object references")

    return {
        "field_path": path,
        "field_id": field_id if isinstance(field_id, str) else None,
        "type": type_name,
        "items_type": items_type,
        "object_schema": object_ref,
        "applicability": item.get("applicability") if not object_member else None,
    }


def _validate_predicate_references(
    predicates: list[Mapping[str, Any]], source_path: str,
    field_index: Mapping[str, Mapping[str, Any]], location: str, errors: list[str],
) -> None:
    for index, predicate in enumerate(predicates):
        predicate_location = f"{location}/{index}"
        target_path = predicate.get("field_path")
        if not isinstance(target_path, str) or target_path not in field_index:
            errors.append(f"{predicate_location}: unknown applicability field path {target_path!r}")
            continue
        if target_path == source_path:
            errors.append(f"{predicate_location}: applicability cannot reference its own field")
            continue
        op = predicate.get("operator")
        target_type = field_index[target_path].get("type")
        if isinstance(op, str) and op in {"exists", "not_exists"}:
            continue
        if target_type not in SCALAR_TYPES:
            errors.append(f"{predicate_location}: comparison predicates require a scalar referenced field")
            continue
        value = predicate.get("value")
        values = value if isinstance(op, str) and op in {"in", "not_in"} and isinstance(value, list) else [value]
        for value_index, candidate in enumerate(values):
            if not _matches_scalar_type(candidate, target_type):
                errors.append(
                    f"{predicate_location}/value/{value_index}: value does not match referenced field type {target_type!r}"
                )


def _validate_object_schemas(document: Mapping[str, Any], errors: list[str]) -> dict[tuple[str, str], Mapping[str, Any]]:
    raw_schemas = document.get("object_schemas")
    if not isinstance(raw_schemas, list):
        errors.append("/object_schemas: must be an array")
        return {}
    index: dict[tuple[str, str], Mapping[str, Any]] = {}
    ids: dict[str, set[str]] = {}
    for schema_index, schema in enumerate(raw_schemas):
        location = f"/object_schemas/{schema_index}"
        if not isinstance(schema, Mapping):
            errors.append(f"{location}: object schema definition must be an object")
            continue
        for key in sorted(set(schema) - _OBJECT_SCHEMA_KEYS):
            errors.append(f"{location}: unsupported property {key!r}")
        for key in ("schema_id", "schema_version", "label", "description", "fields"):
            if key not in schema:
                errors.append(f"{location}: required metadata {key!r} is missing")
        schema_id = schema.get("schema_id")
        version = schema.get("schema_version")
        if not _nonempty_string(schema_id) or not _TOKEN_RE.fullmatch(str(schema_id)):
            errors.append(f"{location}/schema_id: must be a lowercase identifier token")
        if not _nonempty_string(version) or not _VERSION_RE.fullmatch(str(version)):
            errors.append(f"{location}/schema_version: must be MAJOR.MINOR.PATCH")
        if not _nonempty_string(schema.get("label")):
            errors.append(f"{location}/label: must be a trimmed non-empty string")
        if not _nonempty_string(schema.get("description")):
            errors.append(f"{location}/description: must be a trimmed non-empty string")
        if not isinstance(schema.get("fields"), list) or not schema.get("fields"):
            errors.append(f"{location}/fields: must be a non-empty array")
            raw_members = []
        else:
            raw_members = schema["fields"]
        member_paths: set[str] = set()
        for member_index, member in enumerate(raw_members):
            member_location = f"{location}/fields/{member_index}"
            info = _validate_field_definition(
                member, member_location, set(), errors, object_member=True
            )
            if info and info.get("field_path"):
                member_path = info["field_path"]
                if member_path in member_paths:
                    errors.append(f"{member_location}/field_path: duplicate object member path {member_path!r}")
                member_paths.add(member_path)
        required_fields = schema.get("required_fields", [])
        if not isinstance(required_fields, list):
            errors.append(f"{location}/required_fields: must be an array")
        else:
            seen_required: set[str] = set()
            for required_index, required_path in enumerate(required_fields):
                if not _nonempty_string(required_path) or not _MEMBER_PATH_RE.fullmatch(str(required_path)):
                    errors.append(f"{location}/required_fields/{required_index}: must be an object member path")
                    continue
                if required_path in seen_required:
                    errors.append(f"{location}/required_fields/{required_index}: duplicate required member")
                seen_required.add(required_path)
                if not isinstance(required_path, str) or required_path not in member_paths:
                    errors.append(f"{location}/required_fields/{required_index}: unknown object member {required_path!r}")
        if (
            _nonempty_string(schema_id) and _TOKEN_RE.fullmatch(str(schema_id))
            and _nonempty_string(version) and _VERSION_RE.fullmatch(str(version))
        ):
            key = (schema_id, version)
            if key in index:
                errors.append(f"{location}: duplicate object schema {schema_id}@{version}")
            else:
                index[key] = schema
            ids.setdefault(schema_id, set()).add(version)
    return index


def validate_schema_pack(document: Any) -> tuple[str, ...]:
    """Return stable structural validation errors; an empty tuple means valid.

    This validator intentionally accepts JSON data only. It rejects executable
    expressions, undeclared metadata and unknown schema types rather than interpreting them.
    """
    if not isinstance(document, Mapping):
        return ("/: root value must be a JSON object",)
    errors: list[str] = []
    for key in sorted(set(document) - _TOP_LEVEL_KEYS):
        errors.append(f"/: unsupported property {key!r}")
    for key in _TOP_LEVEL_REQUIRED:
        if key not in document:
            errors.append(f"/: required metadata {key!r} is missing")

    if document.get("schema_format_version") != "1.0.0":
        errors.append("/schema_format_version: only schema format 1.0.0 is supported")
    pack_id = document.get("schema_pack_id")
    if not _nonempty_string(pack_id) or not _PACK_ID_RE.fullmatch(str(pack_id)):
        errors.append("/schema_pack_id: must be a lowercase reverse-domain-style identifier")
    pack_version = document.get("schema_pack_version")
    if not _nonempty_string(pack_version) or not _VERSION_RE.fullmatch(str(pack_version)):
        errors.append("/schema_pack_version: must be MAJOR.MINOR.PATCH")
    for key in ("label", "description"):
        if not _nonempty_string(document.get(key)):
            errors.append(f"/{key}: must be a trimmed non-empty string")

    pack_scopes = set(_valid_identifier_list(
        document.get("scope_dimensions"), "/scope_dimensions", errors
    ))
    raw_fields = document.get("fields")
    if not isinstance(raw_fields, list) or not raw_fields:
        errors.append("/fields: must be a non-empty array")
        raw_fields = []

    field_index: dict[str, Mapping[str, Any]] = {}
    field_ids: set[str] = set()
    infos: list[tuple[str, Mapping[str, Any], dict[str, Any]]] = []
    for index, raw_field in enumerate(raw_fields):
        location = f"/fields/{index}"
        info = _validate_field_definition(raw_field, location, pack_scopes, errors)
        if info is None:
            continue
        path = info.get("field_path")
        if path:
            if path in field_index:
                errors.append(f"{location}/field_path: duplicate canonical field path {path!r}")
            else:
                field_index[path] = raw_field
                infos.append((path, raw_field, info))
        field_id = info.get("field_id")
        if field_id:
            if field_id in field_ids:
                errors.append(f"{location}/field_id: duplicate field ID {field_id!r}")
            field_ids.add(field_id)

    for path, raw_field, _info in infos:
        applicability = raw_field.get("applicability", {})
        if isinstance(applicability, Mapping):
            predicates = next(iter(applicability.values()), [])
            if isinstance(predicates, list):
                _validate_predicate_references(
                    [item for item in predicates if isinstance(item, Mapping)],
                    path, field_index, f"/fields/{path}/applicability", errors,
                )

    object_index = _validate_object_schemas(document, errors)
    for index, (_path, _raw_field, info) in enumerate(infos):
        ref = info.get("object_schema")
        if not isinstance(ref, Mapping) or ref.get("status") != "referenced":
            continue
        schema_id, version = ref.get("schema_id"), ref.get("schema_version")
        if not isinstance(schema_id, str) or not isinstance(version, str):
            continue
        if (schema_id, version) not in object_index:
            available = sorted(v for key, v in object_index if key == schema_id)
            if available:
                errors.append(
                    f"/fields/{index}/object_schema: incompatible object schema version "
                    f"{schema_id}@{version}; available versions: {', '.join(available)}"
                )
            else:
                errors.append(
                    f"/fields/{index}/object_schema: unknown object schema reference {schema_id}@{version}"
                )
    return tuple(errors)


def _value_matches(value: Any, type_name: str, items_type: str | None = None) -> bool:
    if type_name in SCALAR_TYPES:
        return _matches_scalar_type(value, type_name)
    if type_name == "object":
        return isinstance(value, Mapping)
    if type_name == "array":
        return isinstance(value, list) and items_type is not None and all(
            _value_matches(item, items_type) for item in value
        )
    if type_name in _SCALAR_BY_ARRAY_TYPE:
        scalar_type = _SCALAR_BY_ARRAY_TYPE[type_name]
        return isinstance(value, list) and all(_matches_scalar_type(item, scalar_type) for item in value)
    return False


def _values_equal(left: Any, right: Any) -> bool:
    if isinstance(left, (int, float)) and not isinstance(left, bool) and isinstance(right, (int, float)) and not isinstance(right, bool):
        return left == right
    return type(left) is type(right) and left == right


def _validate_constraints_for_value(
    field_path: str, value: Any, type_name: str, constraints: Mapping[str, Any]
) -> list[str]:
    errors: list[str] = []
    checks: tuple[tuple[str, bool, str], ...]
    if type_name in {"integer", "number"}:
        checks = (
            ("minimum", value >= constraints["minimum"] if "minimum" in constraints else True,
             f"value must be >= {constraints.get('minimum')}"),
            ("maximum", value <= constraints["maximum"] if "maximum" in constraints else True,
             f"value must be <= {constraints.get('maximum')}"),
        )
    elif type_name == "string":
        checks = (
            ("min_length", len(value) >= constraints["min_length"] if "min_length" in constraints else True,
             f"length must be >= {constraints.get('min_length')}"),
            ("max_length", len(value) <= constraints["max_length"] if "max_length" in constraints else True,
             f"length must be <= {constraints.get('max_length')}"),
        )
    elif type_name == "object":
        checks = (
            ("min_properties", len(value) >= constraints["min_properties"] if "min_properties" in constraints else True,
             f"property count must be >= {constraints.get('min_properties')}"),
            ("max_properties", len(value) <= constraints["max_properties"] if "max_properties" in constraints else True,
             f"property count must be <= {constraints.get('max_properties')}"),
        )
    elif type_name == "array" or type_name in _SCALAR_BY_ARRAY_TYPE:
        checks = (
            ("min_items", len(value) >= constraints["min_items"] if "min_items" in constraints else True,
             f"item count must be >= {constraints.get('min_items')}"),
            ("max_items", len(value) <= constraints["max_items"] if "max_items" in constraints else True,
             f"item count must be <= {constraints.get('max_items')}"),
        )
    else:
        checks = ()
    for key, passed, message in checks:
        if key in constraints and not passed:
            errors.append(f"{field_path}: {message}")
    return errors


def _validate_member_value(member: Any, value: Any, location: str) -> list[str]:
    errors: list[str] = []
    if not _value_matches(value, member.type, None):
        errors.append(f"{location}: expected {member.type}")
        return errors
    if member.allowed_values and not any(_values_equal(value, item) for item in member.allowed_values):
        errors.append(f"{location}: value must be one of the declared allowed_values")
    errors.extend(_validate_constraints_for_value(location, value, member.type, member.constraints))
    return errors


def validate_field_value(pack: Any, field_path: str, value: Any) -> tuple[str, ...]:
    """Validate one provided value against its field type, enum, constraints and object schema."""
    if not isinstance(field_path, str):
        return ("field_path: must be a string",)
    field_spec = pack.get_field_spec(field_path) if hasattr(pack, "get_field_spec") else None
    if field_spec is None:
        return (f"{field_path}: unknown field path",)
    if not _value_matches(value, field_spec.type, field_spec.items_type):
        expected = field_spec.type
        if field_spec.type == "array" and field_spec.items_type:
            expected = f"array[{field_spec.items_type}]"
        return (f"{field_path}: expected {expected}",)

    errors: list[str] = []
    if field_spec.allowed_values and not any(
        _values_equal(value, item) for item in field_spec.allowed_values
    ):
        errors.append(f"{field_path}: value must be one of the declared allowed_values")
    errors.extend(_validate_constraints_for_value(
        field_path, value, field_spec.type, field_spec.constraints
    ))

    object_values: list[tuple[int | None, Mapping[str, Any]]] = []
    if field_spec.type == "object" and isinstance(value, Mapping):
        object_values.append((None, value))
    elif field_spec.type == "array" and field_spec.items_type == "object":
        object_values.extend((index, item) for index, item in enumerate(value) if isinstance(item, Mapping))
    if field_spec.object_schema and field_spec.object_schema.get("status") == "referenced":
        ref = field_spec.object_schema
        object_schema = pack.get_object_schema(ref["schema_id"], ref["schema_version"])
        if object_schema is not None:
            known = {member.field_path for member in object_schema.fields}
            for index, object_value in object_values:
                object_path = f"{field_path}[{index}]" if index is not None else field_path
                for key in sorted(set(object_value) - known):
                    errors.append(f"{object_path}: unknown object member {key!r}")
                for required in object_schema.required_fields:
                    if required not in object_value:
                        errors.append(f"{object_path}: missing required object member {required!r}")
                for member in object_schema.fields:
                    if member.field_path in object_value:
                        errors.extend(_validate_member_value(
                            member, object_value[member.field_path],
                            f"{object_path}.{member.field_path}",
                        ))
    return tuple(errors)


def validate_field_values(pack: Any, values: Mapping[str, Any]) -> tuple[str, ...]:
    """Validate supplied canonical field values in pack order, then unknown paths sorted."""
    if not isinstance(values, Mapping):
        return ("values: must be a mapping of canonical field paths to values",)
    if any(not isinstance(path, str) for path in values):
        return ("values: all keys must be canonical field-path strings",)
    errors: list[str] = []
    known_paths = {item.field_path for item in getattr(pack, "fields", ())}
    for field_spec in getattr(pack, "fields", ()):
        if field_spec.field_path in values:
            errors.extend(validate_field_value(pack, field_spec.field_path, values[field_spec.field_path]))
    for path in sorted(set(values) - known_paths):
        errors.append(f"{path}: unknown field path")
    return tuple(errors)
