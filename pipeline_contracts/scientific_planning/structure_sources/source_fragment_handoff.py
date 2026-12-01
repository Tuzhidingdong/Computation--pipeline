"""Typed bridge from COD discovery entries to custody-verified FragmentRecords.

The handoff registers only the original downloaded CIF bytes. Parsed ASE
structures and locally derived coordinate files are never registered as the
authoritative source Artifact.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from .artifact_custody import (
    DEFAULT_MAX_SOURCE_BYTES,
    DataAnalysisAPI,
    ProjectRunContext,
    VerifiedSourceArtifact,
    production_data_analysis_api,
    read_verified_source_artifact,
    register_source_bytes,
)
from .fragment_extractor import (
    FragmentExtractionRequest,
    FragmentExtractionResult,
    extract_fragment_records,
)


class SourceFragmentHandoffError(ValueError):
    """A discovery entry or source-reference handoff is not safe to consume."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SourceFragmentHandoffResult:
    """Custody receipt, extracted FragmentRecords and existing planner projections."""

    status: str
    verified_source: VerifiedSourceArtifact
    extraction_result: FragmentExtractionResult
    component_plan: Mapping[str, Any]
    model_recipe_projection: Mapping[str, Any]
    source_discovery_provenance: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        """Return a redacted receipt with no source paths or full atom records."""
        records = list(self.extraction_result.fragment_records)
        fragment_summaries = []
        for record in records:
            source = record.get("source") if isinstance(record, Mapping) else {}
            parser = record.get("parser") if isinstance(record, Mapping) else {}
            extraction = record.get("extraction") if isinstance(record, Mapping) else {}
            fragment_summaries.append({
                "fragment_id": record.get("fragment_id"),
                "role": record.get("role"),
                "artifact_id": source.get("artifact_id") if isinstance(source, Mapping) else None,
                "source_sha256": source.get("sha256") if isinstance(source, Mapping) else None,
                "parser_name": parser.get("name") if isinstance(parser, Mapping) else None,
                "parser_version": parser.get("version") if isinstance(parser, Mapping) else None,
                "connectivity_status": record.get("connectivity_status"),
                "unresolved_fields": list(extraction.get("unresolved_fields") or []) if isinstance(extraction, Mapping) else [],
            })
        evidence_ref = self.verified_source.source_evidence_ref
        return {
            "schema_version": "source_fragment_handoff/1.0.0",
            "status": self.status,
            "artifact_id": self.verified_source.artifact_id,
            "source_sha256": self.verified_source.sha256,
            "source_byte_size": self.verified_source.byte_size,
            "source_record_id": self.verified_source.source_record_id,
            "source_uri": self.verified_source.source_uri,
            "evidence_ref_id": evidence_ref.get("evidence_id") if isinstance(evidence_ref, Mapping) else None,
            "read_back_verification": dict(self.verified_source.read_back_verification),
            "extraction": {
                "status": self.extraction_result.status,
                "records_sha256": self.extraction_result.records_sha256,
                "fragment_count": len(records),
                "fragments": fragment_summaries,
                "issue_codes": [item.code for item in self.extraction_result.issues],
            },
            "component_plan_sha256": self.component_plan.get("plan_sha256"),
            "source_discovery_provenance": dict(self.source_discovery_provenance),
            "model_recipe_projection": {
                "source_artifact_refs": deepcopy(list(self.model_recipe_projection.get("source_artifact_refs") or [])),
                "evidence_ids": [
                    item.get("evidence_id")
                    for item in self.model_recipe_projection.get("evidence_refs", [])
                    if isinstance(item, Mapping)
                ],
                "fragment_count": len(self.model_recipe_projection.get("fragment_records") or []),
            },
        }


