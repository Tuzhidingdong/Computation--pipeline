# Project Profile Resolution Contract

## Purpose and ownership

pipeline_contracts.project_profile_resolution.resolve_project_profile_for_run is a read-only resolver for one exact Project and Project Run. It does not create a profile registry, database, schema catalog, Context Store, approval record, or Run-owned copy. The existing ProjectAdapter/project registry remains the authority for project-specific profile schema and ownership. The existing Scientific Context Store remains the only shared context record store.

## Public API

python
resolve_project_profile_for_run(
    *,
    project_id,
    project_run_id,
    project_root,
    run_root,
    explicit_profile_path=None,
    supplied_profile=None,
    context_store=None,
    required_fields=(),
    project_profile_adapter=None,
) -> Mapping


required_fields is the exact set of dotted paths required by the next blocked capability. There is no universal list of scientific, method, resource, or workflow defaults. A partial Profile can therefore resolve as FOUND while returning only the fields missing for the current capability.

The adapter is injected and read-only. A call with no profile sources may omit it and will return MISSING, but any candidate profile is accepted only when the adapter can validate its schema. Its public bridge methods are:

- resolve_project_profile(project_id=..., project_root=...): return None or a mapping containing profile, stable source_ref, and required canonical_sha256, with optional locator, created_at, and source_sha256.
- validate_project_profile(profile, project_id=...): required for any candidate Profile; validate against the existing ProjectAdapter/project-registry schema. The generic layer independently requires a non-empty schema_version and an exact project_id match. Without this validator, a candidate is INVALID rather than being treated as schema-valid.
- verify_context_record(record, project_id=...): independently verify the record's authority and the referenced source identity/digest to represent Project Profile policy. The resolver does not trust a Context Record's self-asserted trust_level or confirmation_status as proof of authority.
- verify_project_run_profile_binding(project_id=..., project_run_id=..., manifest_sha256=..., source_lineage_sha256=..., profile_sha256=...): confirm those exact digests against the existing ProjectLifecycle/ProjectAdapter record for the Run. A source_lineage.json file is not treated as self-authenticating.

## Source order and conflict policy

1. Explicitly supplied mapping or file. The profile must carry its own matching project_id and a non-empty schema_version, and must pass the existing ProjectAdapter schema validator.
2. Existing ProjectAdapter/project-owned profile, plus a Run-owned copy or Manifest profile_overlay only when its file bytes, identity, schema version, source lineage, exact Manifest digest and canonical content can be verified against the existing ProjectLifecycle/ProjectAdapter record. A Run copy without that canonical binding is stale, not an active policy source. Relative overlay locators are confined to the supplied Project/Run roots.
3. A Scientific Context Store record queried at the exact project scope (project_run_id=None, target_id=None, source_kind="PROJECT_PROFILE", field_path="project_profile"). It must be active, digest-valid, source-bound, confirmed/authorized, and pass project_profile_adapter.verify_context_record. USER_ANSWER is never queried or promoted to Project Profile.

Precedence selects among equivalent representations of the same canonical profile. It never chooses between distinct active profile values: different canonical digests yield CONFLICT and all source identities are retained. Invalid and stale sources at the selected or a higher-precedence tier fail closed; a stale run-bound copy cannot be bypassed by another source at the same tier. A valid explicit source may supersede a lower-tier stale source.

## Result shape

The returned mapping always includes:

- status: FOUND, MISSING, CONFLICT, INVALID, or STALE;
- project_id, project_run_id;
- profile (only for FOUND) and profile_ref (only for the selected source);
- missing_required_fields for the caller's capability-scoped field list;
- candidate_sources, preserving all discovered source identities;
- diagnostics and machine-readable blockers;
- clarification_request for MISSING or a FOUND partial profile.

profile_ref binds the exact Project/Run, source kind/reference, locator, Profile schema version, canonical Profile digest, underlying file/record digest, and source timestamp. The locator is runtime metadata; it is not an instruction to downstream callers to reconstruct file paths.

## Clarification and authority boundary

A clarification request is explicitly scoped to PROJECT_PROFILE and lists only the minimum field_paths required by the next capability. It is returned as data for the existing clarification service; this resolver does not ask questions or persist answers. An ordinary user response remains a separately sourced USER_ANSWER. It does not update this authoritative Profile. Any authoritative Profile change must pass through the existing authorized ProjectAdapter/profile-change mechanism.

## Immutability and execution boundary

The resolver performs no writes. If downstream code needs a Run-owned copy, that caller must create it immutably and record the canonical source reference, schema version, canonical digest, file digest, Project/Run identity, and timestamp. This module launches no Builder, calculation, approval, Freeze, or HPC work.
