"""CP2K calculation-input backend.

All CP2K syntax, method fields, deck construction, lint integration and CP2K
runtime version handling live here. Generic calculation-input contracts do not
import this module or know any CP2K-specific field names.
"""
from __future__ import annotations

import inspect
import math
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Mapping

from ..calculation_input import (
    BackendCapability,
    CalculationInputError,
)
from ..cp2k_input_advisor import refine_cp2k_draft_once
from ..cp2k_input_policy import apply_cp2k_input_policy
from ..cp2k_coordinate_guard import validate_cp2k_coordinate_bounds
from ..cp2k_ast_guard import validate_cp2k_deck_syntax
from ..cp2k_ast_builder import parse_to_ast, upsert_section, remove_section, upsert_kind_bs, serialize_ast


def _cp2k_file_name_tokens(value: Any, label: str) -> list[str]:
    """Normalize one CP2K lookup filename or an ordered list of filenames."""
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple)):
        values = list(value)
    else:
        values = []
    if (
        not values
        or any(
            not isinstance(item, str)
            or not item
            or item != item.strip()
            or any(character.isspace() or character == "\x00" for character in item)
            for item in values
        )
        or len(set(values)) != len(values)
    ):
        raise ValueError(
            f"{label} must be a non-empty filename or ordered list of unique filename tokens"
        )
    return values


def _cp2k_builder_file_name(value: Any, label: str) -> str:
    """Render declared CP2K lookup names as a whitespace-delimited Builder directive."""
    return " ".join(_cp2k_file_name_tokens(value, label))


def _cp2k_dispersion_configuration(method: Mapping[str, Any]) -> dict[str, Any] | None:
    """Resolve an explicitly declared D3(BJ) method to safe CP2K input values."""
    supplied = method.get("dispersion")
    dispersion = supplied if isinstance(supplied, Mapping) else {}
    model = (
        method.get("dispersion_model")
        or dispersion.get("model")
        or dispersion.get("type")
        or (supplied if isinstance(supplied, str) else None)
    )
    token = re.sub(r"\s+", "", str(model or "")).upper()
    if token not in {"D3(BJ)", "DFTD3(BJ)"}:
        return None

    xc = method.get("xc")
    if isinstance(xc, Mapping):
        xc = xc.get("functional") or xc.get("name")
    reference = (
        method.get("dispersion_reference_functional")
        or dispersion.get("reference_functional")
        or dispersion.get("reference")
        or xc
    )
    reference = re.sub(r"-D3(?:\(BJ\))?$", "", str(reference or "").strip(), flags=re.I)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", reference):
        raise CalculationInputError(
            "D3(BJ) requires a safe, explicit underlying XC reference functional",
            code="CP2K_DISPERSION_CONFIGURATION_INVALID",
        )

    parameter_file = (
        method.get("dispersion_parameter_file")
        or dispersion.get("parameter_file")
        or dispersion.get("parameter_file_name")
        or "dftd3.dat"
    )
    if not isinstance(parameter_file, str) or not re.fullmatch(r"[A-Za-z0-9_.+-]+", parameter_file):
        raise CalculationInputError(
            "D3(BJ) parameter file must be a safe filename token",
            code="CP2K_DISPERSION_CONFIGURATION_INVALID",
        )
    raw_cutoff = (
        method.get("dispersion_r_cutoff_angstrom")
        or method.get("dispersion_r_cutoff")
        or dispersion.get("r_cutoff_angstrom")
        or dispersion.get("r_cutoff")
        or 15.0
    )
    try:
        cutoff = float(raw_cutoff)
    except (TypeError, ValueError) as exc:
        raise CalculationInputError(
            "D3(BJ) R_CUTOFF must be a positive finite number in angstrom",
            code="CP2K_DISPERSION_CONFIGURATION_INVALID",
        ) from exc
    if not math.isfinite(cutoff) or cutoff <= 0:
        raise CalculationInputError(
            "D3(BJ) R_CUTOFF must be a positive finite number in angstrom",
            code="CP2K_DISPERSION_CONFIGURATION_INVALID",
        )
    return {
        "model": "D3(BJ)",
        "cp2k_type": "DFTD3(BJ)",
        "reference_functional": reference.upper(),
        "parameter_file": parameter_file,
        "r_cutoff_angstrom": cutoff,
    }


def _cp2k_ast_mapping_at(tree: dict[str, Any], path: str) -> dict[str, Any]:
    node = tree
    for name in path.split("."):
        matches = [
            key for key in node
            if str(key).casefold().lstrip("+") == name.casefold()
        ]
        if len(matches) > 1:
            raise CalculationInputError(
                f"ambiguous CP2K AST section {path!r}",
                code="CP2K_BUILDER_RESULT_INVALID",
            )
        if not matches:
            raise CalculationInputError(
                f"missing CP2K AST section {path!r}",
                code="CP2K_BUILDER_RESULT_INVALID",
            )
        value = node[matches[0]]
        if isinstance(value, list):
            if len(value) != 1 or not isinstance(value[0], dict):
                raise CalculationInputError(
                    f"repeated CP2K AST section {path!r} is ambiguous",
                    code="CP2K_BUILDER_RESULT_INVALID",
                )
            value = value[0]
        if not isinstance(value, dict):
            raise CalculationInputError(
                f"CP2K AST path {path!r} collides with a keyword",
                code="CP2K_BUILDER_RESULT_INVALID",
            )
        node = value
    return node


def _apply_cp2k_d3bj_ast(tree: dict[str, Any], configuration: Mapping[str, Any]) -> None:
    upsert_section(tree, "force_eval.dft.xc.vdw_potential", {
        "potential_type": "PAIR_POTENTIAL",
    })
    upsert_section(tree, "force_eval.dft.xc.vdw_potential.pair_potential", {
        "type": configuration["cp2k_type"],
        "reference_functional": configuration["reference_functional"],
        "parameter_file_name": configuration["parameter_file"],
        "r_cutoff": float(configuration["r_cutoff_angstrom"]),
    }, replace=True)


def _remove_cp2k_center_coordinates_ast(tree: dict[str, Any]) -> int:
    return remove_section(tree, "center_coordinates")


def _rewrite_cp2k_coordinate_kind_labels_ast(
    tree: dict[str, Any], atoms: list[tuple[str, float, float, float]]
) -> None:
    coord = _cp2k_ast_mapping_at(tree, "force_eval.subsys.coord")
    raw_rows = coord.get("*", coord.get("+*"))
    rows = raw_rows if isinstance(raw_rows, list) else [raw_rows] if isinstance(raw_rows, str) else []
    if len(rows) != len(atoms) or any(not isinstance(row, str) for row in rows):
        raise _cp2k_bs_error(
            "generated &COORD must contain exactly one row per resolved structure atom"
        )
    number = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"
    row_pattern = re.compile(rf"^(?P<label>\S+)(?P<rest>\s+{number}\s+{number}\s+{number}.*)$")
    rewritten: list[str] = []
    for index, (row, atom) in enumerate(zip(rows, atoms)):
        match = row_pattern.match(row.strip())
        if match is None:
            raise _cp2k_bs_error(f"malformed generated &COORD row {index + 1}")
        rewritten.append(str(atom[0]) + match.group("rest"))
    coord["*"] = rewritten


def _inject_cp2k_broken_symmetry_ast(
    tree: dict[str, Any], groups: list[dict[str, Any]]
) -> None:
    for group in groups:
        upsert_kind_bs(
            tree,
            str(group["kind_label"]),
            {"alpha": group["alpha"], "beta": group["beta"]},
        )


def _inject_cp2k_geo_opt_trajectory_ast(tree: dict[str, Any], output_name: str) -> None:
    normalized_name = str(output_name).replace("\\", "/")
    if (
        not normalized_name or "/" in normalized_name
        or normalized_name in {".", ".."} or "\n" in normalized_name or "\r" in normalized_name
        or re.match(r"^[A-Za-z]:", normalized_name)
    ):
        raise CalculationInputError(
            "CP2K optimized_structure output must be a safe basename",
            code="CP2K_OUTPUT_PATH_UNSAFE",
        )
    _cp2k_ast_mapping_at(tree, "motion.geo_opt")
    upsert_section(tree, "motion.print.trajectory", {
        "format": "XYZ",
        "filename": normalized_name,
        "each": {"geo_opt": 1},
    }, replace=True)


def _inject_cp2k_vibrational_analysis_ast(
    tree: dict[str, Any], plan: Any, stage: Mapping[str, Any]
) -> None:
    if any(str(key).casefold().lstrip("+") == "vibrational_analysis" for key in tree):
        raise CalculationInputError(
            "CP2K Builder already emitted &VIBRATIONAL_ANALYSIS; refusing duplicate or implicit settings",
            code="CP2K_GENERATED_DECK_INVALID",
        )
    if any(str(key).casefold().lstrip("+") in {"motion", "geo_opt"} for key in tree):
        raise CalculationInputError(
            "VIBRATIONAL_ANALYSIS input must not contain unrelated &MOTION or &GEO_OPT sections",
            code="CP2K_GENERATED_DECK_INVALID",
        )
    global_node = _cp2k_ast_mapping_at(tree, "global")
    run_type_key = next(
        (key for key in global_node if str(key).casefold().lstrip("+") == "run_type"), None
    )
    if run_type_key is None:
        raise CalculationInputError(
            "CP2K vibrational-analysis base deck must declare RUN_TYPE in &GLOBAL",
            code="CP2K_GENERATED_DECK_INVALID",
        )
    source_run_type = str(global_node[run_type_key]).strip().upper()
    if source_run_type not in {"ENERGY", "ENERGY_FORCE", "VIBRATIONAL_ANALYSIS"}:
        raise CalculationInputError(
            f"cannot promote CP2K base RUN_TYPE {source_run_type!r} to VIBRATIONAL_ANALYSIS",
            code="CP2K_GENERATED_DECK_INVALID",
        )
    global_node[run_type_key] = "VIBRATIONAL_ANALYSIS"
    settings = cp2k_vibrational_analysis_settings(plan, stage)
    directives: list[str] = []
    if settings["dx_angstrom"] is not None:
        directives.append(f"  DX [angstrom] {settings['dx_angstrom']:.12g}")
    if settings["thermochemistry"]:
        directives.extend([
            "  THERMOCHEMISTRY T",
            f"  TC_TEMPERATURE [K] {settings['temperature_k']:.12g}",
            f"  TC_PRESSURE [Pa] {settings['pressure_pa']:.12g}",
        ])
    output_files = stage.get("output_files")
    output_files = output_files if isinstance(output_files, Mapping) else {}
    output_name = str(output_files.get("vibrational_analysis") or "vibrational_analysis.vibLog")
    if (
        not output_name.endswith(".vibLog")
        or not re.fullmatch(r"[A-Za-z0-9_.=-]+", output_name)
        or output_name in {"", ".", ".."}
    ):
        raise CalculationInputError(
            "vibrational_analysis output file must have a safe .vibLog basename",
            code="CP2K_VIBRATIONAL_OUTPUT_INVALID",
        )
    directives.extend([
        "  &PRINT",
        "    &PROGRAM_RUN_INFO ON",
        f"      FILENAME ={output_name}",
        "    &END PROGRAM_RUN_INFO",
        "  &END PRINT",
    ])
    fragment = (
        "&GLOBAL\n  RUN_TYPE ENERGY\n&END GLOBAL\n"
        "&VIBRATIONAL_ANALYSIS\n"
        + ("\n".join(directives) + "\n" if directives else "")
        + "&END VIBRATIONAL_ANALYSIS\n"
    )
    parsed_fragment = parse_to_ast(fragment)
    vib_key = next(
        (key for key in parsed_fragment if str(key).casefold().lstrip("+") == "vibrational_analysis"),
        None,
    )
    if vib_key is None:
        raise CalculationInputError(
            "cp2k-input-tools did not parse VIBRATIONAL_ANALYSIS",
            code="CP2K_GENERATED_DECK_INVALID",
        )
    tree[vib_key] = parsed_fragment[vib_key]


