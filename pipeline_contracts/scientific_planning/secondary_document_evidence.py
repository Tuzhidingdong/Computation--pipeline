"""Custody-aware DOCX/PDF block parsing and conservative claim matching.

The module produces Evidence rows only when the exact target value and its
composition context occur in the same parser-derived block/page. It is
intentionally lexical and fail-closed: it does not infer semantic support.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping

from pipeline_contracts.plan_compiler.docx_reader import read_frozen_docx


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _target_formula(target: Mapping[str, Any]) -> str | None:
    composition = target.get("composition")
    if not isinstance(composition, Mapping) or not composition:
        return None
    pieces: list[str] = []
    # Hill order is stable and sufficient for the explicit composition context
    # used here; no formula is invented when element counts are malformed.
    keys = list(composition)
    if "C" in keys:
        keys = ["C"] + (["H"] if "H" in keys else []) + sorted(
            key for key in keys if key not in {"C", "H"}
        )
    else:
        keys = sorted(keys)
    for element in keys:
        count = composition[element]
        if (
            not isinstance(element, str)
            or not re.fullmatch(r"[A-Z][a-z]?", element)
            or isinstance(count, bool)
            or not isinstance(count, int)
            or count <= 0
        ):
            return None
        pieces.append(element + (str(count) if count != 1 else ""))
    return "".join(pieces) or None


def _target_value(target: Mapping[str, Any], field_path: str) -> str | None:
    leaf = field_path.rsplit(".", 1)[-1]
    parameters = target.get("parameters")
    value = parameters.get(leaf) if isinstance(parameters, Mapping) else None
    if value is None:
        value = target.get(leaf)
    if value is None and leaf in {"formula", "composition"}:
        value = _target_formula(target)
    if value is None and leaf in {"atom_count", "cluster_atom_count"}:
        value = target.get("atom_count")
    if isinstance(value, bool) or value is None or isinstance(value, (dict, list)):
        return None
    return str(value).strip() or None


def evidence_id_for(
    artifact_id: str, source: Mapping[str, Any], *,
    target_id: str, field_path: str,
) -> str:
    """Stable Artifact/locator/target/claim identity; never aliases legacy IDs."""
    locator = {
        key: source[key] for key in ("part", "paragraph", "table", "row", "column", "page")
        if key in source
    }
    digest = _sha256_text(_canonical({
        "artifact_id": artifact_id,
        "locator": locator,
        "target_id": target_id,
        "field_path": field_path,
    }))
    return f"secondary-{artifact_id[4:].lower()}-{digest[:20]}"


def _terms(value: str, *, field_path: str) -> tuple[str, ...]:
    normalized = value.strip()
    # _contains() applies accepted grammatical variants as alternatives.
    # Keep one canonical term so the parser does not require both variants.
    return (normalized,)


def _contains(text: str, term: str) -> bool:
    alternatives = {
        "icosahedron": ("icosahedron", "icosahedral"),
        "icosahedral": ("icosahedron", "icosahedral"),
        "octahedron": ("octahedron", "octahedral"),
        "octahedral": ("octahedron", "octahedral"),
        "tetrahedron": ("tetrahedron", "tetrahedral"),
        "tetrahedral": ("tetrahedron", "tetrahedral"),
    }.get(term.casefold(), (term,))
    pattern = r"(?<![a-z0-9])(?:" + "|".join(
        re.escape(item.casefold()) for item in alternatives
    ) + r")(?![a-z0-9])"
    return bool(re.search(pattern, text.casefold()))


def _is_negated(text: str, term: str) -> bool:
    folded = text.casefold()
    alternatives = {
        "icosahedron": ("icosahedron", "icosahedral"),
        "icosahedral": ("icosahedron", "icosahedral"),
        "octahedron": ("octahedron", "octahedral"),
        "octahedral": ("octahedron", "octahedral"),
        "tetrahedron": ("tetrahedron", "tetrahedral"),
        "tetrahedral": ("tetrahedron", "tetrahedral"),
    }.get(term.casefold(), (term,))
    pattern = r"(?<![a-z0-9])(?:" + "|".join(
        re.escape(item.casefold()) for item in alternatives
    ) + r")(?![a-z0-9])"
    for match in re.finditer(pattern, folded):
        prefix = folded[max(0, match.start() - 72):match.start()]
        if re.search(
            r"\b(?:not|never|without|no|isn't|doesn't|does not|is not|lack(?:s|ed|ing)?)\b"
            r"[^.!?;\n]{0,48}$",
            prefix,
        ):
            return True
    return False


def _excerpt(text: str, terms: tuple[str, ...], limit: int = 20000) -> str:
    """Retain deterministic windows around every required support term."""
    if len(text) <= limit:
        return text
    folded = text.casefold()
    windows: list[tuple[int, int]] = []
    for term in terms:
        alternatives = {
            "icosahedron": ("icosahedron", "icosahedral"),
            "icosahedral": ("icosahedron", "icosahedral"),
            "octahedron": ("octahedron", "octahedral"),
            "octahedral": ("octahedron", "octahedral"),
            "tetrahedron": ("tetrahedron", "tetrahedral"),
            "tetrahedral": ("tetrahedron", "tetrahedral"),
        }.get(term.casefold(), (term,))
        for alternative in alternatives:
            for match in re.finditer(re.escape(alternative.casefold()), folded):
                windows.append((
                    max(0, match.start() - 700),
                    min(len(text), match.end() + 700),
                ))
    if not windows:
        return text[:limit]
    merged: list[list[int]] = []
    for start, end in sorted(windows):
        if merged and start <= merged[-1][1] + 120:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    chunks: list[str] = []
    remaining = limit
    for start, end in merged:
        if remaining <= 0:
            break
        piece = text[start:end]
        if len(piece) > remaining:
            # A single dense text window is clipped only after preserving its start.
            piece = piece[:remaining]
        chunks.append(piece)
        remaining -= len(piece)
    excerpt = "\n[… omitted parsed block text …]\n".join(chunks)
    if not all(_contains(excerpt, term) for term in terms):
        raise ValueError("could not retain every required claim term in the bounded Evidence excerpt")
    return excerpt


def _parsed_blocks(path: Path) -> tuple[list[dict], str, str]:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        blocks = read_frozen_docx(path)
        result = []
        for block in blocks:
            location = dict(block.location)
            if not location:
                continue
            result.append({
                "kind": block.kind,
                "text": block.text,
                "source": location,
            })
        return result, "pipeline.plan_compiler.docx_reader", "1.0.0"
    if suffix == ".pdf":
        try:
            import fitz
        except ImportError as exc:
            raise RuntimeError(
                "PDF evidence parsing requires PyMuPDF; install requirements-literature-acquisition.txt"
            ) from exc
        document = fitz.open(str(path))
        try:
            result = []
            for index, page in enumerate(document, start=1):
                result.append({
                    "kind": "page",
                    "text": page.get_text("text", sort=True) or "",
                    "source": {"page": index},
                })
            version = str(getattr(fitz, "VersionBind", "unknown"))
            return result, "PyMuPDF", version
        finally:
            document.close()
    raise ValueError("secondary Evidence parser accepts only .docx and .pdf")


def extract_claim_evidence_rows(
    path: str | Path,
    *,
    artifact_id: str,
    source_id: str,
    source_sha256: str,
    source_uri: str,
    target: Mapping[str, Any],
    field_path: str,
) -> dict:
    """Extract only parser blocks that lexically support one exact Inventory field.

    The target value and composition are read from the current same-Run Inventory;
    callers cannot supply or override them. A row is emitted only when both the
    field value and, when available, the target composition occur in the same
    paragraph/table cell/PDF page and the value is not locally negated.
    """
    artifact_path = Path(path).expanduser().resolve(strict=True)
    if not isinstance(artifact_id, str) or not re.fullmatch(r"ART-[A-F0-9]{16}", artifact_id):
        raise ValueError("secondary Evidence requires an official Artifact ID")
    if not isinstance(source_id, str) or not source_id.strip():
        raise ValueError("secondary Evidence requires a source_id")
    if not re.fullmatch(r"[0-9a-f]{64}", str(source_sha256).lower()):
        raise ValueError("secondary Evidence source SHA-256 is invalid")
    if source_uri != f"data-analysis://artifact/{artifact_id}":
        raise ValueError("secondary Evidence source URI does not match its Artifact ID")
    actual_sha = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
    if actual_sha != str(source_sha256).lower():
        raise ValueError("secondary Evidence parser bytes do not match the custody-verified Artifact SHA-256")
    if not isinstance(field_path, str) or not field_path.strip():
        raise ValueError("secondary Evidence claim field_path is required")
    target_id = target.get("target_id")
    if not isinstance(target_id, str) or not target_id:
        raise ValueError("secondary Evidence target must have a stable target_id")

    expected_value = _target_value(target, field_path)
    formula = _target_formula(target)
    binding = {
        "target_id": target_id,
        "field_path": field_path.strip(),
        "expected_value": expected_value,
        "target_composition": formula,
        "artifact_id": artifact_id,
        "source_id": source_id,
        "status": "SOURCE_EVIDENCE_MISSING",
        "evidence_ids": [],
    }
    if not expected_value:
        binding["reason"] = "TARGET_CLAIM_VALUE_UNAVAILABLE"
        return {"target_binding": binding, "evidence_rows": []}

    value_terms = _terms(expected_value, field_path=field_path)
    required_terms = value_terms + ((formula,) if formula else ())
    blocks, parser_id, parser_version = _parsed_blocks(artifact_path)
    evidence_rows: list[dict] = []
    seen_ids: set[str] = set()
    for block in blocks:
        text = str(block.get("text") or "")
        if not text.strip() or not all(_contains(text, term) for term in required_terms):
            continue
        if any(_is_negated(text, term) for term in value_terms):
            continue
        source = dict(block["source"])
        evidence_id = evidence_id_for(
            artifact_id, source, target_id=target_id, field_path=field_path.strip(),
        )
        if evidence_id in seen_ids:
            continue
        seen_ids.add(evidence_id)
        excerpt = _excerpt(text, required_terms)
        evidence_rows.append({
            "evidence_id": evidence_id,
            "source_id": source_id,
            "source_type": "document",
            "source_sha256": str(source_sha256).lower(),
            "source_uri": source_uri,
            "source": source,
            "text": excerpt,
            "source_text": excerpt,
            "content_sha256": _sha256_text(text),
            "excerpt_sha256": _sha256_text(excerpt),
            "parser_id": parser_id,
            "parser_version": parser_version,
            "evidence_type": "SECONDARY_DOCUMENT_CLAIM_SUPPORT",
            "support_status": "EXACT_VALUE_AND_COMPOSITION_TERMS_PRESENT",
            "target_id": target_id,
            "claim_field_path": field_path.strip(),
            "claim_value": expected_value,
            "target_composition": formula,
        })
    if evidence_rows:
        binding["status"] = "SUPPORTED"
        binding["evidence_ids"] = [item["evidence_id"] for item in evidence_rows]
        binding["reason"] = "Exact claim value and target composition were found in parser-derived locators."
    else:
        binding["reason"] = (
            "No parser-derived paragraph, table cell or PDF page contains the exact claim value "
            "and target composition together; no EvidenceRef was created."
        )
    return {"target_binding": binding, "evidence_rows": evidence_rows}


def validate_generated_evidence_row(row: Mapping[str, Any], artifact_id: str) -> None:
    """Revalidate immutable registry row identity, locator and excerpt integrity."""
    source = row.get("source")
    if not isinstance(source, Mapping) or not source:
        raise ValueError("generated secondary Evidence row has no parser locator")
    has_docx_locator = (
        isinstance(source.get("part"), str) and source.get("part") == "word/document.xml"
        and (
            (isinstance(source.get("paragraph"), int) and not isinstance(source.get("paragraph"), bool)
             and source["paragraph"] > 0)
            or (
                isinstance(source.get("table"), int) and not isinstance(source.get("table"), bool)
                and source["table"] > 0
                and isinstance(source.get("row"), int) and not isinstance(source.get("row"), bool)
                and source["row"] > 0
                and isinstance(source.get("column"), int) and not isinstance(source.get("column"), bool)
                and source["column"] > 0
            )
        )
    )
    has_pdf_locator = (
        isinstance(source.get("page"), int)
        and not isinstance(source.get("page"), bool)
        and source["page"] > 0
    )
    if not (has_docx_locator or has_pdf_locator):
        raise ValueError("generated secondary Evidence row has an unsupported or incomplete parser locator")
    target_id = row.get("target_id")
    field_path = row.get("claim_field_path")
    if (
        not isinstance(target_id, str) or not target_id
        or not isinstance(field_path, str) or not field_path
        or row.get("evidence_id") != evidence_id_for(
            artifact_id, source, target_id=target_id, field_path=field_path,
        )
    ):
        raise ValueError("generated secondary Evidence ID does not match its Artifact/locator identity")
    excerpt = row.get("source_text")
    if not isinstance(excerpt, str) or not excerpt:
        raise ValueError("generated secondary Evidence row has no source excerpt")
    if row.get("excerpt_sha256") != _sha256_text(excerpt):
        raise ValueError("generated secondary Evidence excerpt SHA-256 mismatch")
    if not re.fullmatch(r"[0-9a-f]{64}", str(row.get("content_sha256") or "")):
        raise ValueError("generated secondary Evidence full-block content SHA-256 is invalid")
    field_path = row.get("claim_field_path")
    value = row.get("claim_value")
    formula = row.get("target_composition")
    if not isinstance(field_path, str) or not isinstance(value, str) or not value:
        raise ValueError("generated secondary Evidence row has no explicit claim identity")
    required_terms = _terms(value, field_path=field_path) + ((formula,) if isinstance(formula, str) and formula else ())
    if not all(_contains(excerpt, term) for term in required_terms):
        raise ValueError("generated secondary Evidence excerpt no longer contains its claimed support terms")
    if any(_is_negated(excerpt, term) for term in _terms(value, field_path=field_path)):
        raise ValueError("generated secondary Evidence excerpt negates its claimed value")
    if row.get("support_status") != "EXACT_VALUE_AND_COMPOSITION_TERMS_PRESENT":
        raise ValueError("generated secondary Evidence support status is not recognized")
    if not isinstance(row.get("parser_id"), str) or not row["parser_id"]:
        raise ValueError("generated secondary Evidence parser identity is missing")
    if not isinstance(row.get("parser_version"), str) or not row["parser_version"]:
        raise ValueError("generated secondary Evidence parser version is missing")


__all__ = [
    "evidence_id_for",
    "extract_claim_evidence_rows",
    "validate_generated_evidence_row",
]
