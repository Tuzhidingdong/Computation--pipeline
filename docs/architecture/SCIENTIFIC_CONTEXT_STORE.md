# Scientific Context Store

## Purpose and ownership

Scientific Context Store is the shared, provenance-aware value/reference layer for Pipeline modules. It is constructed from an existing WorkflowStore instance and uses that instance's exact sqlite3 connection:

    context = ScientificContextStore(workflow_store)

It does not accept a file path, open a connection, create a database, create a facts JSON file, or own source-file bytes. Manifest/document/structure/input/output bytes and Data_analysis artifacts remain in their current custody systems. Context rows contain values, provenance, locators, digests, dependency fingerprints, and references only.

The first schema version adds three tables to the existing WorkflowStore SQLite file: scientific_context_meta, scientific_context_records, and scientific_context_events. Migrations are idempotent and transactional. A partial, damaged, or unsupported context schema fails closed; it is never reset or silently repaired. The existing WorkflowStore connection retains its WAL, foreign-key, busy-timeout, and transaction settings.

## Record contract

Each record contains a stable ID, schema version, exact Project/Run/target scope, generic field path, canonical JSON value, optional unit/type, source kind and references, source digest, locator/metadata, trust and confirmation states, generator/stage, actor context, timestamp, dependency fingerprints, revision lineage, and record SHA-256.

Generic source kinds include MANIFEST_EVIDENCE, PROJECT_PROFILE, DOCUMENT_EXTRACTION, ARTIFACT_REFERENCE, USER_ANSWER, RUNTIME_OBSERVATION, and DERIVED_VALUE. The source-kind token and supplied references are descriptive claims, not proof of origin. Ordinary add_record() writes always use trust_level=UNVERIFIED, confirmation_status=UNCONFIRMED, and created_by=null; passing trust or confirmation arguments is not part of the public API. OWNER_DECISION_RECORD is excluded from generic add_record(): it can only be registered by record_owner_decision_reference() after the existing ProjectLifecycle resolver reads back an active canonical Owner DecisionRecord from the exact same WorkflowStore connection. The Context Store persists only the decision_record_id and record_sha256 reference, not a copied approval, Owner identity, or decision value.

Canonical JSON uses UTF-8, sorted keys, compact separators, and rejects NaN/Infinity. The record digest is SHA-256 over the canonical record payload excluding the record_sha256 member itself. Reads independently recompute and compare the digest and indexed scope/value columns; mismatch raises CorruptContextRecordError.

## Scope and resolution

Every query requires project_id and matches project_run_id and target_id exactly. NULL represents a record at that exact broader scope and is not a wildcard. A target_id requires an explicit project_run_id. No implicit inheritance across projects, runs, or targets is performed.

resolve_field returns FOUND, MISSING, CONFLICT, or STALE. Different active values produce CONFLICT and preserve every candidate and its provenance; identical values from multiple sources resolve FOUND while retaining all candidates. No timestamp/source-priority/last-write heuristic chooses between distinct values. Stale and superseded records remain readable as history but are not treated as current active values.

get_context returns a versioned machine-readable snapshot with scope, per-field resolutions, records, creation time, and a snapshot digest.

## Immutability, dependencies, and events

Records are append-only. revise_record writes a new record with a supersedes_record_id link and an audit event; it does not overwrite the old value. A normal revision may change only the record content (value/normalized value, original answer, unit, and data type). Source kind, source refs, source SHA, locator, source metadata, dependencies, actor attribution, trust, and confirmation are inherited unchanged and cannot be supplied as revision changes. A source change requires a separate record created through that source type's validation path. Duplicate writes with the same exact scope, content, provenance, and dependencies return the existing record. Scope is included in the idempotency key, so identical content in another run/target remains a separate record.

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

The answer adapter stores source_kind USER_ANSWER, preserves the original and normalized answer, records optional question metadata and parent digests as dependencies, and returns a ContextRecord mapping including record_id and record_sha256. Its existing #257 call signature remains compatible. There is no authenticated host-principal integration in this package: constructor actor_context injection is deliberately unsupported, and record_user_answer() always writes created_by=null, UNVERIFIED, and UNCONFIRMED. A chat username, ordinary Mapping, or caller-supplied string is not authentication. #257 owns question/session state and stores only the returned record ID/digest, not a second copy of the answer value.

## OWNER_DECISION_RECORD resolver boundary

The constructor may receive owner_decision_resolver only as the existing ProjectLifecycle instance bound to the exact same WorkflowStore SQLite connection. A Mapping, function, username, or resolver-shaped arbitrary object is rejected. record_owner_decision_reference() looks up the canonical DecisionRecord by ID through ProjectLifecycle.owner_scientific_decision_record(), which performs canonical digest/read-back checks and reports expiry/revocation. The store additionally requires status APPROVED, exact Project/Run/target and decision-key scope, and an identical record ID/digest. Missing resolver, missing record, integrity failure, expiry, revocation, or scope/digest mismatch fails closed. Reads repeat the canonical check, so a reference is no longer readable after its Owner decision expires or is revoked. No Owner identity or authorization is created or inferred in this package.

No generic source-verification or authenticated-principal provider is currently integrated. Until a future host-owned capability is wired to a real verifier, ordinary source records stay UNVERIFIED/UNCONFIRMED; source_kind strings do not confer trust.

## Adjacent system boundaries

- #257 owns gap detection, question wording, answer orchestration, and replanning.
- #260 owns USER_SUPPLIED package bytes, package validation, and execution authorization. Context records may point to canonical ObjectRef/validation/authorization records but do not duplicate their custody or grant authority.
- Planner, Builder, input backends, Calculation/Workflow, and Data_analysis consume this common service rather than implementing their own context tables.
- No LLM is used for storage, resolution, conflict handling, canonicalization, or invalidation.
