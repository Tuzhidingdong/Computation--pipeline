"""Runtime adapters for the pinned fragment-first structure providers.

This module is deliberately a bridge, not a second builder or source registry.
It dispatches to the COD, STK and ASE providers pinned by Issue #200. Inputs
which require an unimplemented scientific or custody decision fail closed.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import json
import math
import re
from io import BytesIO
from pathlib import Path
from typing import Any, Callable

_FRAGMENT_OPERATIONS = {
    "build_explicit_coordination_complex",
    "discover_standard_structure_sources",
    "resolve_source_artifacts",
    "extract_source_fragments",
    "assemble_fragment_topology",
    "generate_multi_start_configurations",
    "audit_declared_invariants",
    "run_constrained_global_exploration",
    "optimize_local_geometry",
}
_FRAGMENT_VALIDATORS = {
    "validate_source_evidence",
    "validate_source_structure_provenance",
    "validate_fragment_atom_provenance",
    "validate_coordination_topology",
    "validate_initial_placement_constraints",
    "validate_invariant_contract",
    "validate_global_search_receipt",
    "validate_optimization_receipt",
    "validate_geometry_report_lineage",
    "validate_topology_report_lineage",
    "validate_cluster_provenance",
    "validate_review_candidate_package",
}
OUTPUTS = {
    "discover_standard_structure_sources": ("source_artifact_refs", "artifact_reference_collection", "application/vnd.pipeline.artifact-reference-collection+json"),
    "resolve_source_artifacts": ("resolved_sources", "structure_collection", "application/vnd.pipeline.structure-collection+json"),
    "extract_source_fragments": ("fragments", "fragment_collection", "application/vnd.pipeline.fragment-collection+json"),
    "assemble_fragment_topology": ("assembled_seeds", "structure_collection", "application/vnd.pipeline.structure-collection+json"),
    "generate_multi_start_configurations": ("placements", "placement_ensemble", "application/vnd.pipeline.placement-ensemble+json"),
    "audit_declared_invariants": ("invariant_contract", "invariant_contract", "application/vnd.pipeline.invariant-contract+json"),
    "run_constrained_global_exploration": ("exploration_candidates", "structure_collection", "application/vnd.pipeline.structure-collection+json"),
}


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _write_json(path: Path, value: Mapping[str, Any]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    if path.exists():
        if path.read_bytes() != payload:
            raise FileExistsError(f"refusing to overwrite non-identical fragment-first output: {path}")
    else:
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_bytes(payload)
        if _sha_file(temporary) != _sha_bytes(payload):
            temporary.unlink(missing_ok=True)
            raise IOError(f"temporary output read-back hash mismatch: {path}")
        temporary.replace(path)
    return _sha_file(path)


def _load_json(path: Any, *, expected_sha256: str | None = None) -> dict[str, Any]:
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise ValueError("a readable JSON artifact path is required")
    source = Path(path).expanduser().resolve(strict=True)
    if not source.is_file():
        raise ValueError(f"artifact is not a regular file: {source}")
    if expected_sha256 and _sha_file(source) != str(expected_sha256).lower():
        raise ValueError(f"artifact SHA-256 mismatch: {source}")
    value = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"artifact root must be a JSON object: {source}")
    return value


def _record_from_step_input(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("typed step input must be a Mapping")
    path = value.get("path")
    if not path:
        raise ValueError("typed step input has no path")
    return _load_json(path, expected_sha256=value.get("sha256"))


def _typed_result(
    operation: str,
    output_dir: str | Path,
    payload: Mapping[str, Any],
    provenance: Mapping[str, Any],
    *,
    provider_id: str,
) -> dict[str, Any]:
    output_name, data_type, format_id = OUTPUTS[operation]
    path = Path(output_dir).expanduser().resolve() / f"{output_name}.json"
    digest = _write_json(path, payload)
    output_record = {
        "path": str(path),
        "data_type": data_type,
        "format_id": format_id,
        "schema_version": "1.0.0",
        "provenance": dict(provenance),
    }
    return {
        "status": "SUCCEEDED",
        "outputs": {output_name: output_record},
        "provider_id": provider_id,
        "output_sha256": digest,
        "scientific_approval": False,
        "artifact_registration": "NOT_PERFORMED",
    }


def _blocked(code: str, message: str) -> dict[str, Any]:
    return {
        "status": "BLOCKED",
        "error_code": code,
        "message": message,
        "scientific_approval": False,
        "artifact_registration": "NOT_PERFORMED",
    }


def _require_sha(value: Any, label: str) -> str:
    text = str(value or "").lower()
    if len(text) != 64 or any(char not in "0123456789abcdef" for char in text):
        raise ValueError(f"{label} must be a SHA-256 digest")
    return text


def _source_evidence_refs(arguments: Mapping[str, Any]) -> list[dict[str, Any]]:
    refs = arguments.get("source_evidence_refs") or arguments.get("evidence_refs") or []
    if not isinstance(refs, list) or not refs:
        raise ValueError("source-backed operation requires non-empty source_evidence_refs")
    normalized = []
    seen = set()
    for item in refs:
        if not isinstance(item, Mapping):
            raise ValueError("each source EvidenceRef must be a Mapping")
        identifier = str(item.get("evidence_id") or item.get("id") or "").strip()
        if not identifier or identifier in seen:
            raise ValueError("source EvidenceRef IDs must be non-empty and unique")
        seen.add(identifier)
        digest = _require_sha(item.get("source_sha256", item.get("sha256")), f"EvidenceRef {identifier} SHA-256")
        locator = item.get("locator")
        if not isinstance(locator, (Mapping, str)) or not locator:
            raise ValueError(f"EvidenceRef {identifier} requires an explicit locator")
        normalized.append({**dict(item), "evidence_id": identifier, "source_sha256": digest})
    return normalized


def _discover(arguments: Mapping[str, Any], output_dir: str | Path) -> dict[str, Any]:
    from .structure_sources.cod import CODClient
    from .structure_sources.cod_discovery import CODDiscoveryClient, CODQuerySpec

    raw_query = arguments.get("query_spec")
    if not isinstance(raw_query, Mapping):
        return _blocked("SOURCE_QUERY_NOT_DECLARED", "query_spec must be explicit and source-backed; the adapter will not invent query terms.")
    evidence = arguments.get("source_search_evidence")
    if not isinstance(evidence, Mapping):
        return _blocked("SOURCE_SEARCH_EVIDENCE_MISSING", "source_search_evidence must identify the evidence authorizing this query.")
    evidence_id = str(evidence.get("evidence_id") or "").strip()
    evidence_sha = _require_sha(evidence.get("source_sha256", evidence.get("sha256")), "source_search_evidence SHA-256")
    locator = evidence.get("locator") or evidence.get("uri")
    if not evidence_id or not locator:
        return _blocked("SOURCE_SEARCH_EVIDENCE_INVALID", "query evidence requires evidence_id, SHA-256 and locator.")
    allowed = {
        "query_id", "query_kind", "formula", "required_elements", "excluded_elements",
        "min_distinct_elements", "max_distinct_elements", "free_text", "smarts",
    }
    query_values = {key: value for key, value in raw_query.items() if key in allowed}
    query_values["source_evidence_locator"] = locator if isinstance(locator, str) else json.dumps(locator, sort_keys=True, ensure_ascii=False)
    query_values["source_evidence_sha256"] = evidence_sha
    try:
        query = CODQuerySpec(**query_values)
    except (TypeError, ValueError) as exc:
        return _blocked("SOURCE_QUERY_INVALID", str(exc))
    max_results = arguments.get("max_records", 20)
    max_fetch = arguments.get("max_cif_retrievals", min(int(max_results), 10))
    if isinstance(max_results, bool) or not isinstance(max_results, int) or not 1 <= max_results <= 100:
        return _blocked("SOURCE_QUERY_LIMIT_INVALID", "max_records must be an integer from 1 to 100.")
    if isinstance(max_fetch, bool) or not isinstance(max_fetch, int) or not 0 <= max_fetch <= max_results:
        return _blocked("SOURCE_FETCH_LIMIT_INVALID", "max_cif_retrievals must be between 0 and max_records.")

    client = CODClient()
    try:
        search = CODDiscoveryClient(client).search(query, max_results=max_results)
        entries = []
        root = Path(output_dir).expanduser().resolve() / "cod_sources"
        for index, row in enumerate(search.records[:max_fetch]):
            cod_id = str(row.get("file", row.get("cod_id", row.get("id", "")))).strip()
            if not cod_id.isdigit():
                continue
            metadata = dict(row)
            metadata["_cod_query_url"] = search.query_url
            entry = client.fetch_entry(cod_id, metadata_row=metadata, output_dir=root / cod_id)
            entries.append(entry.as_record())
    except Exception as exc:
        return _blocked("COD_DISCOVERY_FAILED", f"{type(exc).__name__}: {exc}")

    artifact_hashes = {
        item["raw_cif_artifact"]["artifact_id"]: item["raw_cif_artifact"]["sha256"]
        for item in entries
    }
    payload = {
        "schema_version": "1.0.0",
        "source_database": "Crystallography Open Database",
        "query": query.as_dict(),
        "query_url": search.query_url,
        "total_records": search.total_records,
        "returned_count": search.returned_count,
        "truncated": search.truncated,
        "entries": entries,
        "limitations": [
            "COD CIF bytes and ASE-derived extxyz are external/local sources, not Data_analysis registered Artifacts.",
            "A COD hit is a source candidate, not structural equivalence or scientific approval.",
            "CIF-to-fragment conversion is not inferred from elemental composition.",
        ],
    }
    return _typed_result(
        "discover_standard_structure_sources", output_dir, payload,
        {
            "source_evidence_ref_ids": [evidence_id],
            "query_filter_value_sha256": _sha_bytes(json.dumps(query.as_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
            "source_database_record_id": [item["source"]["cod_id"] for item in entries],
            "source_artifact_sha256": artifact_hashes or {"query_sha256": evidence_sha},
        },
        provider_id="cod_source_discovery",
    )


def _resolve(arguments: Mapping[str, Any], output_dir: str | Path) -> dict[str, Any]:
    from .structure_sources.cod import _parse_cif
    from ase.io import read as ase_read

    raw = arguments.get("source_artifact_refs")
    if isinstance(raw, Mapping) and raw.get("path"):
        raw = _record_from_step_input(raw).get("entries")
    if not isinstance(raw, list) or not raw:
        return _blocked("SOURCE_ARTIFACTS_MISSING", "source_artifact_refs must contain COD source records or resolved source records.")
    resolved = []
    for entry in raw:
        if not isinstance(entry, Mapping):
            return _blocked("SOURCE_ARTIFACT_REF_INVALID", "each source artifact record must be an object.")
        artifact = entry.get("raw_cif_artifact")
        derived = entry.get("derived_structure_artifact")
        if not isinstance(artifact, Mapping) or not isinstance(derived, Mapping):
            return _blocked("SOURCE_ARTIFACT_REF_INVALID", "a COD source record must include raw_cif_artifact and derived_structure_artifact.")
        cif_path = Path(str(artifact.get("local_path") or "")).expanduser().resolve()
        xyz_path = Path(str(derived.get("local_path") or "")).expanduser().resolve()
        if not cif_path.is_file() or _sha_file(cif_path) != _require_sha(artifact.get("sha256"), "COD CIF SHA-256"):
            return _blocked("SOURCE_ARTIFACT_SHA_MISMATCH", f"COD source bytes are missing or changed: {cif_path}")
        if not xyz_path.is_file() or _sha_file(xyz_path) != _require_sha(derived.get("sha256"), "derived structure SHA-256"):
            return _blocked("SOURCE_STRUCTURE_SHA_MISMATCH", f"ASE derivative is missing or changed: {xyz_path}")
        try:
            atoms, parsed, normalized = _parse_cif(cif_path.read_bytes())
            readback = ase_read(str(xyz_path), format="extxyz")
        except Exception as exc:
            return _blocked("SOURCE_STRUCTURE_READBACK_FAILED", f"{type(exc).__name__}: {exc}")
        if len(readback) != len(atoms) or readback.get_chemical_symbols() != atoms.get_chemical_symbols():
            return _blocked("SOURCE_STRUCTURE_READBACK_MISMATCH", "ASE extxyz read-back changed atom count or elemental identities.")
        if _sha_bytes(normalized) != _require_sha(derived.get("sha256"), "normalized structure SHA-256"):
            return _blocked("SOURCE_STRUCTURE_DERIVATION_MISMATCH", "re-parsed COD CIF does not reproduce the recorded normalized extxyz SHA-256.")
        resolved.append({
            "cod_id": entry.get("source", {}).get("cod_id"),
            "source_artifact_id": artifact.get("artifact_id"),
            "source_artifact_sha256": artifact.get("sha256"),
            "source_uri": artifact.get("uri"),
            "source_path": str(cif_path),
            "structure_path": str(xyz_path),
            "structure_sha256": derived.get("sha256"),
            "atom_count": len(readback),
            "atom_inventory": {symbol: readback.get_chemical_symbols().count(symbol) for symbol in sorted(set(readback.get_chemical_symbols()))},
            "parser": parsed.get("parser"),
            "registration_status": artifact.get("registration_status"),
            "source_evidence_ref_candidate": entry.get("evidence_ref_candidate"),
        })
    if not resolved:
        return _blocked("SOURCE_RESOLUTION_EMPTY", "no source artifact was resolved.")
    payload = {"schema_version": "1.0.0", "resolved_sources": resolved}
    return _typed_result(
        "resolve_source_artifacts", output_dir, payload,
        {
            "source_artifact_object_id": [item["source_artifact_id"] for item in resolved],
            "source_artifact_sha256": {item["source_artifact_id"]: item["source_artifact_sha256"] for item in resolved},
            "parser_name_version": sorted({f"{item['parser']['id']}@{item['parser']['version']}" for item in resolved if item.get("parser")}),
            "normalized_structure_sha256": {item["source_artifact_id"]: item["structure_sha256"] for item in resolved},
            "readback_validation_report_sha256": _sha_bytes(json.dumps(resolved, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
            "atom_inventory": {item["source_artifact_id"]: item["atom_inventory"] for item in resolved},
        },
        provider_id="cod_ase_source_resolver",
    )




def _extract_explicit_cif_fragments(arguments: Mapping[str, Any], output_dir: str | Path) -> dict[str, Any]:
    """Convert only an ordered P1 CIF with explicit bond-table rows and explicit role/donor evidence."""
    from .structure_sources.cod import _parse_cif

    specs = arguments.get("fragment_specs")
    plan = arguments.get("component_plan")
    if not isinstance(specs, list) or not specs or not isinstance(plan, Mapping):
        return _blocked("CIF_FRAGMENT_SPEC_MISSING", "CIF extraction requires ComponentPlan source EvidenceRefs and explicit fragment_specs.")
    source_specs = [item.get("source") for item in specs if isinstance(item, Mapping)]
    if len(source_specs) != len(specs) or not source_specs or any(not isinstance(item, Mapping) for item in source_specs):
        return _blocked("CIF_SOURCE_REF_INVALID", "every fragment spec must identify the same immutable source CIF path and SHA.")
    first_source = source_specs[0]
    cif_path = Path(str(first_source.get("path") or "")).expanduser().resolve()
    if cif_path.suffix.lower() != ".cif" or not cif_path.is_file():
        return _blocked("CIF_SOURCE_MISSING", "CIF source path must be a readable .cif file.")
    cif_sha = _sha_file(cif_path)
    if cif_sha != _require_sha(first_source.get("sha256"), "source CIF SHA-256"):
        return _blocked("CIF_SOURCE_SHA_MISMATCH", "source CIF bytes changed after discovery.")
    for item in source_specs[1:]:
        if Path(str(item.get("path") or "")).expanduser().resolve() != cif_path or str(item.get("sha256") or "").lower() != cif_sha:
            return _blocked("CIF_SOURCE_MIXED", "one extraction invocation may only map one exact CIF source byte stream.")

    evidence_refs = plan.get("source_evidence_refs")
    if not isinstance(evidence_refs, list) or not evidence_refs:
        return _blocked("CIF_SOURCE_EVIDENCE_MISSING", "ComponentPlan.source_evidence_refs must contain the exact CIF source EvidenceRef.")
    evidence_by_id = {}
    for ref in evidence_refs:
        if not isinstance(ref, Mapping):
            return _blocked("CIF_SOURCE_EVIDENCE_INVALID", "ComponentPlan source EvidenceRefs must be objects.")
        ref_id = str(ref.get("evidence_id") or "").strip()
        ref_sha = str(ref.get("source_sha256", ref.get("sha256", ""))).lower()
        if ref_id and ref_sha == cif_sha:
            evidence_by_id[ref_id] = dict(ref)
    if not evidence_by_id:
        return _blocked("CIF_SOURCE_EVIDENCE_MISMATCH", "no ComponentPlan EvidenceRef identifies the exact downloaded CIF SHA-256.")
    approved_decisions = arguments.get("approved_decision_records") or []
    if not isinstance(approved_decisions, list):
        return _blocked("CIF_DECISION_RECORDS_INVALID", "approved_decision_records must be a list.")
    decision_refs = set(str(item) for item in (plan.get("decision_record_refs") or []))
    approved_by_id = {}
    for record in approved_decisions:
        if not isinstance(record, Mapping):
            continue
        decision_id = str(record.get("decision_id") or "")
        if (
            decision_id
            and decision_id in decision_refs
            and record.get("status") == "APPROVED_BY_USER"
            and record.get("approval_ref")
            and isinstance(record.get("selected_value"), Mapping)
        ):
            approved_by_id[decision_id] = dict(record)

    def decision_matches(decision_id: Any, expected: Mapping[str, Any]) -> bool:
        record = approved_by_id.get(str(decision_id or ""))
        selected_value = record.get("selected_value") if record else None
        return isinstance(selected_value, Mapping) and all(selected_value.get(key) == value for key, value in expected.items())

    try:
        atoms, parsed, _ = _parse_cif(cif_path.read_bytes())
    except Exception as exc:
        return _blocked("CIF_SOURCE_PARSE_FAILED", f"{type(exc).__name__}: {exc}")
    symmetry = parsed.get("symmetry") or {}
    if int(symmetry.get("space_group_number") or 0) != 1:
        return _blocked("CIF_SYMMETRY_EXPANSION_UNSUPPORTED", "source-to-atom mapping currently accepts only P1 CIF data; symmetry expansion needs its own explicit atom map.")
    if parsed.get("disorder_status") != "ORDERED":
        return _blocked("CIF_DISORDER_UNSUPPORTED", "partially occupied or mixed-occupancy CIF sites cannot be converted into one deterministic fragment graph.")
    sites = parsed.get("occupancy_sites") or []
    if len(sites) != len(atoms) or not sites:
        return _blocked("CIF_ATOM_SITE_MAP_INCOMPLETE", "CIF source atom-site rows do not map one-to-one to parsed ASE atoms.")
    labels = [item.get("label") for item in sites]
    if any(not isinstance(label, str) or not label.strip() for label in labels) or len(labels) != len(set(labels)):
        return _blocked("CIF_ATOM_SITE_LABELS_INVALID", "all CIF atom sites must have unique, explicit _atom_site_label values.")
    if [atoms[index].symbol for index in range(len(atoms))] != [str(item.get("element")) for item in sites]:
        return _blocked("CIF_ATOM_SITE_ORDER_MISMATCH", "ASE parsed atom order differs from the original CIF atom-site row order.")
    if any(not math.isclose(float(item.get("occupancy") or 0), 1.0, abs_tol=1e-6) for item in sites):
        return _blocked("CIF_PARTIAL_OCCUPANCY", "all selected CIF atom sites must have unit occupancy.")

    tags = {str(key).lower(): value for key, value in dict(atoms.info).items()}
    def values(key: str) -> list[str]:
        raw = tags.get(key.lower())
        if raw is None:
            return []
        if isinstance(raw, (list, tuple)):
            return [str(item).strip().strip("'\\\"") for item in raw]
        return [str(raw).strip().strip("'\\\"")]

    bond_a = values("_geom_bond_atom_site_label_1")
    bond_b = values("_geom_bond_atom_site_label_2")
    bond_type = values("_geom_bond_type")
    if not bond_a or len(bond_a) != len(bond_b) or len(bond_a) != len(bond_type):
        return _blocked("CIF_EXPLICIT_CONNECTIVITY_MISSING", "CIF must provide matched _geom_bond atom labels and explicit bond orders; connectivity is never inferred from distances.")
    site_sym_a = values("_geom_bond_site_symmetry_1")
    site_sym_b = values("_geom_bond_site_symmetry_2")
    for symmetry_values in (site_sym_a, site_sym_b):
        if symmetry_values and any(value not in {"", ".", "?", "1_555"} for value in symmetry_values):
            return _blocked("CIF_BOND_SYMMETRY_UNSUPPORTED", "non-identity CIF bond site symmetry requires an explicit crystallographic image transform.")
    index_by_label = {label: index for index, label in enumerate(labels)}
    bond_orders = {"SING": 1, "SINGLE": 1, "DOUB": 2, "DOUBLE": 2, "TRIP": 3, "TRIPLE": 3, "AROM": 4, "AROMATIC": 4}
    source_bonds = []
    for index, (a, b, raw_order) in enumerate(zip(bond_a, bond_b, bond_type)):
        if a not in index_by_label or b not in index_by_label or a == b:
            return _blocked("CIF_BOND_LABEL_UNRESOLVED", f"CIF geom_bond row {index} references an unknown or identical atom label.")
        token = raw_order.upper()
        if token not in bond_orders:
            return _blocked("CIF_BOND_ORDER_UNSUPPORTED", f"CIF geom_bond row {index} has unsupported explicit bond type {raw_order!r}.")
        i, j = index_by_label[a], index_by_label[b]
        distance = float(atoms.get_distance(i, j, mic=False))
        source_bonds.append({"label_a": a, "label_b": b, "order": bond_orders[token], "distance_angstrom": distance})
    coords = [tuple(float(value) for value in atoms.positions[index]) for index in range(len(atoms))]
    component_ids = {}
    fragment_records = []
    source_to_id = {}
    evidence_ids_used = set()
    derived_dir = Path(output_dir).expanduser().resolve() / "derived-fragments"
    derived_dir.mkdir(parents=True, exist_ok=True)
    safe_id_re = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
    for index, spec in enumerate(specs):
        fragment_id = str(spec.get("fragment_id") or "").strip()
        role = spec.get("role")
        selected = spec.get("source_atom_labels")
        evidence_ids = spec.get("evidence_ids")
        if not fragment_id or not safe_id_re.fullmatch(fragment_id) or role not in {"metal", "ligand"}:
            return _blocked("CIF_FRAGMENT_ROLE_INVALID", f"fragment_specs[{index}] requires a safe fragment_id and explicit metal/ligand role.")
        if not isinstance(selected, list) or not selected or len(selected) != len(set(selected)) or any(label not in index_by_label for label in selected):
            return _blocked("CIF_FRAGMENT_ATOM_SELECTION_INVALID", f"{fragment_id} must select unique existing CIF atom-site labels.")
        if not isinstance(evidence_ids, list) or not evidence_ids or any(str(value) not in evidence_by_id for value in evidence_ids):
            return _blocked("CIF_FRAGMENT_ROLE_EVIDENCE_MISSING", f"{fragment_id} role/atom selection must cite ComponentPlan source EvidenceRefs.")
        decision_ids = spec.get("decision_record_ids") or []
        decision_values = {
            "fragment_id": fragment_id,
            "role": role,
            "source_atom_labels": list(selected),
        }
        if role == "metal":
            decision_values["metal_anchor_atom_label"] = spec.get("metal_anchor_atom_label")
        else:
            decision_values["donor_atom_labels"] = list(spec.get("donor_atom_labels") or [])
        if not isinstance(decision_ids, list) or not any(decision_matches(value, decision_values) for value in decision_ids):
            return _blocked("CIF_FRAGMENT_DECISION_NOT_APPROVED", f"{fragment_id} role, atom selection and donor/anchor map require an APPROVED_BY_USER DecisionRecord referenced by ComponentPlan.")
        evidence_ids_used.update(str(value) for value in evidence_ids)
        evidence_ids_used.update(str(value) for value in decision_ids if str(value) in approved_by_id)
        atom_ids = [f"COD{str(arguments.get('cod_id') or 'source')}.{re.sub(r'[^A-Za-z0-9_.-]', '_', str(label))}" for label in selected]
        if any(len(atom_id) > 80 or not safe_id_re.fullmatch(atom_id) for atom_id in atom_ids):
            return _blocked("CIF_SOURCE_ATOM_ID_INVALID", f"{fragment_id} has source labels that cannot be represented as stable local atom IDs.")
        if any(atom_id in source_to_id for atom_id in atom_ids):
            return _blocked("CIF_SOURCE_ATOM_ASSIGNED_TWICE", f"{fragment_id} reuses a source atom already assigned to another fragment.")
        for label, atom_id in zip(selected, atom_ids):
            source_to_id[atom_id] = label
            component_ids[label] = fragment_id
        local_indices = [index_by_label[label] for label in selected]
        centroid = [sum(coords[atom_index][axis] for atom_index in local_indices) / len(local_indices) for axis in range(3)]
        site_position = spec.get("site_position_angstrom", centroid)
        if not isinstance(site_position, list) or len(site_position) != 3 or any(not math.isfinite(float(value)) for value in site_position):
            return _blocked("CIF_FRAGMENT_POSITION_INVALID", f"{fragment_id} requires a finite source-backed or approved three-vector site position.")
        internal = []
        for bond in source_bonds:
            if bond["label_a"] in selected and bond["label_b"] in selected:
                internal.append(bond)
        if role == "ligand":
            if len(selected) < 2:
                return _blocked("CIF_LIGAND_CONNECTIVITY_MISSING", f"{fragment_id} ligand requires a connected multi-atom source graph.")
            adjacency = {label: set() for label in selected}
            for bond in internal:
                adjacency[bond["label_a"]].add(bond["label_b"])
                adjacency[bond["label_b"]].add(bond["label_a"])
            reached = set()
            stack = [selected[0]]
            while stack:
                node = stack.pop()
                if node in reached:
                    continue
                reached.add(node)
                stack.extend(adjacency[node] - reached)
            if reached != set(selected):
                return _blocked("CIF_LIGAND_GRAPH_DISCONNECTED", f"{fragment_id} selected atom sites are not one source-connected fragment.")
        if role == "metal":
            anchor_label = spec.get("metal_anchor_atom_label")
            if anchor_label not in selected:
                return _blocked("CIF_METAL_ANCHOR_UNRESOLVED", f"{fragment_id} requires an explicit metal_anchor_atom_label cited by source EvidenceRefs.")
            anchor_id = atom_ids[selected.index(anchor_label)]
        else:
            donor_labels = spec.get("donor_atom_labels")
            if not isinstance(donor_labels, list) or len(donor_labels) not in {1, 2} or len(donor_labels) != len(set(donor_labels)) or any(value not in selected for value in donor_labels):
                return _blocked("CIF_DONOR_ATOMS_UNRESOLVED", f"{fragment_id} requires one or two explicitly evidenced donor_atom_labels.")
            donor_ids = [atom_ids[selected.index(label)] for label in donor_labels]
        file_path = derived_dir / f"{fragment_id}.mol"
        atom_lines = []
        for mol_index, source_index in enumerate(local_indices, start=1):
            xyz = [coords[source_index][axis] - centroid[axis] for axis in range(3)]
            atom_lines.append(f"M  V30 {mol_index} {atoms[source_index].symbol} {xyz[0]:.8f} {xyz[1]:.8f} {xyz[2]:.8f} 0")
        bond_lines = []
        local_index = {label: position + 1 for position, label in enumerate(selected)}
        for bond_index, bond in enumerate(internal, start=1):
            bond_lines.append(f"M  V30 {bond_index} {bond['order']} {local_index[bond['label_a']]} {local_index[bond['label_b']]}")
        mol_lines = [
            fragment_id,
            "  Computation--pipeline audited CIF fragment conversion",
            "",
            f"  0 {len(atom_lines):3d} {len(bond_lines):3d} 0 0 0 0 0 0 0999 V3000",
            "M  V30 BEGIN CTAB",
            f"M  V30 COUNTS {len(atom_lines)} {len(bond_lines)} 0 0 0",
            "M  V30 BEGIN ATOM",
            *atom_lines,
            "M  V30 END ATOM",
            "M  V30 BEGIN BOND",
            *bond_lines,
            "M  V30 END BOND",
            "M  V30 END CTAB",
            "M  END",
            "",
        ]
        file_path.write_text("\n".join(mol_lines), encoding="utf-8")
        derived_sha = _sha_file(file_path)
        source_evidence = evidence_by_id[str(evidence_ids[0])]
        uri = source_evidence.get("uri") or source_evidence.get("source_uri") or source_evidence.get("locator")
        if isinstance(uri, Mapping):
            uri = json.dumps(uri, ensure_ascii=False, sort_keys=True)
        if not isinstance(uri, str) or not uri.strip():
            return _blocked("CIF_EVIDENCE_LOCATOR_MISSING", f"{fragment_id} source EvidenceRef has no URI/locator.")
        source_artifact_id = source_evidence.get("source_artifact_id") or source_evidence.get("artifact_id") or f"COD-CIF:{arguments.get('cod_id') or 'source'}"
        evidence_ref = {
            "evidence_id": str(evidence_ids[0]),
            "uri": uri,
            "source_sha256": cif_sha,
            "derived_artifact_sha256": derived_sha,
            "derived_from_source_artifact_id": str(source_artifact_id),
            "locator": {"source_atom_labels": list(selected), "derived_file": file_path.name, "atom_order": list(selected)},
        }
        record = {
            "fragment_id": fragment_id,
            "role": role,
            "source": {"path": str(file_path), "sha256": derived_sha},
            "evidence_ref": evidence_ref,
            "atom_ids": atom_ids,
            "source_atom_labels": list(selected),
            "site_position_angstrom": [float(value) for value in site_position],
            "fragment_internal_connectivity": [
                {"atom1_id": atom_ids[selected.index(bond["label_a"])], "atom2_id": atom_ids[selected.index(bond["label_b"])], "bond_order": bond["order"], "source_distance_angstrom": bond["distance_angstrom"]}
                for bond in internal
            ],
        }
        if role == "metal":
            record["metal_anchor_atom_id"] = anchor_id
        else:
            record["donor_atom_ids"] = donor_ids
        fragment_records.append(record)

    excluded = arguments.get("excluded_source_atom_labels", [])
    if not isinstance(excluded, list) or any(label not in index_by_label for label in excluded):
        return _blocked("CIF_EXCLUDED_ATOM_LIST_INVALID", "excluded_source_atom_labels must contain only source labels explicitly outside the fragment hypothesis.")
    if set(labels) != set(component_ids) | set(excluded) or set(component_ids) & set(excluded):
        missing = sorted(set(labels) - set(component_ids) - set(excluded))
        duplicated = sorted(set(component_ids) & set(excluded))
        return _blocked("CIF_SOURCE_ATOM_COVERAGE_INCOMPLETE", f"every source atom must be assigned once or explicitly excluded; unassigned={missing}, overlap={duplicated}.")
    for bond in source_bonds:
        left_fragment = component_ids.get(bond["label_a"])
        right_fragment = component_ids.get(bond["label_b"])
        if left_fragment and right_fragment and left_fragment != right_fragment:
            # Inter-fragment bonds must be repeated below as an explicit coordination edge.
            if not any(
                (
                    edge.get("metal_fragment_id") == left_fragment
                    and edge.get("ligand_fragment_id") == right_fragment
                    and edge.get("metal_atom_label") == bond["label_a"]
                    and edge.get("ligand_atom_label") == bond["label_b"]
                ) or (
                    edge.get("metal_fragment_id") == right_fragment
                    and edge.get("ligand_fragment_id") == left_fragment
                    and edge.get("metal_atom_label") == bond["label_b"]
                    and edge.get("ligand_atom_label") == bond["label_a"]
                )
                for edge in (arguments.get("coordination_edges") or [])
                if isinstance(edge, Mapping)
            ):
                return _blocked("CIF_CROSS_FRAGMENT_BOND_UNDECLARED", f"source bond {bond['label_a']}--{bond['label_b']} crosses fragments without an explicit coordination edge.")
    edges_raw = arguments.get("coordination_edges")
    if not isinstance(edges_raw, list) or not edges_raw:
        return _blocked("CIF_COORDINATION_TOPOLOGY_MISSING", "coordination_edges must be explicitly supported by source EvidenceRefs or approved DecisionRecords.")
    fragment_by_id = {item["fragment_id"]: item for item in fragment_records}
    id_for_label = {}
    for fragment in fragment_records:
        for label, atom_id in zip(fragment["source_atom_labels"], fragment["atom_ids"]):
            id_for_label[label] = atom_id
    mapped_edges = []
    for index, edge in enumerate(edges_raw):
        if not isinstance(edge, Mapping):
            return _blocked("CIF_COORDINATION_EDGE_INVALID", f"coordination_edges[{index}] must be an object.")
        evidence_ids = edge.get("evidence_ids") or []
        decision_id = edge.get("decision_record_id")
        if not isinstance(evidence_ids, list) or any(str(value) not in evidence_by_id for value in evidence_ids):
            return _blocked("CIF_COORDINATION_EDGE_EVIDENCE_MISSING", f"coordination_edges[{index}] cites a source EvidenceRef outside the ComponentPlan.")
        edge_decision = {
            "metal_fragment_id": edge.get("metal_fragment_id"),
            "metal_atom_label": edge.get("metal_atom_label"),
            "ligand_fragment_id": edge.get("ligand_fragment_id"),
            "ligand_atom_label": edge.get("ligand_atom_label"),
            "distance_range_angstrom": edge.get("distance_range_angstrom"),
        }
        if not decision_matches(decision_id, edge_decision):
            return _blocked("CIF_COORDINATION_EDGE_NOT_APPROVED", f"coordination_edges[{index}] must exactly match an APPROVED_BY_USER DecisionRecord referenced by ComponentPlan.")
        evidence_ids_used.update(str(value) for value in evidence_ids)
        evidence_ids_used.add(str(decision_id))
        metal_id, ligand_id = edge.get("metal_fragment_id"), edge.get("ligand_fragment_id")
        metal_fragment, ligand_fragment = fragment_by_id.get(str(metal_id)), fragment_by_id.get(str(ligand_id))
        metal_label, ligand_label = edge.get("metal_atom_label"), edge.get("ligand_atom_label")
        if not metal_fragment or metal_fragment["role"] != "metal" or not ligand_fragment or ligand_fragment["role"] != "ligand":
            return _blocked("CIF_COORDINATION_EDGE_ENDPOINT_INVALID", f"coordination_edges[{index}] must join one declared metal and one ligand fragment.")
        if metal_label not in metal_fragment["source_atom_labels"] or ligand_label not in ligand_fragment["source_atom_labels"]:
            return _blocked("CIF_COORDINATION_EDGE_ATOM_INVALID", f"coordination_edges[{index}] endpoint labels are not in their declared source fragments.")
        if metal_label not in labels or ligand_label not in labels:
            return _blocked("CIF_COORDINATION_EDGE_LABEL_INVALID", f"coordination_edges[{index}] labels are absent from the source CIF.")
        bounds = edge.get("distance_range_angstrom")
        if not isinstance(bounds, list) or len(bounds) != 2:
            return _blocked("CIF_COORDINATION_DISTANCE_RANGE_MISSING", f"coordination_edges[{index}] requires an explicit [min,max] distance range.")
        lower, upper = float(bounds[0]), float(bounds[1])
        if not math.isfinite(lower) or not math.isfinite(upper) or lower <= 0 or upper <= lower:
            return _blocked("CIF_COORDINATION_DISTANCE_RANGE_INVALID", f"coordination_edges[{index}] has invalid distance bounds.")
        observed = float(atoms.get_distance(index_by_label[metal_label], index_by_label[ligand_label], mic=False))
        if not lower <= observed <= upper:
            return _blocked("CIF_COORDINATION_SOURCE_DISTANCE_OUT_OF_RANGE", f"{metal_label}--{ligand_label} source distance {observed:.4f} Å is outside the explicit range.")
        mapped_edges.append({
            "metal_fragment_id": metal_id,
            "metal_atom_id": id_for_label[metal_label],
            "ligand_fragment_id": ligand_id,
            "ligand_atom_id": id_for_label[ligand_label],
            "distance_range_angstrom": [lower, upper],
            "source_distance_angstrom": observed,
            "evidence_ids": list(evidence_ids),
            "decision_record_id": decision_id,
        })
    random_seed = arguments.get("random_seed")
    tolerance = arguments.get("internal_bond_distance_tolerance_angstrom")
    if isinstance(random_seed, bool) or not isinstance(random_seed, int) or random_seed < 0:
        return _blocked("CIF_FRAGMENT_RANDOM_SEED_MISSING", "random_seed must be an explicit non-negative integer.")
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or not math.isfinite(float(tolerance)) or float(tolerance) <= 0:
        return _blocked("CIF_INTERNAL_BOND_TOLERANCE_MISSING", "internal_bond_distance_tolerance_angstrom must be explicit and positive.")
    recipe = {
        "schema_version": "1.0.0",
        "recipe_id": str(arguments.get("recipe_id") or f"cod-{arguments.get('cod_id') or 'source'}-fragment-recipe"),
        "random_seed": random_seed,
        "internal_bond_distance_tolerance_angstrom": float(tolerance),
        "fragments": fragment_records,
        "coordination_edges": mapped_edges,
        "source_evidence_refs": [
            {"evidence_id": item, "source_sha256": cif_sha}
            for item in sorted(evidence_ids_used)
        ],
        "excluded_source_atom_labels": list(excluded),
    }
    payload = {
        "schema_version": "1.0.0",
        "fragments": fragment_records,
        "assembly_recipe": recipe,
        "source_artifact": {"path": str(cif_path), "sha256": cif_sha, "format_id": "cif"},
        "source_atom_site_count": len(sites),
        "assigned_atom_count": len(component_ids),
        "excluded_atom_labels": list(excluded),
        "source_bond_count": len(source_bonds),
        "source_evidence_refs": [dict(value) for value in evidence_by_id.values()],
        "conversion_policy": "strict P1, ordered occupancy, original atom-site labels, explicit geom_bond order, exact source/decision evidence; no bond, donor, anchor or topology inference",
    }
    return _typed_result(
        "extract_source_fragments", output_dir, payload,
        {
            "source_artifact_object_id": [item["evidence_ref"]["derived_from_source_artifact_id"] for item in fragment_records],
            "source_artifact_sha256": {item["fragment_id"]: cif_sha for item in fragment_records},
            "source_atom_ids": {item["fragment_id"]: item["source_atom_labels"] for item in fragment_records},
            "fragment_atom_ids": {item["fragment_id"]: item["atom_ids"] for item in fragment_records},
            "source_to_fragment_atom_id_map": {item["fragment_id"]: dict(zip(item["source_atom_labels"], item["atom_ids"])) for item in fragment_records},
            "anchor_atom_ids": {item["fragment_id"]: item.get("metal_anchor_atom_id") for item in fragment_records if item["role"] == "metal"},
            "donor_atom_ids": {item["fragment_id"]: item.get("donor_atom_ids", []) for item in fragment_records if item["role"] == "ligand"},
            "fragment_internal_connectivity": {item["fragment_id"]: item["fragment_internal_connectivity"] for item in fragment_records},
            "fragment_graph_sha256": {item["fragment_id"]: _sha_bytes(json.dumps(item["fragment_internal_connectivity"], sort_keys=True, separators=(",", ":")).encode("utf-8")) for item in fragment_records},
        },
        provider_id="cod_p1_explicit_bond_fragment_extractor",
    )


def _extract(arguments: Mapping[str, Any], output_dir: str | Path) -> dict[str, Any]:
    """Extract only explicit source-backed fragments from a supported source format."""
    args = dict(arguments)
    specs = args.get("fragment_specs")
    resolved_input = args.get("resolved_sources")
    if isinstance(resolved_input, Mapping) and resolved_input.get("path"):
        resolved_payload = _record_from_step_input(resolved_input)
        resolved_records = resolved_payload.get("resolved_sources") or []
        if not isinstance(resolved_records, list) or not resolved_records:
            return _blocked("RESOLVED_SOURCE_COLLECTION_EMPTY", "resolved_sources contains no source records.")
        normalized_specs = []
        for raw_spec in specs if isinstance(specs, list) else []:
            if not isinstance(raw_spec, Mapping):
                return _blocked("FRAGMENT_SPEC_INVALID", "every fragment spec must be an object.")
            spec = dict(raw_spec)
            if not isinstance(spec.get("source"), Mapping):
                cod_id = str(spec.get("cod_id") or resolved_records[0].get("cod_id") or "")
                match = next((item for item in resolved_records if str(item.get("cod_id") or "") == cod_id), None)
                if match is None:
                    return _blocked("RESOLVED_SOURCE_NOT_FOUND", f"no resolved COD source matches cod_id={cod_id!r}.")
                spec["source"] = {"path": match["source_path"], "sha256": match["source_artifact_sha256"]}
                spec.setdefault("cod_id", match.get("cod_id"))
            normalized_specs.append(spec)
        args["fragment_specs"] = normalized_specs
    specs = args.get("fragment_specs")
    if isinstance(specs, list) and specs and isinstance(specs[0], Mapping):
        source = specs[0].get("source")
        if isinstance(source, Mapping) and str(source.get("path") or "").lower().endswith(".cif"):
            return _extract_explicit_cif_fragments(args, output_dir)
    try:
        import stk
    except ImportError:
        return _blocked("STK_UNAVAILABLE", "source fragment extraction requires the pinned STK dependency.")
    if not isinstance(specs, list) or not specs:
        return _blocked("FRAGMENT_SPECS_MISSING", "fragment_specs must explicitly supply role, site position and atom IDs; donor/anchor identities are never inferred.")
    fragments = []
    all_evidence = []
    all_atom_ids = {}
    for index, raw in enumerate(specs):
        if not isinstance(raw, Mapping):
            return _blocked("FRAGMENT_SPEC_INVALID", f"fragment_specs[{index}] must be an object.")
        fragment_id = str(raw.get("fragment_id") or "").strip()
        role = raw.get("role")
        source = raw.get("source")
        evidence = raw.get("evidence_ref")
        site = raw.get("site_position_angstrom")
        if not fragment_id or role not in {"metal", "ligand"} or not isinstance(source, Mapping) or not isinstance(evidence, Mapping):
            return _blocked("FRAGMENT_SPEC_INCOMPLETE", f"fragment_specs[{index}] requires fragment_id, role, source and evidence_ref.")
        path = Path(str(source.get("path") or "")).expanduser().resolve()
        if path.suffix.lower() not in {".mol", ".sdf"}:
            return _blocked("SOURCE_FRAGMENT_FORMAT_UNSUPPORTED", "the pinned STK fragment provider accepts V3000 MOL/SDF only; CIF-to-MOL conversion needs an explicit, source-backed connectivity bridge.")
        if not path.is_file():
            return _blocked("SOURCE_FRAGMENT_MISSING", f"fragment source is not readable: {path}")
        digest = _sha_file(path)
        if digest != _require_sha(source.get("sha256"), f"{fragment_id} source SHA-256"):
            return _blocked("SOURCE_FRAGMENT_SHA_MISMATCH", f"fragment source changed: {path}")
        if evidence.get("sha256", evidence.get("source_sha256")) != digest:
            return _blocked("FRAGMENT_EVIDENCE_SHA_MISMATCH", f"{fragment_id} EvidenceRef does not identify the exact MOL/SDF source bytes.")
        if not isinstance(evidence.get("uri", evidence.get("source_uri")), str):
            return _blocked("FRAGMENT_EVIDENCE_LOCATOR_MISSING", f"{fragment_id} EvidenceRef requires a source URI.")
        if not isinstance(site, list) or len(site) != 3:
            return _blocked("FRAGMENT_SITE_POSITION_MISSING", f"{fragment_id} requires an explicit source-backed/approved 3D site position.")
        block = stk.BuildingBlock.init_from_file(str(path))
        atoms = tuple(block.get_atoms())
        atom_ids = raw.get("atom_ids")
        if atom_ids is None:
            atom_ids = [f"{fragment_id}:src:{digest[:12]}:{atom.get_id():04d}" for atom in atoms]
        if not isinstance(atom_ids, list) or len(atom_ids) != len(atoms) or len(set(atom_ids)) != len(atom_ids):
            return _blocked("FRAGMENT_ATOM_MAP_INVALID", f"{fragment_id} atom_ids must uniquely map every source atom in file order.")
        for atom_id in atom_ids:
            if not isinstance(atom_id, str) or not atom_id.strip() or atom_id in all_atom_ids:
                return _blocked("FRAGMENT_ATOM_MAP_INVALID", f"{fragment_id} has an empty or duplicate source atom ID.")
            all_atom_ids[atom_id] = fragment_id
        record = {
            "fragment_id": fragment_id,
            "role": role,
            "source": {"path": str(path), "sha256": digest},
            "evidence_ref": dict(evidence),
            "atom_ids": list(atom_ids),
            "site_position_angstrom": [float(value) for value in site],
        }
        if role == "metal":
            anchor = raw.get("metal_anchor_atom_id")
            if not isinstance(anchor, str) or anchor not in atom_ids:
                return _blocked("METAL_ANCHOR_UNRESOLVED", f"{fragment_id} requires an explicit metal_anchor_atom_id from source/approved evidence.")
            record["metal_anchor_atom_id"] = anchor
        else:
            donors = raw.get("donor_atom_ids")
            if not isinstance(donors, list) or not donors or any(item not in atom_ids for item in donors):
                return _blocked("DONOR_ATOMS_UNRESOLVED", f"{fragment_id} requires explicit donor_atom_ids from source/approved evidence.")
            if len(donors) not in {1, 2}:
                return _blocked("DONOR_DENTICITY_UNSUPPORTED", f"{fragment_id} must expose one or two explicitly selected donor atoms for the pinned STK provider.")
            record["donor_atom_ids"] = list(donors)
        connectivity = []
        for bond in block.get_bonds():
            i = int(bond.get_atom1().get_id())
            j = int(bond.get_atom2().get_id())
            connectivity.append({
                "atom1_id": atom_ids[i],
                "atom2_id": atom_ids[j],
                "bond_order": float(bond.get_order()),
            })
        record["fragment_internal_connectivity"] = connectivity
        record["source_atom_ids"] = list(atom_ids)
        record["source_artifact_id"] = evidence.get("artifact_id") or evidence.get("evidence_id")
        fragments.append(record)
        all_evidence.append(dict(evidence))
    payload = {
        "schema_version": "1.0.0",
        "fragments": fragments,
        "source_evidence_refs": all_evidence,
        "extraction_scope": "one explicitly supplied MOL/SDF source file per fragment; no connectivity, role, donor or anchor inference",
    }
    return _typed_result(
        "extract_source_fragments", output_dir, payload,
        {
            "source_artifact_object_id": [item.get("source_artifact_id") for item in fragments],
            "source_artifact_sha256": {item["fragment_id"]: item["source"]["sha256"] for item in fragments},
            "source_atom_ids": {item["fragment_id"]: item["source_atom_ids"] for item in fragments},
            "fragment_atom_ids": {item["fragment_id"]: item["atom_ids"] for item in fragments},
            "source_to_fragment_atom_id_map": {item["fragment_id"]: dict(zip(item["source_atom_ids"], item["atom_ids"])) for item in fragments},
            "anchor_atom_ids": {item["fragment_id"]: item.get("metal_anchor_atom_id") for item in fragments if item["role"] == "metal"},
            "donor_atom_ids": {item["fragment_id"]: item.get("donor_atom_ids", []) for item in fragments if item["role"] == "ligand"},
            "fragment_internal_connectivity": {item["fragment_id"]: item["fragment_internal_connectivity"] for item in fragments},
            "fragment_graph_sha256": {item["fragment_id"]: _sha_bytes(json.dumps(item["fragment_internal_connectivity"], sort_keys=True, separators=(",", ":")).encode("utf-8")) for item in fragments},
        },
        provider_id="source_backed_stk_fragment_extractor",
    )


def _assemble(arguments: Mapping[str, Any], output_dir: str | Path) -> dict[str, Any]:
    from pipeline_contracts.model_plugins.structure.fragment_search import assemble_source_backed_fragments

    recipe = arguments.get("recipe")
    fragment_collection = arguments.get("fragments") or arguments.get("fragment_collection")
    if not isinstance(recipe, Mapping) and isinstance(fragment_collection, Mapping) and fragment_collection.get("path"):
        fragment_payload = _record_from_step_input(fragment_collection)
        recipe = fragment_payload.get("assembly_recipe")
    if not isinstance(recipe, Mapping):
        return _blocked("ASSEMBLY_RECIPE_MISSING", "assemble_fragment_topology requires an extracted, explicit source-backed fragment recipe.")
    assembly_dir = Path(output_dir).expanduser().resolve() / "stk-assembly"
    result = assemble_source_backed_fragments(recipe, assembly_dir)
    if result.get("status") != "ASSEMBLED_REVIEW_ONLY":
        return {
            "status": "BLOCKED" if result.get("status") == "NEEDS_DECISION" else "FAILED",
            "error_code": "ASSEMBLY_INPUT_INCOMPLETE" if result.get("status") == "NEEDS_DECISION" else "ASSEMBLY_PROVIDER_FAILED",
            "provider_result": result,
        }
    payload = {
        "schema_version": "1.0.0",
        "structure": result["structure"],
        "structure_source": {"path": result["structure"]["path"], "sha256": result["structure"]["sha256"]},
        "topology_path": result["topology_path"],
        "topology_sha256": result["topology_sha256"],
        "assembly_result_path": str(assembly_dir / "assembly_result.json"),
        "provider_result": result,
        "approval": result.get("approval"),
    }
    topology = _load_json(result["topology_path"], expected_sha256=result["topology_sha256"])
    provenance = {
        "parent_fragment_ids": [item["fragment_id"] for item in topology["fragments"]],
        "source_to_assembled_atom_id_maps": {item["fragment_id"]: item["atom_ids"] for item in topology["fragments"]},
        "preserved_fragment_internal_edges": topology.get("bonds", []),
        "approved_coordination_edges": topology.get("coordination_edges", []),
        "anchor_atom_ids": {item["fragment_id"]: item.get("metal_anchor_atom_id") for item in topology["fragments"] if item.get("role") == "metal"},
        "donor_atom_ids": {item["fragment_id"]: item.get("donor_atom_ids", []) for item in topology["fragments"] if item.get("role") == "ligand"},
        "assembly_transform_ids": {"recipe_sha256": result.get("recipe_sha256"), "random_seed": topology.get("random_seed")},
        "assembled_graph_sha256": result.get("topology_sha256"),
    }
    typed = _typed_result("assemble_fragment_topology", output_dir, payload, provenance, provider_id="stk_source_backed_fragment_assembly")
    typed["provider_result"] = result
    return typed


def _placement(arguments: Mapping[str, Any], output_dir: str | Path) -> dict[str, Any]:
    from pipeline_contracts.model_plugins.structure.fragment_search import generate_rigid_body_placement_seeds

    structure_source = arguments.get("structure_source")
    topology = arguments.get("topology")
    assembled = arguments.get("assembled_seeds")
    if isinstance(assembled, Mapping) and assembled.get("path"):
        assembled_payload = _record_from_step_input(assembled)
        structure_source = assembled_payload.get("structure_source")
        topology_path = assembled_payload.get("topology_path")
        topology_sha = assembled_payload.get("topology_sha256")
        topology = _load_json(topology_path, expected_sha256=topology_sha)
    if not isinstance(structure_source, Mapping) or not isinstance(topology, Mapping):
        return _blocked("PLACEMENT_INPUT_MISSING", "multi-start placement requires a verified assembled structure and topology map.")
    placement_dir = Path(output_dir).expanduser().resolve() / "placement-seeds"
    result = generate_rigid_body_placement_seeds(
        structure_source,
        topology,
        placement_dir,
        placement_count=arguments.get("max_placements", arguments.get("placement_count", 8)),
        random_seed=arguments.get("random_seed"),
        minimum_nonbonded_distance_angstrom=arguments.get("minimum_nonbonded_distance_angstrom"),
    )
    if result.get("status") != "PLACEMENT_SEEDS_READY_FOR_REVIEW":
        return {"status": "FAILED", "error_code": "PLACEMENT_SEEDS_FAILED", "provider_result": result}
    payload = {
        "schema_version": "1.0.0",
        "seed_records": result.get("seed_records", []),
        "accepted_placement_count": result.get("accepted_placement_count"),
        "rejected_overlap_count": result.get("rejected_overlap_count"),
        "provider_result": result,
        "approval": result.get("approval"),
        "source_structure_sha256": structure_source.get("sha256"),
        "topology_sha256": _sha_bytes(json.dumps(topology, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
    }
    typed = _typed_result(
        "generate_multi_start_configurations", output_dir, payload,
        {
            "parent_seed_id": topology.get("recipe_sha256"),
            "placement_id": [item.get("seed_id") for item in result.get("seed_records", [])],
            "recipe_sha256": topology.get("recipe_sha256"),
            "deterministic_random_seed": arguments.get("random_seed"),
            "rigid_body_transform": [item.get("transforms") for item in result.get("seed_records", [])],
            "preserved_constraints_sha256": payload["topology_sha256"],
            "output_structure_sha256": {item.get("seed_id"): item.get("sha256") for item in result.get("seed_records", [])},
        },
        provider_id="stk_fragment_rigid_body_placement_seeds",
    )
    typed["provider_result"] = result
    return typed


def _audit(arguments: Mapping[str, Any], output_dir: str | Path) -> dict[str, Any]:
    assembled = arguments.get("assembled_seeds")
    if isinstance(assembled, Mapping) and assembled.get("path"):
        data = _record_from_step_input(assembled)
        topology = _load_json(data.get("topology_path"), expected_sha256=data.get("topology_sha256"))
    else:
        topology = arguments.get("topology")
    if not isinstance(topology, Mapping):
        return _blocked("INVARIANT_SOURCE_MISSING", "invariant audit requires the exact assembled topology sidecar.")
    atoms = topology.get("atoms")
    bonds = topology.get("bonds")
    if not isinstance(atoms, list) or not isinstance(bonds, list):
        return _blocked("INVARIANT_SOURCE_INVALID", "topology sidecar must contain atom and bond records.")
    atom_ids = [item.get("atom_id") for item in atoms if isinstance(item, Mapping)]
    if len(atom_ids) != len(atoms) or len(atom_ids) != len(set(atom_ids)):
        return _blocked("INVARIANT_ATOM_IDENTITY_INVALID", "topology atom IDs are malformed or duplicated.")
    known = set(atom_ids)
    for bond in bonds:
        if not isinstance(bond, Mapping) or bond.get("atom1_id") not in known or bond.get("atom2_id") not in known:
            return _blocked("INVARIANT_BOND_REFERENCE_INVALID", "topology contains a bond whose atom IDs are not in the source atom map.")
    payload = {
        "schema_version": "1.0.0",
        "source_topology_sha256": _sha_bytes(json.dumps(topology, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
        "atom_ids": atom_ids,
        "atom_count": len(atoms),
        "bond_count": len(bonds),
        "coordination_edges": topology.get("coordination_edges", []),
        "invariants": [
            {"id": "ATOM_ID_UNIQUENESS", "status": "PASS", "count": len(atom_ids)},
            {"id": "BOND_ENDPOINTS_DECLARED", "status": "PASS", "count": len(bonds)},
            {"id": "SOURCE_FRAGMENT_MAP_PRESENT", "status": "PASS" if topology.get("fragments") else "FAIL"},
        ],
    }
    if any(item["status"] != "PASS" for item in payload["invariants"]):
        return _blocked("INVARIANT_AUDIT_FAILED", "one or more declared structure invariants are not satisfied.")
    return _typed_result(
        "audit_declared_invariants", output_dir, payload,
        {
            "input_structure_sha256": payload["source_topology_sha256"],
            "invariant_policy_ref": "pipeline.structure_workflow_invariants/1.0.0",
            "invariant_ids": [item["id"] for item in payload["invariants"]],
            "validator_version": "fragment-first-invariant-audit/1.0.0",
            "per_invariant_results": payload["invariants"],
            "audit_receipt_sha256": _sha_bytes(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
        },
        provider_id="structure_invariant_auditor",
    )


def _validate_file_output(arguments: Mapping[str, Any], operation_id: str) -> dict[str, Any]:
    output = arguments.get("output")
    if not isinstance(output, Mapping):
        return {"status": "FAIL", "operation_id": operation_id, "reason": "validator input output record is missing"}
    path = Path(str(output.get("path") or "")).expanduser().resolve()
    expected = str(output.get("sha256") or "").lower()
    if not path.is_file() or not expected or _sha_file(path) != expected:
        return {"status": "FAIL", "operation_id": operation_id, "reason": "output bytes are missing or fail SHA-256 read-back"}
    return {"status": "PASS", "operation_id": operation_id, "output_sha256": expected, "validator_version": "fragment-first-independent-readback/1.0.0"}


def invoke_fragment_first_operation(
    operation: str,
    arguments: Mapping[str, Any],
    output_dir: str | Path | None = None,
    *,
    calculator_factory: Callable[[Mapping[str, Any]], tuple[Any, Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Invoke one exact operation or validator ID from the #87 catalogue."""
    args = dict(arguments)
    if operation in _FRAGMENT_VALIDATORS:
        return _validate_file_output(args, operation)
    if operation not in _FRAGMENT_OPERATIONS:
        raise ValueError(f"unregistered fragment-first operation: {operation}")
    if operation == "build_explicit_coordination_complex":
        from pipeline_contracts.model_plugins.structure.coordination_complex import build_explicit_coordination_complex
        if output_dir is None:
            raise ValueError("build_explicit_coordination_complex requires an explicit output directory")
        destination = Path(output_dir).expanduser().resolve() / "explicit-coordination.extxyz"
        return build_explicit_coordination_complex(args, output_path=destination)
    if operation in {"run_constrained_global_exploration", "optimize_local_geometry"}:
        if operation == "optimize_local_geometry":
            return _blocked("LOCAL_OPTIMIZER_NOT_SEPARATELY_REGISTERED", "The pinned #86 MinimaHopping provider couples global exploration and local minimization; it is not silently exposed as two independent operations.")
        if calculator_factory is None:
            return _blocked("CALCULATOR_UNAVAILABLE", "No scope-verified calculator Provider is registered for this model family/electronic-state/platform.")
        return _blocked("CALCULATOR_SCOPE_UNVERIFIED", "A calculator factory alone is insufficient: exact element, charge/spin, method, platform and reference-comparison evidence must be verified by the executor before search.")
    if output_dir is None:
        raise ValueError(f"{operation} requires an explicit output directory")
    if operation == "discover_standard_structure_sources":
        return _discover(args, output_dir)
    if operation == "resolve_source_artifacts":
        return _resolve(args, output_dir)
    if operation == "extract_source_fragments":
        return _extract(args, output_dir)
    if operation == "assemble_fragment_topology":
        return _assemble(args, output_dir)
    if operation == "generate_multi_start_configurations":
        return _placement(args, output_dir)
    if operation == "audit_declared_invariants":
        return _audit(args, output_dir)
    raise ValueError(f"no adapter implemented for fragment-first operation: {operation}")


def is_fragment_first_operation(operation: str) -> bool:
    return operation in _FRAGMENT_OPERATIONS or operation in _FRAGMENT_VALIDATORS


__all__ = [
    "OUTPUTS",
    "invoke_fragment_first_operation",
    "is_fragment_first_operation",
]
