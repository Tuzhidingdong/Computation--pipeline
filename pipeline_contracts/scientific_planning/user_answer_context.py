"""Verified, source-neutral USER_ANSWER handoff for the ModelRecipe Planner.

This module adapts the public InformationGapLoop summary to complete,
digest-verified records read from the shared ScientificContextStore. It does
not persist answers, rewrite Manifest Evidence, or authorize Owner decisions.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any, Callable

from .bundle import canonical_sha256

USER_ANSWER_CONTEXT_SCHEMA = "pipeline.user_answer_context"
USER_ANSWER_CONTEXT_VERSION = 1
_PARENT_MANIFEST_KEY = "parent_manifest_sha256"
_PARENT_PLANNING_KEY = "parent_planning_input_sha256"


class UserAnswerContextError(ValueError):
    """A USER_ANSWER handoff is malformed, unverified, stale, or out of scope."""


def _is_sha256(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        int(value, 16)
    except ValueError:
        return False
    return True


def _input_scope(
    planning_input: Mapping[str, Any], target_id: str | None,
) -> dict[str, str | None]:
    project = planning_input.get("project")
    if not isinstance(project, Mapping):
        project = {}
    provenance = planning_input.get("provenance")
    if not isinstance(provenance, Mapping):
        provenance = {}
    project_id = str(project.get("project_id") or planning_input.get("project_id") or "")
    run_id = str(
        project.get("project_run_id")
        or planning_input.get("project_run_id")
        or ""
    )
    manifest_sha256 = str(
        project.get("manifest_sha256")
        or planning_input.get("manifest_sha256")
        or provenance.get("manifest_sha256")
        or ""
    )
    if not project_id or not run_id:
        raise UserAnswerContextError("planning input lacks exact Project and Project Run identity")
    if not _is_sha256(manifest_sha256):
        raise UserAnswerContextError("planning input lacks a valid parent Manifest SHA-256")
    if target_id is not None and (
        not isinstance(target_id, str) or not target_id.strip() or target_id != target_id.strip()
    ):
        raise UserAnswerContextError("target_id must be an exact non-empty string or None")
    return {
        "project_id": project_id,
        "run_id": run_id,
        "target_id": target_id,
        "parent_manifest_sha256": manifest_sha256.lower(),
        "parent_planning_input_digest": canonical_sha256(planning_input),
    }


def _record_dependencies(record: Mapping[str, Any]) -> Mapping[str, Any]:
    dependencies = record.get("dependencies")
    if not isinstance(dependencies, Mapping):
        raise UserAnswerContextError("USER_ANSWER record has no dependency fingerprint mapping")
    return dependencies


def _verify_record(
    record: Mapping[str, Any],
    *,
    scope: Mapping[str, Any],
    dependency_fingerprints: Mapping[str, Any],
) -> dict[str, Any]:
    item = deepcopy(dict(record))
    if item.get("schema_version") != "1.0.0":
        raise UserAnswerContextError("USER_ANSWER record has an unsupported Context Store schema")
    if item.get("source_kind") != "USER_ANSWER":
        raise UserAnswerContextError("only USER_ANSWER Context Records are accepted")
    if item.get("lifecycle_state") != "ACTIVE":
        raise UserAnswerContextError(
            f"USER_ANSWER record {item.get('record_id')!r} is not active"
        )
    if (
        item.get("project_id") != scope["project_id"]
        or item.get("project_run_id") != scope["run_id"]
        or item.get("target_id") != scope["target_id"]
    ):
        raise UserAnswerContextError("USER_ANSWER record Project/Run/target scope mismatch")
    field_path = item.get("field_path")
    if not isinstance(field_path, str) or not field_path.strip() or field_path != field_path.strip():
        raise UserAnswerContextError("USER_ANSWER record has no exact field_path")
    record_id = item.get("record_id")
    if not isinstance(record_id, str) or not record_id.strip():
        raise UserAnswerContextError("USER_ANSWER record has no record_id")
    record_sha256 = item.get("record_sha256")
    if not _is_sha256(record_sha256):
        raise UserAnswerContextError("USER_ANSWER record has no valid record_sha256")
    digest_payload = deepcopy(item)
    digest_payload.pop("record_sha256", None)
    digest_payload.pop("lifecycle_state", None)
    if canonical_sha256(digest_payload) != record_sha256.lower():
        raise UserAnswerContextError(
            f"USER_ANSWER record {record_id!r} failed canonical digest verification"
        )
    # The shared Store verifies its indexed value digest while reading the
    # canonical record; record_sha256 below independently binds the value too.
    dependencies = _record_dependencies(item)
    if set(dependencies) != set(dependency_fingerprints):
        raise UserAnswerContextError(
            f"USER_ANSWER record {record_id!r} dependency fingerprint set is incomplete"
        )
    if "target_id" in dependencies and dependencies.get("target_id") != scope["target_id"]:
        raise UserAnswerContextError(
            f"USER_ANSWER record {record_id!r} has a mismatched target dependency"
        )
    required_dependencies = {
        _PARENT_MANIFEST_KEY: scope["parent_manifest_sha256"],
        _PARENT_PLANNING_KEY: scope["parent_planning_input_digest"],
    }
    for key, expected in required_dependencies.items():
        if dependencies.get(key) != expected:
            raise UserAnswerContextError(
                f"USER_ANSWER record {record_id!r} is stale for dependency {key}"
            )
    for key, expected in dependency_fingerprints.items():
        if dependencies.get(key) != expected:
            raise UserAnswerContextError(
                f"USER_ANSWER record {record_id!r} does not match dependency fingerprint {key}"
            )
    original_answer = item.get("original_answer")
    if not isinstance(original_answer, str) or not original_answer.strip():
        raise UserAnswerContextError("USER_ANSWER record must preserve a non-empty original_answer")
    # Trust and actor identity are copied exactly as persisted by the trusted
    # Context Store boundary. They are metadata only and confer no approval.
    # PR #274 removed caller-asserted actor/trust injection. Until an
    # authenticated host principal is integrated, ordinary answers are always
    # UNVERIFIED / UNCONFIRMED with no attributed actor.
    if (
        item.get("trust_level") != "UNVERIFIED"
        or item.get("confirmation_status") != "UNCONFIRMED"
        or item.get("created_by") is not None
    ):
        raise UserAnswerContextError(
            "ordinary USER_ANSWER record violates the #274 trust boundary"
        )
    return item


def validate_user_answer_context(
    user_answer_context: Mapping[str, Any] | None,
    planning_input: Mapping[str, Any],
    *,
    target_id: str | None = None,
) -> dict[str, Any] | None:
    """Validate a versioned context mapping against one exact planning pass."""
    if user_answer_context is None:
        return None
    if not isinstance(user_answer_context, Mapping):
        raise UserAnswerContextError("user_answer_context must be a versioned Mapping")
    context = deepcopy(dict(user_answer_context))
    if context.get("schema") != USER_ANSWER_CONTEXT_SCHEMA:
        raise UserAnswerContextError("user_answer_context schema identifier is unsupported")
    if context.get("schema_version") != USER_ANSWER_CONTEXT_VERSION:
        raise UserAnswerContextError("user_answer_context schema_version is unsupported")
    context_status = context.get("status")
    if context_status is not None and context_status not in {"READY", "EMPTY", "CONFLICT"}:
        raise UserAnswerContextError(
            f"user_answer_context status {context_status!r} is not eligible for Planner handoff"
        )
    scope = _input_scope(planning_input, target_id)
    if (
        context.get("project_id") != scope["project_id"]
        or context.get("run_id") != scope["run_id"]
        or context.get("target_id") != scope["target_id"]
        or context.get("parent_manifest_sha256") != scope["parent_manifest_sha256"]
        or context.get("parent_planning_input_digest") != scope["parent_planning_input_digest"]
    ):
        raise UserAnswerContextError("user_answer_context scope or parent digest does not match this planning pass")
    dependency_fingerprints = context.get("dependency_fingerprints")
    if not isinstance(dependency_fingerprints, Mapping):
        raise UserAnswerContextError("user_answer_context dependency_fingerprints must be a Mapping")
    if (
        dependency_fingerprints.get(_PARENT_MANIFEST_KEY) != scope["parent_manifest_sha256"]
        or dependency_fingerprints.get(_PARENT_PLANNING_KEY) != scope["parent_planning_input_digest"]
    ):
        raise UserAnswerContextError("user_answer_context parent dependency fingerprints do not match")
    records = context.get("records")
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
        raise UserAnswerContextError("user_answer_context records must be a sequence")
    verified: list[dict[str, Any]] = []
    seen: set[str] = set()
    for record in records:
        if not isinstance(record, Mapping):
            raise UserAnswerContextError("user_answer_context contains a non-object record")
        record_id = str(record.get("record_id") or "")
        if not record_id or record_id in seen:
            raise UserAnswerContextError("user_answer_context contains a missing or duplicate record_id")
        seen.add(record_id)
        verified.append(_verify_record(
            record, scope=scope, dependency_fingerprints=dependency_fingerprints,
        ))
    context["records"] = verified
    context["dependency_fingerprints"] = dict(dependency_fingerprints)
    return context


def build_user_answer_context(
    planning_input: Mapping[str, Any],
    *,
    target_id: str | None,
    records: Sequence[Mapping[str, Any]],
    dependency_fingerprints: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the stable Planner mapping from complete, verified Context Records."""
    scope = _input_scope(planning_input, target_id)
    normalized_records = [deepcopy(dict(record)) for record in records]
    fingerprints: dict[str, Any] = {
        _PARENT_MANIFEST_KEY: scope["parent_manifest_sha256"],
        _PARENT_PLANNING_KEY: scope["parent_planning_input_digest"],
    }
    # USER_ANSWER rows created by one clarification session share the same
    # active Run dependencies. Require agreement instead of dropping a changed
    # fingerprint or selecting the newest record.
    if normalized_records:
        first_dependencies = dict(_record_dependencies(normalized_records[0]))
        for record in normalized_records[1:]:
            current = dict(_record_dependencies(record))
            if set(current) != set(first_dependencies):
                raise UserAnswerContextError("USER_ANSWER records have different dependency fingerprint sets")
            for key, value in first_dependencies.items():
                if current.get(key) != value:
                    raise UserAnswerContextError(
                        f"USER_ANSWER records disagree on dependency fingerprint {key}"
                    )
        for key, value in first_dependencies.items():
            if key in fingerprints and fingerprints[key] != value:
                raise UserAnswerContextError(
                    f"dependency fingerprint {key} conflicts with the active planning pass"
                )
            fingerprints[str(key)] = deepcopy(value)
    if dependency_fingerprints is not None:
        if not isinstance(dependency_fingerprints, Mapping):
            raise UserAnswerContextError("dependency_fingerprints must be a Mapping")
        if dict(dependency_fingerprints) != fingerprints:
            raise UserAnswerContextError(
                "supplied dependency_fingerprints differ from the records' verified dependencies"
            )
    context = {
        "schema": USER_ANSWER_CONTEXT_SCHEMA,
        "schema_version": USER_ANSWER_CONTEXT_VERSION,
        "project_id": scope["project_id"],
        "run_id": scope["run_id"],
        "target_id": scope["target_id"],
        "parent_manifest_sha256": scope["parent_manifest_sha256"],
        "parent_planning_input_digest": scope["parent_planning_input_digest"],
        "dependency_fingerprints": fingerprints,
        "records": normalized_records,
    }
    validated = validate_user_answer_context(context, planning_input, target_id=target_id)
    assert validated is not None
    return validated


