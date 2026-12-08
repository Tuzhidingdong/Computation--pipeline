"""Project Run -> seven planning objects using the existing lifecycle and plugin contracts."""
from __future__ import annotations
from collections import Counter
from copy import deepcopy
import hashlib
import importlib
import inspect
import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from .bundle import canonical_sha256, object_index, seal_object, write_immutable_json
from .contracts import PLANNING_SCHEMA_VERSION, validate_bundle, validate_object
from .decision_policy import aggregate_status, evidence_gap
from .intent_compiler import compile_intent, compile_model_recipe, evidence_refs
from .object_adapters import method_plan_object, build_qc_gates, build_resource_profile
from .plugin_registry import engine_planning, MODEL_PLUGIN_REGISTRY, plugin_capability_status
from .research_planner import build_research_plan
from .execution_modes import agent_a_execution_mode, planning_mode_fields
from .dft_config_library import (
    infer_system_family,
    resolve_dft_configuration,
)
from .information_gap_loop import InformationGapLoop


def _sha(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def _load_profile(project_id: str, run_root: Path, explicit: str | Path | None) -> tuple[dict, str, str]:
    candidates = []
    if explicit:
        candidates.append(Path(explicit).expanduser().resolve(strict=True))
    candidates.append(run_root / "project_profile.json")
    candidates.append(Path(__file__).resolve().parents[2] / "projects" / project_id / "project_profile.json")
    for path in candidates:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, Mapping):
                raise ValueError("Project Profile must be a JSON object")
            return dict(data), str(path.resolve()), _sha(path)
    return {}, "", "0" * 64


def _profile_evidence_ref(profile_path: str, profile_sha: str, project_id: str) -> dict | None:
    if not profile_path or len(profile_sha) != 64 or profile_sha == "0" * 64:
        return None
    return {
        "evidence_id": "profile-" + profile_sha[:16], "source_type": "approved_policy",
        "source_uri": profile_path, "source_sha256": profile_sha,
        "locator": {"kind": "file", "value": project_id},
        "scope": f"Project Profile for {project_id}",
    }


def _resolve_structure(model_cfg: Mapping[str, Any], api: Any, run_root: Path,
                       data_analysis_root: str | Path | None) -> tuple[dict | None, str | None, dict | None, list[dict]]:
    gaps = []
    artifact = model_cfg.get("structure_artifact") or {}
    if not isinstance(artifact, Mapping):
        return None, None, None, [evidence_gap(
            "STRUCTURE_ARTIFACT_INVALID", "model.structure_artifact",
            "A registered hash-pinned structure Artifact is required before calculation planning.",
            "Which registered Data_analysis structure Artifact should be used?",
        )]
    artifact_id = str(artifact.get("artifact_id") or "")
    expected_sha = str(artifact.get("sha256") or artifact.get("artifact_sha256") or "")
    source_path = artifact.get("path")
    if not artifact_id:
        gaps.append(evidence_gap(
            "STRUCTURE_ARTIFACT_ID_MISSING", "model.structure_artifact.artifact_id",
            "A file path alone does not establish Data_analysis Artifact custody.",
            "Provide the exact registered Data_analysis artifact_id.",
        ))
        return None, None, None, gaps
    if len(expected_sha) != 64 or any(char not in "0123456789abcdefABCDEF" for char in expected_sha):
        gaps.append(evidence_gap(
            "STRUCTURE_ARTIFACT_SHA_MISSING", "model.structure_artifact.sha256",
            "The exact structure Artifact SHA-256 must be recorded in the Project Profile.",
            "Provide the registered Artifact SHA-256; do not derive or replace it from a local path.",
        ))
        return None, None, None, gaps
    if api is None:
        gaps.append(evidence_gap(
            "DATA_ANALYSIS_ARTIFACT_RESOLVER_MISSING", "model.structure_artifact.artifact_id",
            "The existing Data_analysis Artifact API is required to resolve and verify the registered Artifact.",
            "Configure the existing Data_analysis integration factory for this Project Run.",
        ))
        return None, None, None, gaps
    resolver_root = str(data_analysis_root or artifact.get("project_root") or run_root)
    source_path = api.resolve_artifact_path(resolver_root, artifact_id)
    if not source_path:
        gaps.append(evidence_gap(
            "STRUCTURE_ARTIFACT_PATH_UNRESOLVED", "model.structure_artifact.path",
            "The existing Data_analysis Artifact could not be resolved to bytes.",
            "Provide a resolvable Artifact through the configured Data_analysis integration.",
        ))
        return None, None, None, gaps
    path = Path(source_path).expanduser().resolve(strict=True)
    actual_sha = _sha(path)
    if expected_sha.lower() != actual_sha.lower():
        gaps.append(evidence_gap(
            "STRUCTURE_ARTIFACT_SHA_MISMATCH", "model.structure_artifact.sha256",
            "The resolved file bytes do not match the Project Profile Artifact SHA-256.",
            "Restore the exact registered Artifact bytes or update the profile through an authorized change.",
        ))
        return None, str(path), None, gaps
    try:
        from .plugin_registry import run_structure_plugin
        source = {"path": str(path), "sha256": actual_sha,
                  "artifact_id": artifact_id, "artifact_sha256": actual_sha}
        mapping = MODEL_PLUGIN_REGISTRY.invoke(
            "load_structure_model",
            {"source": source, "structure_type": str(model_cfg.get("structure_type") or "atomistic")},
        )
        if not isinstance(mapping, Mapping) or not isinstance(mapping.get("atom_count"), int) or mapping.get("atom_count", 0) <= 0:
            raise ValueError("load_structure_model did not return a non-empty ASE structure Mapping")
        # Artifact identity is added only after Data_analysis resolution and exact
        # SHA verification. The Agent C adapter also receives these fields.
        mapping.setdefault("source", {}).update({
            "artifact_id": artifact_id, "artifact_sha256": actual_sha,
            "path": str(path), "sha256": actual_sha,
        })
        artifact_ref = {"artifact_id": artifact_id, "sha256": actual_sha,
                        "artifact_sha256": actual_sha, "source_system": "Data_analysis",
                        "verified": True, "uri": path.as_uri()}
        return mapping, str(path), artifact_ref, gaps
    except Exception as exc:
        gaps.append(evidence_gap(
            "STRUCTURE_PLUGIN_REJECTED_SOURCE", "model.structure_artifact",
            f"ASE structure adapter rejected the source: {type(exc).__name__}: {exc}",
            "Resolve the reported source/structure issue; the planner will not infer a replacement.",
        ))
        return None, str(path), None, gaps


def _source_refs_for_method(fields: Mapping[str, Any], refs: list[dict]) -> list[dict]:
    by_id = {item["evidence_id"]: item for item in refs}
    selected = []
    def walk(value: Any):
        if isinstance(value, Mapping):
            if "source_ref" in value:
                ref = str(value.get("source_ref") or "")
                if ref in by_id and by_id[ref] not in selected:
                    selected.append(by_id[ref])
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(fields)
    return selected


def _method_sources(config: Mapping[str, Any], manifest: Mapping[str, Any], profile_ref: dict | None,
                    structure_mapping: Mapping[str, Any] | None = None) -> list[dict]:
    explicit = config.get("sources")
    if isinstance(explicit, list):
        sources = deepcopy(explicit)
    else:
        sources = []
    # Only explicitly user-confirmed Manifest claims can contribute method values.
    confirmed_ids = {
        str(evidence_id)
        for confirmation in manifest.get("confirmations", [])
        for evidence_id in confirmation.get("evidence_ids", [])
    }
    for claim in manifest.get("claims", []):
        if str(claim.get("status") or "").casefold() != "user_confirmed":
            continue
        field = str(claim.get("field") or "").strip().casefold().replace(" ", "_").replace("-", "_")
        if not field:
            continue
        if field in {"functional", "exchange_correlation", "xc"}:
            field = "xc_functional"
        evidence_ids = claim.get("evidence_ids") or [claim.get("evidence_id")]
        evidence_ids = [str(evidence_id) for evidence_id in evidence_ids if evidence_id and str(evidence_id) in confirmed_ids]
        for evidence_id in evidence_ids:
            if evidence_id:
                sources.append({
                    "source_kind": "frozen_source", "source_ref": str(evidence_id),
                    "fields": {field: claim.get("value")},
                })
    # Exact structure geometry is sourced from the hash-pinned Data_analysis Artifact.
    # It cannot supply electronic, KIND, basis/pseudopotential or Poisson choices.
    if structure_mapping and (structure_mapping.get("source") or {}).get("artifact_id"):
        source = structure_mapping["source"]
        artifact_source_ref = "artifact-" + str(source.get("artifact_sha256", ""))[:16]
        cell_matrix = structure_mapping.get("cell_angstrom")
        cell_value = None
        try:
            from ase.cell import Cell
            parameters = Cell(cell_matrix).cellpar()
            if all(float(value) > 0 for value in parameters[:3]):
                cell_value = {"a": float(parameters[0]), "b": float(parameters[1]), "c": float(parameters[2]),
                              "alpha": float(parameters[3]), "beta": float(parameters[4]), "gamma": float(parameters[5])}
        except Exception:
            cell_value = None
        periodic = _periodicity_from_structure(structure_mapping)
        geometry_fields = {}
        if cell_value is not None:
            geometry_fields["cell"] = cell_value
        if periodic is not None:
            geometry_fields["periodicity"] = periodic
            geometry_fields["cell_periodicity"] = periodic
        if geometry_fields:
            sources.append({"source_kind": "frozen_source", "source_ref": artifact_source_ref,
                            "fields": geometry_fields})
    # Project Profile is only authoritative when it explicitly declares approval.
    if profile_ref and config.get("approved_profile_fields") and config.get("approved") is True:
        sources.append({
            "source_kind": "approved_profile", "approved": True,
            "source_ref": profile_ref["evidence_id"],
            "fields": deepcopy(config["approved_profile_fields"]),
        })
    return sources


def _periodicity_from_structure(mapping: Mapping[str, Any]) -> str | None:
    pbc = mapping.get("periodic_boundary_conditions")
    if not isinstance(pbc, (list, tuple)) or len(pbc) != 3:
        return None
    return "".join(axis for axis, flag in zip(("X", "Y", "Z"), pbc) if bool(flag)) or "NONE"


def _qc_type(task_type: str) -> str:
    token = str(task_type).casefold()
    if "geo_opt" in token or "geometry" in token:
        return "geo_opt"
    if "energy" in token or "scf" in token:
        return "energy_scf"
    if "frequency" in token or "freq" in token:
        return "frequency"
    if "neb" in token or "band" in token or "dimer" in token:
        return "neb_band_dimer"
    if "aimd" in token:
        return "aimd"
    if "solvent" in token:
        return "explicit_solvent_preparation"
    if "analysis" in token:
        return "electronic_structure_analysis"
    return token


def _engine_request(config: Mapping[str, Any], structure: Mapping[str, Any] | None,
                    method_sources: list[dict], *,
                    runtime_verified_version: str | None = None) -> dict:
    model_cfg = config.get("model") or {}
    mapping = structure or {}
    pbc = mapping.get("periodic_boundary_conditions")
    axes = ["X", "Y", "Z"]
    periodicity = "".join(axis for axis, flag in zip(axes, pbc or []) if bool(flag)) if pbc is not None else None
    periodicity = periodicity or ("NONE" if pbc is not None else None)
    method_config = config.get("method") or {}
    execution_config = config.get("execution") or {}
    execution = config.get("execution") or {}
    backend = execution.get("backend")
    agent_mode = agent_a_execution_mode(backend)
    # This observation must be supplied independently by the caller. Never
    # promote software_version or source-document/Profile content to runtime evidence.
    observed_runtime_version = (
        runtime_verified_version.strip()
        if isinstance(runtime_verified_version, str) and runtime_verified_version.strip()
        else None
    )
    return {
        "engine": str(method_config.get("engine") or config.get("engine") or ""),
        "task_type": str(method_config.get("task_type") or config.get("task_type") or ""),
        "execution_mode": agent_mode if agent_mode is not None else "blocked",
        "execution_backend": backend,
        "execution_backend_registered": agent_mode is not None,
        "runtime_verified_version": observed_runtime_version,
        "software_version": method_config.get("software_version") or config.get("software_version"),
        "software_version_provenance": method_config.get("software_version_provenance") or "project_profile_method_source",
        "software_version_source_ref": method_config.get("software_version_source_ref"),
        # Agent A's runtime_version_verified gate is authorized only by an
        # independently supplied runtime observation. Project Profile/document
        # declarations are not runtime evidence. Exact version equality is
        # evaluated separately by Agent A's method and capability planners.
        "runtime_version_verified": observed_runtime_version is not None,
        "features": list(config.get("features") or []),
        "sources": method_sources,
        "structure": {
            "atom_count": mapping.get("atom_count"),
            "system_type": model_cfg.get("system_type") or model_cfg.get("model_type"),
            "periodicity": periodicity,
        },
        "resource_profile": deepcopy(config.get("resource_profile") or execution_config.get("resource_profile") or {}),
        "method_fingerprint": config.get("method_fingerprint"),
        "hardware_fingerprint": config.get("hardware_fingerprint"),
        "benchmarks": list(config.get("benchmarks") or []),
    }


def _method_decisions(method_result: Mapping[str, Any], evidence: list[dict]) -> tuple[list[dict], list[dict]]:
    decisions, gaps = [], []
    fields = method_result.get("fields") or {}
    by_id = {item["evidence_id"]: item for item in evidence}
    def flatten(prefix: str, mapping: Mapping[str, Any]):
        for key, value in mapping.items():
            name = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(value, Mapping) and "value" not in value:
                yield from flatten(name, value)
            elif isinstance(value, Mapping):
                yield name, value
    for name, value in flatten("", fields):
        if not isinstance(value, Mapping):
            continue
        status = str(value.get("status") or "").upper()
        source_ref = str(value.get("source_ref") or "")
        refs = [by_id[source_ref]] if source_ref in by_id else []
        if status in {"SOURCE_CONFIRMED", "APPROVED_POLICY", "VERSION_VERIFIED_RULE", "NOT_APPLICABLE"}:
            selected = deepcopy(value.get("value"))
            decisions.append({
                "decision_id": "method-" + str(name).replace(".", "-"),
                "subject": "MethodPlan.parameters." + str(name),
                "selection_mode": "A_EVIDENCE_OR_APPROVED_FACT" if refs else "B_APPROVED_POLICY",
                "status": "SELECTED_FROM_EVIDENCE" if refs else "SELECTED_BY_POLICY",
                "selected_value": selected,
                "source_evidence_refs": refs,
                "policy_ref": None,
                "applicable_scope": str(value.get("applicability") or "unspecified"),
                "candidates": [{
                    "candidate_id": "selected-" + str(name).replace(".", "-"),
                    "value": selected, "evidence_refs": refs, "compatibility_status": status,
                }],
                "excluded_candidates": [], "assumptions": [],
                "uncertainties": [str(value.get("uncertainty") or "UNKNOWN")],
                "requires_user_approval": bool(value.get("approval_required")),
                "approval_ref": None, "missing_information": [], "minimum_questions": [],
            })
        elif status in {"MISSING", "PROPOSED", "CONFLICT", "NEEDS_DECISION", "DECLARED_UNVERIFIED", "UNRESOLVED"}:
            gaps.append(evidence_gap(
                "METHOD_PARAMETER_" + status,
                "MethodPlan.parameters." + str(name),
                str(value.get("rationale") or "Agent A MethodPlanner did not resolve this parameter from an authorized source."),
                f"Provide a source-backed value or approved policy for {name}.",
                refs,
            ))
    for name in method_result.get("missing_fields", []):
        if not any(item["field_path"].endswith(str(name)) for item in gaps):
            gaps.append(evidence_gap(
                "METHOD_PARAMETER_MISSING", "MethodPlan.parameters." + str(name),
                "The Agent A MethodPlanner marked this required field missing.",
                f"Provide a source-backed value for {name}.", evidence,
            ))
    return decisions, gaps

def _planning_status_legacy(kind: str, status: str) -> str:
    if status == "BLOCKED" or status == "UNSUPPORTED":
        return "BLOCKED"
    if status == "NEEDS_DECISION":
        return "DRAFT"
    if status == "PLANNABLE_ONLY":
        return "READY_FOR_REVIEW"
    return {
        "ScientificIntent": "READY_FOR_RESEARCH_PLANNING",
        "ResearchPlan": "READY_FOR_MODEL_AND_METHOD_PLANNING",
        "ModelRecipe": "READY_FOR_REVIEW",
        "MethodPlan": "READY_FOR_REVIEW",
        "ExecutionPlan": "READY_FOR_REVIEW",
        "QCPlan": "READY",
    }.get(kind, "DRAFT")


def _route_scientific_field_path(field_path: str) -> tuple[str, list[str]]:
    """Map public planning object paths to their existing Project Profile sections."""
    tokens = [part for part in str(field_path).split(".") if part]
    if len(tokens) >= 2 and tokens[0] == "scientific_planning":
        tokens = tokens[1:]
    if not tokens:
        raise ValueError("empty scientific field path")
    aliases = {
        "scientific_intent": "intent", "intent": "intent",
        "research_goal": "intent", "requested_observables": "intent",
        "requested_task_families": "intent", "constraints": "intent",
        "model_recipe": "model", "model": "model", "models": "model",
        "method_plan": "method", "method": "method",
        "execution_plan": "execution", "execution": "execution",
        "qc_plan": "qc", "qc": "qc",
    }
    section = aliases.get(tokens[0])
    if section is None:
        raise ValueError(f"unsupported scientific planning section: {tokens[0]}")
    if tokens[0] in {"research_goal", "requested_observables", "requested_task_families", "constraints"}:
        tokens = [tokens[0]] + tokens[1:]
    else:
        tokens = tokens[1:]
    if not tokens or any("[" in part or "]" in part for part in tokens):
        raise ValueError("only explicit object field paths are supported")
    return section, tokens



