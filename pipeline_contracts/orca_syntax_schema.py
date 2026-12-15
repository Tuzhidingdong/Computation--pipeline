"""Fail-closed structural and typed syntax validation for ORCA 5/6 input decks."""
from __future__ import annotations

import math
import re
from typing import Any

_ELEMENTS = (
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn "
    "Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce "
    "Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At "
    "Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr Rf Db Sg Bh Hs Mt Ds Rg Cn "
    "Nh Fl Mc Lv Ts Og"
).split()
_Z = {symbol.casefold(): i + 1 for i, symbol in enumerate(_ELEMENTS)}
_NUM = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?$")
_FUNCTIONAL = re.compile(
    r"^(?:B3LYP|PBE0|PBE|BP86|BLYP|M06(?:-2X|-L)?|wB97X?(?:-D\d?)?|"
    r"r2SCAN(?:-3c)?|SCAN|TPSS|TPSSh|revPBE|OLYP|CAM-B3LYP|"
    r"HF|MP2|RI-MP2|DLPNO-CCSD(?:\(T\))?)$", re.I
)
_BASIS = re.compile(
    r"^(?:def2-[A-Za-z0-9()+/-]+|(?:aug-)?cc-p[A-Za-z0-9()+/-]+|"
    r"(?:ma-)?def2-[A-Za-z0-9()+/-]+|[3-6]-\d{1,3}[A-Za-z0-9+,*/()-]*|def2/J)$", re.I
)
_ROUTE_COMMON = {
    "SP", "OPT", "FREQ", "NUMFREQ", "TIGHTSCF", "VERYTIGHTSCF", "LOOSESCF",
    "TIGHTOPT", "LOOSEOPT", "VERYLOOSESCF", "SLOWCONV", "VERY SLOWCONV",
    "RI", "RIJCOSX", "NORI", "AUTOAUX", "D3", "D3BJ", "D4", "XYZFILE",
    "NOSOSCF", "SOSCF", "DIRECT", "RI-MP2", "DLPNO-CCSD", "CPCM", "SMD",
}
_ROUTE_VERSION = {
    "orca_5": {"GRID4", "GRID5", "GRID6", "DEFGRID1", "DEFGRID2"},
    "orca_6": {"GRID4", "GRID5", "GRID6", "GRID7", "DEFGRID1", "DEFGRID2", "DEFGRID3"},
}
_BLOCK_FIELDS = {
    "pal": {"nprocs", "nprocs_group", "nprocs_groups", "start", "end"},
    "scf": {
        "maxiter", "maxiterfac", "convergence", "convcriteria", "thresh",
        "tcut", "tcutpairs", "dampfac", "damp", "shift", "levelshift",
        "soscfstart", "soscfmaxiter", "directresetfreq", "autostart",
        "guess", "stability", "diismaxeq", "diismaxit", "diisstart",
        "ekt", "ektstart", "ektmaxiter", "brokensym", "finalgrid",
    },
    "geom": {
        "maxiter", "tolenergy", "tolrmsgrad", "tolmaxgrad", "tolrmsstep",
        "tolmaxstep", "trust", "calc_hess", "recalc_hess", "inhess",
        "maxstep", "redundant", "coordsystem", "ts_mode", "modify_internal",
        "constraints", "scan", "slide", "neb",
    },
    "freq": {
        "temp", "temperature", "pressure", "scale", "scalefactor", "numerical",
        "numfreq", "increment", "step", "raman", "hessfile", "thermochemistry",
    },
    "cpcm": {
        "epsilon", "refrac", "refractive_index", "smd", "smdsolvent",
        "surface", "cavitation", "dispersion", "solvent", "do_cosmo",
        "rsolv", "routf", "radii", "nppa", "nspa",
    },
    "elprop": {
        "dipole", "quadrupole", "polarizability", "hyperpolarizability",
        "efield", "origin", "mulliken", "loewdin", "hirshfeld", "chelpg",
    },
}
_POSITIVE_INT = {"nprocs", "nprocs_group", "nprocs_groups", "maxiter", "calc_hess", "recalc_hess", "soscfmaxiter", "diismaxit", "diismaxeq", "nppa", "nspa"}
_POSITIVE_FLOAT = {"temp", "temperature", "pressure", "epsilon", "refrac", "refractive_index", "trust", "tolenergy", "tolrmsgrad", "tolmaxgrad", "tolrmsstep", "tolmaxstep", "scale", "scalefactor", "increment", "step"}
_BOOL_KEYS = {"smd", "raman", "numerical", "numfreq", "dipole", "quadrupole", "polarizability", "hyperpolarizability", "mulliken", "loewdin", "hirshfeld", "chelpg", "do_cosmo"}
_BLOCK_LINE = re.compile(r"^%([A-Za-z][A-Za-z0-9_]*)\s*$")
_DIRECTIVE_LINE = re.compile(r"^%([A-Za-z][A-Za-z0-9_]*)\s+(.+?)\s*$")
_COORD = re.compile(r"^([A-Z][a-z]?)\s+(\S+)\s+(\S+)\s+(\S+)(?:\s+.*)?$")


