"""Provenance-safe scientific information-gap and clarification loop.

The loop owns questions and interaction state only. Scientific answers are written
through the injected Scientific Context Store as USER_ANSWER records; answer values
are never duplicated in this module's WorkflowStore tables.
"""
from __future__ import annotations

from copy import deepcopy
from collections.abc import Mapping, Sequence
import hashlib
import inspect
import json
import re
import sqlite3
import time
import uuid
from typing import Any, Callable, Protocol

from .owner_facing_choices import (
    build_owner_facing_question,
    is_internal_engineering_requirement,
    parse_compact_owner_choices,
)

_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_CONFIRMED = {
    "CONFIRMED", "USER_CONFIRMED", "APPROVED", "APPROVED_BY_USER",
    "VERIFIED", "ACCEPTED", "RESOLVED",
}
_MISSING_CODES = {
    "MODEL_CONSTRUCTION_INPUT_MISSING",
    "SCIENTIFIC_INFORMATION_MISSING",
    "REQUIRED_FIELD_MISSING",
    "PLANNING_FIELD_MISSING",
}
_CONFLICT_HINTS = ("CONFLICT", "AMBIGUOUS", "DISAGREE")
_TECHNICAL_HINTS = (
    "INVALID", "INTEGRITY", "HASH", "SHA256", "CUSTODY", "ARTIFACT",
    "EVIDENCE_REF", "SOURCE_REF", "PROVENANCE", "SCHEMA", "MANIFEST",
    "PROFILE_INVALID", "FILE",
)
_SOFTWARE_HINTS = (
    "IMPLEMENTATION", "CAPABILITY", "PLUGIN", "BUILDER", "PARSER",
    "UNAVAILABLE", "UNSUPPORTED", "DEPENDENCY", "TOOL_MISSING",
)
_GEOMETRY_FIELDS = {
    "shape", "geometry", "coordinates", "positions", "atoms", "bonds",
    "atom_count", "number_of_atoms", "number_of_shells", "lattice_constant_angstrom",
    "vacuum_angstrom", "miller_index", "min_slab_size_angstrom",
    "min_vacuum_size_angstrom", "supercell_matrix",
}


class InformationGapError(ValueError):
    """Invalid question, answer, or Run provenance."""


class ContextStoreUnavailable(RuntimeError):
    """The shared Scientific Context Store API is not injected or unavailable."""


