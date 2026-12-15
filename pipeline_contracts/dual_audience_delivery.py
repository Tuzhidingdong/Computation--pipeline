"""Split verified project results into owner-audit and journal-ready packages.

This module is a packaging layer: the existing report generator remains the
authority for task gates, Data_analysis artifact verification, registration,
and visualization lineage. This module never creates missing scientific data.
"""
from __future__ import annotations

from dataclasses import dataclass
import csv
import gzip
import hashlib
import io
import json
import math
import re
import shutil
import struct
import zlib
from pathlib import Path
from typing import Any, Mapping, Sequence

from .final_project_report import (
    FinalProjectReportRequest,
    FinalProjectReportResult,
    _PASS_STATES,
)
from .manuscript_and_viz_delivery import build_manuscript_grade_deliverables
from .academic_methods_renderer import (
    ComputationalMethodsSpec, MethodsValidationError, render_academic_methods_bundle,
    render_computational_methods,
)

HARTREE_TO_EV = 27.211386245988
_FIGURE_SUFFIXES = {".png", ".tif", ".tiff", ".svg", ".pdf"}
_TEXT_SUFFIXES = {".md", ".txt", ".json", ".xyz", ".csv", ".tsv", ".xml", ".svg", ".html", ".bib"}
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


_METAL_ELEMENTS = {
    "Li", "Be", "Na", "Mg", "Al", "K", "Ca", "Sc", "Ti", "V", "Cr", "Mn",
    "Fe", "Co", "Ni", "Cu", "Zn", "Ga", "Rb", "Sr", "Y", "Zr", "Nb", "Mo",
    "Tc", "Ru", "Rh", "Pd", "Ag", "Cd", "In", "Sn", "Cs", "Ba", "La", "Ce",
    "Pr", "Nd", "Pm", "Sm", "Eu", "Gd", "Tb", "Dy", "Ho", "Er", "Tm", "Yb",
    "Lu", "Hf", "Ta", "W", "Re", "Os", "Ir", "Pt", "Au", "Hg", "Tl", "Pb",
    "Bi", "Po", "Fr", "Ra", "Ac", "Th", "Pa", "U", "Np", "Pu", "Am", "Cm",
    "Bk", "Cf", "Es", "Fm", "Md", "No", "Lr", "Rf", "Db", "Sg", "Bh", "Hs",
    "Mt", "Ds", "Rg", "Cn", "Nh", "Fl", "Mc", "Lv",
}
_PDF_INFO_FIELDS = (
    "Title", "Author", "Subject", "Keywords", "Creator", "Producer",
    "CreationDate", "ModDate", "Trapped",
)


def _png_text_metadata(path: Path) -> list[str]:
    """Read only PNG tEXt/iTXt metadata; never decode image or compressed pixel data."""
    values: list[str] = []
    with path.open("rb") as stream:
        if stream.read(8) != b"\x89PNG\r\n\x1a\n":
            raise DualAudienceDeliveryError(f"PNG signature is invalid: {path.name}")
        found_iend = False
        while True:
            header = stream.read(8)
            if len(header) != 8:
                break
            length, chunk_type = struct.unpack(">I4s", header)
            if length > 64 * 1024 * 1024:
                raise DualAudienceDeliveryError(f"PNG metadata chunk is oversized: {path.name}")
            payload = stream.read(length)
            crc = stream.read(4)
            if len(payload) != length or len(crc) != 4:
                raise DualAudienceDeliveryError(f"PNG chunk stream is truncated: {path.name}")
            if chunk_type == b"tEXt":
                _keyword, separator, text_value = payload.partition(b"\x00")
                if separator:
                    values.append(text_value.decode("utf-8", errors="replace"))
            elif chunk_type == b"iTXt":
                parts = payload.split(b"\x00", 5)
                if len(parts) == 6:
                    _keyword, flag, method, _language, _translated, text_value = parts
                    if flag == b"\x01":
                        if method != b"\x00":
                            raise DualAudienceDeliveryError(f"PNG iTXt compression method is invalid: {path.name}")
                        try:
                            decompressor = zlib.decompressobj()
                            text_value = decompressor.decompress(text_value, 16 * 1024 * 1024 + 1)
                            if len(text_value) > 16 * 1024 * 1024:
                                raise DualAudienceDeliveryError(f"PNG iTXt metadata is oversized: {path.name}")
                        except zlib.error as exc:
                            raise DualAudienceDeliveryError(f"PNG iTXt metadata cannot be decoded: {path.name}") from exc
                    values.append(text_value.decode("utf-8", errors="replace"))
            elif chunk_type == b"IEND":
                found_iend = True
                break
    if not found_iend:
        raise DualAudienceDeliveryError(f"PNG file has no complete IEND chunk: {path.name}")
    return values


def _pdf_literal_value(value: bytes) -> str:
    """Decode one PDF literal or hexadecimal string without reading page streams."""
    if value.startswith(b"<") and value.endswith(b">"):
        payload = re.sub(rb"\s+", b"", value[1:-1])
        if len(payload) % 2:
            payload += b"0"
        try:
            decoded = bytes.fromhex(payload.decode("ascii"))
        except (ValueError, UnicodeDecodeError):
            return ""
    else:
        payload = value[1:-1]
        decoded_bytes = bytearray()
        cursor = 0
        escapes = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}
        while cursor < len(payload):
            current = payload[cursor]
            if current != 92:
                decoded_bytes.append(current)
                cursor += 1
                continue
            cursor += 1
            if cursor >= len(payload):
                break
            current = payload[cursor]
            if 48 <= current <= 55:
                digits = bytearray([current])
                cursor += 1
                for _ in range(2):
                    if cursor < len(payload) and 48 <= payload[cursor] <= 55:
                        digits.append(payload[cursor])
                        cursor += 1
                    else:
                        break
                decoded_bytes.append(int(digits.decode("ascii"), 8) & 255)
            elif current in (10, 13):
                cursor += 1
                if current == 13 and cursor < len(payload) and payload[cursor] == 10:
                    cursor += 1
            else:
                decoded_bytes.append(escapes.get(current, current))
                cursor += 1
        decoded = bytes(decoded_bytes)
    if decoded.startswith(b"\xfe\xff"):
        return decoded[2:].decode("utf-16-be", errors="replace")
    if decoded.startswith(b"\xff\xfe"):
        return decoded[2:].decode("utf-16-le", errors="replace")
    return decoded.decode("utf-8", errors="replace")


def _pdf_info_metadata(path: Path) -> list[str]:
    """Extract only standard PDF document-information dictionary fields."""
    raw = path.read_bytes()
    try:
        try:
            from pypdf import PdfReader
        except ImportError:
            from PyPDF2 import PdfReader
        metadata = PdfReader(str(path), strict=False).metadata
        if metadata is None:
            return []
        return [
            str(metadata[f"/{field}"])
            for field in _PDF_INFO_FIELDS
            if metadata.get(f"/{field}") is not None
        ]
    except ImportError:
        pass
    except Exception:
        # The narrow parser below is intentionally limited to the /Info dictionary.
        pass

    info_payload: bytes | None = None
    trailers = list(re.finditer(rb"trailer\s*<<(.*?)>>", raw, flags=re.DOTALL))
    for trailer in reversed(trailers):
        reference = re.search(rb"/Info\s+(\d+)\s+(\d+)\s+R", trailer.group(1))
        if reference:
            object_number, generation = int(reference.group(1)), int(reference.group(2))
            object_pattern = (
                rb"(?<![0-9])" + str(object_number).encode("ascii") + rb"\s+"
                + str(generation).encode("ascii") + rb"\s+obj\b(.*?)endobj"
            )
            object_match = re.search(object_pattern, raw, flags=re.DOTALL)
            if object_match is None:
                raise DualAudienceDeliveryError(
                    f"PDF Info dictionary cannot be safely inspected: {path.name}"
                )
            info_payload = object_match.group(1)
            break
        inline = re.search(rb"/Info\s*<<(.*?)>>", trailer.group(1), flags=re.DOTALL)
        if inline:
            info_payload = inline.group(1)
            break
    if info_payload is None:
        return []
    values: list[str] = []
    for field in _PDF_INFO_FIELDS:
        pattern = rb"/" + field.encode("ascii") + rb"\s*(\((?:\\.|[^\\)])*\)|<[0-9A-Fa-f\s]+>)"
        for match in re.finditer(pattern, info_payload):
            values.append(_pdf_literal_value(match.group(1)))
    return values


def _key_atom_indices(
    sources: Sequence[Mapping[str, Any]], symbols: Sequence[str],
) -> list[int]:
    """Select explicit key atoms, or metal centres when none were declared."""
    explicit = _first_value(sources, (
        "key_atoms", "key_atom_indices", "active_center_atoms",
        "active_centre_atoms", "coordination_center_atoms", "coordination_centre_atoms",
    ))
    if explicit is None:
        return [index for index, symbol in enumerate(symbols) if symbol in _METAL_ELEMENTS]
    if isinstance(explicit, Mapping):
        entries: list[Any] = []
        for key in ("atom_indices", "indices", "atoms", "elements", "atom_index", "index"):
            if key in explicit:
                value = explicit[key]
                entries.extend(value if isinstance(value, (list, tuple, set)) else [value])
        if not entries:
            entries = list(explicit.values())
    elif isinstance(explicit, (list, tuple, set)):
        entries = list(explicit)
    else:
        entries = [explicit]
    selected: set[int] = set()
    for entry in entries:
        if isinstance(entry, Mapping):
            entry = entry.get("atom_index", entry.get("index", entry.get("atom", entry.get("element"))))
        if isinstance(entry, bool) or entry is None:
            raise DualAudienceDeliveryError("key_atoms contains an invalid atom selector")
        if isinstance(entry, int):
            selected.add(entry - 1)
            continue
        token = str(entry).strip()
        numeric = re.fullmatch(r"(?:atom[-_ ]*)?(\d+)", token, flags=re.IGNORECASE)
        element_index = re.fullmatch(r"([A-Za-z]{1,2})[-_ ]*(\d+)", token)
        if numeric:
            selected.add(int(numeric.group(1)) - 1)
        elif element_index:
            index = int(element_index.group(2)) - 1
            if not 0 <= index < len(symbols) or symbols[index].casefold() != element_index.group(1).casefold():
                raise DualAudienceDeliveryError(f"key_atoms selector {token!r} does not match the coordinate frame")
            selected.add(index)
        elif token.casefold() == "metal":
            selected.update(index for index, symbol in enumerate(symbols) if symbol in _METAL_ELEMENTS)
        elif len(token) <= 2 and token.capitalize() in set(symbols):
            selected.update(index for index, symbol in enumerate(symbols) if symbol.casefold() == token.casefold())
        else:
            raise DualAudienceDeliveryError(f"key_atoms selector {token!r} is not an atom index or element")
    if any(index < 0 or index >= len(symbols) for index in selected):
        raise DualAudienceDeliveryError("key_atoms contains an index outside the coordinate frame")
    return sorted(selected)


