"""Task-agnostic TOML Intake to the existing Project Manifest contract.

The generic compiler consumes a declarative, read-only Schema Pack value. It
never imports a project module, executes schema-provided code, or approves a
scientific Claim merely because an owner populated a field.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, fields as dataclass_fields, is_dataclass
from pathlib import Path
from typing import Any, Callable
import hashlib
import math
import re
import tomllib

from pipeline_contracts.plan_compiler import CompilationResult, build_project_manifest

from .evidence import (
    build_owner_evidence,
    canonical_json,
    json_safe,
    line_for_field,
    sha256_bytes,
    source_line_index,
    stable_evidence_id,
)
from .reconciliation import (
    collect_profile_facts,
    profile_field_provenance,
    profile_metadata,
    reconcile_field,
)


INTAKE_SCHEMA_VERSION = "1.0.0"
_RESERVED_TOP_LEVEL = {
    "intake_schema_version", "schema_pack_id", "schema_pack_version",
    "project_id", "profile_version", "plan_version", "pending_fields",
    "decision_records",
}
_PENDING_VALUES = {"", "pending", "tbd", "to_be_determined"}
_QUANTITY = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s+([^\s]+)\s*$"
)


class IntakeCompilationError(ValueError):
    """Invalid owner Intake with deterministic field and/or source-line context."""


@dataclass(frozen=True)
class RegisteredIntakeAdapter:
    """A caller-supplied adapter obtained from an explicit IntakeAdapterRegistry."""

    adapter_id: str
    hook: Callable[..., Mapping[str, Any]]

    def apply_intake(
        self,
        manifest: Mapping[str, Any],
        *,
        schema_pack_id: str,
        schema_pack_version: str,
        project_id: str,
    ) -> Mapping[str, Any]:
        result = self.hook(
            deepcopy(dict(manifest)),
            schema_pack_id=schema_pack_id,
            schema_pack_version=schema_pack_version,
            project_id=project_id,
        )
        if not isinstance(result, Mapping):
            raise IntakeCompilationError(
                f"registered adapter '{self.adapter_id}' must return a mapping"
            )
        return result


class IntakeAdapterRegistry:
    """Explicit in-process registry; pack metadata can never name/import Python code."""

    def __init__(self) -> None:
        self._adapters: dict[str, RegisteredIntakeAdapter] = {}

    def register(
        self, adapter_id: str, hook: Callable[..., Mapping[str, Any]],
    ) -> RegisteredIntakeAdapter:
        if not isinstance(adapter_id, str) or not adapter_id.strip():
            raise ValueError("adapter_id must be a non-empty string")
        if not callable(hook):
            raise TypeError("adapter hook must be callable")
        if adapter_id in self._adapters:
            raise ValueError(f"adapter is already registered: {adapter_id}")
        registered = RegisteredIntakeAdapter(adapter_id, hook)
        self._adapters[adapter_id] = registered
        return registered

    def resolve(self, adapter_id: str) -> RegisteredIntakeAdapter:
        try:
            return self._adapters[adapter_id]
        except KeyError as exc:
            raise KeyError(f"no Intake adapter is registered as '{adapter_id}'") from exc


def _object_fields(value: Any, *, name: str) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: getattr(value, item.name) for item in dataclass_fields(value)}
    if hasattr(value, "__dict__"):
        return {
            str(key): item for key, item in vars(value).items()
            if not str(key).startswith("_")
        }
    raise IntakeCompilationError(f"{name} must be a mapping or typed object with public attributes")


def _field_spec_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: getattr(value, item.name) for item in dataclass_fields(value)}
    if hasattr(value, "__dict__"):
        return {
            str(key): item for key, item in vars(value).items()
            if not str(key).startswith("_")
        }
    raise IntakeCompilationError("schema pack contains a field spec that is not a mapping")


def _normalise_schema_pack(schema_pack: Any) -> tuple[str, str, dict[str, dict[str, Any]]]:
    pack = _object_fields(schema_pack, name="schema_pack")
    pack_id = pack.get("schema_pack_id")
    pack_version = pack.get("schema_pack_version")
    raw_fields = pack.get("fields")
    if not isinstance(pack_id, str) or not pack_id.strip():
        raise IntakeCompilationError("schema_pack.schema_pack_id must be a non-empty string")
    if not isinstance(pack_version, str) or not pack_version.strip():
        raise IntakeCompilationError("schema_pack.schema_pack_version must be a non-empty string")
    if isinstance(raw_fields, Mapping):
        items = list(raw_fields.items())
    elif isinstance(raw_fields, Sequence) and not isinstance(raw_fields, (str, bytes, bytearray)):
        items = [(None, item) for item in raw_fields]
    else:
        raise IntakeCompilationError("schema_pack.fields must be a mapping or sequence")

    raw_object_schemas = pack.get("object_schemas", ())
    object_schemas: dict[tuple[str, str], dict[str, Any]] = {}
    if isinstance(raw_object_schemas, Sequence) and not isinstance(
        raw_object_schemas, (str, bytes, bytearray)
    ):
        for raw_object_schema in raw_object_schemas:
            object_spec = _field_spec_mapping(raw_object_schema)
            identity = (object_spec.get("schema_id"), object_spec.get("schema_version"))
            if not all(isinstance(item, str) and item for item in identity):
                raise IntakeCompilationError("schema pack contains an object schema without exact identity")
            members = object_spec.get("fields", ())
            if not isinstance(members, Sequence) or isinstance(members, (str, bytes, bytearray)):
                raise IntakeCompilationError(
                    f"object schema {identity[0]}@{identity[1]} fields must be a sequence"
                )
            properties: dict[str, dict[str, Any]] = {}
            for raw_member in members:
                member = _field_spec_mapping(raw_member)
                member_path = member.get("field_path")
                if not isinstance(member_path, str) or not member_path or "." in member_path:
                    raise IntakeCompilationError(
                        f"object schema {identity[0]}@{identity[1]} has an invalid member path"
                    )
                if member_path in properties:
                    raise IntakeCompilationError(
                        f"object schema {identity[0]}@{identity[1]} has duplicate member {member_path}"
                    )
                if isinstance(member.get("allowed_values"), tuple):
                    member["allowed_values"] = list(member["allowed_values"])
                properties[member_path] = member
            object_schemas[identity] = {
                "properties": properties,
                "required": list(object_spec.get("required_fields", ())),
            }

    fields: dict[str, dict[str, Any]] = {}
    for key, raw_spec in items:
        spec = _field_spec_mapping(raw_spec)
        path = spec.get("field_path", spec.get("path", key))
        if not isinstance(path, str) or not path.strip():
            raise IntakeCompilationError("schema pack field has no canonical field_path")
        if path in fields:
            raise IntakeCompilationError(f"schema pack contains duplicate field_path: {path}")
        if not isinstance(spec.get("type"), str) or not spec["type"].strip():
            raise IntakeCompilationError(f"schema pack field {path} has no declared type")

        # Normalize the immutable #129 FieldSpec into the compiler's small
        # internal view. No registry, loader, or validation logic is duplicated.
        if isinstance(spec.get("allowed_values"), Sequence) and not isinstance(
            spec.get("allowed_values"), (str, bytes, bytearray, list)
        ):
            spec["allowed_values"] = list(spec["allowed_values"])
        if "stage" not in spec and isinstance(spec.get("target_stage"), str):
            spec["stage"] = spec["target_stage"]
        if "items_type" not in spec and isinstance(spec.get("items"), Mapping):
            spec["items_type"] = spec["items"].get("type")
        dimensions = spec.get("scope_dimensions")
        if isinstance(dimensions, Sequence) and not isinstance(dimensions, (str, bytes, bytearray)):
            declared_dimensions = [str(item) for item in dimensions]
            scope = dict(spec.get("scope")) if isinstance(spec.get("scope"), Mapping) else {}
            if declared_dimensions:
                scope.setdefault("dimensions", declared_dimensions)
            spec["scope"] = scope

        object_ref = spec.get("object_schema")
        if isinstance(object_ref, Mapping):
            status = object_ref.get("status")
            if status == "unspecified":
                spec["schema_status"] = "unspecified_pending"
                spec["object_schema"] = None
            elif status == "referenced":
                identity = (object_ref.get("schema_id"), object_ref.get("schema_version"))
                resolved = object_schemas.get(identity)
                if resolved is None:
                    raise IntakeCompilationError(
                        f"field {path} references an unavailable object schema "
                        f"{identity[0]}@{identity[1]}"
                    )
                spec["object_schema"] = resolved
            elif status is not None:
                raise IntakeCompilationError(
                    f"field {path} declares unsupported object schema state {status!r}"
                )

        fields[path] = spec
    if not fields:
        raise IntakeCompilationError("schema pack must declare at least one field")
    return pack_id, pack_version, fields


def _toml_path_values(
    data: Mapping[str, Any],
    field_specs: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Flatten ordinary TOML tables, keeping declared object fields intact."""
    result: dict[str, Any] = {}

    def visit(value: Any, prefix: str = "") -> None:
        if not isinstance(value, Mapping):
            if prefix:
                result[prefix] = value
            return
        for raw_key, child in value.items():
            key = str(raw_key)
            if not prefix and key in _RESERVED_TOP_LEVEL:
                continue
            path = f"{prefix}.{key}" if prefix else key
            if path in field_specs:
                result[path] = child
            elif isinstance(child, Mapping):
                visit(child, path)
            else:
                result[path] = child

    visit(data)
    return result