def _inject_cp2k_d3bj(text: str, configuration: Mapping[str, Any]) -> str:
    """Merge D3(BJ) into the CP2K AST and serialize the deck exactly once."""
    try:
        tree = parse_to_ast(text)
        _apply_cp2k_d3bj_ast(tree, configuration)
        return serialize_ast(tree)
    except Exception as exc:
        raise CalculationInputError(
            f"D3(BJ) AST construction failed: {type(exc).__name__}: {exc}",
            code="CP2K_BUILDER_RESULT_INVALID",
        ) from exc


def _remove_cp2k_center_coordinates(text: str) -> str:
    """Remove unsupported CENTER_COORDINATES sections through the AST."""
    try:
        tree = parse_to_ast(text)
        _remove_cp2k_center_coordinates_ast(tree)
        return serialize_ast(tree)
    except Exception as exc:
        raise CalculationInputError(
            f"CENTER_COORDINATES AST removal failed: {type(exc).__name__}: {exc}",
            code="CP2K_BUILDER_RESULT_INVALID",
        ) from exc


_CP2K_BS_GROUP_KEYS = {"kind_label", "element", "atom_indices", "alpha", "beta"}
_CP2K_BS_ORBITAL_KEYS = {"nel", "l", "n"}
_CP2K_KIND_TOKEN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.+-]*$")


def _cp2k_bs_error(message: str) -> CalculationInputError:
    return CalculationInputError(
        message,
        code="CP2K_BROKEN_SYMMETRY_INVALID",
    )


def _cp2k_integer_sequence(value: Any, label: str, *, minimum: int | None = None) -> list[int]:
    """Normalize an explicit integer or non-empty integer sequence for a CP2K keyword."""
    if isinstance(value, bool):
        raise _cp2k_bs_error(f"{label} must contain explicit integers")
    if isinstance(value, int):
        values = [value]
    elif isinstance(value, (list, tuple)):
        values = list(value)
    else:
        raise _cp2k_bs_error(f"{label} must be an integer or a non-empty integer list")
    if not values:
        raise _cp2k_bs_error(f"{label} must not be empty")
    normalized: list[int] = []
    for item in values:
        if isinstance(item, bool) or not isinstance(item, int):
            raise _cp2k_bs_error(f"{label} must contain only integers")
        if minimum is not None and item < minimum:
            raise _cp2k_bs_error(f"{label} values must be >= {minimum}")
        normalized.append(item)
    return normalized