def _merge_source_resolutions_into_planning_input(
    planning_input: Mapping[str, Any],
    source_resolutions: Sequence[Mapping[str, Any]] | None,
    *,
    selected_target_id: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Project hash-pinned source resolutions into Task-2 claims without widening target scope.

    The Planning Core already consumes these rows when it builds the Project Profile,
    but Task 2 runs first. This bridge makes the same exact values and EvidenceRefs
    visible to the ModelRecipe/semantic planners before their immutable input is written.
    """
    projected = deepcopy(dict(planning_input))
    projection: dict[str, Any] = {}
    rows = list(source_resolutions or [])
    if not rows:
        return projected, projection

    refs = projected.get("evidence_refs")
    if not isinstance(refs, list):
        raise ValueError("source resolutions require a list-valued PlanningInput.evidence_refs")
    evidence_by_id: dict[str, dict[str, Any]] = {
        str(item.get("evidence_id")): dict(item)
        for item in refs if isinstance(item, Mapping) and item.get("evidence_id")
    }
    target_scope = projected.get("target_scope")
    target_scope = dict(target_scope) if isinstance(target_scope, Mapping) else None
    if target_scope is not None:
        target_scope["source_evidence_ids"] = list(target_scope.get("source_evidence_ids") or [])
        owners = target_scope.get("evidence_owners")
        target_scope["evidence_owners"] = dict(owners) if isinstance(owners, Mapping) else {}

    group_by_root = {
        "model_recipe": "model_requirements",
        "model": "model_requirements",
        "scientific_intent": "task_intents",
        "intent": "task_intents",
        "research_goal": "task_intents",
        "requested_task_families": "task_intents",
        "method_plan": "method_requirements",
        "method": "method_requirements",
        "execution_plan": "scientific_constraints",
        "execution": "scientific_constraints",
    }
    projected_groups: dict[str, list[dict[str, Any]]] = {}
    seen_paths: dict[tuple[str, str], str] = {}

    for index, raw in enumerate(rows):
        if not isinstance(raw, Mapping):
            raise ValueError(f"source_resolutions[{index}] must be an object")
        resolution = dict(raw)
        issue_id = str(resolution.get("issue_id") or "").strip()
        field_path = str(resolution.get("field_path") or "").strip()
        if not issue_id or not field_path:
            raise ValueError(f"source_resolutions[{index}] requires issue_id and field_path")
        if "value" not in resolution:
            raise ValueError(f"source_resolutions[{index}] requires the canonical value field")
        value = deepcopy(resolution["value"])
        if value is None:
            raise ValueError(f"source_resolutions[{index}] resolved value must not be null")
        evidence_rows = resolution.get("source_evidence_refs")
        if not isinstance(evidence_rows, list) or not evidence_rows:
            raise ValueError(f"source_resolutions[{index}] requires at least one source_evidence_ref")

        clean_refs: list[dict[str, Any]] = []
        evidence_ids: list[str] = []
        for ref_index, raw_ref in enumerate(evidence_rows):
            if not isinstance(raw_ref, Mapping):
                raise ValueError(f"source_resolutions[{index}].source_evidence_refs[{ref_index}] must be an object")
            ref = dict(raw_ref)
            evidence_id = str(ref.get("evidence_id") or "").strip()
            source_sha = str(ref.get("source_sha256") or "").lower()
            locator = ref.get("locator")
            if (
                not evidence_id
                or not re.fullmatch(r"[0-9a-f]{64}", source_sha)
                or not isinstance(locator, Mapping)
                or not str(locator.get("kind") or "").strip()
                or not str(locator.get("value") or "").strip()
                or not str(ref.get("source_type") or "").strip()
            ):
                raise ValueError(
                    f"source_resolutions[{index}].source_evidence_refs[{ref_index}] lacks an EvidenceRef ID, source type, SHA-256 or precise locator"
                )
            try:
                validate_object(ref, "EvidenceRef")
            except Exception as exc:
                raise ValueError(
                    f"source_resolutions[{index}].source_evidence_refs[{ref_index}] violates the EvidenceRef schema: {exc}"
                ) from exc
            existing = evidence_by_id.get(evidence_id)
            if existing is not None and canonical_sha256(existing) != canonical_sha256(ref):
                raise ValueError(f"source EvidenceRef {evidence_id!r} conflicts with the current Run's frozen EvidenceRef")
            if existing is None:
                evidence_by_id[evidence_id] = ref
                refs.append(ref)
            if evidence_id not in evidence_ids:
                evidence_ids.append(evidence_id)
                clean_refs.append(deepcopy(evidence_by_id[evidence_id]))

        raw_tokens = [part for part in field_path.split(".") if part]
        if raw_tokens and raw_tokens[0] == "scientific_planning":
            raw_tokens = raw_tokens[1:]
        if not raw_tokens or raw_tokens[0] not in group_by_root:
            raise ValueError(f"source resolution field_path is not a supported Task-2 field: {field_path!r}")
        section, tokens = _route_scientific_field_path(field_path)
        group = group_by_root[raw_tokens[0]]
        if not tokens:
            raise ValueError(f"source resolution field_path has no field selector: {field_path!r}")

        is_target_model_field = group == "model_requirements"
        if is_target_model_field and selected_target_id:
            for evidence_id in evidence_ids:
                claimed_owners = target_scope["evidence_owners"].get(evidence_id, []) if target_scope else []
                if claimed_owners and selected_target_id not in {str(owner) for owner in claimed_owners}:
                    raise ValueError(
                        f"source EvidenceRef {evidence_id!r} belongs to another target, not {selected_target_id!r}"
                    )
                already_scoped = bool(
                    target_scope
                    and evidence_id in {str(item) for item in target_scope.get("source_evidence_ids", [])}
                )
                if target_scope and not already_scoped:
                    raise ValueError(
                        f"target-specific source resolution {field_path!r} must reference an EvidenceRef already owned by the frozen Inventory target; source resolutions cannot widen target scope"
                    )

        record = {
            "record_kind": "source_resolution",
            "field_path": field_path,
            "value": value,
            "claim_status": "SOURCE_CONFIRMED",
            "evidence_ids": evidence_ids,
            "evidence_refs": clean_refs,
            "source_resolution_issue_id": issue_id,
        }
        source_path = resolution.get("source_manifest_path") or resolution.get("source_path")
        if isinstance(source_path, str) and source_path.strip():
            record["source_manifest_path"] = source_path.strip()
        if selected_target_id and resolution.get("target_id") is not None:
            if str(resolution.get("target_id")) != selected_target_id:
                raise ValueError(
                    f"source_resolutions[{index}].target_id does not match the selected target"
                )
            record["target_id"] = selected_target_id

        key = (group, field_path)
        value_digest = canonical_sha256(value)
        previous = seen_paths.get(key)
        if previous is not None:
            if previous != value_digest:
                raise ValueError(f"conflicting source resolutions target the same field {field_path!r}")
            continue
        seen_paths[key] = value_digest
        projected_groups.setdefault(group, []).append(record)

        leaf = tokens[-1].casefold().replace("-", "_")
        if leaf in {"fragment_records", "source_fragment_records"}:
            if not isinstance(value, list) or not value:
                raise ValueError("model_recipe.fragment_records must be a non-empty list of source FragmentRecords")
            validated_records = []
            for fragment_index, fragment in enumerate(value):
                if not isinstance(fragment, Mapping) or fragment.get("schema_version") != "fragment_record/1.0.0":
                    raise ValueError(f"FragmentRecord[{fragment_index}] must use fragment_record/1.0.0")
                fragment_value = dict(fragment)
                fragment_id = str(fragment_value.get("fragment_id") or "").strip()
                source = fragment_value.get("source_artifact_ref", fragment_value.get("source"))
                source_evidence = fragment_value.get("evidence_ref")
                if not fragment_id or not isinstance(source, Mapping):
                    raise ValueError(f"FragmentRecord[{fragment_index}] requires fragment_id and source_artifact_ref")
                artifact_id = str(source.get("artifact_id") or source.get("object_id") or "").strip()
                artifact_sha = str(source.get("sha256") or source.get("artifact_sha256") or "").lower()
                if not artifact_id or not re.fullmatch(r"[0-9a-f]{64}", artifact_sha):
                    raise ValueError(f"FragmentRecord[{fragment_index}] source Artifact requires exact object ID and SHA-256")
                if not isinstance(source_evidence, Mapping) or not source_evidence.get("evidence_id"):
                    raise ValueError(f"FragmentRecord[{fragment_index}] requires its own source EvidenceRef")
                source_evidence_id = str(source_evidence.get("evidence_id"))
                canonical_source_evidence = evidence_by_id.get(source_evidence_id)
                if (
                    canonical_source_evidence is None
                    or canonical_sha256(dict(source_evidence)) != canonical_sha256(canonical_source_evidence)
                ):
                    raise ValueError(f"FragmentRecord[{fragment_index}] source EvidenceRef is not bound unchanged to this PlanningInput")
                artifact_ref = {
                    "object_type": "DataAnalysisArtifact",
                    "object_id": artifact_id,
                    "schema_version": "1.0.0",
                    "sha256": artifact_sha,
                }
                existing_artifacts = projected.get("source_artifact_refs") or []
                if not isinstance(existing_artifacts, list):
                    raise ValueError("PlanningInput.source_artifact_refs must be a list")
                exact = next((
                    item for item in existing_artifacts
                    if isinstance(item, Mapping) and str(item.get("object_id") or "") == artifact_id
                ), None)
                if exact is not None and canonical_sha256(dict(exact)) != canonical_sha256(artifact_ref):
                    raise ValueError(f"FragmentRecord[{fragment_index}] source Artifact conflicts with its existing ObjectRef")
                if exact is None:
                    existing_artifacts.append(artifact_ref)
                    projected["source_artifact_refs"] = existing_artifacts
                atom_ids = fragment_value.get("atom_ids")
                atoms = fragment_value.get("atoms")
                record_atom_ids = [
                    str(atom.get("source_atom_id") or "")
                    for atom in atoms if isinstance(atom, Mapping)
                ] if isinstance(atoms, list) else []
                if (
                    not isinstance(atom_ids, list) or not atom_ids
                    or any(not str(item).strip() for item in atom_ids)
                    or len(set(map(str, atom_ids))) != len(atom_ids)
                    or len(record_atom_ids) != len(atoms)
                    or record_atom_ids != [str(item) for item in atom_ids]
                ):
                    raise ValueError(f"FragmentRecord[{fragment_index}] atom_ids must exactly preserve its unique, explicit atom record order")
                validated_records.append(fragment_value)
            if "fragment_records" in projection and canonical_sha256(projection["fragment_records"]) != canonical_sha256(validated_records):
                raise ValueError("multiple source resolutions provide conflicting FragmentRecord collections")
            projection["fragment_records"] = validated_records

        if leaf in {"coordination_complex_recipe", "coordination_recipe"}:
            if not isinstance(value, Mapping):
                raise ValueError("model_recipe.coordination_complex_recipe must be an explicit object")
            recipe_value = deepcopy(dict(value))
            if recipe_value.get("schema_version") != "1.0.0":
                raise ValueError("coordination_complex_recipe must use schema_version 1.0.0")
            schema_path = Path(__file__).resolve().parents[1] / "schemas" / "coordination_complex_recipe.schema.json"
            try:
                import jsonschema
                schema = json.loads(schema_path.read_text(encoding="utf-8"))
                errors = sorted(
                    jsonschema.Draft202012Validator(schema).iter_errors(recipe_value),
                    key=lambda error: (list(error.absolute_path), error.message),
                )
            except Exception as exc:
                raise ValueError(f"coordination_complex_recipe schema could not be validated: {type(exc).__name__}: {exc}") from exc
            if errors:
                first = errors[0]
                field = ".".join(str(part) for part in first.absolute_path) or "$"
                raise ValueError(f"coordination_complex_recipe.{field}: {first.message}")

            recipe_evidence_ids: set[str] = set()
            def collect_bound_evidence(item: Any) -> None:
                if isinstance(item, Mapping):
                    binding = item.get("evidence_binding")
                    if isinstance(binding, Mapping):
                        ids = binding.get("evidence_ref_ids")
                        if isinstance(ids, list):
                            recipe_evidence_ids.update(str(value) for value in ids if str(value))
                    for child in item.values():
                        collect_bound_evidence(child)
                elif isinstance(item, list):
                    for child in item:
                        collect_bound_evidence(child)
            collect_bound_evidence(recipe_value)
            if not recipe_evidence_ids:
                raise ValueError("coordination_complex_recipe must bind every scientific construction block to source EvidenceRefs")
            target_source_ids = (
                {str(item) for item in target_scope.get("source_evidence_ids", [])}
                if isinstance(target_scope, Mapping) else set()
            )
            missing_ids = sorted(recipe_evidence_ids - set(evidence_by_id))
            out_of_scope_ids = sorted(recipe_evidence_ids - target_source_ids) if target_scope is not None else []
            if missing_ids or out_of_scope_ids:
                raise ValueError(
                    "coordination_complex_recipe EvidenceBindings must resolve to unchanged EvidenceRefs "
                    f"owned by this frozen target; missing={missing_ids}, out_of_scope={out_of_scope_ids}"
                )

            geometry = recipe_value.get("geometry") or {}
            if isinstance(geometry, Mapping) and geometry.get("geometry_source") == "FRAGMENT_ASSEMBLY_SEED":
                seed = geometry.get("seed_structure")
                if not isinstance(seed, Mapping):
                    raise ValueError("FRAGMENT_ASSEMBLY_SEED requires an Artifact-backed seed_structure")
                artifact_id = str(seed.get("artifact_id") or "").strip()
                artifact_sha = str(seed.get("artifact_sha256") or "").lower()
                if not artifact_id or not re.fullmatch(r"[0-9a-f]{64}", artifact_sha):
                    raise ValueError("fragment seed must include its exact Data_analysis Artifact ID and SHA-256")
                if str(seed.get("sha256") or "").lower() != artifact_sha:
                    raise ValueError("fragment seed path SHA-256 and Data_analysis Artifact SHA-256 must match exactly")
                artifact_ref = {
                    "object_type": "DataAnalysisArtifact",
                    "object_id": artifact_id,
                    "schema_version": "1.0.0",
                    "sha256": artifact_sha,
                }
                existing_artifacts = projected.get("source_artifact_refs") or []
                if not isinstance(existing_artifacts, list):
                    raise ValueError("PlanningInput.source_artifact_refs must be a list")
                existing = next((
                    item for item in existing_artifacts
                    if isinstance(item, Mapping) and str(item.get("object_id") or "") == artifact_id
                ), None)
                if existing is not None and canonical_sha256(dict(existing)) != canonical_sha256(artifact_ref):
                    raise ValueError("fragment seed Artifact conflicts with its existing source ObjectRef")
                if existing is None:
                    existing_artifacts.append(artifact_ref)
                    projected["source_artifact_refs"] = existing_artifacts

            if (
                "coordination_complex_recipe" in projection
                and canonical_sha256(projection["coordination_complex_recipe"]) != canonical_sha256(recipe_value)
            ):
                raise ValueError("multiple source resolutions provide conflicting coordination_complex_recipe objects")
            projection["coordination_complex_recipe"] = recipe_value

        if leaf in {"fragment_assembly_recipe", "coordination_assembly_recipe"}:
            if not isinstance(value, Mapping) or not isinstance(value.get("fragments"), list) or not value.get("fragments"):
                raise ValueError("fragment_assembly_recipe must contain an explicit non-empty fragments list")
            if not isinstance(value.get("coordination_edges"), list) or not value.get("coordination_edges"):
                raise ValueError("fragment_assembly_recipe must contain explicit coordination_edges")
            if "fragment_assembly_recipe" in projection and canonical_sha256(projection["fragment_assembly_recipe"]) != canonical_sha256(value):
                raise ValueError("multiple source resolutions provide conflicting fragment assembly recipes")
            projection["fragment_assembly_recipe"] = deepcopy(dict(value))

    for group, records in projected_groups.items():
        current = projected.get(group)
        if not isinstance(current, list):
            current = []
        current.extend(records)
        projected[group] = current
    if target_scope is not None:
        target_scope["source_evidence_ids"] = sorted(set(map(str, target_scope["source_evidence_ids"])))
        projected["target_scope"] = target_scope
    projected["evidence_refs"] = refs
    return projected, projection

def filter_resolved_manifest_fields(
    manifest: Mapping[str, Any],
    *,
    source_resolutions: list[Mapping[str, Any]] | None = None,
    decision_overrides: list[Mapping[str, Any]] | None = None,
) -> tuple[dict, set[str]]:
    """Filter only explicitly source-resolved or user-approved field paths.

    This is deliberately exact-path scoped. Unrelated unresolved fields,
    diagnostics and Profile reconciliation entries remain untouched.
    """
    resolved_fields = {
        str(item.get("field_path"))
        for item in list(source_resolutions or []) + list(decision_overrides or [])
        if isinstance(item, Mapping) and item.get("field_path")
    }
    result = deepcopy(dict(manifest))
    if not resolved_fields:
        return result, resolved_fields
    field_aliases = ("field_path", "field", "path")
    for key in ("unresolved_definitions", "diagnostics",
                "unresolved_structured_fields", "profile_reconciliation"):
        result[key] = [
            item for item in manifest.get(key, [])
            if not isinstance(item, Mapping) or
            not any(str(item.get(field) or "") in resolved_fields for field in field_aliases)
        ]
    return result, resolved_fields


def _confirmed_manifest_research_questions(
    manifest_planning_input: Mapping[str, Any],
) -> list[str]:
    """Return unique source-backed research questions from confirmed Manifest claims.

    The Manifest adapter's normal field_claim shape stores its value/status/field
    in raw_value/claim_status/source_field. It must not be silently dropped merely
    because it does not use the legacy raw_claim wrapper. Every accepted claim is
    still required to bind exact Evidence IDs (and, for field claims, exact
    source locators) to the PlanningInput EvidenceRefs.
    """
    source_evidence = {
        str(item.get("evidence_id")): dict(item)
        for item in (manifest_planning_input.get("evidence_refs") or [])
        if isinstance(item, Mapping) and item.get("evidence_id")
    }
    confirmed_questions = []
    for record in manifest_planning_input.get("scientific_goals", []):
        if not isinstance(record, Mapping):
            continue
        raw_claim = record.get("raw_claim")
        raw_value = record.get("raw_value")
        source_path = str(record.get("source_manifest_path") or "").strip().casefold()
        record_kind = str(record.get("record_kind") or "")
        if isinstance(raw_claim, Mapping):
            field_name = str(raw_claim.get("field") or "").strip().casefold()
            claim_status = str(
                raw_claim.get("status") or record.get("claim_status") or ""
            ).strip().casefold()
            value = raw_claim.get("value")
            evidence_ids = raw_claim.get("evidence_ids") or record.get("evidence_ids") or []
        elif record_kind == "explicit_goal_field":
            field_name = source_path.split("[", 1)[0].split(".")[-1]
            claim_status = str(
                (raw_value.get("status") if isinstance(raw_value, Mapping) else None)
                or record.get("claim_status") or ""
            ).strip().casefold()
            value = (
                raw_value.get("value") if isinstance(raw_value, Mapping) and "value" in raw_value
                else raw_value
            )
            evidence_ids = record.get("evidence_ids") or (
                raw_value.get("evidence_ids") if isinstance(raw_value, Mapping) else []
            ) or []
        elif record_kind in {"field_claim", "owner_decision_record"}:
            field_name = str(
                record.get("source_field") or record.get("field_path") or ""
            ).strip().casefold()
            claim_status = str(record.get("claim_status") or "").strip().casefold()
            value = raw_value.get("value") if isinstance(raw_value, Mapping) and "value" in raw_value else raw_value
            evidence_ids = record.get("evidence_ids") or (
                raw_value.get("evidence_ids") if isinstance(raw_value, Mapping) else []
            ) or []
        else:
            continue

        field_leaf = field_name.rsplit(".", 1)[-1]
        if (
            field_leaf != "research_question"
            or claim_status not in {"user_confirmed", "confirmed"}
            or not isinstance(value, str) or not value.strip()
            or not isinstance(evidence_ids, list) or not evidence_ids
            or any(not isinstance(item, str) or not item for item in evidence_ids)
            or len(set(evidence_ids)) != len(evidence_ids)
            or not all(item in source_evidence for item in evidence_ids)
        ):
            continue

        if record_kind in {"field_claim", "owner_decision_record"}:
            # The adapter emits raw_claim for ordinary DOCX Claims, while
            # OwnerDecisionRecords use the record-level fields. Both shapes
            # must carry the same exact EvidenceRef locator and SHA custody.
            locator_rows = record.get("docx_locators")
            if not isinstance(locator_rows, list):
                continue
            actual_locators = {}
            malformed = False
            for row in locator_rows:
                if (
                    not isinstance(row, Mapping)
                    or not isinstance(row.get("evidence_id"), str)
                    or row["evidence_id"] in actual_locators
                    or not isinstance(row.get("locator"), Mapping)
                ):
                    malformed = True
                    break
                actual_locators[row["evidence_id"]] = dict(row["locator"])
            expected_locators = {
                evidence_id: dict(source_evidence[evidence_id].get("locator") or {})
                for evidence_id in evidence_ids
            }
            evidence_is_sha_bound = all(
                isinstance(source_evidence[evidence_id].get("source_type"), str)
                and bool(source_evidence[evidence_id].get("source_type"))
                and re.fullmatch(
                    r"[0-9a-f]{64}",
                    str(source_evidence[evidence_id].get("source_sha256") or "").lower(),
                )
                for evidence_id in evidence_ids
            )
            if (
                malformed or actual_locators != expected_locators
                or not evidence_is_sha_bound
                or any(
                    not locator.get("kind") or not locator.get("value")
                    for locator in expected_locators.values()
                )
            ):
                continue

        confirmed_questions.append(value.strip())
    return list(dict.fromkeys(confirmed_questions))



def _confirmed_source_resolution_research_questions(
    source_resolutions: Sequence[Mapping[str, Any]] | None,
    evidence_refs: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Accept only start-resolved questions attached to exact frozen EvidenceRefs."""
    from .bundle import canonical_sha256

    source_evidence = {
        str(item.get("evidence_id")): dict(item)
        for item in evidence_refs
        if isinstance(item, Mapping) and item.get("evidence_id")
    }
    confirmed: list[str] = []
    for resolution in source_resolutions or []:
        if not isinstance(resolution, Mapping):
            continue
        field_leaf = str(resolution.get("field_path") or "").strip().casefold().rsplit(".", 1)[-1]
        refs = resolution.get("source_evidence_refs")
        if field_leaf != "research_question" or not isinstance(refs, list) or not refs:
            continue
        matched = []
        for ref in refs:
            if not isinstance(ref, Mapping) or not ref.get("evidence_id"):
                matched = []
                break
            current = source_evidence.get(str(ref.get("evidence_id")))
            if current is None or canonical_sha256(dict(ref)) != canonical_sha256(current):
                matched = []
                break
            source_sha = str(current.get("source_sha256") or "").lower()
            locator = current.get("locator")
            if (
                not isinstance(current.get("source_type"), str) or not current.get("source_type")
                or not re.fullmatch(r"[0-9a-f]{64}", source_sha)
                or not isinstance(locator, Mapping)
                or not locator.get("kind") or not locator.get("value")
            ):
                matched = []
                break
            matched.append(current)
        value = resolution.get("value")
        if matched and isinstance(value, str) and value.strip():
            confirmed.append(value.strip())
    return list(dict.fromkeys(confirmed))

def plan_project_run(pipeline, run_id: str, *, profile_path: str | Path | None = None,
                     data_analysis_api=None, data_analysis_project_root: str | Path | None = None,
                     runtime_verified_version: str | None = None,
                     decision_overrides: list[Mapping[str, Any]] | None = None,
                     source_resolutions: list[Mapping[str, Any]] | None = None,
                     manifest_planning_input: Mapping[str, Any] | None = None,
                     model_recipe_planner_result: Mapping[str, Any] | None = None,
                     defer_model_generation: bool = False) -> dict:
    """Compile a deterministic bundle from one existing Project Run and its Project Profile."""
    info = pipeline.lifecycle.run_info(run_id)
    project_id = str(info["project_id"])
    manifest = pipeline.lifecycle.manifest(run_id)
    run_root = pipeline._run_root(run_id)
    profile, resolved_profile_path, profile_sha = _load_profile(project_id, run_root, profile_path)
    config = profile.get("scientific_planning") or profile.get("planning") or {}
    if not isinstance(config, Mapping):
        raise ValueError("Project Profile scientific_planning section must be an object")
    config = json.loads(json.dumps(dict(config), ensure_ascii=False))
    manifest_profile_conflicts = []
    if manifest_planning_input is not None:
        if manifest_planning_input.get("schema_version") != "manifest-planning-input/v1":
            raise ValueError("manifest planning adapter returned an unsupported schema_version")
        input_project = manifest_planning_input.get("project") or {}
        if (str(input_project.get("project_id") or "") != project_id
                or str(input_project.get("project_run_id") or "") != run_id):
            raise ValueError("manifest-planning-input Project/Project Run identity mismatch")
        input_manifest_sha = str((manifest_planning_input.get("provenance") or {}).get("manifest_sha256") or "")
        if input_manifest_sha.lower() != _sha(run_root / "manifest.json").lower():
            raise ValueError("manifest-planning-input SHA-256 does not match the retained Project Run Manifest")
        # Only a uniquely identified, explicitly user-confirmed research_question
        # may fill the existing Intent contract. Other high-level records remain
        # intact in manifest_planning_input for Task 2; prose is never reinterpreted.
        confirmed_questions = _confirmed_manifest_research_questions(manifest_planning_input)
        confirmed_questions.extend(
            _confirmed_source_resolution_research_questions(
                source_resolutions,
                manifest_planning_input.get("evidence_refs") or [],
            )
        )
        distinct_questions = list(dict.fromkeys(confirmed_questions))
        intent_config = config.setdefault("intent", {})
        if not isinstance(intent_config, dict):
            raise ValueError("scientific_planning.intent must be an object")
        existing_question = intent_config.get("research_question")
        if len(distinct_questions) == 1:
            proposed_question = distinct_questions[0]
            if existing_question in (None, ""):
                intent_config["research_question"] = proposed_question
            elif str(existing_question).strip() != proposed_question:
                manifest_profile_conflicts.append(evidence_gap(
                    "MANIFEST_PROFILE_CONFLICT", "scientific_planning.intent.research_question",
                    "The explicitly confirmed Manifest research_question differs from the retained Project Profile value; neither source was silently preferred.",
                    "Reconcile the Manifest and Project Profile through the existing source-resolution / decision process.",
                    list(manifest_planning_input.get("evidence_refs") or []),
                ))
        elif len(distinct_questions) > 1:
            manifest_profile_conflicts.append(evidence_gap(
                "MANIFEST_GOAL_AMBIGUOUS", "manifest_planning_input.scientific_goals",
                "Multiple distinct user-confirmed research_question claims are present; the adapter did not choose one.",
                "Resolve the conflicting confirmed research questions before treating one as the project Intent.",
                list(manifest_planning_input.get("evidence_refs") or []),
            ))
    approved_decision_objects = []
    for override in decision_overrides or []:
        if not isinstance(override, Mapping):
            raise TypeError("decision_overrides must contain objects")
        field_path = str(override.get("field_path") or "")
        section, tokens = _route_scientific_field_path(field_path)
        if not tokens or any(not token or token.startswith("_") for token in tokens):
            raise ValueError(f"unsupported approved scientific field path: {field_path!r}")
        target_cfg = config.setdefault(section, {})
        if not isinstance(target_cfg, dict):
            raise ValueError(f"scientific_planning.{section} must be an object before an approved override")
        cursor = target_cfg
        for token in tokens[:-1]:
            child = cursor.setdefault(token, {})
            if not isinstance(child, dict):
                raise ValueError(f"approved field path collides with a non-object: {field_path}")
            cursor = child
        cursor[tokens[-1]] = override.get("value")
        decision_id = str(override.get("decision_id") or "")
        decision_record_id = str(override.get("decision_record_id") or "")
        dossier_sha = str(override.get("dossier_sha256") or "")
        if not decision_id or not decision_record_id or len(dossier_sha) != 64:
            raise ValueError("approved override lacks its persisted DecisionRecord and dossier SHA-256")
        approval_sha = canonical_sha256(dict(override))
        approved_decision_objects.append({
            "decision_id": decision_id, "subject": field_path,
            "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
            "status": "APPROVED_BY_USER", "selected_value": override.get("value"),
            "source_evidence_refs": list(override.get("source_evidence_refs") or []),
            "policy_ref": None, "applicable_scope": f"Project Run revision {run_id}",
            "candidates": [], "excluded_candidates": [], "assumptions": [],
            "uncertainties": ["User selected this option after reviewing the persisted literature Decision Dossier."],
            "requires_user_approval": False,
            "approval_ref": {"object_type": "DecisionRecord", "object_id": decision_record_id,
                             "schema_version": "1.0", "sha256": approval_sha},
            "missing_information": [],
            "minimum_questions": [],
        })
    source_resolution_objects = []
    source_resolved_fields = set()
    for resolution in source_resolutions or []:
        if not isinstance(resolution, Mapping):
            raise TypeError("source_resolutions must contain objects")
        field_path = str(resolution.get("field_path") or "")
        issue_id = str(resolution.get("issue_id") or "")
        if not field_path or not issue_id or not isinstance(resolution.get("source_evidence_refs"), list):
            raise ValueError("source resolution lacks issue_id, field_path or evidence references")
        source_resolved_fields.add(field_path)
        try:
            section, tokens = _route_scientific_field_path(field_path)
        except ValueError:
            section, tokens = "", []
        if tokens and not any("[" in token or "]" in token for token in tokens):
            target_cfg = config.setdefault(section, {})
            if not isinstance(target_cfg, dict):
                raise ValueError(f"scientific_planning.{section} must be an object before applying a source resolution")
            cursor = target_cfg
            for token in tokens[:-1]:
                child = cursor.setdefault(token, {})
                if not isinstance(child, dict):
                    raise ValueError(f"source resolution path collides with a non-object: {field_path}")
                cursor = child
            cursor[tokens[-1]] = resolution.get("value")
        source_resolution_objects.append(dict(resolution))
    planning_manifest, resolved_fields = filter_resolved_manifest_fields(
        manifest, source_resolutions=source_resolutions,
        decision_overrides=decision_overrides,
    )

    if runtime_verified_version is not None:
        if not isinstance(runtime_verified_version, str):
            raise TypeError("runtime_verified_version must be supplied as an independent version string")
        runtime_verified_version = runtime_verified_version.strip() or None
    refs = evidence_refs(manifest)
    if manifest_planning_input is not None:
        supplied_refs = manifest_planning_input.get("evidence_refs")
        if not isinstance(supplied_refs, list):
            raise ValueError("manifest-planning-input evidence_refs must be a list")
        confirmed_ids = {
            str(evidence_id)
            for confirmation in manifest.get("confirmations", [])
            if isinstance(confirmation, Mapping)
            for evidence_id in confirmation.get("evidence_ids", [])
        }
        # Only evidence IDs explicitly confirmed in the retained Manifest feed
        # the existing Planning object provenance. Task 2 still receives the
        # full lossless adapter result, including unconfirmed source records.
        confirmed_refs = [
            dict(item) for item in supplied_refs
            if isinstance(item, Mapping) and str(item.get("evidence_id") or "") in confirmed_ids
        ]
        for item in confirmed_refs:
            validate_object(item, "EvidenceRef")
        if confirmed_refs:
            refs = confirmed_refs
    profile_ref = _profile_evidence_ref(resolved_profile_path, profile_sha, project_id)
    all_refs = list(refs) + ([profile_ref] if profile_ref else [])
    known_ref_ids = {str(x.get("evidence_id")) for x in all_refs}
    for source_group in (source_resolutions or [], decision_overrides or []):
        for record in source_group:
            for evidence_ref in record.get("source_evidence_refs", []):
                if not isinstance(evidence_ref, Mapping):
                    raise TypeError("decision/source resolution EvidenceRef must be an object")
                evidence_id = str(evidence_ref.get("evidence_id") or "")
                source_sha = str(evidence_ref.get("source_sha256") or "")
                locator = evidence_ref.get("locator") or {}
                if (not evidence_id or not re.fullmatch(r"[0-9a-fA-F]{64}", source_sha)
                        or not isinstance(locator, Mapping) or not locator.get("kind") or not locator.get("value")):
                    raise ValueError("decision/source resolution EvidenceRef lacks ID, SHA-256 or precise locator")
                if evidence_id not in known_ref_ids:
                    all_refs.append(dict(evidence_ref))
                    known_ref_ids.add(evidence_id)
    resource_cfg_for_ref = (config.get("execution") or {}).get("resource_profile") or {}
    resource_source_ref = str(resource_cfg_for_ref.get("source_ref") or "")
    if resource_source_ref:
        all_refs.append({
            "evidence_id": resource_source_ref, "source_type": "approved_policy",
            "source_uri": resolved_profile_path, "source_sha256": profile_sha,
            "locator": {"kind": "file", "value": f"{project_id}:resource_profile"},
            "scope": f"Explicit resource allocation profile in {project_id} Project Profile",
        })

    # Same-input planning is a deterministic read of the existing immutable bundle.
    # Any changed Manifest/Profile/config/Artifact requires a new Project Run.
    generate_stage = pipeline.lifecycle.stage(run_id, "MODEL_GENERATE")
    fingerprint_payload = {
        "project_run_id": run_id,
        "manifest_file_sha256": _sha(run_root / "manifest.json"),
        "project_profile_sha256": profile_sha,
        "planning_config": config,
    }
    if decision_overrides:
        fingerprint_payload["approved_decision_overrides"] = list(decision_overrides)
    if source_resolutions:
        fingerprint_payload["source_resolutions"] = list(source_resolutions)
    if manifest_planning_input is not None:
        fingerprint_payload["manifest_planning_input_sha256"] = canonical_sha256(manifest_planning_input)
    if model_recipe_planner_result is not None:
        fingerprint_payload["model_recipe_planner_result_sha256"] = canonical_sha256(model_recipe_planner_result)
    # Preserve old same-input fingerprints when there is no external runtime
    # observation; a supplied observation becomes part of this frozen input.
    if runtime_verified_version is not None:
        fingerprint_payload["runtime_verified_version"] = runtime_verified_version
    input_fingerprint = canonical_sha256(fingerprint_payload)
    if generate_stage["status"] != "PENDING":
        outputs = generate_stage.get("outputs") or {}
        bundle_path = outputs.get("planning_bundle_path")
        context_path = outputs.get("planner_context_path")
        # Some target-scoped executor paths persist the bundle but omit the
        # context path from stage outputs. Recover the immutable sibling file
        # in place; never create a second Planning Core version.
        if not context_path and bundle_path:
            sibling_context = Path(str(bundle_path)).expanduser().parent / "planner_context.json"
            if sibling_context.is_file() and not sibling_context.is_symlink():
                context_path = str(sibling_context)
        if not bundle_path or not context_path or not Path(bundle_path).is_file() or not Path(context_path).is_file():
            raise RuntimeError("existing Planning Core state is incomplete; refusing to create a second version")
        existing_bundle = json.loads(Path(bundle_path).read_text(encoding="utf-8"))
        existing_context = json.loads(Path(context_path).read_text(encoding="utf-8"))
        if existing_context.get("input_fingerprint") != input_fingerprint:
            raise FileExistsError(
                "Manifest, Project Profile or planning input changed after this Project Run's Planning Bundle was created; "
                "start a new Project Run instead of replacing a frozen planning object"
            )
        prior_artifact = existing_context.get("artifact_ref") or {}
        prior_structure = existing_context.get("structure_path")
        if prior_artifact and prior_structure:
            structure_file = Path(prior_structure)
            if not structure_file.is_file() or _sha(structure_file).lower() != str(prior_artifact.get("sha256", "")).lower():
                raise ValueError("the structure Artifact bytes changed after Planning Bundle creation")
        calculation_outputs = pipeline.lifecycle.stage(run_id, "CALCULATION_PLAN").get("outputs") or {}
        missing = existing_bundle.get("planning_metadata", {}).get("missing_items", [])
        method = existing_bundle.get("method_plan") or {}
        execution = existing_bundle.get("execution_plan") or {}
        qc = existing_bundle.get("qc_plan") or {}
        planning_directory = str(Path(bundle_path).parent)
        return {
            "project_run_id": run_id, "bundle_id": existing_bundle.get("bundle_id"),
            "planning_status": existing_bundle["planning_metadata"]["planning_status"],
            "candidate_id": outputs.get("candidate_id"),
            "bundle_sha256": existing_bundle["planning_metadata"]["object_sha256"],
            "planning_directory": planning_directory,
            "files": {name: str(Path(planning_directory) / name) for name in (
                "scientific_intent.json", "research_plan.json", "model_recipe.json",
                "method_plan.json", "execution_plan.json", "qc_plan.json",
                "planning_bundle.json", "planning_index.json", "planner_context.json",
                "dft_method_selection_report.json",
            ) if (Path(planning_directory) / name).is_file()},
            "missing_items": missing,
            "questions": [item["minimum_question"] for item in missing],
            "model_plugin_status": (existing_context.get("model_plugin_result") or {}).get("status"),
            "workflow_created": bool(calculation_outputs.get("workflow_run_id")),
            "calculation_plan_created": bool(calculation_outputs.get("plan_sha256")),
            "method_status": method["planning_metadata"]["planning_status"],
            "execution_status": execution["planning_metadata"]["planning_status"],
            "resource_profile_status": (execution.get("resource_profile") or {}).get("status"),
            "qc_status": qc["planning_metadata"]["planning_status"],
            "idempotent_reuse": True,
        }

    intent, intent_gaps = compile_intent(project_id, planning_manifest, config, all_refs)
    research_config = config.get("research_plan") or {}
    research_dependencies = (
        research_config.get("dependencies", {})
        if isinstance(research_config, Mapping) else {}
    )
    research = build_research_plan(
        intent, intent_gaps, dependencies=research_dependencies,
        approved_decisions=approved_decision_objects,
        source_resolutions=source_resolution_objects,
    )
    upstream = {
        "scientific_intent": intent["planning_metadata"]["object_sha256"],
        "research_plan": research["planning_metadata"]["object_sha256"],
    }

    downstream_statuses = [
        pipeline.lifecycle.stage(run_id, stage)["status"]
        for stage in ("MODEL_GENERATE", "MODEL_VALIDATE", "MODEL_REVIEW", "MODEL_APPROVAL",
                      "MODEL_ARTIFACT_FREEZE", "CALCULATION_PLAN", "WORKFLOW_EXECUTION", "RESULT_DELIVERY")
    ]
    if any(value not in {"PENDING", "BLOCKED"} for value in downstream_statuses):
        raise RuntimeError("Scientific planning is immutable after model approval or any downstream stage starts")

    review_complete = pipeline.lifecycle.stage(run_id, "EVIDENCE_REVIEW")["status"] == "COMPLETED"
    readiness_gaps = list(intent_gaps) + list(manifest_profile_conflicts)
    if not review_complete:
        readiness_gaps.append(evidence_gap(
            "EVIDENCE_REVIEW_INCOMPLETE", "project_run.EVIDENCE_REVIEW",
            "Scientific planning must consume a confirmed Manifest, not unreviewed extracted claims.",
            "Complete explicit evidence confirmation for this Project Run.", all_refs,
        ))

    model_config = config.get("model") or {}
    model_type_token = str(model_config.get("model_type") or "").upper()
    if model_type_token in {"INTERFACE", "IMPLICIT_SOLVATION_CONTEXT"}:
        route_label = "interface" if model_type_token == "INTERFACE" else "implicit solvation"
        unsupported_route = MODEL_PLUGIN_REGISTRY.route(route_label)
        if plugin_capability_status(unsupported_route) == "UNSUPPORTED":
            readiness_gaps.append(evidence_gap(
                "MODEL_FAMILY_UNSUPPORTED", "model.model_type",
                str(unsupported_route.get("reason") or f"{route_label} is not implemented by the current structure plugin layer."),
                "Choose a currently supported model family or keep the work as a documented research plan.", all_refs,
            ))
    structure_mapping = None
    structure_path = None
    artifact_ref = None
    model_plugin_result = None
    plugin_config = config.get("structure_plugin") or {}
    operation = plugin_config.get("operation") if isinstance(plugin_config, Mapping) else None
    model_type_token = str(model_config.get("model_type") or "").upper()
    # Existing registered Artifact loading uses ASE directly and must not be
    # blocked by optional RDKit/pymatgen construction dependencies.
    # Route checks apply to an explicitly requested construction operation,
    # plus model families the current registry explicitly marks unsupported.
    route_labels = {
        "INTERFACE": "interface",
        "IMPLICIT_SOLVATION_CONTEXT": "implicit solvation",
        "EXPLICIT_SOLVENT": "explicit solvation",
        "TRANSITION_STATE_PATH": "transition-state initial path",
        "CRYSTAL": "crystal/supercell",
        "SURFACE": "slab/surface",
        "SLAB": "slab/surface",
        "ADSORPTION": "adsorption",
        "CONFORMER": "molecule/conformer",
        "MOLECULE": "molecule/conformer",
    }
    route_label = str((plugin_config or {}).get("route_type") or route_labels.get(model_type_token) or "")
    if operation == "load_structure_model":
        model_route_status = "READY"
    elif operation or model_type_token in {"INTERFACE", "IMPLICIT_SOLVATION_CONTEXT"}:
        model_route = structure_route(route_label)
        model_route_status = plugin_capability_status(model_route)
        if model_route_status == "UNSUPPORTED":
            readiness_gaps.append(evidence_gap(
                "MODEL_FAMILY_UNSUPPORTED", "model.model_type",
                str(model_route.get("reason") or f"The structure plugin route {route_label!r} is unsupported."),
                "Choose a currently supported model family or keep the work as a documented research plan.",
                all_refs,
            ))
    else:
        model_route_status = "READY"
    if operation and review_complete and model_recipe_planner_result is None:
        plugin_config = dict(config.get("structure_plugin") or {})
        if operation == "load_structure_model":
            route_status = "READY"
        else:
            model_route = structure_route(route_label)
            route_status = plugin_capability_status(model_route)
        plugin_out = run_root / "structures" / str(plugin_config.get("output_name") or "generated")
        args = dict(plugin_config.get("arguments") or {})
        if data_analysis_api is not None and data_analysis_project_root:
            registry_root = str(data_analysis_project_root)
        else:
            registry_root = str(run_root / "model_candidates")
        model_plugin_result = MODEL_PLUGIN_REGISTRY.invoke(str(operation), args, plugin_out)
        raw_status = str(model_plugin_result.get("status") or "").upper()
        if raw_status in {"NEEDS_DECISION", "BLOCKED"}:
            readiness_gaps.append(evidence_gap(
                "STRUCTURE_PLUGIN_NEEDS_DECISION", "model.structure_plugin",
                "; ".join(model_plugin_result.get("decision_required", model_plugin_result.get("errors", []))),
                "Supply only the missing explicit structure recipe inputs reported by the plugin.",
                all_refs,
            ))
        elif raw_status.startswith("UNSUPPORTED"):
            route_status = "UNSUPPORTED"
        elif route_status == "UNSUPPORTED":
            readiness_gaps.append(evidence_gap(
                "STRUCTURE_PLUGIN_UNSUPPORTED", "model.structure_plugin.operation",
                "The selected model route is explicitly unsupported by the available plugin registry.",
                "Choose a supported model plugin or defer this model family.", all_refs,
            ))
        # Packmol and IDPP report a primary artifact but keep their raw status labels.
        artifacts = model_plugin_result.get("artifacts") or []
        primary = next((item for item in artifacts if str(item.get("path", "")).endswith((".extxyz", ".xyz", ".pdb"))), None)
        if primary:
            artifact_path = Path(primary["path"])
            if not artifact_path.is_absolute():
                artifact_path = plugin_out / artifact_path
            if artifact_path.is_file():
                artifact_sha = _sha(artifact_path)
                source_ids = []
                plugin_recipe = args.get("recipe") if isinstance(args.get("recipe"), Mapping) else {}
                source_candidates = [
                    args.get("solute"), args.get("initial_structure"), args.get("final_structure"),
                    plugin_recipe.get("solute"), *(plugin_recipe.get("solvents") or []),
                ]
                for source_value in source_candidates:
                    if isinstance(source_value, Mapping) and source_value.get("artifact_id"):
                        source_ids.append(str(source_value["artifact_id"]))
                if data_analysis_api is not None:
                    registered = data_analysis_api.register_derived_artifact(
                        registry_root, str(artifact_path), source_artifact_ids=source_ids,
                        format_id="extxyz", provenance={
                            "plugin": operation, "plugin_status": raw_status,
                            "not_equilibrated": model_plugin_result.get("equilibration_status") == "PACKED_NOT_EQUILIBRATED",
                            "not_transition_state": raw_status == "INITIAL_PATH_READY_FOR_REVIEW",
                        },
                    )
                    if str(registered.get("sha256", "")).lower() != artifact_sha.lower() or not registered.get("artifact_id"):
                        raise ValueError("Data_analysis registration did not preserve the generated structure Artifact SHA")
                    structure_ref = {"artifact_id": str(registered["artifact_id"]), "sha256": artifact_sha}
                    resolved_path = Path(data_analysis_api.resolve_artifact_path(registry_root, structure_ref["artifact_id"])).resolve(strict=True)
                    if _sha(resolved_path) != artifact_sha:
                        raise ValueError("resolved generated Artifact bytes failed SHA-256 verification")
                    structure_path = str(resolved_path)
                    artifact_ref = {"artifact_id": structure_ref["artifact_id"], "sha256": artifact_sha,
                                    "artifact_sha256": artifact_sha, "source_system": "Data_analysis",
                                    "verified": True, "uri": resolved_path.as_uri()}
                    structure_mapping = MODEL_PLUGIN_REGISTRY.invoke(
                        "load_structure_model",
                        {"source": {
                            "path": str(resolved_path), "sha256": artifact_sha,
                            "artifact_id": structure_ref["artifact_id"], "artifact_sha256": artifact_sha,
                        }},
                    )
                    structure_mapping.setdefault("source", {}).update({
                        "artifact_id": structure_ref["artifact_id"], "artifact_sha256": artifact_sha,
                        "path": str(resolved_path), "sha256": artifact_sha,
                    })
                else:
                    readiness_gaps.append(evidence_gap(
                        "DATA_ANALYSIS_ARTIFACT_REGISTRATION_REQUIRED", "model.structure_plugin.artifact",
                        "Generated structures must be registered and hash-verified by the existing Data_analysis Artifact API.",
                        "Configure the existing Data_analysis integration to register this generated structure.", all_refs,
                    ))
        # IDPP is a reviewable initial path only. Capability routing below
        # retains PLANNABLE_ONLY; it never becomes an executable NEB task.
    elif not operation and review_complete and model_recipe_planner_result is None:
        structure_mapping, structure_path, artifact_ref, structure_gaps = _resolve_structure(
            model_config, data_analysis_api, run_root, data_analysis_project_root,
        )
        readiness_gaps.extend(structure_gaps)
    elif not review_complete:
        readiness_gaps.append(evidence_gap(
            "EVIDENCE_REVIEW_INCOMPLETE", "project_run.EVIDENCE_REVIEW",
            "Structure loading/construction is not allowed before Manifest evidence confirmation is complete.",
            "Complete the Project Run Evidence Review before creating or loading a model structure.",
            all_refs,
        ))

    if artifact_ref:
        artifact_evidence_id = "artifact-" + str(artifact_ref["sha256"])[:16]
        if not any(item.get("evidence_id") == artifact_evidence_id for item in all_refs):
            all_refs.append({
                "evidence_id": artifact_evidence_id,
                "source_type": "artifact",
                "source_uri": str(structure_path or ""),
                "source_sha256": str(artifact_ref["sha256"]),
                "locator": {"kind": "file", "value": artifact_evidence_id},
                "scope": "hash-verified Data_analysis structure Artifact",
            })
    if model_recipe_planner_result is not None:
        planner_status = str(model_recipe_planner_result.get("status") or "").upper()
        allowed_planner_statuses = {
            "READY", "DECISION_REQUIRED", "IMPLEMENTATION_GAP",
            "TOOL_UNAVAILABLE", "BLOCKED", "PLANNABLE_WITH_UNRESOLVED_CANDIDATES",
        }
        if planner_status not in allowed_planner_statuses:
            raise ValueError(f"model recipe planner returned unknown status: {planner_status!r}")
        supplied_recipe = model_recipe_planner_result.get("model_recipe")
        if supplied_recipe is not None:
            if not isinstance(supplied_recipe, Mapping):
                raise TypeError("model recipe planner model_recipe must be a Mapping or None")
            model_recipe = dict(supplied_recipe)
            if not isinstance(model_recipe.get("planning_metadata"), Mapping):
                recipe_status = str(model_recipe.get("status") or ("READY_FOR_REVIEW" if planner_status == "READY" else "BLOCKED"))
                model_recipe = seal_object(
                    {key: value for key, value in model_recipe.items() if key != "planning_metadata"},
                    object_type="ModelRecipe", id_field="recipe_id", prefix="model",
                    status=recipe_status,
                    source_evidence_refs=list(model_recipe.get("source_evidence_refs") or all_refs),
                    upstream_sha256s=upstream,
                    selection_records=list(model_recipe.get("decision_records") or []),
                    missing_items=list(model_recipe.get("evidence_gaps") or []),
                )
            validate_object(model_recipe, "ModelRecipe")
            model_gaps = list(model_recipe.get("evidence_gaps") or [])
        else:
            # The existing compiler creates a schema-valid BLOCKED placeholder with
            # explicit missing-field gaps. It is never treated as a selected model.
            model_recipe, model_gaps = compile_model_recipe(config, None, all_refs, upstream)
            # Task 2 can legitimately return no executable ModelRecipe while a
            # model-family decision is pending. Carry its independent canonical
            # DecisionRecord list into this run-owned, hash-protected placeholder.
            canonical_decisions = model_recipe_planner_result.get("decision_records") or []
            if not isinstance(canonical_decisions, list):
                raise ValueError("Task 2 canonical decision_records must be a list")
            decision_index = {}
            for decision_record in canonical_decisions:
                if not isinstance(decision_record, Mapping):
                    raise ValueError("Task 2 canonical DecisionRecord is malformed")
                decision_id = decision_record.get("decision_id")
                if (not isinstance(decision_id, str) or not decision_id.strip()
                        or decision_id != decision_id.strip()):
                    raise ValueError("Task 2 canonical DecisionRecord has an invalid decision_id")
                if decision_id in decision_index:
                    raise ValueError("Task 2 canonical DecisionRecord decision_id is duplicated")
                validate_object(decision_record, "DecisionRecord")
                decision_index[decision_id] = dict(decision_record)
            proposal_ids = []
            for proposal in model_recipe_planner_result.get("decision_proposals") or []:
                if not isinstance(proposal, Mapping):
                    raise ValueError("Task 2 decision proposal is malformed")
                proposal_id = proposal.get("decision_id")
                if not isinstance(proposal_id, str) or not proposal_id.strip():
                    raise ValueError("Task 2 decision proposal has no decision_id")
                proposal_ids.append(proposal_id)
                canonical_record = decision_index.get(proposal_id)
                attached_record = proposal.get("decision_record")
                if (not isinstance(canonical_record, Mapping)
                        or not isinstance(attached_record, Mapping)
                        or canonical_sha256(canonical_record) != canonical_sha256(attached_record)):
                    raise ValueError("Task 2 proposal does not match its canonical DecisionRecord")
            if len(proposal_ids) != len(set(proposal_ids)):
                raise ValueError("Task 2 decision proposal decision_id is duplicated")
            model_recipe_body = {
                key: value for key, value in model_recipe.items() if key != "planning_metadata"
            }
            model_recipe_body["decision_records"] = list(decision_index.values())
            model_recipe_body["status"] = "DRAFT" if proposal_ids else "BLOCKED"
            model_recipe = seal_object(
                model_recipe_body,
                object_type="ModelRecipe", id_field="recipe_id", prefix="model",
                status=model_recipe_body["status"], source_evidence_refs=all_refs,
                upstream_sha256s=upstream,
                selection_records=list(decision_index.values()), missing_items=list(model_gaps),
            )
            validate_object(model_recipe, "ModelRecipe")
        for item in model_recipe_planner_result.get("evidence_gaps") or []:
            if isinstance(item, Mapping) and item not in model_gaps:
                model_gaps.append(dict(item))
        for item in model_recipe_planner_result.get("implementation_gaps") or []:
            detail = item.get("message") or item.get("reason") or json.dumps(dict(item), ensure_ascii=False)
            readiness_gaps.append(evidence_gap(
                "MODEL_RECIPE_IMPLEMENTATION_GAP", str(item.get("capability") or item.get("component") or "model_recipe_planner"),
                str(detail),
                "Complete the named reusable implementation/tool capability; do not ask the user to decide a scientific fact.",
                all_refs,
            ))
        readiness_gaps.extend(item for item in model_gaps if isinstance(item, Mapping) and item not in readiness_gaps)
    elif structure_mapping is not None:
        model_recipe, model_gaps = compile_model_recipe(
        config, structure_mapping, all_refs, upstream, plugin_result=model_plugin_result,
    )
    else:
        model_recipe, model_gaps = compile_model_recipe(config, None, all_refs, upstream)
    if artifact_ref:
        raw_cell = structure_mapping.get("cell_angstrom")
        cell_parameters = None
        try:
            from ase.cell import Cell
            parameters = Cell(raw_cell).cellpar()
            if all(float(value) > 0 for value in parameters[:3]):
                cell_parameters = {
                    "a": float(parameters[0]), "b": float(parameters[1]), "c": float(parameters[2]),
                    "alpha": float(parameters[3]), "beta": float(parameters[4]), "gamma": float(parameters[5]),
                }
        except Exception:
            cell_parameters = None
        model_recipe["validation_contract"] = {
            **dict(model_recipe.get("validation_contract") or {}),
            "status": "SOURCE_STRUCTURE_HASH_VERIFIED",
            "artifact_ref": artifact_ref,
            "atom_count": structure_mapping.get("atom_count") if structure_mapping else None,
            "plugin_status": (model_plugin_result or {}).get("status") or "STRUCTURE_LOADED",
            "equilibration_status": (model_plugin_result or {}).get("equilibration_status"),
            "cell": cell_parameters,
            "cell_source_ref": "artifact-" + str(artifact_ref["sha256"])[:16],
            "scientific_model_acceptance": "REQUIRES_EXPLICIT_USER_APPROVAL",
        }
        prior_metadata = model_recipe["planning_metadata"]
        model_recipe = seal_object(
            model_recipe, object_type="ModelRecipe", id_field="recipe_id", prefix="model",
            status=prior_metadata["planning_status"],
            source_evidence_refs=prior_metadata["source_evidence_refs"],
            upstream_sha256s=prior_metadata["upstream_sha256s"],
            selection_records=prior_metadata["selection_records"],
            missing_items=prior_metadata["missing_items"],
        )
    readiness_gaps.extend(model_gaps)
    model_status = (
        "READY" if model_recipe_planner_result is not None
        and str(model_recipe_planner_result.get("status") or "").upper() == "READY"
        and model_recipe_planner_result.get("model_recipe") is not None
        else ("BLOCKED" if model_gaps or not artifact_ref else "READY")
    )

    method_config = dict(config.get("method") or {})
    task_type = str(method_config.get("task_type") or config.get("task_type") or "")
    dft_profile_config = method_config.get("dft_profile", config.get("dft_profile", {}))
    if not isinstance(dft_profile_config, Mapping):
        raise ValueError("method.dft_profile must be an object")
    declared_engine = str(
        method_config.get("engine") or config.get("engine")
        or ("cp2k" if dft_profile_config else "")
    ).casefold()
    # Reuse the existing Literature Decision Dossier approval path. The
    # approved override already binds a persisted DecisionRecord ID/SHA; it
    # must not be replaced by an ad-hoc profile approval channel.
    def _dft_decision_field(item: Mapping[str, Any]) -> str:
        field_path = str(item.get("subject") or "")
        return field_path.removeprefix("scientific_planning.")
    dft_profile_override = next((
        item for item in approved_decision_objects
        if _dft_decision_field(item) == "method.dft_profile"
        and item.get("status") == "APPROVED_BY_USER"
        and isinstance(item.get("selected_value"), Mapping)
    ), None)
    if dft_profile_override is not None:
        dft_profile_config = {
            **dict(dft_profile_config),
            **deepcopy(dict(dft_profile_override["selected_value"])),
        }
    dft_project_overrides = [
        item for item in approved_decision_objects
        if _dft_decision_field(item).startswith(
            "method.dft_profile.project_overrides."
        ) and item.get("status") == "APPROVED_BY_USER"
    ]
    explicit_family = str(dft_profile_config.get("system_family") or "").strip() or None
    if explicit_family is None:
        selected_families = dft_profile_config.get("system_families")
        if isinstance(selected_families, list) and len(selected_families) == 1:
            explicit_family = str(selected_families[0])
    inferred_family = infer_system_family(config.get("model"), structure_mapping)
    dft_system_family = explicit_family or inferred_family
    profile_approval = (
        dft_profile_config.get("profile_approval")
        if isinstance(dft_profile_config.get("profile_approval"), Mapping) else None
    )
    if profile_approval is None and dft_profile_override is not None:
        selected_profile = dft_profile_override["selected_value"]
        profile_approval = {
            "approved": True,
            "profile_id": selected_profile.get("profile_id"),
            "profile_sha256": selected_profile.get("profile_sha256"),
            "decision_status": "APPROVED_BY_USER",
            "approval_ref": deepcopy(dft_profile_override.get("approval_ref")),
        }
    override_approval = (
        dft_profile_config.get("override_approval")
        if isinstance(dft_profile_config.get("override_approval"), Mapping) else None
    )
    if override_approval is None and dft_project_overrides:
        field_approvals = {}
        for item in dft_project_overrides:
            path = _dft_decision_field(item)
            field = path.removeprefix("method.dft_profile.project_overrides.")
            if not field:
                continue
            field_approvals[field] = {
                "approved": True,
                "value": deepcopy(item.get("selected_value")),
                "decision_status": "APPROVED_BY_USER",
                "approval_ref": deepcopy(item.get("approval_ref")),
            }
        if field_approvals:
            override_approval = {"field_approvals": field_approvals}
    dft_resolution = {
        "status": "NOT_REQUESTED", "system_family": dft_system_family,
        "calculation_task": None, "method_sources": [],
        "source_evidence_refs": [], "decision_record": None,
        "plan_metadata": None,
        "report": {"status": "NOT_REQUESTED",
                   "note": "DFT profile lookup is only active for CP2K method planning."},
    }
    if declared_engine == "cp2k":
        dft_resolution = resolve_dft_configuration(
            profile_id=(str(dft_profile_config.get("profile_id"))
                        if dft_profile_config.get("profile_id") else None),
            system_family=dft_system_family,
            calculation_task=task_type,
            project_overrides=(dft_profile_config.get("project_overrides")
                               if isinstance(dft_profile_config.get("project_overrides"), Mapping) else {}),
            override_approval=override_approval,
            profile_approval=profile_approval,
            available_evidence_ids=[str(item.get("evidence_id")) for item in all_refs
                                    if isinstance(item, Mapping) and item.get("evidence_id")],
        )
        for reference in dft_resolution.get("source_evidence_refs", []):
            if not isinstance(reference, Mapping):
                raise TypeError("DFT profile resolver returned a malformed EvidenceRef")
            validate_object(dict(reference), "EvidenceRef")
            evidence_id = str(reference.get("evidence_id") or "")
            if evidence_id and evidence_id not in {str(item.get("evidence_id")) for item in all_refs}:
                all_refs.append(dict(reference))
        decision = dft_resolution.get("decision_record")
        if isinstance(decision, Mapping):
            decision = deepcopy(dict(decision))
            # Retain the exact source references supplied with the approved
            # Dossier decision, in addition to the pinned upstream profile refs.
            decision_refs = list(decision.get("source_evidence_refs") or [])
            decision_ids = {str(item.get("evidence_id")) for item in decision_refs}
            approval_evidence_refs = []
            approved_dft_decisions = (
                [dft_profile_override] if isinstance(dft_profile_override, Mapping) else []
            ) + list(dft_project_overrides)
            for approved_dft_decision in approved_dft_decisions:
                if isinstance(approved_dft_decision, Mapping):
                    approval_evidence_refs.extend(
                        approved_dft_decision.get("source_evidence_refs", [])
                    )
            for reference in approval_evidence_refs:
                if isinstance(reference, Mapping):
                    evidence_id = str(reference.get("evidence_id") or "")
                    if evidence_id and evidence_id not in decision_ids:
                        decision_refs.append(dict(reference))
                        decision_ids.add(evidence_id)
            for reference in all_refs:
                if str(reference.get("evidence_id") or "") in {
                    str((dft_profile_config.get("profile_approval") or {}).get("evidence_id") or ""),
                    str((dft_profile_config.get("override_approval") or {}).get("evidence_id") or ""),
                } and str(reference.get("evidence_id")) not in decision_ids:
                    decision_refs.append(dict(reference))
                    decision_ids.add(str(reference.get("evidence_id")))
            decision["source_evidence_refs"] = decision_refs
            dft_resolution["source_evidence_refs"] = deepcopy(decision_refs)
            if dft_resolution.get("plan_metadata"):
                dft_resolution["plan_metadata"]["source_evidence_ids"] = [
                    str(item.get("evidence_id")) for item in decision_refs
                ]
            if dft_resolution.get("plan_metadata") and isinstance(decision.get("selected_value"), Mapping):
                decision["selected_value"] = {
                    **dict(decision["selected_value"]),
                    **deepcopy(dict(dft_resolution["plan_metadata"])),
                }
            validate_object(decision, "DecisionRecord")
            dft_resolution["decision_record"] = decision
    method_sources = _method_sources(method_config, manifest, profile_ref, structure_mapping)
    explicit_dft_profile_request = bool(
        dft_profile_config.get("profile_id")
        or dft_profile_config.get("request_selection")
        or dft_profile_override is not None
    )
    candidate_method_sources = deepcopy(dft_resolution.get("method_sources") or [])
    candidate_field_paths: set[str] = set()

    def _collect_candidate_paths(value: Mapping[str, Any], prefix: str = "") -> None:
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(child, Mapping) and path not in {"kpoints", "smearing", "solvation", "dispersion"}:
                _collect_candidate_paths(child, path)
            else:
                candidate_field_paths.add(path)

    for source in candidate_method_sources:
        fields = source.get("fields")
        if isinstance(fields, Mapping):
            _collect_candidate_paths(fields)
    profile_is_method_relevant = explicit_dft_profile_request
    baseline_method_plan = None
    # The profile catalog is advisory. Only offer an automatic candidate when
    # it can address a field the existing MethodPlanner has not resolved.
    if declared_engine == "cp2k" and candidate_field_paths and not explicit_dft_profile_request:
        baseline_request = _engine_request(
            config, structure_mapping, method_sources,
            runtime_verified_version=runtime_verified_version,
        )
        if baseline_request.get("execution_backend_registered") and baseline_request.get("engine") and task_type:
            baseline_result = engine_planning(baseline_request)
            baseline_method_plan = baseline_result.get("method_plan") or {}
            unresolved_fields = {
                str(item) for item in baseline_method_plan.get("missing_fields", [])
            }
            profile_is_method_relevant = bool(candidate_field_paths & unresolved_fields)
    if candidate_method_sources and profile_is_method_relevant:
        method_sources.extend(candidate_method_sources)
    elif dft_resolution.get("status") == "PROFILE_REVIEW_REQUIRED":
        dft_resolution = {
            **dft_resolution,
            "status": "PROFILE_AVAILABLE_NOT_REQUIRED",
            "decision_record": None,
            "method_sources": [],
            "plan_metadata": None,
            "report": {
                **dict(dft_resolution.get("report") or {}),
                "selection_required": False,
                "selection_reason": (
                    "The existing source-backed MethodPlanner inputs already cover the "
                    "candidate profile fields; no extra DFT profile approval gate was added."
                ),
            },
        }
    engine_request = _engine_request(
        config, structure_mapping, method_sources,
        runtime_verified_version=runtime_verified_version,
    )
    if not engine_request["execution_backend_registered"]:
        backend_error = (
            f"Execution backend {engine_request.get('execution_backend')!r} is not registered; "
            "supported Planning Core backends are 'mock' and 'cp2k'."
        )
        readiness_gaps.append(evidence_gap(
            "EXECUTION_BACKEND_UNREGISTERED", "execution.backend",
            backend_error,
            "Select a registered backend id ('mock' or 'cp2k'); no backend will be inferred.",
            all_refs,
        ))
        engine_result = {
            "capability_route": {
                "engine": engine_request["engine"] or None,
                "task_type": task_type or None,
                "execution_mode": "blocked",
                "software_supported": False,
                "integration_status": "UNSUPPORTED_BACKEND",
                "allows_real_execution_plan": False,
                "can_enter_real_preflight": False,
                "capability_ids": [],
                "blockers": [backend_error],
            },
            "method_plan": {
                "engine": engine_request["engine"] or None,
                "task_type": task_type or None,
                "execution_mode": "blocked",
                "status": "BLOCKED_UNREGISTERED_EXECUTION_BACKEND",
                "fields": {}, "missing_fields": [], "proposed_fields": [],
                "conflicting_fields": [], "blockers": [backend_error],
                "ready_for_core_compilation": False,
                "parameter_defaults_applied": False,
            },
            "resource_plan": {
                "status": "BLOCKED_UNREGISTERED_EXECUTION_BACKEND",
                "values": {}, "missing_profile_fields": [], "blockers": [backend_error],
            },
            "qc_contract": {"status": "UNREGISTERED_QC_CONTRACT", "checks": []},
        }
    elif not engine_request["engine"] or not task_type:
        readiness_gaps.append(evidence_gap(
            "ENGINE_TASK_TYPE_MISSING", "method_plan.engine/task_type",
            "A calculation engine and task type must be explicitly selected.",
            "Which registered engine and calculation task type should be planned?", all_refs,
        ))
        engine_result = {
            "capability_route": {"integration_status": "UNVERIFIED", "blockers": ["engine/task missing"]},
            "method_plan": {"fields": {}, "missing_fields": [], "ready_for_core_compilation": False,
                            "blockers": ["engine/task missing"]},
            "resource_plan": {"status": "BLOCKED_MISSING_RESOURCE_PROFILE", "blockers": ["engine/task missing"]},
            "qc_contract": {"status": "UNREGISTERED_QC_CONTRACT", "checks": []},
        }
    else:
        engine_result = engine_planning(engine_request)
    route = engine_result["capability_route"]
    method_raw = engine_result["method_plan"]
    resource_raw = engine_result["resource_plan"]
    qc_raw = engine_result["qc_contract"]
    method_decisions, method_gaps = _method_decisions(method_raw, all_refs)
    dft_decision = dft_resolution.get("decision_record")
    if isinstance(dft_decision, Mapping):
        method_decisions.append(dict(dft_decision))
    if dft_resolution.get("status") in {
        "NO_APPLICABLE_PROFILE", "PROFILE_NOT_FOUND", "PROFILE_FAMILY_MISMATCH",
        "PROFILE_TASK_MISMATCH", "PROFILE_HAS_NO_METHOD_VALUES",
        "BLOCKED_PROFILE_LAYER_CONFLICT",
        "SYSTEM_FAMILY_UNRESOLVED", "UNSUPPORTED_TASK",
    } and explicit_dft_profile_request:
        method_gaps.append(evidence_gap(
            "DFT_PROFILE_RESOLUTION_BLOCKED",
            "MethodPlan.parameters.dft_configuration_profile",
            str((dft_resolution.get("report") or {}).get("missing_information")
                or dft_resolution.get("status")),
            "Resolve the DFT profile family, task, candidate selection or layer conflict through the existing Project Run decision process.",
            all_refs,
        ))
    elif dft_resolution.get("status") == "PROFILE_REVIEW_REQUIRED":
        method_gaps.append(evidence_gap(
            "DFT_PROFILE_AWAITING_APPROVAL",
            "MethodPlan.parameters.dft_configuration_profile",
            "Applicable DFT profiles are reference/candidate data and are not owner-approved for this project.",
            "Review the per-target DFT method-selection report and approve one exact profile through the existing Decision Dossier.",
            all_refs,
        ))
    elif dft_resolution.get("status") == "PROFILE_APPROVED_FOR_PROJECT_NOT_RUNTIME_VALIDATED":
        method_gaps.append(evidence_gap(
            "DFT_PROFILE_RUNTIME_VALIDATION_REQUIRED",
            "MethodPlan.parameters.dft_configuration_profile",
            "The selected profile is owner-approved for this project, but this target family/task has no complete runtime, basis/potential/XC compatibility and convergence validation record.",
            "Verify the exact CP2K executable, actual BASIS/POTENTIAL files and SHA-256 values, per-element KIND/basis/potential/XC compatibility, and scope-specific cutoff/basis convergence before promoting this profile to VALIDATED_FOR_SCOPE.",
            all_refs,
        ))
    # Existing CalculationPlan v1.0 requires these exact source-backed fields.
    # Check the runtime projection contract now, so a MethodPlan cannot be READY
    # while one of its required CP2K fields is absent or merely proposed.
    required_runtime_fields = [
        "xc_functional", "basis_set", "pseudopotential", "basis_file_name",
        "potential_file_name", "kind_definitions", "cutoff_ry", "rel_cutoff_ry",
        "scf.method", "scf.eps_scf", "scf.max_scf", "charge", "multiplicity",
        "uks", "cell_periodicity", "poisson_periodicity", "poisson_solver",
        "center_coordinates", "software_version",
    ]
    raw_fields = method_raw.get("fields") or {}
    known_method_source_ids = {str(item.get("evidence_id")) for item in all_refs if item.get("evidence_id")}
    # Agent A uses this internal identifier for the versioned CP2K registry rule.
    if engine_request.get("engine") and route.get("capability_ids"):
        known_method_source_ids.add("registry:" + str(engine_request["engine"]).casefold())

    def flatten_field_records(prefix: str, value: Any) -> dict[str, Mapping[str, Any]]:
        flattened: dict[str, Mapping[str, Any]] = {}
        if not isinstance(value, Mapping):
            return flattened
        if "value" in value:
            flattened[prefix] = value
            return flattened
        for child_name, child in value.items():
            path = f"{prefix}.{child_name}" if prefix else str(child_name)
            flattened.update(flatten_field_records(path, child))
        return flattened

    flat_raw_fields = flatten_field_records("", raw_fields)
    for field_name, field_record in flat_raw_fields.items():
        field_status = str(field_record.get("status") or "").upper()
        if field_status in {"SOURCE_CONFIRMED", "APPROVED_POLICY", "VERSION_VERIFIED_RULE"}:
            field_source = str(field_record.get("source_ref") or "")
            if not field_source or field_source not in known_method_source_ids:
                method_gaps.append(evidence_gap(
                    "METHOD_SOURCE_REFERENCE_UNRESOLVED",
                    "MethodPlan.parameters." + str(field_name),
                    "Agent A selected a parameter value but its source_ref does not resolve to a hash-pinned EvidenceRef in this Project Run.",
                    f"Attach a verified source reference for the selected method parameter {field_name}.",
                    all_refs,
                ))
    for field_name in required_runtime_fields:
        value = flat_raw_fields.get(field_name)
        if not isinstance(value, Mapping) or str(value.get("status") or "").upper() not in {
            "SOURCE_CONFIRMED", "APPROVED_POLICY", "VERSION_VERIFIED_RULE", "NOT_APPLICABLE"
        } or value.get("approval_required") is True or (
            value.get("value") is None and str(value.get("status") or "").upper() != "NOT_APPLICABLE"
        ):
            if not any(item.get("field_path") == "MethodPlan.parameters." + field_name for item in method_gaps):
                method_gaps.append(evidence_gap(
                    "CALCULATION_PLAN_FIELD_UNRESOLVED",
                    "MethodPlan.parameters." + field_name,
                    "The existing CalculationPlan v1.0 contract requires this exact field with explicit provenance; no value is inferred.",
                    f"Provide an authorized source for the CP2K field {field_name}.", all_refs,
                ))
    readiness_gaps.extend(method_gaps)
    method_source_refs = _source_refs_for_method(method_raw.get("fields") or {}, all_refs)
    for reference in dft_resolution.get("source_evidence_refs", []):
        if isinstance(reference, Mapping) and reference not in method_source_refs:
            method_source_refs.append(dict(reference))
    mock_execution = str((config.get("execution") or {}).get("backend") or "").casefold() == "mock"
    method_fields_resolved = (
        not method_raw.get("missing_fields")
        and not method_raw.get("proposed_fields")
        and not method_raw.get("conflicting_fields")
        and not method_gaps
    )
    software_record = flat_raw_fields.get("software_version") or {}
    software_source_backed = (
        str(software_record.get("status") or "").upper()
        in {"SOURCE_CONFIRMED", "APPROVED_POLICY", "VERSION_VERIFIED_RULE"}
        and bool(str(software_record.get("source_ref") or "").strip())
        and bool(str(software_record.get("provenance") or "").strip())
        and str(software_record.get("source_ref") or "") in known_method_source_ids
    )
    # A version string and an independent runtime observation are not sufficient
    # by themselves: the requested software_version must also be source-backed.
    # Tighten Agent A's capability flag after resolving the source refs in this run.
    route = dict(route)
    route["software_version_source_backed"] = software_source_backed
    if not software_source_backed:
        route["can_enter_real_preflight"] = False
        route["blockers"] = list(route.get("blockers") or [])
        route["blockers"].append(
            "Real preflight requires source-backed software_version evidence."
        )
    if mock_execution and not software_source_backed:
        method_gaps.append(evidence_gap(
            "MOCK_METHOD_SOFTWARE_VERSION_SOURCE_MISSING",
            "MethodPlan.parameters.software_version",
            "Mock-only planning may proceed only when the declared CP2K version is bound to a resolved source record.",
            "Supply an exact source-backed CP2K software version; request metadata alone is insufficient.",
            all_refs,
        ))
    method_fields_resolved = method_fields_resolved and software_source_backed
    method_planning_status = "READY" if (
        method_raw.get("ready_for_core_compilation") is True
        and method_fields_resolved
        and not method_gaps
    ) else (
        "NEEDS_DECISION" if method_raw.get("proposed_fields") or method_raw.get("conflicting_fields")
        else "BLOCKED"
    )
    route_status = str(route.get("integration_status") or "").upper()
    if route_status == "NOT_INTEGRATED":
        method_planning_status = "UNSUPPORTED"
    elif route_status == "PLANNABLE_ONLY" and method_planning_status == "READY":
        method_planning_status = "PLANNABLE_ONLY"
    method_plan_body = method_plan_object(
        method_raw=method_raw, route=route, engine_request=engine_request,
        method_source_refs=method_source_refs, all_refs=all_refs,
        structure_mapping=structure_mapping, artifact_ref=artifact_ref,
        overall_status=method_planning_status, method_gaps=method_gaps,
        selection_records=method_decisions,
    )
    method_plan = seal_object(
        method_plan_body, object_type="MethodPlan", id_field="method_plan_id", prefix="method",
        status=method_planning_status, source_evidence_refs=method_plan_body["source_evidence_refs"],
        upstream_sha256s=upstream, selection_records=method_decisions, missing_items=method_gaps,
    )

    execution_cfg = config.get("execution") or {}
    resource_cfg = execution_cfg.get("resource_profile") or {}
    resource_profile = build_resource_profile(
        resource_raw, structure_mapping=structure_mapping, model_config=model_config,
        task_type=task_type, refs=all_refs, resource_source_ref=resource_source_ref,
        resource_config=resource_cfg,
    )
    mock_execution = str(execution_cfg.get("backend") or "").casefold() == "mock"
    resource_profile_status = str(resource_profile.get("status") or "").upper()
    resource_status = "READY" if (
        resource_profile_status == "READY"
        or (mock_execution and resource_profile_status == "MOCK_ONLY"
            and resource_profile.get("mock_only") is True
            and resource_profile.get("real_execution_preflight_allowed") is False)
    ) else "BLOCKED"
    resource_gaps = []
    for name, decision in resource_profile.get("values", {}).items():
        if decision.get("status") == "MISSING":
            resource_gaps.append(evidence_gap(
                "RESOURCE_PROFILE_FIELD_MISSING",
                "execution_plan.resource_profile.values." + str(name),
                str(decision.get("rationale") or "Resource Planner did not resolve this field."),
                f"Provide a verified source-backed resource value for {name}.",
                decision.get("source_evidence_refs", all_refs),
            ))
    for missing in resource_raw.get("missing_profile_fields", []):
        resource_gaps.append(evidence_gap(
            "RESOURCE_PROFILE_FIELD_MISSING", "execution_plan.resource_profile.values." + str(missing),
            "Agent A ResourcePlanner requires this explicit scheduler allocation field.",
            f"Provide the verified resource profile field {missing}.", all_refs,
        ))
    readiness_gaps.extend(resource_gaps)

    execution_mode = str(execution_cfg.get("backend") or "").casefold()
    route_status = str(route.get("integration_status") or "UNVERIFIED").upper()
    if route_status == "PLANNABLE_ONLY":
        execution_status = "PLANNABLE_ONLY"
    elif route_status == "NOT_INTEGRATED":
        execution_status = "UNSUPPORTED"
    elif model_plugin_result and model_plugin_result.get("equilibration_status") == "PACKED_NOT_EQUILIBRATED":
        execution_status = "PLANNABLE_ONLY"
    elif route_status == "AVAILABLE" and resource_status == "READY" and execution_mode == "mock":
        execution_status = "READY"
    elif route_status == "AVAILABLE" and resource_status == "READY" and execution_mode == "cp2k" and route.get("can_enter_real_preflight") is True:
        # This Planning Core CLI does not dispatch real work. It records the
        # existing Real adapter only as a planning/preflight capability.
        execution_status = "PLANNABLE_ONLY"
    else:
        execution_status = "BLOCKED"
    runtime_calculations = (config.get("runtime") or {}).get("calculations") or []
    task_nodes = []
    artifact_input_refs = [
        {"object_type": "DataAnalysisArtifact", "object_id": item["object_id"],
         "schema_version": item["schema_version"], "sha256": item["sha256"]}
        for item in model_recipe.get("input_artifact_refs", [])
    ]
    for index, item in enumerate(runtime_calculations):
        if not isinstance(item, Mapping):
            continue
        task_id = str(item.get("id") or f"task-{index + 1:03d}")
        explicit_dependencies = item.get("depends_on")
        depends = list(explicit_dependencies) if isinstance(explicit_dependencies, list) else []
        output_files = item.get("output_files") or {}
        task_nodes.append({
            "task_id": task_id,
            "plugin_id": "pipeline_contracts.workflow",
            "plugin_version": "1.0.0",
            "operation_id": str(item.get("operation") or ""),
            "depends_on": depends,
            "input_refs": artifact_input_refs,
            "output_contracts": [str(value) for value in output_files.values() if value],
            "resource_profile_ref": (
                "MOCK_ONLY_NOT_APPLICABLE" if execution_mode == "mock"
                else (resource_source_ref or "UNRESOLVED_RESOURCE_PROFILE")
            ),
            "preflight_requirements": (
                ["explicit_user_model_approval", "source_complete_method_plan",
                 "mock_execution_only_no_real_preflight"]
                if execution_mode == "mock" else
                ["explicit_user_model_approval", "source_complete_method_plan",
                 "runtime_version_preflight", "resource_profile_verified"]
            ),
        })
    real_chain = (
        task_type.casefold() == "cp2k.geo_opt"
        and {"cp2k.geo_opt", "cp2k.energy"}.issubset({
            str(item.get("operation") or "").casefold()
            for item in runtime_calculations if isinstance(item, Mapping)
        })
    )
    backend = None
    if execution_status == "READY" and execution_mode == "mock":
        backend = {
            "backend_id": "mock",
            "adapter_id": "pipeline_contracts.workflow.MockCP2KWorkflowAdapter",
            "adapter_version": "1.0.0",
        }
    elif execution_status in {"READY", "PLANNABLE_ONLY"} and execution_mode == "cp2k" and route.get("can_enter_real_preflight") is True and real_chain:
        backend = {
            "backend_id": "cp2k",
            "adapter_id": "pipeline_contracts.real_workflow.RealCP2KWorkflowAdapter",
            "adapter_version": "1.0.0",
        }
    agent_execution_mode = agent_a_execution_mode(execution_cfg.get("backend"))
    execution_body = {
        "schema_version": PLANNING_SCHEMA_VERSION, "execution_plan_id": "",
        "backend": backend,
        **planning_mode_fields(execution_cfg.get("backend")),
        "real_execution_preflight_allowed": (
            bool(route.get("can_enter_real_preflight"))
            if agent_execution_mode == "real" else False
        ),
        "task_nodes": task_nodes,
        "resource_profile": resource_profile,
        "preflight_requirements": (
            ["explicit_user_model_approval", "method_parameter_provenance_complete",
             "mock_execution_only_no_real_preflight"]
            if execution_mode == "mock" else
            ["explicit_user_model_approval", "method_parameter_provenance_complete",
             "runtime_version_verification_before_real_execution", "verified_resource_profile",
             "adapter_scope_check"]
        ),
        "source_evidence_refs": all_refs,
        "decision_records": [], "evidence_gaps": resource_gaps,
        "status": "READY_FOR_REVIEW" if execution_status == "READY" else (
            "DRAFT" if execution_status == "PLANNABLE_ONLY" else "BLOCKED"),
        "provenance": {
            "source_evidence_refs": all_refs,
            "generated_by": {"component_id": "pipeline.resource_execution_planner", "version": PLANNING_SCHEMA_VERSION},
            "transform_sha256": canonical_sha256(resource_raw),
        },
    }
    execution_plan = seal_object(
        execution_body, object_type="ExecutionPlan", id_field="execution_plan_id", prefix="execution",
        status=execution_status, source_evidence_refs=all_refs, upstream_sha256s={
            **upstream, "method_plan": method_plan["planning_metadata"]["object_sha256"],
            "model_recipe": model_recipe["planning_metadata"]["object_sha256"],
        }, missing_items=resource_gaps,
    )

    qc_contract_status = str(qc_raw.get("status") or "").upper()
    qc_gates = build_qc_gates(qc_raw)
    qc_status = "READY" if qc_contract_status == "REGISTERED" and qc_gates else "UNSUPPORTED"
    qc_token = _qc_type(task_type).upper()
    qc_task_type = {
        "GEO_OPT": "GEO_OPT",
        "ENERGY_SCF": "ENERGY_SCF",
        "FREQUENCY": "FREQUENCY",
        "NEB_BAND_DIMER": "NEB",
        "DIMER": "DIMER",
        "TRANSITION_STATE": "TRANSITION_STATE",
        "AIMD": "AIMD",
        "EXPLICIT_SOLVENT_PREPARATION": "EXPLICIT_SOLVENT_PREPARATION",
        "ELECTRONIC_STRUCTURE_ANALYSIS": "ELECTRONIC_STRUCTURE_ANALYSIS",
    }.get(qc_token, "GEO_OPT")
    qc_body = {
        "schema_version": PLANNING_SCHEMA_VERSION, "qc_plan_id": "",
        "task_type": qc_task_type,
        "gates": qc_gates,
        "acceptance_policy": {
            "scientific_validity_owner": "human scientific reviewer",
            "user_acceptance_required": True,
        },
        "source_evidence_refs": all_refs,
        "status": "READY" if qc_status == "READY" else "BLOCKED",
        "provenance": {
            "source_evidence_refs": all_refs,
            "generated_by": {"component_id": "pipeline.task_qc_contract_adapter", "version": PLANNING_SCHEMA_VERSION},
            "transform_sha256": canonical_sha256(qc_raw),
        },
    }
    qc_plan = seal_object(
        qc_body, object_type="QCPlan", id_field="qc_plan_id", prefix="qc",
        status=qc_status, source_evidence_refs=all_refs,
        upstream_sha256s={"execution_plan": execution_plan["planning_metadata"]["object_sha256"]},
        missing_items=[] if qc_status == "READY" else [evidence_gap(
            "QC_CONTRACT_UNSUPPORTED", "qc_plan.task_type",
            "Agent A has no registered QC contract for this task type.",
            "Add or select a supported task-specific QC contract.", all_refs,
        )],
    )

    if not review_complete:
        overall = "BLOCKED"
    else:
        overall = aggregate_status(
            intent["planning_metadata"]["planning_status"],
            research["planning_metadata"]["planning_status"],
            model_recipe["planning_metadata"]["planning_status"],
            method_plan["planning_metadata"]["planning_status"],
            execution_plan["planning_metadata"]["planning_status"],
            qc_plan["planning_metadata"]["planning_status"],
            has_gaps=bool(readiness_gaps),
            has_proposals=bool(method_raw.get("proposed_fields") or method_raw.get("conflicting_fields")),
        )
    # A validated initial solvent box is not equilibrated; an IDPP path is not a TS.
    if model_plugin_result:
        raw_status = str(model_plugin_result.get("status") or "").upper()
        if raw_status == "INITIAL_PATH_READY_FOR_REVIEW":
            overall = "PLANNABLE_ONLY" if not readiness_gaps else "BLOCKED"
        if model_plugin_result.get("equilibration_status") == "PACKED_NOT_EQUILIBRATED":
            overall = "PLANNABLE_ONLY" if not readiness_gaps else "BLOCKED"


    base_bundle = {
        "bundle_schema_version": PLANNING_SCHEMA_VERSION,
        "status": "BLOCKED" if overall in {"BLOCKED", "NEEDS_DECISION", "UNSUPPORTED"} else "READY_FOR_REVIEW",
        "scientific_intent": intent, "research_plan": research,
        "model_recipes": [model_recipe], "method_plan": method_plan,
        "execution_plan": execution_plan, "qc_plan": qc_plan,
    }
    bundle = seal_object(
        base_bundle, object_type="PlanningBundle", id_field="bundle_id", prefix="bundle",
        status=overall, source_evidence_refs=all_refs,
        upstream_sha256s={
            "scientific_intent": intent["planning_metadata"]["object_sha256"],
            "research_plan": research["planning_metadata"]["object_sha256"],
            "model_recipe": model_recipe["planning_metadata"]["object_sha256"],
            "method_plan": method_plan["planning_metadata"]["object_sha256"],
            "execution_plan": execution_plan["planning_metadata"]["object_sha256"],
            "qc_plan": qc_plan["planning_metadata"]["object_sha256"],
        }, selection_records=method_decisions, missing_items=readiness_gaps,
    )
    validate_bundle(bundle)

    bundle_id = bundle["bundle_id"]
    generate_stage = pipeline.lifecycle.stage(run_id, "MODEL_GENERATE")
    previous_bundle_sha = (generate_stage.get("outputs") or {}).get("planning_bundle_sha256")
    if previous_bundle_sha and previous_bundle_sha != bundle["planning_metadata"]["object_sha256"]:
        raise FileExistsError(
            "this Project Run already references a different frozen Scientific Planning Bundle; "
            "a changed Manifest/Profile/Artifact requires a new Project Run"
        )
    out_dir = run_root / "scientific_planning" / bundle_id
    out_dir.mkdir(parents=True, exist_ok=True)
    dft_report_path = out_dir / "dft_method_selection_report.json"
    write_immutable_json(dft_report_path, {
        "schema_version": "1.0.0",
        "project_run_id": run_id,
        "project_id": project_id,
        "system_family": dft_resolution.get("system_family"),
        "calculation_task": dft_resolution.get("calculation_task"),
        "status": dft_resolution.get("status"),
        "report": deepcopy(dft_resolution.get("report") or {}),
        "decision_record": deepcopy(dft_resolution.get("decision_record")),
        "plan_metadata": deepcopy(dft_resolution.get("plan_metadata")),
        "source_evidence_refs": deepcopy(dft_resolution.get("source_evidence_refs") or []),
        "method_sources": deepcopy(dft_resolution.get("method_sources") or []),
    })
    write_immutable_json(out_dir / "scientific_intent.json", intent)
    write_immutable_json(out_dir / "research_plan.json", research)
    write_immutable_json(out_dir / "model_recipe.json", model_recipe)
    write_immutable_json(out_dir / "method_plan.json", method_plan)
    write_immutable_json(out_dir / "execution_plan.json", execution_plan)
    write_immutable_json(out_dir / "qc_plan.json", qc_plan)
    write_immutable_json(out_dir / "planning_bundle.json", bundle)
    index = object_index(bundle)
    index["bundle"] = {
        "object_id": bundle_id, "schema_version": bundle["bundle_schema_version"],
        "sha256": bundle["planning_metadata"]["object_sha256"],
        "planning_status": overall,
        "source_evidence_refs": all_refs,
        "upstream_sha256s": bundle["planning_metadata"]["upstream_sha256s"],
        "selection_records": method_decisions, "missing_items": readiness_gaps,
    }
    write_immutable_json(out_dir / "planning_index.json", index)
    if manifest_planning_input is not None:
        write_immutable_json(out_dir / "manifest_planning_input.json", dict(manifest_planning_input))
    if model_recipe_planner_result is not None:
        write_immutable_json(out_dir / "model_recipe_planning_result.json", dict(model_recipe_planner_result))
    context = {
        "schema_version": PLANNING_SCHEMA_VERSION, "project_run_id": run_id,
        "project_id": project_id, "project_profile_path": resolved_profile_path,
        "project_profile_sha256": profile_sha, "planning_config": config,
        "runtime_verified_version": runtime_verified_version,
        "input_fingerprint": input_fingerprint,
        "approved_decision_overrides": list(decision_overrides or []),
        "source_resolutions": source_resolution_objects,
        "data_analysis_project_root": str(data_analysis_project_root or (run_root / "model_candidates")),
        "structure_path": structure_path, "artifact_ref": artifact_ref,
        "model_plugin_result": model_plugin_result,
        "manifest_planning_input_path": (
            str(out_dir / "manifest_planning_input.json") if manifest_planning_input is not None else None
        ),
        "manifest_planning_input_sha256": (
            canonical_sha256(manifest_planning_input) if manifest_planning_input is not None else None
        ),
        "model_recipe_planner_status": (
            str(model_recipe_planner_result.get("status")) if model_recipe_planner_result is not None else None
        ),
        "model_recipe_planner_result_path": (
            str(out_dir / "model_recipe_planning_result.json") if model_recipe_planner_result is not None else None
        ),
        "model_recipe_decision_proposals": (
            list(model_recipe_planner_result.get("decision_proposals") or [])
            if model_recipe_planner_result is not None else []
        ),
        "runtime_config": deepcopy(config.get("runtime") or {}),
        "runtime_execution": deepcopy(config.get("execution") or {}),
        "dft_method_selection_report_path": str(dft_report_path),
        "dft_profile_resolution_status": dft_resolution.get("status"),
        "dft_profile_metadata": deepcopy(dft_resolution.get("plan_metadata")),
    }
    write_immutable_json(out_dir / "planner_context.json", context)

    # Task 4 can defer the lifecycle model stages until Task 3 has actually
    # produced and read-back-validated candidate bytes. This preserves the
    # existing stage owner while preventing the planning step from fabricating
    # a candidate Artifact or advancing an approval gate.
    current_generate_status = pipeline.lifecycle.stage(run_id, "MODEL_GENERATE")["status"]
    if not defer_model_generation and review_complete and overall in {"READY", "PLANNABLE_ONLY"} and structure_path and artifact_ref:
        candidate_id = "candidate-" + model_recipe["planning_metadata"]["object_sha256"][:16]
        candidate_result = {
            "candidate_id": candidate_id, "structure_path": structure_path,
            "artifact_id": artifact_ref["artifact_id"],
            "structure_sha256": artifact_ref["sha256"],
            "artifact_ref": artifact_ref,
            "validation_report": {
                "status": "PASS",
                "structure_sha256": artifact_ref["sha256"],
                "validation_scope": "source bytes and structure parser integrity only",
                "scientific_validity": "requires human review",
            },
        }
        pipeline_result = {
            "planning_mode": "scientific_planning_core",
            "status": "AWAITING_APPROVAL",
            "candidate_results": [candidate_result],
            "review_package": {
                "review_status": "PENDING", "candidate": candidate_result,
                "model_recipe_sha256": model_recipe["planning_metadata"]["object_sha256"],
                "explicit_user_approval_required": True,
            },
        }
        result_path = out_dir / "model_pipeline_result.json"
        write_immutable_json(result_path, pipeline_result)
        if current_generate_status in {"PENDING", "BLOCKED"}:
            outputs = {
                "planning_mode": "scientific_planning_core",
                "planning_bundle_path": str(out_dir / "planning_bundle.json"),
                "planning_bundle_sha256": bundle["planning_metadata"]["object_sha256"],
                "planner_context_path": str(out_dir / "planner_context.json"),
                "pipeline_result": str(result_path), "candidate_id": candidate_id,
                "model_recipe_sha256": model_recipe["planning_metadata"]["object_sha256"],
            }
            pipeline.lifecycle.transition(run_id, "MODEL_GENERATE", "COMPLETED", outputs=outputs)
            if pipeline.lifecycle.stage(run_id, "MODEL_VALIDATE")["status"] == "PENDING":
                pipeline.lifecycle.transition(run_id, "MODEL_VALIDATE", "COMPLETED",
                    outputs={"source_artifact_id": artifact_ref["artifact_id"],
                             "source_structure_sha256": artifact_ref["sha256"]})
            if pipeline.lifecycle.stage(run_id, "MODEL_REVIEW")["status"] == "PENDING":
                pipeline.lifecycle.transition(run_id, "MODEL_REVIEW", "COMPLETED",
                    outputs={"review_package": pipeline_result["review_package"],
                             "model_recipe_path": str(out_dir / "model_recipe.json")})
            if pipeline.lifecycle.stage(run_id, "MODEL_APPROVAL")["status"] == "PENDING":
                pipeline.lifecycle.transition(run_id, "MODEL_APPROVAL", "AWAITING_APPROVAL",
                                               outputs=outputs)
    elif not defer_model_generation and review_complete and current_generate_status == "PENDING":
        pipeline.lifecycle.transition(
            run_id, "MODEL_GENERATE", "BLOCKED",
            outputs={"planning_bundle_path": str(out_dir / "planning_bundle.json"),
                     "planning_bundle_sha256": bundle["planning_metadata"]["object_sha256"],
                     "planning_status": overall, "missing_items": readiness_gaps},
            error=f"Scientific Planning Core status is {overall}; no ModelSpec/CalculationPlan/WorkflowRun was created.",
        )

    candidate_id = None
    candidate_pipeline_path = pipeline.lifecycle.stage(run_id, "MODEL_GENERATE")["outputs"].get("pipeline_result")
    if candidate_pipeline_path and Path(candidate_pipeline_path).is_file():
        candidate_pipeline = json.loads(Path(candidate_pipeline_path).read_text(encoding="utf-8"))
        candidate_id = (candidate_pipeline.get("candidate_results") or [{}])[0].get("candidate_id")
    return {
        "project_run_id": run_id, "bundle_id": bundle_id, "planning_status": overall,
        "candidate_id": candidate_id,
        "bundle_sha256": bundle["planning_metadata"]["object_sha256"],
        "planning_directory": str(out_dir),
        "files": {name: str(out_dir / name) for name in (
            "scientific_intent.json", "research_plan.json", "model_recipe.json",
            "method_plan.json", "execution_plan.json", "qc_plan.json",
            "planning_bundle.json", "planning_index.json", "planner_context.json",
            "dft_method_selection_report.json")},
        "missing_items": readiness_gaps,
        "questions": [item["minimum_question"] for item in readiness_gaps],
        "model_plugin_status": (model_plugin_result or {}).get("status"),
        "model_recipe_planner_status": (
            str(model_recipe_planner_result.get("status")) if model_recipe_planner_result is not None else None
        ),
        "manifest_planning_input_path": (
            str(out_dir / "manifest_planning_input.json") if manifest_planning_input is not None else None
        ),
        "model_recipe_decision_proposals": (
            list(model_recipe_planner_result.get("decision_proposals") or [])
            if model_recipe_planner_result is not None else []
        ),
        "workflow_created": False,
        "calculation_plan_created": False,
        "method_status": method_plan["planning_metadata"]["planning_status"],
        "execution_status": execution_plan["planning_metadata"]["planning_status"],
        "resource_profile_status": resource_raw.get("status"),
        "qc_status": qc_plan["planning_metadata"]["planning_status"],
    }


def _load_required_model_flow_function(module_name: str, function_name: str):
    """Resolve a sibling parallel-task API without copying or locally reimplementing it."""
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name == module_name:
            return None
        raise
    function = getattr(module, function_name, None)
    if not callable(function):
        return None
    return function


def _decision_evidence_refs(dossier: Mapping[str, Any], evidence_ids: list[str],
                            *, subject: str) -> list[dict]:
    """Resolve dossier evidence IDs into the existing, schema-validated EvidenceRefs."""
    import hashlib

    matrix = dossier.get("evidence_matrix")
    if not isinstance(matrix, list):
        raise ValueError("Decision Dossier has no evidence_matrix")
    index = {
        str(item.get("evidence_id")): item
        for item in matrix if isinstance(item, Mapping) and item.get("evidence_id")
    }
    refs = []
    allowed_locator_kinds = {
        "page", "section", "paragraph", "table", "figure", "record",
        "file", "uri", "fixture", "other",
    }
    for evidence_id in evidence_ids:
        item = index.get(str(evidence_id))
        if not isinstance(item, Mapping):
            raise ValueError(f"Decision Dossier EvidenceRef {evidence_id!r} is missing")
        exact_source_ref = item.get("source_evidence_ref")
        if exact_source_ref is not None:
            if not isinstance(exact_source_ref, Mapping):
                raise ValueError(f"Decision Dossier EvidenceRef {evidence_id!r} is malformed")
            exact_ref = dict(exact_source_ref)
            validate_object(exact_ref, "EvidenceRef")
            if str(exact_ref.get("evidence_id") or "") != str(evidence_id):
                raise ValueError(f"Decision Dossier EvidenceRef {evidence_id!r} has a mismatched identity")
            matrix_sha = str(item.get("full_text_sha256") or item.get("source_content_sha256") or "").lower()
            ref_sha = str(exact_ref.get("source_sha256") or "").lower()
            if matrix_sha and matrix_sha != ref_sha:
                raise ValueError(f"Decision Dossier EvidenceRef {evidence_id!r} source SHA-256 differs from its exact reference")
            matrix_locator = item.get("locator")
            if isinstance(matrix_locator, Mapping) and canonical_sha256(dict(matrix_locator)) != canonical_sha256(dict(exact_ref.get("locator") or {})):
                raise ValueError(f"Decision Dossier EvidenceRef {evidence_id!r} locator differs from its exact reference")
            refs.append(exact_ref)
            continue
        excerpt = str(item.get("excerpt") or "")
        source_sha = str(item.get("full_text_sha256") or "")
        if not source_sha and excerpt:
            source_sha = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
        if len(source_sha) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in source_sha):
            raise ValueError(f"Decision Dossier EvidenceRef {evidence_id!r} has no verifiable source SHA-256")
        locator = item.get("locator")
        if not isinstance(locator, Mapping):
            raise ValueError(f"Decision Dossier EvidenceRef {evidence_id!r} has no source locator")
        original_locator_kind = locator.get("kind")
        locator_value = locator.get("value")
        if not isinstance(locator_value, (str, int)) or not str(locator_value).strip():
            raise ValueError(f"Decision Dossier EvidenceRef {evidence_id!r} has an invalid source locator")
        # Existing Decision Dossier records use additional source-native locator
        # kinds (for example "abstract"). The established bridge maps only the
        # locator *kind* to the existing EvidenceRef enum and preserves the exact
        # supplied locator value; it never manufactures a page/section position.
        locator_kind = (
            original_locator_kind
            if original_locator_kind in allowed_locator_kinds else "record"
        )
        ref = {
            "evidence_id": str(evidence_id),
            "source_type": "literature",
            "source_sha256": source_sha.lower(),
            "locator": {"kind": locator_kind, "value": str(locator_value)},
            "scope": subject,
        }
        urls = item.get("source_urls")
        if isinstance(urls, list) and urls and isinstance(urls[0], str) and urls[0].strip():
            ref["source_uri"] = urls[0].strip()
        created_at = dossier.get("created_at")
        if isinstance(created_at, str) and created_at.strip():
            ref["captured_at"] = created_at
        provenance_notes = []
        if isinstance(original_locator_kind, str) and original_locator_kind not in allowed_locator_kinds:
            provenance_notes.append(f"Original Dossier locator kind: {original_locator_kind}")
        polarity = item.get("polarity")
        if isinstance(polarity, str) and polarity.strip():
            provenance_notes.append(polarity.strip())
        if provenance_notes:
            ref["notes"] = "; ".join(provenance_notes)
        validate_object(ref, "EvidenceRef")
        refs.append(ref)
    return refs


