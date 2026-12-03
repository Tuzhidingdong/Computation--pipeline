"""Versioned, provenance-first CP2K DFT profile library.

Profiles are advisory until explicitly approved for a Project Run.  The
module contains no CP2K renderer and never supplies missing science fields.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

DEFAULT_LIBRARY_PATH = Path(__file__).resolve().parent / "dft_profiles" / "library.json"
PROFILE_SCHEMA_VERSION = "1.0.0"
_SUPPORTED_TASKS = {"cp2k.geo_opt", "cp2k.energy"}
_PROFILE_STATUSES = {"REFERENCE_ONLY", "CANDIDATE", "APPROVED", "VALIDATED_FOR_SCOPE", "INCOMPATIBLE"}
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _profile_payload(profile: Mapping[str, Any]) -> dict:
    return {key: deepcopy(value) for key, value in profile.items() if key != "content_sha256"}


def _validate_source_ref(source: Mapping[str, Any], profile_id: str) -> None:
    for key in ("evidence_id", "source_type", "source_uri", "source_sha256", "locator"):
        if key not in source:
            raise ValueError(f"{profile_id}: source_refs entry is missing {key}")
    if not _SHA256.fullmatch(str(source.get("source_sha256") or "")):
        raise ValueError(f"{profile_id}: source_refs.source_sha256 must be SHA-256")
    locator = source.get("locator")
    if not isinstance(locator, Mapping) or not locator.get("kind") or not locator.get("value"):
        raise ValueError(f"{profile_id}: source_refs.locator must contain kind and value")


def validate_profile(profile: Mapping[str, Any]) -> None:
    required = (
        "profile_id", "profile_version", "schema_version", "status",
        "system_families", "calculation_tasks", "method_values",
        "source_refs", "content_sha256",
    )
    missing = [key for key in required if key not in profile]
    if missing:
        raise ValueError("DFT profile is missing required keys: " + ", ".join(missing))
    profile_id = str(profile["profile_id"])
    if not profile_id.strip() or not _SEMVER.fullmatch(str(profile["profile_version"])):
        raise ValueError(f"{profile_id or '<unknown>'}: profile_id and semantic profile_version are required")
    if str(profile["schema_version"]) != PROFILE_SCHEMA_VERSION:
        raise ValueError(f"{profile_id}: unsupported profile schema version")
    if str(profile["status"]) not in _PROFILE_STATUSES:
        raise ValueError(f"{profile_id}: unsupported profile status {profile['status']!r}")
    if not isinstance(profile["system_families"], list) or not profile["system_families"]:
        raise ValueError(f"{profile_id}: system_families must be a non-empty list")
    if not isinstance(profile["calculation_tasks"], list) or not set(profile["calculation_tasks"]).issubset(_SUPPORTED_TASKS):
        raise ValueError(f"{profile_id}: calculation_tasks contains unsupported CalculationPlan operations")
    if not isinstance(profile["method_values"], Mapping):
        raise ValueError(f"{profile_id}: method_values must be an object")
    if not isinstance(profile["source_refs"], list) or not profile["source_refs"]:
        raise ValueError(f"{profile_id}: at least one pinned source reference is required")
    for source in profile["source_refs"]:
        if not isinstance(source, Mapping):
            raise ValueError(f"{profile_id}: source reference must be an object")
        _validate_source_ref(source, profile_id)
    validation_refs = profile.get("validation_evidence_refs", [])
    if not isinstance(validation_refs, list):
        raise ValueError(f"{profile_id}: validation_evidence_refs must be a list")
    for source in validation_refs:
        if not isinstance(source, Mapping):
            raise ValueError(f"{profile_id}: validation evidence reference must be an object")
        _validate_source_ref(source, profile_id)
    supported_versions = profile.get("supported_cp2k_versions", [])
    if not isinstance(supported_versions, list) or any(not str(item).strip() for item in supported_versions):
        raise ValueError(f"{profile_id}: supported_cp2k_versions must be a list of exact version strings")
    expected = str(profile["content_sha256"]).lower()
    actual = canonical_sha256(_profile_payload(profile))
    if not _SHA256.fullmatch(expected) or expected != actual:
        raise ValueError(f"{profile_id}: content_sha256 mismatch (expected {expected}, computed {actual})")


def load_dft_profile_library(path: str | Path | None = None) -> dict:
    source = Path(path).expanduser().resolve() if path else DEFAULT_LIBRARY_PATH
    raw_bytes = source.read_bytes()
    library = json.loads(raw_bytes.decode("utf-8"))
    if not isinstance(library, Mapping) or library.get("schema_version") != PROFILE_SCHEMA_VERSION:
        raise ValueError("Unsupported or invalid DFT profile library schema")
    profiles = library.get("profiles")
    if not isinstance(profiles, list):
        raise ValueError("DFT profile library profiles must be a list")
    seen: set[str] = set()
    for profile in profiles:
        if not isinstance(profile, Mapping):
            raise ValueError("DFT profile entry must be an object")
        validate_profile(profile)
        profile_id = str(profile["profile_id"])
        if profile_id in seen:
            raise ValueError(f"Duplicate DFT profile_id: {profile_id}")
        seen.add(profile_id)
    overlays = library.get("task_overlays", [])
    if not isinstance(overlays, list):
        raise ValueError("task_overlays must be a list")
    overlay_ids: set[str] = set()
    for overlay in overlays:
        if not isinstance(overlay, Mapping) or overlay.get("calculation_task") not in _SUPPORTED_TASKS:
            raise ValueError("Task overlay must name a supported CalculationPlan operation")
        overlay_id = str(overlay.get("overlay_id") or "")
        if not overlay_id or overlay_id in overlay_ids:
            raise ValueError(f"Invalid or duplicate task overlay ID: {overlay_id!r}")
        if not isinstance(overlay.get("method_values", {}), Mapping):
            raise ValueError(f"{overlay_id}: method_values must be an object")
        overlay_ids.add(overlay_id)
    result = deepcopy(dict(library))
    result["library_path"] = str(source)
    result["library_sha256"] = hashlib.sha256(raw_bytes).hexdigest()
    return result


def normalize_task_type(value: Any) -> str | None:
    token = str(value or "").strip().casefold().replace("-", "_").replace(" ", "_")
    aliases = {
        "geo_opt": "cp2k.geo_opt",
        "geometry_optimization": "cp2k.geo_opt",
        "cp2k.geo_opt": "cp2k.geo_opt",
        "energy": "cp2k.energy",
        "single_point": "cp2k.energy",
        "energy_scf": "cp2k.energy",
        "cp2k.energy": "cp2k.energy",
    }
    return aliases.get(token)


def infer_system_family(model_config: Mapping[str, Any] | None,
                        structure_mapping: Mapping[str, Any] | None = None) -> str | None:
    """Resolve only explicit family declarations; PBC alone cannot distinguish bulk/slab."""
    aliases = {
        "bulk": "periodic_bulk", "periodic": "periodic_bulk",
        "periodic_solid": "periodic_bulk", "periodic_bulk": "periodic_bulk",
        "surface": "slab_surface", "slab": "slab_surface",
        "surface_slab": "slab_surface", "slab_surface": "slab_surface",
        "molecule": "isolated_molecule", "isolated_molecule": "isolated_molecule",
        "cluster": "finite_cluster", "finite_cluster": "finite_cluster",
        "supported_cluster": "finite_supported_cluster",
        "finite_supported_cluster": "finite_supported_cluster",
        "catalyst_cluster": "finite_supported_cluster",
    }
    for source in (model_config or {}, structure_mapping or {}):
        if not isinstance(source, Mapping):
            continue
        for key in ("system_family", "system_type", "model_family", "model_type", "target_family"):
            raw = source.get(key)
            if raw is None:
                continue
            token = str(raw).strip().casefold().replace("-", "_").replace(" ", "_")
            return aliases.get(token)
    return None


def _flatten_method_values(value: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    flattened: dict[str, Any] = {}
    atomic_mappings = {"kpoints", "smearing", "solvation", "dispersion"}
    for key, child in value.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(child, Mapping) and path not in atomic_mappings:
            flattened.update(_flatten_method_values(child, path))
        else:
            flattened[path] = deepcopy(child)
    return flattened


def _evidence_refs(profiles: Sequence[Mapping[str, Any]]) -> list[dict]:
    refs: list[dict] = []
    seen: set[str] = set()
    for profile in profiles:
        for raw in (
            list(profile.get("source_refs", []))
            + list(profile.get("validation_evidence_refs", []))
        ):
            item = deepcopy(dict(raw))
            evidence_id = str(item.get("evidence_id") or "")
            if evidence_id not in seen:
                refs.append(item)
                seen.add(evidence_id)
    return refs


def _approval_matches(approval: Mapping[str, Any] | None, profile: Mapping[str, Any],
                      evidence_ids: set[str]) -> bool:
    if not isinstance(approval, Mapping) or approval.get("approved") is not True:
        return False
    if str(approval.get("profile_id") or "") != str(profile.get("profile_id") or ""):
        return False
    if str(approval.get("profile_sha256") or "").lower() != str(profile.get("content_sha256") or "").lower():
        return False
    evidence_id = str(approval.get("evidence_id") or "")
    if evidence_id and evidence_id in evidence_ids:
        return True
    approval_ref = approval.get("approval_ref")
    return bool(
        isinstance(approval_ref, Mapping)
        and approval_ref.get("object_type") == "DecisionRecord"
        and str(approval_ref.get("object_id") or "").strip()
        and _SHA256.fullmatch(str(approval_ref.get("sha256") or ""))
        and str(approval.get("decision_status") or "") == "APPROVED_BY_USER"
    )


def _decision_record(*, profiles: Sequence[Mapping[str, Any]], evidence_refs: list[dict],
                     family: str | None, task: str | None, approved_profile: Mapping[str, Any] | None,
                     blocker: str | None = None) -> dict:
    candidates = [{
        "candidate_id": f"{item['profile_id']}@{item['profile_version']}",
        "value": {
            "profile_id": item["profile_id"],
            "profile_version": item["profile_version"],
            "profile_sha256": item["content_sha256"],
            "status": item["status"],
            "system_families": item["system_families"],
            "calculation_tasks": item["calculation_tasks"],
            "basis_potential_compatibility": item.get("basis_potential_compatibility", "UNRESOLVED"),
        },
        "evidence_refs": [ref for ref in evidence_refs if ref["evidence_id"] in {
            source["evidence_id"] for source in (
                list(item.get("source_refs", []))
                + list(item.get("validation_evidence_refs", []))
            )
        }],
        "compatibility_status": item["status"],
    } for item in profiles]
    approved = approved_profile is not None
    selected_value = candidates[0]["value"] if approved and candidates else None
    refs = list(evidence_refs)
    decision_status = "APPROVED_BY_USER" if approved else (
        "AWAITING_USER_APPROVAL" if candidates else "BLOCKED"
    )
    missing = [] if approved else ([blocker] if blocker else [
        "No owner-approved CP2K profile is available for this family/task."
    ])
    questions = [] if approved else [{
        "question_id": "approve-cp2k-dft-profile",
        "question": "Approve a specific CP2K DFT profile for this system family and task, or provide source-backed project method parameters.",
        "field_path": "method.dft_profile",
        "answer_type": "profile_selection_and_approval",
    }]
    profile_ref = None
    policy = approved_profile or (profiles[0] if len(profiles) == 1 else None)
    if policy:
        profile_ref = {
            "object_type": "DFTConfigurationProfile",
            "object_id": f"{policy['profile_id']}@{policy['profile_version']}",
            "schema_version": str(policy["schema_version"]),
            "sha256": str(policy["content_sha256"]),
        }
    return {
        "decision_id": "dft-profile-" + canonical_sha256({
            "family": family, "task": task,
            "profiles": [item["content_sha256"] for item in profiles],
        })[:16],
        "subject": "CP2K DFT configuration profile",
        "selection_mode": "B_APPROVED_POLICY" if approved else "C_MISSING_DECISIVE_INFORMATION",
        "status": decision_status,
        "selected_value": selected_value,
        "source_evidence_refs": refs,
        "policy_ref": profile_ref,
        "applicable_scope": f"system_family={family or 'UNRESOLVED'}; calculation_task={task or 'UNRESOLVED'}",
        "candidates": candidates,
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [] if approved else [
            "Reference profiles are not production-approved by upstream publication.",
            "No scientific defaults are inferred for charge, spin, multiplicity, cell, Poisson boundaries or KIND mapping.",
        ],
        "requires_user_approval": not approved,
        "missing_information": missing,
        "minimum_questions": questions,
    }


def _profile_validated_for_scope(profile: Mapping[str, Any], family: str, task: str) -> bool:
    validation = profile.get("validation") or {}
    data_file_sha256 = validation.get("data_file_sha256") or {}
    supported_versions = {
        str(item).strip() for item in profile.get("supported_cp2k_versions", [])
    }
    actual_version = str(validation.get("runtime_cp2k_version") or "").strip()
    evidence_by_id = {
        str(item.get("evidence_id") or ""): str(item.get("source_sha256") or "").lower()
        for item in profile.get("validation_evidence_refs", [])
        if isinstance(item, Mapping)
    }
    compatibility_id = str(validation.get("compatibility_evidence_id") or "")
    compatibility_sha = str(validation.get("compatibility_evidence_sha256") or "").lower()
    runtime_id = str(validation.get("runtime_evidence_id") or "")
    runtime_sha = str(validation.get("runtime_evidence_sha256") or "").lower()
    convergence = validation.get("convergence_evidence")
    convergence_id = str(convergence.get("evidence_id") or "") if isinstance(convergence, Mapping) else ""
    convergence_sha = str(convergence.get("report_sha256") or "").lower() if isinstance(convergence, Mapping) else ""
    return bool(
        str(profile.get("status") or "") == "VALIDATED_FOR_SCOPE"
        and str(profile.get("basis_potential_compatibility") or "") == "VERIFIED"
        and str(validation.get("status") or "") == "PASS"
        and str(validation.get("runtime_validation_status") or "") == "PASS"
        and actual_version in supported_versions
        and _SHA256.fullmatch(compatibility_sha)
        and compatibility_id and evidence_by_id.get(compatibility_id) == compatibility_sha
        and _SHA256.fullmatch(runtime_sha)
        and runtime_id and evidence_by_id.get(runtime_id) == runtime_sha
        and isinstance(data_file_sha256, Mapping)
        and all(_SHA256.fullmatch(str(data_file_sha256.get(role) or "")) for role in ("basis", "potential"))
        and family in (validation.get("validated_systems") or [])
        and task in (validation.get("validated_tasks") or [])
        and _SHA256.fullmatch(convergence_sha)
        and convergence_id and evidence_by_id.get(convergence_id) == convergence_sha
    )


def resolve_dft_configuration(*, library: Mapping[str, Any] | None = None,
                              library_path: str | Path | None = None,
                              profile_id: str | None = None,
                              system_family: str | None = None,
                              calculation_task: str | None = None,
                              project_overrides: Mapping[str, Any] | None = None,
                              override_approval: Mapping[str, Any] | None = None,
                              profile_approval: Mapping[str, Any] | None = None,
                              available_evidence_ids: Sequence[str] = ()) -> dict:
    """Resolve candidates without silently selecting reference values or conflicting overlays."""
    registry = load_dft_profile_library(library_path) if library is None else deepcopy(dict(library))
    family = str(system_family or "").strip() or None
    task = normalize_task_type(calculation_task)
    evidence_ids = {str(item) for item in available_evidence_ids}
    all_profiles = list(registry.get("profiles") or [])
    if family is None:
        return {
            "status": "SYSTEM_FAMILY_UNRESOLVED", "system_family": None,
            "calculation_task": task, "method_sources": [], "source_evidence_refs": [],
            "decision_record": None, "plan_metadata": None,
            "report": {"status": "SYSTEM_FAMILY_UNRESOLVED",
                       "missing_information": ["An explicit model system_family/system_type is required; PBC flags alone do not distinguish bulk from slab."]},
        }
    if task is None:
        return {
            "status": "UNSUPPORTED_TASK", "system_family": family,
            "calculation_task": None, "method_sources": [], "source_evidence_refs": [],
            "decision_record": None, "plan_metadata": None,
            "report": {"status": "UNSUPPORTED_TASK", "missing_information": [
                "Calculation task must be cp2k.geo_opt or cp2k.energy."
            ]},
        }
    matching = [
        item for item in all_profiles
        if family in item.get("system_families", []) and task in item.get("calculation_tasks", [])
        and item.get("status") != "INCOMPATIBLE"
    ]
    if profile_id:
        explicit = next((item for item in all_profiles if item.get("profile_id") == profile_id), None)
        if explicit is None:
            return {
                "status": "PROFILE_NOT_FOUND", "system_family": family,
                "calculation_task": task, "method_sources": [], "source_evidence_refs": [],
                "decision_record": None, "plan_metadata": None,
                "report": {"status": "PROFILE_NOT_FOUND", "profile_id": profile_id},
            }
        if family not in explicit.get("system_families", []):
            return {
                "status": "PROFILE_FAMILY_MISMATCH", "system_family": family,
                "calculation_task": task, "method_sources": [], "source_evidence_refs": [],
                "decision_record": None, "plan_metadata": None,
                "report": {"status": "PROFILE_FAMILY_MISMATCH", "profile_id": profile_id,
                           "profile_families": explicit.get("system_families", [])},
            }
        if task not in explicit.get("calculation_tasks", []):
            return {
                "status": "PROFILE_TASK_MISMATCH", "system_family": family,
                "calculation_task": task, "method_sources": [], "source_evidence_refs": [],
                "decision_record": None, "plan_metadata": None,
                "report": {"status": "PROFILE_TASK_MISMATCH", "profile_id": profile_id},
            }
        matching = [explicit]

    family_contract = next(
        (item for item in registry.get("family_contracts", []) if item.get("system_family") == family),
        None,
    )
    if not matching:
        blocker = f"No reusable CP2K profile is registered for system_family={family}, task={task}."
        return {
            "status": "NO_APPLICABLE_PROFILE", "system_family": family,
            "calculation_task": task, "method_sources": [], "source_evidence_refs": [],
            "decision_record": None,
            "plan_metadata": None,
            "report": {
                "status": "NO_APPLICABLE_PROFILE", "system_family": family,
                "calculation_task": task, "family_contract": deepcopy(family_contract),
                "missing_information": [blocker] + list((family_contract or {}).get("requirements") or []),
            },
        }

    # A generator accepting Molecule objects is a capability, not a scientific
    # DFT method profile. It must not create a profile-approval gate without
    # reusable numerical method values.
    if not any(isinstance(item.get("method_values"), Mapping) and item.get("method_values")
               for item in matching):
        status = "PROFILE_HAS_NO_METHOD_VALUES" if profile_id else "CAPABILITY_REFERENCE_ONLY"
        return {
            "status": status, "system_family": family,
            "calculation_task": task, "method_sources": [],
            "source_evidence_refs": _evidence_refs(matching),
            "decision_record": None, "plan_metadata": None,
            "report": {
                "status": status, "system_family": family,
                "calculation_task": task,
                "profile_candidates": [{
                    "profile_id": item["profile_id"],
                    "profile_version": item["profile_version"],
                    "profile_sha256": item["content_sha256"],
                    "status": item["status"],
                    "method_values": deepcopy(item.get("method_values") or {}),
                    "limitations": list(item.get("limitations") or []),
                } for item in matching],
                "profile_selection_required": bool(profile_id),
                "missing_information": ([
                    "The explicitly requested profile is a generator capability reference and contains no reusable numerical method values."
                ] if profile_id else []),
            },
        }
    approved_profiles = [
        item for item in matching
        if _approval_matches(profile_approval, item, evidence_ids)
    ]
    approved_profile = approved_profiles[0] if len(approved_profiles) == 1 else None
    profile_refs = _evidence_refs(matching)
    overlay = next(
        (item for item in registry.get("task_overlays", []) if item.get("calculation_task") == task),
        None,
    )
    overlay_values = (overlay or {}).get("method_values") or {}
    selected_values: dict[str, Any] = {}
    layer_conflicts: list[dict] = []
    for profile in matching:
        flat = _flatten_method_values(profile.get("method_values") or {})
        if len(matching) > 1:
            # Competing profiles remain separate candidates; do not collapse them.
            continue
        selected_values.update(flat)
    overlay_flat = _flatten_method_values(overlay_values) if isinstance(overlay_values, Mapping) else {}
    for field, value in overlay_flat.items():
        if field in selected_values and selected_values[field] != value:
            layer_conflicts.append({
                "field": field, "base_profile_value": selected_values[field],
                "task_overlay_value": value, "reason": "Task overlay conflicts with base profile; no precedence is inferred.",
            })
        else:
            selected_values[field] = value

    override_values = _flatten_method_values(project_overrides or {}) if isinstance(project_overrides, Mapping) else {}
    override_approval_ref = (
        override_approval.get("approval_ref")
        if isinstance(override_approval, Mapping) else None
    )
    override_dossier_approved = (
        isinstance(override_approval_ref, Mapping)
        and override_approval_ref.get("object_type") == "DecisionRecord"
        and bool(str(override_approval_ref.get("object_id") or "").strip())
        and bool(_SHA256.fullmatch(str(override_approval_ref.get("sha256") or "")))
        and str(override_approval.get("decision_status") or "") == "APPROVED_BY_USER"
    )
    # A single approval may cover the whole override set only when it pins
    # the exact canonical override object. Otherwise each field is approved
    # independently by its own DecisionRecord.
    whole_override_set_approved = (
        isinstance(override_approval, Mapping)
        and override_approval.get("approved") is True
        and str(override_approval.get("approved_override_set_sha256") or "").lower()
            == canonical_sha256(dict(project_overrides or {}))
        and (
            str(override_approval.get("evidence_id") or "") in evidence_ids
            or override_dossier_approved
        )
    )
    field_approvals = (
        override_approval.get("field_approvals", {})
        if isinstance(override_approval, Mapping) else {}
    )
    if not isinstance(field_approvals, Mapping):
        field_approvals = {}

    def _field_override_approved(field: str, value: Any) -> bool:
        approval = field_approvals.get(field)
        if not isinstance(approval, Mapping) or approval.get("approved") is not True:
            return False
        if str(approval.get("decision_status") or "") != "APPROVED_BY_USER":
            return False
        if canonical_json(approval.get("value")) != canonical_json(value):
            return False
        reference = approval.get("approval_ref")
        return bool(
            isinstance(reference, Mapping)
            and reference.get("object_type") == "DecisionRecord"
            and str(reference.get("object_id") or "").strip()
            and _SHA256.fullmatch(str(reference.get("sha256") or ""))
        )

    approved_override_fields = {
        field for field, value in override_values.items()
        if _field_override_approved(field, value)
    }
    override_is_approved = bool(override_values) and (
        whole_override_set_approved
        or len(approved_override_fields) == len(override_values)
    )
    override_conflicts = []
    for field, value in override_values.items():
        field_is_approved = whole_override_set_approved or field in approved_override_fields
        if not field_is_approved:
            override_conflicts.append({
                "field": field, "profile_value": selected_values.get(field),
                "project_override_value": value,
                "reason": (
                    "Every project override field requires its own exact approved DecisionRecord "
                    "or one whole-override-set approval SHA, even when its value matches the base."
                ),
            })

    refs = list(profile_refs)
    approval_evidence_id = str((profile_approval or {}).get("evidence_id") or "")
    if approved_profile and approval_evidence_id:
        # The EvidenceRef must already have been retained in this Project Run.
        owner_ref = next((item for item in registry.get("run_evidence_refs", []) if item.get("evidence_id") == approval_evidence_id), None)
        if owner_ref and owner_ref not in refs:
            refs.append(deepcopy(owner_ref))
    override_evidence_id = str((override_approval or {}).get("evidence_id") or "")
    override_ref = next((item for item in registry.get("run_evidence_refs", []) if item.get("evidence_id") == override_evidence_id), None)
    if override_is_approved and override_ref and override_ref not in refs:
        refs.append(deepcopy(override_ref))

    method_sources: list[dict] = []
    if not layer_conflicts and not override_conflicts:
        for profile in matching:
            values = deepcopy(profile.get("method_values") or {})
            if values:
                is_approved = profile is approved_profile
                source_ref = str(profile.get("source_value_ref") or profile["source_refs"][0]["evidence_id"])
                method_sources.append({
                    "source_kind": "approved_profile" if is_approved else "candidate",
                    "approved": bool(is_approved),
                    "source_ref": source_ref,
                    "rationale": (
                        "Profile selected by explicit Project Run approval; this does not imply runtime or convergence validation."
                        if is_approved else
                        "Upstream profile is reference-only; values are candidates and cannot satisfy CalculationPlan readiness."
                    ),
                    "fields": values,
                })
        if overlay_values:
            method_sources.append({
                "source_kind": "candidate", "source_ref": str((overlay or {}).get("source_ref") or "pipeline-task-overlay"),
                "rationale": "Task overlay values remain candidates until explicitly reviewed; no silent overlay precedence.",
                "fields": deepcopy(overlay_values),
            })
        if override_values:
            method_sources.append({
                "source_kind": "user_explicit" if override_is_approved else "candidate",
                "source_ref": (
                    override_evidence_id if whole_override_set_approved else
                    "decision-records:" + ",".join(sorted(
                        str(field_approvals[field]["approval_ref"]["object_id"])
                        for field in approved_override_fields
                    )) if override_is_approved else
                    "pending-project-dft-override-approval"
                ),
                "rationale": "Explicit project override with a retained approval EvidenceRef." if override_is_approved
                else "Project override is visible but not source-approved; it cannot supersede a profile value.",
                "fields": deepcopy(project_overrides),
            })

    profile_for_metadata = approved_profile or (matching[0] if len(matching) == 1 else None)
    validated_for_scope = bool(
        approved_profile and profile_for_metadata
        and _profile_validated_for_scope(profile_for_metadata, family, task)
    )
    report_status = (
        "BLOCKED_PROFILE_LAYER_CONFLICT" if layer_conflicts or override_conflicts else
        "PROFILE_APPROVED_AND_VALIDATED_FOR_SCOPE" if validated_for_scope else
        "PROFILE_APPROVED_FOR_PROJECT_NOT_RUNTIME_VALIDATED" if approved_profile else
        "PROFILE_REVIEW_REQUIRED"
    )
    decision = _decision_record(
        profiles=matching, evidence_refs=refs, family=family, task=task,
        approved_profile=approved_profile,
        blocker="Profile layer/override conflicts must be resolved explicitly." if layer_conflicts or override_conflicts else None,
    )
    if approved_profile and isinstance(profile_approval, Mapping):
        approval_ref = profile_approval.get("approval_ref")
        if isinstance(approval_ref, Mapping):
            decision["approval_ref"] = deepcopy(dict(approval_ref))
    plan_metadata = None
    if profile_for_metadata:
        validation = profile_for_metadata.get("validation") or {}
        data_file_sha256 = validation.get("data_file_sha256") or {}
        required_hashes = ("basis", "potential")
        supported_versions = {
            str(item).strip() for item in profile_for_metadata.get("supported_cp2k_versions", [])
        }
        actual_version = str(validation.get("runtime_cp2k_version") or "").strip()
        plan_metadata = {
            "profile_id": profile_for_metadata["profile_id"],
            "profile_version": profile_for_metadata["profile_version"],
            "profile_sha256": profile_for_metadata["content_sha256"],
            "profile_library_sha256": registry.get("library_sha256"),
            "system_family": family,
            "calculation_task": task,
            "status": (
                "VALIDATED_FOR_SCOPE" if approved_profile and validated_for_scope
                else "APPROVED_FOR_PROJECT_NOT_RUNTIME_VALIDATED" if approved_profile
                else "REFERENCE_ONLY"
            ),
            "approval_evidence_id": approval_evidence_id if approved_profile else None,
            "approval_record_id": (
                str((profile_approval.get("approval_ref") or {}).get("object_id"))
                if approved_profile and isinstance(profile_approval, Mapping)
                and isinstance(profile_approval.get("approval_ref"), Mapping) else None
            ),
            "approval_dossier_sha256": (
                str((profile_approval.get("approval_ref") or {}).get("sha256"))
                if approved_profile and isinstance(profile_approval, Mapping)
                and isinstance(profile_approval.get("approval_ref"), Mapping) else None
            ),
            "project_overrides": deepcopy(dict(project_overrides or {})),
            "override_approval_evidence_id": override_evidence_id if override_is_approved else None,
            "override_approval_record_id": (
                str(override_approval_ref.get("object_id"))
                if whole_override_set_approved and isinstance(override_approval_ref, Mapping)
                else None
            ),
            "override_approval_dossier_sha256": (
                str(override_approval_ref.get("sha256"))
                if whole_override_set_approved and isinstance(override_approval_ref, Mapping)
                else None
            ),
            "override_field_approval_records": {
                field: {
                    "decision_record_id": str(field_approvals[field]["approval_ref"]["object_id"]),
                    "decision_record_sha256": str(field_approvals[field]["approval_ref"]["sha256"]).lower(),
                    "approved_value_sha256": canonical_sha256(value),
                }
                for field, value in override_values.items()
                if field in approved_override_fields
            },
            "basis_potential_compatibility": profile_for_metadata.get("basis_potential_compatibility", "UNRESOLVED"),
            "basis_potential_compatibility_evidence_id": (
                str(validation.get("compatibility_evidence_id")) if validated_for_scope else None
            ),
            "basis_potential_compatibility_evidence_sha256": (
                str(validation.get("compatibility_evidence_sha256")).lower()
                if validated_for_scope else None
            ),
            "runtime_validation_status": "PASS" if validated_for_scope else "NOT_CHECKED",
            "runtime_evidence_id": str(validation.get("runtime_evidence_id")) if validated_for_scope else None,
            "runtime_evidence_sha256": str(validation.get("runtime_evidence_sha256")).lower() if validated_for_scope else None,
            "runtime_cp2k_version": actual_version if validated_for_scope else None,
            "supported_cp2k_versions": sorted(supported_versions),
            "basis_potential_file_sha256": (
                {role: str(data_file_sha256[role]).lower() for role in required_hashes}
                if validated_for_scope else {}
            ),
            "convergence_status": deepcopy(validation.get("convergence_evidence", "NOT_PERFORMED")),
            "source_evidence_ids": [item["evidence_id"] for item in refs],
        }

    return {
        "status": report_status,
        "system_family": family,
        "calculation_task": task,
        "method_sources": method_sources,
        "source_evidence_refs": refs,
        "decision_record": decision,
        "plan_metadata": plan_metadata,
        "task_overlay": deepcopy(overlay),
        "layer_conflicts": layer_conflicts,
        "override_conflicts": override_conflicts,
        "report": {
            "status": report_status,
            "system_family": family,
            "calculation_task": task,
            "profile_candidates": [{
                "profile_id": item["profile_id"],
                "profile_version": item["profile_version"],
                "profile_sha256": item["content_sha256"],
                "status": item["status"],
                "system_families": item["system_families"],
                "method_values": deepcopy(item.get("method_values") or {}),
                "basis_potential_compatibility": item.get("basis_potential_compatibility", "UNRESOLVED"),
                "required_project_fields": list(item.get("required_project_fields") or []),
                "limitations": list(item.get("limitations") or []),
            } for item in matching],
            "task_overlay": deepcopy(overlay),
            "layer_conflicts": layer_conflicts,
            "override_conflicts": override_conflicts,
            "project_overrides": deepcopy(dict(project_overrides or {})),
            "profile_decision": (
                "APPROVED_AND_VALIDATED_FOR_SCOPE" if validated_for_scope else
                "APPROVED_FOR_PROJECT" if approved_profile else "AWAITING_EXPLICIT_APPROVAL"
            ),
            "runtime_cp2k_version": "Must be verified exactly against the installed executable.",
            "basis_and_potential_data_files": "Runtime preflight is required; profile filenames alone do not prove data-file availability.",
            "cutoff_basis_convergence": "NOT_PERFORMED; a bounded convergence study is required where the target observable demands it.",
        },
    }


def check_profile_element_resources(profile: Mapping[str, Any], elements: Sequence[str]) -> dict:
    """Inspect upstream selectors without inventing missing per-element pseudos."""
    resources = profile.get("element_resources") or {}
    actual = sorted({str(item) for item in elements})
    missing_basis = []
    unresolved_potential = []
    for element in actual:
        record = resources.get(element)
        if not isinstance(record, Mapping) or not record.get("basis_resource_id"):
            missing_basis.append(element)
        if not isinstance(record, Mapping) or not record.get("potential_resource_id"):
            unresolved_potential.append(element)
    if missing_basis:
        status = "UPSTREAM_BASIS_RESOURCE_ID_MISSING"
    elif unresolved_potential:
        status = "UPSTREAM_BASIS_RESOURCE_IDS_PRESENT_POTENTIAL_MAPPING_UNRESOLVED"
    else:
        status = "UPSTREAM_RESOURCE_IDS_PRESENT"
    return {
        "status": status,
        "checked_elements": actual,
        "missing_elements": missing_basis,
        "unresolved_potential_elements": unresolved_potential,
        "limitation": (
            "atomate2 v0.1.7 BaseCp2kSet.yaml provides per-element basis resource IDs "
            "but no per-element potential resource IDs. Its global POTENTIAL filename "
            "does not establish per-element CP2K KIND pseudo selectors, valence counts, "
            "XC compatibility or actual runtime file availability."
        ),
    }

def check_kind_definitions(elements: Sequence[str], kind_definitions: Mapping[str, Any],
                           atom_elements: Mapping[str, str] | None = None,
                           atom_kind_by_id: Mapping[str, str] | None = None) -> dict:
    """Require all actual elements to have KINDs and explicit atom mapping for duplicates."""
    atom_symbols = [str(item) for item in elements]
    actual = sorted(set(atom_symbols))
    labels_by_element: dict[str, list[str]] = {}
    invalid = []
    for label, definition in (kind_definitions or {}).items():
        if not isinstance(definition, Mapping):
            invalid.append(str(label))
            continue
        element = str(definition.get("element") or "")
        if not element or not definition.get("basis_set") or not definition.get("potential"):
            invalid.append(str(label))
            continue
        labels_by_element.setdefault(element, []).append(str(label))
    missing = [element for element in actual if not labels_by_element.get(element)]
    ambiguous = [element for element in actual if len(labels_by_element.get(element, [])) > 1]
    mapping_required = False
    unmapped_atoms: list[str] = []
    if ambiguous:
        if atom_elements is None or atom_kind_by_id is None:
            mapping_required = True
        else:
            mapped_symbols = [str(value) for value in atom_elements.values()]
            if sorted(mapped_symbols) != sorted(atom_symbols) or set(atom_elements) != set(atom_kind_by_id):
                mapping_required = True
            else:
                for atom_id, element in atom_elements.items():
                    label = atom_kind_by_id.get(str(atom_id))
                    if element in ambiguous and label not in labels_by_element.get(element, []):
                        unmapped_atoms.append(str(atom_id))
                    elif element not in ambiguous and label not in labels_by_element.get(element, []):
                        unmapped_atoms.append(str(atom_id))
    return {
        "status": "PASS" if not (missing or invalid or mapping_required or unmapped_atoms) else "FAIL",
        "missing_elements": missing,
        "invalid_kind_labels": invalid,
        "ambiguous_elements": ambiguous,
        "atom_mapping_required": mapping_required,
        "unmapped_atom_ids": sorted(unmapped_atoms),
        "labels_by_element": labels_by_element,
    }

def check_basis_potential_xc_compatibility(
    *, elements: Sequence[str], xc_functional: str | None,
    basis_file_name: str | None, potential_file_name: str | None,
    kind_definitions: Mapping[str, Any],
    compatibility_records: Sequence[Mapping[str, Any]],
    atom_elements: Mapping[str, str] | None = None,
    atom_kind_by_id: Mapping[str, str] | None = None,
) -> dict:
    """Require an exact, source-pinned XC/BASIS/KIND/POTENTIAL compatibility record."""
    kind_check = check_kind_definitions(
        elements, kind_definitions, atom_elements=atom_elements,
        atom_kind_by_id=atom_kind_by_id,
    )
    required_values = {
        "xc_functional": str(xc_functional or "").strip(),
        "basis_file_name": str(basis_file_name or "").strip(),
        "potential_file_name": str(potential_file_name or "").strip(),
    }
    if kind_check["status"] != "PASS":
        return {
            "status": "FAIL", "kind_validation": kind_check,
            "missing_context": [], "unverified_kind_labels": [],
            "reason": "Actual elements do not have an unambiguous, fully mapped KIND definition.",
        }
    missing_context = [key for key, value in required_values.items() if not value]
    if missing_context:
        return {
            "status": "COMPATIBILITY_NOT_VERIFIED", "kind_validation": kind_check,
            "missing_context": missing_context, "unverified_kind_labels": [],
            "reason": "XC, BASIS filename and POTENTIAL filename must be explicit.",
        }
    records = [item for item in compatibility_records if isinstance(item, Mapping)]
    unverified = []
    accepted_evidence = []
    for element in sorted({str(item) for item in elements}):
        for label in kind_check["labels_by_element"].get(element, []):
            definition = kind_definitions[label]
            match = next((
                item for item in records
                if str(item.get("kind_label") or "") == label
                and str(item.get("element") or "") == str(definition.get("element") or "")
                and str(item.get("xc_functional") or "") == required_values["xc_functional"]
                and str(item.get("basis_file_name") or "") == required_values["basis_file_name"]
                and str(item.get("basis_set") or "") == str(definition.get("basis_set") or "")
                and str(item.get("potential_file_name") or "") == required_values["potential_file_name"]
                and str(item.get("potential") or "") == str(definition.get("potential") or "")
                and str(item.get("compatibility_status") or "") == "VERIFIED"
                and bool(str(item.get("evidence_id") or "").strip())
                and bool(_SHA256.fullmatch(str(item.get("source_sha256") or "")))
            ), None)
            if match is None:
                unverified.append(label)
            else:
                accepted_evidence.append({
                    "kind_label": label, "evidence_id": str(match["evidence_id"]),
                    "source_sha256": str(match["source_sha256"]).lower(),
                })
    return {
        "status": "PASS" if not unverified else "COMPATIBILITY_NOT_VERIFIED",
        "kind_validation": kind_check,
        "missing_context": [],
        "unverified_kind_labels": unverified,
        "accepted_evidence": accepted_evidence,
        "matched_method": required_values,
    }


def check_runtime_data_files(file_paths: Mapping[str, str | Path] | None,
                             expected_sha256: Mapping[str, str] | None = None) -> dict:
    required = ("basis", "potential")
    if not isinstance(file_paths, Mapping):
        return {"status": "RUNTIME_PREFLIGHT_REQUIRED", "missing_roles": list(required)}
    missing = []
    mismatched = []
    actual_hashes: dict[str, str] = {}
    for role in required:
        path = file_paths.get(role)
        resolved = Path(path).expanduser() if path else None
        if resolved is None or not resolved.is_file():
            missing.append(role)
            continue
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
        actual_hashes[role] = digest
        expected = str((expected_sha256 or {}).get(role) or "").lower()
        if expected and (not _SHA256.fullmatch(expected) or digest != expected):
            mismatched.append(role)
    status = "FAIL" if missing or mismatched else (
        "PASS" if expected_sha256 and all(expected_sha256.get(role) for role in required)
        else "PRESENT_HASHES_RECORDED_NOT_PINNED"
    )
    return {"status": status, "missing_roles": missing, "sha256_mismatch_roles": mismatched,
            "actual_sha256": actual_hashes, "checked_roles": list(required)}


def check_runtime_cp2k_version(expected_version: str | None, actual_version: str | None,
                               supported_versions: Sequence[str] = ()) -> dict:
    if not actual_version:
        return {"status": "RUNTIME_VERSION_NOT_VERIFIED", "production_ready": False}
    if expected_version and str(actual_version).strip() != str(expected_version).strip():
        return {"status": "VERSION_MISMATCH", "production_ready": False,
                "expected": str(expected_version), "actual": str(actual_version)}
    allowed = [str(item) for item in supported_versions]
    if allowed and str(actual_version) not in allowed:
        return {"status": "VERSION_NOT_SUPPORTED_BY_PROFILE", "production_ready": False,
                "actual": str(actual_version), "supported": allowed}
    if not allowed:
        return {"status": "PROFILE_COMPATIBILITY_UNVERIFIED", "production_ready": False,
                "actual": str(actual_version)}
    return {"status": "PASS", "production_ready": True, "actual": str(actual_version)}


__all__ = [
    "load_dft_profile_library", "validate_profile", "canonical_sha256",
    "infer_system_family", "normalize_task_type", "resolve_dft_configuration",
    "check_profile_element_resources", "check_kind_definitions",
    "check_basis_potential_xc_compatibility",
    "check_runtime_data_files", "check_runtime_cp2k_version",
]
