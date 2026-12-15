"""Generic, deterministic CP2K input policy (solver, spin prints, walltime, restart).

This module contains no molecule, composition or system identifier. Every decision
is derived from generic system electronic properties, explicit caller strategy and
the declarative reference policy in ``cp2k_physics_hpc_rules.json``.

The module is a pure policy/rewrite layer: it never writes files, never submits a
job, never grants scientific approval and never grants execution authorization.
All functions are safe to call repeatedly (idempotent) and fail closed on malformed
restart lineage or missing target sections.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence

from .cp2k_ast_builder import parse_to_ast, upsert_section, upsert_keyword, remove_section, serialize_ast

RULES_PATH = (
    Path(__file__).resolve().parent
    / "scientific_planning"
    / "dft_profiles"
    / "cp2k_physics_hpc_rules.json"
)


class CP2KInputPolicyError(ValueError):
    """Raised when a generic input policy cannot be applied safely."""


class RestartBindingError(CP2KInputPolicyError):
    """Raised when a parent restart/wfn artifact binding is not fully lineage-bound."""


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ROLE_TOKENS = frozenset({"restart", "wfn"})
_MOLECULAR_CLASSES = frozenset({
    "molecule", "molecules", "isolated_molecule", "isolatedmolecule",
    "molecular", "coordination_complex", "coordinationcomplex",
    "coordination", "complex", "molecular_complex", "molecularcomplex",
})
_CLUSTER_CLASSES = frozenset({
    "finite_cluster", "finitecluster", "cluster",
    "finite_metal_cluster", "finitemetalcluster",
})
_METAL_CLASSES = frozenset({
    "isolated_cluster_metal", "isolatedclustermetal", "metal_cluster", "metalcluster",
    "periodic_slab_metal", "periodicslabmetal", "slab", "surface",
    "periodic_bulk_metal", "periodicbulkmetal", "bulk_metal",
    "periodic_bulk_insulator", "periodicbulkinsulator", "periodic_bulk", "bulk",
})
_NONPERIODIC_TOKENS = frozenset({"none", "molecule", "cluster", "false", "0", "isolated"})
# Generic periodic-table classification only. An explicit system_type or an
# explicit is_metal/insulating declaration always takes priority over this hint.
_METALLIC_ELEMENTS = frozenset(
    "Li Be Na Mg Al K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Rb Sr Y Zr Nb Mo Tc "
    "Ru Rh Pd Ag Cd Cs Ba La Hf Ta W Re Os Ir Pt Au Hg Fr Ra Ac Th Pa U "
    "Ga In Sn Tl Pb Bi Po".split()
)
_TASK_TOKENS = {
    "SP": "SP", "SINGLEPOINT": "SP", "ENERGY": "ENERGY",
    "GEOOPT": "GEO_OPT", "GEOMETRYOPTIMIZATION": "GEO_OPT", "OPT": "GEO_OPT",
    "VIB": "VIB", "VIBRATIONALANALYSIS": "VIB", "FREQ": "VIB",
    "TS": "TS", "TRANSITIONSTATE": "TS",
}
_POLICY_CACHE: dict[str, Any] = {}


def load_input_generation_policy() -> dict[str, Any]:
    """Return the declarative generic input-generation policy (or an empty mapping)."""
    cached = _POLICY_CACHE.get("policy")
    if cached is not None:
        return cached
    policy: dict[str, Any] = {}
    try:
        rules = json.loads(RULES_PATH.read_text(encoding="utf-8"))
        candidate = rules.get("cp2k_input_generation_policy")
        if isinstance(candidate, Mapping):
            policy = dict(candidate)
    except (OSError, ValueError, TypeError):
        policy = {}
    _POLICY_CACHE["policy"] = policy
    return policy


def _section_policy(name: str) -> dict[str, Any]:
    value = load_input_generation_policy().get(name)
    return dict(value) if isinstance(value, Mapping) else {}


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _positive_int(value: Any, default: int | None = None) -> int | None:
    number = _number(value)
    if number is None or number <= 0 or not number.is_integer():
        return default
    return int(number)


def _token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").strip().casefold())


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"), allow_nan=False, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_file_name(value: Any, *, role: str) -> str:
    name = str(value or "").strip()
    if not name or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
        raise RestartBindingError(f"{role} binding file_name must be a plain, safe base name")
    lowered = name.casefold()
    if role == "restart" and not (lowered.endswith(".restart") or ".restart" in lowered):
        raise RestartBindingError("restart binding file_name must be a CP2K *.restart file")
    if role == "wfn" and not lowered.endswith(".wfn"):
        raise RestartBindingError("wfn binding file_name must be a CP2K *.wfn file")
    return name


def _safe_shared_cp2k_path(value: Any, *, role: str) -> str:
    """Validate an explicit absolute POSIX path visible to the target CP2K runtime."""
    raw = str(value or "").strip()
    path = PurePosixPath(raw)
    if (
        not raw
        or not path.is_absolute()
        or raw.startswith("//")
        or any(part in {".", ".."} for part in path.parts)
        or any(character.isspace() or ord(character) < 32 for character in raw)
        or any(character in raw for character in {'"', "'", "\\", "\x00"})
    ):
        raise RestartBindingError(
            f"{role} binding shared_filesystem_path must be a normalized absolute POSIX path without whitespace"
        )
    _safe_file_name(path.name, role=role)
    return str(path)


def _ast_direct_key(section: Mapping[str, Any], name: str) -> str | None:
    matches = [key for key in section if str(key).casefold().lstrip("+") == name.casefold()]
    if len(matches) > 1:
        raise CP2KInputPolicyError(f"ambiguous CP2K AST keyword/section {name!r}")
    return matches[0] if matches else None


def _ast_section_at(tree: dict[str, Any], path: str, *, create: bool = False) -> dict[str, Any]:
    node = tree
    for name in path.split("."):
        key = _ast_direct_key(node, name)
        if key is None:
            if not create:
                raise CP2KInputPolicyError(f"CP2K AST section {path!r} is missing")
            key = name.casefold()
            node[key] = {}
        value = node[key]
        if isinstance(value, list):
            if len(value) != 1 or not isinstance(value[0], dict):
                raise CP2KInputPolicyError(f"CP2K AST section {path!r} is repeated ambiguously")
            value = value[0]
        if not isinstance(value, dict):
            raise CP2KInputPolicyError(f"CP2K AST path {path!r} collides with a keyword")
        node = value
    return node


def _ast_serialize(tree: Mapping[str, Any], operation: str) -> str:
    try:
        return serialize_ast(tree)
    except Exception as exc:
        raise CP2KInputPolicyError(
            f"{operation} AST serialization failed: {type(exc).__name__}: {exc}"
        ) from exc


def _block(text: str, name: str) -> re.Match[str] | None:
    return re.search(
        rf"(?ims)^(?P<indent>[ \t]*)&{name}\b[^\n]*\n(?P<body>.*?)^[ \t]*&END\s+{name}\b",
        text,
    )


def _band_gap(system: Mapping[str, Any], method: Mapping[str, Any]) -> float | None:
    raw = system.get("band_gap_ev", system.get("band_gap",
          method.get("band_gap_ev", method.get("band_gap"))))
    return _number(raw)


def _has_metallic_elements(system: Mapping[str, Any], method: Mapping[str, Any]) -> bool:
    raw = (system.get("elements", system.get("symbols", system.get("atom_symbols")))
           or method.get("elements", method.get("symbols")))
    if isinstance(raw, Mapping):
        symbols = [str(key) for key, value in raw.items()
                   if _positive_int(value, 0) and _positive_int(value, 0) > 0]
    elif isinstance(raw, (list, tuple)):
        symbols = []
        for item in raw:
            if isinstance(item, Mapping):
                symbols.append(str(item.get("element", item.get("symbol", ""))))
            elif isinstance(item, (list, tuple)) and item and isinstance(item[0], str):
                symbols.append(str(item[0]))
            else:
                symbols.append(str(item))
    else:
        return False
    return any(str(symbol).strip().capitalize() in _METALLIC_ELEMENTS for symbol in symbols if symbol)


_TRANSITION_METAL_ELEMENTS = frozenset(
    "Sc Ti V Cr Mn Fe Co Ni Cu Y Zr Nb Mo Tc Ru Rh Pd Ag Hf Ta W Re Os Ir Pt Au".split()
)


def _transition_metal_atom_count(system: Mapping[str, Any], method: Mapping[str, Any]) -> int:
    """Count generic transition-metal atoms from common element descriptors."""
    raw = (
        system.get("elements", system.get("symbols", system.get("atom_symbols")))
        or method.get("elements", method.get("symbols"))
    )
    if isinstance(raw, Mapping):
        if "element" in raw or "symbol" in raw:
            symbol = raw.get("element", raw.get("symbol"))
            count = _positive_int(raw.get("count", raw.get("atom_count")), 1) or 1
            return count if str(symbol or "").strip().capitalize() in _TRANSITION_METAL_ELEMENTS else 0
        total = 0
        for symbol, raw_count in raw.items():
            count = _positive_int(raw_count, 1) or 1
            if str(symbol).strip().capitalize() in _TRANSITION_METAL_ELEMENTS:
                total += count
        return total
    if isinstance(raw, (list, tuple)):
        total = 0
        for item in raw:
            if isinstance(item, Mapping):
                symbol = item.get("element", item.get("symbol", ""))
                count = _positive_int(item.get("count", item.get("atom_count")), 1) or 1
            elif isinstance(item, (list, tuple)) and item:
                symbol = item[0]
                count = (_positive_int(item[1], 1) or 1) if len(item) > 1 else 1
            else:
                symbol, count = item, 1
            if str(symbol or "").strip().capitalize() in _TRANSITION_METAL_ELEMENTS:
                total += count
        return total
    return 0


def _default_outer_scf_max_scf(system: Mapping[str, Any], method: Mapping[str, Any]) -> int:
    """Keep small-system defaults intact and relax the outer loop for large metal-rich systems."""
    system_scf = system.get("scf") if isinstance(system.get("scf"), Mapping) else {}
    method_scf = method.get("scf") if isinstance(method.get("scf"), Mapping) else {}
    owner_value = (
        system_scf.get("outer_scf_max_scf") or system.get("outer_scf_max_scf")
        or method_scf.get("outer_scf_max_scf") or method.get("outer_scf_max_scf")
    )
    explicit = _positive_int(owner_value)
    if explicit is not None:
        return explicit
    atom_count = _positive_int(system.get("atom_count", method.get("atom_count")))
    large = atom_count is not None and atom_count >= 60
    metal_rich = _transition_metal_atom_count(system, method) >= 2
    return 50 if large or metal_rich else 20


def classify_system(system: Mapping[str, Any] | None = None,
                    method: Mapping[str, Any] | None = None) -> str:
    """Map generic system descriptors to a policy class (no specific-system names)."""
    sys_map = dict(system) if isinstance(system, Mapping) else {}
    met_map = dict(method) if isinstance(method, Mapping) else {}
    raw = (sys_map.get("system_type") or sys_map.get("system_family")
           or met_map.get("system_type") or met_map.get("system_family"))
    key = _token(raw)
    if key in _MOLECULAR_CLASSES:
        return "coordination_complex" if "complex" in key else "isolated_molecule"
    if key in _CLUSTER_CLASSES:
        gap = _band_gap(sys_map, met_map)
        explicit_insulating = sys_map.get("closed_shell") is True or sys_map.get("insulating") is True
        insulating = (
            ((gap is not None and gap > 0.5) or explicit_insulating)
            and not (_has_metallic_elements(sys_map, met_map) and not explicit_insulating)
        )
        return "finite_cluster_insulating" if insulating else "isolated_cluster_metal"
    if key in _METAL_CLASSES:
        return key
    boundary = str(sys_map.get("boundary_conditions", sys_map.get("periodicity",
                   met_map.get("cell_periodicity", ""))) or "")
    nonperiodic = _token(boundary) in _NONPERIODIC_TOKENS
    gap = _band_gap(sys_map, met_map)
    if nonperiodic:
        explicit_insulating = sys_map.get("closed_shell") is True or sys_map.get("insulating") is True
        if gap is not None and gap > 0.5 and not (
            _has_metallic_elements(sys_map, met_map) and not explicit_insulating
        ):
            return "nonperiodic_insulating"
        return "isolated_cluster_metal" if (
            sys_map.get("is_metal") is True or _has_metallic_elements(sys_map, met_map)
        ) else "UNRESOLVED"
    if boundary:
        return "periodic_bulk_metal" if (gap is not None and gap <= 0.5) else "periodic_bulk_insulator"
    return "UNRESOLVED"


def _group_solver_lock(group_policy: Mapping[str, Any] | None) -> str | None:
    if not isinstance(group_policy, Mapping):
        return None
    locked = group_policy.get("locked")
    locked_map = dict(locked) if isinstance(locked, Mapping) else {}
    fields = group_policy.get("locked_fields", ())
    if isinstance(fields, str):
        fields = [fields]
    normalized = {_token(item) for item in fields} if isinstance(fields, (list, tuple, set)) else set()
    value = (locked_map.get("solver") or locked_map.get("scf_solver")
             or group_policy.get("locked_solver") or group_policy.get("required_solver")
             or group_policy.get("scf_solver"))
    is_locked = bool(
        value or group_policy.get("lock_solver") is True
        or group_policy.get("solver_locked") is True
        or {"solver", "scfsolver", "scfmethod"} & normalized
    )
    if not value and is_locked:
        value = group_policy.get("solver") or group_policy.get("method")
    return str(value).upper() if value and is_locked else None


def resolve_scf_strategy(system: Mapping[str, Any] | None = None,
                         method: Mapping[str, Any] | None = None, *,
                         group_policy: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Resolve a generic OT/DIAGONALIZATION strategy with full provenance.

    Molecules and coordination complexes (including open-shell and broken-symmetry
    declarations) prefer OT with integer occupations and no SMEAR. Truly metallic
    clusters and periodic metals retain the explicit DIAGONALIZATION + SMEAR route.
    An explicit owner strategy, strict-diagonalization flag or locked group solver
    always wins.
    """
    sys_map = dict(system) if isinstance(system, Mapping) else {}
    met_map = dict(method) if isinstance(method, Mapping) else {}
    system_class = classify_system(sys_map, met_map)
    gap = _band_gap(sys_map, met_map)
    strict = bool(
        sys_map.get("strict_diagonalization") is True
        or met_map.get("strict_diagonalization") is True
        or (isinstance(group_policy, Mapping) and group_policy.get("strict_diagonalization") is True)
    )
    explicit_metal = bool(
        sys_map.get("is_metal") is True or sys_map.get("is_metallic") is True
        or met_map.get("is_metal") is True or met_map.get("is_metallic") is True
    )
    smearing = met_map.get("smearing")
    if isinstance(smearing, Mapping):
        owner_smearing = bool(smearing.get("enabled", True))
    elif smearing is not None:
        owner_smearing = bool(smearing)
    else:
        owner_smearing = bool(sys_map.get("smearing_requested") is True)
    locked_solver = _group_solver_lock(group_policy)
    molecular_like = system_class in {
        "isolated_molecule", "coordination_complex",
        "finite_cluster_insulating", "nonperiodic_insulating",
    }
    narrow_gap = gap is not None and 0 < gap <= 0.5 and system_class != "coordination_complex"
    force_diagonalization = bool(
        strict or explicit_metal or narrow_gap or system_class in _METAL_CLASSES
    )
    # A locked group solver is preserved where the system class is not a clearly
    # molecular/insulating one; the molecular OT exception is deliberately kept.
    if not molecular_like and locked_solver == "DIAGONALIZATION":
        force_diagonalization = True
    requested = str((met_map.get("scf") or {}).get("method") if isinstance(met_map.get("scf"), Mapping)
                    else met_map.get("scf_method") or "").upper()

    if force_diagonalization:
        reasons = []
        if strict:
            reasons.append("strict_diagonalization")
        if explicit_metal:
            reasons.append("explicit_is_metallic")
        if narrow_gap:
            reasons.append("band_gap_le_0.5_ev")
        if locked_solver == "DIAGONALIZATION":
            reasons.append("locked_group_solver")
        if system_class in _METAL_CLASSES:
            reasons.append("metallic_system_class")
        return {
            "status": "RESOLVED", "system_class": system_class,
            "solver": "DIAGONALIZATION", "smearing": True,
            "smearing_method": str((smearing or {}).get("method") or "FERMI_DIRAC").upper()
            if isinstance(smearing, Mapping) else "FERMI_DIRAC",
            "minimizer": None, "preconditioner": None, "outer_scf": False,
            "basis": "METALLIC_OR_EXPLICIT_DIAGONALIZATION",
            "rationale": "Metallic, narrow-gap or explicitly diagonalization-locked systems keep fractional occupations.",
            "reason_codes": reasons or ["metallic_system_class"],
        }
    if molecular_like:
        scf_config = met_map.get("scf") if isinstance(met_map.get("scf"), Mapping) else {}
        ot_config = met_map.get("ot") if isinstance(met_map.get("ot"), Mapping) else {}
        outer_config = ot_config.get("outer_scf")
        outer_config = outer_config if isinstance(outer_config, Mapping) else {}
        minimizer = str(
            ot_config.get("minimizer")
            or scf_config.get("minimizer")
            or met_map.get("minimizer")
            or "DIIS"
        ).upper()
        allowed = set(_section_policy("molecular_solver_policy").get("minimizers") or ["CG", "DIIS"])
        if minimizer not in allowed:
            raise CP2KInputPolicyError(f"unsupported OT minimizer {minimizer!r}; expected one of {sorted(allowed)}")
        preconditioner = str(
            ot_config.get("preconditioner")
            or _section_policy("molecular_solver_policy").get("preconditioner")
            or "FULL_ALL"
        ).upper()
        if not re.fullmatch(r"[A-Z0-9_]+", preconditioner):
            raise CP2KInputPolicyError("method.ot.preconditioner must be a CP2K keyword token")
        energy_gap = ot_config.get("energy_gap")
        if energy_gap is not None:
            energy_gap = _number(energy_gap)
            if energy_gap is None or energy_gap <= 0:
                raise CP2KInputPolicyError("method.ot.energy_gap must be a positive finite number")
        line_search = ot_config.get("linesearch", ot_config.get("line_search"))
        if line_search is not None:
            line_search = str(line_search).strip().upper()
            if line_search not in {"2PNT", "3PNT", "GOLD"}:
                raise CP2KInputPolicyError("method.ot.linesearch must be 2PNT, 3PNT or GOLD")
        outer_declared = ot_config.get("outer_scf", True)
        outer_enabled = bool(outer_declared)
        outer_max_scf = (
            ot_config.get("outer_scf_max_scf")
            or outer_config.get("max_scf")
            or (outer_declared if isinstance(outer_declared, (int, float)) and not isinstance(outer_declared, bool) else None)
            or _default_outer_scf_max_scf(sys_map, met_map)
        )
        outer_max_scf = _positive_int(outer_max_scf, 20) or 20
        return {
            "status": "RESOLVED", "system_class": system_class,
            "solver": "OT", "smearing": False, "smearing_method": "NONE",
            "minimizer": minimizer, "preconditioner": preconditioner,
            "energy_gap": energy_gap, "linesearch": line_search,
            "outer_scf": outer_enabled,
            "outer_scf_max_scf": outer_max_scf,
            "basis": "MOLECULAR_OR_COMPLEX_OT",
            "rationale": (
                "Non-periodic molecules and coordination complexes use variational-equivalent "
                "OT with integer occupations so open-shell/broken-symmetry spin states are not "
                "collapsed by fractional-occupation smearing. Explicit method.ot values are preserved."
            ),
            "reason_codes": ["molecular_or_complex_system_class"],
        }
    return {
        "status": "UNRESOLVED", "system_class": system_class,
        "solver": requested or None, "smearing": owner_smearing,
        "smearing_method": "FERMI_DIRAC" if owner_smearing else "NONE",
        "minimizer": None, "preconditioner": None, "outer_scf": False,
        "basis": "INSUFFICIENT_ELECTRONIC_CHARACTER",
        "rationale": "No explicit electronic character was supplied; no solver default is invented.",
        "reason_codes": ["unresolved_system_class"],
    }


