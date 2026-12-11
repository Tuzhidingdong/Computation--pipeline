"""Split verified project results into owner-audit and journal-ready packages.

This module is a packaging layer: the existing report generator remains the
authority for task gates, Data_analysis artifact verification, registration,
and visualization lineage. This module never creates missing scientific data.
"""
from __future__ import annotations

from dataclasses import dataclass
import csv
import hashlib
import json
import math
import re
import shutil
from pathlib import Path
from typing import Any, Mapping, Sequence

from .final_project_report import (
    FinalProjectReportRequest,
    FinalProjectReportResult,
    _PASS_STATES,
)
from .manuscript_and_viz_delivery import build_manuscript_grade_deliverables
from .academic_methods_renderer import ComputationalMethodsSpec, MethodsValidationError, render_academic_methods

HARTREE_TO_EV = 27.211386245988
_FIGURE_SUFFIXES = {".png", ".tif", ".tiff", ".svg", ".pdf"}
_TEXT_SUFFIXES = {".md", ".txt", ".json", ".xyz", ".csv", ".tsv", ".xml", ".svg", ".html"}
_INTERNAL_MARKERS = re.compile(
    r"sha[-_ ]?256|\bART-[A-Za-z0-9_-]*\b|\bArtifact[_ ]ID\b|"
    r"\bproject-[A-Za-z0-9_-]*\b|\bwf-[A-Za-z0-9_-]*\b|"
    r"\bJobID\b|\bwatchdog\b|未在已验证输入中声明",
    re.IGNORECASE,
)
_WINDOWS_PATH = re.compile(r"\b[A-Za-z]:[\\/][^\s<>\"']*")
_POSIX_PATH = re.compile(
    r"(?<![:/A-Za-z0-9])/(?:[A-Za-z0-9_.@+~-]+/)+[A-Za-z0-9_.@+~-]+"
)


class DualAudienceDeliveryError(ValueError):
    """Raised when verified source material cannot be packaged safely."""


@dataclass(frozen=True)
class DualAudienceDeliveryResult:
    status: str
    owner_audit_directory: str
    journal_submission_directory: str
    report_result: FinalProjectReportResult
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "owner_audit_directory": self.owner_audit_directory,
            "journal_submission_directory": self.journal_submission_directory,
            "report_result": self.report_result.to_dict(),
            "warnings": list(self.warnings),
        }


_METHOD_FIELDS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("Software and version", "software", ("software", "software_name", "program", "program_name", "software_version", "program_version", "cp2k_version")),
    ("Exchange-correlation functional", "functional", ("functional", "xc_functional", "exchange_correlation", "xc")),
    ("Dispersion correction", "dispersion", ("dispersion_correction", "dispersion", "dispersion_model", "vdw_method", "vdw")),
    ("Orbital basis set", "basis", ("basis_set", "basis_sets", "orbital_basis", "basis")),
    ("Pseudopotential", "pseudopotential", ("pseudopotential", "pseudo_potential", "potential")),
    ("Grid cutoff", "cutoff", ("cutoff", "cutoff_ry", "cutoff_ev", "plane_wave_cutoff", "mgrid_cutoff")),
    ("Relative grid cutoff", "relative_cutoff", ("rel_cutoff", "relative_cutoff", "rel_cutoff_ry")),
    ("Simulation cell or box dimensions", "cell", ("cell", "cell_parameters", "cell_lengths", "box_length", "box_lengths", "lattice", "lattice_vectors", "abc")),
    ("Boundary conditions and Poisson solver", "electrostatics", ("periodicity", "boundary_conditions", "poisson_solver", "poisson")),
    ("SCF convergence threshold", "scf_threshold", ("eps_scf", "scf_tolerance", "scf_convergence", "scf_threshold")),
    ("Geometry convergence threshold", "geometry_threshold", ("eps_geo_eps", "geometry_convergence", "geometry_convergence_threshold", "max_force", "maximum_force", "force_tolerance")),
    ("Frequency convergence threshold", "frequency_threshold", ("frequency_convergence", "frequency_convergence_threshold", "vibrational_convergence", "eps_vib", "frequency_tolerance")),
)

_ENERGY_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Electronic_Energy_Ha", ("electronic_energy_ha", "total_energy_ha", "total_energy_hartree", "energy_ha", "energy_hartree", "total_energy_h")),
    ("ZPE_eV", ("zpe_ev", "zero_point_energy_ev", "zero_point_energy")),
    ("G_corr_eV", ("g_corr_ev", "g_correction_ev", "thermal_correction_gibbs_ev", "gibbs_correction_ev")),
    ("Total_Free_Energy_Ha", ("total_free_energy_ha", "free_energy_ha", "g_total_ha", "gibbs_free_energy_ha")),
    ("Total_Free_Energy_eV", ("total_free_energy_ev", "free_energy_ev", "g_total_ev", "gibbs_free_energy_ev")),
    ("Relative_Energy_eV", ("relative_energy_ev", "delta_energy_ev", "relative_energy")),
    ("Reaction_Energy_eV", ("reaction_energy_ev", "reaction_energy", "delta_reaction_energy_ev")),
)

_VIBRATION_ALIASES = ("vibrational_frequencies_cm1", "frequencies_cm1", "frequencies", "vibrational_frequencies", "normal_mode_frequencies")
_STRUCTURE_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Key_Bond_Lengths_Angstrom", ("key_bond_lengths", "bond_lengths", "selected_bond_lengths", "bond_distances")),
    ("Coordination_Numbers", ("coordination_numbers", "coordination_number", "coordination")),
    ("Spin_Moments_mu_B", ("spin_moments", "magnetic_moments", "local_magnetic_moments", "spin_moment")),
    ("Charge_Transfer_e", ("charge_transfer", "charge_transfers", "atomic_charges", "partial_charges", "bader_charges")),
)


def _normalise_key(value: str) -> str:
    return "".join(character.lower() for character in value if character.isalnum())


def _first_value(sources: Sequence[Mapping[str, Any]], aliases: Sequence[str]) -> Any:
    wanted = {_normalise_key(alias) for alias in aliases}
    for source in sources:
        for key, value in source.items():
            if _normalise_key(str(key)) in wanted and value is not None and value != "":
                return value
    return None


def _parsed(task: Mapping[str, Any]) -> Mapping[str, Any]:
    for key in ("parsed_results", "analysis_result", "results", "result"):
        value = task.get(key)
        if isinstance(value, Mapping):
            return value
    return {}


def _task_artifact_ids(task: Mapping[str, Any]) -> list[str]:
    found: list[str] = []
    for source in (task, _parsed(task)):
        for key in ("result_artifact_ids", "artifact_ids", "source_artifact_ids", "artifact_id", "optimized_structure_artifact_id", "coordinate_artifact_id"):
            value = source.get(key)
            if isinstance(value, str) and value:
                found.append(value)
            elif isinstance(value, Mapping):
                candidate = value.get("artifact_id") or value.get("object_id")
                if candidate:
                    found.append(str(candidate))
            elif isinstance(value, (list, tuple)):
                for item in value:
                    if isinstance(item, str) and item:
                        found.append(item)
                    elif isinstance(item, Mapping):
                        candidate = item.get("artifact_id") or item.get("object_id")
                        if candidate:
                            found.append(str(candidate))
    return list(dict.fromkeys(found))


def _task_status(task: Mapping[str, Any]) -> str:
    return str(_first_value((task,), ("status", "task_status", "state", "slurm_terminal_state")) or "").strip().upper()


