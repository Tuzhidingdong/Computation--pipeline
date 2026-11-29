from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import zipfile

import pymupdf
import pytest

from pipeline_contracts.integrations.data_analysis import (
    EXPECTED_DATA_ANALYSIS_COMMIT, build_data_analysis_integration,
  )
from pipeline_contracts.literature_acquisition.literature_evidence import (
    persist_dossier_artifact,
    persist_literature_evidence_package,
    build_literature_evidence_package,
)
from pipeline_contracts.project_lifecycle import ProjectLifecycle
from pipeline_contracts.workflow import WorkflowStore


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_pdf(path: Path, label: str) -> Path:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), label)
    document.save(path)
    document.close()
    return path


def _register_original(api, project_root: Path, path: Path, role: str, doi: str) -> dict:
    before = _sha(path)
    manifest = api.register_inputs(
        str(project_root), str(path),
        source_class="literature_document",
        received_from=f"DOI={doi}; role={role}; source_url=https://doi.org/{doi}",
    )
    assert manifest["registered_count"] == 1
    assert len(manifest["artifact_ids"]) == 1
    artifact_id = manifest["artifact_ids"][0]
    resolved = api.resolve_artifact_path(str(project_root), artifact_id)
    assert resolved.is_file()
    assert _sha(resolved) == before
    return {
        "status": "REGISTERED", "role": role, "artifact_id": artifact_id,
        "sha256": before, "original_name": path.name, "format_id": path.suffix.lstrip("."),
        "source_url": f"https://doi.org/{doi}", "verified": True, "mock": False,
    }