def create_user_answer_planner_adapter(
    context_store: Any,
    *,
    planner: Callable[..., Any] | None = None,
) -> Callable[..., Any]:
    """Create the adapter expected by InformationGapLoop.replan.

    The loop passes compact record summaries. This adapter re-reads the exact
    Project/Run/target USER_ANSWER rows from the existing Context Store, checks
    their IDs/digests/dependencies, and supplies complete records to the Planner.
    """
    getter = getattr(context_store, "get_records", None)
    if not callable(getter):
        raise UserAnswerContextError("ScientificContextStore must expose get_records")
    if planner is None:
        from .model_recipe_planner import plan_model_recipe_from_context
        planner = plan_model_recipe_from_context

    def planner_adapter(
        planning_input: Mapping[str, Any],
        *,
        user_answer_context: Any,
        target_id: str | None = None,
        suppressed_field_paths: Sequence[str] | None = None,
        suppressed_question_ids: Sequence[str] | None = None,
    ) -> Any:
        del suppressed_field_paths, suppressed_question_ids
        scope = _input_scope(planning_input, target_id)
        header: Mapping[str, Any] = {}
        if isinstance(user_answer_context, Mapping):
            header = user_answer_context
            if header.get("schema") != USER_ANSWER_CONTEXT_SCHEMA:
                raise UserAnswerContextError("mapping handoff has an unsupported schema identifier")
            if header.get("schema_version") != USER_ANSWER_CONTEXT_VERSION:
                raise UserAnswerContextError("mapping handoff has an unsupported schema_version")
            for key, expected in (
                ("project_id", scope["project_id"]),
                ("run_id", scope["run_id"]),
                ("target_id", scope["target_id"]),
                ("parent_manifest_sha256", scope["parent_manifest_sha256"]),
                ("parent_planning_input_digest", scope["parent_planning_input_digest"]),
            ):
                if header.get(key) != expected:
                    raise UserAnswerContextError(f"mapping handoff {key} does not match the active planning pass")
            summaries = header.get("records")
            supplied_fingerprints = header.get("dependency_fingerprints")
            if supplied_fingerprints is not None and not isinstance(supplied_fingerprints, Mapping):
                raise UserAnswerContextError("mapping handoff dependency_fingerprints must be a Mapping")
        else:
            summaries = user_answer_context
            supplied_fingerprints = None
        if not isinstance(summaries, Sequence) or isinstance(summaries, (str, bytes)):
            raise UserAnswerContextError("InformationGapLoop must supply a sequence of answer-record summaries")
        if not summaries:
            return planner(planning_input, target_id=target_id)
        summary_rows: list[Mapping[str, Any]] = []
        identifiers: set[str] = set()
        for summary in summaries:
            if not isinstance(summary, Mapping):
                raise UserAnswerContextError("answer summary is not an object")
            record_id = str(summary.get("record_id") or "")
            field_path = str(summary.get("field_path") or "")
            if not record_id or record_id in identifiers or not field_path:
                raise UserAnswerContextError("answer summaries contain a missing/duplicate record ID or field path")
            if summary.get("source_kind") != "USER_ANSWER":
                raise UserAnswerContextError("answer summary source_kind is not USER_ANSWER")
            identifiers.add(record_id)
            summary_rows.append(summary)
        try:
            stored = getter(
                project_id=scope["project_id"],
                project_run_id=scope["run_id"],
                target_id=scope["target_id"],
                source_kind="USER_ANSWER",
                field_paths=None,
                include_superseded=True,
            )
        except Exception as exc:
            raise UserAnswerContextError(f"ScientificContextStore read-back failed: {type(exc).__name__}: {exc}") from exc
        if not isinstance(stored, Sequence) or isinstance(stored, (str, bytes)):
            raise UserAnswerContextError("ScientificContextStore get_records returned a non-sequence")
        stored_by_id = {
            str(item.get("record_id")): item
            for item in stored if isinstance(item, Mapping) and item.get("record_id")
        }
        active_store_ids = {
            record_id for record_id, item in stored_by_id.items()
            if item.get("lifecycle_state") == "ACTIVE"
        }
        if active_store_ids != identifiers:
            raise UserAnswerContextError(
                "active USER_ANSWER Store snapshot changed after the clarification replan request"
            )
        complete_records: list[Mapping[str, Any]] = []
        for summary in summary_rows:
            record_id = str(summary["record_id"])
            record = stored_by_id.get(record_id)
            if record is None:
                raise UserAnswerContextError(f"USER_ANSWER record {record_id!r} is not present in the exact Store scope")
            if (
                summary.get("record_sha256") != record.get("record_sha256")
                or summary.get("field_path") != record.get("field_path")
                or summary.get("target_id") != record.get("target_id")
                or summary.get("original_answer") != record.get("original_answer")
                or summary.get("unit") != record.get("unit")
            ):
                raise UserAnswerContextError(f"USER_ANSWER summary does not match Store record {record_id!r}")
            summary_value = (
                summary.get("normalized_value")
                if summary.get("normalized_value") is not None else summary.get("value")
            )
            stored_value = (
                record.get("normalized_value")
                if record.get("normalized_value") is not None else record.get("value")
            )
            if canonical_sha256(summary_value) != canonical_sha256(stored_value):
                raise UserAnswerContextError(f"USER_ANSWER normalized value changed for record {record_id!r}")
            if "dependencies" in summary and canonical_sha256(summary.get("dependencies")) != canonical_sha256(record.get("dependencies")):
                raise UserAnswerContextError(f"USER_ANSWER dependency fingerprints changed for record {record_id!r}")
            complete_records.append(record)
        context = build_user_answer_context(
            planning_input,
            target_id=target_id,
            records=complete_records,
            dependency_fingerprints=supplied_fingerprints,
        )
        return planner(
            planning_input,
            user_answer_context=context,
            target_id=target_id,
        )

    return planner_adapter



