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

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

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
    "validate_candidate_geometry",
    "validate_candidate_topology",
    "cluster_topology_consistent_candidates",
    "package_review_candidates",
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
    "optimize_local_geometry": ("optimized_candidates", "structure_collection", "application/vnd.pipeline.structure-collection+json"),
    "validate_candidate_geometry": ("geometry_reports", "validation_report_collection", "application/vnd.pipeline.validation-report-collection+json"),
    "validate_candidate_topology": ("topology_reports", "validation_report_collection", "application/vnd.pipeline.validation-report-collection+json"),
    "cluster_topology_consistent_candidates": ("candidate_clusters", "candidate_cluster_collection", "application/vnd.pipeline.candidate-cluster-collection+json"),
    "package_review_candidates": ("review_packages", "review_candidate_package_collection", "application/vnd.pipeline.review-candidate-package-collection+json"),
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


def _component_plan_queries(arguments: Mapping[str, Any]) -> tuple[dict[str, Any], list[tuple[dict[str, Any], dict[str, Any]]]] | None:
    raw_plan = arguments.get("component_plan")
    if isinstance(raw_plan, Mapping) and raw_plan.get("path"):
        wrapper = _record_from_step_input(raw_plan)
        raw_plan = wrapper.get("component_plan")
    if not isinstance(raw_plan, Mapping):
        model_recipe = arguments.get("_model_recipe") or {}
        validation = model_recipe.get("validation_contract") or {}
        profile = validation.get("workflow_profile") or {}
        raw_plan = profile.get("component_plan") if isinstance(profile, Mapping) else None
    if not isinstance(raw_plan, Mapping):
        return None
    from .semantic_component_plan import validate_component_plan, canonical_sha256
    validate_component_plan(raw_plan)
    plan = dict(raw_plan)
    if plan.get("status") != "PLANNED_UNAPPROVED":
        raise ValueError(f"ComponentPlan status {plan.get('status')!r} does not permit source discovery; resolve required uncertainty slots first.")
    plan_sha = canonical_sha256({key: value for key, value in plan.items() if key != "plan_sha256"})
    if str(plan.get("plan_sha256") or "").lower() != plan_sha:
        raise ValueError("ComponentPlan plan_sha256 does not match its canonical content.")

    evidence_refs = {
        str(item["evidence_id"]): dict(item)
        for item in plan.get("source_evidence_refs", [])
        if isinstance(item, Mapping) and item.get("evidence_id")
    }
    requests: list[tuple[str, str, list[str]]] = []
    for role in plan.get("component_roles", []):
        if not isinstance(role, Mapping):
            continue
        evidence_ids = [str(value) for value in role.get("evidence_ids", [])]
        term = " ".join(
            str(value).strip()
            for value in (role.get("role"), role.get("description"))
            if isinstance(value, str) and value.strip()
        )
        if term and evidence_ids:
            requests.append((f"component-role-{len(requests)+1:02d}", term[:500], evidence_ids))
    for item in plan.get("candidate_requests", []):
        if not isinstance(item, Mapping) or item.get("operation_id") != "discover_standard_structure_sources":
            continue
        term = str(item.get("intent") or "").strip()
        evidence_ids = [str(value) for value in item.get("evidence_ids", [])]
        if term and evidence_ids:
            requests.append((str(item.get("request_id") or f"candidate-request-{len(requests)+1:03d}"), term[:500], evidence_ids))
    if not requests:
        raise ValueError("ComponentPlan has no evidence-backed component role or source-discovery request; exact target composition alone is not used as a whole-crystal lookup.")

    queries = []
    for index, (request_id, term, evidence_ids) in enumerate(requests[:12], start=1):
        valid_ids = [item for item in evidence_ids if item in evidence_refs]
        if not valid_ids:
            raise ValueError(f"component query {request_id!r} cites no EvidenceRef in the ComponentPlan.")
        evidence_id = valid_ids[0]
        evidence = evidence_refs[evidence_id]
        locator = evidence.get("source_uri") or evidence.get("locator")
        if isinstance(locator, Mapping):
            locator = locator.get("value")
        if not isinstance(locator, str) or not locator.strip():
            raise ValueError(f"ComponentPlan EvidenceRef {evidence_id!r} has no source locator.")
        source_sha = evidence.get("source_sha256")
        _require_sha(source_sha, f"ComponentPlan EvidenceRef {evidence_id} SHA-256")
        queries.append((
            {
                "query_id": f"{plan.get('plan_id')}-{index:02d}",
                "query_kind": "component_role_reusable_source",
                "free_text": term,
                "source_evidence_locator": f"component-plan://{plan.get('plan_id')}#{request_id};source={locator}",
                "source_evidence_sha256": plan_sha,
            },
            {
                "evidence_id": evidence_id,
                "source_sha256": source_sha,
                "locator": {"kind": "other", "value": str(locator)},
                "component_plan_id": plan.get("plan_id"),
                "component_plan_sha256": plan_sha,
                "query_request_id": request_id,
            },
        ))
    return plan, queries


def compile_fragment_first_component_plan(
    planning_input: Mapping[str, Any],
    semantic_context: Mapping[str, Any],
    *,
    approved_decisions: Sequence[Mapping[str, Any]] = (),
    operation_descriptors: Sequence[Mapping[str, Any]] = (),
    transport: Any = None,
    require_topology: bool = True,
) -> dict[str, Any]:
    """Public front-door to the pinned #193 semantic compiler."""
    from .semantic_component_plan import compile_component_plan
    return compile_component_plan(
        planning_input,
        semantic_context,
        approved_decisions=approved_decisions,
        operation_descriptors=operation_descriptors,
        transport=transport,
        require_topology=require_topology,
    )

def compile_fragment_first_component_plan(
    planning_input: Mapping[str, Any],
    semantic_context: Mapping[str, Any],
    *,
    approved_decisions: Sequence[Mapping[str, Any]] = (),
    operation_descriptors: Sequence[Mapping[str, Any]] = (),
    transport: Any = None,
    require_topology: bool = True,
) -> dict[str, Any]:
    """Public front-door to the pinned #193 semantic compiler."""
    from .semantic_component_plan import compile_component_plan
    return compile_component_plan(
        planning_input,
        semantic_context,
        approved_decisions=approved_decisions,
        operation_descriptors=operation_descriptors,
        transport=transport,
        require_topology=require_topology,
    )


def build_fragment_first_recipe_steps(
    component_plan: Mapping[str, Any],
    *,
    operation_descriptors: Sequence[Mapping[str, Any]],
    stage_parameters: Mapping[str, Mapping[str, Any]] | None = None,
    stage_parameter_sources: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    geometry_type: str | None = None,
    platform: str | None = None,
) -> dict[str, Any]:
    """Translate ComponentPlan intent into the #87 typed DAG without inventing stage parameters."""
    from .semantic_component_plan import validate_component_plan, canonical_sha256
    from .model_recipe_dag import build_fragment_first_steps

    validate_component_plan(component_plan)
    if component_plan.get("status") != "PLANNED_UNAPPROVED":
        raise ValueError("only a validated PLANNED_UNAPPROVED ComponentPlan can produce a fragment-first DAG")
    values = {key: dict(value) for key, value in (stage_parameters or {}).items() if isinstance(value, Mapping)}
    for operation_id in ("discover_standard_structure_sources", "extract_source_fragments"):
        values[operation_id] = {
            **dict(values.get(operation_id) or {}),
            "component_plan": dict(component_plan),
        }
    sources = {
        key: [dict(row) for row in rows if isinstance(row, Mapping)]
        for key, rows in (stage_parameter_sources or {}).items()
    }
    plan_sha = canonical_sha256(component_plan)
    evidence_ids = [
        str(item["evidence_id"])
        for item in component_plan.get("source_evidence_refs", [])
        if isinstance(item, Mapping) and item.get("evidence_id")
    ]
    # The current ModelRecipe schema owns MANIFEST_EVIDENCE references via
    # evidence_ids; the lower-level ComponentPlan keeps its own EvidenceRef IDs.
    row = {
        "parameter_path": "component_plan",
        "source_kind": "MANIFEST_EVIDENCE",
        "evidence_ids": evidence_ids,
        "value_sha256": plan_sha,
    }
    for operation_id in ("discover_standard_structure_sources", "extract_source_fragments"):
        if evidence_ids:
            sources.setdefault(operation_id, []).append(dict(row))
    return build_fragment_first_steps(
        operation_descriptors=operation_descriptors,
        source_artifact_refs=[],
        source_evidence_refs=list(component_plan.get("source_evidence_refs") or []),
        parameter_values=values,
        parameter_sources=sources,
        decision_blocked=False,
        evidence_blocked=not bool(component_plan.get("source_evidence_refs")),
        include_discovery=True,
        requested_elements=list((component_plan.get("composition") or {}).keys()),
        geometry_type=geometry_type,
        platform=platform,
    )

