"""Versioned Pipeline-owned Literature Evidence Package construction and custody."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import uuid
from typing import Any, Mapping, Sequence

SCHEMA_VERSION = "1.0.0"
PARSER_ID = "pipeline-literature-source-preprocessor"
PARSER_VERSION = "1.0.0"


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _atomic_immutable_json(path: Path, value: Mapping[str, Any]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(dict(value), ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    if path.exists():
        if path.read_bytes() != content.encode("utf-8"):
            raise FileExistsError(f"refusing to overwrite immutable Literature Evidence Package: {path}")
        return digest
    temporary = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex[:8])
    temporary.write_text(content, encoding="utf-8")
    try:
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return digest


def build_literature_evidence_package(
    acquisition_record: Mapping[str, Any],
    evidence_rows: Sequence[Mapping[str, Any]],
    *,
    parser_config_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Build a semantic Literature package; does not call Data_analysis DFT builders."""
    doi = str(acquisition_record.get("doi") or "") or None
    paper_id = str(acquisition_record.get("record_id") or acquisition_record.get("source_package_id") or "") or None
    registration = acquisition_record.get("registration") or {}
    originals = []
    for source in registration.get("original_artifacts") or []:
        if source.get("status") != "REGISTERED" or not source.get("artifact_id") or not source.get("sha256"):
            continue
        originals.append({
            "role": source.get("role"),
            "doi": source.get("doi") or doi,
            "paper_title": source.get("paper_title") or acquisition_record.get("title"),
            "publication_year": source.get("publication_year") or acquisition_record.get("year"),
            "publication_version": source.get("publication_version") or acquisition_record.get("publication_version"),
            "source_url": source.get("source_url"),
            "artifact_id": source.get("artifact_id"),
            "sha256": source.get("sha256"),
            "original_name": source.get("original_name"),
            "format_id": source.get("format_id"),
            "file_extension": source.get("file_extension"),
            "mime_type": source.get("mime_type"),
            "source_url": source.get("source_url"),
            "verified": True,
            "mock": bool(source.get("mock")),
            "source_system": (source.get("artifact_ref") or {}).get("source_system", "Data_analysis"),
        })
    derived = []
    for item in registration.get("artifacts") or []:
        if item.get("verified") is not True or not item.get("artifact_id") or not item.get("sha256"):
            continue
        derived.append({
            "artifact_id": item.get("artifact_id"),
            "sha256": item.get("sha256"),
            "role": item.get("role"),
            "format_id": item.get("format_id"),
            "relative_path": item.get("relative_path"),
            "parent_artifact_ids": list(item.get("parent_artifact_ids") or []),
            "verified": True,
            "mock": bool(item.get("mock")),
            "source_system": item.get("source_system", "Data_analysis"),
        })
    evidence = []
    for row in evidence_rows:
        if not isinstance(row, Mapping):
            continue
        excerpt = str(row.get("excerpt") or "")
        raw_sha = row.get("raw_file_sha256") or row.get("source_sha256")
        evidence.append({
            "evidence_id": str(row.get("evidence_id") or ""),
            "claim_id": row.get("claim_id"),
            "paper_record_id": row.get("paper_record_id") or paper_id,
            "doi": row.get("doi") or doi,
            "pmid": row.get("pmid"), "pmcid": row.get("pmcid"),
            "arxiv_id": row.get("arxiv_id"),
            "source_role": row.get("doc_type"),
            "source_file": row.get("source_file"),
            "source_artifact_id": row.get("raw_source_artifact_id"),
            "raw_file_sha256": raw_sha,
            "source_member_sha256": row.get("processed_source_sha256") or raw_sha,
            "preprocessing_artifact_ids": list(row.get("preprocessing_artifact_ids") or []),
            "source_content_sha256": row.get("source_content_sha256"),
            "excerpt_sha256": row.get("excerpt_sha256") or hashlib.sha256(excerpt.encode("utf-8")).hexdigest(),
            "locator": dict(row.get("locator") or {}),
            "excerpt": excerpt,
            "evidence_type": row.get("evidence_type"),
            "claim": row.get("claim"),
            "claim_assessments": list(row.get("claim_assessments") or []),
            "polarity": row.get("polarity") or "UNASSESSED",
            "study_design": row.get("study_design") or "NOT_ASSESSED",
            "applicability": row.get("method_applicability") or row.get("direct_applicability") or "NOT_ASSESSED",
            "limitations": list(row.get("limitations") or []),
            "uncertainties": list(row.get("uncertainties") or []),
            "conflict_group_id": row.get("conflict_group_id"),
            "requires_si": bool(row.get("requires_si")),
            "si_dependency_status": row.get("si_dependency_status"),
            "artifact_verification_status": (
                "VERIFIED" if row.get("raw_source_artifact_id") and raw_sha else "UNVERIFIED_NO_RAW_ARTIFACT"
            ),
        })
    raw_sha_values = [str(item.get("sha256")) for item in originals if item.get("sha256")]
    identity = {
        "schema_version": SCHEMA_VERSION,
        "doi": doi, "paper_record_id": paper_id,
        "publication_version": acquisition_record.get("publication_version"),
        "raw_sources": [
            {key: item.get(key) for key in (
                "role", "artifact_id", "sha256", "original_name", "format_id", "source_url",
            )}
            for item in originals
        ],
        "derived_artifacts": [
            {key: item.get(key) for key in ("artifact_id", "sha256", "role", "format_id", "relative_path")}
            for item in derived
        ],
        "evidence": [{key: item.get(key) for key in (
            "evidence_id", "raw_file_sha256", "source_content_sha256", "excerpt_sha256", "locator",
        )} for item in evidence],
        "parser_id": PARSER_ID, "parser_version": PARSER_VERSION,
        "parser_config_fingerprint": parser_config_fingerprint,
    }
    package_id = "LIT-EV-" + _canonical_sha(identity)[:20]
    return {
        "schema_version": SCHEMA_VERSION,
        "package_type": "PIPELINE_LITERATURE_EVIDENCE_PACKAGE",
        "package_id": package_id,
        "paper_identity": {
            "paper_record_id": paper_id, "doi": doi,
            "title": acquisition_record.get("title"),
            "authors": list(acquisition_record.get("authors") or []),
            "publication_year": acquisition_record.get("year"),
            "pmid": acquisition_record.get("pmid"),
            "pmcid": acquisition_record.get("pmcid"),
            "arxiv_id": acquisition_record.get("arxiv_id"),
            "publication_version": acquisition_record.get("publication_version"),
            "publication_status": acquisition_record.get("publication_status") or "NOT_ASSESSED",
            "correction_status": acquisition_record.get("correction_status") or "NOT_ASSESSED",
            "retraction_status": acquisition_record.get("retraction_status") or "NOT_ASSESSED",
        },
        "acquisition": {
            "status": acquisition_record.get("status"),
            "source_package_status": acquisition_record.get("source_package_status"),
            "si_dependency_status": acquisition_record.get("si_dependency_status"),
            "original_artifact_registration_status": acquisition_record.get("original_artifact_registration_status"),
            "raw_source_registration": [
                {
                    "role": item.get("role"), "status": item.get("status"),
                    "artifact_id": item.get("artifact_id"), "sha256": item.get("sha256"),
                    "file_extension": item.get("file_extension"),
                    "reason": item.get("reason"),
                }
                for item in registration.get("original_artifacts") or []
            ],
            "diagnostics": list(acquisition_record.get("diagnostics") or []),
        },
        "raw_sources": originals,
        "derived_artifacts": derived,
        "evidence": evidence,
        "processing": {
            "parser_id": PARSER_ID, "parser_version": PARSER_VERSION,
            "parser_config_fingerprint": parser_config_fingerprint,
            "source_package_id": acquisition_record.get("source_package_id"),
            "source_package_sha256": acquisition_record.get("source_package_sha256"),
            "raw_source_sha256s": sorted(raw_sha_values),
            "scientific_assessment": "UNASSESSED unless a separate trusted assessor has explicitly assessed an exact Evidence ID",
        },
    }


