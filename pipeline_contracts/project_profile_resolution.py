"""Read-only, provenance-verifiable Project Profile resolution for Project Runs.

The resolver deliberately owns no registry, schema catalog, database, or profile
mutation path. Project-specific schema and authority checks are delegated to an
injected ProjectAdapter-compatible object; the generic layer enforces the stable
profile identity envelope and source/run provenance.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol
import hashlib
import json
import re


RESOLUTION_STATUSES = ("FOUND", "MISSING", "CONFLICT", "INVALID", "STALE")
PROFILE_CONTEXT_FIELD = "project_profile"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class ProjectProfileAdapter(Protocol):
    """Read-only bridge to the existing ProjectAdapter/project registry.

    Any supplied profile must pass validate_project_profile. The registry
    resolver returns None or a profile mapping with source_ref and canonical
    digest. Context-record validation independently verifies authority and
    the referenced source identity/digest; Context Store metadata alone is
    never an authorization proof.
    """

    def resolve_project_profile(
        self, *, project_id: str, project_root: str | Path,
    ) -> Mapping[str, Any] | None: ...

    def validate_project_profile(
        self, profile: Mapping[str, Any], *, project_id: str,
    ) -> Any: ...

    def verify_context_record(
        self, record: Mapping[str, Any], *, project_id: str,
    ) -> bool: ...

    def verify_project_run_profile_binding(
        self, *, project_id: str, project_run_id: str, manifest_sha256: str,
        source_lineage_sha256: str | None, profile_sha256: str,
    ) -> bool: ...


def canonical_profile_sha256(profile: Mapping[str, Any]) -> str:
    """Return the canonical JSON SHA-256 used to bind profile content."""
    encoded = _canonical_json(dict(profile)).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def resolve_project_profile_for_run(
    *,
    project_id: str,
    project_run_id: str,
    project_root: str | Path,
    run_root: str | Path,
    explicit_profile_path: str | Path | None = None,
    supplied_profile: Mapping[str, Any] | None = None,
    context_store: Any = None,
    required_fields: Sequence[str] = (),
    project_profile_adapter: ProjectProfileAdapter | Any | None = None,
) -> Mapping[str, Any]:
    """Resolve the active Project Profile without guessing or writing files.

    Source order is explicit caller input, ProjectAdapter/project-owned sources
    (including a verified run copy/Manifest overlay), then an authorized
    project-scope Scientific Context Store record. Distinct active profile
    digests are reported as CONFLICT rather than resolved by source priority.

    required_fields is intentionally capability-scoped. It contains dotted
    paths needed by the *next* blocked capability, not universal profile fields.
    """
    project = _required_text(project_id, "project_id")
    run_id = _required_text(project_run_id, "project_run_id")
    project_root_path = Path(project_root).expanduser()
    run_root_path = Path(run_root).expanduser()
    required = _normalize_required_fields(required_fields)
    diagnostics: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    valid: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    stale: list[dict[str, Any]] = []
    tier = 0

    def add_candidate(candidate: dict[str, Any], candidate_tier: int) -> None:
        candidate["_tier"] = candidate_tier
        status = candidate.get("_status", "FOUND")
        if status == "FOUND":
            valid.append(candidate)
        elif status == "STALE":
            stale.append(candidate)
        else:
            invalid.append(candidate)

    # Tier 1: explicitly supplied Project Profile. Two explicit forms are peers;
    # different content is a conflict, not an arbitrary path/mapping preference.
    tier = 1
    if supplied_profile is not None:
        candidate = _mapping_candidate(
            supplied_profile,
            project_id=project,
            project_run_id=run_id,
            source_kind="EXPLICIT_SUPPLIED_PROFILE",
            source_ref="caller:supplied_profile",
            locator={"kind": "CALL_ARGUMENT", "name": "supplied_profile"},
            source_timestamp=_now(),
            adapter=project_profile_adapter,
        )
        add_candidate(candidate, tier)
    if explicit_profile_path is not None:
        candidate = _file_candidate(
            explicit_profile_path,
            project_id=project,
            project_run_id=run_id,
            source_kind="EXPLICIT_PROFILE_FILE",
            source_ref=str(explicit_profile_path),
            locator={"kind": "EXPLICIT_FILE", "path": str(explicit_profile_path)},
            adapter=project_profile_adapter,
        )
        add_candidate(candidate, tier)

    # Tier 2: existing ProjectAdapter/project registry and exact Project-owned
    # files. No directory scan or inferred project selection is performed.
    tier = 2
    if project_profile_adapter is not None:
        resolve_method = getattr(project_profile_adapter, "resolve_project_profile", None)
        if callable(resolve_method):
            try:
                adapter_value = resolve_method(
                    project_id=project, project_root=project_root_path,
                )
                if adapter_value is not None:
                    if not isinstance(adapter_value, Mapping):
                        raise TypeError("ProjectAdapter resolver must return a Mapping or None")
                    adapter_profile = adapter_value.get("profile")
                    if not isinstance(adapter_profile, Mapping):
                        raise ValueError("ProjectAdapter result is missing a profile Mapping")
                    registry_digest = adapter_value.get("canonical_sha256")
                    if not _is_sha256(registry_digest):
                        raise ValueError("ProjectAdapter result must provide a verifiable canonical_sha256")
                    candidate = _mapping_candidate(
                        adapter_profile,
                        project_id=project,
                        project_run_id=run_id,
                        source_kind="PROJECT_ADAPTER_PROFILE",
                        source_ref=_required_text(adapter_value.get("source_ref"), "ProjectAdapter.source_ref"),
                        locator=adapter_value.get("locator") or {"kind": "PROJECT_ADAPTER"},
                        source_timestamp=adapter_value.get("created_at") or _now(),
                        adapter=project_profile_adapter,
                        expected_canonical_sha256=registry_digest,
                    )
                    supplied_file_sha = adapter_value.get("source_sha256")
                    if supplied_file_sha is not None:
                        if not _is_sha256(supplied_file_sha):
                            candidate = _as_invalid(candidate, "PROJECT_ADAPTER_SOURCE_DIGEST_INVALID")
                        else:
                            candidate["source_sha256"] = supplied_file_sha.lower()
                    add_candidate(candidate, tier)
            except Exception as exc:  # Adapter failures are typed blockers, not intake crashes.
                invalid.append(_error_candidate(
                    "PROJECT_ADAPTER_RESOLUTION_FAILED", "PROJECT_ADAPTER_PROFILE",
                    str(exc), tier,
                ))
        elif project_profile_adapter is not None:
            diagnostics.append({
                "code": "PROJECT_ADAPTER_PROFILE_RESOLVER_UNAVAILABLE",
                "severity": "info",
                "message": "The injected ProjectAdapter has no resolve_project_profile method.",
            })

    project_root_resolved = _resolved_directory(project_root_path)
    if project_root_resolved is not None:
        canonical_path = project_root_resolved / "project_profile.json"
        if canonical_path.exists() or canonical_path.is_symlink():
            add_candidate(_file_candidate(
                canonical_path,
                project_id=project,
                project_run_id=run_id,
                source_kind="PROJECT_REGISTRY_PROFILE_FILE",
                source_ref=f"project-root:project_profile.json",
                locator={"kind": "PROJECT_ROOT_FILE", "path": "project_profile.json"},
                adapter=project_profile_adapter,
                required_root=project_root_resolved,
            ), tier)

    run_manifest: dict[str, Any] | None = None
    run_manifest_sha: str | None = None
    run_lineage: dict[str, Any] | None = None
    run_lineage_sha: str | None = None
    run_root_resolved = _resolved_directory(run_root_path)
    if run_root_resolved is not None:
        manifest_path = run_root_resolved / "manifest.json"
        if manifest_path.exists() or manifest_path.is_symlink():
            try:
                run_manifest, run_manifest_sha = _read_json_mapping(manifest_path)
                manifest_project = run_manifest.get("project")
                if not isinstance(manifest_project, Mapping) or manifest_project.get("project_id") != project:
                    raise ValueError("Run Manifest project identity does not match the requested Project")
            except Exception as exc:
                invalid.append(_error_candidate(
                    "RUN_MANIFEST_INVALID", "RUN_MANIFEST", str(exc), tier,
                ))
                run_manifest = None
                run_manifest_sha = None

        lineage_path = run_root_resolved / "source_lineage.json"
        if lineage_path.exists() or lineage_path.is_symlink():
            try:
                run_lineage, run_lineage_sha = _read_json_mapping(lineage_path)
                if (run_lineage.get("project_id") != project
                        or run_lineage.get("project_run_id") != run_id):
                    raise ValueError("source_lineage identity does not match the requested Project/Run")
            except Exception as exc:
                invalid.append(_error_candidate(
                    "RUN_SOURCE_LINEAGE_INVALID", "RUN_SOURCE_LINEAGE", str(exc), tier,
                ))
                run_lineage = None

        profile_lineage = _profile_lineage(run_lineage)
        overlay = run_manifest.get("profile_overlay") if isinstance(run_manifest, Mapping) else None
        overlay = overlay if isinstance(overlay, Mapping) else None

        # A run-owned copy is admissible only when its bytes are tied to the
        # canonical Project Profile by source_lineage or a verified overlay.
        for relpath in (
            "source/project_profile.json",
            "source/structure_inventory_project_profile.json",
        ):
            run_profile_path = run_root_resolved / relpath
            if not (run_profile_path.exists() or run_profile_path.is_symlink()):
                continue
            file_candidate = _file_candidate(
                run_profile_path,
                project_id=project,
                project_run_id=run_id,
                source_kind="RUN_OWNED_PROFILE_COPY",
                source_ref=(profile_lineage or {}).get("profile_source") or "run-owned:project_profile.json",
                locator={"kind": "RUN_RELATIVE_FILE", "path": relpath},
                adapter=project_profile_adapter,
                required_root=run_root_resolved,
            )
            expected_sha = (profile_lineage or {}).get("sha256")
            if expected_sha:
                if not _is_sha256(expected_sha) or file_candidate.get("source_sha256") != expected_sha.lower():
                    file_candidate = _as_stale(file_candidate, "RUN_PROFILE_COPY_DIGEST_MISMATCH")
            elif overlay is not None:
                source_candidate = _verified_overlay_candidate(
                    overlay,
                    project_id=project,
                    project_run_id=run_id,
                    project_root=project_root_resolved,
                    run_root=run_root_resolved,
                    source_lineage=profile_lineage,
                    source_lineage_sha256=run_lineage_sha,
                    adapter=project_profile_adapter,
                    manifest_sha256=run_manifest_sha,
                )
                if source_candidate.get("_status") != "FOUND" or source_candidate.get("canonical_sha256") != file_candidate.get("canonical_sha256"):
                    file_candidate = _as_stale(file_candidate, "RUN_PROFILE_COPY_HAS_NO_MATCHING_CANONICAL_SOURCE")
            else:
                file_candidate = _as_stale(file_candidate, "RUN_PROFILE_COPY_HAS_NO_VERIFIABLE_SOURCE_LINEAGE")
            if file_candidate.get("_status") == "FOUND" and not _verify_project_run_binding(
                project_profile_adapter, project, run_id, run_manifest_sha,
                run_lineage_sha, file_candidate.get("source_sha256"),
            ):
                file_candidate = _as_stale(file_candidate, "RUN_PROFILE_COPY_BINDING_NOT_VERIFIED")
            add_candidate(file_candidate, tier)

        if overlay is not None:
            overlay_candidate = _verified_overlay_candidate(
                overlay,
                project_id=project,
                project_run_id=run_id,
                project_root=project_root_resolved,
                run_root=run_root_resolved,
                source_lineage=profile_lineage,
                source_lineage_sha256=run_lineage_sha,
                adapter=project_profile_adapter,
                manifest_sha256=run_manifest_sha,
            )
            add_candidate(overlay_candidate, tier)

    # Tier 3: only one exact Project-scope PROJECT_PROFILE Context Record. Context
    # Store integrity proves record bytes, not the record author's authority.
    tier = 3
    if context_store is not None:
        try:
            get_records = getattr(context_store, "get_records", None)
            if not callable(get_records):
                raise TypeError("context_store does not expose get_records")
            records = get_records(
                project_id=project,
                project_run_id=None,
                target_id=None,
                source_kind="PROJECT_PROFILE",
                field_paths=[PROFILE_CONTEXT_FIELD],
                include_superseded=True,
            )
            for record in records:
                if isinstance(record, Mapping) and record.get("lifecycle_state") == "SUPERSEDED":
                    diagnostics.append({
                        "code": "PROJECT_PROFILE_CONTEXT_RECORD_SUPERSEDED",
                        "severity": "info",
                        "record_id": record.get("record_id"),
                    })
                    continue
                candidate = _context_record_candidate(
                    record,
                    project_id=project,
                    project_run_id=run_id,
                    adapter=project_profile_adapter,
                )
                add_candidate(candidate, tier)
        except Exception as exc:
            invalid.append(_error_candidate(
                "PROJECT_PROFILE_CONTEXT_STORE_READ_FAILED", "SCIENTIFIC_CONTEXT_STORE",
                str(exc), tier,
            ))

    # An invalid higher-priority source fails closed; lower-priority sources do
    # not silently replace an explicitly selected but malformed profile.
    candidates = valid + invalid + stale
    best_tier = min((item["_tier"] for item in valid), default=None)
    relevant_invalid = [item for item in invalid if best_tier is None or item["_tier"] <= best_tier]
    relevant_stale = [item for item in stale if best_tier is None or item["_tier"] <= best_tier]

    distinct: dict[str, list[dict[str, Any]]] = {}
    for candidate in valid:
        distinct.setdefault(candidate["canonical_sha256"], []).append(candidate)

    if len(distinct) > 1:
        status = "CONFLICT"
        profile = None
        profile_ref = None
        conflicts = [
            _public_candidate(item)
            for group in distinct.values() for item in group
        ]
        blockers.append({
            "code": "PROJECT_PROFILE_SOURCE_CONFLICT",
            "message": "Multiple active Project Profile sources have different canonical content digests.",
            "candidate_sources": conflicts,
        })
        diagnostics.extend(blockers)
    elif relevant_invalid:
        status = "INVALID"
        profile = None
        profile_ref = None
        blockers.extend(_candidate_blockers(relevant_invalid))
        diagnostics.extend(_public_candidate(item) for item in relevant_invalid)
    elif relevant_stale:
        # A stale candidate at the winning or a higher-precedence tier cannot be
        # bypassed by silently falling back to a different active source.
        status = "STALE"
        profile = None
        profile_ref = None
        blockers.extend(_candidate_blockers(relevant_stale))
        diagnostics.extend(_public_candidate(item) for item in relevant_stale)
    elif valid:
        selected = min(valid, key=lambda item: (item["_tier"], item.get("source_ref", "")))
        status = "FOUND"
        profile = dict(selected["profile"])
        profile_ref = _public_candidate(selected)
        diagnostics.extend(_public_candidate(item) for item in valid)
    else:
        status = "MISSING"
        profile = None
        profile_ref = None
        diagnostics.append({
            "code": "PROJECT_PROFILE_NOT_FOUND",
            "severity": "error",
            "message": "No explicit, Project-owned, or authorized Project-scope Project Profile was found.",
        })

    missing = _missing_fields(profile, required) if profile is not None else list(required)
    if status == "MISSING" and not required:
        blockers.append({
            "code": "NEXT_CAPABILITY_REQUIREMENTS_NOT_PROVIDED",
            "message": "The caller must provide the next capability's required profile fields to construct a minimum clarification request.",
        })
    elif status == "FOUND" and missing:
        blockers.append({
            "code": "PROJECT_PROFILE_FIELDS_MISSING_FOR_CAPABILITY",
            "message": "The resolved Project Profile is partial for the requested next capability.",
            "missing_required_fields": missing,
        })

    clarification_request = None
    if status == "MISSING" or (status == "FOUND" and missing):
        clarification_request = {
            "status": "REQUEST_CLARIFICATION",
            "scope": "PROJECT_PROFILE",
            "project_id": project,
            "project_run_id": run_id,
            "field_paths": missing,
            "reason_code": "PROJECT_PROFILE_MISSING" if status == "MISSING" else "PROJECT_PROFILE_FIELDS_MISSING",
            "question_source": "PROJECT_PROFILE_REQUIREMENT",
            "ordinary_answer_authorizes_profile_change": False,
        }

    return {
        "status": status,
        "project_id": project,
        "project_run_id": run_id,
        "profile": profile,
        "profile_ref": profile_ref,
        "missing_required_fields": missing,
        "diagnostics": diagnostics,
        "blockers": blockers,
        "clarification_request": clarification_request,
        "candidate_sources": [_public_candidate(item) for item in candidates],
        "resolution_policy": {
            "version": "1.0.0",
            "precedence": [
                "EXPLICIT_PROJECT_PROFILE",
                "PROJECT_ADAPTER_OR_PROJECT_OWNED_PROFILE",
                "PROJECT_SCOPE_SCIENTIFIC_CONTEXT_RECORD",
            ],
            "conflict_policy": "Distinct active canonical digests are never priority-selected.",
        },
    }


def _mapping_candidate(
    raw_profile: Mapping[str, Any], *, project_id: str, project_run_id: str,
    source_kind: str, source_ref: str, locator: Any, source_timestamp: str,
    adapter: Any, expected_canonical_sha256: Any = None,
) -> dict[str, Any]:
    if not isinstance(raw_profile, Mapping):
        return _error_candidate(
            "PROJECT_PROFILE_NOT_A_MAPPING", source_kind,
            "Project Profile must be a JSON object.", 1,
            project_id=project_id, project_run_id=project_run_id,
            source_ref=source_ref, locator=locator,
        )
    profile = dict(raw_profile)
    try:
        _validate_identity_envelope(profile, project_id)
        _validate_with_adapter(profile, project_id, adapter)
        digest = canonical_profile_sha256(profile)
        if expected_canonical_sha256 is not None:
            if not _is_sha256(expected_canonical_sha256) or digest != expected_canonical_sha256.lower():
                return _candidate(
                    profile, project_id, project_run_id, source_kind, source_ref, locator,
                    source_timestamp, digest, None,
                    status="STALE", code="PROJECT_PROFILE_CANONICAL_DIGEST_MISMATCH",
                )
        return _candidate(
            profile, project_id, project_run_id, source_kind, source_ref, locator,
            source_timestamp, digest, None,
        )
    except Exception as exc:
        return _candidate(
            profile, project_id, project_run_id, source_kind, source_ref, locator,
            source_timestamp, None, None,
            status="INVALID", code="PROJECT_PROFILE_SCHEMA_OR_IDENTITY_INVALID",
            message=str(exc),
        )


def _file_candidate(
    path: str | Path, *, project_id: str, project_run_id: str,
    source_kind: str, source_ref: str, locator: Any, adapter: Any,
    required_root: Path | None = None,
) -> dict[str, Any]:
    try:
        file_path = Path(path).expanduser()
        if _contains_symlink(file_path):
            raise ValueError("Project Profile path contains a symbolic link")
        resolved = file_path.resolve(strict=True)
        if not resolved.is_file():
            raise ValueError("Project Profile source is not a regular file")
        if required_root is not None:
            try:
                resolved.relative_to(required_root.resolve(strict=True))
            except ValueError as exc:
                raise ValueError("Project Profile source escapes its declared root") from exc
        raw_bytes = resolved.read_bytes()
        source_sha = hashlib.sha256(raw_bytes).hexdigest()
        profile = _decode_json_mapping(raw_bytes)
        candidate = _mapping_candidate(
            profile,
            project_id=project_id,
            project_run_id=project_run_id,
            source_kind=source_kind,
            source_ref=source_ref,
            locator=locator,
            source_timestamp=_file_timestamp(resolved),
            adapter=adapter,
        )
        candidate["source_sha256"] = source_sha
        candidate["locator"] = {**(dict(locator) if isinstance(locator, Mapping) else {"value": locator}),
                                 "resolved_path": str(resolved)}
        return candidate
    except FileNotFoundError:
        return _error_candidate(
            "PROJECT_PROFILE_FILE_MISSING", source_kind,
            "Referenced Project Profile file does not exist.", 2,
            source_ref=source_ref, locator=locator, path=str(path),
        )
    except Exception as exc:
        return _error_candidate(
            "PROJECT_PROFILE_FILE_INVALID", source_kind, str(exc), 2,
            source_ref=source_ref, locator=locator, path=str(path),
        )


def _verified_overlay_candidate(
    overlay: Mapping[str, Any], *, project_id: str, project_run_id: str,
    project_root: Path | None, run_root: Path, source_lineage: Mapping[str, Any] | None,
    source_lineage_sha256: str | None, adapter: Any, manifest_sha256: str | None,
) -> dict[str, Any]:
    values = overlay.get("values")
    source_ref = overlay.get("profile_source")
    locator = {
        "kind": "MANIFEST_PROFILE_OVERLAY",
        "manifest_relative_path": "manifest.json",
        "manifest_sha256": manifest_sha256,
        "profile_source": source_ref,
    }
    try:
        if overlay.get("source_kind") != "profile":
            raise ValueError("Manifest profile_overlay.source_kind must be 'profile'")
        if not isinstance(values, Mapping):
            raise ValueError("Manifest profile_overlay.values must be a Mapping")
        if not isinstance(source_ref, str) or not source_ref.strip():
            raise ValueError("Manifest profile_overlay.profile_source is missing")
        source_path = _resolve_overlay_source(source_ref, project_root, run_root)
        source_profile, source_file_sha = _read_json_mapping(source_path)
        if dict(source_profile) != dict(values):
            raise ValueError("Manifest profile_overlay.values do not match the referenced source Profile bytes")
        if overlay.get("profile_version") != source_profile.get("schema_version"):
            raise ValueError("Manifest profile_overlay.profile_version does not match the source Profile schema_version")
        profile_lineage_sha = (source_lineage or {}).get("sha256")
        if profile_lineage_sha and source_file_sha != str(profile_lineage_sha).lower():
            return _candidate(
                dict(values), project_id, project_run_id, "MANIFEST_PROFILE_OVERLAY", source_ref,
                {**locator, "resolved_source_path": str(source_path)},
                _file_timestamp(source_path), canonical_profile_sha256(values), source_file_sha,
                status="STALE", code="MANIFEST_PROFILE_SOURCE_LINEAGE_STALE",
            )
        candidate = _mapping_candidate(
            values,
            project_id=project_id,
            project_run_id=project_run_id,
            source_kind="MANIFEST_PROFILE_OVERLAY",
            source_ref=source_ref,
            locator={**locator, "resolved_source_path": str(source_path)},
            source_timestamp=_file_timestamp(source_path),
            adapter=adapter,
        )
        if not _verify_project_run_binding(
            adapter, project_id, project_run_id, manifest_sha256,
            source_lineage_sha256, source_file_sha,
        ):
            return _as_stale(candidate, "MANIFEST_PROFILE_OVERLAY_RUN_BINDING_NOT_VERIFIED")
        candidate["source_sha256"] = source_file_sha
        candidate["manifest_sha256"] = manifest_sha256
        return candidate
    except Exception as exc:
        return _error_candidate(
            "MANIFEST_PROFILE_OVERLAY_UNVERIFIABLE", "MANIFEST_PROFILE_OVERLAY",
            str(exc), 2, source_ref=source_ref, locator=locator,
            manifest_sha256=manifest_sha256,
        )


def _context_record_candidate(
    record: Any, *, project_id: str, project_run_id: str, adapter: Any,
) -> dict[str, Any]:
    try:
        if not isinstance(record, Mapping):
            raise TypeError("Context Store returned a non-Mapping record")
        if (record.get("project_id") != project_id
                or record.get("project_run_id") is not None
                or record.get("target_id") is not None
                or record.get("source_kind") != "PROJECT_PROFILE"
                or record.get("field_path") != PROFILE_CONTEXT_FIELD):
            raise ValueError("Context Record is not an exact Project-scope PROJECT_PROFILE record")
        if record.get("lifecycle_state") == "SUPERSEDED":
            return _error_candidate("PROJECT_PROFILE_CONTEXT_RECORD_SUPERSEDED",
                                    "SCIENTIFIC_CONTEXT_STORE", "Context Record is superseded.", 3)
        if record.get("lifecycle_state") == "STALE":
            result = _error_candidate("PROJECT_PROFILE_CONTEXT_RECORD_STALE",
                                      "SCIENTIFIC_CONTEXT_STORE", "Context Record dependencies are stale.", 3)
            result["_status"] = "STALE"
            result.update({
                "project_id": project_id,
                "project_run_id": project_run_id,
                "source_ref": record.get("source_ref"),
                "source_refs": list(record.get("source_refs") or []),
                "source_sha256": record.get("source_sha256"),
                "locator": record.get("locator"),
                "source_timestamp": record.get("created_at"),
                "context_schema_version": record.get("schema_version"),
                "record_id": record.get("record_id"),
                "record_sha256": record.get("record_sha256"),
            })
            return result
        if record.get("lifecycle_state") != "ACTIVE":
            raise ValueError("Context Record lifecycle_state is not ACTIVE")
        if record.get("schema_version") != "1.0.0":
            raise ValueError("Context Record schema_version is unsupported")
        if not _is_sha256(record.get("record_sha256")):
            raise ValueError("Context Record record_sha256 is missing or malformed")
        _verify_context_record_digest(record)
        if not _is_sha256(record.get("source_sha256")):
            raise ValueError("Project Profile Context Record must pin its source_sha256")
        refs = record.get("source_refs")
        if not isinstance(refs, list) or not refs or not all(
            (isinstance(item, str) and item.strip())
            or (isinstance(item, Mapping) and bool(item))
            for item in refs
        ):
            raise ValueError("Project Profile Context Record must retain non-empty typed source_refs")
        if record.get("confirmation_status") not in {"APPROVED", "AUTHORIZED", "CONFIRMED", "VERIFIED"}:
            raise ValueError("Project Profile Context Record is not in an authorized/confirmed state")
        if record.get("trust_level") not in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}:
            raise ValueError("Project Profile Context Record does not declare an accepted authority level")
        verifier = getattr(adapter, "verify_context_record", None)
        if not callable(verifier) or verifier(record, project_id=project_id) is not True:
            raise PermissionError(
                "ProjectAdapter did not verify this Context Record's authority, source reference, and source digest for this Project"
            )
        profile = record.get("value")
        primary_ref = record.get("source_ref")
        if not isinstance(primary_ref, str) or not primary_ref.strip():
            primary_ref = next((item for item in refs if isinstance(item, str) and item.strip()), None)
        if primary_ref is None:
            primary_ref = "context-source:" + hashlib.sha256(
                _canonical_json(refs[0]).encode("utf-8")
            ).hexdigest()
        candidate = _mapping_candidate(
            profile,
            project_id=project_id,
            project_run_id=project_run_id,
            source_kind="SCIENTIFIC_CONTEXT_PROJECT_PROFILE",
            source_ref=primary_ref,
            locator=record.get("locator") or {"kind": "SCIENTIFIC_CONTEXT_RECORD", "record_id": record.get("record_id")},
            source_timestamp=record.get("created_at") or _now(),
            adapter=adapter,
        )
        if candidate.get("_status") == "FOUND":
            candidate["source_sha256"] = str(record["source_sha256"]).lower()
            candidate["source_refs"] = list(refs)
            candidate["record_id"] = record.get("record_id")
            candidate["record_sha256"] = record.get("record_sha256")
            candidate["context_schema_version"] = record.get("schema_version")
        return candidate
    except Exception as exc:
        return _error_candidate(
            "PROJECT_PROFILE_CONTEXT_RECORD_INVALID", "SCIENTIFIC_CONTEXT_STORE",
            str(exc), 3,
            project_id=project_id, project_run_id=project_run_id,
            source_ref=record.get("source_ref") if isinstance(record, Mapping) else None,
            source_refs=record.get("source_refs") if isinstance(record, Mapping) else None,
            locator=record.get("locator") if isinstance(record, Mapping) else None,
            source_timestamp=record.get("created_at") if isinstance(record, Mapping) else None,
            source_sha256=record.get("source_sha256") if isinstance(record, Mapping) else None,
            record_id=record.get("record_id") if isinstance(record, Mapping) else None,
            record_sha256=record.get("record_sha256") if isinstance(record, Mapping) else None,
            context_schema_version=record.get("schema_version") if isinstance(record, Mapping) else None,
        )


def _verify_project_run_binding(
    adapter: Any, project_id: str, project_run_id: str, manifest_sha256: str | None,
    source_lineage_sha256: str | None, profile_sha256: str | None,
) -> bool:
    verifier = getattr(adapter, "verify_project_run_profile_binding", None) if adapter is not None else None
    if not callable(verifier) or not _is_sha256(manifest_sha256) or not _is_sha256(profile_sha256):
        return False
    if source_lineage_sha256 is not None and not _is_sha256(source_lineage_sha256):
        return False
    return verifier(
        project_id=project_id, project_run_id=project_run_id,
        manifest_sha256=manifest_sha256.lower(),
        source_lineage_sha256=source_lineage_sha256.lower() if source_lineage_sha256 else None,
        profile_sha256=profile_sha256.lower(),
    ) is True


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _verify_context_record_digest(record: Mapping[str, Any]) -> None:
    payload = dict(record)
    supplied = payload.pop("record_sha256", None)
    payload.pop("lifecycle_state", None)
    actual = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
    if supplied != actual:
        raise ValueError("Context Record canonical digest verification failed")


def _validate_identity_envelope(profile: Mapping[str, Any], project_id: str) -> None:
    schema_version = profile.get("schema_version")
    if not isinstance(schema_version, str) or not schema_version.strip():
        raise ValueError("Project Profile schema_version is missing or invalid")
    declared_project = profile.get("project_id")
    if not isinstance(declared_project, str) or declared_project != project_id:
        raise ValueError("Project Profile project_id is missing or does not match the active Project")


def _validate_with_adapter(profile: Mapping[str, Any], project_id: str, adapter: Any) -> None:
    validator = getattr(adapter, "validate_project_profile", None) if adapter is not None else None
    if not callable(validator):
        raise ValueError(
            "ProjectAdapter.validate_project_profile is required to verify the authoritative Project Profile schema"
        )
    result = validator(profile, project_id=project_id)
    if result is False:
        raise ValueError("ProjectAdapter rejected the Project Profile schema")
    if isinstance(result, Mapping):
        if result.get("valid") is False or result.get("status") in {"INVALID", "REJECTED"}:
            raise ValueError(str(result.get("diagnostics") or result.get("errors") or "ProjectAdapter schema validation failed"))
        errors = result.get("errors")
        if isinstance(errors, Sequence) and not isinstance(errors, (str, bytes)) and errors:
            raise ValueError(str(list(errors)))
    elif isinstance(result, Sequence) and not isinstance(result, (str, bytes)) and result:
        raise ValueError(str(list(result)))


def _profile_lineage(lineage: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    if not isinstance(lineage, Mapping):
        return None
    created = lineage.get("created_from")
    created = created if isinstance(created, Mapping) else {}
    profile = created.get("project_profile")
    return profile if isinstance(profile, Mapping) else None


def _resolve_overlay_source(source_ref: str, project_root: Path | None, run_root: Path) -> Path:
    raw = Path(source_ref).expanduser()
    candidates = [raw] if raw.is_absolute() else []
    if not raw.is_absolute():
        if project_root is not None:
            candidates.append(project_root / raw)
        candidates.append(run_root / raw)
    allowed_roots = [root.resolve(strict=True) for root in (project_root, run_root) if root is not None]
    for candidate in candidates:
        if candidate.exists() and not _contains_symlink(candidate):
            resolved = candidate.resolve(strict=True)
            if not resolved.is_file():
                continue
            if not any(_is_relative_to(resolved, root) for root in allowed_roots):
                continue
            return resolved
    raise FileNotFoundError("Manifest profile_source does not resolve to a regular, non-symlink Profile file")


def _read_json_mapping(path: Path) -> tuple[dict[str, Any], str]:
    if _contains_symlink(path):
        raise ValueError("JSON source path contains a symbolic link")
    resolved = path.resolve(strict=True)
    if not resolved.is_file():
        raise ValueError("JSON source is not a regular file")
    raw = resolved.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    return _decode_json_mapping(raw), digest


def _decode_json_mapping(raw: bytes) -> dict[str, Any]:
    def pairs_no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON object key: {key}")
            result[key] = value
        return result

    value = json.loads(
        raw.decode("utf-8-sig"),
        object_pairs_hook=pairs_no_duplicates,
        parse_constant=lambda token: (_ for _ in ()).throw(ValueError(f"invalid JSON constant: {token}")),
    )
    if not isinstance(value, Mapping):
        raise ValueError("Project Profile JSON root must be an object")
    return dict(value)


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    )


def _candidate(
    profile: Mapping[str, Any], project_id: str, project_run_id: str,
    source_kind: str, source_ref: str, locator: Any, source_timestamp: str,
    canonical_sha: str | None, source_sha: str | None, *,
    status: str = "FOUND", code: str | None = None, message: str | None = None,
) -> dict[str, Any]:
    return {
        "_status": status,
        "_code": code,
        "_message": message,
        "project_id": project_id,
        "project_run_id": project_run_id,
        "source_kind": source_kind,
        "source_ref": source_ref,
        "locator": locator,
        "schema_version": profile.get("schema_version"),
        "canonical_sha256": canonical_sha,
        "source_sha256": source_sha,
        "source_timestamp": source_timestamp,
        "profile": dict(profile),
    }


def _error_candidate(
    code: str, source_kind: str, message: str, tier: int, **source_identity: Any,
) -> dict[str, Any]:
    return {
        "_status": "INVALID", "_tier": tier, "_code": code,
        "_message": message, "source_kind": source_kind, **source_identity,
    }


def _as_invalid(candidate: dict[str, Any], code: str) -> dict[str, Any]:
    candidate["_status"] = "INVALID"
    candidate["_code"] = code
    return candidate


def _as_stale(candidate: dict[str, Any], code: str) -> dict[str, Any]:
    candidate["_status"] = "STALE"
    candidate["_code"] = code
    return candidate


def _public_candidate(candidate: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "project_id", "project_run_id", "source_kind", "source_ref", "locator",
        "schema_version", "canonical_sha256", "source_sha256", "source_timestamp",
        "record_id", "record_sha256", "context_schema_version", "manifest_sha256", "source_refs",
    )
    result = {key: candidate[key] for key in keys if key in candidate}
    if candidate.get("_status") != "FOUND":
        result["status"] = candidate.get("_status")
        if candidate.get("_code"):
            result["code"] = candidate["_code"]
        if candidate.get("_message"):
            result["message"] = candidate["_message"]
    else:
        result["status"] = "FOUND"
    return result


def _candidate_blockers(candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "code": candidate.get("_code") or "PROJECT_PROFILE_SOURCE_INVALID",
            "message": candidate.get("_message") or "Project Profile source failed verification.",
            "source_kind": candidate.get("source_kind"),
            "source_ref": candidate.get("source_ref"),
            "record_id": candidate.get("record_id"),
        }
        for candidate in candidates
    ]


def _missing_fields(profile: Mapping[str, Any], required: Sequence[str]) -> list[str]:
    missing: list[str] = []
    for field in required:
        value: Any = profile
        found = True
        for part in field.split("."):
            if not isinstance(value, Mapping) or part not in value:
                found = False
                break
            value = value[part]
        if not found or value is None or value == "":
            missing.append(field)
    return missing


def _normalize_required_fields(fields: Sequence[str]) -> list[str]:
    if isinstance(fields, (str, bytes)) or not isinstance(fields, Sequence):
        raise TypeError("required_fields must be a sequence of dotted field paths")
    result: list[str] = []
    for raw in fields:
        field = _required_text(raw, "required_fields item")
        if field.startswith(".") or field.endswith(".") or ".." in field:
            raise ValueError(f"invalid required profile field path: {field!r}")
        if field not in result:
            result.append(field)
    return result


def _required_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value.lower()))


def _contains_symlink(path: Path) -> bool:
    current = path
    while True:
        if current.is_symlink():
            return True
        if current.parent == current:
            return False
        current = current.parent


def _resolved_directory(path: Path) -> Path | None:
    try:
        if _contains_symlink(path):
            return None
        resolved = path.resolve(strict=True)
        return resolved if resolved.is_dir() else None
    except (FileNotFoundError, OSError, RuntimeError):
        return None


def _file_timestamp(path: Path) -> str:
    timestamp = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    return timestamp.isoformat().replace("+00:00", "Z")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


__all__ = [
    "PROFILE_CONTEXT_FIELD",
    "RESOLUTION_STATUSES",
    "ProjectProfileAdapter",
    "canonical_profile_sha256",
    "resolve_project_profile_for_run",
]
