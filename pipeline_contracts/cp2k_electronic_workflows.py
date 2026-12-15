"""Generic CP2K electronic-property and frozen-fragment single-point workflows."""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from .cp2k_ast_guard import validate_cp2k_deck_syntax
from .cp2k_ast_builder import parse_to_ast, upsert_keyword, remove_section, serialize_ast
from .cp2k_input_policy import (
    CP2KInputPolicyError,
    apply_cp2k_electronic_properties_policy,
    bind_restart_artifacts,
)

ELECTRONIC_PROPERTIES_HANDOFF_SCHEMA_VERSION = "electronic_properties_handoff.v1.0.0"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?$")


class CP2KElectronicWorkflowError(CP2KInputPolicyError):
    """Raised when a frozen electronic-property workflow is unsafe or incomplete."""


def _require_cp2k_ast(deck: str, label: str) -> None:
    result = validate_cp2k_deck_syntax(deck, strict=True)
    if result.get("status") != "PASS":
        detail = "; ".join(result.get("errors") or [str(result.get("status"))])
        raise CP2KElectronicWorkflowError(
            f"{label} failed strict CP2K XML-schema AST/cp2klint validation: {detail}"
        )


def _ast_section(tree: Mapping[str, Any], name: str) -> Mapping[str, Any] | None:
    wanted = name.casefold().lstrip("+")
    matches = [value for key, value in tree.items() if str(key).casefold().lstrip("+") == wanted]
    if len(matches) > 1:
        raise CP2KElectronicWorkflowError(f"ambiguous CP2K AST section {name!r}")
    if not matches:
        return None
    value = matches[0]
    if isinstance(value, list):
        if len(value) != 1 or not isinstance(value[0], Mapping):
            raise CP2KElectronicWorkflowError(f"repeated CP2K AST section {name!r} is ambiguous")
        value = value[0]
    if not isinstance(value, Mapping):
        raise CP2KElectronicWorkflowError(f"CP2K AST node {name!r} is not a section")
    return value


def _ast_mutable_section(tree: dict[str, Any], path: str) -> dict[str, Any]:
    node: dict[str, Any] = tree
    for name in path.split("."):
        key = next((candidate for candidate in node if str(candidate).casefold().lstrip("+") == name.casefold()), None)
        if key is None:
            node[name.casefold()] = {}
            key = name.casefold()
        value = node[key]
        if isinstance(value, list):
            if len(value) != 1 or not isinstance(value[0], dict):
                raise CP2KElectronicWorkflowError(f"ambiguous CP2K AST section {path!r}")
            value = value[0]
        if not isinstance(value, dict):
            raise CP2KElectronicWorkflowError(f"CP2K AST path {path!r} collides with a keyword")
        node = value
    return node


def _serialize_workflow_ast(tree: Mapping[str, Any], label: str) -> str:
    try:
        rendered = serialize_ast(tree)
    except Exception as exc:
        raise CP2KElectronicWorkflowError(f"{label} AST serialization failed: {type(exc).__name__}: {exc}") from exc
    return rendered


def _section_matches(text: str, name: str) -> list[re.Match[str]]:
    pattern = re.compile(
        rf"(?ims)^(?P<indent>[ \t]*)&{re.escape(name)}\b[^\r\n]*\r?\n"
        rf"(?P<body>.*?)^[ \t]*&END\s+{re.escape(name)}\b[^\r\n]*(?:\r?\n|$)"
    )
    return list(pattern.finditer(text))


def _one_section(text: str, name: str) -> re.Match[str]:
    matches = _section_matches(text, name)
    if len(matches) != 1:
        raise CP2KElectronicWorkflowError(
            f"expected exactly one &{name} section, found {len(matches)}"
        )
    return matches[0]


def _child_sections(parent_body: str, parent_indent: str, name: str) -> list[re.Match[str]]:
    return [
        match for match in _section_matches(parent_body, name)
        if len(match.group("indent")) == len(parent_indent) + 2
    ]


def _direct_value(body: str, parent_indent: str, name: str) -> str | None:
    wanted_indent = parent_indent + "  "
    matches = []
    for line in body.splitlines():
        match = re.match(r"^([ \t]*)([A-Za-z_][A-Za-z0-9_]*)\s+(.+?)\s*$", line)
        if match and match.group(1) == wanted_indent and match.group(2).upper() == name.upper():
            matches.append(match.group(3).split("!", 1)[0].strip())
    if len(matches) > 1:
        raise CP2KElectronicWorkflowError(f"duplicate direct {name} keywords")
    return matches[0] if matches else None


def _remove_center_coordinates(deck: str) -> str:
    """Remove all CENTER_COORDINATES sections through the parsed input tree."""
    try:
        tree = parse_to_ast(deck)
        remove_section(tree, "center_coordinates")
        # Frozen electronic-workflow artifacts use the canonical schema name
        # even when the source deck used CP2K's accepted PSOLVER alias.
        try:
            poisson = _ast_mutable_section(tree, "force_eval.dft.poisson")
        except CP2KElectronicWorkflowError:
            poisson = None
        if poisson is not None:
            alias = next(
                (key for key in poisson if str(key).casefold().lstrip("+") == "psolver"),
                None,
            )
            canonical = next(
                (key for key in poisson if str(key).casefold().lstrip("+") == "poisson_solver"),
                None,
            )
            if alias is not None and canonical is None:
                poisson["poisson_solver"] = poisson.pop(alias)
        return _serialize_workflow_ast(tree, "CENTER_COORDINATES removal")
    except CP2KElectronicWorkflowError:
        raise
    except Exception as exc:
        raise CP2KElectronicWorkflowError(
            f"CENTER_COORDINATES AST removal failed: {type(exc).__name__}: {exc}"
        ) from exc