def _normalize_cp2k_broken_symmetry(method: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Validate and normalize caller-supplied per-kind CP2K broken-symmetry data."""
    if "broken_symmetry" not in method:
        return []
    raw_groups = method.get("broken_symmetry")
    if not isinstance(raw_groups, (list, tuple)) or not raw_groups:
        raise _cp2k_bs_error("method.broken_symmetry must be a non-empty list of site groups")
    if method.get("uks") is not True:
        raise _cp2k_bs_error("method.broken_symmetry requires method.uks=true; refusing to ignore &BS in RKS")

    groups: list[dict[str, Any]] = []
    labels: set[str] = set()
    assigned_indices: set[int] = set()
    for group_index, raw_group in enumerate(raw_groups):
        prefix = f"method.broken_symmetry[{group_index}]"
        if not isinstance(raw_group, Mapping):
            raise _cp2k_bs_error(f"{prefix} must be an object")
        missing = sorted(_CP2K_BS_GROUP_KEYS - set(raw_group))
        unknown = sorted(set(raw_group) - _CP2K_BS_GROUP_KEYS)
        if missing or unknown:
            details = []
            if missing:
                details.append("missing " + ", ".join(missing))
            if unknown:
                details.append("unsupported " + ", ".join(unknown))
            raise _cp2k_bs_error(f"{prefix} has " + "; ".join(details))

        kind_label = raw_group.get("kind_label")
        element = raw_group.get("element")
        if (
            not isinstance(kind_label, str)
            or kind_label != kind_label.strip()
            or not _CP2K_KIND_TOKEN_RE.fullmatch(kind_label)
        ):
            raise _cp2k_bs_error(f"{prefix}.kind_label must be a non-empty CP2K token")
        if (
            not isinstance(element, str)
            or element != element.strip()
            or not _CP2K_KIND_TOKEN_RE.fullmatch(element)
        ):
            raise _cp2k_bs_error(f"{prefix}.element must be a non-empty element token")
        folded_label = kind_label.casefold()
        if folded_label in labels:
            raise _cp2k_bs_error(f"{prefix}.kind_label conflicts with another broken-symmetry KIND")
        labels.add(folded_label)

        raw_indices = raw_group.get("atom_indices")
        if not isinstance(raw_indices, (list, tuple)) or not raw_indices:
            raise _cp2k_bs_error(f"{prefix}.atom_indices must be a non-empty zero-based integer list")
        atom_indices: list[int] = []
        for atom_index in raw_indices:
            if isinstance(atom_index, bool) or not isinstance(atom_index, int) or atom_index < 0:
                raise _cp2k_bs_error(f"{prefix}.atom_indices must contain non-negative zero-based integers")
            if atom_index in atom_indices:
                raise _cp2k_bs_error(f"{prefix}.atom_indices contains duplicate index {atom_index}")
            if atom_index in assigned_indices:
                raise _cp2k_bs_error(f"{prefix}.atom_indices overlaps another broken-symmetry group at {atom_index}")
            atom_indices.append(atom_index)
            assigned_indices.add(atom_index)

        orbitals: dict[str, dict[str, list[int]]] = {}
        for spin in ("alpha", "beta"):
            raw_spin = raw_group.get(spin)
            if not isinstance(raw_spin, Mapping):
                raise _cp2k_bs_error(f"{prefix}.{spin} must explicitly provide nel, l and n")
            spin_missing = sorted(_CP2K_BS_ORBITAL_KEYS - set(raw_spin))
            spin_unknown = sorted(set(raw_spin) - _CP2K_BS_ORBITAL_KEYS)
            if spin_missing or spin_unknown:
                details = []
                if spin_missing:
                    details.append("missing " + ", ".join(spin_missing))
                if spin_unknown:
                    details.append("unsupported " + ", ".join(spin_unknown))
                raise _cp2k_bs_error(f"{prefix}.{spin} has " + "; ".join(details))
            values = {
                "nel": _cp2k_integer_sequence(raw_spin["nel"], f"{prefix}.{spin}.nel"),
                "l": _cp2k_integer_sequence(raw_spin["l"], f"{prefix}.{spin}.l", minimum=0),
                "n": _cp2k_integer_sequence(raw_spin["n"], f"{prefix}.{spin}.n", minimum=0),
            }
            lengths = {len(items) for items in values.values()}
            if len(lengths) != 1:
                raise _cp2k_bs_error(
                    f"{prefix}.{spin}.nel, l and n must have the same non-zero length"
                )
            orbitals[spin] = values

        groups.append({
            "kind_label": kind_label,
            "element": element,
            "atom_indices": atom_indices,
            "alpha": orbitals["alpha"],
            "beta": orbitals["beta"],
        })
    return groups


def _prepare_cp2k_broken_symmetry_builder_inputs(
    atoms: list[tuple[str, float, float, float]],
    kind_definitions: Mapping[str, Any],
    groups: list[dict[str, Any]],
    *,
    actual_elements: list[str] | None = None,
) -> tuple[list[tuple[str, float, float, float]], dict[str, dict[str, Any]]]:
    """Create distinct KIND labels while inheriting only explicit element parameters."""
    if not isinstance(kind_definitions, Mapping):
        raise _cp2k_bs_error("method.kind_definitions must be a mapping for broken symmetry")
    definitions: dict[str, dict[str, Any]] = {}
    for label, definition in kind_definitions.items():
        if not isinstance(label, str) or not isinstance(definition, Mapping):
            raise _cp2k_bs_error("every method.kind_definitions entry must be a named object")
        definitions[label] = dict(definition)
    if actual_elements is not None and len(actual_elements) != len(atoms):
        raise _cp2k_bs_error("structure element count differs from the resolved atom count")
    existing_labels = {label.casefold() for label in definitions}
    new_labels: set[str] = set()
    remapped: dict[int, str] = {}

    for group in groups:
        kind_label = group["kind_label"]
        folded_label = kind_label.casefold()
        if folded_label in existing_labels or folded_label in new_labels:
            raise _cp2k_bs_error(
                f"broken-symmetry kind_label {kind_label!r} conflicts with an existing &KIND"
            )
        new_labels.add(folded_label)

        inherited: set[tuple[str, str, str]] = set()
        for atom_index in group["atom_indices"]:
            if atom_index >= len(atoms):
                raise _cp2k_bs_error(
                    f"broken-symmetry atom index {atom_index} is outside the structure atom range 0..{len(atoms) - 1}"
                )
            source_kind = str(atoms[atom_index][0])
            source_definition = definitions.get(source_kind)
            if not isinstance(source_definition, Mapping):
                raise _cp2k_bs_error(
                    f"atom index {atom_index} uses KIND {source_kind!r} without an explicit method.kind_definitions entry"
                )
            source_element = source_definition.get("element")
            if not isinstance(source_element, str) or not source_element.strip():
                raise _cp2k_bs_error(
                    f"method.kind_definitions.{source_kind}.element is required to validate broken symmetry"
                )
            actual_element = (
                str(actual_elements[atom_index]).strip()
                if actual_elements is not None else source_element
            )
            if actual_element.casefold() != source_element.casefold():
                raise _cp2k_bs_error(
                    f"atom index {atom_index} has structure element {actual_element!r}, "
                    f"but its source &KIND maps to element {source_element!r}"
                )
            if actual_element.casefold() != group["element"].casefold():
                raise _cp2k_bs_error(
                    f"broken-symmetry group {kind_label!r} declares element {group['element']!r}, "
                    f"but atom index {atom_index} maps to element {source_element!r}"
                )
            basis_set = source_definition.get("basis_set")
            potential = source_definition.get("potential")
            if (
                not isinstance(basis_set, str) or not basis_set.strip()
                or any(character.isspace() for character in basis_set)
                or not isinstance(potential, str) or not potential.strip()
                or any(character.isspace() for character in potential)
            ):
                raise _cp2k_bs_error(
                    f"atom index {atom_index} requires explicit single-token BASIS_SET and POTENTIAL values"
                )
            inherited.add((source_element, basis_set, potential))
            remapped[atom_index] = kind_label

        if len(inherited) != 1:
            raise _cp2k_bs_error(
                f"broken-symmetry group {kind_label!r} spans KIND definitions with different element/BASIS_SET/POTENTIAL values"
            )
        element, basis_set, potential = next(iter(inherited))
        definitions[kind_label] = {
            "element": element,
            "basis_set": basis_set,
            "potential": potential,
        }

    remapped_atoms = [
        (remapped.get(index, str(kind)), float(x), float(y), float(z))
        for index, (kind, x, y, z) in enumerate(atoms)
    ]
    return remapped_atoms, definitions


def _cp2k_structure_element_symbols(
    plan: Any,
    context: Mapping[str, Any],
    atoms: list[tuple[str, float, float, float]],
    kind_definitions: Mapping[str, Any],
) -> list[str]:
    """Read actual structure elements where available; otherwise resolve explicit KIND declarations."""
    source_atoms = context.get("atoms")
    if hasattr(source_atoms, "get_chemical_symbols") and callable(source_atoms.get_chemical_symbols):
        symbols = [str(value) for value in source_atoms.get_chemical_symbols()]
        if len(symbols) != len(atoms):
            raise _cp2k_bs_error("ASE structure element count differs from resolved atom count")
        return symbols
    if source_atoms is None:
        structure = dict(getattr(plan, "structure", {}) or {})
        raw_path = structure.get("path") or context.get("structure_path")
        if raw_path:
            try:
                from ase.io import read
            except ImportError as exc:
                raise CalculationInputError(
                    "CP2K structure-element verification requires the approved ASE dependency",
                    code="CP2K_BUILDER_DEPENDENCY_UNAVAILABLE",
                ) from exc
            symbols = [str(value) for value in read(str(raw_path), index=0).get_chemical_symbols()]
            if len(symbols) != len(atoms):
                raise _cp2k_bs_error("ASE structure element count differs from resolved atom count")
            return symbols
    symbols: list[str] = []
    for kind, _x, _y, _z in atoms:
        definition = kind_definitions.get(str(kind))
        element = definition.get("element") if isinstance(definition, Mapping) else None
        if not isinstance(element, str) or not element.strip():
            raise _cp2k_bs_error(
                f"structure KIND {kind!r} has no explicit element in method.kind_definitions"
            )
        symbols.append(element)
    return symbols


def _rewrite_cp2k_coordinate_kind_labels(
    input_text: str,
    atoms: list[tuple[str, float, float, float]],
) -> str:
    """Bind COORD labels to the resolved atom order through the AST."""
    try:
        tree = parse_to_ast(input_text)
        _rewrite_cp2k_coordinate_kind_labels_ast(tree, atoms)
        return serialize_ast(tree)
    except CalculationInputError:
        raise
    except Exception as exc:
        raise _cp2k_bs_error(
            f"CP2K coordinate KIND-label AST update failed: {type(exc).__name__}: {exc}"
        ) from exc


def _inject_cp2k_broken_symmetry_sections(
    input_text: str,
    groups: list[dict[str, Any]],
) -> str:
    """Merge all broken-symmetry KIND occupations into one AST serialization."""
    try:
        tree = parse_to_ast(input_text)
        _inject_cp2k_broken_symmetry_ast(tree, groups)
        return serialize_ast(tree)
    except Exception as exc:
        raise _cp2k_bs_error(
            f"broken-symmetry AST construction failed: {type(exc).__name__}: {exc}"
        ) from exc


CP2K_REQUIRED_METHOD = {
    "xc", "basis_set", "pseudopotential", "cutoff_ry", "scf", "charge", "multiplicity",
    "kind_definitions", "basis_file_name", "potential_file_name", "rel_cutoff_ry",
    "poisson_solver", "cell_periodicity", "poisson_periodicity", "uks", "center_coordinates",
}

_CAPABILITY = BackendCapability(
    backend_id="cp2k",
    backend_version="1.0.0",
    input_formats=("cp2k_input",),
    operations=("cp2k.geo_opt", "cp2k.energy", "cp2k.vibrational_analysis"),
    capabilities=(
        "parse_input",
        "validate_input",
        "generate_input",
        "probe_runtime_version",
        "basis_potential_dependencies",
        "stage_specific_output_contracts",
    ),
    executable_names=("cp2k.psmp", "cp2k.popt", "cp2k.ssmp", "cp2k"),
    version_policy="exact-match-to-calculation-stage-tool_version",
    metadata={
        "input_syntax": "CP2K .inp",
        "validation": "pinned chem-scitoolkit validator or explicitly injected validator",
        "generator": "chem-scitoolkit CP2KInputBuilder.build_finite_system",
        "preview_state": "PREVIEW_NOT_FOR_EXECUTION",
        "lint_pass_semantics": "technical-only; not scientific approval or execution authorization",
    },
)


def _advisor_audit_summary(audit: Any) -> dict[str, Any] | None:
    if not isinstance(audit, Mapping):
        return None
    return {
        "status": audit.get("status"),
        "passed": bool(audit.get("passed")),
        "diagnostics": [
            {
                "code": item.get("code"),
                "severity": item.get("severity"),
                "message": item.get("message"),
            }
            for item in audit.get("diagnostics", [])
            if isinstance(item, Mapping)
        ],
        "metrics": dict(audit.get("metrics") or {}),
    }


def refine_cp2k_generated_input(
    draft: str,
    *,
    geometry: Mapping[str, Any],
    resources: Mapping[str, Any] | None = None,
    group_policy: Mapping[str, Any] | None = None,
    comparison_group_id: str | None = None,
    method: Mapping[str, Any] | None = None,
    task_type: Any = None,
    restart_bindings: Mapping[str, Any] | None = None,
    local_paths: Mapping[str, str | Path] | None = None,
    expected_parent_run_id: str | None = None,
) -> dict[str, Any]:
    """Apply generic input policy, then the one-pass CP2K advisor.

    This function never writes files and never raises for an advisor decision.
    On NEEDS_OWNER_DECISION the original draft is returned unchanged so callers
    can persist the structured decision without registering or preparing bytes.
    Restart lineage errors are fail-closed contract errors and are allowed to
    propagate before any draft can be registered.
    """
    policy_receipt: dict[str, Any] | None = None
    policy_draft = draft
    if method is not None or task_type is not None or restart_bindings:
        bindings = dict(restart_bindings) if isinstance(restart_bindings, Mapping) else {}
        policy_receipt = apply_cp2k_input_policy(
            draft,
            system=geometry,
            method=method,
            task_type=task_type,
            resources=resources,
            restart_binding=bindings.get("restart_artifact"),
            wfn_binding=bindings.get("wfn_artifact"),
            local_paths=local_paths,
            expected_parent_run_id=expected_parent_run_id,
            group_policy=group_policy,
        )
        policy_draft = str(policy_receipt.get("deck", draft))
        policy_receipt = {key: value for key, value in policy_receipt.items() if key != "deck"}
    result = refine_cp2k_draft_once(
        policy_draft, geometry, resources, group_policy=group_policy,
        task_type=task_type,
    )
    status = str(result.get("status") or "NEEDS_OWNER_DECISION")
    audit_before = result.get("audit_before")
    audit_after = result.get("audit_after")
    policy = group_policy if isinstance(group_policy, Mapping) else {}
    locked_fields = list(
        policy.get("group_locked_fields")
        or policy.get("locked_fields")
        or []
    )
    metrics = {}
    if isinstance(audit_after, Mapping):
        metrics = dict(audit_after.get("metrics") or {})
    if not metrics and isinstance(audit_before, Mapping):
        metrics = dict(audit_before.get("metrics") or {})
    receipt = {
        "schema_version": "1.0.0",
        "status": status,
        "revision_count": int(result.get("revision_count") or 0),
        "rewrite_before_summary": _advisor_audit_summary(audit_before),
        "rewrite_after_summary": _advisor_audit_summary(audit_after),
        "change_summary": list(result.get("change_summary") or []),
        "grid_memory_estimate": metrics,
        "comparison_group_id": (
            str(comparison_group_id or policy.get("group_id") or "")
            or None
        ),
        "locked_fields": locked_fields,
        "owner_options": list(result.get("owner_options") or []),
        "cp2k_input_policy_receipt": policy_receipt,
    }
    accepted = status in {"PASS", "PASS_AFTER_REWRITE"}
    return {
        "status": status,
        "draft": result.get("draft", draft) if accepted else draft,
        "geometry": result.get("geometry", geometry) if accepted else geometry,
        "resources": result.get("resources", dict(resources or {})) if accepted else dict(resources or {}),
        "cp2k_advisor_receipt": receipt,
        "owner_decision_required": not accepted,
    }


class CP2KGeneratedDraft(str):
    """String-compatible generated deck carrying its non-authorizing advisor receipt."""

    def __new__(cls, value: str, *, generation_status: str, receipt: Mapping[str, Any],
                resources: Mapping[str, Any] | None = None):
        instance = str.__new__(cls, value)
        instance.generation_status = str(generation_status)
        instance.cp2k_advisor_receipt = dict(receipt)
        # Preserve the exact resource context that produced this deck so
        # callers can audit MPI/grid decisions against the registered receipt.
        instance.resources = dict(resources or {})
        return instance





def _positive_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        number = float(value)
        return math.isfinite(number) and number > 0
    except (TypeError, ValueError, OverflowError):
        return False


def _strip_cp2k_comment(line: str) -> str:
    quoted = False
    quote_char = ""
    for index, char in enumerate(line):
        if char in {"'", '"'}:
            if not quoted:
                quoted, quote_char = True, char
            elif char == quote_char:
                quoted, quote_char = False, ""
        elif char in {"!", "#"} and not quoted:
            return line[:index]
    return line


def _parse_cp2k_text(text: str) -> dict[str, Any]:
    stack: list[str] = []
    sections: list[str] = []
    includes: list[str] = []
    run_types: list[str] = []
    line_errors: list[str] = []
    vibrational_units = {
        "DX": "angstrom",
        "TC_TEMPERATURE": "K",
        "TC_PRESSURE": "Pa",
    }
    cp2k_number = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"

    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        # This scanner checks section/RUN_TYPE structure and VIB unit ordering;
        # the pinned linter remains responsible for complete CP2K syntax and semantics.
        line = _strip_cp2k_comment(raw_line).strip()
        if not line:
            continue
        include_match = re.match(r"^@INCLUDE\s+(.+?)\s*$", line, flags=re.IGNORECASE)
        if include_match:
            includes.append(include_match.group(1).strip().strip('"'))
        section_match = re.match(r"^&([A-Za-z][A-Za-z0-9_]*)(?:\s+(.*))?$", line)
        if section_match:
            section_name = section_match.group(1).upper()
            tail = (section_match.group(2) or "").strip()
            if section_name == "END":
                closing_name = tail.split()[0].upper() if tail else None
                if not stack:
                    line_errors.append(f"line {line_number}: unexpected &END")
                else:
                    opening_name = stack.pop()
                    if closing_name and closing_name != opening_name:
                        line_errors.append(
                            f"line {line_number}: &END {closing_name} closes &{opening_name}"
                        )
            else:
                sections.append(section_name)
                stack.append(section_name)
            continue
        if stack and stack[-1] == "VIBRATIONAL_ANALYSIS":
            directive_match = re.match(
                r"^(DX|TC_TEMPERATURE|TC_PRESSURE)\b(.*)$",
                line,
                flags=re.IGNORECASE,
            )
            if directive_match:
                keyword = directive_match.group(1).upper()
                unit = vibrational_units[keyword]
                expected_value = rf"\s+\[{re.escape(unit)}\]\s+{cp2k_number}\s*"
                if re.fullmatch(
                    expected_value,
                    directive_match.group(2),
                    flags=re.IGNORECASE,
                ) is None:
                    line_errors.append(
                        f"line {line_number}: {keyword} must use [{unit}] before its numeric value"
                    )
        run_match = re.match(r"^RUN_TYPE\s+([^\s]+)", line, flags=re.IGNORECASE)
        if run_match and stack == ["GLOBAL"]:
            run_types.append(run_match.group(1).upper())

    if stack:
        line_errors.append("unclosed CP2K section(s): " + ", ".join("&" + x for x in stack))
    if not sections:
        line_errors.append("no CP2K input sections were found")
    if "GLOBAL" not in sections:
        line_errors.append("CP2K input is missing the &GLOBAL section")
    if not run_types:
        line_errors.append("CP2K &GLOBAL RUN_TYPE is required")
    elif len(run_types) > 1:
        line_errors.append("CP2K input declares multiple RUN_TYPE values")
    elif run_types[0] not in {"GEO_OPT", "ENERGY", "VIBRATIONAL_ANALYSIS"}:
        line_errors.append(
            f"CP2K RUN_TYPE {run_types[0]!r} is not supported by the registered workflow backend"
        )

    return {
        "status": "FAIL" if line_errors else "PASS",
        "sections": sections,
        "includes": includes,
        "run_type": run_types[0] if run_types else None,
        "line_count": len(text.splitlines()),
        "errors": line_errors,
    }


def _mapping_path(mapping: Mapping[str, Any], path: str) -> Any:
    current: Any = mapping
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return current


def cp2k_vibrational_analysis_settings(
    plan: Any, stage: Mapping[str, Any],
) -> dict[str, Any]:
    """Resolve explicit finite-difference and thermochemistry settings from a Plan."""
    method = dict(getattr(plan, "method", {}) or {})
    stage_parameters = stage.get("parameters")
    stage_parameters = stage_parameters if isinstance(stage_parameters, Mapping) else {}
    candidates = [
        value for value in (
            stage.get("vibrational_analysis"),
            stage.get("vibrations"),
            stage_parameters.get("vibrational_analysis"),
            method.get("vibrational_analysis"),
            method.get("vib"),
        ) if isinstance(value, Mapping)
    ]
    candidates.extend([stage_parameters, stage, method])
    def first_value(*paths: str) -> Any:
        for candidate in candidates:
            for path in paths:
                value = _mapping_path(candidate, path)
                if value is not None:
                    return value
        return None

    def positive_number(name: str, value: Any) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise CalculationInputError(
                f"{name} must be a finite positive number",
                code="CP2K_VIBRATIONAL_PARAMETER_INVALID",
            )
        try:
            normalized = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise CalculationInputError(
                f"{name} must be a finite positive number",
                code="CP2K_VIBRATIONAL_PARAMETER_INVALID",
            ) from exc
        if not math.isfinite(normalized) or normalized <= 0:
            raise CalculationInputError(
                f"{name} must be a finite positive number",
                code="CP2K_VIBRATIONAL_PARAMETER_INVALID",
            )
        return normalized

    dx_angstrom = positive_number(
        "vib.displacement_angstrom",
        first_value(
            "dx_angstrom", "displacement_angstrom", "dx", "DX",
            "vib.displacement_angstrom",
        ),
    )
    temperature_k = positive_number(
        "thermochemistry.temperature_k",
        first_value("temperature_k", "tc_temperature", "thermochemistry.temperature_k"),
    )
    pressure_pa = positive_number(
        "thermochemistry.pressure_pa",
        first_value("pressure_pa", "tc_pressure", "thermochemistry.pressure_pa"),
    )
    thermo_value = first_value(
        "thermochemistry.enabled", "compute_thermochemistry", "thermochemistry",
    )
    if isinstance(thermo_value, Mapping):
        thermo_value = thermo_value.get("enabled")
    if thermo_value is not None and not isinstance(thermo_value, bool):
        raise CalculationInputError(
            "thermochemistry must be an explicit boolean",
            code="CP2K_VIBRATIONAL_PARAMETER_INVALID",
        )
    thermochemistry = (
        bool(thermo_value)
        if thermo_value is not None
        else temperature_k is not None or pressure_pa is not None
    )
    if thermochemistry and (temperature_k is None or pressure_pa is None):
        raise CalculationInputError(
            "thermochemistry requires explicit temperature_k and pressure_pa in the frozen Plan",
            code="CP2K_VIBRATIONAL_PARAMETER_MISSING",
        )
    if not thermochemistry and (temperature_k is not None or pressure_pa is not None):
        raise CalculationInputError(
            "temperature_k/pressure_pa were declared while thermochemistry is disabled",
            code="CP2K_VIBRATIONAL_PARAMETER_INVALID",
        )
    return {
        "dx_angstrom": dx_angstrom,
        "temperature_k": temperature_k,
        "pressure_pa": pressure_pa,
        "thermochemistry": thermochemistry,
        "frozen_atom_policy": first_value("frozen_atom_policy", "vib.frozen_atom_policy"),
        "reference_electronic_method": first_value(
            "reference_electronic_method", "energy.reference_electronic_method",
        ),
        "reference_geometry_policy": first_value(
            "reference_geometry_policy", "energy.reference_geometry_policy",
        ),
    }


def add_cp2k_vibrational_analysis_section(
    input_text: str, plan: Any, stage: Mapping[str, Any],
) -> str:
    """Insert the CP2K top-level VIBRATIONAL_ANALYSIS section exactly once."""
    if not isinstance(input_text, str):
        raise CalculationInputError(
            "CP2K vibrational-analysis deck must be text",
            code="CP2K_GENERATED_DECK_INVALID",
        )
    if re.search(r"(?im)^\s*&VIBRATIONAL_ANALYSIS\b", input_text):
        raise CalculationInputError(
            "CP2K Builder already emitted &VIBRATIONAL_ANALYSIS; refusing duplicate or implicit settings",
            code="CP2K_GENERATED_DECK_INVALID",
        )
    if re.search(r"(?im)^\s*&(?:MOTION|GEO_OPT)\b", input_text):
        raise CalculationInputError(
            "VIBRATIONAL_ANALYSIS input must not contain unrelated &MOTION or &GEO_OPT sections",
            code="CP2K_GENERATED_DECK_INVALID",
        )
    run_type_lines = list(re.finditer(
        r"(?im)^(?P<indent>[ \t]*)RUN_TYPE[ \t]+(?P<value>[^ \t\r\n]+)(?P<tail>[ \t]*(?:!.*)?)$",
        input_text,
    ))
    if len(run_type_lines) != 1:
        raise CalculationInputError(
            "CP2K vibrational-analysis base deck must declare exactly one RUN_TYPE in &GLOBAL",
            code="CP2K_GENERATED_DECK_INVALID",
        )
    run_type_match = run_type_lines[0]
    source_run_type = run_type_match.group("value").upper()
    if source_run_type not in {"ENERGY", "ENERGY_FORCE", "VIBRATIONAL_ANALYSIS"}:
        raise CalculationInputError(
            f"cannot promote CP2K base RUN_TYPE {source_run_type!r} to VIBRATIONAL_ANALYSIS",
            code="CP2K_GENERATED_DECK_INVALID",
        )
    if source_run_type != "VIBRATIONAL_ANALYSIS":
        replacement = (
            run_type_match.group("indent")
            + "RUN_TYPE VIBRATIONAL_ANALYSIS"
            + run_type_match.group("tail")
        )
        input_text = (
            input_text[:run_type_match.start()]
            + replacement
            + input_text[run_type_match.end():]
        )
    settings = cp2k_vibrational_analysis_settings(plan, stage)
    directives: list[str] = []
    if settings["dx_angstrom"] is not None:
        directives.append(f"  DX [angstrom] {settings['dx_angstrom']:.12g}")
    if settings["thermochemistry"]:
        directives.extend([
            "  THERMOCHEMISTRY T",
            f"  TC_TEMPERATURE [K] {settings['temperature_k']:.12g}",
            f"  TC_PRESSURE [Pa] {settings['pressure_pa']:.12g}",
        ])
    output_files = stage.get("output_files")
    output_files = output_files if isinstance(output_files, Mapping) else {}
    output_name = str(output_files.get("vibrational_analysis") or "vibrational_analysis.vibLog")
    if not output_name.endswith(".vibLog"):
        raise CalculationInputError(
            "vibrational_analysis output file must use the CP2K .vibLog extension",
            code="CP2K_VIBRATIONAL_OUTPUT_INVALID",
        )
    if not re.fullmatch(r"[A-Za-z0-9_.=-]+", output_name) or output_name in {"", ".", ".."}:
        raise CalculationInputError(
            "vibrational_analysis output file must have a safe .vibLog basename",
            code="CP2K_VIBRATIONAL_OUTPUT_INVALID",
        )
    directives.extend([
        "  &PRINT",
        "    &PROGRAM_RUN_INFO ON",
        f"      FILENAME ={output_name}",
        "    &END PROGRAM_RUN_INFO",
        "  &END PRINT",
    ])
    block = "&VIBRATIONAL_ANALYSIS\n" + (
        "\n".join(directives) + "\n" if directives else ""
    ) + "&END VIBRATIONAL_ANALYSIS\n"
    marker = re.search(r"(?im)^\s*&END\s+GLOBAL\b[^\r\n]*(?:\r?\n|$)", input_text)
    if marker is None:
        raise CalculationInputError(
            "CP2K vibrational-analysis deck is missing the closing &END GLOBAL marker",
            code="CP2K_GENERATED_DECK_INVALID",
        )
    return input_text[:marker.end()] + block + input_text[marker.end():]


class CP2KCalculationInputBackend:
    """CP2K-specific parser, validator/linter, deck generator and version probe."""

    capability = _CAPABILITY

    @staticmethod
    def _effective_method(plan: Any, stage: Mapping[str, Any]) -> dict[str, Any]:
        method = dict(getattr(plan, "method", {}) or {})
        overrides = stage.get("method_overrides")
        if overrides is None:
            return method
        if not isinstance(overrides, Mapping):
            raise CalculationInputError(
                "Calculation stage method_overrides must be a mapping",
                code="CP2K_STAGE_METHOD_OVERRIDE_INVALID",
            )
        allowed = {
            "charge", "multiplicity", "uks", "open_shell", "is_metal",
            "strict_diagonalization", "band_gap_ev", "scf", "smearing", "added_mos", "broken_symmetry",
        }
        unknown = sorted(set(overrides) - allowed)
        if unknown:
            raise CalculationInputError(
                "Calculation stage contains unsupported scientific method override(s): "
                + ", ".join(unknown),
                code="CP2K_STAGE_METHOD_OVERRIDE_INVALID",
            )
        for key, value in overrides.items():
            if key == "scf":
                if not isinstance(value, Mapping):
                    raise CalculationInputError(
                        "stage method_overrides.scf must be a mapping",
                        code="CP2K_STAGE_METHOD_OVERRIDE_INVALID",
                    )
                unknown_scf = sorted(set(value) - {"method", "eps_scf", "max_scf"})
                if unknown_scf:
                    raise CalculationInputError(
                        "stage SCF override contains unsupported fields: " + ", ".join(unknown_scf),
                        code="CP2K_STAGE_METHOD_OVERRIDE_INVALID",
                    )
                method["scf"] = {**dict(method.get("scf") or {}), **dict(value)}
            elif key == "smearing":
                method["smearing_enabled"] = bool(value)
            else:
                method[key] = value
        return method

    def validate_plan(self, plan: Any) -> list[str]:
        issues: list[str] = []
        calculations = tuple(getattr(plan, "calculations", ()) or ())
        metadata = dict(getattr(plan, "metadata", {}) or {})
        spin_contract = metadata.get("spin_branch_contract")
        spin_contract_valid = isinstance(spin_contract, Mapping)
        declared_branches = {
            str(item.get("spin_branch_id")): item
            for item in (spin_contract.get("branches") or [])
            if isinstance(item, Mapping) and item.get("spin_branch_id")
        } if spin_contract_valid else {}
        branch_stage_operations: dict[str, list[str]] = {}
        if spin_contract_valid:
            cycle_id = str(spin_contract.get("cycle_id") or "")
            multiplicities = spin_contract.get("multiplicities")
            if (
                not cycle_id
                or not isinstance(multiplicities, list)
                or len(multiplicities) < 2
                or len(set(multiplicities)) != len(multiplicities)
                or set(declared_branches) != {f"multiplicity-{value}" for value in multiplicities}
            ):
                issues.append("spin_branch_contract must declare a unique cycle_id and one branch for each approved multiplicity")
            for branch_id, branch in declared_branches.items():
                multiplicity = branch.get("multiplicity")
                if isinstance(multiplicity, bool) or not isinstance(multiplicity, int) or multiplicity < 1:
                    issues.append(f"spin_branch_contract branch {branch_id!r} has an invalid multiplicity")
        base_charge = (getattr(plan, "method", {}) or {}).get("charge")
        for stage in calculations:
            overrides = stage.get("method_overrides")
            branch_id = str(stage.get("spin_branch_id") or "")
            try:
                effective_stage_method = self._effective_method(plan, stage)
                _normalize_cp2k_broken_symmetry(effective_stage_method)
            except CalculationInputError as exc:
                issues.append(f"{stage.get('id')}: {exc.code}: {exc}")
            if overrides is not None:
                broken_symmetry_only_override = (
                    isinstance(overrides, Mapping)
                    and set(overrides) == {"broken_symmetry"}
                    and not branch_id
                )
                if broken_symmetry_only_override:
                    pass
                elif not spin_contract_valid:
                    issues.append(f"{stage.get('id')}: method_overrides require a verified spin_branch_contract")
                else:
                    branch = declared_branches.get(branch_id, {})
                    branch_scf_method = str(branch.get("scf_method") or "").upper()
                    branch_smearing = branch.get("smearing")
                    expected_added_mos = branch.get("added_mos")
                    overrides_valid = (
                        str(stage.get("adsorption_cycle_id") or "") == str(spin_contract.get("cycle_id") or "")
                        and stage.get("spin_multiplicity") == branch.get("multiplicity")
                        and isinstance(overrides, Mapping)
                        and overrides.get("multiplicity") == stage.get("spin_multiplicity")
                        and overrides.get("charge") == base_charge
                        and overrides.get("uks") is branch.get("open_shell")
                        and overrides.get("is_metal") is branch.get("is_metal")
                        and overrides.get("strict_diagonalization") is branch.get("strict_diagonalization")
                        and overrides.get("open_shell") is branch.get("open_shell")
                        and overrides.get("smearing") is branch_smearing
                        and isinstance(overrides.get("scf"), Mapping)
                        and str(overrides["scf"].get("method") or "").upper() == branch_scf_method
                        and (
                            branch_scf_method != "DIAGONALIZATION"
                            or (
                                isinstance(expected_added_mos, int) and expected_added_mos > 0
                                and overrides.get("added_mos") == expected_added_mos
                            )
                        )
                    )
                    if not overrides_valid:
                        issues.append(f"{stage.get('id')}: spin branch is not bound to its Owner-approved electronic-state/solver route")
                    else:
                        branch_stage_operations.setdefault(branch_id, []).append(
                            str(stage.get("operation") or "")
                        )
            elif spin_contract_valid and stage.get("spin_branch_id"):
                issues.append(f"{stage.get('id')}: spin branch stage is missing its Owner-bound method_overrides")
        if spin_contract_valid:
            for branch_id, operations in branch_stage_operations.items():
                if (
                    operations.count("cp2k.geo_opt") != 1
                    or operations.count("cp2k.energy") != 1
                    or any(operation not in {"cp2k.geo_opt", "cp2k.energy", "cp2k.vibrational_analysis"} for operation in operations)
                ):
                    issues.append(f"spin branch {branch_id!r} must contain exactly one GEO_OPT and one ENERGY operation; only optional VIBRATIONAL_ANALYSIS stages may be additional")
            if set(branch_stage_operations) != set(declared_branches):
                issues.append("spin_branch_contract does not cover every declared branch stage")
        analysis = dict(getattr(plan, "analysis", {}) or {})
        if not analysis.get("operation"):
            issues.append("analysis.operation is required for a full CP2K plan")
        calculations = tuple(getattr(plan, "calculations", ()) or ())
        if any(item.get("operation") == "cp2k.geo_opt" for item in calculations):
            quality_gates = dict(getattr(plan, "quality_gates", {}) or {})
            if "geo_opt_converged" not in quality_gates:
                issues.append("quality_gates.geo_opt_converged rule is required for CP2K GEO_OPT")
        for stage in calculations:
            if stage.get("operation") == "cp2k.vibrational_analysis":
                try:
                    cp2k_vibrational_analysis_settings(plan, stage)
                except CalculationInputError as exc:
                    issues.append(f"{stage.get('id')}: {exc.code}: {exc}")
        method = dict(getattr(plan, "method", {}) or {})
        missing = sorted(CP2K_REQUIRED_METHOD - set(method))
        if "basis_set_file_name" in method:
            missing = [name for name in missing if name != "basis_file_name"]
        if missing:
            issues.append("missing scientific method fields: " + ", ".join(missing))
        try:
            _cp2k_file_name_tokens(
                method.get("basis_set_file_name", method.get("basis_file_name")),
                "method.basis_set_file_name",
            )
        except ValueError as exc:
            issues.append(str(exc))
        try:
            _cp2k_file_name_tokens(
                method.get("potential_file_name"),
                "method.potential_file_name",
            )
        except ValueError as exc:
            issues.append(str(exc))
        if not isinstance(method.get("scf"), Mapping):
            issues.append("CP2K method.scf must be an object")
        else:
            for key in ("method", "eps_scf", "max_scf"):
                if key not in method["scf"]:
                    issues.append(f"method.scf.{key} is required")
        kind_definitions = method.get("kind_definitions")
        if not isinstance(kind_definitions, Mapping) or not kind_definitions:
            issues.append("method.kind_definitions must define each KIND explicitly")
        else:
            for label, definition in kind_definitions.items():
                if not isinstance(definition, Mapping) or any(
                    not definition.get(key) for key in ("element", "basis_set", "potential")
                ):
                    issues.append(
                        f"CP2K method.kind_definitions.{label} requires element, basis_set and potential"
                    )

        structure = dict(getattr(plan, "structure", {}) or {})
        cell = structure.get("cell")
        if not isinstance(cell, Mapping) or any(
            cell.get(key) is None for key in ("a", "b", "c", "alpha", "beta", "gamma")
        ):
            issues.append(
                "structure.cell must explicitly provide a, b, c, alpha, beta and gamma"
            )
        else:
            for key in ("a", "b", "c"):
                if not _positive_number(cell.get(key)):
                    issues.append(f"structure.cell.{key} must be positive and finite")
            for key in ("alpha", "beta", "gamma"):
                angle = cell.get(key)
                try:
                    numeric_angle = float(angle)
                    if isinstance(angle, bool) or not math.isfinite(numeric_angle) or not 0 < numeric_angle < 180:
                        issues.append(f"structure.cell.{key} must be finite and strictly between 0 and 180")
                except (TypeError, ValueError, OverflowError):
                    issues.append(f"structure.cell.{key} must be finite and strictly between 0 and 180")

        for key in ("cell_periodicity", "poisson_periodicity"):
            if str(method.get(key, "")).upper() not in {
                "NONE", "X", "Y", "Z", "XY", "XZ", "YZ", "XYZ"
            }:
                issues.append(f"CP2K method.{key} must explicitly declare CP2K periodicity")
        for key in ("cutoff_ry", "rel_cutoff_ry"):
            value = method.get(key)
            if not _positive_number(value):
                issues.append(f"method.{key} must be positive and finite")
            else:
                try:
                    if float(value) != int(float(value)):
                        issues.append(f"method.{key} must be an integer CP2K cutoff")
                except (TypeError, ValueError, OverflowError):
                    issues.append(f"method.{key} must be an integer CP2K cutoff")
        try:
            charge = method.get("charge")
            if isinstance(charge, bool) or int(charge) != charge:
                issues.append("method.charge must be an integer")
        except (TypeError, ValueError, OverflowError):
            issues.append("CP2K method.charge must be an integer")
        try:
            multiplicity = method.get("multiplicity")
            if isinstance(multiplicity, bool) or int(multiplicity) != float(multiplicity) or int(multiplicity) < 1:
                issues.append("method.multiplicity must be an integer >= 1")
        except (TypeError, ValueError, OverflowError):
            issues.append("method.multiplicity must be an integer >= 1")
        if not isinstance(method.get("uks"), bool):
            issues.append("method.uks must be explicitly true or false")
        if not isinstance(method.get("center_coordinates"), bool):
            issues.append("method.center_coordinates must be explicitly true or false")
        if str(method.get("poisson_solver", "")).upper() not in {"MT", "WAVELET", "ANALYTIC"}:
            issues.append("method.poisson_solver must explicitly be MT, WAVELET or ANALYTIC")

        scf = method.get("scf")
        if isinstance(scf, Mapping):
            if not _positive_number(scf.get("eps_scf")):
                issues.append("method.scf.eps_scf must be positive and finite")
            try:
                max_scf = scf.get("max_scf")
                if isinstance(max_scf, bool) or int(max_scf) != float(max_scf) or int(max_scf) < 1:
                    issues.append("method.scf.max_scf must be an integer >= 1")
            except (TypeError, ValueError, OverflowError):
                issues.append("method.scf.max_scf must be an integer >= 1")
            if str(scf.get("method", "")).upper() not in {"OT", "DIAGONALIZATION"}:
                issues.append("CP2K method.scf.method must be OT or DIAGONALIZATION")

        calculations = tuple(getattr(plan, "calculations", ()) or ())
        for stage in calculations:
            operation = str(stage.get("operation") or "")
            if operation not in self.capability.operations:
                continue
            if not str(stage.get("tool_version") or "").strip():
                issues.append(f"{stage.get('id')}: CP2K tool_version is required")
            output_files = stage.get("output_files")
            if not isinstance(output_files, Mapping) or not output_files.get("cp2k_output"):
                issues.append(f"{stage.get('id')}: CP2K output_files.cp2k_output is required")
            else:
                required_files = ["cp2k_output"]
                if operation == "cp2k.geo_opt":
                    required_files.append("optimized_structure")
                elif operation == "cp2k.vibrational_analysis":
                    required_files.append("vibrational_analysis")
                for output_key in required_files:
                    output_name = str(output_files.get(output_key) or "")
                    normalized_name = output_name.replace("\\", "/")
                    if (
                        not output_name
                        or "\n" in output_name
                        or "\r" in output_name
                        or "/" in normalized_name
                        or normalized_name in {".", ".."}
                        or re.match(r"^[A-Za-z]:", normalized_name)
                        or not re.fullmatch(r"[A-Za-z0-9_.=-]+", normalized_name)
                    ):
                        issues.append(
                            f"{stage.get('id')}: output_files.{output_key} must be a safe basename"
                        )
                if operation == "cp2k.vibrational_analysis":
                    vibration_output = str(output_files.get("vibrational_analysis") or "")
                    if not vibration_output.endswith(".vibLog"):
                        issues.append(
                            f"{stage.get('id')}: output_files.vibrational_analysis must end with '.vibLog'"
                        )
        return issues

    def validate_supplied_input_plan(self, plan: Any) -> list[str]:
        """Check only the plan fields needed to validate an already-supplied deck."""
        issues: list[str] = []
        for stage in tuple(getattr(plan, "calculations", ()) or ()):
            operation = str(stage.get("operation") or "")
            if operation in self.capability.operations and not str(stage.get("tool_version") or "").strip():
                issues.append(
                    f"{stage.get('id')}: CP2K tool_version is required to validate supplied input"
                )
        return issues

    def parse_input(
        self, input_path: Path, *, format_id: str, context: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if format_id != "cp2k_input":
            return {
                "status": "BLOCKED",
                "reason": f"CP2K backend does not parse format {format_id!r}",
            }
        try:
            text = input_path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            return {"status": "FAIL", "reason": f"CP2K input is not valid UTF-8: {exc}"}
        except OSError as exc:
            return {"status": "BLOCKED", "reason": f"CP2K input cannot be read: {exc}"}
        parsed = _parse_cp2k_text(text)
        syntax = validate_cp2k_deck_syntax(
            text,
            cp2k_version=context.get("cp2k_version") or context.get("runtime_version") or context.get("tool_version"),
            strict=True,
        )
        parsed["syntax_validation"] = {key: value for key, value in syntax.items() if key != "ast"}
        if syntax.get("status") != "PASS":
            parsed["status"] = syntax.get("status", "FAIL")
            parsed.setdefault("errors", []).extend(syntax.get("errors") or ["CP2K AST syntax validation did not pass"])
        parsed["format_id"] = format_id
        parsed["input_path"] = str(input_path)
        return parsed

    def _load_validator(self, context: Mapping[str, Any]):
        validator = context.get("cp2k_validator") or context.get("validator")
        if callable(validator):
            return validator
        source_root = context.get("chem_scitoolkit_source_root")
        if source_root:
            from ..integrations.chem_scitoolkit import build_chem_scitoolkit_integration
            integration = build_chem_scitoolkit_integration(source_root)
            return integration["validator"]
        return None

    def validate_input(
        self, input_path: Path, *, format_id: str,
        parsed: Mapping[str, Any], context: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if format_id != "cp2k_input":
            return {
                "status": "BLOCKED",
                "reason": f"CP2K validator does not support format {format_id!r}",
            }
        if str(parsed.get("status", "")).upper() != "PASS":
            return {"status": parsed.get("status", "FAIL"), "reason": "CP2K parser or AST syntax validation did not pass", "errors": parsed.get("errors", [])}
        try:
            final_text = Path(input_path).read_text(encoding="utf-8")
            syntax = validate_cp2k_deck_syntax(
                final_text,
                cp2k_version=context.get("cp2k_version") or context.get("runtime_version") or context.get("tool_version"),
                strict=True,
            )
            if syntax.get("status") != "PASS":
                return {"status": syntax.get("status", "FAIL"), "reason": "CP2K XML-schema AST/cp2klint validation did not pass", "errors": syntax.get("errors", [])}
            coordinate_check = validate_cp2k_coordinate_bounds(final_text)
        except (OSError, UnicodeError, ValueError) as exc:
            return {"status": "FAIL", "reason": f"CP2K finite-cell coordinate check failed: {type(exc).__name__}: {exc}"}
        if not coordinate_check.get("passed", False):
            return {
                "status": "FAIL",
                "reason": "CP2K PERIODIC NONE atom coordinates are outside &CELL/vacuum-margin bounds or cannot be verified",
                "coordinate_check": coordinate_check,
            }
        expected_run_type = {
            "cp2k.geo_opt": "GEO_OPT",
            "cp2k.energy": "ENERGY",
            "cp2k.vibrational_analysis": "VIBRATIONAL_ANALYSIS",
        }.get(str(context.get("operation") or ""))
        if expected_run_type and str(parsed.get("run_type") or "").upper() != expected_run_type:
            return {
                "status": "FAIL",
                "reason": (
                    f"CP2K deck RUN_TYPE {parsed.get('run_type')!r} does not match "
                    f"CalculationPlan operation {context.get('operation')!r}"
                ),
            }
        try:
            validator = self._load_validator(context)
        except Exception as exc:
            return {
                "status": "BLOCKED",
                "reason": f"pinned CP2K linter could not be loaded: {type(exc).__name__}: {exc}",
            }
        if not callable(validator):
            return {
                "status": "BLOCKED",
                "reason": (
                    "CP2K linter is unavailable: supply cp2k_validator or "
                    "chem_scitoolkit_source_root for the pinned validator"
                ),
            }
        try:
            parameters = inspect.signature(validator).parameters
            kwargs: dict[str, Any] = {}
            if "input_path" in parameters:
                kwargs["input_path"] = input_path
            if "base_dir" in parameters:
                kwargs["base_dir"] = Path(input_path).parent
            result = validator(**kwargs) if kwargs else validator(str(input_path))
        except (FileNotFoundError, PermissionError, TimeoutError) as exc:
            return {
                "status": "BLOCKED",
                "reason": f"CP2K linter runtime is unavailable: {type(exc).__name__}: {exc}",
            }
        except OSError as exc:
            return {
                "status": "BLOCKED",
                "reason": f"CP2K linter could not execute: {type(exc).__name__}: {exc}",
            }
        except Exception as exc:
            return {
                "status": "FAIL",
                "reason": f"CP2K linter raised {type(exc).__name__}: {exc}",
            }
        if not isinstance(result, Mapping):
            return {
                "status": "BLOCKED",
                "reason": "CP2K linter returned a non-mapping result",
                "raw_result": repr(result),
            }
        raw_status = str(result.get("status") or "").strip().lower()
        failed = result.get("passed") is False or raw_status in {
            "failed", "fail", "invalid", "error", "unsupported"
        }
        passed = result.get("passed") is True or raw_status in {
            "passed", "pass", "valid", "validated", "success", "ok"
        }
        if failed:
            normalized_status = "FAIL"
        elif passed:
            normalized_status = "PASS"
        else:
            normalized_status = "BLOCKED"
        expected_version = str(context.get("expected_runtime_version") or "").strip()
        reported_version = str(
            result.get("cp2k_version") or result.get("runtime_version") or ""
        ).strip()
        if normalized_status == "PASS" and expected_version and reported_version:
            if reported_version != expected_version:
                normalized_status = "BLOCKED"
                result = {
                    **dict(result),
                    "reason": (
                        f"CP2K linter runtime version mismatch: expected {expected_version!r}, "
                        f"reported {reported_version!r}"
                    ),
                }
        return {
            **dict(result),
            "status": normalized_status,
            "validator": "chem-scitoolkit.validate_cp2k_input",
            "technical_only": True,
            "scientific_approval": False,
            "execution_authorization": False,
        }

    def probe_version(self, context: Mapping[str, Any]) -> Mapping[str, Any]:
        executable = str(context.get("executable") or context.get("cp2k_executable") or "")
        if not executable:
            for candidate in self.capability.executable_names:
                found = shutil.which(candidate)
                if found:
                    executable = found
                    break
        if not executable:
            return {
                "status": "BLOCKED",
                "reason": "CP2K executable was not configured or found on PATH",
            }
        runner = context.get("command_runner")
        try:
            if callable(runner):
                completed = runner([executable, "--version"])
                stdout = getattr(completed, "stdout", None)
                if stdout is None and isinstance(completed, Mapping):
                    stdout = completed.get("stdout")
                returncode = getattr(completed, "returncode", None)
                if returncode is None and isinstance(completed, Mapping):
                    returncode = completed.get("returncode", 0)
                output = str(stdout or "")
            else:
                completed = subprocess.run(
                    [executable, "--version"], check=False,
                    capture_output=True, text=True, timeout=int(context.get("version_timeout", 15)),
                )
                output = (completed.stdout or "") + "\n" + (completed.stderr or "")
                returncode = completed.returncode
        except Exception as exc:
            return {
                "status": "BLOCKED",
                "reason": f"CP2K version probe failed: {type(exc).__name__}: {exc}",
            }
        if returncode != 0:
            return {
                "status": "BLOCKED",
                "reason": f"CP2K --version exited with code {returncode}",
                "output": output[-2000:],
            }
        match = re.search(r"CP2K\s+version\s+([0-9][0-9A-Za-z.+_-]*)", output, re.IGNORECASE)
        if not match:
            match = re.search(r"\bversion\s+([0-9]+(?:\.[0-9A-Za-z_-]+)+)", output, re.IGNORECASE)
        if not match:
            return {
                "status": "BLOCKED",
                "reason": "CP2K executable output did not contain a recognizable version",
                "output": output[-2000:],
            }
        return {
            "status": "PASS",
            "version": match.group(1),
            "executable": executable,
            "output": output[-2000:],
        }

    @staticmethod
    def _stage_run_type(stage: Mapping[str, Any]) -> str:
        operation = str(stage.get("operation") or "")
        if operation == "cp2k.geo_opt":
            return "GEO_OPT"
        if operation == "cp2k.energy":
            return "ENERGY"
        if operation == "cp2k.vibrational_analysis":
            return "VIBRATIONAL_ANALYSIS"
        raise CalculationInputError(
            f"CP2K generator does not implement operation {operation!r}",
            code="CP2K_OPERATION_UNSUPPORTED",
        )

    @staticmethod
    def _structure_geometry(
        plan: Any, context: Mapping[str, Any]
    ) -> tuple[list[tuple[str, float, float, float]], dict[str, float]]:
        structure = dict(getattr(plan, "structure", {}) or {})
        atoms = context.get("atoms")
        if atoms is None:
            raw_path = structure.get("path") or context.get("structure_path")
            if not raw_path:
                raise CalculationInputError(
                    "CP2K deck generation requires resolved structure_path or context.atoms",
                    code="CP2K_STRUCTURE_UNAVAILABLE",
                )
            supplied_path = Path(str(raw_path)).expanduser()
            if supplied_path.is_symlink():
                raise CalculationInputError(
                    f"CP2K source structure must not be a symlink: {supplied_path}",
                    code="CP2K_STRUCTURE_UNAVAILABLE",
                )
            path = supplied_path.resolve(strict=True)
            if not path.is_file():
                raise CalculationInputError(
                    f"CP2K source structure is not a regular file: {path}",
                    code="CP2K_STRUCTURE_UNAVAILABLE",
                )
            try:
                from ase.io import read
            except ImportError as exc:
                raise CalculationInputError(
                    "CP2K deck generation requires the already-approved ASE dependency",
                    code="CP2K_BUILDER_DEPENDENCY_UNAVAILABLE",
                ) from exc
            atoms = read(str(path), index=0)

        if hasattr(atoms, "get_chemical_symbols") and callable(atoms.get_chemical_symbols):
            symbols = list(atoms.get_chemical_symbols())
            positions = atoms.get_positions()
            kind_labels = structure.get("kind_labels")
            if kind_labels is not None and len(kind_labels) != len(symbols):
                raise CalculationInputError(
                    "structure.kind_labels length must equal the atom count",
                    code="CP2K_STRUCTURE_INVALID",
                )
            coordinates = [
                (
                    str(kind_labels[index]) if kind_labels is not None else str(symbol),
                    float(position[0]), float(position[1]), float(position[2]),
                )
                for index, (symbol, position) in enumerate(zip(symbols, positions))
            ]
            ase_cell = atoms.cell
        else:
            try:
                coordinates = [
                    (str(atom[0]), float(atom[1]), float(atom[2]), float(atom[3]))
                    for atom in atoms
                ]
            except (TypeError, ValueError, IndexError) as exc:
                raise CalculationInputError(
                    "CP2K atoms must be ASE Atoms or (kind, x, y, z) coordinate tuples",
                    code="CP2K_STRUCTURE_INVALID",
                ) from exc
            ase_cell = None
        if not coordinates:
            raise CalculationInputError(
                "CP2K deck generation requires at least one atom",
                code="CP2K_STRUCTURE_INVALID",
            )

        supplied_cell = structure.get("cell")
        if isinstance(supplied_cell, Mapping):
            try:
                cell = {
                    key: float(supplied_cell[key])
                    for key in ("a", "b", "c", "alpha", "beta", "gamma")
                }
            except (KeyError, TypeError, ValueError) as exc:
                raise CalculationInputError(
                    "CP2K structure cell must explicitly contain a,b,c,alpha,beta,gamma",
                    code="CP2K_STRUCTURE_INVALID",
                ) from exc
        elif ase_cell is not None:
            lengths = list(ase_cell.lengths())
            angles = list(ase_cell.angles())
            cell = {
                "a": float(lengths[0]), "b": float(lengths[1]), "c": float(lengths[2]),
                "alpha": float(angles[0]), "beta": float(angles[1]), "gamma": float(angles[2]),
            }
        else:
            raise CalculationInputError(
                "CP2K generation needs an explicit cell mapping or an ASE structure with cell data",
                code="CP2K_STRUCTURE_INVALID",
            )
        return coordinates, cell

    @staticmethod
    def _inject_geo_opt_trajectory(input_text: str, output_name: str) -> str:
        normalized_name = str(output_name).replace("\\", "/")
        if (
            not normalized_name
            or "/" in normalized_name
            or normalized_name in {".", ".."}
            or "\n" in normalized_name
            or "\r" in normalized_name
            or re.match(r"^[A-Za-z]:", normalized_name)
        ):
            raise CalculationInputError(
                "CP2K optimized_structure output must be a safe basename",
                code="CP2K_OUTPUT_PATH_UNSAFE",
            )
        marker = re.search(r"&END\s+MOTION\b", input_text, flags=re.IGNORECASE)
        if marker is None:
            raise CalculationInputError(
                "CP2K GEO_OPT generator output has no closing &END MOTION section",
                code="CP2K_GENERATED_DECK_INVALID",
            )
        trajectory = (
            "  &PRINT\n"
            "    &TRAJECTORY\n"
            "      FORMAT XYZ\n"
            f"      FILENAME {output_name}\n"
            "      &EACH\n"
            "        GEO_OPT 1\n"
            "      &END EACH\n"
            "    &END TRAJECTORY\n"
            "  &END PRINT\n"
        )
        return input_text[:marker.start()] + trajectory + input_text[marker.start():]

    def generate_input(
        self, plan: Any, stage: Mapping[str, Any], *, context: Mapping[str, Any]
    ) -> str | bytes:
        if context.get("builder_arguments"):
            raise CalculationInputError(
                "builder_arguments overrides are disabled; deck parameters must come from CalculationPlan",
                code="CP2K_BUILDER_OPTIONS_UNSAFE",
            )
        method = self._effective_method(plan, stage)
        broken_symmetry_groups = _normalize_cp2k_broken_symmetry(method)
        run_type = self._stage_run_type(stage)
        # The pinned chem-scitoolkit Builder deliberately supports only
        # ENERGY/ENERGY_FORCE/GEO_OPT. Build a stationary ENERGY base deck for
        # frequencies, then let the backend promote RUN_TYPE and add the
        # dedicated VIBRATIONAL_ANALYSIS section below.
        builder_run_type = (
            "ENERGY" if run_type == "VIBRATIONAL_ANALYSIS" else run_type
        )
        builder_cls = context.get("cp2k_builder_class")
        builder = context.get("cp2k_builder")
        if builder is None and builder_cls is None:
            source_root = context.get("chem_scitoolkit_source_root")
            if not source_root:
                raise CalculationInputError(
                    "CP2K generator requires cp2k_builder or chem_scitoolkit_source_root",
                    code="CP2K_BUILDER_UNAVAILABLE",
                )
            from ..integrations.chem_scitoolkit import build_chem_scitoolkit_integration
            integration = build_chem_scitoolkit_integration(source_root)
            builder_cls = integration["builder_class"]
        project_name = str(context.get("project_name") or "calc")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", project_name):
            raise CalculationInputError(
                "CP2K project_name must be a safe single-token identifier",
                code="CP2K_BUILDER_OPTIONS_UNSAFE",
            )
        # All scientific builder options are derived from CalculationPlan. Only
        # the non-scientific project label may be customized by the caller.
        supplied_options = dict(context.get("builder_options") or {})
        unsupported_options = sorted(set(supplied_options) - {"project_name"})
        if unsupported_options:
            raise CalculationInputError(
                "builder_options cannot override plan-owned scientific settings: "
                + ", ".join(unsupported_options),
                code="CP2K_BUILDER_OPTIONS_UNSAFE",
            )
        selected_project_name = str(supplied_options.get("project_name") or project_name)
        if not re.fullmatch(r"[A-Za-z0-9_-]+", selected_project_name):
            raise CalculationInputError(
                "CP2K builder project_name must be a safe single-token identifier",
                code="CP2K_BUILDER_OPTIONS_UNSAFE",
            )
        builder_options = {
            "project_name": selected_project_name,
            "run_type": builder_run_type,
            "functional": str(method["xc"]),
            "cutoff_ry": int(method["cutoff_ry"]),
            "rel_cutoff_ry": int(method["rel_cutoff_ry"]),
            "periodic": str(method["cell_periodicity"]),
        }
        if builder is None:
            builder = builder_cls(**builder_options)
        build = getattr(builder, "build_finite_system", None)
        if not callable(build):
            raise CalculationInputError(
                "CP2K builder has no callable build_finite_system()",
                code="CP2K_BUILDER_API_INCOMPATIBLE",
            )

        atoms, cell = self._structure_geometry(plan, context)
        dispersion_configuration = _cp2k_dispersion_configuration(method)
        builder_kind_definitions = dict(method["kind_definitions"])
        if broken_symmetry_groups:
            actual_elements = _cp2k_structure_element_symbols(
                plan, context, atoms, builder_kind_definitions,
            )
            atoms, builder_kind_definitions = _prepare_cp2k_broken_symmetry_builder_inputs(
                atoms, builder_kind_definitions, broken_symmetry_groups,
                actual_elements=actual_elements,
            )
        builder_arguments = {
            "atoms": atoms,
            "cell": cell,
            "kind_definitions": builder_kind_definitions,
            "total_charge": int(method["charge"]),
            "multiplicity": int(method["multiplicity"]),
            "uks": method["uks"],
            "cell_periodicity": str(method["cell_periodicity"]),
            "poisson_periodicity": str(method["poisson_periodicity"]),
            "poisson_solver": str(method["poisson_solver"]),
            "center_coordinates": bool(method["center_coordinates"]) and run_type != "ENERGY",
            "basis_file_name": _cp2k_builder_file_name(
                method.get("basis_set_file_name", method.get("basis_file_name")),
                "method.basis_set_file_name",
            ),
            "potential_file_name": _cp2k_builder_file_name(
                method.get("potential_file_name"),
                "method.potential_file_name",
            ),
            "xc_functional": str(method["xc"]),
            "dispersion_model": dispersion_configuration["model"] if dispersion_configuration else method.get("dispersion_model"),
            "dispersion_reference_functional": dispersion_configuration["reference_functional"] if dispersion_configuration else method.get("dispersion_reference_functional"),
            "dispersion_parameter_file": dispersion_configuration["parameter_file"] if dispersion_configuration else method.get("dispersion_parameter_file"),
            "cutoff_ry": float(method["cutoff_ry"]),
            "rel_cutoff_ry": float(method["rel_cutoff_ry"]),
            "run_type": builder_run_type,
            "scf_method": str(method["scf"]["method"]),
            "eps_scf": float(method["scf"]["eps_scf"]),
            "max_scf": int(method["scf"]["max_scf"]),
            "smearing": method.get("smearing"),
            "added_mos": method.get("added_mos"),
            "mixing": method.get("mixing"),
            "print_sections": list(stage.get("print_sections") or []),
        }
        generated = build(**builder_arguments)
        if isinstance(generated, bytes):
            try:
                text = generated.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise CalculationInputError(
                    "CP2K builder returned non-UTF-8 input bytes",
                    code="CP2K_BUILDER_RESULT_INVALID",
                ) from exc
        elif isinstance(generated, str):
            text = generated
        else:
            raise CalculationInputError(
                "CP2K builder must return UTF-8 text or bytes",
                code="CP2K_BUILDER_RESULT_INVALID",
            )
        if dispersion_configuration is not None:
            text = _inject_cp2k_d3bj(text, dispersion_configuration)
        if run_type == "ENERGY":
            text = _remove_cp2k_center_coordinates(text)
        if broken_symmetry_groups:
            text = _rewrite_cp2k_coordinate_kind_labels(text, atoms)
            text = _inject_cp2k_broken_symmetry_sections(text, broken_symmetry_groups)
        if run_type == "GEO_OPT":
            output_files = dict(stage.get("output_files") or {})
            trajectory_name = str(output_files.get("optimized_structure") or "optimized_structure.xyz")
            text = self._inject_geo_opt_trajectory(text, trajectory_name)
        elif run_type == "VIBRATIONAL_ANALYSIS":
            text = add_cp2k_vibrational_analysis_section(text, plan, stage)
        geometry = context.get("cp2k_advisor_geometry")
        if not isinstance(geometry, Mapping):
            elements = [
                str((builder_kind_definitions.get(kind) or {}).get("element") or kind)
                for kind, _x, _y, _z in atoms
            ]
            geometry = {
                "elements": elements,
                "positions": [[x, y, z] for _kind, x, y, z in atoms],
                "atom_count": len(atoms),
                "cell": dict(cell),
                "boundary_conditions": str(method.get("cell_periodicity") or "NONE"),
                "system_type": str(method.get("system_type") or getattr(plan, "structure", {}).get("system_type") or ""),
                "charge": method.get("charge", 0),
                "multiplicity": method.get("multiplicity", 1),
                "is_metallic": method.get("is_metal"),
                "open_shell": method.get("open_shell", method.get("uks")),
                "band_gap_ev": method.get("band_gap_ev", method.get("band_gap")),
                "smearing_requested": method.get("smearing_enabled"),
                "psolver": method.get("poisson_solver"),
            }
        policy = context.get("advisor_group_policy", context.get("group_policy"))
        advised = refine_cp2k_generated_input(
            text,
            geometry=geometry,
            resources=context.get("resources") or context.get("resource_context") or {},
            group_policy=policy if isinstance(policy, Mapping) else None,
            comparison_group_id=context.get("comparison_group_id"),
            method=method,
            task_type=run_type,
            restart_bindings=context.get("restart_bindings"),
            local_paths=context.get("restart_local_paths"),
            expected_parent_run_id=context.get("expected_parent_run_id"),
        )
        final_draft = str(advised["draft"])
        if run_type == "ENERGY":
            final_draft = _remove_cp2k_center_coordinates(final_draft)
        syntax = validate_cp2k_deck_syntax(
            final_draft,
            cp2k_version=context.get("cp2k_version") or context.get("runtime_version") or next((item.get("tool_version") for item in (getattr(plan, "calculations", ()) or ()) if item.get("id") == stage.get("id")), None),
            strict=True,
        )
        if syntax.get("status") != "PASS":
            raise CalculationInputError(
                "final CP2K deck failed strict XML-schema AST/cp2klint gate: "
                + "; ".join(syntax.get("errors") or [str(syntax.get("status"))]),
                code=("CP2K_AST_SYNTAX_BLOCKED" if syntax.get("status") == "BLOCKED" else "CP2K_AST_SYNTAX_INVALID"),
            )
        return CP2KGeneratedDraft(
            final_draft,
            generation_status=advised["status"],
            receipt=advised["cp2k_advisor_receipt"],
            resources=advised.get("resources", context.get("resources") or {}),
        )

    def compile_initial_tasks(
        self, plan: Any, input_identity: Mapping[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        root_stages = [
            item for item in plan.calculations
            if item.get("operation") in self.capability.operations
            and not item.get("depends_on", item.get("dependencies", []))
        ]
        # GEO_OPT roots take priority so dependent energy/vibrational stages
        # are not submitted before the optimized structure exists. All
        # same-cycle Owner spin branches are compiled independently.
        geo_opt_roots = [
            item for item in root_stages
            if item.get("operation") == "cp2k.geo_opt"
        ]
        stages = geo_opt_roots or root_stages
        if not stages:
            raise CalculationInputError(
                "CP2K workflow has no supported initial stage without dependencies",
                code="CP2K_INITIAL_STAGE_MISSING",
            )
        from ..calculation_plan import canonical_hash
        tasks = []
        for stage in stages:
            operation = str(stage["operation"])
            method = self._effective_method(plan, stage)
            params = {
                "method": method,
                "stage": dict(stage),
                "resources": dict(plan.execution["resources"]),
            }
            task_prefix = {
                "cp2k.geo_opt": "geo-opt",
                "cp2k.energy": "energy",
                "cp2k.vibrational_analysis": "vib",
            }[operation]
            default_outputs = {
                "cp2k.geo_opt": ["cp2k_output", "optimized_structure"],
                "cp2k.energy": ["cp2k_output"],
                "cp2k.vibrational_analysis": ["cp2k_output", "vibrational_analysis"],
            }[operation]
            task_id = task_prefix + "-" + canonical_hash({
                "plan": plan.sha256,
                "stage_id": str(stage["id"]),
                "spin_branch_id": stage.get("spin_branch_id"),
                "parameters": params,
            })[:16]
            tasks.append({
                "task_id": task_id,
                "stage_id": str(stage["id"]),
                "operation": operation,
                "dependencies": [],
                "input": dict(input_identity or plan.structure),
                "parameters": params,
                "parameter_hash": canonical_hash(params),
                "input_hash": canonical_hash(input_identity or plan.structure),
                "tool_version": str(stage["tool_version"]),
                "backend": str(plan.execution["backend"]),
                "input_backend_id": self.capability.backend_id,
                "resources": dict(plan.execution["resources"]),
                "expected_outputs": list(stage.get("outputs") or default_outputs),
                "spin_branch_id": stage.get("spin_branch_id"),
                "adsorption_cycle_id": stage.get("adsorption_cycle_id"),
                "status": "PENDING",
            })
        return tasks

    def compile_dependent_task(
        self, plan: Any, geo_task: Mapping[str, Any],
        optimized_artifact: Mapping[str, Any],
    ) -> dict[str, Any]:
        geo_stage_id = str(geo_task.get("stage_id") or "")
        geo_branch_id = geo_task.get("spin_branch_id")
        energy_stages = [
            item for item in plan.calculations
            if item.get("operation") == "cp2k.energy"
            and item.get("spin_branch_id") == geo_branch_id
        ]
        candidates = [
            item for item in energy_stages
            if geo_stage_id in [
                str(value) for value in item.get("depends_on", item.get("dependencies", []))
            ]
        ]
        unbranched_geo_stages = [
            item for item in plan.calculations
            if item.get("operation") == "cp2k.geo_opt"
            and item.get("spin_branch_id") is None
        ]
        if (
            not candidates
            and geo_branch_id is None
            and len(unbranched_geo_stages) == 1
            and len(energy_stages) == 1
        ):
            # Backward compatibility for older single-branch plans that rely
            # on the workflow's implicit GEO_OPT -> unique ENERGY relationship.
            # Multiple GEO_OPT roots must declare explicit dependencies or
            # branch IDs; never fan one ENERGY stage out across several geometries.
            candidates = energy_stages
        stage = candidates[0] if len(candidates) == 1 else None
        if stage is None:
            raise CalculationInputError(
                "converged CP2K GEO_OPT has no declared cp2k.energy stage",
                code="CP2K_ENERGY_STAGE_MISSING",
            )
        from ..calculation_plan import canonical_hash
        params = {
            "method": self._effective_method(plan, stage),
            "stage": dict(stage),
            "resources": dict(plan.execution["resources"]),
        }
        source = {
            "artifact_id": optimized_artifact["artifact_id"],
            "sha256": optimized_artifact["sha256"],
        }
        task_id = "energy-" + canonical_hash(
            {"input": source, "parameters": params}
        )[:16]
        return {
            "task_id": task_id,
            "stage_id": str(stage["id"]),
            "operation": "cp2k.energy",
            "dependencies": [str(geo_task["task_id"])],
            "input": source,
            "parameters": params,
            "parameter_hash": canonical_hash(params),
            "input_hash": canonical_hash(source),
            "tool_version": str(stage["tool_version"]),
            "backend": str(plan.execution["backend"]),
            "input_backend_id": self.capability.backend_id,
            "resources": dict(plan.execution["resources"]),
            "expected_outputs": list(stage.get("outputs", ["cp2k_output", "energy"])),
            "spin_branch_id": stage.get("spin_branch_id"),
            "adsorption_cycle_id": stage.get("adsorption_cycle_id"),
            "status": "PENDING",
        }


__all__ = [
    "CP2KCalculationInputBackend",
    "CP2K_REQUIRED_METHOD",
    "CP2KGeneratedDraft",
    "refine_cp2k_generated_input",
    "cp2k_vibrational_analysis_settings",
    "add_cp2k_vibrational_analysis_section",
]