def _qc_status(task: Mapping[str, Any]) -> str:
    qc = next((task.get(key) for key in ("qc", "quality", "quality_check", "qc_result") if isinstance(task.get(key), Mapping)), {})
    return str(_first_value((qc, task), ("status", "quality_status", "qc_status", "result")) or "").strip().upper()


def _known_receipt_artifact_ids(request: FinalProjectReportRequest) -> set[str]:
    known: set[str] = set()
    for key in ("consumed_input_artifacts", "derived_artifacts"):
        for item in request.analysis_receipt.get(key, ()) or ():
            if not isinstance(item, Mapping):
                continue
            ref = item.get("object_ref") if isinstance(item.get("object_ref"), Mapping) else item
            artifact_id = ref.get("object_id") or ref.get("artifact_id")
            if artifact_id:
                known.add(str(artifact_id))
    return known


def _trusted_task(task: Mapping[str, Any], known_ids: set[str]) -> bool:
    ids = _task_artifact_ids(task)
    return (
        _task_status(task) == "COMPLETED"
        and _qc_status(task) in _PASS_STATES
        and bool(ids)
        and all(item in known_ids for item in ids)
    )


def _sources(request: FinalProjectReportRequest, known_ids: set[str]) -> list[Mapping[str, Any]]:
    sources: list[Mapping[str, Any]] = []
    if request.input_deck_parameters:
        sources.append(request.input_deck_parameters)
    for key in ("method", "structure", "execution"):
        value = request.calculation_plan.get(key)
        if isinstance(value, Mapping):
            sources.append(value)
    operation = request.analysis_receipt.get("operation")
    if isinstance(operation, Mapping) and isinstance(operation.get("effective_parameters"), Mapping):
        sources.append(operation["effective_parameters"])
    for task in request.subtasks:
        if _trusted_task(task, known_ids):
            sources.append(_parsed(task))
    return sources


def _contains_internal_or_path(value: str) -> bool:
    return bool(_INTERNAL_MARKERS.search(value) or _WINDOWS_PATH.search(value) or _POSIX_PATH.search(value))


def _academic_value(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return format(value, ".12g") if isinstance(value, float) else str(value)
    if isinstance(value, str):
        rendered = value.strip()
        if not rendered or _contains_internal_or_path(rendered):
            return None
        return rendered
    if isinstance(value, (list, tuple)):
        parts = [_academic_value(item) for item in value]
        safe = [item for item in parts if item is not None]
        return ", ".join(safe) if safe else None
    if isinstance(value, Mapping):
        parts = []
        for key, item in value.items():
            safe = _academic_value(item)
            if safe is not None and not _contains_internal_or_path(str(key)):
                parts.append(f"{key}: {safe}")
        return "; ".join(parts) if parts else None
    return None


def _build_methods_manuscript(request: FinalProjectReportRequest, known_ids: set[str]) -> tuple[str, list[str]]:
    """Render only a complete, dimensionally explicit methods specification."""
    sources = _sources(request, known_ids)
    merged: dict[str, Any] = {}
    for source in sources:
        for key, value in source.items():
            merged.setdefault(str(key), value)

    method = request.calculation_plan.get("method")
    explicit_sources: tuple[Mapping[str, Any], ...] = (
        request.calculation_plan,
        method if isinstance(method, Mapping) else {},
        merged,
    )
    explicit_spec = _first_value(
        explicit_sources,
        ("computational_methods_spec", "academic_methods_spec", "methods_spec"),
    )
    if isinstance(explicit_spec, (Mapping, ComputationalMethodsSpec)):
        specification = (
            explicit_spec
            if isinstance(explicit_spec, ComputationalMethodsSpec)
            else ComputationalMethodsSpec.from_mapping(explicit_spec)
        )
    else:
        if isinstance(method, Mapping):
            merged = {**dict(method), **merged}
        # Frequency data in a trusted result is evidence that this workflow
        # executed a vibrational stage; the settings must still be declared.
        if not _first_value(sources, _VIBRATION_ALIASES):
            modules = merged.get("workflow_modules") or merged.get("enabled_modules") or ()
            if isinstance(modules, str):
                modules = (modules,)
            merged["workflow_modules"] = tuple(modules) if isinstance(modules, (list, tuple, set)) else ()
        elif not merged.get("workflow_modules"):
            merged["workflow_modules"] = ("vibrational_analysis", "thermochemistry")
        specification = ComputationalMethodsSpec.from_mapping(merged)
    try:
        return render_academic_methods(specification), []
    except MethodsValidationError:
        raise


def _value_from_task(task: Mapping[str, Any], aliases: Sequence[str]) -> Any:
    parsed = _parsed(task)
    return _first_value((task, parsed), aliases)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _si_cell_value(value: Any) -> Any:
    number = _number(value)
    return number if number is not None else _academic_value(value)


def _system_name(task: Mapping[str, Any]) -> Any:
    return _value_from_task(task, ("system", "system_name", "structure_id", "name"))


def _convergence_label(task: Mapping[str, Any]) -> Any:
    parsed = _parsed(task)
    for source in (task, parsed):
        for key in ("convergence_status", "optimization_status", "geometry_optimization_status"):
            value = source.get(key)
            if value is not None and value != "":
                return str(value)
    for source in (task, parsed):
        for key in ("converged", "scf_converged", "geometry_optimization_converged"):
            value = source.get(key)
            if isinstance(value, bool):
                return "CONVERGED" if value else "NOT_CONVERGED"
    return None


def _formula_from_symbols(symbols: Sequence[str]) -> str:
    counts: dict[str, int] = {}
    for symbol in symbols:
        counts[symbol] = counts.get(symbol, 0) + 1
    order = []
    if "C" in counts:
        order = ["C"] + (["H"] if "H" in counts else [])
    order += sorted(item for item in counts if item not in order)
    return "".join(item + (str(counts[item]) if counts[item] != 1 else "") for item in order)


def _parse_xyz_text(raw: str) -> tuple[list[str], list[tuple[float, float, float]]] | None:
    lines = raw.splitlines()
    if len(lines) < 2:
        return None
    try:
        atom_count = int(lines[0].strip())
    except (TypeError, ValueError):
        return None
    if atom_count <= 0 or len(lines) < atom_count + 2:
        return None
    symbols: list[str] = []
    coordinates: list[tuple[float, float, float]] = []
    for line in lines[2:2 + atom_count]:
        fields = line.split()
        if len(fields) < 4 or not re.fullmatch(r"[A-Z][a-z]?", fields[0]):
            return None
        try:
            xyz = tuple(float(item) for item in fields[1:4])
        except ValueError:
            return None
        if not all(math.isfinite(item) for item in xyz):
            return None
        symbols.append(fields[0])
        coordinates.append(xyz)  # type: ignore[arg-type]
    return symbols, coordinates


def _coordinates_from_value(value: Any) -> tuple[list[str], list[tuple[float, float, float]]] | None:
    if isinstance(value, str):
        return _parse_xyz_text(value)
    if not isinstance(value, (list, tuple)) or not value:
        return None
    symbols: list[str] = []
    coordinates: list[tuple[float, float, float]] = []
    for atom in value:
        if isinstance(atom, Mapping):
            symbol = atom.get("element") or atom.get("symbol")
            coords = (atom.get("x"), atom.get("y"), atom.get("z"))
        elif isinstance(atom, (list, tuple)) and len(atom) >= 4:
            symbol, coords = atom[0], atom[1:4]
        else:
            return None
        if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z][a-z]?", symbol):
            return None
        parsed = tuple(_number(item) for item in coords)
        if len(parsed) != 3 or any(item is None for item in parsed):
            return None
        symbols.append(symbol)
        coordinates.append((parsed[0], parsed[1], parsed[2]))  # type: ignore[arg-type]
    return symbols, coordinates