def ensure_ot_solver(deck: str, strategy: Mapping[str, Any]) -> tuple[str, bool]:
    """Apply the resolved OT strategy with typed CP2K AST nodes."""
    if not isinstance(deck, str) or not isinstance(strategy, Mapping):
        raise CP2KInputPolicyError("deck and strategy are required")
    if str(strategy.get("solver") or "").upper() != "OT":
        return deck, False
    if _block(deck, "SCF") is None:
        raise CP2KInputPolicyError("OT strategy requires an existing &SCF section")
    values: dict[str, Any] = {
        "minimizer": str(strategy.get("minimizer") or "DIIS").strip().upper(),
        "preconditioner": str(strategy.get("preconditioner") or "FULL_ALL").strip().upper(),
    }
    if values["minimizer"] not in set(_section_policy("molecular_solver_policy").get("minimizers") or ["CG", "DIIS"]):
        raise CP2KInputPolicyError("unsupported OT MINIMIZER")
    if not re.fullmatch(r"[A-Z0-9_]+", values["preconditioner"]):
        raise CP2KInputPolicyError("unsupported OT PRECONDITIONER")
    if strategy.get("energy_gap") is not None:
        parsed_gap = _number(strategy["energy_gap"])
        if parsed_gap is None or parsed_gap <= 0:
            raise CP2KInputPolicyError("OT ENERGY_GAP must be a positive finite number")
        values["energy_gap"] = parsed_gap
    if strategy.get("linesearch") is not None:
        token = str(strategy["linesearch"]).strip().upper()
        if token not in {"2PNT", "3PNT", "GOLD"}:
            raise CP2KInputPolicyError("unsupported OT LINESEARCH")
        values["linesearch"] = token
    tree = parse_to_ast(deck)
    remove_section(tree, "force_eval.dft.scf.diagonalization")
    upsert_section(tree, "force_eval.dft.scf.ot", values, replace=True)
    remove_section(tree, "force_eval.dft.scf.smear")
    remove_section(tree, "force_eval.dft.scf.mixing")
    scf = _ast_section_at(tree, "force_eval.dft.scf")
    for name in ("smear", "added_mos"):
        key = _ast_direct_key(scf, name)
        if key is not None:
            del scf[key]
    if strategy.get("outer_scf", True):
        upsert_section(tree, "force_eval.dft.scf.outer_scf", {
            "eps_scf": 1.0e-6,
            "max_scf": _positive_int(strategy.get("outer_scf_max_scf"), 20) or 20,
        }, replace=True)
    else:
        remove_section(tree, "force_eval.dft.scf.outer_scf")
    revised = _ast_serialize(tree, "OT solver update")
    return revised, revised != deck


