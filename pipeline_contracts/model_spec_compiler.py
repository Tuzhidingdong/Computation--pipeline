"""Fail-closed compilation of confirmed Manifest structure evidence into ModelSpecs."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from typing import Any, Mapping, Sequence
import re

from projects.corr_dft_v4_1.model_plugin.spec import ModelSpec, is_safe_path_component

PLUGIN_ID = "corr_dft_v4_1.explicit_atom_graph_ase"
PLUGIN_VERSION = "1.0.0"
REGISTERED_MODEL_PLUGINS = {
    PLUGIN_ID: {
        "version": PLUGIN_VERSION,
        "project_id": "corr_dft_v4_1",
        "builder": "projects.corr_dft_v4_1.model_plugin.builder:build_candidates",
    }
}
GRAPH_FIELDS = ("atoms", "bonds", "fragments", "expected")


@dataclass(frozen=True)
class ModelSpecCompilation:
    status: str
    model_specs: tuple[dict[str, Any], ...]
    parent_artifact_ids: tuple[str, ...]
    blockers: tuple[dict[str, Any], ...]
    provenance: Mapping[str, Any]


def canonical_sha256(value: Any) -> str:
    payload = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _block(code: str, field: str, message: str, evidence_ids: Sequence[str] = ()) -> dict[str, Any]:
    return {
        "code": code,
        "field": field,
        "message": message,
        "evidence_ids": list(evidence_ids),
        "blocks_execution": True,
    }


def _index(records: Any, key: str) -> dict[str, Mapping[str, Any]]:
    if not isinstance(records, list):
        return {}
    return {
        str(item[key]): item
        for item in records
        if isinstance(item, Mapping) and item.get(key)
    }


def _valid_source_locator(location: Any, evidence_record: Mapping[str, Any]) -> bool:
    """Accept a typed paragraph/table-cell locator only when it matches its Evidence."""
    if not isinstance(location, Mapping):
        return False
    evidence_source = evidence_record.get("source")
    if not isinstance(evidence_source, Mapping):
        return False
    paragraph = location.get("paragraph")
    table_coordinates = (location.get("table"), location.get("row"), location.get("column"))
    if isinstance(paragraph, int) and not isinstance(paragraph, bool) and paragraph > 0:
        keys = ("paragraph",)
        kind = location.get("block_kind") or location.get("type") or location.get("kind") or evidence_record.get("block_kind")
        if kind not in (None, "paragraph"):
            return False
    elif all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in table_coordinates):
        keys = ("table", "row", "column")
        kind = location.get("block_kind") or location.get("type") or location.get("kind") or evidence_record.get("block_kind")
        if kind not in (None, "table_cell", "table-cell"):
            return False
    else:
        return False
    for optional_key in ("block_id", "part"):
        if optional_key in location:
            if optional_key == "block_id" and (not isinstance(location[optional_key], str) or not location[optional_key].strip()):
                return False
            keys = (*keys, optional_key)
    return all(key in evidence_source and evidence_source.get(key) == location.get(key) for key in keys)


def _iter_leaf_field_paths(value: Any, prefix: str):
    """Yield a stable indexed path for each atom/bond scalar leaf."""
    if isinstance(value, Mapping):
        if not value:
            yield prefix
        else:
            for key, child in value.items():
                yield from _iter_leaf_field_paths(child, f"{prefix}.{key}")
    elif isinstance(value, (list, tuple)):
        if not value:
            yield prefix
        else:
            for index, child in enumerate(value):
                yield from _iter_leaf_field_paths(child, f"{prefix}[{index}]")
    else:
        yield prefix


def _field_lineage(
    field_path: str,
    source: Any,
    *,
    evidence: Mapping[str, Mapping[str, Any]],
    claims: Mapping[str, Mapping[str, Any]],
    confirmed_ids: set[str],
    manifest: Mapping[str, Any],
    manifest_sha256: str,
    profile_origin: str,
    profile_version: str,
    profile_sha256: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not isinstance(source, Mapping):
        return None, _block("NEEDS_MODEL_SPECIFICATION", field_path,
                            "the structure field has no field-level source provenance")
    raw_evidence_ids = source.get("evidence_ids")
    raw_claim_ids = source.get("claim_ids")
    if not isinstance(raw_evidence_ids, list) or not raw_evidence_ids:
        return None, _block("NEEDS_MODEL_SPECIFICATION", field_path,
                            "every Manifest-derived structure field requires explicit Evidence IDs")
    if not isinstance(raw_claim_ids, list) or not raw_claim_ids:
        return None, _block("NEEDS_MODEL_SPECIFICATION", field_path,
                            "every Manifest-derived structure field requires at least one Claim ID")
    evidence_ids = [str(item) for item in raw_evidence_ids if str(item)]
    claim_ids = [str(item) for item in raw_claim_ids if str(item)]
    if not evidence_ids or len(set(evidence_ids)) != len(evidence_ids):
        return None, _block("NEEDS_MODEL_SPECIFICATION", field_path,
                            "Evidence IDs must be non-empty and unique")
    missing_evidence = [item for item in evidence_ids if item not in evidence]
    if missing_evidence:
        return None, _block("NEEDS_MODEL_SPECIFICATION", field_path,
                            "source references unknown Evidence IDs: " + ", ".join(missing_evidence), evidence_ids)
    unconfirmed = [item for item in evidence_ids if item not in confirmed_ids]
    if unconfirmed:
        return None, _block("GENUINE_SCIENTIFIC_DECISION", field_path,
                            "source evidence has not been explicitly confirmed: " + ", ".join(unconfirmed), evidence_ids)
    if not claim_ids or len(set(claim_ids)) != len(claim_ids):
        return None, _block("NEEDS_MODEL_SPECIFICATION", field_path,
                            "Claim IDs must be non-empty and unique", evidence_ids)
    missing_claims = [item for item in claim_ids if item not in claims]
    if missing_claims:
        return None, _block("NEEDS_MODEL_SPECIFICATION", field_path,
                            "source references unknown claim IDs: " + ", ".join(missing_claims), evidence_ids)
    linked_ids: set[str] = set()
    unrelated = []
    allowed = set(evidence_ids)
    for claim_id in claim_ids:
        claim = claims[claim_id]
        claim_evidence = claim.get("evidence_ids")
        if not isinstance(claim_evidence, list) or not claim_evidence:
            claim_evidence = [claim.get("evidence_id")] if claim.get("evidence_id") else []
        claim_ids_for_evidence = {str(item) for item in claim_evidence if item}
        if not claim_ids_for_evidence or not claim_ids_for_evidence.issubset(allowed):
            unrelated.append(claim_id)
        linked_ids.update(claim_ids_for_evidence)
    uncovered = sorted(allowed - linked_ids)
    if unrelated or uncovered:
        details = []
        if unrelated:
            details.append("unrelated or out-of-scope Claim IDs=" + ", ".join(unrelated))
        if uncovered:
            details.append("Evidence IDs not covered by Claims=" + ", ".join(uncovered))
        return None, _block("NEEDS_MODEL_SPECIFICATION", field_path,
                            "Claim/Evidence association is invalid: " + "; ".join(details), evidence_ids)

    locations = source.get("source_locations")
    if locations is None or locations == []:
        locations = []
        for evidence_id in evidence_ids:
            loc = evidence[evidence_id].get("source")
            if isinstance(loc, Mapping):
                locations.append({"evidence_id": evidence_id, **dict(loc)})
    if not isinstance(locations, list) or not locations:
        return None, _block("NEEDS_MODEL_SPECIFICATION", field_path,
                            "source needs explicit paragraph or table-cell coordinates tied to Evidence", evidence_ids)
    covered: set[str] = set()
    for location in locations:
        if not isinstance(location, Mapping):
            return None, _block("NEEDS_MODEL_SPECIFICATION", field_path,
                                "source_locations entries must be typed locator objects", evidence_ids)
        locator_id = location.get("evidence_id")
        candidates = [str(locator_id)] if locator_id is not None else evidence_ids
        matched = [eid for eid in candidates if eid in allowed and _valid_source_locator(location, evidence[eid])]
        if not matched:
            return None, _block("NEEDS_MODEL_SPECIFICATION", field_path,
                                "source locator is malformed or does not match the referenced Evidence", evidence_ids)
        covered.update(matched)
    missing_locations = sorted(allowed - covered)
    if missing_locations:
        return None, _block("NEEDS_MODEL_SPECIFICATION", field_path,
                            "source locator is missing for Evidence IDs: " + ", ".join(missing_locations), evidence_ids)

    source_document_sha = str((manifest.get("source_document") or {}).get("sha256") or "")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", source_document_sha):
        return None, _block("NEEDS_MODEL_SPECIFICATION", field_path,
                            "Manifest source_document.sha256 is missing or invalid", evidence_ids)
    return {
        "field_path": field_path, "source_kind": "confirmed_manifest_evidence",
        "evidence_ids": evidence_ids, "claim_ids": claim_ids,
        "source_locations": [dict(item) for item in locations],
        "source_document_sha256": source_document_sha, "manifest_sha256": manifest_sha256,
        "profile_origin": profile_origin, "profile_version": profile_version,
        "profile_sha256": profile_sha256,
    }, None


def _validate_transform_config(
    model_id: str,
    expected_count: Any,
    transforms: Any,
    atom_ids: set[str],
    fragments: Mapping[str, Any],
) -> list[dict[str, Any]]:
    issues = []
    field = f"models.{model_id}.candidate_transforms"
    if not isinstance(transforms, list) or not isinstance(expected_count, int) or len(transforms) != expected_count:
        return [_block(
            "GENUINE_SCIENTIFIC_DECISION", field,
            "approved transformation config must provide exactly expected.candidate_count explicit transforms",
        )]
    seen = set()
    for index, item in enumerate(transforms):
        item_field = f"{field}[{index}]"
        if not isinstance(item, Mapping):
            issues.append(_block("NEEDS_MODEL_SPECIFICATION", item_field, "transform must be an object"))
            continue
        candidate_id = str(item.get("candidate_id") or "")
        if not is_safe_path_component(candidate_id):
            issues.append(_block("NEEDS_MODEL_SPECIFICATION", item_field,
                                 "candidate_id must be a safe single filename component"))
        elif candidate_id in seen:
            issues.append(_block("NEEDS_MODEL_SPECIFICATION", item_field, "candidate_id must be unique"))
        seen.add(candidate_id)
        fragment = fragments.get(str(item.get("fragment_id") or ""))
        if not isinstance(fragment, Mapping) or not isinstance(fragment.get("atom_ids"), list):
            issues.append(_block("NEEDS_MODEL_SPECIFICATION", item_field, "transform must reference an explicit fragment"))
        elif not fragment["atom_ids"] or any(str(atom_id) not in atom_ids for atom_id in fragment["atom_ids"]):
            issues.append(_block("NEEDS_MODEL_SPECIFICATION", item_field, "fragment atom mapping is empty or contains unknown IDs"))
        try:
            origin = [float(value) for value in item["origin"]]
            axis = [float(value) for value in item["axis"]]
            translation = [float(value) for value in item["translation"]]
            angle = float(item["angle_degrees"])
            if len(origin) != 3 or len(axis) != 3 or len(translation) != 3:
                raise ValueError("origin, axis and translation must be 3D")
            if not all(math.isfinite(value) for value in origin + axis + translation + [angle]):
                raise ValueError("all values must be finite")
            if sum(value * value for value in axis) <= 0:
                raise ValueError("rotation axis cannot be zero")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            issues.append(_block("NEEDS_MODEL_SPECIFICATION", item_field, f"invalid explicit transform: {exc}"))
    return issues


def compile_project_model_specs(
    manifest: Mapping[str, Any],
    project_profile: Mapping[str, Any],
    plugin_config: Mapping[str, Any] | None,
    *,
    manifest_sha256: str,
    profile_origin: str,
    profile_sha256: str,
) -> ModelSpecCompilation:
    """Compile explicit Manifest graph data plus separately approved plugin transforms.

    This is intentionally not a chemistry inference engine. Missing atomic graphs,
    geometries, connectivity, donor atoms or transforms produce blockers.
    """
    blockers: list[dict[str, Any]] = []
    project_id = str((manifest.get("project") or {}).get("project_id") or "")
    if not project_id or str(project_profile.get("project_id") or "") != project_id:
        blockers.append(_block(
            "GENUINE_SCIENTIFIC_DECISION", "project.project_id",
            "resolved Manifest and Project Profile must identify the same project",
        ))
    profile_version = str(
        project_profile.get("profile_version")
        or project_profile.get("version")
        or project_profile.get("schema_version")
        or ""
    )
    if not profile_version:
        blockers.append(_block("NEEDS_MODEL_SPECIFICATION", "project_profile.version", "Project Profile version is required"))

    config = dict(plugin_config or project_profile.get("model_generation_plugin") or {})
    plugin_id = str(config.get("plugin_id") or "")
    registered = REGISTERED_MODEL_PLUGINS.get(plugin_id)
    if registered is None:
        blockers.append(_block(
            "NEEDS_MODEL_SPECIFICATION", "model_generation_plugin.plugin_id",
            "a registered model-generation plugin is required",
        ))
    elif project_id != registered["project_id"] or str(config.get("plugin_version") or "") != registered["version"]:
        blockers.append(_block(
            "GENUINE_SCIENTIFIC_DECISION", "model_generation_plugin",
            "plugin project scope/version does not match the registered Builder",
        ))

    transform_config = config.get("transformation_config")
    if not isinstance(transform_config, Mapping):
        blockers.append(_block(
            "NEEDS_MODEL_SPECIFICATION", "model_generation_plugin.transformation_config",
            "approved deterministic transformation configuration is missing",
        ))
        transform_config = {}
    transform_config = dict(transform_config)
    config_id = str(transform_config.get("config_id") or "")
    config_version = str(transform_config.get("version") or "")
    approved_by = str(transform_config.get("approved_by") or "")
    if transform_config.get("approved") is not True or not approved_by:
        blockers.append(_block(
            "GENUINE_SCIENTIFIC_DECISION", "model_generation_plugin.transformation_config.approved",
            "candidate transforms require an explicit approved-by decision",
        ))
    if not config_id or not config_version:
        blockers.append(_block(
            "NEEDS_MODEL_SPECIFICATION", "model_generation_plugin.transformation_config",
            "transformation config_id and version are required",
        ))

    definitions = manifest.get("model_specifications")
    if not isinstance(definitions, list) or not definitions:
        blockers.append(_block(
            "NEEDS_MODEL_SPECIFICATION", "manifest.model_specifications",
            "Manifest has no explicit atom IDs, elements, 3D coordinates, bonds, fragments and expected composition; formula/prose alone is insufficient",
        ))
        definitions = []

    evidence = _index(manifest.get("evidence"), "evidence_id")
    claims: dict[str, Mapping[str, Any]] = {}
    for index, claim in enumerate(manifest.get("claims", [])):
        if isinstance(claim, Mapping):
            claim_id = claim.get("claim_id") or claim.get("id") or claim.get("claim_ref") or f"claim-{index:06d}"
            claims[str(claim_id)] = claim
    confirmed_ids = {
        str(evidence_id)
        for confirmation in manifest.get("confirmations", [])
        if isinstance(confirmation, Mapping)
        for evidence_id in confirmation.get("evidence_ids", [])
    }
    transform_map = transform_config.get("candidate_transforms_by_model") or {}
    seeds = transform_config.get("random_seed_by_model") or {}
    donors = transform_config.get("donor_atoms_by_model") or {}
    specs: list[dict[str, Any]] = []
    parents: list[str] = []

    if not isinstance(transform_map, Mapping) or not isinstance(seeds, Mapping) or not isinstance(donors, Mapping):
        blockers.append(_block(
            "NEEDS_MODEL_SPECIFICATION", "model_generation_plugin.transformation_config",
            "per-model transforms, random seeds and donor mappings must be JSON objects",
        ))
        transform_map, seeds, donors = {}, {}, {}

    seen_models = set()
    seen_candidate_ids: set[str] = set()
    for index, definition in enumerate(definitions):
        field_prefix = f"models[{index}]"
        if not isinstance(definition, Mapping):
            blockers.append(_block("NEEDS_MODEL_SPECIFICATION", field_prefix, "model specification must be an object"))
            continue
        model_id = str(definition.get("model_id") or "")
        if not is_safe_path_component(model_id):
            blockers.append(_block("NEEDS_MODEL_SPECIFICATION", f"{field_prefix}.model_id",
                                   "model_id must be a safe single filename component; paths and traversal tokens are forbidden"))
            continue
        if model_id in seen_models:
            blockers.append(_block("NEEDS_MODEL_SPECIFICATION", f"{field_prefix}.model_id", "model IDs must be unique"))
            continue
        seen_models.add(model_id)
        field_sources = definition.get("field_provenance")
        if not isinstance(field_sources, Mapping):
            blockers.append(_block(
                "NEEDS_MODEL_SPECIFICATION", f"{field_prefix}.field_provenance",
                "each ModelSpec field requires a source-specific provenance mapping",
            ))
            continue

        lineage = []
        for field in GRAPH_FIELDS:
            source, error = _field_lineage(
                f"{field_prefix}.{field}", field_sources.get(field),
                evidence=evidence, claims=claims, confirmed_ids=confirmed_ids,
                manifest=manifest, manifest_sha256=manifest_sha256,
                profile_origin=profile_origin, profile_version=profile_version,
                profile_sha256=profile_sha256,
            )
            if error:
                blockers.append(error)
            else:
                lineage.append(source)

        atom_list = definition.get("atoms") if isinstance(definition.get("atoms"), list) else []
        atom_ids = [str(item.get("atom_id") or "") for item in atom_list if isinstance(item, Mapping)]
        unique_atom_ids = set(atom_ids)
        if len(atom_ids) != len(unique_atom_ids) or not atom_list or any(not item for item in atom_ids):
            blockers.append(_block("NEEDS_MODEL_SPECIFICATION", f"{field_prefix}.atoms", "atom IDs must be present, non-empty and unique"))
        # Keep provenance at each atom/bond leaf, including each coordinate scalar.
        for collection in ("atoms", "bonds"):
            records = definition.get(collection)
            if isinstance(records, list):
                for record_index, record in enumerate(records):
                    for leaf_path in _iter_leaf_field_paths(record, f"{collection}[{record_index}]"):
                        leaf_lineage, leaf_error = _field_lineage(
                            f"{field_prefix}.{leaf_path}", field_sources.get(leaf_path),
                            evidence=evidence, claims=claims, confirmed_ids=confirmed_ids,
                            manifest=manifest, manifest_sha256=manifest_sha256,
                            profile_origin=profile_origin, profile_version=profile_version,
                            profile_sha256=profile_sha256,
                        )
                        if leaf_error:
                            blockers.append(leaf_error)
                        else:
                            lineage.append(leaf_lineage)
        raw_bonds = definition.get("bonds")
        if not isinstance(raw_bonds, list) or not raw_bonds:
            blockers.append(_block(
                "NEEDS_MODEL_SPECIFICATION", f"{field_prefix}.bonds",
                "explicit molecular/coordination connectivity is missing; isolated element lists are not a topology",
            ))
        fragment_map = definition.get("fragments") if isinstance(definition.get("fragments"), Mapping) else {}
        if not fragment_map:
            blockers.append(_block("NEEDS_MODEL_SPECIFICATION", f"{field_prefix}.fragments", "explicit fragment/atom membership is missing"))
        for fragment_id, fragment in fragment_map.items():
            fragment_atoms = fragment.get("atom_ids") if isinstance(fragment, Mapping) else None
            if (not isinstance(fragment_atoms, list) or not fragment_atoms
                    or len(fragment_atoms) != len(set(str(item) for item in fragment_atoms))
                    or any(str(item) not in unique_atom_ids for item in fragment_atoms)):
                blockers.append(_block(
                    "NEEDS_MODEL_SPECIFICATION", f"{field_prefix}.fragments.{fragment_id}",
                    "each fragment must contain a non-empty, unique list of known atom IDs",
                ))
        transforms = transform_map.get(model_id)
        if isinstance(transforms, list):
            for transform in transforms:
                if not isinstance(transform, Mapping):
                    continue
                candidate_id = str(transform.get("candidate_id") or "")
                if candidate_id in seen_candidate_ids:
                    blockers.append(_block(
                        "NEEDS_MODEL_SPECIFICATION", f"{field_prefix}.candidate_transforms",
                        f"candidate_id is duplicated across ModelSpecs: {candidate_id}",
                    ))
                if candidate_id:
                    seen_candidate_ids.add(candidate_id)
        lineage.append({
            "field_path": f"{field_prefix}.candidate_transforms",
            "source_kind": "approved_model_generation_plugin_config",
            "config_id": config_id, "config_version": config_version,
            "config_sha256": canonical_sha256(transform_config),
            "approved_by": approved_by,
            "profile_origin": profile_origin, "profile_version": profile_version,
            "profile_sha256": profile_sha256,
        })
        if model_id not in seeds:
            blockers.append(_block("NEEDS_MODEL_SPECIFICATION", f"{field_prefix}.random_seed", "explicit deterministic random_seed (or null) is missing"))
        lineage.append({
            "field_path": f"{field_prefix}.random_seed",
            "source_kind": "approved_model_generation_plugin_config",
            "config_id": config_id, "config_version": config_version,
            "config_sha256": canonical_sha256(transform_config),
            "approved_by": approved_by,
            "profile_origin": profile_origin, "profile_version": profile_version,
            "profile_sha256": profile_sha256,
        })
        donor_atoms = definition.get("donor_atoms", donors.get(model_id))
        donor_source, donor_error = _field_lineage(
            f"{field_prefix}.donor_atoms", field_sources.get("donor_atoms"),
            evidence=evidence, claims=claims, confirmed_ids=confirmed_ids,
            manifest=manifest, manifest_sha256=manifest_sha256,
            profile_origin=profile_origin, profile_version=profile_version,
            profile_sha256=profile_sha256,
        )
        if donor_error:
            blockers.append(donor_error)
        else:
            lineage.append(donor_source)
        constraints = definition.get("build_constraints") or {}
        if not isinstance(constraints, Mapping):
            blockers.append(_block("NEEDS_MODEL_SPECIFICATION", f"{field_prefix}.build_constraints", "build_constraints must be an object"))
            constraints = {}
        spec = {
            "schema_version": "1.0.0",
            "project_id": project_id,
            "model_id": model_id,
            "atoms": atom_list,
            "bonds": definition.get("bonds") if isinstance(definition.get("bonds"), list) else [],
            "fragments": dict(fragment_map),
            "expected": dict(definition.get("expected") or {}),
            "build_constraints": {
                **dict(constraints),
                "candidate_transforms": transforms if isinstance(transforms, list) else [],
                "random_seed": seeds.get(model_id),
                "donor_atoms": donor_atoms if isinstance(donor_atoms, list) else [],
            },
            "evidence": lineage,
        }
        blockers.extend(_validate_transform_config(
            model_id, spec["expected"].get("candidate_count"),
            spec["build_constraints"]["candidate_transforms"], unique_atom_ids, fragment_map,
        ))
        if not isinstance(donor_atoms, list):
            blockers.append(_block("NEEDS_MODEL_SPECIFICATION", f"{field_prefix}.donor_atoms", "explicit donor atom mapping is required"))
        try:
            ModelSpec.from_mapping(spec)
        except (TypeError, ValueError, KeyError, OverflowError) as exc:
            blockers.append(_block("NEEDS_MODEL_SPECIFICATION", field_prefix, f"ModelSpec contract rejected the graph: {exc}"))

        for source in field_sources.values():
            if not isinstance(source, Mapping):
                continue
            for evidence_id in source.get("evidence_ids", []):
                item = evidence.get(str(evidence_id), {})
                locator = item.get("source") if isinstance(item.get("source"), Mapping) else {}
                artifact_id = item.get("artifact_id") or item.get("source_artifact_id") or locator.get("artifact_id")
                if artifact_id and str(artifact_id) not in parents:
                    parents.append(str(artifact_id))

        specs.append(spec)

    parent_ids = list(dict.fromkeys(
        parents + [str(item) for item in config.get("parent_artifact_ids", []) if str(item)]
    ))
    if not parent_ids:
        blockers.append(_block(
            "NEEDS_MODEL_SPECIFICATION", "model_generation_plugin.parent_artifact_ids",
            "at least one registered source Artifact parent is required for candidate registration",
        ))
    provenance = {
        "plugin_id": plugin_id or None,
        "plugin_version": config.get("plugin_version"),
        "manifest_sha256": manifest_sha256,
        "source_document_sha256": str((manifest.get("source_document") or {}).get("sha256") or ""),
        "profile_origin": profile_origin,
        "profile_version": profile_version,
        "profile_sha256": profile_sha256,
        "transformation_config_id": config_id or None,
        "transformation_config_version": config_version or None,
        "transformation_config_sha256": canonical_sha256(transform_config),
        "transformation_approved_by": approved_by or None,
    }
    if blockers:
        return ModelSpecCompilation("BLOCKED", (), tuple(parent_ids), tuple(blockers), provenance)
    return ModelSpecCompilation("READY", tuple(specs), tuple(parent_ids), (), provenance)


__all__ = ["PLUGIN_ID", "PLUGIN_VERSION", "ModelSpecCompilation", "compile_project_model_specs", "canonical_sha256"]