def _lifecycle_decision_to_task2_record(pipeline, run_id: str, row: Mapping[str, Any]) -> dict:
    """Bridge one attached Lifecycle approval into the existing Task 2 DecisionRecord."""
    from .bundle import canonical_sha256

    if str(row.get("status") or "") != "APPROVED":
        raise ValueError("Lifecycle scientific decision is not APPROVED")
    if str(row.get("new_project_run_id") or "") != run_id:
        raise ValueError("Lifecycle scientific decision is not attached to this exact child revision")
    parent_run_id = str(row.get("project_run_id") or "")
    if not parent_run_id or parent_run_id == run_id:
        raise ValueError("attached scientific decision has no distinct parent Project Run")

    parent = pipeline.lifecycle.run_info(parent_run_id)
    child = pipeline.lifecycle.run_info(run_id)
    if str(parent["project_id"]) != str(child["project_id"]):
        raise ValueError("scientific decision parent/child Project IDs differ")
    child_stage = pipeline.lifecycle.stage(run_id, "DOCX_INGEST")
    child_outputs = child_stage.get("outputs") or {}
    if str(child_outputs.get("parent_project_run_id") or "") != parent_run_id:
        raise ValueError("child Project Run does not declare this decision's parent lineage")
    expected_docx_sha = str((parent.get("manifest") or {}).get("source_document", {}).get("sha256") or "").lower()
    child_docx_path = child_outputs.get("source_docx")
    if not child_docx_path or not Path(child_docx_path).is_file() or _sha(child_docx_path).lower() != expected_docx_sha:
        raise ValueError("child Frozen DOCX does not match the parent source SHA-256")

    revision_path = pipeline._run_root(run_id) / "revision.json"
    if not revision_path.is_file():
        raise ValueError("child revision.json is missing")
    revision = json.loads(revision_path.read_text(encoding="utf-8"))
    if (
        str(revision.get("project_run_id") or "") != run_id
        or str(revision.get("parent_project_run_id") or "") != parent_run_id
        or str(revision.get("decision_record_id") or "") != str(row.get("decision_record_id") or "")
        or str(revision.get("dossier_id") or "") != str(row.get("dossier_id") or "")
        or str(revision.get("dossier_sha256") or "").lower() != str(row.get("dossier_sha256") or "").lower()
        or str(revision.get("frozen_source_sha256") or "").lower() != expected_docx_sha
    ):
        raise ValueError("child revision.json does not match the attached approval/Dossier/source lineage")

    dossier_ref = next((
        item for item in pipeline.lifecycle.research_dossiers(parent_run_id)
        if str(item.get("dossier_id") or "") == str(row.get("dossier_id") or "")
    ), None)
    if dossier_ref is None:
        raise ValueError("the approved Decision Dossier is not registered against the parent Project Run")
    dossier_path = Path(str(dossier_ref.get("json_path") or ""))
    if not dossier_path.is_file():
        raise ValueError("the immutable approved Decision Dossier file is missing")
    dossier = json.loads(dossier_path.read_text(encoding="utf-8"))
    dossier_run_id = dossier.get("project_run_id")
    if (
        not isinstance(dossier_run_id, str)
        or not dossier_run_id
        or not dossier_run_id.strip()
        or dossier_run_id != parent_run_id
    ):
        owner_label = dossier_run_id if isinstance(dossier_run_id, str) else "<missing-or-non-string>"
        raise ValueError(
            f"approved Decision Dossier project_run_id {owner_label!r} "
            f"does not match Lifecycle approval parent Project Run {parent_run_id!r}"
        )
    dossier_sha = str(dossier.get("dossier_sha256") or "").lower()
    calculated_dossier_sha = canonical_sha256({k: v for k, v in dossier.items() if k != "dossier_sha256"})
    if (
        dossier_sha != calculated_dossier_sha
        or dossier_sha != str(row.get("dossier_sha256") or "").lower()
        or dossier_sha != str(dossier_ref.get("dossier_sha256") or "").lower()
        or str(dossier.get("dossier_id") or "") != str(row.get("dossier_id") or "")
    ):
        raise ValueError("approved Decision Dossier SHA-256 or identity is stale")

    decisions = dossier.get("decisions")
    if not isinstance(decisions, list):
        raise ValueError("approved Decision Dossier has no decision list")
    decision = next((
        item for item in decisions
        if isinstance(item, Mapping) and str(item.get("decision_id") or "") == str(row.get("decision_id") or "")
    ), None)
    if decision is None:
        raise ValueError("approved decision_id is not present in its immutable Dossier")
    subject = str(row.get("field_path") or "")
    if not subject or subject != str(decision.get("subject") or ""):
        raise ValueError("approved Lifecycle field_path does not match the Dossier decision subject")
    if str(row.get("issue_id") or "") != str(decision.get("issue_id") or ""):
        raise ValueError("approved Lifecycle issue_id does not match the Dossier decision")
    option_id = str(row.get("option_id") or "")
    options = decision.get("options")
    if not isinstance(options, list):
        raise ValueError("approved Dossier decision has no declared alternatives")
    option = next((
        item for item in options
        if isinstance(item, Mapping) and str(item.get("option_id") or "") == option_id
    ), None)
    if option is None or option.get("value") is None:
        raise ValueError("approved option_id is no longer present in the Dossier alternatives")
    if canonical_sha256(option.get("value")) != canonical_sha256(row.get("selected_value")):
        raise ValueError("approved selected_value differs from the immutable Dossier option value")

    assessment = decision.get("assessment") if isinstance(decision.get("assessment"), Mapping) else {}
    selected_evidence_ids = sorted(set(
        list(option.get("source_evidence_ids") or [])
        + list(option.get("supporting_evidence_ids") or [])
        + list(option.get("challenging_evidence_ids") or [])
        + list(assessment.get("evidence_ids") or [])
    ))
    if selected_evidence_ids != sorted(set(row.get("evidence_ids") or [])):
        raise ValueError("Lifecycle approval Evidence IDs differ from the selected Dossier alternative")
    if not selected_evidence_ids:
        raise ValueError("approved Dossier alternative has no source EvidenceRefs")

    all_evidence_ids = set(selected_evidence_ids)
    for candidate in options:
        if not isinstance(candidate, Mapping):
            raise ValueError("Dossier alternative list contains a malformed option")
        all_evidence_ids.update(candidate.get("source_evidence_ids") or [])
        all_evidence_ids.update(candidate.get("supporting_evidence_ids") or [])
        all_evidence_ids.update(candidate.get("challenging_evidence_ids") or [])
    all_evidence_ids.update(assessment.get("evidence_ids") or [])
    evidence_refs = _decision_evidence_refs(
        dossier, sorted(str(item) for item in all_evidence_ids), subject=subject,
    )
    refs_by_id = {item["evidence_id"]: item for item in evidence_refs}

    candidates = []
    for candidate in options:
        ids = sorted(set(
            list(candidate.get("source_evidence_ids") or [])
            + list(candidate.get("supporting_evidence_ids") or [])
            + list(candidate.get("challenging_evidence_ids") or [])
        ))
        candidate_refs = [refs_by_id[item] for item in ids if item in refs_by_id]
        candidates.append({
            "candidate_id": str(candidate["option_id"]),
            "value": candidate.get("value"),
            "evidence_refs": candidate_refs,
            "compatibility_status": "NOT_ASSESSED",
        })
    selected_refs = [
        refs_by_id[item] for item in selected_evidence_ids if item in refs_by_id
    ]
    if not selected_refs:
        raise ValueError("approved option has no resolvable source EvidenceRefs")

    approval_payload = {
        "decision_record_id": str(row.get("decision_record_id") or ""),
        "project_run_id": parent_run_id,
        "new_project_run_id": run_id,
        "decision_id": str(row.get("decision_id") or ""),
        "issue_id": str(row.get("issue_id") or ""),
        "field_path": subject,
        "option_id": option_id,
        "selected_value": row.get("selected_value"),
        "approved_by": str(row.get("approved_by") or ""),
        "approved_at": row.get("approved_at"),
        "rationale": str(row.get("rationale") or ""),
        "dossier_id": str(row.get("dossier_id") or ""),
        "dossier_sha256": dossier_sha,
        "evidence_ids": selected_evidence_ids,
    }
    if not all(approval_payload[key] for key in (
        "decision_record_id", "approved_by", "rationale", "dossier_id", "dossier_sha256"
    )):
        raise ValueError("Lifecycle approval is missing immutable identity or approver metadata")
    approval_ref = {
        "object_type": "LifecycleScientificDecisionRecord",
        "object_id": approval_payload["decision_record_id"],
        "schema_version": "1.0.0",
        "sha256": canonical_sha256(approval_payload),
    }
    record = {
        "decision_id": str(row["decision_id"]),
        "subject": subject,
        "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
        "status": "APPROVED_BY_USER",
        "selected_value": row["selected_value"],
        "source_evidence_refs": selected_refs,
        "applicable_scope": (
            str(decision.get("applicable_scope"))
            if subject == "finite_cluster_candidate_selection"
            and str(decision.get("applicable_scope") or "").startswith("CandidateSet ")
            else (
                f"Project {child['project_id']}; parent Run {parent_run_id}; "
                f"child revision {run_id}; Dossier {row['dossier_id']}@{dossier_sha}"
            )
        ),
        "candidates": candidates,
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [],
        "requires_user_approval": False,
        "approval_ref": approval_ref,
        "missing_information": [],
        "minimum_questions": [],
    }
    validate_object(record, "DecisionRecord")
    return record


