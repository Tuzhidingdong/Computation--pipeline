"""Provenance-aware append-only context records in an existing WorkflowStore DB."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .contracts import (
    SCHEMA_VERSION,
    ContextRecord,
    ContextSchemaError,
    ContextValidationError,
    CorruptContextRecordError,
    StaleDependencyError,
)

_MISSING = object()
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_TOKEN_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_REQUIRED_TABLES = {
    "scientific_context_meta",
    "scientific_context_records",
    "scientific_context_events",
}


def _canonical(value: Any) -> str:
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ContextValidationError(f"value is not canonical JSON: {exc}") from exc


def _json_copy(value: Any) -> Any:
    return json.loads(_canonical(value))


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _sha256(value: Any, name: str, *, optional: bool = True) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value.lower()):
        raise ContextValidationError(f"{name} must be a 64-character SHA-256 hex digest")
    return value.lower()


def _text(value: Any, name: str, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ContextValidationError(f"{name} must be a non-empty trimmed string")
    if any(ord(ch) < 32 for ch in value):
        raise ContextValidationError(f"{name} must not contain control characters")
    return value


def _token(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _TOKEN_RE.fullmatch(value):
        raise ContextValidationError(f"{name} must be an uppercase identifier")
    return value


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


class ScientificContextStore:
    """A context service bound to an existing WorkflowStore or sqlite3 connection.

    The constructor never accepts a path and never opens a connection.  The optional
    actor_context must be supplied by the trusted host at its authentication boundary;
    write methods intentionally expose no caller-controlled actor identity parameter.
    """

    def __init__(
        self,
        workflow_store_or_connection: Any,
        *,
        owner_decision_resolver: Any | None = None,
    ) -> None:
        connection = (
            workflow_store_or_connection
            if isinstance(workflow_store_or_connection, sqlite3.Connection)
            else getattr(workflow_store_or_connection, "_db", None)
        )
        if not isinstance(connection, sqlite3.Connection):
            raise TypeError(
                "ScientificContextStore requires an existing WorkflowStore or sqlite3.Connection; "
                "it does not accept a database path"
            )
        self._db = connection
        self._owner_decision_resolver = None
        if owner_decision_resolver is not None:
            # Only the existing host-owned ProjectLifecycle object is accepted;
            # plain Mapping/callable/name claims are not authentication.
            from ..project_lifecycle import ProjectLifecycle
            if type(owner_decision_resolver) is not ProjectLifecycle:
                raise TypeError(
                    "owner_decision_resolver must be a ProjectLifecycle instance"
                )
            if owner_decision_resolver.db is not self._db:
                raise ValueError(
                    "owner_decision_resolver must share the exact WorkflowStore connection"
                )
            self._owner_decision_resolver = owner_decision_resolver
        if not self._db.in_transaction:
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.execute("PRAGMA busy_timeout=30000")
        self._ensure_schema()

    @property
    def connection(self) -> sqlite3.Connection:
        """Return the exact injected connection; no secondary connection is held."""
        return self._db

    def _transaction(self):
        class Savepoint:
            def __init__(inner, connection):
                inner.connection = connection
                inner.name = "scientific_context_" + uuid.uuid4().hex
                inner.parent_transaction = False

            def __enter__(inner):
                inner.parent_transaction = inner.connection.in_transaction
                if inner.parent_transaction:
                    inner.connection.execute(f"SAVEPOINT {inner.name}")
                else:
                    # Acquire the SQLite writer reservation before reading dependencies
                    # or idempotency keys; this avoids WAL read-to-write upgrade races.
                    inner.connection.execute("BEGIN IMMEDIATE")
                return inner

            def __exit__(inner, exc_type, exc, traceback):
                if inner.parent_transaction:
                    if exc_type is None:
                        inner.connection.execute(f"RELEASE SAVEPOINT {inner.name}")
                    else:
                        inner.connection.execute(f"ROLLBACK TO SAVEPOINT {inner.name}")
                        inner.connection.execute(f"RELEASE SAVEPOINT {inner.name}")
                elif exc_type is None:
                    inner.connection.execute("COMMIT")
                else:
                    inner.connection.execute("ROLLBACK")
                return False

        return Savepoint(self._db)

    def _ensure_schema(self) -> None:
        with self._transaction():
            existing = {
                row[0]
                for row in self._db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            found = existing.intersection(_REQUIRED_TABLES)
            if not found:
                statements = (
                    """
                    CREATE TABLE scientific_context_meta (
                        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                        schema_version TEXT NOT NULL
                    )
                    """,
                    """
                    CREATE TABLE scientific_context_records (
                        record_id TEXT PRIMARY KEY,
                        project_id TEXT NOT NULL,
                        project_run_id TEXT,
                        target_id TEXT,
                        field_path TEXT NOT NULL,
                        source_kind TEXT NOT NULL,
                        value_sha256 TEXT NOT NULL,
                        idempotency_key TEXT NOT NULL UNIQUE,
                        supersedes_record_id TEXT,
                        created_at TEXT NOT NULL,
                        record_sha256 TEXT NOT NULL,
                        record_json TEXT NOT NULL,
                        FOREIGN KEY(supersedes_record_id)
                            REFERENCES scientific_context_records(record_id)
                    )
                    """,
                    """
                    CREATE INDEX scientific_context_scope_field_idx
                        ON scientific_context_records
                        (project_id, project_run_id, target_id, field_path)
                    """,
                    """
                    CREATE INDEX scientific_context_scope_source_idx
                        ON scientific_context_records
                        (project_id, project_run_id, target_id, source_kind)
                    """,
                    """
                    CREATE TABLE scientific_context_events (
                        event_id TEXT PRIMARY KEY,
                        record_id TEXT,
                        project_id TEXT NOT NULL,
                        project_run_id TEXT,
                        target_id TEXT,
                        event_type TEXT NOT NULL,
                        event_sha256 TEXT NOT NULL,
                        event_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        FOREIGN KEY(record_id)
                            REFERENCES scientific_context_records(record_id)
                    )
                    """,
                    """
                    CREATE INDEX scientific_context_events_record_idx
                        ON scientific_context_events(record_id, created_at)
                    """,
                    "INSERT INTO scientific_context_meta(singleton, schema_version) VALUES(1, '1.0.0')",
                )
                for statement in statements:
                    self._db.execute(statement)
                return

            if found != _REQUIRED_TABLES:
                raise ContextSchemaError(
                    "incomplete scientific context schema; refusing implicit repair or reset"
                )
            meta_columns = {
                row[1] for row in self._db.execute(
                    "PRAGMA table_info(scientific_context_meta)"
                ).fetchall()
            }
            record_columns = {
                row[1] for row in self._db.execute(
                    "PRAGMA table_info(scientific_context_records)"
                ).fetchall()
            }
            event_columns = {
                row[1] for row in self._db.execute(
                    "PRAGMA table_info(scientific_context_events)"
                ).fetchall()
            }
            if not {"singleton", "schema_version"}.issubset(meta_columns):
                raise ContextSchemaError("scientific context metadata table is damaged")
            if not {
                "record_id", "project_id", "project_run_id", "target_id", "field_path",
                "source_kind", "value_sha256", "idempotency_key", "supersedes_record_id",
                "created_at", "record_sha256", "record_json",
            }.issubset(record_columns):
                raise ContextSchemaError("scientific context records table is incomplete")
            if not {
                "event_id", "record_id", "project_id", "project_run_id", "target_id",
                "event_type", "event_sha256", "event_json", "created_at",
            }.issubset(event_columns):
                raise ContextSchemaError("scientific context events table is incomplete")
            row = self._db.execute(
                "SELECT schema_version FROM scientific_context_meta WHERE singleton=1"
            ).fetchone()
            if row is None:
                raise ContextSchemaError("scientific context schema metadata is missing")
            if row[0] != SCHEMA_VERSION:
                raise ContextSchemaError(
                    f"unsupported scientific context schema {row[0]!r}; "
                    f"this implementation supports {SCHEMA_VERSION!r}"
                )

    @staticmethod
    def _validate_scope(
        project_id: Any, project_run_id: Any, target_id: Any
    ) -> tuple[str, str | None, str | None]:
        project = _text(project_id, "project_id")
        run = _text(project_run_id, "project_run_id", optional=True)
        target = _text(target_id, "target_id", optional=True)
        if target is not None and run is None:
            raise ContextValidationError("target_id requires an explicit project_run_id")
        return project, run, target

    @staticmethod
    def _scope_sql() -> str:
        return "project_id=? AND project_run_id IS ? AND target_id IS ?"

    @staticmethod
    def _validate_field_path(field_path: Any) -> str:
        path = _text(field_path, "field_path")
        if path.startswith(".") or path.endswith(".") or ".." in path:
            raise ContextValidationError("field_path must be a stable non-empty path")
        return path

    @staticmethod
    def _validate_dependencies(dependencies: Mapping[str, Any] | None) -> dict[str, Any]:
        if dependencies is None:
            return {}
        if not isinstance(dependencies, Mapping):
            raise ContextValidationError("dependencies must be a mapping of keys to fingerprints")
        result: dict[str, Any] = {}
        for key, value in dependencies.items():
            normalized_key = _text(key, "dependency key")
            if "sha256" in normalized_key.lower():
                result[normalized_key] = _sha256(
                    value, f"dependency {normalized_key}", optional=False
                )
            else:
                result[normalized_key] = _json_copy(value)
        return result

    def _actor(self) -> tuple[None, str]:
        # No host-authenticated principal is integrated. Never infer one from
        # caller-provided strings or mappings.
        return None, "UNVERIFIED"

    def _verify_record_trust_contract(self, payload: Mapping[str, Any]) -> None:
        if payload.get("source_kind") != "OWNER_DECISION_RECORD":
            if (
                payload.get("trust_level") != "UNVERIFIED"
                or payload.get("confirmation_status") != "UNCONFIRMED"
                or payload.get("created_by") is not None
            ):
                raise CorruptContextRecordError(
                    "ordinary context record contains caller-asserted trust or actor identity"
                )
            return

        resolver = self._owner_decision_resolver
        if resolver is None:
            raise ContextValidationError(
                "OWNER_DECISION_RECORD cannot be read without its ProjectLifecycle resolver"
            )
        reference = payload.get("value")
        if not isinstance(reference, Mapping) or set(reference) != {
            "decision_record_id", "record_sha256"
        }:
            raise CorruptContextRecordError(
                "OWNER_DECISION_RECORD must contain only a canonical ID/SHA reference"
            )
        decision_id = _text(reference.get("decision_record_id"), "decision_record_id")
        try:
            canonical = resolver.owner_scientific_decision_record(decision_id)
        except Exception as exc:
            raise ContextValidationError(
                "canonical Owner DecisionRecord is missing or failed integrity verification"
            ) from exc
        digest = str(canonical.get("record_sha256") or "").lower()
        expected_ref = {"decision_record_id": decision_id, "record_sha256": digest}
        if canonical.get("status") != "APPROVED":
            raise ContextValidationError(
                f"canonical Owner DecisionRecord is not active: {canonical.get('status')!r}"
            )
        if (
            digest != reference.get("record_sha256")
            or canonical.get("decision_record_id") != decision_id
            or canonical["record"].get("project_id") != payload.get("project_id")
            or canonical["record"].get("project_run_id") != payload.get("project_run_id")
            or canonical.get("target_id") != payload.get("target_id")
            or canonical.get("field_path") != payload.get("field_path")
            or payload.get("source_ref")
                != f"ProjectLifecycle.OwnerDecisionRecord:{decision_id}"
            or payload.get("source_refs") != [expected_ref]
            or payload.get("source_sha256") != digest
            or payload.get("trust_level") != "OWNER_DECISION_VERIFIED"
            or payload.get("confirmation_status") != "CONFIRMED"
            or payload.get("created_by") is not None
            or payload.get("dependencies", {}).get("owner_decision_record_sha256") != digest
        ):
            raise CorruptContextRecordError(
                "OWNER_DECISION_RECORD reference does not match its canonical ID, digest, or exact scope"
            )

    def _append_event(
        self,
        *,
        project_id: str,
        project_run_id: str | None,
        target_id: str | None,
        event_type: str,
        record_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        kind = _token(event_type, "event_type")
        actor_id, _ = self._actor()
        created_at = _now()
        event = {
            "event_id": "sce-" + uuid.uuid4().hex,
            "record_id": record_id,
            "project_id": project_id,
            "project_run_id": project_run_id,
            "target_id": target_id,
            "event_type": kind,
            "payload": _json_copy(dict(payload or {})),
            "created_at": created_at,
            "created_by": actor_id,
            "schema_version": SCHEMA_VERSION,
        }
        event["event_sha256"] = _digest(event)
        self._db.execute(
            """
            INSERT INTO scientific_context_events
            (event_id, record_id, project_id, project_run_id, target_id,
             event_type, event_sha256, event_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event["event_id"], record_id, project_id, project_run_id, target_id,
                kind, event["event_sha256"], _canonical(event), created_at,
            ),
        )
        return event

    def add_record(
        self,
        *,
        project_id: str,
        project_run_id: str | None = None,
        target_id: str | None = None,
        field_path: str,
        value: Any = _MISSING,
        normalized_value: Any = _MISSING,
        original_answer: str | None = None,
        unit: str | None = None,
        data_type: str | None = None,
        source_kind: str,
        source_ref: str | None = None,
        source_refs: Sequence[Any] | None = None,
        source_sha256: str | None = None,
        locator: Any = None,
        source_metadata: Mapping[str, Any] | None = None,
        generated_by: str | None = None,
        stage: str | None = None,
        dependencies: Mapping[str, Any] | None = None,
        dependency_summary: str | None = None,
        supersedes_record_id: str | None = None,
    ) -> ContextRecord:
        """Add an unverified record; trust and actor claims are not caller inputs."""
        if source_kind == "OWNER_DECISION_RECORD":
            raise ContextValidationError(
                "use record_owner_decision_reference() for canonical Owner records"
            )
        return self._add_record(
            project_id=project_id,
            project_run_id=project_run_id,
            target_id=target_id,
            field_path=field_path,
            value=value,
            normalized_value=normalized_value,
            original_answer=original_answer,
            unit=unit,
            data_type=data_type,
            source_kind=source_kind,
            source_ref=source_ref,
            source_refs=source_refs,
            source_sha256=source_sha256,
            locator=locator,
            source_metadata=source_metadata,
            generated_by=generated_by,
            stage=stage,
            dependencies=dependencies,
            dependency_summary=dependency_summary,
            supersedes_record_id=supersedes_record_id,
            trust_level="UNVERIFIED",
            confirmation_status="UNCONFIRMED",
        )

    def _add_record(
        self,
        *,
        project_id: str,
        project_run_id: str | None = None,
        target_id: str | None = None,
        field_path: str,
        value: Any = _MISSING,
        normalized_value: Any = _MISSING,
        original_answer: str | None = None,
        unit: str | None = None,
        data_type: str | None = None,
        source_kind: str,
        source_ref: str | None = None,
        source_refs: Sequence[Any] | None = None,
        source_sha256: str | None = None,
        locator: Any = None,
        source_metadata: Mapping[str, Any] | None = None,
        trust_level: str | None = None,
        confirmation_status: str = "UNCONFIRMED",
        generated_by: str | None = None,
        stage: str | None = None,
        dependencies: Mapping[str, Any] | None = None,
        dependency_summary: str | None = None,
        supersedes_record_id: str | None = None,
    ) -> ContextRecord:
        project, run, target = self._validate_scope(project_id, project_run_id, target_id)
        path = self._validate_field_path(field_path)
        kind = _token(source_kind, "source_kind")
        if kind == "OWNER_DECISION_RECORD":
            if (
                trust_level != "OWNER_DECISION_VERIFIED"
                or confirmation_status != "CONFIRMED"
            ):
                raise ContextValidationError(
                    "OWNER_DECISION_RECORD trust can only follow canonical ProjectLifecycle verification"
                )
        elif trust_level != "UNVERIFIED" or confirmation_status != "UNCONFIRMED":
            raise ContextValidationError(
                "ordinary writes cannot assert trust_level or confirmation_status"
            )
        if value is not _MISSING and normalized_value is not _MISSING:
            if _canonical(value) != _canonical(normalized_value):
                raise ContextValidationError("value and normalized_value disagree")
        stored_value = normalized_value if normalized_value is not _MISSING else value
        if stored_value is _MISSING:
            raise ContextValidationError("value or normalized_value is required")
        value_json = _canonical(stored_value)
        answer = _text(
            original_answer, "original_answer", optional=(kind != "USER_ANSWER")
        )
        normalized_unit = _text(unit, "unit", optional=True)
        normalized_type = _text(data_type, "data_type", optional=True)
        source = _text(source_ref, "source_ref", optional=True)
        refs = _json_copy(list(source_refs or []))
        if source is not None and not refs:
            refs = [source]
        digest = _sha256(source_sha256, "source_sha256")
        normalized_locator = _json_copy(locator)
        metadata = _json_copy(dict(source_metadata or {}))
        deps = self._validate_dependencies(dependencies)
        if digest is not None:
            source_dependency_key = (
                f"source_sha256:{source}" if source is not None else "source_sha256"
            )
            if (
                source_dependency_key in deps
                and deps[source_dependency_key] != digest
            ):
                raise ContextValidationError(
                    "source_sha256 disagrees with its explicit dependency fingerprint"
                )
            deps[source_dependency_key] = digest
        actor_id, _ = self._actor()
        trust = _token(trust_level, "trust_level")
        confirmation = _token(confirmation_status, "confirmation_status")
        if generated_by is not None:
            generated_by = _text(generated_by, "generated_by")
        if stage is not None:
            stage = _text(stage, "stage")
        if dependency_summary is not None:
            dependency_summary = _text(dependency_summary, "dependency_summary")
        if kind == "OWNER_DECISION_RECORD":
            # Validate the exact canonical reference before opening a write
            # transaction; the post-write read repeats this check.
            self._verify_record_trust_contract({
                "source_kind": kind,
                "value": json.loads(value_json),
                "project_id": project,
                "project_run_id": run,
                "target_id": target,
                "field_path": path,
                "source_ref": source,
                "source_refs": refs,
                "source_sha256": digest,
                "trust_level": trust,
                "confirmation_status": confirmation,
                "created_by": actor_id,
                "dependencies": deps,
            })

        old_record = None
        if supersedes_record_id is not None:
            supersedes_record_id = _text(supersedes_record_id, "supersedes_record_id")
            old_record = self._load_record(supersedes_record_id)
            if (
                old_record["project_id"], old_record["project_run_id"], old_record["target_id"],
                old_record["field_path"],
            ) != (project, run, target, path):
                raise ContextValidationError(
                    "a revision must preserve the superseded record's exact scope and field_path"
                )
            if old_record["lifecycle_state"] == "SUPERSEDED":
                raise ContextValidationError("cannot revise a record that is already superseded")
            protected_values = {
                "source_kind": kind,
                "source_ref": source,
                "source_refs": refs,
                "source_sha256": digest,
                "locator": normalized_locator,
                "source_metadata": metadata,
                "trust_level": trust,
                "confirmation_status": confirmation,
                "dependencies": deps,
                "dependency_summary": dependency_summary,
                "created_by": actor_id,
                "generated_by": generated_by,
                "stage": stage,
            }
            protected_changed = [
                key for key, attempted in protected_values.items()
                if _canonical(old_record.get(key)) != _canonical(attempted)
            ]
            if protected_changed:
                raise ContextValidationError(
                    "a revision cannot change provenance or trust fields: "
                    + ", ".join(protected_changed)
                )
            version = int(old_record["version"]) + 1
        else:
            version = 1

        now = _now()
        payload = {
            "record_id": "scr-" + uuid.uuid4().hex,
            "schema_version": SCHEMA_VERSION,
            "project_id": project,
            "project_run_id": run,
            "target_id": target,
            "field_path": path,
            "value": _json_copy(json.loads(value_json)),
            "original_answer": answer,
            "unit": normalized_unit,
            "data_type": normalized_type,
            "source_kind": kind,
            "source_ref": source,
            "source_refs": refs,
            "source_sha256": digest,
            "locator": normalized_locator,
            "source_metadata": metadata,
            "trust_level": trust,
            "confirmation_status": confirmation,
            "generated_by": generated_by,
            "stage": stage,
            "created_at": now,
            "created_by": actor_id,
            "dependencies": deps,
            "dependency_summary": dependency_summary,
            "version": version,
            "supersedes_record_id": supersedes_record_id,
        }
        idempotency_payload = {
            key: payload[key]
            for key in (
                "project_id", "project_run_id", "target_id", "field_path", "value",
                "original_answer", "unit", "data_type", "source_kind", "source_ref",
                "source_refs", "source_sha256", "locator", "source_metadata",
                "trust_level", "confirmation_status", "generated_by", "stage",
                "created_by", "dependencies", "dependency_summary", "version",
                "supersedes_record_id",
            )
        }
        idempotency_key = _digest(idempotency_payload)
        payload["record_sha256"] = _digest(payload)
        value_sha = _digest(payload["value"])
        record_json = _canonical(payload)

        with self._transaction():
            existing = self._db.execute(
                "SELECT record_id FROM scientific_context_records WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                return self._load_record(existing[0])
            if supersedes_record_id is not None:
                current_old = self._load_record(supersedes_record_id)
                if current_old["lifecycle_state"] == "SUPERSEDED":
                    raise ContextValidationError(
                        "a concurrently superseded record cannot be revised again"
                    )
                if int(current_old["version"]) + 1 != version:
                    raise ContextValidationError(
                        "superseded record version changed during revision"
                    )
            self._db.execute(
                """
                INSERT INTO scientific_context_records
                (record_id, project_id, project_run_id, target_id, field_path,
                 source_kind, value_sha256, idempotency_key, supersedes_record_id,
                 created_at, record_sha256, record_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload["record_id"], project, run, target, path, kind, value_sha,
                    idempotency_key, supersedes_record_id, now,
                    payload["record_sha256"], record_json,
                ),
            )
            self._append_event(
                project_id=project, project_run_id=run, target_id=target,
                event_type="RECORD_CREATED", record_id=payload["record_id"],
                payload={"record_sha256": payload["record_sha256"], "source_kind": kind},
            )
            if old_record is not None:
                self._append_event(
                    project_id=project, project_run_id=run, target_id=target,
                    event_type="RECORD_SUPERSEDED", record_id=supersedes_record_id,
                    payload={
                        "superseded_by_record_id": payload["record_id"],
                        "new_record_sha256": payload["record_sha256"],
                    },
                )
        return self._load_record(payload["record_id"])

    def record_owner_decision_reference(
        self,
        *,
        project_id: str,
        project_run_id: str,
        target_id: str,
        decision_record_id: str,
    ) -> ContextRecord:
        """Persist only a digest-pinned reference to an active canonical Owner record."""
        if self._owner_decision_resolver is None:
            raise ContextValidationError(
                "ProjectLifecycle Owner DecisionRecord resolver is unavailable"
            )
        project, run, target = self._validate_scope(
            project_id, project_run_id, target_id
        )
        if run is None or target is None:
            raise ContextValidationError(
                "Owner DecisionRecord references require exact Project, Run, and target scope"
            )
        normalized_id = _text(decision_record_id, "decision_record_id")
        try:
            canonical = self._owner_decision_resolver.owner_scientific_decision_record(
                normalized_id
            )
        except Exception as exc:
            raise ContextValidationError(
                "canonical Owner DecisionRecord is missing or failed integrity verification"
            ) from exc
        if canonical.get("status") != "APPROVED":
            raise ContextValidationError(
                f"canonical Owner DecisionRecord is not active: {canonical.get('status')!r}"
            )
        digest = _sha256(
            canonical.get("record_sha256"),
            "Owner DecisionRecord SHA-256",
            optional=False,
        )
        if (
            canonical.get("decision_record_id") != normalized_id
            or canonical["record"].get("project_id") != project
            or canonical["record"].get("project_run_id") != run
            or canonical.get("target_id") != target
            or not isinstance(canonical.get("record"), Mapping)
            or canonical["record"].get("record_sha256") != digest
        ):
            raise ContextValidationError(
                "canonical Owner DecisionRecord does not match the requested exact scope or digest"
            )
        reference = {
            "decision_record_id": normalized_id,
            "record_sha256": digest,
        }
        return self._add_record(
            project_id=project,
            project_run_id=run,
            target_id=target,
            field_path=self._validate_field_path(canonical.get("field_path")),
            value=reference,
            source_kind="OWNER_DECISION_RECORD",
            source_ref=f"ProjectLifecycle.OwnerDecisionRecord:{normalized_id}",
            source_refs=[reference],
            source_sha256=digest,
            dependencies={"owner_decision_record_sha256": digest},
            trust_level="OWNER_DECISION_VERIFIED",
            confirmation_status="CONFIRMED",
        )

    def record_user_answer(
        self,
        *,
        project_id: str,
        project_run_id: str | None,
        target_id: str | None,
        field_path: str,
        original_answer: str,
        normalized_value: Any,
        unit: str | None = None,
        parent_manifest_sha256: str | None = None,
        parent_planning_input_sha256: str | None = None,
        source_refs: Sequence[Any] | None = None,
        dependencies: Mapping[str, Any] | None = None,
        question_id: str | None = None,
    ) -> ContextRecord:
        """Persist an ordinary answer without creating an Owner DecisionRecord."""
        deps = self._validate_dependencies(dependencies)
        manifest_sha = _sha256(parent_manifest_sha256, "parent_manifest_sha256")
        planning_sha = _sha256(
            parent_planning_input_sha256, "parent_planning_input_sha256"
        )
        if manifest_sha is not None:
            deps["parent_manifest_sha256"] = manifest_sha
        if planning_sha is not None:
            deps["parent_planning_input_sha256"] = planning_sha
        metadata: dict[str, Any] = {}
        if question_id is not None:
            metadata["question_id"] = _text(question_id, "question_id")
        return self.add_record(
            project_id=project_id,
            project_run_id=project_run_id,
            target_id=target_id,
            field_path=field_path,
            normalized_value=normalized_value,
            original_answer=original_answer,
            unit=unit,
            source_kind="USER_ANSWER",
            source_refs=source_refs,
            source_metadata=metadata,
            dependencies=deps,
        )

    def _load_record(self, record_id: str) -> ContextRecord:
        row = self._db.execute(
            """
            SELECT record_id, project_id, project_run_id, target_id, field_path,
                   source_kind, value_sha256, record_sha256, record_json
            FROM scientific_context_records WHERE record_id=?
            """,
            (record_id,),
        ).fetchone()
        if row is None:
            raise KeyError(record_id)
        try:
            payload = json.loads(row[8])
        except (TypeError, json.JSONDecodeError) as exc:
            raise CorruptContextRecordError(f"record {record_id} is not valid JSON") from exc
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise ContextSchemaError(
                f"record {record_id} has unsupported schema {payload.get('schema_version')!r}"
            )
        supplied_digest = payload.pop("record_sha256", None)
        actual_digest = _digest(payload)
        if supplied_digest != actual_digest or supplied_digest != row[7]:
            raise CorruptContextRecordError(f"record {record_id} failed SHA-256 verification")
        if (
            payload.get("record_id"), payload.get("project_id"),
            payload.get("project_run_id"), payload.get("target_id"),
            payload.get("field_path"), payload.get("source_kind"),
            _digest(payload.get("value")), supplied_digest,
        ) != (
            row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7],
        ):
            raise CorruptContextRecordError(
                f"record {record_id} indexed columns disagree with its canonical payload"
            )
        payload["record_sha256"] = supplied_digest
        self._verify_record_trust_contract(payload)
        payload["lifecycle_state"] = self._lifecycle_state(record_id)
        return payload

    def _lifecycle_state(self, record_id: str) -> str:
        rows = self._db.execute(
            """
            SELECT event_type, event_sha256, event_json
            FROM scientific_context_events
            WHERE record_id=? ORDER BY rowid
            """,
            (record_id,),
        ).fetchall()
        state = "ACTIVE"
        superseded = False
        for row in rows:
            try:
                event = json.loads(row[2])
            except (TypeError, json.JSONDecodeError) as exc:
                raise CorruptContextRecordError(
                    f"audit event for record {record_id} is not valid JSON"
                ) from exc
            supplied = event.pop("event_sha256", None)
            if (
                supplied != _digest(event)
                or supplied != row[1]
                or event.get("event_type") != row[0]
                or event.get("record_id") != record_id
            ):
                raise CorruptContextRecordError(
                    f"audit event for record {record_id} failed integrity verification"
                )
            event_type = row[0]
            if event_type == "RECORD_SUPERSEDED":
                superseded = True
            elif event_type == "RECORD_INVALIDATED":
                state = "STALE"
            elif event_type == "RECORD_REVALIDATED":
                state = "ACTIVE"
        return "SUPERSEDED" if superseded else state

    def _effective_dependencies(self, record: Mapping[str, Any]) -> dict[str, Any]:
        rows = self._db.execute(
            """
            SELECT event_json, event_sha256 FROM scientific_context_events
            WHERE record_id=? AND event_type='RECORD_REVALIDATED'
            ORDER BY rowid
            """,
            (record["record_id"],),
        ).fetchall()
        effective = dict(record["dependencies"])
        for row in rows:
            event = json.loads(row[0])
            supplied = event.pop("event_sha256", None)
            if supplied != _digest(event) or supplied != row[1]:
                raise CorruptContextRecordError(
                    f"context event {event.get('event_id')} failed SHA-256 verification"
                )
            if "dependencies" in event.get("payload", {}):
                effective = self._validate_dependencies(event["payload"]["dependencies"])
        return effective

    def get_records(
        self,
        *,
        project_id: str,
        project_run_id: str | None = None,
        target_id: str | None = None,
        source_kind: str | None = None,
        field_paths: Sequence[str] | None = None,
        include_superseded: bool = True,
    ) -> tuple[ContextRecord, ...]:
        project, run, target = self._validate_scope(project_id, project_run_id, target_id)
        clauses = [self._scope_sql()]
        params: list[Any] = [project, run, target]
        if source_kind is not None:
            clauses.append("source_kind=?")
            params.append(_token(source_kind, "source_kind"))
        if field_paths is not None:
            paths = [self._validate_field_path(path) for path in field_paths]
            if not paths:
                return ()
            placeholders = ",".join("?" for _ in paths)
            clauses.append(f"field_path IN ({placeholders})")
            params.extend(paths)
        rows = self._db.execute(
            "SELECT record_id FROM scientific_context_records WHERE "
            + " AND ".join(clauses) + " ORDER BY rowid",
            params,
        ).fetchall()
        records = tuple(self._load_record(row[0]) for row in rows)
        if include_superseded:
            return records
        return tuple(record for record in records if record["lifecycle_state"] != "SUPERSEDED")

    def get_events(
        self,
        *,
        project_id: str,
        project_run_id: str | None = None,
        target_id: str | None = None,
        record_id: str | None = None,
    ) -> tuple[dict[str, Any], ...]:
        project, run, target = self._validate_scope(project_id, project_run_id, target_id)
        clauses = [self._scope_sql()]
        params: list[Any] = [project, run, target]
        if record_id is not None:
            clauses.append("record_id=?")
            params.append(_text(record_id, "record_id"))
        rows = self._db.execute(
            """
            SELECT project_id, project_run_id, target_id, record_id,
                   event_type, event_json, event_sha256
            FROM scientific_context_events WHERE
            """ + " AND ".join(clauses) + " ORDER BY rowid",
            params,
        ).fetchall()
        events: list[dict[str, Any]] = []
        for row in rows:
            try:
                event = json.loads(row[5])
            except (TypeError, json.JSONDecodeError) as exc:
                raise CorruptContextRecordError("context audit event is not valid JSON") from exc
            supplied = event.pop("event_sha256", None)
            actual = _digest(event)
            indexed = (
                event.get("project_id"), event.get("project_run_id"),
                event.get("target_id"), event.get("record_id"), event.get("event_type"),
            )
            if (
                supplied != actual or supplied != row[6]
                or indexed != (row[0], row[1], row[2], row[3], row[4])
            ):
                raise CorruptContextRecordError(
                    f"context event {event.get('event_id')} failed integrity verification"
                )
            event["event_sha256"] = supplied
            events.append(event)
        return tuple(events)

    def resolve_field(
        self,
        *,
        project_id: str,
        project_run_id: str | None = None,
        target_id: str | None = None,
        field_path: str,
    ) -> dict[str, Any]:
        project, run, target = self._validate_scope(project_id, project_run_id, target_id)
        path = self._validate_field_path(field_path)
        records = self.get_records(
            project_id=project, project_run_id=run, target_id=target,
            field_paths=[path], include_superseded=False,
        )
        fresh = [record for record in records if record["lifecycle_state"] == "ACTIVE"]
        stale = [record for record in records if record["lifecycle_state"] == "STALE"]
        value_hashes = {_digest(record["value"]) for record in fresh}
        result: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "project_id": project,
            "project_run_id": run,
            "target_id": target,
            "field_path": path,
            "candidates": list(fresh),
            "stale_candidates": list(stale),
        }
        if not fresh and stale:
            result.update(status="STALE", reason="all applicable records depend on stale inputs")
        elif not fresh:
            result.update(status="MISSING", reason="no applicable context record exists")
        elif len(value_hashes) > 1:
            result.update(status="CONFLICT", reason="applicable records contain distinct values")
        else:
            result.update(status="FOUND", value=fresh[0]["value"])
        return result

    def get_context(
        self,
        *,
        project_id: str,
        project_run_id: str | None = None,
        target_id: str | None = None,
        field_paths: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        project, run, target = self._validate_scope(project_id, project_run_id, target_id)
        records = self.get_records(
            project_id=project, project_run_id=run, target_id=target,
            field_paths=field_paths, include_superseded=False,
        )
        paths = (
            [self._validate_field_path(path) for path in field_paths]
            if field_paths is not None
            else list(dict.fromkeys(record["field_path"] for record in records))
        )
        fields = {
            path: self.resolve_field(
                project_id=project, project_run_id=run, target_id=target, field_path=path
            )
            for path in paths
        }
        snapshot: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "snapshot_version": 1,
            "scope": {
                "project_id": project,
                "project_run_id": run,
                "target_id": target,
            },
            "fields": fields,
            "records": list(records),
            "created_at": _now(),
        }
        snapshot["snapshot_sha256"] = _digest(snapshot)
        return snapshot

    def revise_record(self, record_id: str, **changes: Any) -> ContextRecord:
        allowed = {
            "value", "normalized_value", "original_answer", "unit", "data_type",
        }
        unknown = set(changes) - allowed
        if unknown:
            raise ContextValidationError(
                "unsupported revision fields: " + ", ".join(sorted(unknown))
            )
        old = self._load_record(_text(record_id, "record_id"))
        if old["lifecycle_state"] == "SUPERSEDED":
            raise ContextValidationError("cannot revise a record that is already superseded")
        if old["source_kind"] == "OWNER_DECISION_RECORD":
            raise ContextValidationError(
                "canonical Owner DecisionRecord references are immutable; create a new verified reference"
            )
        if old["lifecycle_state"] == "STALE":
            raise ContextValidationError(
                "revalidate the record through the dependency verifier before revising its content"
            )
        if "value" in changes and "normalized_value" in changes:
            raise ContextValidationError("supply value or normalized_value, not both")
        payload = {
            key: old[key]
            for key in (
                "project_id", "project_run_id", "target_id", "field_path",
                "original_answer", "unit", "data_type", "source_kind", "source_ref",
                "source_refs", "source_sha256", "locator", "source_metadata",
                "generated_by", "stage", "dependencies", "dependency_summary",
            )
        }
        payload["value"] = old["value"]
        payload.update(changes)
        if "normalized_value" in changes:
            payload.pop("value", None)
        payload["supersedes_record_id"] = record_id
        return self.add_record(**payload)

    def record_event(
        self,
        event_type: str,
        *,
        project_id: str,
        project_run_id: str | None = None,
        target_id: str | None = None,
        record_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        project, run, target = self._validate_scope(project_id, project_run_id, target_id)
        if _token(event_type, "event_type") in {
            "RECORD_CREATED", "RECORD_SUPERSEDED",
            "RECORD_INVALIDATED", "RECORD_REVALIDATED",
        }:
            raise ContextValidationError(
                "record lifecycle events are reserved for validated store methods"
            )
        if record_id is not None:
            record = self._load_record(_text(record_id, "record_id"))
            if (
                record["project_id"], record["project_run_id"], record["target_id"]
            ) != (project, run, target):
                raise ContextValidationError("event scope does not match referenced record scope")
        with self._transaction():
            return self._append_event(
                project_id=project, project_run_id=run, target_id=target,
                event_type=event_type, record_id=record_id, payload=payload,
            )

    def invalidate_dependents(
        self,
        dependency_key: str,
        current_value: Any,
        *,
        project_id: str,
        project_run_id: str | None = None,
        target_id: str | None = None,
    ) -> tuple[str, ...]:
        key = _text(dependency_key, "dependency_key")
        project, run, target = self._validate_scope(project_id, project_run_id, target_id)
        invalidated: list[str] = []
        with self._transaction():
            rows = self._db.execute(
                "SELECT record_id FROM scientific_context_records WHERE " + self._scope_sql()
                + " ORDER BY rowid",
                (project, run, target),
            ).fetchall()
            for row in rows:
                record = self._load_record(row[0])
                dependencies = self._effective_dependencies(record)
                if key not in dependencies or _canonical(dependencies[key]) == _canonical(current_value):
                    continue
                if record["lifecycle_state"] == "STALE":
                    prior = self._db.execute(
                        """
                        SELECT event_json FROM scientific_context_events
                        WHERE record_id=? AND event_type='RECORD_INVALIDATED'
                        ORDER BY rowid DESC LIMIT 1
                        """,
                        (record["record_id"],),
                    ).fetchone()
                    if prior is not None:
                        prior_event = json.loads(prior[0])
                        prior_payload = prior_event.get("payload", {})
                        if (
                            prior_payload.get("dependency_key") == key
                            and _canonical(prior_payload.get("current_value"))
                            == _canonical(current_value)
                        ):
                            continue
                self._append_event(
                    project_id=project, project_run_id=run, target_id=target,
                    event_type="RECORD_INVALIDATED", record_id=record["record_id"],
                    payload={
                        "dependency_key": key,
                        "previous_value": dependencies[key],
                        "current_value": _json_copy(current_value),
                    },
                )
                invalidated.append(record["record_id"])
        return tuple(invalidated)

    def revalidate(self, record_id: str, current_dependencies: Mapping[str, Any]) -> ContextRecord:
        normalized_id = _text(record_id, "record_id")
        current = self._validate_dependencies(current_dependencies)
        with self._transaction():
            record = self._load_record(normalized_id)
            expected = self._effective_dependencies(record)
            if set(current) != set(expected):
                raise StaleDependencyError(
                    "revalidation must supply the complete dependency key set"
                )
            if record["lifecycle_state"] == "SUPERSEDED":
                raise ContextValidationError("cannot revalidate a superseded record")
            if record["lifecycle_state"] == "STALE":
                self._append_event(
                    project_id=record["project_id"],
                    project_run_id=record["project_run_id"],
                    target_id=record["target_id"],
                    event_type="RECORD_REVALIDATED",
                    record_id=record["record_id"],
                    payload={
                        "previous_dependencies": expected,
                        "dependencies": current,
                        "validated_dependency_keys": sorted(current),
                    },
                )
            elif any(
                _canonical(current[key]) != _canonical(expected[key]) for key in expected
            ):
                raise StaleDependencyError(
                    "active record dependencies differ; invalidate before revalidation"
                )
            result_id = record["record_id"]
        return self._load_record(result_id)