def ensure_spin_population_print(deck: str, *, uks: bool, sections: list[str] | None = None) -> tuple[str, list[str]]:
    """Enable spin-population sections under FORCE_EVAL/DFT/PRINT using AST."""
    if not isinstance(deck, str):
        raise CP2KInputPolicyError("deck must be a string")
    if not uks:
        return deck, []
    if sections is None:
        sections = list(_section_policy("spin_population_policy").get("print_sections") or ["MULLIKEN", "HIRSHFELD"])
    tree = parse_to_ast(deck)
    if not isinstance(tree.get("force_eval"), Mapping):
        raise CP2KInputPolicyError("cannot enable spin population prints: &FORCE_EVAL is missing")
    dft = _ast_section_at(tree, "force_eval.dft")
    current_print = _ast_direct_key(dft, "print")
    existing = dft[current_print] if current_print is not None else {}
    if not isinstance(existing, dict):
        raise CP2KInputPolicyError("FORCE_EVAL/DFT/PRINT is not a unique section")
    added: list[str] = []
    for name in sections:
        token = str(name).strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", token):
            raise CP2KInputPolicyError(f"invalid CP2K population section {name!r}")
        if _ast_direct_key(existing, token) is None:
            added.append(token)
            upsert_section(tree, f"force_eval.dft.print.{token.casefold()}")
    if not added:
        return deck, []
    return _ast_serialize(tree, "spin population PRINT update"), added