def _approved_decision_consumption_error(planner_result: Mapping[str, Any],
                                         records: list[Mapping[str, Any]]) -> str | None:
    recipe = planner_result.get("model_recipe")
    proposals = planner_result.get("decision_proposals")
    proposals = proposals if isinstance(proposals, list) else []
    for decision in records:
        subject = str(decision.get("subject") or "")
        if any(isinstance(item, Mapping) and str(item.get("subject") or "") == subject for item in proposals):
            return f"Task 2 proposed the already-approved subject again: {subject}"
        if subject == "finite_cluster_candidate_selection":
            parameter_pipeline = planner_result.get("finite_cluster_parameter_pipeline_result")
            parameter_pipeline = parameter_pipeline if isinstance(parameter_pipeline, Mapping) else {}
            candidate_set = parameter_pipeline.get("parameter_candidate_set")
            resolution = parameter_pipeline.get("candidate_resolution")
            if not isinstance(candidate_set, Mapping) or not isinstance(resolution, Mapping):
                return "Task 2 did not return a parameter candidate set and Resolver result for the approved candidate selection"
            if (
                not str(decision.get("applicable_scope") or "").startswith("CandidateSet ")
                or resolution.get("selected_candidate_ids") != [decision.get("selected_value")]
                or resolution.get("requires_decision") is not False
                or resolution.get("decision_status") != "NO_DECISION_REQUIRED"
                or decision.get("decision_id") not in (resolution.get("provenance") or {}).get("approved_decision_ids", [])
                or not isinstance(candidate_set.get("geometry_candidates"), list)
                or decision.get("selected_value") not in {
                    item.get("candidate_id") for item in candidate_set.get("geometry_candidates", [])
                    if isinstance(item, Mapping)
                }
            ):
                return "Task 2 did not consume the exact approved finite-cluster candidate selection through the Resolver"
            continue
        if not isinstance(recipe, Mapping):
            return f"Task 2 returned no ModelRecipe after receiving attached approval for {subject}"
        retained = [
            item for item in recipe.get("decision_records", [])
            if isinstance(item, Mapping)
            and item.get("decision_id") == decision.get("decision_id")
            and item.get("approval_ref") == decision.get("approval_ref")
            and item.get("status") == "APPROVED_BY_USER"
        ]
        if len(retained) != 1:
            return f"Task 2 did not retain exactly one canonical approved DecisionRecord for {subject}"
        target = {
            "model_recipe.model_type": ("model_type",),
            "model_recipe.composition": ("composition",),
            "model_recipe.topology": ("topology",),
            "model_recipe.electronic_state.charge": ("electronic_state", "charge"),
            "model_recipe.electronic_state.multiplicity": ("electronic_state", "multiplicity"),
            "model_recipe.electronic_state.spin_label": ("electronic_state", "spin_label"),
        }.get(subject)
        if target is None:
            return f"Task 2 does not expose a canonical ModelRecipe field for approved subject {subject}"
        value: Any = recipe
        for part in target:
            value = value.get(part) if isinstance(value, Mapping) else None
        selected = decision.get("selected_value")
        if subject == "model_recipe.model_type":
            planner_module = importlib.import_module(
                "pipeline_contracts.scientific_planning.model_recipe_planner"
            )
            selected = planner_module._normalise_model_type(selected)
        if canonical_sha256(value) != canonical_sha256(selected):
            return f"Task 2 did not apply the approved selected_value to the current field {subject}"
    return None


