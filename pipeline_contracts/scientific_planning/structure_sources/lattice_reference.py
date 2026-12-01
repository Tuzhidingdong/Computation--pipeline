"""Deterministic, provenance-backed elemental lattice-reference resolution.

The Planner-facing resolver is deliberately offline. Refreshing COD data is a
separate, explicit operation; LLM-produced lattice values are never inputs.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any, Mapping, Sequence
import hashlib
import json
import math
import os
import re
import tempfile


LATTICE_RESOLVER_VERSION = "1.0.0"
LATTICE_RESULT_SCHEMA_VERSION = "1.0.0"
LATTICE_CACHE_SCHEMA_VERSION = "1.0.0"

SOURCE_PRIORITIES = {
    "PROJECT_REGISTRY_REFERENCE": 10,
    "APPROVED_PROJECT_DECISION": 10,
    "COMPUTED_BULK_REFERENCE": 10,
    "COD_EXPERIMENTAL_REFERENCE": 20,
    "ASE_REFERENCE_STATE_DEFAULT": 30,
}

_LENGTH_TO_ANGSTROM = {
    "angstrom": 1.0,
    "angstroms": 1.0,
    "å": 1.0,
    "a": 1.0,
    "nm": 10.0,
    "nanometer": 10.0,
    "nanometers": 10.0,
    "pm": 0.01,
    "picometer": 0.01,
    "picometers": 0.01,
    "bohr": 0.529177210903,
    "a0": 0.529177210903,
}
_ANGLE_TO_DEGREES = {
    "degree": 1.0,
    "degrees": 1.0,
    "deg": 1.0,
    "radian": 180.0 / math.pi,
    "radians": 180.0 / math.pi,
    "rad": 180.0 / math.pi,
}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ELEMENT_RE = re.compile(r"^[A-Z][a-z]?$")
_ELEMENT_SYMBOLS = frozenset(
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn "
    "Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce "
    "Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At "
    "Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr Rf Db Sg Bh Hs Mt Ds Rg Cn "
    "Nh Fl Mc Lv Ts Og".split()
)
_STRUCTURE_ALIASES = {
    "face centered cubic": "fcc",
    "face centred cubic": "fcc",
    "body centered cubic": "bcc",
    "body centred cubic": "bcc",
    "hexagonal close packed": "hcp",
    "simple cubic": "sc",
    "diamond cubic": "diamond",
}


class LatticeReferenceError(ValueError):
    """Invalid lattice-reference request or source record."""


class LatticeCacheIntegrityError(LatticeReferenceError):
    """Immutable COD cache content failed identity or hash verification."""


@dataclass(frozen=True)
class LatticeReferenceRequest:
    """Explicit lattice context; values are never authored by the LLM."""

    element: str
    crystal_structure: str | None = None
    phase: str | None = None
    temperature_kelvin: float | None = None
    temperature_tolerance_kelvin: float = 2.0
    method_context: Mapping[str, Any] = field(default_factory=dict)
    target_constructor: str | None = None
    requires_single_lattice: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.element, str) or not _ELEMENT_RE.fullmatch(self.element):
            raise LatticeReferenceError("element must be an explicit chemical element symbol")
        if self.element not in _ELEMENT_SYMBOLS:
            raise LatticeReferenceError(f"unknown element symbol: {self.element}")
        for name in ("crystal_structure", "phase", "target_constructor"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise LatticeReferenceError(f"{name} must be a non-empty string when supplied")
        if self.temperature_kelvin is not None:
            value = _finite_number("temperature_kelvin", self.temperature_kelvin)
            if value <= 0:
                raise LatticeReferenceError("temperature_kelvin must be positive")
        tolerance = _finite_number(
            "temperature_tolerance_kelvin", self.temperature_tolerance_kelvin
        )
        if tolerance < 0:
            raise LatticeReferenceError("temperature_tolerance_kelvin cannot be negative")
        if not isinstance(self.method_context, Mapping):
            raise LatticeReferenceError("method_context must be a mapping")
        if not isinstance(self.requires_single_lattice, bool):
            raise LatticeReferenceError("requires_single_lattice must be boolean")
        _canonical_json(dict(self.method_context))

    def as_dict(self) -> dict[str, Any]:
        return {
            "element": self.element,
            "crystal_structure": _normalise_structure(self.crystal_structure),
            "phase": _normalise_phase(self.phase),
            "temperature_kelvin": self.temperature_kelvin,
            "temperature_tolerance_kelvin": float(self.temperature_tolerance_kelvin),
            "method_context": _jsonable(dict(self.method_context)),
            "target_constructor": self.target_constructor,
            "requires_single_lattice": self.requires_single_lattice,
        }


@dataclass(frozen=True)
class CachedCODLatticeRecord:
    """Offline cache projection carrying immutable raw CIF bytes and provenance."""

    source_record: Mapping[str, Any]
    cif_bytes: bytes
    cod_context: Mapping[str, Any]
    cache_record_sha256: str
    discovery_receipt: Mapping[str, Any] | None = None
    artifact_ref: Mapping[str, Any] | None = None
    evidence_ref: Mapping[str, Any] | None = None


def _finite_number(name: str, value: Any) -> float:
    if isinstance(value, bool):
        raise LatticeReferenceError(f"{name} must be numeric, not boolean")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise LatticeReferenceError(f"{name} must be numeric") from exc
    if not math.isfinite(number):
        raise LatticeReferenceError(f"{name} must be finite")
    return number


def _jsonable(value: Any) -> Any:
    if is_dataclass(value):
        return _jsonable(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (str, int, bool)):
        return value
    # Accept NumPy scalar/array metadata without making NumPy a resolver dependency.
    if hasattr(value, "tolist") and callable(value.tolist):
        return _jsonable(value.tolist())
    if hasattr(value, "item") and callable(value.item):
        return _jsonable(value.item())
    if isinstance(value, float):
        if not math.isfinite(value):
            raise LatticeReferenceError("non-finite values cannot enter provenance JSON")
        return value
    raise LatticeReferenceError(f"value of type {type(value).__name__} is not JSON-safe")


def _canonical_json(value: Any) -> str:
    return json.dumps(
        _jsonable(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_json(value: Any) -> str:
    return _sha256_bytes(_canonical_json(value).encode("utf-8"))


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value))


def _normalise_structure(value: Any) -> str | None:
    if value is None:
        return None
    token = " ".join(str(value).strip().casefold().replace("_", " ").replace("-", " ").split())
    if not token:
        return None
    return _STRUCTURE_ALIASES.get(token, token)


def _normalise_phase(value: Any) -> str | None:
    if value is None:
        return None
    token = " ".join(str(value).strip().casefold().replace("_", " ").split())
    return token or None


_CONSTRUCTOR_REFERENCE_STRUCTURES = {
    "facecenteredcubic": frozenset({"fcc"}),
    "bodycenteredcubic": frozenset({"bcc"}),
    "simplecubic": frozenset({"sc"}),
    "octahedron": frozenset({"fcc"}),
    "wulffconstruction": frozenset({"fcc", "bcc", "sc"}),
}


def _constructor_context_mismatch(
    request: LatticeReferenceRequest,
    crystal_structure: str | None,
) -> str | None:
    constructor = request.target_constructor
    if constructor is None:
        return None
    token = re.sub(r"[^a-z0-9]", "", constructor.casefold().split(".")[-1])
    supported = _CONSTRUCTOR_REFERENCE_STRUCTURES.get(token)
    if supported is None:
        return "TARGET_CONSTRUCTOR_REFERENCE_COMPATIBILITY_NOT_REGISTERED"
    if crystal_structure not in supported:
        return "TARGET_CONSTRUCTOR_STRUCTURE_MISMATCH"
    return None


def _request_from_value(value: LatticeReferenceRequest | Mapping[str, Any]) -> LatticeReferenceRequest:
    if isinstance(value, LatticeReferenceRequest):
        return value
    if not isinstance(value, Mapping):
        raise TypeError("request must be LatticeReferenceRequest or a mapping")
    allowed = {
        "element", "crystal_structure", "phase", "temperature_kelvin",
        "temperature_tolerance_kelvin", "method_context", "target_constructor",
        "requires_single_lattice",
    }
    unexpected = sorted(set(value) - allowed)
    if unexpected:
        raise LatticeReferenceError(
            "request contains unsupported fields (LLM lattice values are not accepted): "
            + ", ".join(unexpected)
        )
    return LatticeReferenceRequest(**dict(value))


def _scalar_source_value(value: Any) -> Any:
    if hasattr(value, "tolist") and callable(value.tolist):
        value = value.tolist()
    if isinstance(value, (list, tuple)):
        distinct = {
            str(item).strip(): item
            for item in value if item not in (None, "", ".", "?")
        }
        if len(distinct) != 1:
            return None
        value = next(iter(distinct.values()))
    return None if value in (None, "", ".", "?") else value


def _lookup_scalar_with_key(
    mappings: Sequence[Mapping[str, Any]], aliases: set[str]
) -> tuple[Any, str | None]:
    for mapping in mappings:
        local: list[tuple[str, Any]] = []
        for key, raw_value in mapping.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(key).casefold())
            if normalized not in aliases:
                continue
            value = _scalar_source_value(raw_value)
            if value is not None:
                local.append((normalized, value))
        if local:
            normalized_values = {str(value).strip().casefold() for _, value in local}
            if len(normalized_values) != 1:
                return None, None
            return local[0][1], local[0][0]
    return None, None


def _lookup_scalar(mappings: Sequence[Mapping[str, Any]], aliases: set[str]) -> Any:
    return _lookup_scalar_with_key(mappings, aliases)[0]


def _extract_cod_context(source_metadata: Mapping[str, Any], cif_tags: Mapping[str, Any]) -> dict[str, Any]:
    mappings = (source_metadata, cif_tags)
    phase = _lookup_scalar(mappings, {
        "phase", "phasename", "crystalphase", "polymorph", "polymorphname",
        "chemicalphase", "codphase",
    })
    structure = _lookup_scalar(mappings, {
        "crystalstructure", "structuretype", "chemicalstructuretype",
        "codcrystalstructure", "crystalprototype", "structureprototype",
    })
    temperature, temperature_key = _lookup_scalar_with_key(mappings, {
        "temperaturekelvin", "diffrnambienttemperature", "cellmeasurementtemperature",
        "diffrntemperature", "refinels temperature".replace(" ", ""),
    })
    temperature_unit = _lookup_scalar(mappings, {
        "temperatureunit", "temperatureunits", "diffrnambienttemperatureunit",
    })
    temperature_kelvin = None
    if temperature is not None:
        try:
            raw_temperature = _finite_number("COD temperature", temperature)
            # CIF ambient/measurement-temperature fields use kelvin. Generic
            # metadata keys require an explicit temperature_unit.
            raw_key_is_cif = temperature_key in {
                "diffrnambienttemperature", "cellmeasurementtemperature",
                "diffrntemperature", "refinelstemperature",
            }
            unit = "kelvin" if raw_key_is_cif else str(temperature_unit or "").strip().casefold()
            if unit in {"k", "kelvin", "kelvins"}:
                temperature_kelvin = raw_temperature
            elif unit in {"c", "degc", "celsius", "degree celsius"}:
                temperature_kelvin = raw_temperature + 273.15
        except LatticeReferenceError:
            temperature_kelvin = None
    return {
        "phase": _normalise_phase(phase),
        "crystal_structure": _normalise_structure(structure),
        "temperature_kelvin": temperature_kelvin,
    }


def _normalise_cell(
    lattice_parameters: Mapping[str, Any],
    *,
    length_unit: str,
    angle_unit: str,
) -> dict[str, Any]:
    if not isinstance(lattice_parameters, Mapping):
        raise LatticeReferenceError("lattice_parameters must be a mapping")
    aliases = {
        "a": ("a", "a_angstrom", "a_length"),
        "b": ("b", "b_angstrom", "b_length"),
        "c": ("c", "c_angstrom", "c_length"),
        "alpha": ("alpha", "alpha_degrees"),
        "beta": ("beta", "beta_degrees"),
        "gamma": ("gamma", "gamma_degrees"),
    }
    lowered = {str(key).casefold(): value for key, value in lattice_parameters.items()}
    raw: dict[str, Any] = {}
    for target, accepted in aliases.items():
        found = [lowered[key] for key in accepted if key in lowered]
        if not found:
            raise LatticeReferenceError(
                f"lattice_parameters must explicitly contain {target}; full cell metrics are required"
            )
        if any(float(item) != float(found[0]) for item in found[1:]):
            raise LatticeReferenceError(f"conflicting aliases for lattice parameter {target}")
        raw[target] = found[0]

    length_key = str(length_unit).strip().casefold()
    angle_key = str(angle_unit).strip().casefold()
    if length_key not in _LENGTH_TO_ANGSTROM:
        raise LatticeReferenceError(f"unsupported explicit length unit: {length_unit!r}")
    if angle_key not in _ANGLE_TO_DEGREES:
        raise LatticeReferenceError(f"unsupported explicit angle unit: {angle_unit!r}")
    length_factor = _LENGTH_TO_ANGSTROM[length_key]
    angle_factor = _ANGLE_TO_DEGREES[angle_key]
    cell = {
        "a": _finite_number("lattice_parameters.a", raw["a"]) * length_factor,
        "b": _finite_number("lattice_parameters.b", raw["b"]) * length_factor,
        "c": _finite_number("lattice_parameters.c", raw["c"]) * length_factor,
        "alpha": _finite_number("lattice_parameters.alpha", raw["alpha"]) * angle_factor,
        "beta": _finite_number("lattice_parameters.beta", raw["beta"]) * angle_factor,
        "gamma": _finite_number("lattice_parameters.gamma", raw["gamma"]) * angle_factor,
        "length_unit": "angstrom",
        "angle_unit": "degree",
    }
    if any(cell[key] <= 0 for key in ("a", "b", "c")):
        raise LatticeReferenceError("all three cell lengths must be positive")
    if any(not 0 < cell[key] < 180 for key in ("alpha", "beta", "gamma")):
        raise LatticeReferenceError("all three cell angles must be between 0 and 180 degrees")
    return cell


def _scalar_cubic_lattice_constant(cell: Mapping[str, Any]) -> float | None:
    lengths = [float(cell[key]) for key in ("a", "b", "c")]
    angles = [float(cell[key]) for key in ("alpha", "beta", "gamma")]
    if (
        max(lengths) - min(lengths) <= 1e-8
        and all(abs(angle - 90.0) <= 1e-8 for angle in angles)
    ):
        return lengths[0]
    return None


def _context_compatibility(
    request: LatticeReferenceRequest,
    *,
    phase: str | None,
    crystal_structure: str | None,
    temperature_kelvin: float | None,
) -> str | None:
    requested_structure = _normalise_structure(request.crystal_structure)
    requested_phase = _normalise_phase(request.phase)
    if requested_structure is not None and crystal_structure != requested_structure:
        return "CRYSTAL_STRUCTURE_NOT_EXPLICITLY_MATCHED"
    if requested_phase is not None and phase != requested_phase:
        return "PHASE_NOT_EXPLICITLY_MATCHED"
    if request.temperature_kelvin is not None:
        if temperature_kelvin is None:
            return "REQUESTED_TEMPERATURE_NOT_RECORDED"
        if abs(float(temperature_kelvin) - float(request.temperature_kelvin)) > float(
            request.temperature_tolerance_kelvin
        ):
            return "TEMPERATURE_OUTSIDE_REQUESTED_TOLERANCE"
    constructor_mismatch = _constructor_context_mismatch(request, crystal_structure)
    if constructor_mismatch:
        return constructor_mismatch
    return None


def _method_compatibility(
    request: LatticeReferenceRequest,
    method_context: Mapping[str, Any],
    source_type: str,
) -> tuple[str | None, str]:
    if not isinstance(method_context, Mapping):
        return "PROJECT_METHOD_CONTEXT_INVALID", "INVALID"
    requested = dict(request.method_context)
    supplied = dict(method_context or {})
    if not requested:
        return None, "NOT_REQUESTED"
    if not supplied:
        if source_type == "COMPUTED_BULK_REFERENCE":
            return "COMPUTED_REFERENCE_METHOD_CONTEXT_MISSING", "MISSING"
        return None, "NOT_METHOD_SPECIFIC"
    for key, expected in requested.items():
        if key not in supplied:
            if source_type == "COMPUTED_BULK_REFERENCE":
                return "COMPUTED_REFERENCE_METHOD_CONTEXT_INCOMPLETE", "PARTIAL"
            return None, "PARTIAL_NOT_METHOD_SPECIFIC"
        if _canonical_json(supplied[key]) != _canonical_json(expected):
            return "TARGET_METHOD_CONTEXT_MISMATCH", "MISMATCH"
    return None, "EXACT_MATCH"


def _candidate_id(payload: Mapping[str, Any]) -> str:
    return "LRC-" + _sha256_json(payload)[:24]


def _make_candidate(
    *,
    source_type: str,
    element: str,
    phase: str | None,
    crystal_structure: str | None,
    temperature_kelvin: float | None,
    cell: Mapping[str, Any],
    source: Mapping[str, Any],
    reference_semantics: str,
    method_compatibility: str,
    method_context: Mapping[str, Any] | None = None,
    space_group: Mapping[str, Any] | None = None,
    parser_or_dataset_version: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    identity = {
        "source_type": source_type,
        "element": element,
        "phase": phase,
        "crystal_structure": crystal_structure,
        "temperature_kelvin": temperature_kelvin,
        "lattice_parameters": dict(cell),
        "source": _jsonable(dict(source)),
        "method_context": _jsonable(dict(method_context or {})),
        "space_group": _jsonable(dict(space_group or {})),
        "parser_or_dataset_version": _jsonable(dict(parser_or_dataset_version or {})),
    }
    candidate = {
        "candidate_id": _candidate_id(identity),
        "source_type": source_type,
        "source_priority": SOURCE_PRIORITIES[source_type],
        "reference_semantics": reference_semantics,
        "element": element,
        "phase": phase,
        "crystal_structure": crystal_structure,
        "temperature_kelvin": temperature_kelvin,
        "lattice_parameters": dict(cell),
        "lattice_constant_angstrom": _scalar_cubic_lattice_constant(cell),
        "method_context": _jsonable(dict(method_context or {})),
        "method_compatibility": method_compatibility,
        "space_group": _jsonable(dict(space_group or {})),
        "source": _jsonable(dict(source)),
        "parser_or_dataset_version": _jsonable(dict(parser_or_dataset_version or {})),
    }
    candidate["candidate_sha256"] = _sha256_json(candidate)
    return candidate


def _project_candidate(
    record: Mapping[str, Any], request: LatticeReferenceRequest
) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(record, Mapping):
        return None, "PROJECT_SOURCE_NOT_A_MAPPING"
    origin = str(record.get("origin") or record.get("value_origin") or "").strip().casefold()
    if "llm" in origin or str(record.get("source_type", "")).upper().startswith("LLM"):
        return None, "LLM_ORIGINATED_LATTICE_VALUES_ARE_NOT_AUTHORITATIVE"
    source_type = str(record.get("source_type") or "").strip().upper()
    if source_type not in {
        "PROJECT_REGISTRY_REFERENCE", "APPROVED_PROJECT_DECISION", "COMPUTED_BULK_REFERENCE"
    }:
        return None, "UNSUPPORTED_PROJECT_SOURCE_TYPE"
    if str(record.get("element") or "") != request.element:
        return None, "ELEMENT_MISMATCH"
    if source_type == "APPROVED_PROJECT_DECISION":
        status = str(record.get("decision_status") or "").strip().upper()
        if status not in {"APPROVED", "FINAL_APPROVED"} or not record.get("approval_ref"):
            return None, "PROJECT_DECISION_NOT_EXPLICITLY_APPROVED"
    if source_type == "COMPUTED_BULK_REFERENCE":
        if not record.get("artifact_id") or not _is_sha256(record.get("structure_sha256")):
            return None, "COMPUTED_REFERENCE_MISSING_STRUCTURE_ARTIFACT_LINEAGE"
    source_sha = record.get("source_sha256") or record.get("structure_sha256")
    if not _is_sha256(source_sha):
        return None, "PROJECT_SOURCE_SHA256_MISSING_OR_INVALID"
    source_id = str(record.get("record_id") or record.get("decision_id") or "").strip()
    if not source_id:
        return None, "PROJECT_SOURCE_RECORD_ID_MISSING"
    phase = _normalise_phase(record.get("phase"))
    structure = _normalise_structure(record.get("crystal_structure"))
    raw_temperature = record.get("temperature_kelvin")
    try:
        temperature = (
            _finite_number("project reference temperature_kelvin", raw_temperature)
            if raw_temperature is not None else None
        )
    except LatticeReferenceError as exc:
        return None, f"PROJECT_REFERENCE_TEMPERATURE_INVALID: {exc}"
    mismatch = _context_compatibility(
        request,
        phase=phase,
        crystal_structure=structure,
        temperature_kelvin=temperature,
    )
    if mismatch:
        return None, mismatch
    method = record.get("method_context") or {}
    method_error, method_status = _method_compatibility(request, method, source_type)
    if method_error:
        return None, method_error
    try:
        cell = _normalise_cell(
            record.get("lattice_parameters") or {},
            length_unit=record.get("length_unit") or "",
            angle_unit=record.get("angle_unit") or "",
        )
    except (LatticeReferenceError, TypeError, ValueError) as exc:
        return None, f"INVALID_PROJECT_CELL_PARAMETERS: {exc}"
    reference_semantics = {
        "PROJECT_REGISTRY_REFERENCE": "PROJECT_REGISTRY_REFERENCE",
        "APPROVED_PROJECT_DECISION": (
            "PROJECT_DFT_APPROVED_VALUE"
            if str(record.get("value_role") or "").upper() == "DFT_OPTIMIZED"
            and method_status == "EXACT_MATCH"
            else "PROJECT_APPROVED_REFERENCE"
        ),
        "COMPUTED_BULK_REFERENCE": "COMPUTED_BULK_REFERENCE",
    }[source_type]
    evidence_ref = record.get("evidence_ref")
    evidence_ref_mapping = evidence_ref if isinstance(evidence_ref, Mapping) else {}
    evidence_ref_id = (
        record.get("evidence_ref_id")
        or evidence_ref_mapping.get("evidence_id")
        or getattr(evidence_ref, "evidence_id", None)
    )
    source_artifact_ids = (
        record.get("source_artifact_ids")
        or evidence_ref_mapping.get("source_artifact_ids")
        or getattr(evidence_ref, "source_artifact_ids", None)
    )
    source = {
        "database": record.get("source_database") or "PROJECT",
        "record_id": source_id,
        "evidence_ref_id": evidence_ref_id,
        "evidence_ref": _jsonable(evidence_ref) if evidence_ref is not None else None,
        "source_artifact_ids": _jsonable(source_artifact_ids) if source_artifact_ids is not None else [],
        "source_sha256": source_sha.lower(),
        "source_uri": record.get("source_uri"),
        "artifact_id": record.get("artifact_id"),
        "structure_sha256": record.get("structure_sha256"),
        "approval_ref": record.get("approval_ref"),
        "approved_by": record.get("approved_by"),
        "license": record.get("license"),
        "retrieved_at_utc": record.get("retrieved_at_utc"),
        "source_locator": record.get("source_locator"),
    }
    return _make_candidate(
        source_type=source_type,
        element=request.element,
        phase=phase,
        crystal_structure=structure,
        temperature_kelvin=temperature,
        cell=cell,
        source=source,
        method_context=method,
        space_group=(
            record.get("space_group")
            if isinstance(record.get("space_group"), Mapping)
            else {
                "symbol": record.get("space_group_symbol"),
                "number": record.get("space_group_number"),
            }
        ),
        reference_semantics=reference_semantics,
        method_compatibility=method_status,
    ), None


def _coerce_cod_input(raw: Any) -> tuple[Mapping[str, Any], bytes, Mapping[str, Any], Mapping[str, Any] | None, str]:
    if isinstance(raw, CachedCODLatticeRecord):
        record = raw.source_record
        cif_bytes = raw.cif_bytes
        context = raw.cod_context
        artifact_ref = raw.artifact_ref
        cache_sha = raw.cache_record_sha256
    elif hasattr(raw, "record") and hasattr(raw, "cif_bytes"):
        record = raw.as_record() if callable(getattr(raw, "as_record", None)) else raw.record
        cif_bytes = raw.cif_bytes
        atoms = getattr(raw, "atoms", None)
        tags = getattr(atoms, "info", {}) if atoms is not None else {}
        source = record.get("source", {}) if isinstance(record, Mapping) else {}
        context = _extract_cod_context(
            source.get("source_metadata", {}) if isinstance(source, Mapping) else {},
            tags if isinstance(tags, Mapping) else {},
        )
        artifact_ref = None
        cache_sha = _sha256_json({
            "record_type": record.get("record_type") if isinstance(record, Mapping) else None,
            "cod_id": source.get("cod_id") if isinstance(source, Mapping) else None,
            "cif_sha256": _sha256_bytes(cif_bytes) if isinstance(cif_bytes, bytes) else None,
            "context": context,
        })
    elif isinstance(raw, Mapping):
        if isinstance(raw.get("source_record"), Mapping) and isinstance(raw.get("cif_bytes"), bytes):
            record = raw["source_record"]
            cif_bytes = raw["cif_bytes"]
            context = raw.get("cod_context") or {}
            artifact_ref = raw.get("artifact_ref")
            cache_sha = str(raw.get("cache_record_sha256") or "")
        elif raw.get("record_type") == "COD_EXPERIMENTAL_STRUCTURE_SOURCE":
            raise LatticeReferenceError(
                "COD record input must include original cif_bytes or a verified cache record"
            )
        else:
            raise LatticeReferenceError("COD source input must be CODEntry-compatible or a cached record")
    else:
        raise LatticeReferenceError("COD source input must be CODEntry-compatible or a cached record")
    if not isinstance(record, Mapping) or not isinstance(cif_bytes, bytes) or not cif_bytes:
        raise LatticeReferenceError("COD source record must include non-empty original CIF bytes")
    if not _is_sha256(cache_sha):
        cache_sha = _sha256_json({
            "record_type": record.get("record_type"),
            "raw_cif_artifact": record.get("raw_cif_artifact"),
            "cod_context": context,
        })
    return record, cif_bytes, context, artifact_ref, cache_sha


def _cod_input_order_key(raw: Any) -> tuple[str, str, str, str]:
    """Stable ordering for a COD input collection, independent of caller order."""
    try:
        record, cif_bytes, context, _, cache_sha = _coerce_cod_input(raw)
        source = record.get("source") if isinstance(record.get("source"), Mapping) else {}
        cod_id = str(source.get("cod_id") or "")
        record_sha = _sha256_json(_jsonable(dict(record)))
        return (cod_id, _sha256_bytes(cif_bytes), cache_sha, record_sha)
    except Exception as exc:
        # Invalid inputs are still reported by the resolver; this key only makes
        # their processing order stable for an otherwise identical input set.
        identity = _sha256_json({
            "type": type(raw).__name__,
            "error_type": type(exc).__name__,
            "error": str(exc),
        })
        return ("~", type(raw).__name__, identity, identity)


def _cod_candidate(raw: Any, request: LatticeReferenceRequest) -> tuple[dict[str, Any] | None, str | None, str | None]:
    try:
        record, cif_bytes, cached_context, artifact_ref, cache_sha = _coerce_cod_input(raw)
        if record.get("record_type") != "COD_EXPERIMENTAL_STRUCTURE_SOURCE":
            return None, "NOT_A_COD_EXPERIMENTAL_STRUCTURE_RECORD", cache_sha
        source = record.get("source")
        parsed = record.get("parsed_structure")
        raw_artifact = record.get("raw_cif_artifact")
        if not isinstance(source, Mapping) or not isinstance(parsed, Mapping) or not isinstance(raw_artifact, Mapping):
            return None, "COD_SOURCE_RECORD_INCOMPLETE", cache_sha
        cod_id = str(source.get("cod_id") or "").strip()
        if not re.fullmatch(r"[0-9]{1,8}", cod_id):
            return None, "COD_RECORD_ID_INVALID", cache_sha
        cif_sha = _sha256_bytes(cif_bytes)
        if raw_artifact.get("sha256") != cif_sha or raw_artifact.get("byte_count") != len(cif_bytes):
            return None, "COD_CIF_BYTE_SHA_OR_SIZE_MISMATCH", cache_sha
        composition = parsed.get("composition")
        if not isinstance(composition, Mapping) or set(composition) != {request.element}:
            return None, "COD_RECORD_IS_NOT_PURE_REQUESTED_ELEMENT", cache_sha
        formula_check = parsed.get("formula_consistency")
        if isinstance(formula_check, Mapping) and str(formula_check.get("status", "")).upper() == "MISMATCH":
            return None, "COD_CIF_FORMULA_TAG_MISMATCH", cache_sha
        if str(parsed.get("disorder_status") or "").upper() != "ORDERED":
            return None, "COD_RECORD_HAS_DISORDER_OR_UNKNOWN_ORDERING", cache_sha
        source_metadata = source.get("source_metadata")
        if not isinstance(source_metadata, Mapping):
            source_metadata = {}
        cached_evidence_ref = (
            raw.evidence_ref if isinstance(raw, CachedCODLatticeRecord)
            else raw.get("evidence_ref") if isinstance(raw, Mapping) else None
        )
        context = dict(cached_context or {})
        if not context:
            context = _extract_cod_context(source_metadata, {})
        phase = _normalise_phase(context.get("phase"))
        structure = _normalise_structure(context.get("crystal_structure"))
        temperature = context.get("temperature_kelvin")
        mismatch = _context_compatibility(
            request,
            phase=phase,
            crystal_structure=structure,
            temperature_kelvin=temperature,
        )
        if mismatch:
            return None, mismatch, cache_sha
        cell_source = parsed.get("cell")
        if not isinstance(cell_source, Mapping):
            return None, "COD_CELL_PARAMETERS_MISSING", cache_sha
        try:
            cell = _normalise_cell(
                {
                    "a": cell_source["a_angstrom"],
                    "b": cell_source["b_angstrom"],
                    "c": cell_source["c_angstrom"],
                    "alpha": cell_source["alpha_degrees"],
                    "beta": cell_source["beta_degrees"],
                    "gamma": cell_source["gamma_degrees"],
                },
                length_unit="angstrom",
                angle_unit="degree",
            )
        except (KeyError, LatticeReferenceError, TypeError, ValueError) as exc:
            return None, f"COD_CELL_PARAMETERS_INVALID: {exc}", cache_sha
        source_ref = artifact_ref or {}
        discovery_receipt = (
            raw.discovery_receipt if isinstance(raw, CachedCODLatticeRecord) else None
        )
        source_out = {
            "database": source.get("database") or "Crystallography Open Database",
            "record_id": cod_id,
            "source_sha256": cif_sha,
            "source_uri": source.get("canonical_uri"),
            "query_used": source.get("query_used"),
            "artifact_id": source_ref.get("artifact_id") if isinstance(source_ref, Mapping) else None,
            "license": source.get("license"),
            "license_url": source.get("license_url"),
            "retrieved_at_utc": (
                (source.get("cif_retrieval_receipt") or {}).get("completed_at_utc")
                if isinstance(source.get("cif_retrieval_receipt"), Mapping)
                else source.get("retrieved_at_utc")
            ),
            "cif_retrieval_receipt": source.get("cif_retrieval_receipt"),
            "source_metadata": _jsonable(dict(source_metadata)),
            "cod_discovery_receipt": _jsonable(discovery_receipt) if discovery_receipt is not None else None,
            "cod_cache_record_sha256": cache_sha,
            "artifact_ref": _jsonable(dict(source_ref)) if isinstance(source_ref, Mapping) else None,
            "evidence_ref": _jsonable(dict(cached_evidence_ref)) if isinstance(cached_evidence_ref, Mapping) else None,
        }
        parser = parsed.get("parser") if isinstance(parsed.get("parser"), Mapping) else {}
        return _make_candidate(
            source_type="COD_EXPERIMENTAL_REFERENCE",
            element=request.element,
            phase=phase,
            crystal_structure=structure,
            temperature_kelvin=temperature,
            cell=cell,
            source=source_out,
            space_group=(
                parsed.get("symmetry")
                if isinstance(parsed.get("symmetry"), Mapping) else {}
            ),
            reference_semantics="COD_EXPERIMENTAL_REFERENCE",
            method_compatibility="EXPERIMENTAL_NOT_METHOD_OPTIMIZED",
            parser_or_dataset_version=parser,
        ), None, cache_sha
    except (AttributeError, KeyError, TypeError, ValueError, LatticeReferenceError) as exc:
        return None, f"COD_RECORD_INVALID: {exc}", None


def _load_ase_reference_state(element: str) -> tuple[Mapping[str, Any] | None, str | None]:
    try:
        from ase.data import atomic_numbers, reference_states
    except ImportError:
        return None, None
    atomic_number = atomic_numbers.get(element)
    if atomic_number is None or atomic_number >= len(reference_states):
        return None, None
    state = reference_states[atomic_number]
    if not isinstance(state, Mapping):
        return None, None
    try:
        version = importlib_metadata.version("ase")
    except importlib_metadata.PackageNotFoundError:
        version = "unknown"
    return dict(state), version


def _ase_candidate(
    request: LatticeReferenceRequest,
    *,
    reference_state: Mapping[str, Any] | None = None,
    ase_version: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    if request.crystal_structure is None:
        return None, "ASE_REFERENCE_REQUIRES_EXPLICIT_CRYSTAL_STRUCTURE"
    if request.phase is not None:
        # ASE reference_states describes an elemental structure default, not a
        # named thermodynamic phase or a temperature-dependent phase diagram.
        return None, "ASE_REFERENCE_STATE_DOES_NOT_AUTHORITATIVELY_LABEL_NAMED_PHASE"
    if request.temperature_kelvin is not None:
        return None, "ASE_REFERENCE_STATE_HAS_NO_RECORDED_TEMPERATURE"
    state = reference_state
    version = ase_version
    if state is None:
        state, version = _load_ase_reference_state(request.element)
    if not isinstance(state, Mapping):
        return None, "ASE_REFERENCE_STATE_UNAVAILABLE"
    symmetry = _normalise_structure(state.get("symmetry"))
    if symmetry != _normalise_structure(request.crystal_structure):
        return None, "ASE_REFERENCE_STRUCTURE_NOT_COMPATIBLE"
    constructor_mismatch = _constructor_context_mismatch(request, symmetry)
    if constructor_mismatch:
        return None, constructor_mismatch
    a = state.get("a")
    if a is None:
        return None, "ASE_REFERENCE_LATTICE_PARAMETER_MISSING"
    try:
        a_value = _finite_number("ASE reference a", a)
        if a_value <= 0:
            return None, "ASE_REFERENCE_LATTICE_PARAMETER_INVALID"
        if symmetry == "hcp":
            c_over_a = _finite_number("ASE reference c/a", state.get("c/a"))
            if c_over_a <= 0:
                return None, "ASE_REFERENCE_C_OVER_A_INVALID"
            c = a_value * c_over_a
            parameters = {
                "a": a_value, "b": a_value, "c": c,
                "alpha": 90.0, "beta": 90.0, "gamma": 120.0,
            }
        elif symmetry in {"fcc", "bcc", "sc", "diamond"}:
            parameters = {
                "a": a_value, "b": a_value, "c": a_value,
                "alpha": 90.0, "beta": 90.0, "gamma": 90.0,
            }
        else:
            return None, "ASE_REFERENCE_STRUCTURE_METRICS_NOT_SUPPORTED_WITHOUT_EXPLICIT_FULL_CELL"
        cell = _normalise_cell(parameters, length_unit="angstrom", angle_unit="degree")
    except (LatticeReferenceError, TypeError, ValueError) as exc:
        return None, f"ASE_REFERENCE_STATE_INVALID: {exc}"
    version = str(version or "unknown")
    dataset_sha = _sha256_json({
        "dataset": "ase.data.reference_states",
        "ase_version": version,
        "element": request.element,
        "reference_state": _jsonable(dict(state)),
    })
    candidate = _make_candidate(
        source_type="ASE_REFERENCE_STATE_DEFAULT",
        element=request.element,
        phase=None,
        crystal_structure=symmetry,
        temperature_kelvin=None,
        cell=cell,
        source={
            "database": "ASE",
            "record_id": f"ase.data.reference_states:{request.element}",
            "source_sha256": dataset_sha,
            "source_uri": "https://docs.ase-lib.org/ase/lattice.html",
            "license": "ASE package license; cite ASE and retain package version",
            "artifact_id": None,
        },
        reference_semantics="ASE_REFERENCE_STATE_DEFAULT",
        method_compatibility="GENERIC_REFERENCE_NOT_METHOD_OPTIMIZED",
        parser_or_dataset_version={
            "dataset": "ase.data.reference_states",
            "ase_version": version,
            "reference_state": _jsonable(dict(state)),
        },
    )
    return candidate, None


def _atomic_write_once(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise LatticeCacheIntegrityError(f"refusing symlink cache target: {path}")
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        existing = path.read_bytes()
        if existing != payload:
            raise LatticeCacheIntegrityError(f"immutable cache collision at {path}")
        return
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass
        raise


def _safe_cache_root(cache_dir: str | Path, *, create: bool) -> Path:
    root = Path(cache_dir).expanduser()
    if root.is_symlink():
        raise LatticeCacheIntegrityError("COD cache root must not be a symlink")
    if create:
        root.mkdir(parents=True, exist_ok=True)
    if not root.exists():
        return root
    resolved = root.resolve(strict=True)
    if not resolved.is_dir():
        raise LatticeCacheIntegrityError("COD cache root must be a directory")
    return resolved


def cache_cod_lattice_entry(
    cache_dir: str | Path,
    entry: Any,
    *,
    discovery_receipt: Mapping[str, Any] | Any | None = None,
    artifact_ref: Mapping[str, Any] | None = None,
    evidence_ref: Mapping[str, Any] | None = None,
) -> CachedCODLatticeRecord:
    """Persist a CODEntry as immutable content-addressed CIF + provenance JSON.

    The cache is a read-through/offline cache, not an Artifact registry. When an
    Artifact ID is available, pass its verified reference to retain the link to
    the authoritative external Artifact store.
    """
    record = getattr(entry, "record", None)
    cif_bytes = getattr(entry, "cif_bytes", None)
    if not isinstance(record, Mapping) or not isinstance(cif_bytes, bytes) or not cif_bytes:
        raise TypeError("entry must expose CODEntry-compatible record and non-empty cif_bytes")
    if record.get("record_type") != "COD_EXPERIMENTAL_STRUCTURE_SOURCE":
        raise LatticeReferenceError("entry is not a COD experimental-structure source record")
    source = record.get("source")
    raw = record.get("raw_cif_artifact")
    if not isinstance(source, Mapping) or not isinstance(raw, Mapping):
        raise LatticeReferenceError("COD entry is missing source/raw_cif_artifact provenance")
    cod_id = str(source.get("cod_id") or "").strip()
    if not re.fullmatch(r"[0-9]{1,8}", cod_id):
        raise LatticeReferenceError("COD record ID is invalid")
    cif_sha = _sha256_bytes(cif_bytes)
    if raw.get("sha256") != cif_sha or raw.get("byte_count") != len(cif_bytes):
        raise LatticeReferenceError("COD entry raw CIF SHA-256/byte count mismatch")
    atoms = getattr(entry, "atoms", None)
    atom_info = getattr(atoms, "info", {}) if atoms is not None else {}
    source_metadata = source.get("source_metadata")
    context = _extract_cod_context(
        source_metadata if isinstance(source_metadata, Mapping) else {},
        atom_info if isinstance(atom_info, Mapping) else {},
    )
    record_copy = _jsonable(dict(record))
    # Machine-local file paths are locators, not provenance identities.
    for section in ("raw_cif_artifact", "derived_structure_artifact"):
        item = record_copy.get(section)
        if isinstance(item, dict) and "local_path" in item:
            item["local_path"] = None
    if discovery_receipt is None:
        receipt = None
    elif isinstance(discovery_receipt, Mapping):
        receipt = _jsonable(dict(discovery_receipt))
    elif is_dataclass(discovery_receipt):
        receipt = _jsonable(asdict(discovery_receipt))
    else:
        raise TypeError("discovery_receipt must be a mapping or dataclass")
    artifact = _jsonable(dict(artifact_ref)) if artifact_ref is not None else None
    if artifact is not None:
        artifact_sha = artifact.get("sha256") or artifact.get("source_sha256")
        if artifact_sha is not None and artifact_sha != cif_sha:
            raise LatticeReferenceError("Artifact reference SHA does not match original COD CIF")
    evidence = _jsonable(dict(evidence_ref)) if evidence_ref is not None else None
    if evidence is not None:
        from pipeline_contracts.models import EvidenceRef
        try:
            validated_evidence = EvidenceRef(
                evidence_id=evidence.get("evidence_id"),
                source_artifact_ids=tuple(evidence.get("source_artifact_ids") or ()),
                source_hashes=evidence.get("source_hashes") or {},
                source_locator=evidence.get("source_locator"),
                contract_id=evidence.get("contract_id"),
                contract_version=evidence.get("contract_version"),
            )
        except (TypeError, ValueError) as exc:
            raise LatticeReferenceError(f"COD EvidenceRef does not satisfy the existing contract: {exc}") from exc
        matching_ids = [
            artifact_id for artifact_id in validated_evidence.source_artifact_ids
            if validated_evidence.source_hashes.get(artifact_id) == cif_sha
        ]
        if not matching_ids:
            raise LatticeReferenceError(
                "COD EvidenceRef must bind at least one source Artifact ID to the original CIF SHA-256"
            )
        if artifact is not None and artifact.get("artifact_id") not in matching_ids:
            raise LatticeReferenceError("COD ArtifactRef and EvidenceRef do not identify the same source bytes")
    root = _safe_cache_root(cache_dir, create=True)
    for directory in (root / "cif", root / "records"):
        if directory.is_symlink():
            raise LatticeCacheIntegrityError(f"COD cache directory must not be a symlink: {directory}")
        directory.mkdir(parents=True, exist_ok=True)
    cif_relative = f"cif/{cif_sha}.cif"
    body = {
        "cache_schema_version": LATTICE_CACHE_SCHEMA_VERSION,
        "cod_record_id": cod_id,
        "source_record": record_copy,
        "cod_context": context,
        "cif_relative_path": cif_relative,
        "cif_sha256": cif_sha,
        "cif_byte_count": len(cif_bytes),
        "discovery_receipt": receipt,
        "artifact_ref": artifact,
        "evidence_ref": evidence,
    }
    record_sha = _sha256_json(body)
    document = {**body, "cache_record_sha256": record_sha}
    _atomic_write_once(root / cif_relative, cif_bytes)
    record_path = root / "records" / f"{cod_id}-{cif_sha}-{record_sha}.json"
    _atomic_write_once(record_path, _canonical_json(document).encode("utf-8"))
    return CachedCODLatticeRecord(
        source_record=record_copy,
        cif_bytes=cif_bytes,
        cod_context=context,
        cache_record_sha256=record_sha,
        discovery_receipt=receipt,
        artifact_ref=artifact,
        evidence_ref=evidence,
    )


def load_cod_lattice_cache(cache_dir: str | Path) -> tuple[CachedCODLatticeRecord, ...]:
    """Read only immutable, SHA-verified COD records; never accesses the network."""
    root = _safe_cache_root(cache_dir, create=False)
    if not root.exists():
        return ()
    records_dir = root / "records"
    if records_dir.is_symlink():
        raise LatticeCacheIntegrityError("COD cache records directory must not be a symlink")
    if not records_dir.exists():
        return ()
    cif_dir = root / "cif"
    if cif_dir.is_symlink():
        raise LatticeCacheIntegrityError("COD cache CIF directory must not be a symlink")
    output: list[CachedCODLatticeRecord] = []
    for path in sorted(records_dir.glob("*.json"), key=lambda item: item.name):
        if path.is_symlink() or not path.is_file():
            raise LatticeCacheIntegrityError(f"unsafe COD cache record path: {path}")
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LatticeCacheIntegrityError(f"cannot read COD cache record {path.name}: {exc}") from exc
        if not isinstance(document, Mapping):
            raise LatticeCacheIntegrityError(f"COD cache record {path.name} is not an object")
        supplied_sha = document.get("cache_record_sha256")
        body = {key: value for key, value in document.items() if key != "cache_record_sha256"}
        if not _is_sha256(supplied_sha) or _sha256_json(body) != supplied_sha:
            raise LatticeCacheIntegrityError(f"COD cache record SHA-256 mismatch: {path.name}")
        relative = str(document.get("cif_relative_path") or "")
        expected_sha = str(document.get("cif_sha256") or "")
        if relative != f"cif/{expected_sha}.cif" or not _is_sha256(expected_sha):
            raise LatticeCacheIntegrityError(f"COD cache CIF path is not content-addressed: {path.name}")
        cif_path = root / relative
        if cif_path.is_symlink() or not cif_path.is_file():
            raise LatticeCacheIntegrityError(f"COD cache CIF is missing or unsafe: {relative}")
        cif_bytes = cif_path.read_bytes()
        if _sha256_bytes(cif_bytes) != expected_sha or len(cif_bytes) != document.get("cif_byte_count"):
            raise LatticeCacheIntegrityError(f"COD cache CIF SHA-256/size mismatch: {relative}")
        source_record = document.get("source_record")
        cod_id = str(document.get("cod_record_id") or "")
        if (
            document.get("cache_schema_version") != LATTICE_CACHE_SCHEMA_VERSION
            or not isinstance(source_record, Mapping)
            or source_record.get("record_type") != "COD_EXPERIMENTAL_STRUCTURE_SOURCE"
            or str((source_record.get("source") or {}).get("cod_id") or "") != cod_id
            or path.name != f"{cod_id}-{expected_sha}-{supplied_sha}.json"
        ):
            raise LatticeCacheIntegrityError(f"COD cache source record identity/schema mismatch: {path.name}")
        output.append(CachedCODLatticeRecord(
            source_record=source_record,
            cif_bytes=cif_bytes,
            cod_context=document.get("cod_context") or {},
            cache_record_sha256=supplied_sha,
            discovery_receipt=document.get("discovery_receipt"),
            artifact_ref=document.get("artifact_ref"),
            evidence_ref=document.get("evidence_ref"),
        ))
    return tuple(output)


def refresh_cod_lattice_cache(
    element: str,
    cache_dir: str | Path,
    *,
    max_records: int = 20,
    cod_client: Any | None = None,
    discovery_client: Any | None = None,
) -> dict[str, Any]:
    """Explicitly refresh a bounded set of COD elemental records.

    This is not called by resolve_lattice_reference or by Planner execution.
    The existing CODClient supplies polite request spacing/retries; record CIFs
    are persisted only after parsing and original-byte SHA verification.
    """
    if not isinstance(element, str) or element not in _ELEMENT_SYMBOLS:
        raise LatticeReferenceError("refresh requires one valid explicit element symbol")
    if isinstance(max_records, bool) or not isinstance(max_records, int) or not 1 <= max_records <= 20:
        raise LatticeReferenceError("max_records must be between 1 and 20")
    from .cod import CODClient, _record_cod_id
    from .cod_discovery import CODDiscoveryClient, CODQuerySpec

    client = cod_client or getattr(discovery_client, "client", None) or CODClient()
    discovery = discovery_client or CODDiscoveryClient(client)
    query = CODQuerySpec(
        query_id=f"lattice_{element.casefold()}_elemental",
        query_kind="elemental_lattice_reference",
        required_elements=(element,),
        min_distinct_elements=1,
        max_distinct_elements=1,
    )
    search = discovery.search(query, max_results=max_records)
    receipt = {
        "query": query.as_dict(),
        "query_url": search.query_url,
        "http_status": search.http_status,
        "requested_at_utc": search.requested_at_utc,
        "completed_at_utc": search.completed_at_utc,
        "response_bytes": search.response_bytes,
        "response_url": search.response_url,
        "total_records": search.total_records,
        "returned_count": search.returned_count,
        "truncated": search.truncated,
        "source_database": "Crystallography Open Database",
    }
    cached: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    rows = sorted(
        (dict(row) for row in search.records),
        key=lambda row: (_record_cod_id(row) or "999999999", _canonical_json(row)),
    )
    for row in rows:
        cod_id = _record_cod_id(row)
        if cod_id is None:
            rejected.append({"metadata_row": _jsonable(row), "reason": "COD_RECORD_ID_MISSING"})
            continue
        try:
            entry = client.fetch_entry(cod_id, metadata_row=row, expected_formula=element)
            cached_record = cache_cod_lattice_entry(
                cache_dir, entry, discovery_receipt=receipt
            )
            cached.append({
                "cod_id": cod_id,
                "cif_sha256": _sha256_bytes(entry.cif_bytes),
                "cache_record_sha256": cached_record.cache_record_sha256,
            })
        except Exception as exc:
            rejected.append({
                "cod_id": cod_id,
                "error_type": type(exc).__name__,
                "reason": str(exc),
            })
    return {
        "status": "REFRESHED" if cached else "NO_RECORD_CACHED",
        "element": element,
        "query_receipt": receipt,
        "cached_records": cached,
        "rejected_records": rejected,
        "cache_record_count": len(load_cod_lattice_cache(cache_dir)),
        "network_accessed": True,
        "resolver_invocation_network_accessed": False,
    }


def resolve_lattice_reference(
    request: LatticeReferenceRequest | Mapping[str, Any],
    *,
    project_references: Sequence[Mapping[str, Any]] = (),
    cod_records: Sequence[Any] = (),
    cod_cache_dir: str | Path | None = None,
    include_ase_reference_state: bool = True,
    pinned_data_snapshot_sha256: str | None = None,
    ase_reference_state_data: Mapping[str, Any] | None = None,
    ase_version: str | None = None,
) -> dict[str, Any]:
    """Resolve the highest-priority compatible lattice source without network I/O.

    Ambiguous candidates remain visible and unselected. A request without explicit
    phase or crystal-structure context returns PENDING instead of guessing a common
    elemental phase. The request has no lattice-value field by design.
    """
    req = _request_from_value(request)
    if pinned_data_snapshot_sha256 is not None and not _is_sha256(pinned_data_snapshot_sha256):
        raise LatticeReferenceError("pinned_data_snapshot_sha256 must be a lowercase SHA-256")
    if not isinstance(project_references, Sequence) or isinstance(project_references, (str, bytes)):
        raise TypeError("project_references must be a sequence of source records")
    if not isinstance(cod_records, Sequence) or isinstance(cod_records, (str, bytes)):
        raise TypeError("cod_records must be a sequence of COD records")
    if not isinstance(include_ase_reference_state, bool):
        raise TypeError("include_ase_reference_state must be boolean")

    cod_inputs: list[Any] = list(cod_records)
    cache_records: tuple[CachedCODLatticeRecord, ...] = ()
    if cod_cache_dir is not None:
        cache_records = load_cod_lattice_cache(cod_cache_dir)
        cod_inputs.extend(cache_records)
    # The same pinned source set must yield the same candidate/rejection order,
    # even when callers provide project or COD records in a different order.
    cod_inputs.sort(key=_cod_input_order_key)
    project_inputs = sorted(
        project_references,
        key=lambda item: (
            _canonical_json(_jsonable(dict(item)))
            if isinstance(item, Mapping)
            else f"~{type(item).__name__}"
        ),
    )

    candidates: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    cod_cache_hashes: list[str] = []
    ase_dataset_version = ase_version

    if req.crystal_structure is None and req.phase is None:
        pending_reasons = ["EXPLICIT_CRYSTAL_STRUCTURE_OR_PHASE_CONTEXT_REQUIRED"]
    else:
        pending_reasons = []
        for record in project_inputs:
            candidate, reason = _project_candidate(record, req)
            if candidate is not None:
                candidates.append(candidate)
            elif reason:
                rejected.append({
                    "source_type": (record.get("source_type") if isinstance(record, Mapping) else None),
                    "record_id": (record.get("record_id") if isinstance(record, Mapping) else None),
                    "reason": reason,
                })
        seen_cod: set[tuple[str, str]] = set()
        for raw in cod_inputs:
            candidate, reason, cache_sha = _cod_candidate(raw, req)
            if cache_sha:
                cod_cache_hashes.append(cache_sha)
            try:
                record, cif_bytes, _, _, _ = _coerce_cod_input(raw)
                cod_id = str((record.get("source") or {}).get("cod_id") or "")
                cif_sha = _sha256_bytes(cif_bytes)
                identity = (cod_id, cif_sha)
            except Exception:
                identity = ("", "")
            if identity != ("", "") and identity in seen_cod:
                continue
            if identity != ("", ""):
                seen_cod.add(identity)
            if candidate is not None:
                candidates.append(candidate)
            elif reason:
                rejected.append({
                    "source_type": "COD_EXPERIMENTAL_REFERENCE",
                    "record_id": identity[0] or None,
                    "reason": reason,
                })
        if include_ase_reference_state:
            candidate, reason = _ase_candidate(
                req,
                reference_state=ase_reference_state_data,
                ase_version=ase_dataset_version,
            )
            if candidate is not None:
                candidates.append(candidate)
                ase_dataset_version = candidate["parser_or_dataset_version"].get("ase_version")
            elif reason:
                rejected.append({
                    "source_type": "ASE_REFERENCE_STATE_DEFAULT",
                    "record_id": f"ase.data.reference_states:{req.element}",
                    "reason": reason,
                })

    if req.requires_single_lattice:
        compatible_candidates = []
        for candidate in candidates:
            if candidate.get("lattice_constant_angstrom") is None:
                rejected.append({
                    "source_type": candidate["source_type"],
                    "record_id": candidate["source"].get("record_id"),
                    "reason": "CONSTRUCTOR_REQUIRES_CUBIC_SCALAR_BUT_SOURCE_CELL_IS_NON_CUBIC",
                })
            else:
                compatible_candidates.append(candidate)
        candidates = compatible_candidates

    candidates.sort(key=lambda item: (item["source_priority"], item["candidate_id"]))
    top_priority = min((item["source_priority"] for item in candidates), default=None)
    top_candidates = [
        item for item in candidates if item["source_priority"] == top_priority
    ] if top_priority is not None else []
    if len(top_candidates) == 1:
        status = "RESOLVED"
        selected = top_candidates[0]
    elif len(top_candidates) > 1:
        status = "AMBIGUOUS"
        selected = None
        pending_reasons.append("MULTIPLE_COMPATIBLE_CANDIDATES_AT_HIGHEST_SOURCE_PRIORITY")
    else:
        status = "PENDING"
        selected = None
        if not pending_reasons:
            pending_reasons.append("NO_COMPATIBLE_PROVENANCE_BACKED_REFERENCE_FOUND")

    rejected.sort(key=lambda item: _canonical_json(_jsonable(item)))
    source_snapshot = {
        "request": req.as_dict(),
        "project_sources": sorted(
            (_sha256_json(_jsonable(dict(item))) for item in project_references if isinstance(item, Mapping))
        ),
        "cod_cache_record_sha256": sorted(set(cod_cache_hashes)),
        "candidate_ids": [item["candidate_id"] for item in candidates],
        "rejected": sorted(
            (_jsonable(item) for item in rejected),
            key=lambda item: _canonical_json(item),
        ),
        "ase_version": ase_dataset_version,
    }
    source_snapshot_sha = _sha256_json(source_snapshot)
    input_snapshot_sha = _sha256_json({
        "resolver_version": LATTICE_RESOLVER_VERSION,
        "request": req.as_dict(),
        "source_snapshot_sha256": source_snapshot_sha,
    })
    pinned_sha = pinned_data_snapshot_sha256 or source_snapshot_sha
    result = {
        "schema_version": LATTICE_RESULT_SCHEMA_VERSION,
        "result_type": "LatticeReferenceResult",
        "status": status,
        "request": req.as_dict(),
        "selected_reference": selected,
        "candidates": candidates,
        "rejected_candidates": rejected,
        "pending_reasons": pending_reasons,
        "requires_explicit_resolution": (
            status == "AMBIGUOUS" and req.requires_single_lattice
        ),
        "provenance": {
            "resolver_version": LATTICE_RESOLVER_VERSION,
            "source_priorities": dict(SOURCE_PRIORITIES),
            "selection_rule": "one candidate at the highest available source priority; ties remain AMBIGUOUS",
            "input_snapshot_sha256": input_snapshot_sha,
            "source_snapshot_sha256": source_snapshot_sha,
            "pinned_data_snapshot_sha256": pinned_sha,
            "cod_cache_record_sha256": sorted(set(cod_cache_hashes)),
            "ase_version": ase_dataset_version,
            "network_accessed": False,
            "cache_mode": "OFFLINE_READ_ONLY",
        },
    }
    result["provenance"]["result_sha256"] = _sha256_json(result)
    return result


def validate_lattice_reference_result(result: Mapping[str, Any]) -> None:
    """Validate schema identity, state semantics, selected-candidate lineage and SHA."""
    if not isinstance(result, Mapping) or result.get("result_type") != "LatticeReferenceResult":
        raise LatticeReferenceError("not a LatticeReferenceResult")
    if result.get("schema_version") != LATTICE_RESULT_SCHEMA_VERSION:
        raise LatticeReferenceError("unsupported lattice-reference result schema version")
    if result.get("status") not in {"RESOLVED", "AMBIGUOUS", "PENDING"}:
        raise LatticeReferenceError("invalid lattice-reference result status")
    candidates = result.get("candidates")
    if not isinstance(candidates, list):
        raise LatticeReferenceError("candidates must be a list")
    candidate_ids = [item.get("candidate_id") for item in candidates if isinstance(item, Mapping)]
    if len(candidate_ids) != len(candidates) or len(set(candidate_ids)) != len(candidate_ids):
        raise LatticeReferenceError("candidate IDs must be present and unique")
    for candidate in candidates:
        source_type = candidate.get("source_type")
        if source_type not in SOURCE_PRIORITIES or candidate.get("source_priority") != SOURCE_PRIORITIES[source_type]:
            raise LatticeReferenceError("candidate source priority does not match the registered hierarchy")
        candidate_body = dict(candidate)
        candidate_sha = candidate_body.pop("candidate_sha256", None)
        if not _is_sha256(candidate_sha) or _sha256_json(candidate_body) != candidate_sha:
            raise LatticeReferenceError("candidate SHA-256 mismatch")
        cell = candidate.get("lattice_parameters")
        if not isinstance(cell, Mapping):
            raise LatticeReferenceError("candidate lattice_parameters must be a mapping")
        normalized_cell = _normalise_cell(
            cell, length_unit=cell.get("length_unit", ""),
            angle_unit=cell.get("angle_unit", ""),
        )
        expected_scalar = _scalar_cubic_lattice_constant(normalized_cell)
        supplied_scalar = candidate.get("lattice_constant_angstrom")
        if (
            (expected_scalar is None and supplied_scalar is not None)
            or (
                expected_scalar is not None
                and (
                    supplied_scalar is None
                    or not math.isclose(float(supplied_scalar), expected_scalar, rel_tol=0, abs_tol=1e-8)
                )
            )
        ):
            raise LatticeReferenceError("candidate cubic scalar does not match its full cell metrics")
    selected = result.get("selected_reference")
    top_priority = min(
        (item.get("source_priority") for item in candidates),
        default=None,
    )
    top = [item for item in candidates if item.get("source_priority") == top_priority]
    if result["status"] == "RESOLVED":
        if not isinstance(selected, Mapping) or len(top) != 1 or selected.get("candidate_id") != top[0].get("candidate_id"):
            raise LatticeReferenceError("RESOLVED requires exactly one selected highest-priority candidate")
    elif selected is not None:
        raise LatticeReferenceError("AMBIGUOUS/PENDING results cannot select a candidate")
    if result["status"] == "AMBIGUOUS" and len(top) < 2:
        raise LatticeReferenceError("AMBIGUOUS requires at least two highest-priority candidates")
    expected_resolution = (
        result["status"] == "AMBIGUOUS"
        and bool((result.get("request") or {}).get("requires_single_lattice", False))
    )
    if result.get("requires_explicit_resolution") is not expected_resolution:
        raise LatticeReferenceError("requires_explicit_resolution does not match request semantics")
    provenance = result.get("provenance")
    if not isinstance(provenance, Mapping):
        raise LatticeReferenceError("provenance mapping is required")
    supplied = provenance.get("result_sha256")
    body = dict(result)
    body_provenance = dict(provenance)
    body_provenance.pop("result_sha256", None)
    body["provenance"] = body_provenance
    if not _is_sha256(supplied) or _sha256_json(body) != supplied:
        raise LatticeReferenceError("lattice-reference result SHA-256 mismatch")
    if provenance.get("network_accessed") is not False:
        raise LatticeReferenceError("Planner-facing resolver result must attest network_accessed=false")
