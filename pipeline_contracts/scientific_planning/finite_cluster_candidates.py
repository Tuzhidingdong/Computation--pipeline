"""Source-backed composition parsing and deterministic ASE cluster candidates.

Candidate generation only: no coordinate export, alloy ordering, support
assembly, automatic geometry selection, relaxation, calculation, or approval.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
import importlib.metadata
import json
import math
import re
from pathlib import Path
from typing import Any, Mapping

COMPOSITION_SCHEMA_VERSION = "source_composition_claim/1.0.0"
CANDIDATE_SET_SCHEMA_VERSION = "finite_cluster_candidate_set/1.0.0"
GENERATOR_ID = "pipeline.finite_cluster_ase_candidates"
GENERATOR_VERSION = "1.0.0"
_SHA256_RE = re.compile(r"^[a-fA-F0-9]{64}$")
_FORMULA_RE = re.compile(r"(?:[A-Z][a-z]?\d*)+")
_FORMULA_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])(?:[A-Z][a-z]?\d*)+(?![A-Za-z0-9])")
_COUNT_RE = re.compile(r"\d+")
_SCOPE_ALIASES = {
    "cluster": "cluster", "cluster_component": "cluster", "finite_cluster": "cluster",
    "support": "support", "support_component": "support",
    "complete_model": "complete_model", "whole_model": "complete_model",
    "catalyst_model": "complete_model",
}
_SHAPE_ALIASES = {
    "icosahedron": "icosahedron", "icosahedral": "icosahedron",
    "decahedron": "decahedron", "decahedral": "decahedron",
    "octahedron": "octahedron", "octahedral": "octahedron",
    "cuboctahedron": "cuboctahedron", "cuboctahedral": "cuboctahedron",
    "truncated_octahedron": "truncated_octahedron", "truncated-octahedron": "truncated_octahedron",
    "regular_truncated_octahedron": "regular_truncated_octahedron",
    "regular-truncated-octahedron": "regular_truncated_octahedron",
    "regular_octahedron": "regular_octahedron", "regular-octahedron": "regular_octahedron",
    "wulff": "wulff",
}
DEFAULT_LIMITS: dict[str, int] = {
    "max_icosahedron_shells": 6, "max_decahedron_p": 5, "max_decahedron_q": 5,
    "max_decahedron_r": 3, "max_octahedron_length": 8, "max_octahedron_cutoff": 4,
    "max_candidates": 128, "max_constructor_calls": 256, "max_target_atoms": 2000,
}
_HARD_CAPS = {
    "max_icosahedron_shells": 12, "max_decahedron_p": 8, "max_decahedron_q": 8,
    "max_decahedron_r": 6, "max_octahedron_length": 16, "max_octahedron_cutoff": 8,
    "max_candidates": 512, "max_constructor_calls": 1024, "max_target_atoms": 10000,
}


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _dependency_version(distribution: str, import_name: str | None = None) -> str:
    try:
        return importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        if import_name:
            try:
                module = __import__(import_name)
                return str(getattr(module, "__version__", "installed-version-unknown"))
            except Exception:
                pass
        return "not-installed"


def _normalise_scope(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return _SCOPE_ALIASES.get(value.strip().casefold().replace(" ", "_"))


def _validate_evidence_ref(value: Any) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(value, Mapping):
        return None, "an EvidenceRef is required"
    evidence_id, source_sha, locator = value.get("evidence_id"), value.get("source_sha256"), value.get("locator")
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        return None, "EvidenceRef.evidence_id must be a non-empty string"
    if not isinstance(source_sha, str) or not _SHA256_RE.fullmatch(source_sha):
        return None, "EvidenceRef.source_sha256 must be a 64-character hexadecimal SHA-256"
    if (
        not isinstance(locator, Mapping) or not isinstance(locator.get("kind"), str)
        or not locator.get("kind", "").strip()
        or not isinstance(locator.get("value"), (str, int))
        or str(locator.get("value")).strip() == ""
    ):
        return None, "EvidenceRef.locator must contain explicit kind and value"
    return deepcopy(dict(value)), None


def _normalised_formula(composition: Mapping[str, int], ordered: list[str]) -> str:
    return "".join(symbol + (str(composition[symbol]) if composition[symbol] != 1 else "") for symbol in ordered)


def _pending_claim(scope, formula, evidence_ref, code, reason, *, source_field=None):
    return {
        "schema_version": COMPOSITION_SCHEMA_VERSION, "status": "PENDING", "code": code,
        "reason": reason, "scope": scope, "raw_formula": formula, "normalized_formula": None,
        "normalized_composition": None, "total_atom_count": None, "element": None,
        "ordered_elements": [], "is_alloy": None, "source_evidence_ref": evidence_ref,
        "source_sha256": evidence_ref.get("source_sha256") if evidence_ref else None,
        "source_location": deepcopy(evidence_ref.get("locator")) if evidence_ref else None,
        "source_field": source_field,
        "parser": {"name": "pymatgen.core.Composition",
                   "version": _dependency_version("pymatgen", "pymatgen"), "strict": True},
    }


def parse_source_formula_claim(claim: Mapping[str, Any]) -> dict[str, Any]:
    """Parse one explicit, scoped formula claim with an immutable EvidenceRef."""
    if not isinstance(claim, Mapping):
        return _pending_claim(None, None, None, "CLAIM_INVALID", "claim must be a mapping")
    scope = _normalise_scope(claim.get("scope"))
    evidence_ref, evidence_error = _validate_evidence_ref(claim.get("evidence_ref"))
    raw_formula = claim.get("formula")
    source_field = claim.get("source_field")
    if not isinstance(source_field, str) or not source_field.strip():
        source_field = "formula"
    if scope is None:
        return _pending_claim(None, raw_formula if isinstance(raw_formula, str) else None,
                              evidence_ref, "SCOPE_NOT_EXPLICIT",
                              "Composition scope must explicitly be cluster, support, or complete_model.",
                              source_field=source_field)
    if evidence_error:
        return {**_pending_claim(scope, raw_formula if isinstance(raw_formula, str) else None, None,
                                 "EVIDENCE_REF_INVALID", evidence_error, source_field=source_field),
                "status": "INVALID"}
    if not isinstance(raw_formula, str) or not raw_formula.strip():
        source_text = claim.get("source_text")
        if isinstance(source_text, str) and source_text.strip():
            return extract_source_formula_claim(
                source_text, scope=scope, evidence_ref=evidence_ref,
                source_field=str(claim.get("source_field") or "source_text"),
            )
        return _pending_claim(scope, None, evidence_ref, "FORMULA_NOT_EXPLICIT",
                              "No explicit formula literal or source-text formula token was provided.",
                              source_field=source_field)
    literal = raw_formula.strip()
    if not _FORMULA_RE.fullmatch(literal):
        return {**_pending_claim(
            scope, raw_formula, evidence_ref, "FORMULA_SYNTAX_INVALID",
            "Formula must be a contiguous element/count literal (for example Cu13); prose, charges, decimals, and separators are not accepted.",
            source_field=source_field), "status": "INVALID"}
    if not _COUNT_RE.search(literal):
        return _pending_claim(scope, raw_formula, evidence_ref, "ATOM_COUNT_NOT_EXPLICIT",
                              "The literal names element(s) but contains no explicit integer atom count.",
                              source_field=source_field)
    symbols = re.findall(r"[A-Z][a-z]?", literal)
    if len(symbols) != len(set(symbols)):
        return {**_pending_claim(
            scope, raw_formula, evidence_ref, "FORMULA_DUPLICATE_ELEMENT",
            "A formula literal may name each element only once; repeated element groups are ambiguous.",
            source_field=source_field), "status": "INVALID"}
    try:
        from pymatgen.core import Composition, Element
        parsed = Composition(literal, strict=True)
        amounts, elements_with_z = {}, []
        for species, amount in parsed.items():
            symbol = species.symbol if hasattr(species, "symbol") else str(species)
            element = Element(symbol)
            numeric = float(amount)
            if not numeric.is_integer() or numeric <= 0:
                raise ValueError(f"{symbol} count must be a positive integer")
            amounts[symbol] = int(numeric)
            elements_with_z.append((int(element.Z), symbol))
        if not amounts:
            raise ValueError("formula has no elements")
        ordered = [symbol for _, symbol in sorted(elements_with_z)]
    except ImportError:
        return {**_pending_claim(scope, raw_formula, evidence_ref, "PYMATGEN_UNAVAILABLE",
                                 "pymatgen is required for strict formula and periodic-table validation.",
                                 source_field=source_field), "status": "DEPENDENCY_UNAVAILABLE"}
    except Exception as exc:
        return {**_pending_claim(scope, raw_formula, evidence_ref, "FORMULA_INVALID",
                                 f"{type(exc).__name__}: {exc}", source_field=source_field),
                "status": "INVALID"}
    composition = {symbol: amounts[symbol] for symbol in ordered}
    total = sum(composition.values())
    return {
        "schema_version": COMPOSITION_SCHEMA_VERSION, "status": "PARSED",
        "code": "SOURCE_FORMULA_PARSED", "scope": scope, "raw_formula": raw_formula,
        "normalized_formula": _normalised_formula(composition, ordered),
        "normalized_composition": composition, "total_atom_count": total,
        "element": ordered[0] if len(ordered) == 1 else None, "ordered_elements": ordered,
        "is_alloy": len(ordered) > 1, "source_evidence_ref": evidence_ref,
        "source_sha256": evidence_ref["source_sha256"],
        "source_location": deepcopy(evidence_ref["locator"]), "source_field": source_field,
        "parser": {
            "name": "pymatgen.core.Composition", "element_validator": "pymatgen.core.Element",
            "version": _dependency_version("pymatgen", "pymatgen"), "strict": True,
        },
    }


def extract_source_formula_claim(
    source_text: str, *, scope: str, evidence_ref: Mapping[str, Any],
    source_field: str = "source_text",
) -> dict[str, Any]:
    """Extract exactly one formula token; multiple element/formula tokens stay pending."""
    checked_ref, evidence_error = _validate_evidence_ref(evidence_ref)
    normal_scope = _normalise_scope(scope)
    if not isinstance(source_text, str) or not source_text.strip():
        return _pending_claim(normal_scope, None, checked_ref, "SOURCE_TEXT_EMPTY",
                              "Source text is empty.", source_field=source_field)
    if normal_scope is None:
        return _pending_claim(None, None, checked_ref, "SCOPE_NOT_EXPLICIT",
                              "The composition scope must be explicit.", source_field=source_field)
    if evidence_error:
        return {**_pending_claim(normal_scope, None, None, "EVIDENCE_REF_INVALID",
                                 evidence_error, source_field=source_field), "status": "INVALID"}
    tokens = _FORMULA_TOKEN_RE.findall(source_text)
    if not tokens:
        return _pending_claim(normal_scope, None, checked_ref, "FORMULA_NOT_FOUND",
                              "No explicit chemical formula token was found in the source text.",
                              source_field=source_field)
    if len(tokens) > 1:
        return _pending_claim(normal_scope, None, checked_ref, "FORMULA_TEXT_AMBIGUOUS",
                              f"Found {len(tokens)} element/formula tokens; source text does not identify one unambiguous composition.",
                              source_field=source_field)
    token = tokens[0]
    if not _COUNT_RE.search(token):
        return _pending_claim(normal_scope, token, checked_ref, "ATOM_COUNT_NOT_EXPLICIT",
                              "The only element token has no explicit integer atom count.",
                              source_field=source_field)
    return parse_source_formula_claim({
        "formula": token, "scope": normal_scope, "evidence_ref": checked_ref,
        "source_field": source_field,
    })


def _normalise_limits(limits: Mapping[str, Any] | None) -> dict[str, int]:
    result = dict(DEFAULT_LIMITS)
    if limits is not None:
        if not isinstance(limits, Mapping):
            raise TypeError("limits must be a mapping")
        unknown = set(limits) - set(DEFAULT_LIMITS)
        if unknown:
            raise ValueError(f"unsupported enumeration limits: {sorted(unknown)}")
        result.update(limits)
    for name, cap in _HARD_CAPS.items():
        value = result[name]
        minimum = 0 if name in {"max_decahedron_r", "max_octahedron_cutoff"} else 1
        if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= cap:
            raise ValueError(f"{name} must be an integer from {minimum} to {cap}")
    return result


def _verify_parsed_composition_record(record: Mapping[str, Any]) -> str | None:
    """Reparse source claims before enumeration so a mutated mapping cannot alter counts."""
    evidence_ref, evidence_error = _validate_evidence_ref(record.get("source_evidence_ref"))
    if evidence_error:
        return evidence_error
    if record.get("scope") not in {"cluster", "support", "complete_model"}:
        return "composition scope is missing or unsupported"
    raw_formula = record.get("raw_formula")
    if not isinstance(raw_formula, str) or not raw_formula.strip():
        return "raw formula literal is missing"
    reparsed = parse_source_formula_claim({
        "formula": raw_formula,
        "scope": record["scope"],
        "evidence_ref": evidence_ref,
        "source_field": record.get("source_field") or "formula",
    })
    if reparsed.get("status") != "PARSED":
        return "raw formula cannot be revalidated by the strict parser"
    for field in (
        "normalized_formula", "normalized_composition", "total_atom_count",
        "element", "ordered_elements", "is_alloy",
    ):
        if record.get(field) != reparsed.get(field):
            return f"composition record field {field!r} does not match its source formula"
    if record.get("source_sha256") != evidence_ref["source_sha256"]:
        return "composition source SHA does not match its EvidenceRef"
    if record.get("source_location") != evidence_ref["locator"]:
        return "composition source location does not match its EvidenceRef locator"
    return None


def _normalise_shape_constraint(value):
    if value is None:
        return None, None, None
    if not isinstance(value, Mapping):
        return None, None, "shape_constraint must be a mapping with value and EvidenceRef"
    raw = value.get("value")
    if not isinstance(raw, str) or not raw.strip():
        return None, None, "shape_constraint.value must be a non-empty explicit shape name"
    shape = _SHAPE_ALIASES.get(raw.strip().casefold().replace(" ", "_"))
    if shape is None:
        return None, None, f"unsupported explicit shape constraint: {raw!r}"
    evidence_ref, error = _validate_evidence_ref(value.get("evidence_ref"))
    if error:
        return None, None, f"shape constraint requires a valid EvidenceRef: {error}"
    return shape, evidence_ref, None


def _geometry_family(constructor_shape: str, parameters: Mapping[str, Any]) -> str:
    if constructor_shape != "octahedron":
        return constructor_shape
    length, cutoff = int(parameters["length"]), int(parameters["cutoff"])
    if cutoff == 0:
        return "regular_octahedron"
    if length == 2 * cutoff + 1:
        return "cuboctahedron"
    if length == 3 * cutoff + 1:
        return "regular_truncated_octahedron"
    return "truncated_octahedron"


def _shape_matches(candidate: Mapping[str, Any], constraint: str | None) -> bool:
    if constraint is None:
        return True
    if constraint in {"octahedron", "wulff"}:
        return candidate.get("constructor_shape") == constraint
    return candidate.get("geometry_family") == constraint


def _build_candidate_record(
    *, constructor, ase_version, constructor_shape, parameters, geometry_family,
    formula, composition, target_atom_count, actual_atom_count, source_sha256,
    evidence_id, count_probe, extra_evidence_ids=None,
):
    content = {
        "constructor": constructor, "constructor_version": ase_version,
        "constructor_shape": constructor_shape, "parameters": deepcopy(dict(parameters)),
        "geometry_family": geometry_family, "formula": formula,
        "composition": dict(composition), "requested_atom_count": target_atom_count,
        "actual_atom_count": actual_atom_count, "composition_source_sha256": source_sha256,
        "composition_evidence_id": evidence_id, "count_probe": deepcopy(dict(count_probe)),
        "additional_evidence_ids": sorted(set(extra_evidence_ids or [])),
    }
    digest = _sha256(content)
    return {
        "candidate_id": f"finite-cluster-{digest[:20]}", "candidate_sha256": digest,
        "fingerprint": f"sha256:{digest}", **content,
    }


def _pymatgen_class_kind(value: Any) -> str | None:
    cls = value if isinstance(value, type) else type(value)
    module = str(getattr(cls, "__module__", ""))
    name = str(getattr(cls, "__name__", ""))
    if module.startswith("pymatgen.core") and name in {"Composition", "Element"}:
        return name
    return None


def _normalise_pymatgen_value(value: Any) -> Any:
    """Convert Pymatgen domain objects to strict JSON contract values at the boundary."""
    kind = _pymatgen_class_kind(value)
    if kind == "Composition":
        if isinstance(value, type):
            return "pymatgen.core.Composition"
        getter = getattr(value, "get_el_amt_dict", None)
        if not callable(getter):
            raise ValueError("Pymatgen Composition value must expose get_el_amt_dict()")
        amounts = getter()
        if not isinstance(amounts, Mapping):
            raise ValueError("Pymatgen Composition.get_el_amt_dict() must return a mapping")
        normalized = {}
        for symbol, amount in amounts.items():
            if isinstance(amount, bool):
                normalized[str(symbol)] = amount
                continue
            try:
                integer = int(amount)
                normalized[str(symbol)] = integer if integer == amount else amount
            except (TypeError, ValueError, OverflowError):
                normalized[str(symbol)] = amount
        return normalized
    if kind == "Element":
        if isinstance(value, type):
            return "pymatgen.core.Element"
        symbol = getattr(value, "symbol", None)
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("Pymatgen Element value must expose a non-empty symbol")
        return symbol
    if isinstance(value, Mapping):
        return {str(key): _normalise_pymatgen_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalise_pymatgen_value(item) for item in value]
    return value


def _candidate_set_result(
    *, status, composition_record, ase_version, shape, shape_evidence, limits,
    candidates, rejected, constructor_calls, truncated, unresolved,
    extra_source_refs=None, wulff_evidence_ids=None,
):
    composition_record = _normalise_pymatgen_value(composition_record)
    source_ref = deepcopy(dict(composition_record["source_evidence_ref"]))
    source_composition = {
        "scope": "cluster", "formula_literal": composition_record["raw_formula"],
        "normalized_formula": composition_record["normalized_formula"],
        "normalized_composition": deepcopy(composition_record["normalized_composition"]),
        "total_atom_count": composition_record["total_atom_count"],
        "element": composition_record["element"],
        "ordered_elements": deepcopy(composition_record["ordered_elements"]),
        "is_alloy": composition_record["is_alloy"], "source_sha256": composition_record["source_sha256"],
        "source_location": deepcopy(composition_record["source_location"]),
        "source_evidence_ref": source_ref, "parser": deepcopy(composition_record["parser"]),
    }
    refs = [source_ref] + ([deepcopy(dict(shape_evidence))] if shape_evidence else [])
    refs.extend(deepcopy(dict(ref)) for ref in (extra_source_refs or []))
    unique_refs = {str(ref["evidence_id"]): ref for ref in refs if isinstance(ref, Mapping) and ref.get("evidence_id")}
    generation = {
        "generator_id": GENERATOR_ID, "generator_version": GENERATOR_VERSION,
        "ase_version": ase_version, "pymatgen_version": str(composition_record["parser"]["version"]),
        "deterministic": True, "constructor_calls": constructor_calls,
        "candidate_count": len(candidates), "truncated": truncated, "limits": dict(limits),
        "wulff_evidence_ids": sorted(set(wulff_evidence_ids or [])),
    }
    body = {
        "schema_version": CANDIDATE_SET_SCHEMA_VERSION, "status": status, "scope": "cluster",
        "source_composition": source_composition, "requested_atom_count": int(composition_record["total_atom_count"]),
        "formula": composition_record["normalized_formula"],
        "composition": deepcopy(composition_record["normalized_composition"]),
        "element": composition_record["element"], "ordered_elements": deepcopy(composition_record["ordered_elements"]),
        "is_alloy": bool(composition_record["is_alloy"]),
        "source_evidence_refs": [unique_refs[key] for key in sorted(unique_refs)],
        "geometry_candidates": candidates,
        "shape_resolution": {
            "status": "EXPLICIT_CONSTRAINT_ONLY_NOT_SELECTED" if shape else "UNRESOLVED",
            "explicit_shape": shape, "evidence_ref": deepcopy(dict(shape_evidence)) if shape_evidence else None,
            "selected_candidate_ids": [], "selection_status": "NOT_SELECTED",
        },
        "limits": dict(limits), "generation": generation, "rejected_candidates": rejected,
        "unresolved_slots": unresolved, "scientific_approval": False,
    }
    digest = _sha256(body)
    result = {"candidate_set_id": f"finite-cluster-set-{digest[:20]}", "candidate_set_sha256": digest, **body}
    validate_finite_cluster_candidate_set(result)
    return result


def enumerate_ase_cluster_candidates(
    composition_record: Mapping[str, Any], *, shape_constraint: Mapping[str, Any] | None = None,
    limits: Mapping[str, Any] | None = None, lattice_reference: Mapping[str, Any] | None = None,
    wulff_parameters: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Bounded exact-count unary candidates from ASE; Wulff needs full sourced inputs."""
    if not isinstance(composition_record, Mapping):
        return {"status": "INVALID_COMPOSITION_RECORD", "candidate_set": None, "errors": ["composition_record must be a mapping"]}
    if composition_record.get("status") != "PARSED":
        return {"status": "PENDING_SOURCE_COMPOSITION", "candidate_set": None,
                "errors": [str(composition_record.get("reason") or composition_record.get("code") or "source formula is not parsed")]}
    if composition_record.get("scope") != "cluster":
        return {"status": "SCOPE_NOT_CLUSTER", "candidate_set": None,
                "errors": ["Only an explicitly scoped cluster composition can drive geometry enumeration."]}
    composition_error = _verify_parsed_composition_record(composition_record)
    if composition_error:
        return {"status": "INVALID_COMPOSITION_RECORD", "candidate_set": None, "errors": [composition_error]}
    composition = composition_record.get("normalized_composition")
    if not isinstance(composition, Mapping) or not composition:
        return {"status": "INVALID_COMPOSITION_RECORD", "candidate_set": None,
                "errors": ["normalized_composition must be a non-empty mapping"]}
    if composition_record.get("element") is None or len(composition) != 1:
        return {
            "status": "ALLOY_ORDERING_UNRESOLVED", "candidate_set": None,
            "composition": deepcopy(dict(composition)),
            "ordered_elements": deepcopy(composition_record.get("ordered_elements") or []),
            "is_alloy": True, "geometry_candidates": [], "selected_candidate_ids": [],
            "unresolved_slots": [{
                "field_path": "alloy_site_ordering", "status": "MISSING",
                "reason": "The unary ASE cluster route cannot assign multi-element site occupancy without explicit ordering.",
                "evidence_ids": [composition_record["source_evidence_ref"]["evidence_id"]],
            }],
        }
    try:
        checked_limits = _normalise_limits(limits)
    except (TypeError, ValueError) as exc:
        return {"status": "INVALID_ENUMERATION_LIMITS", "candidate_set": None, "errors": [str(exc)]}
    target_count = composition_record.get("total_atom_count")
    if isinstance(target_count, bool) or not isinstance(target_count, int) or target_count < 1:
        return {"status": "INVALID_COMPOSITION_RECORD", "candidate_set": None,
                "errors": ["total_atom_count must be a positive integer"]}
    if target_count > checked_limits["max_target_atoms"]:
        return {"status": "TARGET_ATOM_COUNT_LIMIT_EXCEEDED", "candidate_set": None,
                "errors": [f"target atom count {target_count} exceeds bounded limit {checked_limits['max_target_atoms']}"]}
    formula_ref, evidence_error = _validate_evidence_ref(composition_record.get("source_evidence_ref"))
    if evidence_error:
        return {"status": "INVALID_COMPOSITION_PROVENANCE", "candidate_set": None, "errors": [evidence_error]}
    shape, shape_ref, shape_error = _normalise_shape_constraint(shape_constraint)
    if shape_error:
        return {"status": "INVALID_SHAPE_CONSTRAINT", "candidate_set": None, "errors": [shape_error]}
    try:
        from ase.cluster import Decahedron, Icosahedron, Octahedron
        from ase.cluster.wulff import wulff_construction
        from ase.data import atomic_numbers
    except ImportError:
        return {"status": "ASE_UNAVAILABLE", "candidate_set": None,
                "errors": ["ASE is required; install the existing structure-plugin dependency."]}
    symbol = str(composition_record["element"])
    if symbol not in atomic_numbers or atomic_numbers[symbol] <= 0:
        return {"status": "INVALID_ELEMENT", "candidate_set": None, "errors": [f"ASE does not recognize element {symbol!r}"]}
    ase_version = _dependency_version("ase", "ase")
    formula = str(composition_record["normalized_formula"])
    evidence_id = str(formula_ref["evidence_id"])
    lattice = 1.0
    lattice_kind = "NON_PHYSICAL_UNIT_SCALE_FOR_ATOM_COUNT_ONLY"
    lattice_ref = None
    if lattice_reference is not None:
        if not isinstance(lattice_reference, Mapping):
            return {"status": "INVALID_LATTICE_REFERENCE", "candidate_set": None, "errors": ["lattice_reference must be a mapping"]}
        value = lattice_reference.get("value_angstrom")
        lattice_ref, lattice_error = _validate_evidence_ref(lattice_reference.get("evidence_ref"))
        if (
            isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(float(value)) or float(value) <= 0 or lattice_error
        ):
            return {"status": "INVALID_LATTICE_REFERENCE", "candidate_set": None,
                    "errors": [lattice_error or "lattice_reference.value_angstrom must be positive and finite"]}
        lattice, lattice_kind = float(value), "SOURCE_BACKED_LATTICE_REFERENCE"
    count_probe = {
        "lattice_constant_angstrom": lattice, "meaning": lattice_kind,
        "coordinates_exported": False,
        "lattice_reference_evidence_id": lattice_ref["evidence_id"] if lattice_ref else None,
        "lattice_reference_source_sha256": lattice_ref["source_sha256"] if lattice_ref else None,
    }
    expected_composition = {symbol: int(composition[symbol])}
    candidates, rejected = [], []
    constructor_calls, truncated, stop = 0, False, False
    extra_source_refs = [lattice_ref] if lattice_ref else []

    def attempt(constructor, constructor_shape, parameters, call, extra_evidence_ids=None):
        nonlocal constructor_calls, truncated, stop
        if stop:
            return
        if constructor_calls >= checked_limits["max_constructor_calls"]:
            truncated, stop = True, True
            return
        constructor_calls += 1
        try:
            atoms = call()
            actual_symbols = atoms.get_chemical_symbols()
            actual_composition = dict(sorted(Counter(actual_symbols).items()))
            actual_count = len(atoms)
        except Exception as exc:
            rejected.append({
                "constructor": constructor, "parameters": deepcopy(dict(parameters)),
                "reason_code": "ASE_CONSTRUCTOR_REJECTED_PARAMETERS", "error_type": type(exc).__name__,
            })
            return
        if actual_count != target_count or actual_composition != expected_composition:
            rejected.append({
                "constructor": constructor, "parameters": deepcopy(dict(parameters)),
                "reason_code": "ASE_OUTPUT_DOES_NOT_MATCH_REQUESTED_COMPOSITION",
                "actual_atom_count": actual_count, "actual_composition": actual_composition,
            })
            return
        family = _geometry_family(constructor_shape, parameters)
        candidate = _build_candidate_record(
            constructor=constructor, ase_version=ase_version, constructor_shape=constructor_shape,
            parameters=parameters, geometry_family=family, formula=formula,
            composition=expected_composition, target_atom_count=target_count, actual_atom_count=actual_count,
            source_sha256=str(formula_ref["source_sha256"]), evidence_id=evidence_id,
            count_probe=count_probe,
            extra_evidence_ids=list(extra_evidence_ids or []) + (
                [str(lattice_ref["evidence_id"])] if lattice_ref else []
            ),
        )
        if _shape_matches(candidate, shape):
            if len(candidates) >= checked_limits["max_candidates"]:
                truncated, stop = True, True
            else:
                candidates.append(candidate)

    if shape in {"icosahedron", "decahedron", "wulff"}:
        selected = {shape}
    elif shape in {"octahedron", "cuboctahedron", "truncated_octahedron", "regular_truncated_octahedron", "regular_octahedron"}:
        selected = {"octahedron"}
    else:
        selected = {"icosahedron", "decahedron", "octahedron"}
        if wulff_parameters is not None:
            selected.add("wulff")

    if "icosahedron" in selected:
        for shells in range(1, checked_limits["max_icosahedron_shells"] + 1):
            attempt("ase.cluster.Icosahedron", "icosahedron", {"number_of_shells": shells},
                    lambda shells=shells: Icosahedron(symbol, shells, latticeconstant=lattice))
            if stop:
                break
    if "decahedron" in selected and not stop:
        for p in range(1, checked_limits["max_decahedron_p"] + 1):
            for q in range(1, checked_limits["max_decahedron_q"] + 1):
                for r in range(0, checked_limits["max_decahedron_r"] + 1):
                    attempt("ase.cluster.Decahedron", "decahedron", {"p": p, "q": q, "r": r},
                            lambda p=p, q=q, r=r: Decahedron(symbol, p, q, r, latticeconstant=lattice))
                    if stop:
                        break
                if stop:
                    break
            if stop:
                break
    if "octahedron" in selected and not stop:
        for length in range(1, checked_limits["max_octahedron_length"] + 1):
            for cutoff in range(0, min(checked_limits["max_octahedron_cutoff"], length - 1) + 1):
                attempt("ase.cluster.Octahedron", "octahedron", {"length": length, "cutoff": cutoff},
                        lambda length=length, cutoff=cutoff: Octahedron(
                            symbol, length, cutoff=cutoff, latticeconstant=lattice, alloy=False))
                if stop:
                    break
            if stop:
                break

    wulff_ids = []
    if "wulff" in selected and not stop:
        if not isinstance(wulff_parameters, Mapping):
            rejected.append({
                "constructor": "ase.cluster.wulff.wulff_construction",
                "reason_code": "WULFF_INPUTS_NOT_SOURCE_BACKED",
            })
        else:
            required = {"surfaces", "surface_energies_ev_angstrom2", "lattice_structure", "rounding", "evidence_ref"}
            missing = sorted(required - set(wulff_parameters))
            wref, werr = _validate_evidence_ref(wulff_parameters.get("evidence_ref"))
            surfaces, energies = wulff_parameters.get("surfaces"), wulff_parameters.get("surface_energies_ev_angstrom2")
            valid_surfaces = isinstance(surfaces, list) and bool(surfaces) and all(
                isinstance(item, (list, tuple)) and len(item) == 3
                and all(isinstance(x, int) and not isinstance(x, bool) for x in item)
                and any(x != 0 for x in item) for item in surfaces)
            valid_energies = isinstance(energies, list) and len(energies) == len(surfaces or []) and all(
                isinstance(x, (int, float)) and not isinstance(x, bool)
                and math.isfinite(float(x)) and float(x) > 0 for x in energies)
            if (
                missing or werr or not valid_surfaces or not valid_energies
                or wulff_parameters.get("lattice_structure") not in {"fcc", "bcc", "sc"}
                or wulff_parameters.get("rounding") not in {"closest", "above", "below"}
                or lattice_ref is None
            ):
                rejected.append({
                    "constructor": "ase.cluster.wulff.wulff_construction",
                    "reason_code": "WULFF_INPUTS_INCOMPLETE_OR_INVALID",
                    "missing": missing, "evidence_error": werr,
                })
            else:
                wulff_ids = [str(wref["evidence_id"]), str(lattice_ref["evidence_id"])]
                extra_source_refs.append(wref)
                params = {
                    "surfaces": [list(map(int, item)) for item in surfaces],
                    "surface_energies_ev_angstrom2": [float(x) for x in energies],
                    "target_atom_count": target_count,
                    "lattice_structure": wulff_parameters["lattice_structure"],
                    "rounding": wulff_parameters["rounding"],
                }
                attempt("ase.cluster.wulff.wulff_construction", "wulff", params,
                        lambda: wulff_construction(
                            symbol, surfaces=[tuple(item) for item in params["surfaces"]],
                            energies=params["surface_energies_ev_angstrom2"], size=target_count,
                            structure=params["lattice_structure"], rounding=params["rounding"],
                            latticeconstant=lattice,
                        ), extra_evidence_ids=wulff_ids)

    unresolved = []
    if shape is None:
        unresolved.append({
            "field_path": "shape", "status": "MISSING",
            "reason": "No source-backed geometry shape distinguishes candidates; retain the bounded candidate set without selecting one.",
            "evidence_ids": [], "required_to_proceed": True,
        })
    if not candidates:
        unresolved.append({
            "field_path": "geometry_candidates", "status": "MISSING",
            "reason": "No supported ASE constructor in the configured bounds returned the exact requested atom count and composition.",
            "evidence_ids": [evidence_id], "required_to_proceed": True,
        })
    if truncated:
        unresolved.append({
            "field_path": "geometry_candidate_enumeration", "status": "AMBIGUOUS",
            "reason": "A configured enumeration bound was reached; unvisited constructor parameters are not asserted absent.",
            "evidence_ids": [evidence_id], "required_to_proceed": False,
        })
    status = "CANDIDATES_READY_SHAPE_CONSTRAINED" if candidates and shape else (
        "CANDIDATES_READY_SHAPE_UNRESOLVED" if candidates else "NO_EXACT_COUNT_CANDIDATES")
    result = _candidate_set_result(
        status=status, composition_record=composition_record, ase_version=ase_version,
        shape=shape, shape_evidence=shape_ref, limits=checked_limits, candidates=candidates,
        rejected=rejected, constructor_calls=constructor_calls, truncated=truncated,
        unresolved=unresolved, extra_source_refs=extra_source_refs, wulff_evidence_ids=wulff_ids,
    )
    return {"status": result["status"], "candidate_set": result, "errors": []}


