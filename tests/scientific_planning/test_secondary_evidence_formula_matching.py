"""Generic stoichiometric formula equivalence for secondary DOCX Evidence.

All fixtures use synthetic inorganic/coordination formulas. No project- or
system-specific chemical names are embedded in production code or here.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from pipeline_contracts.project_pipeline import ProjectPipeline
from pipeline_contracts.scientific_planning.secondary_document_evidence import (
    _formula_tokens,
    extract_claim_evidence_rows,
    validate_generated_evidence_row,
)

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
PROJECT_ID = "synthetic-formula-matching-project"
ARTIFACT_ID = "ART-0123456789ABCDEF"
SOURCE_ID = "secondary-formula-docx"
FIELD_PATH = "systems.synthetic-complex.cluster.shape"
FORMULA_FIELD_PATH = "systems.synthetic-complex.cluster.formula"
COMPOSITION = {"Fe": 2, "C": 28, "H": 20, "O": 20}
HILL_FORMULA = "C28H20Fe2O20"


def _write_docx(path: Path, text: str) -> None:
    document = (
        f'<w:document xmlns:w="{_W}"><w:body>'
        f'<w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'
        '<w:sectPr/></w:body></w:document>'
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", document)
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/></Types>',
        )


def _target(*, composition=None, formula_parameter=None) -> dict:
    parameters = {"shape": "octahedral"}
    if formula_parameter is not None:
        parameters["formula"] = formula_parameter
    return {
        "target_id": "target-synthetic-complex",
        "composition": deepcopy(COMPOSITION if composition is None else composition),
        "atom_count": 50,
        "parameters": parameters,
    }


def _extract(tmp_path: Path, text: str, *, target=None, field_path: str = FIELD_PATH) -> dict:
    path = tmp_path / "formula-plan.docx"
    _write_docx(path, text)
    return extract_claim_evidence_rows(
        path,
        artifact_id=ARTIFACT_ID,
        source_id=SOURCE_ID,
        source_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        source_uri=f"data-analysis://artifact/{ARTIFACT_ID}",
        target=target or _target(),
        field_path=field_path,
    )


def _supported_text(formula: str) -> str:
    return f"The synthetic complex {formula} adopts an octahedral arrangement."


@pytest.mark.parametrize("formula", [
    HILL_FORMULA,
    "Fe2C28H20O20",
    "[Fe2(C7H5O5)4]",
    "Fe₂C₂₈H₂₀O₂₀",
])
def test_equivalent_formula_orders_produce_validated_evidence_rows(tmp_path, formula):
    result = _extract(tmp_path, _supported_text(formula))
    assert result["target_binding"]["status"] == "SUPPORTED"
    assert result["target_binding"]["evidence_ids"]
    assert len(result["evidence_rows"]) == 1
    row = result["evidence_rows"][0]
    assert row["target_composition"] == HILL_FORMULA
    assert formula in row["source_text"]
    validate_generated_evidence_row(row, ARTIFACT_ID)


def test_nested_group_formulas_parse_exact_counts():
    counts = {
        token: parsed for _, _, token, parsed in _formula_tokens(
            "[Fe2(C7H5O5)4] and PtCl2(NH3)2 and Co(CO)4H and CH3COOH"
        )
    }
    assert counts["[Fe2(C7H5O5)4]"] == COMPOSITION
    assert counts["PtCl2(NH3)2"] == {"Pt": 1, "Cl": 2, "N": 2, "H": 6}
    assert counts["Co(CO)4H"] == {"Co": 1, "C": 4, "O": 4, "H": 1}
    assert counts["CH3COOH"] == {"C": 2, "H": 4, "O": 2}


def test_charge_suffix_and_unicode_subscripts_do_not_pollute_counts():
    tokens = {
        token: parsed for _, _, token, parsed in _formula_tokens(
            "[Fe2(C7H5O5)4]2+ [Fe2(C7H5O5)4]0 Fe₂C₂₈H₂₀O₂₀"
        )
    }
    assert tokens["[Fe2(C7H5O5)4]2+"] == COMPOSITION
    assert tokens["[Fe2(C7H5O5)4]0"] == COMPOSITION
    # Tokens are normalized to ASCII digits before parsing; the original
    # Unicode token remains intact in the generated Evidence excerpt.
    assert tokens["Fe2C28H20O20"] == COMPOSITION


def test_formula_field_path_accepts_stoichiometric_value_equivalence(tmp_path):
    target = _target(formula_parameter="Fe2C28H20O20")
    result = _extract(
        tmp_path, _supported_text("[Fe2(C7H5O5)4]"),
        target=target, field_path=FORMULA_FIELD_PATH,
    )
    assert result["target_binding"]["status"] == "SUPPORTED"
    assert result["target_binding"]["expected_value"] == "Fe2C28H20O20"
    row = result["evidence_rows"][0]
    assert "[Fe2(C7H5O5)4]" in row["source_text"]
    validate_generated_evidence_row(row, ARTIFACT_ID)


@pytest.mark.parametrize("formula", [
    "Fe2C28H18O20",
    "Co2C28H20O20",
    "[Fe2(C7H5O5)4",
    "Xx2",
])
def test_non_equivalent_or_malformed_formulas_are_fail_closed(tmp_path, formula):
    result = _extract(tmp_path, _supported_text(formula))
    assert result["target_binding"]["status"] == "SOURCE_EVIDENCE_MISSING"
    assert result["target_binding"]["evidence_ids"] == []
    assert result["evidence_rows"] == []


def test_negated_formula_does_not_produce_evidence(tmp_path):
    text = "The octahedral arrangement, excluding Fe2C28H20O20, is discussed here."
    result = _extract(tmp_path, text)
    assert result["target_binding"]["status"] == "SOURCE_EVIDENCE_MISSING"
    assert result["evidence_rows"] == []


def test_ordinary_english_words_do_not_fabricate_formula_matches(tmp_path):
    result = _extract(
        tmp_path,
        "The coordination cluster is notable; Co and In labels appear in prose only.",
    )
    assert result["target_binding"]["status"] == "SOURCE_EVIDENCE_MISSING"
    assert result["evidence_rows"] == []
    assert not _formula_tokens("coordination notable labels")


class _ArtifactAPI:
    def __init__(self, root: Path, path: Path, record: dict):
        self.root = root
        self.path = path
        self.record = record

    def read_artifact_record(self, project_root: str, artifact_id: str):
        assert Path(project_root).resolve() == self.root.resolve()
        return deepcopy(self.record)

    def resolve_artifact_path(self, project_root: str, artifact_id: str):
        assert Path(project_root).resolve() == self.root.resolve()
        return str(self.path)


def _document_run(tmp_path: Path, text: str) -> dict:
    data_root = tmp_path / "data-analysis"
    artifact_path = data_root / "original_received" / "formula-plan.docx"
    _write_docx(artifact_path, text)
    record = {
        "schema_version": "1.0.0",
        "artifact_id": ARTIFACT_ID,
        "custody_class": "original_as_received",
        "source_class": "literature_document",
        "original_name": artifact_path.name,
        "stored_relative_path": "original_received/formula-plan.docx",
        "size_bytes": artifact_path.stat().st_size,
        "sha256": hashlib.sha256(artifact_path.read_bytes()).hexdigest(),
        "parse_status": "parsed",
        "quality_status": "not_assessed",
        "analysis_eligibility": "not_assessed",
        "use_status": "undecided",
    }
    manifest = {
        "schema_version": "1.0.0",
        "project": {"project_id": PROJECT_ID, "source_format": "docx"},
        "source_document": {
            "source_type": "document", "file_name": "source.docx",
            "sha256": "0" * 64, "size_bytes": 0,
        },
        "evidence": [], "evidence_sources": [],
        "systems": {
            "synthetic-complex": {
                "name": "Synthetic coordination complex",
                "model_type": "COORDINATION_COMPLEX",
                "formula": HILL_FORMULA,
                "composition": deepcopy(COMPOSITION),
                "atom_count": 50,
                "parameters": {"shape": "octahedral"},
            }
        },
        "diagnostics": [], "unresolved_definitions": [],
    }
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    run_id = pipeline.lifecycle.create(PROJECT_ID, manifest)
    run_root = pipeline._run_root(run_id)
    source_path = run_root / "source" / "source.docx"
    _write_docx(source_path, "Resolved-manifest primary source document.")
    source_sha = hashlib.sha256(source_path.read_bytes()).hexdigest()
    manifest["source_document"]["sha256"] = source_sha
    manifest["source_document"]["size_bytes"] = source_path.stat().st_size
    pipeline.lifecycle.update_manifest(run_id, manifest)
    manifest_bytes = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, indent=2,
    ).encode("utf-8") + b"\n"
    (run_root / "manifest.json").write_bytes(manifest_bytes)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    profile_path = run_root / "source" / "project_profile.json"
    profile_path.write_text(
        json.dumps({"project_id": PROJECT_ID, "systems": {}}, sort_keys=True),
        encoding="utf-8",
    )
    pipeline.lifecycle.transition(
        run_id, "DOCX_INGEST", "COMPLETED",
        outputs={
            "source_docx": str(source_path), "source_sha256": source_sha,
            "manifest_path": str(run_root / "manifest.json"),
            "project_profile_path": str(profile_path),
            "project_profile_sha256": hashlib.sha256(profile_path.read_bytes()).hexdigest(),
        },
    )
    pipeline.lifecycle.transition(
        run_id, "PLAN_COMPILE", "COMPLETED",
        outputs={"manifest_path": str(run_root / "manifest.json"), "manifest_sha256": manifest_sha},
    )
    pipeline.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "RUNNING", outputs={})
    inventory = pipeline.build_structure_inventory(run_id)
    target_id = inventory["inventory"]["targets"][0]["target_id"]
    return {
        "pipeline": pipeline, "run_id": run_id, "run_root": run_root,
        "manifest": manifest, "manifest_sha": manifest_sha,
        "data_root": data_root,
        "api": _ArtifactAPI(data_root, artifact_path, record),
        "target_id": target_id,
    }


def test_resolved_manifest_binding_accepts_non_hill_formula(tmp_path):
    context = _document_run(tmp_path, _supported_text("[Fe2(C7H5O5)4]"))
    pipeline = context["pipeline"]
    try:
        result = pipeline.bind_secondary_evidence_sources(
            context["run_id"],
            [{
                "source_id": SOURCE_ID, "source_type": "document",
                "artifact_id": ARTIFACT_ID, "evidence_ids": [],
                "claim_bindings": [{
                    "target_id": context["target_id"], "field_path": FIELD_PATH,
                }],
            }],
            expected_manifest_sha256=context["manifest_sha"],
            data_analysis_api=context["api"],
            data_analysis_project_root=context["data_root"],
        )
        assert result["status"] == "SECONDARY_EVIDENCE_BOUND"
        assert result["supported_claim_count"] >= 1
        assert result["evidence_ref_count"] >= 1
        assert result["missing_claim_count"] == 0
    finally:
        pipeline.close()


def test_resolved_manifest_binding_rejects_non_equivalent_formula(tmp_path):
    context = _document_run(tmp_path, _supported_text("Fe2C28H18O20"))
    pipeline = context["pipeline"]
    try:
        result = pipeline.bind_secondary_evidence_sources(
            context["run_id"],
            [{
                "source_id": SOURCE_ID, "source_type": "document",
                "artifact_id": ARTIFACT_ID, "evidence_ids": [],
                "claim_bindings": [{
                    "target_id": context["target_id"], "field_path": FIELD_PATH,
                }],
            }],
            expected_manifest_sha256=context["manifest_sha"],
            data_analysis_api=context["api"],
            data_analysis_project_root=context["data_root"],
        )
        assert result["supported_claim_count"] == 0
        assert result["evidence_ref_count"] == 0
        assert result["missing_claim_count"] == 1
    finally:
        pipeline.close()