def _number(value: str) -> float | None:
    if not _NUM.fullmatch(value):
        return None
    try:
        result = float(value.replace("D", "E").replace("d", "e"))
    except ValueError:
        return None
    return result if math.isfinite(result) else None


def validate_orca_input_syntax(deck_text: str, *, version_dialect: str) -> dict[str, Any]:
    """Validate ORCA 5/6 route keywords, block grammar, coordinates and spin parity."""
    errors: list[str] = []
    dialect = str(version_dialect or "").casefold()
    if dialect not in _ROUTE_VERSION:
        return {"status": "BLOCKED", "errors": ["explicit version_dialect must be orca_5 or orca_6"]}
    if not isinstance(deck_text, str) or not deck_text.strip():
        return {"status": "FAIL", "errors": ["ORCA input must be non-empty text"]}

    route_lines: list[str] = []
    elements: list[str] = []
    charge = multiplicity = None
    in_xyz = False
    xyz_closed = False
    xyz_started = False
    blocks: list[str] = []
    block_fields: dict[str, list[tuple[str, str, int]]] = {}
    standalone_maxcore = 0

    for lineno, raw in enumerate(deck_text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("!"):
            route_lines.append(line[1:].strip())
            continue
        if in_xyz:
            if line == "*":
                in_xyz = False
                xyz_closed = True
                continue
            match = _COORD.fullmatch(line)
            if not match:
                errors.append(f"line {lineno}: malformed ORCA xyz coordinate row")
                continue
            symbol = match.group(1)
            if symbol.casefold() not in _Z:
                errors.append(f"line {lineno}: unknown element symbol {symbol!r}")
                continue
            values = [_number(match.group(i)) for i in (2, 3, 4)]
            if any(value is None for value in values):
                errors.append(f"line {lineno}: coordinates must be finite numeric values")
            elements.append(symbol)
            continue

        xyz = re.fullmatch(r"\*\s*xyz\s+(\S+)\s+(\S+)", line, re.I)
        if xyz:
            if xyz_started:
                errors.append(f"line {lineno}: multiple * xyz coordinate blocks are not allowed")
            xyz_started = in_xyz = True
            try:
                charge = int(xyz.group(1))
                multiplicity = int(xyz.group(2))
            except ValueError:
                errors.append(f"line {lineno}: xyz charge/multiplicity must be integers")
            continue
        if line == "*":
            errors.append(f"line {lineno}: unexpected coordinate-block terminator")
            continue

        direct = _DIRECTIVE_LINE.fullmatch(line)
        block_start = _BLOCK_LINE.fullmatch(line)
        if direct:
            name, value = direct.group(1).casefold(), direct.group(2).strip()
            if name == "maxcore":
                standalone_maxcore += 1
                if not re.fullmatch(r"\d+", value) or int(value) <= 0:
                    errors.append(f"line {lineno}: %maxcore requires a positive integer")
            else:
                errors.append(f"line {lineno}: unknown or malformed ORCA directive %{name}")
            continue
        if block_start:
            name = block_start.group(1).casefold()
            if name not in _BLOCK_FIELDS:
                errors.append(f"line {lineno}: unknown ORCA block %{name}")
                continue
            if name in blocks:
                errors.append(f"line {lineno}: duplicate ORCA %{name} block")
            blocks.append(name)
            block_fields.setdefault(name, [])
            continue
        if line.casefold() == "end":
            if not blocks:
                errors.append(f"line {lineno}: unmatched end")
            else:
                blocks.pop()
            continue
        if line.startswith("%"):
            errors.append(f"line {lineno}: malformed or unknown ORCA block directive")
            continue

        if blocks:
            current = blocks[-1]
            if current.startswith("geom/"):
                child = current.split("/", 1)[1]
                if not (line.startswith("{") and line.endswith("}")):
                    errors.append(f"line {lineno}: %{child} entries in %geom must use a complete brace-delimited record")
                    continue
                fields = line[1:-1].split()
                allowed_kinds = {"B", "A", "D"}
                if len(fields) < 3 or fields[0].upper() not in allowed_kinds:
                    errors.append(f"line {lineno}: invalid %{child} geometry record")
                elif child == "scan" and "=" not in fields:
                    errors.append(f"line {lineno}: %scan record must declare an explicit '=' scan range")
                continue
            key_value = line.split(None, 1)
            key = key_value[0].casefold()
            value = key_value[1].strip() if len(key_value) > 1 else ""
            if current == "geom" and key in {"constraints", "scan"} and not value:
                if any(item[0] == key for item in block_fields.get("geom", [])):
                    errors.append(f"line {lineno}: duplicate %{key} sub-block in %geom")
                block_fields.setdefault("geom", []).append((key, value, lineno))
                blocks.append(f"geom/{key}")
                continue
            if key not in _BLOCK_FIELDS[current]:
                errors.append(f"line {lineno}: unknown field {key_value[0]!r} in %{current}")
                continue
            block_fields[current].append((key, value, lineno))
            if key in _POSITIVE_INT and (not value.isdigit() or int(value) <= 0):
                errors.append(f"line {lineno}: {key_value[0]} must be a positive integer")
            elif key in _POSITIVE_FLOAT:
                number = _number(value)
                if number is None or number <= 0:
                    errors.append(f"line {lineno}: {key_value[0]} must be a positive finite number")
            elif key in _BOOL_KEYS and value.casefold() not in {".true.", "true", "t", "yes", ".false.", "false", "f", "no"}:
                errors.append(f"line {lineno}: {key_value[0]} must be boolean")
            continue
        if line.startswith("*"):
            errors.append(f"line {lineno}: unsupported ORCA coordinate syntax")
        # Header/title/other free text is not valid outside declared constructs.
        elif not line.casefold().startswith(("new_job",)):
            errors.append(f"line {lineno}: unexpected text outside an ORCA route, block or xyz section")

    if blocks:
        errors.append("unclosed ORCA block(s): " + ", ".join("%" + value for value in blocks))
    if in_xyz or (xyz_started and not xyz_closed):
        errors.append("ORCA * xyz coordinate block is not closed")
    if not xyz_started or not elements:
        errors.append("ORCA input requires a complete non-empty * xyz coordinate block")
    if xyz_started and xyz_closed and charge is not None and multiplicity is not None:
        if multiplicity < 1:
            errors.append("ORCA multiplicity must be >= 1")
        else:
            electrons = sum(_Z[item.casefold()] for item in elements) - charge
            if electrons < 0 or multiplicity > electrons + 1 or (electrons - (multiplicity - 1)) % 2:
                errors.append("ORCA charge/multiplicity is inconsistent with electron count parity")
    if standalone_maxcore > 1:
        errors.append("%maxcore may be declared only once")

    if not route_lines:
        errors.append("ORCA input is missing an explicit ! simple input line")
    route_tokens = [token for route in route_lines for token in route.split()]
    seen_solvent: set[str] = set()
    seen_ri: set[str] = set()
    for token in route_tokens:
        upper = token.upper()
        if re.fullmatch(r"(?:CPCM|SMD)\([^)]*\)", token, re.I):
            seen_solvent.add(upper.split("(", 1)[0])
            continue
        if _FUNCTIONAL.fullmatch(token) or _BASIS.fullmatch(token):
            continue
        if upper in _ROUTE_COMMON or upper in _ROUTE_VERSION[dialect]:
            if upper in {"RI", "RIJCOSX", "NORI"}:
                seen_ri.add(upper)
            continue
        errors.append(f"unknown or unsupported {dialect} ! keyword {token!r}")
    if len(seen_solvent) > 1 or ({"CPCM", "SMD"} <= seen_solvent):
        errors.append("CPCM and SMD are mutually exclusive")
    if len(seen_ri) > 1:
        errors.append("RI, RIJCOSX and NoRI are mutually exclusive")
    cpcm_block = block_fields.get("cpcm", [])
    smd_in_block = any(key == "smd" and value.casefold() in {".true.", "true", "t", "yes"} for key, value, _ in cpcm_block)
    if smd_in_block and ("CPCM" in seen_solvent or "SMD" in seen_solvent):
        errors.append("SMD in %cpcm cannot be combined with route CPCM/SMD solvent keywords")
    if "CPCM" in seen_solvent and "cpcm" not in block_fields:
        # ORCA route-level CPCM(solvent) is valid without an explicit block.
        pass
    return {
        "status": "FAIL" if errors else "PASS",
        "errors": errors,
        "version_dialect": dialect,
        "elements": elements,
        "charge": charge,
        "multiplicity": multiplicity,
        "electron_count": sum(_Z[item.casefold()] for item in elements) - charge if charge is not None else None,
        "blocks": sorted(block_fields),
        "route": " ".join(route_lines),
    }


__all__ = ["validate_orca_input_syntax"]