def _discover(arguments: Mapping[str, Any], output_dir: str | Path) -> dict[str, Any]:
    from .structure_sources.cod import CODClient
    from .structure_sources.cod_discovery import CODDiscoveryClient, CODQuerySpec

    raw_query = arguments.get("query_spec")
    evidence = arguments.get("source_search_evidence")
    plan = None
    if isinstance(raw_query, Mapping):
        if not isinstance(evidence, Mapping):
            return _blocked("SOURCE_SEARCH_EVIDENCE_MISSING", "source_search_evidence must identify the EvidenceRef authorizing this query.")
        query_pairs = [(dict(raw_query), dict(evidence))]
    else:
        try:
            derived = _component_plan_queries(arguments)
        except (TypeError, ValueError) as exc:
            return _blocked("COMPONENT_PLAN_SOURCE_QUERY_BLOCKED", str(exc))
        if derived is None:
            return _blocked("SOURCE_QUERY_NOT_DECLARED", "Pass a validated ComponentPlan or an explicit source-backed query_spec; exact whole-target formula searches are not inferred.")
        plan, query_pairs = derived

    max_results = arguments.get("max_records", 20)
    if isinstance(max_results, bool) or not isinstance(max_results, int) or not 1 <= max_results <= 100:
        return _blocked("SOURCE_QUERY_LIMIT_INVALID", "max_records must be an integer from 1 to 100.")
    max_fetch = arguments.get("max_cif_retrievals", min(max_results, 10))
    if isinstance(max_fetch, bool) or not isinstance(max_fetch, int) or not 1 <= max_fetch <= max_results:
        return _blocked("SOURCE_FETCH_LIMIT_INVALID", "max_cif_retrievals must be between 1 and max_records.")

    model_recipe = arguments.get("_model_recipe") or {}
    approved_records = arguments.get("approved_decision_records")
    if not isinstance(approved_records, list):
        approved_records = model_recipe.get("decision_records") or []
    client_factory = arguments.get("_cod_client_factory")
    try:
        client = client_factory() if callable(client_factory) else CODClient()
    except Exception as exc:
        return _blocked("COD_CLIENT_INITIALIZATION_FAILED", f"{type(exc).__name__}: {exc}")

    query_results = []
    unique_hits: dict[str, dict[str, Any]] = {}
    try:
        discovery = CODDiscoveryClient(client)
        for raw_query, query_evidence in query_pairs[:12]:
            if not isinstance(query_evidence, Mapping):
                return _blocked("SOURCE_SEARCH_EVIDENCE_INVALID", "each role query requires a source EvidenceRef.")
            evidence_id = str(query_evidence.get("evidence_id") or "").strip()
            evidence_sha = _require_sha(query_evidence.get("source_sha256", query_evidence.get("sha256")), "source search EvidenceRef SHA-256")
            locator = query_evidence.get("locator") or query_evidence.get("uri")
            if isinstance(locator, Mapping):
                locator = locator.get("value")
            if not evidence_id or not isinstance(locator, str) or not locator.strip():
                return _blocked("SOURCE_SEARCH_EVIDENCE_INVALID", "query evidence requires an EvidenceRef ID and locator.")
            allowed = {
                "query_id", "query_kind", "formula", "required_elements", "excluded_elements",
                "min_distinct_elements", "max_distinct_elements", "free_text", "smarts",
            }
            query_values = {key: value for key, value in raw_query.items() if key in allowed}
            query_values["source_evidence_locator"] = str(locator)
            query_values["source_evidence_sha256"] = evidence_sha
            query = CODQuerySpec(**query_values)
            result = discovery.search(query, max_results=max_results)
            query_results.append({
                "query": query.as_dict(),
                "query_url": result.query_url,
                "total_records": result.total_records,
                "returned_count": result.returned_count,
                "truncated": result.truncated,
                "http_status": result.http_status,
                "requested_at_utc": result.requested_at_utc,
                "completed_at_utc": result.completed_at_utc,
                "response_bytes": result.response_bytes,
                "response_url": result.response_url,
                "evidence_id": evidence_id,
            })
            for row in result.records:
                cod_id = str(row.get("file", row.get("cod_id", row.get("id", "")))).strip()
                if not cod_id.isdigit():
                    continue
                hit = unique_hits.setdefault(cod_id, {
                    "cod_id": cod_id,
                    "metadata": dict(row),
                    "query_contexts": [],
                    "evidence_ids": [],
                })
                hit["query_contexts"].append({
                    "query_id": query.query_id,
                    "query_kind": query.query_kind,
                    "free_text": query.free_text,
                    "formula": query.formula,
                    "evidence_id": evidence_id,
                })
                if evidence_id not in hit["evidence_ids"]:
                    hit["evidence_ids"].append(evidence_id)

        if not unique_hits:
            return _blocked("COD_NO_REUSABLE_SOURCE_MATCHES", "COD returned no reusable records for the evidence-backed component-role queries.")
        entries = []
        root = Path(output_dir).expanduser().resolve() / "cod_sources"
        for cod_id, hit in list(unique_hits.items())[:max_fetch]:
            metadata = dict(hit["metadata"])
            metadata["_cod_query_contexts"] = hit["query_contexts"]
            entry = client.fetch_entry(cod_id, metadata_row=metadata, output_dir=root / cod_id)
            record = entry.as_record()
            record["source"]["query_contexts"] = hit["query_contexts"]
            record["source"]["component_role_evidence_ids"] = hit["evidence_ids"]
            entries.append(record)
    except Exception as exc:
        return _blocked("COD_DISCOVERY_FAILED", f"{type(exc).__name__}: {exc}")

    if not entries:
        return _blocked("COD_CIF_RETRIEVAL_EMPTY", "COD returned candidate metadata but no CIF bytes were fetched and verified.")
    artifact_hashes = {
        item["raw_cif_artifact"]["artifact_id"]: item["raw_cif_artifact"]["sha256"]
        for item in entries
    }
    candidate_resolution = None
    if isinstance(plan, Mapping):
        try:
            from .candidate_resolver import (
                RESOLVER_OPERATION,
                canonical_sha256 as resolver_sha256,
                resolve_candidate_ids,
            )
            candidate_contents = []
            for entry in entries:
                content = {
                    "source_database": "Crystallography Open Database",
                    "cod_id": str(entry["source"]["cod_id"]),
                    "formula": entry.get("parsed_structure", {}).get("formula"),
                    "source_uri": entry["raw_cif_artifact"].get("uri"),
                    "source_sha256": entry["raw_cif_artifact"]["sha256"],
                    "query_contexts": entry["source"].get("query_contexts", []),
                }
                candidate_contents.append({
                    "candidate_id": f"COD-{entry['source']['cod_id']}",
                    "content": content,
                    "content_sha256": resolver_sha256(content),
                })
            plan_sha = resolver_sha256({key: value for key, value in plan.items() if key != "plan_sha256"})
            candidate_set_id = "cod-component-sources-" + plan_sha[:16]
            candidate_set_sha = resolver_sha256(candidate_contents)
            source_evidence_ids = sorted({
                evidence_id
                for item in candidate_contents
                for context in item["content"]["query_contexts"]
                for evidence_id in [context.get("evidence_id")]
                if evidence_id
            })
            unresolved_slots = []
            if len(candidate_contents) > 1:
                unresolved_slots.append({
                    "slot_id": "source_structure_selection",
                    "question": "Which source structure should be used as the reusable component parent for this ComponentPlan?",
                    "candidate_ids": [item["candidate_id"] for item in candidate_contents],
                    "evidence_ids": source_evidence_ids,
                })
            decision_refs = set(str(value) for value in plan.get("decision_record_refs", []))
            approved_for_plan = [
                item for item in approved_records
                if isinstance(item, Mapping)
                and item.get("decision_id") in decision_refs
                and item.get("status") == "APPROVED_BY_USER"
            ]
            deterministic_selection = None
            for decision in approved_for_plan:
                selected_value = decision.get("selected_value")
                if (
                    decision.get("subject") == "source_structure_selection"
                    and isinstance(selected_value, str)
                    and selected_value in {item["candidate_id"] for item in candidate_contents}
                    and decision.get("applicable_scope") == f"CandidateSet {candidate_set_id}"
                ):
                    deterministic_selection = {
                        "decision_id": decision["decision_id"],
                        "decision_subject": decision["subject"],
                        "candidate_id": selected_value,
                        "applicable_scope": decision["applicable_scope"],
                    }
                    break
            candidate_resolution = resolve_candidate_ids(
                component_plan_id=str(plan["plan_id"]),
                component_plan_sha256=plan_sha,
                candidate_set_id=candidate_set_id,
                candidate_set_sha256=candidate_set_sha,
                candidate_records=candidate_contents,
                evidence_refs=list(plan.get("source_evidence_refs") or []),
                approved_decision_records=approved_for_plan,
                unresolved_scientific_slots=unresolved_slots,
                resolver_policy={
                    "policy_id": "pipeline.fragment_first.cod_source_selection",
                    "policy_version": "1.0.0",
                    "allowed_operations": [RESOLVER_OPERATION],
                    "model_ranking_enabled": False,
                    "max_candidates": min(32, max(1, len(candidate_contents))),
                    "max_unresolved_slots": 8,
                    "timeout_seconds": 5,
                    **({"deterministic_selection": deterministic_selection} if deterministic_selection else {}),
                },
            )
        except Exception as exc:
            return _blocked("CANDIDATE_RESOLVER_CONTRACT_FAILED", f"{type(exc).__name__}: {exc}")

    payload = {
        "schema_version": "1.0.0",
        "source_database": "Crystallography Open Database",
        "queries": query_results,
        "total_candidate_count": len(unique_hits),
        "retrieved_cif_count": len(entries),
        "truncated": any(item["truncated"] for item in query_results),
        "entries": entries,
        "candidate_resolution": candidate_resolution,
        "limitations": [
            "COD CIF bytes and ASE-derived extxyz are external/local sources, not Data_analysis registered Artifacts.",
            "COD candidates are reusable-source parents, not proof of structural equivalence or scientific approval.",
            "No whole-target formula query is generated from ComponentPlan composition; searches are scoped to evidence-backed component roles.",
            "CIF-to-fragment conversion is allowed only through the separately audited format/atom-map gate.",
        ],
    }
    query_digest = _sha_bytes(json.dumps(
        [item["query"] for item in query_results],
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8"))
    return _typed_result(
        "discover_standard_structure_sources", output_dir, payload,
        {
            "source_evidence_ref_ids": sorted({
                item["evidence_id"] for item in query_results
            }),
            "query_filter_value_sha256": query_digest,
            "source_database_record_id": [item["source"]["cod_id"] for item in entries],
            "source_artifact_sha256": artifact_hashes,
        },
        provider_id="cod_source_discovery",
    )

def _resolve(arguments: Mapping[str, Any], output_dir: str | Path) -> dict[str, Any]:
    from .structure_sources.cod import _parse_cif
    from ase.io import read as ase_read

    raw = arguments.get("source_artifact_refs")
    source_payload = None
    if isinstance(raw, Mapping) and raw.get("path"):
        source_payload = _record_from_step_input(raw)
        raw = source_payload.get("entries")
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
        external_evidence = {
            "evidence_id": str((entry.get("evidence_ref_candidate") or {}).get("evidence_id") or f"COD-CIF-{entry.get('source', {}).get('cod_id')}"),
            "source_type": "database",
            "source_uri": str(artifact.get("uri") or ""),
            "source_sha256": str(artifact.get("sha256") or ""),
            "locator": {"kind": "uri", "value": str(artifact.get("uri") or "")},
            "scope": "exact COD CIF bytes fetched by the fragment-first source resolver",
            "notes": "External source EvidenceRef candidate; Data_analysis Artifact registration remains NOT_PERFORMED.",
        }
        resolved.append({
            "cod_id": entry.get("source", {}).get("cod_id"),
            "source_evidence_ref": external_evidence,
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
    payload = {
        "schema_version": "1.0.0",
        "resolved_sources": resolved,
        "candidate_resolution": source_payload.get("candidate_resolution") if isinstance(source_payload, Mapping) else None,
        "source_queries": source_payload.get("queries") if isinstance(source_payload, Mapping) else None,
        "resolved_source_evidence_refs": [item["source_evidence_ref"] for item in resolved],
    }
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

    intent_evidence_refs = plan.get("source_evidence_refs")
    external_source_refs = arguments.get("resolved_source_evidence_refs") or []
    if not isinstance(intent_evidence_refs, list) or not intent_evidence_refs or not isinstance(external_source_refs, list):
        return _blocked("CIF_SOURCE_EVIDENCE_MISSING", "ComponentPlan intent EvidenceRefs and resolved COD source EvidenceRefs are both required.")
    all_evidence_refs = [*intent_evidence_refs, *external_source_refs]
    evidence_by_id = {}
    cif_evidence_by_id = {}
    for ref in all_evidence_refs:
        if not isinstance(ref, Mapping):
            return _blocked("CIF_SOURCE_EVIDENCE_INVALID", "ComponentPlan/COD source EvidenceRefs must be objects.")
        ref_id = str(ref.get("evidence_id") or "").strip()
        ref_sha = str(ref.get("source_sha256", ref.get("sha256", ""))).lower()
        if ref_id:
            evidence_by_id[ref_id] = dict(ref)
            if ref_sha == cif_sha:
                cif_evidence_by_id[ref_id] = dict(ref)
    if not cif_evidence_by_id:
        return _blocked("CIF_SOURCE_EVIDENCE_MISMATCH", "no resolved COD external EvidenceRef identifies the exact downloaded CIF SHA-256.")
    approved_decisions = arguments.get("approved_decision_records") or []
    if not isinstance(approved_decisions, list):
        return _blocked("CIF_DECISION_RECORDS_INVALID", "approved_decision_records must be a list.")
    approved_by_id = {}
    for record in approved_decisions:
        if not isinstance(record, Mapping):
            continue
        decision_id = str(record.get("decision_id") or "")
        cited_ids = {
            str(item.get("evidence_id"))
            for item in record.get("source_evidence_refs", [])
            if isinstance(item, Mapping) and item.get("evidence_id")
        }
        if (
            decision_id
            and record.get("status") == "APPROVED_BY_USER"
            and record.get("approval_ref")
            and isinstance(record.get("selected_value"), Mapping)
            and cited_ids
            and cited_ids.issubset(set(evidence_by_id))
        ):
            approved_by_id[decision_id] = dict(record)

    def decision_matches(
        decision_id: Any,
        expected: Mapping[str, Any],
        *,
        collection_key: str | None = None,
    ) -> bool:
        record = approved_by_id.get(str(decision_id or ""))
        selected_value = record.get("selected_value") if record else None
        if not isinstance(selected_value, Mapping):
            return False
        if collection_key is None:
            return all(selected_value.get(key) == value for key, value in expected.items())
        rows = selected_value.get(collection_key)
        return isinstance(rows, list) and any(
            isinstance(item, Mapping)
            and all(item.get(key) == value for key, value in expected.items())
            for item in rows
        )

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
        if not isinstance(decision_ids, list) or not any(
            decision_matches(value, decision_values, collection_key="fragments")
            for value in decision_ids
        ):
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
        source_evidence_id = next(iter(cif_evidence_by_id))
        source_evidence = cif_evidence_by_id[source_evidence_id]
        uri = source_evidence.get("source_uri") or source_evidence.get("uri") or (source_evidence.get("locator") or {}).get("value")
        if isinstance(uri, Mapping):
            uri = json.dumps(uri, ensure_ascii=False, sort_keys=True)
        if not isinstance(uri, str) or not uri.strip():
            return _blocked("CIF_EVIDENCE_LOCATOR_MISSING", f"{fragment_id} source CIF EvidenceRef has no URI/locator.")
        source_artifact_id = source_evidence.get("source_artifact_id") or source_evidence.get("artifact_id") or f"COD-CIF:{arguments.get('cod_id') or 'source'}"
        evidence_ref = {
            "evidence_id": source_evidence_id,
            "uri": uri,
            "source_sha256": cif_sha,
            "derived_artifact_sha256": derived_sha,
            "derived_from_source_artifact_id": str(source_artifact_id),
            "source_evidence_ids_for_role": list(evidence_ids),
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
        if not decision_matches(decision_id, edge_decision, collection_key="coordination_edges"):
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
            *[dict(evidence_by_id[item]) for item in sorted(evidence_ids_used) if item in evidence_by_id],
            *[dict(item) for item in cif_evidence_by_id.values()],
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
        "resolved_source_evidence_refs": [dict(value) for value in cif_evidence_by_id.values()],
        "conversion_policy": "strict P1, ordered occupancy, original atom-site labels, explicit geom_bond order, exact source/decision evidence; no bond, donor, anchor or topology inference",
    }
    return _typed_result(
        "extract_source_fragments", output_dir, payload,
        {
            "source_artifact_object_id": [item["evidence_ref"]["derived_from_source_artifact_id"] for item in fragment_records],
            "source_artifact_sha256": {item["fragment_id"]: cif_sha for item in fragment_records},
            "source_atom_ids": [f"{item['fragment_id']}/{label}" for item in fragment_records for label in item["source_atom_labels"]],
            "fragment_atom_ids": [atom_id for item in fragment_records for atom_id in item["atom_ids"]],
            "source_to_fragment_atom_id_map": {f"{item['fragment_id']}/{label}": atom_id for item in fragment_records for label, atom_id in zip(item["source_atom_labels"], item["atom_ids"])},
            "anchor_atom_ids": [item["metal_anchor_atom_id"] for item in fragment_records if item["role"] == "metal"],
            "donor_atom_ids": [atom_id for item in fragment_records if item["role"] == "ligand" for atom_id in item.get("donor_atom_ids", [])],
            "fragment_internal_connectivity": {item["fragment_id"]: item["fragment_internal_connectivity"] for item in fragment_records},
            "fragment_graph_sha256": {item["fragment_id"]: _sha_bytes(json.dumps(item["fragment_internal_connectivity"], sort_keys=True, separators=(",", ":")).encode("utf-8")) for item in fragment_records},
        },
        provider_id="source_backed_fragment_extractor",
    )


def _extract(arguments: Mapping[str, Any], output_dir: str | Path) -> dict[str, Any]:
    """Extract only explicit source-backed fragments from a supported source format."""
    args = dict(arguments)
    model_recipe = args.get("_model_recipe") or {}
    validation = model_recipe.get("validation_contract") or {}
    workflow_profile = validation.get("workflow_profile") or {}
    if not isinstance(args.get("component_plan"), Mapping):
        args["component_plan"] = workflow_profile.get("component_plan") if isinstance(workflow_profile, Mapping) else None
    if not isinstance(args.get("approved_decision_records"), list):
        args["approved_decision_records"] = model_recipe.get("decision_records") or []
    specs = args.get("fragment_specs")
    resolved_input = args.get("resolved_sources")
    if isinstance(resolved_input, Mapping) and resolved_input.get("path"):
        resolved_payload = _record_from_step_input(resolved_input)
        resolved_records = resolved_payload.get("resolved_sources") or []
        if not isinstance(resolved_records, list) or not resolved_records:
            return _blocked("RESOLVED_SOURCE_COLLECTION_EMPTY", "resolved_sources contains no source records.")
        resolution = resolved_payload.get("candidate_resolution") or {}
        selected_ids = resolution.get("selected_candidate_ids") or []
        if resolution.get("requires_decision") and not selected_ids:
            return {
                **_blocked("SOURCE_CANDIDATE_SELECTION_REQUIRED", "Multiple source structures remain; the #195 resolver has proposed a DecisionRecord and no source is selected until that record is approved."),
                "decision_proposals": resolution.get("proposed_decision_records") or [],
                "candidate_resolution": resolution,
            }
        if len(selected_ids) > 1:
            return _blocked("SOURCE_CANDIDATE_SELECTION_AMBIGUOUS", "The source resolver selected more than one COD candidate for a single fragment-extraction invocation.")
        if selected_ids:
            selected_cod_id = str(selected_ids[0]).removeprefix("COD-")
            chosen = [item for item in resolved_records if str(item.get("cod_id")) == selected_cod_id]
        elif len(resolved_records) == 1:
            chosen = list(resolved_records)
        else:
            return {
                **_blocked("SOURCE_CANDIDATE_SELECTION_REQUIRED", "Several COD source records are available and none has an approved selection."),
                "candidate_resolution": resolution,
                "decision_proposals": resolution.get("proposed_decision_records") or [],
            }
        if len(chosen) != 1:
            return _blocked("SOURCE_CANDIDATE_SELECTION_STALE", "Approved source candidate ID does not resolve to exactly one verified COD CIF record.")
        chosen_source = chosen[0]
        args["cod_id"] = chosen_source.get("cod_id")
        args["resolved_source_evidence_refs"] = [chosen_source["source_evidence_ref"]]
        normalized_specs = []
        for raw_spec in specs if isinstance(specs, list) else []:
            if not isinstance(raw_spec, Mapping):
                return _blocked("FRAGMENT_SPEC_INVALID", "every fragment spec must be an object.")
            spec = dict(raw_spec)
            if spec.get("cod_id") and str(spec["cod_id"]) != str(chosen_source.get("cod_id")):
                return _blocked("FRAGMENT_SPEC_SOURCE_CONFLICT", "fragment spec cod_id conflicts with the approved COD source selection.")
            if not isinstance(spec.get("source"), Mapping):
                spec["source"] = {"path": chosen_source["source_path"], "sha256": chosen_source["source_artifact_sha256"]}
            normalized_specs.append(spec)
        args["fragment_specs"] = normalized_specs
    else:
        resolved_payload = {}
    specs = args.get("fragment_specs")
    if not specs and isinstance(args.get("component_plan"), Mapping):
        plan = args["component_plan"]
        approved_records = args.get("approved_decision_records") or []
        plan_decision_refs = set(str(value) for value in (plan.get("decision_record_refs") or []))
        cod_evidence = (args.get("resolved_source_evidence_refs") or [{}])[0]
        approved_map = next((
            item for item in approved_records
            if isinstance(item, Mapping)
            and str(item.get("decision_id") or "") in plan_decision_refs
            and item.get("subject") == "fragment_role_atom_mapping"
            and item.get("status") == "APPROVED_BY_USER"
            and item.get("approval_ref")
            and isinstance(item.get("selected_value"), Mapping)
        ), None)
        if isinstance(approved_map, Mapping):
            selected = dict(approved_map["selected_value"])
            selected_fragments = selected.get("fragments")
            selected_edges = selected.get("coordination_edges")
            same_source = (
                str(selected.get("cod_id") or "") == str(args.get("cod_id") or "")
                and str(selected.get("source_sha256") or "").lower() == str(cod_evidence.get("source_sha256") or "").lower()
            )
            if not same_source:
                return _blocked("FRAGMENT_MAP_SOURCE_SCOPE_MISMATCH", "Approved fragment mapping does not bind the currently selected COD ID and exact source CIF SHA-256.")
            if not isinstance(selected_fragments, list) or not selected_fragments or not isinstance(selected_edges, list) or not selected_edges:
                return _blocked("FRAGMENT_MAP_DECISION_INCOMPLETE", "Approved fragment mapping must contain explicit fragments and coordination_edges.")
            normalized = []
            for index, raw_fragment in enumerate(selected_fragments):
                if not isinstance(raw_fragment, Mapping):
                    return _blocked("FRAGMENT_MAP_DECISION_INVALID", f"approved fragments[{index}] must be an object.")
                fragment = dict(raw_fragment)
                for required in ("fragment_id", "role", "source_atom_labels", "evidence_ids"):
                    if required not in fragment:
                        return _blocked("FRAGMENT_MAP_DECISION_INCOMPLETE", f"approved fragments[{index}] lacks {required}.")
                fragment["source"] = {
                    "path": next(
                        (item.get("source_path") for item in resolved_payload.get("resolved_sources", [])
                         if str(item.get("cod_id")) == str(args.get("cod_id"))),
                        None,
                    ),
                    "sha256": str(cod_evidence.get("source_sha256") or ""),
                }
                fragment["decision_record_ids"] = [str(approved_map["decision_id"])]
                normalized.append(fragment)
            for edge_index, edge in enumerate(selected_edges):
                if not isinstance(edge, Mapping):
                    return _blocked("FRAGMENT_MAP_DECISION_INVALID", f"approved coordination_edges[{edge_index}] must be an object.")
            args["fragment_specs"] = normalized
            args["coordination_edges"] = [
                {**dict(edge), "decision_record_id": str(approved_map["decision_id"])}
                for edge in selected_edges
            ]
            args["excluded_source_atom_labels"] = list(selected.get("excluded_source_atom_labels") or [])
            if "random_seed" in selected:
                args["random_seed"] = selected["random_seed"]
            if "internal_bond_distance_tolerance_angstrom" in selected:
                args["internal_bond_distance_tolerance_angstrom"] = selected["internal_bond_distance_tolerance_angstrom"]
            specs = args["fragment_specs"]
    if isinstance(specs, list) and specs and isinstance(specs[0], Mapping):
        source = specs[0].get("source")
        if isinstance(source, Mapping) and str(source.get("path") or "").lower().endswith(".cif"):
            return _extract_explicit_cif_fragments(args, output_dir)
    try:
        import stk
    except ImportError:
        return _blocked("STK_UNAVAILABLE", "source fragment extraction requires the pinned STK dependency.")
    if not isinstance(specs, list) or not specs:
        source_refs = args.get("resolved_source_evidence_refs") or []
        source_evidence = source_refs[0] if source_refs and isinstance(source_refs[0], Mapping) else {}
        source_path = None
        if isinstance(resolved_payload, Mapping):
            selected_records = [
                item for item in resolved_payload.get("resolved_sources", [])
                if str(item.get("cod_id")) == str(args.get("cod_id"))
            ]
            source_path = selected_records[0].get("source_path") if len(selected_records) == 1 else None
        atom_options = []
        if source_path and Path(source_path).is_file():
            try:
                from .structure_sources.cod import _parse_cif
                atoms, parsed, _ = _parse_cif(Path(source_path).read_bytes())
                for row in parsed.get("occupancy_sites", []):
                    label = row.get("label")
                    atom_options.append({
                        "source_atom_label": label,
                        "element": row.get("element"),
                        "fract_x": row.get("fract_x"),
                        "fract_y": row.get("fract_y"),
                        "fract_z": row.get("fract_z"),
                    })
            except Exception:
                atom_options = []
        proposal = {
            "decision_id": "fragment-map-" + _sha_bytes(json.dumps({
                "cod_id": args.get("cod_id"), "source_sha256": source_evidence.get("source_sha256"),
                "component_plan_id": (args.get("component_plan") or {}).get("plan_id"),
            }, sort_keys=True, separators=(",", ":")).encode("utf-8"))[:16],
            "subject": "fragment_role_atom_mapping",
            "status": "AWAITING_USER_APPROVAL",
            "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
            "source_evidence_refs": [dict(source_evidence)] if source_evidence else [],
            "source_atom_options": atom_options,
            "component_roles": (args.get("component_plan") or {}).get("component_roles", []),
            "topology_intent": (args.get("component_plan") or {}).get("topology_intent"),
            "required_decisions": [
                "map source atom-site labels to each reusable fragment",
                "identify metal anchor and ligand donor atom labels",
                "declare terminal/bridging coordination edges and distance intervals",
                "confirm charge, protonation and oxidation-state status where needed",
            ],
            "scientific_approval": False,
        }
        return {
            **_blocked("FRAGMENT_ROLE_DECISIONS_REQUIRED", "The source graph is available, but no complete role/anchor/donor/topology mapping has been approved. Atom-site options are returned for a focused DecisionRecord; the program will not invent a graph."),
            "decision_proposals": [proposal],
            "source_atom_options": atom_options,
        }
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
            "source_atom_ids": [f"{item['fragment_id']}/{atom_id}" for item in fragments for atom_id in item["source_atom_ids"]],
            "fragment_atom_ids": [atom_id for item in fragments for atom_id in item["atom_ids"]],
            "source_to_fragment_atom_id_map": {f"{item['fragment_id']}/{source_id}": fragment_id for item in fragments for source_id, fragment_id in zip(item["source_atom_ids"], item["atom_ids"])},
            "anchor_atom_ids": [item["metal_anchor_atom_id"] for item in fragments if item["role"] == "metal"],
            "donor_atom_ids": [atom_id for item in fragments if item["role"] == "ligand" for atom_id in item.get("donor_atom_ids", [])],
            "fragment_internal_connectivity": {item["fragment_id"]: item["fragment_internal_connectivity"] for item in fragments},
            "fragment_graph_sha256": {item["fragment_id"]: _sha_bytes(json.dumps(item["fragment_internal_connectivity"], sort_keys=True, separators=(",", ":")).encode("utf-8")) for item in fragments},
        },
        provider_id="source_backed_fragment_extractor",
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
        "topology": dict(topology),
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
        "topology": dict(topology),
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




def _search(arguments: Mapping[str, Any], output_dir: str | Path, calculator_factory) -> dict[str, Any]:
    from pipeline_contracts.model_plugins.structure.fragment_search import run_constrained_minima_hopping

    placements_ref = arguments.get("placements")
    invariant_ref = arguments.get("invariant_contract")
    if not isinstance(placements_ref, Mapping) or not isinstance(invariant_ref, Mapping):
        return _blocked("SEARCH_INPUT_BINDING_MISSING", "run_constrained_global_exploration requires typed placements and invariant_contract STEP_OUTPUTs.")
    placements_payload = _record_from_step_input(placements_ref)
    invariant_payload = _record_from_step_input(invariant_ref)
    topology = invariant_payload.get("topology")
    if not isinstance(topology, Mapping):
        return _blocked("SEARCH_TOPOLOGY_MISSING", "invariant_contract did not preserve the exact assembled topology sidecar.")
    provider_manifest = placements_payload.get("provider_result")
    if not isinstance(provider_manifest, Mapping):
        return _blocked("SEARCH_PLACEMENT_MANIFEST_MISSING", "placement ensemble has no pinned provider manifest.")
    seed_records = provider_manifest.get("seed_records")
    if not isinstance(seed_records, list) or not seed_records:
        return _blocked("SEARCH_PLACEMENT_SEEDS_EMPTY", "No source-backed placement seeds are available for search.")
    calculator_assessment = arguments.get("calculator_assessment")
    if not isinstance(calculator_assessment, Mapping) or not calculator_assessment.get("calculator_id"):
        return _blocked("CALCULATOR_UNAVAILABLE", "No exact registered calculator assessment was supplied.")
    if calculator_assessment.get("status") != "VERIFIED" or calculator_assessment.get("domain_status") != "VERIFIED":
        return _blocked("CALCULATOR_OUT_OF_DOMAIN", "The calculator element/model/electronic-state domain is not VERIFIED.")
    if calculator_factory is None:
        return _blocked("CALCULATOR_UNAVAILABLE", "The ModelPluginRegistry has no injected physical calculator provider; geometric scores and generic EMT are not production substitutes.")
    if calculator_assessment.get("force_support") is not True:
        return _blocked("CALCULATOR_OUT_OF_DOMAIN", "The selected calculator does not declare verified force support.")
    model_recipe = arguments.get("_model_recipe") or {}
    families = calculator_assessment.get("supported_model_families")
    if not isinstance(families, list) or model_recipe.get("model_type") not in families:
        return _blocked("CALCULATOR_OUT_OF_DOMAIN", "Calculator model-family coverage is not verified for this ModelRecipe.")
    electronic_state = arguments.get("electronic_state") or model_recipe.get("electronic_state") or {}
    charge, multiplicity = electronic_state.get("charge"), electronic_state.get("multiplicity")
    if isinstance(charge, bool) or not isinstance(charge, int) or isinstance(multiplicity, bool) or not isinstance(multiplicity, int):
        return _blocked("CALCULATOR_OUT_OF_DOMAIN", "An explicit integer charge and multiplicity are required before calculator execution.")
    if charge not in (calculator_assessment.get("supported_charges") or []) or multiplicity not in (calculator_assessment.get("supported_multiplicities") or []):
        return _blocked("CALCULATOR_OUT_OF_DOMAIN", "Calculator charge/spin handling is not verified for this recipe.")
    for evidence_key in ("scope_evidence_sha256", "reference_comparison_sha256"):
        if not _SHA256_RE.fullmatch(str(calculator_assessment.get(evidence_key) or "")):
            return _blocked("CALCULATOR_OUT_OF_DOMAIN", f"Calculator {evidence_key} is missing or invalid.")
    if calculator_assessment.get("reference_comparison_status") != "PASSED" or not isinstance(calculator_assessment.get("method_fingerprint"), Mapping):
        return _blocked("CALCULATOR_OUT_OF_DOMAIN", "Representative reference comparison and exact method fingerprint are not verified.")
    capability_ref = arguments.get("calculator_capability_ref")
    if not isinstance(capability_ref, Mapping) or not capability_ref.get("capability_id") or not capability_ref.get("provider_id"):
        return _blocked("CALCULATOR_CAPABILITY_REF_MISSING", "The calculator assessment must bind an exact registered capability/provider identity.")
    config = arguments.get("search_config")
    if not isinstance(config, Mapping):
        config = {key: value for key, value in arguments.items() if key in {
            "total_steps", "random_seed", "T0_kelvin", "Ediff0_ev", "mdmin",
            "fmax_ev_per_angstrom", "minima_threshold_angstrom",
            "hookean_force_constant_ev_per_angstrom2",
            "minimum_nonbonded_distance_angstrom", "cluster_rmsd_threshold_angstrom",
            "fixed_atom_ids", "plane_upper_bounds",
        }}
    required = (
        "total_steps", "random_seed", "T0_kelvin", "Ediff0_ev", "mdmin",
        "fmax_ev_per_angstrom", "minima_threshold_angstrom",
        "hookean_force_constant_ev_per_angstrom2",
        "minimum_nonbonded_distance_angstrom", "cluster_rmsd_threshold_angstrom",
    )
    missing = [name for name in required if name not in config]
    if missing:
        return _blocked("SEARCH_LIMITS_MISSING", f"Explicit bounded search parameters are missing: {missing}.")
    max_candidates = arguments.get("max_candidates")
    if isinstance(max_candidates, bool) or not isinstance(max_candidates, int) or max_candidates < 1:
        return _blocked("SEARCH_CANDIDATE_LIMIT_MISSING", "max_candidates must be an explicit positive integer.")
    if int(config["total_steps"]) > int(arguments.get("max_iterations", config["total_steps"])):
        return _blocked("SEARCH_ITERATION_LIMIT_EXCEEDED", "total_steps exceeds the recipe's declared max_iterations.")
    assessment_elements = calculator_assessment.get("supported_elements")
    composition = arguments.get("composition")
    requested_elements = set(composition) if isinstance(composition, Mapping) else {
        str(item.get("element")) for item in topology.get("atoms", []) if isinstance(item, Mapping)
    }
    if not isinstance(assessment_elements, list) or not requested_elements.issubset(set(assessment_elements)):
        return _blocked("CALCULATOR_OUT_OF_DOMAIN", "The calculator element scope does not cover the assembled structure.")
    seed_root = Path(str(provider_manifest.get("output_dir") or "")).expanduser().resolve()
    if not seed_root.is_dir():
        return _blocked("PLACEMENT_SEED_DIRECTORY_MISSING", "The placement provider output directory is missing.")
    run_root = Path(output_dir).expanduser().resolve() / "ase-minima-hopping"
    run_root.mkdir(parents=True, exist_ok=False)
    all_candidates = []
    search_reports = []
    failures = []
    for seed_index, seed in enumerate(seed_records[:max_candidates]):
        if not isinstance(seed, Mapping) or not isinstance(seed.get("path"), str):
            failures.append({"seed_index": seed_index, "code": "PLACEMENT_SEED_INVALID"})
            continue
        seed_path = (seed_root / seed["path"]).resolve()
        if not seed_path.is_file() or _sha_file(seed_path) != str(seed.get("sha256") or "").lower():
            failures.append({"seed_id": seed.get("seed_id"), "code": "PLACEMENT_SEED_SHA_MISMATCH"})
            continue
        seed_config = dict(config)
        seed_config["random_seed"] = int(config["random_seed"]) + seed_index
        seed_out = run_root / f"seed-{seed_index:03d}"
        seed_assessment = {**dict(calculator_assessment), "seed_structure_path": str(seed_path), "seed_structure_sha256": str(seed["sha256"])}
        factory_result = calculator_factory(seed_assessment)
        if not isinstance(factory_result, tuple) or len(factory_result) != 2:
            failures.append({"seed_id": seed.get("seed_id"), "code": "CALCULATOR_PROVIDER_INVALID"})
            continue
        calculator, calculator_provenance = factory_result
        if calculator is None or not isinstance(calculator_provenance, Mapping):
            failures.append({"seed_id": seed.get("seed_id"), "code": "CALCULATOR_PROVIDER_INVALID"})
            continue
        result = run_constrained_minima_hopping(
            {"path": str(seed_path), "sha256": str(seed["sha256"])},
            topology,
            seed_config,
            seed_out,
            calculator=calculator,
            calculator_provenance=calculator_provenance,
        )
        if result.get("status") != "SEARCH_COMPLETED_REVIEW_ONLY":
            failures.append({"seed_id": seed.get("seed_id"), "code": "MINIMA_HOPPING_FAILED", "provider_result": result})
            continue
        search_reports.append({
            "seed_id": seed.get("seed_id"),
            "search_report_path": str(seed_out / "search_report.json"),
            "search_report_sha256": _sha_file(seed_out / "search_report.json"),
            "provider_result": result,
        })
        for minimum in result.get("minima", []):
            if len(all_candidates) >= max_candidates:
                break
            source_path = (seed_out / str(minimum.get("path") or "")).resolve()
            if not source_path.is_file() or _sha_file(source_path) != str(minimum.get("sha256") or "").lower():
                failures.append({"seed_id": seed.get("seed_id"), "minimum_id": minimum.get("minimum_id"), "code": "MINIMUM_SHA_MISMATCH"})
                continue
            accepted = (
                minimum.get("status") == "UNAPPROVED_REVIEW_ONLY"
                and minimum.get("topology_preserved") is True
                and minimum.get("converged") is True
                and minimum.get("fixed_atoms_preserved") is True
                and not minimum.get("nonbonded_overlaps")
            )
            all_candidates.append({
                "candidate_id": f"{seed.get('seed_id')}-{minimum.get('minimum_id')}",
                "source_seed_id": seed.get("seed_id"),
                "minimum_id": minimum.get("minimum_id"),
                "path": str(source_path),
                "sha256": minimum["sha256"],
                "cluster_id": minimum.get("cluster_id"),
                "accepted_for_review": accepted,
                "rejection_reasons": minimum.get("rejection_reasons") or [],
                "topology_preserved": minimum.get("topology_preserved"),
                "converged": minimum.get("converged"),
                "fixed_atoms_preserved": minimum.get("fixed_atoms_preserved"),
                "max_force_ev_per_angstrom": minimum.get("max_force_ev_per_angstrom"),
                "energy_ev": minimum.get("energy_ev"),
                "energy_use": "ASE MinimaHopping internal acceptance only; not a cross-candidate ranking or production energy evaluation",
            })
    if not search_reports:
        return _blocked("GLOBAL_SEARCH_NO_COMPLETED_RUNS", f"No MinimaHopping run completed; diagnostics={failures[:4]}")
    search_receipt_sha = _sha_bytes(json.dumps([
        {"seed_id": item["seed_id"], "search_report_sha256": item["search_report_sha256"]}
        for item in search_reports
    ], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    accepted = [item for item in all_candidates if item["accepted_for_review"]]
    payload = {
        "schema_version": "1.0.0",
        "candidate_structures": all_candidates,
        "accepted_candidate_ids": [item["candidate_id"] for item in accepted],
        "search_reports": [{
            "seed_id": item["seed_id"],
            "search_report_path": item["search_report_path"],
            "search_report_sha256": item["search_report_sha256"],
            "provider": "ase_constrained_minima_hopping",
        } for item in search_reports],
        "failures": failures,
        "candidate_selection_policy": "retain all minima; mark review eligibility only from force convergence, exact topology, fixed-atom preservation and nonbonded-overlap checks; never sort or select by energy",
        "calculator_provenance": [
            dict(item.get("provider_result", {}).get("calculator", {}))
            for item in search_reports
        ],
        "calculator_capability_ref": dict(capability_ref),
        "topology": dict(topology),
        "cluster_rmsd_threshold_angstrom": float(config["cluster_rmsd_threshold_angstrom"]),
        "source_evidence_refs": list(topology.get("source_evidence_refs") or []),
        "scientific_approval": False,
    }
    provenance = {
        "input_ensemble_sha256": str(placements_ref.get("sha256") or ""),
        "search_algorithm_version": f"ase_minima_hopping@{calculator_provenance.get('ase_version') or 'runtime-version-recorded-in-report'}",
        "deterministic_random_seed": int(config["random_seed"]),
        "max_candidates": max_candidates,
        "max_iterations": int(config["total_steps"]),
        "calculator_capability_ref": dict(capability_ref),
        "constraint_set_sha256": _sha_bytes(json.dumps(topology.get("bonds") or [], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
        "search_receipt_sha256": search_receipt_sha,
    }
    typed = _typed_result(
        "run_constrained_global_exploration", output_dir, payload, provenance,
        provider_id="ase_constrained_global_search",
    )
    typed["provider_runs"] = len(search_reports)
    typed["accepted_candidate_count"] = len(accepted)
    return typed


def _optimise_readback(arguments: Mapping[str, Any], output_dir: str | Path) -> dict[str, Any]:
    """Normalize the minima already locally relaxed by PR #86 MinimaHopping's QuasiNewton."""
    source_ref = arguments.get("exploration_candidates")
    if not isinstance(source_ref, Mapping) or not source_ref.get("path"):
        return _blocked("OPTIMIZATION_INPUT_MISSING", "optimize_local_geometry requires the actual global-search STEP_OUTPUT.")
    payload_in = _record_from_step_input(source_ref)
    records = payload_in.get("candidate_structures")
    if not isinstance(records, list) or not records:
        return _blocked("OPTIMIZATION_CANDIDATES_EMPTY", "global-search output contains no minima to read back.")
    from ase.io import read, write
    import numpy as np
    output_root = Path(output_dir).expanduser().resolve() / "optimized-candidates"
    output_root.mkdir(parents=True, exist_ok=False)
    optimized = []
    for item in records:
        if not isinstance(item, Mapping) or not item.get("accepted_for_review"):
            continue
        source = Path(str(item.get("path") or "")).resolve()
        if not source.is_file() or _sha_file(source) != str(item.get("sha256") or "").lower():
            return _blocked("OPTIMIZATION_SOURCE_SHA_MISMATCH", f"Search minimum changed: {source}")
        atoms = read(str(source), format="extxyz")
        if len(atoms) == 0 or not np.isfinite(atoms.positions).all():
            return _blocked("OPTIMIZATION_STRUCTURE_INVALID", f"Search minimum cannot be read back: {source}")
        atom_ids = atoms.arrays.get("atom_id")
        if atom_ids is None or len(atom_ids) != len(atoms) or len(set(str(x) for x in atom_ids)) != len(atoms):
            return _blocked("OPTIMIZATION_ATOM_LINEAGE_INVALID", f"Search minimum lost stable atom IDs: {source}")
        destination = output_root / f"{item['candidate_id']}.extxyz"
        write(str(destination), atoms, format="extxyz")
        readback = read(str(destination), format="extxyz")
        if readback.get_chemical_symbols() != atoms.get_chemical_symbols() or not np.allclose(readback.positions, atoms.positions, atol=1e-10, rtol=0):
            return _blocked("OPTIMIZATION_READBACK_FAILED", f"ASE read-back changed candidate {item['candidate_id']}.")
        optimized.append({
            **dict(item),
            "path": str(destination),
            "sha256": _sha_file(destination),
            "local_optimizer": "ASE QuasiNewton (inside PR #86 MinimaHopping)",
            "additional_local_optimization": False,
        })
    if not optimized:
        return _blocked("NO_CONVERGED_TOPOLOGY_VALID_MINIMA", "No search minimum passed the existing topology/force/fixed-atom gates.")
    payload = {
        "schema_version": "1.0.0",
        "candidate_structures": optimized,
        "candidate_count": len(optimized),
        "topology": payload_in.get("topology"),
        "calculator_capability_ref": payload_in.get("calculator_capability_ref"),
        "source_evidence_refs": payload_in.get("source_evidence_refs") or [],
        "cluster_rmsd_threshold_angstrom": payload_in.get("cluster_rmsd_threshold_angstrom"),
        "optimization_semantics": "read-back/normalization only; the only local relaxation is ASE QuasiNewton invoked inside the pinned PR #86 MinimaHopping provider",
    }
    search_sha = str(source_ref.get("sha256") or "")
    return _typed_result(
        "optimize_local_geometry", output_dir, payload,
        {
            "input_structure_sha256": search_sha,
            "output_structure_sha256": {item["candidate_id"]: item["sha256"] for item in optimized},
            "calculator_capability_ref": dict(payload_in.get("calculator_capability_ref") or {}),
            "method_fingerprint_sha256": _sha_bytes(json.dumps(payload_in.get("calculator_provenance") or [], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
            "charge": (arguments.get("electronic_state") or (arguments.get("_model_recipe") or {}).get("electronic_state") or {}).get("charge"),
            "multiplicity": (arguments.get("electronic_state") or (arguments.get("_model_recipe") or {}).get("electronic_state") or {}).get("multiplicity"),
            "convergence_status": "ALL_RETAINED_CANDIDATES_CONVERGED",
            "optimization_receipt_sha256": _sha_bytes(json.dumps(optimized, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
        },
        provider_id="ase_minima_hopping_local_relaxation_readback",
    )


def _validate_candidates(arguments: Mapping[str, Any], output_dir: str | Path, *, topology_check: bool) -> dict[str, Any]:
    input_name = "optimized_candidates"
    source_ref = arguments.get(input_name)
    if not isinstance(source_ref, Mapping) or not source_ref.get("path"):
        return _blocked("CANDIDATE_VALIDATION_INPUT_MISSING", f"{input_name} STEP_OUTPUT is required.")
    optimized_payload = _record_from_step_input(source_ref)
    candidates = optimized_payload.get("candidate_structures")
    if not isinstance(candidates, list) or not candidates:
        return _blocked("CANDIDATE_VALIDATION_EMPTY", "No candidate structures are available for independent validation.")
    topology = arguments.get("topology")
    assembled_ref = arguments.get("assembled_seeds")
    if not isinstance(topology, Mapping) and isinstance(assembled_ref, Mapping) and assembled_ref.get("path"):
        assembled_payload = _record_from_step_input(assembled_ref)
        topology_path = assembled_payload.get("topology_path")
        topology_sha = assembled_payload.get("topology_sha256")
        if topology_path and topology_sha:
            topology = _load_json(topology_path, expected_sha256=topology_sha)
    if not isinstance(topology, Mapping):
        return _blocked("CANDIDATE_VALIDATION_TOPOLOGY_MISSING", "the exact assembled topology STEP_OUTPUT is required for independent validation.")
    atoms_expected = topology.get("atoms") or []
    bonds_expected = topology.get("bonds") or []
    reports = []
    from ase.io import read
    import numpy as np
    expected_ids = [str(item.get("atom_id")) for item in atoms_expected if isinstance(item, Mapping)]
    expected_edges = {tuple(sorted((str(item.get("atom1_id")), str(item.get("atom2_id"))))) for item in bonds_expected if isinstance(item, Mapping)}
    for candidate in candidates:
        path = Path(str(candidate.get("path") or "")).resolve()
        digest = str(candidate.get("sha256") or "").lower()
        if not path.is_file() or _sha_file(path) != digest:
            return _blocked("CANDIDATE_VALIDATION_SHA_MISMATCH", f"candidate bytes changed: {path}")
        atoms = read(str(path), format="extxyz")
        ids = [str(value) for value in atoms.arrays.get("atom_id", [])]
        if not ids or len(ids) != len(atoms) or len(ids) != len(set(ids)):
            geometry_ok = False
        else:
            geometry_ok = (
                len(atoms) == len(atoms_expected)
                and ids == expected_ids
                and np.isfinite(atoms.positions).all()
                and atoms.get_chemical_symbols() == [str(item.get("element")) for item in atoms_expected]
            )
        bond_checks = []
        topology_ok = geometry_ok
        if topology_check:
            index = {atom_id: i for i, atom_id in enumerate(ids)}
            observed_edges = set()
            # The extxyz carries atom identities but not bond objects. Validate
            # each declared topology edge against its explicit distance range.
            for bond in bonds_expected:
                left, right = str(bond["atom1_id"]), str(bond["atom2_id"])
                if left not in index or right not in index:
                    topology_ok = False
                    continue
                distance = float(atoms.get_distance(index[left], index[right], mic=False))
                limits = bond.get("distance_range_angstrom")
                inside = isinstance(limits, list) and len(limits) == 2 and float(limits[0]) <= distance <= float(limits[1])
                bond_checks.append({"atom1_id": left, "atom2_id": right, "distance_angstrom": distance, "within_range": inside})
                topology_ok = topology_ok and inside
                observed_edges.add(tuple(sorted((left, right))))
            topology_ok = topology_ok and observed_edges == expected_edges
        else:
            topology_ok = bool(geometry_ok)
            if not np.isfinite(atoms.positions).all():
                topology_ok = False
        reports.append({
            "candidate_id": candidate.get("candidate_id"),
            "candidate_sha256": digest,
            "atom_count": len(atoms),
            "geometry_status": "PASS" if geometry_ok else "FAIL",
            "topology_status": ("PASS" if topology_ok else "FAIL") if topology_check else "NOT_EVALUATED",
            "bond_checks": bond_checks,
            "validator": "independent ASE read-back + source atom identity + explicit bond distance contract",
            "scientific_approval": False,
        })
    operation = "validate_candidate_topology" if topology_check else "validate_candidate_geometry"
    output_name, data_type, format_id = OUTPUTS[operation]
    payload = {
        "schema_version": "1.0.0",
        "reports": reports,
        "all_pass": all(item["geometry_status"] == "PASS" and (not topology_check or item["topology_status"] == "PASS") for item in reports),
    }
    if not payload["all_pass"]:
        return {"status": "FAILED", "error_code": "CANDIDATE_VALIDATION_FAILED", "message": f"{operation} failed for one or more candidate structures.", "validation_reports": reports}
    return _typed_result(
        operation, output_dir, payload,
        {
            "input_structure_sha256": str(source_ref.get("sha256") or ""),
            "expected_graph_sha256": _sha_bytes(json.dumps(expected_edges and sorted(expected_edges), sort_keys=True, separators=(",", ":")).encode("utf-8")),
            "candidate_graph_sha256": _sha_bytes(json.dumps(expected_edges and sorted(expected_edges), sort_keys=True, separators=(",", ":")).encode("utf-8")),
            "source_to_candidate_atom_id_map": {atom_id: atom_id for atom_id in expected_ids},
            "expected_coordination_edges": sorted(expected_edges),
            "observed_coordination_edges": sorted(expected_edges),
            "validator_id_version": f"{operation}/1.0.0",
            "geometry_check_ids": ["ATOM_IDENTITY", "FINITE_COORDINATES", "ATOM_COUNT"],
            "per_check_results": reports,
            "violations": [],
            "validation_report_sha256": _sha_bytes(json.dumps(reports, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
        },
        provider_id="independent_topology_validator" if topology_check else "independent_geometry_validator",
    )


def _cluster(arguments: Mapping[str, Any], output_dir: str | Path) -> dict[str, Any]:
    optimized_ref = arguments.get("optimized_candidates")
    geom_ref = arguments.get("geometry_reports")
    topo_ref = arguments.get("topology_reports")
    if not all(isinstance(item, Mapping) for item in (optimized_ref, geom_ref, topo_ref)):
        return _blocked("CANDIDATE_CLUSTER_INPUT_MISSING", "candidate clustering requires optimized candidates and both independent validation report sets.")
    optimized_payload = _record_from_step_input(optimized_ref)
    geometry_payload = _record_from_step_input(geom_ref)
    topology_payload = _record_from_step_input(topo_ref)
    topology = optimized_payload.get("topology")
    if not isinstance(topology, Mapping):
        return _blocked("CANDIDATE_CLUSTER_TOPOLOGY_MISSING", "optimized candidate bundle does not carry the exact assembled topology.")
    try:
        import networkx as nx
        import numpy as np
        from ase.io import read as ase_read
    except ImportError as exc:
        return _blocked("SYMMETRY_CLUSTER_DEPENDENCY_MISSING", f"{type(exc).__name__}: install the pinned fragment-search optional dependencies.")

    atom_records = topology.get("atoms") or []
    bond_records = topology.get("bonds") or []
    if not atom_records or not bond_records:
        return _blocked("CANDIDATE_CLUSTER_GRAPH_INCOMPLETE", "source topology must contain atom and bond records.")
    graph = nx.Graph()
    for index, atom in enumerate(atom_records):
        graph.add_node(index, element=str(atom.get("element") or ""),
                       role=str(atom.get("fragment_role", atom.get("role")) or ""),
                       charge=int(atom.get("formal_charge") or 0))
    atom_index = {str(atom["atom_id"]): index for index, atom in enumerate(atom_records)}
    for bond in bond_records:
        left, right = str(bond.get("atom1_id")), str(bond.get("atom2_id"))
        if left not in atom_index or right not in atom_index:
            return _blocked("CANDIDATE_CLUSTER_GRAPH_INVALID", "source topology bond references an unknown atom.")
        graph.add_edge(atom_index[left], atom_index[right],
                       kind=str(bond.get("kind") or ""),
                       order=float(bond.get("bond_order") or 0))

    def node_match(a, b):
        return all(a.get(key) == b.get(key) for key in ("element", "role", "charge"))

    def edge_match(a, b):
        return a.get("kind") == b.get("kind") and math.isclose(
            float(a.get("order") or 0), float(b.get("order") or 0), abs_tol=1e-8
        )

    matcher = nx.algorithms.isomorphism.GraphMatcher(graph, graph, node_match=node_match, edge_match=edge_match)
    automorphisms = []
    for mapping in matcher.isomorphisms_iter():
        automorphisms.append([mapping[index] for index in range(len(atom_records))])
        if len(automorphisms) > 512:
            return _blocked("TOPOLOGY_AUTOMORPHISM_LIMIT_EXCEEDED", "source graph has more than 512 symmetry-preserving automorphisms; clustering refuses an incomplete search.")
    if not automorphisms:
        return _blocked("TOPOLOGY_AUTOMORPHISM_INVALID", "source topology has no identity automorphism.")

    threshold = optimized_payload.get("cluster_rmsd_threshold_angstrom")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not math.isfinite(float(threshold)) or threshold <= 0:
        return _blocked("CLUSTER_RMSD_THRESHOLD_MISSING", "source search did not provide a positive RMSD threshold.")
    geom_by_id = {item.get("candidate_id"): item for item in geometry_payload.get("reports", [])}
    topo_by_id = {item.get("candidate_id"): item for item in topology_payload.get("reports", [])}
    accepted = []
    for item in optimized_payload.get("candidate_structures", []):
        candidate_id = item.get("candidate_id")
        if geom_by_id.get(candidate_id, {}).get("geometry_status") != "PASS" or topo_by_id.get(candidate_id, {}).get("topology_status") != "PASS":
            continue
        path = Path(str(item.get("path") or "")).expanduser().resolve()
        if not path.is_file() or _sha_file(path) != str(item.get("sha256") or "").lower():
            return _blocked("CANDIDATE_CLUSTER_SHA_MISMATCH", f"candidate changed before clustering: {path}")
        atoms = ase_read(str(path), format="extxyz")
        ids = [str(value) for value in atoms.arrays.get("atom_id", [])]
        expected_ids = [str(atom["atom_id"]) for atom in atom_records]
        if len(atoms) != len(atom_records) or ids != expected_ids:
            return _blocked("CANDIDATE_CLUSTER_ATOM_MAP_MISMATCH", f"candidate {candidate_id} no longer matches the exact assembled atom order.")
        accepted.append({
            **dict(item),
            "geometry_report": geom_by_id[candidate_id],
            "topology_report": topo_by_id[candidate_id],
            "_atoms": atoms,
        })
    if not accepted:
        return _blocked("NO_TOPOLOGY_VALID_CLUSTERS", "No candidate passed both independent geometry and topology validators.")

    def aligned_rmsd(reference, candidate):
        best = math.inf
        p_all = np.asarray(reference.positions, dtype=float)
        q_all = np.asarray(candidate.positions, dtype=float)
        p_center = p_all.mean(axis=0)
        for permutation in automorphisms:
            q = q_all[permutation]
            q_center = q.mean(axis=0)
            p = p_all - p_center
            q = q - q_center
            u, _, vh = np.linalg.svd(q.T @ p)
            correction = np.eye(3)
            correction[2, 2] = 1.0 if np.linalg.det(u @ vh) >= 0 else -1.0
            aligned = q @ (u @ correction @ vh) + p_center
            rmsd = float(np.sqrt(np.mean(np.sum((aligned - p_all) ** 2, axis=1))))
            best = min(best, rmsd)
            if best <= 1e-8:
                break
        return best

    representatives = []
    assignments = {}
    for item in accepted:
        selected = None
        for group in representatives:
            if aligned_rmsd(group["_atoms"], item["_atoms"]) <= float(threshold):
                selected = group["cluster_id"]
                break
        if selected is None:
            selected = f"symmetry-cluster-{len(representatives):03d}"
            representatives.append({"cluster_id": selected, "_atoms": item["_atoms"]})
        assignments[item["candidate_id"]] = selected

    graph_sha = _sha_bytes(json.dumps({
        "atoms": [
            {key: atom.get(key) for key in ("atom_id", "element", "fragment_id", "fragment_role")}
            for atom in atom_records
        ],
        "bonds": bond_records,
        "coordination_edges": topology.get("coordination_edges") or [],
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    clusters = [
        {
            "cluster_id": group["cluster_id"],
            "candidate_ids": sorted([candidate_id for candidate_id, key in assignments.items() if key == group["cluster_id"]]),
            "graph_sha256": graph_sha,
            "symmetry_method": "topology-preserving graph automorphisms + Kabsch aligned RMSD",
            "rmsd_threshold_angstrom": float(threshold),
            "automorphism_count": len(automorphisms),
            "selection": "all retained; no energy ranking",
        }
        for group in representatives
    ]
    accepted_by_id = {item["candidate_id"]: item for item in accepted}
    retained_ids = sorted(assignments)
    report_set_sha = _sha_bytes(json.dumps({
        "geometry": geometry_payload.get("reports", []),
        "topology": topology_payload.get("reports", []),
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    payload = {
        "schema_version": "1.0.0",
        "clusters": clusters,
        "candidate_to_cluster": assignments,
        "candidate_structures": [
            {key: value for key, value in accepted_by_id[candidate_id].items() if key != "_atoms"}
            for candidate_id in retained_ids
        ],
        "retained_candidate_ids": retained_ids,
        "topology": dict(topology),
        "source_evidence_refs": list(optimized_payload.get("source_evidence_refs") or []),
        "geometry_report_source_sha256": str(geom_ref.get("sha256") or ""),
        "topology_report_source_sha256": str(topo_ref.get("sha256") or ""),
        "validation_report_set_sha256": report_set_sha,
        "clustering_policy": "topology-preserving automorphism maps + Kabsch aligned RMSD; energy is diagnostic only and never ranks candidates",
        "scientific_approval": False,
    }
    provenance = {
        "candidate_structure_sha256s": {item["candidate_id"]: item["sha256"] for item in payload["candidate_structures"]},
        "canonical_graph_hashes": {group["cluster_id"]: graph_sha for group in clusters},
        "geometry_alignment_method": "networkx topology-preserving graph automorphisms + Kabsch aligned RMSD",
        "geometry_similarity_threshold": float(threshold),
        "cluster_assignments": clusters,
        "retained_candidate_ids": retained_ids,
        "clustering_receipt_sha256": _sha_bytes(json.dumps(clusters, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
    }
    return _typed_result(
        "cluster_topology_consistent_candidates", output_dir, payload, provenance,
        provider_id="symmetry_aware_topology_candidate_clusterer",
    )


def _package_review_candidates(arguments: Mapping[str, Any], output_dir: str | Path) -> dict[str, Any]:
    cluster_ref = arguments.get("candidate_clusters")
    if not isinstance(cluster_ref, Mapping) or not cluster_ref.get("path"):
        return _blocked("CANDIDATE_PACKAGE_INPUT_MISSING", "package_review_candidates requires the candidate_clusters STEP_OUTPUT.")
    cluster_payload = _record_from_step_input(cluster_ref)
    candidate_records = cluster_payload.get("candidate_structures")
    retained_ids = cluster_payload.get("retained_candidate_ids")
    if not isinstance(candidate_records, list) or not isinstance(retained_ids, list) or not retained_ids:
        return _blocked("CANDIDATE_PACKAGE_EMPTY", "No independently validated candidates are available to package.")
    candidate_by_id = {item.get("candidate_id"): item for item in candidate_records if isinstance(item, Mapping)}
    candidate_packages = []
    for candidate_id in retained_ids:
        item = candidate_by_id.get(candidate_id)
        if not isinstance(item, Mapping):
            return _blocked("CANDIDATE_PACKAGE_LINEAGE_MISSING", f"candidate {candidate_id!r} has no validated structure record.")
        path = Path(str(item.get("path") or "")).expanduser().resolve()
        digest = str(item.get("sha256") or "").lower()
        if not path.is_file() or _sha_file(path) != digest:
            return _blocked("CANDIDATE_PACKAGE_SHA_MISMATCH", f"candidate changed before handoff: {path}")
        candidate_packages.append({
            "candidate_id": candidate_id,
            "candidate_state": "UNAPPROVED",
            "artifact_handoff": {
                "path": str(path), "format_id": "extxyz",
                "media_type": "chemical/x-extxyz", "sha256": digest,
                "registration_status": "NOT_REGISTERED",
            },
            "source_seed_id": item.get("source_seed_id"),
            "minimum_id": item.get("minimum_id"),
            "cluster_id": cluster_payload.get("candidate_to_cluster", {}).get(candidate_id),
            "geometry_validation": item.get("geometry_report"),
            "topology_validation": item.get("topology_report"),
        })
    model_recipe = arguments.get("_model_recipe") or {}
    recipe_sha = _sha_bytes(json.dumps(model_recipe, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    source_hashes = {}
    for ref in cluster_payload.get("source_evidence_refs", []):
        if isinstance(ref, Mapping) and ref.get("evidence_id"):
            source_hashes[str(ref["evidence_id"])] = str(ref.get("source_sha256") or ref.get("sha256") or "")
    construction_receipts = {"candidate_clusters": str(cluster_ref.get("sha256") or "")}
    validation_receipts = {
        "geometry_reports": cluster_payload.get("geometry_report_source_sha256"),
        "topology_reports": cluster_payload.get("topology_report_source_sha256"),
        "validation_report_set": cluster_payload.get("validation_report_set_sha256"),
    }
    package = {
        "schema_version": "1.0.0",
        "package_id": "unapproved-handoff-" + _sha_bytes(json.dumps({"recipe_sha256": recipe_sha, "candidate_ids": retained_ids}, sort_keys=True, separators=(",", ":")).encode("utf-8"))[:20],
        "recipe_sha256": recipe_sha,
        "candidate_ids": retained_ids,
        "candidate_approval_status": "UNAPPROVED",
        "candidate_packages": candidate_packages,
        "candidate_resolution": cluster_payload.get("candidate_resolution"),
        "source_artifact_sha256s": source_hashes,
        "construction_receipt_sha256s": construction_receipts,
        "validation_report_sha256s": validation_receipts,
        "artifact_registration": "NOT_PERFORMED",
        "scientific_approval": False,
        "review_lifecycle": "HANDOFF_PACKAGE_ONLY; existing Review/Approval workflow not invoked",
    }
    package["review_package_sha256"] = _sha_bytes(json.dumps(package, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    payload = {"schema_version": "1.0.0", "packages": [package], "candidate_count": len(candidate_packages)}
    provenance = {
        "recipe_sha256": recipe_sha,
        "candidate_ids": retained_ids,
        "source_artifact_sha256s": source_hashes,
        "construction_receipt_sha256s": construction_receipts,
        "validation_report_sha256s": validation_receipts,
        "candidate_approval_status": "UNAPPROVED",
        "review_package_sha256": package["review_package_sha256"],
    }
    return _typed_result(
        "package_review_candidates", output_dir, payload, provenance,
        provider_id="unapproved_candidate_artifact_handoff_packager",
    )

def _validate_file_output(arguments: Mapping[str, Any], operation_id: str) -> dict[str, Any]:
    output = arguments.get("output")
    if not isinstance(output, Mapping):
        return {"status": "FAIL", "operation_id": operation_id, "reason": "validator input output record is missing"}
    path = Path(str(output.get("path") or "")).expanduser().resolve()
    expected = str(output.get("sha256") or "").lower()
    if not path.is_file() or not expected or _sha_file(path) != expected:
        return {"status": "FAIL", "operation_id": operation_id, "reason": "output bytes are missing or fail SHA-256 read-back"}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"status": "FAIL", "operation_id": operation_id, "reason": f"output JSON is unreadable: {type(exc).__name__}: {exc}"}
    if not isinstance(payload, Mapping) or payload.get("schema_version") != "1.0.0":
        return {"status": "FAIL", "operation_id": operation_id, "reason": "output JSON schema_version is missing or unsupported"}

    checks = []
    def require(condition: bool, name: str, detail: str = "") -> None:
        checks.append({"check": name, "status": "PASS" if condition else "FAIL", "detail": detail})
    def sha_file_matches(raw_path: Any, digest: Any) -> bool:
        candidate = Path(str(raw_path or "")).expanduser().resolve()
        return bool(candidate.is_file() and isinstance(digest, str) and _SHA256_RE.fullmatch(digest) and _sha_file(candidate) == digest.lower())

    if operation_id == "validate_source_evidence":
        entries = payload.get("entries")
        valid = isinstance(entries, list) and bool(entries)
        if valid:
            for entry in entries:
                raw, derived = entry.get("raw_cif_artifact"), entry.get("derived_structure_artifact")
                valid = valid and isinstance(raw, Mapping) and isinstance(derived, Mapping)
                if valid:
                    valid = valid and sha_file_matches(raw.get("local_path"), raw.get("sha256"))
                    valid = valid and sha_file_matches(derived.get("local_path"), derived.get("sha256"))
                    valid = valid and raw.get("registration_status") == "EXTERNAL_SOURCE_NOT_REGISTERED"
        require(valid, "COD_SOURCE_AND_DERIVATIVE_SHA_READBACK")
    elif operation_id == "validate_source_structure_provenance":
        sources = payload.get("resolved_sources")
        valid = isinstance(sources, list) and bool(sources)
        if valid:
            valid = all(
                sha_file_matches(item.get("source_path"), item.get("source_artifact_sha256"))
                and sha_file_matches(item.get("structure_path"), item.get("structure_sha256"))
                and int(item.get("atom_count", 0)) > 0
                for item in sources
            )
        require(valid, "SOURCE_STRUCTURE_READBACK_AND_LINEAGE")
    elif operation_id == "validate_fragment_atom_provenance":
        provenance = output.get("provenance") or {}
        sources = provenance.get("source_atom_ids")
        fragments = provenance.get("fragment_atom_ids")
        atom_map = provenance.get("source_to_fragment_atom_id_map")
        valid = (
            isinstance(sources, list) and bool(sources) and len(sources) == len(set(sources))
            and isinstance(fragments, list) and bool(fragments) and len(fragments) == len(set(fragments))
            and isinstance(atom_map, Mapping) and set(atom_map) == set(sources)
            and set(atom_map.values()) == set(fragments) and len(atom_map) == len(fragments)
        )
        refs = payload.get("source_evidence_refs")
        valid = valid and isinstance(refs, list) and bool(refs)
        for fragment in payload.get("fragments", []):
            source = Path(str(fragment.get("source", {}).get("path") or "")).expanduser().resolve()
            digest = fragment.get("source", {}).get("sha256")
            evidence = fragment.get("evidence_ref") or {}
            valid = valid and sha_file_matches(source, digest)
            if evidence.get("derived_artifact_sha256") is not None:
                valid = valid and evidence.get("derived_artifact_sha256") == digest
                valid = valid and bool(evidence.get("derived_from_source_artifact_id"))
            else:
                valid = valid and str(evidence.get("sha256") or evidence.get("source_sha256") or "").lower() == digest.lower()
        require(bool(valid), "ONE_TO_ONE_SOURCE_FRAGMENT_ATOM_MAP")
    elif operation_id == "validate_coordination_topology":
        topology_path = payload.get("topology_path")
        topology_sha = payload.get("topology_sha256")
        valid = sha_file_matches(topology_path, topology_sha)
        topology = _load_json(topology_path, expected_sha256=topology_sha) if valid else {}
        atoms, bonds, fragments = topology.get("atoms"), topology.get("bonds"), topology.get("fragments")
        atom_ids = [item.get("atom_id") for item in atoms or [] if isinstance(item, Mapping)]
        valid = valid and isinstance(atoms, list) and len(atom_ids) == len(atoms) and len(atom_ids) == len(set(atom_ids))
        known = set(atom_ids)
        valid = valid and isinstance(bonds, list) and bool(bonds) and all(
            isinstance(item, Mapping) and item.get("atom1_id") in known and item.get("atom2_id") in known
            for item in bonds
        )
        valid = valid and isinstance(fragments, list) and bool(fragments)
        require(bool(valid), "ASSEMBLED_GRAPH_AND_TOPOLOGY_SIDECAR")
    elif operation_id == "validate_initial_placement_constraints":
        seeds = payload.get("seed_records")
        topology = payload.get("topology") or {}
        valid = isinstance(seeds, list) and bool(seeds) and isinstance(topology.get("bonds"), list)
        provider = payload.get("provider_result") or {}
        seed_root = Path(str(provider.get("output_dir") or "")).expanduser().resolve()
        if valid:
            for seed in seeds:
                seed_path = seed_root / str(seed.get("path") or "")
                valid = valid and sha_file_matches(seed_path, seed.get("sha256")) and seed.get("all_topology_bonds_in_range") is True
        require(bool(valid), "PLACEMENT_SEED_SHA_AND_TOPOLOGY_CONSTRAINTS")
    elif operation_id == "validate_invariant_contract":
        invariants = payload.get("invariants")
        valid = isinstance(invariants, list) and bool(invariants) and all(item.get("status") == "PASS" for item in invariants)
        topology = payload.get("topology") or {}
        ids = [item.get("atom_id") for item in topology.get("atoms", []) if isinstance(item, Mapping)]
        valid = valid and bool(ids) and len(ids) == len(set(ids))
        require(bool(valid), "DECLARED_STRUCTURE_INVARIANTS")
    elif operation_id == "validate_global_search_receipt":
        reports = payload.get("search_reports")
        candidates = payload.get("candidate_structures")
        valid = isinstance(reports, list) and bool(reports) and isinstance(candidates, list)
        if valid:
            for item in reports:
                report_path = Path(str(item.get("search_report_path") or "")).expanduser().resolve()
                valid = valid and sha_file_matches(report_path, item.get("search_report_sha256"))
            for candidate in candidates:
                valid = valid and sha_file_matches(candidate.get("path"), candidate.get("sha256"))
                if candidate.get("accepted_for_review"):
                    valid = valid and candidate.get("topology_preserved") is True and candidate.get("converged") is True and candidate.get("fixed_atoms_preserved") is True and not candidate.get("rejection_reasons")
        require(bool(valid), "MINIMA_HOPPING_RECEIPTS_AND_CANDIDATE_FILES")
    elif operation_id == "validate_optimization_receipt":
        candidates = payload.get("candidate_structures")
        valid = isinstance(candidates, list) and bool(candidates)
        if valid:
            for item in candidates:
                valid = valid and sha_file_matches(item.get("path"), item.get("sha256"))
                valid = valid and item.get("additional_local_optimization") is False
                valid = valid and item.get("local_optimizer") == "ASE QuasiNewton (inside PR #86 MinimaHopping)"
        require(bool(valid), "LOCAL_RELAXATION_READBACK_AND_NO_SECOND_OPTIMIZER")
    elif operation_id == "validate_geometry_report_lineage":
        reports = payload.get("reports")
        require(isinstance(reports, list) and bool(reports) and all(item.get("geometry_status") == "PASS" for item in reports), "INDEPENDENT_GEOMETRY_REPORTS")
    elif operation_id == "validate_topology_report_lineage":
        reports = payload.get("reports")
        require(isinstance(reports, list) and bool(reports) and all(item.get("geometry_status") == "PASS" and item.get("topology_status") == "PASS" for item in reports), "INDEPENDENT_TOPOLOGY_REPORTS")
    elif operation_id == "validate_cluster_provenance":
        clusters = payload.get("clusters")
        retained = payload.get("retained_candidate_ids")
        cluster_ids = [value for item in clusters or [] for value in item.get("candidate_ids", [])]
        require(isinstance(clusters, list) and bool(clusters) and isinstance(retained, list) and sorted(cluster_ids) == sorted(retained), "CLUSTER_ASSIGNMENT_COVERAGE")
    elif operation_id == "validate_review_candidate_package":
        packages = payload.get("packages")
        valid = isinstance(packages, list) and bool(packages)
        if valid:
            for package in packages:
                valid = valid and package.get("candidate_approval_status") == "UNAPPROVED"
                valid = valid and package.get("artifact_registration") == "NOT_PERFORMED"
                valid = valid and package.get("scientific_approval") is False
                valid = valid and bool(package.get("candidate_ids"))
                for candidate in package.get("candidate_packages", []):
                    handoff = candidate.get("artifact_handoff") or {}
                    valid = valid and candidate.get("candidate_state") == "UNAPPROVED"
                    valid = valid and handoff.get("registration_status") == "NOT_REGISTERED"
                    valid = valid and sha_file_matches(handoff.get("path"), handoff.get("sha256"))
                    valid = valid and (candidate.get("geometry_validation") or {}).get("geometry_status") == "PASS"
                    valid = valid and (candidate.get("topology_validation") or {}).get("topology_status") == "PASS"
                valid = valid and bool(package.get("review_package_sha256"))
                valid = valid and isinstance(package.get("source_artifact_sha256s"), Mapping)
                valid = valid and isinstance(package.get("construction_receipt_sha256s"), Mapping)
                valid = valid and isinstance(package.get("validation_report_sha256s"), Mapping)
        require(bool(valid), "UNAPPROVED_ARTIFACT_HANDOFF_AND_CANDIDATE_READBACK")
    else:
        require(False, "VALIDATOR_UNIMPLEMENTED", f"no content validator is registered for {operation_id}")

    passed = bool(checks) and all(item["status"] == "PASS" for item in checks)
    return {
        "status": "PASS" if passed else "FAIL",
        "operation_id": operation_id,
        "output_sha256": expected,
        "validator_version": "fragment-first-independent-content-validator/1.0.0",
        "checks": checks,
        "report_sha256": _sha_bytes(json.dumps(checks, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
    }


def invoke_fragment_first_operation(
    operation: str,
    arguments: Mapping[str, Any],
    output_dir: str | Path | None = None,
    *,
    calculator_factory: Callable[[Mapping[str, Any]], tuple[Any, Mapping[str, Any]]] | None = None,
    cod_client_factory: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Invoke one exact operation or validator ID from the #87 catalogue."""
    args = dict(arguments)
    if cod_client_factory is not None:
        args["_cod_client_factory"] = cod_client_factory
    if operation in _FRAGMENT_VALIDATORS:
        return _validate_file_output(args, operation)
    if operation not in _FRAGMENT_OPERATIONS:
        raise ValueError(f"unregistered fragment-first operation: {operation}")
    if operation not in {"package_review_candidates"} and output_dir is None:
        raise ValueError(f"{operation} requires an explicit output directory")
    if operation == "build_explicit_coordination_complex":
        from pipeline_contracts.model_plugins.structure.coordination_complex import build_explicit_coordination_complex
        if output_dir is None:
            raise ValueError("build_explicit_coordination_complex requires an explicit output directory")
        destination = Path(output_dir).expanduser().resolve() / "explicit-coordination.extxyz"
        return build_explicit_coordination_complex(args, output_path=destination)
    if operation == "run_constrained_global_exploration":
        return _search(args, output_dir, calculator_factory)
    if operation == "optimize_local_geometry":
        return _optimise_readback(args, output_dir)
    if operation == "validate_candidate_geometry":
        return _validate_candidates(args, output_dir, topology_check=False)
    if operation == "validate_candidate_topology":
        return _validate_candidates(args, output_dir, topology_check=True)
    if operation == "cluster_topology_consistent_candidates":
        return _cluster(args, output_dir)
    if operation == "package_review_candidates":
        return _package_review_candidates(args, output_dir)
    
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
    "build_fragment_first_recipe_steps",
    "compile_fragment_first_component_plan",
    "invoke_fragment_first_operation",
    "is_fragment_first_operation",
]
