# Scientific Context Store

## Purpose and ownership

Scientific Context Store is the shared, provenance-aware value/reference layer for Pipeline modules. It is constructed from an existing WorkflowStore instance and uses that instance's exact sqlite3 connection:

    context = ScientificContextStore(workflow_store)

It does not accept a file path, open a connection, create a database, create a facts JSON file, or own source-file bytes. Manifest/document/structure/input/output bytes and Data_analysis artifacts remain in their current custody systems. Context rows contain values, provenance, locators, digests, dependency fingerprints, and references only.

The first schema version adds three tables to the existing WorkflowStore SQLite file: scientific_context_meta, scientific_context_records, and scientific_context_events. Migrations are idempotent and transactional. A partial, damaged, or unsupported context schema fails closed; it is never reset or silently repaired. The existing WorkflowStore connection retains its WAL, foreign-key, busy-timeout, and transaction settings.

## Record contract

Each record contains a stable ID, schema version, exact Project/Run/target scope, generic field path, canonical JSON value, optional unit/type, source kind and references, source digest, locator/metadata, trust and confirmation states, generator/stage, actor context, timestamp, dependency fingerprints, revision lineage, and record SHA-256.

Generic source kinds include MANIFEST_EVIDENCE, PROJECT_PROFILE, DOCUMENT_EXTRACTION, ARTIFACT_REFERENCE, USER_ANSWER, RUNTIME_OBSERVATION, DERIVED_VALUE, and OWNER_DECISION_RECORD. New source-kind identifiers can be added without schema changes. OWNER_DECISION_RECORD is a reference to an existing canonical authority record; this store never creates an approval.

Canonical JSON uses UTF-8, sorted keys, compact separators, and rejects NaN/Infinity. The record digest is SHA-256 over the canonical record payload excluding the record_sha256 member itself. Reads independently recompute and compare the digest and indexed scope/value columns; mismatch raises CorruptContextRecordError.

## Scope and resolution

Every query requires project_id and matches project_run_id and target_id exactly. NULL represents a record at that exact broader scope and is not a wildcard. A target_id requires an explicit project_run_id. No implicit inheritance across projects, runs, or targets is performed.

resolve_field returns FOUND, MISSING, CONFLICT, or STALE. Different active values produce CONFLICT and preserve every candidate and its provenance; identical values from multiple sources resolve FOUND while retaining all candidates. No timestamp/source-priority/last-write heuristic chooses between distinct values. Stale and superseded records remain readable as history but are not treated as current active values.

get_context returns a versioned machine-readable snapshot with scope, per-field resolutions, records, creation time, and a snapshot digest.

## Immutability, dependencies, and events

Records are append-only. revise_record writes a new record with a supersedes_record_id link and an audit event; it does not overwrite the old value. Duplicate writes with the same exact scope, content, provenance, and dependencies return the existing record. Scope is included in the idempotency key, so identical content in another run/target remains a separate record.

Dependencies are explicit key/value fingerprints. A supplied source SHA-256 is also bound automatically under source_sha256:<source_ref> (or source_sha256 when no singular source_ref is available). invalidate_dependents requires an explicit exact scope and appends RECORD_INVALIDATED events only for records whose effective dependency value differs from the supplied current value. After the caller has independently rechecked the record, revalidate requires the complete dependency key set and appends RECORD_REVALIDATED with the newly verified fingerprints. The original record payload is never mutated; the new binding is auditable event data. Event payloads have their own canonical digest and are independently checked by get_events.

Record creation and its event are enclosed in one transaction on the injected connection. A top-level write acquires BEGIN IMMEDIATE before reading idempotency/dependency state; nested writes use savepoints on a caller-owned transaction, so an outer rollback removes both record and event. Separate WorkflowStore connections coordinate through SQLite's writer lock and busy timeout.

## USER_ANSWER adapter for Issue #257

    context_store.get_records(
        project_id=project_id,
        project_run_id=project_run_id,
        target_id=target_id,
        source_kind="USER_ANSWER",
        field_paths=[field_path],
    )

    context_store.record_user_answer(
        project_id=project_id,
        project_run_id=project_run_id,
        target_id=target_id,
        field_path=field_path,
        original_answer=answer_text,
        normalized_value=normalized_value,
        unit=unit,
        parent_manifest_sha256=manifest_sha256,
        parent_planning_input_sha256=planning_input_sha256,
        source_refs=source_refs,
        dependencies=dependencies,
        question_id=question_id,
    )

The answer adapter stores source_kind USER_ANSWER, preserves the original and normalized answer, records optional question metadata and parent digests as dependencies, and returns a ContextRecord mapping including record_id and record_sha256. It does not accept actor identity, trust level, confirmation, or Owner approval from the caller. A trusted host may inject actor_context when constructing the service. Without that host context, the answer remains UNVERIFIED and UNCONFIRMED. #257 owns question/session state and stores only the returned record ID/digest, not a second copy of the answer value.

## Adjacent system boundaries

- #257 owns gap detection, question wording, answer orchestration, and replanning.
- #260 owns USER_SUPPLIED package bytes, package validation, and execution authorization. Context records may point to canonical ObjectRef/validation/authorization records but do not duplicate their custody or grant authority.
- Planner, Builder, input backends, Calculation/Workflow, and Data_analysis consume this common service rather than implementing their own context tables.
- No LLM is used for storage, resolution, conflict handling, canonicalization, or invalidation.
