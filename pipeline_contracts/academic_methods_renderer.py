"""Structured, unit-safe rendering of publication-ready computational methods.

The renderer deliberately fails closed: methods prose is never emitted from
incomplete or dimensionally ambiguous physical settings.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

_INTERNAL_TEXT = re.compile(
    r"sha[-_ ]?256|\b(?:jobid|artifact[_ ]?id|project-[A-Za-z0-9_-]+|wf-[A-Za-z0-9_-]+)\b",
    re.IGNORECASE,
)
_WINDOWS_PATH = re.compile(r"\b[A-Za-z]:[\\/][^\s<>\"']*")
_POSIX_PATH = re.compile(r"(?<![:/A-Za-z0-9])/(?:[A-Za-z0-9_.@+~-]+/)+[A-Za-z0-9_.@+~-]+")


class MethodsValidationError(ValueError):
    """Raised when a computational-methods specification is incomplete or invalid."""


_UNIT_ALIASES = {
    "å": "Å", "angstrom": "Å", "angstroms": "Å",
    "ry": "Ry", "rydberg": "Ry", "rydbergs": "Ry",
    "ha": "Ha", "hartree": "Ha", "hartrees": "Ha",
    "ha/bohr": "Ha/Bohr", "hartree/bohr": "Ha/Bohr",
    "bohr": "Bohr", "a0": "Bohr",
    "a.u.": "a.u.", "au": "a.u.", "atomic_units": "a.u.",
    "k": "K", "pa": "Pa", "atm": "atm",
    "cm^-1": "cm⁻¹", "cm⁻¹": "cm⁻¹", "1/cm": "cm⁻¹",
    "ev": "eV",
}
_ALLOWED_UNITS = {
    "cutoff": {"Ry"},
    "rel_cutoff": {"Ry"},
    "box_dimensions": {"Å"},
    "scf_tolerance": {"Ha", "a.u."},
    "max_force": {"Ha/Bohr"},
    "frequency_tolerance": {"Ha", "cm⁻¹"},
    "finite_displacement": {"Bohr", "Å"},
    "temperature": {"K"},
    "pressure": {"Pa", "atm"},
    "low_frequency_cutoff": {"cm⁻¹"},
}


def _normalise_unit(unit: Any) -> str:
    if not isinstance(unit, str) or not unit.strip():
        raise MethodsValidationError("a declared physical quantity is missing its unit")
    key = unit.strip().casefold().replace(" ", "")
    return _UNIT_ALIASES.get(key, unit.strip())


def _validate_numeric_value(value: Any, field_name: str) -> tuple[float, ...]:
    values = value if isinstance(value, (list, tuple)) else (value,)
    if not values:
        raise MethodsValidationError(f"{field_name} must contain at least one numeric value")
    parsed: list[float] = []
    for item in values:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise MethodsValidationError(f"{field_name} must contain only numeric values")
        number = float(item)
        if not math.isfinite(number):
            raise MethodsValidationError(f"{field_name} contains a non-finite value")
        parsed.append(number)
    return tuple(parsed)


@dataclass(frozen=True)
class PhysicalQuantity:
    """A scalar or vector physical quantity with an explicit unit."""

    value: float | int | Sequence[float | int]
    unit: str

    def validate(self, field_name: str) -> "PhysicalQuantity":
        unit = _normalise_unit(self.unit)
        allowed = _ALLOWED_UNITS.get(field_name)
        if allowed is None:
            raise MethodsValidationError(f"unknown physical parameter {field_name!r}")
        if unit not in allowed:
            raise MethodsValidationError(
                f"{field_name} has invalid unit {unit!r}; expected one of {sorted(allowed)}"
            )
        values = _validate_numeric_value(self.value, field_name)
        if field_name == "box_dimensions" and len(values) not in {3, 6, 9}:
            raise MethodsValidationError("box_dimensions must contain 3, 6, or 9 Cartesian cell values")
        if field_name == "box_dimensions" and any(item <= 0 for item in values):
            raise MethodsValidationError("box_dimensions values must be positive")
        if field_name in {"cutoff", "rel_cutoff", "finite_displacement", "temperature", "pressure"}:
            if any(item <= 0 for item in values):
                raise MethodsValidationError(f"{field_name} values must be positive")
        if field_name in {"max_force", "scf_tolerance", "frequency_tolerance", "low_frequency_cutoff"}:
            if any(item < 0 for item in values):
                raise MethodsValidationError(f"{field_name} values must be non-negative")
        return PhysicalQuantity(self.value, unit)

    def render(self, field_name: str, *, precision: int = 6) -> str:
        validated = self.validate(field_name)
        values = _validate_numeric_value(validated.value, field_name)
        rendered = ", ".join(f"{item:.{precision}g}" for item in values)
        return f"{rendered} {validated.unit}"


def _quantity(raw: Any, field_name: str, mapping: Mapping[str, Any] | None = None) -> PhysicalQuantity | None:
    if raw is None:
        return None
    if isinstance(raw, PhysicalQuantity):
        return raw.validate(field_name)
    if not isinstance(raw, Mapping):
        raise MethodsValidationError(
            f"{field_name} must be supplied as PhysicalQuantity or an object containing value and unit"
        )
    unit = raw.get("unit")
    if unit is None and mapping is not None:
        unit = mapping.get(f"{field_name}_unit")
    if unit is None:
        raise MethodsValidationError(f"{field_name} is declared but its unit is missing")
    if "value" not in raw:
        raise MethodsValidationError(f"{field_name} is declared but its numeric value is missing")
    return PhysicalQuantity(raw["value"], str(unit)).validate(field_name)


def _first(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None and value != "":
            return value
    return None


def _text(value: Any, field_name: str, *, required: bool = False) -> str | None:
    if value is None or value == "":
        if required:
            raise MethodsValidationError(f"core methods field {field_name!r} is required")
        return None
    if isinstance(value, (list, tuple)):
        rendered = ", ".join(str(item).strip() for item in value if str(item).strip())
    else:
        rendered = str(value).strip()
    if not rendered and required:
        raise MethodsValidationError(f"core methods field {field_name!r} is required")
    if rendered and (_INTERNAL_TEXT.search(rendered) or _WINDOWS_PATH.search(rendered) or _POSIX_PATH.search(rendered)):
        raise MethodsValidationError(
            f"methods field {field_name!r} contains an internal identifier or local path"
        )
    return rendered or None


def _outer_scf_value(value: Any) -> str | dict[str, Any] | None:
    if value is None or value == "":
        return None
    if not isinstance(value, Mapping):
        return _text(value, "outer_scf")
    result: dict[str, Any] = {}
    for key, item in value.items():
        label = _text(str(key), "outer_scf key")
        if not label:
            continue
        if isinstance(item, bool) or not isinstance(item, (str, int, float)):
            raise MethodsValidationError("outer_scf mapping values must be finite scalars")
        if isinstance(item, (int, float)) and not math.isfinite(float(item)):
            raise MethodsValidationError("outer_scf mapping values must be finite scalars")
        if isinstance(item, str):
            item = _text(item, "outer_scf value")
        result[label] = item
    return result or None


def _format_outer_scf(value: str | Mapping[str, Any] | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        return f"outer-SCF {value}"
    iteration_keys = {
        "maxscf", "maxiterations", "maximumiterations", "maxiter",
        "maxscfiterations", "maximumscfiterations",
    }
    parts: list[str] = []
    for key, item in value.items():
        normalized = "".join(character.casefold() for character in str(key) if character.isalnum())
        if normalized in iteration_keys:
            parts.append(f"maximum of {item} iterations")
        else:
            readable = str(key).replace("_", " ").replace("-", " ").strip()
            parts.append(f"{readable}: {item}")
    return "outer-SCF " + " and ".join(parts) if parts else None


def _hessian_narrative(scope: str | None, strategy: str | None) -> str:
    normalized = (scope or "full-atom").casefold().replace("_", "-")
    strategy_text = (strategy or "").strip()
    strategy_folded = strategy_text.casefold()
    explicitly_all = any(term in strategy_folded for term in ("all atoms included", "all coordinates included"))
    explicitly_frozen = any(term in strategy_folded for term in ("spectator", "freeze", "frozen"))
    is_partial = any(term in normalized for term in ("local", "partial", "sub-hessian", "active-region", "active region"))
    is_full = any(term in normalized for term in ("full", "all-atom", "all atom", "global"))
    if explicitly_all or (is_full and not explicitly_frozen):
        return (
            "Vibrational analysis used a full-atom Hessian with all atomic coordinates included; "
            "no coordinates were frozen."
        )
    if is_partial or explicitly_frozen:
        if strategy_text:
            detail = f" Spectator coordinates were frozen according to the declared strategy ({strategy_text})."
        else:
            detail = " Coordinates outside the selected active region were frozen."
        return "Vibrational analysis used a local (partial) Hessian." + detail
    if strategy_text:
        return f"Vibrational analysis used a {scope} Hessian with the declared coordinate strategy: {strategy_text}."
    return f"Vibrational analysis used a {scope} Hessian."


@dataclass(frozen=True)
class ComputationalMethodsSpec:
    """Validated methods metadata assembled from the actual executed workflow."""

    software: str | None = None
    software_version: str | None = None
    functional: str | None = None
    dispersion_correction: str | None = None
    basis_set: str | None = None
    pseudopotential: str | None = None
    cutoff: PhysicalQuantity | None = None
    rel_cutoff: PhysicalQuantity | None = None
    box_dimensions: PhysicalQuantity | None = None
    poisson_solver: str | None = None
    spin_polarized: bool | None = None
    ot_solver: str | None = None
    ot_preconditioner: str | None = None
    ot_line_search: str | None = None
    outer_scf: str | Mapping[str, Any] | None = None
    scf_tolerance: PhysicalQuantity | None = None
    max_force: PhysicalQuantity | None = None
    frequency_tolerance: PhysicalQuantity | None = None
    workflow_modules: tuple[str, ...] = ()
    hessian_scope: str | None = None
    frozen_basis_strategy: str | None = None
    finite_displacement: PhysicalQuantity | None = None
    temperature: PhysicalQuantity | None = None
    pressure: PhysicalQuantity | None = None
    low_frequency_cutoff: PhysicalQuantity | None = None
    descriptors: Mapping[str, Any] = field(default_factory=dict)
    custom_citations: Any = None

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any]) -> "ComputationalMethodsSpec":
        if not isinstance(values, Mapping):
            raise MethodsValidationError("computational methods specification must be an object")
        source = dict(values)
        quantities = source.get("physical_quantities")
        if isinstance(quantities, Mapping):
            source.update(quantities)
        vibrational = source.get("vibrational")
        vibrational = vibrational if isinstance(vibrational, Mapping) else {}
        source.update({key: value for key, value in vibrational.items() if key not in source})
        descriptors = source.get("descriptors")
        descriptors = dict(descriptors) if isinstance(descriptors, Mapping) else {}
        modules = source.get("workflow_modules") or source.get("enabled_modules") or ()
        if isinstance(modules, str):
            modules = (modules,)
        if not isinstance(modules, (list, tuple, set)):
            raise MethodsValidationError("workflow_modules must be a sequence of module identifiers")
        module_names = tuple(str(item).strip().casefold() for item in modules if str(item).strip())

        def q(name: str, *aliases: str) -> PhysicalQuantity | None:
            raw = _first(source, name, *aliases)
            if raw is None:
                return None
            unit = _first(source, f"{name}_unit", *(f"{item}_unit" for item in aliases))
            if isinstance(raw, Mapping):
                if "unit" not in raw and unit is not None:
                    raw = {**dict(raw), "unit": unit}
            elif unit is not None:
                raw = {"value": raw, "unit": unit}
            return _quantity(raw, name, source)

        cutoff_raw = _first(source, "cutoff", "cutoff_ry", "plane_wave_cutoff", "mgrid_cutoff")
        if cutoff_raw is not None and not isinstance(cutoff_raw, Mapping) and "cutoff_ry" in source:
            cutoff_raw = {"value": cutoff_raw, "unit": "Ry"}
        rel_raw = _first(source, "rel_cutoff", "rel_cutoff_ry", "relative_cutoff")
        if rel_raw is not None and not isinstance(rel_raw, Mapping) and "rel_cutoff_ry" in source:
            rel_raw = {"value": rel_raw, "unit": "Ry"}
        box_raw = _first(source, "box_dimensions", "box_dimensions_angstrom", "cell", "cell_lengths", "cell_parameters")
        if box_raw is not None and not isinstance(box_raw, Mapping):
            box_unit = _first(source, "box_dimensions_unit", "cell_unit")
            if box_unit is not None:
                box_raw = {"value": box_raw, "unit": box_unit}
        scf_raw = _first(source, "scf_tolerance", "eps_scf", "scf_threshold")
        if scf_raw is not None and not isinstance(scf_raw, Mapping):
            scf_unit = _first(source, "scf_tolerance_unit", "eps_scf_unit", "scf_threshold_unit")
            if scf_unit is not None:
                scf_raw = {"value": scf_raw, "unit": scf_unit}
        force_raw = _first(source, "max_force", "geometry_convergence_threshold", "maximum_force", "force_tolerance")
        if force_raw is not None and not isinstance(force_raw, Mapping):
            force_unit = _first(source, "max_force_unit", "geometry_convergence_threshold_unit", "force_tolerance_unit")
            if force_unit is not None:
                force_raw = {"value": force_raw, "unit": force_unit}

        return cls(
            software=_text(_first(source, "software", "software_name", "program", "program_name"), "software"),
            software_version=_text(_first(source, "software_version", "program_version", "version", "cp2k_version"), "software_version"),
            functional=_text(_first(source, "functional", "xc_functional", "exchange_correlation", "xc"), "functional"),
            dispersion_correction=_text(_first(source, "dispersion_correction", "dispersion", "dispersion_model", "vdw_method"), "dispersion_correction"),
            basis_set=_text(_first(source, "basis_set", "basis_sets", "orbital_basis", "basis"), "basis_set"),
            pseudopotential=_text(_first(source, "pseudopotential", "pseudo_potential", "potential"), "pseudopotential"),
            cutoff=_quantity(cutoff_raw, "cutoff", source),
            rel_cutoff=_quantity(rel_raw, "rel_cutoff", source),
            box_dimensions=_quantity(box_raw, "box_dimensions", source),
            poisson_solver=_text(_first(source, "poisson_solver", "poisson"), "poisson_solver"),
            spin_polarized=_first(source, "spin_polarized", "uks", "uks_enabled"),
            ot_solver=_text(_first(source, "ot_solver", "orbital_transformation_solver"), "ot_solver"),
            ot_preconditioner=_text(_first(source, "ot_preconditioner", "preconditioner"), "ot_preconditioner"),
            ot_line_search=_text(_first(source, "ot_line_search", "line_search"), "ot_line_search"),
            outer_scf=_outer_scf_value(_first(source, "outer_scf", "outer_scf_settings")),
            scf_tolerance=_quantity(scf_raw, "scf_tolerance", source),
            max_force=_quantity(force_raw, "max_force", source),
            frequency_tolerance=q("frequency_tolerance", "frequency_convergence_threshold", "eps_vib"),
            workflow_modules=module_names,
            hessian_scope=_text(_first(source, "hessian_scope", "hessian_type"), "hessian_scope"),
            frozen_basis_strategy=_text(_first(source, "frozen_basis_strategy", "frozen_atoms_strategy", "sub_hessian_frozen_basis"), "frozen_basis_strategy"),
            finite_displacement=q("finite_displacement", "finite_difference_step"),
            temperature=q("temperature", "thermochemistry_temperature"),
            pressure=q("pressure", "thermochemistry_pressure"),
            low_frequency_cutoff=q("low_frequency_cutoff", "quasi_harmonic_cutoff"),
            descriptors=descriptors,
            custom_citations=source.get("custom_citations"),
        )

    def validate(self) -> "ComputationalMethodsSpec":
        for name in ("software", "software_version", "functional", "basis_set", "pseudopotential"):
            if not getattr(self, name):
                raise MethodsValidationError(f"core electronic-structure field {name!r} is required")
        if self.cutoff is None:
            raise MethodsValidationError("core electronic-structure field 'cutoff' is required")
        if self.scf_tolerance is None or self.max_force is None:
            raise MethodsValidationError("core convergence fields 'scf_tolerance' and 'max_force' are required")
        for name in (
            "cutoff", "rel_cutoff", "box_dimensions", "scf_tolerance", "max_force",
            "frequency_tolerance", "finite_displacement", "temperature", "pressure",
            "low_frequency_cutoff",
        ):
            quantity = getattr(self, name)
            if quantity is not None:
                quantity.validate(name)
        modules = set(self.workflow_modules)
        has_vibrations = bool(modules.intersection({"vibrational_analysis", "vibrations", "frequency", "thermochemistry"}))
        if has_vibrations:
            for name in ("finite_displacement", "temperature", "pressure", "low_frequency_cutoff"):
                if getattr(self, name) is None:
                    raise MethodsValidationError(f"vibrational workflow requires {name!r} with an explicit unit")
            if not self.hessian_scope:
                raise MethodsValidationError("vibrational workflow requires hessian_scope")
            if not self.frozen_basis_strategy:
                raise MethodsValidationError("vibrational workflow requires frozen_basis_strategy")
        if self.spin_polarized is not None and type(self.spin_polarized) is not bool:
            raise MethodsValidationError("spin_polarized must be a boolean when declared")
        return self


def _format_q(quantity: PhysicalQuantity | None, field_name: str) -> str | None:
    return quantity.render(field_name) if quantity is not None else None



def _required_engine_text(source: Mapping[str, Any], field_name: str, *aliases: str) -> str:
    value = _first(source, field_name, *aliases)
    rendered = _text(value, field_name, required=True)
    if rendered is None:
        raise MethodsValidationError(f"{field_name} is required")
    return rendered


def _render_declared_settings(value: Any, field_name: str) -> str:
    if isinstance(value, bool):
        return "enabled" if value else "disabled"
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise MethodsValidationError(f"{field_name} must be finite")
        return str(value)
    if isinstance(value, str):
        rendered = _text(value, field_name, required=True)
        return rendered or ""
    if isinstance(value, Mapping):
        parts: list[str] = []
        for key, item in value.items():
            key_text = _text(str(key), f"{field_name} key", required=True)
            if isinstance(item, Mapping):
                nested = _render_declared_settings(item, f"{field_name}.{key}")
                if nested:
                    parts.append(f"{key_text}: {nested}")
            elif isinstance(item, (list, tuple)):
                nested = ", ".join(_render_declared_settings(entry, field_name) for entry in item)
                if nested:
                    parts.append(f"{key_text}: {nested}")
            elif isinstance(item, bool):
                parts.append(f"{key_text}: {'enabled' if item else 'disabled'}")
            elif isinstance(item, (int, float)) and not isinstance(item, bool):
                if not math.isfinite(float(item)):
                    raise MethodsValidationError(f"{field_name}.{key_text} must be finite")
                parts.append(f"{key_text}: {item}")
            elif isinstance(item, str):
                text_value = _text(item, f"{field_name}.{key_text}", required=True)
                if text_value:
                    parts.append(f"{key_text}: {text_value}")
            elif item is not None:
                raise MethodsValidationError(f"{field_name}.{key_text} has an unsupported value")
        if not parts:
            raise MethodsValidationError(f"{field_name} must contain at least one explicit setting")
        return "; ".join(parts)
    if isinstance(value, (list, tuple)):
        parts = [_render_declared_settings(item, field_name) for item in value]
        parts = [part for part in parts if part]
        if not parts:
            raise MethodsValidationError(f"{field_name} must contain at least one explicit setting")
        return ", ".join(parts)
    raise MethodsValidationError(f"{field_name} must be a non-empty string, mapping or sequence")


def _attach_method_references(markdown: str, spec: Mapping[str, Any], engine_name: str | None,
                              *, include_references: bool = True) -> str:
    if not include_references:
        return markdown
    from .method_citations import resolve_method_citations
    resolved = resolve_method_citations(engine_name, spec)
    keys = list(resolved["citation_numbers"].values())
    block = ""
    if keys:
        block += "The software and declared method components are documented in references " + ", ".join(keys) + ".\n\n"
    block += resolved["references_markdown"]
    if resolved["unresolved_citations"]:
        block += "\n## Citations requiring author action\n\n"
        block += "\n".join(f"- {item}" for item in resolved["unresolved_citations"]) + "\n"
    return markdown.rstrip() + "\n\n" + block


def render_orca_methods(spec: Mapping[str, Any], *, audience: str = "internal",
                        include_references: bool = True) -> str:
    """Render ORCA methods from explicitly declared electronic-structure settings."""
    if audience not in {"internal", "manuscript"}:
        raise MethodsValidationError("audience must be 'internal' or 'manuscript'")
    version = _required_engine_text(spec, "software_version", "program_version", "version")
    functional = _required_engine_text(spec, "functional", "xc_functional")
    basis = _required_engine_text(spec, "basis_set", "basis")
    task = _required_engine_text(spec, "task_type", "operation", "calculation_type")
    criteria = _render_declared_settings(
        _first(spec, "convergence_criteria", "convergence"),
        "convergence_criteria",
    )
    paragraphs = [
        f"Calculations were performed using ORCA {version} with the {functional} exchange–correlation functional and the {basis} basis set. The declared task was {task}.",
    ]
    dispersion = _required_engine_text(spec, "dispersion_correction", "dispersion", "dispersion_model")
    paragraphs.append("The dispersion treatment was specified as " + dispersion + ".")
    solvation = _required_engine_text(spec, "solvation_model", "solvation", "solvent_model")
    paragraphs.append("Solvation was treated using " + solvation + ".")
    paragraphs.append("The reported convergence criteria were " + criteria + ".")
    for field_name, aliases, label in (
        ("charge", ("charge", "molecular_charge"), "The molecular charge was "),
        ("multiplicity", ("multiplicity", "spin_multiplicity"), "and the spin multiplicity was "),
        ("grid", ("grid", "integration_grid"), "The numerical integration grid was "),
        ("defgrid", ("defgrid", "grid_quality"), "The ORCA DEFGRID setting was "),
        ("ri_approximation", ("ri_approximation", "ri", "rijcosx", "ri_jk"), "The density-fitting approximation was "),
        ("aux_basis", ("aux_basis", "auxiliary_basis", "caux_basis", "jaux_basis"), "The auxiliary basis set was "),
    ):
        value = _first(spec, *aliases)
        if value is not None:
            paragraphs.append(label + _render_declared_settings(value, field_name) + ".")
    task_text = str(task).casefold()
    vibrational_task = any(token in task_text for token in ("freq", "thermochemistry", "vibrat"))
    if vibrational_task:
        for field_name, aliases, label in (
            ("temperature", ("temperature", "thermochemistry_temperature"), "Thermochemistry was evaluated at "),
            ("pressure", ("pressure", "thermochemistry_pressure"), "and a pressure of "),
            ("low_frequency_cutoff", ("low_frequency_cutoff", "quasi_harmonic_cutoff", "frequency_cutoff"), "using a declared quasi-harmonic low-frequency cutoff of "),
        ):
            value = _first(spec, *aliases)
            if value is not None:
                paragraphs.append(label + _render_declared_settings(value, field_name) + ".")
    for field_name, aliases, label in (
        ("wavefunction_export", ("orca_2mkl", "molden_export", "wavefunction_export", "molden_file"), "Wavefunction export/inspection used "),
        ("population_analysis", ("population_analysis", "population", "mulliken_analysis", "hirshfeld_analysis"), "Population analysis used "),
        ("bond_order_analysis", ("bond_order_analysis", "bond_orders", "mayer_analysis", "loewdin_analysis"), "Bond-order analysis used "),
        ("electronic_structure_analysis", ("electronic_structure_analysis", "analysis_modules"), "The declared electronic-structure analysis modules were "),
    ):
        value = _first(spec, *aliases)
        if value is not None:
            paragraphs.append(label + _render_declared_settings(value, field_name) + ".")
    content = "# Computational methods\n\n" + "\n\n".join(paragraphs) + "\n"
    return _attach_method_references(content, spec, "orca", include_references=include_references)


def _lammps_potential_hashes(spec: Mapping[str, Any], *, audience: str = "internal") -> list[str]:
    force_field = spec.get("force_field")
    nested = force_field if isinstance(force_field, Mapping) else {}
    raw = _first(spec, "potential_files", "potential_file_hashes")
    if raw is None:
        raw = nested.get("files")
    if isinstance(raw, Mapping):
        candidates = [{"path": key, "sha256": value} for key, value in raw.items()]
    elif isinstance(raw, (list, tuple)):
        candidates = list(raw)
    else:
        candidates = []
    if audience not in {"internal", "manuscript"}:
        raise MethodsValidationError("audience must be 'internal' or 'manuscript'")
    hashes: list[str] = []
    for index, item in enumerate(candidates):
        if isinstance(item, str):
            digest = item.strip().lower()
            label = f"potential {index + 1}"
        elif isinstance(item, Mapping):
            digest = str(item.get("sha256") or "").strip().lower()
            label = str(item.get("input_name") or item.get("path") or f"potential {index + 1}")
            label = Path(label.replace(chr(92), "/")).name
        else:
            raise MethodsValidationError(f"potential_files[{index}] must provide a SHA-256 digest")
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise MethodsValidationError(f"potential_files[{index}] must contain a valid SHA-256 digest")
        hashes.append(label if audience == "manuscript" else f"{label} (SHA-256 {digest})")
    if not hashes:
        raise MethodsValidationError("at least one SHA-256-bound potential file is required")
    return hashes


def _lammps_quantity(value: Any, unit: Any = None) -> str:
    if isinstance(value, Mapping):
        unit = value.get("unit", unit)
        value = value.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) <= 0:
        raise MethodsValidationError("timestep must be a finite positive number")
    unit_text = _text(unit, "timestep.unit", required=True)
    if not unit_text:
        raise MethodsValidationError("timestep.unit is required")
    return f"{value} {unit_text}"


def render_lammps_methods(spec: Mapping[str, Any], *, audience: str = "internal",
                          include_references: bool = True) -> str:
    """Render LAMMPS force-field, build-package and MD control provenance."""
    if audience not in {"internal", "manuscript"}:
        raise MethodsValidationError("audience must be 'internal' or 'manuscript'")
    version = _required_engine_text(spec, "software_version", "version", "lammps_version")
    force_field = spec.get("force_field")
    nested = force_field if isinstance(force_field, Mapping) else {}
    family_value = _first(spec, "force_field_family", "family")
    family = _required_engine_text(spec, "force_field_family", "family") if family_value is not None else _required_engine_text(nested, "family")
    package_values = _first(spec, "required_packages", "packages")
    if package_values is None:
        package_values = nested.get("required_packages")
    if not isinstance(package_values, (list, tuple)) or not package_values:
        raise MethodsValidationError("required_packages must explicitly list the LAMMPS build packages")
    packages = []
    for package in package_values:
        token = _text(str(package).strip().upper(), "required_packages[]", required=True)
        if token and token not in packages:
            packages.append(token)
    if not packages:
        raise MethodsValidationError("required_packages must contain at least one package")
    hashes = _lammps_potential_hashes(spec, audience=audience)

    ensemble_raw = spec.get("ensemble")
    ensemble_parameters = spec.get("ensemble_parameters")
    if isinstance(ensemble_raw, Mapping):
        ensemble = _required_engine_text(ensemble_raw, "kind", "type").upper()
        if ensemble_parameters is None:
            ensemble_parameters = ensemble_raw.get("parameters")
    else:
        ensemble = _text(ensemble_raw, "ensemble", required=True).upper()
    if ensemble not in {"MINIMIZE", "NVT", "NPT"}:
        raise MethodsValidationError("ensemble must be one of minimize, nvt or npt")
    parameters = ensemble_parameters if isinstance(ensemble_parameters, Mapping) else {}

    units = _text(_first(spec, "units", "unit_style"), "units")
    time_unit = _text(_first(spec, "timestep_unit", "time_unit"), "timestep_unit")
    pressure_unit = _text(_first(spec, "pressure_unit"), "pressure_unit")
    if units is not None:
        normalized_units = units.casefold()
        if normalized_units not in {"metal", "real"}:
            raise MethodsValidationError("units must be 'metal' or 'real' when supplied")
        time_unit = time_unit or ("ps" if normalized_units == "metal" else "fs")
        pressure_unit = pressure_unit or ("bar" if normalized_units == "metal" else "atm")

    thermostat = _first(spec, "thermostat")
    barostat = _first(spec, "barostat")
    if ensemble in {"NVT", "NPT"} and thermostat is None:
        keys = ("temp_start", "temp_stop", "temp_damp")
        missing = [key for key in keys if parameters.get(key) is None]
        if missing:
            raise MethodsValidationError("NVT/NPT requires an explicit thermostat or ensemble.parameters values: " + ", ".join(missing))
        if not time_unit:
            raise MethodsValidationError("LAMMPS units or an explicit timestep_unit is required to render thermostat damping")
        thermostat = {
            "temperature start": f"{parameters['temp_start']} K",
            "temperature stop": f"{parameters['temp_stop']} K",
            "temperature damping": f"{parameters['temp_damp']} {time_unit}",
        }
    if ensemble == "NPT" and barostat is None:
        keys = ("pressure_start", "pressure_stop", "pressure_damp", "pressure_mode")
        missing = [key for key in keys if parameters.get(key) is None]
        if missing:
            raise MethodsValidationError("NPT requires an explicit barostat or ensemble.parameters values: " + ", ".join(missing))
        if not pressure_unit or not time_unit:
            raise MethodsValidationError("LAMMPS units or explicit pressure_unit/timestep_unit is required to render barostat settings")
        barostat = {
            "pressure mode": parameters["pressure_mode"],
            "pressure start": f"{parameters['pressure_start']} {pressure_unit}",
            "pressure stop": f"{parameters['pressure_stop']} {pressure_unit}",
            "pressure damping": f"{parameters['pressure_damp']} {time_unit}",
        }

    paragraphs = [
        f"Classical molecular-dynamics calculations were performed using LAMMPS {version} with the {family} force-field family.",
        "The potential provenance was bound to " + "; ".join(hashes) + ".",
        "The LAMMPS executable was required to include the " + ", ".join(packages) + " packages.",
        f"The simulation used the {ensemble} ensemble.",
    ]
    if thermostat is not None:
        paragraphs.append("Temperature control used " + _render_declared_settings(thermostat, "thermostat") + ".")
    if barostat is not None:
        paragraphs.append("Pressure control used " + _render_declared_settings(barostat, "barostat") + ".")
    timestep = _first(spec, "timestep")
    timestep_unit = _first(spec, "timestep_unit")
    if timestep is None:
        timestep = parameters.get("timestep")
    if timestep_unit is None:
        timestep_unit = parameters.get("timestep_unit") or time_unit
    if ensemble in {"NVT", "NPT"} and timestep is None:
        raise MethodsValidationError(f"{ensemble} ensemble requires an explicit timestep with a unit")
    if timestep is not None:
        paragraphs.append("The integration timestep was " + _lammps_quantity(timestep, timestep_unit) + ".")
    if audience == "manuscript":
        paragraphs[1] = "The potential files were identified as " + "; ".join(Path(item.split(" (SHA-256 ", 1)[0]).name for item in hashes) + " and the declared force-field family was " + family + "."
    for field_name, aliases, label in (
        ("boundary", ("boundary", "periodicity", "boundary_conditions"), "The simulation boundary conditions were "),
        ("box_dimensions", ("box_dimensions", "box", "simulation_box", "box_size", "cell"), "The simulation box dimensions were "),
        ("pair_cutoff", ("pair_cutoff", "cutoff", "pair_style_cutoff"), "The pair interaction cutoff was "),
        ("kspace_style", ("kspace_style", "long_range_solver", "electrostatics_solver"), "Long-range electrostatics were handled using "),
        ("kspace_accuracy", ("kspace_accuracy", "kspace_tolerance", "ewald_accuracy"), "The long-range solver accuracy was "),
        ("etol", ("etol", "energy_tolerance"), "The energy-minimization energy tolerance was "),
        ("ftol", ("ftol", "force_tolerance"), "The energy-minimization force tolerance was "),
        ("maxiter", ("maxiter", "maximum_iterations"), "The minimizer iteration limit was "),
        ("maxeval", ("maxeval", "maximum_evaluations"), "The minimizer evaluation limit was "),
        ("run_steps", ("run_steps", "steps", "total_steps"), "The simulation comprised "),
        ("equilibration_steps", ("equilibration_steps", "equil_steps"), "The equilibration stage comprised "),
        ("production_steps", ("production_steps", "sampling_steps"), "The production/sampling stage comprised "),
    ):
        value = _first(spec, *aliases)
        if value is not None:
            suffix = " steps" if field_name in {"run_steps", "equilibration_steps", "production_steps"} else ""
            paragraphs.append(label + _render_declared_settings(value, field_name) + suffix + ".")
    content = "# Computational methods\n\n" + "\n\n".join(paragraphs) + "\n"
    return _attach_method_references(content, spec, "lammps", include_references=include_references)


def render_academic_methods(spec: ComputationalMethodsSpec | Mapping[str, Any], *,
                            audience: str = "internal", include_references: bool = True) -> str:
    """Render verified workflow settings as connected academic English paragraphs."""
    if isinstance(spec, Mapping) and "engine_name" in spec:
        engine_name = str(spec.get("engine_name") or "").strip().casefold()
        if engine_name == "orca":
            return render_orca_methods(spec, audience=audience, include_references=include_references)
        if engine_name == "lammps":
            return render_lammps_methods(spec, audience=audience, include_references=include_references)
        if engine_name != "cp2k":
            raise MethodsValidationError(f"unsupported or missing engine_name {engine_name!r}")
    selected = spec if isinstance(spec, ComputationalMethodsSpec) else ComputationalMethodsSpec.from_mapping(spec)
    selected.validate()

    p1 = (
        f"Calculations were performed using {selected.software} {selected.software_version} "
        f"within density functional theory, employing the {selected.functional} exchange–correlation functional"
    )
    if selected.dispersion_correction:
        p1 += f" together with the {selected.dispersion_correction} dispersion correction"
    p1 += (
        f". The valence states were described using the {selected.basis_set} basis set and "
        f"{selected.pseudopotential} pseudopotentials. The plane-wave/grid cutoff was "
        f"{_format_q(selected.cutoff, 'cutoff')}"
    )
    if selected.rel_cutoff is not None:
        p1 += f", with a relative cutoff of {_format_q(selected.rel_cutoff, 'rel_cutoff')}"
    p1 += "."
    if selected.box_dimensions is not None:
        p1 += (
            f" Non-periodic boundary conditions were represented by a simulation box of "
            f"{_format_q(selected.box_dimensions, 'box_dimensions')}"
        )
        if selected.poisson_solver:
            p1 += f", using the {selected.poisson_solver} Poisson solver"
        p1 += "."
    if selected.spin_polarized:
        p1 += " Spin-polarized unrestricted Kohn–Sham (UKS) calculations were enabled."
    if selected.ot_solver or selected.ot_preconditioner or selected.ot_line_search or selected.outer_scf:
        pieces = []
        if selected.ot_solver:
            solver = selected.ot_solver.strip()
            pieces.append(
                "the OT solver" if solver.casefold() in {"ot", "orbital transformation (ot)"}
                else f"the {solver} (OT) solver"
            )
        if selected.ot_preconditioner:
            pieces.append(f"{selected.ot_preconditioner} preconditioning")
        if selected.ot_line_search:
            pieces.append(f"{selected.ot_line_search} line search")
        if selected.outer_scf:
            rendered_outer_scf = _format_outer_scf(selected.outer_scf)
            if rendered_outer_scf:
                pieces.append(rendered_outer_scf)
        p1 += " The self-consistent-field optimization used " + ", ".join(pieces) + "."
    p1 += (
        f" The SCF convergence threshold was {_format_q(selected.scf_tolerance, 'scf_tolerance')}, "
        f"and geometry optimization was converged to a maximum force of "
        f"{_format_q(selected.max_force, 'max_force')}."
    )

    paragraphs = [p1]
    modules = set(selected.workflow_modules)
    if modules.intersection({"vibrational_analysis", "vibrations", "frequency", "thermochemistry"}):
        hessian_description = _hessian_narrative(
            selected.hessian_scope, selected.frozen_basis_strategy,
        )
        p2 = (
            hessian_description + " "
            f"Finite displacements of {_format_q(selected.finite_displacement, 'finite_displacement')} "
            f"were used. Thermochemical corrections were evaluated at "
            f"{_format_q(selected.temperature, 'temperature')} and "
            f"{_format_q(selected.pressure, 'pressure')} using the harmonic-oscillator treatment "
            f"with a quasi-harmonic low-frequency cutoff of "
            f"{_format_q(selected.low_frequency_cutoff, 'low_frequency_cutoff')}. "
            r"The Gibbs free energy was assembled as "
            r"$G = E_{\text{elec}} + E_{\text{ZPE}} + \int C_p\,\mathrm{d}T - TS$."
        )
        paragraphs.append(p2)

    flags = {str(key).casefold(): value for key, value in selected.descriptors.items()}
    enabled = {
        name for name, value in flags.items()
        if value is True or (isinstance(value, Mapping) and value.get("enabled") is True)
    }
    enabled.update(modules)
    p3_parts: list[str] = []
    if enabled.intersection({"pdos", "ldos", "d_band", "d_band_center", "electronic_descriptors"}):
        p3_parts.append(
            r"Frozen-geometry wavefunctions were reused for static single-point electronic-structure calculations; "
            r"PDOS/LDOS projections were analysed, and the d-band centre was evaluated as "
            r"$\varepsilon_d = \frac{\int E\,\rho_d(E)\,\mathrm{d}E}{\int \rho_d(E)\,\mathrm{d}E}$."
        )
    if enabled.intersection({"cdd", "charge_density_difference", "charge_density"}):
        p3_parts.append(
            r"Frozen-fragment charge-density differences were evaluated as "
            r"$\Delta\rho = \rho_{\mathrm{AB}} - \rho_{\mathrm{A}} - \rho_{\mathrm{B}}$, "
            r"including planar-averaged profiles."
        )
    if enabled.intersection({"fukui", "hirshfeld_fukui", "condensed_fukui"}):
        p3_parts.append(
            r"Condensed Fukui functions ($f_k^+$ and $f_k^-$) were obtained from Hirshfeld charges "
            r"of frozen-geometry $N+1$ and $N-1$ electron calculations."
        )
    if enabled.intersection({"mayer", "fuzzy", "bond_order", "bond_orders"}):
        p3_parts.append(
            "Mayer and Fuzzy bond orders were evaluated from GTH-corrected Molden wavefunction files."
        )
    if p3_parts:
        paragraphs.append(" ".join(p3_parts))
    content = "# Computational methods\n\n" + "\n\n".join(paragraphs) + "\n"
    citation_spec = asdict(selected) if hasattr(selected, "__dataclass_fields__") else dict(spec)
    citation_spec.setdefault("engine_name", "cp2k")
    return _attach_method_references(content, citation_spec, "cp2k", include_references=include_references)


def render_academic_methods_bundle(spec: ComputationalMethodsSpec | Mapping[str, Any], *,
                                   audience: str = "internal",
                                   include_references: bool = True) -> dict[str, Any]:
    """Return manuscript Markdown, BibTeX, and auditable citation resolution."""
    if audience not in {"internal", "manuscript"}:
        raise MethodsValidationError("audience must be 'internal' or 'manuscript'")
    from .method_citations import resolve_method_citations
    engine_name = None
    if isinstance(spec, Mapping):
        engine_name = spec.get("engine_name")
        if not engine_name:
            software = str(spec.get("software") or spec.get("software_name") or "").casefold()
            engine_name = next((name for name in ("cp2k", "orca", "lammps") if name in software), None)
    else:
        engine_name = "cp2k"
    citations = resolve_method_citations(engine_name, spec)
    render_spec: ComputationalMethodsSpec | Mapping[str, Any] = spec
    if isinstance(spec, Mapping) and "engine_name" not in spec and engine_name:
        render_spec = {**dict(spec), "engine_name": engine_name}
    markdown = render_academic_methods(render_spec, audience=audience, include_references=include_references)
    return {
        "markdown": markdown,
        "bibtex": citations["bibtex"] if include_references else "",
        "citations": citations["citations"] if include_references else [],
        "citation_numbers": citations["citation_numbers"] if include_references else {},
        "unresolved_citations": citations["unresolved_citations"] if include_references else [],
    }


def render_computational_methods(spec: ComputationalMethodsSpec | Mapping[str, Any], *,
                                 audience: str = "internal",
                                 include_references: bool = True) -> str:
    """Compatibility alias for :func:`render_academic_methods`."""
    return render_academic_methods(spec, audience=audience, include_references=include_references)


__all__ = [
    "ComputationalMethodsSpec",
    "MethodsValidationError",
    "PhysicalQuantity",
    "render_academic_methods",
    "render_academic_methods_bundle",
    "render_computational_methods",
    "render_orca_methods",
    "render_lammps_methods",
]
