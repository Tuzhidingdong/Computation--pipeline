"""Runtime adapters for the pinned fragment-first structure providers.

This module is deliberately a bridge, not a second builder or source registry.
It dispatches to the COD, STK and ASE providers pinned by Issue #200. Inputs
which require an unimplemented scientific or custody decision fail closed.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import json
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


def _extract(arguments: Mapping[str, Any], output_dir: str | Path) -> dict[str, Any]:
    """Validate explicitly selected MOL/SDF source fragments; never guess donors/topology."""
    try:
        import stk
    except ImportError:
        return _blocked("STK_UNAVAILABLE", "source fragment extraction requires the pinned STK dependency.")
    specs = arguments.get("fragment_specs")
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
    if not isinstance(recipe, Mapping):
        return _blocked("ASSEMBLY_RECIPE_MISSING", "assemble_fragment_topology requires the exact explicit source-backed fragment recipe.")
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
