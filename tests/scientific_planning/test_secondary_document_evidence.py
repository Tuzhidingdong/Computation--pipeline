"""Synthetic-only tests for custody-aware secondary DOCX/PDF Evidence parsing."""
from __future__ import annotations

import hashlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from pipeline_contracts.scientific_planning.secondary_document_evidence import (
    extract_claim_evidence_rows,
    validate_generated_evidence_row,
)


_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _paragraph(text: str) -> str:
    return f'<w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def _cell(text: str) -> str:
    return f'<w:tc>{_paragraph(text)}</w:tc>'


def _write_docx(path: Path, paragraphs: list[str], table_rows: list[list[str]] | None = None) -> None:
    body = "".join(_paragraph(item) for item in paragraphs)
    for row in table_rows or []:
        body += "<w:tbl><w:tr>" + "".join(_cell(item) for item in row) + "</w:tr></w:tbl>"
    document = (
        f'<w:document xmlns:w="{_W}"><w:body>{body}'
        '<w:sectPr/></w:body></w:document>'
    )
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", document)
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/></Types>',
        )


def _target() -> dict:
    return {
        "target_id": "target-cu13",
        "composition": {"Cu": 13},
        "atom_count": 13,
        "parameters": {"shape": "icosahedron"},
    }


def _extract(path: Path, *, field_path: str = "systems.Cu-20.cluster.shape") -> dict:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return extract_claim_evidence_rows(
        path,
        artifact_id="ART-0123456789ABCDEF",
        source_id="secondary-docx",
        source_sha256=digest,
        source_uri="data-analysis://artifact/ART-0123456789ABCDEF",
        target=_target(),
        field_path=field_path,
    )


def test_docx_rows_use_real_paragraph_and_table_locators_and_claim_specific_ids(tmp_path):
    path = tmp_path / "plan.docx"
    _write_docx(
        path,
        [
            "A Cu13 finite cluster adopts an icosahedral motif.",
            "The Cu13 cluster is not icosahedral.",
            "A Cu13 cluster adopts an octahedral motif.",
        ],
        [["The Cu13 cluster adopts an icosahedron geometry."]],
    )
    result = _extract(path)
    rows = result["evidence_rows"]

    assert result["target_binding"]["status"] == "SUPPORTED"
    assert len(rows) == 2
    assert [row["source"] for row in rows] == [
        {"part": "word/document.xml", "paragraph": 1},
        {"part": "word/document.xml", "table": 1, "row": 1, "column": 1},
    ]
    assert all(row["source_id"] == "secondary-docx" for row in rows)
    assert all(row["source_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest() for row in rows)
    assert all(row["target_id"] == "target-cu13" for row in rows)
    assert len({row["evidence_id"] for row in rows}) == 2
    for row in rows:
        validate_generated_evidence_row(row, "ART-0123456789ABCDEF")

    # Same physical Artifact and locator, but another target claim, is not the
    # same Evidence identity; historical docx-art-* IDs are never aliased.
    other_target = {**_target(), "target_id": "target-cu13-other"}
    other = extract_claim_evidence_rows(
        path,
        artifact_id="ART-0123456789ABCDEF",
        source_id="secondary-docx",
        source_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        source_uri="data-analysis://artifact/ART-0123456789ABCDEF",
        target=other_target,
        field_path="systems.Cu-20.cluster.shape",
    )
    assert rows[0]["evidence_id"] != other["evidence_rows"][0]["evidence_id"]
    assert not rows[0]["evidence_id"].startswith("docx-art-")


def test_docx_paragraph_17_without_claim_support_stays_missing(tmp_path):
    path = tmp_path / "no-shape.docx"
    paragraphs = [""] * 16 + ["Cu13 source document section heading."]
    _write_docx(path, paragraphs)
    result = _extract(path)

    assert result["target_binding"]["status"] == "SOURCE_EVIDENCE_MISSING"
    assert result["target_binding"]["evidence_ids"] == []
    assert result["target_binding"]["reason"].startswith("No parser-derived")
    assert result["evidence_rows"] == []


def test_parser_rejects_bytes_that_do_not_match_custody_sha(tmp_path):
    path = tmp_path / "plan.docx"
    _write_docx(path, ["Cu13 adopts an icosahedral motif."])
    with pytest.raises(ValueError, match="custody-verified Artifact SHA-256"):
        extract_claim_evidence_rows(
            path,
            artifact_id="ART-0123456789ABCDEF",
            source_id="secondary-docx",
            source_sha256="0" * 64,
            source_uri="data-analysis://artifact/ART-0123456789ABCDEF",
            target=_target(),
            field_path="systems.Cu-20.cluster.shape",
        )


def test_pdf_rows_use_real_page_locator_and_do_not_bind_unrelated_pages(tmp_path):
    fitz = pytest.importorskip("fitz")
    path = tmp_path / "plan.pdf"
    document = fitz.open()
    first = document.new_page()
    first.insert_text((72, 72), "The Cu13 cluster adopts an icosahedral geometry.")
    second = document.new_page()
    second.insert_text((72, 72), "An unrelated experimental method section.")
    document.save(path)
    document.close()

    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    result = extract_claim_evidence_rows(
        path,
        artifact_id="ART-FEDCBA9876543210",
        source_id="secondary-pdf",
        source_sha256=digest,
        source_uri="data-analysis://artifact/ART-FEDCBA9876543210",
        target=_target(),
        field_path="systems.Cu-20.cluster.shape",
    )
    assert result["target_binding"]["status"] == "SUPPORTED"
    assert len(result["evidence_rows"]) == 1
    assert result["evidence_rows"][0]["source"] == {"page": 1}
    assert result["evidence_rows"][0]["source_uri"] == "data-analysis://artifact/ART-FEDCBA9876543210"
    validate_generated_evidence_row(result["evidence_rows"][0], "ART-FEDCBA9876543210")


def test_pdf_without_exact_target_claim_does_not_emit_a_page_ref(tmp_path):
    fitz = pytest.importorskip("fitz")
    path = tmp_path / "unrelated.pdf"
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "Cu13 clusters are discussed, but no geometry is specified.")
    document.save(path)
    document.close()

    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    result = extract_claim_evidence_rows(
        path,
        artifact_id="ART-FEDCBA9876543210",
        source_id="secondary-pdf",
        source_sha256=digest,
        source_uri="data-analysis://artifact/ART-FEDCBA9876543210",
        target=_target(),
        field_path="systems.Cu-20.cluster.shape",
    )
    assert result["target_binding"]["status"] == "SOURCE_EVIDENCE_MISSING"
    assert result["evidence_rows"] == []
