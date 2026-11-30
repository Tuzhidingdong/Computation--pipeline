"""Thin, lazy adapters for Agent A engine planners and Agent C model plugins."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any, Mapping


def engine_planning(request: Mapping[str, Any]) -> dict:
    from .engines import build_engine_planning, evaluate_qc
    planning = build_engine_planning(dict(request))
    return {
        "capability_route": planning["capability_route"],
        "method_plan": planning["method_plan"],
        "resource_plan": planning["resource_plan"],
        "qc_contract": planning["qc_contract"],
        "qc_evaluator": evaluate_qc,
        "engine_planning_contract": {
            "interface": planning.get("interface"),
            "creates_calculation_plan": planning.get("creates_calculation_plan", False),
            "submits_or_executes_calculation": planning.get("submits_or_executes_calculation", False),
        },
    }


def structure_route(model_type: str) -> dict:
    from pipeline_contracts.model_plugins.structure import get_model_plugin_route
    return get_model_plugin_route(model_type)


def run_structure_plugin(operation: str, arguments: Mapping[str, Any],
                         output_dir: str | Path | None = None) -> dict:
    from pipeline_contracts.model_plugins.structure import (
        load_structure_model, build_explicit_solvent_box, build_neb_initial_path,
        build_multielement_cluster_orderings,
        build_supercell, generate_slabs, find_adsorption_sites, build_adsorbate_candidates,
        build_molecule_conformer_from_smiles, build_finite_metal_cluster,
    )
    args = dict(arguments)
    if operation == "load_structure_model":
        source = args["source"]
        if not isinstance(source, Mapping):
            raise TypeError("structure source must be a Mapping")
        artifact_id = source.get("artifact_id")
        artifact_sha = source.get("artifact_sha256")
        if (artifact_id is None) != (artifact_sha is None):
            raise ValueError("registered Artifact source requires both artifact_id and artifact_sha256")
        minimal_source = {"path": source["path"], "sha256": source["sha256"]}
        mapping = load_structure_model(minimal_source, structure_type=args.get("structure_type", "atomistic"))
        verified_sha = str((mapping.get("source") or {}).get("sha256") or "").lower()
        if artifact_id is not None:
            if not str(artifact_id).strip() or str(artifact_sha).lower() != verified_sha:
                raise ValueError("registered Artifact identity SHA does not match the verified structure bytes")
            mapping.setdefault("source", {}).update({
                "artifact_id": str(artifact_id), "artifact_sha256": verified_sha,
            })
        mapping.setdefault("plugin", "ase.structure_loader")
        mapping.setdefault("plugin_schema_version", "1.0.0")
        return mapping
    if operation == "build_multielement_cluster_orderings":
        if output_dir is None:
            raise ValueError("ACAT ordering requires an explicit output directory")
        return build_multielement_cluster_orderings(args, output_dir=output_dir)
    if operation == "build_finite_metal_cluster":
        if output_dir is None:
            raise ValueError("finite metal cluster generation requires an explicit output directory")
        output = Path(output_dir) / "ase_finite_metal_cluster.extxyz"
        return build_finite_metal_cluster(args, output_path=output)
    if operation == "build_explicit_solvent_box":
        if output_dir is None:
            raise ValueError("Packmol requires an explicit output directory")
        return build_explicit_solvent_box(args.get("recipe", {}), output_dir,
                                          packmol_executable=args.get("packmol_executable"))
    if operation == "build_neb_initial_path":
        if output_dir is None:
            raise ValueError("ASE IDPP requires an explicit output directory")
        return build_neb_initial_path(args.get("initial_structure", {}),
                                      args.get("final_structure", {}),
                                      args.get("recipe", {}), output_dir)
    if operation == "build_supercell":
        return build_supercell(args.get("source", {}), args.get("supercell_matrix"))
    if operation == "generate_slabs":
        return generate_slabs(args.get("source", {}), args.get("recipe", {}))
    if operation == "find_adsorption_sites":
        return find_adsorption_sites(args.get("slab_source", {}), args.get("recipe", {}))
    if operation == "build_adsorbate_candidates":
        return build_adsorbate_candidates(args.get("slab_source", {}),
                                          args.get("adsorbate_mapping", {}), args.get("recipe", {}))
    if operation == "build_molecule_conformer_from_smiles":
        if output_dir is None:
            raise ValueError("RDKit conformer generation requires an explicit output directory")
        output = Path(output_dir) / str(args.get("output_name") or "conformer.extxyz")
        return build_molecule_conformer_from_smiles(
            args.get("smiles", ""), random_seed=args.get("random_seed"),
            output_path=output, optimize=args.get("optimize", False),
            force_field=args.get("force_field"),
        )
    raise ValueError(f"unregistered structure plugin operation: {operation}")


def resolve_data_analysis_artifact_source(
    *,
    artifact_id: str,
    expected_sha256: str,
    project_root: str | Path,
    project_run_id: str,
    data_analysis_api: Any = None,
    data_analysis_source_root: str | Path | None = None,
    expected_role: str = "structure",
    expected_format_id: str = "extxyz",
) -> dict[str, Any]:
    """Resolve an existing Data_analysis Artifact by ID and verify its full custody.

    The caller's path is never consulted. The pinned public resolver owns registry
    lookup, containment/symlink checks and its first byte-integrity check; this
    adapter independently checks the returned path and registered custody record.
    """
    from pipeline_contracts.integrations.data_analysis import (
        EXPECTED_DATA_ANALYSIS_COMMIT,
        DataAnalysisIntegrationUnavailable,
        build_data_analysis_integration,
    )

    if not isinstance(artifact_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", artifact_id):
        raise ValueError("seed Artifact ID is invalid")
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256):
        raise ValueError("seed Artifact SHA-256 must be explicit")
    if not isinstance(project_run_id, str) or not project_run_id.strip():
        raise ValueError("seed Artifact resolution requires an explicit Project Run owner")

    root = Path(project_root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError(root)
    if data_analysis_api is None:
        integration = build_data_analysis_integration(
            root, root,
            source_root=data_analysis_source_root,
            data_analysis_project_root=root,
        )
        data_analysis_api = integration["data_analysis_api"]
    info_getter = getattr(data_analysis_api, "integration_info", None)
    resolver = getattr(data_analysis_api, "resolve_artifact_path", None)
    if not callable(info_getter) or not callable(resolver):
        raise DataAnalysisIntegrationUnavailable(
            "the supplied object is not the pinned Data_analysis Artifact API"
        )
    info = info_getter()
    if not isinstance(info, Mapping) or info.get("api_commit") != EXPECTED_DATA_ANALYSIS_COMMIT:
        raise DataAnalysisIntegrationUnavailable(
            "Data_analysis Artifact API revision does not match the pinned PR #11 commit"
        )

    # Always resolve by the registered Artifact ID first; never trust seed_template.path.
    resolved = Path(resolver(str(root), artifact_id)).resolve(strict=True)
    if not resolved.is_file() or not resolved.is_relative_to(root):
        raise ValueError("Data_analysis resolver returned a non-file or a path outside its project root")

    record_path = root / "registry" / "artifacts" / f"{artifact_id}.json"
    current = root
    for part in record_path.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Data_analysis Artifact record path contains a symlink")
    if not record_path.is_file():
        raise FileNotFoundError(f"Data_analysis Artifact record is missing for {artifact_id}")
    record = json.loads(record_path.read_text(encoding="utf-8"))
    if not isinstance(record, Mapping) or record.get("artifact_id") != artifact_id:
        raise ValueError("Data_analysis Artifact record identity does not match the requested ID")

    stored_relative = record.get("stored_relative_path") or record.get("relative_path")
    if not isinstance(stored_relative, str) or not stored_relative or "\\" in stored_relative:
        raise ValueError("Data_analysis Artifact has no safe stored relative path")
    relative = PurePosixPath(stored_relative)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError("Data_analysis Artifact stored path is unsafe")
    recorded_path = root.joinpath(*relative.parts)
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Data_analysis Artifact file path contains a symlink")
    recorded_path = recorded_path.resolve(strict=True)
    if recorded_path != resolved or not recorded_path.is_relative_to(root):
        raise ValueError("Data_analysis resolver path differs from the registered Artifact path")

    registered_sha = record.get("sha256")
    if not isinstance(registered_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", registered_sha):
        raise ValueError("Data_analysis Artifact record contains an invalid SHA-256")
    if registered_sha.lower() != expected_sha256.lower():
        raise ValueError("caller seed Artifact SHA-256 differs from the registered Artifact")
    size_bytes = record.get("size_bytes")
    if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes < 0:
        raise ValueError("Data_analysis Artifact record has no valid size_bytes")
    stat = resolved.stat()
    if stat.st_size != size_bytes:
        raise ValueError("Data_analysis Artifact size_bytes does not match the resolved file")

    digest = hashlib.sha256()
    with resolved.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    actual_sha = digest.hexdigest()
    if actual_sha.lower() != registered_sha.lower():
        raise ValueError("resolved Data_analysis Artifact bytes fail SHA-256 verification")

    format_id = record.get("format_id")
    if format_id != expected_format_id:
        raise ValueError(
            f"seed Artifact format_id must be {expected_format_id!r}; received {format_id!r}"
        )
    provenance = record.get("provenance")
    if not isinstance(provenance, Mapping):
        raise ValueError("Data_analysis Artifact is missing caller provenance")
    if provenance.get("artifact_role") != expected_role:
        raise ValueError(
            f"seed Artifact role must be {expected_role!r}; received {provenance.get('artifact_role')!r}"
        )
    if provenance.get("project_run_id") != project_run_id:
        raise ValueError("seed Artifact Project Run owner does not match the current ModelRecipe")

    return {
        "path": str(resolved),
        "sha256": actual_sha,
        "artifact_id": artifact_id,
        "artifact_sha256": actual_sha,
        "size_bytes": size_bytes,
        "format_id": format_id,
        "artifact_role": expected_role,
        "project_run_id": project_run_id,
        "object_type": "DataAnalysisArtifact",
    }


def plugin_capability_status(route: Mapping[str, Any]) -> str:
    status = str(route.get("status") or "").upper()
    if status in {"UNSUPPORTED", "NOT_SUPPORTED", "NOT_INTEGRATED"}:
        return "UNSUPPORTED"
    if status in {"PLANNABLE_ONLY", "AVAILABLE_FOR_PLANNING"}:
        return "PLANNABLE_ONLY"
    if status in {"SUPPORTED", "AVAILABLE", "READY", "INTEGRATED"}:
        return "READY"
    return "UNSUPPORTED"



class ModelPluginRegistry:
    """Single runtime registry facade for the existing Agent C structure plugins."""

    def route(self, model_type: str) -> dict:
        return structure_route(model_type)

    def invoke(self, operation: str, arguments: Mapping[str, Any],
               output_dir: str | Path | None = None) -> dict:
        return run_structure_plugin(operation, arguments, output_dir)


MODEL_PLUGIN_REGISTRY = ModelPluginRegistry()