def persist_literature_evidence_package(
    package: Mapping[str, Any],
    *,
    data_analysis_api: Any,
    data_analysis_project_root: str | Path,
    format_id: str,
    run_id: str,
) -> dict[str, Any]:
    """Persist under data/derived, register with parent custody, then resolver-verify."""
    root = Path(data_analysis_project_root).expanduser().resolve(strict=True)
    parents = sorted({
        str(item.get("artifact_id"))
        for item in list(package.get("raw_sources") or []) + list(package.get("derived_artifacts") or [])
        if item.get("artifact_id") and item.get("verified", True)
    })
    if not parents:
        return {"status": "LOCAL_UNREGISTERED", "reason": "NO_VERIFIED_PARENT_ARTIFACTS", "artifact": None}
    package_id = str(package["package_id"])
    path = root / "data" / "derived" / "pipeline_literature" / "evidence_packages" / f"{package_id}.json"
    _atomic_immutable_json(path, package)
    local_sha = sha256_file(path)
    result = data_analysis_api.register_derived_artifact(
        str(root), str(path), source_artifact_ids=parents,
        format_id=format_id, source_class="other",
        parser_id="pipeline-literature-evidence-package", parser_version=SCHEMA_VERSION,
        provenance={
            "component": "Computation--pipeline", "artifact_role": "LITERATURE_EVIDENCE_PACKAGE",
            "project_run_id": run_id, "package_id": package_id,
            "package_schema_version": SCHEMA_VERSION,
            "source_artifact_ids": parents,
        },
        parse_status="parsed", parse_assurance="structurally_validated",
    )
    if not isinstance(result, Mapping) or not result.get("artifact_id") or str(result.get("sha256", "")).lower() != local_sha.lower():
        raise RuntimeError("Data_analysis Evidence Package registration response failed ID/SHA validation")
    resolved = Path(data_analysis_api.resolve_artifact_path(str(root), str(result["artifact_id"]))).resolve(strict=True)
    if sha256_file(resolved).lower() != local_sha.lower():
        raise RuntimeError("resolved Literature Evidence Package bytes do not match registered SHA-256")
    return {
        "status": "REGISTERED", "package_id": package_id,
        "artifact_id": str(result["artifact_id"]),
        "sha256": local_sha, "canonical_sha256": _canonical_sha(package),
        "path": str(path), "resolved_path": str(resolved),
        "parent_artifact_ids": parents,
        "source_system": "Mock:Data_analysis" if result.get("mock") else "Data_analysis",
        "mock": bool(result.get("mock") or str(result.get("artifact_id", "")).startswith("mock-")),
    }


