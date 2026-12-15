"""Generic CP2K partial/full Hessian generation and vibrational thermochemistry.

The public functions in this module are additive contracts. They do not submit jobs,
approve structures, or turn imaginary/soft modes into workflow-blocking errors.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from .cp2k_input_policy import CP2KInputPolicyError, bind_restart_artifacts
from .cp2k_ast_builder import parse_to_ast, remove_section, serialize_ast
from .cp2k_ast_guard import validate_cp2k_deck_syntax


class CP2KVibrationalWorkflowError(CP2KInputPolicyError):
    """Raised when a vibrational workflow input or result is structurally invalid."""


# Exact SI defining constants (2019 SI and CODATA values).
_PLANCK_J_S = 6.62607015e-34
_BOLTZMANN_J_K = 1.380649e-23
_SPEED_OF_LIGHT_M_S = 299792458.0
_AVOGADRO_MOL = 6.02214076e23
_ELEMENTARY_CHARGE_C = 1.602176634e-19
_HARTREE_J = 4.3597447222071e-18
_AMU_KG = 1.66053906660e-27
_ANGSTROM_M = 1.0e-10
_BOHR_ANGSTROM = 0.529177210903
_FLOAT_TOKEN = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?$")
_FLOAT_FIND = re.compile(r"(?<![A-Za-z0-9_.])[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VIBRATION_LINE = re.compile(r"(?i)VIB\|\s*Frequency\s*\(cm\s*\^?\s*-1\)")


def _section_matches(text: str, name: str) -> list[re.Match[str]]:
    """Return all explicit CP2K section blocks with the requested name."""
    pattern = re.compile(
        rf"(?ims)^(?P<indent>[ \t]*)&{re.escape(name)}\b[^\r\n]*(?:\r?\n)"
        rf"(?P<body>.*?)^[ \t]*&END\s+{re.escape(name)}\b[^\r\n]*(?:\r?\n|$)"
    )
    return list(pattern.finditer(text))


def _one_section(text: str, name: str) -> re.Match[str]:
    matches = _section_matches(text, name)
    if len(matches) != 1:
        raise CP2KVibrationalWorkflowError(
            f"expected exactly one &{name} section, found {len(matches)}"
        )
    return matches[0]


def _child_sections(body: str, parent_indent: str, name: str) -> list[re.Match[str]]:
    return [
        match for match in _section_matches(body, name)
        if len(match.group("indent")) == len(parent_indent) + 2
    ]


def _direct_values(body: str, parent_indent: str, name: str) -> list[str]:
    indent = parent_indent + "  "
    values: list[str] = []
    for line in body.splitlines():
        match = re.match(r"^([ \t]*)([A-Za-z_][A-Za-z0-9_]*)\s+(.+?)\s*$", line)
        if match and match.group(1) == indent and match.group(2).upper() == name.upper():
            values.append(match.group(3).split("!", 1)[0].strip())
    return values


def _direct_value(body: str, parent_indent: str, name: str) -> str | None:
    values = _direct_values(body, parent_indent, name)
    if len(values) > 1:
        raise CP2KVibrationalWorkflowError(f"duplicate direct {name} keywords")
    return values[0] if values else None


def _set_direct_keywords(body: str, parent_indent: str, values: Mapping[str, str]) -> str:
    keyword_indent = parent_indent + "  "
    output: list[str] = []
    seen: set[str] = set()
    for line in body.splitlines(keepends=True):
        match = re.match(
            r"^([ \t]*)([A-Za-z_][A-Za-z0-9_]*)\b(.*?)(\r?\n)?$",
            line,
        )
        if match and match.group(1) == keyword_indent and match.group(2).upper() in values:
            key = match.group(2).upper()
            if key in seen:
                continue
            output.append(f"{keyword_indent}{key} {values[key]}{match.group(4) or chr(10)}")
            seen.add(key)
        else:
            output.append(line)
    for key, value in values.items():
        normalized = key.upper()
        if normalized not in seen:
            if output and not output[-1].endswith(("\n", "\r")):
                output[-1] += "\n"
            output.append(f"{keyword_indent}{normalized} {value}\n")
    return "".join(output)


def _replace_section_body(text: str, match: re.Match[str], body: str) -> str:
    return text[:match.start("body")] + body + text[match.end("body"):]


def _remove_direct_keywords(
    body: str, parent_indent: str, names: Sequence[str],
) -> str:
    """Remove only direct keywords, preserving same-named nested values."""
    keyword_indent = parent_indent + "  "
    selected = {str(name).upper() for name in names}
    kept: list[str] = []
    for line in body.splitlines(keepends=True):
        match = re.match(r"^([ \t]*)([A-Za-z_][A-Za-z0-9_]*)\b", line)
        if (
            match
            and match.group(1) == keyword_indent
            and match.group(2).upper() in selected
        ):
            continue
        kept.append(line)
    return "".join(kept)


def _remove_sections(text: str, name: str) -> str:
    pattern = re.compile(
        rf"(?ims)^[ \t]*&{re.escape(name)}\b[^\r\n]*(?:\r?\n)"
        rf".*?^[ \t]*&END\s+{re.escape(name)}\b[^\r\n]*(?:\r?\n|$)"
    )
    revised = pattern.sub("", text)
    if re.search(rf"(?im)^[ \t]*&{re.escape(name)}\b", revised):
        raise CP2KVibrationalWorkflowError(f"unable to remove every &{name} section")
    return revised


def _finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise CP2KVibrationalWorkflowError(f"{name} must be a finite number")
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise CP2KVibrationalWorkflowError(f"{name} must be a finite number") from exc
    if not math.isfinite(parsed):
        raise CP2KVibrationalWorkflowError(f"{name} must be a finite number")
    return parsed


def _positive_number(value: Any, name: str) -> float:
    parsed = _finite_number(value, name)
    if parsed <= 0:
        raise CP2KVibrationalWorkflowError(f"{name} must be > 0")
    return parsed


def _strict_integer(value: Any, name: str, *, minimum: int = 1) -> int:
    if isinstance(value, bool):
        raise CP2KVibrationalWorkflowError(f"{name} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise CP2KVibrationalWorkflowError(f"{name} must be an integer") from exc
    if str(value).strip() not in {str(parsed), f"{parsed}.0"} or parsed < minimum:
        raise CP2KVibrationalWorkflowError(f"{name} must be an integer >= {minimum}")
    return parsed


def _normalize_element(value: Any) -> str:
    token = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z]{1,2}", token):
        raise CP2KVibrationalWorkflowError(f"invalid element label in final structure: {value!r}")
    return token[0].upper() + token[1:].lower()


def _kind_to_element(deck: str, subsys: re.Match[str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for block in _child_sections(subsys.group("body"), subsys.group("indent"), "KIND"):
        header = re.match(r"&KIND\s+(\S+)", block.group(0).splitlines()[0].strip(), re.I)
        if not header:
            raise CP2KVibrationalWorkflowError("unable to parse a &KIND label")
        label = header.group(1)
        element = _direct_value(block.group("body"), block.group("indent"), "ELEMENT") or label
        mapping[label] = _normalize_element(element)
    return mapping


def _coordinate_section(deck: str) -> tuple[re.Match[str], list[tuple[str, tuple[float, float, float]]], str]:
    subsys = _one_section(deck, "SUBSYS")
    # Keep match offsets relative to the complete deck because the replacement
    # below splices into the complete source, not the SUBSYS body substring.
    blocks = [
        match for match in _section_matches(deck, "COORD")
        if subsys.start("body") <= match.start() < subsys.end("body")
        and len(match.group("indent")) == len(subsys.group("indent")) + 2
    ]
    if len(blocks) != 1:
        raise CP2KVibrationalWorkflowError(
            f"expected exactly one &SUBSYS/&COORD section, found {len(blocks)}"
        )
    coord = blocks[0]
    header = coord.group(0).splitlines()[0]
    header_unit = re.search(r"(?i)\bUNIT\s+(\S+)", header)
    unit = (
        header_unit.group(1)
        if header_unit
        else _direct_value(coord.group("body"), coord.group("indent"), "UNIT") or "ANGSTROM"
    ).upper()
    if unit in {"ANGSTROM", "ANGSTROMS", "A"}:
        unit = "ANGSTROM"
    elif unit in {"BOHR", "A.U.", "AU"}:
        unit = "BOHR"
    else:
        raise CP2KVibrationalWorkflowError(f"unsupported &COORD unit {unit!r}")

    rows: list[tuple[str, tuple[float, float, float]]] = []
    for line in coord.group("body").splitlines():
        content = line.split("!", 1)[0].strip()
        if not content:
            continue
        fields = content.split()
        if fields[0].upper() == "UNIT":
            continue
        if len(fields) < 4 or not all(_FLOAT_TOKEN.fullmatch(token) for token in fields[1:4]):
            raise CP2KVibrationalWorkflowError(f"malformed CP2K coordinate row: {line.strip()!r}")
        rows.append((fields[0], tuple(_finite_number(token, "coordinate") for token in fields[1:4])))
    if not rows:
        raise CP2KVibrationalWorkflowError("&SUBSYS/&COORD must contain at least one atom")
    return coord, rows, unit


def _parse_final_structure(value: Any) -> list[tuple[str | None, tuple[float, float, float]]]:
    if isinstance(value, Path):
        try:
            text = value.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise CP2KVibrationalWorkflowError("final-frame structure file cannot be read") from exc
        value = text
    if isinstance(value, str):
        source = value.strip()
        if not source:
            raise CP2KVibrationalWorkflowError("final-frame structure is empty")
        if re.search(r"(?im)^\s*&COORD\b", source):
            indented = "\n".join("  " + line for line in source.splitlines())
            _block, rows, source_unit = _coordinate_section(
                "&GLOBAL\n  RUN_TYPE ENERGY\n&END GLOBAL\n&SUBSYS\n" + indented + "\n&END SUBSYS\n"
            )
            factor = _BOHR_ANGSTROM if source_unit == "BOHR" else 1.0
            return [(label, tuple(value * factor for value in xyz)) for label, xyz in rows]
        lines = source.splitlines()
        offset = 0
        expected_count: int | None = None
        if lines and re.fullmatch(r"\s*\d+\s*", lines[0]):
            expected_count = int(lines[0].strip())
            offset = 2
        records: list[tuple[str | None, tuple[float, float, float]]] = []
        for line in lines[offset:]:
            content = line.split("!", 1)[0].strip()
            if not content or content.startswith("#"):
                continue
            fields = content.split()
            if len(fields) < 4 or not all(_FLOAT_TOKEN.fullmatch(token) for token in fields[1:4]):
                raise CP2KVibrationalWorkflowError(f"malformed final-frame coordinate row: {line.strip()!r}")
            records.append((
                fields[0],
                tuple(_finite_number(token, "final-frame coordinate") for token in fields[1:4]),
            ))
        if expected_count is not None and expected_count != len(records):
            raise CP2KVibrationalWorkflowError(
                f"final-frame atom count mismatch: XYZ header={expected_count}, rows={len(records)}"
            )
        if not records:
            raise CP2KVibrationalWorkflowError("final-frame structure contains no atom coordinates")
        return records
    if not isinstance(value, Sequence) or isinstance(value, (bytes, bytearray)):
        raise CP2KVibrationalWorkflowError("final_frame_structure must be XYZ text, a path, or atom records")
    records = []
    for row in value:
        if isinstance(row, Mapping):
            label = row.get("element", row.get("symbol", row.get("kind")))
            coordinates = row.get("coordinates", row.get("coords"))
            if coordinates is None and all(key in row for key in ("x", "y", "z")):
                coordinates = (row["x"], row["y"], row["z"])
        elif isinstance(row, Sequence) and not isinstance(row, (str, bytes, bytearray)):
            if len(row) == 4 and isinstance(row[0], str):
                label, coordinates = row[0], row[1:4]
            elif len(row) == 3:
                label, coordinates = None, row
            else:
                raise CP2KVibrationalWorkflowError("atom records must contain (element, x, y, z) or (x, y, z)")
        else:
            raise CP2KVibrationalWorkflowError("unsupported final-frame atom record")
        if not isinstance(coordinates, Sequence) or len(coordinates) != 3:
            raise CP2KVibrationalWorkflowError("each final-frame atom must have three coordinates")
        normalized_label = _normalize_element(label) if label is not None else None
        xyz = tuple(_finite_number(item, "final-frame coordinate") for item in coordinates)
        records.append((normalized_label, xyz))
    if not records:
        raise CP2KVibrationalWorkflowError("final-frame structure contains no atom coordinates")
    return records


def _validate_and_replace_coordinates(deck: str, final_structure: Any) -> tuple[str, int]:
    coord, current_rows, template_unit = _coordinate_section(deck)
    final_rows = _parse_final_structure(final_structure)
    if len(final_rows) != len(current_rows):
        raise CP2KVibrationalWorkflowError(
            f"coordinate mismatch: optimized template has {len(current_rows)} atoms, "
            f"final frame has {len(final_rows)}"
        )
    subsys = _one_section(deck, "SUBSYS")
    kinds = _kind_to_element(deck, subsys)
    new_lines: list[str] = []
    seen_atom = 0
    for line in coord.group("body").splitlines(keepends=True):
        content = line.split("!", 1)[0].strip()
        if not content:
            new_lines.append(line)
            continue
        fields = content.split()
        if fields[0].upper() == "UNIT":
            new_lines.append(line)
            continue
        if len(fields) >= 4 and all(_FLOAT_TOKEN.fullmatch(token) for token in fields[1:4]):
            old_label = current_rows[seen_atom][0]
            final_label, xyz_angstrom = final_rows[seen_atom]
            expected_element = kinds[old_label] if old_label in kinds else _normalize_element(old_label)
            if final_label is not None and final_label != expected_element:
                raise CP2KVibrationalWorkflowError(
                    f"coordinate mismatch at atom {seen_atom}: template element "
                    f"{expected_element}, final-frame element {final_label}"
                )
            factor = 1.0 if template_unit == "ANGSTROM" else 1.0 / _BOHR_ANGSTROM
            xyz = tuple(component * factor for component in xyz_angstrom)
            indent = re.match(r"^[ \t]*", line).group(0)
            ending = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
            new_lines.append(
                f"{indent}{old_label:<6s} {xyz[0]: .12f} {xyz[1]: .12f} {xyz[2]: .12f}{ending}"
            )
            seen_atom += 1
        else:
            new_lines.append(line)
    if seen_atom != len(current_rows):
        raise CP2KVibrationalWorkflowError("coordinate replacement did not consume the complete template geometry")
    return _replace_section_body(deck, coord, "".join(new_lines)), len(current_rows)


def _ast_mutable_section(tree: dict[str, Any], path: str) -> dict[str, Any]:
    node = tree
    for name in path.split("."):
        key = next((candidate for candidate in node if str(candidate).casefold().lstrip("+") == name.casefold()), None)
        if key is None:
            node[name.casefold()] = {}
            key = name.casefold()
        value = node[key]
        if isinstance(value, list):
            if len(value) != 1 or not isinstance(value[0], dict):
                raise CP2KVibrationalWorkflowError(f"ambiguous CP2K AST section {path!r}")
            value = value[0]
        if not isinstance(value, dict):
            raise CP2KVibrationalWorkflowError(f"CP2K AST path {path!r} collides with a keyword")
        node = value
    return node


def _validated_coordinate_tree(
    deck: str, final_structure: Any
) -> tuple[dict[str, Any], int]:
    """Validate final geometry and replace COORD rows in a parsed AST."""
    _coord_match, current_rows, template_unit = _coordinate_section(deck)
    final_rows = _parse_final_structure(final_structure)
    if len(final_rows) != len(current_rows):
        raise CP2KVibrationalWorkflowError(
            f"coordinate mismatch: optimized template has {len(current_rows)} atoms, "
            f"final frame has {len(final_rows)}"
        )
    subsys = _one_section(deck, "SUBSYS")
    kinds = _kind_to_element(deck, subsys)
    output_rows: list[tuple[str, str, str, str]] = []
    factor = 1.0 if template_unit == "ANGSTROM" else 1.0 / _BOHR_ANGSTROM
    for index, ((old_label, _old_xyz), (final_label, xyz_angstrom)) in enumerate(zip(current_rows, final_rows)):
        expected_element = kinds[old_label] if old_label in kinds else _normalize_element(old_label)
        if final_label is not None and final_label != expected_element:
            raise CP2KVibrationalWorkflowError(
                f"coordinate mismatch at atom {index}: template element "
                f"{expected_element}, final-frame element {final_label}"
            )
        x, y, z = (component * factor for component in xyz_angstrom)
        output_rows.append((old_label, f"{x:.12f}", f"{y:.12f}", f"{z:.12f}"))
    tree = parse_to_ast(deck)
    coord = _ast_mutable_section(tree, "force_eval.subsys.coord")
    coord["*"] = output_rows
    remove_section(tree, "center_coordinates")
    return tree, len(current_rows)


def _validate_active_indices(atom_count: int, indices: Sequence[int] | None) -> tuple[list[int], list[int], str]:
    if indices is None:
        active = list(range(atom_count))
        return active, [], "full_hessian"
    if isinstance(indices, (str, bytes, bytearray)) or not isinstance(indices, Sequence):
        raise CP2KVibrationalWorkflowError("active_atom_indices_0based must be a sequence of integers or None")
    if len(indices) == 0:
        raise CP2KVibrationalWorkflowError("active_atom_indices_0based must not be empty")
    active: list[int] = []
    seen: set[int] = set()
    for raw in indices:
        if isinstance(raw, bool):
            raise CP2KVibrationalWorkflowError("active atom indices must be integers, not booleans")
        try:
            parsed = int(raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise CP2KVibrationalWorkflowError("active atom indices must be integers") from exc
        if str(raw).strip() != str(parsed):
            raise CP2KVibrationalWorkflowError("active atom indices must be exact integers")
        if parsed < 0 or parsed >= atom_count:
            raise CP2KVibrationalWorkflowError(
                f"active atom index {parsed} is out of bounds for {atom_count} atoms"
            )
        if parsed in seen:
            raise CP2KVibrationalWorkflowError(f"duplicate active atom index {parsed}")
        seen.add(parsed)
        active.append(parsed)
    active.sort()
    fixed = sorted(set(range(atom_count)) - seen)
    return active, fixed, "partial_hessian"


def build_cp2k_vibrational_input(
    optimized_input: str,
    final_frame_structure: Any,
    *,
    active_atom_indices_0based: Sequence[int] | None = None,
    eps_scf: float = 1.0e-6,
    dx_bohr: float = 0.01,
    nproc_rep: int | None = None,
    parallel_strategy: Mapping[str, Any] | None = None,
    temperature_k: float = 298.15,
    pressure_pa: float = 101325.0,
    wfn_binding: Mapping[str, Any] | None = None,
    local_wfn_path: str | Path | None = None,
    expected_parent_run_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build a frozen-geometry vibration input by editing one CP2K AST."""
    if not isinstance(optimized_input, str) or not optimized_input.strip():
        raise CP2KVibrationalWorkflowError("optimized_input must be a non-empty CP2K input string")
    global_block = _one_section(optimized_input, "GLOBAL")
    run_type = _direct_value(global_block.group("body"), global_block.group("indent"), "RUN_TYPE")
    if (run_type or "").upper() not in {"GEO_OPT", "VIBRATIONAL_ANALYSIS"}:
        raise CP2KVibrationalWorkflowError(
            "optimized input must declare GLOBAL/RUN_TYPE GEO_OPT or VIBRATIONAL_ANALYSIS"
        )

    tree, atom_count = _validated_coordinate_tree(optimized_input, final_frame_structure)
    active, fixed, mode = _validate_active_indices(atom_count, active_atom_indices_0based)

    # Preserve the tighter of the template and requested EPS_SCF values.
    dft = _ast_mutable_section(tree, "force_eval.dft")
    scf = _ast_mutable_section(tree, "force_eval.dft.scf")
    def ast_direct(section: Mapping[str, Any], name: str) -> str | None:
        key = next((candidate for candidate in section if str(candidate).casefold().lstrip("+") == name.casefold()), None)
        return str(section[key]) if key is not None else None
    requested_eps = _positive_number(eps_scf, "eps_scf")
    old_eps = ast_direct(scf, "eps_scf") or ast_direct(dft, "eps_scf")
    if old_eps is not None:
        try:
            old_value = _positive_number(str(old_eps).split()[0], "template EPS_SCF")
        except (IndexError, CP2KVibrationalWorkflowError):
            old_value = requested_eps
        selected_eps = min(old_value, requested_eps)
    else:
        selected_eps = requested_eps
    scf["eps_scf"] = selected_eps
    dft_eps_key = next((candidate for candidate in dft if str(candidate).casefold().lstrip("+") == "eps_scf"), None)
    if dft_eps_key is not None:
        del dft[dft_eps_key]
    outer_key = next((candidate for candidate in scf if str(candidate).casefold().lstrip("+") == "outer_scf"), None)
    if outer_key is not None:
        outer = scf[outer_key]
        if isinstance(outer, list):
            if len(outer) != 1 or not isinstance(outer[0], dict):
                raise CP2KVibrationalWorkflowError("multiple &SCF/&OUTER_SCF sections are ambiguous")
            outer = outer[0]
        if not isinstance(outer, dict):
            raise CP2KVibrationalWorkflowError("SCF/OUTER_SCF is not a section")
        outer["eps_scf"] = selected_eps

    # Resolve NPROC_REP against explicit caller/resource strategy before tree
    # construction; replica_groups never divides the job-wide MPI allocation.
    vib_original = _section_matches(optimized_input, "VIBRATIONAL_ANALYSIS")
    if len(vib_original) > 1:
        raise CP2KVibrationalWorkflowError("duplicate &VIBRATIONAL_ANALYSIS sections are ambiguous")
    retained_nproc: int | None = None
    if vib_original:
        old = _direct_value(vib_original[0].group("body"), vib_original[0].group("indent"), "NPROC_REP")
        if old is not None:
            try:
                retained_nproc = _strict_integer(old, "template NPROC_REP")
            except CP2KVibrationalWorkflowError:
                retained_nproc = None

    strategy_nproc: int | None = None
    strategy_nproc_source: str | None = None
    if parallel_strategy is not None:
        if not isinstance(parallel_strategy, Mapping):
            raise CP2KVibrationalWorkflowError("parallel_strategy must be a mapping")
        raw_strategy_nproc = parallel_strategy.get("nproc_rep")
        if raw_strategy_nproc is not None:
            strategy_nproc = _strict_integer(raw_strategy_nproc, "parallel_strategy.nproc_rep")
            strategy_nproc_source = "parallel_strategy.nproc_rep"
        else:
            total_ranks = parallel_strategy.get("total_mpi_ranks")
            mpi_ranks = parallel_strategy.get("mpi_ranks")
            if total_ranks is not None and mpi_ranks is not None:
                total_value = _strict_integer(total_ranks, "parallel_strategy.total_mpi_ranks")
                mpi_value = _strict_integer(mpi_ranks, "parallel_strategy.mpi_ranks")
                if total_value != mpi_value:
                    raise CP2KVibrationalWorkflowError(
                        "parallel_strategy.total_mpi_ranks and mpi_ranks disagree"
                    )
                strategy_nproc, strategy_nproc_source = total_value, "parallel_strategy.total_mpi_ranks"
            elif total_ranks is not None:
                strategy_nproc = _strict_integer(total_ranks, "parallel_strategy.total_mpi_ranks")
                strategy_nproc_source = "parallel_strategy.total_mpi_ranks"
            elif mpi_ranks is not None:
                strategy_nproc = _strict_integer(mpi_ranks, "parallel_strategy.mpi_ranks")
                strategy_nproc_source = "parallel_strategy.mpi_ranks"
            if parallel_strategy.get("replica_groups") is not None:
                _strict_integer(parallel_strategy["replica_groups"], "parallel_strategy.replica_groups")

    if nproc_rep is not None:
        selected_nproc = _strict_integer(nproc_rep, "nproc_rep")
        nproc_source = "explicit"
    elif strategy_nproc is not None:
        selected_nproc = strategy_nproc
        nproc_source = strategy_nproc_source or "parallel_strategy"
    elif retained_nproc is not None:
        selected_nproc = retained_nproc
        nproc_source = "template_vibrational_analysis"
    else:
        selected_nproc, nproc_source = 1, "single_replica_default"

    dx_value = _positive_number(dx_bohr, "dx_bohr")
    temp_value = _positive_number(temperature_k, "temperature_k")
    pressure_value = _positive_number(pressure_pa, "pressure_pa")

    # Reparse canonical snippets to let cp2k-input-tools supply the exact typed
    # representation of unit-bearing fields; merge those parsed nodes in-tree.
    vib_fragment = (
        "&GLOBAL\n  RUN_TYPE ENERGY\n&END GLOBAL\n"
        "&VIBRATIONAL_ANALYSIS\n"
        f"  DX [bohr] {dx_value:.8g}\n"
        f"  NPROC_REP {selected_nproc}\n"
        "  INTENSITIES F\n"
        "  THERMOCHEMISTRY T\n"
        f"  TC_TEMPERATURE [K] {temp_value:.8g}\n"
        f"  TC_PRESSURE [Pa] {pressure_value:.8g}\n"
        "&END VIBRATIONAL_ANALYSIS\n"
    )
    vib_tree = parse_to_ast(vib_fragment)
    vib_key = next((key for key in vib_tree if str(key).casefold().lstrip("+") == "vibrational_analysis"), None)
    if vib_key is None:
        raise CP2KVibrationalWorkflowError("cp2k-input-tools did not parse VIBRATIONAL_ANALYSIS section")
    remove_section(tree, "motion")
    remove_section(tree, "vibrational_analysis")
    tree[vib_key] = vib_tree[vib_key]

    if fixed:
        fixed_list = " ".join(str(index + 1) for index in fixed)
        motion_fragment = (
            "&GLOBAL\n  RUN_TYPE ENERGY\n&END GLOBAL\n"
            "&MOTION\n"
            "  &CONSTRAINT\n"
            "    &FIXED_ATOMS\n"
            f"      LIST {fixed_list}\n"
            "      COMPONENTS_TO_FIX XYZ\n"
            "    &END FIXED_ATOMS\n"
            "  &END CONSTRAINT\n"
            "&END MOTION\n"
        )
        motion_tree = parse_to_ast(motion_fragment)
        motion_key = next((key for key in motion_tree if str(key).casefold().lstrip("+") == "motion"), None)
        if motion_key is None:
            raise CP2KVibrationalWorkflowError("cp2k-input-tools did not parse fixed-atom MOTION section")
        tree[motion_key] = motion_tree[motion_key]
    global_node = _ast_mutable_section(tree, "global")
    global_node["run_type"] = "VIBRATIONAL_ANALYSIS"

    try:
        deck = serialize_ast(tree)
    except Exception as exc:
        raise CP2KVibrationalWorkflowError(
            f"vibrational AST serialization failed: {type(exc).__name__}: {exc}"
        ) from exc

    binding_receipt: dict[str, Any] = {
        "contract": "EXPLICIT_PARENT_ARTIFACT_BINDING",
        "bindings": [],
        "bound_sections": [],
        "parent_binding_sha256": [],
    }
    if wfn_binding is not None:
        local_paths = {"wfn": local_wfn_path} if local_wfn_path is not None else None
        try:
            deck, binding_receipt = bind_restart_artifacts(
                deck,
                wfn_binding=wfn_binding,
                local_paths=local_paths,
                expected_parent_run_id=expected_parent_run_id,
            )
            # Normalize the restart-bound result through the same AST emitter.
            deck = serialize_ast(parse_to_ast(deck))
        except Exception as exc:
            raise CP2KVibrationalWorkflowError(f"unable to bind verified WFN restart artifact: {exc}") from exc

    syntax = validate_cp2k_deck_syntax(deck, strict=True)
    if syntax.get("status") != "PASS":
        detail = "; ".join(syntax.get("errors") or [str(syntax.get("status"))])
        raise CP2KVibrationalWorkflowError(
            "final CP2K vibrational deck failed strict XML-schema AST/cp2klint validation: " + detail
        )
    receipt = {
        "mode": mode,
        "active_atom_count": len(active),
        "fixed_atom_count": len(fixed),
        "active_atoms_0based": active,
        "fixed_atoms_1based": [index + 1 for index in fixed],
        "expected_force_evaluations": 2 * 3 * len(active) + 1,
        "atom_count": atom_count,
        "eps_scf": selected_eps,
        "dx_bohr": dx_value,
        "nproc_rep": selected_nproc,
        "nproc_rep_source": nproc_source,
        "temperature_k": temp_value,
        "pressure_pa": pressure_value,
        "restart_binding": binding_receipt,
    }
    return deck, receipt