def _pending_value(value: Any) -> bool:
    return isinstance(value, str) and value.strip().casefold() in _PENDING_VALUES


def _predicate_result(predicate: Mapping[str, Any], values: Mapping[str, Any]) -> bool | None:
    path = predicate.get("field_path")
    operator = predicate.get("operator")
    present = isinstance(path, str) and path in values and not _pending_value(values.get(path))
    if operator == "exists":
        return bool(present)
    if operator == "not_exists":
        return not present
    if not present:
        return None
    actual = values[path]
    expected = predicate.get("value")
    if operator == "equals":
        return json_safe(actual) == json_safe(expected)
    if operator == "not_equals":
        return json_safe(actual) != json_safe(expected)
    if operator == "in":
        options = expected if isinstance(expected, (list, tuple)) else ()
        return json_safe(actual) in [json_safe(item) for item in options]
    if operator == "not_in":
        options = expected if isinstance(expected, (list, tuple)) else ()
        return json_safe(actual) not in [json_safe(item) for item in options]
    raise IntakeCompilationError(f"unsupported applicability operator {operator!r}")


def _applicability_result(spec: Mapping[str, Any], values: Mapping[str, Any]) -> bool | None:
    applicability = spec.get("applicability")
    if applicability is None:
        return True
    if not isinstance(applicability, Mapping) or len(applicability) != 1:
        raise IntakeCompilationError("schema-pack applicability must contain exactly one of all/any")
    if "all" in applicability:
        predicates = applicability["all"]
        if not isinstance(predicates, Sequence) or isinstance(predicates, (str, bytes, bytearray)):
            raise IntakeCompilationError("schema-pack applicability.all must be a sequence")
        states = [
            _predicate_result(item, values) for item in predicates
            if isinstance(item, Mapping)
        ]
        if len(states) != len(predicates):
            raise IntakeCompilationError("schema-pack applicability contains a malformed predicate")
        if any(state is False for state in states):
            return False
        return None if any(state is None for state in states) else True
    if "any" in applicability:
        predicates = applicability["any"]
        if not isinstance(predicates, Sequence) or isinstance(predicates, (str, bytes, bytearray)):
            raise IntakeCompilationError("schema-pack applicability.any must be a sequence")
        states = [
            _predicate_result(item, values) for item in predicates
            if isinstance(item, Mapping)
        ]
        if len(states) != len(predicates):
            raise IntakeCompilationError("schema-pack applicability contains a malformed predicate")
        if any(state is True for state in states):
            return True
        return None if any(state is None for state in states) else False
    raise IntakeCompilationError("schema-pack applicability must declare all or any")


