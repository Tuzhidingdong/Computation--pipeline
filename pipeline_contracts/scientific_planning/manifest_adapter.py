"""Lossless, fail-closed adapter from a frozen Project Manifest to planning input.

This module normalizes existing Manifest records only. It does not infer chemistry,
select model structures, promote unconfirmed claims, or create a second evidence store.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import re
from typing import Any

SCHEMA_VERSION = "manifest-planning-input/v1"
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

# Exact goal labels only: ordinary prose/headings are never reinterpreted as goals.
_GOAL_FIELDS = {
    "aim", "goal", "objective", "purpose", "research_goal",
    "research_objective", "scientific_goal", "scientific_objective",
    "research_question", "target_conclusion",
}
_SYSTEM_FIELDS = {"system", "system_id", "catalyst", "model_id"}
_METHOD_TERMS = (
    "engine", "code", "cp2k", "functional", "exchange_correlation", "xc",
    "dispersion", "cutoff", "added_mos", "basis", "pseudopotential",
    "periodicity", "poisson", "cell", "smearing", "temperature", "eps_scf",
    "scf", "hessian", "force_threshold", "vibrat", "frequency", "thermo",
    "ase", "mace", "solvation", "dielectric", "sccs", "che",
    "optimization", "optimisation", "multipole", "spin", "potential",
    "displacement", "frozen_support",
)
_MODEL_TERMS = (
    "formula", "composition", "atom_count", "number_of_atoms", "charge",
    "multiplicity", "spin", "motif", "geometry", "coordination",
    "valence_electrons", "cluster_atom_count", "cluster_formula",
    "support_atom_count", "complete_atom_count", "support_motif",
    "complete_formula", "donor", "bond", "topology", "structure",
)
_TASK_COUNT_TERMS = ("count", "number", "total", "candidate", "orientation", "structure_count")
_CONSTRAINT_TERMS = ("constraint", "prohibited", "forbidden", "must_not", "excluded")

_KNOWN_MANIFEST_KEYS = {
    "schema_version", "project", "sections", "systems", "models", "method",
    "tasks", "task_count_claims", "dependencies", "input_outputs", "resources",
    "scientific_constraints", "claims", "unresolved_definitions",
    "unresolved_structured_fields", "field_provenance", "profile_overlay",
    "profile_field_provenance", "profile_reconciliation", "evidence", "evidence_sources",
    "diagnostics", "compilation_status", "source_document", "confirmations",
    "intake_source", "intake_decision_records", "confirmed_resolutions",
    "project_decision_records", "wp1_plan", "user_request_provenance",
    "secondary_evidence_target_bindings", "secondary_evidence_unresolved_claims",
}


def _nonempty_string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _sha256(value: Any, name: str, *, required: bool) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        if required:
            raise ValueError(f"{name} must be a 64-character SHA-256 hex digest")
        return None
    return value.lower()


def _ids(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    for item in value:
        if isinstance(item, str) and item and item not in result:
            result.append(item)
    return result


def _claim_evidence_ids(claim: Mapping[str, Any]) -> list[str]:
    values = _ids(claim.get("evidence_ids"))
    if values:
        return values
    evidence_id = claim.get("evidence_id")
    return [evidence_id] if isinstance(evidence_id, str) and evidence_id else []


def _locator(
    evidence: Mapping[str, Any], source_type: str,
) -> dict[str, str] | None:
    """Build a stable locator from explicit source coordinates; never infer one."""
    source = evidence.get("source")
    source = source if isinstance(source, Mapping) else {}

    if source_type == "owner_intake":
        field_path = evidence.get("field_path", evidence.get("field"))
        if field_path is not None:
            line = source.get("line", evidence.get("line"))
            if (
                not isinstance(field_path, str) or not field_path.strip()
                or not isinstance(line, int) or isinstance(line, bool) or line <= 0
            ):
                return None
            return {
                "kind": "field",
                "value": f"{field_path.strip()}@line={line}",
            }

    part = source.get("part")
    part_text = part.strip() if isinstance(part, str) and part.strip() else None

    paragraph = source.get("paragraph")
    if isinstance(paragraph, int) and not isinstance(paragraph, bool) and paragraph > 0:
        prefix = f"{part_text}#" if part_text else ""
        return {"kind": "paragraph", "value": f"{prefix}paragraph={paragraph}"}

    table = source.get("table")
    if isinstance(table, int) and not isinstance(table, bool) and table > 0:
        pieces = [f"table={table}"]
        for key in ("row", "column"):
            number = source.get(key)
            if isinstance(number, int) and not isinstance(number, bool) and number > 0:
                pieces.append(f"{key}={number}")
        prefix = f"{part_text}#" if part_text else ""
        return {"kind": "table", "value": prefix + ";".join(pieces)}

    for key in ("page", "section", "figure", "record", "uri", "fixture"):
        value = source.get(key, evidence.get(key))
        if isinstance(value, (str, int)) and str(value).strip():
            return {"kind": key, "value": str(value).strip()}

    file_value = source.get("file") or source.get("file_name")
    if isinstance(file_value, str) and file_value.strip():
        return {"kind": "file", "value": file_value.strip()}
    return None


def _build_evidence_refs(
    manifest: Mapping[str, Any],
    source_type: str,
    source_sha256: str | None,
) -> tuple[list[dict], dict[str, dict], list[dict], list[dict]]:
    """Build per-evidence source identities without flattening mixed-source Manifests.

    The Manifest primary source remains the Project Run's retained source. Secondary
    entries require a Data_analysis Artifact custody record whose registered SHA,
    identity, path and state fields match the declared source. A filename or audit
    summary by itself is never sufficient evidence of source bytes.
    """
    refs: list[dict] = []
    refs_by_id: dict[str, dict] = {}
    ambiguous_ids: set[str] = set()
    unresolved: list[dict] = []
    raw_evidence = manifest.get("evidence")
    evidence_items = raw_evidence if isinstance(raw_evidence, list) else []
    intake_source = manifest.get("intake_source")
    intake_source = intake_source if isinstance(intake_source, Mapping) else {}
    source_document = manifest.get("source_document")
    source_document = source_document if isinstance(source_document, Mapping) else {}
    primary_record = intake_source if source_type == "owner_intake" else source_document
    primary_uri = primary_record.get("source_uri") or primary_record.get("file_name")
    primary_uri = primary_uri if isinstance(primary_uri, str) and primary_uri.strip() else None
    primary_size = primary_record.get("size_bytes")
    primary_parser = primary_record.get("parser")
    primary_format = (
        (manifest.get("project") or {}).get("source_format")
        if isinstance(manifest.get("project"), Mapping) else None
    )

    primary = {
        "source_id": "manifest-primary",
        "source_type": source_type,
        "sha256": source_sha256,
        "source_uri": primary_uri,
    }
    # Historical TOML Run records may not retain a parser label. Preserve every
    # available primary-source field without serializing absent metadata as null.
    for key, value in (
        ("file_name", primary_uri),
        ("size_bytes", primary_size),
        ("parser", primary_parser),
        ("source_format", primary_format),
    ):
        if value is not None:
            primary[key] = value
    sources_by_id: dict[str, dict] = {"manifest-primary": primary}
    source_errors: dict[str, str] = {}
    source_declarations: dict[str, dict] = {}
    ambiguous_source_ids: set[str] = set()
    primary_summary = {
        key: value for key, value in primary.items() if key != "sha256"
    }
    primary_summary["source_sha256"] = source_sha256
    primary_summary["custody"] = "project_run_primary_source"
    source_summaries: list[dict] = [primary_summary]

    declared_sources = manifest.get("evidence_sources", [])
    if declared_sources is not None and not isinstance(declared_sources, list):
        unresolved.append({
            "source_manifest_path": "evidence_sources",
            "raw_value": deepcopy(declared_sources),
            "reason": "Manifest.evidence_sources must be an array of Data_analysis Artifact-backed source declarations.",
            "evidence_ids": [],
        })
        declared_sources = []

    allowed_source_types = {
        "user_statement", "document", "literature", "artifact", "software_manual",
        "software_registry", "approved_policy", "experiment", "database", "other",
        "owner_intake",
    }
    allowed_artifact_source_classes = {
        "instrument_raw", "instrument_export", "author_processed", "computational_output",
        "ml_output", "published_dataset", "literature_document", "manuscript_asset",
        "other", "unknown",
    }
    allowed_artifact_parse_statuses = {
        "not_attempted", "parsed", "partial", "failed", "unsupported", "ambiguous",
    }
    allowed_artifact_quality_statuses = {
        "not_assessed", "acceptable", "acceptable_with_caveat", "suspect",
        "failed_qc", "unreadable",
    }
    allowed_artifact_eligibility = {
        "not_assessed", "eligible", "eligible_with_caveat", "ineligible",
        "pending_author_decision",
    }
    allowed_artifact_use_statuses = {
        "undecided", "candidate", "used", "not_used", "pending_author_decision",
    }
    for index, raw_source in enumerate(declared_sources):
        path = f"evidence_sources[{index}]"
        if not isinstance(raw_source, Mapping):
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(raw_source),
                "reason": "Secondary evidence source declaration is not a mapping.",
                "evidence_ids": [],
            })
            continue
        source_id = raw_source.get("source_id")
        if not isinstance(source_id, str) or not source_id.strip():
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw_source)),
                "reason": "Secondary evidence source has no explicit source_id.",
                "evidence_ids": [],
            })
            continue
        source_id = source_id.strip()
        errors: list[str] = []
        declared_type = raw_source.get("source_type")
        if not isinstance(declared_type, str) or declared_type not in allowed_source_types:
            errors.append("source_type is missing or unsupported")
        if source_id == "manifest-primary":
            errors.append("source_id is reserved for the Manifest primary source")

        artifact = raw_source.get("artifact")
        artifact_id = None
        artifact_sha = None
        artifact_name = None
        artifact_size = None
        artifact_custody_class = None
        artifact_source_class = None
        artifact_schema_version = None
        artifact_relative_path = None
        artifact_parse_status = None
        artifact_quality_status = None
        artifact_analysis_eligibility = None
        artifact_use_status = None
        if not isinstance(artifact, Mapping):
            errors.append(
                "Data_analysis Artifact custody record is missing; secondary source bytes are not registered"
            )
        else:
            artifact_id_value = artifact.get("artifact_id")
            if not isinstance(artifact_id_value, str) or not artifact_id_value.strip():
                errors.append("Data_analysis Artifact artifact_id is missing")
            else:
                artifact_id = artifact_id_value.strip()
            artifact_schema_version = artifact.get("schema_version")
            if not isinstance(artifact_schema_version, str) or not artifact_schema_version.strip():
                errors.append("Data_analysis Artifact schema_version is missing")
            artifact_custody_class = artifact.get("custody_class")
            if artifact_custody_class != "original_as_received":
                errors.append("Frozen source Artifact custody_class must be original_as_received")
            artifact_source_class = artifact.get("source_class")
            if artifact_source_class not in allowed_artifact_source_classes:
                errors.append("Data_analysis Artifact source_class is missing or unsupported")
            artifact_name_value = artifact.get("original_name")
            if not isinstance(artifact_name_value, str) or not artifact_name_value.strip():
                errors.append("Data_analysis Artifact original_name is missing")
            elif "/" in artifact_name_value or "\\" in artifact_name_value:
                errors.append("Data_analysis Artifact original_name must be a basename")
            else:
                artifact_name = artifact_name_value.strip()

            # Data_analysis register_inputs currently emits stored_relative_path /
            # received_relative_path; artifact.schema.json names relative_path.
            relative_path = (
                artifact.get("relative_path")
                or artifact.get("stored_relative_path")
                or artifact.get("received_relative_path")
            )
            if not isinstance(relative_path, str) or not relative_path.strip():
                errors.append("Data_analysis Artifact has no relative custody path")
            else:
                normalized_path = relative_path.strip().replace("\\", "/")
                if (
                    normalized_path.startswith("/")
                    or ":" in normalized_path.split("/", 1)[0]
                    or any(part == ".." for part in normalized_path.split("/"))
                ):
                    errors.append("Data_analysis Artifact custody path must be relative and traversal-free")
                else:
                    artifact_relative_path = normalized_path

            size_value = artifact.get("size_bytes")
            if (
                not isinstance(size_value, int) or isinstance(size_value, bool)
                or size_value <= 0
            ):
                errors.append("Data_analysis Artifact size_bytes must be a positive integer")
            else:
                artifact_size = size_value

            try:
                artifact_sha = _sha256(
                    artifact.get("sha256"), f"{path}.artifact.sha256", required=True
                )
            except ValueError as exc:
                errors.append(str(exc))

            artifact_parse_status = artifact.get("parse_status")
            artifact_quality_status = artifact.get("quality_status")
            artifact_analysis_eligibility = artifact.get("analysis_eligibility")
            artifact_use_status = artifact.get("use_status")
            if artifact_parse_status not in allowed_artifact_parse_statuses:
                errors.append("Data_analysis Artifact parse_status is missing or unsupported")
            if artifact_quality_status not in allowed_artifact_quality_statuses:
                errors.append("Data_analysis Artifact quality_status is missing or unsupported")
            if artifact_analysis_eligibility not in allowed_artifact_eligibility:
                errors.append("Data_analysis Artifact analysis_eligibility is missing or unsupported")
            if artifact_use_status not in allowed_artifact_use_statuses:
                errors.append("Data_analysis Artifact use_status is missing or unsupported")

        try:
            declared_sha = _sha256(raw_source.get("sha256"), f"{path}.sha256", required=True)
        except ValueError as exc:
            declared_sha = None
            errors.append(str(exc))
        if declared_sha is not None and artifact_sha is not None and declared_sha != artifact_sha:
            errors.append("declared source SHA-256 does not match the Data_analysis Artifact SHA-256")

        file_name = raw_source.get("file_name")
        if file_name is not None:
            if not isinstance(file_name, str) or not file_name.strip():
                errors.append("file_name is invalid")
            elif artifact_name is not None and file_name.strip() != artifact_name:
                errors.append("file_name does not match the Data_analysis Artifact original_name")

        canonical_uri = (
            f"data-analysis://artifact/{artifact_id}" if artifact_id is not None else None
        )
        source_uri = raw_source.get("source_uri")
        if source_uri is not None:
            if not isinstance(source_uri, str) or not source_uri.strip():
                errors.append("source_uri is invalid")
            elif canonical_uri is not None and source_uri.strip() != canonical_uri:
                errors.append("source_uri does not identify the declared Data_analysis Artifact")

        normalized = {
            "source_id": source_id,
            "source_type": declared_type,
            "sha256": artifact_sha or declared_sha,
            "source_uri": canonical_uri,
            "file_name": artifact_name,
            "artifact_id": artifact_id,
            "size_bytes": artifact_size,
            "custody_class": artifact_custody_class,
            "source_class": artifact_source_class,
            "schema_version": artifact_schema_version,
            "relative_path": artifact_relative_path,
            "parse_status": artifact_parse_status,
            "quality_status": artifact_quality_status,
            "analysis_eligibility": artifact_analysis_eligibility,
            "use_status": artifact_use_status,
        }
        prior = source_declarations.get(source_id)
        if prior is not None and prior != normalized:
            ambiguous_source_ids.add(source_id)
            sources_by_id.pop(source_id, None)
            source_errors[source_id] = (
                "Conflicting declarations reuse the same source_id with different source identities."
            )
            source_summaries[:] = [
                item for item in source_summaries if item.get("source_id") != source_id
            ]
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw_source)),
                "reason": source_errors[source_id],
                "evidence_ids": [],
            })
        elif source_id not in ambiguous_source_ids:
            if errors:
                reason = "Secondary source custody is unresolved: " + "; ".join(errors) + "."
                source_errors[source_id] = reason
                sources_by_id.pop(source_id, None)
                if prior is not None:
                    ambiguous_source_ids.add(source_id)
                    source_summaries[:] = [
                        item for item in source_summaries if item.get("source_id") != source_id
                    ]
                else:
                    source_declarations[source_id] = normalized
                unresolved.append({
                    "source_manifest_path": path,
                    "raw_value": deepcopy(dict(raw_source)),
                    "reason": reason,
                    "evidence_ids": [],
                })
            elif prior is None:
                source_declarations[source_id] = normalized
                source_errors.pop(source_id, None)
                sources_by_id[source_id] = normalized
                source_summaries.append({
                    "source_id": source_id,
                    "source_type": declared_type,
                    "source_sha256": artifact_sha,
                    "source_uri": canonical_uri,
                    "artifact_id": artifact_id,
                    "file_name": artifact_name,
                    "size_bytes": artifact_size,
                    "custody_class": artifact_custody_class,
                    "source_class": artifact_source_class,
                    "schema_version": artifact_schema_version,
                    "relative_path": artifact_relative_path,
                    "parse_status": artifact_parse_status,
                    "quality_status": artifact_quality_status,
                    "analysis_eligibility": artifact_analysis_eligibility,
                    "use_status": artifact_use_status,
                    "custody": "data_analysis_artifact_registry_record",
                })

    for index, raw in enumerate(evidence_items):
        path = f"evidence[{index}]"
        if not isinstance(raw, Mapping):
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(raw),
                "reason": "Evidence entry is not a mapping; no schema-valid EvidenceRef can be constructed.",
                "evidence_ids": [],
            })
            continue
        evidence_id = raw.get("evidence_id")
        if not isinstance(evidence_id, str) or not evidence_id:
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw)),
                "reason": "Evidence entry has no explicit evidence_id.",
                "evidence_ids": [],
            })
            continue
        if evidence_id in ambiguous_ids:
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw)),
                "reason": "Evidence ID is ambiguous because duplicate entries had conflicting source identities or locators.",
                "evidence_ids": [evidence_id],
            })
            continue

        source_id = raw.get("source_id")
        declared_type = raw.get("source_type")
        declared_sha_value = raw.get("source_sha256")
        selected_source = None
        if source_id is not None:
            if not isinstance(source_id, str) or not source_id.strip():
                unresolved.append({
                    "source_manifest_path": path,
                    "raw_value": deepcopy(dict(raw)),
                    "reason": "Evidence source_id is invalid.",
                    "evidence_ids": [evidence_id],
                })
                continue
            source_id = source_id.strip()
            if source_id in ambiguous_source_ids:
                reason = f"Evidence source_id '{source_id}' has conflicting source declarations."
            elif source_id in source_errors:
                reason = source_errors[source_id]
            elif source_id not in sources_by_id:
                reason = f"Evidence source_id '{source_id}' has no declared and custody-verified source bytes."
            else:
                selected_source = sources_by_id[source_id]
                reason = None
        elif declared_type is not None or declared_sha_value is not None:
            if declared_type is None or declared_sha_value is None:
                reason = "Explicit EvidenceRef source identity must declare both source_type and source_sha256."
            else:
                try:
                    normalized_sha = _sha256(
                        declared_sha_value, f"{path}.source_sha256", required=True
                    )
                except ValueError as exc:
                    normalized_sha = None
                    reason = str(exc)
                else:
                    matches = [
                        item for item in sources_by_id.values()
                        if item.get("source_type") == declared_type
                        and item.get("sha256") == normalized_sha
                    ]
                    if len(matches) == 1:
                        selected_source = matches[0]
                        reason = None
                    elif not matches:
                        reason = "Evidence source_type/SHA does not match any declared, custody-verified source."
                    else:
                        reason = "Evidence source identity is ambiguous across multiple source declarations."
        else:
            selected_source = primary
            reason = None

        if reason is not None:
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw)),
                "reason": reason,
                "evidence_ids": [evidence_id],
            })
            continue
        assert selected_source is not None
        selected_type = selected_source.get("source_type")
        selected_sha = selected_source.get("sha256")
        if not isinstance(selected_type, str) or selected_type not in allowed_source_types:
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw)),
                "reason": "Evidence source_type is missing or unsupported.",
                "evidence_ids": [evidence_id],
            })
            continue
        if selected_sha is None:
            label = {
                "document": "Frozen DOCX SHA-256",
                "owner_intake": "Owner Intake TOML SHA-256",
                "user_statement": "User statement SHA-256",
            }.get(selected_type, "Source SHA-256")
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw)),
                "reason": f"{label} is missing or invalid; EvidenceRef source_sha256 cannot be asserted.",
                "evidence_ids": [evidence_id],
            })
            continue
        if declared_type is not None and declared_type != selected_type:
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw)),
                "reason": "Evidence source_type does not match its declared source identity.",
                "evidence_ids": [evidence_id],
            })
            continue
        if declared_sha_value is not None:
            try:
                declared_sha = _sha256(
                    declared_sha_value, f"{path}.source_sha256", required=True
                )
            except ValueError as exc:
                declared_sha = None
                sha_error = str(exc)
            else:
                sha_error = None
            if sha_error:
                unresolved.append({
                    "source_manifest_path": path,
                    "raw_value": deepcopy(dict(raw)),
                    "reason": sha_error,
                    "evidence_ids": [evidence_id],
                })
                continue
            if declared_sha != selected_sha:
                unresolved.append({
                    "source_manifest_path": path,
                    "raw_value": deepcopy(dict(raw)),
                    "reason": "Evidence source SHA-256 does not match the custody-verified source bytes.",
                    "evidence_ids": [evidence_id],
                })
                continue
        declared_uri = raw.get("source_uri")
        if declared_uri is not None and declared_uri != selected_source.get("source_uri"):
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw)),
                "reason": "Evidence source URI does not match its declared source identity.",
                "evidence_ids": [evidence_id],
            })
            continue
        locator = _locator(raw, selected_type)
        if locator is None:
            if selected_type == "document":
                locator_reason = "No verifiable DOCX paragraph/table or explicit locator is present; no locator was fabricated."
            elif selected_type == "owner_intake":
                locator_reason = "No verifiable Owner Intake TOML field locator is present; a positive source line and exact field path are required."
            else:
                locator_reason = "No explicit source locator is present; no locator was fabricated."
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw)),
                "reason": locator_reason,
                "evidence_ids": [evidence_id],
            })
            continue

        ref = {
            "evidence_id": evidence_id,
            "source_id": str(selected_source.get("source_id") or "manifest-primary"),
            "source_type": selected_type,
            "source_sha256": selected_sha.lower(),
            "locator": locator,
        }
        source_uri = selected_source.get("source_uri")
        if isinstance(source_uri, str) and source_uri.strip():
            ref["source_uri"] = source_uri
        block_kind = raw.get("block_kind")
        if isinstance(block_kind, str) and block_kind:
            ref["scope"] = (
                "Owner TOML Intake field" if selected_type == "owner_intake"
                else "Frozen DOCX source block" if selected_type == "document"
                else "User-provided natural-language request text" if selected_type == "user_statement"
                else "Manifest-declared secondary source block"
            )
            ref["notes"] = f"Manifest evidence block kind: {block_kind}"
        existing = refs_by_id.get(evidence_id)
        if existing is not None:
            if existing != ref:
                refs_by_id.pop(evidence_id, None)
                refs[:] = [item for item in refs if item.get("evidence_id") != evidence_id]
                ambiguous_ids.add(evidence_id)
                unresolved.append({
                    "source_manifest_path": path,
                    "raw_value": deepcopy(dict(raw)),
                    "reason": "Duplicate evidence_id has conflicting source identities or locators; ambiguous EvidenceRef omitted.",
                    "evidence_ids": [evidence_id],
                })
            continue
        refs_by_id[evidence_id] = ref
        refs.append(ref)

    return refs, refs_by_id, unresolved, source_summaries

def _record(
    path: str,
    raw_value: Any,
    *,
    evidence_ids: list[str] | None,
    evidence_by_id: Mapping[str, Mapping[str, Any]],
    claim: Mapping[str, Any] | None = None,
    record_kind: str = "manifest_record",
) -> dict:
    ids = list(evidence_ids or [])
    locators = [
        {"evidence_id": evidence_id, "locator": deepcopy(evidence_by_id[evidence_id]["locator"])}
        for evidence_id in ids if evidence_id in evidence_by_id
    ]
    result = {
        "record_kind": record_kind,
        "source_manifest_path": path,
        "raw_value": deepcopy(raw_value),
        "claim_id": claim.get("claim_id") if claim is not None else None,
        "claim_status": claim.get("status") if claim is not None else None,
        "evidence_ids": ids,
        "docx_locators": locators,
    }
    if claim is not None:
        result["source_field"] = deepcopy(claim.get("field"))
        result["source_label"] = deepcopy(claim.get("label"))
        result["source_context"] = deepcopy(claim.get("context"))
        result["raw_claim"] = deepcopy(dict(claim))
    return result


def _claim_key(claim: Mapping[str, Any]) -> tuple:
    return (
        str(claim.get("field") or ""),
        tuple(_claim_evidence_ids(claim)),
        repr(claim.get("value")),
        str(claim.get("claim_id") or ""),
    )


def _field_category(field: Any) -> str | None:
    if not isinstance(field, str) or not field.strip():
        return None
    raw = field.strip().replace("-", "_")
    parts = [part.casefold() for part in raw.split(".") if part]
    if len(parts) > 1:
        root = parts[0]
        leaf = parts[-1]
        if root == "tasks":
            return "task_intents"
        if root == "method":
            return "method_requirements"
        if root == "scientific_scope":
            return "scientific_constraints"
        if root == "topology_requirements" or root == "model_recipe":
            return "model_requirements"
        if root == "systems":
            return "systems" if leaf in _SYSTEM_FIELDS else "model_requirements"
        if root == "project":
            if leaf in _GOAL_FIELDS:
                return "scientific_goals"
            if leaf in {"scientific_role", "model_type", "model_family"}:
                return "model_requirements"
            if leaf in _MODEL_TERMS:
                return "model_requirements"
    key = re.sub(
        r"_+", "_",
        re.sub(r"[^a-z0-9_]+", "", raw.casefold().replace(" ", "_")),
    ).strip("_")
    if key in _GOAL_FIELDS:
        return "scientific_goals"
    if key in _SYSTEM_FIELDS:
        return "systems"
    if any(term in key for term in _METHOD_TERMS):
        return "method_requirements"
    if any(term in key for term in _MODEL_TERMS):
        return "model_requirements"
    if any(term in key for term in _TASK_COUNT_TERMS):
        return "task_intents"
    if any(term in key for term in _CONSTRAINT_TERMS):
        return "scientific_constraints"
    return None


def _append_missing_evidence(
    unresolved: list[dict], path: str, raw: Any, ids: list[str],
    evidence_by_id: Mapping[str, Mapping[str, Any]],
) -> None:
    missing = [evidence_id for evidence_id in ids if evidence_id not in evidence_by_id]
    if missing:
        unresolved.append({
            "source_manifest_path": path,
            "raw_value": deepcopy(raw),
            "reason": "Record references Evidence IDs that do not resolve to verifiable EvidenceRefs.",
            "evidence_ids": missing,
        })


def adapt_manifest_for_scientific_planning(
    manifest: Mapping[str, Any],
    *,
    project_id: str,
    project_run_id: str,
    manifest_sha256: str,
) -> dict:
    """Normalize a retained-source Manifest while preserving every source boundary.

    Claim statuses are copied verbatim. The adapter never treats the existence of
    a Claim, System, Work Package, or model-related field as scientific approval.
    """
    if not isinstance(manifest, Mapping):
        raise TypeError("manifest must be a Mapping")
    project_id = _nonempty_string(project_id, "project_id")
    project_run_id = _nonempty_string(project_run_id, "project_run_id")
    manifest_sha256 = _sha256(manifest_sha256, "manifest_sha256", required=True)

    manifest_project = manifest.get("project")
    manifest_project = manifest_project if isinstance(manifest_project, Mapping) else {}
    manifest_project_id = manifest_project.get("project_id")
    if isinstance(manifest_project_id, str) and manifest_project_id and manifest_project_id != project_id:
        raise ValueError("project_id does not match manifest.project.project_id")

    source_document = manifest.get("source_document")
    source_document = source_document if isinstance(source_document, Mapping) else {}
    intake_source = manifest.get("intake_source")
    intake_source = intake_source if isinstance(intake_source, Mapping) else {}
    source_type = (
        str(intake_source.get("source_type") or "owner_intake")
        if intake_source else str(source_document.get("source_type") or "document")
    )
    source_sha256 = _sha256(
        intake_source.get("sha256") if intake_source else source_document.get("sha256"),
        "intake_source.sha256" if intake_source else "source_document.sha256",
        required=False,
    )
    if source_type == "owner_intake" and not intake_source:
        raise ValueError("owner_intake source_type requires a retained intake_source record")
    if source_type not in {"document", "owner_intake", "user_statement"}:
        raise ValueError(f"unsupported retained Manifest source_type: {source_type}")
    if source_type == "user_statement" and intake_source:
        raise ValueError("user_statement primary input must not be represented as Owner Intake")
    frozen_docx_sha256 = source_sha256 if source_type == "document" else None
    evidence_refs, evidence_by_id, unresolved, evidence_sources = _build_evidence_refs(
        manifest, source_type, source_sha256
    )

    groups: dict[str, list[dict]] = {
        "scientific_goals": [],
        "systems": [],
        "task_intents": [],
        "model_requirements": [],
        "scientific_constraints": [],
        "method_requirements": [],
    }

    # Preserve Manifest structured grouping records as explicitly labelled summaries.
    group_keys = (
        ("systems", "systems", "system_summary"),
        ("models", "model_requirements", "model_summary"),
        ("tasks", "task_intents", "source_work_package"),
    )
    for source_key, category, record_kind in group_keys:
        raw_items = manifest.get(source_key)
        if not isinstance(raw_items, list):
            continue
        for index, raw in enumerate(raw_items):
            path = f"{source_key}[{index}]"
            if not isinstance(raw, Mapping):
                unresolved.append({
                    "source_manifest_path": path,
                    "raw_value": deepcopy(raw),
                    "reason": f"{source_key} entry is not a mapping.",
                    "evidence_ids": [],
                })
                continue
            ids = _ids(raw.get("evidence_ids"))
            groups[category].append(_record(
                path, raw, evidence_ids=ids, evidence_by_id=evidence_by_id,
                record_kind=record_kind,
            ))
            _append_missing_evidence(unresolved, path, raw, ids, evidence_by_id)

    # A field-level Claim is routed only by its explicit Manifest field label.
    # Its status/value/path/context are copied verbatim and are never upgraded.
    mapped_method_claim_keys: set[tuple] = set()
    claims = manifest.get("claims")
    claims = claims if isinstance(claims, list) else []
    for index, claim in enumerate(claims):
        path = f"claims[{index}]"
        if not isinstance(claim, Mapping):
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(claim),
                "reason": "Claim entry is not a mapping.",
                "evidence_ids": [],
            })
            continue
        field_category = _field_category(claim.get("field"))
        ids = _claim_evidence_ids(claim)
        if field_category is None:
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(claim)),
                "reason": "Claim field has no explicit, lossless mapping to a planning input category.",
                "evidence_ids": ids,
            })
            continue
        groups[field_category].append(_record(
            path, claim.get("value"), evidence_ids=ids,
            evidence_by_id=evidence_by_id, claim=claim, record_kind="field_claim",
        ))
        if field_category == "method_requirements":
            mapped_method_claim_keys.add(_claim_key(claim))
        _append_missing_evidence(unresolved, path, claim, ids, evidence_by_id)

    # Owner Intake confirmations are separate owner-authored decisions, not
    # mutations of the original Claims. Map only explicit, evidence-bound
    # "confirmed" records into the Planner's existing claim-record contract.
    # The original Claim status remains verbatim (usually requires_confirmation).
    if source_type == "owner_intake":
        raw_decisions = manifest.get("intake_decision_records")
        if isinstance(raw_decisions, list):
            for index, raw in enumerate(raw_decisions):
                path = f"intake_decision_records[{index}]"
                if not isinstance(raw, Mapping):
                    unresolved.append({
                        "source_manifest_path": path,
                        "raw_value": deepcopy(raw),
                        "reason": "Owner Intake decision record is not a mapping.",
                        "evidence_ids": [],
                    })
                    continue
                if str(raw.get("status") or "").strip().casefold() != "confirmed":
                    continue
                field_path = raw.get("decision")
                evidence_ids = _ids(raw.get("evidence_refs"))
                confirmed_by = raw.get("confirmed_by")
                rationale = raw.get("rationale")
                value_present = "value" in raw
                category = _field_category(field_path)
                valid_evidence = bool(evidence_ids) and all(
                    evidence_id in evidence_by_id
                    and evidence_by_id[evidence_id].get("source_type") == "owner_intake"
                    and evidence_by_id[evidence_id].get("source_sha256") == source_sha256
                    for evidence_id in evidence_ids
                )
                if (
                    not isinstance(field_path, str) or not field_path.strip()
                    or category is None
                    or not value_present
                    or not isinstance(confirmed_by, str) or not confirmed_by.strip()
                    or not isinstance(rationale, str) or not rationale.strip()
                    or not valid_evidence
                ):
                    unresolved.append({
                        "source_manifest_path": path,
                        "raw_value": deepcopy(dict(raw)),
                        "reason": "Confirmed Owner Intake decision lacks a losslessly mapped field, explicit value, confirmer, rationale, or verifiable same-source EvidenceRefs; it was not passed to the Planner as confirmed.",
                        "evidence_ids": evidence_ids,
                    })
                    continue
                locators = [
                    {
                        "evidence_id": evidence_id,
                        "locator": deepcopy(evidence_by_id[evidence_id]["locator"]),
                    }
                    for evidence_id in evidence_ids
                ]
                groups[category].append({
                    "record_kind": "owner_decision_record",
                    "source_manifest_path": path,
                    "field_path": field_path,
                    "raw_value": deepcopy(raw.get("value")),
                    "claim_id": raw.get("decision_id"),
                    "claim_status": "confirmed",
                    "evidence_ids": evidence_ids,
                    "docx_locators": locators,
                    "source_field": field_path,
                    "source_context": {
                        "confirmed_by": confirmed_by,
                        "rationale": rationale,
                        "decision_id": raw.get("decision_id"),
                    },
                })

    # Preserve structured constraints and task-count entries in their categories.
    for source_key, category, record_kind in (
        ("scientific_constraints", "scientific_constraints", "constraint_record"),
        ("task_count_claims", "task_intents", "task_count_claim"),
    ):
        raw_items = manifest.get(source_key)
        if not isinstance(raw_items, list):
            continue
        for index, raw in enumerate(raw_items):
            path = f"{source_key}[{index}]"
            ids = _ids(raw.get("evidence_ids")) if isinstance(raw, Mapping) else []
            groups[category].append(_record(
                path, raw, evidence_ids=ids, evidence_by_id=evidence_by_id,
                record_kind=record_kind,
            ))
            _append_missing_evidence(unresolved, path, raw, ids, evidence_by_id)

    method = manifest.get("method")
    if isinstance(method, Mapping):
        for field, field_record in method.items():
            path = f"method.{field}"
            if isinstance(field_record, Mapping):
                nested_claims = field_record.get("claims")
                if isinstance(nested_claims, list) and nested_claims:
                    for index, claim in enumerate(nested_claims):
                        claim_path = f"{path}.claims[{index}]"
                        if not isinstance(claim, Mapping):
                            unresolved.append({
                                "source_manifest_path": claim_path,
                                "raw_value": deepcopy(claim),
                                "reason": "Method Claim entry is not a mapping.",
                                "evidence_ids": [],
                            })
                            continue
                        if _claim_key(claim) in mapped_method_claim_keys:
                            continue
                        ids = _claim_evidence_ids(claim)
                        groups["method_requirements"].append(_record(
                            claim_path, claim.get("value"), evidence_ids=ids,
                            evidence_by_id=evidence_by_id, claim=claim,
                            record_kind="method_claim",
                        ))
                        _append_missing_evidence(unresolved, claim_path, claim, ids, evidence_by_id)
                elif isinstance(field_record.get("values"), list):
                    values = field_record["values"]
                    ids = _ids(field_record.get("evidence_ids"))
                    for index, value in enumerate(values):
                        groups["method_requirements"].append(_record(
                            f"{path}.values[{index}]", value, evidence_ids=ids,
                            evidence_by_id=evidence_by_id, record_kind="method_value",
                        ))
                    _append_missing_evidence(unresolved, path, field_record, ids, evidence_by_id)
            else:
                groups["method_requirements"].append(_record(
                    path, field_record, evidence_ids=[], evidence_by_id=evidence_by_id,
                    record_kind="method_field",
                ))

    # Accept explicit goal keys from future Manifest versions; never derive goals
    # from general prose, titles or headings.
    for key in ("scientific_goals", "scientific_goal", "research_goal", "research_question"):
        if key not in manifest:
            continue
        raw = manifest[key]
        values = raw if isinstance(raw, list) else [raw]
        for index, value in enumerate(values):
            path = f"{key}[{index}]" if isinstance(raw, list) else key
            ids = _ids(value.get("evidence_ids")) if isinstance(value, Mapping) else []
            groups["scientific_goals"].append(_record(
                path, value, evidence_ids=ids, evidence_by_id=evidence_by_id,
                record_kind="explicit_goal_field",
            ))
            _append_missing_evidence(unresolved, path, value, ids, evidence_by_id)

    # Section headings remain source context, not asserted goals or executable tasks.
    source_context = []
    sections = manifest.get("sections")
    if isinstance(sections, list):
        for index, section in enumerate(sections):
            path = f"sections[{index}]"
            if isinstance(section, Mapping):
                evidence_id = section.get("evidence_id")
                ids = [evidence_id] if isinstance(evidence_id, str) and evidence_id else []
                source_context.append(_record(
                    path, section, evidence_ids=ids, evidence_by_id=evidence_by_id,
                    record_kind="source_section",
                ))
                _append_missing_evidence(unresolved, path, section, ids, evidence_by_id)
            else:
                unresolved.append({
                    "source_manifest_path": path,
                    "raw_value": deepcopy(section),
                    "reason": "Section entry is not a mapping.",
                    "evidence_ids": [],
                })

    # These Manifest collections do not have a lossless slot in v1. Preserve
    # sections that carry real EvidenceRefs as source context instead of dropping
    # their evidence into an unresolved, evidence-less record.
    for key in ("dependencies", "input_outputs", "resources"):
        raw = manifest.get(key)
        if raw in (None, {}, []):
            continue
        nested_refs: list[str] = []
        if isinstance(raw, Mapping):
            nested_values = list(raw.values())
        elif isinstance(raw, (list, tuple)):
            nested_values = list(raw)
        else:
            nested_values = []
        for nested in nested_values:
            entries = nested if isinstance(nested, (list, tuple)) else [nested]
            for entry in entries:
                if isinstance(entry, Mapping):
                    nested_refs.extend(_ids(entry.get("evidence_ids")))
                    single = entry.get("evidence_id")
                    if isinstance(single, str) and single:
                        nested_refs.append(single)
                elif isinstance(entry, str) and entry in evidence_by_id:
                    nested_refs.append(entry)
        nested_refs = sorted({ref for ref in nested_refs if ref in evidence_by_id})
        if nested_refs:
            source_context.append(_record(
                key, raw, evidence_ids=nested_refs,
                evidence_by_id=evidence_by_id, record_kind="source_section",
            ))
            continue
        unresolved.append({
            "source_manifest_path": key,
            "raw_value": deepcopy(raw),
            "reason": "Manifest section is preserved but has no direct field in manifest-planning-input/v1; downstream mapping is required.",
            "evidence_ids": [],
        })

    # Keep unresolved parser output and diagnostics available for explicit review.
    for key in ("unresolved_definitions", "unresolved_structured_fields", "diagnostics"):
        raw_items = manifest.get(key)
        if isinstance(raw_items, list):
            for index, raw in enumerate(raw_items):
                path = f"{key}[{index}]"
                ids = _ids(raw.get("evidence_ids")) if isinstance(raw, Mapping) else []
                unresolved.append({
                    "source_manifest_path": path,
                    "raw_value": deepcopy(raw),
                    "reason": f"Preserved from Manifest.{key}; requires downstream review and is not treated as a confirmed planning fact.",
                    "evidence_ids": ids,
                    "docx_locators": [
                        {"evidence_id": evidence_id, "locator": deepcopy(evidence_by_id[evidence_id]["locator"])}
                        for evidence_id in ids if evidence_id in evidence_by_id
                    ],
                })
                _append_missing_evidence(unresolved, path, raw, ids, evidence_by_id)

    # Secondary claim bindings retain missing support as an explicit blocker.
    secondary_missing = manifest.get("secondary_evidence_unresolved_claims", [])
    if secondary_missing is not None and not isinstance(secondary_missing, list):
        unresolved.append({
            "source_manifest_path": "secondary_evidence_unresolved_claims",
            "raw_value": deepcopy(secondary_missing),
            "reason": "Secondary Evidence unresolved-claim registry must be an array.",
            "evidence_ids": [],
        })
    elif isinstance(secondary_missing, list):
        for index, item in enumerate(secondary_missing):
            if not isinstance(item, Mapping):
                unresolved.append({
                    "source_manifest_path": f"secondary_evidence_unresolved_claims[{index}]",
                    "raw_value": deepcopy(item),
                    "reason": "Malformed secondary Evidence unresolved-claim entry.",
                    "evidence_ids": [],
                })
                continue
            unresolved.append({
                "source_manifest_path": (
                    f"secondary_evidence[{item.get('source_id')}:"
                    f"{item.get('target_id')}:{item.get('field_path')}]"
                ),
                "raw_value": deepcopy(dict(item)),
                "reason": (
                    "SOURCE_EVIDENCE_MISSING: no custody-verified parser locator in this "
                    "Artifact contains the exact target claim value and target composition."
                ),
                "evidence_ids": [],
            })

    # A Profile overlay is deliberately not confused with source-DOCX evidence.
    for key in ("profile_overlay", "profile_field_provenance", "profile_reconciliation"):
        raw = manifest.get(key)
        if raw not in (None, {}, []):
            unresolved.append({
                "source_manifest_path": key,
                "raw_value": deepcopy(raw),
                "reason": "Profile-derived data is not consumed as DOCX-derived scientific intent by this adapter; retained for explicit reconciliation.",
                "evidence_ids": [],
            })

    for key, raw in manifest.items():
        if key not in _KNOWN_MANIFEST_KEYS and key not in {
            "scientific_goals", "scientific_goal", "research_goal", "research_question"
        }:
            unresolved.append({
                "source_manifest_path": str(key),
                "raw_value": deepcopy(raw),
                "reason": "Unknown Manifest top-level field; retained without assigning scientific meaning.",
                "evidence_ids": [],
            })

    if not groups["scientific_goals"]:
        # Goals are never inferred from prose, but real evidence-backed Claims
        # must be retained losslessly as source context instead of an
        # evidence-less unresolved "claims" record.
        goal_context_count = 0
        for claim in claims:
            if not isinstance(claim, Mapping):
                continue
            ids = [ref for ref in _claim_evidence_ids(claim) if ref in evidence_by_id]
            if not ids:
                continue
            source_context.append(_record(
                f"claims.source_context[{goal_context_count}]",
                {key: deepcopy(claim.get(key)) for key in ("claim_id", "field", "label", "value", "status")},
                evidence_ids=ids, evidence_by_id=evidence_by_id,
                claim=claim, record_kind="source_context",
            ))
            goal_context_count += 1
        if not goal_context_count:
            unresolved.append({
                "source_manifest_path": "claims",
                "raw_value": None,
                "reason": "No explicit goal/question Claim or Manifest field was available; goals were not inferred from headings or general prose.",
                "evidence_ids": [],
            })
    if not groups["task_intents"]:
        unresolved.append({
            "source_manifest_path": "tasks",
            "raw_value": deepcopy(manifest.get("tasks")),
            "reason": "No explicit work-package/task record was available in the Manifest.",
            "evidence_ids": [],
        })

    return {
        "schema_version": SCHEMA_VERSION,
        "project": {
            "project_id": project_id,
            "project_run_id": project_run_id,
            "manifest_project_id": manifest_project_id,
        },
        "provenance": {
            "manifest_sha256": manifest_sha256,
            "frozen_docx_sha256": frozen_docx_sha256,
            "source_document_sha256": source_sha256,
            "source_type": source_type,
            "source_document": deepcopy(dict(source_document)),
            "intake_source": deepcopy(dict(intake_source)),
            "evidence_sources": evidence_sources,
            "manifest_schema_version": deepcopy(manifest.get("schema_version")),
            "compilation_status": deepcopy(manifest.get("compilation_status")),
            "confirmations": deepcopy(manifest.get("confirmations")),
            "field_provenance": deepcopy(manifest.get("field_provenance")),
            "secondary_evidence_target_bindings": deepcopy(
                manifest.get("secondary_evidence_target_bindings", [])
            ),
            "secondary_evidence_unresolved_claims": deepcopy(
                manifest.get("secondary_evidence_unresolved_claims", [])
            ),
        },
        "scientific_goals": groups["scientific_goals"],
        "systems": groups["systems"],
        "task_intents": groups["task_intents"],
        "model_requirements": groups["model_requirements"],
        "scientific_constraints": groups["scientific_constraints"],
        "method_requirements": groups["method_requirements"],
        "evidence_refs": evidence_refs,
        "source_context": source_context,
        "owner_decision_records": {
            "intake": deepcopy(manifest.get("intake_decision_records", [])),
            "resolved": deepcopy(manifest.get("project_decision_records", [])),
        },
        "unresolved_or_unmapped": unresolved,
    }


__all__ = ["SCHEMA_VERSION", "adapt_manifest_for_scientific_planning"]
