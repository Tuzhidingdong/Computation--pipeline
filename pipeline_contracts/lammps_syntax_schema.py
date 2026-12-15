"""Fail-closed signatures and compatibility checks for generated LAMMPS input scripts."""
from __future__ import annotations

import math
import re
from typing import Any

SUPPORTED_VERSIONS = {"4 Jul 2026", "22 Jul 2025", "7 Aug 2019"}
_UNITS = {"lj", "real", "metal", "si", "cgs", "electron", "micro", "nano"}
_ATOM_STYLES = {"atomic", "charge", "full", "molecular", "bond", "angle", "sphere", "ellipsoid", "line", "tri", "body", "peri", "smd"}
_BOUNDARY = {"p", "f", "s", "m"}
_PAIR_STYLES = {
    "eam": {"min": "7 Aug 2019", "packages": {"MANYBODY"}},
    "eam/alloy": {"min": "7 Aug 2019", "packages": {"MANYBODY"}},
    "eam/fs": {"min": "7 Aug 2019", "packages": {"MANYBODY"}},
    "meam": {"min": "7 Aug 2019", "packages": {"MANYBODY"}},
    "tersoff": {"min": "7 Aug 2019", "packages": {"MANYBODY"}},
    "lj/cut": {"min": "7 Aug 2019", "packages": set()},
    "lj/cut/coul/long": {"min": "7 Aug 2019", "packages": set()},
    "reax/c": {"min": "7 Aug 2019", "max": "7 Aug 2019", "packages": {"REAXFF"}},
    "reaxff": {"min": "22 Jul 2025", "packages": {"REAXFF"}},
    "mace": {"min": "22 Jul 2025", "packages": {"ML-MACE"}},
    "zero": {"min": "7 Aug 2019", "packages": set()},
}
_ORDER = {value: i for i, value in enumerate(("7 Aug 2019", "22 Jul 2025", "4 Jul 2026"))}
_SINGLETON = {"units", "dimension", "boundary", "atom_style", "read_data", "pair_style", "kspace_style", "timestep", "thermo_style"}
_KNOWN_COMMANDS = {
    "clear", "units", "dimension", "boundary", "atom_style", "read_data", "pair_style",
    "pair_coeff", "kspace_style", "timestep", "fix", "minimize", "run", "thermo",
    "thermo_style", "velocity", "unfix", "mass", "group", "neighbor", "neigh_modify",
    "newton", "processors", "comm_modify", "restart", "write_data", "print", "variable",
}


def _positive_float(value: str) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(number) and number > 0


def _nonnegative_int(value: str) -> bool:
    return value.isdigit()


def _finite_float(value: str, *, minimum: float | None = None) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(number) and (minimum is None or number >= minimum)


