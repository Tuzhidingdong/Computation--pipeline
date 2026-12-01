"""Immutable data models and safe JSON loading for Task Schema Packs."""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field as dataclass_field
from pathlib import Path
from types import MappingProxyType
from typing import Any


_MAX_SCHEMA_PACK_BYTES = 2 * 1024 * 1024


class SchemaPackValidationError(ValueError):
    """Raised when a JSON document is not a valid supported Task Schema Pack."""

    def __init__(self, errors: tuple[str, ...] | list[str]):
        self.errors = tuple(errors)
        super().__init__("Invalid Task Schema Pack:\n- " + "\n- ".join(self.errors))


def _freeze(value: Any) -> Any:
    """Recursively freeze JSON containers so registry results are read-only."""
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


@dataclass(frozen=True)
class ObjectMemberSpec:
    field_path: str
    type: str
    description: str
    unit: str | None
    allowed_values: tuple[Any, ...]
    constraints: Mapping[str, Any]


@dataclass(frozen=True)
class ObjectSchemaSpec:
    schema_id: str
    schema_version: str
    label: str
    description: str
    fields: tuple[ObjectMemberSpec, ...]
    required_fields: tuple[str, ...]


@dataclass(frozen=True)
class FieldSpec:
    field_path: str
    field_id: str | None
    type: str
    description: str
    unit: str | None
    allowed_values: tuple[Any, ...]
    constraints: Mapping[str, Any]
    scope_dimensions: tuple[str, ...]
    applicability: Mapping[str, Any]
    target_stage: str
    missing_behavior: str
    owner_confirmation_required: bool
    evidence_policy: Mapping[str, Any]
    items_type: str | None
    object_schema: Mapping[str, Any] | None


@dataclass(frozen=True)
class SchemaPack:
    schema_format_version: str
    schema_pack_id: str
    schema_pack_version: str
    label: str
    description: str
    scope_dimensions: tuple[str, ...]
    fields: tuple[FieldSpec, ...]
    object_schemas: tuple[ObjectSchemaSpec, ...]
    _field_index: Mapping[str, FieldSpec] = dataclass_field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        index = {item.field_path: item for item in self.fields}
        object.__setattr__(self, "_field_index", MappingProxyType(index))

    def get_field_spec(self, field_path: str) -> FieldSpec | None:
        """Return an immutable field specification by its exact canonical path."""
        return self._field_index.get(field_path)

    def get_object_schema(
        self, schema_id: str, schema_version: str
    ) -> ObjectSchemaSpec | None:
        """Resolve an object schema only by its exact ID and version."""
        for item in self.object_schemas:
            if item.schema_id == schema_id and item.schema_version == schema_version:
                return item
        return None


class _DuplicateJSONKeyError(ValueError):
    pass


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJSONKeyError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def _reject_non_json_constant(value: str) -> None:
    raise ValueError(f"non-JSON numeric constant is not permitted: {value}")


def _read_document(source: str | Path | Mapping[str, Any]) -> Mapping[str, Any]:
    if isinstance(source, Mapping):
        try:
            document = json.loads(json.dumps(dict(source), allow_nan=False))
        except (TypeError, ValueError) as exc:
            raise SchemaPackValidationError(
                (f"/: input mapping is not JSON-compatible: {exc}",)
            ) from exc
    elif isinstance(source, (str, Path)):
        path = Path(source)
        if path.suffix.lower() != ".json":
            raise SchemaPackValidationError(
                ("/: schema packs must be loaded from a .json file; executable modules are not supported",)
            )
        try:
            if not path.is_file():
                raise SchemaPackValidationError((f"/: schema-pack file does not exist: {path}",))
            size = path.stat().st_size
            if size > _MAX_SCHEMA_PACK_BYTES:
                raise SchemaPackValidationError(
                    (f"/: schema-pack JSON exceeds {_MAX_SCHEMA_PACK_BYTES} bytes",)
                )
            raw_text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise SchemaPackValidationError((f"/: cannot read schema-pack JSON: {exc}",)) from exc
        try:
            document = json.loads(
                raw_text,
                object_pairs_hook=_unique_object,
                parse_constant=_reject_non_json_constant,
            )
        except _DuplicateJSONKeyError as exc:
            raise SchemaPackValidationError((f"/: {exc}",)) from exc
        except (json.JSONDecodeError, ValueError) as exc:
            message = getattr(exc, "msg", str(exc))
            raise SchemaPackValidationError((f"/: invalid JSON: {message}",)) from exc
    else:
        raise SchemaPackValidationError(
            ("/: source must be a JSON file path or a JSON-compatible mapping",)
        )

    if not isinstance(document, Mapping):
        raise SchemaPackValidationError(("/: root value must be a JSON object",))
    return document