def _freeze_energy_deck(deck: str) -> tuple[str, dict[str, Any]]:
    if not isinstance(deck, str):
        raise CP2KElectronicWorkflowError("baseline ENERGY deck must be a string")
    global_block = _one_section(deck, "GLOBAL")
    run_type = _direct_value(global_block.group("body"), global_block.group("indent"), "RUN_TYPE")
    if (run_type or "").upper() != "ENERGY":
        raise CP2KElectronicWorkflowError("baseline deck must declare GLOBAL/RUN_TYPE ENERGY")

    dft = _one_section(deck, "DFT")
    mgrid_blocks = _child_sections(dft.group("body"), dft.group("indent"), "MGRID")
    if len(mgrid_blocks) != 1:
        raise CP2KElectronicWorkflowError("baseline ENERGY deck requires exactly one &DFT/&MGRID")
    cutoff = _direct_value(mgrid_blocks[0].group("body"), mgrid_blocks[0].group("indent"), "CUTOFF")
    cutoff_values = [
        _finite_number(token) for token in (cutoff or "").split()
        if _FLOAT_RE.fullmatch(token)
    ]
    if not cutoff_values or cutoff_values[0] <= 0:
        raise CP2KElectronicWorkflowError("baseline ENERGY deck requires a positive MGRID/CUTOFF")

    poisson_blocks = _child_sections(dft.group("body"), dft.group("indent"), "POISSON")
    if len(poisson_blocks) != 1:
        raise CP2KElectronicWorkflowError("baseline ENERGY deck requires exactly one &DFT/&POISSON")
    poisson_body = poisson_blocks[0].group("body")
    poisson_indent = poisson_blocks[0].group("indent")
    solver = (
        _direct_value(poisson_body, poisson_indent, "POISSON_SOLVER")
        or _direct_value(poisson_body, poisson_indent, "PSOLVER")
    )
    solver_token = (solver or "").split()
    if not solver_token or solver_token[0].upper() != "WAVELET":
        raise CP2KElectronicWorkflowError("frozen electronic workflows require the baseline WAVELET solver")
    if (_direct_value(poisson_body, poisson_indent, "PERIODIC") or "").upper() != "NONE":
        raise CP2KElectronicWorkflowError("frozen electronic workflows require a non-periodic WAVELET Poisson solver")

    subsys = _one_section(deck, "SUBSYS")
    cell_blocks = _child_sections(subsys.group("body"), subsys.group("indent"), "CELL")
    if len(cell_blocks) != 1:
        raise CP2KElectronicWorkflowError("baseline ENERGY deck requires exactly one &SUBSYS/&CELL")
    if (_direct_value(cell_blocks[0].group("body"), cell_blocks[0].group("indent"), "PERIODIC") or "").upper() != "NONE":
        raise CP2KElectronicWorkflowError("frozen electronic workflows require CELL/PERIODIC NONE")

    xc_blocks = _child_sections(dft.group("body"), dft.group("indent"), "XC")
    if len(xc_blocks) != 1:
        raise CP2KElectronicWorkflowError("baseline ENERGY deck requires exactly one &DFT/&XC section")
    vdw_blocks = _child_sections(xc_blocks[0].group("body"), xc_blocks[0].group("indent"), "VDW_POTENTIAL")
    if len(vdw_blocks) != 1:
        raise CP2KElectronicWorkflowError("baseline ENERGY deck requires exactly one &DFT/&XC/&VDW_POTENTIAL")
    pair_blocks = _child_sections(vdw_blocks[0].group("body"), vdw_blocks[0].group("indent"), "PAIR_POTENTIAL")
    if len(pair_blocks) != 1:
        raise CP2KElectronicWorkflowError("baseline ENERGY deck requires exactly one D3(BJ) pair-potential section")
    pair_type = _direct_value(pair_blocks[0].group("body"), pair_blocks[0].group("indent"), "TYPE")
    normalized_pair_type = re.sub(r"\s+", "", pair_type or "").upper()
    if normalized_pair_type != "DFTD3(BJ)":
        raise CP2KElectronicWorkflowError("baseline ENERGY deck must use DFTD3(BJ) in FORCE_EVAL/VDW_POTENTIAL")

    frozen = _remove_center_coordinates(deck)
    if re.search(r"(?im)^[ \t]*&CENTER_COORDINATES\b", frozen):
        raise CP2KElectronicWorkflowError(
            "ENERGY workflow baseline contains an unsupported CENTER_COORDINATES section"
        )
    cell_matrix = _parse_cell_angstrom(frozen)
    valence = _parse_valence_model(frozen)
    atoms = _parse_deck_atoms(frozen, valence["kind_to_element"])
    if not atoms:
        raise CP2KElectronicWorkflowError("baseline ENERGY deck has an empty &COORD section")
    electrons = sum(
        valence["effective_core_charges"][atom["element"]] for atom in atoms
    )
    valence["total_valence_electrons"] = electrons
    charge, multiplicity = _dft_charge_multiplicity(frozen)
    _validate_electron_state(electrons - charge, multiplicity, label="AB/neutral state")
    uks_value = (_direct_value(dft.group("body"), dft.group("indent"), "UKS") or "").upper()
    uks = uks_value in {"TRUE", "T", "ON", ".TRUE."}
    return frozen, {
        "cell_angstrom": cell_matrix,
        "poisson_solver": "WAVELET",
        "cutoff": cutoff,
        "valence_model": valence,
        "atoms": atoms,
        "charge": charge,
        "multiplicity": multiplicity,
        "uks": uks,
        "expected_valence_electrons": electrons - charge,
    }


def _finite_number(value: Any) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise CP2KElectronicWorkflowError(f"expected a finite number, received {value!r}") from exc
    if not math.isfinite(parsed):
        raise CP2KElectronicWorkflowError("non-finite numeric value is not permitted")
    return parsed


