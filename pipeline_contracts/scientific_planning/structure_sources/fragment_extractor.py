"""Strict extraction of source-backed FragmentRecord v1.0.0 objects.

The input must be a VerifiedSourceArtifact returned by the official
Data_analysis custody adapter. This module parses source records; it never
infers chemical connectivity from distances or creates geometry.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from importlib import metadata as importlib_metadata
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from .artifact_custody import VerifiedSourceArtifact


FRAGMENT_RECORD_SCHEMA_VERSION = "fragment_record/1.0.0"
FRAGMENT_RECORD_SCHEMA_BLOB_SHA = "cd60ea6808ea6d671a947076f885cd338ea7bde6"
EXTRACTION_POLICY_VERSION = "source-fragment-extraction/1.0.0"
DEFAULT_LIMITS = {
    "max_source_bytes": 128 * 1024 * 1024,
    "max_atoms_per_fragment": 5000,
    "max_bonds_per_fragment": 20000,
    "max_requests": 100,
}
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ELEMENT_RE = re.compile(r"^[A-Z][a-z]?$")


class FragmentExtractionError(ValueError):
    """Invalid extraction input or a source-format failure."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class FragmentExtractionRequest:
    """Explicit, bounded selection and role request for one source fragment."""

    artifact_id: str
    fragment_id: str
    role: str
    evidence_ref_id: str
    source_atom_ids: tuple[str, ...] | None = None
    selection_rule: Mapping[str, Any] | None = None
    donor_atom_ids: tuple[str, ...] = ()
    donor_provenance: Mapping[str, Any] | None = None
    metal_anchor_atom_id: str | None = None
    metal_anchor_provenance: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class FragmentExtractionIssue:
    code: str
    message: str
    artifact_id: str | None = None
    fragment_id: str | None = None


@dataclass(frozen=True)
class FragmentExtractionResult:
    status: str
    fragment_records: tuple[Mapping[str, Any], ...]
    issues: tuple[FragmentExtractionIssue, ...]
    records_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": FRAGMENT_RECORD_SCHEMA_VERSION,
            "status": self.status,
            "fragment_records": [dict(item) for item in self.fragment_records],
            "issues": [
                {
                    "code": item.code,
                    "message": item.message,
                    "artifact_id": item.artifact_id,
                    "fragment_id": item.fragment_id,
                }
                for item in self.issues
            ],
            "records_sha256": self.records_sha256,
            "extraction_policy_version": EXTRACTION_POLICY_VERSION,
            "fragment_record_schema_blob_sha": FRAGMENT_RECORD_SCHEMA_BLOB_SHA,
        }


@dataclass(frozen=True)
class _ParsedSource:
    parser_name: str
    parser_version: str
    parser_license: str
    atoms: tuple[Mapping[str, Any], ...]
    bonds: tuple[Mapping[str, Any], ...] | None
    geometry: Mapping[str, Any]
    format_id: str