def build_user_answer_context_for_run(
    *,
    project_id: str,
    project_run_id: str | None = None,
    run_id: str | None = None,
    target_id: str | None = None,
    planning_input: Mapping[str, Any],
    planning_input_sha256: str,
    context_store: Any,
    information_gap_result: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve the validated #267 replan envelope into the #277 Planner handoff.

    This is read-only. Answer values remain exclusively in the shared
    ScientificContextStore. Every record is bound to one exact Project/Run/
    target and the exact canonical Planning Input digest.
    """
    selected_run = project_run_id or run_id

    def blocked(status: str, code: str, message: str) -> dict[str, Any]:
        return {
            "status": status,
            "schema": USER_ANSWER_CONTEXT_SCHEMA,
            "schema_version": USER_ANSWER_CONTEXT_VERSION,
            "project_id": project_id,
            "run_id": selected_run,
            "target_id": target_id,
            "parent_planning_input_digest": planning_input_sha256,
            "dependency_fingerprints": {},
            "records": [],
            "diagnostics": [{"code": code, "message": message}],
            "blockers": [{"code": code, "message": message}],
        }

    if not isinstance(selected_run, str) or not selected_run.strip():
        return blocked("INVALID", "USER_ANSWER_SCOPE_INVALID", "An exact Project Run ID is required.")
    if project_run_id is not None and run_id is not None and project_run_id != run_id:
        return blocked("INVALID", "USER_ANSWER_SCOPE_INVALID", "project_run_id and run_id disagree.")
    if not isinstance(planning_input, Mapping):
        return blocked("INVALID", "USER_ANSWER_PLANNING_INPUT_INVALID", "planning_input must be a Mapping.")
    if not _is_sha256(planning_input_sha256):
        return blocked("INVALID", "USER_ANSWER_PLANNING_DIGEST_INVALID", "planning_input_sha256 must be a SHA-256 digest.")
    actual_digest = canonical_sha256(planning_input)
    if actual_digest != planning_input_sha256.lower():
        return blocked("STALE", "USER_ANSWER_PLANNING_DIGEST_STALE", "The supplied digest does not match the active Planning Input.")
    try:
        scope = _input_scope(planning_input, target_id)
    except UserAnswerContextError as exc:
        return blocked("INVALID", "USER_ANSWER_SCOPE_INVALID", str(exc))
    if scope["project_id"] != project_id or scope["run_id"] != selected_run:
        return blocked("INVALID", "USER_ANSWER_SCOPE_MISMATCH", "The Planning Input is not bound to the supplied Project/Run scope.")

    manifest_digest = scope["parent_manifest_sha256"]
    base_dependencies = {
        _PARENT_MANIFEST_KEY: manifest_digest,
        _PARENT_PLANNING_KEY: actual_digest,
    }

    def empty() -> dict[str, Any]:
        return {
            "status": "EMPTY",
            "schema": USER_ANSWER_CONTEXT_SCHEMA,
            "schema_version": USER_ANSWER_CONTEXT_VERSION,
            "project_id": project_id,
            "run_id": selected_run,
            "target_id": target_id,
            "parent_manifest_sha256": manifest_digest,
            "parent_planning_input_digest": actual_digest,
            "dependency_fingerprints": base_dependencies,
            "records": [],
            "diagnostics": [],
            "blockers": [],
        }

    if information_gap_result is None:
        return empty()
    if not isinstance(information_gap_result, Mapping):
        return blocked("INVALID", "INFORMATION_GAP_REPLAN_INVALID", "information_gap_result must be a Mapping.")

    request_status = str(information_gap_result.get("status") or "").upper()
    if request_status in {"STALE_INPUT", "STALE_ANSWERS"}:
        return blocked("STALE", "USER_ANSWER_CONTEXT_STALE", "The #267 replan request reports stale input or answer dependencies.")
    if request_status == "NO_NEW_ANSWERS":
        return empty()
    if (
        request_status != "READY"
        or information_gap_result.get("schema_version") != "information-gap-replan/v1"
        or str(information_gap_result.get("planning_input_sha256") or "").lower() != actual_digest
        or information_gap_result.get("preserve_manifest_and_evidence_bytes") is not True
        or information_gap_result.get("user_answers_are_not_evidence") is not True
        or information_gap_result.get("user_answers_are_not_owner_approval") is not True
    ):
        return blocked("INVALID", "INFORMATION_GAP_REPLAN_INVALID", "The #267 request is not READY or does not bind this exact immutable Planning Input.")

    summaries = information_gap_result.get("user_answer_context")
    if not isinstance(summaries, Sequence) or isinstance(summaries, (str, bytes)):
        return blocked("INVALID", "INFORMATION_GAP_REPLAN_INVALID", "The #267 request has no USER_ANSWER record sequence.")
    if not summaries:
        return empty()

    identifiers: set[str] = set()
    for summary in summaries:
        if not isinstance(summary, Mapping):
            return blocked("INVALID", "USER_ANSWER_SUMMARY_INVALID", "The replan request contains a non-object answer summary.")
        record_id = str(summary.get("record_id") or "")
        if (
            not record_id or record_id in identifiers
            or summary.get("source_kind") != "USER_ANSWER"
            or summary.get("target_id") != target_id
            or not _is_sha256(summary.get("record_sha256"))
        ):
            return blocked("INVALID", "USER_ANSWER_SUMMARY_INVALID", "An answer summary has invalid ID, digest, source kind or target scope.")
        identifiers.add(record_id)

    getter = getattr(context_store, "get_records", None)
    if not callable(getter):
        return blocked("UNAVAILABLE", "SCIENTIFIC_CONTEXT_STORE_UNAVAILABLE", "The shared ScientificContextStore.get_records API is unavailable.")
    try:
        stored = getter(
            project_id=project_id,
            project_run_id=selected_run,
            target_id=target_id,
            source_kind="USER_ANSWER",
            field_paths=None,
            include_superseded=True,
        )
    except Exception as exc:
        return blocked("UNAVAILABLE", "SCIENTIFIC_CONTEXT_STORE_READ_FAILED", f"Context Store read-back failed: {type(exc).__name__}.")
    if not isinstance(stored, Sequence) or isinstance(stored, (str, bytes)):
        return blocked("INVALID", "SCIENTIFIC_CONTEXT_STORE_INVALID", "Context Store returned a non-sequence.")

    by_id = {
        str(item.get("record_id")): item
        for item in stored
        if isinstance(item, Mapping) and item.get("record_id")
    }
    active_ids = {
        record_id for record_id, item in by_id.items()
        if item.get("lifecycle_state") == "ACTIVE"
    }
    if active_ids != identifiers:
        return blocked("STALE", "USER_ANSWER_ACTIVE_SNAPSHOT_CHANGED", "The active USER_ANSWER Store snapshot changed after the replan request was issued.")

    complete_records: list[Mapping[str, Any]] = []
    for summary in summaries:
        record_id = str(summary["record_id"])
        record = by_id.get(record_id)
        if not isinstance(record, Mapping):
            return blocked("STALE", "USER_ANSWER_RECORD_MISSING", f"USER_ANSWER record {record_id} is no longer present.")
        record_value = record.get("normalized_value")
        if record_value is None:
            record_value = record.get("value")
        summary_value = summary.get("normalized_value")
        if summary_value is None:
            summary_value = summary.get("value")
        if (
            summary.get("record_sha256") != record.get("record_sha256")
            or summary.get("field_path") != record.get("field_path")
            or summary.get("original_answer") != record.get("original_answer")
            or summary.get("unit") != record.get("unit")
            or summary.get("target_id") != record.get("target_id")
            or canonical_sha256(summary_value) != canonical_sha256(record_value)
            or (
                "dependencies" in summary
                and canonical_sha256(summary.get("dependencies")) != canonical_sha256(record.get("dependencies"))
            )
        ):
            return blocked("STALE", "USER_ANSWER_RECORD_MISMATCH", f"Answer summary does not match stored record {record_id}.")
        complete_records.append(record)

    try:
        context = build_user_answer_context(
            planning_input, target_id=target_id, records=complete_records,
        )
    except UserAnswerContextError as exc:
        return blocked("STALE", "USER_ANSWER_CONTEXT_INVALID", str(exc))
    context.update({"status": "READY", "diagnostics": [], "blockers": []})

    values_by_path: dict[str, set[str]] = {}
    for record in complete_records:
        value = record.get("normalized_value")
        if value is None:
            value = record.get("value")
        values_by_path.setdefault(str(record.get("field_path") or ""), set()).add(canonical_sha256(value))
    conflicts = sorted(path for path, values in values_by_path.items() if len(values) > 1)
    if conflicts:
        context["status"] = "CONFLICT"
        context["diagnostics"] = [{
            "code": "USER_ANSWER_FIELD_CONFLICT",
            "field_paths": conflicts,
            "record_ids": sorted(identifiers),
        }]
        context["blockers"] = list(context["diagnostics"])
    return context


__all__ = [
    "USER_ANSWER_CONTEXT_SCHEMA",
    "USER_ANSWER_CONTEXT_VERSION",
    "UserAnswerContextError",
    "build_user_answer_context",
    "validate_user_answer_context",
    "create_user_answer_planner_adapter",
    "build_user_answer_context_for_run",
]
