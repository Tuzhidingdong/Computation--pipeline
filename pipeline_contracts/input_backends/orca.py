"""ORCA finite-system input backend for explicitly declared ORCA 5/6 dialects."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from ..calculation_input import BackendCapability, CalculationInputError
from ..orca_syntax_schema import validate_orca_input_syntax

_ELEMENTS = (
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn "
    "Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce "
    "Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At "
    "Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr Rf Db Sg Bh Hs Mt Ds Rg Cn "
    "Nh Fl Mc Lv Ts Og"
).split()
_ATOMIC_NUMBER = {symbol.casefold(): index + 1 for index, symbol in enumerate(_ELEMENTS)}
_TOKEN = re.compile(r"^[A-Za-z][A-Za-z0-9_()+./*-]*$")
_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][-+]?\d+)?"
_COORD = re.compile(rf"^\s*([A-Z][a-z]?)\s+({_NUMBER})\s+({_NUMBER})\s+({_NUMBER})(?:\s+.*)?$")
_BASIS = re.compile(
    r"^(?:def2-[A-Za-z0-9()+/-]+|(?:aug-)?cc-p[A-Za-z0-9()+/-]+|"
    r"(?:ma-)?def2-[A-Za-z0-9()+/-]+|[3-6]-\d{1,3}[A-Za-z0-9+,*/()-]*)$",
    re.I,
)
_FUNCTIONAL = re.compile(
    r"^(?:B3LYP|PBE0|PBE|BP86|BLYP|M06(?:-2X|-L)?|wB97X?(?:-D\d?)?|"
    r"r2SCAN(?:-3c)?|SCAN|TPSS|TPSSh|revPBE|OLYP|CAM-B3LYP|"
    r"HF|MP2|RI-MP2|DLPNO-CCSD(?:\(T\))?)$",
    re.I,
)
_PERIODIC_MARKERS = re.compile(r"(?im)^\s*(?:PBC|PERIODIC|LATTICE|CELL_PERIODICITY)\b")


def _error(message: str, code: str = "ORCA_INPUT_INVALID") -> CalculationInputError:
    return CalculationInputError(message, code=code)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _method_for(plan: Any, stage: Mapping[str, Any]) -> dict[str, Any]:
    method = dict(_mapping(getattr(plan, "method", {})))
    overrides = stage.get("method_overrides")
    if overrides is None:
        return method
    if not isinstance(overrides, Mapping):
        raise _error("ORCA stage method_overrides must be an object", "ORCA_METHOD_INVALID")
    allowed = {
        "functional", "xc", "electronic_method", "basis_set", "basis", "charge", "multiplicity",
        "solvent", "solvation_model", "orca_version_dialect", "version_dialect",
        "maxcore_mb", "max_scf_iterations", "dispersion", "dispersion_model",
        "ri", "ri_type", "aux_basis", "auxiliary_basis", "grid", "integration_grid",
        "blocks", "scf", "geom", "freq", "cpcm", "elprop",
    }
    unknown = sorted(set(overrides) - allowed)
    if unknown:
        raise _error(
            "ORCA stage has unsupported method override(s): " + ", ".join(unknown),
            "ORCA_METHOD_INVALID",
        )
    method.update(dict(overrides))
    return method


def _version_dialect(
    method: Mapping[str, Any],
    stage: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
) -> str | None:
    """Read an explicit dialect tag; never infer it from a path or detected binary."""
    stage = _mapping(stage)
    context = _mapping(context)
    candidates = (
        context.get("orca_version_dialect"),
        stage.get("orca_version_dialect"),
        method.get("orca_version_dialect"),
        context.get("version_dialect"),
        stage.get("version_dialect"),
        method.get("version_dialect"),
        stage.get("tool_version"),
        context.get("expected_runtime_version"),
    )
    for candidate in candidates:
        token = str(candidate or "").strip().casefold()
        if token in {"orca_5", "orca_6"}:
            return token
    return None


def _text_token(value: Any, label: str) -> str:
    if not isinstance(value, str) or value != value.strip() or not value or not _TOKEN.fullmatch(value):
        raise _error(f"{label} must be an explicit safe ORCA keyword token", "ORCA_METHOD_INVALID")
    return value


def _functional(method: Mapping[str, Any]) -> str:
    value = method.get("functional", method.get("xc", method.get("electronic_method")))
    if isinstance(value, Mapping):
        value = value.get("functional") or value.get("xc") or value.get("name")
    return _text_token(value, "method.functional/electronic_method")


def _basis(method: Mapping[str, Any]) -> str:
    value = method.get("basis_set", method.get("basis"))
    return _text_token(value, "method.basis_set")


def _integer(value: Any, label: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _error(f"{label} must be an integer >= {minimum}", "ORCA_METHOD_INVALID")
    return value


def _charge_and_multiplicity(method: Mapping[str, Any]) -> tuple[int, int]:
    charge = method.get("charge")
    if isinstance(charge, bool) or not isinstance(charge, int):
        raise _error("method.charge must be an explicit integer", "ORCA_CHARGE_MULTIPLICITY_INVALID")
    multiplicity = _integer(method.get("multiplicity"), "method.multiplicity", 1)
    return charge, multiplicity


def _check_electron_parity(elements: list[str], charge: int, multiplicity: int) -> int:
    unknown = sorted({element for element in elements if element.casefold() not in _ATOMIC_NUMBER})
    if unknown:
        raise _error(
            "ORCA electron-count validation does not recognize element(s): " + ", ".join(unknown),
            "ORCA_ELECTRON_COUNT_UNRESOLVED",
        )
    electrons = sum(_ATOMIC_NUMBER[element.casefold()] for element in elements) - charge
    if electrons < 0 or multiplicity > electrons + 1 or (electrons - (multiplicity - 1)) % 2:
        raise _error(
            f"total electron count {electrons} is parity-inconsistent with spin multiplicity {multiplicity}",
            "ORCA_CHARGE_MULTIPLICITY_PARITY",
        )
    return electrons


def _model_family(plan: Any, structure: Mapping[str, Any]) -> str:
    metadata = _mapping(getattr(plan, "metadata", {}))
    model = (
        getattr(plan, "model_family", None)
        or structure.get("model_family")
        or metadata.get("model_family")
        or structure.get("system_type")
    )
    token = str(model or "").strip().upper().replace("-", "_")
    if token in {"COORDINATION_COMPLEX", "USER_SUPPLIED_STRUCTURE", "USER_SUPPLIED"}:
        token = "FINITE_CLUSTER"
    if token not in {"MOLECULE", "FINITE_CLUSTER"}:
        raise _error(
            f"ORCA supports only explicit finite molecular/cluster structures; got {token or 'UNDECLARED'}",
            "UNSUPPORTED_ENGINE_CAPABILITY",
        )
    return token


def _periodicity_issue(structure: Mapping[str, Any]) -> str | None:
    for key in ("pbc", "periodic", "is_periodic"):
        value = structure.get(key)
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            declared_periodic = any(bool(item) for item in value)
        elif isinstance(value, str):
            declared_periodic = value.strip().casefold() not in {"", "0", "false", "none", "no"}
        else:
            declared_periodic = bool(value)
        if declared_periodic:
            return f"structure.{key} declares periodic coordinates"
    for key in ("cell_periodicity", "boundary_conditions", "periodicity"):
        value = structure.get(key)
        if value is not None:
            token = str(value).strip().upper()
            if token not in {"NONE", "0", "FALSE", "NONPERIODIC", "NON-PERIODIC"}:
                return f"structure.{key} must explicitly be NONE for an ORCA finite system"
    return None


def _coordinates(plan: Any, context: Mapping[str, Any]) -> tuple[dict[str, Any], list[tuple[str, float, float, float]]]:
    root = _mapping(getattr(plan, "structure", {}))
    candidates = (
        _mapping(context.get("geometry")),
        _mapping(context.get("structure")),
        _mapping(root.get("geometry")),
        root,
    )
    for structure in candidates:
        raw_elements = structure.get("elements")
        raw_positions = structure.get("positions", structure.get("coordinates"))
        raw_atoms = structure.get("atoms")
        atoms: list[tuple[str, float, float, float]] = []
        if isinstance(raw_elements, (list, tuple)) and isinstance(raw_positions, (list, tuple)):
            if len(raw_elements) != len(raw_positions) or not raw_elements:
                continue
            for element, position in zip(raw_elements, raw_positions):
                if not isinstance(element, str) or not isinstance(position, (list, tuple)) or len(position) < 3:
                    raise _error("every ORCA atom must have an element and three Cartesian coordinates", "ORCA_COORDINATES_INVALID")
                try:
                    values = tuple(float(item) for item in position[:3])
                except (TypeError, ValueError, OverflowError) as exc:
                    raise _error("ORCA coordinates must be numeric", "ORCA_COORDINATES_INVALID") from exc
                if not all(math.isfinite(value) for value in values):
                    raise _error("ORCA coordinates must be finite numbers", "ORCA_COORDINATES_INVALID")
                atoms.append((element, *values))
        elif isinstance(raw_atoms, (list, tuple)) and raw_atoms:
            for atom in raw_atoms:
                if isinstance(atom, Mapping):
                    element = atom.get("element") or atom.get("symbol")
                    position = atom.get("position") or atom.get("coordinates")
                    if position is None:
                        position = [atom.get("x"), atom.get("y"), atom.get("z")]
                elif isinstance(atom, (list, tuple)) and len(atom) >= 4:
                    element, position = atom[0], atom[1:4]
                else:
                    raise _error("every ORCA atom must be an element plus three Cartesian coordinates", "ORCA_COORDINATES_INVALID")
                if not isinstance(element, str) or not isinstance(position, (list, tuple)) or len(position) < 3:
                    raise _error("every ORCA atom must have an element and three Cartesian coordinates", "ORCA_COORDINATES_INVALID")
                try:
                    values = tuple(float(item) for item in position[:3])
                except (TypeError, ValueError, OverflowError) as exc:
                    raise _error("ORCA coordinates must be numeric", "ORCA_COORDINATES_INVALID") from exc
                if not all(math.isfinite(value) for value in values):
                    raise _error("ORCA coordinates must be finite numbers", "ORCA_COORDINATES_INVALID")
                atoms.append((element, *values))
        if atoms:
            return dict(structure), atoms
    raise _error(
        "ORCA input generation requires explicit finite coordinates (elements + positions or atoms)",
        "ORCA_COORDINATES_MISSING",
    )


def _resources(plan: Any, context: Mapping[str, Any]) -> tuple[int, int | None]:
    execution = _mapping(getattr(plan, "execution", {}))
    resources = _mapping(context.get("resources")) or _mapping(execution.get("resources"))
    raw_nprocs = next((resources[key] for key in ("nprocs", "cores", "cpu_count", "cpus") if resources.get(key) is not None), None)
    nprocs = _integer(raw_nprocs, "execution.resources.nprocs", 1)
    maxcore_raw = resources.get("maxcore_mb", resources.get("maxcore"))
    maxcore = _integer(maxcore_raw, "execution.resources.maxcore_mb", 1) if maxcore_raw is not None else None
    return nprocs, maxcore


def _solvent_clause(method: Mapping[str, Any]) -> str | None:
    if "solvent" not in method and "solvation_model" not in method:
        raise _error(
            "method.solvent must be explicitly declared (use 'none' for gas phase or a solvent)",
            "ORCA_SOLVENT_CONFIGURATION_REQUIRED",
        )
    supplied = method.get("solvent")
    model = method.get("solvation_model")
    if isinstance(supplied, Mapping):
        name = supplied.get("name") or supplied.get("solvent")
        model = supplied.get("model") or model
    else:
        name = supplied
    if supplied is None or (isinstance(supplied, str) and supplied.strip().casefold() in {"none", "gas", "gas_phase"}):
        if model is not None and str(model).strip().upper() not in {"NONE", "GAS", "GAS_PHASE"}:
            raise _error("a solvent model was declared without a solvent name", "ORCA_SOLVENT_CONFIGURATION_INVALID")
        return None
    model_token = str(model or "CPCM").strip().upper()
    if model_token not in {"CPCM", "SMD"}:
        raise _error("method.solvation_model must be CPCM or SMD", "ORCA_SOLVENT_CONFIGURATION_INVALID")
    name = _text_token(name, "method.solvent")
    return f"CPCM({name})" if model_token == "CPCM" else f"SMD({name})"


def _task_keyword(operation: str) -> str:
    mapping = {
        "orca.sp": "SP",
        "orca.opt": "Opt",
        "orca.freq": "Freq",
        "orca.opt_freq": "Opt Freq",
    }
    try:
        return mapping[operation.casefold()]
    except KeyError as exc:
        raise _error(f"unsupported ORCA operation {operation!r}", "UNSUPPORTED_ENGINE_CAPABILITY") from exc


def _merge_typed_fields(
    target: Mapping[str, Any] | None, incoming: Mapping[str, Any], label: str
) -> dict[str, Any]:
    """Merge typed block fields case-insensitively without duplicate keywords."""
    merged: dict[str, Any] = {}
    for source in (target or {}, incoming):
        for raw_name, value in source.items():
            name = str(raw_name)
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
                raise _error(f"invalid ORCA {label} field name {name!r}", "ORCA_METHOD_INVALID")
            existing = next(
                (key for key in merged if key.casefold() == name.casefold()), None
            )
            merged[existing or name] = value
    return merged


def _render_geom_records(name: str, value: Any, indent: int) -> list[str]:
    """Render typed ORCA GEOM Constraints/Scan records as native brace statements."""
    records = value.get("records") if isinstance(value, Mapping) else value
    if not isinstance(records, (list, tuple)) or not records:
        raise _error(
            f"ORCA %geom {name} requires a non-empty records list",
            "ORCA_METHOD_INVALID",
        )
    lines = [" " * indent + name]
    for index, record in enumerate(records):
        if isinstance(record, str):
            raw = record.strip()
            if not raw or any(character in raw for character in "\r\n"):
                raise _error(f"ORCA %geom {name}[{index}] must be a single-line record", "ORCA_METHOD_INVALID")
            if name.casefold() == "constraints":
                raw = raw if raw.startswith("{") and raw.endswith("}") else "{ " + raw + " }"
            elif not raw.endswith(";"):
                raw += ";"
            lines.append(" " * (indent + 2) + raw)
            continue
        if not isinstance(record, Mapping):
            raise _error(f"ORCA %geom {name}[{index}] must be a typed object or record string", "ORCA_METHOD_INVALID")
        kind = _text_token(record.get("type", record.get("kind")), f"geom.{name}[{index}].type")
        atoms = record.get("atoms")
        if not isinstance(atoms, (list, tuple)) or not atoms:
            raise _error(f"ORCA %geom {name}[{index}].atoms must be a non-empty integer list", "ORCA_METHOD_INVALID")
        atom_tokens = [str(_integer(atom, f"geom.{name}[{index}].atoms[]", 0)) for atom in atoms]
        if name.casefold() == "constraints":
            action = _text_token(record.get("action", record.get("constraint")), f"geom.constraints[{index}].action")
            raw = "{ " + " ".join([kind, *atom_tokens, action]) + " }"
        else:
            start, stop, steps = record.get("start"), record.get("stop"), record.get("steps")
            if start is None or stop is None:
                raise _error(f"ORCA %geom Scan[{index}] needs start and stop", "ORCA_METHOD_INVALID")
            raw = (
                " ".join([kind, *atom_tokens]) + " = "
                + cls_value(start, "geom.scan.start") + ", "
                + cls_value(stop, "geom.scan.stop")
            )
            if steps is not None:
                raw += ", " + str(_integer(steps, "geom.scan.steps", 1))
            raw += ";"
        lines.append(" " * (indent + 2) + raw)
    lines.append(" " * indent + "end")
    return lines


def cls_value(value: Any, label: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise _error(f"{label} must be a finite number", "ORCA_METHOD_INVALID")
    return f"{float(value):.12g}"


@dataclass
class OrcaInputBuilder:
    """Typed ORCA 5.0.1/6.1.0 input emitter with conflict-aware route assembly."""

    dialect: str
    functional: str
    basis_set: str
    task: str
    charge: int
    multiplicity: int
    atoms: list[tuple[str, float, float, float]]
    nprocs: int
    maxcore_mb: int | None = None
    route_options: list[str] = field(default_factory=list)
    blocks: dict[str, dict[str, Any]] = field(default_factory=dict)

    _BLOCKS = {"pal", "scf", "geom", "freq", "cpcm", "elprop"}

    @staticmethod
    def _value(value: Any, label: str) -> str:
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            number = float(value)
            if not math.isfinite(number):
                raise _error(f"{label} must be finite", "ORCA_METHOD_INVALID")
            return f"{value:g}" if isinstance(value, float) else str(value)
        if isinstance(value, str) and value == value.strip() and value and not any(ch in value for ch in "\r\n"):
            return value
        raise _error(f"{label} contains an unsupported value type", "ORCA_METHOD_INVALID")

    @classmethod
    def _render_fields(cls, fields: Mapping[str, Any], indent: int = 2) -> list[str]:
        lines: list[str] = []
        for name in sorted(fields, key=lambda value: str(value).casefold()):
            key = str(name)
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", key):
                raise _error(f"invalid ORCA block field name {key!r}", "ORCA_METHOD_INVALID")
            value = fields[name]
            if isinstance(value, Mapping):
                lines.append(" " * indent + key)
                lines.extend(cls._render_fields(value, indent + 2))
                lines.append(" " * indent + "end")
            elif key.casefold() in {"constraints", "scan"}:
                lines.extend(_render_geom_records(key, value, indent))
            elif isinstance(value, (list, tuple)):
                if not value:
                    raise _error(f"ORCA block field {key} cannot be an empty list", "ORCA_METHOD_INVALID")
                values = " ".join(cls._value(item, f"{key}[]") for item in value)
                lines.append(" " * indent + key + " " + values)
            else:
                lines.append(" " * indent + key + " " + cls._value(value, key))
        return lines

    def render(self) -> str:
        if self.dialect not in {"orca_5", "orca_6"}:
            raise _error("ORCA builder requires explicit orca_5/orca_6 dialect", "ORCA_VERSION_DIALECT_REQUIRED")
        if self.task not in {"SP", "Opt", "Freq", "Opt Freq"}:
            raise _error(f"unsupported ORCA task {self.task!r}", "ORCA_METHOD_INVALID")
        if isinstance(self.charge, bool) or not isinstance(self.charge, int):
            raise _error("ORCA charge must be an integer", "ORCA_CHARGE_MULTIPLICITY_INVALID")
        if isinstance(self.multiplicity, bool) or not isinstance(self.multiplicity, int) or self.multiplicity < 1:
            raise _error("ORCA multiplicity must be a positive integer", "ORCA_CHARGE_MULTIPLICITY_INVALID")
        if isinstance(self.nprocs, bool) or not isinstance(self.nprocs, int) or self.nprocs < 1:
            raise _error("ORCA nprocs must be a positive integer", "ORCA_RESOURCES_INVALID")
        if self.maxcore_mb is not None and (
            isinstance(self.maxcore_mb, bool) or not isinstance(self.maxcore_mb, int) or self.maxcore_mb < 1
        ):
            raise _error("ORCA maxcore must be a positive integer in MB", "ORCA_RESOURCES_INVALID")

        tokens = [self.functional, self.basis_set, *self.task.split(), "TightSCF", *self.route_options]
        upper = [token.upper() for token in tokens]
        ri_tokens = [token for token in upper if token in {"RI", "RIJCOSX"}]
        if len(ri_tokens) > 1 or len(set(ri_tokens)) > 1:
            raise _error("RI and RIJCOSX are mutually exclusive ORCA route options", "ORCA_METHOD_CONFLICT")
        solvent_tokens = [token for token in upper if token.startswith("CPCM(") or token.startswith("SMD(")]
        if len(solvent_tokens) > 1:
            raise _error("CPCM and SMD solvent routes are mutually exclusive", "ORCA_SOLVENT_CONFIGURATION_INVALID")
        if len(set(upper)) != len(upper):
            raise _error("ORCA route contains duplicate or conflicting keywords", "ORCA_METHOD_CONFLICT")

        lines = [
            f"# pipeline_orca_version_dialect={self.dialect}",
            "! " + " ".join(tokens),
            "%pal",
            f"  nprocs {self.nprocs}",
        ]
        pal_fields = self.blocks.get("pal", {})
        if not isinstance(pal_fields, Mapping):
            raise _error("ORCA %pal must be a typed mapping", "ORCA_METHOD_INVALID")
        for key in sorted(pal_fields, key=lambda value: str(value).casefold()):
            if str(key).casefold() == "nprocs":
                if self._value(pal_fields[key], "pal.nprocs") != str(self.nprocs):
                    raise _error("%pal nprocs conflicts with execution resources", "ORCA_RESOURCES_INVALID")
                continue
            lines.append(f"  {key} {self._value(pal_fields[key], 'pal.' + str(key))}")
        lines.append("end")
        if self.maxcore_mb is not None:
            lines.append(f"%maxcore {self.maxcore_mb}")
        for name in ("scf", "geom", "freq", "cpcm", "elprop"):
            fields = self.blocks.get(name)
            if fields is None:
                continue
            if not isinstance(fields, Mapping):
                raise _error(f"ORCA %{name} must be a typed mapping", "ORCA_METHOD_INVALID")
            lines.append(f"%{name}")
            lines.extend(self._render_fields(fields))
            lines.append("end")
        if not self.atoms:
            raise _error("ORCA coordinate block must contain at least one atom", "ORCA_COORDINATES_MISSING")
        lines.append(f"* xyz {self.charge} {self.multiplicity}")
        for element, x, y, z in self.atoms:
            if not re.fullmatch(r"[A-Z][a-z]?", element):
                raise _error(f"invalid ORCA coordinate element {element!r}", "ORCA_COORDINATES_INVALID")
            if not all(math.isfinite(float(value)) for value in (x, y, z)):
                raise _error("ORCA coordinates must be finite", "ORCA_COORDINATES_INVALID")
            lines.append(f"{element:<3s} {float(x): .12f} {float(y): .12f} {float(z): .12f}")
        lines.append("*")
        return "\n".join(lines) + "\n"


def _parse_orca_text(text: str) -> dict[str, Any]:
    routes = [line.strip()[1:].strip() for line in text.splitlines() if re.match(r"^\s*!", line)]
    route = " ".join(routes)
    coordinates: list[tuple[str, float, float, float]] = []
    charge = multiplicity = None
    in_xyz = False
    xyz_started = False
    for line in text.splitlines():
        stripped = line.strip()
        if not xyz_started and re.match(r"^\*\s*xyz\s+", stripped, re.I):
            parts = stripped.split()
            if len(parts) != 4:
                return {"status": "FAIL", "reason": "ORCA * xyz header must provide explicit charge and multiplicity"}
            try:
                charge, multiplicity = int(parts[2]), int(parts[3])
            except ValueError:
                return {"status": "FAIL", "reason": "ORCA * xyz charge and multiplicity must be integers"}
            xyz_started = in_xyz = True
            continue
        if in_xyz:
            if stripped == "*":
                in_xyz = False
                break
            match = _COORD.match(line)
            if not match:
                return {"status": "FAIL", "reason": f"invalid ORCA Cartesian coordinate row: {stripped!r}"}
            values = tuple(float(match.group(index).replace("D", "E").replace("d", "e")) for index in (2, 3, 4))
            if not all(math.isfinite(value) for value in values):
                return {"status": "FAIL", "reason": "ORCA coordinates must be finite"}
            coordinates.append((match.group(1), *values))
    if not route:
        return {"status": "FAIL", "reason": "ORCA input is missing an explicit ! route line"}
    if not xyz_started or in_xyz or not coordinates:
        return {"status": "FAIL", "reason": "ORCA input requires one complete non-empty * xyz coordinate block"}
    nprocs_match = re.search(r"(?im)^\s*nprocs\s+(\d+)\b", text)
    if not re.search(r"(?im)^\s*%pal\b", text) or not nprocs_match:
        return {"status": "FAIL", "reason": "ORCA input requires an explicit %pal nprocs resource block"}
    tokens = route.split()
    basis = next((token for token in tokens if _BASIS.fullmatch(token)), None)
    functional = next((token for token in tokens if _FUNCTIONAL.fullmatch(token)), None)
    route_upper = route.upper()
    operation = "orca.opt_freq" if re.search(r"\bOPT\b", route_upper) and re.search(r"\bFREQ\b", route_upper) else ("orca.freq" if re.search(r"\bFREQ\b", route_upper) else (
        "orca.opt" if re.search(r"\bOPT\b", route_upper) else (
            "orca.sp" if re.search(r"\bSP\b", route_upper) else None
        ))
    )
    if functional is None or basis is None:
        return {"status": "FAIL", "reason": "ORCA ! route must explicitly declare a recognized functional and basis set"}
    if operation is None:
        return {"status": "FAIL", "reason": "ORCA ! route must explicitly declare SP, Opt or Freq"}
    if _PERIODIC_MARKERS.search(text) or re.search(r"(?im)^\s*\*\s*xyzfile\b", text):
        return {"status": "FAIL", "reason": "ORCA input contains unsupported periodic or external-coordinate syntax"}
    return {
        "status": "PASS",
        "format_id": "orca_input",
        "route": route,
        "functional": functional,
        "basis_set": basis,
        "operation": operation,
        "charge": charge,
        "multiplicity": multiplicity,
        "elements": [atom[0] for atom in coordinates],
        "coordinates": [list(atom[1:]) for atom in coordinates],
        "nprocs": int(nprocs_match.group(1)),
        "cpcm": bool(re.search(r"\b(?:CPCM|SMD)(?:\s*\(|\b)", route, re.I) or re.search(r"(?im)^\s*%cpcm\b", text)),
    }


_CAPABILITY = BackendCapability(
    backend_id="orca",
    backend_version="1.0.0",
    input_formats=("orca_input",),
    operations=("orca.sp", "orca.opt", "orca.freq", "orca.opt_freq"),
    capabilities=(
        "parse_input", "validate_input", "generate_input",
        "optional_orca_2mkl_output", "optional_gbw_output",
    ),
    executable_names=("orca", "orca_2mkl"),
    version_policy="explicit orca_version_dialect is required: orca_5 or orca_6",
    metadata={
        "engine_name": "ORCA",
        "engine_categories": ["quantum_chemistry", "finite_system"],
        "implementation_status": "IMPLEMENTED",
        "model_families": ["MOLECULE", "FINITE_CLUSTER", "COORDINATION_COMPLEX", "USER_SUPPLIED_STRUCTURE"],
        "rejected_model_families": ["PERIODIC_SLAB", "PERIODIC_BULK"],
        "version_dialects": {
            "orca_5": ["5.0.4", "5.0.1"],
            "orca_6": ["6.1.0"],
        },
        "optional_outputs": {
            "gbw": {"suffix": ".gbw", "optional": True},
            "orca_2mkl": {"tool": "orca_2mkl", "optional": True},
        },
    },
)


class OrcaCalculationInputBackend:
    """ORCA 5/6 input parser, validator and deterministic finite-system generator."""

    capability = _CAPABILITY

    def validate_plan(self, plan: Any) -> list[str]:
        issues: list[str] = []
        calculations = tuple(getattr(plan, "calculations", ()) or ())
        if not calculations:
            return ["ORCA plan must declare at least one calculation stage"]
        try:
            structure, _atoms = _coordinates(plan, {})
            _model_family(plan, structure)
            periodicity = _periodicity_issue(structure)
            if periodicity:
                issues.append(periodicity)
        except CalculationInputError as exc:
            issues.append(f"{exc.code}: {exc}")
        for stage in calculations:
            if not isinstance(stage, Mapping):
                issues.append("ORCA calculation stages must be objects")
                continue
            operation = str(stage.get("operation") or "").casefold()
            if operation not in self.capability.operations:
                issues.append(f"unsupported ORCA operation {operation!r}")
                continue
            method = _method_for(plan, stage)
            if _version_dialect(method, stage) is None:
                issues.append(f"{stage.get('id') or operation}: explicit orca_version_dialect (orca_5/orca_6) is required")
            try:
                _functional(method)
                _basis(method)
                charge, multiplicity = _charge_and_multiplicity(method)
                _resources(plan, {})
                structure, atoms = _coordinates(plan, {})
                _check_electron_parity([atom[0] for atom in atoms], charge, multiplicity)
                _solvent_clause(method)
                _model_family(plan, structure)
                periodicity = _periodicity_issue(structure)
                if periodicity:
                    issues.append(periodicity)
            except CalculationInputError as exc:
                issues.append(f"{stage.get('id') or operation}: {exc.code}: {exc}")
        return issues

    def parse_input(
        self, input_path: Path, *, format_id: str, context: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if format_id != "orca_input":
            return {"status": "BLOCKED", "reason": f"ORCA backend does not parse format {format_id!r}"}
        try:
            text = Path(input_path).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            return {"status": "BLOCKED", "reason": f"ORCA input cannot be read as UTF-8: {exc}"}
        parsed = _parse_orca_text(text)
        if parsed.get("status") != "PASS":
            return parsed
        method = _mapping(context.get("method"))
        dialect = _version_dialect(method, context=context)
        if dialect is None:
            return {"status": "BLOCKED", "reason": "explicit orca_version_dialect is required; runtime/path guessing is disabled"}
        syntax = validate_orca_input_syntax(text, version_dialect=dialect)
        if syntax.get("status") != "PASS":
            return {"status": syntax.get("status", "FAIL"), "reason": "ORCA strict syntax schema validation did not pass", "errors": syntax.get("errors", [])}
        parsed["version_dialect"] = dialect
        parsed["syntax_validation"] = syntax
        parsed["input_path"] = str(input_path)
        return parsed

    def validate_input(
        self, input_path: Path, *, format_id: str,
        parsed: Mapping[str, Any], context: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if format_id != "orca_input":
            return {"status": "BLOCKED", "reason": f"ORCA validator does not support format {format_id!r}"}
        if str(parsed.get("status", "")).upper() != "PASS":
            return {"status": "FAIL", "reason": "ORCA parser or syntax schema did not pass"}
        try:
            deck_text = Path(input_path).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            return {"status": "FAIL", "reason": f"ORCA input cannot be read for strict syntax validation: {exc}"}
        method = _mapping(context.get("method"))
        dialect = _version_dialect(method, context=context)
        if dialect is None or parsed.get("version_dialect") != dialect:
            return {"status": "BLOCKED", "reason": "ORCA version dialect must be explicitly declared as orca_5 or orca_6"}
        syntax = validate_orca_input_syntax(deck_text, version_dialect=dialect)
        if syntax.get("status") != "PASS":
            return {"status": syntax.get("status", "FAIL"), "reason": "ORCA strict syntax schema validation did not pass", "errors": syntax.get("errors", [])}
        structure = _mapping(context.get("structure")) or _mapping(context.get("geometry"))
        model_family = str(
            context.get("model_family") or structure.get("model_family") or structure.get("system_type") or ""
        ).strip().upper()
        if model_family in {"COORDINATION_COMPLEX", "USER_SUPPLIED", "USER_SUPPLIED_STRUCTURE"}:
            model_family = "FINITE_CLUSTER"
        if model_family not in {"MOLECULE", "FINITE_CLUSTER"}:
            return {"status": "BLOCKED", "reason": "ORCA requires an explicit finite molecular/cluster model family"}
        periodicity = _periodicity_issue(structure)
        if periodicity:
            return {"status": "FAIL", "reason": periodicity}
        try:
            if not method:
                return {"status": "BLOCKED", "reason": "explicit CalculationPlan method fields are required; the ORCA deck cannot authorize its own chemistry"}
            charge, multiplicity = _charge_and_multiplicity(method)
            _check_electron_parity(list(parsed.get("elements") or []), charge, multiplicity)
            if parsed.get("charge") != charge or parsed.get("multiplicity") != multiplicity:
                return {"status": "FAIL", "reason": "ORCA deck charge/multiplicity does not match the explicit CalculationPlan method"}
            if _functional(method).casefold() != str(parsed.get("functional") or "").casefold():
                return {"status": "FAIL", "reason": "ORCA deck functional does not match the explicit CalculationPlan method"}
            if _basis(method).casefold() != str(parsed.get("basis_set") or "").casefold():
                return {"status": "FAIL", "reason": "ORCA deck basis set does not match the explicit CalculationPlan method"}
            solvent_clause = _solvent_clause(method)
            if solvent_clause and not parsed.get("cpcm"):
                return {"status": "FAIL", "reason": "explicit CPCM solvent is missing from the ORCA input route"}
            expected_operation = str(context.get("operation") or "").casefold()
            if expected_operation and parsed.get("operation") != expected_operation:
                return {"status": "FAIL", "reason": f"ORCA route {parsed.get('operation')!r} does not match plan operation {expected_operation!r}"}
            if parsed.get("nprocs", 0) < 1:
                return {"status": "FAIL", "reason": "ORCA %pal nprocs must be positive"}
            resources = _mapping(context.get("resources"))
            declared_nprocs = next((resources[key] for key in ("nprocs", "cores", "cpu_count", "cpus") if resources.get(key) is not None), None)
            if declared_nprocs is not None and parsed["nprocs"] != declared_nprocs:
                return {"status": "FAIL", "reason": "ORCA %pal nprocs does not match explicit CalculationPlan resources"}
            if parsed.get("cpcm") and not method.get("solvent"):
                return {"status": "FAIL", "reason": "ORCA deck declares CPCM but no explicit solvent is present in CalculationPlan method"}
        except CalculationInputError as exc:
            return {"status": "FAIL", "reason": f"{exc.code}: {exc}"}
        return {
            "status": "PASS",
            "version_dialect": dialect,
            "electron_count": sum(_ATOMIC_NUMBER[item.casefold()] for item in parsed["elements"]) - charge,
            "nonperiodic_coordinates": True,
            "resources": {"nprocs": parsed["nprocs"]},
        }

    def generate_input(
        self, plan: Any, stage: Mapping[str, Any], *, context: Mapping[str, Any]
    ) -> str:
        method = _method_for(plan, stage)
        dialect = _version_dialect(method, stage, context)
        if dialect is None:
            raise _error("ORCA generation requires explicit orca_version_dialect='orca_5' or 'orca_6'", "ORCA_VERSION_DIALECT_REQUIRED")
        structure, atoms = _coordinates(plan, context)
        _model_family(plan, structure)
        periodicity = _periodicity_issue(structure)
        if periodicity:
            raise _error(periodicity, "ORCA_PERIODIC_COORDINATES_UNSUPPORTED")
        functional, basis = _functional(method), _basis(method)
        charge, multiplicity = _charge_and_multiplicity(method)
        _check_electron_parity([atom[0] for atom in atoms], charge, multiplicity)
        nprocs, maxcore = _resources(plan, context)
        operation = str(stage.get("operation") or "").casefold()
        task = _task_keyword(operation)
        solvent = _solvent_clause(method)
        route_options: list[str] = []
        dispersion = method.get("dispersion_model", method.get("dispersion"))
        if isinstance(dispersion, Mapping):
            dispersion = dispersion.get("model") or dispersion.get("type")
        if dispersion:
            dispersion_token = _text_token(str(dispersion), "method.dispersion")
            route_options.append(dispersion_token)
        ri_value = method.get("ri_type", method.get("ri"))
        if ri_value:
            if isinstance(ri_value, bool):
                raise _error("method.ri=true requires explicit method.ri_type", "ORCA_METHOD_INVALID")
            ri_token = _text_token(str(ri_value), "method.ri_type").upper()
            if ri_token not in {"RI", "RIJCOSX"}:
                raise _error("method.ri_type must be RI or RIJCOSX", "ORCA_METHOD_INVALID")
            route_options.append(ri_token)
        aux_basis = method.get("auxiliary_basis", method.get("aux_basis"))
        if aux_basis:
            route_options.append(_text_token(str(aux_basis), "method.auxiliary_basis"))
        grid = method.get("integration_grid", method.get("grid"))
        if grid is not None:
            if isinstance(grid, int) and not isinstance(grid, bool):
                if grid < 1 or grid > 9:
                    raise _error("ORCA integration grid must be between 1 and 9", "ORCA_METHOD_INVALID")
                grid = f"Grid{grid}"
            grid_token = _text_token(str(grid), "method.integration_grid")
            if not re.fullmatch(r"(?:DefGrid[1-9]|Grid[1-9])", grid_token, re.I):
                raise _error("ORCA integration_grid must be an explicit GridN or DefGridN token", "ORCA_METHOD_INVALID")
            route_options.append(grid_token)
        if solvent and solvent.upper().startswith("CPCM("):
            route_options.append(solvent)
        blocks: dict[str, dict[str, Any]] = {}
        raw_blocks = method.get("blocks")
        if raw_blocks is not None:
            if not isinstance(raw_blocks, Mapping):
                raise _error("method.blocks must be a mapping of typed ORCA blocks", "ORCA_METHOD_INVALID")
            for name, fields in raw_blocks.items():
                block_name = str(name).strip().casefold()
                if block_name not in OrcaInputBuilder._BLOCKS or not isinstance(fields, Mapping):
                    raise _error(f"unsupported or malformed ORCA block {name!r}", "ORCA_METHOD_INVALID")
                blocks[block_name] = _merge_typed_fields(blocks.get(block_name), fields, block_name)
        for name in ("pal", "scf", "geom", "freq", "cpcm", "elprop"):
            value = method.get(name)
            if value is not None:
                if not isinstance(value, Mapping):
                    raise _error(f"method.{name} must be a mapping", "ORCA_METHOD_INVALID")
                blocks[name] = _merge_typed_fields(blocks.get(name), value, name)
        max_scf = method.get("max_scf_iterations")
        if max_scf is not None:
            blocks["scf"] = _merge_typed_fields(
                blocks.get("scf"),
                {"MaxIter": _integer(max_scf, "method.max_scf_iterations", 1)},
                "scf",
            )
        cpcm_fields = blocks.get("cpcm", {})
        smd_key = next((key for key in cpcm_fields if str(key).casefold() == "smd"), None)
        smd_enabled = str(cpcm_fields[smd_key]).strip().casefold() in {
            "true", "t", ".true.", "yes", "on", "1"
        } if smd_key is not None else False
        smd_disabled = str(cpcm_fields[smd_key]).strip().casefold() in {
            "false", "f", ".false.", "no", "off", "0"
        } if smd_key is not None else False
        solvent_is_smd = bool(solvent and solvent.upper().startswith("SMD("))
        if solvent_is_smd:
            if smd_disabled:
                raise _error(
                    "method.solvation_model='SMD' conflicts with an explicit false %cpcm smd field",
                    "ORCA_SOLVENT_CONFIGURATION_INVALID",
                )
            solvent_name = solvent[4:-1]
            existing_smd_solvent = next(
                (value for key, value in cpcm_fields.items() if str(key).casefold() == "smdsolvent"),
                None,
            )
            if existing_smd_solvent is not None and str(existing_smd_solvent).casefold() != solvent_name.casefold():
                raise _error(
                    "method.solvent conflicts with %cpcm smdsolvent",
                    "ORCA_SOLVENT_CONFIGURATION_INVALID",
                )
            cpcm_fields[smd_key or "smd"] = True
            cpcm_fields["smdsolvent"] = solvent_name
            blocks["cpcm"] = cpcm_fields
        elif smd_enabled:
            if solvent is None:
                raise _error(
                    "%cpcm smd=true requires an explicit method.solvent with solvation_model='SMD'",
                    "ORCA_SOLVENT_CONFIGURATION_INVALID",
                )
            raise _error(
                "method.solvation_model='CPCM' conflicts with %cpcm smd=true",
                "ORCA_SOLVENT_CONFIGURATION_INVALID",
            )
        builder = OrcaInputBuilder(
            dialect=dialect,
            functional=functional,
            basis_set=basis,
            task=task,
            charge=charge,
            multiplicity=multiplicity,
            atoms=atoms,
            nprocs=nprocs,
            maxcore_mb=maxcore,
            route_options=route_options,
            blocks=blocks,
        )
        output = builder.render()
        # Round-trip through the strict versioned schema before returning a deck.
        parsed = _parse_orca_text(output)
        syntax = validate_orca_input_syntax(output, version_dialect=dialect)
        if parsed.get("status") != "PASS" or syntax.get("status") != "PASS":
            details = parsed.get("reason") or "; ".join(syntax.get("errors") or [])
            raise _error(
                f"generated ORCA input failed strict parser/schema validation: {details}",
                "ORCA_GENERATED_INPUT_INVALID",
            )
        return output

    def optional_output_declarations(
        self, stage: Mapping[str, Any], *, context: Mapping[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """Declare optional post-run files without invoking ORCA or orca_2mkl."""
        requested = set(stage.get("optional_outputs") or ())
        requested.update(_mapping(context).get("optional_outputs") or ())
        declarations: list[dict[str, Any]] = []
        if "gbw" in requested:
            declarations.append({"role": "orca_gbw", "pattern": "{basename}.gbw", "optional": True})
        if "orca_2mkl" in requested:
            declarations.append({
                "role": "orca_2mkl_molden", "tool": "orca_2mkl",
                "input_pattern": "{basename}.gbw", "arguments": ["{basename}", "-molden"],
                "optional": True,
            })
        return declarations


ORCA_BACKEND = OrcaCalculationInputBackend()

__all__ = ["OrcaCalculationInputBackend", "ORCA_BACKEND"]