def _scope_for(field_path: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    explicit = spec.get("scope")
    scope = dict(explicit) if isinstance(explicit, Mapping) else {}
    bindings = spec.get("scope_bindings")
    parts = field_path.split(".")
    if isinstance(bindings, Mapping):
        for dimension, binding in bindings.items():
            if isinstance(binding, int) and not isinstance(binding, bool):
                index = binding if binding >= 0 else len(parts) + binding
                if 0 <= index < len(parts):
                    scope.setdefault(str(dimension), parts[index])
            elif isinstance(binding, str) and binding in parts:
                index = parts.index(binding)
                if index + 1 < len(parts):
                    scope.setdefault(str(dimension), parts[index + 1])
    return scope


def _line_for(path: str, assignments: Mapping[str, int], tables: Mapping[str, int]) -> int | None:
    return line_for_field(path, assignments, tables)


def _normalise_unit(value: str) -> str:
    return re.sub(r"\s+", "", value).casefold().replace("å", "angstrom")


def _expected(spec: Mapping[str, Any]) -> str:
    return str(spec.get("type", "")).strip().casefold()


def _constraint(spec: Mapping[str, Any], name: str, default: Any = None) -> Any:
    constraints = spec.get("constraints")
    if isinstance(constraints, Mapping) and name in constraints:
        return constraints[name]
    return spec.get(name, default)


def _validate_object(
    value: Any,
    path: str,
    spec: Mapping[str, Any],
    line: int,
) -> tuple[dict[str, Any], str | None]:
    if not isinstance(value, Mapping):
        raise IntakeCompilationError(
            f"invalid type for {path} at line {line}; expected object, received {type(value).__name__}"
        )
    object_schema = spec.get("object_schema")
    if not isinstance(object_schema, Mapping):
        raise IntakeCompilationError(
            f"object field {path} at line {line} has no declared member schema; "
            "set schema_status=unspecified_pending to preserve it as pending evidence"
        )
    properties = object_schema.get("properties", {})
    required = object_schema.get("required", [])
    if not isinstance(properties, Mapping) or not isinstance(required, list):
        raise IntakeCompilationError(f"object schema for {path} is malformed")
    missing = [str(key) for key in required if key not in value]
    if missing:
        raise IntakeCompilationError(
            f"object field {path} at line {line} is missing required members: {', '.join(missing)}"
        )
    unknown = sorted(str(key) for key in value if key not in properties)
    if unknown:
        raise IntakeCompilationError(
            f"object field {path} at line {line} contains unknown members: {', '.join(unknown)}"
        )
    constraints = spec.get("constraints")
    if isinstance(constraints, Mapping):
        minimum = constraints.get("min_properties")
        maximum = constraints.get("max_properties")
        if minimum is not None and len(value) < minimum:
            raise IntakeCompilationError(
                f"object field {path} at line {line} has fewer than {minimum} properties"
            )
        if maximum is not None and len(value) > maximum:
            raise IntakeCompilationError(
                f"object field {path} at line {line} has more than {maximum} properties"
            )
    result: dict[str, Any] = {}
    for key, item in value.items():
        child_spec = properties[key]
        if not isinstance(child_spec, Mapping):
            raise IntakeCompilationError(f"object member schema for {path}.{key} is malformed")
        result[str(key)], _ = _coerce_value(f"{path}.{key}", item, child_spec, line)
    return result, None


def _array_item_valid(value: Any, item_type: str) -> bool:
    if item_type == "string":
        return isinstance(value, str)
    if item_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if item_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))
    if item_type == "boolean":
        return isinstance(value, bool)
    return item_type == "object" and isinstance(value, Mapping)