def _source_text_and_digest(
    output: str | Path,
    source_path: str | Path | None = None,
) -> tuple[str, str]:
    path = Path(source_path) if source_path is not None else (output if isinstance(output, Path) else None)
    if path is None and isinstance(output, str) and "\n" not in output and "\r" not in output:
        try:
            candidate = Path(output)
            if candidate.is_file():
                path = candidate
        except OSError:
            path = None
    if path is not None:
        try:
            raw = path.read_bytes()
            text = raw.decode("utf-8")
        except (OSError, UnicodeError) as exc:
            raise CP2KVibrationalWorkflowError("CP2K vibrational output file cannot be read as UTF-8") from exc
    elif isinstance(output, str):
        text = output
        raw = text.encode("utf-8")
    else:
        raise CP2KVibrationalWorkflowError("output must be CP2K output text or a filesystem path")
    return text, hashlib.sha256(raw).hexdigest()


def parse_cp2k_vibrational_output(
    output: str | Path,
    *,
    source_path: str | Path | None = None,
    significant_imaginary_threshold_cm1: float = -50.0,
) -> dict[str, Any]:
    """Parse native CP2K VIB| Frequency (cm^-1) records and retain output provenance."""
    text, digest = _source_text_and_digest(output, source_path)
    threshold = _finite_number(
        significant_imaginary_threshold_cm1, "significant_imaginary_threshold_cm1"
    )
    if threshold >= 0:
        raise CP2KVibrationalWorkflowError("significant_imaginary_threshold_cm1 must be negative")
    frequencies: list[float] = []
    for line in text.splitlines():
        match = _VIBRATION_LINE.search(line)
        if not match:
            continue
        remainder = line[match.end():]
        if "=" in remainder:
            remainder = remainder.split("=", 1)[1]
        else:
            remainder = re.sub(r"^\s*\[\s*\d+\s*\]\s*", "", remainder)
            remainder = re.sub(r"^\s*\d+\s*[:=]\s*", "", remainder)
        tokens = _FLOAT_FIND.findall(remainder)
        if not tokens:
            continue
        for token in tokens:
            frequencies.append(_finite_number(token, "vibrational frequency"))
    if not frequencies:
        raise CP2KVibrationalWorkflowError(
            "no native CP2K VIB| Frequency (cm^-1) records were found"
        )
    imaginary = [value for value in frequencies if value < 0]
    significant = [value for value in imaginary if value <= threshold]
    return {
        "frequencies_cm1": frequencies,
        "frequency_count": len(frequencies),
        "imaginary_frequencies_cm1": imaginary,
        "imaginary_modes_count": len(imaginary),
        "significant_imaginary_threshold_cm1": threshold,
        "has_significant_imaginary_mode": bool(significant),
        "significant_imaginary_frequencies_cm1": significant,
        "source_sha256": digest,
    }