def _read_artifact_record(api: Any, project_root: Path, artifact_id: str) -> Mapping[str, Any]:
    reader = getattr(api, "read_artifact_record", None)
    if callable(reader):
        value = reader(project_root, artifact_id)
        if isinstance(value, Mapping):
            return value
    raise DualAudienceDeliveryError(f"artifact registry cannot read record {artifact_id!r}")


def _resolve_artifact(api: Any, project_root: Path, artifact_id: str) -> tuple[Path, Mapping[str, Any]]:
    record = _read_artifact_record(api, project_root, artifact_id)
    resolver = getattr(api, "resolve_artifact_path", None)
    if callable(resolver):
        resolved = Path(resolver(project_root, artifact_id)).resolve(strict=True)
    else:
        relative = record.get("stored_relative_path")
        if not isinstance(relative, str) or not relative:
            raise DualAudienceDeliveryError(f"artifact {artifact_id!r} has no resolvable storage locator")
        resolved = (project_root / relative).resolve(strict=True)
        resolved.relative_to(project_root.resolve(strict=True))
    if resolved.is_symlink() or not resolved.is_file():
        raise DualAudienceDeliveryError(f"artifact {artifact_id!r} is not a regular file")
    expected = str(record.get("sha256") or "").lower()
    if expected:
        import hashlib
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
        if digest != expected:
            raise DualAudienceDeliveryError(f"artifact {artifact_id!r} failed byte-hash read-back")
    return resolved, record


def _formula_counts(formula: str) -> dict[str, int]:
    rendered = formula.strip()
    tokens = list(re.finditer(r"([A-Z][a-z]?)([0-9]*)", rendered))
    if not tokens or "".join(item.group(0) for item in tokens) != rendered:
        raise DualAudienceDeliveryError(f"declared chemical formula is invalid: {formula!r}")
    counts: dict[str, int] = {}
    for token in tokens:
        symbol = token.group(1)
        count = int(token.group(2) or "1")
        if count < 1:
            raise DualAudienceDeliveryError(f"declared chemical formula has a non-positive count: {formula!r}")
        counts[symbol] = counts.get(symbol, 0) + count
    return counts


def _academic_label(value: Any) -> str | None:
    if not isinstance(value, str):
        return _academic_value(value)
    rendered = value.strip()
    if not rendered or _contains_internal_or_path(rendered):
        return None
    rendered = re.sub(
        r"(?i)\\b(?:job(?:id)?|artifact|project|sha(?:256)?)\\s*[-_:# ]*"
        r"[A-Za-z0-9._-]+",
        "",
        rendered,
    )
    rendered = re.sub(r"[^A-Za-z0-9 .()+-]+", " ", rendered)
    rendered = re.sub(r"\\s+", " ", rendered).strip(" ._-")
    return rendered[:96] or None


def _task_family(task: Mapping[str, Any]) -> str:
    raw = _value_from_task(
        task,
        ("task_family", "calculation_family", "task_type", "calculation_type", "calculation"),
    )
    value = str(raw or "").strip().casefold().replace("-", "_").replace(" ", "_")
    if value in {"geo_opt", "geometry_optimization", "geometry_opt", "optimization", "opt"}:
        return "geo_opt"
    if value in {"sp", "single_point", "singlepoint", "static_single_point"}:
        return "single_point"
    if value in {"electronic_properties", "cdd", "fukui", "pdos", "ldos"}:
        return value
    return value