def _canonical_sha256(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return sha256(payload).hexdigest()


def _required_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise SourceFragmentHandoffError("DISCOVERY_RECORD_INVALID", f"{label} must be an object")
    return value


def _load_discovery_source(
    discovery_entry: Mapping[str, Any],
    *,
    max_source_bytes: int,
) -> tuple[bytes, dict[str, Any]]:
    if not isinstance(discovery_entry, Mapping):
        raise SourceFragmentHandoffError("DISCOVERY_ENTRY_INVALID", "discovery_entry must be one entry from search_corr_v41_discovery")
    if discovery_entry.get("cif_retrieval_status") != "FETCHED_AND_PARSED":
        raise SourceFragmentHandoffError(
            "DISCOVERY_SOURCE_NOT_READY",
            "the COD discovery entry must have cif_retrieval_status=FETCHED_AND_PARSED",
        )
    if discovery_entry.get("match_class") == "rejected_candidate":
        raise SourceFragmentHandoffError("DISCOVERY_CANDIDATE_REJECTED", "a rejected COD candidate cannot enter the FragmentRecord handoff")

    source_record = _required_mapping(discovery_entry.get("source_record"), "discovery_entry.source_record")
    if source_record.get("record_type") != "COD_EXPERIMENTAL_STRUCTURE_SOURCE":
        raise SourceFragmentHandoffError("SOURCE_RECORD_TYPE_UNSUPPORTED", "source_record is not a COD experimental structure record")
    source = _required_mapping(source_record.get("source"), "source_record.source")
    raw_artifact = _required_mapping(source_record.get("raw_cif_artifact"), "source_record.raw_cif_artifact")
    evidence_candidate = _required_mapping(
        source_record.get("evidence_ref_candidate"),
        "source_record.evidence_ref_candidate",
    )
    receipt = _required_mapping(raw_artifact.get("retrieval_receipt"), "raw_cif_artifact.retrieval_receipt")

    cod_id = source.get("cod_id")
    if not isinstance(cod_id, str) or not cod_id.strip():
        raise SourceFragmentHandoffError("SOURCE_RECORD_ID_MISSING", "source_record.source.cod_id is required")
    if discovery_entry.get("cod_id") != cod_id.strip():
        raise SourceFragmentHandoffError("SOURCE_RECORD_ID_MISMATCH", "discovery entry COD ID and nested source record COD ID do not match")
    external_artifact_id = raw_artifact.get("artifact_id")
    expected_external_id = f"COD-CIF:{cod_id.strip()}"
    if external_artifact_id != expected_external_id:
        raise SourceFragmentHandoffError("SOURCE_RECORD_ID_MISMATCH", "raw CIF Artifact identity does not match the COD record ID")

    uri = raw_artifact.get("uri")
    if not isinstance(uri, str) or not uri.strip() or source.get("canonical_uri") != uri:
        raise SourceFragmentHandoffError("SOURCE_URI_MISMATCH", "the COD source URI and raw CIF Artifact URI must match")
    if raw_artifact.get("format_id") != "cif":
        raise SourceFragmentHandoffError("SOURCE_FORMAT_UNSUPPORTED", "this discovery handoff accepts original COD CIF bytes only")
    if raw_artifact.get("registration_status") != "EXTERNAL_SOURCE_NOT_REGISTERED":
        raise SourceFragmentHandoffError("SOURCE_REGISTRATION_STATE_INVALID", "the discovery entry must identify an unregistered external COD source")

    raw_path_value = raw_artifact.get("local_path")
    if not isinstance(raw_path_value, str) or not raw_path_value.strip():
        raise SourceFragmentHandoffError(
            "DISCOVERY_RAW_BYTES_UNAVAILABLE",
            "run search_corr_v41_discovery with output_dir so the original raw CIF is retained",
        )
    source_path = Path(raw_path_value).expanduser()
    if source_path.is_symlink():
        raise SourceFragmentHandoffError("DISCOVERY_SOURCE_PATH_UNSAFE", "the discovered raw CIF path must not be a symlink")
    try:
        source_path = source_path.resolve(strict=True)
        if not source_path.is_file():
            raise OSError("not a regular file")
        size = source_path.stat().st_size
        if size < 1 or size > max_source_bytes:
            raise SourceFragmentHandoffError("SOURCE_SIZE_INVALID", "the discovered raw CIF size is empty or exceeds the configured limit")
        payload = source_path.read_bytes()
    except SourceFragmentHandoffError:
        raise
    except OSError as exc:
        raise SourceFragmentHandoffError("DISCOVERY_RAW_BYTES_UNAVAILABLE", "the discovery-produced raw CIF file cannot be read") from exc

    digest = sha256(payload).hexdigest()
    declared_sha = raw_artifact.get("sha256")
    declared_size = raw_artifact.get("byte_count")
    if not isinstance(declared_sha, str) or digest != declared_sha.lower():
        raise SourceFragmentHandoffError("DISCOVERY_SOURCE_SHA_MISMATCH", "raw CIF bytes do not match the discovery receipt SHA-256")
    if isinstance(declared_size, bool) or not isinstance(declared_size, int) or len(payload) != declared_size:
        raise SourceFragmentHandoffError("DISCOVERY_SOURCE_SIZE_MISMATCH", "raw CIF bytes do not match the discovery receipt byte count")
    receipt_sha = receipt.get("sha256")
    receipt_size = receipt.get("byte_count", receipt.get("response_bytes"))
    if (
        not isinstance(receipt_sha, str)
        or receipt_sha.lower() != digest
        or isinstance(receipt_size, bool)
        or not isinstance(receipt_size, int)
        or receipt_size != len(payload)
        or receipt.get("response_url") != uri
    ):
        raise SourceFragmentHandoffError(
            "DISCOVERY_RETRIEVAL_RECEIPT_MISMATCH",
            "the COD retrieval receipt must independently bind the original source URI, byte SHA-256 and byte count",
        )
    source_receipt = source.get("cif_retrieval_receipt")
    if isinstance(source_receipt, Mapping) and dict(source_receipt) != dict(receipt):
        raise SourceFragmentHandoffError(
            "DISCOVERY_RETRIEVAL_RECEIPT_MISMATCH",
            "the source record and raw Artifact retrieval receipts do not match",
        )

    candidate_artifacts = evidence_candidate.get("source_artifact_ids")
    candidate_hashes = evidence_candidate.get("source_hashes")
    evidence_id = evidence_candidate.get("evidence_id")
    if (
        not isinstance(evidence_id, str)
        or not evidence_id.strip()
        or candidate_artifacts != [external_artifact_id]
        or not isinstance(candidate_hashes, Mapping)
        or str(candidate_hashes.get(external_artifact_id, "")).lower() != digest
        or evidence_candidate.get("source_locator") != uri
        or evidence_candidate.get("contract_id") != "pipeline_contracts.models.EvidenceRef"
        or evidence_candidate.get("contract_version") != "1.0.0"
    ):
        raise SourceFragmentHandoffError(
            "DISCOVERY_EVIDENCE_CANDIDATE_INVALID",
            "the COD EvidenceRef candidate must bind its external source ID, URI and exact original-byte SHA-256",
        )

    query_contexts = discovery_entry.get("query_contexts")
    if not isinstance(query_contexts, list) or not query_contexts:
        raise SourceFragmentHandoffError("DISCOVERY_QUERY_CONTEXT_MISSING", "at least one original COD query context is required")
    primary_query = _required_mapping(query_contexts[0], "query_contexts[0]")
    query_id = primary_query.get("query_id")
    query_parameters = primary_query.get("query_parameters")
    query_url = primary_query.get("query_url")
    if (
        not isinstance(query_id, str) or not query_id.strip()
        or not isinstance(query_parameters, Mapping)
        or not isinstance(query_url, str) or not query_url.strip()
    ):
        raise SourceFragmentHandoffError("DISCOVERY_QUERY_CONTEXT_INVALID", "the primary COD query must preserve query_id, query_parameters and query_url")

    retrieved_at = receipt.get("completed_at_utc") or source.get("retrieved_at_utc")
    if not isinstance(retrieved_at, str) or not retrieved_at.strip():
        raise SourceFragmentHandoffError("DISCOVERY_RETRIEVAL_TIME_MISSING", "the original COD retrieval timestamp is required")
    license_name = source.get("license")
    license_url = source.get("license_url")
    if not isinstance(license_name, str) or not license_name.strip() or not isinstance(license_url, str) or not license_url.strip():
        raise SourceFragmentHandoffError("DISCOVERY_LICENSE_MISSING", "the COD source license name and URL are required")

    metadata = source.get("source_metadata")
    if not isinstance(metadata, Mapping):
        metadata = {}
    source_metadata = {
        "source_record_type": source_record["record_type"],
        "cod_source_metadata": dict(metadata),
        "bibliography": deepcopy(source.get("bibliography") or {}),
        "discovery_query_contexts": deepcopy(query_contexts),
        "match_class": discovery_entry.get("match_class"),
        "target_assessments": deepcopy(discovery_entry.get("target_assessments") or []),
        "decision_required_before_substitution": discovery_entry.get("decision_required_before_substitution"),
        "rejection_reasons": deepcopy(discovery_entry.get("rejection_reasons") or []),
        "cif_retrieval_receipt": deepcopy(dict(receipt)),
    }
    # Fail before registration if the retained discovery metadata is not JSON-safe.
    _canonical_sha256(source_metadata)
    registration = {
        "cod_id": cod_id.strip(),
        "external_artifact_id": external_artifact_id,
        "source_uri": uri,
        "source_filename": source_path.name,
        "source_format": "cif",
        "source_sha256": digest,
        "source_byte_size": len(payload),
        "evidence_ref_id": evidence_id,
        "query_context": {
            "query_id": query_id.strip(),
            "filters": dict(query_parameters),
            "query_url": query_url.strip(),
        },
        "retrieved_at_utc": retrieved_at.strip(),
        "license_metadata": {"name": license_name.strip(), "url": license_url.strip()},
        "source_metadata": source_metadata,
        "evidence_ref_candidate": dict(evidence_candidate),
        "source_record_type": str(source_record["record_type"]),
    }
    return payload, registration


def _project_component_plan(
    component_plan: Mapping[str, Any],
    source: VerifiedSourceArtifact,
) -> dict[str, Any]:
    if not isinstance(component_plan, Mapping):
        raise SourceFragmentHandoffError("COMPONENT_PLAN_INVALID", "component_plan must be a mapping")
    plan = deepcopy(dict(component_plan))
    if plan.get("schema_version") != "component_plan/1.0.0" or plan.get("status") != "PLANNED_UNAPPROVED":
        raise SourceFragmentHandoffError("COMPONENT_PLAN_INVALID", "only a component_plan/1.0.0 PLANNED_UNAPPROVED plan may be extended")
    plan_id = plan.get("plan_id")
    plan_sha = plan.get("plan_sha256")
    if not isinstance(plan_id, str) or not plan_id.strip() or not isinstance(plan_sha, str) or len(plan_sha) != 64:
        raise SourceFragmentHandoffError("COMPONENT_PLAN_IDENTITY_INVALID", "ComponentPlan ID and SHA-256 are required")
    original_body = {key: value for key, value in plan.items() if key != "plan_sha256"}
    if _canonical_sha256(original_body) != plan_sha.lower():
        raise SourceFragmentHandoffError("COMPONENT_PLAN_HASH_MISMATCH", "the incoming ComponentPlan hash is invalid")

    artifact_refs = plan.get("source_artifact_refs")
    evidence_refs = plan.get("source_evidence_refs")
    if not isinstance(artifact_refs, list) or not isinstance(evidence_refs, list):
        raise SourceFragmentHandoffError("COMPONENT_PLAN_REFERENCES_INVALID", "ComponentPlan source Artifact and EvidenceRef collections must be lists")
    artifact_ref = source.as_structure_candidate_artifact_ref()
    evidence_ref = source.as_fragment_evidence_ref()

    existing_artifact = next(
        (item for item in artifact_refs if isinstance(item, Mapping) and item.get("artifact_id") == source.artifact_id),
        None,
    )
    if existing_artifact is not None and dict(existing_artifact) != artifact_ref:
        raise SourceFragmentHandoffError("COMPONENT_PLAN_ARTIFACT_CONFLICT", "ComponentPlan already contains conflicting metadata for the registered source Artifact")
    if existing_artifact is None:
        artifact_refs.append(artifact_ref)

    evidence_id = evidence_ref["evidence_id"]
    existing_evidence = next(
        (item for item in evidence_refs if isinstance(item, Mapping) and item.get("evidence_id") == evidence_id),
        None,
    )
    if existing_evidence is not None and dict(existing_evidence) != evidence_ref:
        raise SourceFragmentHandoffError("COMPONENT_PLAN_EVIDENCE_CONFLICT", "ComponentPlan already contains conflicting metadata for the source EvidenceRef")
    if existing_evidence is None:
        evidence_refs.append(evidence_ref)

    plan["plan_sha256"] = _canonical_sha256(
        {key: value for key, value in plan.items() if key != "plan_sha256"}
    )
    return plan


def handoff_discovered_source_to_fragments(
    discovery_entry: Mapping[str, Any],
    extraction_requests: Sequence[FragmentExtractionRequest],
    *,
    component_plan: Mapping[str, Any],
    project_context: ProjectRunContext,
    approved_decision_records: Sequence[Mapping[str, Any]] = (),
    api: DataAnalysisAPI | None = None,
    max_source_bytes: int = DEFAULT_MAX_SOURCE_BYTES,
    limits: Mapping[str, Any] | None = None,
) -> SourceFragmentHandoffResult:
    """Register one discovered COD source and extract only explicitly requested fragments.

    discovery_entry is one entry from search_corr_v41_discovery(...,
    output_dir=...)["entries"]. Each request names the entry's external
    COD-CIF:<id> source ID and its exact COD EvidenceRef candidate ID. The
    external ID is remapped to the returned Data_analysis Artifact ID only
    after original bytes have been registered and reopened by Artifact ID.
    """
    if not isinstance(project_context, ProjectRunContext):
        raise TypeError("project_context must be a ProjectRunContext")
    if not isinstance(extraction_requests, Sequence) or isinstance(extraction_requests, (str, bytes)) or not extraction_requests:
        raise SourceFragmentHandoffError("EXTRACTION_REQUESTS_INVALID", "at least one explicit FragmentExtractionRequest is required")
    if (
        isinstance(max_source_bytes, bool)
        or not isinstance(max_source_bytes, int)
        or not 1 <= max_source_bytes <= 1024 * 1024 * 1024
    ):
        raise ValueError("max_source_bytes must be between 1 byte and 1 GiB")

    # Validate the caller-owned plan before creating any Data_analysis Artifact.
    if not isinstance(component_plan, Mapping):
        raise SourceFragmentHandoffError("COMPONENT_PLAN_INVALID", "component_plan must be a mapping")
    seed_plan = deepcopy(dict(component_plan))
    if seed_plan.get("schema_version") != "component_plan/1.0.0" or seed_plan.get("status") != "PLANNED_UNAPPROVED":
        raise SourceFragmentHandoffError("COMPONENT_PLAN_INVALID", "only a component_plan/1.0.0 PLANNED_UNAPPROVED plan may be extended")
    seed_sha = seed_plan.get("plan_sha256")
    if not isinstance(seed_sha, str) or len(seed_sha) != 64 or _canonical_sha256({
        key: value for key, value in seed_plan.items() if key != "plan_sha256"
    }) != seed_sha.lower():
        raise SourceFragmentHandoffError("COMPONENT_PLAN_HASH_MISMATCH", "the incoming ComponentPlan hash is invalid")
    if not isinstance(seed_plan.get("source_artifact_refs"), list) or not isinstance(seed_plan.get("source_evidence_refs"), list):
        raise SourceFragmentHandoffError("COMPONENT_PLAN_REFERENCES_INVALID", "ComponentPlan source Artifact and EvidenceRef collections must be lists")

    payload, registration = _load_discovery_source(
        discovery_entry,
        max_source_bytes=max_source_bytes,
    )
    external_id = registration["external_artifact_id"]
    evidence_id = registration["evidence_ref_id"]
    for request in extraction_requests:
        if not isinstance(request, FragmentExtractionRequest):
            raise TypeError("extraction_requests must contain typed FragmentExtractionRequest values")
        if request.artifact_id != external_id:
            raise SourceFragmentHandoffError(
                "EXTRACTION_SOURCE_ID_MISMATCH",
                "each FragmentExtractionRequest.artifact_id must equal the discovery entry's external COD-CIF ID",
            )
        if request.evidence_ref_id != evidence_id:
            raise SourceFragmentHandoffError(
                "EXTRACTION_EVIDENCE_ID_MISMATCH",
                "each FragmentExtractionRequest.evidence_ref_id must equal the discovery entry's COD EvidenceRef candidate ID",
            )

    binding = api or production_data_analysis_api()
    registered = register_source_bytes(
        payload,
        source_filename=registration["source_filename"],
        source_format=registration["source_format"],
        source_record_id=registration["cod_id"],
        source_uri=registration["source_uri"],
        query_context=registration["query_context"],
        retrieved_at_utc=registration["retrieved_at_utc"],
        license_metadata=registration["license_metadata"],
        project_context=project_context,
        evidence_ref=registration["evidence_ref_candidate"],
        source_metadata=registration["source_metadata"],
        source_record_type=registration["source_record_type"],
        source_class="published_dataset",
        api=binding,
        max_source_bytes=max_source_bytes,
    )

    # Reopen once more through the official Artifact-ID API at the handoff
    # boundary; never pass the discovery local path to the extractor.
    verified = read_verified_source_artifact(
        project_context.data_analysis_project_root,
        registered.artifact_id,
        expected_sha256=registration["source_sha256"],
        project_run_context=project_context,
        api=binding,
        max_source_bytes=max_source_bytes,
    )
    if (
        verified.data != payload
        or verified.sha256 != registration["source_sha256"]
        or verified.byte_size != len(payload)
        or verified.read_back_verification.get("verified") is not True
    ):
        raise SourceFragmentHandoffError(
            "ARTIFACT_READ_BACK_MISMATCH",
            "Data_analysis Artifact-ID read-back differs from the original discovered source bytes",
        )
    if (
        verified.source_record_id != registration["cod_id"]
        or verified.source_uri != registration["source_uri"]
        or not isinstance(verified.source_evidence_ref, Mapping)
        or verified.source_evidence_ref.get("evidence_id") != evidence_id
    ):
        raise SourceFragmentHandoffError(
            "ARTIFACT_SOURCE_IDENTITY_MISMATCH",
            "the registered Artifact record, URI or EvidenceRef does not match the COD discovery source",
        )

    projected_plan = _project_component_plan(seed_plan, verified)
    remapped_requests = tuple(
        replace(request, artifact_id=verified.artifact_id)
        for request in extraction_requests
    )
    extraction = extract_fragment_records(
        (verified,),
        remapped_requests,
        component_plan=projected_plan,
        approved_decision_records=approved_decision_records,
        limits=limits,
    )

    projection = {
        # Merge these two lists into the existing ModelRecipe planning_input;
        # pass fragment_records to plan_model_recipe_from_context unchanged.
        "source_artifact_refs": [verified.as_model_recipe_object_ref()],
        "evidence_refs": [verified.as_fragment_evidence_ref()],
        "fragment_records": [deepcopy(dict(item)) for item in extraction.fragment_records],
    }
    status = (
        "BLOCKED" if extraction.status == "BLOCKED"
        else "PARTIAL" if extraction.status == "PARTIAL"
        else "READY_FOR_MODEL_RECIPE"
    )
    discovery_provenance = {
        "source_database": "Crystallography Open Database",
        "input_component_plan_sha256": component_plan.get("plan_sha256"),
        "projected_component_plan_sha256": projected_plan.get("plan_sha256"),
        "source_record_id": registration["cod_id"],
        "external_source_id": external_id,
        "source_uri": registration["source_uri"],
        "source_sha256": registration["source_sha256"],
        "source_byte_size": registration["source_byte_size"],
        "evidence_ref_id": evidence_id,
        "match_class": discovery_entry.get("match_class"),
        "decision_required_before_substitution": discovery_entry.get("decision_required_before_substitution"),
    }
    return SourceFragmentHandoffResult(
        status=status,
        verified_source=verified,
        extraction_result=extraction,
        component_plan=projected_plan,
        model_recipe_projection=projection,
        source_discovery_provenance=discovery_provenance,
    )


__all__ = [
    "SourceFragmentHandoffError",
    "SourceFragmentHandoffResult",
    "handoff_discovered_source_to_fragments",
]