def validate_lammps_input_syntax(
    script_text: str,
    *,
    target_version: str | None = None,
    runtime_packages: list[str] | tuple[str, ...] | set[str] | None = None,
) -> dict[str, Any]:
    """Validate command signatures, order, unit style and declared version/package features."""
    if not isinstance(script_text, str) or not script_text.strip():
        return {"status": "FAIL", "errors": ["LAMMPS input script must be non-empty text"]}
    version = re.sub(r"\s+", " ", str(target_version or "")).strip()
    if version and version not in SUPPORTED_VERSIONS:
        return {"status": "BLOCKED", "errors": [f"unsupported audited LAMMPS target version {version!r}"]}
    packages = {str(item).upper() for item in (runtime_packages or ())}
    commands: list[tuple[int, list[str]]] = []
    by_name: dict[str, list[tuple[int, list[str]]]] = {}
    errors: list[str] = []
    for lineno, raw in enumerate(script_text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        tokens = line.split()
        name = tokens[0].casefold()
        args = tokens[1:]
        if name not in _KNOWN_COMMANDS:
            errors.append(f"line {lineno}: unknown or unsupported LAMMPS command {tokens[0]!r}")
            continue
        commands.append((lineno, tokens))
        by_name.setdefault(name, []).append((lineno, args))
    for command in _SINGLETON:
        if len(by_name.get(command, [])) > 1:
            errors.append(f"duplicate singleton LAMMPS command {command}")

    def entries(name: str) -> list[tuple[int, list[str]]]:
        return by_name.get(name, [])

    if not all(entries(name) for name in ("units", "dimension", "boundary", "atom_style", "read_data", "pair_style", "pair_coeff", "thermo", "thermo_style")):
        for name in ("units", "dimension", "boundary", "atom_style", "read_data", "pair_style", "pair_coeff", "thermo", "thermo_style"):
            if not entries(name):
                errors.append(f"missing required LAMMPS {name} command")

    if entries("units"):
        args = entries("units")[0][1]
        if len(args) != 1 or args[0].casefold() not in _UNITS:
            errors.append("units requires exactly one recognized unit style")
        units = args[0].casefold() if args else ""
    else:
        units = ""
    if entries("dimension"):
        args = entries("dimension")[0][1]
        if len(args) != 1 or args[0] not in {"1", "2", "3"}:
            errors.append("dimension requires exactly one integer in {1,2,3}")
    if entries("boundary"):
        args = entries("boundary")[0][1]
        if len(args) != 3 or any(not re.fullmatch(r"[pfsm]", value, re.I) for value in args):
            errors.append("boundary requires exactly three p/f/s/m boundary flags")
    if entries("atom_style"):
        args = entries("atom_style")[0][1]
        if len(args) != 1 or args[0].casefold() not in _ATOM_STYLES:
            errors.append("atom_style requires exactly one recognized style")
    if entries("read_data"):
        args = entries("read_data")[0][1]
        if not args or args[0].startswith("-") or len(args) > 5:
            errors.append("read_data requires a data-file path and at most four optional arguments")

    selected_style = ""
    if entries("pair_style"):
        args = entries("pair_style")[0][1]
        if not args:
            errors.append("pair_style requires a style name")
        else:
            selected_style = args[0].casefold()
            if selected_style not in _PAIR_STYLES:
                errors.append(f"unknown pair_style {selected_style!r}; add an audited style signature before use")
            else:
                spec = _PAIR_STYLES[selected_style]
                if version and _ORDER[version] < _ORDER[spec["min"]]:
                    errors.append(f"pair_style {selected_style!r} is unavailable in LAMMPS {version}")
                if spec.get("max") and version and _ORDER[version] > _ORDER[spec["max"]]:
                    errors.append(f"pair_style {selected_style!r} is not supported by LAMMPS {version}")
                required_packages = set(spec["packages"])
                if required_packages and not required_packages.issubset(packages):
                    errors.append(f"pair_style {selected_style!r} requires declared target package(s) {sorted(required_packages)}")
                metal_only = {"eam", "eam/alloy", "eam/fs", "meam", "tersoff", "mace"}
                if selected_style in metal_only and units and units != "metal":
                    errors.append(f"pair_style {selected_style!r} requires units metal")
                expected_args = {
                    "eam": (0, 0), "eam/alloy": (0, 0), "eam/fs": (0, 0),
                    "lj/cut": (1, 1), "lj/cut/coul/long": (2, 2),
                    "zero": (1, 2), "mace": (0, 8), "reax/c": (1, 4),
                    "reaxff": (1, 4), "tersoff": (0, 0), "meam": (0, 2),
                }.get(selected_style)
                if expected_args and not expected_args[0] <= len(args[1:]) <= expected_args[1]:
                    errors.append(f"pair_style {selected_style!r} has an invalid argument count")
                if selected_style in {"lj/cut", "lj/cut/coul/long"} and any(
                    not _positive_float(value) for value in args[1:]
                ):
                    errors.append(f"pair_style {selected_style!r} cutoffs must be positive finite numbers")
    if entries("pair_coeff"):
        for lineno, args in entries("pair_coeff"):
            if len(args) < 3:
                errors.append(f"line {lineno}: pair_coeff requires I J and style arguments")
                continue
            if selected_style in {"eam/alloy", "eam/fs", "meam", "tersoff", "reax/c", "reaxff", "mace"} and len(args) < 4:
                errors.append(f"line {lineno}: pair_coeff for {selected_style} requires file/model and type mapping arguments")
            elif selected_style == "eam" and len(args) != 3:
                errors.append(f"line {lineno}: eam pair_coeff syntax is I J file")
            elif selected_style in {"lj/cut", "lj/cut/coul/long"}:
                if len(args) not in ({4, 5} if selected_style == "lj/cut" else {4, 5, 6}):
                    errors.append(f"line {lineno}: pair_coeff for {selected_style} has an invalid argument count")
                if len(args) >= 4 and any(not _positive_float(value) for value in args[2:4]):
                    errors.append(f"line {lineno}: Lennard-Jones epsilon and sigma must be positive finite numbers")
    if entries("kspace_style"):
        args = entries("kspace_style")[0][1]
        supported_kspace = {"pppm", "ewald", "msm"}
        if not args or (args[0].casefold() == "none" and len(args) != 1):
            errors.append("kspace_style requires 'none' or a supported style and accuracy")
        elif args[0].casefold() != "none":
            if args[0].casefold() not in supported_kspace or len(args) != 2 or not _positive_float(args[1]):
                errors.append("kspace_style requires a supported style (pppm/ewald/msm) and positive accuracy")
            if "KSPACE" not in packages:
                errors.append("kspace_style requires the declared target KSPACE package")
        if selected_style and "coul" in selected_style and not entries("kspace_style"):
            errors.append("Coulomb long-range pair_style requires an explicit kspace_style")

    if entries("timestep"):
        args = entries("timestep")[0][1]
        if len(args) != 1 or not _positive_float(args[0]):
            errors.append("timestep requires exactly one positive finite value")
        # Unit styles are checked explicitly so an unqualified/contradictory time
        # unit cannot be accepted as a command signature success.
        elif units == "lj" and float(args[0]) <= 0:
            errors.append("timestep must be positive in lj units")
    for lineno, args in entries("velocity"):
        if (
            len(args) != 8 or args[1].casefold() != "create"
            or not _positive_float(args[2]) or not args[3].isdigit() or int(args[3]) <= 0
            or args[4].casefold() != "mom" or args[5].casefold() not in {"yes", "no"}
            or args[6].casefold() != "dist" or args[7].casefold() != "gaussian"
        ):
            errors.append(f"line {lineno}: generated velocity syntax must be all create T seed mom yes/no dist gaussian")
    for lineno, args in entries("thermo"):
        if len(args) != 1 or not args[0].isdigit() or int(args[0]) <= 0:
            errors.append(f"line {lineno}: thermo requires one positive integer interval")
    for lineno, args in entries("thermo_style"):
        if len(args) < 2 or args[0].casefold() not in {"custom", "one", "multi", "yaml", "json"}:
            errors.append(f"line {lineno}: thermo_style requires a supported style and fields")
    fix_ids: set[str] = set()
    for lineno, args in entries("fix"):
        if len(args) < 3:
            errors.append(f"line {lineno}: fix requires ID, group-ID, style and arguments")
            continue
        if args[0] in fix_ids:
            errors.append(f"line {lineno}: duplicate fix ID {args[0]!r}")
        fix_ids.add(args[0])
        style = args[2].casefold()
        if style not in {"nvt", "npt"}:
            errors.append(f"line {lineno}: unsupported fix style {style!r}; only audited nvt/npt styles are accepted")
            continue
        if style in {"nvt", "npt"}:
            expected = 7 if style == "nvt" else 11
            if len(args) != expected:
                errors.append(f"line {lineno}: fix {style} requires {expected} arguments after the command")
            if len(args) >= 7:
                if (
                    args[3].casefold() != "temp"
                    or not _finite_float(args[4], minimum=0)
                    or not _finite_float(args[5], minimum=0)
                    or not _positive_float(args[6])
                ):
                    errors.append(f"line {lineno}: fix {style} requires non-negative finite temperatures and positive Tdamp")
            if style == "npt" and len(args) >= 11:
                if args[7].casefold() not in {"iso", "aniso", "tri", "x", "y", "z", "xy", "xz", "yz"}:
                    errors.append(f"line {lineno}: unsupported fix npt pressure mode")
                if (
                    not _finite_float(args[8])
                    or not _finite_float(args[9])
                    or not _positive_float(args[10])
                ):
                    errors.append(f"line {lineno}: fix npt requires finite pressure targets and positive pressure damping")
    for lineno, args in entries("unfix"):
        if len(args) != 1 or (args and args[0] not in fix_ids):
            errors.append(f"line {lineno}: unfix must reference one previously declared fix ID")

    if entries("minimize"):
        args = entries("minimize")[0][1]
        if len(args) != 4 or not all(_positive_float(value) for value in args[:2]) or not all(value.isdigit() and int(value) > 0 for value in args[2:]):
            errors.append("minimize requires positive etol/ftol and positive integer maxiter/maxeval")
    if entries("run"):
        for lineno, args in entries("run"):
            if len(args) != 1 or not _nonnegative_int(args[0]):
                errors.append(f"line {lineno}: run requires exactly one non-negative integer step count")
    if not entries("run") and not entries("minimize"):
        errors.append("LAMMPS script must contain run or minimize")
    positions = {name: [line for line, _args in entries(name)] for name in ("units", "dimension", "boundary", "atom_style", "read_data", "pair_style", "pair_coeff")}
    for before, after in (("units", "read_data"), ("dimension", "read_data"), ("boundary", "read_data"), ("atom_style", "read_data"), ("read_data", "pair_style"), ("pair_style", "pair_coeff")):
        if positions[before] and positions[after] and positions[before][0] > positions[after][0]:
            errors.append(f"LAMMPS command order requires {before} before {after}")
    if entries("dimension") and entries("boundary"):
        dim_args, boundary_args = entries("dimension")[0][1], entries("boundary")[0][1]
        if dim_args and dim_args[0] == "2" and boundary_args and boundary_args[2].casefold() not in {"p", "f", "s", "m"}:
            errors.append("2D LAMMPS input requires a valid z boundary")
    return {
        "status": "FAIL" if errors else "PASS",
        "errors": errors,
        "target_version": version or None,
        "units": units,
        "pair_style": selected_style or None,
        "commands": len(commands),
    }


__all__ = ["validate_lammps_input_syntax", "SUPPORTED_VERSIONS"]