def _task_coordinate_frame(
    task: Mapping[str, Any],
    *,
    api: Any,
    project_root: Path,
    known_ids: set[str],
) -> tuple[str, str] | None:
    if not _trusted_task(task, known_ids):
        return None

    parsed = _parsed(task)
    family = _task_family(task)
    energy_role_value = _value_from_task(task, ("energy_role", "energy_provenance_role"))
    energy_role = str(energy_role_value or "").strip().casefold()
    baseline_role = energy_role == "geo_opt_baseline"

    coordinates = None
    for key in ("optimized_coordinates", "coordinates", "cartesian_coordinates", "xyz"):
        coordinates = _coordinates_from_value(parsed.get(key))
        if coordinates:
            break
    if coordinates is None:
        for artifact_id in _task_artifact_ids(task):
            if artifact_id not in known_ids:
                continue
            try:
                source_path, record = _resolve_artifact(api, project_root, artifact_id)
            except (DualAudienceDeliveryError, OSError):
                continue
            format_id = str(record.get("format_id") or "").casefold()
            if source_path.suffix.casefold() not in {".xyz", ".extxyz"} and format_id not in {
                "xyz", "extxyz", "chemical_xyz", "optimized_structure_xyz",
            }:
                continue
            try:
                coordinates = _parse_xyz_text(source_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                coordinates = None
            if coordinates:
                break
    if not coordinates:
        return None

    generic_energy = _number(_value_from_task(
        task, ("total_energy_ha", "total_energy_hartree", "energy_ha", "electronic_energy_ha")
    ))
    explicit_baseline_energy = _number(_value_from_task(
        task, ("geo_opt_baseline_energy_ha", "geo_opt_energy_ha", "optimized_energy_ha")
    ))
    sp_energy = _number(_value_from_task(
        task, ("sp_energy_ha", "single_point_energy_ha", "electronic_properties_energy_ha")
    ))
    if family and family != "geo_opt" and not baseline_role:
        if generic_energy is not None or explicit_baseline_energy is not None or sp_energy is not None:
            raise DualAudienceDeliveryError(
                f"task {task.get('task_id') or '<unnamed>'!r} is {family!r}; "
                "a non-geometry-optimization energy cannot populate Energy_Ha"
            )
        return None
    if energy_role and energy_role != "geo_opt_baseline":
        raise DualAudienceDeliveryError(
            f"task {task.get('task_id') or '<unnamed>'!r} has energy_role={energy_role!r}; "
            "only geo_opt_baseline may populate Energy_Ha"
        )
    if family != "geo_opt" and not baseline_role:
        # A coordinate frame with no explicit geometry-optimization lineage is
        # not silently promoted to the publication baseline.
        if generic_energy is not None or sp_energy is not None:
            raise DualAudienceDeliveryError(
                "coordinate energy has no explicit geo_opt/geo_opt_baseline lineage"
            )
        return None

    converged = _value_from_task(
        task,
        ("converged", "scf_converged", "geometry_optimization_converged", "optimization_converged"),
    )
    convergence_status = str(_value_from_task(
        task, ("convergence_status", "optimization_status", "geometry_optimization_status")
    ) or "").upper()
    optimization_complete = _value_from_task(
        task, ("geometry_optimization_completed", "optimization_completed", "optimized")
    )
    is_converged = (
        converged is True
        or optimization_complete is True
        or convergence_status in {"CONVERGED", "COMPLETED", "PASSED"}
    )
    if not is_converged:
        return None

    symbols, positions = coordinates
    computed_formula = _formula_from_symbols(symbols)
    declared_formula = _value_from_task(task, ("formula", "chemical_formula"))
    if declared_formula not in (None, ""):
        declared_counts = _formula_counts(str(declared_formula))
        actual_counts = _formula_counts(computed_formula)
        if declared_counts != actual_counts:
            raise DualAudienceDeliveryError(
                f"declared formula {declared_formula!r} does not match coordinate composition "
                f"{computed_formula!r}"
            )
    declared_atoms = _value_from_task(task, ("atom_count", "n_atoms", "natoms", "number_of_atoms"))
    if declared_atoms is not None:
        try:
            atom_count = int(declared_atoms)
        except (TypeError, ValueError) as exc:
            raise DualAudienceDeliveryError("declared atom count is not an integer") from exc
        if atom_count != len(symbols):
            raise DualAudienceDeliveryError(
                f"declared atom count {atom_count} does not match {len(symbols)} coordinate atoms"
            )
    if sum(_formula_counts(computed_formula).values()) != len(symbols):
        raise DualAudienceDeliveryError("Hill formula atom total does not match the coordinate atom count")

    system = _academic_label(_system_name(task))
    label = _academic_label(_value_from_task(task, ("academic_label", "label", "display_name"))) or system
    charge = _value_from_task(task, ("charge", "total_charge"))
    multiplicity = _value_from_task(task, ("multiplicity", "spin_multiplicity"))
    if type(charge) is not int:
        raise DualAudienceDeliveryError(
            f"converged structure {label or system or '<unnamed>'!r} requires Charge as an integer"
        )
    if type(multiplicity) is not int or multiplicity < 1:
        raise DualAudienceDeliveryError(
            f"converged structure {label or system or '<unnamed>'!r} requires Multiplicity as an integer >= 1"
        )
    energy = explicit_baseline_energy if explicit_baseline_energy is not None else generic_energy
    if system is None or energy is None:
        return None

    comment = (
        f"System={system} Label={label or system} Formula={computed_formula} "
        f"Charge={charge} Multiplicity={multiplicity} Energy_Ha={energy:.6f}"
    )
    if sp_energy is not None:
        comment += f" SP_Energy_Ha={sp_energy:.6f}"
    atom_lines = "\n".join(
        f"{symbol} {x:.10f} {y:.10f} {z:.10f}"
        for symbol, (x, y, z) in zip(symbols, positions)
    )
    return f"{len(symbols)}\n{comment}\n{atom_lines}\n", str(system)


def _safe_stem(value: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._-")
    return cleaned[:64] or fallback


def _artifact_descriptors(request: FinalProjectReportRequest) -> list[Mapping[str, Any]]:
    found: list[Mapping[str, Any]] = []
    for key in ("consumed_input_artifacts", "derived_artifacts"):
        for item in request.analysis_receipt.get(key, ()) or ():
            if isinstance(item, Mapping):
                ref = item.get("object_ref") if isinstance(item.get("object_ref"), Mapping) else item
                artifact_id = ref.get("object_id") or ref.get("artifact_id")
                if artifact_id:
                    found.append({
                        "artifact_id": str(artifact_id),
                        "sha256": ref.get("sha256") or item.get("sha256"),
                        "role": item.get("role") or ("input" if key == "consumed_input_artifacts" else "output"),
                        "format_id": item.get("format_id") or ref.get("format_id"),
                    })
    unique: dict[str, Mapping[str, Any]] = {}
    for item in found:
        unique[str(item["artifact_id"])] = item
    return list(unique.values())


def _owner_workbook(
    path: Path,
    request: FinalProjectReportRequest,
    api: Any,
    project_root: Path,
    visualization_inventory: Sequence[Mapping[str, Any]],
    report_result: FinalProjectReportResult,
) -> None:
    from openpyxl import Workbook

    workbook = Workbook()
    overview = workbook.active
    overview.title = "Overview"
    overview.append(["Field", "Value"])
    overview.append(["Project ID", request.project_id])
    overview.append(["Project Run ID", request.project_run_id])
    overview.append(["Report Mode", report_result.report_mode])
    overview.append(["Task Count", len(request.subtasks)])

    task_sheet = workbook.create_sheet("Subtask_QC_and_Results")
    headers = [
        "Task_ID", "JobID", "System", "Formula", "Charge", "Multiplicity",
        "Task_Status", "QC_Status", "QC_Grade", "Convergence_Status",
        "Electronic_Energy_Ha", "Artifact_IDs",
    ]
    task_sheet.append(headers)
    for index, task in enumerate(request.subtasks):
        parsed = _parsed(task)
        qc = next((task.get(key) for key in ("qc", "quality", "quality_check", "qc_result") if isinstance(task.get(key), Mapping)), {})
        task_sheet.append([
            task.get("task_id") or task.get("id") or f"subtask-{index + 1}",
            _value_from_task(task, ("job_id", "scheduler_job_id", "slurm_job_id", "JobID")),
            _system_name(task),
            _value_from_task(task, ("formula", "chemical_formula")),
            _value_from_task(task, ("charge", "total_charge")),
            _value_from_task(task, ("multiplicity", "spin_multiplicity")),
            _task_status(task),
            _qc_status(task),
            _first_value((qc, task), ("grade", "quality_grade", "level")),
            _convergence_label(task),
            _value_from_task(task, ("total_energy_ha", "total_energy_hartree", "energy_ha", "electronic_energy_ha")),
            ", ".join(_task_artifact_ids(task)),
        ])
    task_sheet.freeze_panes = "A2"
    task_sheet.auto_filter.ref = task_sheet.dimensions

    provenance = workbook.create_sheet("Artifact_Provenance")
    provenance.append(["Artifact_ID", "Role", "Format", "SHA-256", "Size_Bytes", "Parent_Artifact_IDs", "Stored_Relative_Path"])
    for item in _artifact_descriptors(request):
        artifact_id = str(item["artifact_id"])
        try:
            record = _read_artifact_record(api, project_root, artifact_id)
        except DualAudienceDeliveryError:
            record = {}
        provenance.append([
            artifact_id,
            item.get("role") or record.get("role"),
            item.get("format_id") or record.get("format_id"),
            item.get("sha256") or record.get("sha256"),
            record.get("size_bytes"),
            json.dumps(record.get("parent_artifact_ids") or [], ensure_ascii=False),
            record.get("stored_relative_path"),
        ])
    for name, descriptor in report_result.deliverables.items():
        provenance.append([
            descriptor.get("artifact_id"),
            f"report_deliverable:{name}",
            descriptor.get("format_id"),
            descriptor.get("sha256"),
            descriptor.get("size_bytes"),
            json.dumps(descriptor.get("parent_artifact_ids") or [], ensure_ascii=False),
            None,
        ])
    for item in report_result.visualization_artifacts:
        provenance.append([
            item.get("artifact_id"),
            item.get("role") or "figure",
            item.get("format_id"),
            item.get("sha256"),
            item.get("size_bytes"),
            json.dumps(item.get("parent_artifact_ids") or [], ensure_ascii=False),
            None,
        ])
    provenance.freeze_panes = "A2"
    provenance.auto_filter.ref = provenance.dimensions

    figures = workbook.create_sheet("Visualization_Inventory")
    figures.append(["Artifact_ID", "File", "Format", "Role", "SHA-256"])
    for item in visualization_inventory:
        figures.append([
            item.get("artifact_id"), item.get("file_name"), item.get("format_id"),
            item.get("role"), item.get("sha256"),
        ])
    figures.freeze_panes = "A2"
    workbook.save(path)
    workbook.close()


def _copy_report_artifact(
    name: str,
    target: Path,
    result: FinalProjectReportResult,
    api: Any,
    project_root: Path,
) -> Path:
    descriptor = result.deliverables.get(name)
    if not isinstance(descriptor, Mapping) or not descriptor.get("artifact_id"):
        raise DualAudienceDeliveryError(f"the verified report is missing deliverable {name!r}")
    source, _record = _resolve_artifact(api, project_root, str(descriptor["artifact_id"]))
    shutil.copyfile(source, target)
    return target


def _visualization_figure_items(report_result: FinalProjectReportResult) -> list[Mapping[str, Any]]:
    items = list(report_result.visualization_artifacts)
    if not items:
        items = list(report_result.visualization_bundle.get("registered_visualization_artifacts") or ())
    return [item for item in items if isinstance(item, Mapping) and item.get("artifact_id")]


def _qa_report_mapping(value: Any) -> dict[str, Mapping[str, Any]]:
    reports: dict[str, Mapping[str, Any]] = {}
    if isinstance(value, Mapping):
        nested = value.get("reports")
        if isinstance(nested, (list, tuple)):
            value = nested
        elif "schema_version" in value:
            key = str(value.get("artifact_id") or value.get("file_name") or "*")
            reports[key] = value
            return reports
        else:
            for key, item in value.items():
                if isinstance(item, Mapping):
                    reports[str(key)] = item
            return reports
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            if not isinstance(item, Mapping):
                continue
            report = item.get("report") if isinstance(item.get("report"), Mapping) else item
            key = str(item.get("artifact_id") or item.get("file_name") or report.get("artifact_id") or report.get("file_name") or index)
            reports[key] = report
    return reports


def _load_visual_qa_report(
    item: Mapping[str, Any],
    *,
    supplied_reports: Mapping[str, Mapping[str, Any]],
    api: Any,
    project_root: Path,
    known_ids: set[str],
    allow_singleton_fallback: bool,
) -> Mapping[str, Any] | None:
    for key in ("visual_qa_report", "visual_qa", "qa_report"):
        value = item.get(key)
        if isinstance(value, Mapping):
            return value
    report_artifact_id = (
        item.get("visual_qa_report_artifact_id")
        or item.get("qa_report_artifact_id")
    )
    if report_artifact_id:
        artifact_id = str(report_artifact_id)
        if artifact_id not in known_ids:
            return None
        source_path, _record = _resolve_artifact(api, project_root, artifact_id)
        try:
            payload = json.loads(source_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DualAudienceDeliveryError(
                f"Visual QA report Artifact {artifact_id!r} is not valid UTF-8 JSON"
            ) from exc
        return payload if isinstance(payload, Mapping) else None
    artifact_id = str(item.get("artifact_id") or "")
    file_name = str(item.get("file_name") or item.get("original_name") or "")
    matched = supplied_reports.get(artifact_id) or supplied_reports.get(file_name)
    if matched is not None:
        return matched
    if allow_singleton_fallback and len(supplied_reports) == 1:
        return next(iter(supplied_reports.values()))
    return supplied_reports.get("*") if allow_singleton_fallback else None


def _validate_visual_qa_gate(
    report_result: FinalProjectReportResult,
    *,
    strict_visual_qa: bool,
    visual_qa_reports: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
    api: Any,
    project_root: Path,
    known_ids: set[str],
) -> list[dict[str, Any]]:
    items = _visualization_figure_items(report_result)
    if not strict_visual_qa or not items:
        return []
    supplied = _qa_report_mapping(visual_qa_reports)
    bundle_reports = _qa_report_mapping(report_result.visualization_bundle.get("visual_qa_reports"))
    supplied = {**bundle_reports, **supplied}
    failures: list[str] = []
    audit: list[dict[str, Any]] = []
    for index, item in enumerate(items, start=1):
        artifact_id = str(item.get("artifact_id") or f"figure-{index}")
        try:
            qa = _load_visual_qa_report(
                item,
                supplied_reports=supplied,
                api=api,
                project_root=project_root,
                known_ids=known_ids,
                allow_singleton_fallback=len(items) == 1,
            )
        except (DualAudienceDeliveryError, OSError) as exc:
            failures.append(f"{artifact_id}: {exc}")
            continue
        if not isinstance(qa, Mapping):
            failures.append(f"{artifact_id}: missing visual_qa_report.v1.0.0")
            continue
        issues: list[str] = []
        if qa.get("schema_version") != "visual_qa_report.v1.0.0":
            issues.append("schema_version must be visual_qa_report.v1.0.0")
        if qa.get("passed") is not True:
            issues.append("passed must be true")
        for field_name in ("collision_count", "clipping_count"):
            value = qa.get(field_name)
            if type(value) is not int or value != 0:
                issues.append(f"{field_name} must equal 0 (received {value!r})")
        dpi = qa.get("dpi")
        if isinstance(dpi, bool) or not isinstance(dpi, (int, float)) or not math.isfinite(float(dpi)) or float(dpi) < 300:
            issues.append(f"dpi must be >= 300 (received {dpi!r})")
        collisions = qa.get("collisions") or qa.get("collision_items") or ()
        clipping = qa.get("clipping_items") or qa.get("clippings") or ()
        if issues:
            details = []
            if collisions:
                rendered_collisions = list(collisions) if isinstance(collisions, (list, tuple)) else [collisions]
                details.append(f"collision_items={rendered_collisions!r}")
            if clipping:
                rendered_clipping = list(clipping) if isinstance(clipping, (list, tuple)) else [clipping]
                details.append(f"clipping_items={rendered_clipping!r}")
            suffix = "; " + "; ".join(details) if details else ""
            failures.append(f"{artifact_id}: " + ", ".join(issues) + suffix)
        audit.append({
            "artifact_id": artifact_id,
            "schema_version": qa.get("schema_version"),
            "passed": qa.get("passed"),
            "collision_count": qa.get("collision_count"),
            "clipping_count": qa.get("clipping_count"),
            "dpi": qa.get("dpi"),
            "issues": issues,
        })
    if failures:
        raise DualAudienceDeliveryError(
            "publication figures blocked by strict Visual QA Gate: " + " | ".join(failures)
        )
    return audit


def _copy_figures(
    result: FinalProjectReportResult,
    api: Any,
    project_root: Path,
    owner_dir: Path,
    journal_dir: Path,
) -> list[dict[str, Any]]:
    owner_figures = owner_dir / "visualizations"
    journal_figures = journal_dir / "figures"
    owner_figures.mkdir()
    journal_figures.mkdir()
    inventory: list[dict[str, Any]] = []
    candidates = list(result.visualization_artifacts)
    if not candidates:
        candidates = list(result.visualization_bundle.get("registered_visualization_artifacts") or ())
    for index, item in enumerate(candidates, start=1):
        if not isinstance(item, Mapping) or not item.get("artifact_id"):
            continue
        artifact_id = str(item["artifact_id"])
        try:
            source, record = _resolve_artifact(api, project_root, artifact_id)
        except (DualAudienceDeliveryError, OSError):
            continue
        format_id = str(item.get("format_id") or record.get("format_id") or source.suffix.lstrip(".")).lower()
        original_name = str(record.get("original_name") or record.get("file_name") or source.name)
        suffix = Path(original_name).suffix.lower() or source.suffix.lower()
        if suffix not in _FIGURE_SUFFIXES:
            aliases = {"tif": ".tif", "tiff": ".tiff", "png": ".png", "svg": ".svg", "pdf": ".pdf"}
            suffix = aliases.get(format_id, "")
        if suffix not in _FIGURE_SUFFIXES:
            continue
        label_stem = _academic_label(Path(original_name).stem)
        safe_stem = _safe_stem(label_stem or "publication_figure", "publication_figure")
        filename = f"fig{index}_{safe_stem}{suffix}"
        shutil.copyfile(source, owner_figures / filename)
        shutil.copyfile(source, journal_figures / filename)
        inventory.append({
            "figure_number": index,
            "artifact_id": artifact_id,
            "file_name": filename,
            "format_id": format_id,
            "role": item.get("role") or record.get("role") or "figure",
            "sha256": item.get("sha256") or record.get("sha256"),
            "parent_artifact_ids": list(item.get("parent_artifact_ids") or record.get("parent_artifact_ids") or ()),
            "original_stem": Path(original_name).stem,
            "verified_readback": item.get("verified_readback") is True,
        })
    return inventory


def _task_hill_formula(task: Mapping[str, Any]) -> str | None:
    parsed = _parsed(task)
    coordinates = None
    for key in ("optimized_coordinates", "coordinates", "cartesian_coordinates", "xyz"):
        coordinates = _coordinates_from_value(parsed.get(key))
        if coordinates:
            break
    declared = _value_from_task(task, ("formula", "chemical_formula"))
    if coordinates:
        symbols, _positions = coordinates
        formula = _formula_from_symbols(symbols)
        if declared not in (None, "") and _formula_counts(str(declared)) != _formula_counts(formula):
            raise DualAudienceDeliveryError(
                f"declared formula {declared!r} does not match coordinate composition {formula!r}"
            )
        return formula
    return _academic_value(declared)


def _finite_frequencies(task: Mapping[str, Any]) -> list[float]:
    raw = _value_from_task(task, _VIBRATION_ALIASES)
    if not isinstance(raw, (list, tuple)):
        return []
    return [number for item in raw if (number := _number(item)) is not None]


def _first_numeric(sources: Sequence[Mapping[str, Any]], aliases: Sequence[str]) -> float | None:
    """Resolve aliases in declared priority order, independent of mapping insertion order."""
    for alias in aliases:
        value = _number(_first_value(sources, (alias,)))
        if value is not None:
            return value
    return None


def _style_si_workbook(workbook: Any) -> None:
    from openpyxl.styles import Alignment, Border, Font, Side

    top_bottom = Side(style="medium", color="000000")
    header_rule = Side(style="thin", color="000000")
    for sheet in workbook.worksheets:
        sheet.freeze_panes = "A2"
        sheet.sheet_view.showGridLines = False
        sheet.auto_filter.ref = sheet.dimensions if sheet.max_row > 1 else None
        for cell in sheet[1]:
            cell.font = Font(bold=True)
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = Border(top=top_bottom, bottom=header_rule)
        if sheet.max_row > 1:
            for cell in sheet[sheet.max_row]:
                cell.border = Border(
                    left=cell.border.left,
                    right=cell.border.right,
                    top=cell.border.top,
                    bottom=top_bottom,
                )
        for column_cells in sheet.columns:
            values = [str(cell.value) for cell in column_cells if cell.value is not None]
            width = min(48, max(12, max((len(value) for value in values), default=8) + 2))
            sheet.column_dimensions[column_cells[0].column_letter].width = width
        sheet.row_dimensions[1].height = 32


def _format_bond_lengths(value: Any) -> str | None:
    """Render keyed bond distances with three decimal places and no internal labels."""
    if not isinstance(value, Mapping):
        number = _number(value)
        return f"{number:.3f}" if number is not None else _academic_value(value)
    rows: list[str] = []
    for key, raw in value.items():
        number = _number(raw)
        label = _academic_label(str(key))
        if number is not None and label:
            rows.append(f"{label}: {number:.3f}")
    return "; ".join(rows) if rows else None


def _build_si_tables(path: Path, request: FinalProjectReportRequest, known_ids: set[str]) -> None:
    from openpyxl import Workbook

    workbook = Workbook()
    s1 = workbook.active
    s1.title = "Table S1 Reaction Energetics"
    s1.append([
        "Reaction Step / Pathway", "System", "ΔE (eV)", "ΔE_ZPE (eV)",
        "-TΔS (eV)", "ΔG (eV)", "Selectivity ΔΔG (eV)", "Desorption ΔG_des (eV)",
    ])

    s2 = workbook.create_sheet("Table S2 Converged States")
    s2.append([
        "Academic Label", "Standard Hill Formula", "Charge", "Multiplicity",
        "E_elec (Ha)", "Max Force (Ha/Bohr)", "Imaginary Modes",
    ])

    s3 = workbook.create_sheet("Table S3 Electronic Descriptors")
    s3.append([
        "Academic Label", "d-band Center ε_d (eV)", "Charge Transfer Δq (e)",
        "Condensed Fukui f_k+", "Condensed Fukui f_k-", "Key Bond Lengths (Å)", "Mayer/Fuzzy Bond Orders",
    ])

    # Spreadsheet applications enforce a 31-character worksheet-name limit.
    s4 = workbook.create_sheet("Table S4 Vibrational Thermochem")
    s4.append([
        "Academic Label", "E_ZPE (eV)", "∫Cp dT (eV)", "TS (eV)", "G_corr (eV)",
        "Lowest Real Freq (cm⁻¹)", "Imaginary Freqs (cm⁻¹)",
    ])

    for task in request.subtasks:
        if not _trusted_task(task, known_ids):
            continue
        parsed = _parsed(task)
        sources = (task, parsed)
        system = _academic_label(_system_name(task))
        label = _academic_label(_value_from_task(task, ("academic_label", "label", "display_name"))) or system
        if system is None:
            continue
        frequencies = _finite_frequencies(task)
        real = [item for item in frequencies if item > 0]
        imaginary = [item for item in frequencies if item < 0]
        formula = _task_hill_formula(task)
        charge = _si_cell_value(_first_value(sources, ("charge", "total_charge")))
        multiplicity = _si_cell_value(_first_value(sources, ("multiplicity", "spin_multiplicity")))
        family = _task_family(task)
        energy_role = str(_value_from_task(task, ("energy_role", "energy_provenance_role")) or "").casefold()
        electronic_energy = None
        if family == "geo_opt" or energy_role == "geo_opt_baseline":
            electronic_energy = _first_numeric(sources, (
                "geo_opt_baseline_energy_ha", "geo_opt_energy_ha",
                "total_energy_ha", "total_energy_hartree", "energy_ha", "electronic_energy_ha",
            ))
        max_force = _first_numeric(sources, (
            "max_force_ha_bohr", "max_force", "maximum_force", "maximum_force_ha_bohr",
        ))
        s2.append([
            label or system, formula, charge, multiplicity, electronic_energy,
            max_force, len(imaginary) if frequencies else None,
        ])

        reaction_step = _academic_label(_first_value(sources, (
            "reaction_step", "pathway", "reaction", "step_label", "elementary_step",
        ))) or label or system
        s1.append([
            reaction_step,
            system,
            _first_numeric(sources, ("delta_e_ev", "reaction_energy_ev", "delta_energy_ev", "relative_energy_ev")),
            _first_numeric(sources, ("delta_e_zpe_ev", "reaction_energy_zpe_ev", "delta_energy_zpe_ev")),
            _first_numeric(sources, ("minus_t_delta_s_ev", "minus_tds_ev", "minus_t_delta_s", "thermal_entropy_term_ev")),
            _first_numeric(sources, ("delta_g_ev", "reaction_free_energy_ev", "delta_gibbs_ev")),
            _first_numeric(sources, ("selectivity_delta_delta_g_ev", "selectivity_ddg_ev", "delta_delta_g_ev")),
            _first_numeric(sources, ("desorption_delta_g_ev", "delta_g_des_ev", "desorption_free_energy_ev")),
        ])

        charge_transfer = _academic_value(_first_value(sources, (
            "charge_transfer", "charge_transfers", "atomic_charges", "partial_charges", "bader_charges",
        )))
        s3.append([
            label or system,
            _first_numeric(sources, ("d_band_center_ev", "d_band_centre_ev", "epsilon_d_ev")),
            charge_transfer,
            _academic_value(_first_value(sources, ("fukui_plus", "fukui_f_plus", "condensed_fukui_plus", "fk_plus"))),
            _academic_value(_first_value(sources, ("fukui_minus", "fukui_f_minus", "condensed_fukui_minus", "fk_minus"))),
            _format_bond_lengths(_first_value(sources, ("key_bond_lengths", "bond_lengths", "selected_bond_lengths"))),
            _academic_value(_first_value(sources, ("mayer_bond_orders", "fuzzy_bond_orders", "bond_orders", "mayer_orders"))),
        ])

        s4.append([
            label or system,
            _first_numeric(sources, ("zpe_ev", "zero_point_energy_ev", "e_zpe_ev")),
            _first_numeric(sources, ("integral_cp_dt_ev", "heat_capacity_integral_ev", "int_cp_dt_ev")),
            _first_numeric(sources, ("ts_ev", "entropy_term_ts_ev", "temperature_entropy_ev")),
            _first_numeric(sources, ("g_corr_ev", "g_correction_ev", "thermal_correction_gibbs_ev", "gibbs_correction_ev")),
            min(real) if real else None,
            ", ".join(f"{item:.1f}" for item in imaginary) if imaginary else None,
        ])

    for row in s1.iter_rows(min_row=2, min_col=3, max_col=8):
        for cell in row:
            cell.number_format = "0.000"
    for row in s2.iter_rows(min_row=2):
        row[4].number_format = "0.000000"
        row[5].number_format = "0.00E+00"
    for row in s3.iter_rows(min_row=2, min_col=2, max_col=2):
        row[0].number_format = "0.000"
    for row in s4.iter_rows(min_row=2, min_col=2, max_col=6):
        for cell in row:
            cell.number_format = "0.000"
    _style_si_workbook(workbook)
    workbook.save(path)
    workbook.close()


def _write_coordinates(
    path: Path,
    request: FinalProjectReportRequest,
    api: Any,
    project_root: Path,
    known_ids: set[str],
    *,
    structures_dir: Path | None = None,
) -> tuple[int, list[str]]:
    frames: list[str] = []
    warnings: list[str] = []
    index_rows: list[dict[str, Any]] = []
    if structures_dir is not None:
        structures_dir.mkdir(parents=True, exist_ok=False)
    for task in request.subtasks:
        if not _trusted_task(task, known_ids):
            continue
        frame = _task_coordinate_frame(task, api=api, project_root=project_root, known_ids=known_ids)
        if frame is None:
            warnings.append("A task did not provide a verified converged Cartesian coordinate frame.")
            continue
        frame_number = len(frames) + 1
        frame_text = frame[0]
        lines = frame_text.splitlines()
        atom_count = int(lines[0])
        comment = lines[1]
        label_match = re.search(r"\\bLabel=(.*?) Formula=", comment)
        formula_match = re.search(r"\\bFormula=([^ ]+)", comment)
        charge_match = re.search(r"\\bCharge=(-?\\d+)", comment)
        multiplicity_match = re.search(r"\\bMultiplicity=(\\d+)", comment)
        energy_match = re.search(r"\\bEnergy_Ha=(-?(?:\\d+(?:\\.\\d*)?|\\.\\d+)(?:[Ee][+-]?\\d+)?)", comment)
        if not all((label_match, formula_match, charge_match, multiplicity_match, energy_match)):
            raise DualAudienceDeliveryError("coordinate frame is missing required academic index metadata")
        label = label_match.group(1).strip()
        safe_label = _safe_stem(label, "converged_state")
        filename = f"{frame_number:02d}_{safe_label}.xyz"
        if structures_dir is not None:
            (structures_dir / filename).write_text(frame_text, encoding="utf-8", newline="\\n")
            index_rows.append({
                "Frame": frame_number,
                "Filename": filename,
                "Academic_Label": label,
                "Hill_Formula": formula_match.group(1),
                "Atom_Count": atom_count,
                "Charge": int(charge_match.group(1)),
                "Multiplicity": int(multiplicity_match.group(1)),
                "Energy_Ha": float(energy_match.group(1)),
            })
        frames.append(frame_text)
    path.write_text("".join(frames), encoding="utf-8", newline="\\n")
    if structures_dir is not None:
        index_path = structures_dir / "INDEX.csv"
        with index_path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(
                stream,
                fieldnames=[
                    "Frame", "Filename", "Academic_Label", "Hill_Formula",
                    "Atom_Count", "Charge", "Multiplicity", "Energy_Ha",
                ],
            )
            writer.writeheader()
            for row in index_rows:
                writer.writerow(row)
    return len(frames), warnings


def _scan_for_leaks(journal_dir: Path) -> None:
    failures: list[str] = []
    for path in sorted(journal_dir.rglob("*")):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix == ".xlsx":
            from openpyxl import load_workbook
            workbook = load_workbook(path, read_only=True, data_only=True)
            try:
                for sheet in workbook.worksheets:
                    for row in sheet.iter_rows(values_only=True):
                        for value in row:
                            if isinstance(value, str) and _contains_internal_or_path(value):
                                failures.append(f"{path.name}:{sheet.title}")
            finally:
                workbook.close()
            continue
        if suffix in _TEXT_SUFFIXES or suffix in _FIGURE_SUFFIXES:
            raw = path.read_bytes()
            text = raw.decode("utf-8", errors="ignore")
            if _contains_internal_or_path(text):
                failures.append(path.name)
    if failures:
        raise DualAudienceDeliveryError(
            "journal package contains internal engineering metadata or local paths: "
            + ", ".join(sorted(set(failures)))
        )


def _prepare_package_directory(path: Path) -> None:
    if path.exists():
        if not path.is_dir() or any(path.iterdir()):
            raise DualAudienceDeliveryError(f"delivery package directory already exists and is not empty: {path}")
    else:
        path.mkdir(parents=True)


def build_dual_audience_delivery(
    request: FinalProjectReportRequest | Mapping[str, Any],
    *,
    data_analysis_api: Any,
    project_root: str | Path,
    delivery_root: str | Path,
    visualization_executor: Any | None = None,
    data_analysis_source_root: str | Path | None = None,
    auto_discover_visualizations: bool = True,
    strict_visual_qa: bool = True,
    visual_qa_reports: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
) -> DualAudienceDeliveryResult:
    """Build two isolated deliverables from the existing verified report contract."""
    selected = request if isinstance(request, FinalProjectReportRequest) else FinalProjectReportRequest.from_mapping(request)
    root = Path(project_root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise DualAudienceDeliveryError("project_root must be an existing directory")
    delivery = Path(delivery_root).expanduser().resolve()
    delivery.mkdir(parents=True, exist_ok=True)
    owner_dir = delivery / "owner_audit_bundle"
    journal_dir = delivery / "journal_submission_package"
    _prepare_package_directory(owner_dir)
    _prepare_package_directory(journal_dir)

    report = build_manuscript_grade_deliverables(
        selected,
        data_analysis_api=data_analysis_api,
        project_root=root,
        visualization_executor=visualization_executor,
        data_analysis_source_root=data_analysis_source_root,
        auto_discover_visualizations=auto_discover_visualizations,
    )
    if report.status == "BLOCKED_WAITING_FOR_SUBTASKS":
        return DualAudienceDeliveryResult(
            status=report.status,
            owner_audit_directory=str(owner_dir),
            journal_submission_directory=str(journal_dir),
            report_result=report,
            warnings=("The existing final-report gate blocked packaging; no journal package was populated.",),
        )

    _copy_report_artifact("computational_methods.md", owner_dir / "computational_methods_internal.md", report, data_analysis_api, root)
    _copy_report_artifact("scientific_conclusions.md", owner_dir / "scientific_conclusions.md", report, data_analysis_api, root)
    _copy_report_artifact("project_results_summary.xlsx", owner_dir / "project_results_summary_full.xlsx", report, data_analysis_api, root)
    _copy_report_artifact("visualization_bundle", owner_dir / "visualization_bundle.json", report, data_analysis_api, root)

    known_ids = _known_receipt_artifact_ids(selected)
    visual_qa_audit = _validate_visual_qa_gate(
        report,
        strict_visual_qa=strict_visual_qa,
        visual_qa_reports=visual_qa_reports,
        api=data_analysis_api,
        project_root=root,
        known_ids=known_ids,
    )
    inventory = _copy_figures(report, data_analysis_api, root, owner_dir, journal_dir)
    if visual_qa_audit:
        (owner_dir / "visual_qa_audit.json").write_text(
            json.dumps(visual_qa_audit, ensure_ascii=False, sort_keys=True, indent=2) + "\\n",
            encoding="utf-8",
        )
    _owner_workbook(owner_dir / "owner_audit_summary.xlsx", selected, data_analysis_api, root, inventory, report)
    provenance = {
        "report_mode": report.report_mode,
        "project_id": selected.project_id,
        "project_run_id": selected.project_run_id,
        "source_artifacts": [],
        "report_deliverables": {name: dict(value) for name, value in report.deliverables.items()},
        "visualization_artifacts": [dict(item) for item in report.visualization_artifacts],
        "visualization_bundle": dict(report.visualization_bundle),
    }
    for descriptor in _artifact_descriptors(selected):
        artifact_id = str(descriptor["artifact_id"])
        record = _read_artifact_record(data_analysis_api, root, artifact_id)
        provenance["source_artifacts"].append({
            **dict(descriptor),
            "size_bytes": record.get("size_bytes"),
            "parent_artifact_ids": list(record.get("parent_artifact_ids") or ()),
            "stored_relative_path": record.get("stored_relative_path"),
            "verified_readback": True,
        })
    (owner_dir / "provenance_manifest.json").write_text(
        json.dumps(provenance, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    (owner_dir / "visualization_inventory.json").write_text(
        json.dumps(inventory, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    if report.visualization_bundle:
        (owner_dir / "visualization_manifest.json").write_text(
            json.dumps(dict(report.visualization_bundle), ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )

    methods, missing_methods = _build_methods_manuscript(selected, known_ids)
    (journal_dir / "computational_methods_manuscript.md").write_text(methods, encoding="utf-8")
    _build_si_tables(journal_dir / "SI_tables.xlsx", selected, known_ids)
    coordinate_count, coordinate_warnings = _write_coordinates(
        journal_dir / "SI_optimized_coordinates.xyz",
        selected,
        data_analysis_api,
        root,
        known_ids,
    )
    warnings = [
        *(f"Method parameter not declared in verified scientific metadata: {item}" for item in missing_methods),
        *coordinate_warnings,
    ]
    (owner_dir / "owner_audit_warnings.json").write_text(
        json.dumps({"missing_method_parameters": missing_methods, "packaging_warnings": warnings}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    _scan_for_leaks(journal_dir)
    return DualAudienceDeliveryResult(
        status="COMPLETED" if report.status == "COMPLETED" else report.status,
        owner_audit_directory=str(owner_dir),
        journal_submission_directory=str(journal_dir),
        report_result=report,
        warnings=tuple(warnings),
    )


def _task_records_from_payload(payload: Any) -> list[Mapping[str, Any]]:
    if not isinstance(payload, Mapping):
        return []
    tasks = payload.get("subtasks")
    if isinstance(tasks, (list, tuple)):
        return [item for item in tasks if isinstance(item, Mapping)]
    for key in ("task", "subtask", "result_record"):
        nested = payload.get(key)
        if isinstance(nested, Mapping):
            return [nested]
    if any(key in payload for key in ("parsed_results", "analysis_result", "task_status", "slurm_terminal_state")):
        return [payload]
    if any(key in payload for key in ("task_id", "subtask_id", "id")) and any(
        key in payload for key in ("status", "state", "qc", "quality_status")
    ):
        return [payload]
    return []


def _request_template_mapping(template: FinalProjectReportRequest | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(template, FinalProjectReportRequest):
        return {
            "project_id": template.project_id,
            "project_run_id": template.project_run_id,
            "all_tasks_completed": template.all_tasks_completed,
            "explicit_user_request": template.explicit_user_request,
            "subtasks": [],
            "calculation_plan": dict(template.calculation_plan),
            "calculation_plan_frozen": template.calculation_plan_frozen,
            "analysis_receipt": dict(template.analysis_receipt),
            "input_deck_parameters": dict(template.input_deck_parameters),
            "requested_visualizations": list(template.requested_visualizations),
        }
    return dict(template)


def collect_subtask_results_from_dirs(
    sources: Sequence[tuple[str, str | Path]],
    *,
    request_template: FinalProjectReportRequest | Mapping[str, Any],
) -> FinalProjectReportRequest:
    """Read task manifests from multiple execution directories into one request.

    This collector is deliberately read-only. It requires the project-level
    frozen plan and completed AnalysisRun receipt from request_template; it
    imports only task records that already exist in the supplied locations.
    """
    if not isinstance(sources, (list, tuple)) or not sources:
        raise DualAudienceDeliveryError("sources must be a non-empty sequence of (label, directory_or_manifest) pairs")
    tasks: list[dict[str, Any]] = []
    for label, location in sources:
        if not isinstance(label, str) or not label.strip():
            raise DualAudienceDeliveryError("each source requires a non-empty label")
        source_path = Path(location).expanduser().resolve(strict=True)
        if source_path.is_dir():
            manifest_paths = sorted(
                item for item in source_path.rglob("*.json")
                if item.is_file() and not any(part.startswith(".") for part in item.relative_to(source_path).parts)
            )
        elif source_path.is_file():
            manifest_paths = [source_path]
        else:
            raise DualAudienceDeliveryError(f"source is neither a file nor a directory: {source_path}")
        extracted: list[Mapping[str, Any]] = []
        for manifest_path in manifest_paths:
            if manifest_path.is_symlink():
                continue
            try:
                payload = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            extracted.extend(_task_records_from_payload(payload))
        if not extracted:
            raise DualAudienceDeliveryError(f"no task-result manifest was found in source {label!r}")
        for index, task_record in enumerate(extracted, start=1):
            task = dict(task_record)
            if not any(task.get(key) for key in ("task_id", "id", "subtask_id")):
                task["task_id"] = label if len(extracted) == 1 else f"{label}-{index}"
            task.setdefault("source_label", label)
            tasks.append(task)

    if not tasks:
        raise DualAudienceDeliveryError("no task result records were collected")
    mapping = _request_template_mapping(request_template)
    mapping["subtasks"] = tasks
    mapping["all_tasks_completed"] = bool(tasks) and all(
        _task_status(task) == "COMPLETED" and _qc_status(task) in _PASS_STATES
        for task in tasks
    )
    return FinalProjectReportRequest.from_mapping(mapping)


__all__ = [
    "DualAudienceDeliveryError",
    "DualAudienceDeliveryResult",
    "build_dual_audience_delivery",
    "collect_subtask_results_from_dirs",
]