def _vibrational_terms(
    frequencies_cm1: Sequence[float],
    temperature_k: float,
) -> dict[str, float]:
    k_b = _BOLTZMANN_J_K
    h = _PLANCK_J_S
    c_cm = _SPEED_OF_LIGHT_M_S * 100.0
    zpe_j = 0.0
    thermal_h_j = 0.0
    entropy_j_k = 0.0
    for frequency in frequencies_cm1:
        quantum_j = h * c_cm * frequency
        zpe_j += 0.5 * quantum_j
        x = quantum_j / (k_b * temperature_k)
        if x == 0.0:
            thermal_h_j += k_b * temperature_k
            entropy_j_k = math.inf
            continue
        if x < 700.0:
            occupation = 1.0 / math.expm1(x)
            thermal_h_j += quantum_j * occupation
            entropy_j_k += k_b * (x * occupation - math.log(-math.expm1(-x)))
        else:
            thermal_h_j += 0.0
    return {
        "zpe_j": zpe_j,
        "delta_h_vib_j": thermal_h_j,
        "s_vib_j_k": entropy_j_k,
    }


def _gas_phase_terms(
    temperature_k: float,
    pressure_pa: float,
    molecular_mass_amu: float | None,
    principal_moments_amu_angstrom2: Sequence[float] | None,
    is_linear: bool | None,
    rotational_symmetry_number: int,
) -> dict[str, float]:
    if molecular_mass_amu is None:
        raise CP2KVibrationalWorkflowError(
            "gas_phase thermochemistry requires molecular_mass_amu for translational entropy"
        )
    mass = _positive_number(molecular_mass_amu, "molecular_mass_amu") * _AMU_KG
    if principal_moments_amu_angstrom2 is None or len(principal_moments_amu_angstrom2) != 3:
        raise CP2KVibrationalWorkflowError(
            "gas_phase thermochemistry requires three principal_moments_amu_angstrom2"
        )
    raw_moments = [_finite_number(value, "principal moment of inertia") for value in principal_moments_amu_angstrom2]
    if any(value < 0 for value in raw_moments) or not any(value > 0 for value in raw_moments):
        raise CP2KVibrationalWorkflowError("principal moments must be non-negative with at least one positive value")
    if is_linear is False and any(value <= 0 for value in raw_moments):
        raise CP2KVibrationalWorkflowError("non-linear gas_phase geometry requires three positive principal moments")
    moments = [value * _AMU_KG * (_ANGSTROM_M ** 2) for value in raw_moments]
    if is_linear is None:
        is_linear = min(moments) <= max(moments) * 1.0e-6
    sigma = _strict_integer(rotational_symmetry_number, "rotational_symmetry_number")
    k_b = _BOLTZMANN_J_K
    h = _PLANCK_J_S
    t = temperature_k
    q_translation = ((2.0 * math.pi * mass * k_b * t) / (h * h)) ** 1.5 * (k_b * t / pressure_pa)
    s_translation = k_b * (math.log(q_translation) + 2.5)
    h_translation = 2.5 * k_b * t

    if is_linear:
        inertia = max(moments)
        theta_rotation = h * h / (8.0 * math.pi * math.pi * inertia * k_b)
        q_rotation = t / (sigma * theta_rotation)
        s_rotation = k_b * (math.log(q_rotation) + 1.0)
        h_rotation = k_b * t
    else:
        theta = [h * h / (8.0 * math.pi * math.pi * moment * k_b) for moment in moments]
        q_rotation = (
            math.sqrt(math.pi) * (t ** 1.5)
            / (sigma * math.sqrt(theta[0] * theta[1] * theta[2]))
        )
        s_rotation = k_b * (math.log(q_rotation) + 1.5)
        h_rotation = 1.5 * k_b * t
    return {
        "delta_h_translation_j": h_translation,
        "delta_h_rotation_j": h_rotation,
        "s_translation_j_k": s_translation,
        "s_rotation_j_k": s_rotation,
    }


