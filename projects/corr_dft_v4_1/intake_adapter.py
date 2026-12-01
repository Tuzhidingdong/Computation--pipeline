"""CORR v4.1 compatibility adapter over the task-agnostic Intake compiler.

This module owns only the CORR-specific schema mapping, Profile projection and
WP1 Resolver registration. The generic compiler remains domain-neutral.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import hashlib
import json
import re
import tempfile
import tomllib
from typing import Any, Mapping

from pipeline_contracts.intake import load_schema_pack
from pipeline_contracts.intake.compiler import (
    IntakeAdapterRegistry,
    IntakeCompilationError,
    compile_intake,
)
from pipeline_contracts.intake.evidence import stable_evidence_id
from pipeline_contracts.intake.schema import SchemaPackValidationError


_PROJECT_ROOT = Path(__file__).resolve().parent
_SCHEMA_PACK_PATH = _PROJECT_ROOT / "task_schema_pack.schema-pack.json"
_MAPPING_PATH = _PROJECT_ROOT / "intake_adapter_map.json"
_PROFILE_PATH = _PROJECT_ROOT / "project_profile.json"
_PROFILE_SOURCE = "projects/corr_dft_v4_1/project_profile.json"
_PACK_ID = "org.tuzhidingdong.corr-dft-v4-1"
_PACK_VERSION = "1.0.0"
_RESERVED_METADATA_PATHS = ("project_id", "intake_schema_version", "plan_version")


def _legacy_module():
    # Imported lazily: intake_compiler exposes this adapter as its public entry point.
    from . import intake_compiler
    return intake_compiler


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _profile_value(profile: Mapping[str, Any], dotted_path: str) -> Any:
    current: Any = profile
    for segment in dotted_path.split("."):
        if not isinstance(current, Mapping) or segment not in current:
            return _MISSING
        current = current[segment]
    return current


class _Missing:
    pass


_MISSING = _Missing()


def load_v41_schema_pack():
    """Load the checked-in immutable pack and prove exact 190-path catalog parity."""
    legacy = _legacy_module()
    pack = load_schema_pack(_SCHEMA_PACK_PATH)
    catalog_fields, _catalog_document = legacy._catalog()
    mapping = json.loads(_MAPPING_PATH.read_text(encoding="utf-8"))
    catalog_paths = list(catalog_fields)
    pack_paths = [field.field_path for field in pack.fields]
    mapped_paths = [item.get("schema_pack_field_path") for item in mapping.get("fields", [])]

    if pack.schema_pack_id != _PACK_ID or pack.schema_pack_version != _PACK_VERSION:
        raise ValueError("CORR v4.1 SchemaPack identity differs from the registered adapter contract")
    if len(catalog_paths) != 190 or len(pack_paths) != 190 or len(mapped_paths) != 190:
        raise ValueError("CORR v4.1 SchemaPack mapping must contain exactly 190 canonical paths")
    if catalog_paths != pack_paths or catalog_paths != mapped_paths:
        raise ValueError("CORR v4.1 SchemaPack paths must match the legacy catalog exactly and in order")

    mapping_by_path = {
        item.get("canonical_path"): item for item in mapping.get("fields", [])
        if isinstance(item, Mapping)
    }
    if set(mapping_by_path) != set(catalog_fields):
        raise ValueError("CORR adapter sidecar must cover every legacy field exactly once")
    catalog_by_path = catalog_fields
    for field in pack.fields:
        legacy_field = catalog_by_path[field.field_path]
        sidecar_field = mapping_by_path[field.field_path]
        if (
            sidecar_field.get("canonical_path") != field.field_path
            or sidecar_field.get("schema_pack_field_path") != field.field_path
            or sidecar_field.get("applicability_tags") != (legacy_field.get("applicability") or [])
            or sidecar_field.get("profile_path") != legacy_field.get("profile_path")
            or sidecar_field.get("schema_status") != legacy_field.get("schema_status")
        ):
            raise ValueError(f"CORR adapter sidecar metadata mismatch for {field.field_path}")
        if field.type != legacy_field["type"]:
            raise ValueError(f"SchemaPack type mismatch for {field.field_path}")
        if tuple(field.scope_dimensions) != tuple(legacy_field.get("scope_dimensions") or ()):
            raise ValueError(f"SchemaPack scope dimensions mismatch for {field.field_path}")
        if field.target_stage != legacy_field.get("stage"):
            raise ValueError(f"SchemaPack target stage mismatch for {field.field_path}")
        expected_missing = (
            "pending"
            if field.field_path in {"project_id", "intake_schema_version", "profile_version", "plan_version"}
            else legacy_field.get("missing_behavior")
        )
        if field.missing_behavior != expected_missing:
            raise ValueError(f"SchemaPack missing behavior mismatch for {field.field_path}")
        if field.type == "object":
            if legacy_field.get("schema_status") != "unspecified_pending":
                raise ValueError(f"Legacy object state is not unspecified_pending: {field.field_path}")
            if not isinstance(field.object_schema, Mapping) or field.object_schema.get("status") != "unspecified":
                raise ValueError(f"SchemaPack object state is not unspecified: {field.field_path}")

    if sum(field.type == "object" for field in pack.fields) != 41:
        raise ValueError("CORR v4.1 must preserve exactly 41 unspecified object fields")
    return pack


def _profile_bundle(catalog_fields: Mapping[str, Mapping[str, Any]]) -> tuple[dict[str, Any], dict[str, Any], str]:
    raw_bytes = _PROFILE_PATH.read_bytes()
    raw_profile = json.loads(raw_bytes.decode("utf-8"))
    if raw_profile.get("project_id") != "corr_dft_v4_1":
        raise ValueError("CORR v4.1 Project Profile project_id is invalid")
    version = raw_profile.get("schema_version")
    if not isinstance(version, str) or not version:
        raise ValueError("CORR v4.1 Project Profile schema_version is required")

    # Pass only catalog-authorized Profile paths as explicit generic Profile facts.
    # This prevents Profile values without a legacy profile_path from being inferred.
    facts: list[dict[str, Any]] = []
    for field_path, spec in catalog_fields.items():
        profile_path = spec.get("profile_path")
        if not isinstance(profile_path, str) or not profile_path:
            continue
        value = _profile_value(raw_profile, profile_path)
        if value is _MISSING or value is None:
            continue
        facts.append({
            "field_path": field_path,
            "value": value,
            "scope": (
                {"dimensions": list(spec.get("scope_dimensions") or [])}
                if spec.get("scope_dimensions") else {}
            ),
            "source_path": _PROFILE_SOURCE,
        })

    generic_profile = {
        "project_id": "corr_dft_v4_1",
        "profile_version": version,
        "source_path": _PROFILE_SOURCE,
        "source_sha256": _sha256_bytes(raw_bytes),
        "facts": facts,
    }
    return generic_profile, raw_profile, _sha256_bytes(raw_bytes)


def _legacy_pending_value(legacy: Any, value: Any) -> bool:
    return legacy._is_pending(value)


def _array_assignment_end(lines: list[str], start: int) -> int:
    """Find the closing line of a TOML array assignment, respecting quoted strings/comments."""
    depth = 0
    quote: str | None = None
    escaped = False
    started = False
    for line_index in range(start, len(lines)):
        raw = lines[line_index]
        index = 0
        while index < len(raw):
            char = raw[index]
            if quote is not None:
                if quote == '"' and char == "\\" and not escaped:
                    escaped = True
                    index += 1
                    continue
                if char == quote and not escaped:
                    quote = None
                escaped = False
            elif char in {"'", '"'}:
                quote = char
            elif char == "#":
                break
            elif char == "[":
                depth += 1
                started = True
            elif char == "]" and started:
                depth -= 1
                if depth == 0:
                    return line_index
            index += 1
    return start


def _prepare_generic_source(
    *,
    source_text: str,
    data: Mapping[str, Any],
    catalog_fields: Mapping[str, Mapping[str, Any]],
    source_lines: Mapping[str, int],
    table_lines: Mapping[str, int],
    generic_pack_id: str,
) -> tuple[str, int]:
    """Add generic identity metadata and omit legacy pending values without moving lines."""
    additions: list[str] = []
    declared_pack_id = data.get("schema_pack_id")
    declared_pack_version = data.get("schema_pack_version")
    if declared_pack_id is not None and declared_pack_id != generic_pack_id:
        raise ValueError(f"schema_pack_id must be {generic_pack_id!r} for the CORR v4.1 adapter")
    if declared_pack_version is not None and declared_pack_version != _PACK_VERSION:
        raise ValueError(f"schema_pack_version must be {_PACK_VERSION!r} for the CORR v4.1 adapter")
    if declared_pack_id is None:
        additions.append(f'schema_pack_id = "{generic_pack_id}"')
    if declared_pack_version is None:
        additions.append(f'schema_pack_version = "{_PACK_VERSION}"')

    lines = source_text.splitlines(keepends=True)
    legacy = _legacy_module()
    for field_path in catalog_fields:
        value = legacy._get_path(data, field_path)
        if value is legacy._MISSING or not _legacy_pending_value(legacy, value):
            continue
        line_number = source_lines.get(field_path)
        if line_number is None:
            line_number = table_lines.get(field_path)
        if line_number is None or line_number < 1 or line_number > len(lines):
            continue
        index = line_number - 1
        if lines[index].lstrip().startswith("#"):
            continue
        # A comment replaces the original line in-place, preserving every later locator.
        lines[index] = "#" + lines[index]

    # CORR validates original DecisionRecords (including legacy Evidence IDs) before
    # entering the generic engine. Present them as pending, unlinked records to the
    # generic parser; the registered CORR adapter then restores the original records
    # and applies the exact owner decisions through the existing WP1 Resolver.
    records = data.get("decision_records", [])
    if isinstance(records, list):
        for index, record in enumerate(records):
            if not isinstance(record, Mapping):
                continue
            status_path = f"decision_records.#{index}.status"
            status_line = source_lines.get(status_path)
            if status_line and record.get("status", "pending") == "confirmed":
                line_index = status_line - 1
                newline = "\r\n" if lines[line_index].endswith("\r\n") else "\n"
                indent = lines[line_index][:len(lines[line_index]) - len(lines[line_index].lstrip())]
                lines[line_index] = indent + 'status = "pending"' + newline
            refs_line = source_lines.get(f"decision_records.#{index}.evidence_refs")
            if refs_line:
                first = refs_line - 1
                last = _array_assignment_end(lines, first)
                newline = "\r\n" if lines[first].endswith("\r\n") else "\n"
                indent = lines[first][:len(lines[first]) - len(lines[first].lstrip())]
                lines[first] = indent + "evidence_refs = []" + newline
                for line_index in range(first + 1, last + 1):
                    lines[line_index] = "#" + lines[line_index]

    rewritten = "".join(lines)
    if additions:
        rewritten = "\n".join(additions) + "\n" + rewritten
    return rewritten, len(additions)


def _rewrite_values(value: Any, replacements: Mapping[str, str]) -> Any:
    if isinstance(value, dict):
        return {key: _rewrite_values(item, replacements) for key, item in value.items()}
    if isinstance(value, list):
        return [_rewrite_values(item, replacements) for item in value]
    if isinstance(value, str):
        return replacements.get(value, value)
    return value


def _restore_source_locators(value: Any, *, offset: int, source_name: str) -> None:
    if isinstance(value, dict):
        locator = "line" in value and ("record" in value or "field_path" in value)
        if locator and isinstance(value.get("line"), int) and offset:
            value["line"] = max(1, value["line"] - offset)
            record = value.get("record")
            if isinstance(record, str):
                value["record"] = re.sub(
                    r"^line=\d+;", f"line={value['line']};", record
                )
        if locator and "file" in value:
            value["file"] = source_name
        for item in value.values():
            _restore_source_locators(item, offset=offset, source_name=source_name)
    elif isinstance(value, list):
        for item in value:
            _restore_source_locators(item, offset=offset, source_name=source_name)


def _evidence_maps(
    legacy: Any, pack_id: str, catalog_fields: Mapping[str, Mapping[str, Any]]
) -> tuple[dict[str, str], dict[str, str]]:
    generic_to_legacy: dict[str, str] = {}
    legacy_to_generic: dict[str, str] = {}
    for path in catalog_fields:
        generic_id = stable_evidence_id(pack_id, path)
        legacy_id = legacy._evidence_id(path)
        generic_to_legacy[generic_id] = legacy_id
        legacy_to_generic[legacy_id] = generic_id
    return generic_to_legacy, legacy_to_generic


def _add_reserved_metadata_claims(
    *,
    legacy: Any,
    manifest: dict[str, Any],
    data: Mapping[str, Any],
    catalog_fields: Mapping[str, Mapping[str, Any]],
    source_name: str,
    source_sha256: str,
    source_lines: Mapping[str, int],
    intake_values: dict[str, Any],
    evidence_ids: dict[str, str],
) -> None:
    """Restore legacy claims for top-level metadata skipped by the generic parser."""
    present = {item.get("field_path", item.get("field")) for item in manifest.get("claims", [])}
    for path in _RESERVED_METADATA_PATHS:
        if path not in catalog_fields or path in present:
            continue
        raw_value = legacy._get_path(data, path)
        if raw_value is legacy._MISSING or legacy._is_pending(raw_value):
            continue
        line = source_lines.get(path)
        if line is None:
            raise legacy.V41IntakeCompilationError(
                f"cannot locate source line for explicit field {path}"
            )
        spec = catalog_fields[path]
        value, unit = legacy._coerce_value(path, raw_value, spec, line)
        evidence_id = legacy._evidence_id(path)
        locator = {
            "file": source_name,
            "line": line,
            "record": f"line={line};field={path}",
        }
        manifest.setdefault("evidence", []).append({
            "evidence_id": evidence_id,
            "source": locator,
            "block_kind": "toml_field",
            "source_type": "owner_intake",
            "source_sha256": source_sha256,
            "field_path": path,
            "original_field_name": path,
            "raw_value": legacy._json_value(raw_value),
            "parsed_value": legacy._json_value(value),
            "unit": unit,
        })
        manifest.setdefault("claims", []).append({
            "claim_id": evidence_id,
            "field": path,
            "field_path": path,
            "label": path.rsplit(".", 1)[-1],
            "original_field_name": path,
            "value": legacy._json_value(value),
            "unit": unit,
            "status": "requires_confirmation",
            "evidence_id": evidence_id,
            "evidence_ids": [evidence_id],
            "source": locator,
            "source_text": f"{path} = {json.dumps(legacy._json_value(raw_value), ensure_ascii=False)}",
            "source_type": "owner_intake",
            "source_sha256": source_sha256,
            "context": legacy._context_for(path),
        })
        intake_values[path] = value
        evidence_ids[path] = evidence_id


def _legacy_unresolved_projection(
    *,
    legacy: Any,
    data: Mapping[str, Any],
    catalog_fields: Mapping[str, Mapping[str, Any]],
    source_lines: Mapping[str, int],
    table_lines: Mapping[str, int],
    source_name: str,
    evidence_by_path: Mapping[str, Mapping[str, Any]],
    evidence_ids: Mapping[str, str],
    intake_values: Mapping[str, Any],
    decisions: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    overrides: dict[str, str] = {}
    raw_pending = data.get("pending_fields", [])
    if isinstance(raw_pending, list):
        for item in raw_pending:
            if isinstance(item, Mapping):
                path = item.get("field_path", item.get("path"))
                reason = item.get("reason")
                if isinstance(path, str) and isinstance(reason, str):
                    overrides[path] = reason.strip()

    confirmed = legacy._confirmed_decision_map(decisions)
    unresolved: list[dict[str, Any]] = []
    provenance: dict[str, dict[str, Any]] = {}
    for path, spec in catalog_fields.items():
        raw_value = legacy._get_path(data, path)
        line = source_lines.get(path, table_lines.get(path))
        evidence_id = evidence_ids.get(path)
        if raw_value is legacy._MISSING or legacy._is_pending(raw_value):
            reason = overrides.get(path)
            if reason is None:
                if raw_value is legacy._MISSING:
                    reason = "Field was omitted from the owner Intake."
                else:
                    reason = "Field is explicitly empty or marked pending; no scientific value was asserted."
            unresolved.append(legacy._pending_record(
                path, reason, spec, line=line,
                evidence_ids=[evidence_id] if evidence_id else [],
            ))
            provenance[path] = {
                "status": "pending",
                "source_kind": "owner_intake_pending",
                "source_path": source_name,
                "profile_field": spec.get("profile_path"),
                "evidence_ids": [evidence_id] if evidence_id else [],
                "reason": reason,
            }
            continue

        if spec.get("type") == "object" and spec.get("schema_status") == "unspecified_pending":
            evidence = evidence_by_path.get(path, {})
            raw_object = legacy._json_value(raw_value)
            object_sha = evidence.get("object_sha256") or hashlib.sha256(
                json.dumps(raw_object, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            source = deepcopy(evidence.get("source") or {})
            if source:
                source["file"] = source_name
            unresolved.append({
                "field": path,
                "field_path": path,
                "status": "pending",
                "reason": "Object member schema is not established by an existing repository contract; preserved but not validated as scientific structure.",
                "schema_status": "unspecified_pending",
                "schema_source": spec.get("schema_source"),
                "raw_value": raw_object,
                "object_sha256": object_sha,
                "source": source,
                "evidence_ids": [evidence_id] if evidence_id else [],
            })
            provenance[path] = {
                "status": "pending_schema",
                "source_kind": "owner_intake",
                "source_path": source_name,
                "source_sha256": evidence.get("source_sha256"),
                "field_path": path,
                "evidence_ids": [evidence_id] if evidence_id else [],
                "schema_status": "unspecified_pending",
            }
            continue

        provenance[path] = {
            "status": "owner_intake",
            "source_kind": "owner_intake",
            "source_path": source_name,
            "source_sha256": None,
            "field_path": path,
            "evidence_ids": [evidence_id] if evidence_id else [],
        }
        if spec.get("owner_confirmation_required", False):
            decision = confirmed.get(path)
            if decision is None or (
                "value" in decision and decision["value"] != intake_values.get(path)
            ):
                reason = (
                    "A TOML value is not an owner approval; add a separate confirmed decision "
                    "record with rationale and evidence_refs."
                )
                unresolved.append(legacy._pending_record(
                    path, reason, spec, line=line,
                    evidence_ids=[evidence_id] if evidence_id else [],
                ))
    return unresolved, provenance


def _legacy_profile_projection(
    *,
    legacy: Any,
    catalog_fields: Mapping[str, Mapping[str, Any]],
    raw_profile: Mapping[str, Any],
    intake_values: Mapping[str, Any],
    evidence_ids: Mapping[str, str],
    decisions: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    confirmed = legacy._confirmed_decision_map(decisions)
    return legacy._profile_projection(
        catalog_fields, raw_profile, intake_values, evidence_ids, confirmed
    )


def _rebuild_legacy_groups(manifest: dict[str, Any], legacy: Any) -> None:
    systems: dict[str, dict[str, Any]] = {}
    tasks: dict[str, dict[str, Any]] = {}
    for claim in manifest.get("claims", []):
        path = claim.get("field_path", claim.get("field"))
        if not isinstance(path, str):
            continue
        context = legacy._context_for(path)
        claim["context"] = context
        if context.get("system_id"):
            item = systems.setdefault(context["system_id"], {
                "system_id": context["system_id"], "evidence_ids": [],
            })
            item["evidence_ids"].extend(claim.get("evidence_ids", []))
        if context.get("work_package"):
            item = tasks.setdefault(context["work_package"], {
                "work_package": context["work_package"],
                "title": None,
                "content_blocks": [],
                "evidence_ids": [],
            })
            item["evidence_ids"].extend(claim.get("evidence_ids", []))
    for item in systems.values():
        item["evidence_ids"] = sorted(set(item["evidence_ids"]))
    for item in tasks.values():
        item["evidence_ids"] = sorted(set(item["evidence_ids"]))
    manifest["systems"] = list(systems.values())
    manifest["tasks"] = list(tasks.values())


def compile_v41_intake_generic(intake_path: str | Path, *, plan_version: str | None = None):
    """Compile legacy CORR TOML through the generic SchemaPack/compiler, then project compatibility."""
    legacy = _legacy_module()
    source = Path(intake_path)
    try:
        source_bytes = source.read_bytes()
        source_sha256 = _sha256_bytes(source_bytes)
        source_text = source_bytes.decode("utf-8-sig")
        catalog_fields, catalog_document = legacy._catalog()
        line_index, assignments, table_lines = legacy._source_index(source_text)
        filtered_assignments = [
            (path, line) for path, line in assignments
            if path not in {"schema_pack_id", "schema_pack_version"}
        ]
        # Preserve legacy duplicate-key and unknown-path diagnostics before tomllib.
        legacy._validate_keys(filtered_assignments, table_lines, catalog_fields)

        data = tomllib.loads(source_text)
        if not isinstance(data, dict):
            raise legacy.V41IntakeCompilationError("TOML document root must be a table")

        pending_records = data.get("pending_fields", [])
        if isinstance(pending_records, list):
            for pending in pending_records:
                if not isinstance(pending, Mapping):
                    continue
                pending_path = pending.get("field_path", pending.get("path"))
                if not isinstance(pending_path, str):
                    continue
                pending_value = legacy._get_path(data, pending_path)
                if pending_value is not legacy._MISSING and not legacy._is_pending(pending_value):
                    raise legacy.V41IntakeCompilationError(
                        f"field {pending_path} has both a value and an explicit pending_fields record"
                    )

        # Validate the original legacy evidence references before translating IDs.
        legacy_evidence_ids: dict[str, str] = {}
        for path in catalog_fields:
            value = legacy._get_path(data, path)
            if value is not legacy._MISSING and not legacy._is_pending(value):
                legacy_evidence_ids[path] = legacy._evidence_id(path)
        decisions = legacy._decision_records(
            data, line_index, set(legacy_evidence_ids.values())
        )

        pack = load_v41_schema_pack()
        if list(field.field_path for field in pack.fields) != list(catalog_fields):
            raise legacy.V41IntakeCompilationError("validated CORR SchemaPack no longer matches the 190-field catalog")
        generic_to_legacy, legacy_to_generic = _evidence_maps(
            legacy, pack.schema_pack_id, catalog_fields
        )

        generic_profile, raw_profile, profile_sha256 = _profile_bundle(catalog_fields)
        prepared_source, line_offset = _prepare_generic_source(
            source_text=source_text,
            data=data,
            catalog_fields=catalog_fields,
            source_lines=line_index,
            table_lines=table_lines,
            generic_pack_id=pack.schema_pack_id,
        )

        capture: dict[str, Any] = {}
        adapter_registry = IntakeAdapterRegistry()

        def corr_wp1_adapter(
            manifest: Mapping[str, Any],
            *,
            schema_pack_id: str,
            schema_pack_version: str,
            project_id: str,
        ) -> Mapping[str, Any]:
            if (
                schema_pack_id != _PACK_ID
                or schema_pack_version != _PACK_VERSION
                or project_id != "corr_dft_v4_1"
            ):
                raise IntakeCompilationError("CORR WP1 adapter received an unexpected project/schema identity")
            resolver_input = deepcopy(dict(manifest))
            resolver_input.pop("confirmed_resolutions", None)
            resolver_input.pop("project_decision_records", None)
            resolver_input.setdefault("project", {})["profile_version"] = raw_profile["schema_version"]
            resolver_input["profile_overlay"] = {
                "source_kind": "profile",
                "profile_source": _PROFILE_SOURCE,
                "profile_version": raw_profile["schema_version"],
                "values": deepcopy(raw_profile),
                "profile_sha256": profile_sha256,
            }
            owner_values = {
                item.get("field_path", item.get("field")): item.get("value")
                for item in resolver_input.get("claims", [])
                if isinstance(item, Mapping)
                and isinstance(item.get("field_path", item.get("field")), str)
            }
            for metadata_path in _RESERVED_METADATA_PATHS:
                value = legacy._get_path(data, metadata_path)
                if value is not legacy._MISSING and not legacy._is_pending(value):
                    owner_values[metadata_path] = value
            resolved = legacy._resolve_wp1_if_approved(
                resolver_input, decisions, owner_values
            )
            capture["resolver_manifest"] = resolved
            capture["wp1_resolution_applied"] = "wp1_plan" in resolved
            return {
                "adapter_id": "corr_dft_v4_1.wp1.v1",
                "resolver_registered": True,
                "wp1_resolution_applied": bool(capture["wp1_resolution_applied"]),
                "canonical_field_count": 190,
                "unspecified_pending_object_count": 41,
            }

        registered_adapter = adapter_registry.register(
            "corr_dft_v4_1.wp1.v1", corr_wp1_adapter
        )

        with tempfile.TemporaryDirectory(prefix="corr-v41-intake-") as temporary:
            temporary_path = Path(temporary) / source.name
            temporary_path.write_text(prepared_source, encoding="utf-8", newline="")
            try:
                generic_result = compile_intake(
                    temporary_path,
                    schema_pack=pack,
                    profile=generic_profile,
                    adapter=registered_adapter,
                    plan_version=plan_version,
                )
            except IntakeCompilationError as exc:
                message = str(exc)
                if line_offset:
                    message = re.sub(
                        r"at line (\\d+)",
                        lambda match: f"at line {max(1, int(match.group(1)) - line_offset)}",
                        message,
                    )
                message = message.replace(
                    "both a populated value and an explicit pending_fields record",
                    "both a value and an explicit pending_fields record",
                )
                raise legacy.V41IntakeCompilationError(message) from exc

        manifest = deepcopy(generic_result.manifest)
        manifest.pop("confirmed_resolutions", None)
        manifest.pop("project_decision_records", None)

        resolver_manifest = capture.get("resolver_manifest")
        if isinstance(resolver_manifest, Mapping) and "wp1_plan" in resolver_manifest:
            for key in (
                "confirmed_resolutions", "project_decision_records", "wp1_plan",
                "diagnostics", "compilation_status", "intake_decision_records",
            ):
                if key in resolver_manifest:
                    manifest[key] = deepcopy(resolver_manifest[key])

        # Replace generic 24-character Evidence IDs with the established CORR IDs.
        manifest = _rewrite_values(manifest, generic_to_legacy)
        _restore_source_locators(
            manifest, offset=line_offset, source_name=source.name
        )

        claims = manifest.setdefault("claims", [])
        evidence = manifest.setdefault("evidence", [])
        evidence_by_path = {
            item.get("field_path"): item for item in evidence
            if isinstance(item, Mapping) and isinstance(item.get("field_path"), str)
        }
        intake_values: dict[str, Any] = {}
        evidence_ids: dict[str, str] = {}
        for claim in claims:
            path = claim.get("field_path", claim.get("field"))
            if not isinstance(path, str):
                continue
            claim["field"] = path
            claim["field_path"] = path
            claim["claim_id"] = legacy._evidence_id(path)
            claim["evidence_id"] = legacy._evidence_id(path)
            claim["evidence_ids"] = [legacy._evidence_id(path)]
            claim["source_sha256"] = source_sha256
            intake_values[path] = claim.get("value")
            evidence_ids[path] = legacy._evidence_id(path)

        _add_reserved_metadata_claims(
            legacy=legacy,
            manifest=manifest,
            data=data,
            catalog_fields=catalog_fields,
            source_name=source.name,
            source_sha256=source_sha256,
            source_lines=line_index,
            intake_values=intake_values,
            evidence_ids=evidence_ids,
        )

        # The generic compiler deliberately skips top-level identity metadata;
        # restore their exact historical owner evidence/claim representation.
        for item in manifest.get("evidence", []):
            if not isinstance(item, dict):
                continue
            path = item.get("field_path")
            if isinstance(path, str) and path in catalog_fields:
                evidence_ids.setdefault(path, legacy._evidence_id(path))
                item["evidence_id"] = evidence_ids[path]
                item["source_sha256"] = source_sha256
                if isinstance(item.get("source"), dict):
                    item["source"]["file"] = source.name
                    item["source"]["record"] = (
                        f"line={item['source'].get('line')};field={path}"
                    )
        for claim in claims:
            path = claim.get("field_path")
            if path in evidence_ids:
                claim["claim_id"] = evidence_ids[path]
                claim["evidence_id"] = evidence_ids[path]
                claim["evidence_ids"] = [evidence_ids[path]]
                claim["source_sha256"] = source_sha256
                if isinstance(claim.get("source"), dict):
                    claim["source"]["file"] = source.name
                    claim["source"]["record"] = (
                        f"line={claim['source'].get('line')};field={path}"
                    )

        # Opaque object entries intentionally have Evidence but no Claim. Their
        # stable legacy IDs still belong in profile reconciliation and provenance.
        for item in manifest.get("evidence", []):
            path = item.get("field_path") if isinstance(item, Mapping) else None
            if isinstance(path, str) and path in catalog_fields:
                evidence_ids.setdefault(path, legacy._evidence_id(path))

        confirmed_decisions = legacy._confirmed_decision_map(decisions)
        for claim in claims:
            path = claim.get("field_path")
            spec = catalog_fields.get(path, {})
            decision = confirmed_decisions.get(path)
            is_confirmed = (
                decision is not None
                and (
                    "value" not in decision
                    or decision.get("value") == claim.get("value")
                )
            )
            if spec.get("owner_confirmation_required", False):
                claim["decision_status"] = "confirmed" if is_confirmed else "pending"
                if is_confirmed:
                    claim["decision_record_id"] = decision.get("decision_id")

        # Reconcile only the catalog-authorized Profile paths; Profile values never
        # become Owner claims and the original Profile file hash/source are retained.
        profile_provenance, profile_reconciliation = _legacy_profile_projection(
            legacy=legacy,
            catalog_fields=catalog_fields,
            raw_profile=raw_profile,
            intake_values=intake_values,
            evidence_ids=evidence_ids,
            decisions=decisions,
        )
        unresolved, field_provenance = _legacy_unresolved_projection(
            legacy=legacy,
            data=data,
            catalog_fields=catalog_fields,
            source_lines=line_index,
            table_lines=table_lines,
            source_name=source.name,
            evidence_by_path=evidence_by_path,
            evidence_ids=evidence_ids,
            intake_values=intake_values,
            decisions=decisions,
        )

        manifest["project"]["project_id"] = "corr_dft_v4_1"
        manifest["project"]["profile_version"] = raw_profile["schema_version"]
        manifest["source_document"] = {
            "file_name": source.name,
            "size_bytes": len(source_bytes),
            "sha256": source_sha256,
            "parser": "python.tomllib",
            "source_format": "toml",
        }
        manifest["intake_source"] = {
            "source_type": "owner_intake",
            "file_name": source.name,
            "size_bytes": len(source_bytes),
            "sha256": source_sha256,
            "parser": "python.tomllib",
            "catalog_schema_version": catalog_document["catalog_schema_version"],
            "intake_schema_version": catalog_document["intake_schema_version"],
            "schema_pack_id": pack.schema_pack_id,
            "schema_pack_version": pack.schema_pack_version,
        }
        manifest["profile_overlay"] = {
            "source_kind": "profile",
            "profile_source": _PROFILE_SOURCE,
            "profile_version": raw_profile["schema_version"],
            "values": deepcopy(raw_profile),
            "profile_sha256": profile_sha256,
        }
        for provenance in field_provenance.values():
            if provenance.get("source_kind") == "owner_intake":
                provenance["source_sha256"] = source_sha256

        catalog_order = {path: index for index, path in enumerate(catalog_fields)}
        claims.sort(key=lambda item: catalog_order.get(item.get("field_path", ""), len(catalog_order)))
        evidence.sort(key=lambda item: catalog_order.get(item.get("field_path", ""), len(catalog_order)))

        manifest["claims"] = claims
        manifest["evidence"] = evidence
        manifest["field_provenance"] = field_provenance
        manifest["profile_field_provenance"] = profile_provenance
        manifest["profile_reconciliation"] = profile_reconciliation
        manifest["intake_decision_records"] = deepcopy(decisions)
        manifest.pop("source_conflicts", None)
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

        # Generic stage_blocker diagnostics are retained for domain-neutral packs.
        # CORR v4.1's legacy API represented these fields as unresolved records and
        # let its existing Planner/Inventory gates consume them; preserve that contract.
        diagnostics = [
            item for item in manifest.get("diagnostics", [])
            if isinstance(item, Mapping)
            and item.get("code") not in {"INTAKE_STAGE_FIELD_MISSING", "INTAKE_SOURCE_CONFLICT"}
        ]
        for row in profile_reconciliation:
            if row.get("status") == "conflict":
                diagnostics.append({
                    "code": "INTAKE_PROFILE_CONFLICT",
                    "severity": "warning",
                    "field": row["field"],
                    "message": (
                        f"Owner Intake value conflicts with Profile for {row['field']}; "
                        "both source values are preserved and neither is selected."
                    ),
                    "blocks_execution": False,
                })
        manifest["diagnostics"] = diagnostics
        manifest["compilation_status"] = (
            "NEEDS_REVIEW"
            if unresolved or not manifest.get("confirmed_resolutions")
            else "READY_FOR_APPROVAL"
        )
        _rebuild_legacy_groups(manifest, legacy)

        # A byte-for-byte source custody assertion catches accidental use of the
        # temporary enriched TOML's SHA in any owner-facing Manifest field.
        if manifest["source_document"]["sha256"] != source_sha256:
            raise legacy.V41IntakeCompilationError("source SHA-256 restoration failed")
        if any(
            item.get("source_sha256") != source_sha256
            for item in manifest.get("evidence", [])
            if item.get("source_type") == "owner_intake"
        ):
            raise legacy.V41IntakeCompilationError("Owner Evidence source SHA-256 restoration failed")

        from pipeline_contracts.plan_compiler import CompilationResult
        return CompilationResult(
            manifest,
            None,
            tuple(deepcopy(manifest.get("diagnostics", []))),
        )

    except legacy.V41IntakeCompilationError:
        raise
    except (IntakeCompilationError, SchemaPackValidationError, OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError) as exc:
        raise legacy.V41IntakeCompilationError(str(exc)) from exc


__all__ = ["load_v41_schema_pack", "compile_v41_intake_generic"]