def validate_finite_cluster_candidate_set(candidate_set: Mapping[str, Any]) -> None:
    """Validate the JSON Schema and recompute every candidate and set fingerprint."""
    if not isinstance(candidate_set, Mapping):
        raise TypeError("finite-cluster candidate set must be a mapping")
    try:
        from jsonschema import Draft202012Validator
    except ImportError as exc:
        raise RuntimeError("candidate-set schema validation requires jsonschema") from exc
    schema_path = Path(__file__).resolve().parents[2] / "docs" / "architecture" / "schemas" / "finite-cluster-candidate-set.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    errors = sorted(Draft202012Validator(schema).iter_errors(candidate_set),
                    key=lambda error: (tuple(str(x) for x in error.absolute_path), error.message))
    if errors:
        detail = "; ".join(
            f"{'.'.join(str(x) for x in error.absolute_path) or '$'}: {error.message}"
            for error in errors[:20])
        raise ValueError("finite-cluster candidate-set schema validation failed: " + detail)
    candidate_ids = [
        row.get("candidate_id") for row in candidate_set["geometry_candidates"]
        if isinstance(row, Mapping)
    ]
    if len(candidate_ids) != len(set(candidate_ids)):
        raise ValueError("finite-cluster CandidateSet contains duplicate candidate IDs")
    source = candidate_set["source_composition"]
    composition = dict(source["normalized_composition"])
    source_ref = source["source_evidence_ref"]
    if (
        source["total_atom_count"] != sum(composition.values())
        or candidate_set["requested_atom_count"] != source["total_atom_count"]
        or candidate_set["formula"] != source["normalized_formula"]
        or candidate_set["composition"] != composition
        or candidate_set["element"] != source["element"]
        or candidate_set["ordered_elements"] != source["ordered_elements"]
        or source["source_sha256"] != source_ref["source_sha256"]
        or source["source_location"] != source_ref["locator"]
    ):
        raise ValueError("finite-cluster candidate-set composition or source lineage is internally inconsistent")
    if (
        candidate_set["generation"]["candidate_count"] != len(candidate_set["geometry_candidates"])
        or candidate_set["shape_resolution"]["selected_candidate_ids"]
        or candidate_set["scientific_approval"] is not False
    ):
        raise ValueError("finite-cluster candidate-set count, selection or approval state is inconsistent")

    shape = candidate_set["shape_resolution"]["explicit_shape"]
    for candidate in candidate_set["geometry_candidates"]:
        if (
            candidate["requested_atom_count"] != candidate_set["requested_atom_count"]
            or candidate["actual_atom_count"] != candidate["requested_atom_count"]
            or candidate["composition"] != composition
            or candidate["formula"] != candidate_set["formula"]
            or candidate["composition_source_sha256"] != source["source_sha256"]
            or candidate["composition_evidence_id"] != source_ref["evidence_id"]
            or candidate["constructor_version"] != candidate_set["generation"]["ase_version"]
            or not _shape_matches(candidate, shape)
        ):
            raise ValueError(f"finite-cluster candidate {candidate.get('candidate_id')!r} is inconsistent with its source composition or explicit shape constraint")
        content = {k: v for k, v in candidate.items()
                   if k not in {"candidate_id", "candidate_sha256", "fingerprint"}}
        digest = _sha256(content)
        if (
            candidate["candidate_sha256"] != digest
            or candidate["fingerprint"] != f"sha256:{digest}"
            or candidate["candidate_id"] != f"finite-cluster-{digest[:20]}"
        ):
            raise ValueError(f"candidate fingerprint mismatch for {candidate.get('candidate_id')!r}")
    body = {k: v for k, v in candidate_set.items() if k not in {"candidate_set_id", "candidate_set_sha256"}}
    digest = _sha256(body)
    if candidate_set["candidate_set_sha256"] != digest or candidate_set["candidate_set_id"] != f"finite-cluster-set-{digest[:20]}":
        raise ValueError("finite-cluster candidate-set fingerprint mismatch")