def test_pr11_real_data_analysis_artifact_and_literature_evidence_chain(tmp_path):
    source_root = os.environ.get("PIPELINE_DATA_ANALYSIS_SOURCE_ROOT")
    if not source_root:
        pytest.skip("requires local Data_analysis checkout at pinned PR #11 commit")
    project_root = tmp_path / "data-analysis-project"
    project_root.mkdir()
    run_root = tmp_path / "pipeline-run"
    run_root.mkdir()
    integration = build_data_analysis_integration(
        run_root, run_root, source_root=source_root,
        data_analysis_project_root=project_root,
    )
    api = integration["data_analysis_api"]
    assert integration["data_analysis_integration"]["api_commit"] == (
        EXPECTED_DATA_ANALYSIS_COMMIT
    )
    assert Path(integration["data_analysis_integration"]["module_origins"]["data_analysis.register"]).is_relative_to(
        Path(source_root).resolve() / "src"
    )

    incoming = tmp_path / "incoming"
    incoming.mkdir()
    doi = "10.1000/synthetic-literature-e2e"
    main = _make_pdf(incoming / "main.pdf", "Synthetic MAIN source")
    si_pdf = _make_pdf(incoming / "si-member.pdf", "Synthetic SI member")
    si_zip = incoming / "si.zip"
    with zipfile.ZipFile(si_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(si_pdf, "supporting-information/si-member.pdf")

    main_artifact = _register_original(api, project_root, main, "MAIN", doi)
    si_artifact = _register_original(api, project_root, si_zip, "SI_ARCHIVE", doi)
    assert main_artifact["sha256"] == _sha(main)
    assert si_artifact["sha256"] == _sha(si_zip)

    parent_ids = [main_artifact["artifact_id"], si_artifact["artifact_id"]]
    derived_root = project_root / "data" / "derived" / "pipeline_literature" / "synthetic-e2e"
    derived_root.mkdir(parents=True)
    derived_path = derived_root / "main_analysis.md"
    derived_path.write_text("# Synthetic extracted MAIN text\\n", encoding="utf-8")
    derived_sha = _sha(derived_path)
    derived_result = api.register_derived_artifact(
        str(project_root), str(derived_path), source_artifact_ids=[main_artifact["artifact_id"]],
        format_id="markdown", source_class="other",
        parser_id="pipeline-literature-source-preprocessor", parser_version="1.0.0",
        provenance={"doi": doi, "role": "MAIN_ANALYSIS", "operation_version": "test-v1"},
        parse_status="parsed", parse_assurance="structurally_validated",
    )
    assert derived_result["sha256"] == derived_sha
    derived_id = derived_result["artifact_id"]
    resolved_derived = api.resolve_artifact_path(str(project_root), derived_id)
    assert _sha(resolved_derived) == derived_sha
    derived_record = json.loads(
        (project_root / "registry" / "artifacts" / f"{derived_id}.json").read_text(encoding="utf-8")
    )
    assert derived_record["parent_artifact_ids"] == [main_artifact["artifact_id"]]
    main_registry_record = json.loads(
        (project_root / "registry" / "artifacts" / f"{main_artifact['artifact_id']}.json").read_text(encoding="utf-8")
    )
    assert main_registry_record["source_class"] == "literature_document"
    assert main_registry_record["sha256"] == main_artifact["sha256"]
    assert "role=MAIN" in main_registry_record["received_from"]
    assert f"DOI={doi}" in main_registry_record["received_from"]
    si_registry_record = json.loads(
        (project_root / "registry" / "artifacts" / f"{si_artifact['artifact_id']}.json").read_text(encoding="utf-8")
    )
    assert si_registry_record["source_class"] == "literature_document"
    assert si_registry_record["sha256"] == si_artifact["sha256"]
    assert "role=SI_ARCHIVE" in si_registry_record["received_from"]

    # A ZIP-extracted SI member is a derived Artifact of the original ZIP,
    # not a second unrelated raw intake.
    si_member_copy = derived_root / "source_si_unpacked" / "si-member.pdf"
    si_member_copy.parent.mkdir(parents=True)
    si_member_copy.write_bytes(si_pdf.read_bytes())
    si_member_sha = _sha(si_member_copy)
    si_member_result = api.register_derived_artifact(
        str(project_root), str(si_member_copy),
        source_artifact_ids=[si_artifact["artifact_id"]],
        format_id="pdf_document", source_class="other",
        parser_id="pipeline-literature-zip-member-extractor", parser_version="1.0.0",
        provenance={"doi": doi, "role": "SI_ARCHIVE_MEMBER", "archive_artifact_id": si_artifact["artifact_id"]},
        parse_status="parsed", parse_assurance="structurally_validated",
    )
    si_member_id = si_member_result["artifact_id"]
    assert si_member_result["sha256"] == si_member_sha
    assert _sha(api.resolve_artifact_path(str(project_root), si_member_id)) == si_member_sha
    si_member_record = json.loads(
        (project_root / "registry" / "artifacts" / f"{si_member_id}.json").read_text(encoding="utf-8")
    )
    assert si_member_record["parent_artifact_ids"] == [si_artifact["artifact_id"]]

    acquisition_record = {
        "doi": doi, "record_id": "synthetic-paper-record", "title": "Synthetic source paper",
        "year": 2026, "publication_version": "publisher-version-1",
        "publication_status": "NOT_ASSESSED", "correction_status": "NOT_ASSESSED",
        "retraction_status": "NOT_ASSESSED", "status": "FULL_TEXT_PLUS_SI",
        "registration": {
            "status": "REGISTERED",
            "original_artifacts": [main_artifact, si_artifact],
            "artifacts": [
                {
                    "artifact_id": derived_id, "sha256": derived_sha, "role": "main_analysis.md",
                    "format_id": "markdown", "relative_path": "main_analysis.md",
                    "parent_artifact_ids": [main_artifact["artifact_id"]], "verified": True, "mock": False,
                },
                {
                    "artifact_id": si_member_id, "sha256": si_member_sha, "role": "source_si_unpacked/si-member.pdf",
                    "format_id": "pdf_document", "relative_path": "source_si_unpacked/si-member.pdf",
                    "parent_artifact_ids": [si_artifact["artifact_id"]], "verified": True, "mock": False,
                },
            ],
        },
    }
    evidence_row = {
        "evidence_id": "synthetic-evidence-page-1",
        "paper_record_id": "synthetic-paper-record",
        "doi": doi, "doc_type": "MAIN", "source_file": "main.pdf",
        "raw_source_artifact_id": main_artifact["artifact_id"],
        "raw_file_sha256": main_artifact["sha256"],
        "source_content_sha256": hashlib.sha256(b"normalized text").hexdigest(),
        "excerpt": "Synthetic excerpt from MAIN page 1.",
        "excerpt_sha256": hashlib.sha256(b"Synthetic excerpt from MAIN page 1.").hexdigest(),
        "locator": {"kind": "page", "value": "MAIN page 1"},
        "polarity": "UNASSESSED", "study_design": "NOT_ASSESSED",
        "method_applicability": "NOT_ASSESSED", "limitations": ["Synthetic test only"],
        "preprocessing_artifact_ids": [derived_id],
    }
    package = build_literature_evidence_package(acquisition_record, [evidence_row])
    import jsonschema
    schema_path = (
        Path(__file__).resolve().parents[2]
        / "pipeline_contracts" / "literature_acquisition" / "schemas"
        / "literature_evidence_package.schema.json"
    )
    jsonschema.validate(
        package, json.loads(schema_path.read_text(encoding="utf-8"))
    )
    package_ref = persist_literature_evidence_package(
        package, data_analysis_api=api, data_analysis_project_root=project_root,
        format_id="json_records", run_id="synthetic-project-run",
    )
    assert package_ref["status"] == "REGISTERED"
    assert package_ref["package_id"] == package["package_id"]
    assert package_ref["sha256"] == _sha(Path(package_ref["resolved_path"]))
    package_record = json.loads(
        (project_root / "registry" / "artifacts" / f"{package_ref['artifact_id']}.json").read_text(encoding="utf-8")
    )
    assert set(parent_ids + [derived_id, si_member_id]).issubset(set(package_record["parent_artifact_ids"]))

    dossier_body = {
        "schema_version": "1.0", "dossier_id": "synthetic-dossier",
        "literature_evidence_packages": [{
            "package_id": package_ref["package_id"], "artifact_id": package_ref["artifact_id"],
            "sha256": package_ref["sha256"],
        }],
    }
    dossier_canonical_sha = hashlib.sha256(
        json.dumps(dossier_body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    dossier = {**dossier_body, "dossier_sha256": dossier_canonical_sha}
    dossier_path = tmp_path / "decision_dossier.json"
    dossier_path.write_text(json.dumps(dossier, sort_keys=True, indent=2) + "\\n", encoding="utf-8")
    dossier_ref = persist_dossier_artifact(
        dossier_path, dossier_id=dossier["dossier_id"],
        dossier_sha256=dossier["dossier_sha256"],
        package_artifact_refs=[package_ref],
        raw_source_artifact_ids=parent_ids,
        data_analysis_api=api, data_analysis_project_root=project_root,
        format_id="json", run_id="synthetic-project-run",
    )
    assert dossier_ref["status"] == "REGISTERED"
    assert dossier_ref["sha256"] == _sha(Path(dossier_ref["resolved_path"]))
    assert dossier_ref["sha256"] != dossier_ref["dossier_canonical_sha256"]
    dossier_record = json.loads(
        (project_root / "registry" / "artifacts" / f"{dossier_ref['artifact_id']}.json").read_text(encoding="utf-8")
    )
    assert package_ref["artifact_id"] in dossier_record["parent_artifact_ids"]
    assert set(parent_ids).issubset(set(dossier_record["parent_artifact_ids"]))

    store = WorkflowStore(tmp_path / ".pipeline" / "workflow.sqlite")
    try:
        lifecycle = ProjectLifecycle(store)
        project_run_id = lifecycle.create("synthetic-project", {})
        metadata = {
            "dossier_canonical_sha256": dossier["dossier_sha256"],
            "dossier_file_sha256": dossier_ref["sha256"],
            "dossier_artifact": dossier_ref,
            "literature_evidence_packages": [package_ref],
            "raw_source_artifact_ids": parent_ids,
        }
        lifecycle.persist_research_dossier(
            project_run_id, dossier["dossier_id"], dossier["dossier_sha256"],
            str(dossier_path), str(tmp_path / "decision_dossier.md"), metadata,
        )
        persisted = lifecycle.latest_research_dossier(project_run_id)
        assert persisted["metadata"]["dossier_artifact"]["artifact_id"] == dossier_ref["artifact_id"]
        assert persisted["metadata"]["dossier_artifact"]["sha256"] == dossier_ref["sha256"]
        assert persisted["metadata"]["literature_evidence_packages"][0]["artifact_id"] == package_ref["artifact_id"]
        assert persisted["metadata"]["raw_source_artifact_ids"] == parent_ids
    finally:
        store.close()

    # The public API must reject files outside data/derived and unregistered parents.
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="data/derived"):
        api.register_derived_artifact(
            str(project_root), str(outside), source_artifact_ids=parent_ids,
            format_id="json", source_class="other",
        )
    with pytest.raises(Exception):
        api.register_derived_artifact(
            str(project_root), str(derived_path), source_artifact_ids=["NOT-REGISTERED"],
            format_id="markdown", source_class="other",
        )

    # A resolver read detects post-registration file corruption.
    preserved = resolved_derived.read_bytes()
    resolved_derived.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        api.resolve_artifact_path(str(project_root), derived_id)
    resolved_derived.write_bytes(preserved)

    # Exact duplicate inputs retain exact bytes and receive a separate, auditable Artifact.
    duplicate = _register_original(api, project_root, main, "MAIN", doi)
    assert duplicate["artifact_id"] != main_artifact["artifact_id"]
    assert duplicate["sha256"] == main_artifact["sha256"]