def estimate_cp2k_walltime(
    atom_count: Any, task_type: Any, *, uks: bool = False,
    slurm_walltime_seconds: Any = None,
) -> dict[str, Any]:
    """Estimate a generous walltime from generic size/spin/task descriptors only.

    The result is a transparent, non-authoritative execution aid. It never grants
    an allocation and never replaces an owner-approved scheduler profile.
    """
    atoms = _positive_int(atom_count)
    if atoms is None:
        raise CP2KInputPolicyError("a positive integer atom_count is required for walltime estimation")
    key = re.sub(r"[^A-Z0-9]", "", str(task_type or "").strip().upper())
    token = _TASK_TOKENS.get(key)
    if token is None:
        raise CP2KInputPolicyError(f"unsupported task_type {task_type!r} for walltime estimation")
    policy = _section_policy("walltime_policy")
    multiplier = _number(policy.get("task_multipliers", {}).get(token))
    if multiplier is None:
        multiplier = {"SP": 1, "ENERGY": 1, "GEO_OPT": 3, "VIB": 4, "TS": 5}[token]
    spin_factor = _number(policy.get("uks_multiplier")) or 2 if uks else 1
    per_atom = _number(policy.get("per_atom_seconds")) or 60
    reference_atoms = _positive_int(policy.get("reference_atom_count"), 20) or 20
    minimum = _positive_int(policy.get("minimum_seconds"), 3600) or 3600
    step = _positive_int(policy.get("round_up_seconds"), 1800) or 1800
    maximum = _positive_int(policy.get("maximum_seconds"), 172800) or 172800
    raw = per_atom * atoms * float(multiplier) * float(spin_factor)
    slurm = int(math.ceil(max(minimum, raw) / step) * step)
    capped = slurm > maximum
    if capped:
        slurm = (maximum // step) * step
    buffer_seconds = _positive_int(policy.get("cp2k_safety_buffer_seconds"), 600) or 600
    floor = _positive_int(policy.get("cp2k_minimum_seconds"), 300) or 300
    authoritative = _positive_int(slurm_walltime_seconds)
    if authoritative is not None:
        slurm = authoritative
    return {
        "status": "OWNER_PROVIDED" if authoritative is not None else "ESTIMATED",
        "system_size_class": "LARGE" if atoms > 20 else "SMALL",
        "atom_count": atoms, "task_type": token, "uks": bool(uks),
        "slurm_walltime_seconds": slurm,
        "cp2k_walltime_seconds": max(floor, slurm - buffer_seconds),
        "safety_buffer_seconds": buffer_seconds,
        "minimum_seconds": floor, "capped_at_maximum": capped,
        "formula": (
            "round_up(max(minimum, per_atom_seconds * atom_count * task_multiplier "
            "* uks_multiplier), round_up_seconds)"
        ),
        "provenance": "deterministic_generic_heuristic",
        "scientific_approval": "NOT_CLAIMED",
        "execution_authorization": "NOT_GRANTED_BY_ESTIMATE",
    }


def ensure_global_walltime(deck: str, seconds: Any) -> tuple[str, bool]:
    """Insert or replace GLOBAL/WALLTIME as a typed AST keyword."""
    value = _positive_int(seconds)
    if value is None:
        raise CP2KInputPolicyError("WALLTIME requires a positive integer number of seconds")
    tree = parse_to_ast(deck)
    if _ast_direct_key(tree, "global") is None:
        raise CP2KInputPolicyError("cannot emit WALLTIME: &GLOBAL section is missing")
    upsert_keyword(tree, "global", "walltime", value)
    revised = _ast_serialize(tree, "GLOBAL/WALLTIME update")
    return revised, revised != deck


def prepare_restart_binding(
    binding: Mapping[str, Any], *, role: str,
    local_path: str | Path | None = None,
    expected_parent_run_id: str | None = None,
) -> dict[str, Any]:
    """Normalize and fail-closed verify one parent restart/wfn Artifact binding."""
    if not isinstance(binding, Mapping):
        raise RestartBindingError("restart binding must be a mapping")
    normalized_role = _token(role)
    if normalized_role not in _ROLE_TOKENS:
        raise RestartBindingError(f"unsupported restart binding role {role!r}")
    declared_role = _token(binding.get("role"))
    if declared_role and declared_role != normalized_role:
        raise RestartBindingError("restart binding role conflicts with the requested role")
    object_ref = binding.get("object_ref")
    artifact_id = str(
        binding.get("artifact_id") or binding.get("object_id")
        or ((object_ref or {}).get("object_id") if isinstance(object_ref, Mapping) else "")
        or ""
    ).strip()
    if not artifact_id:
        raise RestartBindingError("restart binding requires a non-empty artifact_id")
    sha = str(binding.get("sha256") or "").strip().lower()
    if not _SHA256_RE.match(sha):
        raise RestartBindingError("restart binding requires a 64-hex SHA-256 digest")
    parent_run_id = str(binding.get("parent_run_id") or "").strip()
    if not parent_run_id:
        raise RestartBindingError("restart binding requires a non-empty parent_run_id")
    if expected_parent_run_id is not None and parent_run_id != str(expected_parent_run_id).strip():
        raise RestartBindingError("restart binding parent_run_id differs from the expected parent run")
    object_ref = binding.get("object_ref")
    if object_ref is not None:
        if not isinstance(object_ref, Mapping):
            raise RestartBindingError("restart binding object_ref must be a mapping")
        expected_fields = {"object_type", "object_id", "schema_version", "sha256"}
        if set(object_ref) != expected_fields:
            raise RestartBindingError("restart binding object_ref must carry exactly the canonical four fields")
        if str(object_ref.get("object_id") or "").strip() != artifact_id:
            raise RestartBindingError("restart binding object_ref.object_id differs from artifact_id")
        if str(object_ref.get("sha256") or "").strip().lower() != sha:
            raise RestartBindingError("restart binding object_ref SHA-256 differs from binding SHA-256")
        canonical_ref = {key: object_ref[key] for key in expected_fields}
    else:
        canonical_ref = {
            "object_type": "DataAnalysisArtifact", "object_id": artifact_id,
            "schema_version": "1.0.0", "sha256": sha,
        }
    shared_path_value = binding.get("shared_filesystem_path")
    cp2k_path_value = binding.get("cp2k_path")
    if shared_path_value is not None and cp2k_path_value is not None:
        if str(shared_path_value).strip() != str(cp2k_path_value).strip():
            raise RestartBindingError("shared_filesystem_path and cp2k_path conflict")
    shared_path = _safe_shared_cp2k_path(
        shared_path_value if shared_path_value is not None else cp2k_path_value,
        role=normalized_role,
    ) if shared_path_value is not None or cp2k_path_value is not None else None

    file_name = str(binding.get("file_name") or "").strip()
    if not file_name and shared_path:
        file_name = PurePosixPath(shared_path).name
    verification_path = Path(local_path) if local_path is not None else None
    if verification_path is None and shared_path:
        candidate = Path(shared_path)
        if candidate.is_file():
            verification_path = candidate
    if verification_path is not None:
        if not verification_path.is_file():
            raise RestartBindingError("restart binding local file does not exist")
        if not file_name:
            file_name = verification_path.name
        actual = _sha256_file(verification_path)
        if actual != sha:
            raise RestartBindingError(
                f"restart binding SHA-256 mismatch for {normalized_role}: declared {sha}, actual {actual}"
            )
    elif shared_path is not None:
        raise RestartBindingError(
            "shared filesystem restart path must be mounted or accompanied by a locally SHA-verified artifact"
        )

    file_name = _safe_file_name(file_name, role=normalized_role)
    if shared_path and PurePosixPath(shared_path).name != file_name:
        raise RestartBindingError(
            "shared_filesystem_path basename must match the verified binding file_name"
        )
    if shared_path:
        shared_file = Path(shared_path)
        if shared_file.is_file() and _sha256_file(shared_file) != sha:
            raise RestartBindingError(
                f"shared filesystem path SHA-256 mismatch for {normalized_role}"
            )
    normalized: dict[str, Any] = {
        "role": normalized_role, "artifact_id": artifact_id, "sha256": sha,
        "parent_run_id": parent_run_id, "file_name": file_name,
        "object_ref": canonical_ref,
    }
    if shared_path:
        normalized["shared_filesystem_path"] = shared_path
    for key in ("parent_job_id", "format_id", "size_bytes", "parent_artifact_ids"):
        if key in binding:
            normalized[key] = binding[key]
    normalized["binding_sha256"] = _canonical_sha256(normalized)
    return normalized


def bind_restart_artifacts(
    deck: str, *, restart_binding: Mapping[str, Any] | None = None,
    wfn_binding: Mapping[str, Any] | None = None,
    local_paths: Mapping[str, str | Path] | None = None,
    expected_parent_run_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Bind immutable parent artifacts into a new deck via EXT_RESTART / SCF RESTART."""
    if not isinstance(deck, str):
        raise CP2KInputPolicyError("deck must be a string")
    paths = dict(local_paths) if isinstance(local_paths, Mapping) else {}
    receipt: dict[str, Any] = {
        "contract": "EXPLICIT_PARENT_ARTIFACT_BINDING",
        "new_run_identity": "INDEPENDENT_DIGEST",
        "scientific_approval": "NOT_CLAIMED",
        "bindings": [],
    }
    revised = deck
    if restart_binding is not None:
        bound = prepare_restart_binding(
            restart_binding, role="restart", local_path=paths.get("restart"),
            expected_parent_run_id=expected_parent_run_id,
        )
        global_block = _block(revised, "GLOBAL")
        if global_block is None:
            raise RestartBindingError("cannot bind restart artifact: &GLOBAL section is missing")
        ext_matches = list(re.finditer(
            r"(?ims)^(?P<indent>[ \t]*)&EXT_RESTART\b[^\n]*\n"
            r"(?P<body>.*?)^[ \t]*&END\s+EXT_RESTART\b[^\n]*(?:\n|$)",
            revised,
        ))
        if len(ext_matches) > 1:
            raise RestartBindingError("ambiguous duplicate &EXT_RESTART sections")
        ext = ext_matches[0] if ext_matches else None
        restart_reference = bound.get("shared_filesystem_path", bound["file_name"])
        line = f"{global_block.group('indent')}  RESTART_FILE_NAME {restart_reference}"
        if ext is not None:
            existing_names = re.findall(
                r"(?im)^[ \t]*RESTART_FILE_NAME[ \t]+(\S+)", ext.group("body"),
            )
            if any(name != restart_reference for name in existing_names):
                raise RestartBindingError("existing EXT_RESTART RESTART_FILE_NAME conflicts with binding")
            if ext.group("indent") != global_block.group("indent"):
                # Move a legacy nested section to the top level.
                revised = revised[:ext.start()] + revised[ext.end():]
                ext = None
        if ext is None:
            global_block = _block(revised, "GLOBAL")
            assert global_block is not None
            insert_at = global_block.end(0) + 1
            block = (
                f"{global_block.group('indent')}&EXT_RESTART\n{line}\n"
                f"{global_block.group('indent')}&END EXT_RESTART\n"
            )
            revised = revised[:insert_at] + block + revised[insert_at:]
        else:
            ext_body = re.sub(
                r"(?im)^[ \t]*RESTART_FILE_NAME\b[^\r\n]*(?:\r?\n|$)", "",
                ext.group("body"),
            )
            ext_body = _set_scf_keywords(
                ext_body, ext.group("indent"),
                {"RESTART_FILE_NAME": restart_reference},
            )
            revised = revised[:ext.start("body")] + ext_body + revised[ext.end("body"):]
        receipt["bindings"].append(bound)
    if wfn_binding is not None:
        bound = prepare_restart_binding(
            wfn_binding, role="wfn", local_path=paths.get("wfn"),
            expected_parent_run_id=expected_parent_run_id,
        )
        scf = _block(revised, "SCF")
        if scf is None:
            raise RestartBindingError("cannot bind wfn artifact: &SCF section is missing")
        dft = _block(revised, "DFT")
        if dft is None:
            raise RestartBindingError("cannot bind wfn artifact: &DFT section is missing")

        # WFN_RESTART_FILE_NAME is a direct &DFT keyword, never an &SCF keyword.
        # Remove legacy misplaced copies before rebuilding the DFT-level binding.
        scf_body = re.sub(
            r"(?im)^[ \t]*WFN_RESTART_FILE_NAME\b[^\r\n]*(?:\r?\n|$)", "",
            scf.group("body"),
        )
        scf_body = _set_scf_keywords(
            scf_body, scf.group("indent"), {"SCF_GUESS": "RESTART"},
        )
        revised = revised[:scf.start("body")] + scf_body + revised[scf.end("body"):]

        dft = _block(revised, "DFT")
        assert dft is not None
        dft_body = dft.group("body")
        existing = list(re.finditer(
            r"(?im)^[ \t]*WFN_RESTART_FILE_NAME[ \t]+(\S+)", dft_body,
        ))
        wfn_reference = bound.get("shared_filesystem_path", bound["file_name"])
        if any(match.group(1) != wfn_reference for match in existing):
            raise RestartBindingError("existing WFN_RESTART_FILE_NAME conflicts with binding")
        dft_body = re.sub(
            r"(?im)^[ \t]*WFN_RESTART_FILE_NAME\b[^\r\n]*(?:\r?\n|$)", "",
            dft_body,
        )
        dft_body = _set_scf_keywords(
            dft_body, dft.group("indent"),
            {"WFN_RESTART_FILE_NAME": wfn_reference},
        )
        revised = revised[:dft.start("body")] + dft_body + revised[dft.end("body"):]
        receipt["bindings"].append(bound)
    receipt["parent_binding_sha256"] = [
        item["binding_sha256"] for item in receipt["bindings"]
    ]
    receipt["bound_sections"] = sorted({item["role"] for item in receipt["bindings"]})
    return revised, receipt


_RUNTIME_OVERRIDE_KEYS = frozenset({
    "solver", "preconditioner", "energy_gap", "linesearch", "ot_linesearch",
    "eps_scf", "outer_scf_eps_scf",
    "outer_scf_max_scf", "broyden_alpha", "broyden_beta", "nbroyden",
    "smear_temperature_k", "added_mos", "max_scf",
})


def _runtime_number(value: Any, name: str) -> float:
    number = _number(value)
    if number is None or number <= 0:
        raise CP2KInputPolicyError(f"{name} must be a finite positive number")
    return number


def _runtime_integer(value: Any, name: str) -> int:
    number = _runtime_number(value, name)
    if not number.is_integer():
        raise CP2KInputPolicyError(f"{name} must be a positive integer")
    return int(number)


def _is_geo_opt_deck(deck: str) -> bool:
    """Return whether the deck explicitly declares a geometry optimization."""
    global_block = _block(deck, "GLOBAL")
    if global_block is None:
        return False
    run_type = re.search(r"(?im)^[ \t]*RUN_TYPE[ \t]+(\S+)", global_block.group("body"))
    return bool(run_type and _TASK_TOKENS.get(_token(run_type.group(1)).upper()) == "GEO_OPT")


def _set_scf_keywords(body: str, section_indent: str, values: Mapping[str, str],
                      *, minimum_keys: frozenset[str] = frozenset()) -> str:
    """Replace direct SCF keywords, de-duplicate them and append missing keys."""
    if not values:
        return body
    indent = section_indent + "  "
    output: list[str] = []
    seen: set[str] = set()
    for line in body.splitlines(keepends=True):
        match = re.match(r"^([ \t]*)([A-Za-z_][A-Za-z0-9_]*)\b(.*?)(\r?\n)?$", line)
        if match and match.group(1) == indent and match.group(2).upper() in values:
            key = match.group(2).upper()
            if key in seen:
                continue
            value = values[key]
            if key in minimum_keys:
                existing = re.search(r"[-+]?\d+", match.group(3))
                if existing:
                    try:
                        value = str(max(int(existing.group(0)), int(value)))
                    except ValueError:
                        raise CP2KInputPolicyError(f"cannot safely compare existing {key}")
            output.append(f"{indent}{key} {value}{match.group(4) or chr(10)}")
            seen.add(key)
        else:
            output.append(line)
    for key, value in values.items():
        if key not in seen:
            if output and not output[-1].endswith(("\n", "\r")):
                output[-1] += "\n"
            output.append(f"{indent}{key} {value}\n")
    return "".join(output)


def _scf_child_matches(body: str, name: str) -> list[re.Match[str]]:
    return list(re.finditer(
        rf"(?ims)^(?P<indent>[ \t]*)&{re.escape(name)}\b[^\n]*\n"
        rf"(?P<body>.*?)^[ \t]*&END\s+{re.escape(name)}\b[^\n]*(?:\n|$)",
        body,
    ))


def _upsert_scf_child(body: str, parent_indent: str, name: str,
                      values: Mapping[str, str], *, open_suffix: str = "") -> str:
    matches = _scf_child_matches(body, name)
    if len(matches) > 1:
        raise CP2KInputPolicyError(f"ambiguous duplicate &{name} sections in &SCF")
    if matches:
        match = matches[0]
        section_indent = match.group("indent")
        header = body[match.start():match.start("body")]
        if open_suffix and not re.search(rf"\b{re.escape(open_suffix)}\b", header, re.I):
            header = re.sub(rf"(&{re.escape(name)}\b)", rf"\1 {open_suffix}", header, count=1, flags=re.I)
        section_body = _set_scf_keywords(match.group("body"), section_indent, values)
        return body[:match.start()] + header + section_body + body[match.end("body"):]
    section_indent = parent_indent + "  "
    keyword_indent = section_indent + "  "
    header = f"{section_indent}&{name}{(' ' + open_suffix) if open_suffix else ''}\n"
    entries = "".join(f"{keyword_indent}{key} {value}\n" for key, value in values.items())
    return body + ("" if not body or body.endswith(("\n", "\r")) else "\n") + (
        header + entries + f"{section_indent}&END {name}\n"
    )


def _remove_scf_child(body: str, name: str) -> str:
    matches = _scf_child_matches(body, name)
    if len(matches) > 1:
        raise CP2KInputPolicyError(f"ambiguous duplicate &{name} sections in &SCF")
    if not matches:
        return body
    match = matches[0]
    return body[:match.start()] + body[match.end():]


def _runtime_solver(body: str, indent: str, solver: str) -> str:
    if solver == "OT":
        body = _remove_scf_child(body, "DIAGONALIZATION")
        return _upsert_scf_child(body, indent, "OT", {
            "PRECONDITIONER": "FULL_ALL",
        })
    body = _remove_scf_child(body, "OT")
    return _upsert_scf_child(body, indent, "DIAGONALIZATION", {
        "ALGORITHM": "STANDARD",
    })


def apply_cp2k_runtime_overrides(deck: str, overrides: Mapping[str, Any]) -> str:
    """Apply allow-listed SCF recovery overrides idempotently; never authorizes execution."""
    if not isinstance(deck, str):
        raise CP2KInputPolicyError("deck must be a string")
    if not isinstance(overrides, Mapping):
        raise CP2KInputPolicyError("runtime overrides must be a mapping")
    supplied = dict(overrides)
    unknown = set(supplied) - _RUNTIME_OVERRIDE_KEYS
    if unknown:
        raise CP2KInputPolicyError(f"unsupported runtime override fields: {sorted(unknown)}")
    if not supplied:
        return deck

    solver_value = supplied.get("solver")
    solver = str(solver_value).strip().upper() if solver_value is not None else None
    if solver not in {None, "OT", "DIAGONALIZATION"}:
        raise CP2KInputPolicyError("solver must be OT or DIAGONALIZATION")
    if "linesearch" in supplied and "ot_linesearch" in supplied:
        legacy_line = str(supplied["linesearch"]).strip().upper()
        explicit_line = str(supplied["ot_linesearch"]).strip().upper()
        if legacy_line != explicit_line:
            raise CP2KInputPolicyError("linesearch and ot_linesearch overrides conflict")
    ot_keys = {"preconditioner", "energy_gap", "linesearch", "ot_linesearch"} & set(supplied)
    diag_keys = {"smear_temperature_k", "added_mos"} & set(supplied)
    if ot_keys and diag_keys:
        raise CP2KInputPolicyError("OT and DIAGONALIZATION parameters cannot be combined")
    if ot_keys and solver == "DIAGONALIZATION":
        raise CP2KInputPolicyError("OT parameters conflict with DIAGONALIZATION")
    if diag_keys and solver == "OT":
        raise CP2KInputPolicyError("smearing/ADDED_MOS conflict with OT")

    values: dict[str, str] = {}
    if "preconditioner" in supplied:
        token = str(supplied["preconditioner"]).strip().upper()
        if not re.fullmatch(r"[A-Z0-9_]+", token):
            raise CP2KInputPolicyError("preconditioner must be a CP2K keyword token")
        values["preconditioner"] = token
    if "energy_gap" in supplied:
        values["energy_gap"] = format(_runtime_number(supplied["energy_gap"], "energy_gap"), ".12g")
    line_search_value = supplied.get("ot_linesearch", supplied.get("linesearch"))
    if line_search_value is not None:
        token = str(line_search_value).strip().upper()
        if token not in {"2PNT", "3PNT", "GOLD"}:
            raise CP2KInputPolicyError("unsupported OT LINESEARCH token")
        values["linesearch"] = token
    if "eps_scf" in supplied:
        epsilon = _runtime_number(supplied["eps_scf"], "eps_scf")
        if _is_geo_opt_deck(deck) and epsilon > 5.0e-5:
            raise CP2KInputPolicyError(
                "GEO_OPT eps_scf must be <= 5.0e-5 to protect geometry-optimization force convergence"
            )
        values["eps_scf"] = format(epsilon, ".12g")
    if "outer_scf_eps_scf" in supplied:
        values["outer_scf_eps_scf"] = format(
            _runtime_number(supplied["outer_scf_eps_scf"], "outer_scf_eps_scf"), ".12g"
        )
    if "outer_scf_max_scf" in supplied:
        values["outer_scf_max_scf"] = str(_runtime_integer(supplied["outer_scf_max_scf"], "outer_scf_max_scf"))
    if any(key in supplied for key in ("broyden_alpha", "broyden_beta", "nbroyden")):
        if not {"broyden_alpha", "broyden_beta", "nbroyden"}.issubset(supplied):
            raise CP2KInputPolicyError("BROYDEN_MIXING requires alpha, beta and nbroyden together")
        alpha = _runtime_number(supplied["broyden_alpha"], "broyden_alpha")
        beta = _runtime_number(supplied["broyden_beta"], "broyden_beta")
        if alpha > 1:
            raise CP2KInputPolicyError("broyden_alpha must be <= 1")
        values.update({
            "broyden_alpha": format(alpha, ".12g"),
            "broyden_beta": format(beta, ".12g"),
            "nbroyden": str(_runtime_integer(supplied["nbroyden"], "nbroyden")),
        })
    if "smear_temperature_k" in supplied:
        values["smear_temperature_k"] = format(
            _runtime_number(supplied["smear_temperature_k"], "smear_temperature_k"), ".12g"
        )
    if "added_mos" in supplied:
        values["added_mos"] = str(_runtime_integer(supplied["added_mos"], "added_mos"))
    if "max_scf" in supplied:
        values["max_scf"] = str(_runtime_integer(supplied["max_scf"], "max_scf"))

    if solver is None:
        solver = "OT" if ot_keys else "DIAGONALIZATION" if diag_keys else None

    def edit(body: str, indent: str) -> str:
        revised = body
        if solver:
            revised = _runtime_solver(revised, indent, solver)
        if solver == "OT" or ot_keys:
            ot_values = {
                key.upper(): values[key]
                for key in ("preconditioner", "energy_gap", "linesearch")
                if key in values
            }
            if ot_values:
                revised = _upsert_scf_child(revised, indent, "OT", ot_values)
        if solver == "OT":
            revised = _remove_scf_child(revised, "SMEAR")
            revised = _remove_scf_child(revised, "MIXING")
            revised = re.sub(r"(?im)^([ \t]*)(?:SMEAR\s+ON|ADDED_MOS\s+\d+)\s*(?:\n|$)", "", revised)
        if solver == "DIAGONALIZATION" or diag_keys:
            if "smear_temperature_k" in values:
                revised = _upsert_scf_child(revised, indent, "SMEAR", {
                    "METHOD": "FERMI_DIRAC",
                    "ELECTRONIC_TEMPERATURE": f"[K] {values['smear_temperature_k']}",
                }, open_suffix="ON")
            if "added_mos" in values:
                revised = _set_scf_keywords(
                    revised, indent, {"ADDED_MOS": values["added_mos"]},
                    minimum_keys=frozenset({"ADDED_MOS"}),
                )
        if "broyden_alpha" in values:
            revised = _upsert_scf_child(revised, indent, "MIXING", {
                "METHOD": "BROYDEN_MIXING",
                "ALPHA": values["broyden_alpha"],
                "BETA": values["broyden_beta"],
                "NBROYDEN": values["nbroyden"],
            })
        if "max_scf" in values:
            revised = _set_scf_keywords(revised, indent, {"MAX_SCF": values["max_scf"]})
        if "eps_scf" in values:
            revised = _set_scf_keywords(revised, indent, {"EPS_SCF": values["eps_scf"]})
        if "outer_scf_eps_scf" in values:
            revised = _upsert_scf_child(revised, indent, "OUTER_SCF", {
                "EPS_SCF": values["outer_scf_eps_scf"],
            })
        if "outer_scf_max_scf" in values:
            revised = _upsert_scf_child(revised, indent, "OUTER_SCF", {
                "MAX_SCF": values["outer_scf_max_scf"],
            })
        return revised

    scf = _block(deck, "SCF")
    if scf is None:
        raise CP2KInputPolicyError("runtime overrides require an existing &SCF section")
    revised_body = edit(scf.group("body"), scf.group("indent"))
    return deck[:scf.start("body")] + revised_body + deck[scf.end("body"):]


def molecular_envelope(coords: Any) -> dict[str, Any]:
    """Return the generic three-dimensional envelope of a coordinate cloud."""
    points: list[tuple[float, float, float]] = []
    for raw in coords or ():
        if isinstance(raw, Mapping):
            values = (raw.get("x"), raw.get("y"), raw.get("z"))
        else:
            values = tuple(raw)  # type: ignore[arg-type]
        if len(values) != 3:
            raise CP2KInputPolicyError("each coordinate must have x/y/z components")
        parsed: list[float] = []
        for value in values:
            number = _number(value)
            if number is None:
                raise CP2KInputPolicyError("coordinates must be finite numbers")
            parsed.append(number)
        points.append((parsed[0], parsed[1], parsed[2]))
    if not points:
        raise CP2KInputPolicyError("at least one coordinate is required for an adaptive box")
    minima = [min(point[axis] for point in points) for axis in range(3)]
    maxima = [max(point[axis] for point in points) for axis in range(3)]
    spans = [maxima[axis] - minima[axis] for axis in range(3)]
    return {
        "x_min": minima[0], "x_max": maxima[0], "x_span": spans[0],
        "y_min": minima[1], "y_max": maxima[1], "y_span": spans[1],
        "z_min": minima[2], "z_max": maxima[2], "z_span": spans[2],
        "d_max": max(spans), "atom_count": len(points),
    }


def harmonize_series_box(
    structures: Any, poisson_solver: str = "WAVELET", padding_angstrom: float = 16.0
) -> int:
    """Return one even-integer cubic box length covering every structure in a series.

    Each item may be a coordinate collection or a mapping/object exposing coords
    or coordinates. WAVELET follows the total-padding rule; MT follows the
    doubled-span rule used by the non-periodic single-structure policy.
    """
    solver = str(poisson_solver or "WAVELET").strip().upper()
    if solver not in {"WAVELET", "MT"}:
        raise CP2KInputPolicyError("poisson_solver must be WAVELET or MT")
    padding = _number(padding_angstrom)
    if padding is None or padding < 0:
        raise CP2KInputPolicyError("padding_angstrom must be finite and non-negative")

    if isinstance(structures, Mapping) and (
        "coords" in structures or "coordinates" in structures
    ):
        series = [structures]
    else:
        try:
            supplied = list(structures)
        except TypeError as exc:
            raise CP2KInputPolicyError("structures must be a non-empty iterable") from exc

        def is_coordinate(item: Any) -> bool:
            if isinstance(item, Mapping):
                values = (item.get("x"), item.get("y"), item.get("z"))
            elif isinstance(item, (list, tuple)) and len(item) == 3:
                values = item
            else:
                return False
            return all(_number(value) is not None for value in values)

        series = [supplied] if supplied and is_coordinate(supplied[0]) else supplied

    if not series:
        raise CP2KInputPolicyError("at least one structure is required")
    maximum_span = 0.0
    for structure in series:
        if isinstance(structure, Mapping):
            coords = structure.get("coords", structure.get("coordinates"))
        else:
            coords = getattr(structure, "coords", getattr(structure, "coordinates", structure))
        if coords is None:
            raise CP2KInputPolicyError("each structure must expose coordinates")
        maximum_span = max(maximum_span, float(molecular_envelope(coords)["d_max"]))

    required = maximum_span + padding if solver == "WAVELET" else 2.0 * (maximum_span + padding)
    length = int(math.ceil(required))
    if length % 2:
        length += 1
    return length


# These are generic physical margins, not molecule/system identifiers.
_WAVELET_VACUUM_PADDING = 16.0
_MT_HALF_SPAN_PADDING = 4.0


def resolve_nonperiodic_box(coords: Any, *, poisson_solver: Any = None,
                            current_length: Any = None,
                            wavelet_padding: float = _WAVELET_VACUUM_PADDING,
                            mt_padding: float = _MT_HALF_SPAN_PADDING) -> dict[str, Any]:
    """Resolve a cubic, non-periodic CP2K box and Poisson solver physically.

    ``WAVELET`` is the default for ``PERIODIC NONE`` and uses
    ``L = ceil(D_max + 16 A)`` with centred coordinates. An explicit ``MT``
    request is honoured but enlarged to ``L >= 2 * (D_max + 4 A)``. Both rules
    are idempotent: an already-sufficient caller box is never shrunk.
    """
    envelope = molecular_envelope(coords)
    solver = str(poisson_solver or "WAVELET").strip().upper()
    if solver not in {"WAVELET", "MT"}:
        raise CP2KInputPolicyError(
            f"unsupported poisson_solver {poisson_solver!r}; expected WAVELET or MT"
        )
    span = float(envelope["d_max"])
    wavelet_margin = _number(wavelet_padding)
    if wavelet_margin is None or wavelet_margin < 0:
        raise CP2KInputPolicyError("wavelet_padding must be non-negative and finite")
    mt_margin = _number(mt_padding)
    if mt_margin is None or mt_margin < 0:
        raise CP2KInputPolicyError("mt_padding must be non-negative and finite")
    wavelet_minimum = math.ceil(span + wavelet_margin)
    mt_minimum = math.ceil(2.0 * (span + mt_margin))
    required = mt_minimum if solver == "MT" else wavelet_minimum
    existing = _positive_int(current_length)
    length = max(required, existing or 0)
    return {
        "schema_version": "1.0.0", "periodic": "NONE",
        "poisson_solver": solver, "molecular_envelope": envelope,
        "d_max": span, "cell_length_angstrom": length,
        "cell_lengths": [float(length), float(length), float(length)],
        "wavelet_minimum_length": wavelet_minimum,
        "mt_minimum_length": mt_minimum,
        "expanded_from_caller": bool(existing is not None and existing < required),
        "preserved_larger_caller_box": bool(existing is not None and existing > required),
        "center_coordinates": True,
        "basis": "NONPERIODIC_ADAPTIVE_CUBIC_BOX",
        "rationale": (
            "Non-periodic cubes are centred and sized from the true molecular "
            "envelope; MT needs at least twice the molecular span plus padding."
        ),
        "scientific_approval": "NOT_CLAIMED",
    }


def ensure_nonperiodic_box(deck: str, coords: Any, *,
                           poisson_solver: Any = None,
                           current_length: Any = None,
                           wavelet_padding: float = _WAVELET_VACUUM_PADDING,
                           mt_padding: float = _MT_HALF_SPAN_PADDING) -> tuple[str, dict[str, Any]]:
    """Apply the resolved adaptive box to a CP2K deck (idempotent)."""
    if not isinstance(deck, str):
        raise CP2KInputPolicyError("deck must be a string")
    if current_length is None:
        # Never shrink an already-sufficient caller box, even when the solver
        # changes between repeated (idempotent) applications.
        cell = _block(deck, "CELL")
        if cell is not None:
            existing = re.search(r"(?im)^[ \t]*ABC\s+(\S+)\s+(\S+)\s+(\S+)", cell.group("body"))
            if existing:
                lengths = [_number(item) for item in existing.groups()]
                if all(item is not None and item > 0 for item in lengths):
                    current_length = max(lengths)  # type: ignore[arg-type]
    resolved = resolve_nonperiodic_box(
        coords, poisson_solver=poisson_solver, current_length=current_length,
        wavelet_padding=wavelet_padding, mt_padding=mt_padding,
    )
    length = float(resolved["cell_length_angstrom"])
    revised = deck
    abc_line = f"ABC {length:g} {length:g} {length:g}"
    cell = _block(revised, "CELL")
    if cell is None:
        subsys = _block(revised, "SUBSYS")
        if subsys is None:
            force_eval = _block(revised, "FORCE_EVAL")
            if force_eval is None:
                raise CP2KInputPolicyError("cannot insert adaptive box: no FORCE_EVAL section")
            insert_at = force_eval.start("body")
            revised = revised[:insert_at] + "  &SUBSYS\n  &END SUBSYS\n" + revised[insert_at:]
            subsys = _block(revised, "SUBSYS")
            assert subsys is not None
        indent = subsys.group("indent") + "  "
        block = (
            f"{indent}&CELL\n{indent}  {abc_line}\n{indent}  PERIODIC NONE\n"
            f"{indent}  &CENTER_COORDINATES\n{indent}  &END CENTER_COORDINATES\n"
            f"{indent}&END CELL\n"
        )
        revised = revised[:subsys.start("body")] + block + revised[subsys.start("body"):]
        cell = _block(revised, "CELL")
        assert cell is not None
    cell_body = cell.group("body")
    cell_indent = cell.group("indent")
    if re.search(r"(?im)^[ \t]*ABC\b", cell_body):
        cell_body = re.sub(r"(?im)^([ \t]*)ABC[^\n]*", rf"\1{abc_line}", cell_body, count=1)
    else:
        cell_body = f"{cell_indent}  {abc_line}\n" + cell_body
    if re.search(r"(?im)^[ \t]*PERIODIC\b", cell_body):
        cell_body = re.sub(r"(?im)^([ \t]*)PERIODIC\s+\S+", r"\1PERIODIC NONE", cell_body, count=1)
    else:
        cell_body = f"{cell_indent}  PERIODIC NONE\n" + cell_body
    if not re.search(r"(?im)^[ \t]*&CENTER_COORDINATES\b", cell_body):
        cell_body = (
            f"{cell_indent}  &CENTER_COORDINATES\n"
            f"{cell_indent}  &END CENTER_COORDINATES\n" + cell_body
        )
    revised = revised[:cell.start("body")] + cell_body + revised[cell.end("body"):]

    poisson = _block(revised, "POISSON")
    solver_line = f"POISSON_SOLVER {resolved['poisson_solver']}"
    if poisson is None:
        dft = _block(revised, "DFT")
        if dft is None:
            raise CP2KInputPolicyError("cannot insert adaptive Poisson solver: no DFT section")
        indent = dft.group("indent") + "  "
        block = (
            f"{indent}&POISSON\n{indent}  {solver_line}\n"
            f"{indent}  PERIODIC NONE\n{indent}&END POISSON\n"
        )
        revised = revised[:dft.start("body")] + block + revised[dft.start("body"):]
        poisson = _block(revised, "POISSON")
        assert poisson is not None
    poisson_body = poisson.group("body")
    poisson_indent = poisson.group("indent")
    if re.search(r"(?im)^[ \t]*POISSON_SOLVER\b", poisson_body):
        poisson_body = re.sub(
            r"(?im)^([ \t]*)POISSON_SOLVER\s+\S+",
            lambda match: f"{match.group(1)}{solver_line}", poisson_body, count=1,
        )
    else:
        poisson_body = f"{poisson_indent}  {solver_line}\n" + poisson_body
    if re.search(r"(?im)^[ \t]*PERIODIC\b", poisson_body):
        poisson_body = re.sub(r"(?im)^([ \t]*)PERIODIC\s+\S+", r"\1PERIODIC NONE", poisson_body, count=1)
    else:
        poisson_body = f"{poisson_indent}  PERIODIC NONE\n" + poisson_body
    # CP2K decks in this repository also use the PSOLVER alias; keep it in sync
    # so a stale MT alias cannot contradict the resolved adaptive solver.
    poisson_body = re.sub(
        r"(?im)^([ \t]*)PSOLVER\s+\S+",
        lambda match: f"{match.group(1)}PSOLVER {resolved['poisson_solver']}",
        poisson_body,
    )
    revised = revised[:poisson.start("body")] + poisson_body + revised[poisson.end("body"):]
    receipt = dict(resolved)
    receipt["changed"] = revised != deck
    receipt["deck"] = revised
    return revised, receipt



def _remove_center_coordinates_from_deck(deck: str) -> tuple[str, bool]:
    """Remove every CENTER_COORDINATES section from an ENERGY deck through AST."""
    tree = parse_to_ast(deck)
    count = remove_section(tree, "center_coordinates")
    if not count:
        return deck, False
    return _ast_serialize(tree, "CENTER_COORDINATES removal"), True


def _declares_energy_run(deck: str, task_type: Any = None) -> bool:
    """Recognize a strict ENERGY single point from GLOBAL or its task descriptor."""
    global_block = _block(deck, "GLOBAL")
    if global_block is not None:
        match = re.search(r"(?im)^[ \t]*RUN_TYPE[ \t]+(\S+)", global_block.group("body"))
        if match and match.group(1).strip().upper() == "ENERGY":
            return True
    return str(task_type or "").strip().upper() == "ENERGY"


def apply_cp2k_input_policy(
    deck: str, *, system: Mapping[str, Any] | None = None,
    method: Mapping[str, Any] | None = None, task_type: Any = None,
    resources: Mapping[str, Any] | None = None,
    restart_binding: Mapping[str, Any] | None = None,
    wfn_binding: Mapping[str, Any] | None = None,
    local_paths: Mapping[str, str | Path] | None = None,
    expected_parent_run_id: str | None = None,
    group_policy: Mapping[str, Any] | None = None,
    runtime_overrides: Mapping[str, Any] | None = None,
    coordinates: Any = None, poisson_solver: Any = None,
) -> dict[str, Any]:
    """Apply generic generation, runtime remediation, restart and box policies.

    The write order is deterministic and sections are disjoint: SCF strategy
    (OT/spin/walltime) first, then runtime SCF remediation overrides, then
    restart/wfn bindings, then the adaptive non-periodic cell and Poisson
    solver. The optional ``coordinates``/``poisson_solver`` arguments only add
    the box step; omitting them preserves the pre-existing behaviour exactly.
    The two remediation sources never overwrite each other's keywords.
    """
    sys_map = dict(system) if isinstance(system, Mapping) else {}
    met_map = dict(method) if isinstance(method, Mapping) else {}
    res_map = dict(resources) if isinstance(resources, Mapping) else {}
    revised = deck
    energy_single_point = _declares_energy_run(revised, task_type)
    center_coordinates_removed = False
    if energy_single_point:
        revised, center_coordinates_removed = _remove_center_coordinates_from_deck(revised)
    receipt: dict[str, Any] = {
        "schema_version": "1.0.0", "applied": [], "scientific_approval": "NOT_CLAIMED",
        "execution_authorization": "NOT_GRANTED_BY_INPUT_POLICY",
    }
    if energy_single_point:
        receipt["energy_geometry_lock"] = {
            "run_type": "ENERGY",
            "center_coordinates": False,
            "cell_and_grid_recalculation": "SKIPPED",
            "center_coordinates_removed": center_coordinates_removed,
        }
        if center_coordinates_removed:
            receipt["applied"].append("remove_energy_center_coordinates")
    strategy = resolve_scf_strategy(sys_map, met_map, group_policy=group_policy)
    receipt["scf_strategy"] = strategy
    revised, solver_changed = ensure_ot_solver(revised, strategy)
    if solver_changed:
        receipt["applied"].append("ot_solver")
    uks = bool(
        met_map.get("uks") is True or sys_map.get("uks") is True
        or sys_map.get("open_shell") is True
        or re.search(r"(?im)^\s*UKS\s+\.TRUE\.", revised)
    )
    revised, spin_sections = ensure_spin_population_print(
        revised, uks=bool(uks or met_map.get("broken_symmetry"))
    )
    receipt["spin_population_sections"] = spin_sections
    if spin_sections:
        receipt["applied"].append("spin_population_print")
    authoritative = res_map.get("walltime_seconds", res_map.get("walltime"))
    estimate = estimate_cp2k_walltime(
        sys_map.get("atom_count", met_map.get("atom_count")),
        task_type, uks=bool(uks), slurm_walltime_seconds=authoritative,
    )
    receipt["walltime"] = estimate
    revised, walltime_changed = ensure_global_walltime(
        revised, estimate["cp2k_walltime_seconds"]
    )
    if walltime_changed:
        receipt["applied"].append("global_walltime")
    if runtime_overrides:
        revised = apply_cp2k_runtime_overrides(revised, runtime_overrides)
        receipt["runtime_overrides"] = dict(runtime_overrides)
        receipt["applied"].append("runtime_overrides")
    if restart_binding is not None or wfn_binding is not None:
        revised, restart_receipt = bind_restart_artifacts(
            revised, restart_binding=restart_binding, wfn_binding=wfn_binding,
            local_paths=local_paths, expected_parent_run_id=expected_parent_run_id,
        )
        receipt["restart"] = restart_receipt
        receipt["applied"].append("restart_binding")
    if energy_single_point:
        # An ENERGY single point must reuse the converged absolute coordinates,
        # cell and grid. Recentring or resizing would change the evaluated state.
        receipt["nonperiodic_box"] = {
            "center_coordinates": False,
            "cell_and_grid_recalculation": "SKIPPED",
        }
    elif coordinates is not None:
        revised, box_receipt = ensure_nonperiodic_box(
            revised, coordinates, poisson_solver=poisson_solver,
            current_length=(res_map.get("cell_length")
                            or res_map.get("box_length")
                            or met_map.get("cell_length")),
        )
        receipt["nonperiodic_box"] = {
            key: value for key, value in box_receipt.items() if key != "deck"
        }
        if box_receipt["changed"]:
            receipt["applied"].append("nonperiodic_adaptive_box")
    receipt["deck"] = revised
    return receipt


def _direct_print_section_matches(body: str, parent_indent: str, name: str) -> list[re.Match[str]]:
    pattern = re.compile(
        rf"(?ims)^(?P<indent>[ \t]*)&{re.escape(name)}\b(?P<header>[^\r\n]*)\r?\n"
        rf"(?P<body>.*?)^[ \t]*&END\s+{re.escape(name)}\b[^\r\n]*(?:\r?\n|$)"
    )
    return [
        match for match in pattern.finditer(body)
        if len(match.group("indent")) == len(parent_indent) + 2
    ]


def _set_direct_print_keywords(
    body: str, section_indent: str, values: Mapping[str, str]
) -> str:
    if not values:
        return body
    keyword_indent = section_indent + "  "
    output: list[str] = []
    seen: set[str] = set()
    for line in body.splitlines(keepends=True):
        match = re.match(
            r"^([ \t]*)([A-Za-z_][A-Za-z0-9_]*)\b(.*?)(\r?\n)?$",
            line,
        )
        if (
            match
            and match.group(1) == keyword_indent
            and match.group(2).upper() in values
        ):
            key = match.group(2).upper()
            if key not in seen:
                output.append(f"{keyword_indent}{key} {values[key]}{match.group(4) or chr(10)}")
                seen.add(key)
        else:
            output.append(line)
    for key, value in values.items():
        if key not in seen:
            if output and not output[-1].endswith(("\n", "\r")):
                output[-1] += "\n"
            output.append(f"{keyword_indent}{key} {value}\n")
    return "".join(output)


def _upsert_direct_print_section(
    body: str, print_indent: str, name: str, values: Mapping[str, str]
) -> str:
    matches = _direct_print_section_matches(body, print_indent, name)
    if len(matches) > 1:
        raise CP2KInputPolicyError(f"ambiguous duplicate &{name} sections in &DFT/&PRINT")
    if matches:
        match = matches[0]
        section_indent = match.group("indent")
        section_body = _set_direct_print_keywords(match.group("body"), section_indent, values)
        updated_block = (
            body[match.start():match.start("body")]
            + section_body
            + body[match.end("body"):match.end()]
        )
        return body[:match.start()] + updated_block + body[match.end():]
    section_indent = print_indent + "  "
    keyword_indent = section_indent + "  "
    keywords = "".join(
        f"{keyword_indent}{key} {value}\n" for key, value in values.items()
    )
    block = (
        f"{section_indent}&{name}\n"
        + keywords
        + f"{section_indent}&END {name}\n"
    )
    return body + ("" if not body or body.endswith(("\n", "\r")) else "\n") + block


def _replace_direct_print_sections(
    body: str, print_indent: str, name: str, blocks: Sequence[str]
) -> str:
    matches = _direct_print_section_matches(body, print_indent, name)
    for match in reversed(matches):
        body = body[:match.start()] + body[match.end():]
    label_indent = print_indent + "  "
    body = re.sub(
        rf"(?im)^{re.escape(label_indent)}! GROUP_LABEL[^\r\n]*(?:\r?\n|$)",
        "",
        body,
    )
    return body + ("" if not body or body.endswith(("\n", "\r")) else "\n") + "".join(blocks)


def _positive_int_policy(value: Any, name: str, *, allow_zero: bool = False) -> int:
    if isinstance(value, bool):
        raise CP2KInputPolicyError(f"{name} must be an integer")
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise CP2KInputPolicyError(f"{name} must be an integer") from exc
    if str(value).strip() not in {str(number), f"{number}.0"}:
        raise CP2KInputPolicyError(f"{name} must be an integer")
    if number < (0 if allow_zero else 1):
        qualifier = "non-negative" if allow_zero else "positive"
        raise CP2KInputPolicyError(f"{name} must be a " + qualifier + " integer")
    return number


def apply_cp2k_electronic_properties_policy(
    deck: str,
    *,
    pdos: bool = False,
    pdos_nlumo: int | None = None,
    ldos_groups: Sequence[Mapping[str, Any]] | None = None,
    e_density_cube: bool = False,
    e_density_spin: bool = False,
    v_hartree_cube: bool = False,
    cube_stride: Sequence[int] = (1, 1, 1),
    molden: bool = False,
    mo_cubes: bool = False,
    mo_cubes_nhomo: int | None = None,
    mo_cubes_nlumo: int | None = None,
) -> dict[str, Any]:
    """Idempotently add electronic-property PRINT sections under &DFT.

    Existing MULLIKEN, HIRSHFELD and unrelated PRINT content are preserved.
    The returned receipt never writes a file or authorizes a calculation.
    """
    if not isinstance(deck, str):
        raise CP2KInputPolicyError("deck must be a string")
    if ldos_groups is not None and (
        not isinstance(ldos_groups, Sequence)
        or isinstance(ldos_groups, (str, bytes))
    ):
        raise CP2KInputPolicyError("ldos_groups must be a sequence of mappings")

    # E_DENSITY_CUBE also emits spin density for LSD/UKS calculations.
    # Keep e_density_spin as a compatibility alias, but never write the
    # non-existent E_DENSITY_SPIN section.
    e_density_cube_enabled = bool(e_density_cube or e_density_spin)
    pdos_enabled = bool(pdos or pdos_nlumo is not None or bool(ldos_groups))
    mo_cubes_enabled = bool(
        mo_cubes or mo_cubes_nhomo is not None or mo_cubes_nlumo is not None
    )
    requested = any((
        pdos_enabled, e_density_cube_enabled, v_hartree_cube, molden,
        mo_cubes_enabled,
    ))
    legacy_spin_section_present = bool(
        re.search(r"(?im)^[ \t]*&E_DENSITY_SPIN\b", deck)
    )
    if not requested and not legacy_spin_section_present:
        return {"deck": deck, "applied": [], "changed": False}

    stride = tuple(cube_stride)
    if len(stride) != 3:
        raise CP2KInputPolicyError("cube_stride must contain exactly three positive integers")
    stride_values = [
        _positive_int_policy(value, "cube_stride item") for value in stride
    ]
    stride_text = " ".join(str(value) for value in stride_values)

    pdos_keywords: dict[str, str] = {"COMPONENTS": "T"}
    if pdos_nlumo is not None:
        pdos_keywords["NLUMO"] = str(_positive_int_policy(
            pdos_nlumo, "pdos_nlumo", allow_zero=True
        ))

    normalized_ldos: list[tuple[str, list[int]]] = []
    for index, group in enumerate(ldos_groups or ()):
        if not isinstance(group, Mapping):
            raise CP2KInputPolicyError("each ldos_groups item must be a mapping")
        label = str(group.get("group_label", group.get("label", f"group-{index + 1}"))).strip()
        if not label or any(character in label for character in "\r\n"):
            raise CP2KInputPolicyError("LDOS group_label must be a non-empty single-line string")
        raw_indices = group.get("atom_indices_1based", group.get("indices"))
        if not isinstance(raw_indices, Sequence) or isinstance(raw_indices, (str, bytes)):
            raise CP2KInputPolicyError("LDOS atom_indices_1based must be a sequence")
        indices = [
            _positive_int_policy(item, "LDOS atom index") for item in raw_indices
        ]
        if not indices or len(indices) != len(set(indices)):
            raise CP2KInputPolicyError(
                "each LDOS group requires unique positive 1-based atom indices"
            )
        normalized_ldos.append((label, indices))

    mo_keywords: dict[str, str] = {}
    if mo_cubes_nhomo is not None:
        mo_keywords["NHOMO"] = str(_positive_int_policy(
            mo_cubes_nhomo, "mo_cubes_nhomo", allow_zero=True
        ))
    if mo_cubes_nlumo is not None:
        mo_keywords["NLUMO"] = str(_positive_int_policy(
            mo_cubes_nlumo, "mo_cubes_nlumo", allow_zero=True
        ))

    dft = _block(deck, "DFT")
    if dft is None:
        raise CP2KInputPolicyError("cannot enable electronic properties: &DFT section is missing")
    dft_body = dft.group("body")
    print_matches = [
        match for match in re.finditer(
            r"(?im)^(?P<indent>[ \t]*)&PRINT\b[^\r\n]*\r?\n",
            dft_body,
        )
        if len(match.group("indent")) == len(dft.group("indent")) + 2
    ]
    if len(print_matches) > 1:
        raise CP2KInputPolicyError("ambiguous duplicate direct &PRINT sections in &DFT")

    if print_matches:
        print_match = print_matches[0]
        print_indent = print_match.group("indent")
        end_match = re.search(
            r"(?im)^[ \t]*&END\s+PRINT\b[^\r\n]*(?:\r?\n|$)",
            dft_body[print_match.end():],
        )
        if end_match is None:
            raise CP2KInputPolicyError("unterminated &DFT/&PRINT section")
        body_start = print_match.end()
        body_end = body_start + end_match.start()
        print_body = dft_body[body_start:body_end]
        prefix = dft_body[:print_match.start()]
        suffix = dft_body[body_end:]
    else:
        print_indent = dft.group("indent") + "  "
        print_body = ""
        prefix = dft_body
        suffix = ""

    # Remove the invalid section from older generated inputs as well.
    print_body = _replace_direct_print_sections(
        print_body, print_indent, "E_DENSITY_SPIN", []
    )
    if pdos_enabled:
        print_body = _upsert_direct_print_section(
            print_body, print_indent, "PDOS", pdos_keywords
        )
    if e_density_cube_enabled:
        print_body = _upsert_direct_print_section(
            print_body, print_indent, "E_DENSITY_CUBE", {"STRIDE": stride_text}
        )
    if v_hartree_cube:
        print_body = _upsert_direct_print_section(
            print_body, print_indent, "V_HARTREE_CUBE", {}
        )
    if molden:
        print_body = _upsert_direct_print_section(
            print_body, print_indent, "MO_MOLDEN", {"NDIGITS": "8"}
        )
    if mo_cubes_enabled:
        print_body = _upsert_direct_print_section(
            print_body, print_indent, "MO_CUBES", mo_keywords
        )
    # CP2K 2025.2 requires atom-list LDOS blocks inside DFT/PRINT/PDOS.
    # Scrub invalid LDOS siblings that may exist in older generated decks.
    print_body = _replace_direct_print_sections(
        print_body, print_indent, "LDOS", []
    )
    if normalized_ldos:
        pdos_matches = _direct_print_section_matches(
            print_body, print_indent, "PDOS"
        )
        if len(pdos_matches) != 1:
            raise CP2KInputPolicyError(
                "LDOS groups require exactly one direct &PDOS section under &DFT/&PRINT"
            )
        pdos_match = pdos_matches[0]
        pdos_indent = pdos_match.group("indent")
        pdos_body = pdos_match.group("body")
        ldos_blocks: list[str] = []
        child_indent = pdos_indent + "  "
        keyword_indent = child_indent + "  "
        for label, indices in normalized_ldos:
            ldos_blocks.append(
                f"{child_indent}! GROUP_LABEL {label}\n"
                f"{child_indent}&LDOS\n"
                f"{keyword_indent}LIST {' '.join(str(item) for item in indices)}\n"
                f"{child_indent}&END LDOS\n"
            )
        pdos_body = _replace_direct_print_sections(
            pdos_body, pdos_indent, "LDOS", ldos_blocks
        )
        updated_pdos = (
            print_body[pdos_match.start():pdos_match.start("body")]
            + pdos_body
            + print_body[pdos_match.end("body"):pdos_match.end()]
        )
        print_body = (
            print_body[:pdos_match.start()]
            + updated_pdos
            + print_body[pdos_match.end():]
        )
    if print_matches:
        updated_print = (
            dft_body[print_match.start():print_match.end()]
            + print_body
            + suffix
        )
        updated_dft_body = prefix + updated_print
    else:
        print_block = (
            f"{print_indent}&PRINT\n"
            + print_body
            + f"{print_indent}&END PRINT\n"
        )
        updated_dft_body = (
            prefix
            + ("" if not prefix or prefix.endswith(("\n", "\r")) else "\n")
            + print_block
        )

    updated = deck[:dft.start("body")] + updated_dft_body + deck[dft.end("body"):]
    applied = [
        name for name, enabled in (
            ("PDOS", pdos_enabled), ("LDOS", bool(normalized_ldos)),
            ("E_DENSITY_CUBE", e_density_cube_enabled),
            ("V_HARTREE_CUBE", v_hartree_cube), ("MO_MOLDEN", molden),
            ("MO_CUBES", mo_cubes_enabled),
        ) if enabled
    ]
    return {
        "deck": updated,
        "applied": applied,
        "changed": updated != deck,
        "bader_input_section": "E_DENSITY_CUBE" if e_density_cube_enabled else None,
        "bader_eligible_sections": ["E_DENSITY_CUBE"] if e_density_cube_enabled else [],
    }


__all__ = [
    "CP2KInputPolicyError", "RestartBindingError", "load_input_generation_policy",
    "classify_system", "resolve_scf_strategy", "ensure_ot_solver",
    "ensure_spin_population_print", "estimate_cp2k_walltime", "ensure_global_walltime",
    "prepare_restart_binding", "bind_restart_artifacts", "apply_cp2k_runtime_overrides",
    "apply_cp2k_input_policy", "apply_cp2k_electronic_properties_policy",
    "molecular_envelope", "harmonize_series_box",
    "resolve_nonperiodic_box", "ensure_nonperiodic_box",
]