def _strict_int(value: Any, name: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool):
        raise CP2KElectronicWorkflowError(f"{name} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise CP2KElectronicWorkflowError(f"{name} must be an integer") from exc
    if str(value).strip() not in {str(parsed), f"{parsed}.0"}:
        raise CP2KElectronicWorkflowError(f"{name} must be an integer")
    if minimum is not None and parsed < minimum:
        raise CP2KElectronicWorkflowError(f"{name} must be >= {minimum}")
    return parsed


def _normalize_element(raw: Any) -> str:
    token = str(raw or "").strip()
    if not re.fullmatch(r"[A-Za-z]{1,2}", token):
        raise CP2KElectronicWorkflowError(f"cannot resolve chemical element from token {raw!r}")
    return token[0].upper() + token[1:].lower()


def _parse_valence_model(deck: str) -> dict[str, Any]:
    subsys = _one_section(deck, "SUBSYS")
    kind_blocks = _child_sections(subsys.group("body"), subsys.group("indent"), "KIND")
    if not kind_blocks:
        raise CP2KElectronicWorkflowError("GTH valence derivation requires at least one &KIND definition")
    kind_to_element: dict[str, str] = {}
    effective_core_charges: dict[str, int] = {}
    for block in kind_blocks:
        # _child_sections returns offsets relative to SUBSYS.body, so parse the
        # header from this section match rather than applying its start to deck.
        header_line = block.group(0).splitlines()[0].strip()
        header = re.match(r"&KIND\s+(\S+)", header_line, re.I)
        if not header:
            raise CP2KElectronicWorkflowError("unable to read a KIND label")
        kind_label = header.group(1)
        body = block.group("body")
        element_raw = _direct_value(body, block.group("indent"), "ELEMENT") or kind_label
        element = _normalize_element(element_raw)
        potential = _direct_value(body, block.group("indent"), "POTENTIAL")
        if not (potential or "").strip().upper().startswith("GTH-"):
            raise CP2KElectronicWorkflowError(
                f"KIND {kind_label!r} must declare a GTH pseudopotential"
            )
        q_match = re.search(r"(?:^|[-_])q(\d+)(?:$|[-_])", potential or "", re.I)
        if not q_match:
            raise CP2KElectronicWorkflowError(
                f"KIND {kind_label!r} does not declare a GTH potential with a qN core charge"
            )
        q_value = int(q_match.group(1))
        if q_value <= 0:
            raise CP2KElectronicWorkflowError("GTH qN must be positive")
        if element in effective_core_charges and effective_core_charges[element] != q_value:
            raise CP2KElectronicWorkflowError(
                f"conflicting GTH qN declarations for element {element}"
            )
        kind_to_element[kind_label] = element
        effective_core_charges[element] = q_value
    return {
        "kind_to_element": kind_to_element,
        "effective_core_charges": effective_core_charges,
        "pseudopotential_family": "GTH",
    }


def _parse_coord_lines(deck: str) -> tuple[re.Match[str], list[tuple[str, str]]]:
    subsys = _one_section(deck, "SUBSYS")
    coord_blocks = [
        match for match in _section_matches(deck, "COORD")
        if len(match.group("indent")) == len(subsys.group("indent")) + 2
    ]
    if len(coord_blocks) != 1:
        raise CP2KElectronicWorkflowError("expected exactly one &SUBSYS/&COORD section")
    lines: list[tuple[str, str]] = []
    for line in coord_blocks[0].group("body").splitlines(keepends=True):
        stripped = line.split("!", 1)[0].strip()
        if not stripped:
            continue
        fields = stripped.split()
        if fields[0].upper() == "UNIT":
            continue
        if len(fields) < 4:
            raise CP2KElectronicWorkflowError(f"malformed CP2K coordinate line: {line.strip()!r}")
        for component in fields[1:4]:
            if not _FLOAT_RE.fullmatch(component):
                raise CP2KElectronicWorkflowError(f"invalid coordinate component {component!r}")
        lines.append((fields[0], line))
    return coord_blocks[0], lines


def _parse_deck_atoms(
    deck: str, kind_to_element: Mapping[str, str]
) -> list[dict[str, Any]]:
    coord, lines = _parse_coord_lines(deck)
    header = coord.group(0).splitlines()[0]
    header_unit = re.search(r"(?i)\bUNIT\s+(\S+)", header)
    unit = (
        header_unit.group(1) if header_unit
        else _direct_value(coord.group("body"), coord.group("indent"), "UNIT") or "ANGSTROM"
    ).upper()
    if unit in {"ANGSTROM", "ANGSTROMS", "A"}:
        coordinate_factor = 1.0
    elif unit in {"BOHR", "A.U.", "AU"}:
        coordinate_factor = 0.529177210903
    else:
        raise CP2KElectronicWorkflowError(f"unsupported CP2K coordinate unit {unit!r}")
    atoms: list[dict[str, Any]] = []
    for kind, line in lines:
        fields = line.split("!", 1)[0].split()
        element = kind_to_element.get(kind)
        if element is None:
            element = _normalize_element(kind)
        coordinates = tuple(
            _finite_number(value) * coordinate_factor for value in fields[1:4]
        )
        atoms.append({
            "kind": kind,
            "element": element,
            "coordinates": coordinates,
            "line": line,
        })
    return atoms


def _parse_cell_angstrom(deck: str) -> list[list[float]]:
    subsys = _one_section(deck, "SUBSYS")
    blocks = _child_sections(subsys.group("body"), subsys.group("indent"), "CELL")
    if len(blocks) != 1:
        raise CP2KElectronicWorkflowError("frozen ENERGY deck requires exactly one &SUBSYS/&CELL")
    body = blocks[0].group("body")
    indent = blocks[0].group("indent")
    unit = (_direct_value(body, indent, "UNIT") or "ANGSTROM").upper()
    factor = 0.529177210903 if unit.startswith("BOHR") else 1.0
    abc = _direct_value(body, indent, "ABC")
    if abc is not None:
        values = [_finite_number(item) for item in abc.split()]
        if len(values) != 3:
            raise CP2KElectronicWorkflowError("CELL/ABC must have exactly three components")
        matrix = [
            [values[0], 0.0, 0.0],
            [0.0, values[1], 0.0],
            [0.0, 0.0, values[2]],
        ]
    else:
        matrix = []
        for key in ("A", "B", "C"):
            vector = _direct_value(body, indent, key)
            if vector is None:
                raise CP2KElectronicWorkflowError("CELL must declare ABC or all three A/B/C vectors")
            values = [_finite_number(item) for item in vector.split()]
            if len(values) != 3:
                raise CP2KElectronicWorkflowError(f"CELL/{key} must have exactly three components")
            matrix.append(values)
    matrix = [[value * factor for value in row] for row in matrix]
    determinant = (
        matrix[0][0] * (matrix[1][1] * matrix[2][2] - matrix[1][2] * matrix[2][1])
        - matrix[0][1] * (matrix[1][0] * matrix[2][2] - matrix[1][2] * matrix[2][0])
        + matrix[0][2] * (matrix[1][0] * matrix[2][1] - matrix[1][1] * matrix[2][0])
    )
    if abs(determinant) <= 1.0e-12:
        raise CP2KElectronicWorkflowError("CELL matrix is singular")
    return matrix


def _dft_charge_multiplicity(deck: str) -> tuple[int, int]:
    dft = _one_section(deck, "DFT")
    charge_raw = _direct_value(dft.group("body"), dft.group("indent"), "CHARGE")
    multiplicity_raw = _direct_value(dft.group("body"), dft.group("indent"), "MULTIPLICITY")
    charge = _strict_int(charge_raw if charge_raw is not None else 0, "DFT/CHARGE")
    multiplicity = _strict_int(
        multiplicity_raw if multiplicity_raw is not None else 1,
        "DFT/MULTIPLICITY",
        minimum=1,
    )
    return charge, multiplicity


def _validate_electron_state(electron_count: int, multiplicity: int, *, label: str) -> None:
    if electron_count <= 0:
        raise CP2KElectronicWorkflowError(f"{label}: electron count must be positive")
    if multiplicity < 1 or multiplicity > electron_count + 1:
        raise CP2KElectronicWorkflowError(f"{label}: multiplicity is incompatible with the electron count")
    if (electron_count - (multiplicity - 1)) % 2 != 0:
        raise CP2KElectronicWorkflowError(
            f"{label}: charge/multiplicity parity is invalid for {electron_count} valence electrons"
        )


def _validate_fragment_indices(
    count: int, fragment_a_indices: Sequence[int], fragment_b_indices: Sequence[int]
) -> tuple[list[int], list[int]]:
    if not isinstance(fragment_a_indices, Sequence) or isinstance(fragment_a_indices, (str, bytes)):
        raise CP2KElectronicWorkflowError("fragment_a_indices must be a sequence of zero-based indices")
    if not isinstance(fragment_b_indices, Sequence) or isinstance(fragment_b_indices, (str, bytes)):
        raise CP2KElectronicWorkflowError("fragment_b_indices must be a sequence of zero-based indices")
    a = [_strict_int(index, "fragment A atom index", minimum=0) for index in fragment_a_indices]
    b = [_strict_int(index, "fragment B atom index", minimum=0) for index in fragment_b_indices]
    if not a or not b:
        raise CP2KElectronicWorkflowError("both fragments must contain at least one atom")
    if len(a) != len(set(a)) or len(b) != len(set(b)):
        raise CP2KElectronicWorkflowError("fragment atom indices must not contain duplicates")
    if set(a).intersection(b):
        raise CP2KElectronicWorkflowError("fragment A/B atom indices overlap")
    if set(a).union(b) != set(range(count)):
        raise CP2KElectronicWorkflowError("fragment A/B indices must completely partition the AB structure")
    return sorted(a), sorted(b)


def _set_dft_state_ast(tree: dict[str, Any], charge: int, multiplicity: int) -> None:
    _ast_mutable_section(tree, "force_eval.dft")
    upsert_keyword(tree, "force_eval.dft", "charge", charge)
    upsert_keyword(tree, "force_eval.dft", "multiplicity", multiplicity)
    if multiplicity > 1:
        upsert_keyword(tree, "force_eval.dft", "uks", True)


def _set_project_ast(tree: dict[str, Any], project: str) -> None:
    """Set canonical CP2K GLOBAL/PROJECT_NAME without creating an alias duplicate."""
    global_section = _ast_mutable_section(tree, "global")
    aliases = [
        key for key in global_section
        if str(key).casefold().lstrip("+") in {"project", "project_name"}
    ]
    if len(aliases) > 1:
        raise CP2KElectronicWorkflowError(
            "CP2K GLOBAL contains ambiguous duplicate PROJECT/PROJECT_NAME aliases"
        )
    if aliases:
        global_section[aliases[0]] = project
    else:
        global_section["project_name"] = project


def _subset_coordinates_ast(tree: dict[str, Any], indices: Sequence[int]) -> None:
    coord = _ast_mutable_section(tree, "force_eval.subsys.coord")
    raw = coord.get("*", coord.get("+*"))
    rows = (
        [raw] if isinstance(raw, str)
        else [str(row) for row in raw] if isinstance(raw, (list, tuple))
        else []
    )
    if not indices or max(indices) >= len(rows):
        raise CP2KElectronicWorkflowError("fragment atom index is outside the coordinate range")
    if any(len(row.split()) < 4 for row in rows):
        raise CP2KElectronicWorkflowError("CP2K AST coordinate records require element plus three coordinates")
    coord["*"] = [row for position, row in enumerate(rows) if position in set(indices)]


def _strip_fragment_unsafe_print_sections_ast(tree: dict[str, Any]) -> None:
    """Remove AB-scoped orbital/property requests from fragment decks via AST."""
    force_eval = tree.get("force_eval")
    dft = _ast_section(force_eval, "dft") if isinstance(force_eval, Mapping) else None
    if dft is None:
        raise CP2KElectronicWorkflowError("fragment deck is missing FORCE_EVAL/DFT")
    if _ast_section(dft, "print") is None:
        return
    for name in ("PDOS", "LDOS", "MO_MOLDEN", "V_HARTREE_CUBE", "MO_CUBES"):
        remove_section(tree, f"force_eval.dft.print.{name}")


def _set_dft_state(deck: str, charge: int, multiplicity: int) -> str:
    tree = parse_to_ast(deck)
    _set_dft_state_ast(tree, charge, multiplicity)
    return _serialize_workflow_ast(tree, "DFT electronic-state update")


def _set_project(deck: str, project: str) -> str:
    tree = parse_to_ast(deck)
    _set_project_ast(tree, project)
    return _serialize_workflow_ast(tree, "GLOBAL/PROJECT_NAME update")


def _subset_coordinates(deck: str, indices: Sequence[int]) -> str:
    tree = parse_to_ast(deck)
    _subset_coordinates_ast(tree, indices)
    return _serialize_workflow_ast(tree, "fragment coordinate selection")


def _strip_fragment_unsafe_print_sections(deck: str) -> str:
    tree = parse_to_ast(deck)
    _strip_fragment_unsafe_print_sections_ast(tree)
    return _serialize_workflow_ast(tree, "fragment PRINT cleanup")


def _map_fragment_ldos_groups(
    groups: Any, selected_indices: Sequence[int], ab_atom_count: int
) -> list[dict[str, Any]]:
    """Map AB 1-based LDOS indices into the selected fragment's 1-based order."""
    if groups is None:
        return []
    if not isinstance(groups, Sequence) or isinstance(groups, (str, bytes)):
        raise CP2KElectronicWorkflowError("ldos_groups must be a sequence of mappings")

    global_to_local = {
        global_index + 1: local_index + 1
        for local_index, global_index in enumerate(selected_indices)
    }
    mapped_groups: list[dict[str, Any]] = []
    for group_number, group in enumerate(groups, start=1):
        if not isinstance(group, Mapping):
            raise CP2KElectronicWorkflowError("each ldos_groups item must be a mapping")
        raw_indices = group.get("atom_indices_1based", group.get("indices"))
        if not isinstance(raw_indices, Sequence) or isinstance(raw_indices, (str, bytes)):
            raise CP2KElectronicWorkflowError(
                "LDOS atom_indices_1based must be a sequence"
            )
        parent_indices = [
            _strict_int(value, "LDOS atom index", minimum=1) for value in raw_indices
        ]
        if not parent_indices or len(parent_indices) != len(set(parent_indices)):
            raise CP2KElectronicWorkflowError(
                "each LDOS group requires unique positive 1-based atom indices"
            )
        for atom_index in parent_indices:
            if atom_index > ab_atom_count:
                raise CP2KElectronicWorkflowError(
                    f"LDOS atom index {atom_index} is outside AB atom range 1..{ab_atom_count}"
                )
        local_indices = [
            global_to_local[index] for index in parent_indices if index in global_to_local
        ]
        if local_indices:
            label = str(
                group.get("group_label", group.get("label", f"group-{group_number}"))
            ).strip()
            if not label or any(character in label for character in "\r\n"):
                raise CP2KElectronicWorkflowError(
                    "LDOS group_label must be a non-empty single-line string"
                )
            mapped_groups.append({
                "group_label": label,
                "atom_indices_1based": local_indices,
            })
    return mapped_groups


def _validate_fragment_ldos_indices(deck: str, fragment_atom_count: int) -> None:
    """Fail closed if any generated fragment LDOS LIST is empty or out of range."""
    for block in _section_matches(deck, "LDOS"):
        list_values = re.findall(
            r"(?im)^[ \t]*LIST\s+([^!\r\n]+)", block.group("body")
        )
        if len(list_values) != 1:
            raise CP2KElectronicWorkflowError(
                "each fragment LDOS section must contain exactly one LIST"
            )
        tokens = list_values[0].split()
        if not tokens:
            raise CP2KElectronicWorkflowError("fragment LDOS LIST cannot be empty")
        for token in tokens:
            atom_index = _strict_int(token, "fragment LDOS atom index", minimum=1)
            if atom_index > fragment_atom_count:
                raise CP2KElectronicWorkflowError(
                    f"fragment LDOS LIST index {atom_index} exceeds fragment atom count "
                    f"{fragment_atom_count}"
                )


def _normalize_structure(structure: Any) -> list[tuple[str, tuple[float, float, float]]]:
    if isinstance(structure, (str, Path)):
        raw_text = str(structure)
        if "\n" not in raw_text and "\r" not in raw_text:
            path = Path(raw_text)
            try:
                if path.is_file():
                    raw_text = path.read_text(encoding="utf-8")
            except OSError:
                pass
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        if lines and lines[0].isdigit():
            if len(lines) < int(lines[0]) + 2:
                raise CP2KElectronicWorkflowError("XYZ structure has fewer coordinate rows than declared")
            records = [line.split() for line in lines[2:2 + int(lines[0])]]
            structure = [(row[0], row[1:4]) for row in records if len(row) >= 4]
        else:
            raise CP2KElectronicWorkflowError("string/path neutral_structure must contain XYZ data")
    elif isinstance(structure, Mapping):
        if "atoms" in structure:
            structure = structure["atoms"]
        else:
            symbols = structure.get("symbols", structure.get("elements"))
            coords = structure.get(
                "coordinates", structure.get("coords", structure.get("positions"))
            )
            if symbols is None or coords is None or len(symbols) != len(coords):
                raise CP2KElectronicWorkflowError(
                    "neutral_structure mapping requires matching symbols and coordinates"
                )
            structure = list(zip(symbols, coords))
    elif hasattr(structure, "get_chemical_symbols") and hasattr(structure, "get_positions"):
        structure = list(zip(structure.get_chemical_symbols(), structure.get_positions()))
    elif hasattr(structure, "symbols") and hasattr(structure, "positions"):
        structure = list(zip(list(structure.symbols), structure.positions))
    try:
        records = list(structure)
    except TypeError as exc:
        raise CP2KElectronicWorkflowError("neutral_structure must expose atom symbols and coordinates") from exc

    normalized: list[tuple[str, tuple[float, float, float]]] = []
    for record in records:
        if isinstance(record, Mapping):
            symbol = record.get("element", record.get("symbol", record.get("kind")))
            coords = record.get("coordinates", record.get("position", record.get("xyz")))
        else:
            values = list(record)
            if len(values) == 4:
                symbol, coords = values[0], values[1:4]
            elif len(values) == 2:
                symbol, coords = values
            else:
                raise CP2KElectronicWorkflowError("each neutral_structure atom must contain symbol and xyz")
        if coords is None or len(coords) != 3:
            raise CP2KElectronicWorkflowError("neutral_structure atom coordinates must have three values")
        normalized.append((
            _normalize_element(symbol),
            tuple(_finite_number(value) for value in coords),
        ))
    if not normalized:
        raise CP2KElectronicWorkflowError("neutral_structure cannot be empty")
    return normalized


def _assert_structure_matches_deck(
    structure: Any, atoms: Sequence[Mapping[str, Any]], *, tolerance: float = 1.0e-8
) -> None:
    normalized = _normalize_structure(structure)
    if len(normalized) != len(atoms):
        raise CP2KElectronicWorkflowError("neutral_structure atom count differs from the ENERGY deck")
    for index, (provided, expected) in enumerate(zip(normalized, atoms)):
        if provided[0] != expected["element"]:
            raise CP2KElectronicWorkflowError(f"neutral_structure element mismatch at atom {index}")
        if any(
            abs(provided[1][axis] - expected["coordinates"][axis]) > tolerance
            for axis in range(3)
        ):
            raise CP2KElectronicWorkflowError(
                f"neutral_structure coordinates differ from the frozen ENERGY deck at atom {index}"
            )


def _artifact_ref(path: str) -> dict[str, str]:
    return {"path": path, "sha256": ""}


def _safe_system_label(value: Any) -> str:
    label = str(value or "").strip()
    if not _IDENTIFIER_RE.fullmatch(label) or ".." in label:
        raise CP2KElectronicWorkflowError(
            "system_label must be a generic identifier, not a path or job identifier"
        )
    return label


def build_electronic_properties_handoff_manifest(
    *,
    system_label: str,
    charge: int,
    multiplicity: int,
    expected_valence_electrons: int,
    cell_angstrom: Sequence[Sequence[float]],
    effective_core_charges: Mapping[str, int],
    cp2k_out_path: str,
    wfn_restart_path: str,
    e_density_cube_path: str,
    spin_density_cube_path: str = "",
    v_hartree_cube_path: str = "",
    molden_path: str = "",
    pdos: Sequence[Mapping[str, Any]] = (),
    mo_cubes: Sequence[Mapping[str, Any]] = (),
    cdd_fragments: Mapping[str, Mapping[str, Any]] | None = None,
    fukui_states: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build and validate the frozen handoff.v1.0.0 JSON object."""
    label = _safe_system_label(system_label)
    cdd_default = {
        "complex_ab": {
            "e_density_cube": "", "sha256": "", "charge": charge,
            "multiplicity": multiplicity,
        },
        "fragment_a": {
            "e_density_cube": "", "sha256": "", "atom_indices_0based": [],
            "charge": charge, "multiplicity": multiplicity,
        },
        "fragment_b": {
            "e_density_cube": "", "sha256": "", "atom_indices_0based": [],
            "charge": charge, "multiplicity": multiplicity,
        },
    }
    if cdd_fragments is not None:
        cdd_default = {key: dict(value) for key, value in cdd_fragments.items()}
    default_cation_multiplicity, default_anion_multiplicity = (
        (multiplicity + 1, multiplicity + 1)
        if multiplicity == 1
        else (multiplicity - 1, multiplicity + 1)
    )
    fukui_default = {
        "neutral_n": {
            "e_density_cube": "", "charge": charge, "multiplicity": multiplicity,
        },
        "cation_n_minus_1": {
            "e_density_cube": "", "charge": charge + 1,
            "multiplicity": default_cation_multiplicity,
        },
        "anion_n_plus_1": {
            "e_density_cube": "", "charge": charge - 1,
            "multiplicity": default_anion_multiplicity,
        },
    }
    if fukui_states is not None:
        fukui_default = {key: dict(value) for key, value in fukui_states.items()}

    manifest = {
        "schema_version": ELECTRONIC_PROPERTIES_HANDOFF_SCHEMA_VERSION,
        "system_label": label,
        "run_type": "ENERGY",
        "center_coordinates": False,
        "charge": _strict_int(charge, "charge"),
        "multiplicity": _strict_int(multiplicity, "multiplicity", minimum=1),
        "expected_valence_electrons": _strict_int(
            expected_valence_electrons, "expected_valence_electrons", minimum=1
        ),
        "poisson_solver": "WAVELET",
        "cell_angstrom": [
            [_finite_number(component) for component in vector]
            for vector in cell_angstrom
        ],
        "artifacts": {
            "cp2k_out": _artifact_ref(cp2k_out_path),
            "wfn_restart": _artifact_ref(wfn_restart_path),
            "cubes": {
                "e_density": {
                    **_artifact_ref(e_density_cube_path),
                    "field_quantity": "electron_density",
                    "bader_eligible": True,
                },
                "spin_density": {
                    **_artifact_ref(spin_density_cube_path),
                    "field_quantity": "spin_density",
                },
                "v_hartree": {
                    **_artifact_ref(v_hartree_cube_path),
                    "field_quantity": "hartree_potential",
                },
                "mo_cubes": [dict(item) for item in mo_cubes],
            },
            "pdos": [dict(item) for item in pdos],
            "molden": {
                **_artifact_ref(molden_path),
                "pseudopotential_family": "GTH",
                "effective_core_charges": {
                    _normalize_element(key): _strict_int(value, f"GTH qN for {key}", minimum=1)
                    for key, value in effective_core_charges.items()
                },
            },
            "cdd_fragments": cdd_default,
            "fukui_states": fukui_default,
        },
    }
    validate_electronic_properties_handoff_manifest(manifest)
    return manifest


def _validate_artifact_ref(reference: Mapping[str, Any], label: str) -> None:
    if not isinstance(reference.get("path"), str):
        raise CP2KElectronicWorkflowError(f"{label}.path must be a string")
    digest = reference.get("sha256")
    if not isinstance(digest, str) or (digest and not _SHA256_RE.fullmatch(digest)):
        raise CP2KElectronicWorkflowError(f"{label}.sha256 must be blank or a lowercase SHA-256 digest")


def validate_electronic_properties_handoff_manifest(manifest: Mapping[str, Any]) -> None:
    """Strictly validate the cross-repository electronic_properties_handoff.v1.0.0 contract."""
    required_top = {
        "schema_version", "system_label", "run_type", "center_coordinates", "charge",
        "multiplicity", "expected_valence_electrons", "poisson_solver", "cell_angstrom",
        "artifacts",
    }
    if not isinstance(manifest, Mapping) or set(manifest) != required_top:
        raise CP2KElectronicWorkflowError("handoff manifest top-level fields differ from v1.0.0")
    if manifest["schema_version"] != ELECTRONIC_PROPERTIES_HANDOFF_SCHEMA_VERSION:
        raise CP2KElectronicWorkflowError("unsupported handoff schema_version")
    _safe_system_label(manifest["system_label"])
    if manifest["run_type"] != "ENERGY" or manifest["center_coordinates"] is not False:
        raise CP2KElectronicWorkflowError("handoff requires run_type ENERGY and center_coordinates false")
    if manifest["poisson_solver"] != "WAVELET":
        raise CP2KElectronicWorkflowError("handoff v1.0.0 requires WAVELET")
    top_charge = _strict_int(manifest["charge"], "charge")
    top_multiplicity = _strict_int(manifest["multiplicity"], "multiplicity", minimum=1)
    top_electrons = _strict_int(
        manifest["expected_valence_electrons"], "expected_valence_electrons", minimum=1
    )
    _validate_electron_state(top_electrons, top_multiplicity, label="handoff top-level state")

    cell = manifest["cell_angstrom"]
    if not isinstance(cell, Sequence) or len(cell) != 3:
        raise CP2KElectronicWorkflowError("cell_angstrom must be a 3x3 matrix")
    for vector in cell:
        if not isinstance(vector, Sequence) or len(vector) != 3:
            raise CP2KElectronicWorkflowError("cell_angstrom must be a 3x3 matrix")
        for component in vector:
            _finite_number(component)

    artifacts = manifest["artifacts"]
    artifact_fields = {
        "cp2k_out", "wfn_restart", "cubes", "pdos", "molden",
        "cdd_fragments", "fukui_states",
    }
    if not isinstance(artifacts, Mapping) or set(artifacts) != artifact_fields:
        raise CP2KElectronicWorkflowError("artifacts fields differ from handoff.v1.0.0")
    for name in ("cp2k_out", "wfn_restart"):
        if set(artifacts[name]) != {"path", "sha256"}:
            raise CP2KElectronicWorkflowError(
                f"artifacts.{name} fields differ from handoff.v1.0.0"
            )
        _validate_artifact_ref(artifacts[name], f"artifacts.{name}")

    cubes = artifacts["cubes"]
    if not isinstance(cubes, Mapping) or set(cubes) != {
        "e_density", "spin_density", "v_hartree", "mo_cubes"
    }:
        raise CP2KElectronicWorkflowError("cube artifact fields differ from handoff.v1.0.0")
    expected_cube_fields = {
        "e_density": {"path", "sha256", "field_quantity", "bader_eligible"},
        "spin_density": {"path", "sha256", "field_quantity"},
        "v_hartree": {"path", "sha256", "field_quantity"},
    }
    expected_quantities = {
        "e_density": "electron_density",
        "spin_density": "spin_density",
        "v_hartree": "hartree_potential",
    }
    for key, expected_fields in expected_cube_fields.items():
        reference = cubes[key]
        if set(reference) != expected_fields:
            raise CP2KElectronicWorkflowError(
                f"artifacts.cubes.{key} fields differ from handoff.v1.0.0"
            )
        _validate_artifact_ref(reference, f"artifacts.cubes.{key}")
        if reference.get("field_quantity") != expected_quantities[key]:
            raise CP2KElectronicWorkflowError(f"artifacts.cubes.{key}.field_quantity is invalid")
    if cubes["e_density"].get("bader_eligible") is not True:
        raise CP2KElectronicWorkflowError("only E_DENSITY_CUBE is designated as Bader eligible")
    if "tot_density" in cubes or "tot_density_cube" in cubes:
        raise CP2KElectronicWorkflowError("TOT_DENSITY_CUBE must never be a handoff Bader input")
    if not isinstance(cubes["mo_cubes"], list):
        raise CP2KElectronicWorkflowError("mo_cubes must be an array")
    for item in cubes["mo_cubes"]:
        if set(item) != {"path", "sha256", "mo_index", "spin"}:
            raise CP2KElectronicWorkflowError("MO cube item fields differ from handoff.v1.0.0")
        _validate_artifact_ref(item, "artifacts.cubes.mo_cubes[]")
        _strict_int(item["mo_index"], "MO index", minimum=0)
        if item["spin"] not in {"alpha", "beta"}:
            raise CP2KElectronicWorkflowError("MO cube spin must be alpha or beta")

    if not isinstance(artifacts["pdos"], list):
        raise CP2KElectronicWorkflowError("pdos must be an array")
    for item in artifacts["pdos"]:
        if set(item) != {
            "path", "sha256", "scope", "group_label", "atom_indices_1based", "spin"
        }:
            raise CP2KElectronicWorkflowError("PDOS item fields differ from handoff.v1.0.0")
        _validate_artifact_ref(item, "artifacts.pdos[]")
        if item["scope"] not in {"kind", "ldos"}:
            raise CP2KElectronicWorkflowError("PDOS scope must be kind or ldos")
        if not isinstance(item["group_label"], str) or not item["group_label"]:
            raise CP2KElectronicWorkflowError("PDOS group_label must be non-empty")
        if item["spin"] not in {"alpha", "beta", "unpolarized"}:
            raise CP2KElectronicWorkflowError("PDOS spin is invalid")
        if not isinstance(item["atom_indices_1based"], list):
            raise CP2KElectronicWorkflowError("PDOS atom_indices_1based must be an array")
        normalized_indices = [
            _strict_int(atom_index, "PDOS atom index", minimum=1)
            for atom_index in item["atom_indices_1based"]
        ]
        if len(normalized_indices) != len(set(normalized_indices)):
            raise CP2KElectronicWorkflowError("PDOS atom_indices_1based must be unique")

    molden = artifacts["molden"]
    if set(molden) != {"path", "sha256", "pseudopotential_family", "effective_core_charges"}:
        raise CP2KElectronicWorkflowError("molden fields differ from handoff.v1.0.0")
    _validate_artifact_ref(molden, "artifacts.molden")
    if molden["pseudopotential_family"] != "GTH":
        raise CP2KElectronicWorkflowError("molden pseudopotential_family must be GTH")
    if not isinstance(molden["effective_core_charges"], Mapping):
        raise CP2KElectronicWorkflowError("effective_core_charges must be an element-to-qN mapping")
    for element, q_value in molden["effective_core_charges"].items():
        _normalize_element(element)
        _strict_int(q_value, f"GTH qN for {element}", minimum=1)

    cdd = artifacts["cdd_fragments"]
    expected_cdd = {"complex_ab", "fragment_a", "fragment_b"}
    if not isinstance(cdd, Mapping) or set(cdd) != expected_cdd:
        raise CP2KElectronicWorkflowError("cdd_fragments fields differ from handoff.v1.0.0")
    complex_state = cdd["complex_ab"]
    if (
        _strict_int(complex_state["charge"], "cdd_fragments.complex_ab.charge") != top_charge
        or _strict_int(
            complex_state["multiplicity"],
            "cdd_fragments.complex_ab.multiplicity",
            minimum=1,
        ) != top_multiplicity
    ):
        raise CP2KElectronicWorkflowError("CDD complex state differs from the top-level handoff state")
    for key in expected_cdd:
        item = cdd[key]
        expected = {"e_density_cube", "sha256", "charge", "multiplicity"}
        if key != "complex_ab":
            expected.add("atom_indices_0based")
        if set(item) != expected:
            raise CP2KElectronicWorkflowError(f"cdd_fragments.{key} fields differ from handoff.v1.0.0")
        _validate_artifact_ref(
            {"path": item["e_density_cube"], "sha256": item["sha256"]},
            f"artifacts.cdd_fragments.{key}",
        )
        _strict_int(item["charge"], f"cdd_fragments.{key}.charge")
        _strict_int(item["multiplicity"], f"cdd_fragments.{key}.multiplicity", minimum=1)
        if key != "complex_ab":
            if not isinstance(item["atom_indices_0based"], list):
                raise CP2KElectronicWorkflowError("fragment atom_indices_0based must be an array")
            for atom_index in item["atom_indices_0based"]:
                _strict_int(atom_index, "fragment atom index", minimum=0)

    states = artifacts["fukui_states"]
    expected_states = {"neutral_n", "cation_n_minus_1", "anion_n_plus_1"}
    if not isinstance(states, Mapping) or set(states) != expected_states:
        raise CP2KElectronicWorkflowError("fukui_states fields differ from handoff.v1.0.0")
    expected_state_charges = {
        "neutral_n": top_charge,
        "cation_n_minus_1": top_charge + 1,
        "anion_n_plus_1": top_charge - 1,
    }
    for key in expected_states:
        item = states[key]
        if set(item) != {"e_density_cube", "charge", "multiplicity"}:
            raise CP2KElectronicWorkflowError(f"fukui_states.{key} fields differ from handoff.v1.0.0")
        if not isinstance(item["e_density_cube"], str):
            raise CP2KElectronicWorkflowError(f"fukui_states.{key}.e_density_cube must be a string")
        state_charge = _strict_int(item["charge"], f"fukui_states.{key}.charge")
        state_multiplicity = _strict_int(
            item["multiplicity"], f"fukui_states.{key}.multiplicity", minimum=1
        )
        if state_charge != expected_state_charges[key]:
            raise CP2KElectronicWorkflowError(
                f"fukui_states.{key}.charge does not match its N/N-1/N+1 definition"
            )
        state_electrons = top_electrons + top_charge - state_charge
        _validate_electron_state(state_electrons, state_multiplicity, label=f"fukui_states.{key}")


def _property_options(properties: Mapping[str, Any] | None) -> dict[str, Any]:
    options = dict(properties or {})
    unknown = set(options) - {
        "pdos", "pdos_nlumo", "ldos_groups", "e_density_cube",
        "e_density_spin", "v_hartree_cube", "cube_stride", "molden",
        "mo_cubes", "mo_cubes_nhomo", "mo_cubes_nlumo", "mo_indices",
    }
    if unknown:
        raise CP2KElectronicWorkflowError(
            f"unsupported electronic property options: {sorted(unknown)}"
        )
    legacy_spin_density_request = bool(options.pop("e_density_spin", False))
    if options.get("e_density_cube") is False:
        raise CP2KElectronicWorkflowError(
            "frozen fragment/Fukui workflows require E_DENSITY_CUBE"
        )
    if legacy_spin_density_request:
        options["e_density_cube"] = True
    if options.get("mo_indices") and not (
        options.get("mo_cubes")
        or options.get("mo_cubes_nhomo") is not None
        or options.get("mo_cubes_nlumo") is not None
    ):
        raise CP2KElectronicWorkflowError(
            "mo_indices require the MO_CUBES PRINT section to be enabled"
        )
    options["e_density_cube"] = True
    return options


def _pdos_manifest_entries(
    label: str,
    atoms: Sequence[Mapping[str, Any]],
    properties: Mapping[str, Any],
    *,
    multiplicity: int = 1,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    spins = ("unpolarized",) if multiplicity == 1 else ("alpha", "beta")
    if properties.get("pdos") or properties.get("pdos_nlumo") is not None:
        for element in sorted({str(atom["element"]) for atom in atoms}):
            for spin in spins:
                entries.append({
                    "path": f"{label}.pdos.{element}.{spin}",
                    "sha256": "",
                    "scope": "kind",
                    "group_label": element,
                    "atom_indices_1based": [],
                    "spin": spin,
                })
    for index, group in enumerate(properties.get("ldos_groups") or ()):
        label_value = str(group.get("group_label", group.get("label", f"group-{index + 1}")))
        raw_indices = group.get("atom_indices_1based", group.get("indices"))
        for spin in spins:
            entries.append({
                "path": f"{label}.ldos.{index + 1}.{spin}",
                "sha256": "",
                "scope": "ldos",
                "group_label": label_value,
                "atom_indices_1based": list(raw_indices),
                "spin": spin,
            })
    return entries


def _mo_manifest_entries(
    label: str, properties: Mapping[str, Any]
) -> list[dict[str, Any]]:
    indices = properties.get("mo_indices") or ()
    entries: list[dict[str, Any]] = []
    for item in indices:
        if isinstance(item, Mapping):
            mo_index = _strict_int(item.get("mo_index"), "MO index", minimum=0)
            spin = str(item.get("spin", "alpha")).lower()
        else:
            mo_index = _strict_int(item, "MO index", minimum=0)
            spin = "alpha"
        if spin not in {"alpha", "beta"}:
            raise CP2KElectronicWorkflowError("MO cube spin must be alpha or beta")
        entries.append({
            "path": f"{label}.mo-{mo_index}.{spin}.cube",
            "sha256": "",
            "mo_index": mo_index,
            "spin": spin,
        })
    return entries


def _bind_optional_wfn(
    deck: str,
    key: str,
    wfn_bindings: Mapping[str, Mapping[str, Any]] | None,
    local_wfn_paths: Mapping[str, str | Path] | None,
    expected_parent_run_id: str | None,
) -> tuple[str, dict[str, Any] | None]:
    binding = (wfn_bindings or {}).get(key)
    if binding is None:
        return deck, None
    revised, receipt = bind_restart_artifacts(
        deck,
        wfn_binding=binding,
        local_paths={"wfn": (local_wfn_paths or {}).get(key)} if key in (local_wfn_paths or {}) else None,
        expected_parent_run_id=expected_parent_run_id,
    )
    return revised, receipt


def _bind_optional_wfn_ast(
    tree: dict[str, Any],
    key: str,
    wfn_bindings: Mapping[str, Mapping[str, Any]] | None,
    local_wfn_paths: Mapping[str, str | Path] | None,
    expected_parent_run_id: str | None,
) -> dict[str, Any] | None:
    binding = (wfn_bindings or {}).get(key)
    if binding is None:
        return None
    _unchanged_deck, receipt = bind_restart_artifacts(
        "",
        wfn_binding=binding,
        local_paths={"wfn": (local_wfn_paths or {}).get(key)} if key in (local_wfn_paths or {}) else None,
        expected_parent_run_id=expected_parent_run_id,
        _ast_tree=tree,
        _serialize=False,
    )
    return receipt


def _manifest_fukui_defaults(
    label: str, charge: int, multiplicity: int
) -> dict[str, dict[str, Any]]:
    return {
        "neutral_n": {
            "e_density_cube": f"{label}.neutral-n.e-density.cube",
            "charge": charge,
            "multiplicity": multiplicity,
        },
        "cation_n_minus_1": {
            "e_density_cube": f"{label}.cation-n-minus-1.e-density.cube",
            "charge": charge + 1,
            "multiplicity": multiplicity + 1 if multiplicity == 1 else multiplicity - 1,
        },
        "anion_n_plus_1": {
            "e_density_cube": f"{label}.anion-n-plus-1.e-density.cube",
            "charge": charge - 1,
            "multiplicity": multiplicity + 1,
        },
    }


def prepare_cdd_fragment_inputs(
    ab_energy_deck: str,
    *,
    fragment_a_indices: Sequence[int],
    fragment_b_indices: Sequence[int],
    charge_a: int,
    mult_a: int,
    charge_b: int,
    mult_b: int,
    system_label: str = "system",
    ab_structure: Any = None,
    electronic_properties: Mapping[str, Any] | None = None,
    wfn_bindings: Mapping[str, Mapping[str, Any]] | None = None,
    local_wfn_paths: Mapping[str, str | Path] | None = None,
    expected_parent_run_id: str | None = None,
) -> dict[str, Any]:
    """Prepare frozen AB, A and B ENERGY decks and a handoff manifest template.

    Atom indices are zero-based. Both fragments must be a disjoint, complete
    partition of the AB coordinate list. Cell, grid, WAVELET and D3(BJ) are
    inherited verbatim; no geometry centering or cell resizing is performed.
    """
    label = _safe_system_label(system_label)
    base, info = _freeze_energy_deck(ab_energy_deck)
    atoms = info["atoms"]
    if ab_structure is not None:
        _assert_structure_matches_deck(ab_structure, atoms)
    indices_a, indices_b = _validate_fragment_indices(
        len(atoms), fragment_a_indices, fragment_b_indices
    )
    q_by_element = info["valence_model"]["effective_core_charges"]
    atom_q = [q_by_element[atom["element"]] for atom in atoms]
    valence_a = sum(atom_q[index] for index in indices_a)
    valence_b = sum(atom_q[index] for index in indices_b)
    charge_a_value = _strict_int(charge_a, "charge_a")
    mult_a_value = _strict_int(mult_a, "mult_a", minimum=1)
    charge_b_value = _strict_int(charge_b, "charge_b")
    mult_b_value = _strict_int(mult_b, "mult_b", minimum=1)
    _validate_electron_state(valence_a - charge_a_value, mult_a_value, label="fragment A")
    _validate_electron_state(valence_b - charge_b_value, mult_b_value, label="fragment B")

    properties = _property_options(electronic_properties)
    roles = {
        "complex_ab": (base, info["charge"], info["multiplicity"], None),
        "fragment_a": (base, charge_a_value, mult_a_value, indices_a),
        "fragment_b": (base, charge_b_value, mult_b_value, indices_b),
    }
    decks: dict[str, str] = {}
    restart_receipts: dict[str, Any] = {}
    for role, (source, charge, multiplicity, selected) in roles.items():
        # One tree per role. Geometry, DFT state, PROJECT_NAME, PRINT sections
        # and optional WFN binding are all merged before the single emitter call.
        tree = parse_to_ast(source)
        if selected is not None:
            _subset_coordinates_ast(tree, selected)
        _set_dft_state_ast(tree, charge, multiplicity)
        _set_project_ast(tree, f"{label}-{role.replace('_', '-')}")
        if selected is None:
            role_properties = properties
        else:
            # Parent PRINT sections may contain atom indices and orbital requests
            # that are invalid for the smaller fragment. Keep only the density
            # cube and explicitly requested LDOS groups remapped to local indices.
            _strip_fragment_unsafe_print_sections_ast(tree)
            mapped_ldos = _map_fragment_ldos_groups(
                properties.get("ldos_groups"), selected, len(atoms)
            )
            role_properties = {
                "e_density_cube": True,
                "cube_stride": properties.get("cube_stride", (1, 1, 1)),
            }
            if mapped_ldos:
                role_properties["pdos"] = True
                role_properties["ldos_groups"] = mapped_ldos
        policy_options = {
            key: value for key, value in role_properties.items() if key != "mo_indices"
        }
        property_receipt = apply_cp2k_electronic_properties_policy(
            source, _ast_tree=tree, _serialize=False, **policy_options
        )
        wfn_receipt = _bind_optional_wfn_ast(
            tree, role, wfn_bindings, local_wfn_paths, expected_parent_run_id
        )
        if wfn_receipt is not None:
            restart_receipts[role] = {
                key: value for key, value in wfn_receipt.items() if key != "_ast_tree"
            }
        clone = serialize_ast(tree)
        if selected is not None:
            _validate_fragment_ldos_indices(clone, len(selected))
        if re.search(r"(?im)^[ \t]*&CENTER_COORDINATES\b", clone):
            raise CP2KElectronicWorkflowError("ENERGY fragment deck still contains CENTER_COORDINATES")
        _require_cp2k_ast(clone, f"CDD {role}")
        decks[role] = clone

    cdd_records = {
        "complex_ab": {
            "e_density_cube": f"{label}.complex-ab.e-density.cube",
            "sha256": "",
            "charge": info["charge"],
            "multiplicity": info["multiplicity"],
        },
        "fragment_a": {
            "e_density_cube": f"{label}.fragment-a.e-density.cube",
            "sha256": "",
            "atom_indices_0based": indices_a,
            "charge": charge_a_value,
            "multiplicity": mult_a_value,
        },
        "fragment_b": {
            "e_density_cube": f"{label}.fragment-b.e-density.cube",
            "sha256": "",
            "atom_indices_0based": indices_b,
            "charge": charge_b_value,
            "multiplicity": mult_b_value,
        },
    }
    manifest = build_electronic_properties_handoff_manifest(
        system_label=label,
        charge=info["charge"],
        multiplicity=info["multiplicity"],
        expected_valence_electrons=info["expected_valence_electrons"],
        cell_angstrom=info["cell_angstrom"],
        effective_core_charges=q_by_element,
        cp2k_out_path=f"{label}.complex-ab.out",
        wfn_restart_path=f"{label}.complex-ab-RESTART.wfn",
        e_density_cube_path=cdd_records["complex_ab"]["e_density_cube"],
        # LSD/UKS writes spin density as a second output of E_DENSITY_CUBE.
        # CP2K has no separate E_DENSITY_SPIN input section.
        spin_density_cube_path=(
            f"{label}.complex-ab.spin-density.cube"
            if info.get("uks") and properties.get("e_density_cube") else ""
        ),
        v_hartree_cube_path=(
            f"{label}.complex-ab.v-hartree.cube" if properties.get("v_hartree_cube") else ""
        ),
        molden_path=f"{label}.complex-ab.molden" if properties.get("molden") else "",
        pdos=_pdos_manifest_entries(
            label, atoms, properties, multiplicity=info["multiplicity"]
        ),
        mo_cubes=_mo_manifest_entries(label, properties),
        cdd_fragments=cdd_records,
    )
    return {
        "inputs": decks,
        "handoff_manifest": manifest,
        "manifest": manifest,
        "valence_electrons": {
            "complex_ab": info["expected_valence_electrons"],
            "fragment_a": valence_a - charge_a_value,
            "fragment_b": valence_b - charge_b_value,
        },
        "restart_bindings": restart_receipts,
        "coordinate_index_base": 0,
    }


def _default_neighbor_multiplicities(multiplicity: int) -> tuple[int, int]:
    cation = multiplicity + 1 if multiplicity == 1 else multiplicity - 1
    anion = multiplicity + 1
    return cation, anion


def prepare_fukui_single_points(
    neutral_structure: Any,
    neutral_energy_deck: str,
    *,
    multiplicity_n_minus_1: int | None = None,
    multiplicity_n_plus_1: int | None = None,
    system_label: str = "system",
    electronic_properties: Mapping[str, Any] | None = None,
    wfn_bindings: Mapping[str, Mapping[str, Any]] | None = None,
    local_wfn_paths: Mapping[str, str | Path] | None = None,
    expected_parent_run_id: str | None = None,
) -> dict[str, Any]:
    """Prepare frozen-coordinate N, N-1 and N+1 single points for Fukui analysis."""
    label = _safe_system_label(system_label)
    base, info = _freeze_energy_deck(neutral_energy_deck)
    atoms = info["atoms"]
    _assert_structure_matches_deck(neutral_structure, atoms)
    total_valence = info["valence_model"]["total_valence_electrons"]
    neutral_charge = info["charge"]
    if neutral_charge != 0:
        raise CP2KElectronicWorkflowError("Fukui N-state baseline must be neutral (DFT/CHARGE 0)")
    neutral_multiplicity = info["multiplicity"]
    neutral_electrons = total_valence - neutral_charge
    cation_charge = neutral_charge + 1
    anion_charge = neutral_charge - 1
    default_cation_mult, default_anion_mult = _default_neighbor_multiplicities(
        neutral_multiplicity
    )
    cation_mult = _strict_int(
        multiplicity_n_minus_1 if multiplicity_n_minus_1 is not None else default_cation_mult,
        "multiplicity_n_minus_1",
        minimum=1,
    )
    anion_mult = _strict_int(
        multiplicity_n_plus_1 if multiplicity_n_plus_1 is not None else default_anion_mult,
        "multiplicity_n_plus_1",
        minimum=1,
    )
    _validate_electron_state(neutral_electrons, neutral_multiplicity, label="neutral N")
    cation_electrons = total_valence - cation_charge
    anion_electrons = total_valence - anion_charge
    _validate_electron_state(cation_electrons, cation_mult, label="cation N-1")
    _validate_electron_state(anion_electrons, anion_mult, label="anion N+1")

    properties = _property_options(electronic_properties)
    states = {
        "neutral_n": (neutral_charge, neutral_multiplicity),
        "cation_n_minus_1": (cation_charge, cation_mult),
        "anion_n_plus_1": (anion_charge, anion_mult),
    }
    decks: dict[str, str] = {}
    restart_receipts: dict[str, Any] = {}
    for role, (charge, multiplicity) in states.items():
        tree = parse_to_ast(base)
        _set_dft_state_ast(tree, charge, multiplicity)
        _set_project_ast(tree, f"{label}-{role.replace('_', '-')}")
        policy_options = {key: value for key, value in properties.items() if key != "mo_indices"}
        apply_cp2k_electronic_properties_policy(
            base, _ast_tree=tree, _serialize=False, **policy_options
        )
        wfn_receipt = _bind_optional_wfn_ast(
            tree, role, wfn_bindings, local_wfn_paths, expected_parent_run_id
        )
        if wfn_receipt is not None:
            restart_receipts[role] = {
                key: value for key, value in wfn_receipt.items() if key != "_ast_tree"
            }
        clone = serialize_ast(tree)
        if re.search(r"(?im)^[ \t]*&CENTER_COORDINATES\b", clone):
            raise CP2KElectronicWorkflowError("Fukui ENERGY deck still contains CENTER_COORDINATES")
        _require_cp2k_ast(clone, f"Fukui {role}")
        decks[role] = clone

    fukui_records = {
        "neutral_n": {
            "e_density_cube": f"{label}.neutral-n.e-density.cube",
            "charge": neutral_charge,
            "multiplicity": neutral_multiplicity,
        },
        "cation_n_minus_1": {
            "e_density_cube": f"{label}.cation-n-minus-1.e-density.cube",
            "charge": cation_charge,
            "multiplicity": cation_mult,
        },
        "anion_n_plus_1": {
            "e_density_cube": f"{label}.anion-n-plus-1.e-density.cube",
            "charge": anion_charge,
            "multiplicity": anion_mult,
        },
    }
    blank_cdd = {
        "complex_ab": {
            "e_density_cube": "", "sha256": "",
            "charge": neutral_charge, "multiplicity": neutral_multiplicity,
        },
        "fragment_a": {
            "e_density_cube": "", "sha256": "", "atom_indices_0based": [],
            "charge": neutral_charge, "multiplicity": neutral_multiplicity,
        },
        "fragment_b": {
            "e_density_cube": "", "sha256": "", "atom_indices_0based": [],
            "charge": neutral_charge, "multiplicity": neutral_multiplicity,
        },
    }
    manifest = build_electronic_properties_handoff_manifest(
        system_label=label,
        charge=neutral_charge,
        multiplicity=neutral_multiplicity,
        expected_valence_electrons=neutral_electrons,
        cell_angstrom=info["cell_angstrom"],
        effective_core_charges=info["valence_model"]["effective_core_charges"],
        cp2k_out_path=f"{label}.neutral-n.out",
        wfn_restart_path=f"{label}.neutral-n-RESTART.wfn",
        e_density_cube_path=fukui_records["neutral_n"]["e_density_cube"],
        spin_density_cube_path=(
            f"{label}.neutral-n.spin-density.cube" if properties.get("e_density_spin") else ""
        ),
        v_hartree_cube_path=(
            f"{label}.neutral-n.v-hartree.cube" if properties.get("v_hartree_cube") else ""
        ),
        molden_path=f"{label}.neutral-n.molden" if properties.get("molden") else "",
        pdos=_pdos_manifest_entries(
            label, atoms, properties, multiplicity=neutral_multiplicity
        ),
        mo_cubes=_mo_manifest_entries(label, properties),
        cdd_fragments=blank_cdd,
        fukui_states=fukui_records,
    )
    return {
        "inputs": decks,
        "handoff_manifest": manifest,
        "manifest": manifest,
        "valence_electrons": {
            "neutral_n": neutral_electrons,
            "cation_n_minus_1": cation_electrons,
            "anion_n_plus_1": anion_electrons,
        },
        "restart_bindings": restart_receipts,
        "boundary_charge_monitoring": {
            "required": True,
            "observable": "|r-space total charge|",
            "applies_to": ["cation_n_minus_1", "anion_n_plus_1"],
            "reason": "Charged non-periodic WAVELET states require monitoring for boundary charge leakage.",
            "acceptance_threshold": None,
        },
        "coordinate_invariance": True,
    }


__all__ = [
    "ELECTRONIC_PROPERTIES_HANDOFF_SCHEMA_VERSION",
    "CP2KElectronicWorkflowError",
    "apply_cp2k_electronic_properties_policy",
    "build_electronic_properties_handoff_manifest",
    "validate_electronic_properties_handoff_manifest",
    "prepare_cdd_fragment_inputs",
    "prepare_fukui_single_points",
]
