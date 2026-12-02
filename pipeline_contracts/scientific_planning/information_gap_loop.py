"""Run-scoped, provenance-safe scientific information clarification loop.

The service is transport-neutral: callers evaluate the current Manifest/Planning
Input/Planner result, record a user answer, then invoke the normal planning path
again. Answers are immutable sidecar records, never EvidenceRefs or approvals.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .bundle import canonical_sha256, seal_object, write_immutable_json


CLARIFICATION_SCHEMA_VERSION = "1.0.0"
_RECORD_TYPE = "ScientificClarificationRecord"
_SOFTWARE_CODES = {
    "MODEL_BUILDER_UNAVAILABLE",
    "MODEL_BUILDER_SCOPE_UNAVAILABLE",
    "MODEL_CANDIDATE_ENUMERATOR_UNAVAILABLE",
    "MODEL_BUILDER_CAPABILITY_MISSING",
    "STRUCTURE_PLUGIN_REGISTRY_UNAVAILABLE",
    "STRUCTURE_PLUGIN_UNAVAILABLE",
    "PARSER_UNAVAILABLE",
    "SOFTWARE_CAPABILITY_MISSING",
    "TOOL_UNAVAILABLE",
}
_TECHNICAL_MARKERS = (
    "SHA_MISMATCH", "HASH_MISMATCH", "INTEGRITY", "CORRUPT", "FILE_NOT_FOUND",
    "PATH_UNRESOLVED", "ARTIFACT_INVALID", "ARTIFACT_REJECTED", "READBACK_FAILED",
    "READ_BACK_FAILED", "PARSE_FAILED", "PARSER_ERROR", "IO_ERROR", "PERMISSION_DENIED",
    "SCHEMA_INVALID", "SOURCE_INVALID", "TARGET_MISMATCH", "RUN_BINDING_MISMATCH",
)
_GEOMETRY_FIELDS = {
    "shape", "element", "lattice_constant_angstrom", "vacuum_angstrom",
    "number_of_shells", "p", "q", "r", "length", "cutoff", "surfaces",
    "surface_energies_ev_angstrom2", "target_atom_count", "lattice_structure",
    "rounding", "builder_parameters", "geometry_parameters",
}
_METADATA_KEYS = {
    "claim_id", "source_id", "evidence_id", "evidence_ids", "evidence_refs",
    "source_refs", "source_uri", "source_type", "source_sha256", "locator",
    "status", "claim_status", "confirmation_status", "captured_at", "field",
    "field_path", "source_field", "key", "unit", "units", "notes", "rationale",
    "why_decisive", "minimum_question", "question", "description",
    "normalized_value", "raw_value", "value", "target_id", "project_id",
    "project_run_id", "artifact_id", "artifact_sha256", "sha256",
}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _sequence(value: Any) -> list[Any]:
    return list(value) if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) else []


def _sha(value: Any) -> str:
    return canonical_sha256(value)


def _field_leaf(path: Any) -> str:
    token = str(path or "").strip().replace("[", ".").replace("]", "")
    parts = [part for part in re.split(r"[./]+", token) if part]
    return parts[-1].casefold().replace("-", "_").replace(" ", "_") if parts else ""


def _normal_field(path: Any) -> str:
    token = str(path or "").strip().casefold().replace("-", "_").replace(" ", "_")
    token = token.replace("[", ".").replace("]", "")
    return ".".join(part for part in token.split(".") if part)


def _source_refs_for_record(record: Mapping[str, Any], evidence_by_id: Mapping[str, Mapping[str, Any]]) -> list[dict]:
    refs: list[dict] = []
    direct = record.get("evidence_refs")
    if isinstance(direct, list):
        refs.extend(dict(item) for item in direct if isinstance(item, Mapping))
    ids = record.get("evidence_ids")
    if not isinstance(ids, list):
        one = record.get("evidence_id")
        ids = [one] if one else []
    for item in ids:
        ref = evidence_by_id.get(str(item))
        if isinstance(ref, Mapping):
            refs.append(dict(ref))
    unique: dict[str, dict] = {}
    for ref in refs:
        if ref.get("evidence_id"):
            unique[str(ref["evidence_id"])] = ref
    return [unique[key] for key in sorted(unique)]


def _collect_known_values(
    manifest: Mapping[str, Any],
    planning_input: Mapping[str, Any],
    profile: Mapping[str, Any],
    bound_artifacts: Sequence[Any],
) -> list[dict[str, Any]]:
    """Collect explicit field values and source identities without treating them as evidence."""
    evidence_by_id = {
        str(item.get("evidence_id")): item
        for item in _sequence(planning_input.get("evidence_refs"))
        if isinstance(item, Mapping) and item.get("evidence_id")
    }
    for item in _sequence(manifest.get("evidence_refs")):
        if isinstance(item, Mapping) and item.get("evidence_id"):
            evidence_by_id[str(item["evidence_id"])] = item

    found: list[dict[str, Any]] = []

    def add(path: str, value: Any, origin: str, record: Mapping[str, Any] | None = None) -> None:
        if not path or value is None:
            return
        row = dict(record or {})
        refs = _source_refs_for_record(row, evidence_by_id)
        specific_id = (
            row.get("source_id") or row.get("evidence_id") or row.get("artifact_id")
            or row.get("claim_id")
        )
        source_id = str(specific_id) if specific_id else origin + ":" + path
        source_kind = origin.upper()
        if row.get("source_type"):
            source_kind = str(row["source_type"]).upper()
        found.append({
            "field_path": path,
            "field_leaf": _field_leaf(path),
            "value": deepcopy(value),
            "value_sha256": _sha(value),
            "provenance": {
                "source_kind": source_kind,
                "source_id": source_id,
                "path": path,
                "source_uri": row.get("source_uri"),
                "source_sha256": row.get("source_sha256"),
                "artifact_id": row.get("artifact_id"),
                "claim_id": row.get("claim_id"),
                "evidence_refs": refs,
            },
        })

    def walk(value: Any, origin: str, prefix: str = "") -> None:
        if isinstance(value, Mapping):
            record_path = (
                value.get("field_path") or value.get("field")
                or value.get("source_field") or value.get("key")
            )
            has_value = any(name in value for name in ("normalized_value", "value", "raw_value"))
            if record_path and has_value:
                chosen = next(
                    (value[name] for name in ("normalized_value", "value", "raw_value") if name in value),
                    None,
                )
                add(str(record_path), chosen, origin, value)
            for key, child in value.items():
                name = str(key)
                if name in _METADATA_KEYS:
                    continue
                path = name if not prefix else prefix + "." + name
                if isinstance(child, Mapping):
                    walk(child, origin, path)
                elif isinstance(child, list):
                    if child and all(not isinstance(item, (Mapping, list)) for item in child):
                        add(path, child, origin, value)
                    else:
                        walk(child, origin, path)
                elif child is not None:
                    add(path, child, origin, value)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, origin, f"{prefix}[{index}]")

    walk(manifest, "manifest")
    walk(planning_input, "planning_input")
    walk(profile, "profile")
    for index, artifact in enumerate(bound_artifacts):
        if isinstance(artifact, Mapping):
            identity = artifact.get("artifact_id") or artifact.get("object_id") or artifact.get("sha256") or str(index)
            walk(artifact, "artifact:" + str(identity))
    # Merge identical values while retaining every independent source identity.
    deduped: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in found:
        key = (row["field_leaf"], row["value_sha256"], row["provenance"]["source_id"])
        deduped[key] = row
    return list(deduped.values())


def _group_values(values: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for row in values:
        digest = str(row.get("value_sha256") or _sha(row.get("value")))
        group = grouped.setdefault(digest, {
            "value": deepcopy(row.get("value")),
            "value_sha256": digest,
            "provenance": [],
            "source_refs": [],
        })
        provenance = deepcopy(row.get("provenance") or {})
        if provenance not in group["provenance"]:
            group["provenance"].append(provenance)
        for ref in _sequence(provenance.get("evidence_refs")):
            if isinstance(ref, Mapping) and ref not in group["source_refs"]:
                group["source_refs"].append(dict(ref))
    result = list(grouped.values())
    for group in result:
        group["provenance"].sort(key=lambda item: (str(item.get("source_kind")), str(item.get("source_id"))))
        group["source_refs"].sort(key=lambda item: str(item.get("evidence_id") or ""))
    return result


def _gap_code(gap: Mapping[str, Any]) -> str:
    return str(gap.get("code") or gap.get("blocker_code") or "").strip().upper()


def _classify_gap(gap: Mapping[str, Any], *, implementation: bool = False) -> str:
    code = _gap_code(gap)
    if implementation:
        return "MISSING_SOFTWARE_CAPABILITY"
    if code in _SOFTWARE_CODES or any(token in code for token in ("PLUGIN_UNAVAILABLE", "BUILDER_UNAVAILABLE", "PARSER_UNAVAILABLE", "CAPABILITY_UNAVAILABLE", "TOOL_UNAVAILABLE")):
        return "MISSING_SOFTWARE_CAPABILITY"
    if any(marker in code for marker in _TECHNICAL_MARKERS):
        return "TECHNICAL_OR_FILE_INTEGRITY_FAILURE"
    if "CONFLICT" in code or "AMBIGUOUS" in code:
        return "CONFLICTING_SOURCE_VALUES"
    return "MISSING_SCIENTIFIC_INFORMATION"


def _has_supplied_structure(
    planner_result: Mapping[str, Any],
    bound_artifacts: Sequence[Any],
) -> bool:
    recipe = _mapping(planner_result.get("model_recipe"))
    target = _mapping(recipe.get("target_definition"))
    if str(target.get("model_origin") or "").upper() == "SUPPLIED":
        return True
    for ref in _sequence(recipe.get("input_artifact_refs")) + _sequence(recipe.get("source_artifact_refs")):
        if isinstance(ref, Mapping) and str(ref.get("object_type") or "").casefold() == "dataanalysisartifact":
            return True
    for step in _sequence(recipe.get("construction_steps")):
        if isinstance(step, Mapping) and str(step.get("operation_id") or "").casefold() in {
            "load_structure_model", "import_structure", "load_existing_structure",
        }:
            return True
    for item in bound_artifacts:
        if not isinstance(item, Mapping):
            continue
        role = str(item.get("semantic_role") or item.get("artifact_role") or item.get("data_type") or "").casefold()
        kind = str(item.get("object_type") or item.get("artifact_type") or "").casefold()
        if "structure" in role and (not kind or kind == "dataanalysisartifact"):
            return True
    return False


def _is_builder_geometry_gap(gap: Mapping[str, Any]) -> bool:
    field_path = _normal_field(gap.get("field_path"))
    leaf = _field_leaf(field_path)
    return (
        leaf in _GEOMETRY_FIELDS
        and ("construction_steps.parameters" in field_path or "builder" in field_path or "geometry" in field_path)
    )


def _owner_requirements(planner_result: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in _sequence(planner_result.get("owner_decision_requirements")):
        if isinstance(item, Mapping):
            rows.append({
                "classification": "FORMAL_OWNER_DECISION_REQUIRED",
                "field_path": str(item.get("field_path") or item.get("subject") or ""),
                "reason": str(item.get("reason") or item.get("why_decisive") or "A trusted Owner decision is required."),
                "requirement": deepcopy(dict(item)),
            })
    for item in _sequence(planner_result.get("decision_proposals")):
        if not isinstance(item, Mapping):
            continue
        decision = _mapping(item.get("decision_record"))
        if item.get("requires_user_approval") or decision.get("requires_user_approval") or item.get("classification") == "GENUINE_SCIENTIFIC_DECISION":
            rows.append({
                "classification": "FORMAL_OWNER_DECISION_REQUIRED",
                "field_path": str(item.get("field_path") or item.get("subject") or decision.get("subject") or ""),
                "reason": str(item.get("question") or item.get("recommendation_rationale") or "A formal scientific decision requires the existing trusted authorization flow."),
                "requirement": deepcopy(dict(item)),
            })
    unique: dict[str, dict[str, Any]] = {}
    for row in rows:
        unique[_sha(row)] = row
    return list(unique.values())


def _record_digest_is_valid(record: Mapping[str, Any]) -> bool:
    digest = record.get("record_sha256")
    if not isinstance(digest, str) or len(digest) != 64:
        return False
    body = dict(record)
    body.pop("record_sha256", None)
    return _sha(body) == digest


def _safe_segment(value: str) -> str:
    token = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip()).strip(".-")
    return (token or "unscoped")[:72]


class ScientificInformationGapLoop:
    """Stable API for evaluation, immutable answers and deterministic replanning."""

    def __init__(
        self,
        run_root: str | Path,
        *,
        project_id: str,
        project_run_id: str,
    ) -> None:
        self.run_root = Path(run_root)
        self.project_id = str(project_id)
        self.project_run_id = str(project_run_id)
        self.root = self.run_root / "scientific_clarifications"
        self.records_root = self.root / "records"
        self.states_root = self.root / "states"

    def _context(
        self,
        *,
        manifest: Mapping[str, Any],
        planning_input: Mapping[str, Any],
        profile: Mapping[str, Any],
        profile_sha256: str | None,
        bound_artifacts: Sequence[Any],
        target_id: str | None,
        planner_result: Mapping[str, Any],
    ) -> dict[str, Any]:
        project = _mapping(planning_input.get("project"))
        provenance = _mapping(planning_input.get("provenance"))
        manifest_sha = str(
            project.get("manifest_sha256") or planning_input.get("manifest_sha256")
            or provenance.get("manifest_sha256") or ""
        ).lower()
        if len(manifest_sha) != 64:
            manifest_sha = _sha(manifest)
        planning_sha = _sha(planning_input)
        profile_sha = str(profile_sha256 or "").lower()
        if len(profile_sha) != 64:
            profile_sha = _sha(profile)
        chosen_target = str(
            target_id or project.get("target_id") or planning_input.get("target_id") or ""
        )
        source_refs = [
            dict(item) for item in _sequence(planning_input.get("evidence_refs"))
            if isinstance(item, Mapping)
        ]
        source_refs.sort(key=lambda item: str(item.get("evidence_id") or _sha(item)))
        artifact_refs = [deepcopy(item) for item in bound_artifacts]
        artifact_refs.sort(key=lambda item: _sha(item))
        planner_context = {
            "model_recipe": planner_result.get("model_recipe"),
            "evidence_gaps": planner_result.get("evidence_gaps") or [],
            "implementation_gaps": planner_result.get("implementation_gaps") or [],
            "decision_proposals": planner_result.get("decision_proposals") or [],
            "owner_decision_requirements": planner_result.get("owner_decision_requirements") or [],
        }
        context = {
            "project_id": self.project_id,
            "project_run_id": self.project_run_id,
            "target_id": chosen_target or None,
            "parent_manifest_sha256": manifest_sha,
            "parent_planning_input_sha256": planning_sha,
            "parent_planner_result_sha256": _sha(planner_context),
            "parent_profile_sha256": profile_sha,
            "source_refs": source_refs,
            "bound_artifact_refs": artifact_refs,
        }
        context["context_sha256"] = _sha(context)
        return context

    def _load_records(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        valid: list[dict[str, Any]] = []
        corrupt: list[dict[str, Any]] = []
        if not self.records_root.exists():
            return valid, corrupt
        for path in sorted(self.records_root.glob("*.json")):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                corrupt.append({
                    "code": "CLARIFICATION_RECORD_UNREADABLE",
                    "path": str(path),
                    "message": type(exc).__name__ + ": " + str(exc),
                })
                continue
            if not isinstance(record, Mapping) or not _record_digest_is_valid(record):
                corrupt.append({
                    "code": "CLARIFICATION_RECORD_DIGEST_INVALID",
                    "path": str(path),
                    "message": "Immutable clarification record failed its content-digest check.",
                })
                continue
            if (
                str(record.get("project_id") or "") == self.project_id
                and str(record.get("project_run_id") or "") == self.project_run_id
            ):
                valid.append(dict(record))
        return valid, corrupt

    def evaluate(
        self,
        *,
        manifest: Mapping[str, Any],
        planning_input: Mapping[str, Any],
        planner_result: Mapping[str, Any],
        profile: Mapping[str, Any] | None = None,
        profile_sha256: str | None = None,
        bound_artifacts: Sequence[Any] = (),
        target_id: str | None = None,
    ) -> dict[str, Any]:
        """Inspect all current sources and same-Run answers before emitting questions."""
        profile_value = _mapping(profile)
        context = self._context(
            manifest=manifest,
            planning_input=planning_input,
            profile=profile_value,
            profile_sha256=profile_sha256,
            bound_artifacts=bound_artifacts,
            target_id=target_id,
            planner_result=planner_result,
        )
        known = _collect_known_values(manifest, planning_input, profile_value, bound_artifacts)
        valid_records, corrupt_records = self._load_records()
        current_records: list[dict[str, Any]] = []
        invalidated: list[dict[str, Any]] = []
        for record in valid_records:
            fields = (
                "target_id", "parent_manifest_sha256", "parent_planning_input_sha256",
                "parent_planner_result_sha256", "parent_profile_sha256", "context_sha256",
            )
            changed = [
                name for name in fields
                if record.get(name) != context.get("target_id" if name == "target_id" else name)
            ]
            if changed:
                invalidated.append({
                    "clarification_id": record.get("clarification_id"),
                    "record_sha256": record.get("record_sha256"),
                    "field_path": record.get("field_path"),
                    "invalidated_fields": changed,
                    "reason": "The Manifest, Planning Input, Profile, target or bound source context changed.",
                })
            else:
                current_records.append(record)

        current_records.sort(key=lambda row: (
            str(row.get("field_path") or ""), int(row.get("version") or 0),
            str(row.get("answered_at") or ""),
        ))
        answered_by_field: dict[str, list[dict[str, Any]]] = {}
        for record in current_records:
            answered_by_field.setdefault(_normal_field(record.get("field_path")), []).append(record)

        owner_rows = _owner_requirements(planner_result)
        owner_fields = {_normal_field(row.get("field_path")) for row in owner_rows if row.get("field_path")}
        supplied_structure = _has_supplied_structure(planner_result, bound_artifacts)
        pending: list[dict[str, Any]] = []
        software: list[dict[str, Any]] = []
        technical: list[dict[str, Any]] = list(corrupt_records)
        suppressed: list[dict[str, Any]] = []
        classifications: list[dict[str, Any]] = []
        all_gaps = [
            (item, False) for item in _sequence(planner_result.get("evidence_gaps"))
            if isinstance(item, Mapping)
        ] + [
            (item, True) for item in _sequence(planner_result.get("implementation_gaps"))
            if isinstance(item, Mapping)
        ]

        for raw_gap, is_implementation in all_gaps:
            gap = dict(raw_gap)
            field_path = str(gap.get("field_path") or gap.get("field") or "").strip()
            normalized_path = _normal_field(field_path)
            code = _gap_code(gap)
            classification = _classify_gap(gap, implementation=is_implementation)

            if normalized_path in owner_fields:
                classification = "FORMAL_OWNER_DECISION_REQUIRED"
                owner_rows.append({
                    "classification": classification,
                    "field_path": field_path,
                    "reason": str(gap.get("why_decisive") or gap.get("minimum_question") or "A trusted Owner decision is required."),
                    "gap": gap,
                })
            if classification == "FORMAL_OWNER_DECISION_REQUIRED":
                classifications.append({
                    "classification": classification, "field_path": field_path,
                    "code": code, "reason": gap.get("why_decisive"),
                })
                continue
            if classification == "MISSING_SOFTWARE_CAPABILITY":
                row = {**gap, "classification": classification}
                software.append(row)
                classifications.append({"classification": classification, "field_path": field_path, "code": code})
                continue
            if classification == "TECHNICAL_OR_FILE_INTEGRITY_FAILURE":
                row = {**gap, "classification": classification}
                technical.append(row)
                classifications.append({"classification": classification, "field_path": field_path, "code": code})
                continue
            if supplied_structure and _is_builder_geometry_gap(gap):
                suppressed.append({
                    "field_path": field_path,
                    "code": code,
                    "reason": "A hash-bound supplied structure is already present; Builder geometry parameters are not applicable.",
                })
                classifications.append({
                    "classification": "NOT_APPLICABLE_SUPPLIED_STRUCTURE",
                    "field_path": field_path, "code": code,
                })
                continue

            # Field path matching is intentionally leaf-based across Manifest,
            # Planning Input, Profile and Artifact metadata, so adapted aliases
            # cannot cause the user to be asked for an already supplied value.
            leaf = _field_leaf(field_path)
            matches = [row for row in known if leaf and row.get("field_leaf") == leaf]
            value_groups = _group_values(matches)
            if normalized_path in answered_by_field:
                classifications.append({
                    "classification": "ALREADY_ANSWERED",
                    "field_path": field_path, "code": code,
                })
                continue
            if len(value_groups) == 1:
                suppressed.append({
                    "field_path": field_path,
                    "code": code,
                    "reason": "An explicit, unambiguous value already exists in the current source context.",
                    "source_values": value_groups,
                })
                classifications.append({
                    "classification": "ALREADY_SUPPLIED",
                    "field_path": field_path, "code": code,
                })
                continue

            conflict = classification == "CONFLICTING_SOURCE_VALUES" or len(value_groups) > 1
            question_class = "CONFLICTING_SOURCE_VALUES" if conflict else "MISSING_SCIENTIFIC_INFORMATION"
            if conflict:
                question_text = (
                    "The current sources disagree for " + (field_path or "this field")
                    + ". Which source/value should govern this target?"
                )
                answer_type = "select_source_or_explicit_value"
            else:
                question_text = str(
                    gap.get("minimum_question") or
                    ("Provide the missing scientific value for " + (field_path or "the blocked field") + ".")
                )
                answer_type = str(gap.get("answer_type") or "scientific_parameter")
            question_material = {
                "project_id": self.project_id,
                "project_run_id": self.project_run_id,
                "target_id": context["target_id"],
                "context_sha256": context["context_sha256"],
                "field_path": field_path,
                "classification": question_class,
                "code": code,
                "source_values": value_groups,
            }
            question_id = "clarification-" + _sha(question_material)[:20]
            pending.append({
                "question_id": question_id,
                "classification": question_class,
                "field_path": field_path,
                "target_id": context["target_id"],
                "question": question_text,
                "why_required": str(
                    gap.get("why_decisive") or
                    "The current Planner identifies this field as a blocker and no unambiguous value is present in the inspected source context."
                ),
                "source_information": value_groups,
                "related_source_refs": deepcopy(gap.get("related_evidence_refs") or []),
                "accepted_value_shape": deepcopy(
                    gap.get("accepted_value_shape") or gap.get("answer_schema")
                    or gap.get("expected_type") or "Provide the value in the field's documented type; include units for dimensional values."
                ),
                "accepted_units": deepcopy(gap.get("accepted_units") or gap.get("units") or gap.get("unit")),
                "answer_type": answer_type,
                "planner_gap": gap,
            })
            classifications.append({
                "classification": question_class, "field_path": field_path,
                "code": code, "question_id": question_id,
            })

        # Owner requirements are always authorization work, never ordinary questions.
        owner_unique: dict[str, dict[str, Any]] = {}
        for row in owner_rows:
            owner_unique[_sha(row)] = row
        owner_rows = list(owner_unique.values())

        answered_questions = []
        for field_path, records in answered_by_field.items():
            latest = records[-1]
            answered_questions.append({
                "clarification_id": latest.get("clarification_id"),
                "record_sha256": latest.get("record_sha256"),
                "field_path": latest.get("field_path"),
                "version": latest.get("version"),
                "answer_source_kind": "USER_SUPPLIED",
                "responder": deepcopy(latest.get("responder") or {}),
                "answered_at": latest.get("answered_at"),
            })

        state: dict[str, Any] = {
            "schema_version": CLARIFICATION_SCHEMA_VERSION,
            "project_id": self.project_id,
            "project_run_id": self.project_run_id,
            "target_id": context["target_id"],
            "context_sha256": context["context_sha256"],
            "parent_manifest_sha256": context["parent_manifest_sha256"],
            "parent_planning_input_sha256": context["parent_planning_input_sha256"],
            "parent_profile_sha256": context["parent_profile_sha256"],
            "pending_questions": pending,
            "answered_questions": answered_questions,
            "blocking_software_gaps": software,
            "technical_blockers": technical,
            "authorization_requirements": owner_rows,
            "suppressed_questions": suppressed,
            "invalidated_clarifications": invalidated,
            "classifications": classifications,
            "replan_status": self._status(
                pending, software, technical, owner_rows, invalidated, applied_count=0,
                planner_status=str(planner_result.get("status") or ""),
            ),
            "_context": context,
            "_valid_clarification_records": current_records,
        }
        return state

    @staticmethod
    def _status(
        pending: Sequence[Any],
        software: Sequence[Any],
        technical: Sequence[Any],
        authorization: Sequence[Any],
        invalidated: Sequence[Any],
        *,
        applied_count: int,
        planner_status: str,
    ) -> str:
        if software:
            return "BLOCKED_SOFTWARE_CAPABILITY"
        if technical:
            return "BLOCKED_TECHNICAL"
        if authorization:
            return "AWAITING_OWNER_AUTHORIZATION"
        if pending:
            return "AWAITING_SCIENTIFIC_INFORMATION"
        if invalidated:
            return "RE_EVALUATION_REQUIRED"
        if applied_count:
            return "REPLANNED_WITH_USER_INPUT"
        if str(planner_status).upper() in {"READY", "READY_FOR_REVIEW"}:
            return "READY_FOR_REVIEW"
        return "NO_PENDING_CLARIFICATION"

    def record_answer(
        self,
        evaluation: Mapping[str, Any],
        *,
        question_id: str,
        answer: Any,
        responder_identity: str | None = None,
        normalizer: Callable[[Any], Any] | None = None,
    ) -> dict[str, Any]:
        """Append an immutable USER_SUPPLIED answer; never grant Owner authority."""
        questions = [
            item for item in _sequence(evaluation.get("pending_questions"))
            if isinstance(item, Mapping) and str(item.get("question_id")) == str(question_id)
        ]
        if len(questions) != 1:
            raise ValueError("question_id is not currently pending in this exact evaluation; re-evaluate before recording an answer")
        question = dict(questions[0])
        if question.get("classification") not in {
            "MISSING_SCIENTIFIC_INFORMATION", "CONFLICTING_SOURCE_VALUES",
        }:
            raise ValueError("only missing-information and explicit source-conflict questions accept ordinary user answers")
        if answer is None:
            raise ValueError("a clarification answer cannot be null")

        normalized = normalizer(deepcopy(answer)) if callable(normalizer) else deepcopy(answer)
        selected_source = None
        if (
            question.get("classification") == "CONFLICTING_SOURCE_VALUES"
            and isinstance(answer, Mapping)
            and answer.get("select_source_id")
        ):
            selected_id = str(answer.get("select_source_id"))
            for group in _sequence(question.get("source_information")):
                if not isinstance(group, Mapping):
                    continue
                for source in _sequence(group.get("provenance")):
                    if isinstance(source, Mapping) and str(source.get("source_id")) == selected_id:
                        normalized = deepcopy(group.get("value"))
                        selected_source = deepcopy(dict(source))
                        break
                if selected_source:
                    break
            if selected_source is None:
                raise ValueError("select_source_id does not identify one of the displayed conflicting source values")

        records, corrupt = self._load_records()
        if corrupt:
            raise RuntimeError("cannot append a clarification while an existing Run-scoped record fails integrity validation")
        field_path = str(question.get("field_path") or "")
        target_id = evaluation.get("target_id")
        previous = [
            row for row in records
            if row.get("target_id") == target_id and _normal_field(row.get("field_path")) == _normal_field(field_path)
        ]
        version = max((int(row.get("version") or 0) for row in previous), default=0) + 1
        previous.sort(key=lambda row: int(row.get("version") or 0))
        previous_sha = previous[-1].get("record_sha256") if previous else None
        context = _mapping(evaluation.get("_context"))
        relevant_refs = deepcopy(question.get("related_source_refs") or [])
        for group in _sequence(question.get("source_information")):
            if isinstance(group, Mapping):
                for ref in _sequence(group.get("source_refs")):
                    if isinstance(ref, Mapping) and ref not in relevant_refs:
                        relevant_refs.append(dict(ref))
        record: dict[str, Any] = {
            "record_type": _RECORD_TYPE,
            "schema_version": CLARIFICATION_SCHEMA_VERSION,
            "clarification_id": "",
            "version": version,
            "project_id": self.project_id,
            "project_run_id": self.project_run_id,
            "target_id": target_id,
            "question_id": str(question_id),
            "field_path": field_path,
            "classification": str(question.get("classification")),
            "answer_source_kind": "USER_SUPPLIED",
            "original_answer": deepcopy(answer),
            "normalized_value": deepcopy(normalized),
            "selected_source": selected_source,
            "responder": {
                "identity": str(responder_identity or "UNKNOWN_CALLER"),
                "trust_level": "CALLER_ASSERTED_UNVERIFIED",
                "owner_authority": False,
            },
            "answered_at": datetime.now(timezone.utc).isoformat(),
            "parent_manifest_sha256": context.get("parent_manifest_sha256"),
            "parent_planning_input_sha256": context.get("parent_planning_input_sha256"),
            "parent_planner_result_sha256": context.get("parent_planner_result_sha256"),
            "parent_profile_sha256": context.get("parent_profile_sha256"),
            "context_sha256": context.get("context_sha256"),
            "relevant_source_refs": relevant_refs,
            "previous_record_sha256": previous_sha,
        }
        record_material = deepcopy(record)
        record_material.pop("clarification_id", None)
        record["clarification_id"] = "clarification-record-" + _sha(record_material)[:20]
        record["record_sha256"] = _sha(record)
        self.records_root.mkdir(parents=True, exist_ok=True)
        filename = (
            _safe_segment(str(target_id or "run")) + "-"
            + _safe_segment(field_path) + "-v" + f"{version:04d}" + "-"
            + record["clarification_id"] + ".json"
        )
        path = self.records_root / filename
        write_immutable_json(path, record)
        record["record_path"] = str(path)
        return record

    @staticmethod
    def _set_recipe_field(recipe: dict[str, Any], field_path: str, value: Any) -> bool:
        normalized = _normal_field(field_path)
        if normalized.startswith("model_recipe."):
            normalized = normalized[len("model_recipe."):]
        elif normalized.startswith("recipe."):
            normalized = normalized[len("recipe."):]
        tokens = normalized.split(".") if normalized else []
        if "construction_steps" in tokens:
            step_position = tokens.index("construction_steps")
            remainder = tokens[step_position + 1:]
            if remainder and remainder[0].isdigit():
                index = int(remainder[0])
                steps = _sequence(recipe.get("construction_steps"))
                if index >= len(steps) or not isinstance(steps[index], dict):
                    return False
                step = steps[index]
                remainder = remainder[1:]
                if remainder and remainder[0] == "parameters":
                    remainder = remainder[1:]
                return ScientificInformationGapLoop._set_nested(step.setdefault("parameters", {}), remainder, value)
            if remainder and remainder[0] == "parameters":
                remainder = remainder[1:]
            steps = recipe.get("construction_steps")
            if not isinstance(steps, list):
                return False
            candidates = [step for step in steps if isinstance(step, dict)]
            if len(candidates) != 1:
                return False
            return ScientificInformationGapLoop._set_nested(
                candidates[0].setdefault("parameters", {}), remainder, value,
            )
        return ScientificInformationGapLoop._set_nested(recipe, tokens, value)

    @staticmethod
    def _set_nested(root: dict[str, Any], tokens: Sequence[str], value: Any) -> bool:
        if not tokens:
            return False
        current: dict[str, Any] = root
        for token in tokens[:-1]:
            child = current.get(token)
            if child is None:
                child = {}
                current[token] = child
            if not isinstance(child, dict):
                return False
            current = child
        current[tokens[-1]] = deepcopy(value)
        return True

    def _apply_records(
        self,
        planner_result: Mapping[str, Any],
        state: Mapping[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        result = deepcopy(dict(planner_result))
        recipe_raw = result.get("model_recipe")
        if not isinstance(recipe_raw, Mapping):
            return result, [], []
        recipe = deepcopy(dict(recipe_raw))
        current_records = [
            dict(item) for item in _sequence(state.get("_valid_clarification_records"))
            if isinstance(item, Mapping)
        ]
        applied: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        for record in current_records:
            field_path = str(record.get("field_path") or "")
            normalized_value = deepcopy(record.get("normalized_value"))
            candidate = deepcopy(recipe)
            if not self._set_recipe_field(candidate, field_path, normalized_value):
                failed.append({
                    "code": "CLARIFICATION_FIELD_NOT_APPLIED",
                    "field_path": field_path,
                    "clarification_id": record.get("clarification_id"),
                    "reason": "The current ModelRecipe does not expose one unambiguous destination for this field.",
                })
                continue
            recipe = candidate
            applied.append({
                "clarification_id": record.get("clarification_id"),
                "record_sha256": record.get("record_sha256"),
                "field_path": field_path,
                "value_sha256": _sha(normalized_value),
                "answer_source_kind": "USER_SUPPLIED",
                "responder_trust_level": _mapping(record.get("responder")).get("trust_level"),
            })

        if not applied:
            return result, applied, failed

        answered_paths = {_normal_field(item["field_path"]) for item in applied}
        def is_answered_gap(item: Any) -> bool:
            return isinstance(item, Mapping) and _normal_field(item.get("field_path")) in answered_paths

        result["evidence_gaps"] = [
            item for item in _sequence(result.get("evidence_gaps")) if not is_answered_gap(item)
        ]
        recipe["evidence_gaps"] = [
            item for item in _sequence(recipe.get("evidence_gaps")) if not is_answered_gap(item)
        ]
        unresolved_owner = bool(result.get("owner_decision_requirements"))
        unresolved_decisions = bool(result.get("decision_proposals"))
        remaining_implementation = _sequence(result.get("implementation_gaps"))
        remaining_gaps = _sequence(result.get("evidence_gaps"))
        planner_status = str(result.get("status") or "").upper()
        can_promote = planner_status in {"BLOCKED", "IMPLEMENTATION_GAP", "READY"}
        if (
            can_promote and not remaining_gaps and not remaining_implementation
            and not unresolved_owner and not unresolved_decisions
        ):
            recipe["status"] = "READY_FOR_REVIEW"
            result["status"] = "READY"
        else:
            if remaining_gaps:
                recipe["status"] = "DRAFT"
            elif remaining_implementation:
                recipe["status"] = "BLOCKED"
        metadata = _mapping(recipe.get("planning_metadata"))
        upstream = dict(_mapping(metadata.get("upstream_sha256s")))
        for record in current_records:
            upstream["clarification_" + str(record.get("clarification_id"))] = str(record.get("record_sha256"))
        sealed = seal_object(
            {key: value for key, value in recipe.items() if key != "planning_metadata"},
            object_type="ModelRecipe",
            id_field="recipe_id",
            prefix="model-recipe",
            status=str(recipe.get("status") or "DRAFT"),
            source_evidence_refs=_sequence(recipe.get("source_evidence_refs")),
            upstream_sha256s=upstream,
            selection_records=_sequence(metadata.get("selection_records")),
            missing_items=_sequence(recipe.get("evidence_gaps")),
        )
        result["model_recipe"] = sealed
        result["applied_clarifications"] = applied
        return result, applied, failed

    def persist_state(self, state: Mapping[str, Any]) -> dict[str, str]:
        public_state = {
            key: deepcopy(value) for key, value in state.items()
            if not str(key).startswith("_")
        }
        digest = _sha(public_state)
        path = self.states_root / (digest + ".json")
        write_immutable_json(path, public_state)
        return {"path": str(path), "sha256": digest}

    def replan(
        self,
        planner: Callable[[], Mapping[str, Any]],
        *,
        manifest: Mapping[str, Any],
        planning_input: Mapping[str, Any],
        profile: Mapping[str, Any] | None = None,
        profile_sha256: str | None = None,
        bound_artifacts: Sequence[Any] = (),
        target_id: str | None = None,
    ) -> dict[str, Any]:
        """Run a fresh Planner callback, then deterministically apply valid Run-scoped answers."""
        base_result = planner()
        if not isinstance(base_result, Mapping):
            raise TypeError("Planner callback must return a Mapping")
        state = self.evaluate(
            manifest=manifest,
            planning_input=planning_input,
            planner_result=base_result,
            profile=profile,
            profile_sha256=profile_sha256,
            bound_artifacts=bound_artifacts,
            target_id=target_id,
        )
        updated, applied, failed = self._apply_records(base_result, state)
        if failed:
            state["technical_blockers"] = list(state.get("technical_blockers") or []) + failed
        state["applied_clarifications"] = applied
        state["replan_status"] = self._status(
            state.get("pending_questions") or [],
            state.get("blocking_software_gaps") or [],
            state.get("technical_blockers") or [],
            state.get("authorization_requirements") or [],
            state.get("invalidated_clarifications") or [],
            applied_count=len(applied),
            planner_status=str(updated.get("status") or ""),
        )
        state_ref = self.persist_state(state)
        return {
            "planner_result": updated,
            "state": state,
            "state_ref": state_ref,
            "applied_clarifications": applied,
        }


def evaluate_information_gaps(
    *,
    run_root: str | Path,
    project_id: str,
    project_run_id: str,
    manifest: Mapping[str, Any],
    planning_input: Mapping[str, Any],
    planner_result: Mapping[str, Any],
    profile: Mapping[str, Any] | None = None,
    profile_sha256: str | None = None,
    bound_artifacts: Sequence[Any] = (),
    target_id: str | None = None,
) -> dict[str, Any]:
    """Functional API equivalent of ScientificInformationGapLoop.evaluate."""
    service = ScientificInformationGapLoop(
        run_root, project_id=project_id, project_run_id=project_run_id,
    )
    return service.evaluate(
        manifest=manifest, planning_input=planning_input, planner_result=planner_result,
        profile=profile, profile_sha256=profile_sha256,
        bound_artifacts=bound_artifacts, target_id=target_id,
    )


def record_clarification_answer(
    *,
    run_root: str | Path,
    project_id: str,
    project_run_id: str,
    evaluation: Mapping[str, Any],
    question_id: str,
    answer: Any,
    responder_identity: str | None = None,
    normalizer: Callable[[Any], Any] | None = None,
) -> dict[str, Any]:
    """Functional API for appending one immutable user-supplied answer."""
    service = ScientificInformationGapLoop(
        run_root, project_id=project_id, project_run_id=project_run_id,
    )
    return service.record_answer(
        evaluation, question_id=question_id, answer=answer,
        responder_identity=responder_identity, normalizer=normalizer,
    )


__all__ = [
    "CLARIFICATION_SCHEMA_VERSION",
    "ScientificInformationGapLoop",
    "evaluate_information_gaps",
    "record_clarification_answer",
]