def _energy_units(value_j: float | None) -> dict[str, float | None]:
    if value_j is None:
        return {"ev": None, "hartree": None}
    return {"ev": value_j / _ELEMENTARY_CHARGE_C, "hartree": value_j / _HARTREE_J}


def _thermochemistry_summary(
    vibrational_frequencies: Sequence[float],
    temperature_k: float,
    gas_terms: Mapping[str, float] | None,
) -> dict[str, Any]:
    vibrational = _vibrational_terms(vibrational_frequencies, temperature_k)
    h_translation = float(gas_terms.get("delta_h_translation_j", 0.0)) if gas_terms else 0.0
    h_rotation = float(gas_terms.get("delta_h_rotation_j", 0.0)) if gas_terms else 0.0
    s_translation = float(gas_terms.get("s_translation_j_k", 0.0)) if gas_terms else 0.0
    s_rotation = float(gas_terms.get("s_rotation_j_k", 0.0)) if gas_terms else 0.0
    delta_h = vibrational["delta_h_vib_j"] + h_translation + h_rotation
    entropy = vibrational["s_vib_j_k"] + s_translation + s_rotation
    ts = temperature_k * entropy
    free_energy = vibrational["zpe_j"] + delta_h - ts
    entropy_molar = entropy * _AVOGADRO_MOL
    return {
        "zpe": _energy_units(vibrational["zpe_j"]),
        "delta_h_vib": _energy_units(vibrational["delta_h_vib_j"]),
        "delta_h_translation": _energy_units(h_translation),
        "delta_h_rotation": _energy_units(h_rotation),
        "delta_h_total": _energy_units(delta_h),
        "s_vib_j_mol_k": vibrational["s_vib_j_k"] * _AVOGADRO_MOL,
        "s_translation_j_mol_k": s_translation * _AVOGADRO_MOL,
        "s_rotation_j_mol_k": s_rotation * _AVOGADRO_MOL,
        "s_total_j_mol_k": entropy_molar,
        "ts_vib": _energy_units(temperature_k * vibrational["s_vib_j_k"]),
        "ts_total": _energy_units(ts),
        "g_corr": _energy_units(free_energy),
    }


