"""Lightweight direct input preparation without the Project/DOCX state machine.

This module is an explicit dispatcher over the existing CP2K, ORCA and LAMMPS
calculation-input backends. It creates no workflow Run and never substitutes a
different engine when a selected backend is unavailable.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

_ENGINE_ALIASES = {"cp2k": "cp2k", "orca": "orca", "lammps": "lammps"}
_SUPPORTED_STRUCTURE_SUFFIXES = {".xyz", ".cif", ".poscar", ".extxyz"}


def _engine(value: str) -> str:
    if not isinstance(value, str) or value.strip().casefold() not in _ENGINE_ALIASES:
        raise ValueError("engine_name must be explicitly one of cp2k, orca or lammps")
    return _ENGINE_ALIASES[value.strip().casefold()]


def _mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a JSON object")
    return dict(value)


def _read_structure(path_value: str | Path, specification: Mapping[str, Any]) -> tuple[Any, dict[str, Any], str]:
    source = Path(path_value).expanduser()
    if source.is_symlink():
        raise ValueError("structure source must not be a symbolic link")
    path = source.resolve(strict=True)
    if not path.is_file() or path.suffix.casefold() not in _SUPPORTED_STRUCTURE_SUFFIXES:
        raise ValueError("structure must be a regular .xyz, .cif, .poscar or .extxyz file")
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        from ase.io import read
        fmt = "vasp" if path.suffix.casefold() == ".poscar" else None
        atoms = read(str(path), index=0, format=fmt)
    except Exception as exc:
        raise ValueError(f"cannot read source structure with ASE: {type(exc).__name__}: {exc}") from exc
    symbols = list(atoms.get_chemical_symbols())
    positions_array = atoms.get_positions()
    positions = [[float(value) for value in row] for row in positions_array]
    if not symbols or len(symbols) != len(positions) or any(
        not math.isfinite(value) for row in positions for value in row
    ):
        raise ValueError("source structure must contain finite Cartesian atom coordinates")
    raw_structure = specification.get("structure", {})
    raw_structure = dict(raw_structure) if isinstance(raw_structure, Mapping) else {}
    cell_raw = raw_structure.get("cell", specification.get("cell"))
    if isinstance(cell_raw, Mapping) and all(
        key in cell_raw for key in ("a", "b", "c", "alpha", "beta", "gamma")
    ):
        cell = {
            key: float(cell_raw[key])
            for key in ("a", "b", "c", "alpha", "beta", "gamma")
        }
    else:
        lengths = [float(value) for value in atoms.cell.lengths()]
        angles = [float(value) for value in atoms.cell.angles()]
        cell = {
            "a": lengths[0], "b": lengths[1], "c": lengths[2],
            "alpha": angles[0], "beta": angles[1], "gamma": angles[2],
        }
    geometry = {
        "elements": symbols,
        "positions": positions,
        "atoms": [
            {"element": symbol, "position": position}
            for symbol, position in zip(symbols, positions)
        ],
        "cell": cell,
        "pbc": [bool(value) for value in atoms.pbc],
        "model_family": raw_structure.get("model_family", specification.get("model_family")),
        "system_type": raw_structure.get("system_type", specification.get("system_type")),
        "fixed_atom_indices": raw_structure.get(
            "fixed_atom_indices", specification.get("fixed_atom_indices")
        ),
        "fixed_atom_components": raw_structure.get(
            "fixed_atom_components", specification.get("fixed_atom_components", "XYZ")
        ),
    }
    return atoms, geometry, digest


def _operation(engine: str, spec: Mapping[str, Any]) -> str:
    value = spec.get("operation")
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"spec.operation is required for explicit {engine} input generation")
    token = value.strip().casefold()
    allowed = {
        "cp2k": {"cp2k.energy", "cp2k.geo_opt", "cp2k.vibrational_analysis"},
        "orca": {"orca.sp", "orca.opt", "orca.freq", "orca.opt_freq"},
        "lammps": {"lammps.minimize", "lammps.nvt", "lammps.npt"},
    }[engine]
    if token not in allowed:
        raise ValueError(f"operation {token!r} is not registered for engine {engine!r}")
    return token


def _kind_definitions(method: dict[str, Any], symbols: list[str]) -> dict[str, Any]:
    supplied = method.get("kind_definitions")
    if isinstance(supplied, Mapping) and supplied:
        return dict(supplied)
    basis = method.get("basis_set")
    potential = method.get("pseudopotential")
    if not basis or not potential:
        raise ValueError(
            "CP2K requires explicit kind_definitions or both method.basis_set and method.pseudopotential"
        )
    return {
        symbol: {
            "element": symbol,
            "basis_set": basis,
            "potential": potential,
        }
        for symbol in sorted(set(symbols))
    }


def _cp2k_method(spec: Mapping[str, Any], symbols: list[str]) -> dict[str, Any]:
    method = _mapping(spec.get("method", spec), "spec.method")
    method["kind_definitions"] = _kind_definitions(method, symbols)
    if "basis_file_name" not in method and "basis_set_file_name" not in method:
        raise ValueError("CP2K requires an explicit basis_file_name or basis_set_file_name")
    if "potential_file_name" not in method:
        raise ValueError("CP2K requires an explicit potential_file_name")
    required = (
        "xc", "cutoff_ry", "rel_cutoff_ry", "scf", "charge", "multiplicity",
        "cell_periodicity", "poisson_periodicity", "poisson_solver", "uks",
        "center_coordinates",
    )
    missing = [name for name in required if name not in method]
    if missing:
        raise ValueError("CP2K direct method is missing: " + ", ".join(missing))
    return method


def _lammps_structure(geometry: Mapping[str, Any], spec: Mapping[str, Any]) -> dict[str, Any]:
    source = spec.get("structure", {})
    source = dict(source) if isinstance(source, Mapping) else {}
    supplied_cell = source.get("cell", spec.get("cell"))
    if isinstance(supplied_cell, Mapping) and (
        isinstance(supplied_cell.get("bounds"), (list, tuple))
        or all(f"{axis}{suffix}" in supplied_cell for axis in "xyz" for suffix in ("lo", "hi"))
    ):
        cell = dict(supplied_cell)
    else:
        # The current LAMMPS data writer accepts orthogonal bounds only. Do not
        # silently flatten a triclinic or non-axis-aligned cell.
        import numpy as np
        cell_matrix = np.asarray(geometry.get("_cell_matrix"), dtype=float)
        if cell_matrix.shape != (3, 3):
            raise ValueError("LAMMPS requires explicit orthogonal structure.cell.bounds")
        diagonal = np.diag(cell_matrix)
        off_diagonal = cell_matrix - np.diag(diagonal)
        if np.any(np.abs(off_diagonal) > 1.0e-8) or np.any(diagonal <= 0):
            raise ValueError("LAMMPS direct mode currently requires an explicit orthogonal cell")
        cell = {"bounds": [[0.0, float(diagonal[0])], [0.0, float(diagonal[1])], [0.0, float(diagonal[2])]]}
    result = {
        "elements": list(geometry["elements"]),
        "positions": [list(position) for position in geometry["positions"]],
        "cell": cell,
    }
    for key in ("charges", "molecule_ids"):
        if source.get(key) is not None:
            result[key] = source[key]
    if isinstance(source.get("atoms"), list):
        result["atoms"] = source["atoms"]
    return result


def direct_build_input(
    engine_name: str,
    structure_path: str | Path,
    spec: Mapping[str, Any],
    output_dir: str | Path,
) -> dict[str, Any]:
    """Generate one engine-specific input file and a redacted SHA-256 receipt."""
    engine = _engine(engine_name)
    spec = _mapping(spec, "spec")
    atoms, geometry, structure_digest = _read_structure(structure_path, spec)
    symbols = list(geometry["elements"])
    operation = _operation(engine, spec)
    target = Path(output_dir).expanduser()
    if target.exists() and target.is_symlink():
        raise ValueError("output_dir must not be a symbolic link")
    target.mkdir(parents=True, exist_ok=True)
    target = target.resolve()
    filename = {"cp2k": "input.inp", "orca": "input.inp", "lammps": "in.lammps"}[engine]
    input_path = target / filename
    receipt_path = target / "direct_input_receipt.json"
    if input_path.exists() or input_path.is_symlink() or receipt_path.exists() or receipt_path.is_symlink():
        raise FileExistsError("direct mode refuses to overwrite an existing input or receipt")
    method = _mapping(spec.get("method", spec), "spec.method")
    resources = _mapping(spec.get("resources", {"nprocs": 1}), "spec.resources")
    stage: dict[str, Any] = {"id": "direct-input", "operation": operation}

    if engine == "cp2k":
        from .input_backends.cp2k import CP2KCalculationInputBackend
        backend = CP2KCalculationInputBackend()
        cp2k_method = _cp2k_method(spec, symbols)
        version = str(spec.get("cp2k_version") or "2025.2")
        cell = geometry["cell"]
        structure = {
            "cell": cell,
            "fixed_atom_indices": geometry.get("fixed_atom_indices"),
            "fixed_atom_components": geometry.get("fixed_atom_components", "XYZ"),
        }
        plan = SimpleNamespace(
            method=cp2k_method, structure=structure,
            calculations=(dict(stage, tool_version=version),),
            execution={"resources": resources}, metadata={},
            analysis={}, quality_gates={}, model_family=geometry.get("model_family"),
            project_root=str(target),
        )
        context = dict(spec.get("context") or {}) if isinstance(spec.get("context"), Mapping) else {}
        context.update({
            "atoms": atoms, "cp2k_version": version,
            "runtime_version": version, "resources": resources,
            "project_name": str(spec.get("project_name") or "direct"),
        })
        if spec.get("chem_scitoolkit_source_root"):
            context["chem_scitoolkit_source_root"] = spec["chem_scitoolkit_source_root"]
        generated = backend.generate_input(plan, stage, context=context)
        dialect = version
        validation = {"status": "PASS", "validator": "CP2K backend strict AST/XML-schema + cp2klint gate"}
    elif engine == "orca":
        from .input_backends.orca import OrcaCalculationInputBackend
        backend = OrcaCalculationInputBackend()
        dialect = (
            method.get("orca_version_dialect")
            or method.get("version_dialect")
            or spec.get("orca_version_dialect")
        )
        if dialect not in {"orca_5", "orca_6"}:
            raise ValueError("ORCA direct mode requires explicit orca_version_dialect='orca_5' or 'orca_6'")
        orca_structure = dict(geometry)
        orca_structure["model_family"] = geometry.get("model_family") or (
            "MOLECULE" if not any(geometry["pbc"]) else "PERIODIC"
        )
        orca_structure["cell_periodicity"] = "NONE" if not any(geometry["pbc"]) else "XYZ"
        plan = SimpleNamespace(
            method=method, structure=orca_structure,
            calculations=(dict(stage, orca_version_dialect=dialect),),
            execution={"resources": resources}, metadata={},
            model_family=orca_structure["model_family"],
            project_root=str(target),
        )
        generated = backend.generate_input(
            plan, stage,
            context={"structure": orca_structure, "resources": resources, "orca_version_dialect": dialect},
        )
        validation = {"status": "PASS", "validator": "ORCA dialect-aware parser + strict syntax schema"}
    else:
        from .input_backends.lammps import LAMMPSCalculationInputBackend
        backend = LAMMPSCalculationInputBackend()
        dialect = spec.get("target_lammps_version") or spec.get("lammps_version")
        if not isinstance(dialect, str) or not dialect.strip():
            raise ValueError("LAMMPS direct mode requires an explicit target_lammps_version")
        md_profile = spec.get("md_profile") or spec.get("lammps_profile") or method.get("md_profile") or method.get("lammps_profile")
        if not isinstance(md_profile, Mapping):
            raise ValueError("LAMMPS direct mode requires an explicit md_profile")
        lammps_structure = _lammps_structure(
            {**geometry, "_cell_matrix": atoms.cell.array.tolist()}, spec
        )
        plan = SimpleNamespace(
            method=method, structure=lammps_structure,
            calculations=(dict(stage, tool_version=dialect),),
            execution={"resources": resources}, metadata={},
            project_root=str(target),
        )
        context = {
            "structure": lammps_structure, "md_profile": dict(md_profile),
            "operation": operation, "output_path": str(input_path),
            "target_lammps_version": dialect,
            "runtime_version": dialect,
            "runtime_packages": spec.get("runtime_packages", []),
            "calculation_plan": plan,
        }
        generated = backend.generate_input(plan, stage, context=context)
        validation = {"status": "PASS", "validator": "LAMMPS version-aware command schema"}
    if isinstance(generated, bytes):
        payload = generated
    elif isinstance(generated, str):
        payload = generated.encode("utf-8")
    else:
        raise TypeError(f"{engine} input backend returned an unsupported generated-input type")
    if engine != "lammps":
        # The CP2K/ORCA builders validate their in-memory deck before it is
        # returned. LAMMPS has already created its sidecar data/potential files.
        with input_path.open("xb") as stream:
            stream.write(payload)
    else:
        # LAMMPS backend intentionally returns its typed script after creating
        # paired, SHA-pinned sidecars; direct mode owns the final script write.
        with input_path.open("xb") as stream:
            stream.write(payload)

    try:
        if engine == "cp2k":
            parsed = backend.parse_input(
                input_path, format_id="cp2k_input",
                context={"cp2k_version": dialect, "runtime_version": dialect},
            )
        elif engine == "orca":
            parsed = backend.parse_input(
                input_path, format_id="orca_input",
                context={"method": method, "orca_version_dialect": dialect},
            )
        else:
            parse_context = {
                "operation": operation, "target_lammps_version": dialect,
                "runtime_version": dialect,
                "runtime_packages": spec.get("runtime_packages", []),
            }
            parsed = backend.parse_input(input_path, format_id="lammps_input", context=parse_context)
        parsed_status = str(parsed.get("status") or "").upper()
        if parsed_status != "PASS":
            input_path.unlink(missing_ok=True)
            if engine == "lammps":
                for artifact in getattr(generated, "generated_artifacts", ()):
                    Path(artifact["path"]).unlink(missing_ok=True)
            raise ValueError(
                f"{engine} generated input did not pass post-write validation: "
                + str(parsed.get("reason") or parsed.get("errors") or parsed_status)
            )
        diagnostics = []
        output_digest = hashlib.sha256(payload).hexdigest()
        receipt = {
            "schema_version": "1.0.0",
            "engine": engine,
            "version_dialect": dialect,
            "operation": operation,
            "input_file": {"name": filename, "sha256": output_digest, "size_bytes": len(payload)},
            "source_structure_sha256": structure_digest,
            "validation": {
                "status": "PASS",
                "validator": validation["validator"],
                "post_write_status": parsed_status,
                "diagnostics": diagnostics,
            },
        }
        if engine == "lammps":
            receipt["sidecar_artifacts"] = [
                {"name": Path(item["relative_path"]).name, "sha256": item["sha256"], "size_bytes": item["size_bytes"]}
                for item in getattr(generated, "generated_artifacts", ())
            ]
        receipt_bytes = (json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
        receipt_path.write_bytes(receipt_bytes)
        return {
            "status": "PASS", "engine": engine, "input_path": str(input_path),
            "input_sha256": output_digest, "receipt_path": str(receipt_path),
            "source_structure_sha256": structure_digest,
            "version_dialect": dialect, "validation": receipt["validation"],
        }
    except Exception:
        if input_path.exists():
            input_path.unlink()
        raise


def _cp2k_section_paths_by_line(text: str) -> dict[int, str]:
    """Map every CP2K source line to its containing XML-schema section path."""
    stack: list[str] = []
    paths: dict[int, str] = {}
    for number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.split("!", 1)[0].strip()
        if not line:
            continue
        end = re.match(r"^&END(?:\s+([A-Za-z][A-Za-z0-9_-]*))?\s*$", line, re.I)
        if end:
            paths[number] = "CP2K_INPUT/" + "/".join(stack) if stack else "CP2K_INPUT"
            if stack and (not end.group(1) or stack[-1].casefold() == end.group(1).casefold()):
                stack.pop()
            continue
        start = re.match(r"^&([A-Za-z][A-Za-z0-9_-]*)(?:\s+.*)?$", line)
        if start:
            stack.append(start.group(1).upper())
            paths[number] = "CP2K_INPUT/" + "/".join(stack)
            continue
        paths[number] = "CP2K_INPUT/" + "/".join(stack) if stack else "CP2K_INPUT"
    return paths


def _diagnostics(
    result: Mapping[str, Any],
    *,
    engine: str,
    line_paths: Mapping[int, str] | None = None,
) -> list[dict[str, Any]]:
    errors = result.get("errors")
    if not isinstance(errors, (list, tuple)):
        reason = result.get("reason")
        errors = [reason] if reason else []
    output = []
    for message in errors:
        detail = str(message)
        match = re.search(r"\bline(?:\s+number)?\s*[:#]?\s*(\d+)\b", detail, re.I)
        line_number = int(match.group(1)) if match else None
        output.append({
            "severity": "error",
            "engine": engine,
            "line": line_number,
            "section_path": (
                result.get("section_path")
                or ((line_paths or {}).get(line_number) if line_number is not None else None)
            ),
            "message": detail,
            "repair_hint": result.get("hint") or "Check the engine dialect and the reported section/keyword.",
        })
    return output


def direct_check_input(
    engine_name: str,
    input_path: str | Path,
    *,
    context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse and validate one existing input using only its explicitly selected engine."""
    engine = _engine(engine_name)
    path = Path(input_path).expanduser()
    if path.is_symlink() or not path.is_file():
        raise ValueError("input_path must identify an existing regular non-symlink file")
    context = dict(context or {})
    line_paths = None
    if engine == "cp2k":
        from .input_backends.cp2k import CP2KCalculationInputBackend
        source_text = path.read_text(encoding="utf-8", errors="strict")
        line_paths = _cp2k_section_paths_by_line(source_text)
        backend = CP2KCalculationInputBackend()
        version = context.get("cp2k_version") or context.get("runtime_version") or "2025.2"
        parsed = backend.parse_input(
            path, format_id="cp2k_input",
            context={"cp2k_version": version, "runtime_version": version},
        )
    elif engine == "orca":
        from .input_backends.orca import OrcaCalculationInputBackend
        backend = OrcaCalculationInputBackend()
        method = context.get("method") or {}
        dialect = (
            context.get("orca_version_dialect")
            or (method.get("orca_version_dialect") if isinstance(method, Mapping) else None)
            or (method.get("version_dialect") if isinstance(method, Mapping) else None)
        )
        parsed = backend.parse_input(
            path, format_id="orca_input",
            context={"method": method, "orca_version_dialect": dialect},
        )
    else:
        from .input_backends.lammps import LAMMPSCalculationInputBackend
        backend = LAMMPSCalculationInputBackend()
        text_value = path.read_text(encoding="utf-8", errors="strict")
        operation = context.get("operation")
        if not operation:
            match = re.search(r"(?im)^\s*#\s*pipeline operation:\s*(lammps\.(?:minimize|nvt|npt))\s*$", text_value)
            if match:
                operation = match.group(1).casefold()
            elif re.search(r"(?im)^\s*minimize\b", text_value) or re.search(r"(?im)^\s*#\s*production command:\s*minimize\b", text_value):
                operation = "lammps.minimize"
            elif re.search(r"(?im)^\s*fix\s+\S+\s+all\s+nvt\b", text_value):
                operation = "lammps.nvt"
            elif re.search(r"(?im)^\s*fix\s+\S+\s+all\s+npt\b", text_value):
                operation = "lammps.npt"
        version = context.get("target_lammps_version") or context.get("runtime_version")
        parsed = backend.parse_input(
            path, format_id="lammps_input",
            context={
                "operation": operation or "",
                "target_lammps_version": version,
                "runtime_version": version,
                "runtime_packages": context.get("runtime_packages", []),
            },
        )
    status = str(parsed.get("status") or "FAIL").upper()
    return {
        "engine": engine,
        "input_path": str(path.resolve()),
        "status": status,
        "diagnostics": _diagnostics(parsed, engine=engine, line_paths=line_paths),
        "parsed": {
            key: value for key, value in parsed.items()
            if key not in {"ast", "coordinates", "commands"}
        },
    }