def _semantic_component_context(
    pipeline, run_id: str, manifest: Mapping[str, Any],
    profile_path: str | Path | None = None,
) -> dict[str, Any]:
    """Load current same-Run context only after explicit Structure Selection.

    Initial Task 1/Task 2 model-family decisions predate structure-scope
    selection in the existing lifecycle. Do not rebuild Task 1 here or change
    that established decision flow. ComponentPlan compilation is deferred
    until a persisted Selection Record exists. A present-but-stale Selection
    is returned as INVALID and is never silently treated as "not selected".
    """
    root = pipeline._run_root(run_id)
    selection_path = root / "structure_selection.json"
    if not selection_path.is_file():
        return {
            "project_profile": {},
            "profile_sha256": "",
            "profile_source": "",
            "profile_path": None,
            "structure_inventory": None,
            "structure_selection": None,
            "scope_status": "NOT_SELECTED",
            "scope_error": "Structure Selection has not yet been explicitly persisted; ComponentPlan compilation is deferred until after target selection.",
        }

    try:
        validated_scope = pipeline.validate_structure_selection(run_id)
        inventory = validated_scope.get("inventory")
        selection = validated_scope.get("selection")
        if not isinstance(inventory, Mapping) or not isinstance(selection, Mapping):
            raise ValueError("ProjectPipeline did not return a validated Inventory and Selection mapping")
        inventory = dict(inventory)
        selection = dict(selection)
        inventory_provenance = inventory.get("provenance")
        if not isinstance(inventory_provenance, Mapping):
            raise ValueError("Structure Inventory provenance is missing")

        profile_source = str(inventory_provenance.get("project_profile_source") or "")
        profile_path_value = inventory_provenance.get("project_profile_path")
        if profile_source == "Manifest.profile_overlay.values":
            overlay = manifest.get("profile_overlay")
            overlay = overlay if isinstance(overlay, Mapping) else {}
            embedded = overlay.get("values")
            if not isinstance(embedded, Mapping):
                raise ValueError("Manifest embedded Project Profile values are unavailable")
            profile = dict(embedded)
            profile_sha = canonical_sha256(profile)
        elif isinstance(profile_path_value, str) and profile_path_value.strip():
            retained_path = Path(profile_path_value).expanduser().resolve(strict=True)
            profile_bytes = retained_path.read_bytes()
            profile = json.loads(profile_bytes.decode("utf-8"))
            if not isinstance(profile, Mapping):
                raise ValueError("retained Project Profile must be a JSON object")
            profile = dict(profile)
            profile_sha = hashlib.sha256(profile_bytes).hexdigest()
            if profile_sha != str(inventory_provenance.get("project_profile_sha256") or "").lower():
                raise ValueError("retained Project Profile bytes do not match the Inventory SHA")
            if profile_path is not None:
                requested_path = Path(profile_path).expanduser().resolve(strict=True)
                if hashlib.sha256(requested_path.read_bytes()).hexdigest() != profile_sha:
                    raise ValueError("requested Project Profile does not match the selected Run's retained Profile SHA")
            profile_path_value = str(retained_path)
        else:
            raise ValueError("Structure Inventory does not retain a verifiable Project Profile source")

        return {
            "project_profile": profile,
            "profile_sha256": profile_sha,
            "profile_source": profile_source,
            "profile_path": str(profile_path_value) if profile_path_value else None,
            "structure_inventory": inventory,
            "structure_selection": selection,
            "scope_status": "VALID",
        }
    except (AttributeError, KeyError, OSError, TypeError, ValueError, RuntimeError) as exc:
        return {
            "project_profile": {},
            "profile_sha256": "",
            "profile_source": "",
            "profile_path": None,
            "structure_inventory": None,
            "structure_selection": None,
            "scope_status": "INVALID",
            "scope_error": f"{type(exc).__name__}: {exc}",
        }