def _csv_for_modes(
    frequencies: Sequence[float],
    included_indices: set[int],
    external_indices: set[int],
    corrected: Mapping[int, float],
    threshold: float,
    cutoff: float,
) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow([
        "mode_index_1based", "frequency_cm1", "mode_class", "is_imaginary",
        "is_significant_imaginary", "quasi_harmonic_frequency_cm1", "low_frequency_cutoff_applied",
    ])
    for index, frequency in enumerate(frequencies):
        mode_class = "external_translation_rotation" if index in external_indices else (
            "vibration" if index in included_indices else "imaginary_excluded"
        )
        quasi = corrected.get(index)
        writer.writerow([
            index + 1,
            format(float(frequency), ".12g"),
            mode_class,
            str(frequency < 0).lower(),
            str(frequency < 0 and frequency <= threshold).lower(),
            "" if quasi is None else format(quasi, ".12g"),
            str(quasi is not None and quasi != frequency and 0 <= frequency < cutoff).lower(),
        ])
    return buffer.getvalue()


def compute_harmonic_thermochemistry(
    frequencies_cm1: Sequence[float] | Mapping[str, Any],
    *,
    system_type: str = "adsorbate",
    temperature_k: float = 298.15,
    low_frequency_cutoff_cm1: float = 50.0,
    significant_imaginary_threshold_cm1: float = -50.0,
    active_atom_count: int | None = None,
    atom_count: int | None = None,
    is_linear: bool | None = None,
    molecular_mass_amu: float | None = None,
    principal_moments_amu_angstrom2: Sequence[float] | None = None,
    rotational_symmetry_number: int = 1,
    pressure_pa: float = 101325.0,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Compute harmonic and low-frequency quasi-harmonic thermochemistry.

    adsorbate: every supplied 3*N_active mode is treated as a restricted vibration.
    gas_phase: the five (linear) or six (non-linear) lowest-|frequency| rigid-body
    modes are removed; mass and three principal moments are required for ideal-gas
    translational/rotational H and S. Imaginary modes are diagnostics, not blockers.
    """
    source: Mapping[str, Any] = frequencies_cm1 if isinstance(frequencies_cm1, Mapping) else {}
    raw_frequencies = source.get("frequencies_cm1", []) if source else frequencies_cm1
    if not isinstance(raw_frequencies, Sequence) or isinstance(raw_frequencies, (str, bytes, bytearray)):
        raise CP2KVibrationalWorkflowError("frequencies_cm1 must be a sequence of finite numbers")
    frequencies = [_finite_number(value, "frequency") for value in raw_frequencies]
    if not frequencies:
        raise CP2KVibrationalWorkflowError("at least one vibrational frequency is required")
    system = str(system_type).strip().lower()
    if system not in {"gas_phase", "adsorbate"}:
        raise CP2KVibrationalWorkflowError("system_type must be 'gas_phase' or 'adsorbate'")
    temperature = _positive_number(temperature_k, "temperature_k")
    cutoff = _positive_number(low_frequency_cutoff_cm1, "low_frequency_cutoff_cm1")
    threshold = _finite_number(
        significant_imaginary_threshold_cm1, "significant_imaginary_threshold_cm1"
    )
    if threshold >= 0:
        raise CP2KVibrationalWorkflowError("significant_imaginary_threshold_cm1 must be negative")
    pressure = _positive_number(pressure_pa, "pressure_pa")
    imaginary_indices = {index for index, value in enumerate(frequencies) if value < 0}
    imaginary = [frequencies[index] for index in sorted(imaginary_indices)]
    significant = [value for value in imaginary if value <= threshold]
    external_indices: set[int] = set()
    gas_terms: dict[str, float] | None = None
    cp2k_tr_modes_pre_projected = False

    if system == "adsorbate":
        if active_atom_count is not None:
            active_count = _strict_integer(active_atom_count, "active_atom_count")
            if len(frequencies) != 3 * active_count:
                raise CP2KVibrationalWorkflowError(
                    f"adsorbate mode count mismatch: expected {3 * active_count}, received {len(frequencies)}"
                )
    else:
        if atom_count is None:
            if len(frequencies) % 3:
                raise CP2KVibrationalWorkflowError(
                    "gas_phase atom_count is required when CP2K has already projected translation/rotation modes"
                )
            atom_count = len(frequencies) // 3
        atom_count_value = _strict_integer(atom_count, "atom_count", minimum=2)
        linear = is_linear
        if linear is None:
            if principal_moments_amu_angstrom2 is None or len(principal_moments_amu_angstrom2) != 3:
                raise CP2KVibrationalWorkflowError(
                    "gas_phase mode classification requires is_linear or three principal moments"
                )
            moments = [_finite_number(v, "principal moment") for v in principal_moments_amu_angstrom2]
            if any(value < 0 for value in moments) or not any(value > 0 for value in moments):
                raise CP2KVibrationalWorkflowError("principal moments must be non-negative with at least one positive value")
            linear = min(moments) <= max(moments) * 1.0e-6
        if not isinstance(linear, bool):
            raise CP2KVibrationalWorkflowError("is_linear must be a boolean when supplied")
        rigid_count = 5 if linear else 6
        full_mode_count = 3 * atom_count_value
        projected_mode_count = full_mode_count - rigid_count
        if len(frequencies) == full_mode_count:
            external_indices = set(
                sorted(range(len(frequencies)), key=lambda idx: abs(frequencies[idx]))[:rigid_count]
            )
        elif len(frequencies) == projected_mode_count:
            cp2k_tr_modes_pre_projected = True
        else:
            raise CP2KVibrationalWorkflowError(
                "gas_phase mode count mismatch: expected either "
                f"3*N={full_mode_count} full modes or 3*N-{rigid_count}="
                f"{projected_mode_count} pre-projected vibrational modes, received {len(frequencies)}"
            )
        gas_terms = _gas_phase_terms(
            temperature,
            pressure,
            molecular_mass_amu,
            principal_moments_amu_angstrom2,
            linear,
            rotational_symmetry_number,
        )

    included_indices = set(range(len(frequencies))) - imaginary_indices - external_indices
    zero_indices = {index for index in included_indices if frequencies[index] == 0.0}
    corrected_by_index = {
        index: max(frequencies[index], cutoff) for index in included_indices
    }
    if included_indices:
        untruncated_positive = [frequencies[index] for index in sorted(included_indices)]
        corrected_positive = [corrected_by_index[index] for index in sorted(included_indices)]
        harmonic = _thermochemistry_summary(untruncated_positive, temperature, gas_terms)
        quasi_harmonic = _thermochemistry_summary(corrected_positive, temperature, gas_terms)
        thermo_status = "available"
    else:
        # Imaginary-only spectra are diagnostics, not a workflow-blocking error.
        # Keep independently defined ideal-gas translation/rotation terms, but
        # mark total vibrational/free-energy corrections unavailable rather than
        # reporting a misleading zero-vibration free energy.
        unit_none = {"ev": None, "hartree": None}
        trans_h = float(gas_terms.get("delta_h_translation_j", 0.0)) if gas_terms else 0.0
        rot_h = float(gas_terms.get("delta_h_rotation_j", 0.0)) if gas_terms else 0.0
        trans_s = float(gas_terms.get("s_translation_j_k", 0.0)) if gas_terms else 0.0
        rot_s = float(gas_terms.get("s_rotation_j_k", 0.0)) if gas_terms else 0.0
        harmonic = {
            "zpe": unit_none,
            "delta_h_vib": unit_none,
            "delta_h_translation": _energy_units(trans_h),
            "delta_h_rotation": _energy_units(rot_h),
            "delta_h_total": unit_none,
            "s_vib_j_mol_k": None,
            "s_translation_j_mol_k": trans_s * _AVOGADRO_MOL,
            "s_rotation_j_mol_k": rot_s * _AVOGADRO_MOL,
            "s_total_j_mol_k": None,
            "ts_vib": unit_none,
            "ts_total": unit_none,
            "g_corr": unit_none,
        }
        quasi_harmonic = dict(harmonic)
        thermo_status = "unavailable_no_positive_vibrational_modes"

    # An exact zero mode has a divergent untruncated entropy; retain finite ZPE/H
    # where defined and expose the pure-harmonic G/TS as unavailable rather than NaN.
    if zero_indices:
        harmonic["ts_vib"] = {"ev": None, "hartree": None}
        harmonic["ts_total"] = {"ev": None, "hartree": None}
        harmonic["g_corr"] = {"ev": None, "hartree": None}
        harmonic["s_vib_j_mol_k"] = None
        harmonic["s_total_j_mol_k"] = None

    source_sha = source.get("source_sha256") if source else None
    if source_sha is not None and not _SHA256_RE.fullmatch(str(source_sha)):
        raise CP2KVibrationalWorkflowError("source_sha256 must be a lowercase 64-character SHA-256 digest")
    report = {
        "schema_version": "cp2k_vibrational_thermochemistry.v1.0.0",
        "system_type": system,
        "temperature_k": temperature,
        "pressure_pa": pressure if system == "gas_phase" else None,
        "low_frequency_cutoff_cm1": cutoff,
        "significant_imaginary_threshold_cm1": threshold,
        "frequencies_cm1": frequencies,
        "frequency_count": len(frequencies),
        "imaginary_frequencies_cm1": imaginary,
        "imaginary_modes_count": len(imaginary),
        "has_significant_imaginary_mode": bool(significant),
        "significant_imaginary_frequencies_cm1": significant,
        "external_translation_rotation_frequencies_cm1": [
            frequencies[index] for index in sorted(external_indices)
        ],
        "cp2k_tr_modes_pre_projected": cp2k_tr_modes_pre_projected,
        "vibrational_mode_count": len(included_indices),
        "thermochemistry_status": thermo_status,
        "low_frequency_modes_count": sum(
            1 for index in included_indices if 0 <= frequencies[index] < cutoff
        ),
        "zero_frequency_modes_count": len(zero_indices),
        "source_sha256": source_sha,
        "thermochemistry": {
            "harmonic_untruncated": harmonic,
            "quasi_harmonic_cutoff": quasi_harmonic,
        },
    }
    report["zpe_ev"] = quasi_harmonic["zpe"]["ev"]
    report["zpe_hartree"] = quasi_harmonic["zpe"]["hartree"]
    report["delta_h_ev"] = quasi_harmonic["delta_h_total"]["ev"]
    report["delta_h_hartree"] = quasi_harmonic["delta_h_total"]["hartree"]
    report["ts_ev"] = quasi_harmonic["ts_total"]["ev"]
    report["ts_hartree"] = quasi_harmonic["ts_total"]["hartree"]
    report["g_corr_ev"] = quasi_harmonic["g_corr"]["ev"]
    report["g_corr_hartree"] = quasi_harmonic["g_corr"]["hartree"]

    csv_text = _csv_for_modes(
        frequencies,
        included_indices,
        external_indices,
        corrected_by_index,
        threshold,
        cutoff,
    )
    json_text = json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    report["vibrational_thermochemistry_json"] = json_text
    report["vibrational_modes_csv"] = csv_text
    if output_dir is not None:
        directory = Path(output_dir)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "vibrational_thermochemistry.json").write_text(json_text, encoding="utf-8", newline="\n")
        (directory / "vibrational_modes.csv").write_text(csv_text, encoding="utf-8", newline="\n")
        report["output_files"] = {
            "vibrational_thermochemistry_json": "vibrational_thermochemistry.json",
            "vibrational_modes_csv": "vibrational_modes.csv",
        }
    return report


__all__ = [
    "CP2KVibrationalWorkflowError",
    "build_cp2k_vibrational_input",
    "parse_cp2k_vibrational_output",
    "compute_harmonic_thermochemistry",
]