class _Blocked(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _json_sha256(value: Any) -> str:
    return sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _Blocked("INVALID_REQUEST", f"{label} must be a non-empty string")
    return value.strip()


def _normalise_limits(limits: Mapping[str, Any] | None) -> dict[str, int]:
    result = dict(DEFAULT_LIMITS)
    if limits is not None:
        if not isinstance(limits, Mapping):
            raise _Blocked("INVALID_LIMIT", "limits must be a mapping")
        unknown = set(limits) - set(DEFAULT_LIMITS)
        if unknown:
            raise _Blocked("INVALID_LIMIT", f"unsupported limits: {sorted(unknown)}")
        result.update(limits)
    hard_caps = {
        "max_source_bytes": 1024 * 1024 * 1024,
        "max_atoms_per_fragment": 50000,
        "max_bonds_per_fragment": 200000,
        "max_requests": 1000,
    }
    for name, maximum in hard_caps.items():
        value = result[name]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
            raise _Blocked("INVALID_LIMIT", f"{name} must be an integer from 1 to {maximum}")
    return result


def _request(value: FragmentExtractionRequest | Mapping[str, Any]) -> FragmentExtractionRequest:
    if isinstance(value, FragmentExtractionRequest):
        result = value
    elif isinstance(value, Mapping):
        try:
            raw_ids = value.get("source_atom_ids")
            donors = value.get("donor_atom_ids", ())
            if raw_ids is not None and not isinstance(raw_ids, (list, tuple)):
                raise TypeError("source_atom_ids must be a list or tuple")
            if donors is not None and not isinstance(donors, (list, tuple)):
                raise TypeError("donor_atom_ids must be a list or tuple")
            result = FragmentExtractionRequest(
                artifact_id=value.get("artifact_id"),
                fragment_id=value.get("fragment_id"),
                role=value.get("role"),
                evidence_ref_id=value.get("evidence_ref_id"),
                source_atom_ids=tuple(raw_ids) if raw_ids is not None else None,
                selection_rule=value.get("selection_rule"),
                donor_atom_ids=tuple(donors) if donors is not None else (),
                donor_provenance=value.get("donor_provenance"),
                metal_anchor_atom_id=value.get("metal_anchor_atom_id"),
                metal_anchor_provenance=value.get("metal_anchor_provenance"),
            )
        except (TypeError, ValueError) as exc:
            raise _Blocked("INVALID_REQUEST", f"cannot construct extraction request: {exc}") from exc
    else:
        raise _Blocked("INVALID_REQUEST", "each extraction request must be a mapping or FragmentExtractionRequest")

    _text(result.artifact_id, "artifact_id")
    _text(result.fragment_id, "fragment_id")
    _text(result.evidence_ref_id, "evidence_ref_id")
    if result.role not in {"metal", "ligand"}:
        raise _Blocked("INVALID_REQUEST", "role must be 'metal' or 'ligand'")
    has_ids = result.source_atom_ids is not None
    has_rule = result.selection_rule is not None
    if has_ids == has_rule:
        raise _Blocked("INVALID_SELECTION", "provide exactly one of source_atom_ids or selection_rule")
    if has_ids:
        if not result.source_atom_ids:
            raise _Blocked("INVALID_SELECTION", "source_atom_ids must not be empty")
        if any(not isinstance(item, str) or not item.strip() for item in result.source_atom_ids):
            raise _Blocked("INVALID_SELECTION", "source_atom_ids must contain non-empty strings")
        if len(result.source_atom_ids) != len(set(result.source_atom_ids)):
            raise _Blocked("INVALID_SELECTION", "source_atom_ids contains duplicates")
    else:
        rule = result.selection_rule
        if not isinstance(rule, Mapping) or rule.get("kind") not in {"all_atoms", "label_prefix"}:
            raise _Blocked(
                "INVALID_SELECTION",
                "selection_rule must be {'kind':'all_atoms'} or {'kind':'label_prefix','value':...}",
            )
        if rule.get("kind") == "label_prefix":
            _text(rule.get("value"), "selection_rule.value")
    if len(result.donor_atom_ids) != len(set(result.donor_atom_ids)):
        raise _Blocked("INVALID_DONOR_MAPPING", "donor_atom_ids contains duplicates")
    if any(not isinstance(item, str) or not item.strip() for item in result.donor_atom_ids):
        raise _Blocked("INVALID_DONOR_MAPPING", "donor_atom_ids must contain non-empty strings")
    if result.role == "metal":
        _text(result.metal_anchor_atom_id, "metal_anchor_atom_id")
        if result.metal_anchor_provenance is None:
            raise _Blocked("MISSING_ANCHOR_EVIDENCE", "a metal anchor requires source or approved DecisionRecord provenance")
    elif result.metal_anchor_atom_id is not None or result.metal_anchor_provenance is not None:
        raise _Blocked("INVALID_REQUEST", "metal_anchor_atom_id is only valid for role='metal'")
    if result.donor_atom_ids and result.donor_provenance is None:
        raise _Blocked("MISSING_DONOR_EVIDENCE", "donor atom IDs require source or approved DecisionRecord provenance")
    if not result.donor_atom_ids and result.donor_provenance is not None:
        raise _Blocked("INVALID_DONOR_MAPPING", "donor_provenance was supplied without donor_atom_ids")
    return result


def _component_plan_indexes(
    component_plan: Mapping[str, Any],
    approved_decision_records: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    if not isinstance(component_plan, Mapping):
        raise _Blocked("INVALID_COMPONENT_PLAN", "component_plan must be a mapping")
    if component_plan.get("schema_version") != "component_plan/1.0.0":
        raise _Blocked("INVALID_COMPONENT_PLAN", "component_plan schema_version must be component_plan/1.0.0")
    if component_plan.get("status") != "PLANNED_UNAPPROVED":
        raise _Blocked("INVALID_COMPONENT_PLAN", "only a PLANNED_UNAPPROVED ComponentPlan may be used")
    plan_sha = component_plan.get("plan_sha256")
    if not isinstance(plan_sha, str) or not _SHA256_RE.fullmatch(plan_sha):
        raise _Blocked("INVALID_COMPONENT_PLAN", "component_plan.plan_sha256 is missing or invalid")
    body = {key: value for key, value in component_plan.items() if key != "plan_sha256"}
    if _json_sha256(body) != plan_sha.lower():
        raise _Blocked("COMPONENT_PLAN_HASH_MISMATCH", "component_plan canonical SHA-256 does not match")

    evidence: dict[str, dict[str, Any]] = {}
    raw_evidence = component_plan.get("source_evidence_refs")
    if not isinstance(raw_evidence, list):
        raise _Blocked("INVALID_COMPONENT_PLAN", "source_evidence_refs must be a list")
    for item in raw_evidence:
        if not isinstance(item, Mapping):
            raise _Blocked("INVALID_COMPONENT_PLAN", "source_evidence_refs entries must be mappings")
        identifier = item.get("evidence_id")
        if not isinstance(identifier, str) or not identifier.strip() or identifier in evidence:
            raise _Blocked("INVALID_COMPONENT_PLAN", "EvidenceRef IDs must be non-empty and unique")
        evidence[identifier] = dict(item)

    artifacts: dict[str, dict[str, Any]] = {}
    raw_artifacts = component_plan.get("source_artifact_refs")
    if not isinstance(raw_artifacts, list):
        raise _Blocked("INVALID_COMPONENT_PLAN", "source_artifact_refs must be a list")
    for item in raw_artifacts:
        if not isinstance(item, Mapping):
            raise _Blocked("INVALID_COMPONENT_PLAN", "source_artifact_refs entries must be mappings")
        identifier = item.get("artifact_id")
        digest = item.get("sha256")
        if not isinstance(identifier, str) or not identifier.strip() or identifier in artifacts:
            raise _Blocked("INVALID_COMPONENT_PLAN", "Artifact IDs must be non-empty and unique")
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise _Blocked("INVALID_COMPONENT_PLAN", f"Artifact {identifier} has an invalid SHA-256")
        artifacts[identifier] = dict(item)

    decisions: dict[str, dict[str, Any]] = {}
    raw_decision_refs = component_plan.get("decision_record_refs", [])
    if not isinstance(raw_decision_refs, list) or any(not isinstance(item, str) for item in raw_decision_refs):
        raise _Blocked("INVALID_COMPONENT_PLAN", "decision_record_refs must be a list of IDs")
    allowed_decisions = set(raw_decision_refs)
    for wrapped in approved_decision_records:
        if not isinstance(wrapped, Mapping):
            raise _Blocked("INVALID_DECISION_RECORD", "approved DecisionRecords must be mappings")
        raw = wrapped.get("decision_record") if isinstance(wrapped.get("decision_record"), Mapping) else wrapped
        identifier = raw.get("decision_id")
        if not isinstance(identifier, str) or identifier not in allowed_decisions:
            raise _Blocked("UNKNOWN_DECISION_RECORD", "DecisionRecord is not referenced by the ComponentPlan")
        if identifier in decisions:
            raise _Blocked("INVALID_DECISION_RECORD", f"duplicate DecisionRecord {identifier}")
        if raw.get("status") != "APPROVED_BY_USER" or not raw.get("approval_ref") or raw.get("selected_value") is None:
            raise _Blocked("DECISION_NOT_APPROVED", f"DecisionRecord {identifier} is not approved")
        decisions[identifier] = dict(raw)
    return evidence, artifacts, decisions


def _validate_provenance(
    value: Mapping[str, Any] | None,
    *,
    evidence: Mapping[str, Mapping[str, Any]],
    decisions: Mapping[str, Mapping[str, Any]],
    label: str,
) -> dict[str, list[str]]:
    if not isinstance(value, Mapping):
        raise _Blocked("MISSING_FIELD_PROVENANCE", f"{label} requires explicit provenance")
    evidence_ids = value.get("evidence_ref_ids", [])
    decision_ids = value.get("decision_record_ids", [])
    if not isinstance(evidence_ids, (list, tuple)) or not isinstance(decision_ids, (list, tuple)):
        raise _Blocked("INVALID_FIELD_PROVENANCE", f"{label} provenance IDs must be lists")
    if len(evidence_ids) != len(set(evidence_ids)) or len(decision_ids) != len(set(decision_ids)):
        raise _Blocked("INVALID_FIELD_PROVENANCE", f"{label} provenance IDs must be unique")
    if not evidence_ids and not decision_ids:
        raise _Blocked("MISSING_FIELD_PROVENANCE", f"{label} must cite an EvidenceRef or approved DecisionRecord")
    for identifier in evidence_ids:
        if identifier not in evidence:
            raise _Blocked("UNKNOWN_EVIDENCE_REF", f"{label} references unknown EvidenceRef {identifier!r}")
    for identifier in decision_ids:
        if identifier not in decisions:
            raise _Blocked("UNKNOWN_DECISION_RECORD", f"{label} references missing or unapproved DecisionRecord {identifier!r}")
    return {
        "evidence_ref_ids": sorted(evidence_ids),
        "decision_record_ids": sorted(decision_ids),
    }


def _verify_source(source: VerifiedSourceArtifact, *, max_source_bytes: int) -> dict[str, Any]:
    if not isinstance(source, VerifiedSourceArtifact):
        raise _Blocked(
            "VERIFIED_ARTIFACT_REQUIRED",
            "source must be a VerifiedSourceArtifact returned by read_verified_source_artifact",
        )
    payload = source.content_bytes
    digest = source.sha256
    if not isinstance(payload, bytes):
        raise _Blocked("SOURCE_BYTES_INVALID", "VerifiedSourceArtifact.content_bytes must be bytes")
    actual = sha256(payload).hexdigest()
    if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest) or actual != digest.lower():
        raise _Blocked("SOURCE_SHA_MISMATCH", "VerifiedSourceArtifact bytes do not match its declared SHA-256")
    if source.size_bytes != len(payload):
        raise _Blocked("SOURCE_SIZE_MISMATCH", "VerifiedSourceArtifact byte size does not match its bytes")
    if len(payload) > max_source_bytes:
        raise _Blocked("SOURCE_LIMIT_EXCEEDED", "source exceeds max_source_bytes")
    verification = source.read_back_verification
    required_verification = {
        "verified": True,
        "artifact_id_resolved": True,
        "opened_through": "data_analysis.artifact_store.open_artifact",
        "record_identity_verified": True,
        "sha256_verified": True,
        "size_verified": True,
    }
    if not isinstance(verification, Mapping) or any(
        verification.get(key) != value for key, value in required_verification.items()
    ):
        raise _Blocked(
            "UNVERIFIED_SOURCE_ARTIFACT",
            "VerifiedSourceArtifact lacks the complete Data_analysis Artifact-ID/open_artifact read-back attestation",
        )
    if str(verification.get("sha256", "")).lower() != actual or verification.get("byte_size") != len(payload):
        raise _Blocked(
            "UNVERIFIED_SOURCE_ARTIFACT",
            "Data_analysis read-back attestation SHA-256 or byte size does not match the supplied source bytes",
        )
    artifact_ref = source.artifact_ref
    if (
        not isinstance(artifact_ref, Mapping)
        or artifact_ref.get("object_type") != "DataAnalysisArtifact"
        or artifact_ref.get("object_id") != source.artifact_id
        or artifact_ref.get("schema_version") != source.artifact_record_schema_version
        or str(artifact_ref.get("sha256", "")).lower() != actual
    ):
        raise _Blocked(
            "ARTIFACT_RECORD_MISMATCH",
            "VerifiedSourceArtifact ObjectRef does not match the Data_analysis Artifact ID, schema version and source SHA-256",
        )
    record = source.verified_record_metadata
    if not isinstance(record, Mapping) or record.get("artifact_id") != source.artifact_id:
        raise _Blocked("ARTIFACT_RECORD_MISMATCH", "verified Data_analysis Artifact record identity does not match")
    if str(record.get("sha256", "")).lower() != actual:
        raise _Blocked("ARTIFACT_RECORD_MISMATCH", "verified Data_analysis Artifact record SHA-256 does not match")
    if record.get("size_bytes") != len(payload):
        raise _Blocked("ARTIFACT_RECORD_MISMATCH", "verified Data_analysis Artifact record size does not match")
    path = Path(source.path).expanduser()
    if path.is_symlink():
        raise _Blocked("UNSAFE_ARTIFACT_PATH", "API-resolved Artifact path must not be a symlink")
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_file():
            raise _Blocked("UNSAFE_ARTIFACT_PATH", "API-resolved Artifact path must be a regular file")
        path_bytes = resolved.read_bytes()
    except OSError as exc:
        raise _Blocked("SOURCE_ARTIFACT_UNAVAILABLE", f"API-resolved Artifact path cannot be read: {exc}") from exc
    if sha256(path_bytes).hexdigest() != actual:
        raise _Blocked("SOURCE_PATH_BYTES_MISMATCH", "API-resolved Artifact path bytes differ from custody read-back bytes")
    source_ref = {
        key: value for key, value in source.as_fragment_source_ref().items()
        if value is not None
    }
    if source_ref.get("artifact_id") != source.artifact_id or str(source_ref.get("sha256", "")).lower() != actual:
        raise _Blocked("ARTIFACT_RECORD_MISMATCH", "FragmentRecord source projection differs from verified Artifact")
    if source_ref.get("path") != source.resolved_artifact_path:
        raise _Blocked("UNSAFE_ARTIFACT_PATH", "FragmentRecord source path was not the custody API-resolved path")
    return source_ref


def _format_id(source: VerifiedSourceArtifact) -> str:
    raw = str(source.format_id or "").strip().lower()
    aliases = {
        "chemical/x-cif": "cif",
        "cif": "cif",
        "chemical/x-mdl-sdfile": "sdf",
        "chemical/x-mdl-molfile": "mol",
        "sd": "sdf",
        "sdfile": "sdf",
        "sdf": "sdf",
        "molfile": "mol",
        "mol": "mol",
    }
    return aliases.get(raw, raw)


def _cif_column(tags: Mapping[str, Any], name: str) -> list[Any] | None:
    from .cod import _tag_column

    value = _tag_column(tags, name)
    if value is None:
        return None
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _cif_bond_order(value: Any) -> int | float | str | None:
    if value is None or str(value).strip() in {"", ".", "?"}:
        return None
    raw = str(value).strip()
    mapped = {
        "S": 1, "SINGLE": 1, "D": 2, "DOUBLE": 2, "T": 3,
        "TRIPLE": 3, "A": "AROMATIC", "AROMATIC": "AROMATIC",
    }
    if raw.upper() in mapped:
        return mapped[raw.upper()]
    try:
        number = float(raw)
    except ValueError:
        return raw
    if not math.isfinite(number):
        raise _Blocked("CIF_BOND_LOOP_INVALID", f"non-finite _geom_bond_type value {raw!r}")
    return int(number) if number.is_integer() else number


def _parse_cif(source: VerifiedSourceArtifact) -> _ParsedSource:
    try:
        from .cod import _parse_cif
        atoms_obj, parsed, _ = _parse_cif(source.content_bytes)
    except ImportError as exc:
        raise _Blocked("DEPENDENCY_UNAVAILABLE", "CIF extraction requires ASE; install requirements-cod-source.txt") from exc
    except Exception as exc:
        raise _Blocked("SOURCE_PARSE_FAILED", f"existing ASE/CIF parser rejected source bytes: {type(exc).__name__}: {exc}") from exc

    rows = parsed.get("occupancy_sites")
    if not isinstance(rows, list) or not rows:
        raise _Blocked("CIF_ATOM_SITES_UNAVAILABLE", "existing COD parser did not preserve original atom-site rows")
    atoms: list[dict[str, Any]] = []
    by_label: dict[str, str] = {}
    coordinate_rows: list[dict[str, Any]] = []
    for row in rows:
        label = row.get("label")
        if not isinstance(label, str) or not label.strip():
            raise _Blocked("CIF_ATOM_LABEL_MISSING", "every CIF atom-site row must have an original _atom_site_label")
        identifier = label.strip()
        if identifier in by_label:
            raise _Blocked("CIF_ATOM_LABEL_DUPLICATE", f"duplicate CIF atom-site label {identifier!r}")
        by_label[identifier] = identifier
        atoms.append({
            "source_atom_id": identifier,
            "element": str(row["element"]),
            "formal_charge": None,
        })
        fractional = row.get("fractional_coordinates")
        cartesian = row.get("cartesian_coordinates_angstrom")
        fields = dict(row.get("source_fields") or {})
        coordinate_rows.append({
            "source_atom_id": identifier,
            "source_row_index": row.get("source_record_index"),
            "coordinates": fractional if fractional is not None else cartesian,
            "coordinate_kind": row.get("coordinate_kind"),
            "coordinate_unit": "fractional" if fractional is not None else "angstrom",
            "occupancy": row.get("occupancy"),
            "disorder_group": fields.get("_atom_site_disorder_group"),
            "source_fields": fields,
        })

    tags = dict(getattr(atoms_obj, "info", {}) or {})
    left = _cif_column(tags, "_geom_bond_atom_site_label_1")
    right = _cif_column(tags, "_geom_bond_atom_site_label_2")
    bond_types = _cif_column(tags, "_geom_bond_type")
    sym1 = _cif_column(tags, "_geom_bond_site_symmetry_1")
    sym2 = _cif_column(tags, "_geom_bond_site_symmetry_2")
    bonds: list[dict[str, Any]] | None
    if left is None and right is None:
        bonds = None
    elif left is None or right is None or len(left) != len(right):
        raise _Blocked("CIF_BOND_LOOP_INVALID", "_geom_bond atom-site label columns are incomplete")
    else:
        if bond_types is not None and len(bond_types) != len(left):
            raise _Blocked("CIF_BOND_LOOP_INVALID", "_geom_bond_type row count does not match atom labels")
        if sym1 is not None and len(sym1) != len(left):
            raise _Blocked("CIF_BOND_LOOP_INVALID", "first _geom_bond symmetry column has the wrong row count")
        if sym2 is not None and len(sym2) != len(left):
            raise _Blocked("CIF_BOND_LOOP_INVALID", "second _geom_bond symmetry column has the wrong row count")
        bonds = []
        for index, (atom1, atom2) in enumerate(zip(left, right)):
            atom1, atom2 = str(atom1), str(atom2)
            if atom1 not in by_label or atom2 not in by_label or atom1 == atom2:
                raise _Blocked("CIF_BOND_LOOP_INVALID", f"_geom_bond row {index + 1} refers to unknown or identical atom labels")
            for symmetry in (
                sym1[index] if sym1 is not None else None,
                sym2[index] if sym2 is not None else None,
            ):
                if symmetry not in (None, "", ".", "?", "1", "1_555"):
                    raise _Blocked(
                        "CIF_SYMMETRY_BOND_UNSUPPORTED",
                        "non-identity symmetry-coded CIF bonds cannot be represented as an intrafragment source graph",
                    )
            pair = tuple(sorted((atom1, atom2)))
            if any(tuple(sorted((item["atom1_source_atom_id"], item["atom2_source_atom_id"]))) == pair for item in bonds):
                raise _Blocked("CIF_BOND_LOOP_INVALID", f"duplicate _geom_bond row for {pair}")
            bonds.append({
                "atom1_source_atom_id": atom1,
                "atom2_source_atom_id": atom2,
                "bond_order": _cif_bond_order(bond_types[index]) if bond_types is not None else None,
                "source_bond_index": index,
            })

    cell = getattr(atoms_obj, "cell", None)
    cell_matrix = cell.array.tolist() if cell is not None else None
    pbc = getattr(atoms_obj, "pbc", None)
    pbc_values = pbc.tolist() if pbc is not None else None
    try:
        version = importlib_metadata.version("ase")
    except importlib_metadata.PackageNotFoundError:
        version = "UNKNOWN"
    geometry = {
        "coordinate_unit": "fractional_or_angstrom_per_source_atom",
        "atoms": coordinate_rows,
        "cell_matrix_angstrom": cell_matrix,
        "pbc": pbc_values,
        "cell_parameters": dict(parsed.get("cell") or {}),
        "symmetry": dict(parsed.get("symmetry") or {}),
        "disorder_status": parsed.get("disorder_status"),
    }
    return _ParsedSource(
        parser_name="ASE CIF parser via existing COD _parse_cif",
        parser_version=version,
        parser_license="LGPL-2.1-or-later",
        atoms=tuple(atoms),
        bonds=tuple(bonds) if bonds is not None else None,
        geometry=geometry,
        format_id="cif",
    )


def _parse_mol_sdf(source: VerifiedSourceArtifact, format_id: str) -> _ParsedSource:
    try:
        from rdkit import Chem, rdBase
    except ImportError as exc:
        raise _Blocked("DEPENDENCY_UNAVAILABLE", "MOL/SDF extraction requires RDKit; install the optional RDKit dependency") from exc
    payload = source.content_bytes
    if payload.count(b"$$$$") > 1:
        raise _Blocked("MULTI_RECORD_SDF_UNSUPPORTED", "one extraction request must target exactly one MOL/SDF record")
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise _Blocked("SOURCE_PARSE_FAILED", "MOL/SDF source is not valid UTF-8 text") from exc
    mol = Chem.MolFromMolBlock(text, sanitize=False, removeHs=False, strictParsing=True)
    if mol is None or mol.GetNumAtoms() < 1:
        raise _Blocked("SOURCE_PARSE_FAILED", "RDKit could not parse a complete MOL/SDF connection table")
    atoms: list[dict[str, Any]] = []
    for index, atom in enumerate(mol.GetAtoms()):
        element = atom.GetSymbol()
        if not _ELEMENT_RE.fullmatch(element):
            raise _Blocked("SOURCE_PARSE_FAILED", f"RDKit returned an invalid element at atom index {index}")
        atoms.append({
            "source_atom_id": f"sdf_atom_{index + 1:04d}",
            "source_row_index": index,
            "element": element,
            "formal_charge": int(atom.GetFormalCharge()),
        })
    bonds: list[dict[str, Any]] = []
    for index, bond in enumerate(mol.GetBonds()):
        order_value = float(bond.GetBondTypeAsDouble())
        if not math.isfinite(order_value):
            raise _Blocked("SOURCE_PARSE_FAILED", f"RDKit returned an invalid bond order at bond index {index}")
        order: int | float | str = (
            "AROMATIC" if bond.GetIsAromatic()
            else int(order_value) if order_value.is_integer()
            else order_value
        )
        bonds.append({
            "atom1_source_atom_id": f"sdf_atom_{bond.GetBeginAtomIdx() + 1:04d}",
            "atom2_source_atom_id": f"sdf_atom_{bond.GetEndAtomIdx() + 1:04d}",
            "bond_order": order,
            "source_bond_index": index,
        })
    coordinates: list[dict[str, Any]] = []
    if mol.GetNumConformers():
        conformer = mol.GetConformer()
        for index in range(mol.GetNumAtoms()):
            point = conformer.GetAtomPosition(index)
            coordinates.append({
                "source_atom_id": f"sdf_atom_{index + 1:04d}",
                "source_row_index": index,
                "coordinates": [float(point.x), float(point.y), float(point.z)],
                "coordinate_kind": "cartesian",
                "coordinate_unit": "angstrom",
            })
    try:
        from rdkit import __version__ as rdkit_version
    except ImportError:
        rdkit_version = getattr(rdBase, "rdkitVersion", "UNKNOWN")
    geometry = {
        "coordinate_unit": "angstrom",
        "atoms": coordinates,
        "cell_matrix_angstrom": None,
        "pbc": [False, False, False],
        "record_title": mol.GetProp("_Name") if mol.HasProp("_Name") else None,
        "coordinates_status": "PRESENT" if coordinates else "NOT_PRESENT_IN_SOURCE",
    }
    return _ParsedSource(
        parser_name="RDKit Chem.MolFromMolBlock",
        parser_version=str(rdkit_version),
        parser_license="BSD-3-Clause",
        atoms=tuple(atoms),
        bonds=tuple(bonds),
        geometry=geometry,
        format_id=format_id,
    )


def _parse_source(source: VerifiedSourceArtifact) -> _ParsedSource:
    format_id = _format_id(source)
    if format_id == "cif":
        return _parse_cif(source)
    if format_id in {"mol", "sdf"}:
        return _parse_mol_sdf(source, format_id)
    raise _Blocked("UNSUPPORTED_FORMAT", f"no maintained, tested parser is registered for format_id={source.format_id!r}")


def _select_atoms(parsed: _ParsedSource, request: FragmentExtractionRequest) -> list[Mapping[str, Any]]:
    by_id = {str(item["source_atom_id"]): item for item in parsed.atoms}
    if request.source_atom_ids is not None:
        missing = [item for item in request.source_atom_ids if item not in by_id]
        if missing:
            raise _Blocked("INVALID_SELECTION_SCOPE", f"source atom IDs are absent from this Artifact: {missing}")
        chosen = set(request.source_atom_ids)
    elif request.selection_rule and request.selection_rule.get("kind") == "all_atoms":
        chosen = set(by_id)
    elif request.selection_rule and request.selection_rule.get("kind") == "label_prefix":
        if parsed.format_id != "cif":
            raise _Blocked("INVALID_SELECTION_SCOPE", "label_prefix selection is only supported for CIF source labels")
        prefix = str(request.selection_rule["value"])
        chosen = {identifier for identifier in by_id if identifier.startswith(prefix)}
        if not chosen:
            raise _Blocked("INVALID_SELECTION_SCOPE", f"no CIF atom labels begin with {prefix!r}")
    else:
        raise _Blocked("INVALID_SELECTION_SCOPE", "unsupported extraction selection rule")
    selected = [item for item in parsed.atoms if item["source_atom_id"] in chosen]
    if not selected:
        raise _Blocked("INVALID_SELECTION_SCOPE", "the extraction request selected no source atoms")
    return selected


def _make_record(
    source: VerifiedSourceArtifact,
    source_ref: Mapping[str, Any],
    parsed: _ParsedSource,
    request: FragmentExtractionRequest,
    selected_atoms: Sequence[Mapping[str, Any]],
    *,
    evidence_ref: Mapping[str, Any],
    donor_provenance: Mapping[str, Any] | None,
    anchor_provenance: Mapping[str, Any] | None,
) -> dict[str, Any]:
    selected_ids = [str(item["source_atom_id"]) for item in selected_atoms]
    selected_set = set(selected_ids)
    if len(selected_ids) != len(selected_set):
        raise _Blocked("ATOM_LINEAGE_INVALID", "parser returned duplicate source atom identities")
    donors = list(request.donor_atom_ids)
    if any(item not in selected_set for item in donors):
        raise _Blocked("INVALID_DONOR_MAPPING", "donor_atom_ids must be a subset of the explicitly selected source atoms")
    anchor = request.metal_anchor_atom_id
    if anchor is not None and anchor not in selected_set:
        raise _Blocked("INVALID_ANCHOR_MAPPING", "metal_anchor_atom_id must be a selected source atom")

    atom_rows: list[dict[str, Any]] = []
    for atom in selected_atoms:
        atom_id = str(atom["source_atom_id"])
        row: dict[str, Any] = {
            "source_atom_id": atom_id,
            "element": str(atom["element"]),
            "formal_charge": atom.get("formal_charge"),
        }
        if atom.get("formal_charge") is not None:
            row["formal_charge_provenance"] = {
                "evidence_ref_ids": [str(evidence_ref["evidence_id"])],
                "decision_record_ids": [],
            }
        atom_rows.append(row)

    bonds: list[dict[str, Any]] = []
    source_bond_indices: list[int] = []
    connectivity_status = "EXPLICIT" if parsed.bonds is not None else "UNRESOLVED"
    if parsed.bonds is not None:
        for bond in parsed.bonds:
            left = str(bond["atom1_source_atom_id"])
            right = str(bond["atom2_source_atom_id"])
            if left in selected_set and right in selected_set:
                bonds.append({
                    "atom1_source_atom_id": left,
                    "atom2_source_atom_id": right,
                    "bond_order": bond.get("bond_order"),
                    "provenance": {
                        "evidence_ref_ids": [str(evidence_ref["evidence_id"])],
                        "decision_record_ids": [],
                    },
                })
                source_bond_indices.append(int(bond["source_bond_index"]))
    graph_body = {
        "atoms": [
            {"source_atom_id": row["source_atom_id"], "element": row["element"]}
            for row in atom_rows
        ],
        "bonds": bonds,
        "connectivity_status": connectivity_status,
    }
    atom_map = {
        item: "fragment-atom-" + sha256(f"{request.fragment_id}\0{item}".encode("utf-8")).hexdigest()[:20]
        for item in selected_ids
    }
    geometry_by_id = {
        str(item["source_atom_id"]): dict(item)
        for item in parsed.geometry.get("atoms", [])
        if isinstance(item, Mapping) and item.get("source_atom_id") in selected_set
    }
    unresolved_fields: list[dict[str, str]] = []
    if connectivity_status == "UNRESOLVED":
        unresolved_fields.append({
            "field": "internal_connectivity",
            "status": "FRAGMENT_GRAPH_UNRESOLVED",
            "reason": "The CIF source has no explicit _geom_bond atom-site bond loop; no distance-derived bonds were created.",
        })
    if parsed.format_id in {"mol", "sdf"} and not geometry_by_id:
        unresolved_fields.append({
            "field": "coordinates",
            "status": "NOT_PRESENT_IN_SOURCE",
            "reason": "The MOL/SDF record contains no coordinate conformer.",
        })

    builder: dict[str, Any] = {
        "source_geometry": {
            "format_id": parsed.format_id,
            "coordinate_unit": parsed.geometry.get("coordinate_unit"),
            "atoms": [geometry_by_id[item] for item in selected_ids if item in geometry_by_id],
            "cell_matrix_angstrom": parsed.geometry.get("cell_matrix_angstrom"),
            "pbc": parsed.geometry.get("pbc"),
            "cell_parameters": parsed.geometry.get("cell_parameters"),
            "symmetry": parsed.geometry.get("symmetry"),
            "disorder_status": parsed.geometry.get("disorder_status"),
        },
        "source_atom_id_to_fragment_atom_id": atom_map,
        "source_bond_indices": source_bond_indices,
        "donor_provenance": dict(donor_provenance) if donor_provenance is not None else None,
        "metal_anchor_provenance": dict(anchor_provenance) if anchor_provenance is not None else None,
        "unresolved_fields": unresolved_fields,
    }
    return {
        "schema_version": FRAGMENT_RECORD_SCHEMA_VERSION,
        "fragment_id": request.fragment_id,
        "role": request.role,
        "source": dict(source_ref),
        "evidence_ref": dict(evidence_ref),
        "parser": {
            "name": parsed.parser_name,
            "version": parsed.parser_version,
            "format_id": parsed.format_id,
            "license": parsed.parser_license,
        },
        "extraction": {
            "method": "explicit-source-atom-selection",
            "version": EXTRACTION_POLICY_VERSION,
            "source_sha256": source.sha256,
            "source_byte_size": source.byte_size,
            "selection": (
                {"source_atom_ids": selected_ids}
                if request.source_atom_ids is not None
                else dict(request.selection_rule or {})
            ),
            "source_atom_id_to_fragment_atom_id": atom_map,
            "source_bond_indices": source_bond_indices,
            "fragment_graph_sha256": _json_sha256(graph_body),
            "unresolved_fields": unresolved_fields,
            "fragment_record_schema_blob_sha": FRAGMENT_RECORD_SCHEMA_BLOB_SHA,
        },
        "atoms": atom_rows,
        "atom_ids": selected_ids,
        "connectivity_status": connectivity_status,
        "bonds": bonds,
        "donor_atom_ids": donors,
        "metal_anchor_atom_id": anchor,
        "builder": builder,
    }


def extract_fragment_records(
    verified_sources: Sequence[VerifiedSourceArtifact],
    extraction_requests: Sequence[FragmentExtractionRequest | Mapping[str, Any]],
    *,
    component_plan: Mapping[str, Any],
    approved_decision_records: Sequence[Mapping[str, Any]] = (),
    limits: Mapping[str, Any] | None = None,
) -> FragmentExtractionResult:
    """Extract deterministic FragmentRecords from custody-verified source Artifacts.

    No caller-supplied source path is accepted. Artifact bytes and the local
    source path are both checked against the verified Data_analysis record.
    EvidenceRefs and approved DecisionRecords must already exist in the exact
    supplied ComponentPlan; the extractor cannot create or approve either.
    """
    records: list[Mapping[str, Any]] = []
    issues: list[FragmentExtractionIssue] = []
    cache: dict[str, _ParsedSource] = {}
    source_index: dict[str, VerifiedSourceArtifact] = {}
    try:
        bounded = _normalise_limits(limits)
        if not isinstance(verified_sources, Sequence) or isinstance(verified_sources, (str, bytes)):
            raise _Blocked("INVALID_INPUT", "verified_sources must be a sequence")
        if not isinstance(extraction_requests, Sequence) or isinstance(extraction_requests, (str, bytes)):
            raise _Blocked("INVALID_INPUT", "extraction_requests must be a sequence")
        if len(extraction_requests) > bounded["max_requests"]:
            raise _Blocked("REQUEST_LIMIT_EXCEEDED", "extraction request count exceeds max_requests")
        for source in verified_sources:
            if not isinstance(source, VerifiedSourceArtifact):
                raise _Blocked("VERIFIED_ARTIFACT_REQUIRED", "verified_sources may contain only VerifiedSourceArtifact values")
            if source.artifact_id in source_index:
                raise _Blocked("DUPLICATE_ARTIFACT", f"duplicate verified Artifact ID {source.artifact_id}")
            source_index[source.artifact_id] = source
        evidence, artifacts, decisions = _component_plan_indexes(component_plan, approved_decision_records)
    except _Blocked as exc:
        issues.append(FragmentExtractionIssue(exc.code, exc.message))
        return FragmentExtractionResult("BLOCKED", (), tuple(issues), _json_sha256([]))

    seen_fragments: set[str] = set()
    for raw_request in extraction_requests:
        request: FragmentExtractionRequest | None = None
        artifact_id: str | None = None
        fragment_id: str | None = None
        try:
            request = _request(raw_request)
            artifact_id, fragment_id = request.artifact_id, request.fragment_id
            if fragment_id in seen_fragments:
                raise _Blocked("DUPLICATE_FRAGMENT_ID", f"duplicate fragment_id {fragment_id!r}")
            seen_fragments.add(fragment_id)
            source = source_index.get(artifact_id)
            if source is None:
                raise _Blocked("UNKNOWN_SOURCE_ARTIFACT", f"Artifact {artifact_id!r} is not in verified_sources")
            source_ref = _verify_source(source, max_source_bytes=bounded["max_source_bytes"])
            artifact_ref = artifacts.get(artifact_id)
            if artifact_ref is None:
                raise _Blocked("UNKNOWN_SOURCE_ARTIFACT", f"Artifact {artifact_id!r} is not in ComponentPlan.source_artifact_refs")
            if str(artifact_ref.get("sha256", "")).lower() != source.sha256.lower():
                raise _Blocked("SOURCE_SHA_MISMATCH", f"ComponentPlan Artifact SHA differs for {artifact_id}")
            evidence_ref = evidence.get(request.evidence_ref_id)
            if evidence_ref is None:
                raise _Blocked("UNKNOWN_EVIDENCE_REF", f"EvidenceRef {request.evidence_ref_id!r} is not in ComponentPlan.source_evidence_refs")
            evidence_artifacts = evidence_ref.get("source_artifact_ids")
            evidence_hashes = evidence_ref.get("source_hashes")
            if (
                not isinstance(evidence_artifacts, list)
                or artifact_id not in evidence_artifacts
                or not isinstance(evidence_hashes, Mapping)
                or str(evidence_hashes.get(artifact_id, "")).lower() != source.sha256.lower()
            ):
                raise _Blocked(
                    "EVIDENCE_ARTIFACT_MISMATCH",
                    "the selected ComponentPlan EvidenceRef must bind this Artifact ID to its exact source-byte SHA-256",
                )
            donor_provenance = (
                _validate_provenance(
                    request.donor_provenance, evidence=evidence, decisions=decisions,
                    label=f"{fragment_id}.donor_atom_ids",
                )
                if request.donor_atom_ids else None
            )
            anchor_provenance = (
                _validate_provenance(
                    request.metal_anchor_provenance, evidence=evidence, decisions=decisions,
                    label=f"{fragment_id}.metal_anchor_atom_id",
                )
                if request.role == "metal" else None
            )
            if artifact_id not in cache:
                cache[artifact_id] = _parse_source(source)
            parsed = cache[artifact_id]
            selected = _select_atoms(parsed, request)
            if len(selected) > bounded["max_atoms_per_fragment"]:
                raise _Blocked("ATOM_LIMIT_EXCEEDED", "selected atom count exceeds max_atoms_per_fragment")
            if parsed.bonds is not None and len(parsed.bonds) > bounded["max_bonds_per_fragment"]:
                raise _Blocked("BOND_LIMIT_EXCEEDED", "source bond count exceeds max_bonds_per_fragment")
            if parsed.format_id == "cif":
                selected_ids = {item["source_atom_id"] for item in selected}
                selected_disorder: dict[str, list[str]] = {}
                for row in parsed.geometry.get("atoms", []):
                    if row.get("source_atom_id") not in selected_ids:
                        continue
                    group = row.get("disorder_group")
                    if group not in (None, "", ".", "?"):
                        selected_disorder.setdefault(str(group), []).append(str(row["source_atom_id"]))
                ambiguous = {key: value for key, value in selected_disorder.items() if len(value) > 1}
                if ambiguous:
                    raise _Blocked(
                        "AMBIGUOUS_ALTERNATE_SITE",
                        f"selection includes multiple mutually exclusive CIF disorder alternatives: {ambiguous}",
                    )
            record = _make_record(
                source, source_ref, parsed, request, selected,
                evidence_ref=evidence_ref,
                donor_provenance=donor_provenance,
                anchor_provenance=anchor_provenance,
            )
            records.append(record)
            if record["connectivity_status"] == "UNRESOLVED":
                issues.append(FragmentExtractionIssue(
                    "FRAGMENT_GRAPH_UNRESOLVED",
                    f"{fragment_id} preserves source atoms and coordinates but the CIF has no explicit source bond loop",
                    artifact_id,
                    fragment_id,
                ))
        except _Blocked as exc:
            issues.append(FragmentExtractionIssue(exc.code, exc.message, artifact_id, fragment_id))
        except Exception as exc:
            issues.append(FragmentExtractionIssue("EXTRACTION_FAILED", f"{type(exc).__name__}: {exc}", artifact_id, fragment_id))

    if not records:
        status = "BLOCKED"
    elif issues:
        status = "PARTIAL"
    else:
        status = "EXTRACTED"
    return FragmentExtractionResult(
        status=status,
        fragment_records=tuple(records),
        issues=tuple(issues),
        records_sha256=_json_sha256(records),
    )


__all__ = [
    "FRAGMENT_RECORD_SCHEMA_VERSION",
    "FRAGMENT_RECORD_SCHEMA_BLOB_SHA",
    "EXTRACTION_POLICY_VERSION",
    "FragmentExtractionError",
    "FragmentExtractionIssue",
    "FragmentExtractionRequest",
    "FragmentExtractionResult",
    "extract_fragment_records",
]