def build_planning_handoff(composition_record: Mapping[str, Any], candidate_set: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return schema-compatible ComponentPlan projections and typed sidecar refs."""
    if isinstance(composition_record, Mapping) and composition_record.get("status") == "PARSED":
        composition_error = _verify_parsed_composition_record(composition_record)
        if composition_error:
            raise ValueError(f"cannot hand off an unverified source composition: {composition_error}")
    if candidate_set is not None:
        validate_finite_cluster_candidate_set(candidate_set)
    source_facts, parameter_sources, uncertainty_slots, evidence_ids = [], [], [], []
    if isinstance(composition_record, Mapping) and composition_record.get("status") == "PARSED" and composition_record.get("scope") == "cluster":
        evidence = composition_record["source_evidence_ref"]
        evidence_id = str(evidence["evidence_id"])
        evidence_ids.append(evidence_id)
        comp = deepcopy(dict(composition_record["normalized_composition"]))
        source_facts.append({"field_path": "composition", "value": comp, "evidence_ids": [evidence_id]})
        parameter_sources.append({
            "parameter_path": "composition", "source_kind": "EVIDENCE_REF",
            "source_ref": evidence_id, "source_sha256": evidence["source_sha256"],
            "value_sha256": _sha256(comp),
        })
    if isinstance(candidate_set, Mapping):
        shape_resolution = candidate_set.get("shape_resolution", {})
        shape_ref = shape_resolution.get("evidence_ref") if isinstance(shape_resolution, Mapping) else None
        explicit_shape = shape_resolution.get("explicit_shape") if isinstance(shape_resolution, Mapping) else None
        if explicit_shape and isinstance(shape_ref, Mapping):
            shape_id = str(shape_ref["evidence_id"])
            evidence_ids.append(shape_id)
            source_facts.append({"field_path": "shape", "value": explicit_shape, "evidence_ids": [shape_id]})
            parameter_sources.append({
                "parameter_path": "shape", "source_kind": "EVIDENCE_REF",
                "source_ref": shape_id, "source_sha256": shape_ref["source_sha256"],
                "value_sha256": _sha256(explicit_shape),
            })
        for slot in candidate_set.get("unresolved_slots", []):
            uncertainty_slots.append({
                "field_path": slot["field_path"], "status": slot["status"],
                "reason": slot["reason"], "evidence_ids": list(slot.get("evidence_ids") or []),
                "required_to_proceed": bool(slot.get("required_to_proceed", False)),
            })
    candidate_ids = [
        row["candidate_id"] for row in (candidate_set or {}).get("geometry_candidates", [])
        if isinstance(row, Mapping) and isinstance(row.get("candidate_id"), str)
    ]
    candidate_ref = None
    if isinstance(candidate_set, Mapping) and candidate_set.get("candidate_set_sha256"):
        candidate_ref = {
            "schema_version": candidate_set["schema_version"],
            "candidate_set_id": candidate_set["candidate_set_id"],
            "candidate_set_sha256": candidate_set["candidate_set_sha256"],
        }
    return {
        "component_plan_patch": {
            "source_facts": source_facts, "parameter_sources": parameter_sources,
            "uncertainty_slots": uncertainty_slots,
        },
        "candidate_space_sidecar_ref": {
            "semantic_role": "FINITE_CLUSTER_GEOMETRY_CANDIDATES",
            "candidate_set_ref": candidate_ref,
            "note": "Keep separate from CandidateSpace v1.0.0 topology_options/electronic_state_options.",
        },
        "model_recipe_dag_input": {
            "operation_id": "build_finite_metal_cluster", "candidate_set_ref": candidate_ref,
            "candidate_ids": candidate_ids, "selection_required": bool(candidate_ids),
            "selected_candidate_ids": [], "scientific_approval": False,
            "status": candidate_set.get("status") if isinstance(candidate_set, Mapping) else "NOT_ENUMERATED",
        },
        "evidence_ids": sorted(set(evidence_ids)),
    }


__all__ = [
    "COMPOSITION_SCHEMA_VERSION", "CANDIDATE_SET_SCHEMA_VERSION", "DEFAULT_LIMITS",
    "parse_source_formula_claim", "extract_source_formula_claim",
    "enumerate_ase_cluster_candidates", "validate_finite_cluster_candidate_set",
    "build_planning_handoff",
]