def _coerce_value(
    path: str,
    raw_value: Any,
    spec: Mapping[str, Any],
    line: int,
) -> tuple[Any, str | None]:
    kind = _expected(spec)
    value = raw_value
    actual_unit: str | None = None
    declared_unit = spec.get("unit")
    allowed_units = spec.get("allowed_units", [])

    if kind in {"number", "integer"} and isinstance(value, str):
        match = _QUANTITY.fullmatch(value)
        if match:
            number_text, actual_unit = match.groups()
            value = float(number_text) if any(char in number_text.casefold() for char in ".e") else int(number_text)

    if kind == "string":
        valid = isinstance(value, str)
    elif kind == "integer":
        valid = isinstance(value, int) and not isinstance(value, bool)
    elif kind == "number":
        valid = isinstance(value, (int, float)) and not isinstance(value, bool)
    elif kind == "boolean":
        valid = isinstance(value, bool)
    elif kind in {"string_array", "array<string>"}:
        valid = isinstance(value, list) and all(_array_item_valid(item, "string") for item in value)
    elif kind in {"integer_array", "array<integer>"}:
        valid = isinstance(value, list) and all(_array_item_valid(item, "integer") for item in value)
    elif kind in {"number_array", "array<number>"}:
        valid = isinstance(value, list) and all(_array_item_valid(item, "number") for item in value)
    elif kind == "boolean_array":
        valid = isinstance(value, list) and all(_array_item_valid(item, "boolean") for item in value)
    elif kind in {"array", "list"}:
        valid = isinstance(value, list)
        item_type = spec.get("items_type")
        if valid and item_type:
            invalid_indexes = [
                index for index, item in enumerate(value)
                if not _array_item_valid(item, str(item_type))
            ]
            if invalid_indexes:
                raise IntakeCompilationError(
                    f"invalid item type for {path} at line {line}; "
                    f"expected {item_type} at indexes {invalid_indexes}"
                )
            if item_type == "object":
                value = [
                    _validate_object(item, f"{path}[{index}]", spec, line)[0]
                    for index, item in enumerate(value)
                ]
    elif kind == "object":
        return _validate_object(value, path, spec, line)
    else:
        raise IntakeCompilationError(f"schema pack declares unsupported type '{kind}' for {path}")

    if not valid:
        raise IntakeCompilationError(
            f"invalid type for {path} at line {line}; expected {kind}, received {type(value).__name__}"
        )

    unit: str | None = str(declared_unit) if isinstance(declared_unit, str) and declared_unit else None
    if actual_unit:
        candidates = [declared_unit] if isinstance(declared_unit, str) else []
        if isinstance(allowed_units, (list, tuple)):
            candidates.extend(item for item in allowed_units if isinstance(item, str))
        if not candidates:
            raise IntakeCompilationError(
                f"unit '{actual_unit}' is not declared for {path} at line {line}"
            )
        if not any(_normalise_unit(actual_unit) == _normalise_unit(str(candidate)) for candidate in candidates):
            expected_text = ", ".join(str(item) for item in candidates)
            raise IntakeCompilationError(
                f"invalid unit '{actual_unit}' for {path} at line {line}; expected one of: {expected_text}"
            )
        unit = actual_unit
    elif isinstance(allowed_units, (list, tuple)) and allowed_units and unit:
        if not any(_normalise_unit(unit) == _normalise_unit(str(item)) for item in allowed_units):
            raise IntakeCompilationError(f"declared unit '{unit}' is not allowed for {path}")

    allowed = _constraint(spec, "allowed_values", _constraint(spec, "enum"))
    if allowed is not None:
        if not isinstance(allowed, (list, tuple)):
            raise IntakeCompilationError(f"allowed_values for {path} must be an array")
        # The published immutable FieldSpec uses an empty tuple when the
        # optional enum is absent; that is not an empty enum constraint.
        if allowed and value not in allowed:
            raise IntakeCompilationError(
                f"invalid value for {path} at line {line}; allowed values are {list(allowed)!r}"
            )

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(float(value)):
            raise IntakeCompilationError(f"non-finite number for {path} at line {line}")
        constraints = spec.get("constraints")
        constraints = constraints if isinstance(constraints, Mapping) else {}
        minimum = _constraint(spec, "minimum", _constraint(spec, "min", constraints.get("minimum")))
        maximum = _constraint(spec, "maximum", _constraint(spec, "max", constraints.get("maximum")))
        exclusive_minimum = _constraint(spec, "exclusive_minimum")
        exclusive_maximum = _constraint(spec, "exclusive_maximum")
        if minimum is not None and value < minimum:
            raise IntakeCompilationError(f"value for {path} at line {line} is below minimum {minimum}")
        if maximum is not None and value > maximum:
            raise IntakeCompilationError(f"value for {path} at line {line} exceeds maximum {maximum}")
        if exclusive_minimum is not None and value <= exclusive_minimum:
            raise IntakeCompilationError(f"value for {path} at line {line} must be greater than {exclusive_minimum}")
        if exclusive_maximum is not None and value >= exclusive_maximum:
            raise IntakeCompilationError(f"value for {path} at line {line} must be less than {exclusive_maximum}")

    constraints = spec.get("constraints")
    constraints = constraints if isinstance(constraints, Mapping) else {}
    if isinstance(value, str):
        minimum_length = constraints.get("min_length")
        maximum_length = constraints.get("max_length")
        if minimum_length is not None and len(value) < minimum_length:
            raise IntakeCompilationError(f"value for {path} at line {line} is shorter than {minimum_length} characters")
        if maximum_length is not None and len(value) > maximum_length:
            raise IntakeCompilationError(f"value for {path} at line {line} is longer than {maximum_length} characters")
    if isinstance(value, list):
        minimum_items = constraints.get("min_items")
        maximum_items = constraints.get("max_items")
        if minimum_items is not None and len(value) < minimum_items:
            raise IntakeCompilationError(f"value for {path} at line {line} has fewer than {minimum_items} items")
        if maximum_items is not None and len(value) > maximum_items:
            raise IntakeCompilationError(f"value for {path} at line {line} has more than {maximum_items} items")
    return value, unit


def _pending_record(
    path: str,
    spec: Mapping[str, Any],
    reason: str,
    *,
    line: int | None,
    scope: Mapping[str, Any],
    evidence_ids: list[str] | None = None,
    status: str = "pending",
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "field": path,
        "field_path": path,
        "status": status,
        "reason": reason,
        "stage": spec.get("stage"),
        "missing_behavior": spec.get("missing_behavior", "pending"),
        "scope": dict(scope),
        "evidence_ids": list(evidence_ids or []),
    }
    if line is not None:
        record["source"] = {"line": line, "record": f"line={line};field={path}"}
    return record


