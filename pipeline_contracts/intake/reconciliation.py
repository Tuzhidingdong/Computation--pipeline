"""Field-level Profile provenance and scope-aware reconciliation."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import fields as dataclass_fields, is_dataclass
from typing import Any

from .evidence import canonical_json, json_safe


_PROFILE_METADATA_KEYS = {
    "project_id", "profile_id", "profile_version", "schema_version", "version",
    "source_path", "source_uri", "source_sha256", "sha256", "values", "fields",
    "facts", "description", "label",
}


def _plain_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: getattr(value, item.name) for item in dataclass_fields(value)}
    if hasattr(value, "__dict__"):
        return {
            str(key): item for key, item in vars(value).items()
            if not str(key).startswith("_")
        }
    raise TypeError("profile must be a mapping or a typed object with public attributes")


def profile_metadata(profile: Any) -> dict[str, Any]:
    if profile is None:
        return {}
    raw = _plain_mapping(profile)
    version = raw.get("profile_version", raw.get("schema_version", raw.get("version")))
    source_sha = raw.get("source_sha256", raw.get("sha256"))
    return {
        "project_id": raw.get("project_id"),
        "profile_id": raw.get("profile_id"),
        "profile_version": version,
        "source_path": raw.get("source_path", raw.get("source_uri")),
        "source_sha256": source_sha,
    }


def _nested_value(root: Any, dotted_path: str) -> tuple[bool, Any]:
    if isinstance(root, Mapping) and dotted_path in root:
        return True, root[dotted_path]
    current = root
    for segment in dotted_path.split("."):
        if not isinstance(current, Mapping) or segment not in current:
            return False, None
        current = current[segment]
    return True, current


def _profile_values(raw: Mapping[str, Any]) -> Any:
    if isinstance(raw.get("values"), Mapping):
        return raw["values"]
    if isinstance(raw.get("fields"), Mapping):
        return raw["fields"]
    return {
        key: value for key, value in raw.items()
        if key not in _PROFILE_METADATA_KEYS
    }


def _scope(spec: Mapping[str, Any], field_path: str) -> dict[str, Any]:
    explicit = spec.get("scope")
    if isinstance(explicit, Mapping):
        result = dict(explicit)
    else:
        result = {}
    dimensions = spec.get("scope_dimensions")
    if isinstance(dimensions, (list, tuple)):
        result.setdefault("dimensions", [str(item) for item in dimensions])
    bindings = spec.get("scope_bindings")
    parts = field_path.split(".")
    if isinstance(bindings, Mapping):
        for dimension, binding in bindings.items():
            if isinstance(binding, int) and not isinstance(binding, bool):
                index = binding if binding >= 0 else len(parts) + binding
                if 0 <= index < len(parts):
                    result.setdefault(str(dimension), parts[index])
            elif isinstance(binding, str):
                if binding in parts:
                    index = parts.index(binding)
                    if index + 1 < len(parts):
                        result.setdefault(str(dimension), parts[index + 1])
    return result


def _profile_facts(
    profile: Any,
    *,
    field_path: str,
    profile_path: str,
    default_scope: Mapping[str, Any],
) -> list[dict[str, Any]]:
    if profile is None:
        return []
    raw = _plain_mapping(profile)
    result: list[dict[str, Any]] = []
    raw_facts = raw.get("facts")
    if isinstance(raw_facts, list):
        for item in raw_facts:
            if not isinstance(item, Mapping):
                continue
            path = item.get("field_path", item.get("path"))
            if path not in {field_path, profile_path} or "value" not in item:
                continue
            item_scope = item.get("scope")
            result.append({
                "source_kind": "profile",
                "source_path": item.get("source_path", profile_metadata(profile).get("source_path")),
                "value": json_safe(item["value"]),
                "scope": dict(item_scope) if isinstance(item_scope, Mapping) else dict(default_scope),
            })

    values = _profile_values(raw)
    found, value = _nested_value(values, profile_path)
    if not found and profile_path != field_path:
        found, value = _nested_value(values, field_path)
    if found:
        result.append({
            "source_kind": "profile",
            "source_path": profile_metadata(profile).get("source_path"),
            "value": json_safe(value),
            "scope": dict(default_scope),
        })
    return result


def collect_profile_facts(
    profile: Any,
    *,
    field_path: str,
    spec: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    scope = _scope(spec, field_path)
    profile_path = spec.get("profile_path")
    if not isinstance(profile_path, str) or not profile_path:
        profile_path = field_path
    facts = _profile_facts(
        profile, field_path=field_path, profile_path=profile_path,
        default_scope=scope,
    )
    return facts, scope


def reconcile_field(
    *,
    field_path: str,
    scope: Mapping[str, Any],
    owner_present: bool,
    owner_value: Any,
    owner_evidence_ids: list[str],
    profile_facts: list[Mapping[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Reconcile facts only when both canonical field and scope are identical.

    Profile values are reported as Profile facts. They are never copied into an
    owner claim or used to fill an omitted Intake field.
    """
    grouped: dict[str, dict[str, Any]] = {}
    scope_key = canonical_json(dict(scope))
    grouped[scope_key] = {
        "scope": dict(scope),
        "facts": [],
    }
    if owner_present:
        grouped[scope_key]["facts"].append({
            "source_kind": "owner_intake",
            "value": json_safe(owner_value),
            "evidence_ids": list(owner_evidence_ids),
        })

    for fact in profile_facts:
        fact_scope = fact.get("scope")
        fact_scope = dict(fact_scope) if isinstance(fact_scope, Mapping) else dict(scope)
        key = canonical_json(fact_scope)
        grouped.setdefault(key, {"scope": fact_scope, "facts": []})
        grouped[key]["facts"].append({
            "source_kind": "profile",
            "source_path": fact.get("source_path"),
            "value": json_safe(fact.get("value")),
            "evidence_ids": [],
        })

    rows: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for group in grouped.values():
        facts = group["facts"]
        if not facts:
            status = "both_missing"
        else:
            distinct = {canonical_json(item.get("value")) for item in facts}
            sources = {item["source_kind"] for item in facts}
            if len(distinct) > 1:
                status = "conflict"
            elif sources == {"owner_intake", "profile"}:
                status = "consistent"
            elif sources == {"profile"}:
                status = "profile_only"
            else:
                status = "intake_only"

        row = {
            "field": field_path,
            "field_path": field_path,
            "scope": dict(group["scope"]),
            "intake_value": json_safe(owner_value) if owner_present and canonical_json(dict(group["scope"])) == scope_key else None,
            "intake_status": "explicit" if owner_present and canonical_json(dict(group["scope"])) == scope_key else "pending",
            "intake_evidence_ids": list(owner_evidence_ids) if owner_present and canonical_json(dict(group["scope"])) == scope_key else [],
            "profile_values": [
                json_safe(item.get("value")) for item in facts if item["source_kind"] == "profile"
            ],
            "profile_sources": [
                item.get("source_path") for item in facts if item["source_kind"] == "profile"
            ],
            "status": status,
            "sources": facts,
        }
        rows.append(row)
        if status == "conflict":
            conflicts.append({
                "conflict_id": f"conflict-{len(conflicts) + 1:04d}",
                "field": field_path,
                "field_path": field_path,
                "scope": dict(group["scope"]),
                "status": "conflict",
                "reason": "Different source values exist for the same canonical field and scope; no value was selected.",
                "values": facts,
                "evidence_ids": sorted({
                    evidence_id
                    for item in facts
                    for evidence_id in item.get("evidence_ids", [])
                }),
            })
    # Preserve the legacy single-value Manifest projection when this field
    # has exactly one scope and one unambiguous Profile value. Multi-scope or
    # conflicting Profile facts remain available only in scoped_reconciliation;
    # never pick one scope/value merely to populate a compatibility alias.
    profile_entries = [
        item
        for group in grouped.values()
        for item in group["facts"]
        if item["source_kind"] == "profile"
    ]
    profile_values_by_json = {
        canonical_json(item.get("value")): item.get("value")
        for item in profile_entries
    }
    profile_sources = {
        canonical_json(item.get("source_path")): item.get("source_path")
        for item in profile_entries
    }
    single_profile_value = (
        json_safe(next(iter(profile_values_by_json.values())))
        if len(rows) == 1 and len(profile_values_by_json) == 1
        else None
    )
    single_profile_source = (
        next(iter(profile_sources.values()))
        if len(rows) == 1 and len(profile_sources) == 1
        else None
    )

    return {
        "field": field_path,
        "field_path": field_path,
        "scope": dict(scope),
        "status": rows[0]["status"] if len(rows) == 1 else "multi_scope",
        "profile_value": single_profile_value,
        "profile_source": single_profile_source,
        "scoped_reconciliation": rows,
    }, conflicts


def profile_field_provenance(
    *,
    field_path: str,
    facts: list[Mapping[str, Any]],
    profile_version: Any,
    profile_sha256: str | None,
    source_path: str | None,
    scope: Mapping[str, Any],
) -> dict[str, Any]:
    values = [fact.get("value") for fact in facts]
    return {
        "status": "profile" if facts else "profile_absent",
        "source_kind": "profile" if facts else "profile_not_provided",
        "source_path": source_path,
        "source_sha256": profile_sha256,
        "profile_version": profile_version,
        "field_path": field_path,
        "scope": dict(scope),
        "values": json_safe(values),
        "evidence_ids": [],
    }