def _build_schema_pack(document: Mapping[str, Any]) -> SchemaPack:
    object_schemas: list[ObjectSchemaSpec] = []
    for raw_schema in document["object_schemas"]:
        members = tuple(
            ObjectMemberSpec(
                field_path=item["field_path"],
                type=item["type"],
                description=item["description"],
                unit=item["unit"],
                allowed_values=tuple(_freeze(value) for value in (item.get("allowed_values") or [])),
                constraints=_freeze(item.get("constraints", {})),
            )
            for item in raw_schema["fields"]
        )
        object_schemas.append(
            ObjectSchemaSpec(
                schema_id=raw_schema["schema_id"],
                schema_version=raw_schema["schema_version"],
                label=raw_schema["label"],
                description=raw_schema["description"],
                fields=members,
                required_fields=tuple(raw_schema.get("required_fields", [])),
            )
        )

    fields = tuple(
        FieldSpec(
            field_path=item["field_path"],
            field_id=item.get("field_id"),
            type=item["type"],
            description=item["description"],
            unit=item["unit"],
            allowed_values=tuple(_freeze(value) for value in (item.get("allowed_values") or [])),
            constraints=_freeze(item.get("constraints", {})),
            scope_dimensions=tuple(item["scope_dimensions"]),
            applicability=_freeze(item["applicability"]),
            target_stage=item["target_stage"],
            missing_behavior=item["missing_behavior"],
            owner_confirmation_required=item["owner_confirmation_required"],
            evidence_policy=_freeze(item["evidence_policy"]),
            items_type=item.get("items", {}).get("type") if item.get("items") else None,
            object_schema=_freeze(item["object_schema"]) if "object_schema" in item else None,
        )
        for item in document["fields"]
    )
    return SchemaPack(
        schema_format_version=document["schema_format_version"],
        schema_pack_id=document["schema_pack_id"],
        schema_pack_version=document["schema_pack_version"],
        label=document["label"],
        description=document["description"],
        scope_dimensions=tuple(document["scope_dimensions"]),
        fields=fields,
        object_schemas=tuple(object_schemas),
    )


def load_schema_pack(source: str | Path | Mapping[str, Any]) -> SchemaPack:
    """Load and validate a JSON Task Schema Pack without importing or executing code.

    Paths are restricted to JSON files. Mapping inputs are round-tripped through
    the standard JSON encoder/decoder before validation, keeping the same data model.
    """
    from .schema_validation import validate_schema_pack

    document = _read_document(source)
    errors = validate_schema_pack(document)
    if errors:
        raise SchemaPackValidationError(errors)
    return _build_schema_pack(document)


def get_field_spec(pack: SchemaPack, field_path: str) -> FieldSpec | None:
    """Return a read-only field specification for an exact canonical field path."""
    if not isinstance(pack, SchemaPack):
        raise TypeError("pack must be a validated SchemaPack")
    if not isinstance(field_path, str):
        raise TypeError("field_path must be a string")
    return pack.get_field_spec(field_path)