def _pending_overrides(
    data: Mapping[str, Any],
    fields: Mapping[str, Mapping[str, Any]],
    assignments: Mapping[str, int],
    tables: Mapping[str, int],
) -> dict[str, dict[str, Any]]:
    raw_items = data.get("pending_fields", [])
    if not isinstance(raw_items, list):
        raise IntakeCompilationError("pending_fields must be an array of TOML tables")
    result: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(raw_items):
        if not isinstance(item, Mapping):
            raise IntakeCompilationError(f"pending_fields[{index}] must be a TOML table")
        path = item.get("field_path", item.get("path"))
        if not isinstance(path, str) or not path.strip():
            raise IntakeCompilationError(f"pending_fields[{index}].field_path is required")
        if "field_path" in item and "path" in item:
            raise IntakeCompilationError(f"pending_fields[{index}] must not declare both field_path and path")
        if path not in fields:
            raise IntakeCompilationError(f"pending_fields[{index}] references unknown field: {path}")
        reason = item.get("reason", "Owner explicitly marked this field pending.")
        if not isinstance(reason, str) or not reason.strip():
            raise IntakeCompilationError(f"pending_fields[{index}].reason must be a non-empty string")
        if path in result:
            raise IntakeCompilationError(f"duplicate pending_fields path '{path}'")
        table_path = f"pending_fields.#{index}"
        line = (
            _line_for(f"{table_path}.field_path", assignments, tables)
            or _line_for(f"{table_path}.path", assignments, tables)
            or tables.get(table_path)
        )
        result[path] = {"reason": reason.strip(), "line": line}
    return result


def _decision_records(
    data: Mapping[str, Any],
    *,
    known_evidence_ids: set[str],
    fields: Mapping[str, Mapping[str, Any]],
    assignments: Mapping[str, int],
    tables: Mapping[str, int],
    file_name: str,
) -> list[dict[str, Any]]:
    raw_records = data.get("decision_records", [])
    if not isinstance(raw_records, list):
        raise IntakeCompilationError("decision_records must be an array of TOML tables")
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_records):
        if not isinstance(raw, Mapping):
            raise IntakeCompilationError(f"decision_records[{index}] must be a TOML table")
        decision_id = raw.get("decision_id")
        if not isinstance(decision_id, str) or not decision_id.strip():
            raise IntakeCompilationError(f"decision_records[{index}].decision_id is required")
        if decision_id in seen:
            raise IntakeCompilationError(f"duplicate decision_id '{decision_id}' in decision_records")
        seen.add(decision_id)

        field_path = raw.get("field_path")
        decision = raw.get("decision", field_path)
        if not isinstance(decision, str) or not decision.strip():
            raise IntakeCompilationError(f"decision_records[{index}].decision or field_path is required")
        if field_path is not None:
            if not isinstance(field_path, str) or field_path not in fields:
                raise IntakeCompilationError(
                    f"decision_records[{index}].field_path references an unknown field"
                )
        status = raw.get("status", "pending")
        if not isinstance(status, str) or status not in {"pending", "confirmed", "rejected"}:
            raise IntakeCompilationError(
                f"decision_records[{index}].status must be pending, confirmed or rejected"
            )
        refs = raw.get("evidence_refs", [])
        if not isinstance(refs, list) or not all(isinstance(item, str) and item.strip() for item in refs):
            raise IntakeCompilationError(
                f"decision_records[{index}].evidence_refs must be an array of evidence IDs"
            )
        missing = sorted(set(refs) - known_evidence_ids)
        if missing:
            raise IntakeCompilationError(
                f"decision_records[{index}].evidence_refs contains unresolved EvidenceRefs: {missing}"
            )
        actor = raw.get("confirmed_by", raw.get("actor"))
        rationale = raw.get("rationale")
        if status == "confirmed" and (
            not isinstance(actor, str) or not actor.strip()
            or not isinstance(rationale, str) or not rationale.strip()
            or not refs
        ):
            raise IntakeCompilationError(
                f"confirmed decision_records[{index}] requires actor, rationale and resolvable evidence_refs"
            )

        table_path = f"decision_records.#{index}"
        line = (
            _line_for(f"{table_path}.decision", assignments, tables)
            or _line_for(f"{table_path}.decision_id", assignments, tables)
            or tables.get(table_path)
        )
        record: dict[str, Any] = {
            "decision_id": decision_id,
            "decision": decision.strip(),
            "status": status,
            "confirmed_by": actor,
            "rationale": rationale,
            "evidence_refs": list(refs),
            "source": {
                "file": file_name,
                "line": line,
                "record": f"decision_records[{index}]",
            },
            "scope": dict(raw.get("scope")) if isinstance(raw.get("scope"), Mapping) else {},
        }
        if field_path is not None:
            record["field_path"] = field_path
        if "value" in raw:
            record["value"] = json_safe(raw["value"])
        records.append(record)
    return records