class ScientificContextStorePort(Protocol):
    """Adapter contract implemented by the shared #261 Scientific Context Store."""

    def get_records(
        self, *, project_id: str, project_run_id: str, target_id: str | None,
        source_kind: str, field_paths: Sequence[str] | None = None,
    ) -> Sequence[Mapping[str, Any]]: ...

    def record_user_answer(
        self, *, project_id: str, project_run_id: str, target_id: str | None,
        field_path: str, original_answer: Any, normalized_value: Any | None,
        unit: str | None, parent_manifest_sha256: str,
        parent_planning_input_sha256: str, source_refs: Sequence[Mapping[str, Any]],
        dependencies: Mapping[str, Any], question_id: str,
    ) -> Mapping[str, Any]: ...


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _is_sha(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256.fullmatch(value))


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _mapping_rows(value: Any) -> list[Mapping[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _field_leaf(path: str) -> str:
    token = path.strip().replace("[", ".").replace("]", "")
    return token.rsplit(".", 1)[-1].casefold()


def _record_status(record: Mapping[str, Any]) -> str:
    raw = record.get("claim_status", record.get("status"))
    if raw is None and isinstance(record.get("raw_claim"), Mapping):
        raw = record["raw_claim"].get("status")
    return str(raw or "").strip().upper().replace("-", "_")


def _record_field_value(record: Mapping[str, Any]) -> tuple[str, Any] | None:
    raw = record.get("raw_claim")
    if isinstance(raw, Mapping) and raw.get("field") and "value" in raw:
        path = str(raw.get("field"))
        return path, deepcopy(raw.get("value"))
    path = (
        record.get("field_path") or record.get("source_field")
        or record.get("field") or record.get("key")
    )
    if not isinstance(path, str) or not path.strip():
        return None
    for key in ("value", "raw_value", "selected_value"):
        if key in record and record[key] is not None:
            return path.strip(), deepcopy(record[key])
    return None


def _flatten_profile(value: Mapping[str, Any], prefix: str = "") -> list[tuple[str, Any]]:
    rows: list[tuple[str, Any]] = []
    for key, item in value.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(item, Mapping):
            rows.extend(_flatten_profile(item, path))
        elif item is not None and item != "":
            rows.append((path, deepcopy(item)))
    return rows


def _target_matches(
    candidate: Mapping[str, Any], target_id: str | None, *,
    allow_run_scoped_sources: bool,
) -> bool:
    candidate_target = candidate.get("target_id")
    if candidate_target is None:
        # A Project/Run-scoped Manifest claim or Project Profile value may be
        # inherited by a target only when the caller explicitly opts in.
        if candidate.get("source_kind") in {"MANIFEST", "PROJECT_PROFILE"}:
            return target_id is None or allow_run_scoped_sources
        return target_id is None
    return target_id is not None and str(candidate_target) == target_id


def _source_refs_for_record(
    record: Mapping[str, Any], evidence_index: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    identifiers = record.get("evidence_ids")
    direct = record.get("evidence_refs")
    if not isinstance(identifiers, list):
        one = record.get("evidence_id")
        if one:
            identifiers = [one]
        elif isinstance(direct, list):
            identifiers = [
                item.get("evidence_id") for item in direct
                if isinstance(item, Mapping) and item.get("evidence_id")
            ]
        else:
            identifiers = []
    if isinstance(direct, list):
        direct_ids = [
            str(item.get("evidence_id")) for item in direct
            if isinstance(item, Mapping) and item.get("evidence_id")
        ]
        if not isinstance(record.get("evidence_ids"), list):
            identifiers = direct_ids
        else:
            identifiers = [item for item in identifiers if str(item) in direct_ids]
    return [
        deepcopy(dict(evidence_index[str(item)]))
        for item in identifiers
        if isinstance(item, str) and str(item) in evidence_index
    ]


def _manifest_record_is_confirmed(
    record: Mapping[str, Any], evidence_index: Mapping[str, Mapping[str, Any]],
) -> bool:
    """Mirror the Planner's source-backed confirmation gate for duplicate suppression."""
    if _record_status(record) not in _CONFIRMED:
        return False
    raw_ids = record.get("evidence_ids")
    direct = record.get("evidence_refs")
    if not isinstance(raw_ids, list):
        one = record.get("evidence_id")
        if one:
            raw_ids = [one]
        elif isinstance(direct, list):
            raw_ids = [
                item.get("evidence_id") for item in direct
                if isinstance(item, Mapping)
            ]
        else:
            raw_ids = []
    if not raw_ids or any(
        not isinstance(item, str) or item not in evidence_index for item in raw_ids
    ):
        return False
    if isinstance(direct, list):
        direct_ids = [
            item.get("evidence_id") for item in direct if isinstance(item, Mapping)
        ]
        if set(direct_ids) != set(raw_ids):
            return False
    refs = _source_refs_for_record(record, evidence_index)
    if len({item["evidence_id"] for item in refs}) != len(set(raw_ids)):
        return False
    return bool(refs) and all(
        isinstance(ref.get("source_sha256"), str)
        and len(ref["source_sha256"]) == 64
        and isinstance(ref.get("locator"), Mapping)
        and bool(ref["locator"].get("kind") and ref["locator"].get("value"))
        for ref in refs
    )


def _value_from_context_record(record: Mapping[str, Any]) -> Any:
    if "normalized_value" in record and record.get("normalized_value") is not None:
        return deepcopy(record["normalized_value"])
    if "value" in record:
        return deepcopy(record.get("value"))
    return deepcopy(record.get("original_answer"))


def _record_dependencies(record: Mapping[str, Any]) -> Mapping[str, Any]:
    dependencies = record.get("dependencies")
    if isinstance(dependencies, Mapping):
        return dependencies
    metadata = record.get("metadata")
    if isinstance(metadata, Mapping) and isinstance(metadata.get("dependencies"), Mapping):
        return metadata["dependencies"]
    return {}


class InformationGapLoop:
    """Evaluate Planner blockers, persist questions, capture USER_ANSWER and replan."""

    def __init__(
        self,
        workflow_store: Any,
        *,
        context_store: ScientificContextStorePort | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        db = getattr(workflow_store, "_db", None)
        if not isinstance(db, sqlite3.Connection):
            raise TypeError("InformationGapLoop requires an existing WorkflowStore with its SQLite connection")
        self._db = db
        self.context_store = context_store
        self._clock = clock
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        # These are interaction indexes only. Answer values and provenance live
        # exclusively in ScientificContextStore USER_ANSWER Context Records.
        self._db.executescript("""
        CREATE TABLE IF NOT EXISTS information_gap_sessions(
            session_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            project_run_id TEXT NOT NULL,
            target_id TEXT,
            manifest_sha256 TEXT NOT NULL,
            planning_input_sha256 TEXT NOT NULL,
            profile_sha256 TEXT NOT NULL,
            planner_result_sha256 TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_information_gap_sessions_scope
            ON information_gap_sessions(project_id, project_run_id, target_id);
        CREATE TABLE IF NOT EXISTS information_gap_questions(
            question_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            field_path TEXT NOT NULL,
            blocker_kind TEXT NOT NULL,
            response_mode TEXT NOT NULL,
            question_json TEXT NOT NULL,
            question_sha256 TEXT NOT NULL,
            status TEXT NOT NULL,
            answer_record_id TEXT,
            answer_record_sha256 TEXT,
            invalidation_reason TEXT,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            FOREIGN KEY(session_id) REFERENCES information_gap_sessions(session_id)
        );
        CREATE INDEX IF NOT EXISTS idx_information_gap_questions_session
            ON information_gap_questions(session_id, status);
        CREATE TABLE IF NOT EXISTS information_gap_events(
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            question_id TEXT,
            event TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at REAL NOT NULL,
            FOREIGN KEY(session_id) REFERENCES information_gap_sessions(session_id)
        );
        """)

    def _transaction(self):
        db = self._db
        class Transaction:
            def __enter__(inner):
                if db.in_transaction:
                    inner.savepoint = "ig_" + uuid.uuid4().hex
                    db.execute(f"SAVEPOINT {inner.savepoint}")
                else:
                    inner.savepoint = None
                    db.execute("BEGIN IMMEDIATE")
                return inner
            def __exit__(inner, exc_type, exc, tb):
                if inner.savepoint:
                    db.execute(f"ROLLBACK TO SAVEPOINT {inner.savepoint}" if exc_type else f"RELEASE SAVEPOINT {inner.savepoint}")
                    if exc_type:
                        db.execute(f"RELEASE SAVEPOINT {inner.savepoint}")
                else:
                    db.execute("ROLLBACK" if exc_type else "COMMIT")
                return False
        return Transaction()

    def _context_answers(
        self, *, project_id: str, project_run_id: str, target_id: str | None,
        field_paths: Sequence[str] | None, dependencies: Mapping[str, Any],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if self.context_store is None:
            return [], []
        getter = getattr(self.context_store, "get_records", None)
        if not callable(getter):
            raise ContextStoreUnavailable("Scientific Context Store does not expose get_records")
        raw = getter(
            project_id=project_id, project_run_id=project_run_id,
            target_id=target_id, source_kind="USER_ANSWER", field_paths=field_paths,
        )
        if isinstance(raw, Mapping):
            raw = raw.get("records", raw.get("context_records", []))
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
            raise ContextStoreUnavailable("Scientific Context Store get_records returned a non-sequence")
        valid: list[dict[str, Any]] = []
        stale: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, Mapping) or item.get("source_kind") != "USER_ANSWER":
                continue
            if str(item.get("project_id") or "") != project_id:
                continue
            if str(item.get("project_run_id") or "") != project_run_id:
                continue
            if item.get("target_id") != target_id:
                continue
            if str(item.get("status") or "VALID").upper() in {"STALE", "INVALIDATED", "REVOKED"}:
                stale.append(dict(item))
                continue
            actual = _record_dependencies(item)
            if any(actual.get(key) != value for key, value in dependencies.items()):
                stale.append(dict(item))
                continue
            field_path = _text(item.get("field_path"))
            record_id = _text(item.get("record_id"))
            record_sha = item.get("record_sha256")
            if not field_path or not record_id or not _is_sha(record_sha):
                stale.append(dict(item))
                continue
            valid.append(dict(item))
        # get_records may include immutable history. A newer revision supersedes
        # its parent; do not treat the historical value as a live conflict.
        superseded_ids = {
            str(item.get("supersedes_record_id"))
            for item in valid if item.get("supersedes_record_id")
        }
        valid = [
            item for item in valid
            if str(item.get("record_id")) not in superseded_ids
        ]
        return valid, stale

    @staticmethod
    def _field_candidates(
        planning_input: Mapping[str, Any],
        profile: Mapping[str, Any],
        profile_sha256: str,
        target_id: str | None,
        evidence_index: Mapping[str, Mapping[str, Any]],
        answer_records: Sequence[Mapping[str, Any]],
        *, allow_run_scoped_sources: bool,
    ) -> list[dict[str, Any]]:
        candidates: list[dict[str, Any]] = []
        for group in (
            "scientific_goals", "systems", "task_intents", "model_requirements",
            "scientific_constraints", "method_requirements",
        ):
            raw = planning_input.get(group, [])
            if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
                continue
            for record in raw:
                if not isinstance(record, Mapping) or not _manifest_record_is_confirmed(record, evidence_index):
                    continue
                extracted = _record_field_value(record)
                if extracted is None:
                    continue
                field_path, value = extracted
                refs = _source_refs_for_record(record, evidence_index)
                candidates.append({
                    "field_path": field_path, "value": value, "source_kind": "MANIFEST",
                    "source_refs": refs, "claim_status": _record_status(record),
                    "target_id": record.get("target_id"),
                })
        for field_path, value in _flatten_profile(profile):
            candidates.append({
                "field_path": field_path, "value": value, "source_kind": "PROJECT_PROFILE",
                "source_refs": [{
                    "source_kind": "PROJECT_PROFILE", "field_path": field_path,
                    "source_sha256": profile_sha256,
                }],
                "target_id": None,
            })
        for record in answer_records:
            candidates.append({
                "field_path": str(record["field_path"]),
                "value": _value_from_context_record(record),
                "source_kind": "USER_ANSWER",
                "source_refs": [{
                    "source_kind": "USER_ANSWER", "record_id": record["record_id"],
                    "record_sha256": record["record_sha256"],
                }],
                "target_id": record.get("target_id"),
                "record_id": record.get("record_id"),
            })
        return [
            item for item in candidates
            if _target_matches(
                item, target_id, allow_run_scoped_sources=allow_run_scoped_sources,
            ) and item.get("value") is not None
        ]

    @staticmethod
    def _candidates_for_path(
        candidates: Sequence[Mapping[str, Any]], field_path: str,
        aliases: Sequence[str] = (),
    ) -> list[dict[str, Any]]:
        wanted = {_field_leaf(field_path), *[str(x).casefold() for x in aliases if isinstance(x, str)]}
        exact = []
        for item in candidates:
            candidate_path = _text(item.get("field_path"))
            if candidate_path == field_path or _field_leaf(candidate_path) in wanted:
                exact.append(deepcopy(dict(item)))
        return exact

    @staticmethod
    def _is_supplied_structure(
        planning_input: Mapping[str, Any], planner_result: Mapping[str, Any],
        bound_artifacts: Sequence[Mapping[str, Any]] = (),
        evidence_index: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> bool:
        for artifact in bound_artifacts:
            if not isinstance(artifact, Mapping):
                continue
            markers = " ".join(str(artifact.get(key) or "") for key in (
                "kind", "artifact_type", "role", "structure_type", "object_type",
            )).casefold()
            is_supplied = (
                str(artifact.get("model_origin") or "").upper() == "SUPPLIED"
                or str(artifact.get("role") or "").casefold() in {"supplied_structure", "final_structure"}
                or artifact.get("is_supplied_structure") is True
            )
            if (
                is_supplied and "structur" in markers
                and _text(artifact.get("object_id"))
                and _is_sha(artifact.get("sha256"))
            ):
                return True
        recipe = planner_result.get("model_recipe")
        recipe = recipe if isinstance(recipe, Mapping) else {}
        target = recipe.get("target_definition")
        target = target if isinstance(target, Mapping) else {}
        origin = str(target.get("model_origin") or recipe.get("model_origin") or "").upper()
        if not origin and evidence_index is not None:
            for group in (
                "scientific_goals", "systems", "task_intents", "model_requirements",
                "scientific_constraints", "method_requirements",
            ):
                for record in _mapping_rows(planning_input.get(group)):
                    if not _manifest_record_is_confirmed(record, evidence_index):
                        continue
                    extracted = _record_field_value(record)
                    if extracted and _field_leaf(extracted[0]) == "model_origin":
                        candidate = str(extracted[1] or "").upper()
                        if candidate == "SUPPLIED":
                            origin = candidate
                            break
                if origin:
                    break
        if origin != "SUPPLIED":
            return False
        refs = (
            recipe.get("input_artifact_refs") or recipe.get("source_artifact_refs")
            or planning_input.get("input_artifact_refs")
            or planning_input.get("source_artifact_refs") or []
        )
        if not isinstance(refs, Sequence) or isinstance(refs, (str, bytes)):
            return False
        valid_refs = [
            ref for ref in refs
            if isinstance(ref, Mapping)
            and ref.get("object_type") == "DataAnalysisArtifact"
            and _text(ref.get("object_id"))
            and _is_sha(ref.get("sha256"))
        ]
        # Match Planner behavior: one exact, digest-pinned Artifact is supplied.
        # A declaration without a bound object, or multiple ambiguous objects,
        # does not qualify as an existing structure.
        return len(refs) == 1 and len(valid_refs) == 1

    @staticmethod
    def _is_irrelevant_builder_geometry(field_path: str) -> bool:
        leaf = _field_leaf(field_path)
        path = field_path.casefold()
        return (
            leaf in _GEOMETRY_FIELDS
            or "coordinates" in path or ".geometry" in path
            or "atom_graph" in path
        )

    @staticmethod
    def _gap_kind(gap: Mapping[str, Any]) -> str:
        if is_internal_engineering_requirement(gap.get("field_path") or gap.get("path"), gap):
            return "TECHNICAL_FILE_OR_PROVENANCE_FAILURE"
        code = str(gap.get("code") or "").upper()
        if any(token in code for token in _CONFLICT_HINTS):
            return "SOURCE_CONFLICT"
        if code in _MISSING_CODES:
            return "SCIENTIFIC_INFORMATION_MISSING"
        if code in {"MODEL_SCIENTIFIC_ROLE_MISSING", "MODEL_FAMILY_UNRESOLVED"} or "OWNER_DECISION" in code:
            return "OWNER_DECISION_REQUIRED"
        if any(token in code for token in _SOFTWARE_HINTS):
            return "SOFTWARE_CAPABILITY_MISSING"
        if any(token in code for token in _TECHNICAL_HINTS):
            return "TECHNICAL_FILE_OR_PROVENANCE_FAILURE"
        # Unknown blockers are not converted into questions. This is fail-closed.
        return "TECHNICAL_FILE_OR_PROVENANCE_FAILURE"

    @staticmethod
    def _event(db: sqlite3.Connection, session_id: str, event: str, payload: Mapping[str, Any],
               question_id: str | None = None, now: float | None = None) -> None:
        db.execute(
            "INSERT INTO information_gap_events(session_id,question_id,event,payload_json,created_at) VALUES(?,?,?,?,?)",
            (session_id, question_id, event, _json(dict(payload)), time.time() if now is None else now),
        )

    def evaluate(
        self, *, project_id: str, project_run_id: str,
        planning_input: Mapping[str, Any], planner_result: Mapping[str, Any],
        profile: Mapping[str, Any] | None = None, profile_sha256: str | None = None,
        target_id: str | None = None, bound_artifacts: Sequence[Mapping[str, Any]] = (),
        allow_run_scoped_sources: bool = False,
    ) -> dict[str, Any]:
        """Classify blockers and persist the minimum set of questions for one exact Run."""
        project_id = _text(project_id)
        project_run_id = _text(project_run_id)
        if not project_id or not project_run_id:
            raise InformationGapError("Project and Project Run identity are required")
        if not isinstance(planning_input, Mapping) or not isinstance(planner_result, Mapping):
            raise TypeError("planning_input and planner_result must be mappings")
        input_project = planning_input.get("project") or {}
        if (
            str(input_project.get("project_id") or "") != project_id
            or str(input_project.get("project_run_id") or "") != project_run_id
        ):
            raise InformationGapError("Manifest Planning Input does not bind the supplied Project and Run")
        manifest_target = input_project.get("target_id")
        if manifest_target is not None:
            if target_id is None:
                target_id = str(manifest_target)
            elif str(manifest_target) != str(target_id):
                raise InformationGapError(
                    "Manifest Planning Input target does not match the explicitly selected target"
                )
        provenance = planning_input.get("provenance") or {}
        manifest_sha = str(provenance.get("manifest_sha256") or input_project.get("manifest_sha256") or "")
        if not _is_sha(manifest_sha):
            raise InformationGapError("Manifest Planning Input has no valid parent Manifest SHA-256")
        profile_value = deepcopy(dict(profile or {}))
        profile_sha = profile_sha256 or _sha(profile_value)
        if not _is_sha(profile_sha):
            raise InformationGapError("Project Profile SHA-256 is invalid")
        input_sha = _sha(planning_input)
        planner_sha = _sha(planner_result)
        dependencies = {
            "parent_manifest_sha256": manifest_sha.lower(),
            "parent_planning_input_sha256": input_sha,
            "profile_sha256": profile_sha.lower(),
        }
        question_dependencies = {**dependencies, "planner_result_sha256": planner_sha}
        refs = planning_input.get("evidence_refs", [])
        evidence_index = {
            str(item.get("evidence_id")): item for item in refs
            if isinstance(item, Mapping) and item.get("evidence_id")
        } if isinstance(refs, Sequence) and not isinstance(refs, (str, bytes)) else {}
        gaps = _mapping_rows(planner_result.get("evidence_gaps"))
        implementation_gaps = _mapping_rows(planner_result.get("implementation_gaps"))
        owner_requirements = [deepcopy(dict(item)) for item in _mapping_rows(
            planner_result.get("owner_decision_requirements")
        )]
        decision_proposals = [deepcopy(dict(item)) for item in _mapping_rows(
            planner_result.get("decision_proposals")
        )]
        field_paths = list(dict.fromkeys(
            str(item.get("field_path") or item.get("path"))
            for item in gaps if item.get("field_path") or item.get("path")
        ))
        needs_answer_context = any(
            self._gap_kind(item) in {"SCIENTIFIC_INFORMATION_MISSING", "SOURCE_CONFLICT"}
            and bool(_text(item.get("field_path") or item.get("path")))
            for item in gaps
        )
        answer_records: list[dict[str, Any]] = []
        stale_answers: list[dict[str, Any]] = []
        context_error = None
        if needs_answer_context and self.context_store is None:
            context_error = "Scientific Context Store is not injected; questions cannot be collected safely."
        elif needs_answer_context:
            try:
                answer_records, stale_answers = self._context_answers(
                    project_id=project_id, project_run_id=project_run_id,
                    target_id=target_id, field_paths=field_paths or None,
                    dependencies=dependencies,
                )
            except Exception as exc:
                context_error = f"{type(exc).__name__}: {exc}"
        candidates = self._field_candidates(
            planning_input, profile_value, profile_sha.lower(), target_id,
            evidence_index, answer_records,
            allow_run_scoped_sources=allow_run_scoped_sources,
        )
        supplied_structure = self._is_supplied_structure(
            planning_input, planner_result, bound_artifacts, evidence_index,
        )
        owner_paths = {
            str(item.get("decision_key") or item.get("field_path") or "")
            for item in owner_requirements
        }
        owner_paths.update(
            str(item.get("field_path") or item.get("subject") or "")
            for item in decision_proposals
        )
        questions: list[dict[str, Any]] = []
        classified: list[dict[str, Any]] = []
        technical: list[dict[str, Any]] = []
        software = [deepcopy(dict(item)) for item in implementation_gaps]
        if context_error:
            software.append({
                "code": "SCIENTIFIC_CONTEXT_STORE_UNAVAILABLE",
                "message": context_error,
                "user_question": False,
            })
        for gap in implementation_gaps:
            if isinstance(gap, Mapping):
                classified.append({
                    "kind": "SOFTWARE_CAPABILITY_MISSING",
                    "code": str(gap.get("code") or "IMPLEMENTATION_GAP"),
                    "field_path": gap.get("field_path"),
                    "message": gap.get("message") or gap.get("reason"),
                    "user_question": False,
                })
        for gap in gaps:
            if not isinstance(gap, Mapping):
                continue
            field_path = _text(gap.get("field_path") or gap.get("path"))
            if not field_path:
                classified.append({
                    "kind": "TECHNICAL_FILE_OR_PROVENANCE_FAILURE",
                    "code": str(gap.get("code") or "UNSCOPED_BLOCKER"),
                    "message": gap.get("message"),
                    "user_question": False,
                })
                technical.append(deepcopy(dict(gap)))
                continue
            if is_internal_engineering_requirement(field_path, gap):
                technical.append(deepcopy(dict(gap)))
                classified.append({
                    "kind": "INTERNAL_ENGINEERING_HANDLED_BY_EXECUTION_AGENT",
                    "code": str(gap.get("code") or "INTERNAL_ENGINEERING_REQUIREMENT"),
                    "field_path": field_path, "user_question": False,
                })
                continue
            kind = self._gap_kind(gap)
            if kind == "OWNER_DECISION_REQUIRED" or any(
                path and (path == field_path or _field_leaf(path) == _field_leaf(field_path))
                for path in owner_paths
            ):
                classified.append({
                    "kind": "FORMAL_OWNER_DECISION_OR_AUTHORIZATION_REQUIRED",
                    "code": str(gap.get("code") or "OWNER_DECISION_REQUIRED"),
                    "field_path": field_path, "user_question": False,
                })
                continue
            if kind == "SOFTWARE_CAPABILITY_MISSING":
                software.append(deepcopy(dict(gap)))
                classified.append({
                    "kind": kind, "code": str(gap.get("code") or ""),
                    "field_path": field_path, "user_question": False,
                })
                continue
            if kind == "TECHNICAL_FILE_OR_PROVENANCE_FAILURE":
                technical.append(deepcopy(dict(gap)))
                classified.append({
                    "kind": kind, "code": str(gap.get("code") or ""),
                    "field_path": field_path, "user_question": False,
                })
                continue
            aliases = gap.get("field_aliases") if isinstance(gap.get("field_aliases"), Sequence) else []
            existing = self._candidates_for_path(candidates, field_path, aliases)
            prior_answers = [item for item in existing if item.get("source_kind") == "USER_ANSWER"]
            answer_values = {_sha(item.get("value")) for item in prior_answers}
            if len(answer_values) == 1:
                classified.append({
                    "kind": "ANSWER_ALREADY_RECORDED",
                    "code": str(gap.get("code") or ""),
                    "field_path": field_path, "user_question": False,
                    "answer_record_ids": [item.get("record_id") for item in prior_answers],
                })
                continue
            if len(answer_values) > 1:
                existing = prior_answers
            distinct: dict[str, dict[str, Any]] = {}
            for item in existing:
                distinct.setdefault(_sha(item.get("value")), item)
            if len(distinct) > 1 or kind == "SOURCE_CONFLICT":
                options = list(existing)
                question = self._make_question(
                    project_id, project_run_id, target_id, field_path,
                    "SOURCE_CONFLICT",
                    gap,
                    question_dependencies,
                    options=options,
                    response_mode="USER_ANSWER",
                )
                questions.append(question)
                classified.append({
                    "kind": "CONFLICTING_OR_AMBIGUOUS_SOURCE_VALUES",
                    "code": str(gap.get("code") or "SOURCE_CONFLICT"),
                    "field_path": field_path, "question_id": question["question_id"],
                    "user_question": True,
                })
                continue
            if existing:
                # A supplied Manifest/Profile/Artifact/Run answer is already explicit.
                classified.append({
                    "kind": "ALREADY_SUPPLIED",
                    "code": str(gap.get("code") or ""),
                    "field_path": field_path, "user_question": False,
                    "source_kinds": sorted({str(item.get("source_kind")) for item in existing}),
                })
                continue
            if kind == "SCIENTIFIC_INFORMATION_MISSING":
                if supplied_structure and self._is_irrelevant_builder_geometry(field_path):
                    classified.append({
                        "kind": "IRRELEVANT_BUILDER_INPUT_BYPASSED_BY_SUPPLIED_STRUCTURE",
                        "code": str(gap.get("code") or ""),
                        "field_path": field_path, "user_question": False,
                    })
                    continue
                question = self._make_question(
                    project_id, project_run_id, target_id, field_path,
                    kind, gap, question_dependencies, options=[],
                    response_mode="USER_ANSWER",
                )
                questions.append(question)
                classified.append({
                    "kind": kind, "code": str(gap.get("code") or ""),
                    "field_path": field_path, "question_id": question["question_id"],
                    "user_question": True,
                })
                continue
            technical.append(deepcopy(dict(gap)))
            classified.append({
                "kind": "TECHNICAL_FILE_OR_PROVENANCE_FAILURE",
                "code": str(gap.get("code") or ""),
                "field_path": field_path, "user_question": False,
            })

        # Detect source conflicts even when the Planner did not emit a separate
        # conflict blocker. Only identical field leaves within this exact Run/target
        # are compared; original paths and source refs remain on every option.
        conflict_groups: dict[str, list[dict[str, Any]]] = {}
        for candidate in candidates:
            if candidate.get("source_kind") == "USER_ANSWER":
                continue
            # The unblocked scan is exact-path only to avoid conflating unrelated
            # nested fields that happen to share a leaf (for example two charges).
            normalized_path = _text(candidate.get("field_path")).casefold()
            if normalized_path:
                conflict_groups.setdefault(normalized_path, []).append(candidate)
        known_questions = {item["field_path"] for item in questions}
        for normalized_path, options in conflict_groups.items():
            distinct_values = {_sha(item.get("value")) for item in options}
            if len(distinct_values) <= 1:
                continue
            field_path = str(options[0].get("field_path") or normalized_path)
            field_leaf = _field_leaf(field_path)
            if field_path in known_questions:
                continue
            if any(path and _field_leaf(path) == field_leaf for path in owner_paths):
                continue
            synthetic_conflict = {
                "code": "SOURCE_CONFLICT",
                "message": f"Multiple current sources provide different values for {field_path}.",
                "question": f"Which source value should govern {field_path} for this target?",
                "value_contract": "Select one of the displayed source-backed values, or provide a documented replacement. No source is silently preferred.",
            }
            question = self._make_question(
                project_id, project_run_id, target_id, field_path,
                "SOURCE_CONFLICT", synthetic_conflict, question_dependencies,
                options=options, response_mode="USER_ANSWER",
            )
            questions.append(question)
            classified.append({
                "kind": "CONFLICTING_OR_AMBIGUOUS_SOURCE_VALUES",
                "code": "SOURCE_CONFLICT", "field_path": field_path,
                "question_id": question["question_id"], "user_question": True,
            })
            known_questions.add(field_path)

        # Planner proposals are not ordinary chat answers: they must go through
        # the existing trusted Owner authorization and DecisionRecord/Dossier path.
        owner_questions = []
        for item in owner_requirements:
            field_path = str(item.get("decision_key") or item.get("field_path") or "owner_decision")
            if is_internal_engineering_requirement(field_path, item):
                technical.append(deepcopy(dict(item)))
                classified.append({
                    "kind": "INTERNAL_ENGINEERING_HANDLED_BY_EXECUTION_AGENT",
                    "code": str(item.get("code") or "INTERNAL_ENGINEERING_REQUIREMENT"),
                    "field_path": field_path, "user_question": False,
                })
                continue
            q = self._make_question(
                project_id, project_run_id, target_id, field_path,
                "FORMAL_OWNER_DECISION_OR_AUTHORIZATION_REQUIRED",
                item, question_dependencies, options=[],
                response_mode="TRUSTED_OWNER_AUTHORIZATION",
            )
            q["status"] = "OWNER_AUTHORIZATION_REQUIRED"
            owner_questions.append(q)
        for item in decision_proposals:
            field_path = str(item.get("field_path") or item.get("subject") or "owner_decision")
            if is_internal_engineering_requirement(field_path, item):
                technical.append(deepcopy(dict(item)))
                classified.append({
                    "kind": "INTERNAL_ENGINEERING_HANDLED_BY_EXECUTION_AGENT",
                    "code": str(item.get("code") or "INTERNAL_ENGINEERING_REQUIREMENT"),
                    "field_path": field_path, "user_question": False,
                })
                continue
            q = self._make_question(
                project_id, project_run_id, target_id, field_path,
                "FORMAL_OWNER_DECISION_OR_AUTHORIZATION_REQUIRED",
                item, question_dependencies, options=item.get("options", []) if isinstance(item.get("options"), list) else [],
                response_mode="TRUSTED_OWNER_AUTHORIZATION",
            )
            q["status"] = "OWNER_AUTHORIZATION_REQUIRED"
            owner_questions.append(q)

        # A missing Builder/parser/capability is a software blocker, not a reason
        # to ask the user for parameters that cannot currently be consumed.
        if questions and self.context_store is None and context_error is None:
            context_error = "Scientific Context Store is not injected; questions cannot be collected safely."
            software.append({
                "code": "SCIENTIFIC_CONTEXT_STORE_UNAVAILABLE",
                "message": context_error,
                "user_question": False,
            })
        if software or context_error:
            for item in classified:
                if item.get("user_question"):
                    item["kind"] = "SUPPRESSED_PENDING_SOFTWARE_CAPABILITY"
                    item["user_question"] = False
            questions = []

        session_material = {
            "project_id": project_id, "project_run_id": project_run_id,
            "target_id": target_id, **dependencies, "planner_result_sha256": planner_sha,
        }
        session_id = "ig-" + _sha(session_material)[:24]
        now = self._clock()
        with self._transaction():
            previous = self._db.execute(
                "SELECT session_id FROM information_gap_sessions "
                "WHERE project_id=? AND project_run_id=? AND target_id IS ? AND session_id<>? "
                "AND status NOT IN ('INVALIDATED','SUPERSEDED')",
                (project_id, project_run_id, target_id, session_id),
            ).fetchall()
            for old in previous:
                old_id = str(old["session_id"])
                self._db.execute(
                    "UPDATE information_gap_questions SET status='INVALIDATED', invalidation_reason=?, updated_at=? "
                    "WHERE session_id=? AND status IN ('PENDING','OWNER_AUTHORIZATION_REQUIRED')",
                    ("Manifest, Planning Input, Profile or Planner context changed", now, old_id),
                )
                self._db.execute(
                    "UPDATE information_gap_sessions SET status='INVALIDATED', updated_at=? WHERE session_id=?",
                    (now, old_id),
                )
                self._event(self._db, old_id, "SESSION_INVALIDATED", {
                    "new_session_id": session_id, "reason": "upstream_context_changed",
                }, now=now)
            self._db.execute(
                "INSERT OR IGNORE INTO information_gap_sessions "
                "(session_id,project_id,project_run_id,target_id,manifest_sha256,planning_input_sha256,"
                "profile_sha256,planner_result_sha256,status,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (session_id, project_id, project_run_id, target_id, manifest_sha,
                 input_sha, profile_sha, planner_sha, "EVALUATED", now, now),
            )
            for question in questions + owner_questions:
                payload = self._question_storage_payload(question)
                payload.pop("status", None)
                question_sha = _sha(payload)
                self._db.execute(
                    "INSERT OR IGNORE INTO information_gap_questions "
                    "(question_id,session_id,field_path,blocker_kind,response_mode,question_json,"
                    "question_sha256,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (question["question_id"], session_id, question["field_path"],
                     question["blocker_kind"], question["response_mode"], _json(payload),
                     question_sha, question.get("status", "PENDING"), now, now),
                )
            self._event(self._db, session_id, "EVALUATED", {
                "pending_count": len(questions), "owner_decision_count": len(owner_questions),
                "software_gap_count": len(software), "technical_gap_count": len(technical),
                "context_store_available": self.context_store is not None,
            }, now=now)
        # Questions are persisted only after the Context Store availability gate;
        # a missing store therefore produces no actionable or orphan question row.
        pending = self._question_rows(session_id, statuses=("PENDING",))
        for question in pending:
            if question.get("blocker_kind") == "SOURCE_CONFLICT":
                transient_options = self._candidates_for_path(
                    candidates, str(question.get("field_path") or ""),
                )
                question["existing_source_information"] = transient_options
                question["conflicting_options"] = transient_options
        persisted_owner_all = self._question_rows(session_id, statuses=("OWNER_AUTHORIZATION_REQUIRED",))
        persisted_owner = []
        for question in persisted_owner_all:
            if is_internal_engineering_requirement(question.get("field_path"), question):
                technical.append({
                    "field_path": question.get("field_path"),
                    "code": "LEGACY_INTERNAL_ENGINEERING_QUESTION",
                    "message": "A legacy persisted Owner question is an execution-agent-owned engineering requirement.",
                })
                classified.append({
                    "kind": "INTERNAL_ENGINEERING_HANDLED_BY_EXECUTION_AGENT",
                    "code": "LEGACY_INTERNAL_ENGINEERING_QUESTION",
                    "field_path": question.get("field_path"), "user_question": False,
                })
                continue
            persisted_owner.append(question)
        owner_option_map = {
            str(item.get("decision_key") or item.get("field_path") or "owner_decision"): item
            for item in owner_requirements
        }
        owner_option_map.update({
            str(item.get("field_path") or item.get("subject") or "owner_decision"): item
            for item in decision_proposals
        })
        for question in persisted_owner:
            proposal = owner_option_map.get(str(question.get("field_path") or ""), {})
            options = proposal.get("options", []) if isinstance(proposal, Mapping) else []
            question["existing_source_information"] = [
                deepcopy(dict(item)) for item in options if isinstance(item, Mapping)
            ]
        # Human-readable choices are transient presentation only. They are not
        # persisted in WorkflowStore and cannot become USER_ANSWER/approval records.
        for question in pending + persisted_owner:
            field_path = str(question.get("field_path") or "")
            safe_source = {
                "question": question.get("question"),
                "message": question.get("why_required"),
                "accepted_value_shape": question.get("accepted_value_shape"),
                "source_refs": question.get("source_refs") or [],
            }
            question["owner_facing"] = build_owner_facing_question(
                field_path, str(question.get("blocker_kind") or ""),
                safe_source, question.get("existing_source_information") or [],
            )
        answered = [
            {
                "field_path": item["field_path"], "record_id": item["record_id"],
                "record_sha256": item["record_sha256"], "source_kind": "USER_ANSWER",
                "question_id": self._question_for_field(session_id, item["field_path"]),
            }
            for item in answer_records
        ]
        answered.extend(self._answered_index_rows(session_id))
        # Stable de-duplication by record ID.
        answered = list({item["record_id"]: item for item in answered}.values())
        if technical:
            replan_status = "BLOCKED_TECHNICAL"
        elif context_error:
            replan_status = "BLOCKED_CONTEXT_STORE_UNAVAILABLE"
        elif software:
            replan_status = "BLOCKED_SOFTWARE"
        elif pending:
            replan_status = "WAITING_FOR_USER"
        elif persisted_owner or owner_questions:
            replan_status = "OWNER_AUTHORIZATION_REQUIRED"
        elif answered:
            replan_status = "READY_TO_REPLAN"
        else:
            replan_status = "NO_CLARIFICATION_NEEDED"
        return {
            "schema_version": "scientific-information-gap-loop/v1",
            "status": replan_status,
            "session_id": session_id,
            "project_id": project_id, "project_run_id": project_run_id,
            "target_id": target_id,
            "parent_manifest_sha256": manifest_sha,
            "parent_planning_input_sha256": input_sha,
            "profile_sha256": profile_sha,
            "planner_result_sha256": planner_sha,
            "classified_blockers": classified,
            "pending_questions": pending,
            "answered_questions": answered,
            "owner_decision_requirements": persisted_owner,
            "blocking_software_gaps": software,
            "blocking_technical_failures": technical,
            "stale_answer_records": [
                {"record_id": item.get("record_id"), "field_path": item.get("field_path")}
                for item in stale_answers
            ],
            "context_store_available": self.context_store is not None,
            "context_store_error": context_error,
            "replan_status": replan_status,
        }

    def _make_question(
        self, project_id: str, project_run_id: str, target_id: str | None,
        field_path: str, blocker_kind: str, source: Mapping[str, Any],
        dependencies: Mapping[str, Any], *, options: Sequence[Any],
        response_mode: str,
    ) -> dict[str, Any]:
        existing = [deepcopy(dict(item)) for item in options if isinstance(item, Mapping)]
        message = _text(source.get("message") or source.get("reason"))
        prompt = _text(source.get("question"))
        if blocker_kind == "SOURCE_CONFLICT":
            prompt = prompt or f"Conflicting source values exist for {field_path}. Which value/source should govern this target?"
        else:
            prompt = prompt or f"What explicit value should be used for {field_path}?"
        value_contract = (
            source.get("value_contract") or source.get("accepted_value_shape")
            or source.get("value_shape")
        )
        if not value_contract:
            value_contract = "Provide one explicit value for this field; preserve units stated by the source. No default will be assumed."
        source_refs = []
        supplied_refs = source.get("source_refs", [])
        if isinstance(supplied_refs, Sequence) and not isinstance(supplied_refs, (str, bytes)):
            for ref in supplied_refs:
                if isinstance(ref, Mapping) and dict(ref) not in source_refs:
                    source_refs.append(deepcopy(dict(ref)))
        for item in existing:
            for ref in item.get("source_refs", []):
                if isinstance(ref, Mapping) and dict(ref) not in source_refs:
                    source_refs.append(deepcopy(dict(ref)))
        question_material = {
            "project_id": project_id, "project_run_id": project_run_id,
            "target_id": target_id, "field_path": field_path,
            "blocker_kind": blocker_kind, "dependencies": dict(dependencies),
            "prompt": prompt, "source_sha256": _sha(source_refs),
        }
        question_id = "igq-" + _sha(question_material)[:24]
        return {
            "question_id": question_id,
            "field_path": field_path,
            "blocker_kind": blocker_kind,
            "response_mode": response_mode,
            "question": prompt,
            "why_required": message or _text(source.get("recommended_action")) or "The current Planner result identifies this field as a blocker.",
            "target": target_id or "Project Run-level input (no target was specified)",
            "target_id": target_id,
            "existing_source_information": existing,
            "conflicting_options": existing if blocker_kind == "SOURCE_CONFLICT" else [],
            "source_refs": source_refs,
            "accepted_value_shape": value_contract,
            "unit": source.get("unit") if isinstance(source.get("unit"), str) else None,
            "dependencies": dict(dependencies),
            "source_blocker": deepcopy(dict(source)),
        }

    @staticmethod
    def _question_storage_payload(question: Mapping[str, Any]) -> dict[str, Any]:
        # Do not persist candidate values or raw answer text in the interaction
        # database. The current evaluation response hydrates source options from
        # their source records; the question table keeps references and status.
        excluded = {
            "existing_source_information", "conflicting_options", "source_blocker",
            "owner_facing",
        }
        return {
            str(key): deepcopy(value)
            for key, value in question.items()
            if key not in excluded
        }

    def _question_rows(self, session_id: str, *, statuses: Sequence[str]) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in statuses)
        rows = self._db.execute(
            f"SELECT question_json,status,answer_record_id,answer_record_sha256,invalidation_reason "
            f"FROM information_gap_questions WHERE session_id=? AND status IN ({placeholders}) "
            "ORDER BY created_at,question_id",
            (session_id, *statuses),
        ).fetchall()
        result = []
        for row in rows:
            item = json.loads(row["question_json"])
            item["status"] = row["status"]
            if row["answer_record_id"]:
                item["answer_record_id"] = row["answer_record_id"]
                item["answer_record_sha256"] = row["answer_record_sha256"]
            if row["invalidation_reason"]:
                item["invalidation_reason"] = row["invalidation_reason"]
            result.append(item)
        return result

    def _question_for_field(self, session_id: str, field_path: str) -> str | None:
        row = self._db.execute(
            "SELECT question_id FROM information_gap_questions "
            "WHERE session_id=? AND field_path=? ORDER BY created_at DESC LIMIT 1",
            (session_id, field_path),
        ).fetchone()
        return str(row["question_id"]) if row else None

    def _answered_index_rows(self, session_id: str) -> list[dict[str, Any]]:
        rows = self._db.execute(
            "SELECT question_id,field_path,answer_record_id,answer_record_sha256 "
            "FROM information_gap_questions WHERE session_id=? AND status='ANSWERED'",
            (session_id,),
        ).fetchall()
        return [
            {
                "question_id": row["question_id"], "field_path": row["field_path"],
                "record_id": row["answer_record_id"], "record_sha256": row["answer_record_sha256"],
                "source_kind": "USER_ANSWER",
            }
            for row in rows if row["answer_record_id"]
        ]

    def submit_answer(
        self, question_id: str, original_answer: Any, *,
        normalized_value: Any | None = None, unit: str | None = None,
    ) -> dict[str, Any]:
        """Persist an ordinary answer as an immutable USER_ANSWER Context Record."""
        if self.context_store is None:
            raise ContextStoreUnavailable("Cannot record an answer until the shared Scientific Context Store is injected")
        row = self._db.execute(
            "SELECT q.*,s.project_id,s.project_run_id,s.target_id,s.manifest_sha256,"
            "s.planning_input_sha256,s.profile_sha256 FROM information_gap_questions q "
            "JOIN information_gap_sessions s ON s.session_id=q.session_id WHERE q.question_id=?",
            (question_id,),
        ).fetchone()
        if row is None:
            raise KeyError(question_id)
        if row["status"] != "PENDING" or row["response_mode"] != "USER_ANSWER":
            raise InformationGapError("This question is not open for an ordinary user answer")
        question = json.loads(row["question_json"])
        if original_answer is None or (isinstance(original_answer, str) and not original_answer.strip()):
            raise InformationGapError("A non-empty explicit answer is required")
        expected_unit = unit if unit is not None else question.get("unit")
        # When the caller supplies only the literal answer, that literal is the
        # normalized value; the real Context Store persists a single `value`
        # field and would otherwise store null for an ordinary USER_ANSWER.
        effective_value = normalized_value if normalized_value is not None else original_answer
        recorder = getattr(self.context_store, "record_user_answer", None)
        if not callable(recorder):
            raise ContextStoreUnavailable("Scientific Context Store does not expose record_user_answer")
        dependencies = {
            "parent_manifest_sha256": str(row["manifest_sha256"]),
            "parent_planning_input_sha256": str(row["planning_input_sha256"]),
            "profile_sha256": str(row["profile_sha256"]),
            "target_id": row["target_id"],
        }
        record = recorder(
            project_id=str(row["project_id"]),
            project_run_id=str(row["project_run_id"]),
            target_id=row["target_id"],
            field_path=str(row["field_path"]),
            original_answer=deepcopy(original_answer),
            normalized_value=deepcopy(effective_value),
            unit=expected_unit,
            parent_manifest_sha256=str(row["manifest_sha256"]),
            parent_planning_input_sha256=str(row["planning_input_sha256"]),
            source_refs=deepcopy(question.get("source_refs") or []),
            dependencies=dependencies,
            question_id=question_id,
        )
        if not isinstance(record, Mapping):
            raise ContextStoreUnavailable("record_user_answer did not return a Context Record")
        returned_dependencies = _record_dependencies(record)
        expected_original = record.get("original_answer")
        expected_normalized = record.get("normalized_value")
        if expected_normalized is None:
            # The shared ScientificContextStore exposes the persisted literal as
            # `value`; the synthetic provider also exposes `normalized_value`.
            expected_normalized = record.get("value")
        if (
            record.get("source_kind") != "USER_ANSWER"
            or str(record.get("project_id") or "") != str(row["project_id"])
            or str(record.get("project_run_id") or "") != str(row["project_run_id"])
            or record.get("target_id") != row["target_id"]
            or str(record.get("field_path") or "") != str(row["field_path"])
            or not _text(record.get("record_id"))
            or not _is_sha(record.get("record_sha256"))
            or expected_original is None
            or _sha(expected_original) != _sha(original_answer)
            or expected_normalized is None
            or _sha(expected_normalized) != _sha(effective_value)
            or (
                expected_unit is not None
                and str(record.get("unit") or "") != str(expected_unit)
            )
            or not _text(record.get("trust_level"))
            or not (record.get("created_at") or record.get("timestamp"))
            or any(returned_dependencies.get(key) != value for key, value in dependencies.items())
        ):
            raise InformationGapError("Scientific Context Store returned a USER_ANSWER record with mismatched value, scope, trust or provenance")
        now = self._clock()
        with self._transaction():
            self._db.execute(
                "UPDATE information_gap_questions SET status='ANSWERED',answer_record_id=?,"
                "answer_record_sha256=?,updated_at=? WHERE question_id=? AND status='PENDING'",
                (str(record["record_id"]), str(record["record_sha256"]), now, question_id),
            )
            self._event(self._db, str(row["session_id"]), "USER_ANSWER_RECORDED", {
                "field_path": str(row["field_path"]),
                "record_id": str(record["record_id"]),
                "record_sha256": str(record["record_sha256"]),
                "source_kind": "USER_ANSWER",
            }, question_id=question_id, now=now)
        return {
            "status": "ANSWER_RECORDED",
            "question_id": question_id,
            "field_path": str(row["field_path"]),
            "context_record_id": str(record["record_id"]),
            "record_sha256": str(record["record_sha256"]),
            "source_kind": "USER_ANSWER",
            "literature_evidence_created": False,
            "owner_decision_record_created": False,
            "owner_approval_granted": False,
        }

    def submit_compact_choices(
        self, questions: Sequence[Mapping[str, Any]], response: str,
    ) -> dict[str, Any]:
        """Resolve a short A/B/C reply and record all ordinary answers as USER_ANSWER."""
        parsed = parse_compact_owner_choices(questions, response)
        if parsed.get("status") != "RESOLVED":
            return {
                **parsed,
                "recorded_answers": [],
                "status": "NEEDS_FOLLOW_UP",
                "reason": "At least one selected option requires source lookup or deferral; no partial answer was recorded.",
            }
        answers = parsed.get("answers", [])
        if not answers:
            raise InformationGapError("At least one displayed scientific/resource choice must resolve to a source-backed value")
        rows = []
        for answer in answers:
            if answer.get("formal_authorization_required"):
                raise InformationGapError(
                    "A compact clarification choice cannot submit a formal Owner authorization or DecisionRecord"
                )
            question_id = _text(answer.get("question_id"))
            if not question_id:
                raise InformationGapError("Compact choices require a persisted InformationGap question_id")
            row = self._db.execute(
                "SELECT status,response_mode FROM information_gap_questions WHERE question_id=?",
                (question_id,),
            ).fetchone()
            if row is None:
                raise KeyError(question_id)
            if row["status"] != "PENDING" or row["response_mode"] != "USER_ANSWER":
                raise InformationGapError("Each compact choice must target an open ordinary clarification question")
            rows.append((question_id, answer))
        recorded = []
        for question_id, answer in rows:
            result = self.submit_answer(
                question_id,
                f'{answer["question_number"]}{answer["option_id"]}',
                normalized_value=answer.get("value"),
            )
            recorded.append(result)
        return {
            "status": "ANSWERS_RECORDED",
            "recorded_answers": recorded,
            "authorization_granted": False,
            "freeze_granted": False,
            "submission_authorized": False,
        }

    def build_replan_request(
        self, *, session_id: str, planning_input: Mapping[str, Any],
        profile_sha256: str, planner_result: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Build a provenance-carrying replan payload without mutating the Manifest input."""
        session = self._db.execute(
            "SELECT * FROM information_gap_sessions WHERE session_id=?", (session_id,),
        ).fetchone()
        if session is None:
            raise KeyError(session_id)
        if _sha(planning_input) != str(session["planning_input_sha256"]):
            return {
                "status": "STALE_INPUT",
                "replan_status": "REPLAN_REQUIRES_REEVALUATION",
                "reason": "Manifest Planning Input SHA changed after the question was generated.",
            }
        if str(profile_sha256) != str(session["profile_sha256"]):
            return {
                "status": "STALE_INPUT",
                "replan_status": "REPLAN_REQUIRES_REEVALUATION",
                "reason": "Project Profile SHA changed after the question was generated.",
            }
        if _sha(planner_result) != str(session["planner_result_sha256"]):
            return {
                "status": "STALE_INPUT",
                "replan_status": "REPLAN_REQUIRES_REEVALUATION",
                "reason": "Planner result changed; evaluate blockers again before replanning.",
            }
        answers, stale = self._context_answers(
            project_id=str(session["project_id"]),
            project_run_id=str(session["project_run_id"]),
            target_id=session["target_id"], field_paths=None,
            dependencies={
                "parent_manifest_sha256": str(session["manifest_sha256"]),
                "parent_planning_input_sha256": str(session["planning_input_sha256"]),
                "profile_sha256": str(session["profile_sha256"]),
            },
        )
        if stale:
            return {
                "status": "STALE_ANSWERS",
                "replan_status": "REPLAN_REQUIRES_REEVALUATION",
                "stale_answer_record_ids": [item.get("record_id") for item in stale],
            }
        answer_context = [
            {
                "record_id": item["record_id"],
                "record_sha256": item["record_sha256"],
                "source_kind": "USER_ANSWER",
                "field_path": item["field_path"],
                "original_answer": deepcopy(item.get("original_answer")),
                "normalized_value": deepcopy(
                    item.get("normalized_value")
                    if item.get("normalized_value") is not None else item.get("value")
                ),
                "unit": item.get("unit"),
                "target_id": item.get("target_id"),
                "dependencies": deepcopy(dict(_record_dependencies(item))),
            }
            for item in answers
        ]
        return {
            "schema_version": "information-gap-replan/v1",
            "status": "READY" if answer_context else "NO_NEW_ANSWERS",
            "replan_status": "READY_FOR_REPLAN" if answer_context else "NO_NEW_ANSWERS",
            "planning_input": deepcopy(dict(planning_input)),
            "planning_input_sha256": str(session["planning_input_sha256"]),
            "user_answer_context": answer_context,
            "suppressed_field_paths": sorted({item["field_path"] for item in answer_context}),
            "suppressed_question_ids": [
                row["question_id"] for row in self._db.execute(
                    "SELECT question_id FROM information_gap_questions "
                    "WHERE session_id=? AND status='ANSWERED'", (session_id,),
                ).fetchall()
            ],
            "preserve_manifest_and_evidence_bytes": True,
            "user_answers_are_not_evidence": True,
            "user_answers_are_not_owner_approval": True,
        }

    def replan(
        self, *, session_id: str, planning_input: Mapping[str, Any],
        profile_sha256: str, planner_result: Mapping[str, Any], planner_adapter: Callable[..., Any],
    ) -> dict[str, Any]:
        """Call only an adapter that explicitly accepts USER_ANSWER context separately."""
        request = self.build_replan_request(
            session_id=session_id, planning_input=planning_input,
            profile_sha256=profile_sha256, planner_result=planner_result,
        )
        if request.get("status") != "READY":
            return request
        try:
            params = inspect.signature(planner_adapter).parameters
        except (TypeError, ValueError):
            params = {}
        accepts_kwargs = any(
            item.kind == inspect.Parameter.VAR_KEYWORD for item in params.values()
        )
        required = {"planning_input", "user_answer_context"}
        if not accepts_kwargs and not required.issubset(params):
            return {
                "status": "BLOCKED_SOFTWARE",
                "replan_status": "REPLAN_ADAPTER_UNSUPPORTED",
                "blocking_software_gaps": [{
                    "code": "PLANNER_ADAPTER_DOES_NOT_ACCEPT_USER_ANSWER_CONTEXT",
                    "message": "The current Planner API does not accept USER_ANSWER records as a separate source category.",
                    "required_seam": "planner_adapter(planning_input=..., user_answer_context=..., target_id=...)",
                }],
                "replan_request": request,
            }
        kwargs = {
            "planning_input": deepcopy(request["planning_input"]),
            "user_answer_context": deepcopy(request["user_answer_context"]),
        }
        if accepts_kwargs or "target_id" in params:
            kwargs["target_id"] = self._db.execute(
                "SELECT target_id FROM information_gap_sessions WHERE session_id=?", (session_id,),
            ).fetchone()["target_id"]
        if accepts_kwargs or "suppressed_field_paths" in params:
            kwargs["suppressed_field_paths"] = list(request["suppressed_field_paths"])
        if accepts_kwargs or "suppressed_question_ids" in params:
            kwargs["suppressed_question_ids"] = list(request["suppressed_question_ids"])
        result = planner_adapter(**kwargs)
        return {
            "status": "REPLANNED",
            "replan_status": "REPLANNED",
            "replan_request": request,
            "planner_result": result,
        }


__all__ = [
    "ContextStoreUnavailable", "InformationGapError", "InformationGapLoop",
    "ScientificContextStorePort",
]
