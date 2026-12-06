"""Manifest-driven inventory and explicit execution-scope selection.

This module is an inventory/selection layer only. It never builds structures,
chooses chemistry, or turns selection into scientific approval.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import re
from pathlib import Path
from typing import Any

INVENTORY_SCHEMA_VERSION = "structure-inventory/v1"
SELECTION_SCHEMA_VERSION = "structure-selection/v1"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_NESTED_TARGET_KEYS = {
    "targets", "models", "fragments", "clusters", "states", "references",
    "reference_molecules", "adsorbed_states", "intermediates",
    "complete_model", "complete_structure", "supported_model",
    "support", "cluster", "reference", "adsorbate",
}
_COLLECTION_KEYS = ("systems", "models", "structures", "model_targets")
_FAMILY_ALIASES = {
    "FINITE_CLUSTER": "finite metal cluster",
    "FINITE_METAL_CLUSTER": "finite metal cluster",
    "CLUSTER": "finite metal cluster",
    "MOLECULE": "molecule/conformer",
    "CONFORMER": "molecule/conformer",
    "CRYSTAL": "crystal/supercell",
    "SURFACE": "slab/surface",
    "SLAB": "slab/surface",
    "ADSORPTION": "adsorption",
    "EXPLICIT_SOLVENT": "explicit solvation",
    "TRANSITION_STATE_PATH": "transition-state initial path",
    "COORDINATION_COMPLEX": "coordination complex / fragment workflow",
    "COORDINATION": "coordination complex / fragment workflow",
}
_REQUIRED_PARAMETERS = {
    "FINITE_CLUSTER": ("shape", "composition", "vacuum_padding_per_side_angstrom"),
    "FINITE_METAL_CLUSTER": ("shape", "composition", "vacuum_padding_per_side_angstrom"),
    "CLUSTER": ("shape", "composition", "vacuum_padding_per_side_angstrom"),
    "MOLECULE": ("smiles", "random_seed"),
    "CONFORMER": ("smiles", "random_seed"),
    "CRYSTAL": ("source_artifact_ref", "supercell_matrix"),
    "SURFACE": ("source_artifact_ref", "miller_index", "min_slab_size_angstrom", "min_vacuum_size_angstrom"),
    "SLAB": ("source_artifact_ref", "miller_index", "min_slab_size_angstrom", "min_vacuum_size_angstrom"),
    "ADSORPTION": ("slab_artifact_ref", "adsorbate"),
    "EXPLICIT_SOLVENT": ("solvents", "box"),
    "TRANSITION_STATE_PATH": ("initial_artifact_ref", "final_artifact_ref", "atom_mapping_initial_to_final", "number_of_images"),
}
_SHAPE_PARAMETERS = {
    "icosahedron": ("number_of_shells",),
    "decahedron": ("p", "q", "r"),
    "octahedron": ("length", "cutoff"),
    "wulff": ("surfaces", "surface_energies_ev_angstrom2", "target_atom_count", "lattice_structure", "rounding"),
}


def canonical_sha256(value: Any) -> str:
    payload = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _valid_sha(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256.fullmatch(value.lower()))

def _inventory_source_registry(
    provenance: Mapping[str, Any], *, primary_source_type: str, primary_source_sha256: str,
) -> tuple[dict[str, dict], set[str]]:
    """Validate each primary/secondary source identity independently.

    Legacy Task-1 payloads without an evidence_sources summary remain primary-only.
    Secondary EvidenceRefs require the adapter's custody-verified Data_analysis
    Artifact summary; they are never compared with the primary source digest.
    """
    registry: dict[str, dict] = {}
    invalid: set[str] = set()
    if "evidence_sources" not in provenance:
        return ({
            "manifest-primary": {
                "source_id": "manifest-primary",
                "source_type": primary_source_type,
                "source_sha256": primary_source_sha256.lower(),
                "custody": "project_run_primary_source",
            }
        }, invalid)

    raw_sources = provenance.get("evidence_sources")
    if not isinstance(raw_sources, list):
        return {}, {"manifest-primary"}
    seen_artifacts: dict[str, str] = {}
    source_counts: dict[str, int] = {}
    for raw in raw_sources:
        if not isinstance(raw, Mapping):
            continue
        source_id = raw.get("source_id")
        if not isinstance(source_id, str) or not source_id.strip():
            continue
        source_id = source_id.strip()
        source_counts[source_id] = source_counts.get(source_id, 0) + 1
        if source_counts[source_id] > 1:
            invalid.add(source_id)
            registry.pop(source_id, None)
            continue
        source_type = raw.get("source_type")
        source_sha = raw.get("source_sha256")
        if (
            not isinstance(source_type, str) or not source_type
            or not _valid_sha(source_sha)
        ):
            invalid.add(source_id)
            continue
        candidate = dict(raw)
        candidate["source_id"] = source_id
        candidate["source_sha256"] = str(source_sha).lower()
        if source_id == "manifest-primary":
            if (
                source_type != primary_source_type
                or str(source_sha).lower() != primary_source_sha256.lower()
                or raw.get("custody") != "project_run_primary_source"
            ):
                invalid.add(source_id)
                continue
        else:
            artifact_id = raw.get("artifact_id")
            uri = raw.get("source_uri")
            file_name = raw.get("file_name")
            size_bytes = raw.get("size_bytes")
            relative_path = raw.get("relative_path")
            schema_version = raw.get("schema_version")
            source_class = raw.get("source_class")
            parse_status = raw.get("parse_status")
            quality_status = raw.get("quality_status")
            eligibility = raw.get("analysis_eligibility")
            use_status = raw.get("use_status")
            allowed_source_classes = {
                "instrument_raw", "instrument_export", "author_processed",
                "computational_output", "ml_output", "published_dataset",
                "literature_document", "manuscript_asset", "other", "unknown",
            }
            allowed_parse = {"not_attempted", "parsed", "partial", "failed", "unsupported", "ambiguous"}
            allowed_quality = {
                "not_assessed", "acceptable", "acceptable_with_caveat",
                "suspect", "failed_qc", "unreadable",
            }
            allowed_eligibility = {
                "not_assessed", "eligible", "eligible_with_caveat",
                "ineligible", "pending_author_decision",
            }
            allowed_use = {"undecided", "candidate", "used", "not_used", "pending_author_decision"}
            path_text = relative_path.replace("\\", "/") if isinstance(relative_path, str) else ""
            path_parts = path_text.split("/")
            path_is_safe = bool(
                path_text and not path_text.startswith("/")
                and ":" not in path_parts[0]
                and all(part not in {"", ".", ".."} for part in path_parts)
            )
            if (
                not isinstance(artifact_id, str)
                or not re.fullmatch(r"ART-[A-F0-9]{16}", artifact_id)
                or uri != f"data-analysis://artifact/{artifact_id}"
                or raw.get("custody") != "data_analysis_artifact_registry_record"
                or raw.get("custody_class") != "original_as_received"
                or not isinstance(file_name, str) or not file_name.strip()
                or "/" in file_name or "\\" in file_name
                or not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or size_bytes <= 0
                or not isinstance(schema_version, str) or not schema_version.strip()
                or source_class not in allowed_source_classes
                or not path_is_safe
                or parse_status not in allowed_parse
                or quality_status not in allowed_quality
                or eligibility not in allowed_eligibility
                or use_status not in allowed_use
            ):
                invalid.add(source_id)
                continue
            other_source = seen_artifacts.get(artifact_id)
            if other_source is not None and other_source != source_id:
                invalid.update({other_source, source_id})
                registry.pop(other_source, None)
                continue
            seen_artifacts[artifact_id] = source_id
        registry[source_id] = candidate

    for source_id in invalid:
        registry.pop(source_id, None)
    if source_counts.get("manifest-primary", 0) != 1:
        invalid.add("manifest-primary")
        registry.pop("manifest-primary", None)
    return registry, invalid


def _safe_name(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _normalise_family(raw: Mapping[str, Any], path: str = "") -> str | None:
    for key in ("model_type", "model_family", "model_class", "structure_type"):
        value = _safe_name(raw.get(key))
        if value:
            token = value.upper().replace("-", "_").replace(" ", "_")
            return token if token in _FAMILY_ALIASES or token in _REQUIRED_PARAMETERS else value
    token = path.casefold()
    if token.endswith(".cluster") or ".cluster[" in token or ".clusters[" in token:
        return "FINITE_CLUSTER"
    if "reference_molecules" in token or "gas_references" in token:
        return "MOLECULE"
    return None


def _role(raw: Mapping[str, Any], path: str) -> str:
    for key in ("scientific_role", "model_role", "target_role", "role", "kind"):
        value = _safe_name(raw.get(key))
        if value:
            return re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")
    token = path.casefold()
    if "support" in token:
        return "support_fragment"
    if any(key in raw for key in ("complete_formula", "complete_atom_count", "complete_model")):
        return "complete_supported_model"
    if any(x in token for x in ("cluster", "fragment")):
        return "isolated_fragment"
    if any(x in token for x in ("adsorb", "intermediate", "state")):
        return "adsorbed_state"
    if any(x in token for x in ("reference", "gas_reference")):
        return "reference_molecule"
    if any(key in raw for key in ("formula", "composition", "atom_count", "model_type", "structure_type")):
        return "model_target"
    return "system_scope"


def _collection_items(value: Any, path: str):
    if isinstance(value, list):
        for index, item in enumerate(value):
            yield f"{path}[{index}]", item
    elif isinstance(value, Mapping):
        descriptor_keys = {
            "id", "target_id", "model_id", "system_id", "name", "label",
            "formula", "composition", "model_type", "structure_type",
            "complete_formula", "cluster",
        }
        if descriptor_keys.intersection(value):
            yield path, value
        else:
            for key, item in value.items():
                yield f"{path}.{key}", item


def _formula_composition(formula: Any) -> dict[str, int] | None:
    if not isinstance(formula, str) or not formula.strip():
        return None
    text = formula.strip()
    # A trailing formal charge is not part of the atom composition.
    text = re.sub(r"(?:\^[0-9]*[+-]+|\^[0-9]+|[0-9]*[+-]+)$", "", text).strip()
    text = text.replace("·", ".")
    token_re = re.compile(r"[A-Z][a-z]?|[()\[\]{}]|[0-9]+|[.]")
    tokens = token_re.findall(text)
    if not tokens or "".join(tokens) != text.replace(" ", ""):
        return None
    pos = 0

    def group(closing: str | None = None) -> dict[str, int] | None:
        nonlocal pos
        counts: dict[str, int] = {}
        consumed = False
        while pos < len(tokens):
            token = tokens[pos]
            if token in (")", "]", "}"):
                if closing is None or token != closing:
                    return None
                pos += 1
                return counts if consumed else None
            if token in ("(", "[", "{"):
                pair = {"(": ")", "[": "]", "{": "}"}[token]
                pos += 1
                nested = group(pair)
                if nested is None:
                    return None
                multiplier = 1
                if pos < len(tokens) and tokens[pos].isdigit():
                    multiplier = int(tokens[pos])
                    pos += 1
                if multiplier < 1:
                    return None
                for symbol, number in nested.items():
                    counts[symbol] = counts.get(symbol, 0) + number * multiplier
                consumed = True
                continue
            if token == ".":
                # Hydrate separator; next group is parsed into the same composition.
                pos += 1
                continue
            if re.fullmatch(r"[A-Z][a-z]?", token):
                pos += 1
                multiplier = 1
                if pos < len(tokens) and tokens[pos].isdigit():
                    multiplier = int(tokens[pos])
                    pos += 1
                if multiplier < 1:
                    return None
                counts[token] = counts.get(token, 0) + multiplier
                consumed = True
                continue
            return None
        if closing is not None:
            return None
        return counts if consumed else None

    parsed = group()
    return parsed if pos == len(tokens) and parsed else None


def _composition(raw: Mapping[str, Any]) -> dict[str, int] | None:
    for key in ("composition", "chemical_composition", "element_counts", "normalized_composition"):
        value = raw.get(key)
        if isinstance(value, Mapping) and value:
            result = {}
            for element, count in value.items():
                if (not isinstance(element, str) or not re.fullmatch(r"[A-Z][a-z]?", element)
                        or isinstance(count, bool) or not isinstance(count, int) or count < 1):
                    result = {}
                    break
                result[element] = count
            if result:
                return dict(sorted(result.items()))
    elements = raw.get("elements")
    if isinstance(elements, list) and elements and all(isinstance(x, str) for x in elements):
        from collections import Counter
        return dict(sorted(Counter(elements).items()))
    for key in ("formula", "chemical_formula", "composition_formula", "complete_formula", "cluster_formula", "support_motif", "motif"):
        parsed = _formula_composition(raw.get(key))
        if parsed:
            return dict(sorted(parsed.items()))
    element = raw.get("element")
    atom_count = raw.get("atom_count", raw.get("number_of_atoms"))
    if isinstance(element, str) and re.fullmatch(r"[A-Z][a-z]?", element):
        if isinstance(atom_count, int) and not isinstance(atom_count, bool) and atom_count > 0:
            return {element: atom_count}
    return None


def _atom_count(raw: Mapping[str, Any], composition: Mapping[str, int] | None) -> int | None:
    for key in ("atom_count", "number_of_atoms", "total_atom_count", "complete_atom_count", "cluster_atom_count", "support_atom_count"):
        value = raw.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return sum(composition.values()) if composition else None


def _direct_facts(raw: Mapping[str, Any]) -> dict[str, Any]:
    values = {}
    keys = (
        "shape", "composition", "element", "lattice_constant_angstrom",
        "vacuum_padding_per_side_angstrom", "vacuum_angstrom",
        "number_of_shells", "p", "q", "r", "length", "cutoff",
        "surfaces", "surface_energies_ev_angstrom2", "target_atom_count",
        "lattice_structure", "rounding", "smiles", "random_seed",
        "source_artifact_ref", "supercell_matrix", "miller_index",
        "min_slab_size_angstrom", "min_vacuum_size_angstrom", "slab_artifact_ref",
        "adsorbate", "solvents", "box", "initial_artifact_ref",
        "final_artifact_ref", "atom_mapping_initial_to_final", "number_of_images",
        "charge", "total_charge", "multiplicity", "spin_multiplicity", "spin_label",
    )
    for key in keys:
        if key in raw and raw[key] is not None:
            values[key] = deepcopy(raw[key])
    nested = raw.get("parameters")
    if isinstance(nested, Mapping):
        for key in keys:
            if key not in values and key in nested and nested[key] is not None:
                values[key] = deepcopy(nested[key])
    return values


def _direct_evidence_ids(raw: Mapping[str, Any]) -> list[str]:
    values = raw.get("evidence_ids")
    if isinstance(values, list):
        result = [x for x in values if isinstance(x, str) and x]
    else:
        result = []
    one = raw.get("evidence_id")
    if isinstance(one, str) and one and one not in result:
        result.append(one)
    return result


def _target_source_records(
    raw: Mapping[str, Any], path: str, source_type: str, source_sha: str,
) -> list[dict]:
    ids = _direct_evidence_ids(raw)
    return [{
        "source_type": source_type,
        "source_path": path,
        "source_sha256": source_sha,
        "evidence_ids": ids,
        "raw_record": deepcopy(dict(raw)),
    }]


def _route_for(family: str | None, builder_routes: Mapping[str, Any]) -> dict:
    if not family:
        return {"status": "NOT_CLASSIFIED", "provider": None, "entrypoint": None}
    label = _FAMILY_ALIASES.get(family.upper(), family)
    route = builder_routes.get(label)
    if isinstance(route, Mapping):
        return {"model_type": label, **deepcopy(dict(route))}
    return {"model_type": label, "status": "UNSUPPORTED", "reason": "No registered structure Builder route."}


def _target_status(
    family: str | None,
    composition: Mapping[str, int] | None,
    atom_count: int | None,
    facts: Mapping[str, Any],
    source_ids: Sequence[str],
    source_refs: Sequence[Mapping[str, Any]],
    builder_route: Mapping[str, Any],
    conflicts: Sequence[str] = (),
) -> tuple[str, list[str], list[str]]:
    reasons: list[str] = list(conflicts)
    missing: list[str] = []
    if not source_ids or len(source_refs) != len(set(source_ids)):
        reasons.append("SOURCE_EVIDENCE_NOT_VERIFIABLE")
    if conflicts:
        return "NEEDS_SCIENTIFIC_DECISION", missing, reasons
    if not family:
        reasons.append("MODEL_FAMILY_NOT_DECLARED")
        return "NEEDS_CLASSIFICATION", missing, reasons
    route_status = str(builder_route.get("status") or "UNSUPPORTED").upper()
    if route_status not in {"SUPPORTED", "READY", "AVAILABLE", "INTEGRATED"}:
        reasons.append("BUILDER_UNAVAILABLE")
        return "TOOL_UNAVAILABLE", missing, reasons
    if composition is None or atom_count is None:
        reasons.append("COMPOSITION_OR_ATOM_COUNT_MISSING")
        missing.append("composition / atom_count")
    elif atom_count != sum(composition.values()):
        reasons.append("ATOM_COUNT_COMPOSITION_MISMATCH")
        missing.append("consistent atom_count/composition")
    family_key = family.upper()
    required = list(_REQUIRED_PARAMETERS.get(family_key, ()))
    if family_key in {"FINITE_CLUSTER", "FINITE_METAL_CLUSTER", "CLUSTER"}:
        if composition and len(composition) > 1:
            reasons.append("REGISTERED_FINITE_CLUSTER_BUILDER_IS_UNARY_ONLY")
            return "TOOL_UNAVAILABLE", missing, reasons
        if composition and len(composition) == 1 and not facts.get("element"):
            # Element is losslessly available from a normalized unary composition.
            pass
        shape = str(facts.get("shape") or "").strip().lower()
        if not shape:
            missing.append("shape-specific geometry")
        elif shape not in _SHAPE_PARAMETERS:
            reasons.append("UNSUPPORTED_FINITE_CLUSTER_SHAPE")
            missing.append("supported finite-cluster shape")
        required.extend(_SHAPE_PARAMETERS.get(shape, ()))
    for key in required:
        if key == "element" and composition and len(composition) == 1:
            continue
        if key not in facts:
            missing.append(key)
    if missing:
        reasons.append("REQUIRED_BUILDER_PARAMETERS_MISSING")
    if reasons and "SOURCE_EVIDENCE_NOT_VERIFIABLE" in reasons:
        return "MISSING_SOURCE_EVIDENCE", sorted(set(missing)), reasons
    if missing:
        return "MISSING_PARAMETERS", sorted(set(missing)), reasons
    return "READY", [], []


def _name_and_id(raw: Mapping[str, Any], path: str) -> tuple[str, str | None]:
    explicit = None
    for key in ("target_id", "model_id", "system_id", "id"):
        explicit = _safe_name(raw.get(key))
        if explicit:
            break
    name = None
    for key in ("target_name", "name", "label", "system", "catalyst"):
        name = _safe_name(raw.get(key))
        if name:
            break
    if not name:
        name = explicit or path.rsplit(".", 1)[-1].split("[", 1)[0]
    return name, explicit


def _target_identity(name: str, role: str, explicit_id: str | None, path: str) -> str:
    # Without an explicit source ID, the source path is part of identity. Names
    # such as "cluster" repeat across independent systems and are not unique.
    return canonical_sha256({
        "name": name.casefold(), "role": role,
        "explicit_id": explicit_id,
        "path_fallback": path if explicit_id is None else None,
    })


def _add_target(
    targets: dict[str, dict],
    raw: Mapping[str, Any],
    path: str,
    source_type: str,
    source_sha: str,
) -> None:
    name, explicit_id = _name_and_id(raw, path)
    role = _role(raw, path)
    family = _normalise_family(raw, path)
    base_identity = _target_identity(name, role, explicit_id, path)
    # Merge same named/typed entities across Manifest and Profile. Repeated
    # entries from the same source remain distinct and receive path-derived IDs.
    existing_key = next((k for k, v in targets.items() if v["identity_sha256"] == base_identity
                         and all(x["source_type"] != source_type for x in v["source_records"])), None)
    same_source_exists = any(
        v["identity_sha256"] == base_identity
        and any(x["source_type"] == source_type for x in v["source_records"])
        for v in targets.values()
    )
    identity = (
        canonical_sha256({"base_identity": base_identity, "source_path": path})
        if same_source_exists and existing_key is None else base_identity
    )
    key = canonical_sha256({"identity": identity, "source_type": source_type, "source_path": path})
    target = targets.get(existing_key or key)
    if target is None:
        slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")[:32] or "target"
        target_id = "target-" + slug + "-" + identity[:10]
        target = {
            "target_id": target_id, "name": name, "role": role,
            "identity_sha256": identity,
            "model_family": family,
            "composition": _composition(raw),
            "atom_count": _atom_count(raw, _composition(raw)),
            "charge": raw.get("charge", raw.get("total_charge")),
            # Do not inherit a support fragment's spin candidates onto its
            # parent supported model. Only explicitly declared model-level
            # multiplicities are authoritative.
            "spin_candidates": deepcopy(raw.get(
                "multiplicities",
                raw.get("spin_candidates", raw.get("complete_model_multiplicities")),
            )),
            "parameters": _direct_facts(raw),
            "source_evidence_ids": [],
            "source_evidence_refs": [],
            "source_records": [],
            "conflicts": [],
        }
        targets[key] = target
    else:
        if family and target.get("model_family") and target["model_family"] != family:
            target["conflicts"].append("MODEL_FAMILY_CONFLICT")
        elif target.get("model_family") is None and family:
            target["model_family"] = family
        candidate_composition = _composition(raw)
        if candidate_composition and target.get("composition") and target["composition"] != candidate_composition:
            target["conflicts"].append("COMPOSITION_CONFLICT")
        elif target.get("composition") is None and candidate_composition:
            target["composition"] = candidate_composition
        candidate_atom_count = _atom_count(raw, candidate_composition)
        if candidate_atom_count and target.get("atom_count") and target["atom_count"] != candidate_atom_count:
            target["conflicts"].append("ATOM_COUNT_CONFLICT")
        elif target.get("atom_count") is None and candidate_atom_count:
            target["atom_count"] = candidate_atom_count
        for field, value in _direct_facts(raw).items():
            previous = target["parameters"].get(field)
            if previous is not None and previous != value:
                target["conflicts"].append("PARAMETER_CONFLICT:" + field)
            else:
                target["parameters"].setdefault(field, value)
        if target.get("charge") is None:
            target["charge"] = raw.get("charge", raw.get("total_charge"))
        if target.get("spin_candidates") is None:
            target["spin_candidates"] = deepcopy(raw.get("multiplicities", raw.get("spin_candidates")))
    target["source_records"].extend(_target_source_records(raw, path, source_type, source_sha))


def _walk_target_tree(
    targets: dict[str, dict], raw: Any, path: str, source_type: str, source_sha: str,
) -> None:
    if not isinstance(raw, Mapping):
        return
    _add_target(targets, raw, path, source_type, source_sha)
    for key in sorted(_NESTED_TARGET_KEYS):
        if key not in raw or raw[key] is None:
            continue
        for child_path, child in _collection_items(raw[key], f"{path}.{key}"):
            if isinstance(child, Mapping):
                _walk_target_tree(targets, child, child_path, source_type, source_sha)
            elif isinstance(child, str) and key in {"references", "reference_molecules", "intermediates", "states"}:
                _walk_target_tree(targets, {"name": child, "formula": child}, child_path, source_type, source_sha)
    # CORR-style Profile schema stores support as sibling fields, not a support object.
    if "support_motif" in raw or "support_atom_count" in raw:
        support = {
            "name": f"{_name_and_id(raw, path)[0]} support",
            "role": "support_fragment",
            "formula": raw.get("support_motif"),
            "atom_count": raw.get("support_atom_count"),
            "multiplicities": raw.get("support_multiplicities"),
        }
        _add_target(targets, support, f"{path}.support", source_type, source_sha)


def _collect_targets(manifest: Mapping[str, Any], profile: Mapping[str, Any], manifest_sha: str, profile_sha: str) -> dict[str, dict]:
    targets: dict[str, dict] = {}
    for key in _COLLECTION_KEYS:
        if key not in manifest:
            continue
        for path, raw in _collection_items(manifest[key], key):
            if isinstance(raw, Mapping):
                _walk_target_tree(targets, raw, path, "manifest", manifest_sha)
    profile_systems = profile.get("systems")
    if isinstance(profile_systems, Mapping):
        for path, raw in _collection_items(profile_systems, "project_profile.systems"):
            if isinstance(raw, Mapping):
                _walk_target_tree(targets, raw, path, "project_profile", profile_sha)
    elif isinstance(profile_systems, list):
        for path, raw in _collection_items(profile_systems, "project_profile.systems"):
            if isinstance(raw, Mapping):
                _walk_target_tree(targets, raw, path, "project_profile", profile_sha)
    tasks = profile.get("tasks")
    if isinstance(tasks, Mapping):
        wp3 = tasks.get("WP3")
        refs = wp3.get("gas_references") if isinstance(wp3, Mapping) else None
        if isinstance(refs, list):
            for index, value in enumerate(refs):
                if isinstance(value, str) and value.strip():
                    _walk_target_tree(targets, {
                        "name": f"Gas reference {value.strip()}",
                        "role": "reference_molecule", "formula": value.strip(),
                    }, f"project_profile.tasks.WP3.gas_references[{index}]", "project_profile", profile_sha)
    scope = profile.get("scientific_scope")
    if isinstance(scope, Mapping):
        states = []
        if _safe_name(scope.get("reaction_intermediate")):
            states.append(("reaction_intermediate", scope["reaction_intermediate"]))
        products = scope.get("protonation_products")
        if isinstance(products, list):
            states.extend((f"protonation_products[{i}]", x) for i, x in enumerate(products))
        for path, value in states:
            if isinstance(value, str) and value.strip():
                _walk_target_tree(targets, {
                    "name": value.strip(), "role": "adsorbed_state",
                }, f"project_profile.scientific_scope.{path}", "project_profile", profile_sha)
    return targets



def _markdown_cell(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, (dict, list, tuple)):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def render_structure_inventory_markdown(inventory: Mapping[str, Any]) -> str:
    """Render every target/status without hiding blocked or unverified rows."""
    validate_structure_inventory(inventory)
    targets = list(inventory["targets"])
    statuses = sorted({str(item.get("status") or "UNKNOWN") for item in targets})
    lines = [
        "# Structure Inventory",
        "",
        f"- Schema: `{inventory['schema_version']}`",
        f"- Project ID: `{inventory['project_id']}`",
        f"- Project Run ID: `{inventory['project_run_id']}`",
        f"- Inventory SHA-256: `{inventory['inventory_sha256']}`",
        f"- Manifest SHA-256: `{inventory['provenance']['manifest_sha256']}`",
        f"- Source document SHA-256: `{inventory['provenance'].get('source_document_sha256') or inventory['provenance'].get('frozen_docx_sha256')}`",
        f"- Project Profile SHA-256: `{inventory['provenance']['project_profile_sha256']}`",
        f"- Target count: **{len(targets)}**",
        "",
        "## Status counts",
        "",
    ]
    if statuses:
        lines.append("| Status | Targets |")
        lines.append("|---|---:|")
        for status in statuses:
            lines.append(f"| `{status}` | {sum(1 for item in targets if item.get('status') == status)} |")
    else:
        lines.append("No structure target was discovered in the retained Manifest/Profile input.")
    lines.extend([
        "",
        "## All discovered targets",
        "",
        "| Target ID | Name / role | Model family | Composition / atoms | Charge / spin | Source & Evidence | Builder | Completeness / status |",
        "|---|---|---|---|---|---|---|---|",
    ])
    for item in targets:
        composition = item.get("composition")
        composition_text = ", ".join(f"{element}:{count}" for element, count in sorted((composition or {}).items())) if isinstance(composition, Mapping) else "unknown"
        atom_text = f"{item.get('atom_count') if item.get('atom_count') is not None else 'unknown'} atoms"
        source_bits = []
        for source in item.get("source_records") or []:
            source_bits.append(
                f"{source.get('source_type')}:{source.get('source_path')} "
                f"(SHA `{str(source.get('source_sha256') or '')}`)"
            )
        evidence_ids = item.get("source_evidence_ids") or []
        source_bits.append("Evidence IDs: " + (", ".join(evidence_ids) if evidence_ids else "none"))
        for ref in item.get("source_evidence_refs") or []:
            locator = ref.get("locator") if isinstance(ref.get("locator"), Mapping) else {}
            source_bits.append(
                "EvidenceRef "
                + str(ref.get("evidence_id") or "")
                + f" source={ref.get('source_uri') or ref.get('source_type') or '—'}"
                + f" SHA={ref.get('source_sha256') or 'NOT_VERIFIED'}"
                + f" locator={locator.get('kind') or '—'}:{locator.get('value') or '—'}"
            )
        builder = item.get("builder") or {}
        builder_text = f"{builder.get('model_type') or '—'} / {builder.get('status') or '—'}"
        completeness = item.get("parameter_completeness") or {}
        missing = completeness.get("missing") or []
        blockers = item.get("blocking_reasons") or []
        status_text = [
            f"**{item.get('status') or 'UNKNOWN'}**",
            f"Evidence: {item.get('evidence_status') or 'NOT_VERIFIED'}",
            "Missing: " + (", ".join(missing) if missing else "none"),
            "Blockers: " + (", ".join(blockers) if blockers else "none"),
        ]
        role_name = f"{item.get('name') or '—'} / {item.get('role') or '—'}"
        charge_spin = f"charge={item.get('charge') if item.get('charge') is not None else '—'}; spin={_markdown_cell(item.get('spin_candidates'))}"
        lines.append(
            "| " + " | ".join((
                _markdown_cell(item.get("target_id")),
                _markdown_cell(role_name),
                _markdown_cell(item.get("model_family")),
                _markdown_cell(composition_text + "; " + atom_text),
                _markdown_cell(charge_spin),
                _markdown_cell("; ".join(source_bits)),
                _markdown_cell(builder_text),
                _markdown_cell(" | ".join(status_text)),
            )) + " |"
        )
    lines.extend([
        "",
        "## Selection policy",
        "",
        "- Available selection modes: `ALL` or `SPECIFIED` target IDs.",
        "- No Builder is invoked while the Inventory is being generated.",
        "- Scope selection is not scientific approval; model review/approval gates remain separate.",
        "- Any Manifest, Frozen DOCX, Project Profile or Inventory SHA change invalidates the prior Selection Record.",
        "",
    ])
    return "\n".join(lines)


def build_structure_inventory(
    manifest: Mapping[str, Any],
    profile: Mapping[str, Any],
    task1_planning_input: Mapping[str, Any],
    *,
    project_id: str,
    project_run_id: str,
    manifest_sha256: str,
    frozen_docx_sha256: str | None = None,
    secondary_evidence_binding_sha256: str | None = None,
    profile_sha256: str,
    source_document_sha256: str | None = None,
    source_type: str | None = None,
    profile_source: str | None = None,
    profile_path: str | None = None,
    builder_routes: Mapping[str, Any] | None = None,
) -> dict:
    """Build an immutable, read-only inventory from one exact Project Run."""
    if not isinstance(manifest, Mapping) or not isinstance(profile, Mapping) or not isinstance(task1_planning_input, Mapping):
        raise TypeError("Manifest, Project Profile and Task 1 output must be mappings")
    for name, value in (("manifest_sha256", manifest_sha256), ("profile_sha256", profile_sha256)):
        if not _valid_sha(value):
            raise ValueError(f"{name} must be an exact SHA-256 digest")
    if secondary_evidence_binding_sha256 is not None and not _valid_sha(secondary_evidence_binding_sha256):
        raise ValueError("secondary_evidence_binding_sha256 must be an exact SHA-256 digest when supplied")
    identity = task1_planning_input.get("project") or {}
    provenance = task1_planning_input.get("provenance") or {}
    if str(identity.get("project_id") or "") != project_id or str(identity.get("project_run_id") or "") != project_run_id:
        raise ValueError("Task 1 output Project/Run identity does not match the requested inventory")
    if str(provenance.get("manifest_sha256") or "").lower() != manifest_sha256.lower():
        raise ValueError("Task 1 output is not bound to the current retained Manifest SHA")
    expected_source_type = source_type or provenance.get("source_type") or "document"
    expected_source_sha256 = (
        source_document_sha256 or provenance.get("source_document_sha256")
        or frozen_docx_sha256 or provenance.get("frozen_docx_sha256")
    )
    if expected_source_type not in {"document", "owner_intake"} or not _valid_sha(expected_source_sha256):
        raise ValueError("Task 1 output must retain a supported source_type and exact source-document SHA-256")
    if expected_source_type == "document":
        if frozen_docx_sha256 and frozen_docx_sha256.lower() != str(expected_source_sha256).lower():
            raise ValueError("Frozen DOCX SHA does not match the source-document SHA")
        task_source_sha = provenance.get("frozen_docx_sha256") or provenance.get("source_document_sha256")
    else:
        if frozen_docx_sha256:
            raise ValueError("owner_intake source must not be supplied as a Frozen DOCX SHA")
        task_source_sha = provenance.get("source_document_sha256")
    if str(task_source_sha or "").lower() != str(expected_source_sha256).lower():
        raise ValueError("Task 1 output source SHA does not match the retained source bytes")
    if str(profile.get("project_id") or project_id) != project_id:
        raise ValueError("Project Profile project_id does not match this Project Run")

    if builder_routes is None:
        from pipeline_contracts.model_plugins.structure import plugin_routes
        builder_routes = plugin_routes()
    if not isinstance(builder_routes, Mapping):
        raise TypeError("builder_routes must be a mapping")

    targets = _collect_targets(manifest, profile, manifest_sha256, profile_sha256)
    source_registry, invalid_source_ids = _inventory_source_registry(
        provenance, primary_source_type=expected_source_type,
        primary_source_sha256=str(expected_source_sha256),
    )
    refs = task1_planning_input.get("evidence_refs")
    refs_by_id: dict[str, dict] = {}
    invalid_evidence_ref_ids: set[str] = set()
    for item in (refs if isinstance(refs, list) else []):
        if not isinstance(item, Mapping) or not isinstance(item.get("evidence_id"), str) or not item.get("evidence_id"):
            # A malformed unkeyed reference cannot be assigned to a target.
            continue
        evidence_id = str(item["evidence_id"])
        candidate = dict(item)
        previous = refs_by_id.get(evidence_id)
        if previous is not None and previous != candidate:
            # Do not choose one of two conflicting refs. Only targets that cite
            # this ID become NOT_VERIFIED; unrelated targets remain independent.
            refs_by_id.pop(evidence_id, None)
            invalid_evidence_ref_ids.add(evidence_id)
            continue
        if evidence_id in invalid_evidence_ref_ids:
            continue
        source_id = candidate.get("source_id") or "manifest-primary"
        if not isinstance(source_id, str) or not source_id.strip():
            source_id = "invalid-source-id"
        source_id = source_id.strip()
        source = source_registry.get(source_id)
        locator = candidate.get("locator")
        source_uri = source.get("source_uri") if source else None
        uri_matches = (
            candidate.get("source_uri") == source_uri
            if source_id != "manifest-primary" or candidate.get("source_uri") is not None
            else True
        )
        if (
            source is None or source_id in invalid_source_ids
            or candidate.get("source_type") != source.get("source_type")
            or str(candidate.get("source_sha256") or "").lower()
                != str(source.get("source_sha256") or "").lower()
            or not uri_matches
            or not isinstance(locator, Mapping)
            or not locator.get("kind") or not locator.get("value")
        ):
            invalid_evidence_ref_ids.add(evidence_id)
            refs_by_id.pop(evidence_id, None)
            continue
        refs_by_id[evidence_id] = candidate

    raw_secondary_bindings = provenance.get("secondary_evidence_target_bindings", [])
    if not isinstance(raw_secondary_bindings, list):
        raise ValueError("Task 1 secondary_evidence_target_bindings must be an array")
    target_ids = {
        str(item.get("target_id")): item for item in targets.values()
        if isinstance(item, Mapping) and isinstance(item.get("target_id"), str)
    }
    secondary_bindings_by_target: dict[str, list[dict]] = {}
    for raw_binding in raw_secondary_bindings:
        if not isinstance(raw_binding, Mapping):
            raise ValueError("secondary target Evidence binding must be an object")
        target_id = raw_binding.get("target_id")
        source_id = raw_binding.get("source_id")
        field_path = raw_binding.get("field_path")
        status_value = raw_binding.get("status")
        evidence_ids = raw_binding.get("evidence_ids")
        if (
            not isinstance(target_id, str) or target_id not in target_ids
            or not isinstance(source_id, str) or source_id not in source_registry
            or not isinstance(field_path, str) or not field_path.strip()
            or status_value not in {"SUPPORTED", "SOURCE_EVIDENCE_MISSING"}
            or not isinstance(evidence_ids, list)
            or any(not isinstance(value, str) or not value for value in evidence_ids)
            or len(evidence_ids) != len(set(evidence_ids))
            or (status_value == "SUPPORTED" and not evidence_ids)
            or (status_value == "SOURCE_EVIDENCE_MISSING" and evidence_ids)
        ):
            raise ValueError("secondary target Evidence binding identity or support status is malformed")
        source = source_registry[source_id]
        if (
            raw_binding.get("artifact_id") != source.get("artifact_id")
            or str(raw_binding.get("artifact_sha256") or "").lower()
                != str(source.get("source_sha256") or "").lower()
            or raw_binding.get("source_uri") != source.get("source_uri")
        ):
            raise ValueError("secondary target Evidence binding does not match its registered Artifact custody")
        for evidence_id in evidence_ids:
            ref = refs_by_id.get(evidence_id)
            if (
                ref is None or evidence_id in invalid_evidence_ref_ids
                or ref.get("source_id") != source_id
                or ref.get("source_type") != source.get("source_type")
                or str(ref.get("source_sha256") or "").lower()
                    != str(source.get("source_sha256") or "").lower()
                or ref.get("source_uri") != source.get("source_uri")
            ):
                raise ValueError(
                    f"secondary target claim {target_id}:{field_path} does not resolve to its custody-matched EvidenceRef"
                )
        secondary_bindings_by_target.setdefault(target_id, []).append(dict(raw_binding))
    supported_claim_keys = {
        (str(item.get("target_id")), str(item.get("field_path")))
        for values in secondary_bindings_by_target.values()
        for item in values if item.get("status") == "SUPPORTED"
    }

    # Attach Task 1 projection records without treating Profile data as DOCX evidence.
    task1_records = []
    for group in ("systems", "model_requirements"):
        records = task1_planning_input.get(group)
        if isinstance(records, list):
            task1_records.extend((group, x) for x in records if isinstance(x, Mapping))
    for target in targets.values():
        for source in target["source_records"]:
            for evidence_id in source["evidence_ids"]:
                if evidence_id not in target["source_evidence_ids"]:
                    target["source_evidence_ids"].append(evidence_id)
        for group, record in task1_records:
            path = str(record.get("source_manifest_path") or "")
            record_ids = record.get("evidence_ids") if isinstance(record.get("evidence_ids"), list) else []
            raw_claim = record.get("raw_claim") if isinstance(record.get("raw_claim"), Mapping) else {}
            source_field = record.get("source_field") or raw_claim.get("field")
            field_parts = (
                [part for part in str(source_field).split(".") if part]
                if isinstance(source_field, str) else []
            )
            scoped_parent = ".".join(field_parts[:-1]) if len(field_parts) >= 3 else ""
            normalise_scope_path = lambda value: re.sub(r"\[\d+\]", "", str(value)).removeprefix("project_profile.").removeprefix("manifest.")
            source_paths = {
                normalise_scope_path(source.get("source_path") or "")
                for source in target["source_records"] if isinstance(source, Mapping)
            }
            path_related = (
                any(
                    source["source_type"] == "manifest"
                    and path == source["source_path"]
                    for source in target["source_records"]
                )
                or bool(scoped_parent and scoped_parent in source_paths)
            )
            if path_related:
                for evidence_id in record_ids:
                    if isinstance(evidence_id, str) and evidence_id not in target["source_evidence_ids"]:
                        target["source_evidence_ids"].append(evidence_id)
                target["source_records"].append({
                    "source_type": "task1_planning_input",
                    "source_path": f"{group}:{path}",
                    "source_sha256": canonical_sha256(dict(record)),
                    "evidence_ids": sorted({
                        evidence_id for evidence_id in record_ids
                        if isinstance(evidence_id, str) and evidence_id
                    }),
                    "raw_record": deepcopy(dict(record)),
                })
        target_id = str(target.get("target_id") or "")
        target_claim_bindings = secondary_bindings_by_target.get(target_id, [])
        missing_claims = []
        for claim_binding in target_claim_bindings:
            if claim_binding["status"] == "SUPPORTED":
                for evidence_id in claim_binding["evidence_ids"]:
                    if evidence_id not in target["source_evidence_ids"]:
                        target["source_evidence_ids"].append(evidence_id)
                target["source_records"].append({
                    "source_type": "secondary_document_claim",
                    "source_path": (
                        f"{claim_binding['source_id']}:{claim_binding['field_path']}"
                    ),
                    "source_sha256": str(claim_binding["artifact_sha256"]).lower(),
                    "evidence_ids": list(claim_binding["evidence_ids"]),
                })
            elif (
                target_id, str(claim_binding.get("field_path") or "")
            ) not in supported_claim_keys:
                missing_claims.append(deepcopy(claim_binding))
        if target_claim_bindings:
            target["secondary_document_claim_bindings"] = deepcopy(target_claim_bindings)
        if missing_claims:
            target["source_evidence_missing_claims"] = missing_claims

        target["source_evidence_ids"].sort()
        target["source_evidence_refs"] = [
            deepcopy(refs_by_id[x]) for x in target["source_evidence_ids"] if x in refs_by_id
        ]
        family = target.get("model_family")
        route = _route_for(family, builder_routes)
        status, missing, reasons = _target_status(
            family, target.get("composition"), target.get("atom_count"),
            target.get("parameters") or {}, target["source_evidence_ids"],
            target["source_evidence_refs"], route, target.get("conflicts") or (),
        )
        target["builder"] = route
        target["parameter_completeness"] = {
            "complete": not missing,
            "missing": missing,
            "available_parameters": sorted((target.get("parameters") or {}).keys()),
        }
        if missing_claims:
            reasons = sorted(set(reasons + ["SOURCE_EVIDENCE_MISSING"]))
            if status != "NEEDS_SCIENTIFIC_DECISION":
                status = "MISSING_SOURCE_EVIDENCE"
        target["status"] = status
        target["blocking_reasons"] = reasons
        target["evidence_status"] = (
            "VERIFIED" if target["source_evidence_ids"]
            and len(target["source_evidence_refs"]) == len(target["source_evidence_ids"])
            and not missing_claims
            else "NOT_VERIFIED"
        )

    ordered = sorted(targets.values(), key=lambda item: item["target_id"])
    inventory = {
        "schema_version": INVENTORY_SCHEMA_VERSION,
        "project_id": project_id,
        "project_run_id": project_run_id,
        "provenance": {
            "manifest_sha256": manifest_sha256.lower(),
            "frozen_docx_sha256": (
                str(expected_source_sha256).lower() if expected_source_type == "document" else None
            ),
            "source_document_sha256": str(expected_source_sha256).lower(),
            "source_type": expected_source_type,
            "project_profile_sha256": profile_sha256.lower(),
            "project_profile_source": profile_source,
            "project_profile_path": profile_path,
            "task1_planning_input_sha256": canonical_sha256(task1_planning_input),
            "task1_schema_version": task1_planning_input.get("schema_version"),
            "secondary_evidence_binding_sha256": (
                secondary_evidence_binding_sha256.lower()
                if secondary_evidence_binding_sha256 is not None else None
            ),
        },
        "selection_policy": {
            "available_modes": ["ALL", "SPECIFIED"],
            "requires_explicit_user_confirmation": True,
            "build_before_selection": False,
            "scientific_approval_is_separate": True,
        },
        "target_count": len(ordered),
        "targets": ordered,
    }
    inventory["inventory_sha256"] = canonical_sha256(inventory)
    return inventory


def validate_structure_inventory(inventory: Mapping[str, Any]) -> None:
    if not isinstance(inventory, Mapping) or inventory.get("schema_version") != INVENTORY_SCHEMA_VERSION:
        raise ValueError("unsupported or malformed Structure Inventory")
    actual = canonical_sha256({k: v for k, v in inventory.items() if k != "inventory_sha256"})
    expected = str(inventory.get("inventory_sha256") or "").lower()
    if not _valid_sha(expected) or actual != expected:
        raise ValueError("Structure Inventory SHA-256 mismatch")
    targets = inventory.get("targets")
    if not isinstance(targets, list):
        raise ValueError("Structure Inventory targets must be a list")
    ids = [x.get("target_id") for x in targets if isinstance(x, Mapping)]
    if len(ids) != len(targets) or not all(isinstance(x, str) and x for x in ids):
        raise ValueError("Structure Inventory contains a malformed target")
    if len(ids) != len(set(ids)):
        raise ValueError("Structure Inventory contains duplicate target IDs")
    if int(inventory.get("target_count", -1)) != len(targets):
        raise ValueError("Structure Inventory target_count does not match targets")
    if (not isinstance(inventory.get("project_id"), str) or not inventory["project_id"].strip()
            or not isinstance(inventory.get("project_run_id"), str) or not inventory["project_run_id"].strip()):
        raise ValueError("Structure Inventory Project/Run identity is missing")
    provenance = inventory.get("provenance")
    if not isinstance(provenance, Mapping):
        raise ValueError("Structure Inventory provenance is missing")
    for field in ("manifest_sha256", "project_profile_sha256", "task1_planning_input_sha256"):
        if not _valid_sha(provenance.get(field)):
            raise ValueError(f"Structure Inventory provenance {field} is not a SHA-256 digest")
    source_type = provenance.get("source_type", "document")
    if source_type == "document":
        source_sha = provenance.get("frozen_docx_sha256") or provenance.get("source_document_sha256")
        if not _valid_sha(source_sha):
            raise ValueError("Structure Inventory Frozen DOCX source SHA-256 is missing or invalid")
    elif source_type == "owner_intake":
        if provenance.get("frozen_docx_sha256") is not None or not _valid_sha(provenance.get("source_document_sha256")):
            raise ValueError("Structure Inventory owner Intake source SHA-256 is missing or incorrectly labelled")
    else:
        raise ValueError(f"Structure Inventory source_type is unsupported: {source_type}")


def create_selection_record(
    inventory: Mapping[str, Any],
    *,
    mode: str,
    target_ids: Sequence[str] = (),
    selected_by: str,
    rationale: str,
    selection_revision: int,
    selected_target_id: str | None = None,
    candidate_set: Mapping[str, Any] | None = None,
    selected_candidate_id: str | None = None,
    expected_candidate_set_sha256: str | None = None,
    candidate_set_path: str | None = None,
) -> dict:
    """Create an immutable scope record, optionally bound to one exact candidate."""
    validate_structure_inventory(inventory)
    mode = str(mode or "").strip().upper()
    all_ids = [x["target_id"] for x in inventory["targets"]]
    if isinstance(target_ids, (str, bytes)) or not isinstance(target_ids, Sequence):
        raise ValueError("target_ids must be a sequence of target ID strings")
    if mode == "ALL":
        if target_ids:
            raise ValueError("ALL selection must not also supply target_ids")
        selected = list(all_ids)
    elif mode == "SPECIFIED":
        if not target_ids:
            raise ValueError("SPECIFIED selection requires one or more target_ids")
        selected = list(target_ids)
        if any(not isinstance(x, str) or not x for x in selected):
            raise ValueError("target_ids must be non-empty strings")
        if len(selected) != len(set(selected)):
            raise ValueError("target_ids must be unique")
        unknown = sorted(set(selected) - set(all_ids))
        if unknown:
            raise ValueError(f"unknown target_ids: {unknown}")
        selected = [x for x in all_ids if x in set(selected)]
        if set(selected) == set(all_ids):
            raise ValueError("SPECIFIED must select a strict subset; use ALL to select every target")
    else:
        raise ValueError("selection mode must be ALL or SPECIFIED")
    if not selected:
        raise ValueError("selection cannot be empty")
    if isinstance(selection_revision, bool) or not isinstance(selection_revision, int) or selection_revision < 1:
        raise ValueError("selection_revision must be a positive integer")
    if not isinstance(selected_by, str) or not selected_by.strip():
        raise ValueError("selected_by is required")
    if not isinstance(rationale, str) or not rationale.strip():
        raise ValueError("rationale is required")
    if selected_target_id is None and len(selected) == 1:
        selected_target_id = selected[0]
    if selected_target_id is not None and (
        not isinstance(selected_target_id, str) or selected_target_id not in selected
    ):
        raise ValueError("selected_target_id must identify one selected Inventory target")

    candidate_status = "NOT_SELECTED"
    candidate_record = None
    normalized_path = None
    if candidate_set is None:
        if any(value is not None for value in (
            selected_candidate_id, expected_candidate_set_sha256, candidate_set_path,
        )):
            raise ValueError("candidate ID, CandidateSet SHA and path require candidate_set")
    else:
        if not isinstance(candidate_set, Mapping):
            raise ValueError("candidate_set must be a CandidateSet mapping")
        if len(selected) != 1 or not selected_target_id:
            raise ValueError("candidate selection must bind exactly one selected target")
        if not isinstance(selected_candidate_id, str) or not selected_candidate_id.strip():
            raise ValueError("selected_candidate_id is required with candidate_set")
        if not isinstance(expected_candidate_set_sha256, str) or not _SHA256.fullmatch(expected_candidate_set_sha256):
            raise ValueError("expected_candidate_set_sha256 must be a SHA-256 digest")
        from .finite_cluster_candidates import validate_finite_cluster_candidate_set
        validate_finite_cluster_candidate_set(candidate_set)
        candidate_set_id = candidate_set.get("candidate_set_id")
        candidate_set_sha256 = candidate_set.get("candidate_set_sha256")
        if not isinstance(candidate_set_id, str) or not re.fullmatch(r"finite-cluster-set-[0-9a-f]{20}", candidate_set_id):
            raise ValueError("CandidateSet ID is malformed")
        if str(candidate_set_sha256 or "").lower() != expected_candidate_set_sha256.lower():
            raise ValueError("CandidateSet SHA does not match expected_candidate_set_sha256")
        expected_path = f"structure_candidate_sets/{candidate_set_id}.json"
        normalized_path = candidate_set_path.replace("\\", "/") if isinstance(candidate_set_path, str) else ""
        if normalized_path != expected_path:
            raise ValueError("candidate_set_path must be the exact CandidateSet path inside this Project Run")
        matches = [
            row for row in candidate_set.get("geometry_candidates", [])
            if isinstance(row, Mapping) and row.get("candidate_id") == selected_candidate_id
        ]
        if len(matches) != 1:
            raise ValueError("selected_candidate_id must match exactly one candidate in CandidateSet")
        candidate_record = dict(matches[0])
        target = next(item for item in inventory["targets"] if item["target_id"] == selected_target_id)
        if target.get("composition") != candidate_set.get("composition"):
            raise ValueError("CandidateSet composition does not match selected Inventory target")
        if target.get("atom_count") != candidate_set.get("requested_atom_count"):
            raise ValueError("CandidateSet atom count does not match selected Inventory target")
        target_refs = {
            item.get("evidence_id"): item for item in target.get("source_evidence_refs", [])
            if isinstance(item, Mapping) and isinstance(item.get("evidence_id"), str)
        }
        for raw_ref in candidate_set.get("source_evidence_refs", []):
            if not isinstance(raw_ref, Mapping) or target_refs.get(raw_ref.get("evidence_id")) != dict(raw_ref):
                raise ValueError("CandidateSet EvidenceRef is not retained unchanged by selected Inventory target")
        candidate_status = "SELECTED"

    record = {
        "schema_version": SELECTION_SCHEMA_VERSION,
        "project_id": inventory["project_id"],
        "project_run_id": inventory["project_run_id"],
        "selection_revision": selection_revision,
        "mode": mode,
        "selected_target_ids": selected,
        "selected_target_id": selected_target_id,
        "excluded_target_ids": [x for x in all_ids if x not in set(selected)],
        "manifest_sha256": inventory["provenance"]["manifest_sha256"],
        "inventory_sha256": inventory["inventory_sha256"],
        "selected_by": selected_by.strip(),
        "rationale": rationale.strip(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "candidate_selection_status": candidate_status,
        "scientific_approval": "NOT_GRANTED_BY_SCOPE_SELECTION",
        "status": "CONFIRMED",
    }
    if candidate_set is not None and candidate_record is not None:
        record.update({
            "candidate_set_id": candidate_set["candidate_set_id"],
            "candidate_set_sha256": candidate_set["candidate_set_sha256"],
            "candidate_set_path": normalized_path,
            "selected_candidate_id": candidate_record["candidate_id"],
            "selected_candidate_sha256": candidate_record["candidate_sha256"],
        })
    record["selection_sha256"] = canonical_sha256(record)
    validate_selection_record(
        record, inventory,
        current_manifest_sha256=inventory["provenance"]["manifest_sha256"],
    )
    return record


def validate_selection_record(
    selection: Mapping[str, Any],
    inventory: Mapping[str, Any],
    *,
    current_manifest_sha256: str,
) -> None:
    """Validate Selection schema, immutable bindings and optional candidate identity."""
    validate_structure_inventory(inventory)
    if not isinstance(selection, Mapping) or selection.get("schema_version") != SELECTION_SCHEMA_VERSION:
        raise ValueError("unsupported or malformed Structure Selection Record")
    try:
        from jsonschema import Draft202012Validator
    except ImportError as exc:
        raise RuntimeError("Structure Selection schema validation requires jsonschema") from exc
    schema_path = (
        Path(__file__).resolve().parents[2]
        / "docs" / "architecture" / "schemas" / "structure-selection.schema.json"
    )
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"official Structure Selection schema cannot be loaded: {exc}") from exc
    schema_errors = sorted(
        Draft202012Validator(schema).iter_errors(selection),
        key=lambda error: (tuple(str(x) for x in error.absolute_path), error.message),
    )
    if schema_errors:
        detail = "; ".join(
            f"selection schema error at {list(error.absolute_path)!r}: {error.message}"
            for error in schema_errors[:10]
        )
        raise ValueError("Structure Selection JSON Schema validation failed: " + detail)

    expected = str(selection.get("selection_sha256") or "").lower()
    actual = canonical_sha256({k: v for k, v in selection.items() if k != "selection_sha256"})
    if not _valid_sha(expected) or actual != expected:
        raise ValueError("Structure Selection Record SHA-256 mismatch")
    if selection.get("project_id") != inventory.get("project_id") or selection.get("project_run_id") != inventory.get("project_run_id"):
        raise ValueError("Structure Selection Record Project/Run identity mismatch")
    if str(selection.get("manifest_sha256") or "").lower() != current_manifest_sha256.lower():
        raise ValueError("Structure Selection is stale: the current Manifest SHA changed")
    if selection.get("manifest_sha256") != inventory["provenance"]["manifest_sha256"]:
        raise ValueError("Structure Selection Manifest SHA does not match Inventory")
    if selection.get("inventory_sha256") != inventory.get("inventory_sha256"):
        raise ValueError("Structure Selection is stale: the Inventory SHA changed")
    all_ids = [x["target_id"] for x in inventory["targets"]]
    selected = selection.get("selected_target_ids")
    excluded = selection.get("excluded_target_ids")
    if (not isinstance(selected, list) or not selected
            or any(not isinstance(x, str) or not x for x in selected)
            or len(selected) != len(set(selected))):
        raise ValueError("Structure Selection must contain unique non-empty selected target IDs")
    if (not isinstance(excluded, list)
            or any(not isinstance(x, str) or not x for x in excluded)
            or len(excluded) != len(set(excluded))):
        raise ValueError("Structure Selection excluded target IDs are malformed")
    if selection.get("mode") not in {"ALL", "SPECIFIED"}:
        raise ValueError("Structure Selection mode must be ALL or SPECIFIED")
    revision = selection.get("selection_revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ValueError("Structure Selection revision must be a positive integer")
    if (not isinstance(selection.get("selected_by"), str) or not selection["selected_by"].strip()
            or not isinstance(selection.get("rationale"), str) or not selection["rationale"].strip()):
        raise ValueError("Structure Selection must retain selected_by and rationale")
    if set(selected).intersection(excluded) or set(selected).union(excluded) != set(all_ids):
        raise ValueError("Structure Selection does not partition the complete Inventory")
    if selection.get("mode") == "ALL" and set(selected) != set(all_ids):
        raise ValueError("ALL selection does not include every Inventory target")
    if selection.get("mode") == "SPECIFIED" and set(selected) == set(all_ids):
        raise ValueError("SPECIFIED selection must be an explicit subset, not an implicit ALL")
    if selection.get("status") != "CONFIRMED" or selection.get("scientific_approval") != "NOT_GRANTED_BY_SCOPE_SELECTION":
        raise ValueError("Structure Selection status/approval semantics are invalid")

    # Missing candidate_selection_status is a historical target-only record.
    candidate_status = selection.get("candidate_selection_status")
    candidate_fields = (
        "candidate_set_id", "candidate_set_sha256", "candidate_set_path",
        "selected_candidate_id", "selected_candidate_sha256",
    )
    if candidate_status == "NOT_SELECTED":
        if any(selection.get(key) is not None for key in candidate_fields):
            raise ValueError("NOT_SELECTED Selection must not carry candidate identity fields")
    elif candidate_status == "SELECTED":
        if len(selected) != 1 or selection.get("selected_target_id") != selected[0]:
            raise ValueError("candidate Selection must bind exactly one selected target")
        if not isinstance(selection.get("candidate_set_id"), str) or not re.fullmatch(
            r"finite-cluster-set-[0-9a-f]{20}", selection["candidate_set_id"]
        ):
            raise ValueError("candidate Selection CandidateSet ID is invalid")
        if not _valid_sha(selection.get("candidate_set_sha256")):
            raise ValueError("candidate Selection CandidateSet SHA is invalid")
        if not isinstance(selection.get("selected_candidate_id"), str) or not re.fullmatch(
            r"finite-cluster-[0-9a-f]{20}", selection["selected_candidate_id"]
        ):
            raise ValueError("candidate Selection selected_candidate_id is invalid")
        if not _valid_sha(selection.get("selected_candidate_sha256")):
            raise ValueError("candidate Selection selected_candidate_sha256 is invalid")
        expected_path = f"structure_candidate_sets/{selection['candidate_set_id']}.json"
        if selection.get("candidate_set_path") != expected_path:
            raise ValueError("candidate Selection CandidateSet path is invalid")
    elif candidate_status is None:
        if any(selection.get(key) is not None for key in candidate_fields):
            raise ValueError("candidate identity fields require candidate_selection_status")
    else:
        raise ValueError("candidate_selection_status must be SELECTED or NOT_SELECTED")


__all__ = [
    "INVENTORY_SCHEMA_VERSION", "SELECTION_SCHEMA_VERSION",
    "build_structure_inventory", "create_selection_record",
    "validate_structure_inventory", "validate_selection_record",
    "render_structure_inventory_markdown", "canonical_sha256",
]
