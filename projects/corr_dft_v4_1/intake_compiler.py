"""Deterministic CORR v4.1 TOML Intake -> existing Project Manifest compiler.

This is a project adapter. It does not alter the generic DOCX compiler or infer
scientific facts from Project Profile values.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Mapping
import hashlib
import json
import math
import re
import tomllib

from pipeline_contracts.plan_compiler import CompilationResult
from pipeline_contracts.plan_compiler.manifest import build_project_manifest

from .plan_rules import confirm_v41_resolutions, load_v41_profile


_CATALOG_PATH = Path(__file__).with_name("intake_field_catalog.json")
_PROFILE_PATH = Path(__file__).with_name("project_profile.json")
_PROFILE_SOURCE = "projects/corr_dft_v4_1/project_profile.json"
_PENDING_SENTINELS = {"tbd", "pending", "unknown", "not provided", "n/a", "na", "none"}
_ASSIGNMENT = re.compile(r"^\s*(?P<key>(?:[A-Za-z0-9_-]+|\"(?:\\.|[^\"])*\"|'[^']*')(?:\s*\.\s*(?:[A-Za-z0-9_-]+|\"(?:\\.|[^\"])*\"|'[^']*'))*)\s*=")
_TABLE = re.compile(r"^\s*(\[\[|\[)(.*?)(\]\]|\])\s*(?:#.*)?$")
_QUANTITY = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s+([A-Za-zÅå/0-9^.-]+)\s*$"
)


class V41IntakeCompilationError(ValueError):
    """An invalid TOML Intake with a deterministic field and/or source line locator."""


def _json_value(value: Any) -> Any:
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _json_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_value(v) for v in value]
    return value


def _strip_comment(line: str) -> str:
    quote = None
    escaped = False
    for index, char in enumerate(line):
        if quote:
            if quote == '"' and char == "\\" and not escaped:
                escaped = True
                continue
            if char == quote and not escaped:
                quote = None
            escaped = False
        elif char in {"'", '"'}:
            quote = char
        elif char == "#":
            return line[:index]
    return line


def _split_key_path(value: str) -> list[str]:
    """Split TOML dotted keys while preserving quoted key contents."""
    parts: list[str] = []
    token: list[str] = []
    quote = None
    escaped = False
    for char in value.strip():
        if quote:
            token.append(char)
            if quote == '"' and char == "\\" and not escaped:
                escaped = True
                continue
            if char == quote and not escaped:
                quote = None
            escaped = False
        elif char in {"'", '"'}:
            quote = char
            token.append(char)
        elif char == ".":
            raw = "".join(token).strip()
            if raw:
                parts.append(_decode_key(raw))
            token = []
        else:
            token.append(char)
    raw = "".join(token).strip()
    if raw:
        parts.append(_decode_key(raw))
    return parts


def _decode_key(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith('"') and raw.endswith('"'):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw[1:-1]
    if raw.startswith("'") and raw.endswith("'"):
        return raw[1:-1]
    return raw


def _source_index(source: str) -> tuple[dict[str, int], list[tuple[str, int]], dict[str, int]]:
    """Index explicit assignments, table declarations, and decision/pending rows."""
    line_by_path: dict[str, int] = {}
    assignments: list[tuple[str, int]] = []
    table_line_by_path: dict[str, int] = {}
    current: list[str] = []
    array_counts: dict[str, int] = {}
    for number, raw_line in enumerate(source.splitlines(), start=1):
        line = _strip_comment(raw_line).strip()
        if not line:
            continue
        table_match = _TABLE.match(line)
        if table_match:
            opening, raw_path, closing = table_match.groups()
            if (opening == "[[" and closing != "]]") or (opening == "[" and closing != "]"):
                continue
            parts = _split_key_path(raw_path)
            if not parts:
                continue
            table_key = ".".join(parts)
            if opening == "[[":
                array_counts[table_key] = array_counts.get(table_key, 0) + 1
                current = parts + [f"#{array_counts[table_key] - 1}"]
            else:
                current = parts
            table_line_by_path[".".join(current)] = number
            continue
        match = _ASSIGNMENT.match(line)
        if not match:
            continue
        key_parts = _split_key_path(match.group("key"))
        if not key_parts:
            continue
        full_parts = [*current, *key_parts]
        path = ".".join(full_parts)
        assignments.append((path, number))
        line_by_path.setdefault(path, number)
    return line_by_path, assignments, table_line_by_path


def _catalog() -> tuple[dict[str, dict], dict[str, Any]]:
    try:
        raw = json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"v4.1 Intake field catalog cannot be loaded: {exc}") from exc
    if (
        raw.get("catalog_schema_version") != "1.0.0"
        or raw.get("intake_schema_version") != "1.0.0"
        or raw.get("project_id") != "corr_dft_v4_1"
        or not isinstance(raw.get("fields"), list)
    ):
        raise RuntimeError("v4.1 Intake field catalog metadata is invalid")
    fields: dict[str, dict] = {}
    for item in raw["fields"]:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise RuntimeError("v4.1 Intake field catalog contains a malformed field")
        path = item["path"]
        if path in fields:
            raise RuntimeError(f"v4.1 Intake field catalog contains duplicate path: {path}")
        fields[path] = item
    return fields, raw


def _known_table_paths(fields: Mapping[str, Mapping[str, Any]]) -> set[str]:
    result = {"pending_fields", "decision_records"}
    for path in fields:
        parts = path.split(".")
        result.update(".".join(parts[:index]) for index in range(1, len(parts)))
    return result


def _assignment_catalog_path(path: str) -> str | None:
    if path.startswith("pending_fields.#") or path.startswith("decision_records.#"):
        return None
    return path


def _validate_keys(
    assignments: list[tuple[str, int]],
    table_lines: Mapping[str, int],
    catalog: Mapping[str, Mapping[str, Any]],
) -> None:
    seen: dict[str, int] = {}
    for path, line in assignments:
        if path.startswith("pending_fields.#"):
            # Canonical spelling used by the shared template; retain legacy "path".
            allowed = {"field_path", "path", "reason"}
            field = path.rsplit(".", 1)[-1]
            if field not in allowed:
                raise V41IntakeCompilationError(
                    f"unknown pending_fields key '{field}' at line {line}"
                )
            continue
        if path.startswith("decision_records.#"):
            allowed = {
                "decision_id", "decision", "status", "value", "confirmed_by", "rationale",
                "evidence_refs", "selected_fragment_spin_candidates",
            }
            field = path.rsplit(".", 1)[-1]
            if field not in allowed:
                raise V41IntakeCompilationError(
                    f"unknown decision_records key '{field}' at line {line}"
                )
            continue
        if path not in catalog:
            raise V41IntakeCompilationError(
                f"unknown Intake field '{path}' at line {line}; use a canonical path from intake_field_catalog.json"
            )
        if path in seen:
            raise V41IntakeCompilationError(
                f"duplicate TOML key '{path}' at line {line}; first declared at line {seen[path]}"
            )
        seen[path] = line

    known_tables = _known_table_paths(catalog)
    for path, line in table_lines.items():
        clean = re.sub(r"\.#\d+$", "", path)
        if clean not in known_tables:
            raise V41IntakeCompilationError(
                f"unknown TOML table '[{clean}]' at line {line}"
            )


def _get_path(data: Mapping[str, Any], path: str) -> Any:
    current: Any = data
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return _MISSING
        current = current[part]
    return current


class _Missing:
    pass


_MISSING = _Missing()


def _is_pending(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        cleaned = value.strip()
        return not cleaned or cleaned.casefold() in _PENDING_SENTINELS
    if isinstance(value, (list, dict)):
        return not value
    return False


def _normalise_unit(value: str) -> str:
    token = value.strip().casefold().replace("å", "angstrom")
    token = token.replace(" ", "")
    aliases = {
        "angstroms": "angstrom",
        "ev/angstrom": "ev/angstrom",
        "ev/å": "ev/angstrom",
        "hartree": "ha",
        "vvsrhe": "v",
    }
    return aliases.get(token, token)


def _coerce_value(
    path: str,
    raw_value: Any,
    spec: Mapping[str, Any],
    line: int,
) -> tuple[Any, str | None]:
    expected_type = spec["type"]
    expected_unit = spec.get("unit")
    value = raw_value
    actual_unit: str | None = expected_unit if isinstance(expected_unit, str) else None

    if expected_type in {"integer", "number"} and isinstance(value, str):
        match = _QUANTITY.fullmatch(value)
        if match:
            number_text, actual_unit = match.groups()
            value = float(number_text) if any(x in number_text.casefold() for x in (".", "e")) else int(number_text)
            if expected_unit and _normalise_unit(actual_unit) != _normalise_unit(expected_unit):
                raise V41IntakeCompilationError(
                    f"invalid unit '{actual_unit}' for {path} at line {line}; expected '{expected_unit}'"
                )

    valid = False
    if expected_type == "string":
        valid = isinstance(value, str)
    elif expected_type == "integer":
        valid = isinstance(value, int) and not isinstance(value, bool)
    elif expected_type == "number":
        valid = isinstance(value, (int, float)) and not isinstance(value, bool)
    elif expected_type == "boolean":
        valid = isinstance(value, bool)
    elif expected_type == "string_array":
        valid = isinstance(value, list) and all(isinstance(x, str) for x in value)
    elif expected_type == "integer_array":
        valid = isinstance(value, list) and all(
            isinstance(x, int) and not isinstance(x, bool) for x in value
        )
    elif expected_type == "object":
        valid = isinstance(value, dict)
    if not valid:
        raise V41IntakeCompilationError(
            f"invalid type for {path} at line {line}; expected {expected_type}, received {type(value).__name__}"
        )

    if expected_type in {"integer", "number"} and expected_unit and actual_unit:
        if _normalise_unit(actual_unit) != _normalise_unit(expected_unit):
            raise V41IntakeCompilationError(
                f"invalid unit '{actual_unit}' for {path} at line {line}; expected '{expected_unit}'"
            )
    if expected_type == "number" and isinstance(value, float) and not math.isfinite(value):
        raise V41IntakeCompilationError(f"non-finite number for {path} at line {line}")
    if expected_type == "integer" and isinstance(value, float):
        if not value.is_integer():
            raise V41IntakeCompilationError(f"non-integral value for {path} at line {line}")
        value = int(value)

    allowed = spec.get("allowed_values")
    if allowed is not None and value not in allowed:
        raise V41IntakeCompilationError(
            f"invalid value for {path} at line {line}; allowed values: {allowed!r}"
        )
    return value, actual_unit


def _canonical_profile_value(profile: Mapping[str, Any], path: str | None) -> Any:
    if not path:
        return _MISSING
    return _get_path(profile, path)


def _context_for(path: str) -> dict[str, Any]:
    parts = path.split(".")
    context: dict[str, Any] = {}
    if len(parts) > 1 and parts[0] == "systems":
        context["system_id"] = parts[1]
        # The third path segment is a model only for nested model fields.
        # A direct systems.<system_id>.system_id field is the fixed scope
        # identity itself, not a model named "system_id".
        if len(parts) > 3:
            context["model_id"] = parts[2]
    elif len(parts) > 1 and parts[0] in {"tasks", "resources"}:
        context["work_package"] = parts[1]
    elif len(parts) > 1 and parts[0] == "artifacts":
        context["artifact_id"] = parts[1]
    return context


def _evidence_id(path: str) -> str:
    # Stable per canonical field so a separate DecisionRecord in the same TOML
    # can cite the field without a circular dependency on the whole-file SHA.
    digest = hashlib.sha256(f"corr_dft_v4_1:{path}".encode("utf-8")).hexdigest()[:20]
    return f"intake-field-{digest}"


def _pending_record(
    path: str,
    reason: str,
    spec: Mapping[str, Any],
    *,
    line: int | None = None,
    evidence_ids: list[str] | None = None,
) -> dict:
    result = {
        "field": path,
        "field_path": path,
        "status": "pending",
        "reason": reason,
        "stage": spec.get("stage"),
        "missing_behavior": spec.get("missing_behavior"),
        "evidence_ids": list(evidence_ids or []),
    }
    if line is not None:
        result["source"] = {"line": line, "record": f"line={line};field={path}"}
    return result


def _profile_projection(
    catalog_fields: Mapping[str, Mapping[str, Any]],
    profile: Mapping[str, Any],
    intake_values: Mapping[str, Any],
    evidence_ids: Mapping[str, str],
    confirmed_decisions: Mapping[str, Mapping[str, Any]],
) -> tuple[dict, list[dict]]:
    provenance: dict[str, dict] = {}
    reconciliation: list[dict] = []
    for path, spec in catalog_fields.items():
        profile_value = _canonical_profile_value(profile, spec.get("profile_path"))
        intake_value = intake_values.get(path, _MISSING)
        decision = confirmed_decisions.get(path)
        decision_confirms_value = (
            decision is not None
            and (
                decision.get("value", _MISSING) is _MISSING
                or decision.get("value") == intake_value
            )
        )
        if intake_value is _MISSING:
            status = "profile_only" if profile_value is not _MISSING and profile_value is not None else "both_missing"
        elif profile_value is not _MISSING and profile_value is not None and intake_value != profile_value:
            status = "conflict"
        elif (
            profile_value is not _MISSING
            and profile_value is not None
            and intake_value is not _MISSING
            and intake_value == profile_value
        ):
            # Reconciliation answers whether two sources agree. Approval is a
            # separate axis retained in decision_status; agreement is not approval.
            status = "consistent"
        elif spec.get("owner_confirmation_required", False) and not decision_confirms_value:
            status = "owner_decision_pending"
        elif decision_confirms_value:
            status = "intake_only"
        elif profile_value is not _MISSING and profile_value is not None:
            status = "consistent"
        else:
            status = "intake_only"

        evidence_id = evidence_ids.get(path)
        has_profile_mapping = bool(spec.get("profile_path"))
        provenance[path] = {
            "status": "profile" if has_profile_mapping else "catalog_only",
            "source_kind": "profile" if has_profile_mapping else "catalog",
            "source_path": _PROFILE_SOURCE if has_profile_mapping else "projects/corr_dft_v4_1/intake_field_catalog.json",
            "profile_field": path if has_profile_mapping else None,
            "evidence_ids": [],
            "reconciliation_status": status,
        }
        reconciliation.append({
            "field": path,
            "profile_value": None if profile_value is _MISSING else _json_value(profile_value),
            "profile_source": _PROFILE_SOURCE if profile_value is not _MISSING else None,
            "profile_path": spec.get("profile_path"),
            "intake_value": None if intake_value is _MISSING else _json_value(intake_value),
            "intake_evidence_ids": [evidence_id] if evidence_id else [],
            "intake_status": "explicit" if intake_value is not _MISSING else "pending",
            "decision_status": "confirmed" if decision_confirms_value else "pending",
            "status": status,
        })
    return provenance, reconciliation


def _decision_records(
    data: Mapping[str, Any],
    line_index: Mapping[str, int],
    known_evidence: set[str],
) -> list[dict]:
    raw_records = data.get("decision_records", [])
    if not isinstance(raw_records, list):
        raise V41IntakeCompilationError("decision_records must be an array of TOML tables")
    result = []
    seen_decision_ids: set[str] = set()
    for index, raw in enumerate(raw_records):
        if not isinstance(raw, dict):
            raise V41IntakeCompilationError(f"decision_records[{index}] must be a table")
        decision_id = raw.get("decision_id")
        if not isinstance(decision_id, str) or not decision_id.strip():
            raise V41IntakeCompilationError(f"decision_records[{index}].decision_id is required")
        if decision_id in seen_decision_ids:
            raise V41IntakeCompilationError(f"duplicate decision_id '{decision_id}' in decision_records")
        seen_decision_ids.add(decision_id)
        decision = raw.get("decision")
        status = raw.get("status", "pending")
        if not isinstance(decision, str) or not decision.strip():
            raise V41IntakeCompilationError(f"decision_records[{index}].decision is required")
        if not isinstance(status, str) or status not in {"pending", "confirmed", "rejected"}:
            raise V41IntakeCompilationError(f"decision_records[{index}].status must be pending, confirmed or rejected")
        if status == "confirmed":
            if (
                not isinstance(raw.get("confirmed_by"), str) or not raw["confirmed_by"].strip()
                or not isinstance(raw.get("rationale"), str) or not raw["rationale"].strip()
                or not isinstance(raw.get("evidence_refs"), list) or not raw["evidence_refs"]
                or "value" not in raw
            ):
                raise V41IntakeCompilationError(
                    f"confirmed decision_records[{index}] requires confirmed_by, rationale and evidence_refs"
                )
        evidence_refs = raw.get("evidence_refs", [])
        if not isinstance(evidence_refs, list) or not all(isinstance(x, str) and x for x in evidence_refs):
            raise V41IntakeCompilationError(f"decision_records[{index}].evidence_refs must be an array of evidence IDs")
        missing = sorted(set(evidence_refs) - known_evidence)
        if missing:
            raise V41IntakeCompilationError(
                f"decision_records[{index}].evidence_refs contains unknown IDs: {missing}"
            )
        allowed_decisions = {
            item["path"] for item in _catalog()[0].values()
            if item.get("owner_confirmation_required", False)
        } | {"wp1_fragment_spin_count_resolution"}
        if decision not in allowed_decisions:
            raise V41IntakeCompilationError(
                f"decision_records[{index}].decision references an unknown/non-owner field: {decision}"
            )
        record = {
            "decision_id": decision_id,
            "decision": decision,
            "status": status,
            "confirmed_by": raw.get("confirmed_by"),
            "rationale": raw.get("rationale"),
            "evidence_refs": list(evidence_refs),
            "source": {
                "line": line_index.get(f"decision_records.#{index}.decision"),
                "record": f"decision_records[{index}]",
            },
        }
        if "value" in raw:
            record["value"] = _json_value(raw["value"])
        if "selected_fragment_spin_candidates" in raw:
            record["selected_fragment_spin_candidates"] = _json_value(raw["selected_fragment_spin_candidates"])
        result.append(record)
    return result


def _confirmed_decision_map(records: list[dict]) -> dict[str, dict]:
    result = {
        item["decision"]: item
        for item in records
        if item.get("status") == "confirmed"
    }
    spin = result.get("wp1_fragment_spin_count_resolution") or result.get(
        "tasks.WP1.isolated_fragment_spin_candidates"
    )
    if spin and spin.get("value") == "retain_all_six":
        profile = load_v41_profile()
        expected = [
            f"{fragment}:M{int(multiplicity)}"
            for fragment, values in profile["tasks"]["WP1"]["isolated_fragment_spin_candidates"].items()
            for multiplicity in values
        ]
        if spin.get("selected_fragment_spin_candidates") == expected:
            for fragment, values in profile["tasks"]["WP1"]["isolated_fragment_spin_candidates"].items():
                field_decision = dict(spin)
                field_decision["value"] = list(values)
                result[f"tasks.WP1.isolated_fragment_spin_candidates.{fragment}"] = field_decision
            count_decision = dict(spin)
            count_decision["value"] = 6
            result["tasks.WP1.isolated_fragment_spin_candidate_count"] = count_decision
            result["tasks.WP1.summary_fragment_single_point_count"] = dict(count_decision)
    return result


def _resolve_wp1_if_approved(
    manifest: dict,
    decisions: list[dict],
    intake_values: Mapping[str, Any],
) -> dict:
    orientation = next((
        item for item in decisions
        if item.get("status") == "confirmed"
        and item.get("decision") == "tasks.WP1.orientation_scope"
    ), None)
    spin = next((
        item for item in decisions
        if item.get("status") == "confirmed"
        and item.get("decision") in {
            "wp1_fragment_spin_count_resolution",
            "tasks.WP1.isolated_fragment_spin_candidates",
        }
    ), None)
    if not orientation or not spin:
        return manifest

    profile = load_v41_profile()
    expected_ids = [
        f"{fragment}:M{int(multiplicity)}"
        for fragment, values in profile["tasks"]["WP1"]["isolated_fragment_spin_candidates"].items()
        for multiplicity in values
    ]
    orientation_value = orientation.get("value", intake_values.get("tasks.WP1.orientation_scope"))
    resolution_value = spin.get("value")
    selected = spin.get("selected_fragment_spin_candidates")
    if selected is None:
        selected = intake_values.get("tasks.WP1.isolated_fragment_spin_candidates")
        if isinstance(selected, Mapping):
            selected = [
                f"{fragment}:M{int(multiplicity)}"
                for fragment, values in selected.items()
                for multiplicity in values
            ]
    if (
        orientation_value != "per_catalyst"
        or resolution_value != "retain_all_six"
        or selected != expected_ids
    ):
        return manifest
    if intake_values.get("tasks.WP1.orientation_scope") != orientation_value:
        return manifest
    expected_map = profile["tasks"]["WP1"]["isolated_fragment_spin_candidates"]
    supplied_map = {
        fragment: intake_values.get(f"tasks.WP1.isolated_fragment_spin_candidates.{fragment}")
        for fragment in expected_map
    }
    if supplied_map != expected_map:
        return manifest
    if (
        intake_values.get("tasks.WP1.isolated_fragment_spin_candidate_count") != 6
        or intake_values.get("tasks.WP1.summary_fragment_single_point_count") != 6
    ):
        return manifest

    combined_rationale = (
        f"Intake DecisionRecords: orientation_scope={orientation_value}; "
        f"orientation rationale: {orientation.get('rationale')}; "
        f"fragment_spin_resolution={resolution_value}; spin rationale: {spin.get('rationale')}; "
        f"source records {orientation.get('source')} and {spin.get('source')}."
    )
    confirmer = orientation.get("confirmed_by")
    if confirmer != spin.get("confirmed_by"):
        return manifest
    resolved = confirm_v41_resolutions(
        manifest,
        orientation_scope="per_catalyst",
        fragment_spin_resolution="retain_all_six",
        selected_fragment_spin_candidates=expected_ids,
        confirmed_by=confirmer,
        rationale=combined_rationale,
    )
    resolved["intake_decision_records"] = deepcopy(decisions)
    return resolved



def compile_v41_intake(intake_path: str | Path, *, plan_version: str | None = None) -> CompilationResult:
    """Compatibility wrapper over the task-agnostic Intake compiler.

    CORR-specific schema mapping and WP1 policy live in intake_adapter.py. The
    existing DOCX compiler and downstream Manifest/Planner contracts are unchanged.
    """
    from .intake_adapter import compile_v41_intake_generic

    return compile_v41_intake_generic(intake_path, plan_version=plan_version)


__all__ = ["V41IntakeCompilationError", "compile_v41_intake"]