def persist_dossier_artifact(
    dossier_path: str | Path,
    *,
    dossier_id: str,
    dossier_sha256: str,
    package_artifact_refs: Sequence[Mapping[str, Any]],
    raw_source_artifact_ids: Sequence[str],
    data_analysis_api: Any,
    data_analysis_project_root: str | Path,
    format_id: str,
    run_id: str,
) -> dict[str, Any]:
    """Register an immutable Dossier JSON as a derived Artifact of Literature evidence."""
    root = Path(data_analysis_project_root).expanduser().resolve(strict=True)
    source = Path(dossier_path).expanduser().resolve(strict=True)
    package_ids = [str(item.get("artifact_id")) for item in package_artifact_refs
                   if item.get("artifact_id") and item.get("status") == "REGISTERED"]
    parents = sorted(set(package_ids + [str(item) for item in raw_source_artifact_ids if item]))
    if not package_ids:
        return {"status": "LOCAL_UNREGISTERED", "reason": "NO_REGISTERED_LITERATURE_EVIDENCE_PACKAGE", "artifact": None}
    destination = (root / "data" / "derived" / "pipeline_literature" / "dossiers" /
                   dossier_id / f"{dossier_sha256}.json")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if sha256_file(destination) != sha256_file(source):
            raise FileExistsError("refusing to overwrite an existing Dossier derived file with different bytes")
    else:
        temporary = destination.with_name(destination.name + ".tmp-" + uuid.uuid4().hex[:8])
        shutil.copy2(source, temporary)
        if sha256_file(temporary) != sha256_file(source):
            temporary.unlink(missing_ok=True)
            raise RuntimeError("staged Dossier bytes differ from Pipeline canonical Dossier file")
        temporary.replace(destination)
    local_sha = sha256_file(destination)
    result = data_analysis_api.register_derived_artifact(
        str(root), str(destination), source_artifact_ids=parents,
        format_id=format_id, source_class="other",
        parser_id="pipeline-scientific-decision-dossier", parser_version=SCHEMA_VERSION,
        provenance={
            "component": "Computation--pipeline", "artifact_role": "SCIENTIFIC_DECISION_DOSSIER",
            "project_run_id": run_id, "dossier_id": dossier_id,
            "dossier_canonical_sha256": dossier_sha256,
            "literature_evidence_package_artifact_ids": package_ids,
            "parent_artifact_ids": parents,
        },
        parse_status="parsed", parse_assurance="structurally_validated",
    )
    if not isinstance(result, Mapping) or not result.get("artifact_id") or str(result.get("sha256", "")).lower() != local_sha.lower():
        raise RuntimeError("Data_analysis Dossier registration response failed ID/SHA validation")
    artifact_id = str(result["artifact_id"])
    resolved = Path(data_analysis_api.resolve_artifact_path(str(root), artifact_id)).resolve(strict=True)
    if sha256_file(resolved).lower() != local_sha.lower():
        raise RuntimeError("resolved Dossier Artifact bytes do not match registered SHA-256")
    return {
        "status": "REGISTERED", "artifact_id": artifact_id,
        "sha256": local_sha, "dossier_canonical_sha256": dossier_sha256,
        "path": str(destination), "resolved_path": str(resolved),
        "parent_artifact_ids": parents,
        "source_system": "Mock:Data_analysis" if result.get("mock") else "Data_analysis",
        "mock": bool(result.get("mock") or artifact_id.startswith("mock-")),
    }


__all__ = [
    "SCHEMA_VERSION", "build_literature_evidence_package",
    "persist_literature_evidence_package", "persist_dossier_artifact", "sha256_file",
]