def direct_list_plugins() -> dict[str, Any]:
    """Return the currently executable Structure plugin capabilities."""
    from .model_plugins.structure.structure_plugin_registry import STRUCTURE_PLUGIN_REGISTRY
    descriptors = STRUCTURE_PLUGIN_REGISTRY.descriptors()
    available = [
        {
            "plugin_id": item.get("plugin_id"),
            "capability_id": item.get("capability_id"),
            "capability_version": item.get("capability_version"),
            "plugin_type": item.get("plugin_type"),
            "description": item.get("description"),
            "model_type_scope": item.get("model_type_scope"),
            "model_types": item.get("model_types", []),
            "supported_elements": item.get("supported_elements", []),
            "supported_compositions": item.get("supported_compositions", []),
            "geometry_types": item.get("geometry_types", []),
            "supported_formats": item.get("supported_formats", []),
            "supported_calculation_operations": item.get("supported_calculation_operations", []),
            "platforms": item.get("platforms", []),
            "parameter_schema": item.get("parameter_schema", {}),
            "entrypoint": item.get("entrypoint"),
            "execution_status": item.get("execution_status"),
            "applicability_status": item.get("applicability_status"),
        }
        for item in descriptors
        if str(item.get("execution_status") or "").upper() == "AVAILABLE"
    ]
    return {"status": "PASS", "count": len(available), "plugins": available}


__all__ = ["direct_build_input", "direct_check_input", "direct_list_plugins"]