def _logical_figure_contexts(contexts: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Collapse raster/vector exports into one logical figure record per Figure number."""
    grouped: dict[int, dict[str, Any]] = {}
    for raw in contexts:
        number = int(raw["figure_number"])
        files = [str(item) for item in (raw.get("file_names") or [raw.get("file_name")]) if item]
        current = grouped.get(number)
        if current is None:
            current = dict(raw)
            current["file_names"] = list(dict.fromkeys(files))
            grouped[number] = current
            continue
        current["file_names"] = list(dict.fromkeys([*current["file_names"], *files]))
        current["table_ids"] = list(dict.fromkeys([
            *current.get("table_ids", ()), *raw.get("table_ids", ()),
        ]))
        structures = {
            (int(item["Frame"]), str(item["Filename"])): dict(item)
            for item in [*current.get("structures", ()), *raw.get("structures", ())]
        }
        current["structures"] = sorted(structures.values(), key=lambda item: int(item["Frame"]))
        if current.get("caption") != raw.get("caption"):
            raise DualAudienceDeliveryError(
                f"raster/vector exports for Figure {number} have inconsistent captions"
            )
    return [grouped[key] for key in sorted(grouped)]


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


def _canonical_methods_engine(value: Any) -> str | None:
    token = str(value or "").strip().casefold()
    if not token:
        return None
    if "orca" in token:
        return "orca"
    if "lammps" in token:
        return "lammps"
    if "cp2k" in token:
        return "cp2k"
    raise MethodsValidationError(f"unsupported engine_name {value!r}; refusing cross-engine methods fallback")


def _declared_engine_name(request: FinalProjectReportRequest,
                          sources: Sequence[Mapping[str, Any]]) -> str | None:
    plan = request.calculation_plan
    method = plan.get("method") if isinstance(plan.get("method"), Mapping) else {}
    execution = plan.get("execution") if isinstance(plan.get("execution"), Mapping) else {}
    metadata = plan.get("metadata") if isinstance(plan.get("metadata"), Mapping) else {}
    explicit_values = [
        plan.get("engine_name"),
        method.get("engine_name"),
        execution.get("engine_name"),
        metadata.get("engine_name"),
        *(source.get("engine_name") for source in sources),
    ]
    for value in explicit_values:
        if value not in (None, ""):
            return _canonical_methods_engine(value)

    # Legacy plans may identify their engine via software/program/backend.
    candidates: list[Any] = []
    for source in sources:
        candidates.extend(source.get(key) for key in ("engine", "software", "software_name", "program"))
    candidates.extend((execution.get("backend"), plan.get("software"), plan.get("software_name")))
    for value in candidates:
        token = str(value or "").strip().casefold()
        if "orca" in token:
            return "orca"
        if "lammps" in token:
            return "lammps"
        if "cp2k" in token:
            return "cp2k"
    return None



def _build_methods_manuscript_bundle(
    request: FinalProjectReportRequest, known_ids: set[str], *, audience: str = "manuscript",
) -> tuple[dict[str, Any], list[str]]:
    """Build a per-engine methods bundle without crossing strict engine contracts."""
    sources = _sources(request, known_ids)
    merged: dict[str, Any] = {}
    # Prefer parameters observed in trusted execution results over plan defaults.
    for source in reversed(sources):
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
    if isinstance(explicit_spec, Mapping) and explicit_spec.get("engine_name") not in (None, ""):
        # The explicit methods spec is the highest-priority engine declaration.
        engine_name = _canonical_methods_engine(explicit_spec.get("engine_name"))
    else:
        engine_name = _declared_engine_name(request, (merged, *(sources or ())))
    if isinstance(explicit_spec, ComputationalMethodsSpec) and engine_name in {"orca", "lammps"}:
        raise MethodsValidationError(
            "a CP2K ComputationalMethodsSpec cannot be reused for ORCA/LAMMPS; supply an engine-specific mapping"
        )

    if engine_name in {"orca", "lammps"}:
        if isinstance(explicit_spec, Mapping):
            specification = dict(explicit_spec)
        else:
            specification = dict(merged)
            if isinstance(method, Mapping):
                specification = {**dict(method), **specification}
        specification["engine_name"] = engine_name
        bundle = render_academic_methods_bundle(
            specification, audience=audience, include_references=True,
        )
        return bundle, []

    # CP2K and legacy plans continue through the original strict schema. A
    # missing/unknown engine is never silently interpreted as ORCA or LAMMPS.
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
        bundle = render_academic_methods_bundle(
            specification, audience=audience, include_references=True,
        )
    except MethodsValidationError:
        raise
    return bundle, []


def _build_methods_manuscript(
    request: FinalProjectReportRequest, known_ids: set[str],
) -> tuple[str, list[str]]:
    bundle, missing = _build_methods_manuscript_bundle(request, known_ids, audience="manuscript")
    return str(bundle["markdown"]), missing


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
        digest = hashlib.sha256()
        with resolved.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != expected:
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
    audit_path: Path | None = None,
) -> list[dict[str, Any]]:
    items = _visualization_figure_items(report_result)
    if not strict_visual_qa:
        return []
    requests = report_result.visualization_bundle.get("requests") or ()
    requested_count = len(requests) if isinstance(requests, (list, tuple)) else 0
    failures: list[str] = []
    audit: list[dict[str, Any]] = []
    if requested_count and not items:
        failures.append(
            f"{requested_count} publication visualization(s) were requested but zero figure Artifacts were registered"
        )
        audit.append({
            "artifact_id": None,
            "passed": False,
            "collision_count": None,
            "clipping_count": None,
            "dpi": None,
            "issues": ["requested visualizations produced zero publication figure Artifacts"],
        })
        if audit_path is not None:
            audit_path.write_text(
                json.dumps({
                    "schema_version": "visual_qa_audit.v1.0.0",
                    "passed": False,
                    "requested_visualization_count": requested_count,
                    "figure_artifact_count": 0,
                    "figures": audit,
                    "failures": failures,
                }, ensure_ascii=False, sort_keys=True, indent=2) + chr(10),
                encoding="utf-8",
            )
        raise DualAudienceDeliveryError(
            "publication figures blocked by strict Visual QA Gate: " + " | ".join(failures)
        )
    if not items:
        return []

    supplied = _qa_report_mapping(visual_qa_reports)
    bundle_reports = _qa_report_mapping(report_result.visualization_bundle.get("visual_qa_reports"))
    supplied = {**bundle_reports, **supplied}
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
            audit.append({"artifact_id": artifact_id, "passed": False, "issues": [str(exc)]})
            continue
        if not isinstance(qa, Mapping):
            message = "missing visual_qa_report.v1.0.0"
            failures.append(f"{artifact_id}: {message}")
            audit.append({"artifact_id": artifact_id, "passed": False, "issues": [message]})
            continue
        summary = qa.get("summary") if isinstance(qa.get("summary"), Mapping) else {}
        thresholds = qa.get("thresholds") if isinstance(qa.get("thresholds"), Mapping) else {}
        issues: list[str] = []
        schema = qa.get("schema")
        schema_version = qa.get("schema_version")
        schema_valid = (
            schema == "visual_qa_report.v1.0.0" and schema_version == "1.0.0"
        ) or (
            schema in (None, "visual_qa_report.v1.0.0")
            and schema_version == "visual_qa_report.v1.0.0"
        )
        if not schema_valid:
            issues.append("schema must be visual_qa_report.v1.0.0 with version 1.0.0")
        if qa.get("passed") is not True:
            issues.append("passed must be true")
        collision_count = qa.get("collision_count", summary.get("collision_count"))
        clipping_count = qa.get("clipping_count", summary.get("clipping_count"))
        for field_name, value in (("collision_count", collision_count), ("clipping_count", clipping_count)):
            if type(value) is not int or value != 0:
                issues.append(f"{field_name} must equal 0 (received {value!r})")
        dpi = qa.get("dpi", thresholds.get("minimum_dpi"))
        if isinstance(dpi, bool) or not isinstance(dpi, (int, float)) or not math.isfinite(float(dpi)) or float(dpi) < 300:
            issues.append(f"minimum_dpi must be >= 300 (received {dpi!r})")
        checks = qa.get("checks") or ()
        failed_checks = [
            str(check.get("id") or "unnamed") for check in checks
            if isinstance(check, Mapping) and str(check.get("status") or "").upper() == "FAIL"
        ] if isinstance(checks, (list, tuple)) else []
        if failed_checks:
            issues.append("failed checks: " + ", ".join(failed_checks))
        collisions = qa.get("collisions") or qa.get("collision_items") or summary.get("collision_items") or ()
        clipping = qa.get("clipping_items") or qa.get("clippings") or summary.get("clipping_items") or ()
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
            "schema": schema or "visual_qa_report.v1.0.0",
            "schema_version": schema_version,
            "passed": qa.get("passed"),
            "status": qa.get("status"),
            "collision_count": collision_count,
            "clipping_count": clipping_count,
            "dpi": dpi,
            "report": dict(qa),
            "issues": issues,
        })
    audit_payload = {
        "schema_version": "visual_qa_audit.v1.0.0",
        "passed": not failures,
        "requested_visualization_count": requested_count,
        "figure_artifact_count": len(items),
        "figures": audit,
        "failures": failures,
    }
    if audit_path is not None:
        audit_path.write_text(
            json.dumps(audit_payload, ensure_ascii=False, sort_keys=True, indent=2) + chr(10),
            encoding="utf-8",
        )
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
    records = _visualization_records(result)
    figure_numbers: dict[tuple[int, str], int] = {}
    for item in candidates:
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
        visual_record = _record_for_figure(item, records)
        group_key = (id(visual_record), Path(original_name).stem.casefold())
        if group_key not in figure_numbers:
            figure_numbers[group_key] = len(figure_numbers) + 1
        figure_number = figure_numbers[group_key]
        original_stem = Path(original_name).stem
        safe_stem = _safe_stem(_academic_label(original_stem) or "publication_figure", "publication_figure")
        filename = f"fig{figure_number}_{safe_stem}{suffix}"
        shutil.copyfile(source, owner_figures / filename)
        shutil.copyfile(source, journal_figures / filename)
        inventory.append({
            "figure_number": figure_number,
            "artifact_id": artifact_id,
            "file_name": filename,
            "format_id": format_id,
            "role": item.get("role") or record.get("role") or "figure",
            "sha256": item.get("sha256") or record.get("sha256"),
            "parent_artifact_ids": list(item.get("parent_artifact_ids") or record.get("parent_artifact_ids") or ()),
            "original_stem": original_stem,
            "verified_readback": item.get("verified_readback") is True,
            "visual_qa_report": dict(item["visual_qa_report"]) if isinstance(item.get("visual_qa_report"), Mapping) else None,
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


def _build_si_tables(
    path: Path,
    request: FinalProjectReportRequest,
    known_ids: set[str],
    *,
    api: Any,
    project_root: Path,
) -> None:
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

    s5 = workbook.create_sheet("Table S5 Key_Bond_Lengths")
    s5.append([
        "Academic Label", "Atom Index (1-based)", "Element", "Coordination Number (CN)",
        "Total Bond Count", "Bonded Atom Indices", "Key_Bond_Lengths (Å)",
        "Experimental Reference (Å)",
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
            _format_descriptor_values(
                _first_value(sources, ("mayer_bond_orders", "fuzzy_bond_orders", "bond_orders", "mayer_orders")),
                max_items=12, note_overflow=True,
            ),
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

        frame = _task_coordinate_frame(task, api=api, project_root=project_root, known_ids=known_ids)
        if frame is not None:
            parsed_xyz = _parse_xyz_text(frame[0])
            if parsed_xyz is not None:
                from ase.data import atomic_numbers, covalent_radii

                symbols, positions = parsed_xyz
                neighbours: dict[int, list[tuple[int, float]]] = {index: [] for index in range(len(symbols))}
                bond_pairs: list[tuple[int, int, float]] = []
                for left in range(len(symbols)):
                    for right in range(left + 1, len(symbols)):
                        left_radius = float(covalent_radii[atomic_numbers[symbols[left]]])
                        right_radius = float(covalent_radii[atomic_numbers[symbols[right]]])
                        if left_radius <= 0 or right_radius <= 0:
                            continue
                        distance = math.sqrt(sum(
                            (positions[left][axis] - positions[right][axis]) ** 2 for axis in range(3)
                        ))
                        if 0.0 < distance <= 1.2 * (left_radius + right_radius):
                            bond_pairs.append((left, right, distance))
                            neighbours[left].append((right, distance))
                            neighbours[right].append((left, distance))
                experimental = _first_value(sources, (
                    "experimental_bond_lengths", "experimental_bond_lengths_angstrom",
                    "experimental_reference_bond_lengths",
                ))
                experimental = experimental if isinstance(experimental, Mapping) else {}
                key_atom_indices = _key_atom_indices(sources, symbols)
                for atom_index in key_atom_indices:
                    symbol = symbols[atom_index]
                    bonded = neighbours[atom_index]
                    pair_descriptions = [
                        f"{atom_index + 1}-{other + 1}: {distance:.3f}"
                        for other, distance in bonded
                    ]
                    experimental_values = []
                    for other, _distance in bonded:
                        pair_keys = (
                            f"{min(atom_index, other) + 1}-{max(atom_index, other) + 1}",
                            f"{symbols[atom_index]}{atom_index + 1}-{symbols[other]}{other + 1}",
                            f"{symbols[other]}{other + 1}-{symbols[atom_index]}{atom_index + 1}",
                        )
                        reference = next((experimental[key] for key in pair_keys if key in experimental), None)
                        if reference is not None:
                            experimental_values.append(f"{atom_index + 1}-{other + 1}: {_academic_value(reference)}")
                    s5.append([
                        label or system, atom_index + 1, symbol, len(bonded), len(bond_pairs),
                        ", ".join(str(other + 1) for other, _distance in bonded) or None,
                        "; ".join(pair_descriptions) or None,
                        "; ".join(experimental_values) or None,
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
    for row in s5.iter_rows(min_row=2, min_col=4, max_col=5):
        for cell in row:
            cell.number_format = "0"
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
    seen_structure_fingerprints: set[str] = set()
    for task in request.subtasks:
        if not _trusted_task(task, known_ids):
            continue
        frame = _task_coordinate_frame(task, api=api, project_root=project_root, known_ids=known_ids)
        if frame is None:
            warnings.append("A task did not provide a verified converged Cartesian coordinate frame.")
            continue
        parsed_frame = _parse_xyz_text(frame[0])
        if parsed_frame is None:
            raise DualAudienceDeliveryError("verified coordinate frame could not be parsed for deduplication")
        symbols_for_key, coordinates_for_key = parsed_frame
        comment_for_key = frame[0].splitlines()[1]
        label_for_key = re.search(r"\bLabel=(.*?) Formula=", comment_for_key)
        energy_for_key = re.search(r"\bEnergy_Ha=(-?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)", comment_for_key)
        fingerprint_payload = {
            "label": _normalise_key(label_for_key.group(1) if label_for_key else frame[1]),
            "symbols": symbols_for_key,
            "coordinates": [[round(value, 8) for value in xyz] for xyz in coordinates_for_key],
            "energy_ha": round(float(energy_for_key.group(1)), 8) if energy_for_key else None,
        }
        fingerprint = hashlib.sha256(
            json.dumps(fingerprint_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if fingerprint in seen_structure_fingerprints:
            continue
        seen_structure_fingerprints.add(fingerprint)
        frame_number = len(frames) + 1
        frame_text = frame[0]
        lines = frame_text.splitlines()
        atom_count = int(lines[0])
        comment = lines[1]
        label_match = re.search(r"\bLabel=(.*?) Formula=", comment)
        formula_match = re.search(r"\bFormula=([^ ]+)", comment)
        charge_match = re.search(r"\bCharge=(-?\d+)", comment)
        multiplicity_match = re.search(r"\bMultiplicity=(\d+)", comment)
        energy_match = re.search(r"\bEnergy_Ha=(-?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)", comment)
        if not all((label_match, formula_match, charge_match, multiplicity_match, energy_match)):
            raise DualAudienceDeliveryError("coordinate frame is missing required academic index metadata")
        label = label_match.group(1).strip()
        safe_label = _safe_stem(label, "converged_state")
        filename = f"{frame_number:02d}_{safe_label}.xyz"
        if structures_dir is not None:
            (structures_dir / filename).write_text(frame_text, encoding="utf-8", newline="\n")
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
    path.write_text("".join(frames), encoding="utf-8", newline="\n")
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



_TABLE_LABELS = {
    "S1": "Table S1 Reaction Energetics",
    "S2": "Table S2 Converged States",
    "S3": "Table S3 Electronic Descriptors",
    "S4": "Table S4 Vibrational Thermochemistry",
    "S5": "Table S5 Key_Bond_Lengths",
}


def _normalise_academic_typography(value: Any) -> str:
    rendered = str(value or "")
    rendered = rendered.replace("->", "→").replace("⇒", "→")
    rendered = re.sub(r"\bDDG\b", "ΔΔG", rendered, flags=re.IGNORECASE)
    rendered = re.sub(r"\bDelta\s*Delta\s*G\b", "ΔΔG", rendered, flags=re.IGNORECASE)
    rendered = re.sub(r"\bDelta\s*G\b", "ΔG", rendered, flags=re.IGNORECASE)
    rendered = re.sub(r"\bDelta\s*rho\s*\(z\)", "Δρ(z)", rendered, flags=re.IGNORECASE)
    rendered = re.sub(r"\bepsilon\s*_?\s*d\b", "ε_d", rendered, flags=re.IGNORECASE)
    rendered = re.sub(r"\bAngstroms?\b", "Å", rendered, flags=re.IGNORECASE)
    return rendered


def _validate_academic_typography(value: str, *, label: str) -> None:
    if "->" in value or re.search(r"\bDDG\b", value, flags=re.IGNORECASE):
        raise DualAudienceDeliveryError(
            f"{label} contains unnormalised ASCII scientific notation (-> or DDG)"
        )


def _mapping_value(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _visualization_records(result: FinalProjectReportResult) -> list[Mapping[str, Any]]:
    records = result.visualization_bundle.get("requests") or ()
    return [item for item in records if isinstance(item, Mapping)] if isinstance(records, (list, tuple)) else []


def _record_for_figure(
    figure: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any]:
    artifact_id = str(figure.get("artifact_id") or "")
    matches = []
    for record in records:
        artifacts = record.get("artifacts") or ()
        if any(
            isinstance(item, Mapping) and str(item.get("artifact_id") or "") == artifact_id
            for item in artifacts
        ):
            matches.append(record)
    if len(matches) != 1:
        raise DualAudienceDeliveryError(
            f"publication figure {figure.get('file_name')!r} does not have one unambiguous visualization record"
        )
    return matches[0]


def _parameters_for_visual_record(
    record: Mapping[str, Any],
    request: FinalProjectReportRequest,
    figure: Mapping[str, Any],
) -> dict[str, Any]:
    parameters = dict(record.get("parameters") or {}) if isinstance(record.get("parameters"), Mapping) else {}
    operation_id = str(record.get("operation_id") or "")
    version = str(record.get("operation_version") or "")
    parents = set(str(item) for item in (figure.get("parent_artifact_ids") or ()))
    candidates = []
    for request_item in request.requested_visualizations:
        if str(_mapping_value(request_item, "operation_id", "")) != operation_id:
            continue
        if version and str(_mapping_value(request_item, "operation_version", "")) != version:
            continue
        inputs = set(str(item) for item in (_mapping_value(request_item, "input_artifact_ids", ()) or ()))
        candidates.append((len(inputs.intersection(parents)), request_item))
    if candidates:
        candidates.sort(key=lambda item: item[0], reverse=True)
        selected = candidates[0][1]
        supplied = _mapping_value(selected, "parameters", {})
        if isinstance(supplied, Mapping):
            for key, value in supplied.items():
                parameters.setdefault(str(key), value)
    return parameters


def _normalise_table_refs(value: Any) -> list[str]:
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple, set)):
        values = list(value)
    else:
        return []
    result: list[str] = []
    for item in values:
        rendered = str(item).strip()
        match = re.search(r"(?i)\bS\s*([1-5])\b", rendered)
        if not match:
            match = re.search(r"(?i)\bTable\s+([1-5])\b", rendered)
        if not match:
            raise DualAudienceDeliveryError(f"unsupported SI table reference {rendered!r}")
        code = f"S{match.group(1)}"
        if code not in result:
            result.append(code)
    return result


def _figure_family(operation_id: str, parameters: Mapping[str, Any], figure: Mapping[str, Any]) -> str:
    supplied = str(
        parameters.get("figure_family")
        or parameters.get("descriptor_family")
        or parameters.get("plot_type")
        or ""
    ).casefold()
    tokens = " ".join((
        operation_id,
        supplied,
        str(parameters.get("plot_group") or ""),
        str(figure.get("original_stem") or ""),
        str(parameters.get("figure_caption") or parameters.get("caption") or ""),
    )).casefold()
    if any(token in tokens for token in ("reaction", "pathway", "energetic", "barrier", "selectivity", "free_energy")):
        return "reaction"
    if any(token in tokens for token in ("fukui", "mayer", "fuzzy", "bond_order", "bonding", "local_reactivity")):
        return "reactivity"
    if any(token in tokens for token in ("cdd", "charge_density", "density_difference", "charge-redistribution")):
        return "cdd"
    if any(token in tokens for token in ("pdos", "ldos", "d_band", "density_of_states", "electronic")):
        return "electronic"
    if any(token in tokens for token in ("vibrat", "frequency", "thermochem", "hessian")):
        return "vibrational"
    if any(token in tokens for token in ("structure", "geometry", "coordinate", "xyz")):
        return "structure"
    return "general"


def _task_has(task: Mapping[str, Any], names: Sequence[str]) -> bool:
    return _first_value((task, _parsed(task)), names) not in (None, "", [], {})


def _tables_for_figure(
    operation_id: str,
    parameters: Mapping[str, Any],
    figure: Mapping[str, Any],
    tasks: Sequence[Mapping[str, Any]],
) -> list[str]:
    explicit = _normalise_table_refs(
        parameters.get("table_ids")
        or parameters.get("si_tables")
        or parameters.get("table_references")
    )
    if explicit:
        return explicit
    family = _figure_family(operation_id, parameters, figure)
    if family == "reaction":
        return ["S1"]
    if family in {"electronic", "cdd"}:
        refs = ["S3"]
        if any(_task_has(task, ("key_bond_lengths", "bond_lengths", "selected_bond_lengths")) for task in tasks):
            refs.append("S5")
        return refs
    if family == "vibrational":
        return ["S4"]
    if family == "reactivity":
        refs = ["S3"]
        if any(_task_has(task, _VIBRATION_ALIASES) for task in tasks):
            refs.append("S4")
        return refs
    if family == "structure":
        return ["S2", "S5"]
    inferred: list[str] = []
    if any(_task_has(task, (
        "reaction_energy_ev", "delta_e_ev", "delta_g_ev",
        "selectivity_delta_delta_g_ev", "desorption_delta_g_ev",
    )) for task in tasks):
        inferred.append("S1")
    if any(_task_has(task, (
        "d_band_center_ev", "charge_transfer", "charge_density_difference",
        "fukui_plus", "fukui_minus", "mayer_bond_orders", "fuzzy_bond_orders",
    )) for task in tasks):
        inferred.append("S3")
    if any(_task_has(task, _VIBRATION_ALIASES) for task in tasks):
        inferred.append("S4")
    if inferred:
        return list(dict.fromkeys(inferred))
    if tasks:
        return ["S2"]
    return []


def _visual_source_data_entries(record: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    items = record.get("source_data_artifacts") or ()
    if isinstance(items, (list, tuple)):
        rows = [item for item in items if isinstance(item, Mapping)]
    else:
        rows = []
    if not rows and record.get("source_data_artifact_id"):
        rows = [{
            "source_data_artifact_id": record.get("source_data_artifact_id"),
            "source_data_sha256": record.get("source_data_sha256"),
            "source_data_format": record.get("source_data_format"),
            "verified_readback": True,
        }]
    return rows


def _copy_source_data(
    inventory: list[dict[str, Any]],
    result: FinalProjectReportResult,
    *,
    api: Any,
    project_root: Path,
    journal_dir: Path,
) -> None:
    destination = journal_dir / "source_data"
    destination.mkdir()
    records = _visualization_records(result)
    figures_by_record: dict[int, list[dict[str, Any]]] = {}
    for figure in inventory:
        record = _record_for_figure(figure, records)
        figures_by_record.setdefault(id(record), []).append(figure)
    for record in records:
        figures = figures_by_record.get(id(record), [])
        if not figures:
            continue
        sources = _visual_source_data_entries(record)
        if not sources:
            raise DualAudienceDeliveryError(
                "publication figure(s) "
                + ", ".join(str(item["file_name"]) for item in figures)
                + " have no independently verified Source Data CSV"
            )
        resolved_sources: list[tuple[Mapping[str, Any], Path, Mapping[str, Any], str]] = []
        for source_item in sources:
            source_id = str(source_item.get("source_data_artifact_id") or source_item.get("artifact_id") or "")
            if not source_id or source_item.get("verified_readback") is not True:
                raise DualAudienceDeliveryError("a publication Source Data Artifact is missing verified read-back evidence")
            source_path, source_record = _resolve_artifact(api, project_root, source_id)
            source_format = str(source_item.get("source_data_format") or source_item.get("format_id") or source_record.get("format_id") or "").casefold()
            if source_path.suffix.casefold() != ".csv" and "csv" not in source_format:
                raise DualAudienceDeliveryError(
                    f"Source Data Artifact for figure is not CSV: {source_record.get('original_name') or source_format!r}"
                )
            payload = source_path.read_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            expected = str(source_item.get("source_data_sha256") or source_item.get("sha256") or source_record.get("sha256") or "")
            if expected and digest.casefold() != expected.casefold():
                raise DualAudienceDeliveryError("Source Data CSV bytes do not match the verified SHA-256 descriptor")
            try:
                decoded = payload.decode("utf-8-sig")
                parsed_rows = list(csv.reader(io.StringIO(decoded)))
            except (UnicodeDecodeError, csv.Error) as exc:
                raise DualAudienceDeliveryError("Source Data Artifact is not a readable UTF-8 CSV") from exc
            if not parsed_rows or not parsed_rows[0]:
                raise DualAudienceDeliveryError("Source Data CSV is empty or has no header row")
            resolved_sources.append((source_item, source_path, source_record, Path(str(source_record.get("original_name") or source_path.name)).stem))
        assignments: dict[str, tuple[Mapping[str, Any], Path, Mapping[str, Any], str]] = {}
        unassigned_figures = list(figures)
        unused_sources = list(resolved_sources)
        for source in list(unused_sources):
            descriptor = source[0]
            explicit_figure = str(
                descriptor.get("figure_artifact_id")
                or descriptor.get("figure_id")
                or ""
            )
            explicit_name = str(descriptor.get("figure_file_name") or "")
            matches = [
                figure for figure in unassigned_figures
                if (
                    explicit_figure and str(figure["artifact_id"]) == explicit_figure
                ) or (
                    explicit_name and Path(str(figure["file_name"])).name.casefold() == Path(explicit_name).name.casefold()
                ) or (
                    not explicit_figure and not explicit_name
                    and source[3].casefold() == Path(str(figure.get("original_stem") or "")).stem.casefold()
                )
            ]
            if len(matches) == 1:
                target = matches[0]
                assignments[str(target["artifact_id"])] = source
                unassigned_figures.remove(target)
                unused_sources.remove(source)
        if not assignments and len(resolved_sources) == 1 and figures:
            # Multiple exports from one visualization operation may share the
            # same independently verified input dataset; copy identical bytes
            # beside each figure so every figure retains an explicit CSV link.
            shared_source = resolved_sources[0]
            for figure in unassigned_figures:
                assignments[str(figure["artifact_id"])] = shared_source
            unassigned_figures.clear()
            unused_sources.clear()
        if unassigned_figures or unused_sources:
            raise DualAudienceDeliveryError(
                "Source Data to figure mapping is ambiguous or incomplete; "
                "each publication figure requires exactly one uniquely corresponding CSV"
            )
        for figure in figures:
            assigned = assignments.get(str(figure["artifact_id"]))
            if assigned is None:
                raise DualAudienceDeliveryError(f"publication figure {figure['file_name']!r} has no unique Source Data CSV")
            _source_item, source_path, _source_record, _source_stem = assigned
            filename = Path(str(figure["file_name"])).stem + ".csv"
            shutil.copyfile(source_path, destination / filename)
            figure["source_data_file"] = f"source_data/{filename}"


def _structure_rows_by_artifact(
    request: FinalProjectReportRequest,
    *,
    api: Any,
    project_root: Path,
    known_ids: set[str],
    structures_dir: Path,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    index_path = structures_dir / "INDEX.csv"
    with index_path.open("r", encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        row["Frame"] = int(row["Frame"])
        row["Atom_Count"] = int(row["Atom_Count"])
    by_artifact: dict[str, dict[str, Any]] = {}
    cursor = 0
    for task in request.subtasks:
        if not _trusted_task(task, known_ids):
            continue
        frame = _task_coordinate_frame(task, api=api, project_root=project_root, known_ids=known_ids)
        if frame is None:
            continue
        if cursor >= len(rows):
            raise DualAudienceDeliveryError("structure INDEX.csv does not cover every exported coordinate frame")
        row = rows[cursor]
        cursor += 1
        for artifact_id in _task_artifact_ids(task):
            by_artifact[str(artifact_id)] = row
    if cursor != len(rows):
        raise DualAudienceDeliveryError("structure INDEX.csv contains frames without an identifiable source state")
    return rows, by_artifact


def _build_figure_contexts(
    inventory: list[dict[str, Any]],
    result: FinalProjectReportResult,
    request: FinalProjectReportRequest,
    *,
    structure_by_artifact: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    records = _visualization_records(result)
    contexts: list[dict[str, Any]] = []
    for figure in inventory:
        record = _record_for_figure(figure, records)
        parameters = _parameters_for_visual_record(record, request, figure)
        parent_ids = set(str(item) for item in (figure.get("parent_artifact_ids") or ()))
        input_ids = set(str(item) for item in (_mapping_value(
            next((item for item in request.requested_visualizations
                  if str(_mapping_value(item, "operation_id", "")) == str(record.get("operation_id") or "")), {}),
            "input_artifact_ids", (),
        ) or ()))
        relevant_ids = parent_ids | input_ids
        structure_map: dict[tuple[int, str], dict[str, Any]] = {}
        for artifact_id in relevant_ids:
            row = structure_by_artifact.get(artifact_id)
            if row is not None:
                structure_map[(int(row["Frame"]), str(row["Filename"]))] = dict(row)
        explicit_labels = parameters.get("structure_labels") or parameters.get("academic_labels")
        if not structure_map and explicit_labels:
            labels = {str(value).casefold() for value in (explicit_labels if isinstance(explicit_labels, (list, tuple)) else [explicit_labels])}
            for row in structure_by_artifact.values():
                if str(row.get("Academic_Label", "")).casefold() in labels:
                    structure_map[(int(row["Frame"]), str(row["Filename"]))] = dict(row)
        related_structures = parameters.get("related_structures")
        if related_structures is not None:
            related_items = (
                list(related_structures)
                if isinstance(related_structures, (list, tuple, set))
                else [related_structures]
            )
            for related in related_items:
                locator = (
                    related.get("artifact_id") or related.get("structure_artifact_id")
                    or related.get("label") or related.get("academic_label")
                    or related.get("filename") or related.get("name")
                ) if isinstance(related, Mapping) else related
                if not isinstance(locator, str) or not locator.strip() or _contains_internal_or_path(str(locator)):
                    raise DualAudienceDeliveryError(
                        f"publication figure {figure['file_name']!r} has an invalid related-structure reference"
                    )
                locator = locator.strip()
                direct = structure_by_artifact.get(locator)
                if direct is not None:
                    structure_map[(int(direct["Frame"]), str(direct["Filename"]))] = dict(direct)
                    continue
                for row in structure_by_artifact.values():
                    candidates = {
                        str(row.get("Academic_Label", "")).casefold(),
                        str(row.get("Filename", "")).casefold(),
                        Path(str(row.get("Filename", ""))).stem.casefold(),
                    }
                    if locator.casefold() in candidates:
                        structure_map[(int(row["Frame"]), str(row["Filename"]))] = dict(row)
        structures = sorted(structure_map.values(), key=lambda row: int(row["Frame"]))
        if not structures:
            raise DualAudienceDeliveryError(
                f"publication figure {figure['file_name']!r} has no exact mapping to an exported optimized structure"
            )
        matched_tasks = [
            task for task in request.subtasks
            if relevant_ids.intersection(str(value) for value in _task_artifact_ids(task))
        ]
        operation_id = str(record.get("operation_id") or "")
        table_ids = _tables_for_figure(operation_id, parameters, figure, matched_tasks)
        if not table_ids:
            raise DualAudienceDeliveryError(
                f"publication figure {figure['file_name']!r} has no declared or inferable SI Table S1–S4 mapping"
            )
        family = _figure_family(operation_id, parameters, figure)
        caption = (
            parameters.get("figure_caption")
            or parameters.get("caption")
            or figure.get("caption")
        )
        if not caption:
            caption_templates = {
                "reaction": "Reaction energetics and pathway selectivity derived from the reported reaction-energy data.",
                "electronic": "Projected electronic density-of-states descriptors for the corresponding converged structure.",
                "cdd": "Interfacial charge redistribution for the corresponding frozen-geometry analysis.",
                "reactivity": "Local reactivity and chemical-bonding descriptors for the corresponding converged state.",
                "vibrational": "Vibrational frequencies and thermochemical descriptors for the corresponding converged state.",
                "structure": "Optimized Cartesian structure for the corresponding converged state.",
            }
            caption = caption_templates.get(
                family,
                "Publication figure generated from verified computational results.",
            )
        caption = _normalise_academic_typography(caption).strip()
        _validate_academic_typography(caption, label=f"caption for {figure['file_name']}")
        if _contains_internal_or_path(caption):
            raise DualAudienceDeliveryError(f"caption for {figure['file_name']!r} contains internal identifiers or paths")
        contexts.append({
            **figure,
            "operation_id": operation_id,
            "family": family,
            "caption": caption,
            "table_ids": table_ids,
            "structures": structures,
            "tasks": matched_tasks,
            "visual_record": record,
            "parameters": parameters,
        })
    return contexts




def _numeric_task_value(task: Mapping[str, Any], aliases: Sequence[str]) -> float | None:
    return _first_numeric((task, _parsed(task)), aliases)


def _academic_task_label(task: Mapping[str, Any]) -> str:
    label = _academic_label(_value_from_task(task, ("academic_label", "label", "display_name")))
    if label:
        return label
    system = _academic_label(_system_name(task))
    return system or "Converged state"


def _format_descriptor_values(
    value: Any, *, max_items: int | None = None, note_overflow: bool = False,
) -> str | None:
    """Render descriptor values, optionally keeping only the strongest numeric entries."""
    entries: list[tuple[str, float]] = []
    if isinstance(value, Mapping):
        source = value.items()
    elif isinstance(value, (list, tuple)):
        source = []
        for index, item in enumerate(value, start=1):
            if isinstance(item, Mapping):
                label = item.get("label") or item.get("bond") or item.get("atom_pair") or index
                number = _number(item.get("bond_order", item.get("value", item.get("order"))))
                source.append((str(label), number))
            else:
                source.append((str(index), _number(item)))
    else:
        number = _number(value)
        return f"{number:.4f}" if number is not None else None
    for key, item in source:
        number = _number(item)
        label = _academic_label(str(key))
        if number is not None and label:
            entries.append((label, number))
    if not entries:
        return None
    total = len(entries)
    if max_items is not None:
        if max_items < 1:
            raise ValueError("max_items must be positive")
        entries = sorted(entries, key=lambda item: item[1], reverse=True)[:max_items]
    rendered = ", ".join(f"{label}: {number:.4f}" for label, number in entries)
    if note_overflow and total > len(entries):
        rendered += (
            f"; top {len(entries)} of {total} pairs shown "
            "(complete data retained in the source results table)"
        )
    return rendered


def _figures_for_table(contexts: Sequence[Mapping[str, Any]], table_id: str) -> list[str]:
    return list(dict.fromkeys(
        f"Figure {item['figure_number']}"
        for item in contexts
        if table_id in item.get("table_ids", ())
    ))

def _citation_suffix(contexts: Sequence[Mapping[str, Any]], table_id: str) -> str:
    figures = _figures_for_table(contexts, table_id)
    parts = []
    if figures:
        parts.append(", ".join(figures))
    parts.append(f"Table {table_id}")
    return f" ({'; '.join(parts)})."


def _build_figure_captions(contexts: Sequence[Mapping[str, Any]]) -> str:
    lines = ["# Figure captions", ""]
    for item in _logical_figure_contexts(contexts):
        figure = f"Figure {item['figure_number']}"
        caption = _normalise_academic_typography(item["caption"]).strip()
        _validate_academic_typography(caption, label=f"caption for {figure}")
        file_names = item.get("file_names") or [item["file_name"]]
        lines.extend([
            f"## {figure}",
            "",
            caption,
            "",
            "Figure files: " + "; ".join(f"figures/{name}" for name in file_names) + ".",
            f"Source data: {item['source_data_file']}.",
            "Visual QA: " + (
                "PASS (visual_qa_report.v1.0.0)"
                if isinstance(item.get("visual_qa_report"), Mapping)
                and item["visual_qa_report"].get("passed") is True
                else "Not recorded"
            ) + ".",
            "Related Supporting Information: " + ", ".join(f"Table {code}" for code in item["table_ids"]) + ".",
            "Associated optimized structures: " + ", ".join(
                f"structures/{row['Filename']} (frame {row['Frame']})"
                for row in item["structures"]
            ) + ".",
            "",
        ])
    rendered = _normalise_academic_typography("\n".join(lines))
    _validate_academic_typography(rendered, label="figure_captions.md")
    return rendered

def _build_results_and_discussion(
    request: FinalProjectReportRequest,
    contexts: Sequence[Mapping[str, Any]],
) -> str:
    sections: list[str] = ["# Results and Discussion", ""]
    tasks = [task for task in request.subtasks if isinstance(task, Mapping)]
    reaction_rows = []
    for task in tasks:
        energy = _numeric_task_value(task, ("delta_e_ev", "reaction_energy_ev", "reaction_energy", "delta_energy_ev"))
        gibbs = _numeric_task_value(task, ("delta_g_ev", "reaction_free_energy_ev", "delta_gibbs_ev"))
        selectivity = _numeric_task_value(task, (
            "selectivity_delta_delta_g_ev", "selectivity_ddg_ev", "delta_delta_g_ev",
        ))
        desorption = _numeric_task_value(task, ("desorption_delta_g_ev", "delta_g_des_ev"))
        if any(value is not None for value in (energy, gibbs, selectivity, desorption)):
            pieces = [f"**{_academic_task_label(task)}**"]
            if energy is not None:
                pieces.append(f"the reported reaction energy was ΔE = {energy:.3f} eV")
            if gibbs is not None:
                pieces.append(f"the reported Gibbs free-energy change was ΔG = {gibbs:.3f} eV")
            if selectivity is not None:
                pieces.append(f"the reported selectivity difference was ΔΔG = {selectivity:.3f} eV")
            if desorption is not None:
                pieces.append(f"the reported desorption free-energy change was ΔG_des = {desorption:.3f} eV")
            reaction_rows.append("; ".join(pieces) + ".")
    if reaction_rows:
        figure_refs = _figures_for_table(contexts, "S1")
        citation = ", ".join(figure_refs + ["Table S1"])
        sections.extend([
            "## Reaction Energetics & Pathway Selectivity",
            "",
            "The available reaction-energy records are summarised below. Values are reported as supplied by the verified calculation results; no missing corrections or pathway rankings have been inferred.",
            "",
            *[f"- {row}" for row in reaction_rows],
            "",
            f"The corresponding reaction energetics are tabulated and illustrated in {citation}.",
            "",
        ])

    dband_rows = []
    for task in tasks:
        value = _numeric_task_value(task, ("d_band_center_ev", "d_band_centre_ev", "epsilon_d_ev"))
        if value is not None:
            dband_rows.append(f"- **{_academic_task_label(task)}**: ε_d = {value:.3f} eV.")
    if dband_rows:
        figure_refs = _figures_for_table(contexts, "S3")
        citation = ", ".join(figure_refs + ["Table S3"])
        sections.extend([
            "## Electronic Structure & $d$-Band Center",
            "",
            "The reported $d$-band-centre values are listed without extrapolation:",
            "",
            *dband_rows,
            "",
            f"The electronic descriptors are summarised and illustrated in {citation}.",
            "",
        ])

    cdd_rows = []
    cdd_aliases = (
        "charge_density_difference", "cdd", "delta_rho", "delta_rho_grid",
        "planar_averaged_charge_density_difference", "planar_average_delta_rho",
        "charge_redistribution",
    )
    for task in tasks:
        value = _first_value((task, _parsed(task)), cdd_aliases)
        if value not in (None, "", [], {}):
            cdd_rows.append(_academic_task_label(task))
    if cdd_rows:
        cdd_labels = list(dict.fromkeys(cdd_rows))
        figure_refs = _figures_for_table(contexts, "S3")
        citation = ", ".join(figure_refs + ["Table S3"])
        sections.extend([
            "## Interfacial Charge Redistribution (CDD)",
            "",
            "Structured charge-density-difference output is present for "
            + ", ".join(f"**{label}**" for label in cdd_labels)
            + ". The corresponding spatial redistribution and any planar-averaged profile are retained with the associated source data; this draft does not infer a charge-transfer direction or magnitude where no numerical summary was supplied.",
            "",
            f"The electronic descriptors are reported and illustrated in {citation}.",
            "",
        ])

    reactivity_rows = []
    for task in tasks:
        values = []
        plus = _format_descriptor_values(_first_value((task, _parsed(task)), (
            "fukui_plus", "fukui_f_plus", "condensed_fukui_plus", "fk_plus",
        )))
        minus = _format_descriptor_values(_first_value((task, _parsed(task)), (
            "fukui_minus", "fukui_f_minus", "condensed_fukui_minus", "fk_minus",
        )))
        bonds = _format_descriptor_values(
            _first_value((task, _parsed(task)), (
                "mayer_bond_orders", "fuzzy_bond_orders", "bond_orders", "mayer_orders",
            )),
            max_items=12,
            note_overflow=True,
        )
        if plus is not None:
            values.append(f"condensed $f_k^+$: {plus}")
        if minus is not None:
            values.append(f"condensed $f_k^-$: {minus}")
        if bonds is not None:
            values.append(f"reported bond orders: {bonds}")
        if values:
            reactivity_rows.append(f"- **{_academic_task_label(task)}**: " + "; ".join(values) + ".")
    if reactivity_rows:
        vib_present = any(_task_has(task, _VIBRATION_ALIASES) for task in tasks)
        table_refs = ["Table S3"] + (["Table S4"] if vib_present else [])
        figure_refs = list(dict.fromkeys(
            figure
            for code in (["S3", "S4"] if vib_present else ["S3"])
            for figure in _figures_for_table(contexts, code)
        ))
        citation = ", ".join(figure_refs + table_refs)
        sections.extend([
            "## Local Reactivity (Condensed Fukui) & Chemical Bonding (Bond Orders)",
            "",
            "The available local-reactivity and bonding descriptors are reported as supplied:",
            "",
            *reactivity_rows,
            "",
            f"These quantities are collated in {citation}.",
            "",
        ])

    if len(sections) == 2:
        sections.extend([
            "## Data availability",
            "",
            "No structured reaction-energy, electronic-descriptor, charge-density-difference, condensed-Fukui, or bond-order values were supplied for narrative interpretation. The Supporting Information tables and verified figure source files remain the authoritative record of the delivered data.",
            "",
        ])
    rendered = _normalise_academic_typography("\n".join(sections))
    _validate_academic_typography(rendered, label="Results_and_Discussion.md")
    if _contains_internal_or_path(rendered):
        raise DualAudienceDeliveryError("Results_and_Discussion.md contains internal identifiers or local paths")
    return rendered


def _build_delivery_index(contexts: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        "# Delivery index",
        "",
        "| Figure | Figure file(s) | Source Data CSV | Visual QA | Supporting Information tables | Optimized structure file(s) and frame(s) |",
        "|---|---|---|---|---|---|",
    ]
    for item in _logical_figure_contexts(contexts):
        if not item.get("source_data_file") or not item.get("table_ids") or not item.get("structures"):
            raise DualAudienceDeliveryError(
                f"publication figure {item.get('file_name')!r} has an incomplete delivery mapping"
            )
        tables = "; ".join(f"Table {code}" for code in item["table_ids"])
        structures = "; ".join(
            f"structures/{row['Filename']} (frame {row['Frame']} in SI_optimized_coordinates.xyz)"
            for row in item["structures"]
        )
        qa = item.get("visual_qa_report")
        qa_label = (
            "PASS (visual_qa_report.v1.0.0)"
            if isinstance(qa, Mapping) and qa.get("passed") is True
            else "Not recorded"
        )
        file_names = item.get("file_names") or [item["file_name"]]
        figure_files = "; ".join(f"figures/{name}" for name in file_names)
        lines.append(
            f"| Figure {item['figure_number']} | {figure_files} | "
            f"{item['source_data_file']} | {qa_label} | {tables} | {structures} |"
        )
    if not contexts:
        lines.append("| — | No publication figures were generated | — | — | — | — |")
    lines.extend([
        "",
        "## Methods and references",
        "",
        "computational_methods_manuscript.md contains the engine-specific methods narrative and numbered references; references.bib provides the corresponding BibTeX records.",
        "",
    ])
    return "\n".join(lines) + "\n"

def _package_tree(root: Path) -> tuple[str, list[tuple[str, bool]]]:
    entries: list[tuple[str, bool]] = []

    def walk(directory: Path, prefix: str = "") -> list[str]:
        children = sorted(
            (item for item in directory.iterdir() if not item.is_symlink()),
            key=lambda item: (not item.is_dir(), item.name.casefold(), item.name),
        )
        rendered: list[str] = []
        for index, item in enumerate(children):
            last = index == len(children) - 1
            connector = "└── " if last else "├── "
            relative = item.relative_to(root).as_posix()
            entries.append((relative, item.is_dir()))
            suffix = "/" if item.is_dir() else ""
            rendered.append(prefix + connector + item.name + suffix)
            if item.is_dir():
                continuation = "    " if last else "│   "
                rendered.extend(walk(item, prefix + continuation))
        return rendered

    lines = [root.name + "/", *walk(root)]
    return "\n".join(lines), entries


def _package_entry_description(relative: str, is_directory: bool) -> str:
    name = Path(relative).name
    if is_directory:
        return {
            "figures": "Publication-ready figure files.",
            "source_data": "CSV files containing the numerical data behind each publication figure.",
            "structures": "Individual optimized structures and their frame-to-file index.",
            "cubes": "Optional three-dimensional volumetric grid assets with a publication-safe title and INDEX.csv.",
        }.get(name, "Supporting publication materials.")
    if name == "README.md":
        return "Package guide and complete contents tree."
    if name == "DELIVERY_INDEX.md":
        return "Exact cross-reference between figures, source data, SI tables, and structure frames."
    if name == "Results_and_Discussion.md":
        return "Data-grounded academic English Results and Discussion draft."
    if name == "figure_captions.md":
        return "Publication-formatted figure captions and related source/SI references."
    if name == "SI_tables.xlsx":
        return "Five Supporting Information tables covering energetics, states, electronic descriptors, vibrational thermochemistry, and atom-resolved coordination/key bond lengths."
    if name == "SI_optimized_coordinates.xyz":
        return "Multi-frame XYZ archive of the converged optimized structures."
    if name == "computational_methods_manuscript.md":
        return "Academic description of the computational methods used."
    if name == "references.bib":
        return "BibTeX bibliography for the software and explicitly declared computational methods."
    if relative.startswith("cubes/") and name == "INDEX.csv":
        return "File name, academic label, grid format, and exported file size for each volumetric grid."
    if name == "INDEX.csv":
        return "Frame number, academic label, Hill formula, atom count, charge, multiplicity, and baseline energy for each structure."
    if name.endswith((".cube", ".cube.gz")):
        return "Three-dimensional volumetric grid data with sanitized publication comments."
    if name.endswith(".xyz"):
        return "Standalone Cartesian coordinates for one converged optimized structure."
    if name.endswith(".csv"):
        return "Numerical source data corresponding to the publication figure with the same file stem."
    if name.endswith((".png", ".tif", ".tiff", ".svg", ".pdf")):
        return "Publication figure."
    return "Supporting publication material."


def _build_package_readme(journal_dir: Path) -> str:
    tree, entries = _package_tree(journal_dir)
    lines = [
        "# Publication package guide",
        "",
        "This directory contains the manuscript-facing figures, numerical source data, Supporting Information, optimized structures, and optional three-dimensional volumetric grids. File names and cross-references are designed for direct editorial and peer-review use.",
        "",
        "## Complete contents",
        "",
        "~~~text",
        tree,
        "~~~",
        "",
        "| Item | Purpose |",
        "|---|---|",
    ]
    for relative, is_directory in entries:
        display = relative + ("/" if is_directory and not relative.endswith("/") else "")
        lines.append(
            f"| {display} | {_package_entry_description(relative, is_directory)} |"
        )
    lines.extend([
        "",
        "Use DELIVERY_INDEX.md to trace each figure to its CSV source data, Supporting Information tables, and optimized-structure frame. structures/INDEX.csv provides the complete structure-frame inventory.",
    ])
    if (journal_dir / "cubes").is_dir():
        lines.extend([
            "",
            "The optional cubes/ directory contains validated three-dimensional volumetric grids; cubes/INDEX.csv maps each exported file to its academic label.",
        ])
    lines.append("")
    return "\n".join(lines)



_CUBE_COMMENT_LINE_LIMIT = 64 * 1024


def _read_cube_title_comments(path: Path, *, compressed: bool) -> tuple[str, str]:
    """Read only the two comment records at the start of a cube stream."""
    opener = gzip.open if compressed else open
    try:
        with opener(path, "rb") as stream:
            lines = (stream.readline(_CUBE_COMMENT_LINE_LIMIT + 1), stream.readline(_CUBE_COMMENT_LINE_LIMIT + 1))
    except (OSError, EOFError, zlib.error) as exc:
        raise DualAudienceDeliveryError(f"cube stream cannot be safely inspected: {path.name}") from exc
    if any(not line for line in lines):
        raise DualAudienceDeliveryError(f"cube stream is missing one of its two title comments: {path.name}")
    if any(len(line) > _CUBE_COMMENT_LINE_LIMIT for line in lines):
        raise DualAudienceDeliveryError(f"cube title comment is oversized: {path.name}")
    return tuple(line.decode("utf-8", errors="replace") for line in lines)  # type: ignore[return-value]


def _write_cube_with_clean_headers(
    source: Path,
    destination: Path,
    *,
    compressed: bool,
    academic_label: str,
) -> None:
    """Rewrite two publication-safe cube comments and stream the grid body unchanged."""
    opener = gzip.open if compressed else open
    try:
        with opener(source, "rb") as source_stream:
            headers = (
                source_stream.readline(_CUBE_COMMENT_LINE_LIMIT + 1),
                source_stream.readline(_CUBE_COMMENT_LINE_LIMIT + 1),
            )
            if any(not line for line in headers):
                raise DualAudienceDeliveryError(f"cube stream is missing one of its two title comments: {source.name}")
            if any(len(line) > _CUBE_COMMENT_LINE_LIMIT for line in headers):
                raise DualAudienceDeliveryError(f"cube title comment is oversized: {source.name}")
            first = f"Volumetric grid: {academic_label}\n".encode("utf-8")
            second = b"Publication-ready volumetric grid\n"
            if compressed:
                with destination.open("wb") as raw_output:
                    with gzip.GzipFile(fileobj=raw_output, mode="wb", filename="", mtime=0) as output:
                        output.write(first)
                        output.write(second)
                        shutil.copyfileobj(source_stream, output, length=1024 * 1024)
            else:
                with destination.open("wb") as output:
                    output.write(first)
                    output.write(second)
                    shutil.copyfileobj(source_stream, output, length=1024 * 1024)
    except DualAudienceDeliveryError:
        raise
    except (OSError, EOFError, zlib.error) as exc:
        raise DualAudienceDeliveryError(f"cube stream cannot be exported safely: {source.name}") from exc


def _cube_artifact_suffix(
    source: Path,
    record: Mapping[str, Any],
    descriptor: Mapping[str, Any],
) -> str | None:
    original_name = str(record.get("original_name") or record.get("file_name") or "")
    for name in (original_name, source.name):
        lowered = Path(name).name.casefold()
        if lowered.endswith(".cube.gz"):
            return ".cube.gz"
        if lowered.endswith(".cube"):
            return ".cube"
    format_id = str(descriptor.get("format_id") or record.get("format_id") or "").casefold()
    normalized_format = re.sub(r"[^a-z0-9]+", "_", format_id).strip("_")
    if normalized_format in {"cube_gz", "cube_gzip", "gaussian_cube_gz", "gaussian_cube_gzip"}:
        return ".cube.gz"
    if normalized_format in {"cube", "gaussian_cube", "cube_grid", "volumetric_cube"}:
        return ".cube"
    return None


def _cube_academic_label(
    task: Mapping[str, Any] | None,
    record: Mapping[str, Any],
    descriptor: Mapping[str, Any],
    index: int,
) -> str:
    aliases = (
        "academic_label", "label", "display_name", "observable", "property_name",
        "property", "descriptor_name", "grid_type", "cube_type", "quantity",
    )
    candidates: list[Any] = []
    if task is not None:
        for source in (_parsed(task), task):
            value = _first_value((source,), aliases)
            if value is not None:
                candidates.append(value)
    for source in (descriptor, record):
        value = _first_value((source,), aliases)
        if value is not None:
            candidates.append(value)
    if task is not None:
        candidates.append(_system_name(task))
    for value in candidates:
        if not isinstance(value, str):
            continue
        rendered = value.strip()
        if not rendered or _contains_internal_or_path(rendered):
            continue
        rendered = re.sub(r"[^A-Za-z0-9 .()+-]+", " ", rendered)
        rendered = re.sub(r"\s+", " ", rendered).strip(" ._-")
        if rendered and not _contains_internal_or_path(rendered):
            return rendered[:96]
    return f"Volumetric grid {index}"


def _cube_task_artifact_ids(task: Mapping[str, Any]) -> list[str]:
    """Read artifact references for volumetric export without changing structure lineage."""
    found: list[str] = []
    aliases = (
        "result_artifact_ids", "artifact_ids", "source_artifact_ids", "artifact_id",
        "result_artifacts", "derived_artifacts", "artifacts",
    )
    for source in (task, _parsed(task)):
        for key in aliases:
            value = source.get(key)
            items = value if isinstance(value, (list, tuple)) else [value]
            for item in items:
                if isinstance(item, str) and item:
                    found.append(item)
                elif isinstance(item, Mapping):
                    candidate = item.get("artifact_id") or item.get("object_id")
                    object_ref = item.get("object_ref")
                    if not candidate and isinstance(object_ref, Mapping):
                        candidate = object_ref.get("object_id") or object_ref.get("artifact_id")
                    if candidate:
                        found.append(str(candidate))
    return list(dict.fromkeys(found))


def _export_volumetric_artifacts(
    request: FinalProjectReportRequest,
    *,
    api: Any,
    project_root: Path,
    known_ids: set[str],
    journal_dir: Path,
) -> list[dict[str, Any]]:
    """Export only receipt-registered cube Artifacts after hash-verified read-back."""
    descriptors: dict[str, Mapping[str, Any]] = {}
    for item in request.analysis_receipt.get("derived_artifacts", ()) or ():
        if not isinstance(item, Mapping):
            continue
        ref = item.get("object_ref") if isinstance(item.get("object_ref"), Mapping) else item
        artifact_id = ref.get("object_id") or ref.get("artifact_id")
        if artifact_id and str(artifact_id) in known_ids:
            descriptors[str(artifact_id)] = {
                "artifact_id": str(artifact_id),
                "sha256": ref.get("sha256") or item.get("sha256"),
                "role": item.get("role") or "output",
                "format_id": item.get("format_id") or ref.get("format_id"),
                **{key: item[key] for key in ("academic_label", "label", "display_name") if key in item},
            }

    task_by_artifact: dict[str, Mapping[str, Any]] = {}
    for task in request.subtasks:
        for artifact_id in _cube_task_artifact_ids(task):
            if artifact_id in known_ids:
                descriptors.setdefault(artifact_id, {"artifact_id": artifact_id})
                task_by_artifact.setdefault(artifact_id, task)

    candidates: list[tuple[str, Path, Mapping[str, Any], Mapping[str, Any], str]] = []
    for artifact_id, descriptor in descriptors.items():
        record = _read_artifact_record(api, project_root, artifact_id)
        locator = record.get("original_name") or record.get("file_name") or record.get("stored_relative_path") or ""
        source_hint = Path(str(locator))
        suffix = _cube_artifact_suffix(source_hint, record, descriptor)
        if suffix is None:
            continue
        source, verified_record = _resolve_artifact(api, project_root, artifact_id)
        expected_digest = str(verified_record.get("sha256") or "").casefold()
        if not re.fullmatch(r"[0-9a-f]{64}", expected_digest):
            raise DualAudienceDeliveryError(
                f"registered cube Artifact has no valid SHA-256 read-back receipt: {artifact_id}"
            )
        declared_digest = str(descriptor.get("sha256") or "").casefold()
        if declared_digest and declared_digest != expected_digest:
            raise DualAudienceDeliveryError(f"registered cube Artifact receipt hash does not match: {artifact_id}")
        declared_size = verified_record.get("size_bytes")
        if declared_size is not None and int(declared_size) != source.stat().st_size:
            raise DualAudienceDeliveryError(f"registered cube Artifact size does not match its read-back: {artifact_id}")
        candidates.append((artifact_id, source, verified_record, descriptor, suffix))

    if not candidates:
        return []

    cubes_dir = journal_dir / "cubes"
    cubes_dir.mkdir()
    index_rows: list[dict[str, Any]] = []
    for index, (artifact_id, source, record, descriptor, suffix) in enumerate(candidates, start=1):
        label = _cube_academic_label(task_by_artifact.get(artifact_id), record, descriptor, index)
        slug = _safe_stem(label.casefold().replace(" ", "_"), "volumetric_grid")
        filename = f"grid_{index:03d}_{slug}{suffix}"
        destination = cubes_dir / filename
        _write_cube_with_clean_headers(
            source, destination, compressed=suffix.endswith(".gz"), academic_label=label,
        )
        index_rows.append({
            "File": filename,
            "Academic_Label": label,
            "Format": suffix.lstrip("."),
            "Size_Bytes": destination.stat().st_size,
        })

    with (cubes_dir / "INDEX.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=("File", "Academic_Label", "Format", "Size_Bytes"))
        writer.writeheader()
        writer.writerows(index_rows)
    return index_rows


def _scan_for_leaks(journal_dir: Path) -> None:
    failures: list[str] = []
    text_suffixes = _TEXT_SUFFIXES | {".yaml", ".yml"}
    for path in sorted(journal_dir.rglob("*")):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if path.name.casefold().endswith(".cube.gz") or suffix == ".cube":
            compressed_cube = path.name.casefold().endswith(".cube.gz")
            title_comments = _read_cube_title_comments(path, compressed=compressed_cube)
            if any(_contains_internal_or_path(value) for value in title_comments):
                failures.append(path.name)
            continue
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
        if suffix == ".png":
            if any(_contains_internal_or_path(value) for value in _png_text_metadata(path)):
                failures.append(path.name)
            continue
        if suffix == ".pdf":
            if any(_contains_internal_or_path(value) for value in _pdf_info_metadata(path)):
                failures.append(path.name)
            continue
        if suffix in {".tif", ".tiff"}:
            # TIFF is a compressed binary container and is never decoded as UTF-8.
            continue
        if suffix in text_suffixes:
            text = path.read_text(encoding="utf-8", errors="replace")
            if _contains_internal_or_path(text):
                failures.append(path.name)
            if suffix == ".md":
                try:
                    _validate_academic_typography(text, label=path.name)
                except DualAudienceDeliveryError:
                    failures.append(f"{path.name}:academic-typography")
    if failures:
        raise DualAudienceDeliveryError(
            "journal package contains internal engineering metadata or local paths: "
            + ", ".join(sorted(set(failures)))
        )

def _assert_journal_package_whitelist(journal_dir: Path) -> None:
    """Reject stale, internal, or uncontracted files in the journal-facing package."""
    allowed_files = {
        "README.md", "computational_methods_manuscript.md", "references.bib", "SI_tables.xlsx",
        "SI_optimized_coordinates.xyz", "figure_captions.md",
        "Results_and_Discussion.md", "DELIVERY_INDEX.md",
    }
    allowed_directories = {"figures", "source_data", "structures"}
    optional_directories = {"cubes"}
    entries = {item.name for item in journal_dir.iterdir()}
    unexpected = entries.difference(allowed_files | allowed_directories | optional_directories)
    missing = allowed_files.difference(entries)
    if unexpected or missing:
        raise DualAudienceDeliveryError(
            f"journal submission package violates its root whitelist; unexpected={sorted(unexpected)}, "
            f"missing={sorted(missing)}"
        )
    for name in allowed_files:
        path = journal_dir / name
        if path.is_symlink() or not path.is_file():
            raise DualAudienceDeliveryError(f"journal package entry is not a regular file: {name}")
    suffixes = {
        "figures": {".png", ".tif", ".tiff", ".svg", ".pdf"},
        "source_data": {".csv", ".tsv"},
        "structures": {".xyz", ".csv"},
    }
    for directory, permitted_suffixes in suffixes.items():
        root = journal_dir / directory
        if root.is_symlink() or not root.is_dir():
            raise DualAudienceDeliveryError(f"journal package directory is missing or unsafe: {directory}")
        for child in root.iterdir():
            if child.is_symlink() or not child.is_file():
                raise DualAudienceDeliveryError(f"journal package contains an unexpected nested entry: {child.relative_to(journal_dir)}")
            if child.suffix.casefold() not in permitted_suffixes:
                raise DualAudienceDeliveryError(f"journal package contains a non-whitelisted file: {child.relative_to(journal_dir)}")
            if directory == "structures" and child.name != "INDEX.csv" and child.suffix.casefold() != ".xyz":
                raise DualAudienceDeliveryError(f"journal structures contains an unexpected index/support file: {child.name}")

    cubes_root = journal_dir / "cubes"
    if cubes_root.exists() or cubes_root.is_symlink():
        if cubes_root.is_symlink() or not cubes_root.is_dir():
            raise DualAudienceDeliveryError("journal package directory is missing or unsafe: cubes")
        for child in cubes_root.iterdir():
            if child.is_symlink() or not child.is_file():
                raise DualAudienceDeliveryError(
                    f"journal cubes contains an unexpected nested entry: {child.relative_to(journal_dir)}"
                )
            allowed_cube_entry = (
                child.name.casefold().endswith(".cube.gz")
                or child.suffix.casefold() in {".cube", ".csv", ".md", ".txt"}
            )
            if not allowed_cube_entry:
                raise DualAudienceDeliveryError(
                    f"journal cubes contains a non-whitelisted file: {child.relative_to(journal_dir)}"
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
    _validate_visual_qa_gate(
        report,
        strict_visual_qa=strict_visual_qa,
        visual_qa_reports=visual_qa_reports,
        api=data_analysis_api,
        project_root=root,
        known_ids=known_ids,
        audit_path=owner_dir / "visual_qa_audit.json",
    )
    inventory = _copy_figures(report, data_analysis_api, root, owner_dir, journal_dir)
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

    methods_bundle, missing_methods = _build_methods_manuscript_bundle(
        selected, known_ids, audience="manuscript",
    )
    methods = str(methods_bundle["markdown"])
    bibliography = str(methods_bundle.get("bibtex") or "")
    (journal_dir / "computational_methods_manuscript.md").write_text(methods, encoding="utf-8")
    (journal_dir / "references.bib").write_text(bibliography, encoding="utf-8")
    (owner_dir / "references.bib").write_text(bibliography, encoding="utf-8")
    _build_si_tables(
        journal_dir / "SI_tables.xlsx", selected, known_ids,
        api=data_analysis_api, project_root=root,
    )
    structures_dir = journal_dir / "structures"
    coordinate_count, coordinate_warnings = _write_coordinates(
        journal_dir / "SI_optimized_coordinates.xyz",
        selected,
        data_analysis_api,
        root,
        known_ids,
        structures_dir=structures_dir,
    )
    _copy_source_data(
        inventory,
        report,
        api=data_analysis_api,
        project_root=root,
        journal_dir=journal_dir,
    )
    _export_volumetric_artifacts(
        selected,
        api=data_analysis_api,
        project_root=root,
        known_ids=known_ids,
        journal_dir=journal_dir,
    )
    _structure_rows, structure_by_artifact = _structure_rows_by_artifact(
        selected,
        api=data_analysis_api,
        project_root=root,
        known_ids=known_ids,
        structures_dir=structures_dir,
    )
    figure_contexts = _build_figure_contexts(
        inventory,
        report,
        selected,
        structure_by_artifact=structure_by_artifact,
    )
    captions = _build_figure_captions(figure_contexts)
    results_discussion = _build_results_and_discussion(selected, figure_contexts)
    delivery_index = _build_delivery_index(figure_contexts)
    (journal_dir / "figure_captions.md").write_text(captions, encoding="utf-8")
    (journal_dir / "Results_and_Discussion.md").write_text(results_discussion, encoding="utf-8")
    (journal_dir / "DELIVERY_INDEX.md").write_text(delivery_index, encoding="utf-8")
    (journal_dir / "README.md").write_text("# Publication package guide" + chr(10), encoding="utf-8")
    (journal_dir / "README.md").write_text(_build_package_readme(journal_dir), encoding="utf-8")
    warnings = [
        *(f"Method parameter not declared in verified scientific metadata: {item}" for item in missing_methods),
        *coordinate_warnings,
    ]
    (owner_dir / "owner_audit_warnings.json").write_text(
        json.dumps({"missing_method_parameters": missing_methods, "packaging_warnings": warnings}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    _scan_for_leaks(journal_dir)
    _assert_journal_package_whitelist(journal_dir)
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


def _task_result_dedup_key(task: Mapping[str, Any]) -> str:
    parsed = _parsed(task)
    label = _system_name(task) or _value_from_task(task, ("academic_label", "label", "display_name")) or ""
    coordinates = None
    for source in (parsed, task):
        for key in ("optimized_coordinates", "coordinates", "cartesian_coordinates", "xyz"):
            coordinates = _coordinates_from_value(source.get(key))
            if coordinates is not None:
                break
        if coordinates is not None:
            break
    if coordinates is not None:
        symbols, positions = coordinates
        energy = _number(_first_value((task, parsed), (
            "geo_opt_baseline_energy_ha", "geo_opt_energy_ha", "total_energy_ha",
            "total_energy_hartree", "energy_ha", "electronic_energy_ha",
        )))
        identity = {
            "label": _normalise_key(str(label)),
            "symbols": symbols,
            "coordinates": [[round(value, 8) for value in xyz] for xyz in positions],
            "energy_ha": round(energy, 8) if energy is not None else None,
        }
        digest = hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return "geometry:" + digest
    artifact_ids = tuple(sorted(_task_artifact_ids(task)))
    if artifact_ids:
        return "artifacts:" + "|".join(artifact_ids)
    task_id = _value_from_task(task, ("task_id", "subtask_id", "id"))
    return "task:" + _normalise_key(str(task_id or label or json.dumps(task, sort_keys=True, default=str)))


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
    unique_tasks: list[dict[str, Any]] = []
    seen_task_keys: set[str] = set()
    for task in tasks:
        identity = _task_result_dedup_key(task)
        if identity in seen_task_keys:
            continue
        seen_task_keys.add(identity)
        unique_tasks.append(task)
    mapping = _request_template_mapping(request_template)
    mapping["subtasks"] = unique_tasks
    mapping["all_tasks_completed"] = bool(unique_tasks) and all(
        _task_status(task) == "COMPLETED" and _qc_status(task) in _PASS_STATES
        for task in unique_tasks
    )
    return FinalProjectReportRequest.from_mapping(mapping)


__all__ = [
    "DualAudienceDeliveryError",
    "DualAudienceDeliveryResult",
    "build_dual_audience_delivery",
    "collect_subtask_results_from_dirs",
]
