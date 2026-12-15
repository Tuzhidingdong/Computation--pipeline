"""LAMMPS input backend for explicit classical and reactive MD profiles.

This backend deliberately emits only inputs fully specified by an MD profile.
It never invents a force field, pair coefficients, masses, cell bounds, or
thermostat/barostat values.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
import os
import re
import shutil
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from ..calculation_input import BackendCapability, CalculationInputError
from ..lammps_syntax_schema import validate_lammps_input_syntax


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_PATH_TOKEN = re.compile(r"^[A-Za-z0-9_./+-]+$")
_SAFE_COMMAND_TOKEN = re.compile(r"^[A-Za-z0-9_*?./+:=,@%\^~&-]+$")
_SUPPORTED_RUNTIME_VERSIONS = {"4 Jul 2026", "22 Jul 2025", "7 Aug 2019"}
_OPERATION_KIND = {
    "lammps.minimize": "minimize",
    "lammps.nvt": "nvt",
    "lammps.npt": "npt",
}
_REQUIRED_BY_FAMILY = {
    "eam": {"MANYBODY"},
    "meam": {"MANYBODY"},
    "tersoff": {"MANYBODY"},
    "reaxff": {"REAXFF"},
    "molecular": {"MOLECULE", "KSPACE"},
    "mace": {"ML-MACE"},
}
_CAPABILITY = BackendCapability(
    backend_id="lammps",
    backend_version="0.1.0",
    input_formats=("lammps_input",),
    operations=("lammps.minimize", "lammps.nvt", "lammps.npt"),
    capabilities=("parse_input", "validate_input", "generate_input", "probe_runtime_version"),
    executable_names=("lmp.exe", "lmp"),
    version_policy="Supported observed targets: Windows 4 Jul 2026, UCAS-HPC 22 Jul 2025, and BSCC-A LAMMPS 7 Aug 2019; runtime probe required for real execution.",
    metadata={
        "engine_name": "LAMMPS",
        "engine_categories": ["classical_md", "reactive_md", "mlip_md"],
        "implementation_status": "IMPLEMENTED_INPUT_BACKEND",
        "supported_runtime_versions": sorted(_SUPPORTED_RUNTIME_VERSIONS),
        "required_packages_by_force_field": {
            key: sorted(value) for key, value in _REQUIRED_BY_FAMILY.items()
        },
        "fail_closed_codes": [
            "MISSING_FORCE_FIELD",
            "MISSING_FORCE_FIELD_SHA256",
            "MISSING_LAMMPS_PACKAGE",
            "LAMMPS_PROFILE_INVALID",
        ],
    },
)


class _GeneratedLammpsInput(str):
    """String deck carrying immutable sidecar receipts for the generic input layer."""

    def __new__(cls, value: str, artifacts: list[dict[str, Any]]):
        instance = str.__new__(cls, value)
        instance.generated_artifacts = tuple(dict(item) for item in artifacts)
        return instance


def _error(message: str, code: str = "LAMMPS_PROFILE_INVALID") -> CalculationInputError:
    return CalculationInputError(message, code=code)


def _finite_number(value: Any, label: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool):
        raise _error(f"{label} must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise _error(f"{label} must be a finite number") from exc
    if not math.isfinite(number) or (minimum is not None and number < minimum):
        suffix = f" >= {minimum}" if minimum is not None else ""
        raise _error(f"{label} must be finite{suffix}")
    return number


def _positive_integer(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise _error(f"{label} must be an explicit positive integer")
    return value


def _safe_relative(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise _error(f"{label} must be a non-empty relative path")
    normalized = value.replace("\\", "/")
    path = PurePosixPath(normalized)
    if (
        path.is_absolute()
        or re.match(r"^[A-Za-z]:", normalized)
        or any(part in {"", ".", ".."} for part in path.parts)
        or any(char.isspace() or ord(char) < 32 for char in normalized)
        or not _SAFE_PATH_TOKEN.fullmatch(normalized)
    ):
        raise _error(f"{label} must be a safe relative path token")
    return normalized


def _command_token(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise _error(f"{label} must be explicit")
    if any(char in value for char in "\r\n;#"):
        raise _error(f"{label} contains unsupported command characters")
    tokens = value.split()
    if not tokens or any(not _SAFE_COMMAND_TOKEN.fullmatch(token) for token in tokens):
        raise _error(f"{label} contains unsupported command characters")
    return " ".join(tokens)


def _method_and_profile(plan: Any, context: Mapping[str, Any]) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    supplied = context.get("md_profile")
    if isinstance(supplied, Mapping):
        profile = supplied
        method: Mapping[str, Any] = {}
    else:
        method_value = getattr(plan, "method", {}) if plan is not None else {}
        method = method_value if isinstance(method_value, Mapping) else {}
        nested = method.get("md_profile") or method.get("lammps_profile") or method.get("lammps")
        profile = nested if isinstance(nested, Mapping) else method
    if not isinstance(profile, Mapping):
        raise _error("an explicit LAMMPS MD profile is required", "MISSING_FORCE_FIELD")
    if not method and plan is not None:
        method_value = getattr(plan, "method", {})
        method = method_value if isinstance(method_value, Mapping) else {}
    return method, profile


def _runtime_packages(plan: Any, context: Mapping[str, Any]) -> set[str]:
    values: Any = context.get("runtime_packages")
    if values is None:
        runtime = context.get("target_runtime") or context.get("runtime")
        if isinstance(runtime, Mapping):
            values = runtime.get("packages") or runtime.get("supported_packages")
    if values is None:
        execution = getattr(plan, "execution", {}) if plan is not None else {}
        if isinstance(execution, Mapping):
            runtime = execution.get("target_runtime") or execution.get("runtime")
            if isinstance(runtime, Mapping):
                values = runtime.get("packages") or runtime.get("supported_packages")
            values = values or execution.get("runtime_packages")
    if not isinstance(values, (list, tuple, set)):
        return set()
    return {str(item).strip().upper() for item in values if str(item).strip()}


def _validate_force_field(
    method: Mapping[str, Any], profile: Mapping[str, Any], context: Mapping[str, Any], plan: Any
) -> tuple[Mapping[str, Any], list[dict[str, Any]]]:
    force_field = profile.get("force_field") or method.get("force_field")
    if not isinstance(force_field, Mapping) or not force_field:
        raise _error("LAMMPS force_field must be explicitly declared", "MISSING_FORCE_FIELD")

    family = str(force_field.get("family") or "").strip().casefold()
    if family not in _REQUIRED_BY_FAMILY:
        raise _error(
            "force_field.family must be one of eam, meam, tersoff, reaxff, molecular or mace",
            "MISSING_FORCE_FIELD",
        )
    pair_style = _command_token(force_field.get("pair_style"), "force_field.pair_style")
    raw_coeffs = force_field.get("pair_coeff")
    if not isinstance(raw_coeffs, (list, tuple)) or not raw_coeffs:
        raise _error("force_field.pair_coeff must be a non-empty explicit command list", "MISSING_FORCE_FIELD")
    pair_coeff: list[str] = []
    for index, value in enumerate(raw_coeffs):
        if isinstance(value, (list, tuple)):
            value = " ".join(str(token) for token in value)
        pair_coeff.append(_command_token(value, f"force_field.pair_coeff[{index}]"))

    declared_packages = force_field.get("required_packages")
    if not isinstance(declared_packages, (list, tuple)) or not declared_packages:
        raise _error("force_field.required_packages must explicitly list LAMMPS packages", "MISSING_FORCE_FIELD")
    declared = {str(item).strip().upper() for item in declared_packages if str(item).strip()}
    required = set(_REQUIRED_BY_FAMILY[family])
    model_family = str(
        context.get("model_family")
        or method.get("model_family")
        or getattr(plan, "model_family", "")
        or ""
    ).strip().upper().replace("_", "-")
    if model_family in {"ML-MACE", "MACE"} or family == "mace":
        required.add("ML-MACE")
    if not required.issubset(declared):
        missing = sorted(required - declared)
        raise _error(
            "force_field.required_packages omits required package(s): " + ", ".join(missing),
            "MISSING_LAMMPS_PACKAGE",
        )
    available = _runtime_packages(plan, context)
    # Every package explicitly required by the selected force field must be
    # supported by the chosen target runtime, not only the built-in minimum.
    missing_runtime = sorted(declared - available)
    if missing_runtime:
        raise _error(
            "target LAMMPS runtime has not declared package support for: " + ", ".join(missing_runtime),
            "MISSING_LAMMPS_PACKAGE",
        )

    raw_files = force_field.get("files", [])
    if not isinstance(raw_files, (list, tuple)):
        raise _error("force_field.files must be an explicit list")
    files: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for index, raw in enumerate(raw_files):
        if not isinstance(raw, Mapping):
            raise _error(f"force_field.files[{index}] must be an object")
        source = raw.get("path")
        digest = str(raw.get("sha256") or "").strip().lower()
        if not digest:
            raise _error(
                f"force_field.files[{index}].sha256 is required; refusing an unbound potential file",
                "MISSING_FORCE_FIELD_SHA256",
            )
        if not _SHA256.fullmatch(digest):
            raise _error(
                f"force_field.files[{index}].sha256 must be a 64-character SHA-256",
                "MISSING_FORCE_FIELD_SHA256",
            )
        input_name = _safe_relative(raw.get("input_name"), f"force_field.files[{index}].input_name")
        if input_name.casefold() in seen_names:
            raise _error("force_field.files contains duplicate input_name values")
        seen_names.add(input_name.casefold())
        if not isinstance(source, str) or not source.strip():
            raise _error(f"force_field.files[{index}].path must identify a supplied potential file")
        source_path = Path(source).expanduser()
        if not source_path.is_file() or source_path.is_symlink():
            raise _error(f"potential file does not exist as a regular non-symlink file: {source_path}")
        file_bytes = source_path.read_bytes()
        observed = hashlib.sha256(file_bytes).hexdigest()
        if observed != digest:
            raise _error(
                f"potential file SHA-256 mismatch for {source_path}",
                "POTENTIAL_FILE_SHA256_MISMATCH",
            )
        files.append({
            "path": str(source_path.resolve()),
            "input_name": input_name,
            "sha256": observed,
            "size_bytes": len(file_bytes),
            "role": str(raw.get("role") or "potential"),
        })

    if family in {"eam", "meam", "tersoff", "reaxff", "mace"} and not files:
        raise _error(
            f"{family} force field requires at least one SHA-256-bound potential/model file",
            "MISSING_FORCE_FIELD",
        )
    for item in files:
        if not any(item["input_name"] in coeff.split() for coeff in pair_coeff):
            raise _error(
                f"force_field.pair_coeff must reference the SHA-bound file {item['input_name']!r}",
                "MISSING_FORCE_FIELD",
            )

    if family in {"eam", "meam", "tersoff"} and "manybody" not in pair_style.casefold():
        # Pair styles vary by LAMMPS release; require an explicitly declared
        # many-body family token rather than silently translating its syntax.
        valid_styles = {
            "eam": {"eam", "eam/alloy", "eam/fs"},
            "meam": {"meam", "meam/c"},
            "tersoff": {"tersoff", "tersoff/mod", "tersoff/zbl"},
        }
        if pair_style.casefold() not in valid_styles[family]:
            raise _error(f"pair_style {pair_style!r} is not a supported explicit {family} style")
    if family == "reaxff" and "reaxff" not in pair_style.casefold():
        raise _error("ReaxFF force fields require an explicit reaxff pair_style")
    if family == "mace" and "mace" not in pair_style.casefold():
        raise _error("ML-MACE force fields require an explicit MACE pair_style")
    raw_style_arguments = force_field.get("pair_style_arguments", [])
    if not isinstance(raw_style_arguments, (list, tuple)):
        raise _error("force_field.pair_style_arguments must be an explicit list when supplied")
    style_arguments = [
        _command_token(value, f"force_field.pair_style_arguments[{index}]")
        for index, value in enumerate(raw_style_arguments)
    ]
    required_style_arguments = {
        "lj/cut": 1,
        "lj/cut/coul/long": 2,
    }.get(pair_style.casefold())
    if required_style_arguments is not None:
        invalid_cutoff = len(style_arguments) != required_style_arguments
        for index, value in enumerate(style_arguments):
            try:
                if _finite_number(value, f"force_field.pair_style_arguments[{index}]", minimum=0) <= 0:
                    invalid_cutoff = True
            except CalculationInputError:
                invalid_cutoff = True
        if invalid_cutoff:
            raise _error(
                f"{pair_style} requires {required_style_arguments} explicit positive cutoff value(s) in pair_style_arguments"
            )
    elif style_arguments and any(not _SAFE_COMMAND_TOKEN.fullmatch(value) for value in style_arguments):
        raise _error("pair_style_arguments contains an unsafe LAMMPS token")

    if family == "molecular":
        if not ({"MOLECULE", "KSPACE"} <= declared):
            raise _error("molecular long-range profiles require both MOLECULE and KSPACE packages", "MISSING_LAMMPS_PACKAGE")
        kspace_style = force_field.get("kspace_style")
        if not kspace_style:
            raise _error("molecular force field requires an explicit force_field.kspace_style")
        _command_token(kspace_style, "force_field.kspace_style")

    normalized_force_field = dict(force_field)
    normalized_force_field["pair_style_arguments"] = style_arguments
    return normalized_force_field, files


def _validate_profile(
    method: Mapping[str, Any], profile: Mapping[str, Any], context: Mapping[str, Any], plan: Any
) -> tuple[dict[str, Any], Mapping[str, Any], list[dict[str, Any]]]:
    operation = str(context.get("operation") or "").strip().casefold()
    if operation not in _OPERATION_KIND:
        raise _error(f"unsupported LAMMPS operation: {operation!r}")
    required = ("units", "atom_style", "boundary", "ensemble", "atom_masses")
    missing = [name for name in required if name not in profile]
    if missing:
        raise _error("LAMMPS MD profile is missing explicit field(s): " + ", ".join(missing))
    units = str(profile.get("units") or "").strip().casefold()
    if units not in {"metal", "real"}:
        raise _error("units must be explicitly set to 'metal' or 'real'")
    atom_style = str(profile.get("atom_style") or "").strip().casefold()
    if atom_style not in {"atomic", "charge", "full"}:
        raise _error("atom_style must be one of atomic, charge or full")
    raw_boundary = profile.get("boundary")
    if isinstance(raw_boundary, str):
        boundary = raw_boundary.split()
    elif isinstance(raw_boundary, (list, tuple)):
        boundary = [str(item).strip().casefold() for item in raw_boundary]
    else:
        boundary = []
    if len(boundary) != 3 or any(item not in {"p", "f", "s", "m"} for item in boundary):
        raise _error("boundary must explicitly provide three LAMMPS boundary tokens (p/f/s/m)")

    ensemble = profile.get("ensemble")
    if not isinstance(ensemble, Mapping):
        raise _error("ensemble must be an object with an explicit kind and parameters")
    kind = str(ensemble.get("kind") or ensemble.get("type") or "").strip().casefold()
    expected_kind = _OPERATION_KIND[operation]
    if kind != expected_kind:
        raise _error(f"ensemble.kind {kind!r} does not match operation {operation!r}")
    parameters = ensemble.get("parameters")
    if not isinstance(parameters, Mapping):
        raise _error("ensemble.parameters must explicitly contain all command values")
    values = dict(parameters)
    _positive_integer(values.get("thermo_every"), "ensemble.parameters.thermo_every")
    if kind == "minimize":
        _finite_number(values.get("etol"), "ensemble.parameters.etol", minimum=0)
        _finite_number(values.get("ftol"), "ensemble.parameters.ftol", minimum=0)
        _positive_integer(values.get("maxiter"), "ensemble.parameters.maxiter")
        _positive_integer(values.get("maxeval"), "ensemble.parameters.maxeval")
    else:
        _finite_number(values.get("temp_start"), "ensemble.parameters.temp_start", minimum=0)
        _finite_number(values.get("temp_stop"), "ensemble.parameters.temp_stop", minimum=0)
        _finite_number(values.get("temp_damp"), "ensemble.parameters.temp_damp", minimum=0)
        if float(values["temp_damp"]) <= 0:
            raise _error("ensemble.parameters.temp_damp must be > 0")
        _finite_number(values.get("timestep"), "ensemble.parameters.timestep", minimum=0)
        if float(values["timestep"]) <= 0:
            raise _error("ensemble.parameters.timestep must be > 0")
        _positive_integer(values.get("steps"), "ensemble.parameters.steps")
        _positive_integer(values.get("velocity_seed"), "ensemble.parameters.velocity_seed")
        if kind == "npt":
            _finite_number(values.get("pressure_start"), "ensemble.parameters.pressure_start")
            _finite_number(values.get("pressure_stop"), "ensemble.parameters.pressure_stop")
            _finite_number(values.get("pressure_damp"), "ensemble.parameters.pressure_damp", minimum=0)
            if float(values["pressure_damp"]) <= 0:
                raise _error("ensemble.parameters.pressure_damp must be > 0")
            mode = str(values.get("pressure_mode") or "").strip().casefold()
            if mode not in {"iso", "aniso", "tri"}:
                raise _error("ensemble.parameters.pressure_mode must explicitly be iso, aniso or tri")
            values["pressure_mode"] = mode

    masses = profile.get("atom_masses")
    if not isinstance(masses, Mapping) or not masses:
        raise _error("atom_masses must explicitly map every element to its mass")
    normalized_masses: dict[str, float] = {}
    for element, mass in masses.items():
        normalized_masses[str(element)] = _finite_number(mass, f"atom_masses.{element}", minimum=0)
        if normalized_masses[str(element)] <= 0:
            raise _error(f"atom_masses.{element} must be > 0")
    force_field, files = _validate_force_field(method, profile, context, plan)
    return {
        "operation": operation,
        "kind": kind,
        "units": units,
        "atom_style": atom_style,
        "boundary": boundary,
        "parameters": values,
        "atom_masses": normalized_masses,
        "dry_run": bool(context.get("dry_run", profile.get("dry_run", False))),
    }, force_field, files


def _structure_from_plan(plan: Any, context: Mapping[str, Any]) -> Mapping[str, Any]:
    supplied = context.get("structure")
    if isinstance(supplied, Mapping):
        return supplied
    structure = getattr(plan, "structure", None) if plan is not None else None
    if isinstance(structure, Mapping):
        return structure
    raise _error("LAMMPS structure export requires an explicit structure mapping", "LAMMPS_STRUCTURE_MISSING")


def _normalize_atoms(structure: Mapping[str, Any], atom_style: str) -> list[dict[str, Any]]:
    raw_atoms = structure.get("atoms")
    atoms: list[dict[str, Any]] = []
    if isinstance(raw_atoms, (list, tuple)):
        for index, raw in enumerate(raw_atoms):
            if not isinstance(raw, Mapping):
                raise _error(f"structure.atoms[{index}] must be an object")
            element = str(raw.get("element") or raw.get("symbol") or "").strip()
            position = raw.get("position") or raw.get("coordinates") or raw.get("xyz")
            if not element or not isinstance(position, (list, tuple)) or len(position) != 3:
                raise _error(f"structure.atoms[{index}] requires element and three position coordinates")
            atom = {"element": element, "position": [_finite_number(v, "atom coordinate") for v in position]}
            if raw.get("charge") is not None:
                atom["charge"] = _finite_number(raw["charge"], f"structure.atoms[{index}].charge")
            if raw.get("molecule_id") is not None:
                atom["molecule_id"] = _positive_integer(raw["molecule_id"], f"structure.atoms[{index}].molecule_id")
            atoms.append(atom)
    else:
        elements = structure.get("elements")
        positions = structure.get("positions")
        if not isinstance(elements, (list, tuple)) or not isinstance(positions, (list, tuple)) or len(elements) != len(positions):
            raise _error("structure must explicitly provide equal-length elements and positions arrays")
        raw_charges = structure.get("charges")
        raw_molecule_ids = structure.get("molecule_ids")
        if raw_charges is not None and (not isinstance(raw_charges, (list, tuple)) or len(raw_charges) != len(elements)):
            raise _error("structure.charges must have one explicit entry per atom")
        if raw_molecule_ids is not None and (not isinstance(raw_molecule_ids, (list, tuple)) or len(raw_molecule_ids) != len(elements)):
            raise _error("structure.molecule_ids must have one explicit entry per atom")
        for index, (element_value, position) in enumerate(zip(elements, positions)):
            element = str(element_value).strip()
            if not element or not isinstance(position, (list, tuple)) or len(position) != 3:
                raise _error(f"structure atom #{index + 1} has invalid element/position data")
            atom = {"element": element, "position": [_finite_number(v, f"atom #{index + 1} coordinate") for v in position]}
            if raw_charges is not None:
                atom["charge"] = _finite_number(raw_charges[index], f"structure.charges[{index}]")
            if raw_molecule_ids is not None:
                atom["molecule_id"] = _positive_integer(raw_molecule_ids[index], f"structure.molecule_ids[{index}]")
            atoms.append(atom)
    if not atoms:
        raise _error("LAMMPS structure must contain at least one atom")
    if atom_style in {"charge", "full"} and any("charge" not in atom for atom in atoms):
        raise _error(f"atom_style {atom_style!r} requires an explicit charge for every atom")
    if atom_style == "full" and any("molecule_id" not in atom for atom in atoms):
        raise _error("atom_style 'full' requires an explicit molecule_id for every atom")
    return atoms


def _cell_bounds(structure: Mapping[str, Any]) -> list[tuple[float, float]]:
    cell = structure.get("cell")
    if not isinstance(cell, Mapping):
        raise _error("structure.cell must explicitly provide orthogonal box bounds")
    if isinstance(cell.get("bounds"), (list, tuple)) and len(cell["bounds"]) == 3:
        bounds = cell["bounds"]
    else:
        bounds = []
        for axis in ("x", "y", "z"):
            lo, hi = cell.get(f"{axis}lo"), cell.get(f"{axis}hi")
            if lo is None or hi is None:
                raise _error(f"structure.cell must explicitly provide {axis}lo and {axis}hi")
            bounds.append((lo, hi))
    normalized: list[tuple[float, float]] = []
    for index, pair in enumerate(bounds):
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise _error("cell bounds must contain three [lo, hi] pairs")
        lo = _finite_number(pair[0], f"cell bound {index} lower")
        hi = _finite_number(pair[1], f"cell bound {index} upper")
        if hi <= lo:
            raise _error("each LAMMPS cell upper bound must be greater than its lower bound")
        normalized.append((lo, hi))
    return normalized


def _format_number(value: float) -> str:
    return f"{value:.12g}"


def _build_data_file(
    structure: Mapping[str, Any], profile: Mapping[str, Any], normalized: Mapping[str, Any]
) -> str:
    atom_style = normalized["atom_style"]
    atoms = _normalize_atoms(structure, atom_style)
    bounds = _cell_bounds(structure)
    masses = normalized["atom_masses"]
    elements = sorted({item["element"] for item in atoms})
    missing_masses = sorted(set(elements) - set(masses))
    if missing_masses:
        raise _error("atom_masses missing explicit masses for: " + ", ".join(missing_masses))
    type_map = {element: index + 1 for index, element in enumerate(elements)}
    lines = [
        "LAMMPS data file generated from explicit MD profile",
        "",
        f"{len(atoms)} atoms",
        f"{len(elements)} atom types",
        "",
        f"{_format_number(bounds[0][0])} {_format_number(bounds[0][1])} xlo xhi",
        f"{_format_number(bounds[1][0])} {_format_number(bounds[1][1])} ylo yhi",
        f"{_format_number(bounds[2][0])} {_format_number(bounds[2][1])} zlo zhi",
        "",
        "Masses",
        "",
    ]
    for element in elements:
        lines.append(f"{type_map[element]} {_format_number(masses[element])} # {element}")
    lines.extend(["", f"Atoms # {atom_style}", ""])
    for index, atom in enumerate(atoms, start=1):
        atom_type = type_map[atom["element"]]
        x, y, z = atom["position"]
        if atom_style == "atomic":
            record = [str(index), str(atom_type), _format_number(x), _format_number(y), _format_number(z)]
        elif atom_style == "charge":
            record = [str(index), str(atom_type), _format_number(atom["charge"]), _format_number(x), _format_number(y), _format_number(z)]
        else:
            record = [
                str(index), str(atom["molecule_id"]), str(atom_type), _format_number(atom["charge"]),
                _format_number(x), _format_number(y), _format_number(z),
            ]
        lines.append(" ".join(record))
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class LammpsCommand:
    """A validated command node; rendering never performs textual rewrites."""

    name: str
    arguments: tuple[str, ...]

    def render(self) -> str:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.name):
            raise _error(f"invalid LAMMPS command name {self.name!r}")
        if any(not _SAFE_COMMAND_TOKEN.fullmatch(value) for value in self.arguments):
            raise _error(f"invalid argument in LAMMPS {self.name} command")
        return " ".join((self.name, *self.arguments))


@dataclass
class LammpsInputBuilder:
    """Version- and unit-aware builder for a matched data file and input script."""

    normalized: Mapping[str, Any]
    force_field: Mapping[str, Any]
    structure: Mapping[str, Any]
    profile: Mapping[str, Any]
    target_version: str

    def __post_init__(self) -> None:
        if self.target_version not in _SUPPORTED_RUNTIME_VERSIONS:
            raise _error(
                "LammpsInputBuilder requires an explicitly supported runtime version",
                "LAMMPS_VERSION_DIALECT_REQUIRED",
            )
        self.time_unit = "ps" if self.normalized["units"] == "metal" else "fs"
        self.pressure_unit = "bar" if self.normalized["units"] == "metal" else "atm"
        declared_time = self.profile.get("time_unit")
        declared_pressure = self.profile.get("pressure_unit")
        if declared_time is not None and str(declared_time).strip().casefold() != self.time_unit:
            raise _error(
                f"units {self.normalized['units']} require time_unit={self.time_unit}",
                "LAMMPS_UNIT_MISMATCH",
            )
        if declared_pressure is not None and str(declared_pressure).strip().casefold() != self.pressure_unit:
            raise _error(
                f"units {self.normalized['units']} require pressure_unit={self.pressure_unit}",
                "LAMMPS_UNIT_MISMATCH",
            )

    def render_data(self) -> str:
        return _build_data_file(self.structure, self.profile, self.normalized)

    def _pair_coeff_commands(self) -> list[LammpsCommand]:
        raw = self.force_field.get("pair_coeff")
        if not isinstance(raw, (list, tuple)) or not raw:
            raise _error("pair_coeff commands must be explicit")
        commands: list[LammpsCommand] = []
        atoms = _normalize_atoms(self.structure, self.normalized["atom_style"])
        expected_elements = sorted({item["element"] for item in atoms})
        family = str(self.force_field.get("family") or "").casefold()
        style = str(self.force_field.get("pair_style") or "").casefold()
        for index, raw_command in enumerate(raw):
            if isinstance(raw_command, (list, tuple)):
                tokens = [str(item) for item in raw_command]
            else:
                tokens = str(raw_command).split()
            if not tokens or any(not _SAFE_COMMAND_TOKEN.fullmatch(token) for token in tokens):
                raise _error(f"pair_coeff[{index}] contains an invalid token")
            # EAM alloy/fs mappings are positional: their element tail must
            # match the exact Masses/atom-type ordering used in structure.data.
            if family == "eam" and style in {"eam/alloy", "eam/fs"} and len(tokens) >= 4 and tokens[:2] == ["*", "*"]:
                mapped = tokens[3:]
                if mapped != expected_elements:
                    raise _error(
                        "EAM pair_coeff element mapping must exactly match sorted structure.data atom-type order: "
                        + ", ".join(expected_elements),
                        "LAMMPS_PAIR_COEFF_MAPPING_MISMATCH",
                    )
            commands.append(LammpsCommand("pair_coeff", tuple(tokens)))
        return commands

    def render_script(self, data_name: str = "structure.data") -> str:
        values = self.normalized["parameters"]
        raw_style = _command_token(self.force_field["pair_style"], "force_field.pair_style")
        style_tokens = raw_style.split()
        if not style_tokens:
            raise _error("force_field.pair_style must contain a command name")
        style = style_tokens[0]
        style_args = [
            *style_tokens[1:],
            *(str(value) for value in self.force_field.get("pair_style_arguments") or []),
        ]
        commands = [
            LammpsCommand("clear", ()),
            LammpsCommand("units", (str(self.normalized["units"]),)),
            LammpsCommand("dimension", ("3",)),
            LammpsCommand("boundary", tuple(str(item) for item in self.normalized["boundary"])),
            LammpsCommand("atom_style", (str(self.normalized["atom_style"]),)),
            LammpsCommand("read_data", (data_name,)),
            LammpsCommand("pair_style", tuple([style, *style_args])),
            *self._pair_coeff_commands(),
        ]
        kspace = self.force_field.get("kspace_style")
        if kspace:
            kspace_tokens = _command_token(kspace, "force_field.kspace_style").split()
            commands.append(LammpsCommand("kspace_style", tuple(kspace_tokens)))
        commands.extend([
            LammpsCommand("thermo", (str(values["thermo_every"]),)),
            LammpsCommand("thermo_style", ("custom", "step", "temp", "pe", "etotal", "press", "vol")),
        ])
        lines = [
            "# Generated by Computation--pipeline LAMMPS structured builder",
            f"# pipeline operation: {self.normalized['operation']}",
            f"# units={self.normalized['units']} time={self.time_unit} pressure={self.pressure_unit}",
            *[command.render() for command in commands],
        ]
        if self.normalized["kind"] == "minimize":
            minimize = LammpsCommand("minimize", (
                _format_number(float(values["etol"])),
                _format_number(float(values["ftol"])),
                str(values["maxiter"]),
                str(values["maxeval"]),
            )).render()
            lines.append("# production command: " + minimize)
            lines.append("run 0" if self.normalized["dry_run"] else minimize)
        else:
            lines.append(LammpsCommand("timestep", (
                _format_number(float(values["timestep"])),
            )).render())
            lines.append(LammpsCommand("velocity", (
                "all", "create",
                _format_number(float(values["temp_start"])),
                str(values["velocity_seed"]), "mom", "yes", "dist", "gaussian",
            )).render())
            if self.normalized["kind"] == "nvt":
                fix_values = (
                    "__pipeline_integrator", "all", "nvt", "temp",
                    _format_number(float(values["temp_start"])),
                    _format_number(float(values["temp_stop"])),
                    _format_number(float(values["temp_damp"])),
                )
            else:
                fix_values = (
                    "__pipeline_integrator", "all", "npt", "temp",
                    _format_number(float(values["temp_start"])),
                    _format_number(float(values["temp_stop"])),
                    _format_number(float(values["temp_damp"])),
                    str(values["pressure_mode"]),
                    _format_number(float(values["pressure_start"])),
                    _format_number(float(values["pressure_stop"])),
                    _format_number(float(values["pressure_damp"])),
                )
            lines.append(LammpsCommand("fix", tuple(fix_values)).render())
            lines.append("run 0" if self.normalized["dry_run"] else f"run {values['steps']}")
            lines.append("unfix __pipeline_integrator")
        return "\n".join(lines) + "\n"


def _write_new(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    current = path.parent
    while current != current.parent:
        if current.is_symlink():
            raise _error(f"generated output path traverses a symlink: {current}", "LAMMPS_OUTPUT_PATH_UNSAFE")
        current = current.parent
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    descriptor = os.open(str(path), flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        path.unlink(missing_ok=True)
        raise


def _check_data_file(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return {"status": "FAIL", "reason": f"LAMMPS data file cannot be read: {exc}"}
    lines = text.splitlines()
    atom_count = None
    atom_types = None
    atom_section = None
    masses_started = False
    masses_count = 0
    atom_rows = 0
    section = ""
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if atom_count is None and re.fullmatch(r"\d+\s+atoms", stripped, re.I):
            atom_count = int(stripped.split()[0])
            continue
        if atom_types is None and re.fullmatch(r"\d+\s+atom\s+types", stripped, re.I):
            atom_types = int(stripped.split()[0])
            continue
        if stripped.casefold() == "masses":
            section = "masses"
            masses_started = True
            continue
        if stripped.casefold().startswith("atoms"):
            section = "atoms"
            match = re.search(r"#\s*(atomic|charge|full)\b", stripped, re.I)
            atom_section = match.group(1).casefold() if match else None
            continue
        if section == "masses":
            if re.fullmatch(r"\d+\s+[-+]?\d+(?:\.\d*)?(?:[Ee][-+]?\d+)?(?:\s+#.*)?", stripped):
                masses_count += 1
            else:
                section = ""
        elif section == "atoms":
            if re.match(r"^\d+\s+", stripped):
                atom_rows += 1
            elif stripped and not stripped.startswith("#"):
                section = ""
    if atom_count is None or atom_types is None or not masses_started or not atom_section:
        return {"status": "FAIL", "reason": "LAMMPS data file is missing atom counts, Masses, or Atoms # style"}
    if atom_count <= 0 or atom_types <= 0 or atom_rows != atom_count or masses_count != atom_types:
        return {
            "status": "FAIL",
            "reason": f"LAMMPS data counts do not reconcile (atoms={atom_count}/{atom_rows}, types={atom_types}, masses={masses_count})",
        }
    return {"status": "PASS", "atom_count": atom_count, "atom_types": atom_types, "atom_style": atom_section}


class LAMMPSCalculationInputBackend:
    """Build and statically validate SHA-bound LAMMPS data/input files."""

    capability = _CAPABILITY

    def validate_plan(self, plan: Any) -> list[str]:
        issues: list[str] = []
        calculations = tuple(getattr(plan, "calculations", ()) or ())
        for stage in calculations:
            operation = str(stage.get("operation") or "").casefold() if isinstance(stage, Mapping) else ""
            if operation not in _OPERATION_KIND:
                issues.append(f"unsupported LAMMPS operation: {operation or '(missing)'}")
        method = getattr(plan, "method", {})
        if not isinstance(method, Mapping) or not (method.get("force_field") or method.get("md_profile")):
            issues.append("MISSING_FORCE_FIELD: an explicit LAMMPS force_field/MD profile is required")
        return issues

    def generate_input(self, plan: Any, stage: Mapping[str, Any], *, context: Mapping[str, Any]) -> str | bytes:
        selected_context = dict(context)
        selected_context.setdefault("operation", str(stage.get("operation") or ""))
        selected_context.setdefault("calculation_plan", plan)
        method, profile = _method_and_profile(plan, selected_context)
        normalized, force_field, potential_files = _validate_profile(method, profile, selected_context, plan)
        structure = _structure_from_plan(plan, selected_context)
        target_version = (
            selected_context.get("target_lammps_version")
            or selected_context.get("runtime_version")
            or stage.get("tool_version")
        )
        builder = LammpsInputBuilder(normalized, force_field, structure, profile, str(target_version or ""))
        data_text = builder.render_data()
        data_name = "structure.data"
        # Render and validate the complete command tree before creating sidecar
        # files, so a rejected force-field mapping cannot leave partial artifacts.
        script = builder.render_script(data_name)
        syntax = validate_lammps_input_syntax(
            script,
            target_version=target_version,
            runtime_packages=_runtime_packages(plan, selected_context),
        )
        if syntax.get("status") != "PASS":
            raise _error(
                "generated LAMMPS script failed strict command/schema validation: "
                + "; ".join(syntax.get("errors") or [str(syntax.get("status"))]),
                "LAMMPS_SYNTAX_INVALID" if syntax.get("status") == "FAIL" else "LAMMPS_SYNTAX_BLOCKED",
            )
        output_value = selected_context.get("output_path")
        if not isinstance(output_value, str) or not output_value.strip():
            raise _error("input-generation context.output_path is required to place the paired .data file", "LAMMPS_OUTPUT_PATH_REQUIRED")
        output_path = Path(output_value).expanduser()
        if output_path.exists() or output_path.is_symlink():
            raise _error(f"refusing to overwrite existing LAMMPS input: {output_path}", "INPUT_OUTPUT_ALREADY_EXISTS")
        parent = output_path.parent
        data_path = parent / data_name
        artifacts: list[dict[str, Any]] = []
        created: list[Path] = []
        try:
            data_bytes = data_text.encode("utf-8")
            _write_new(data_path, data_bytes)
            created.append(data_path)
            artifacts.append({
                "role": "structure_data",
                "relative_path": data_name,
                "path": str(data_path.resolve()),
                "sha256": hashlib.sha256(data_bytes).hexdigest(),
                "size_bytes": len(data_bytes),
            })
            for item in potential_files:
                target = parent / PurePosixPath(item["input_name"])
                if target.exists() or target.is_symlink():
                    raise _error(f"refusing to overwrite generated potential file: {target}", "INPUT_OUTPUT_ALREADY_EXISTS")
                payload = Path(item["path"]).read_bytes()
                if hashlib.sha256(payload).hexdigest() != item["sha256"]:
                    raise _error(f"potential file changed after SHA binding: {item['path']}", "POTENTIAL_FILE_SHA256_MISMATCH")
                _write_new(target, payload)
                created.append(target)
                artifacts.append({
                    "role": item["role"],
                    "relative_path": item["input_name"],
                    "path": str(target.resolve()),
                    "sha256": item["sha256"],
                    "size_bytes": len(payload),
                })
        except Exception:
            for path in reversed(created):
                path.unlink(missing_ok=True)
            raise

        return _GeneratedLammpsInput(script, artifacts)

    def parse_input(self, input_path: Path, *, format_id: str, context: Mapping[str, Any]) -> Mapping[str, Any]:
        if format_id != "lammps_input":
            return {"status": "BLOCKED", "reason": f"LAMMPS backend does not parse format {format_id!r}"}
        try:
            text = input_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            return {"status": "FAIL", "reason": f"LAMMPS input cannot be read: {exc}"}
        syntax = validate_lammps_input_syntax(
            text,
            target_version=context.get("target_lammps_version") or context.get("runtime_version"),
            runtime_packages=_runtime_packages(context.get("calculation_plan"), context),
        )
        if syntax.get("status") != "PASS":
            return {"status": syntax.get("status", "FAIL"), "reason": "LAMMPS strict command/schema validation did not pass", "errors": syntax.get("errors", [])}
        commands = []
        for number, line in enumerate(text.splitlines(), start=1):
            command = line.split("#", 1)[0].strip()
            if command:
                commands.append((number, command.split(), command))
        by_name: dict[str, list[tuple[int, list[str], str]]] = {}
        for item in commands:
            by_name.setdefault(item[1][0].casefold(), []).append(item)
        for required in ("units", "dimension", "boundary", "atom_style", "read_data", "pair_style", "pair_coeff", "thermo", "thermo_style"):
            if required not in by_name:
                return {"status": "FAIL", "reason": f"LAMMPS input is missing required {required} command"}
        if len(by_name["read_data"]) != 1 or len(by_name["units"]) != 1 or len(by_name["atom_style"]) != 1:
            return {"status": "FAIL", "reason": "LAMMPS input contains duplicate singleton setup commands"}
        data_token = by_name["read_data"][0][1][1] if len(by_name["read_data"][0][1]) > 1 else ""
        try:
            relative = _safe_relative(data_token, "read_data path")
        except CalculationInputError as exc:
            return {"status": "FAIL", "reason": str(exc)}
        data_path = input_path.parent / PurePosixPath(relative)
        data_result = _check_data_file(data_path)
        if data_result.get("status") != "PASS":
            return {"status": "FAIL", "reason": data_result.get("reason", "invalid paired LAMMPS data file")}
        operation = str(context.get("operation") or "").casefold()
        if operation not in _OPERATION_KIND:
            return {"status": "FAIL", "reason": f"unknown LAMMPS operation {operation!r}"}
        if operation == "lammps.minimize":
            minimize_command = "minimize" in by_name
            dry_run_marker = any(
                line.strip().startswith("# production command: minimize ")
                for line in text.splitlines()
            ) and any(
                item[1][1:] == ["0"] for item in by_name.get("run", [])
            )
            if not minimize_command and not dry_run_marker:
                return {
                    "status": "FAIL",
                    "reason": "LAMMPS minimize input has no minimize command or explicit run 0 dry-run marker",
                }
            if "fix" in by_name:
                return {"status": "FAIL", "reason": "lammps.minimize must not contain an MD fix"}
        else:
            if "fix" not in by_name or "run" not in by_name or "unfix" not in by_name:
                return {"status": "FAIL", "reason": f"{operation} requires fix, run and unfix commands"}
            expected_fix = "nvt" if operation.endswith(".nvt") else "npt"
            if not any(expected_fix in " ".join(item[1]).casefold() for item in by_name["fix"]):
                return {"status": "FAIL", "reason": f"{operation} input does not contain fix {expected_fix}"}
        if not by_name["pair_coeff"]:
            return {"status": "FAIL", "reason": "LAMMPS input has no pair_coeff command"}
        return {
            "status": "PASS",
            "format_id": format_id,
            "operation": operation,
            "commands": [item[2] for item in commands],
            "data_file": str(data_path),
            "data": data_result,
            "dry_run": any(item[1][:2] == ["run", "0"] for item in by_name.get("run", [])),
        }

    def validate_input(
        self, input_path: Path, *, format_id: str,
        parsed: Mapping[str, Any], context: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        if format_id != "lammps_input" or str(parsed.get("status") or "").upper() != "PASS":
            return {"status": "FAIL", "reason": "LAMMPS static parser did not pass"}
        try:
            final_script = Path(input_path).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            return {"status": "FAIL", "reason": f"LAMMPS input cannot be read for schema validation: {exc}"}
        syntax = validate_lammps_input_syntax(
            final_script,
            target_version=context.get("target_lammps_version") or context.get("runtime_version"),
            runtime_packages=_runtime_packages(context.get("calculation_plan"), context),
        )
        if syntax.get("status") != "PASS":
            return {"status": syntax.get("status", "FAIL"), "reason": "LAMMPS strict command/schema validation did not pass", "errors": syntax.get("errors", [])}
        plan = context.get("calculation_plan")
        method, profile = _method_and_profile(plan, context)
        try:
            _normalized, force_field, files = _validate_profile(method, profile, context, plan)
        except CalculationInputError as exc:
            return {"status": "BLOCKED", "reason": f"{exc.code}: {exc}"}
        for item in files:
            target = input_path.parent / PurePosixPath(item["input_name"])
            if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != item["sha256"]:
                return {"status": "FAIL", "reason": f"paired potential SHA-256 validation failed: {item['input_name']}"}
        return {
            "status": "PASS",
            "force_field_family": force_field["family"],
            "required_packages": list(force_field["required_packages"]),
            "data_sha256": hashlib.sha256(Path(parsed["data_file"]).read_bytes()).hexdigest(),
            "potential_files": [{"path": item["input_name"], "sha256": item["sha256"]} for item in files],
        }

    def probe_version(self, context: Mapping[str, Any]) -> Mapping[str, Any]:
        executable = context.get("executable_path") or context.get("executable") or shutil.which("lmp") or shutil.which("lmp.exe")
        if not executable:
            return {"status": "BLOCKED", "reason": "LAMMPS executable lmp/lmp.exe was not found"}
        try:
            completed = subprocess.run(
                [str(executable), "-h"],
                capture_output=True,
                text=True,
                timeout=float(context.get("probe_timeout_seconds", 20)),
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {"status": "BLOCKED", "reason": f"LAMMPS version probe failed: {type(exc).__name__}: {exc}"}
        output = (completed.stdout or "") + "\n" + (completed.stderr or "")
        match = re.search(
            r"(?:LAMMPS\s*\(\s*|Large-scale\s+Atomic/Molecular\s+Massively\s+Parallel\s+Simulator\s*-\s*)(\d{1,2}\s+[A-Za-z]{3}\s+20\d{2})",
            output,
            re.I,
        )
        if not match:
            return {"status": "BLOCKED", "reason": "LAMMPS -h output did not contain a recognizable version header"}
        version = re.sub(r"\s+", " ", match.group(1)).strip()
        if version not in _SUPPORTED_RUNTIME_VERSIONS:
            return {
                "status": "BLOCKED",
                "version": version,
                "reason": f"LAMMPS runtime {version!r} is outside the audited supported target set",
            }
        return {"status": "PASS", "version": version, "source": "lmp -h", "returncode": completed.returncode}


__all__ = ["LAMMPSCalculationInputBackend"]