def _persist_finite_cluster_candidate_set(
    run_root: str | Path,
    candidate_pipeline_result: Mapping[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Validate and persist an unselected finite-cluster geometry sidecar.

    This is a planning artifact only. It never invokes a Builder or selects a
    candidate. The immutable filename and reference are bound to the engine's
    candidate-set identity/SHA, independently of the legacy topology space.
    """
    if not isinstance(candidate_pipeline_result, Mapping):
        return None, None
    result = deepcopy(dict(candidate_pipeline_result))
    raw_candidate_set = result.get("candidate_set")
    if not isinstance(raw_candidate_set, Mapping):
        return result, None

    from .finite_cluster_candidates import validate_finite_cluster_candidate_set

    candidate_set = dict(raw_candidate_set)
    validate_finite_cluster_candidate_set(candidate_set)
    candidate_set_sha = str(candidate_set.get("candidate_set_sha256") or "")
    candidate_set_id = str(candidate_set.get("candidate_set_id") or "")
    if len(candidate_set_sha) != 64 or not candidate_set_id:
        raise ValueError(
            "FINITE_CLUSTER candidate sidecar must carry its immutable candidate_set_id and SHA-256"
        )

    sidecar_directory = Path(run_root) / "candidate_sets"
    sidecar_directory.mkdir(parents=True, exist_ok=True)
    sidecar_path = sidecar_directory / f"{candidate_set_id}-{candidate_set_sha}.json"
    artifact_sha = canonical_sha256(candidate_set)
    write_immutable_json(sidecar_path, candidate_set)
    sidecar_ref = {
        "semantic_role": "FINITE_CLUSTER_GEOMETRY_CANDIDATES",
        "candidate_set_id": candidate_set_id,
        "candidate_set_sha256": candidate_set_sha,
        "artifact_sha256": artifact_sha,
        "path": str(sidecar_path),
        "selection_status": str(
            (candidate_set.get("shape_resolution") or {}).get("selection_status")
            or "NOT_SELECTED"
        ),
        "scientific_approval": False,
    }
    result["candidate_set_sidecar_ref"] = sidecar_ref
    result["candidate_set_sidecar_path"] = str(sidecar_path)
    result["candidate_set_artifact_sha256"] = artifact_sha
    return result, sidecar_ref


def _register_validated_parameter_candidate_artifact(
    planner_result: dict[str, Any],
    *,
    run_root: str | Path,
    data_analysis_api=None,
    data_analysis_project_root: str | Path | None = None,
) -> dict[str, Any] | None:
    """Register the exact independently validated finite-cluster bytes in Data_analysis.

    Registration is optional only when the Data_analysis API is not configured.
    When configured, any identity/SHA/read-back error is fail-closed and updates
    the immutable planner handoff before it is persisted.
    """
    parameter_pipeline = planner_result.get("finite_cluster_parameter_pipeline_result")
    if not isinstance(parameter_pipeline, Mapping):
        return None
    parameter_pipeline = deepcopy(dict(parameter_pipeline))
    handoff = parameter_pipeline.get("builder_handoff")
    if not isinstance(handoff, Mapping) or handoff.get("status") != "VALIDATED_UNAPPROVED_STRUCTURE_CANDIDATE":
        return None
    handoff = deepcopy(dict(handoff))
    output_record = handoff.get("output_record")
    if not isinstance(output_record, Mapping):
        raise ValueError("validated finite-cluster handoff has no Builder output_record")
    output_record = deepcopy(dict(output_record))
    source_path_value = output_record.get("path")
    declared_sha = str(output_record.get("sha256") or "").lower()
    if not isinstance(source_path_value, str) or not source_path_value.strip():
        raise ValueError("validated finite-cluster output_record.path is missing")
    if len(declared_sha) != 64 or any(char not in "0123456789abcdef" for char in declared_sha):
        raise ValueError("validated finite-cluster output_record.sha256 is invalid")

    root = Path(run_root).expanduser().resolve(strict=True)
    output_root = (root / "structure_candidates" / "finite_cluster_parameter").resolve()
    source_path = Path(source_path_value).expanduser().resolve(strict=True)
    if not source_path.is_relative_to(output_root):
        raise ValueError("finite-cluster Builder output escaped the current Project Run output directory")
    if source_path.suffix.lower() != ".extxyz" or _sha(source_path) != declared_sha:
        raise ValueError("finite-cluster Builder output bytes/format do not match the validated output record")
    if output_record.get("format") != "extxyz" or output_record.get("size_bytes") != source_path.stat().st_size:
        raise ValueError("finite-cluster Builder output format or byte size changed after read-back validation")

    if data_analysis_api is None:
        handoff["artifact_registration_status"] = "DATA_ANALYSIS_API_NOT_CONFIGURED"
        parameter_pipeline["artifact_registration"] = "NOT_PERFORMED"
        parameter_pipeline["execution"] = deepcopy(dict(parameter_pipeline.get("execution") or {}))
        parameter_pipeline["execution"]["artifact_registration"] = "NOT_PERFORMED"
        parameter_pipeline["builder_handoff"] = handoff
        planner_result["finite_cluster_parameter_pipeline_result"] = parameter_pipeline
        candidate_pipeline = planner_result.get("candidate_pipeline_result")
        if isinstance(candidate_pipeline, Mapping):
            candidate_pipeline = deepcopy(dict(candidate_pipeline))
            candidate_pipeline["parameter_candidate_pipeline"] = deepcopy(parameter_pipeline)
            planner_result["candidate_pipeline_result"] = candidate_pipeline
        return None

    registry_root = str(
        data_analysis_project_root
        or (root / "model_candidates")
    )
    component_plan = planner_result.get("component_plan")
    component_plan = component_plan if isinstance(component_plan, Mapping) else {}
    refs = component_plan.get("source_evidence_refs")
    source_artifact_ids = sorted({
        str(ref[key])
        for ref in (refs if isinstance(refs, list) else [])
        if isinstance(ref, Mapping)
        for key in ("artifact_id", "source_artifact_id")
        if isinstance(ref.get(key), str) and ref.get(key).strip()
    })
    try:
        registered = data_analysis_api.register_derived_artifact(
            registry_root,
            str(source_path),
            source_artifact_ids=source_artifact_ids,
            format_id="extxyz",
            provenance={
                "plugin": "build_selected_finite_cluster_candidate",
                "builder_operation_id": "build_selected_finite_cluster_candidate",
                "validator_operation_id": "validate_selected_finite_cluster_candidate_readback",
                "candidate_set_id": handoff.get("output_record", {}).get("candidate_set_id")
                or (parameter_pipeline.get("parameter_candidate_set") or {}).get("candidate_set_id"),
                "candidate_set_sha256": handoff.get("output_record", {}).get("candidate_set_sha256")
                or (parameter_pipeline.get("parameter_candidate_set") or {}).get("candidate_set_sha256"),
                "output_sha256": declared_sha,
                "validation_report_sha256": handoff.get("validation_report_sha256"),
                "scientific_approval": False,
                "artifact_approval": "NOT_APPROVED",
                "freeze_status": "NOT_FROZEN",
                "lifecycle_status": "PENDING_REVIEW",
            },
        )
        artifact_id = str(registered.get("artifact_id") or "") if isinstance(registered, Mapping) else ""
        registered_sha = str(registered.get("sha256") or "").lower() if isinstance(registered, Mapping) else ""
        if not artifact_id or registered_sha != declared_sha:
            raise ValueError("Data_analysis registration did not preserve the validated extxyz Artifact SHA")
        resolved_value = data_analysis_api.resolve_artifact_path(registry_root, artifact_id)
        if not resolved_value:
            raise ValueError("Data_analysis could not resolve the registered finite-cluster Artifact")
        resolved_path = Path(resolved_value).expanduser().resolve(strict=True)
        if not resolved_path.is_file() or _sha(resolved_path) != declared_sha:
            raise ValueError("registered finite-cluster Artifact bytes failed exact SHA-256 read-back")
        artifact_ref = {
            "artifact_id": artifact_id,
            "sha256": declared_sha,
            "artifact_sha256": declared_sha,
            "source_system": "Data_analysis",
            "verified": True,
            "uri": resolved_path.as_uri(),
        }
        output_record["registered_path"] = str(resolved_path)
        output_record["artifact_ref"] = artifact_ref
        handoff["output_record"] = output_record
        handoff["artifact_ref"] = artifact_ref
        handoff["registered_output_path"] = str(resolved_path)
        handoff["artifact_registration_status"] = "REGISTERED_VERIFIED"
        parameter_pipeline["artifact_ref"] = artifact_ref
        parameter_pipeline["artifact_registration"] = "REGISTERED_VERIFIED"
        parameter_pipeline["builder_handoff"] = handoff
        parameter_pipeline["execution"] = deepcopy(dict(parameter_pipeline.get("execution") or {}))
        parameter_pipeline["execution"]["artifact_registration"] = "REGISTERED_VERIFIED"
        planner_result["finite_cluster_parameter_pipeline_result"] = parameter_pipeline
        candidate_pipeline = planner_result.get("candidate_pipeline_result")
        if isinstance(candidate_pipeline, Mapping):
            candidate_pipeline = deepcopy(dict(candidate_pipeline))
            candidate_pipeline["parameter_candidate_pipeline"] = deepcopy(parameter_pipeline)
            planner_result["candidate_pipeline_result"] = candidate_pipeline
        return artifact_ref
    except Exception as exc:
        handoff["artifact_registration_status"] = "FAILED"
        handoff["artifact_registration_error"] = f"{type(exc).__name__}: {exc}"
        handoff["status"] = "ARTIFACT_REGISTRATION_FAILED"
        handoff["reason"] = (
            str(handoff.get("reason") or "")
            + f" Data_analysis Artifact registration failed: {type(exc).__name__}: {exc}"
        ).strip()
        parameter_pipeline["artifact_registration"] = "FAILED"
        parameter_pipeline["status"] = "ARTIFACT_REGISTRATION_FAILED"
        parameter_pipeline["builder_handoff"] = handoff
        parameter_pipeline["execution"] = deepcopy(dict(parameter_pipeline.get("execution") or {}))
        parameter_pipeline["execution"]["artifact_registration"] = "FAILED"
        planner_result["finite_cluster_parameter_pipeline_result"] = parameter_pipeline
        candidate_pipeline = planner_result.get("candidate_pipeline_result")
        if isinstance(candidate_pipeline, Mapping):
            candidate_pipeline = deepcopy(dict(candidate_pipeline))
            candidate_pipeline["parameter_candidate_pipeline"] = deepcopy(parameter_pipeline)
            planner_result["candidate_pipeline_result"] = candidate_pipeline
        planner_result["artifact_registration_diagnostics"] = [{
            "code": "FINITE_CLUSTER_ARTIFACT_REGISTRATION_FAILED",
            "message": handoff["artifact_registration_error"],
            "output_sha256": declared_sha,
        }]
        return None




def prepare_manifest_model_planning(
    pipeline, run_id: str, *, profile_path: str | Path | None = None,
    data_analysis_api=None, data_analysis_project_root: str | Path | None = None,
    capability_routes: Mapping[str, Any] | None = None,
    semantic_transport=None,
    fragment_records: Sequence[Mapping[str, Any]] | None = None,
    candidate_space: Mapping[str, Any] | None = None,
    candidate_limits: Mapping[str, Any] | None = None,
    builder_context: Mapping[str, Any] | None = None,
    resolver_policy: Mapping[str, Any] | None = None,
    ranking_provider=None,
    scientific_context_store=None,
    information_gap_loop=None,
    request_mode: str | None = None,
    workflow_plan_adapter=None,
    source_resolutions: list[Mapping[str, Any]] | None = None,
    target_id: str | None = None,
) -> dict:
    """Run Task 1 -> Task 2 and persist the existing seven-object PlanningBundle.

    The sibling modules are imported by their fixed public API paths. Missing
    implementations are reported as IMPLEMENTATION_GAP, not replaced by a
    hand-authored ModelSpec or a local chemistry algorithm.
    """
    info = pipeline.lifecycle.run_info(run_id)
    project_id = str(info["project_id"])
    manifest = pipeline.lifecycle.manifest(run_id)
    run_root = pipeline._run_root(run_id)

    # Validate the complete Lifecycle approval lineage before invoking Task 1 or
    # writing any planning input. Invalid cross-Run Dossiers must have no planning
    # or downstream side effects.
    try:
        approval_rows = pipeline.lifecycle.approved_scientific_decisions_for_revision(run_id)
        canonical_approvals = [
            _lifecycle_decision_to_task2_record(pipeline, run_id, row)
            for row in approval_rows
        ]
        # Task 2 owns only ModelRecipe subjects. Other scientific decisions are
        # still validated here, then routed through the existing Planning Core
        # decision_overrides boundary so they remain in ResearchPlan/MethodPlan.
        approved_decisions = [
            item for item in canonical_approvals
            if (
                str(item.get("subject") or "").startswith("model_recipe.")
                or str(item.get("subject") or "") == "finite_cluster_candidate_selection"
            )
        ]
        planning_decision_overrides = []
        canonical_by_id = {
            str(item.get("decision_id")): item for item in canonical_approvals
        }
        for row in approval_rows:
            canonical = canonical_by_id[str(row.get("decision_id") or "")]
            if canonical in approved_decisions:
                continue
            planning_decision_overrides.append({
                "decision_record_id": str(row["decision_record_id"]),
                "decision_id": str(row["decision_id"]),
                "field_path": str(row["field_path"]),
                "value": row.get("selected_value"),
                "option_id": str(row["option_id"]),
                "approved_by": str(row["approved_by"]),
                "dossier_sha256": str(row["dossier_sha256"]),
                "evidence_ids": list(row.get("evidence_ids") or []),
                "source_evidence_refs": list(canonical.get("source_evidence_refs") or []),
            })
    except (KeyError, OSError, TypeError, ValueError, RuntimeError) as exc:
        return {
            "status": "BLOCKED",
            "stage": "APPROVED_DECISION_VALIDATION",
            "diagnostics": [{
                "code": "INVALID_APPROVAL",
                "error_type": type(exc).__name__,
                "message": str(exc),
            }],
            "planning_input": None,
            "planning_input_path": None,
            "planning_input_sha256": None,
            "no_builder_invoked": True,
            "no_artifact_registered": True,
            "workflow_created": False,
        }

    manifest_path = run_root / "manifest.json"
    if not manifest_path.is_file():
        return {
            "status": "IMPLEMENTATION_GAP",
            "stage": "MANIFEST_ADAPTER",
            "diagnostics": [{"code": "RUN_MANIFEST_NOT_PERSISTED", "path": str(manifest_path)}],
            "planning_input": None,
        }
    manifest_sha = _sha(manifest_path)

    manifest_adapter = _load_required_model_flow_function(
        "pipeline_contracts.scientific_planning.manifest_adapter",
        "adapt_manifest_for_scientific_planning",
    )
    if manifest_adapter is None:
        return {
            "status": "IMPLEMENTATION_GAP",
            "stage": "MANIFEST_ADAPTER",
            "diagnostics": [{
                "code": "MANIFEST_PLANNING_ADAPTER_UNAVAILABLE",
                "message": "Task 1 public API is not present in this checkout; merge/retarget the sibling adapter PR before integrated execution.",
            }],
            "manifest_sha256": manifest_sha,
        }
    planning_input = manifest_adapter(
        manifest, project_id=project_id, project_run_id=run_id,
        manifest_sha256=manifest_sha,
    )
    if not isinstance(planning_input, Mapping):
        raise TypeError("Task 1 Manifest adapter must return a Mapping")
    if planning_input.get("schema_version") != "manifest-planning-input/v1":
        raise ValueError("Task 1 Manifest adapter returned the wrong schema version")
    identity = planning_input.get("project") or {}
    provenance = planning_input.get("provenance") or {}
    if (str(identity.get("project_id") or "") != project_id
            or str(identity.get("project_run_id") or "") != run_id
            or str(provenance.get("manifest_sha256") or "").lower() != manifest_sha.lower()):
        raise ValueError("Task 1 adapter output does not match this immutable Project Run")
    planning_input = dict(planning_input)
    raw_source_resolutions = (
        source_resolutions if source_resolutions is not None
        else manifest.get("source_resolutions")
    )
    resolved_source_rows = deepcopy(raw_source_resolutions) if isinstance(raw_source_resolutions, list) else []
    # Load the current Project Profile, immutable target Inventory and explicit
    # Selection before semantic compilation. A selected multi-target Run is
    # compiled only for the exact target_id supplied by its dispatcher.
    semantic_context = _semantic_component_context(
        pipeline, run_id, manifest, profile_path=profile_path,
    )

    selection_validator = getattr(pipeline, "validate_structure_selection", None)
    selected_target_id = str(target_id or "").strip() or None
    target_scope = None
    if callable(selection_validator):
        try:
            target_scope = selection_validator(run_id)
        except (FileNotFoundError, KeyError, OSError, TypeError, ValueError, RuntimeError):
            target_scope = None
    if target_scope is not None:
        selected_ids = [
            str(value) for value in ((target_scope.get("selection") or {}).get("selected_target_ids") or [])
        ]
        inventory_targets = list((target_scope.get("inventory") or {}).get("targets") or [])
        if selected_target_id is None:
            if len(selected_ids) == 1:
                selected_target_id = selected_ids[0]
            elif len(selected_ids) > 1:
                return {
                    "status": "BLOCKED",
                    "stage": "TARGET_SCOPED_PLANNING",
                    "diagnostics": [{
                        "code": "TARGET_SCOPE_REQUIRED",
                        "message": "Manifest-first Task 2 planning requires a separate exact target_id for each selected target.",
                        "selected_target_ids": selected_ids,
                    }],
                    "no_builder_invoked": True,
                    "no_artifact_registered": True,
                    "workflow_created": False,
                }
        if selected_target_id:
            matches = [
                item for item in inventory_targets
                if isinstance(item, Mapping) and str(item.get("target_id") or "") == selected_target_id
            ]
            if selected_target_id not in selected_ids or len(matches) != 1:
                return {
                    "status": "BLOCKED",
                    "stage": "TARGET_SCOPED_PLANNING",
                    "diagnostics": [{
                        "code": "SELECTED_TARGET_SCOPE_INVALID",
                        "target_id": selected_target_id,
                        "selected_target_ids": selected_ids,
                        "matching_inventory_target_count": len(matches),
                    }],
                    "no_builder_invoked": True,
                    "no_artifact_registered": True,
                    "workflow_created": False,
                }
            project_identity = planning_input.get("project")
            if not isinstance(project_identity, Mapping):
                raise ValueError("Task 1 Project identity is malformed before target-scoped decision use")
            planning_input["project"] = {**dict(project_identity), "target_id": selected_target_id}
            provenance_value = planning_input.get("provenance") or {}
            if not isinstance(provenance_value, Mapping):
                raise ValueError("Task 1 provenance is malformed before target-scoped planning")
            planning_input["provenance"] = {
                **dict(provenance_value),
                "structure_inventory_sha256": str((target_scope.get("inventory") or {}).get("inventory_sha256") or ""),
                "structure_selection_sha256": str((target_scope.get("selection") or {}).get("selection_sha256") or ""),
                "selected_target_id": selected_target_id,
            }
            selected_target = matches[0]
            target_source_records = [
                dict(item) for item in (selected_target.get("source_records") or [])
                if isinstance(item, Mapping)
            ]
            all_target_rows = [
                item for item in inventory_targets if isinstance(item, Mapping)
            ]
            evidence_owners: dict[str, list[str]] = {}
            for inventory_target in all_target_rows:
                owner_id = str(inventory_target.get("target_id") or "")
                for evidence_id in inventory_target.get("source_evidence_ids") or []:
                    evidence_owners.setdefault(str(evidence_id), []).append(owner_id)
            planning_input["target_scope"] = {
                "target_id": selected_target_id,
                "source_paths": sorted({
                    str(item.get("source_path")) for item in target_source_records
                    if item.get("source_path")
                }),
                "source_evidence_ids": sorted({
                    str(evidence_id)
                    for evidence_id in (selected_target.get("source_evidence_ids") or [])
                    if str(evidence_id)
                }),
                "evidence_owners": {
                    evidence_id: sorted(set(owner_ids))
                    for evidence_id, owner_ids in sorted(evidence_owners.items())
                },
                "target_identity_sha256": str(selected_target.get("identity_sha256") or ""),
                "model_family": selected_target.get("model_family"),
                "role": selected_target.get("role"),
                "target_manifest_records": [
                    {
                        "source_path": str(item.get("source_path") or ""),
                        "source_sha256": str(item.get("source_sha256") or ""),
                        "evidence_ids": list(item.get("evidence_ids") or []),
                        "raw_record": deepcopy(dict(item.get("raw_record") or {})),
                    }
                    for item in target_source_records
                    if str(item.get("source_type") or "").casefold() == "manifest"
                    and isinstance(item.get("raw_record"), Mapping)
                ],
            }
    elif selected_target_id:
        return {
            "status": "BLOCKED",
            "stage": "TARGET_SCOPED_PLANNING",
            "diagnostics": [{
                "code": "STRUCTURE_SELECTION_REQUIRED_OR_STALE",
                "message": "An explicit target_id cannot be planned without a currently validated Inventory and SelectionRecord.",
            }],
            "no_builder_invoked": True,
            "no_artifact_registered": True,
            "workflow_created": False,
        }

    try:
        planning_input, source_resolution_projection = _merge_source_resolutions_into_planning_input(
            planning_input, resolved_source_rows, selected_target_id=selected_target_id,
        )
    except (TypeError, ValueError) as exc:
        return {
            "status": "BLOCKED",
            "stage": "SOURCE_RESOLUTIONS",
            "diagnostics": [{
                "code": "SOURCE_RESOLUTION_EVIDENCE_INVALID",
                "error_type": type(exc).__name__,
                "message": str(exc),
            }],
            "planning_input": planning_input,
            "no_builder_invoked": True,
            "no_artifact_registered": True,
            "workflow_created": False,
            "calculation_plan_created": False,
        }

    scope_root = (
        run_root / "target_scopes" / canonical_sha256({"target_id": selected_target_id})[:20]
        if target_id and selected_target_id else run_root
    )
    scope_root.mkdir(parents=True, exist_ok=True)
    planning_input_path = scope_root / "manifest_planning_input.json"
    # A Run may be replanned after a separately verified USER_ANSWER or an
    # approved decision revision. Preserve the first immutable object and give
    # each distinct Task-1 payload its own deterministic custody path.
    if planning_input_path.is_file():
        existing_input = json.loads(planning_input_path.read_text(encoding="utf-8"))
        if not isinstance(existing_input, Mapping):
            raise ValueError("existing immutable Manifest Planning Input is not a JSON object")
        if canonical_sha256(existing_input) != canonical_sha256(planning_input):
            planning_input_path = scope_root / (
                "manifest_planning_input-" + canonical_sha256(planning_input)[:20] + ".json"
            )
    write_immutable_json(planning_input_path, planning_input)

    owner_decisions = []
    owner_record_reader = getattr(
        pipeline.lifecycle, "owner_scientific_decision_records_for_run", None,
    )
    owner_rows = list(owner_record_reader(run_id)) if callable(owner_record_reader) else []
    active_owner_rows = [
        row for row in owner_rows
        if isinstance(row, Mapping) and row.get("status") == "APPROVED"
    ]
    if active_owner_rows and not selected_target_id:
        return {
            "status": "BLOCKED",
            "stage": "OWNER_DECISION_VALIDATION",
            "diagnostics": [{
                "code": "OWNER_DECISION_TARGET_SCOPE_UNAVAILABLE",
                "message": "Formal Owner DecisionRecords cannot be consumed without one exact selected target for this Project Run.",
            }],
            "planning_input": planning_input,
            "no_builder_invoked": True,
            "no_artifact_registered": True,
            "workflow_created": False,
        }
    if selected_target_id:
        active_keys = {
            (str(row.get("target_id") or ""), str(row.get("field_path") or ""))
            for row in active_owner_rows
        }
        expired_current = [
            row for row in owner_rows
            if isinstance(row, Mapping)
            and row.get("status") == "EXPIRED"
            and str(row.get("target_id") or "") == selected_target_id
            and (selected_target_id, str(row.get("field_path") or "")) not in active_keys
        ]
        if expired_current:
            return {
                "status": "BLOCKED",
                "stage": "OWNER_DECISION_VALIDATION",
                "diagnostics": [{
                    "code": "OWNER_DECISION_EXPIRED",
                    "decision_record_id": row.get("decision_record_id"),
                    "decision_key": row.get("field_path"),
                    "target_id": selected_target_id,
                    "expires_at": row.get("expires_at"),
                } for row in expired_current],
                "planning_input": planning_input,
                "no_builder_invoked": True,
                "no_artifact_registered": True,
                "workflow_created": False,
            }
    if active_owner_rows:
        expected_context_refs = [
            {
                "ref_type": "PROJECT_RUN_MANIFEST",
                "project_id": project_id,
                "project_run_id": run_id,
                "sha256": str(provenance.get("manifest_sha256") or "").lower(),
            },
            {
                "ref_type": "STRUCTURE_INVENTORY",
                "project_run_id": run_id,
                "sha256": str((target_scope.get("inventory") or {}).get("inventory_sha256") or ""),
            },
            {
                "ref_type": "STRUCTURE_SELECTION",
                "project_run_id": run_id,
                "sha256": str((target_scope.get("selection") or {}).get("selection_sha256") or ""),
            },
            {"ref_type": "TARGET", "project_run_id": run_id, "target_id": selected_target_id},
        ]
        source_refs_by_id = {
            str(item.get("evidence_id")): dict(item)
            for item in planning_input.get("evidence_refs", [])
            if isinstance(item, Mapping) and item.get("evidence_id")
        }
        for owner_row in active_owner_rows:
            if str(owner_row.get("target_id") or "") != selected_target_id:
                return {
                    "status": "BLOCKED",
                    "stage": "OWNER_DECISION_VALIDATION",
                    "diagnostics": [{
                        "code": "OWNER_DECISION_TARGET_MISMATCH",
                        "decision_record_id": owner_row.get("decision_record_id"),
                        "record_target_id": owner_row.get("target_id"),
                        "selected_target_id": selected_target_id,
                    }],
                    "planning_input": planning_input,
                    "no_builder_invoked": True,
                    "no_artifact_registered": True,
                    "workflow_created": False,
                }
            decision_record = owner_row.get("decision_record")
            if not isinstance(decision_record, Mapping):
                return {
                    "status": "BLOCKED", "stage": "OWNER_DECISION_VALIDATION",
                    "diagnostics": [{"code": "OWNER_DECISION_RECORD_INVALID"}],
                    "planning_input": planning_input,
                    "no_builder_invoked": True, "no_artifact_registered": True,
                    "workflow_created": False,
                }
            stored_source_refs = owner_row.get("source_refs") or []
            if any(
                not isinstance(ref, Mapping)
                or str(ref.get("evidence_id") or "") not in source_refs_by_id
                or canonical_sha256(source_refs_by_id[str(ref.get("evidence_id"))]) != canonical_sha256(dict(ref))
                for ref in stored_source_refs
            ):
                return {
                    "status": "BLOCKED", "stage": "OWNER_DECISION_VALIDATION",
                    "diagnostics": [{
                        "code": "OWNER_DECISION_SOURCE_REF_MISMATCH",
                        "decision_record_id": owner_row.get("decision_record_id"),
                    }],
                    "planning_input": planning_input,
                    "no_builder_invoked": True, "no_artifact_registered": True,
                    "workflow_created": False,
                }
            if canonical_sha256(owner_row.get("context_refs") or []) != canonical_sha256(expected_context_refs):
                return {
                    "status": "BLOCKED", "stage": "OWNER_DECISION_VALIDATION",
                    "diagnostics": [{
                        "code": "OWNER_DECISION_CONTEXT_MISMATCH",
                        "decision_record_id": owner_row.get("decision_record_id"),
                        "message": "Manifest, Inventory, Selection or target context changed after the Owner decision was recorded.",
                    }],
                    "planning_input": planning_input,
                    "no_builder_invoked": True,
                    "no_artifact_registered": True,
                    "workflow_created": False,
                }
            owner_decisions.append(dict(decision_record))

    normalized_request_mode = (
        str(request_mode or "").strip().upper() or None
    )
    current_profile = None
    current_profile_path = ""
    current_profile_sha = "0" * 64
    canonical_profile_sha = None
    context_store = scientific_context_store or getattr(pipeline, "scientific_context_store", None)
    information_gap_loop = None
    user_answer_context = None
    user_answer_context_status = "NOT_USED"
    information_gap_replan_request = None
    information_gap_replan_summary = None
    information_gap_planner_result = None

    if normalized_request_mode == "FULL_WORKFLOW" and workflow_plan_adapter is None:
        return {
            "status": "BLOCKED_CAPABILITY",
            "stage": "DOCX_FULL_WORKFLOW_PLAN",
            "diagnostics": [{
                "code": "FULL_WORKFLOW_PLAN_ADAPTER_REQUIRED",
                "message": "DOCX FULL_WORKFLOW requires an explicit complete Project-owned WorkflowPlan adapter; the partial ModelRecipe/Builder frontier is not a complete scientific workflow.",
            }],
            "planning_input": planning_input,
            "planning_input_path": str(planning_input_path),
            "planning_input_sha256": canonical_sha256(planning_input),
            "no_builder_invoked": True,
            "no_artifact_registered": True,
            "workflow_created": False,
        }

    if normalized_request_mode is not None:
        # The unified DOCX route uses the same WorkflowStore/ScientificContextStore
        # and same verified #289 answer adapter as the text route. No parallel
        # answer store or Manifest mutation is introduced by a user answer.
        try:
            from ..text_intake import _resolve_information_gap_components
            current_profile, current_profile_path, current_profile_sha = _load_profile(
                project_id, run_root, profile_path,
            )
            canonical_profile_sha = canonical_sha256(current_profile)
            information_gap_loop, context_store, gap_component_blockers = _resolve_information_gap_components(
                pipeline, information_gap_loop=information_gap_loop, context_store=context_store,
            )
        except Exception as exc:
            return {
                "status": "BLOCKED_TECHNICAL",
                "stage": "DOCX_NEXT_STEP_PREFLIGHT",
                "diagnostics": [{
                    "code": "DOCX_NEXT_STEP_PREFLIGHT_FAILED",
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                }],
                "planning_input": planning_input,
                "no_builder_invoked": True,
                "no_artifact_registered": True,
                "workflow_created": False,
            }
        if gap_component_blockers:
            return {
                "status": "BLOCKED_CAPABILITY",
                "stage": "DOCX_INFORMATION_GAP_ADAPTER",
                "diagnostics": deepcopy(gap_component_blockers),
                "planning_input": planning_input,
                "planning_input_path": str(planning_input_path),
                "planning_input_sha256": canonical_sha256(planning_input),
                "no_builder_invoked": True,
                "no_artifact_registered": True,
                "workflow_created": False,
            }

        # A previous waiting attempt is the only source of an answer-session ID.
        # Verify it against the exact same Run, Planning Input, Profile and prior
        # Planner result before loading USER_ANSWER records.
        previous_flow_path = scope_root / "manifest_model_flow_status.json"
        if previous_flow_path.exists():
            if previous_flow_path.is_symlink() or not previous_flow_path.is_file():
                return {
                    "status": "BLOCKED_TECHNICAL",
                    "stage": "DOCX_USER_ANSWER_REPLAN",
                    "diagnostics": [{
                        "code": "DOCX_PREVIOUS_FLOW_PROVENANCE_INVALID",
                        "message": "The previous manifest model-flow status must be a regular Run-local file.",
                    }],
                    "planning_input": planning_input,
                    "no_builder_invoked": True,
                    "no_artifact_registered": True,
                    "workflow_created": False,
                }
            try:
                previous_flow = json.loads(previous_flow_path.read_text(encoding="utf-8"))
                previous_gap = previous_flow.get("information_gap") if isinstance(previous_flow, Mapping) else None
                previous_session_id = previous_gap.get("session_id") if isinstance(previous_gap, Mapping) else None
                previous_planner = previous_flow.get("information_gap_planner_result") if isinstance(previous_flow, Mapping) else None
                if previous_flow.get("project_run_id") != run_id:
                    raise ValueError("previous flow does not belong to this exact Project Run")
                if previous_session_id:
                    if not isinstance(previous_planner, Mapping):
                        raise ValueError("previous InformationGapLoop session has no exact scoped Planner snapshot")
                    information_gap_replan_request = information_gap_loop.build_replan_request(
                        session_id=str(previous_session_id),
                        planning_input=planning_input,
                        profile_sha256=canonical_profile_sha,
                        planner_result=deepcopy(dict(previous_planner)),
                    )
                    replan_status = str(information_gap_replan_request.get("status") or "").upper()
                    answer_summaries = information_gap_replan_request.get("user_answer_context") or []
                    information_gap_replan_summary = {
                        "schema_version": information_gap_replan_request.get("schema_version"),
                        "status": replan_status,
                        "replan_status": information_gap_replan_request.get("replan_status"),
                        "planning_input_sha256": information_gap_replan_request.get("planning_input_sha256"),
                        "suppressed_field_paths": deepcopy(information_gap_replan_request.get("suppressed_field_paths") or []),
                        "suppressed_question_ids": deepcopy(information_gap_replan_request.get("suppressed_question_ids") or []),
                        "verified_user_answer_count": len(answer_summaries) if isinstance(answer_summaries, list) else 0,
                        "preserve_manifest_and_evidence_bytes": information_gap_replan_request.get("preserve_manifest_and_evidence_bytes") is True,
                        "user_answers_are_not_evidence": information_gap_replan_request.get("user_answers_are_not_evidence") is True,
                        "user_answers_are_not_owner_approval": information_gap_replan_request.get("user_answers_are_not_owner_approval") is True,
                    }
                    if replan_status not in {"READY", "NO_NEW_ANSWERS"}:
                        return {
                            "status": "BLOCKED_TECHNICAL",
                            "stage": "DOCX_USER_ANSWER_REPLAN",
                            "diagnostics": [{
                                "code": "DOCX_USER_ANSWER_REPLAN_STALE_OR_BLOCKED",
                                "message": "The prior clarification session failed exact Run/Manifest/Planner/Profile dependency verification.",
                                "replan_status": information_gap_replan_request.get("replan_status"),
                                "reason": information_gap_replan_request.get("reason"),
                                "stale_answer_record_ids": information_gap_replan_request.get("stale_answer_record_ids", []),
                            }],
                            "planning_input": planning_input,
                            "planning_input_path": str(planning_input_path),
                            "planning_input_sha256": canonical_sha256(planning_input),
                            "information_gap_replan": information_gap_replan_summary,
                            "no_builder_invoked": True,
                            "no_artifact_registered": True,
                            "workflow_created": False,
                        }
                    if replan_status == "READY":
                        from .user_answer_context import (
                            build_user_answer_context_for_run,
                            validate_user_answer_context,
                        )
                        raw_context = build_user_answer_context_for_run(
                            project_id=project_id,
                            project_run_id=run_id,
                            target_id=selected_target_id,
                            planning_input=planning_input,
                            planning_input_sha256=canonical_sha256(planning_input),
                            context_store=context_store,
                            information_gap_result=information_gap_replan_request,
                        )
                        user_answer_context_status = str(raw_context.get("status") or "INVALID").upper()
                        if user_answer_context_status not in {"READY", "EMPTY", "CONFLICT"}:
                            return {
                                "status": "BLOCKED_CAPABILITY" if user_answer_context_status == "UNAVAILABLE" else "BLOCKED_TECHNICAL",
                                "stage": "DOCX_USER_ANSWER_REPLAN",
                                "diagnostics": deepcopy(raw_context.get("blockers") or raw_context.get("diagnostics") or []),
                                "planning_input": planning_input,
                                "planning_input_path": str(planning_input_path),
                                "planning_input_sha256": canonical_sha256(planning_input),
                                "information_gap_replan": information_gap_replan_summary,
                                "no_builder_invoked": True,
                                "no_artifact_registered": True,
                                "workflow_created": False,
                            }
                        user_answer_context = validate_user_answer_context(
                            raw_context, planning_input, target_id=selected_target_id,
                        )
            except Exception as exc:
                return {
                    "status": "BLOCKED_TECHNICAL",
                    "stage": "DOCX_USER_ANSWER_REPLAN",
                    "diagnostics": [{
                        "code": "DOCX_USER_ANSWER_REPLAN_VALIDATION_FAILED",
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }],
                    "planning_input": planning_input,
                    "planning_input_path": str(planning_input_path),
                    "planning_input_sha256": canonical_sha256(planning_input),
                    "no_builder_invoked": True,
                    "no_artifact_registered": True,
                    "workflow_created": False,
                }

    recipe_planner = _load_required_model_flow_function(
        "pipeline_contracts.scientific_planning.model_recipe_planner",
        "plan_model_recipe_from_context",
    )
    if recipe_planner is None:
        return {
            "status": "IMPLEMENTATION_GAP",
            "stage": "MODEL_RECIPE_PLANNER",
            "diagnostics": [{
                "code": "MODEL_RECIPE_PLANNER_UNAVAILABLE",
                "message": "Task 2 public API is not present in this checkout; no ModelSpec or structure was synthesized.",
            }],
            "planning_input": planning_input,
            "planning_input_path": str(planning_input_path),
            "planning_input_sha256": canonical_sha256(planning_input),
            "manifest_sha256": manifest_sha,
        }
    planner_kwargs = {
        "capability_routes": capability_routes,
        "approved_decisions": approved_decisions + owner_decisions,
    }
    # The public Task 2 API now accepts semantic context; preserve compatibility
    # with established injected/third-party planners that still expose the
    # original signature. Do not catch a TypeError raised inside the Planner.
    try:
        planner_parameters = inspect.signature(recipe_planner).parameters
    except (TypeError, ValueError):
        planner_parameters = {}
    accepts_extra_kwargs = any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in planner_parameters.values()
    )
    if "semantic_context" in planner_parameters or accepts_extra_kwargs:
        planner_kwargs["semantic_context"] = semantic_context
    if "target_id" in planner_parameters or accepts_extra_kwargs:
        planner_kwargs["target_id"] = selected_target_id
    if "semantic_transport" in planner_parameters or accepts_extra_kwargs:
        planner_kwargs["semantic_transport"] = semantic_transport
    # Register the existing structure-builder plugin registry only for Execute-mode
    # planning paths that did not supply explicit capability routes. An explicit
    # route catalogue already carries the Builder capability; injecting a second
    # catalogue there changes route selection and can suppress the ModelRecipe.
    if ("structure_plugin_registry" in planner_parameters or accepts_extra_kwargs) and not capability_routes:
        try:
            from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
        except (ImportError, AttributeError) as exc:
            raise RuntimeError(
                "structure Builder plugin registry is unavailable; refusing to plan without Builder capability"
            ) from exc
        planner_kwargs["structure_plugin_registry"] = STRUCTURE_PLUGIN_REGISTRY
    if user_answer_context is not None:
        if "user_answer_context" not in planner_parameters and not accepts_extra_kwargs:
            return {
                "status": "BLOCKED_CAPABILITY",
                "stage": "DOCX_USER_ANSWER_REPLAN",
                "diagnostics": [{
                    "code": "MODEL_RECIPE_PLANNER_USER_ANSWER_UNSUPPORTED",
                    "message": "The active ModelRecipe Planner does not accept the separately verified USER_ANSWER context.",
                }],
                "planning_input": planning_input,
                "planning_input_path": str(planning_input_path),
                "planning_input_sha256": canonical_sha256(planning_input),
                "no_builder_invoked": True,
                "no_artifact_registered": True,
                "workflow_created": False,
            }
        planner_kwargs["user_answer_context"] = deepcopy(user_answer_context)
    optional_candidate_inputs = {
        "fragment_records": fragment_records if fragment_records is not None else source_resolution_projection.get("fragment_records"),
        "candidate_space": candidate_space,
        "candidate_limits": candidate_limits,
        "builder_context": builder_context,
        "resolver_policy": resolver_policy,
        "ranking_provider": ranking_provider,
        "builder_output_dir": str(scope_root / "structure_candidates" / "finite_cluster_parameter"),
    }
    for name, value in optional_candidate_inputs.items():
        if value is not None and (name in planner_parameters or accepts_extra_kwargs):
            planner_kwargs[name] = value
    planner_result = recipe_planner(planning_input, **planner_kwargs)
    if not isinstance(planner_result, Mapping):
        raise TypeError("Task 2 ModelRecipe planner must return a Mapping")
    planner_result = dict(planner_result)
    # Task-2 proposals are deliberately not persisted here. The Literature
    # Engine first validates their exact copy against hash-protected ModelRecipe
    # DecisionRecords; only that validated projection may enter a Decision Dossier.
    candidate_pipeline_result, candidate_set_sidecar_ref = _persist_finite_cluster_candidate_set(
        scope_root,
        planner_result.get("candidate_pipeline_result"),
    )
    candidate_set_sidecar_path = (
        candidate_pipeline_result.get("candidate_set_sidecar_path")
        if isinstance(candidate_pipeline_result, Mapping) else None
    )
    if isinstance(candidate_pipeline_result, Mapping):
        planner_result["candidate_pipeline_result"] = candidate_pipeline_result
    component_plan_result = planner_result.get("component_plan_result")
    if isinstance(component_plan_result, Mapping):
        component_plan_result = dict(component_plan_result)
    else:
        component_plan_result = None
    if approved_decisions:
        application_error = _approved_decision_consumption_error(planner_result, approved_decisions)
        if application_error:
            return {
                "status": "BLOCKED",
                "stage": "APPROVED_DECISION_APPLICATION",
                "diagnostics": [{
                    "code": "INVALID_APPROVAL",
                    "message": application_error,
                }],
                "planning_input": planning_input,
                "planning_input_path": str(planning_input_path),
                "planning_input_sha256": canonical_sha256(planning_input),
                "model_recipe_planner_result": planner_result,
                "manifest_sha256": manifest_sha,
                "no_builder_invoked": True,
                "no_artifact_registered": True,
                "workflow_created": False,
            }
    planner_status = str(planner_result.get("status") or "").upper()
    if planner_status not in {
        "READY", "DECISION_REQUIRED", "IMPLEMENTATION_GAP",
        "TOOL_UNAVAILABLE", "BLOCKED", "PLANNABLE_WITH_UNRESOLVED_CANDIDATES",
    }:
        raise ValueError(f"Task 2 returned an unknown planning status: {planner_status!r}")
    recipe = planner_result.get("model_recipe")
    if recipe is not None:
        if not isinstance(recipe, Mapping):
            raise TypeError("Task 2 model_recipe must be a Mapping or None")
        validate_object(recipe, "ModelRecipe")
        recipe_metadata = recipe.get("planning_metadata") or {}
        if (not isinstance(recipe_metadata, Mapping)
                or len(str(recipe_metadata.get("object_sha256") or "")) != 64):
            raise ValueError("Task 2 ModelRecipe must carry the existing immutable Planning metadata/SHA")
    if planner_status == "READY":
        if recipe is None:
            raise ValueError("Task 2 READY status requires a schema-valid ModelRecipe")
        if str(recipe.get("status") or "").upper() != "READY_FOR_REVIEW":
            raise ValueError("Task 2 READY status must produce a ModelRecipe with status READY_FOR_REVIEW")
        if recipe.get("evidence_gaps") or planner_result.get("implementation_gaps"):
            raise ValueError("Task 2 READY status cannot carry unresolved evidence or implementation gaps")

    # Only register after Lifecycle approvals have been validated and the
    # planner's approved-decision consumption has passed. Persist the updated
    # handoff in the core planner result after this single registration call.
    parameter_artifact_ref = _register_validated_parameter_candidate_artifact(
        planner_result,
        run_root=scope_root,
        data_analysis_api=data_analysis_api,
        data_analysis_project_root=data_analysis_project_root,
    )
    # The original PlanningBundle and ModelRecipe result are immutable. Keep
    # the semantic ComponentPlan as a separate, SHA-addressed handoff so a
    # post-selection compile can never rewrite a previously frozen Task 2 file.
    core_planner_result = {
        key: deepcopy(value)
        for key, value in planner_result.items()
        if key not in {
            "component_plan_result", "component_plan", "component_plan_status",
            "component_plan_sha256", "semantic_provider",
        }
    }
    raw_source_resolutions = (
        source_resolutions if source_resolutions is not None
        else manifest.get("source_resolutions")
    )
    resolved_source_rows = (
        deepcopy(raw_source_resolutions)
        if isinstance(raw_source_resolutions, list) else []
    )
    planning_result = plan_project_run(
        pipeline, run_id, profile_path=profile_path,
        data_analysis_api=data_analysis_api,
        data_analysis_project_root=data_analysis_project_root,
        manifest_planning_input=planning_input,
        model_recipe_planner_result=core_planner_result,
        decision_overrides=planning_decision_overrides,
        source_resolutions=resolved_source_rows,
        defer_model_generation=True,
    )
    planning_directory = Path(planning_result["planning_directory"])
    component_plan_path = None
    component_plan_result_path = None
    component_plan = (
        dict(component_plan_result["component_plan"])
        if isinstance(component_plan_result, Mapping)
        and isinstance(component_plan_result.get("component_plan"), Mapping)
        else None
    )
    component_plan_directory = scope_root / "component_plans"
    if component_plan is not None:
        component_plan_directory.mkdir(parents=True, exist_ok=True)
        component_plan_path = component_plan_directory / (
            f"{component_plan['plan_id']}-{component_plan['plan_sha256']}.json"
        )
        write_immutable_json(component_plan_path, component_plan)
        component_plan_path = str(component_plan_path)
    if isinstance(component_plan_result, Mapping):
        component_plan_directory.mkdir(parents=True, exist_ok=True)
        component_plan_result_sha256 = canonical_sha256(component_plan_result)
        component_plan_result_path = component_plan_directory / (
            f"result-{component_plan_result_sha256}.json"
        )
        write_immutable_json(component_plan_result_path, component_plan_result)
        component_plan_result_path = str(component_plan_result_path)
    # plan_project_run normally persists the core result while constructing
    # the PlanningBundle. Some established injected planning adapters only
    # return a planning directory; create the immutable core file once in that
    # case. If it already exists, verify equality instead of overwriting it.
    core_result_path = planning_directory / "model_recipe_planning_result.json"
    if core_result_path.is_file():
        persisted_core_result = json.loads(core_result_path.read_text(encoding="utf-8"))
        if canonical_sha256(persisted_core_result) != canonical_sha256(core_planner_result):
            raise ValueError("persisted ModelRecipe planner result differs from the current immutable core result")
    else:
        write_immutable_json(core_result_path, core_planner_result)
    information_gap_result = {
        "status": "NOT_EVALUATED",
        "replan_status": "NOT_EVALUATED",
        "pending_questions": [],
        "answered_questions": [],
        "blocking_software_gaps": [],
    }
    information_gap_policy_result = None
    information_gap_planner_result = core_planner_result
    effective_status = planner_status
    if normalized_request_mode is not None:
        try:
            from ..text_intake import (
                _default_text_workflow_plan_adapter,
                _evaluate_typed_next_step_policy,
            )
            selected_adapter = workflow_plan_adapter or _default_text_workflow_plan_adapter
            profile_digest = canonical_profile_sha or canonical_sha256(current_profile or {})
            policy_result = _evaluate_typed_next_step_policy(
                selected_adapter,
                planner_result=core_planner_result,
                planning_input=planning_input,
                profile=current_profile if isinstance(current_profile, Mapping) else None,
                project_id=project_id,
                project_run_id=run_id,
                target_id=selected_target_id,
                request_mode=normalized_request_mode,
                profile_sha256=profile_digest,
            )
            information_gap_policy_result = deepcopy(dict(policy_result))
            policy_status = str(policy_result.get("status") or "").upper()
            if policy_status in {"WAITING_FOR_NEXT_STEP_INPUT", "FULL_WORKFLOW_INPUTS_REQUIRED"}:
                scoped_planner = policy_result.get("scoped_planner_result")
                scoped_input = policy_result.get("scoped_planning_input")
                scoped_profile = policy_result.get("scoped_profile")
                if not isinstance(scoped_planner, Mapping) or not isinstance(scoped_input, Mapping):
                    raise ValueError("NEXT_STEP policy did not return its exact scoped Planner/Input pair")
                if not isinstance(scoped_profile, Mapping):
                    scoped_profile = {}
                information_gap_planner_result = deepcopy(dict(scoped_planner))
                if information_gap_loop is None or context_store is None:
                    raise ValueError("shared InformationGapLoop / ScientificContextStore is unavailable")
                recipe_for_gap_check = planner_result.get("model_recipe")
                recipe_for_gap_check = recipe_for_gap_check if isinstance(recipe_for_gap_check, Mapping) else {}
                information_gap_result = information_gap_loop.evaluate(
                    project_id=project_id,
                    project_run_id=run_id,
                    target_id=selected_target_id,
                    planning_input=scoped_input,
                    planner_result=deepcopy(dict(scoped_planner)),
                    profile=deepcopy(dict(scoped_profile)),
                    profile_sha256=profile_digest,
                    bound_artifacts=list(recipe_for_gap_check.get("input_artifact_refs") or []),
                    allow_run_scoped_sources=True,
                )
                required_gap_fields = (
                    "session_id", "pending_questions", "answered_questions",
                    "blocking_software_gaps", "replan_status",
                )
                if not isinstance(information_gap_result, Mapping) or any(
                    key not in information_gap_result for key in required_gap_fields
                ):
                    raise TypeError("InformationGapLoop returned an incomplete versioned result")
                information_gap_result = deepcopy(dict(information_gap_result))
            elif policy_status in {"BLOCKED_CAPABILITY", "BLOCKED_TECHNICAL"}:
                information_gap_result = {
                    "schema_version": "scientific-information-gap-loop/v1",
                    "status": policy_status,
                    "replan_status": policy_status,
                    "session_id": None,
                    "pending_questions": [],
                    "answered_questions": [],
                    "blocking_software_gaps": deepcopy([
                        item for item in (policy_result.get("blockers") or [])
                        if isinstance(item, Mapping)
                        and str(item.get("kind") or "").upper() == "SOFTWARE_CAPABILITY"
                    ]),
                    "blocking_technical_failures": deepcopy([
                        item for item in (policy_result.get("blockers") or [])
                        if isinstance(item, Mapping)
                        and str(item.get("kind") or "").upper() != "SOFTWARE_CAPABILITY"
                    ]),
                }
            else:
                information_gap_result = {
                    "schema_version": "scientific-information-gap-loop/v1",
                    "status": "NOT_REQUIRED",
                    "replan_status": "NOT_REQUIRED",
                    "session_id": None,
                    "pending_questions": [],
                    "answered_questions": [],
                    "blocking_software_gaps": [],
                }
            if information_gap_result.get("blocking_software_gaps"):
                effective_status = "BLOCKED_CAPABILITY"
                information_gap_policy_result["status"] = effective_status
                information_gap_policy_result["blockers"] = list(
                    information_gap_policy_result.get("blockers") or []
                ) + [{
                    "code": "INFORMATION_GAP_SOFTWARE_CAPABILITY_BLOCKED",
                    "kind": "SOFTWARE_CAPABILITY",
                    "message": "The scoped InformationGapLoop reports a software capability gap; no user question is exposed for this blocker.",
                    "step_id": information_gap_policy_result.get("next_step_id"),
                    "field_paths": [],
                    "source_refs": [],
                    "details": deepcopy(information_gap_result.get("blocking_software_gaps") or []),
                }]
                information_gap_result["pending_questions"] = []
            elif information_gap_result.get("blocking_technical_failures"):
                effective_status = "BLOCKED_TECHNICAL"
                information_gap_policy_result["status"] = effective_status
                information_gap_policy_result["blockers"] = list(
                    information_gap_policy_result.get("blockers") or []
                ) + [{
                    "code": "INFORMATION_GAP_TECHNICAL_FAILURE",
                    "kind": "TECHNICAL_PROVENANCE",
                    "message": "The scoped InformationGapLoop reports a technical failure; no user question is exposed for this failure.",
                    "step_id": information_gap_policy_result.get("next_step_id"),
                    "field_paths": [],
                    "source_refs": [],
                    "details": deepcopy(information_gap_result.get("blocking_technical_failures") or []),
                }]
                information_gap_result["pending_questions"] = []
            elif policy_status == "READY_TO_EXECUTE_NEXT_STEP" and planner_status == "READY":
                effective_status = "READY"
            else:
                effective_status = policy_status or "BLOCKED_TECHNICAL"
        except Exception as exc:
            effective_status = "BLOCKED_TECHNICAL"
            information_gap_policy_result = {
                "status": "BLOCKED_TECHNICAL",
                "request_mode": normalized_request_mode,
                "blockers": [{
                    "code": "DOCX_NEXT_STEP_POLICY_FAILED",
                    "kind": "TECHNICAL_PROVENANCE",
                    "message": f"{type(exc).__name__}: shared #284 policy / scoped clarification evaluation failed closed.",
                }],
            }
            information_gap_result = {
                "schema_version": "scientific-information-gap-loop/v1",
                "status": "BLOCKED",
                "replan_status": "BLOCKED_TECHNICAL",
                "session_id": None,
                "pending_questions": [],
                "answered_questions": [],
                "blocking_software_gaps": [],
                "blocking_technical_failures": [{
                    "code": "DOCX_NEXT_STEP_POLICY_FAILED",
                    "error_type": type(exc).__name__,
                }],
            }
    else:
        # The clarification service shares the exact ProjectLifecycle WorkflowStore
        # connection. Its tables index questions only; USER_ANSWER values stay in the
        # injected Scientific Context Store and never become Evidence/Owner decisions.
        information_gap_result = {
            "status": "NOT_EVALUATED",
            "replan_status": "NOT_EVALUATED",
            "pending_questions": [],
            "answered_questions": [],
            "blocking_software_gaps": [],
        }
        try:
            current_profile, _, current_profile_sha = _load_profile(
                project_id, run_root, profile_path,
            )
            context_store = scientific_context_store
            if context_store is None:
                context_store = getattr(pipeline, "scientific_context_store", None)
            recipe_for_gap_check = planner_result.get("model_recipe")
            recipe_for_gap_check = recipe_for_gap_check if isinstance(recipe_for_gap_check, Mapping) else {}
            bound_artifacts = list(recipe_for_gap_check.get("input_artifact_refs") or [])
            information_gap_result = InformationGapLoop(
                pipeline.lifecycle.store, context_store=context_store,
            ).evaluate(
                project_id=project_id,
                project_run_id=run_id,
                target_id=selected_target_id,
                planning_input=planning_input,
                planner_result=core_planner_result,
                profile=current_profile,
                profile_sha256=current_profile_sha,
                bound_artifacts=bound_artifacts,
                # This call is already pinned to the exact Project Run selected by
                # ProjectLifecycle; explicitly allow only that Run/Profile context
                # to be inherited by this one selected target.
                allow_run_scoped_sources=True,
            )
        except Exception as exc:
            # Keep the original Planner result intact while reporting the exact
            # technical integration blocker. Do not turn service failures into questions.
            information_gap_result = {
                "schema_version": "scientific-information-gap-loop/v1",
                "status": "BLOCKED",
                "replan_status": "BLOCKED_TECHNICAL",
                "pending_questions": [],
                "answered_questions": [],
                "blocking_software_gaps": [],
                "blocking_technical_failures": [{
                    "code": "INFORMATION_GAP_LOOP_ADAPTER_FAILURE",
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                }],
            }
    
    return {
        "status": effective_status,
        "planning": planning_result,
        "planning_input": planning_input,
        "information_gap": information_gap_result,
        "information_gap_policy": information_gap_policy_result,
        "information_gap_replan": information_gap_replan_summary,
        "user_answer_context_status": user_answer_context_status,
        "model_recipe_planner_status": planner_status,
        "planning_input_path": str(planning_input_path),
        "planning_input_sha256": canonical_sha256(planning_input),
        "planning_input_file_sha256": _sha(planning_input_path),
        "model_recipe_planner_result": planner_result,
        "information_gap_planner_result": information_gap_planner_result,
        "owner_decision_requirements": deepcopy(planner_result.get("owner_decision_requirements") or []),
        "model_recipe": dict(recipe) if isinstance(recipe, Mapping) else None,
        "model_recipe_sha256": (
            str((recipe.get("planning_metadata") or {}).get("object_sha256"))
            if isinstance(recipe, Mapping) else None
        ),
        "component_plan_result": component_plan_result,
        "component_plan_result_path": component_plan_result_path,
        "component_plan_result_sha256": (
            canonical_sha256(component_plan_result)
            if isinstance(component_plan_result, Mapping) else None
        ),
        "component_plan": component_plan,
        "component_plan_path": component_plan_path,
        "component_plan_sha256": (
            str(component_plan.get("plan_sha256"))
            if isinstance(component_plan, Mapping) else None
        ),
        "parameter_candidate_artifact_ref": parameter_artifact_ref,
        "parameter_candidate_artifact_registration": (
            (planner_result.get("finite_cluster_parameter_pipeline_result") or {}).get("artifact_registration")
            if isinstance(planner_result.get("finite_cluster_parameter_pipeline_result"), Mapping)
            else "NOT_APPLICABLE"
        ),
        "artifact_registration_diagnostics": deepcopy(
            planner_result.get("artifact_registration_diagnostics") or []
        ),
        "candidate_set_sidecar_ref": candidate_set_sidecar_ref,
        "candidate_set_sidecar_path": (
            str(candidate_set_sidecar_path) if candidate_set_sidecar_path is not None else None
        ),
        "semantic_provider": deepcopy(
            component_plan_result.get("provider") or {"status": "NOT_REQUESTED"}
        ) if isinstance(component_plan_result, Mapping) else {"status": "NOT_REQUESTED"},
    }