def _confirmed_for_field(
    field_path: str,
    value: Any,
    evidence_id: str,
    decisions: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    for record in decisions:
        if record.get("status") != "confirmed":
            continue
        target = record.get("field_path") or record.get("decision")
        if target != field_path or evidence_id not in record.get("evidence_refs", []):
            continue
        if "value" in record and json_safe(record["value"]) != json_safe(value):
            continue
        return record
    return None


def _profile_as_mapping(profile: Any) -> dict[str, Any] | None:
    if profile is None:
        return None
    return _object_fields(profile, name="profile")


def compile_intake(
    intake_path: str | Path,
    *,
    schema_pack: Any,
    profile: Any = None,
    adapter: Any = None,
    plan_version: str | None = None,
) -> CompilationResult:
    """Compile an owner TOML Intake into the existing Project Manifest contract.

    Optional adapters must be resolved from an explicit IntakeAdapterRegistry.
    The compiler never imports module paths or executes schema-pack-provided code.
    """
    if adapter is not None and not isinstance(adapter, RegisteredIntakeAdapter):
        raise IntakeCompilationError(
            "adapter must be a RegisteredIntakeAdapter returned by an explicit IntakeAdapterRegistry"
        )
    pack_id, pack_version, fields = _normalise_schema_pack(schema_pack)
    source = Path(intake_path)
    try:
        source_bytes = source.read_bytes()
        source_text = source_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise IntakeCompilationError(f"cannot read UTF-8 Intake source {source}: {exc}") from exc
    source_sha = sha256_bytes(source_bytes)

    try:
        data = tomllib.loads(source_text)
    except tomllib.TOMLDecodeError as exc:
        message = str(exc)
        line_match = re.search(r"line\s+(\d+)", message)
        suffix = f" at line {line_match.group(1)}" if line_match else ""
        raise IntakeCompilationError(f"invalid TOML{suffix}: {message}") from exc
    if not isinstance(data, dict):
        raise IntakeCompilationError("TOML document root must be a table")

    assignments, tables = source_line_index(source_text)
    intake_schema_version = data.get("intake_schema_version")
    if intake_schema_version != INTAKE_SCHEMA_VERSION:
        raise IntakeCompilationError(
            f"intake_schema_version must be '{INTAKE_SCHEMA_VERSION}'"
        )
    if data.get("schema_pack_id") != pack_id:
        raise IntakeCompilationError(
            f"schema_pack_id must match selected pack '{pack_id}'"
        )
    if data.get("schema_pack_version") != pack_version:
        raise IntakeCompilationError(
            f"schema_pack_version must match selected pack version '{pack_version}'"
        )
    project_id = data.get("project_id")
    if not isinstance(project_id, str) or not project_id.strip():
        raise IntakeCompilationError("project_id must be a non-empty string")
    intake_profile_version = data.get("profile_version")
    if intake_profile_version is not None and (
        not isinstance(intake_profile_version, str) or not intake_profile_version.strip()
    ):
        raise IntakeCompilationError("profile_version must be a non-empty string when declared")
    profile_info = profile_metadata(profile) if profile is not None else {}
    if intake_profile_version is not None and profile is None:
        raise IntakeCompilationError("Intake declares profile_version but no Project Profile was supplied")
    if profile is not None:
        profile_project_id = profile_info.get("project_id")
        profile_version = profile_info.get("profile_version")
        if profile_project_id != project_id:
            raise IntakeCompilationError("Project Profile project_id does not match Intake project_id")
        if not isinstance(profile_version, str) or not profile_version.strip():
            raise IntakeCompilationError("Project Profile must declare profile_version")
        if intake_profile_version is not None and intake_profile_version != profile_version:
            raise IntakeCompilationError("Intake profile_version does not match supplied Project Profile")
    elif intake_profile_version is not None:
        raise IntakeCompilationError("Intake profile_version cannot be verified without a Project Profile")

    selected_plan_version = plan_version if plan_version is not None else data.get("plan_version")
    if selected_plan_version is not None and not isinstance(selected_plan_version, str):
        raise IntakeCompilationError("plan_version must be a string")
    if plan_version is not None and not isinstance(plan_version, str):
        raise IntakeCompilationError("plan_version argument must be a string")

    values = _toml_path_values(data, fields)
    for path in sorted(values):
        if path not in fields:
            line = _line_for(path, assignments, tables)
            suffix = f" at line {line}" if line is not None else ""
            raise IntakeCompilationError(f"unknown canonical field path '{path}'{suffix}")
    pending_overrides = _pending_overrides(data, fields, assignments, tables)

    owner_claims: list[dict[str, Any]] = []
    owner_evidence: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    field_provenance: dict[str, dict[str, Any]] = {}
    profile_provenance: dict[str, dict[str, Any]] = {}
    reconciliation: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    source_lines: dict[str, int | None] = {}
    owner_values: dict[str, Any] = {}
    owner_evidence_ids: dict[str, str] = {}

    profile_map = _profile_as_mapping(profile)
    profile_sha = None
    if profile_map is not None:
        supplied_sha = profile_info.get("source_sha256")
        if isinstance(supplied_sha, str) and re.fullmatch(r"[0-9a-fA-F]{64}", supplied_sha):
            profile_sha = supplied_sha.lower()
        else:
            profile_sha = hashlib.sha256(canonical_json(profile_map).encode("utf-8")).hexdigest()

    for path, spec in fields.items():
        line = _line_for(path, assignments, tables)
        source_lines[path] = line
        scope = _scope_for(path, spec)
        has_value = path in values and not _pending_value(values[path])
        applicability = _applicability_result(spec, values)
        if applicability is False:
            if has_value:
                raise IntakeCompilationError(
                    f"field {path} is populated but is not applicable under the supplied owner Intake context"
                )
            reason = "Field is not applicable under the supplied owner Intake context."
            unresolved.append(_pending_record(
                path, spec, reason, line=line, scope=scope, status="not_applicable",
            ))
            field_provenance[path] = {
                "status": "not_applicable", "source_kind": "owner_intake_pending",
                "source_path": source.name, "source_sha256": source_sha,
                "field_path": path, "line": line, "scope": scope,
                "missing_behavior": spec.get("missing_behavior", "pending"),
                "evidence_ids": [],
            }
            continue
        if applicability is None:
            if has_value:
                raise IntakeCompilationError(
                    f"field {path} is populated but its schema-pack applicability cannot be resolved"
                )
            reason = "Field applicability depends on owner Intake context that is not yet supplied."
            unresolved.append(_pending_record(
                path, spec, reason, line=line, scope=scope, status="applicability_pending",
            ))
            field_provenance[path] = {
                "status": "applicability_pending", "source_kind": "owner_intake_pending",
                "source_path": source.name, "source_sha256": source_sha,
                "field_path": path, "line": line, "scope": scope,
                "missing_behavior": spec.get("missing_behavior", "pending"),
                "evidence_ids": [],
            }
            continue
        if path in pending_overrides and has_value:
            raise IntakeCompilationError(
                f"field {path} has both a populated value and an explicit pending_fields record"
            )

        evidence_id: str | None = None
        parsed_value: Any = None
        owner_present = False
        if has_value:
            if line is None:
                raise IntakeCompilationError(f"cannot locate source line for populated field {path}")
            raw_value = values[path]
            kind = _expected(spec)
            pending_object_schema = (
                kind == "object"
                or (kind == "array" and spec.get("items_type") == "object")
            ) and (
                spec.get("schema_status") == "unspecified_pending"
                or not isinstance(spec.get("object_schema"), Mapping)
            )
            if pending_object_schema:
                correct_container = (
                    isinstance(raw_value, Mapping) if kind == "object"
                    else isinstance(raw_value, list) and all(isinstance(item, Mapping) for item in raw_value)
                )
                if not correct_container:
                    expected_container = "object" if kind == "object" else "array of objects"
                    raise IntakeCompilationError(
                        f"invalid type for {path} at line {line}; expected {expected_container}, "
                        f"received {type(raw_value).__name__}"
                    )
                parsed_value = json_safe(raw_value)
                evidence_id = stable_evidence_id(pack_id, path)
                object_sha = hashlib.sha256(canonical_json(raw_value).encode("utf-8")).hexdigest()
                owner_evidence.append(build_owner_evidence(
                    evidence_id=evidence_id, file_name=source.name, line=line,
                    field_path=path, raw_value=raw_value, parsed_value=parsed_value,
                    source_sha256=source_sha, block_kind="toml_object_pending_schema",
                    extra={"schema_status": "unspecified_pending", "object_sha256": object_sha, "scope": scope},
                ))
                unresolved.append(_pending_record(
                    path, spec,
                    "Object data is preserved with source evidence, but its member schema is not established; it is not emitted as a validated Claim.",
                    line=line, scope=scope, evidence_ids=[evidence_id],
                    status="pending_schema",
                ))
                field_provenance[path] = {
                    "status": "pending_schema", "source_kind": "owner_intake",
                    "source_path": source.name, "source_sha256": source_sha,
                    "field_path": path, "line": line, "scope": scope,
                    "schema_status": "unspecified_pending", "evidence_ids": [evidence_id],
                }
                owner_present = True
            else:
                parsed_value, unit = _coerce_value(path, raw_value, spec, line)
                evidence_id = stable_evidence_id(pack_id, path)
                owner_evidence.append(build_owner_evidence(
                    evidence_id=evidence_id, file_name=source.name, line=line,
                    field_path=path, raw_value=raw_value, parsed_value=parsed_value,
                    source_sha256=source_sha, unit=unit, extra={"scope": scope},
                ))
                source_locator = owner_evidence[-1]["source"]
                owner_claims.append({
                    "claim_id": evidence_id,
                    "field": path,
                    "field_path": path,
                    "label": path.rsplit(".", 1)[-1],
                    "original_field_name": path,
                    "value": json_safe(parsed_value),
                    "unit": unit,
                    "status": "requires_confirmation",
                    "evidence_id": evidence_id,
                    "evidence_ids": [evidence_id],
                    "source": deepcopy(source_locator),
                    "source_text": f"{path} = {canonical_json(raw_value)}",
                    "source_type": "owner_intake",
                    "source_sha256": source_sha,
                    "context": {"scope": scope},
                    "scope": scope,
                    "decision_status": "pending",
                })
                owner_present = True
            if evidence_id:
                owner_values[path] = parsed_value
                owner_evidence_ids[path] = evidence_id
            if path not in field_provenance:
                field_provenance[path] = {
                    "status": "owner_intake", "source_kind": "owner_intake",
                    "source_path": source.name, "source_sha256": source_sha,
                    "field_path": path, "line": line, "scope": scope,
                    "evidence_ids": [evidence_id] if evidence_id else [],
                }
        else:
            override = pending_overrides.get(path, {})
            if path in values and _pending_value(values[path]):
                reason = override.get(
                    "reason", "Field is explicitly empty or marked pending; no owner value was asserted."
                )
            else:
                reason = override.get("reason", "Field was omitted from the owner Intake.")
            pending_line = line if line is not None else override.get("line")
            missing_behavior = str(spec.get("missing_behavior", "pending")).casefold()
            if missing_behavior in {"input_error", "error", "reject", "required_error"}:
                raise IntakeCompilationError(
                    f"required field {path} is missing according to its schema-pack missing_behavior"
                )
            if missing_behavior in {"not_applicable", "not-applicable"}:
                missing_status = "not_applicable"
            elif missing_behavior == "stage_blocker":
                missing_status = "stage_blocker"
                diagnostics.append({
                    "code": "INTAKE_STAGE_FIELD_MISSING",
                    "severity": "warning",
                    "field": path,
                    "message": f"Required Intake field for stage {spec.get('target_stage', spec.get('stage'))!r} is missing.",
                    "blocks_execution": True,
                    "scope": scope,
                })
            elif missing_behavior == "optional":
                missing_status = "optional"
            elif missing_behavior == "omit":
                missing_status = "omitted"
            else:
                missing_status = "pending"
            unresolved.append(_pending_record(
                path, spec, reason, line=pending_line, scope=scope, status=missing_status,
            ))
            field_provenance[path] = {
                "status": missing_status, "source_kind": "owner_intake_pending",
                "source_path": source.name, "source_sha256": source_sha,
                "field_path": path, "line": line, "scope": scope,
                "missing_behavior": spec.get("missing_behavior", "pending"),
                "evidence_ids": [],
            }

    decisions = _decision_records(
        data, known_evidence_ids=set(owner_evidence_ids.values()),
        fields=fields, assignments=assignments, tables=tables, file_name=source.name,
    )
    for path, spec in fields.items():
        if path not in owner_evidence_ids:
            continue
        decision = _confirmed_for_field(
            path, owner_values[path], owner_evidence_ids[path], decisions,
        )
        for claim in owner_claims:
            if claim["field_path"] == path and decision is not None:
                claim["decision_status"] = "confirmed"
                claim["decision_record_id"] = decision["decision_id"]
        if spec.get("owner_confirmation_required", False) and decision is None:
            unresolved.append(_pending_record(
                path, spec,
                "A populated owner value is not an approval; a separate confirmed DecisionRecord with rationale and evidence_refs is required.",
                line=source_lines[path], scope=_scope_for(path, spec),
                evidence_ids=[owner_evidence_ids[path]],
                status="decision_pending",
            ))

    for path, spec in fields.items():
        facts, scope = collect_profile_facts(profile, field_path=path, spec=spec)
        profile_provenance[path] = profile_field_provenance(
            field_path=path, facts=facts,
            profile_version=profile_info.get("profile_version"),
            profile_sha256=profile_sha,
            source_path=profile_info.get("source_path"),
            scope=scope,
        )
        row, field_conflicts = reconcile_field(
            field_path=path,
            scope=scope,
            owner_present=path in owner_values,
            owner_value=owner_values.get(path),
            owner_evidence_ids=[owner_evidence_ids[path]] if path in owner_evidence_ids else [],
            profile_facts=facts,
        )
        reconciliation.append(row)
        for conflict in field_conflicts:
            conflict["conflict_id"] = f"conflict-{len(conflicts) + 1:04d}"
            conflicts.append(conflict)

    diagnostics: list[dict[str, Any]] = []
    for conflict in conflicts:
        diagnostics.append({
            "code": "INTAKE_SOURCE_CONFLICT",
            "severity": "warning",
            "field": conflict["field_path"],
            "message": conflict["reason"],
            "blocks_execution": False,
            "scope": conflict["scope"],
        })

    base = build_project_manifest(
        [], project_id=project_id, plan_version=selected_plan_version,
    )
    manifest = deepcopy(base)
    manifest["project"]["source_format"] = "toml"
    manifest["project"]["schema_pack_id"] = pack_id
    manifest["project"]["schema_pack_version"] = pack_version
    manifest["project"]["intake_schema_version"] = intake_schema_version
    if profile_info:
        manifest["project"]["profile_version"] = profile_info.get("profile_version")
    manifest["source_document"] = {
        "file_name": source.name,
        "size_bytes": len(source_bytes),
        "sha256": source_sha,
        "parser": "python.tomllib",
        "source_format": "toml",
    }
    manifest["intake_source"] = {
        "source_type": "owner_intake",
        "file_name": source.name,
        "size_bytes": len(source_bytes),
        "sha256": source_sha,
        "parser": "python.tomllib",
        "intake_schema_version": intake_schema_version,
        "schema_pack_id": pack_id,
        "schema_pack_version": pack_version,
    }
    if profile_map is not None:
        manifest["profile_overlay"] = {
            "source_kind": "profile",
            "project_id": profile_info.get("project_id"),
            "profile_version": profile_info.get("profile_version"),
            "profile_source": profile_info.get("source_path"),
            "profile_sha256": profile_sha,
            "profile_sha256_kind": (
                "source_bytes"
                if isinstance(profile_info.get("source_sha256"), str)
                and re.fullmatch(r"[0-9a-fA-F]{64}", profile_info["source_sha256"])
                else "canonical_profile_mapping"
            ),
            "values": json_safe(profile_map),
        }
    else:
        manifest["profile_overlay"] = {
            "source_kind": "profile",
            "status": "not_provided",
            "values": {},
        }
    manifest["claims"] = owner_claims
    manifest["evidence"] = owner_evidence
    manifest["field_provenance"] = field_provenance
    manifest["profile_field_provenance"] = profile_provenance
    manifest["profile_reconciliation"] = reconciliation
    manifest["source_conflicts"] = conflicts
    manifest["intake_decision_records"] = decisions
    manifest["confirmed_resolutions"] = [
        deepcopy(item) for item in decisions if item.get("status") == "confirmed"
    ]
    manifest["unresolved_structured_fields"] = unresolved
    manifest["unresolved_definitions"] = [
        {
            "field": item["field"],
            "label": item["field"],
            "reason": item["reason"],
            "status": item["status"],
            "evidence_ids": list(item.get("evidence_ids", [])),
            "source": deepcopy(item.get("source", {})),
        }
        for item in unresolved
    ]
    manifest["diagnostics"] = diagnostics
    manifest["compilation_status"] = "NEEDS_REVIEW"

    if adapter is not None:
        adapter_result = adapter.apply_intake(
            manifest,
            schema_pack_id=pack_id,
            schema_pack_version=pack_version,
            project_id=project_id,
        )
        # Keep adapter output namespaced; it cannot silently replace owner claims,
        # raw source custody, Manifest identity, or the generic compilation state.
        canonical_json(adapter_result)
        manifest["adapter_handoff"] = {
            "adapter_id": adapter.adapter_id,
            "result": json_safe(dict(adapter_result)),
        }

    return CompilationResult(manifest, None, tuple(diagnostics))


__all__ = [
    "INTAKE_SCHEMA_VERSION", "IntakeCompilationError", "IntakeAdapterRegistry",
    "RegisteredIntakeAdapter", "compile_intake",
]
