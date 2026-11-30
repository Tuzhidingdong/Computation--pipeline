"""v4.1-only planning reconciliation rules; never imported by generic Pipeline core."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Sequence
import json

_PROFILE = Path(__file__).with_name("project_profile.json")
_PROFILE_SOURCE = "projects/corr_dft_v4_1/project_profile.json"
_ORIENTATION_BLOCKER = "WP1_ORIENTATION_SCOPE_UNRESOLVED"
_SPIN_BLOCKER = "WP1_FRAGMENT_SPIN_COUNT_MISMATCH"
_WP1_RESOLUTION_KEYS = {
    "wp1_orientation_scope",
    "wp1_fragment_spin_count_resolution",
    "wp1_selected_fragment_spin_candidates",
}


def load_v41_profile(path: str | Path = _PROFILE) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _spin_candidate_ids(profile: Mapping[str, Any]) -> list[str]:
    spins = profile["tasks"]["WP1"]["isolated_fragment_spin_candidates"]
    return [
        f"{fragment}:M{int(multiplicity)}"
        for fragment, values in spins.items()
        for multiplicity in values
    ]


def _validate_profile_contract(profile: Mapping[str, Any]) -> list[str]:
    if profile.get("project_id") != "corr_dft_v4_1":
        raise ValueError("the supplied profile is not corr_dft_v4_1")
    systems = profile.get("systems")
    if not isinstance(systems, Mapping) or set(systems) != {"Cu-20", "SnCu-20"}:
        raise ValueError("v4.1 WP1 requires exactly the Cu-20 and SnCu-20 systems")
    wp1 = profile.get("tasks", {}).get("WP1", {})
    if wp1.get("orientation_scope") is not None:
        raise ValueError("WP1 orientation_scope must remain unresolved in the Profile until owner approval")
    if int(wp1.get("support_cluster_docking_orientation_count", -1)) != 15:
        raise ValueError("v4.1 WP1 orientation count must be 15 before its scope is resolved")
    expected_spins = {
        "Cu13": [2, 4, 6],
        "Cu20_support": [1, 3],
        "SnCu20_support": [2],
    }
    if wp1.get("isolated_fragment_spin_candidates") != expected_spins:
        raise ValueError("v4.1 WP1 isolated-fragment spin candidate mapping differs from the approved six")
    candidate_ids = _spin_candidate_ids(profile)
    if (
        candidate_ids != [
            "Cu13:M2", "Cu13:M4", "Cu13:M6",
            "Cu20_support:M1", "Cu20_support:M3",
            "SnCu20_support:M2",
        ]
        or int(wp1.get("isolated_fragment_spin_candidate_count", -1)) != 6
        or int(wp1.get("summary_fragment_single_point_count", -1)) != 6
    ):
        raise ValueError("v4.1 WP1 spin candidate list and both six-point counts must agree exactly")
    if wp1.get("prescreen_engines") != ["ASE", "MACE-MP-0"]:
        raise ValueError("v4.1 WP1 prescreen must use the ASE + MACE-MP-0 route")
    if wp1.get("prescreen_stage") != "initial_screening_only":
        raise ValueError("v4.1 WP1 ASE/MACE prescreen must remain screening-only")
    retained = wp1.get("retained_structurally_distinct_candidates_per_catalyst") or {}
    if retained != {"min": 3, "max": 4}:
        raise ValueError("v4.1 WP1 must retain three to four distinct candidates per catalyst for CP2K")
    accounting = wp1.get("isolated_fragment_spin_counting") or {}
    if accounting != {
        "shared_fragment": "Cu13",
        "shared_between_systems": ["Cu-20", "SnCu-20"],
        "shared_candidate_ids": ["Cu13:M2", "Cu13:M4", "Cu13:M6"],
        "shared_single_point_count": 3,
        "total_single_point_count": 6,
        "count_shared_fragment_once": True,
    }:
        raise ValueError("v4.1 WP1 must count the shared Cu13 three-spin set once, within six total points")
    return candidate_ids


def _validate_v41_manifest(manifest: Mapping[str, Any], profile: Mapping[str, Any]) -> None:
    project = manifest.get("project") or {}
    if project.get("project_id") != "corr_dft_v4_1":
        raise ValueError("Manifest project_id must be corr_dft_v4_1; refusing wrong-project resolution")
    if project.get("profile_version") != profile.get("schema_version"):
        raise ValueError("Manifest is from an old or incompatible v4.1 Profile version")
    overlay = manifest.get("profile_overlay") or {}
    if (
        overlay.get("source_kind") != "profile"
        or overlay.get("profile_source") != _PROFILE_SOURCE
        or overlay.get("profile_version") != profile.get("schema_version")
        or overlay.get("values") != dict(profile)
    ):
        raise ValueError("Manifest profile overlay is missing or stale; recompile with the current v4.1 Profile")


def _matching_owner_record(manifest: Mapping[str, Any], resolutions: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    records = manifest.get("project_decision_records") or []
    if not isinstance(records, list):
        return []
    return [
        item for item in records
        if isinstance(item, Mapping)
        and item.get("resolutions") == dict(resolutions)
        and str(item.get("confirmed_by") or "").strip()
        and str(item.get("rationale") or "").strip()
    ]


def _build_wp1_plan(profile: Mapping[str, Any], resolutions: Mapping[str, Any]) -> dict:
    wp1 = profile["tasks"]["WP1"]
    systems = list(profile["systems"])
    orientations = int(wp1["support_cluster_docking_orientation_count"])
    candidate_map = {
        str(fragment): [f"{fragment}:M{int(multiplicity)}" for multiplicity in values]
        for fragment, values in wp1["isolated_fragment_spin_candidates"].items()
    }
    shared = wp1["isolated_fragment_spin_counting"]
    shared_ids = list(shared["shared_candidate_ids"])
    return {
        "orientation": {
            "scope": resolutions["wp1_orientation_scope"],
            "orientations_per_catalyst": orientations,
            "orientations_by_catalyst": {system: orientations for system in systems},
            "total_orientations": orientations * len(systems),
            "prescreen": {
                "engines": list(wp1["prescreen_engines"]),
                "stage": wp1["prescreen_stage"],
                "mace_fmax_ev_per_angstrom": wp1["mace_fmax_ev_per_angstrom"],
                "cp2k_runs_during_prescreen": False,
            },
            "cp2k_retained_candidates_per_catalyst": dict(
                wp1["retained_structurally_distinct_candidates_per_catalyst"]
            ),
        },
        "isolated_fragment_single_points": {
            "total_single_points": int(wp1["summary_fragment_single_point_count"]),
            "candidates_by_fragment": candidate_map,
            "shared_fragment": {
                "fragment": shared["shared_fragment"],
                "systems": list(shared["shared_between_systems"]),
                "candidate_ids": shared_ids,
                "single_point_count": int(shared["shared_single_point_count"]),
                "counted_once": bool(shared["count_shared_fragment_once"]),
            },
        },
    }


def audit_v41_plan(
    manifest: Mapping[str, Any],
    profile: Mapping[str, Any] | None = None,
) -> list[dict]:
    """Return v4.1 WP1 blockers until both exact choices have one auditable owner record."""
    profile = dict(profile or load_v41_profile())
    candidate_ids = _validate_profile_contract(profile)
    _validate_v41_manifest(manifest, profile)
    resolutions = manifest.get("confirmed_resolutions") or {}
    if not isinstance(resolutions, Mapping):
        resolutions = {}
    records = _matching_owner_record(manifest, resolutions)
    has_owner_record = len(records) == 1
    orientation_valid = (
        resolutions.get("wp1_orientation_scope") == "per_catalyst"
        and has_owner_record
    )
    expected_plan = (
        _build_wp1_plan(profile, resolutions)
        if resolutions.get("wp1_orientation_scope") == "per_catalyst"
        else None
    )
    wp1_plan_valid = expected_plan is not None and manifest.get("wp1_plan") == expected_plan
    wp1_spin_valid = (
        resolutions.get("wp1_fragment_spin_count_resolution") == "retain_all_six"
        and resolutions.get("wp1_selected_fragment_spin_candidates") == candidate_ids
        and len(candidate_ids) == 6
        and int(profile["tasks"]["WP1"]["isolated_fragment_spin_candidate_count"]) == 6
        and int(profile["tasks"]["WP1"]["summary_fragment_single_point_count"]) == 6
        and has_owner_record
        and wp1_plan_valid
    )

    diagnostics = []
    if not orientation_valid:
        diagnostics.append({
            "code": _ORIENTATION_BLOCKER,
            "severity": "error",
            "field": "tasks.WP1.orientation_scope",
            "message": (
                "The 15 docking orientations still lack the required auditable owner decision "
                "for orientation_scope=per_catalyst; no default scope is inferred."
            ),
            "candidate_values": ["per_catalyst"],
            "evidence": [{
                "source": _PROFILE_SOURCE,
                "field": "tasks.WP1.support_cluster_docking_orientation_count",
            }],
            "blocks_execution": True,
        })
    if not wp1_spin_valid:
        diagnostics.append({
            "code": _SPIN_BLOCKER,
            "severity": "error",
            "field": "tasks.WP1.isolated_fragment_spin_candidates",
            "message": (
                "The six explicit isolated-fragment spin candidates and six-point summary agree; "
                "execution remains blocked only until the owner records retain_all_six with all six "
                "exact candidate IDs in the same auditable DecisionRecord. This is not a count mismatch."
            ),
            "detailed_list_count": 6,
            "summary_count": 6,
            "candidate_ids": candidate_ids,
            "allowed_resolutions": ["retain_all_six"],
            "evidence": [{
                "source": _PROFILE_SOURCE,
                "field": "tasks.WP1.isolated_fragment_spin_candidates",
            }],
            "blocks_execution": True,
        })
    return diagnostics


def apply_v41_audit(
    manifest: Mapping[str, Any],
    profile: Mapping[str, Any] | None = None,
) -> dict:
    result = deepcopy(dict(manifest))
    known_codes = {_ORIENTATION_BLOCKER, _SPIN_BLOCKER}
    existing = result.get("diagnostics") or []
    diagnostics = [
        item for item in existing
        if not (isinstance(item, Mapping) and item.get("code") in known_codes)
    ]
    diagnostics.extend(audit_v41_plan(result, profile=profile))
    result["diagnostics"] = diagnostics
    blocking = any(
        isinstance(item, Mapping) and item.get("blocks_execution")
        for item in diagnostics
    )
    unresolved = bool(result.get("unresolved_definitions")) or bool(
        result.get("unresolved_structured_fields")
    )
    result["compilation_status"] = "BLOCKED" if blocking else (
        "NEEDS_REVIEW" if unresolved else "READY_FOR_APPROVAL"
    )
    return result


def confirm_v41_resolutions(
    manifest: Mapping[str, Any],
    *,
    orientation_scope: str,
    fragment_spin_resolution: str,
    confirmed_by: str,
    rationale: str,
    selected_fragment_spin_candidates: Sequence[str] | None = None,
) -> dict:
    """Record the exact approved v4.1 WP1 decisions; safe to replay with identical inputs."""
    profile = load_v41_profile()
    candidate_ids = _validate_profile_contract(profile)
    _validate_v41_manifest(manifest, profile)

    if orientation_scope != "per_catalyst":
        raise ValueError("the approved v4.1 WP1 orientation_scope is per_catalyst")
    if fragment_spin_resolution != "retain_all_six":
        raise ValueError("the approved v4.1 WP1 fragment_spin_resolution is retain_all_six")
    if not isinstance(confirmed_by, str) or not confirmed_by.strip():
        raise ValueError("confirmed_by is required for an owner DecisionRecord")
    if not isinstance(rationale, str) or not rationale.strip():
        raise ValueError("rationale is required for an owner DecisionRecord")

    supplied = list(selected_fragment_spin_candidates or [])
    if supplied and supplied != candidate_ids:
        raise ValueError(
            "retain_all_six accepts only the exact six Profile candidate IDs in Profile order"
        )

    result = deepcopy(dict(manifest))
    previous_resolutions = result.get("confirmed_resolutions") or {}
    if not isinstance(previous_resolutions, Mapping):
        raise ValueError("confirmed_resolutions must be a JSON object")
    previous_resolutions = dict(previous_resolutions)
    expected_wp1 = {
        "wp1_orientation_scope": "per_catalyst",
        "wp1_fragment_spin_count_resolution": "retain_all_six",
        "wp1_selected_fragment_spin_candidates": candidate_ids,
    }
    present_wp1 = _WP1_RESOLUTION_KEYS.intersection(previous_resolutions)
    if present_wp1 and any(previous_resolutions.get(key) != expected_wp1[key] for key in present_wp1):
        raise ValueError("Manifest already contains conflicting WP1 resolution values")

    resolutions = {**previous_resolutions, **expected_wp1}
    record = {
        "confirmed_by": confirmed_by.strip(),
        "rationale": rationale.strip(),
        "resolutions": resolutions,
    }
    records = result.get("project_decision_records") or []
    if not isinstance(records, list):
        raise ValueError("project_decision_records must be a JSON array")
    related = [
        item for item in records
        if isinstance(item, Mapping)
        and isinstance(item.get("resolutions"), Mapping)
        and _WP1_RESOLUTION_KEYS.intersection(item.get("resolutions", {}))
    ]
    if related:
        if len(related) != 1 or dict(related[0]) != record:
            raise ValueError("Manifest already contains a conflicting or non-idempotent WP1 DecisionRecord")
        if result.get("wp1_plan") != _build_wp1_plan(profile, resolutions):
            raise ValueError("existing WP1 plan projection differs from its owner DecisionRecord")
    else:
        if present_wp1 or "wp1_plan" in result:
            raise ValueError("unrecorded WP1 resolution data is not an acceptable resolver input")
        records.append(record)
        result["project_decision_records"] = records
        result["confirmed_resolutions"] = resolutions
        result["wp1_plan"] = _build_wp1_plan(profile, resolutions)

    return apply_v41_audit(result, profile=profile)
