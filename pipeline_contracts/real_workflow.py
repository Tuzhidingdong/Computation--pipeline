"""Real CP2K workflow bridge: CST builder → Skill HPC → Data_analysis Artifact/Evidence."""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
import sys
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping, Sequence

from .hpc_callable import (
    BackendCallableHpcAdapter, BackendCallableBlocked, BackendCallableError,
    BackendCallableUnavailable, BackendSubmissionUnknown, file_uri_to_path,
)
from .models import (
    AnalysisRequest, ArtifactRef, CSTTaskRequest, HpcTaskManifest, TaskStatus,
)
from .real_adapters import RealCSTAdapter, RealDataAnalysisAdapter, load_data_analysis_api
from .runtime_config import load_runtime_config, validate_runtime_for_backend
from .workflow import ExecutionResult
from .prepared_input import validate_prepared_input_handoff
from .collection_and_parser_adapter import (
    extract_standardized_cp2k_summary,
    plan_output_collection,
)


class RealWorkflowUnavailable(RuntimeError):
    pass


_REAL_CP2K_EXECUTOR_REGISTRY: dict[str, dict[str, Any]] = {
    "cp2k.geo_opt": {
        "run_type": "GEO_OPT",
        "collection_type": "GEO_OPT",
        "structure_read_index": 0,
        "required_output_roles": ("optimized_structure",),
        "requires_geometry_optimization_completion": True,
        "builder_supported": True,
    },
    "cp2k.energy": {
        "run_type": "ENERGY",
        "collection_type": "ENERGY",
        "structure_read_index": -1,
        "required_output_roles": (),
        "requires_geometry_optimization_completion": False,
        "builder_supported": True,
    },
    "cp2k.vibrational_analysis": {
        "run_type": "VIBRATIONAL_ANALYSIS",
        # VIBRATIONAL_ANALYSIS has no geometry-optimization trajectory:
        # reuse ENERGY's bounded single-point collection policy, while requiring
        # and registering the dedicated frequency log as a separate output.
        "collection_type": "ENERGY",
        "structure_read_index": None,
        "required_output_roles": ("vibrational_analysis",),
        "requires_geometry_optimization_completion": False,
        "builder_supported": False,
    },
}


def _real_cp2k_executor_spec(operation: Any) -> dict[str, Any]:
    if not isinstance(operation, str) or operation not in _REAL_CP2K_EXECUTOR_REGISTRY:
        raise BackendCallableBlocked(
            f"no real CP2K executor is registered for {operation!r}"
        )
    return dict(_REAL_CP2K_EXECUTOR_REGISTRY[operation])


def _add_source_root(path: str | None) -> None:
    if not path:
        return
    root = Path(path).expanduser().resolve(strict=True)
    candidates = [root, root / "src"]
    for candidate in candidates:
        if candidate.is_dir() and str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_structure_custody_json(
    custody_root: str | Path,
    relative_path: str,
    *,
    digest_field: str,
    expected_digest: str,
    label: str,
) -> dict[str, Any]:
    """Read one immutable StructureArtifact envelope without following symlinks or path escapes."""
    supplied_root = Path(custody_root).expanduser()
    if supplied_root.is_symlink():
        raise RealWorkflowUnavailable(f"USER_SUPPLIED {label} custody root must not be a symlink")
    try:
        root = supplied_root.resolve(strict=True)
    except OSError as exc:
        raise RealWorkflowUnavailable(f"USER_SUPPLIED {label} custody root is unavailable") from exc
    if not root.is_dir() or not isinstance(relative_path, str) or not relative_path or "\\" in relative_path:
        raise RealWorkflowUnavailable(f"USER_SUPPLIED {label} custody reference is invalid")
    pure = PurePosixPath(relative_path)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise RealWorkflowUnavailable(f"USER_SUPPLIED {label} custody path contains unsafe components")
    current = root
    for part in pure.parts:
        current = current / part
        if current.is_symlink():
            raise RealWorkflowUnavailable(f"USER_SUPPLIED {label} custody path traverses a symlink")
    try:
        resolved = current.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise RealWorkflowUnavailable(f"USER_SUPPLIED {label} custody file is missing or escapes its root") from exc
    if not resolved.is_file():
        raise RealWorkflowUnavailable(f"USER_SUPPLIED {label} custody reference is not a regular file")
    try:
        value = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RealWorkflowUnavailable(f"USER_SUPPLIED {label} custody JSON is invalid") from exc
    if not isinstance(value, dict) or value.get(digest_field) != expected_digest:
        raise RealWorkflowUnavailable(f"USER_SUPPLIED {label} custody digest reference is stale or inconsistent")
    return value


def _file_uri_path(uri: str) -> Path:
    try:
        return file_uri_to_path(uri)
    except BackendCallableError as exc:
        raise RealWorkflowUnavailable(
            "expected a valid local file URI from the HPC staging adapter"
        ) from exc


def _atomic_new_file(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise RealWorkflowUnavailable(f"refusing a symlink output directory: {path.parent}")
    temp = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temp.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, path)
    except Exception:
        temp.unlink(missing_ok=True)
        raise
    else:
        temp.unlink(missing_ok=True)


def _source_class_for_structure(suffix: str) -> str:
    return "author_processed" if suffix.lower() in {".xyz", ".cif", ".pdb", ".mol", ".vasp", ".poscar"} else "other"


class RealCP2KWorkflowAdapter:
    """One-process coordinator over existing upstream Python APIs and HPC Skill commands."""

    execution_mode = "real"

    def __init__(
        self,
        plan: Any,
        project_root: str | Path,
        runtime_config: Mapping[str, Any] | str | Path,
        *,
        cst_adapter: Any | None = None,
        data_analysis_adapter: Any | None = None,
        hpc_backend: Any | None = None,
        command_runner: Any | None = None,
        data_analysis_api: Any | None = None,
    ):
        self.plan = plan
        self.project_root = Path(project_root).expanduser().resolve()
        if isinstance(runtime_config, (str, Path)):
            self.runtime = load_runtime_config(runtime_config)
        else:
            self.runtime = dict(runtime_config)
        data_cfg = dict(self.runtime.get("data_analysis") or {})
        configured_root = Path(data_cfg.get("project_root") or self.project_root).expanduser().resolve()
        if configured_root != self.project_root:
            raise RealWorkflowUnavailable(
                "CLI project_root must match data_analysis.project_root in runtime.local.json"
            )
        self.da_project_root = configured_root
        self.active_project_root = Path(
            self.runtime.get("active_project_root") or self.project_root
        ).expanduser().resolve()
        _add_source_root(data_cfg.get("source_root"))
        _add_source_root((self.runtime.get("chem_scitoolkit") or {}).get("source_root"))

        if data_analysis_api is not None:
            self.da_api = data_analysis_api
        else:
            try:
                self.da_api = load_data_analysis_api()
            except Exception as exc:
                raise RealWorkflowUnavailable(f"Data_analysis API unavailable: {exc}") from exc
        self.register_inputs = getattr(self.da_api, "register_inputs", None)
        if not callable(self.register_inputs):
            raise RealWorkflowUnavailable(
                "Data_analysis API does not expose data_analysis.register.register_inputs()"
            )
        self.cst = cst_adapter or RealCSTAdapter()
        self.da = data_analysis_adapter or RealDataAnalysisAdapter(self.da_project_root, api=self.da_api)
        self.backend_id = str(self.plan.execution.get("backend") or "")
        profile_ref = self.plan.execution.get("resources", {}).get("profile")
        if not profile_ref:
            raise RealWorkflowUnavailable("CalculationPlan execution.resources.profile is required")
        try:
            self.backend_config, self.resources = validate_runtime_for_backend(
                self.runtime, self.backend_id, str(profile_ref)
            )
        except Exception as exc:
            raise RealWorkflowUnavailable(str(exc)) from exc
        method_cfg = dict(self.plan.method)
        local_basis = (self.runtime.get("input_files") or {}).get("basis")
        local_potential = (self.runtime.get("input_files") or {}).get("potential")
        if not local_basis or not local_potential:
            raise RealWorkflowUnavailable(
                "Real CP2K preflight requires both local input_files.basis and input_files.potential. "
                "The selected files are staged to HPC and also provide the local cp2klint lookup directory."
            )
        basis_input = Path(str(local_basis)).expanduser()
        potential_input = Path(str(local_potential)).expanduser()
        if basis_input.is_symlink() or potential_input.is_symlink():
            raise RealWorkflowUnavailable("basis/pseudopotential runtime files must not be symlinks")
        basis_path = basis_input.resolve(strict=True)
        potential_path = potential_input.resolve(strict=True)
        if basis_path.name != str(method_cfg["basis_file_name"]):
            raise RealWorkflowUnavailable("local basis file basename must equal method.basis_file_name")
        if potential_path.name != str(method_cfg["potential_file_name"]):
            raise RealWorkflowUnavailable("local pseudopotential basename must equal method.potential_file_name")
        if not basis_path.is_file() or not potential_path.is_file():
            raise RealWorkflowUnavailable("configured basis/pseudopotential inputs must be regular files")
        if basis_path.parent != potential_path.parent:
            raise RealWorkflowUnavailable("basis and pseudopotential files must be in the same local directory for cp2klint")
        # Backend-specific resource policy, credentials and environment remain
        # inside the selected backend. Pipeline keeps only the profile identifier.
        if hpc_backend is not None:
            # Injection exists only for deterministic contract tests. Production
            # always invokes the selected backend's configured native local command.
            self.hpc = hpc_backend
        else:
            self.hpc = BackendCallableHpcAdapter(
                self.backend_id, self.backend_config,
                project_root=self.active_project_root,
                command_runner=command_runner,
            )
        self._prepared: dict[str, dict[str, Any]] = {}
        self.initial_structure_ref: ArtifactRef | None = None
        self._run_context: dict[str, dict[str, Any]] = {}
        self._preflight_error: str | None = None

    def preflight(self, task: Mapping[str, Any]) -> Mapping[str, Any]:
        try:
            executor_spec = _real_cp2k_executor_spec(task.get("operation"))
            prepared_mode = bool(getattr(self, "_prepared_execution", False))
            if not executor_spec["builder_supported"] and not prepared_mode:
                raise BackendCallableBlocked(
                    f"{task.get('operation')!r} requires a registered prepared CP2K input handoff"
                )
            if not self.project_root.is_dir():
                raise RealWorkflowUnavailable(f"Data_analysis project root does not exist: {self.project_root}")
            if not self.active_project_root.is_dir():
                raise RealWorkflowUnavailable(
                    f"Active local HPC project root does not exist: {self.active_project_root}"
                )
            # Validate exact public upstream callables without creating Artifacts or submitting jobs.
            builder_cls, workflows, _style = self.cst._load_components()
            if not prepared_mode and not callable(getattr(builder_cls, "build_finite_system", None)):
                raise RealWorkflowUnavailable("chem-scitoolkit CP2KInputBuilder.build_finite_system is unavailable")
            try:
                import ase  # noqa: F401
            except ImportError as exc:
                raise RealWorkflowUnavailable("ASE is required to read structure/optimized-geometry files") from exc
            if not prepared_mode and isinstance(self.cst, RealCSTAdapter) and shutil.which("cp2klint") is None:
                raise RealWorkflowUnavailable(
                    "chem-scitoolkit input validation requires cp2k-input-tools executable 'cp2klint' on local PATH"
                )
            for function_name in ("validate_cp2k_input", "validate_cp2k_output"):
                if not callable(getattr(workflows, function_name, None)):
                    raise RealWorkflowUnavailable(f"chem-scitoolkit missing callable {function_name}")
            reader_id = str(self.plan.analysis.get("reader_id") or "cp2k-output-tools")
            readers = self.da_api.list_dft_readers("cp2k_output")
            selected_readers = [
                item for item in readers
                if item.get("reader_id") == reader_id and item.get("format_id") == "cp2k_output"
            ]
            if not selected_readers:
                raise RealWorkflowUnavailable(
                    f"Data_analysis has no registered {reader_id!r} reader for cp2k_output"
                )
            if not selected_readers[0].get("available"):
                raise RealWorkflowUnavailable(
                    "Data_analysis CP2K output reader is unavailable: " +
                    str(selected_readers[0].get("availability_reason") or reader_id)
                )
            required_operations = {"dft.artifact.read", "dft.normalized_result.package"}
            listed_operations = {
                str(item.get("operation_id"))
                for item in self.da_api.list_dft_operations()
                if isinstance(item, Mapping)
            }
            missing_operations = required_operations - listed_operations
            if missing_operations:
                raise RealWorkflowUnavailable(
                    "Data_analysis DFT operation registry is missing: " + ", ".join(sorted(missing_operations))
                )
            for operation_id in sorted(required_operations):
                descriptor = self.da_api.get_dft_operation(operation_id)
                if not isinstance(descriptor, Mapping) or descriptor.get("status") != "implemented":
                    raise RealWorkflowUnavailable(
                        f"Data_analysis DFT operation {operation_id!r} is not implemented"
                    )
            structure_cfg = dict(self.plan.structure)
            if structure_cfg.get("artifact_id"):
                self.da.resolve_artifact_path(ArtifactRef(artifact_id=str(structure_cfg["artifact_id"])))
            else:
                raw_input = Path(str(structure_cfg.get("path") or "")).expanduser()
                local_input = raw_input if raw_input.is_absolute() else self.project_root / raw_input
                if local_input.is_symlink() or not local_input.is_file():
                    raise RealWorkflowUnavailable(f"structure input is unavailable or symlinked: {local_input}")
            hpc = self.hpc.preflight()
            if not hpc.ready:
                detail = "; ".join(x.message for x in hpc.diagnostics) or "HPC read-only preflight did not pass"
                raise RealWorkflowUnavailable(detail)
            return {
                "ready": True, "backend": self.backend_id, "execution_mode": "real",
                "capabilities": list(hpc.capabilities),
                "structure_reference": structure_cfg.get("artifact_id") or str(structure_cfg.get("path")),
            }
        except BackendCallableBlocked as exc:
            self._preflight_error = str(exc)
            return {"ready": False, "status": "BLOCKED", "reason": str(exc)}
        except Exception as exc:
            self._preflight_error = str(exc)
            return {"ready": False, "status": "UNAVAILABLE", "reason": str(exc)}

    def resolve_plan_input(self) -> Mapping[str, Any]:
        """Register/resolve the source structure before DAG identity is finalized."""
        self.initial_structure_ref = self._register_structure()
        return {
            "artifact_id": self.initial_structure_ref.artifact_id,
            "sha256": self.initial_structure_ref.sha256,
            "format_id": self.initial_structure_ref.format_id,
            "uri": self.initial_structure_ref.uri,
        }

    def _register_structure(self) -> ArtifactRef:
        if self.initial_structure_ref is not None:
            return self.initial_structure_ref
        structure = dict(self.plan.structure)
        if structure.get("artifact_id"):
            artifact_id = str(structure["artifact_id"])
            path = Path(self.da.resolve_artifact_path(ArtifactRef(artifact_id=artifact_id)))
            digest = _sha(path)
            self.initial_structure_ref = ArtifactRef(
                artifact_id=artifact_id, sha256=digest,
                format_id=structure.get("format"), uri=path.as_uri(),
                source_system="Data_analysis",
            )
            return self.initial_structure_ref
        raw_path = structure.get("path")
        if not raw_path:
            raise RealWorkflowUnavailable("CalculationPlan structure.path or structure.artifact_id is required")
        supplied_path = Path(str(raw_path)).expanduser()
        if not supplied_path.is_absolute():
            supplied_path = self.project_root / supplied_path
        if supplied_path.is_symlink():
            raise RealWorkflowUnavailable(f"structure input must not be a symlink: {supplied_path}")
        source = supplied_path.resolve(strict=True)
        if not source.is_file():
            raise RealWorkflowUnavailable(f"structure input is not a regular file: {source}")
        managed_originals = (self.da_project_root / "data" / "original_received").resolve()
        try:
            source.relative_to(managed_originals)
        except ValueError:
            pass
        else:
            raise RealWorkflowUnavailable(
                "structure path is already inside Data_analysis original_received. "
                "Because the public Data_analysis API has no path/hash-to-Artifact lookup, "
                "supply its registered Artifact ID in structure.artifact_id to avoid duplicate intake."
            )
        # Public Data_analysis does not expose lookup-by-path/hash. Register the
        # incoming file through its supported intake API and use the returned ID.
        receipt = self.register_inputs(
            str(self.da_project_root), str(source),
            source_class=_source_class_for_structure(source.suffix),
            received_from="Computation--pipeline CalculationPlan input",
        )
        if not isinstance(receipt, Mapping) or receipt.get("failures"):
            raise RealWorkflowUnavailable(
                "Data_analysis register_inputs() failed: " +
                json.dumps(receipt, ensure_ascii=False, default=str)[:1200]
            )
        ids = list(receipt.get("artifact_ids") or [])
        if len(ids) != 1:
            raise RealWorkflowUnavailable(
                f"expected one structure Artifact from register_inputs(), received {len(ids)}"
            )
        artifact_id = str(ids[0])
        resolved = Path(self.da.resolve_artifact_path(ArtifactRef(artifact_id=artifact_id)))
        digest = _sha(resolved)
        self.initial_structure_ref = ArtifactRef(
            artifact_id=artifact_id, sha256=digest,
            format_id=structure.get("format"), uri=resolved.as_uri(),
            source_system="Data_analysis",
        )
        return self.initial_structure_ref

    def _artifact_from_task_input(self, value: Mapping[str, Any]) -> ArtifactRef:
        artifact_id = str(value.get("artifact_id") or "")
        expected_sha = str(value.get("sha256") or "")
        if not artifact_id or not expected_sha:
            raise RealWorkflowUnavailable("real task input must carry a registered Artifact ID and SHA256")
        reference = ArtifactRef(
            artifact_id=artifact_id, sha256=expected_sha,
            format_id=value.get("format_id"), source_system="Data_analysis",
        )
        resolved = Path(self.da.resolve_artifact_path(reference)).expanduser().resolve(strict=True)
        actual = _sha(resolved)
        if actual.lower() != expected_sha.lower():
            raise RealWorkflowUnavailable(f"Artifact {artifact_id} changed after plan compilation; SHA256 mismatch")
        return ArtifactRef(
            artifact_id=artifact_id, sha256=actual, format_id=value.get("format_id"),
            uri=resolved.as_uri(), source_system="Data_analysis",
        )

    def _read_structure(self, artifact: ArtifactRef, *, read_index: int | str = 0) -> tuple[list[tuple[str, float, float, float]], dict[str, float]]:
        path = Path(self.da.resolve_artifact_path(artifact))
        try:
            from ase.io import read
        except ImportError as exc:
            raise RealWorkflowUnavailable(
                "ASE is required to read the supplied structure file; install the already-approved ASE dependency"
            ) from exc
        atoms = read(str(path), index=read_index)
        symbols = list(atoms.get_chemical_symbols())
        positions = atoms.get_positions()
        structure_cfg = dict(self.plan.structure)
        method = dict(self.plan.method)
        kind_labels = structure_cfg.get("kind_labels")
        if kind_labels is not None and len(kind_labels) != len(symbols):
            raise RealWorkflowUnavailable("structure.kind_labels length must equal the number of atoms")
        coords = [
            (str(kind_labels[i]) if kind_labels is not None else symbol,
             float(pos[0]), float(pos[1]), float(pos[2]))
            for i, (symbol, pos) in enumerate(zip(symbols, positions))
        ]
        supplied_cell = structure_cfg.get("cell") or {}
        cell_array = atoms.cell.array
        lengths = [float(x) for x in atoms.cell.lengths()]
        angles = [float(x) for x in atoms.cell.angles()]
        cell = {
            "a": float(supplied_cell.get("a", lengths[0])),
            "b": float(supplied_cell.get("b", lengths[1])),
            "c": float(supplied_cell.get("c", lengths[2])),
            "alpha": float(supplied_cell.get("alpha", angles[0])),
            "beta": float(supplied_cell.get("beta", angles[1])),
            "gamma": float(supplied_cell.get("gamma", angles[2])),
        }
        if any(not value or value <= 0 for key, value in cell.items() if key in {"a", "b", "c"}):
            raise RealWorkflowUnavailable(
                "finite CP2K builder needs explicit positive structure.cell a/b/c when the source has no cell"
            )
        kind_defs = method.get("kind_definitions")
        if not isinstance(kind_defs, Mapping):
            raise RealWorkflowUnavailable("method.kind_definitions is required; no basis/pseudopotential is guessed")
        missing = sorted({label for label, *_ in coords}.difference(kind_defs))
        if missing:
            raise RealWorkflowUnavailable("no explicit CP2K KIND definitions for: " + ", ".join(missing))
        return coords, cell

    def _stage_spec(self, task: Mapping[str, Any]) -> dict[str, Any]:
        stage_id = str(task.get("stage_id") or task["operation"].replace(".", "-"))
        stage = next((x for x in self.plan.calculations if str(x.get("id")) == stage_id), None)
        if stage is None:
            raise RealWorkflowUnavailable(f"CalculationPlan has no stage declaration {stage_id!r}")
        return dict(stage)

    def _prepare_task(self, task: Mapping[str, Any], runtime_state: Mapping[str, Any] | None) -> dict[str, Any]:
        executor_spec = _real_cp2k_executor_spec(task.get("operation"))
        if runtime_state and runtime_state.get("prepared_input_handoff"):
            return self._prepare_prepared_task(task, runtime_state)
        if not executor_spec["builder_supported"]:
            raise BackendCallableBlocked(
                f"{task.get('operation')!r} requires a registered prepared CP2K input handoff"
            )
        cached = self._prepared.get(str(task["task_id"]))
        if cached:
            return cached
        if runtime_state and runtime_state.get("registered_input_artifacts"):
            cached = dict(runtime_state)
            self._prepared[str(task["task_id"])] = cached
            return cached

        stage = self._stage_spec(task)
        input_descriptor = dict(task.get("input") or {})
        if input_descriptor.get("artifact_id"):
            structure = self._artifact_from_task_input(input_descriptor)
            if task["operation"] == "cp2k.geo_opt":
                self.initial_structure_ref = structure
        else:
            structure = self._register_structure()
        structure_path = Path(self.da.resolve_artifact_path(structure))
        atoms, cell = self._read_structure(
            structure, read_index=int(executor_spec["structure_read_index"])
        )
        method = dict(self.plan.method)
        kind_defs = dict(method["kind_definitions"])
        stage_type = str(executor_spec["run_type"])
        builder_parameters = {
            "atoms": atoms,
            "cell": cell,
            "kind_definitions": kind_defs,
            "total_charge": int(method["charge"]),
            "multiplicity": int(method["multiplicity"]),
            "uks": method.get("uks"),
            "cell_periodicity": str(method["cell_periodicity"]),
            "poisson_periodicity": str(method["poisson_periodicity"]),
            "poisson_solver": str(method.get("poisson_solver", "MT")),
            "center_coordinates": bool(method.get("center_coordinates", False)),
            "basis_file_name": str(method["basis_file_name"]),
            "potential_file_name": str(method["potential_file_name"]),
            "xc_functional": str(method["xc"]),
            "dispersion_model": method.get("dispersion_model"),
            "dispersion_reference_functional": method.get("dispersion_reference_functional"),
            "dispersion_parameter_file": method.get("dispersion_parameter_file"),
            "cutoff_ry": float(method["cutoff_ry"]),
            "rel_cutoff_ry": float(method.get("rel_cutoff_ry", 50)),
            "run_type": stage_type,
            "scf_method": str(method["scf"]["method"]),
            "eps_scf": float(method["scf"]["eps_scf"]),
            "max_scf": int(method["scf"]["max_scf"]),
            "smearing": method.get("smearing"),
            "added_mos": method.get("added_mos"),
            "mixing": method.get("mixing"),
            "print_sections": list(stage.get("print_sections") or []),
        }
        cst = self.cst.execute(CSTTaskRequest(
            task_id=str(task["task_id"]) + "-build",
            operation="cp2k.build_finite_system",
            input_artifacts=(structure,),
            task_config={"builder_options": {
                "project_name": "calc",
                "run_type": stage_type, "functional": str(method["xc"]),
                "cutoff_ry": int(method["cutoff_ry"]), "rel_cutoff_ry": int(method.get("rel_cutoff_ry", 50)),
                "periodic": str(method["cell_periodicity"]),
            }, "arguments": builder_parameters},
        ))
        if cst.status != TaskStatus.SUCCEEDED or not cst.structured_result.get("input_text"):
            raise RealWorkflowUnavailable(
                "RealCSTAdapter could not build CP2K input: " +
                str(cst.error or cst.structured_result.get("adapter_error_code") or cst.status.value)
            )
        input_text = str(cst.structured_result["input_text"])
        if task["operation"] == "cp2k.geo_opt":
            # Insert only a declared output request inside the existing MOTION
            # section; do not create a duplicate top-level MOTION section.
            marker = "&END MOTION"
            position = input_text.upper().rfind(marker)
            if position < 0:
                raise RealWorkflowUnavailable("CST GEO_OPT builder output has no closing &END MOTION")
            trajectory_print = """  &PRINT
    &TRAJECTORY
      FORMAT XYZ
      FILENAME = optimized_structure.xyz
      &EACH
        GEO_OPT 1
      &END EACH
    &END TRAJECTORY
  &END PRINT
"""
            input_text = input_text[:position] + trajectory_print + input_text[position:]
        # A distinct Data_analysis derived file is required for every DAG node.
        # The remote HPC filename remains the generic "input.inp"; only the
        # private local Artifact source path carries the opaque task identity.
        input_name = "input.inp"
        derived_dir = self.da_project_root / "data" / "derived"
        local_derived_name = f"input-{str(task['task_id'])}-{uuid.uuid4().hex[:8]}.inp"
        input_path = derived_dir / local_derived_name
        _atomic_new_file(input_path, input_text.encode("utf-8"))
        api = self.da_api
        derived_input = api.register_derived_artifact(
            str(self.da_project_root), str(input_path),
            source_artifact_ids=[structure.artifact_id],
            format_id="cp2k_input",
            provenance={
                "pipeline_task_id": str(task["task_id"]),
                "operation": str(task["operation"]),
                "method": method,
                "builder": "chem-scitoolkit.CP2KInputBuilder.build_finite_system",
            },
        )
        if not isinstance(derived_input, Mapping) or not derived_input.get("artifact_id") or not derived_input.get("sha256"):
            raise RealWorkflowUnavailable("Data_analysis register_derived_artifact did not return input Artifact ID/SHA256")
        derived_input_ref = ArtifactRef(
            artifact_id=str(derived_input["artifact_id"]), sha256=str(derived_input["sha256"]),
            format_id="cp2k_input", uri=input_path.resolve().as_uri(), source_system="Data_analysis",
        )
        resolved_input = Path(self.da.resolve_artifact_path(derived_input_ref))
        if _sha(resolved_input).lower() != derived_input_ref.sha256.lower():
            raise RealWorkflowUnavailable("registered CP2K input failed Data_analysis SHA256 verification")

        runtime_files = dict(self.runtime.get("input_files") or {})
        input_check = self.cst.execute(CSTTaskRequest(
            task_id=str(task["task_id"]) + "-input-qc",
            operation="cp2k.validate_input",
            input_artifacts=(derived_input_ref,),
            parameters={"base_dir": str(Path(str(runtime_files["basis"])).expanduser().resolve().parent)},
        ))
        if input_check.status != TaskStatus.SUCCEEDED or input_check.structured_result.get("status") != "passed":
            raise RealWorkflowUnavailable(
                "CP2K input lint failed or unavailable: " +
                str(input_check.error or input_check.structured_result)
            )

        staged = [
            {"path": str(resolved_input), "name": input_name, "role": "primary_input"},
        ]
        for key in ("basis", "potential"):
            supplied = runtime_files.get(key)
            if supplied:
                dependency_path = Path(str(supplied)).expanduser().resolve(strict=True)
                staged.append({
                    "path": str(dependency_path),
                    "name": dependency_path.name,
                    "role": key,
                })
        output_files = dict(stage.get("output_files") or {})
        requested_outputs = list(output_files) or ["cp2k_output"]
        if "cp2k_output" not in requested_outputs:
            requested_outputs.insert(0, "cp2k_output")
        for required_role in executor_spec["required_output_roles"]:
            if required_role not in requested_outputs:
                requested_outputs.append(required_role)
        input_refs = (structure, derived_input_ref)
        data = {
            "structure_artifact_id": structure.artifact_id,
            "structure_sha256": structure.sha256,
            "cp2k_input_artifact_id": derived_input_ref.artifact_id,
            "cp2k_input_sha256": derived_input_ref.sha256,
            "registered_input_artifacts": [
                {
                    "artifact_id": ref.artifact_id,
                    "sha256": ref.sha256,
                    "uri": ref.uri,
                    "format_id": ref.format_id,
                    "staged_name": input_name if ref.artifact_id == derived_input_ref.artifact_id else None,
                }
                for ref in input_refs
            ],
            "local_files": staged,
            "requested_outputs": requested_outputs,
            "input_filename": input_name,
            "calculation_operation": str(task["operation"]),
            "resource_profile": str(self.plan.execution.get("resources", {}).get("profile") or ""),
            "resources": {"backend_id": self.backend_id, "profile": str(self.plan.execution.get("resources", {}).get("profile") or "")},
            "run_type": stage_type,
            "pipeline_reference": dict((runtime_state or {}).get("pipeline_reference") or {}),
            "authorization": dict((runtime_state or {}).get("authorization") or {}),
        }
        self._prepared[str(task["task_id"])] = data
        return data

    def _verify_prepared_input_handoff(self, task: Mapping[str, Any], value: Mapping[str, Any]) -> dict[str, Any]:
        """Re-resolve the exact input and approved parent through Data_analysis before staging."""
        from .prepared_input import canonical_json_sha256

        _real_cp2k_executor_spec(task.get("operation"))
        handoff = validate_prepared_input_handoff(value)
        if str(task.get("task_id")) != handoff["task_id"] or str(task.get("stage_id")) != handoff["stage_id"]:
            raise RealWorkflowUnavailable("prepared input handoff task/stage identity mismatch")
        if handoff["plan_id"] != str(self.plan.plan_id) or handoff["plan_sha256"] != str(self.plan.sha256):
            raise RealWorkflowUnavailable("prepared input handoff CalculationPlan identity/SHA mismatch")
        supplied_plan_path = Path(handoff["plan_path"]).expanduser()
        if supplied_plan_path.is_symlink():
            raise RealWorkflowUnavailable("frozen CalculationPlan path must not be a symlink")
        plan_path = supplied_plan_path.resolve(strict=True)
        if not plan_path.is_file() or _sha(plan_path).lower() != handoff["plan_file_sha256"]:
            raise RealWorkflowUnavailable("frozen CalculationPlan file SHA-256 mismatch")
        if str(handoff["data_analysis_project_root"]) != str(self.da_project_root):
            raise RealWorkflowUnavailable("prepared input handoff Data_analysis project root mismatch")
        profile_ref = str(self.plan.execution.get("resources", {}).get("profile") or "")
        if handoff["backend_id"] != self.backend_id or handoff["resource_profile"] != profile_ref:
            raise RealWorkflowUnavailable("prepared input handoff backend/resource profile mismatch")
        if canonical_json_sha256(self.resources) != handoff["resource_profile_sha256"]:
            raise RealWorkflowUnavailable("configured resource profile contents changed after handoff creation")
        if handoff.get("input_linter_result", {}).get("status") != "passed":
            raise RealWorkflowUnavailable("prepared CP2K input lacks a passing pinned CST parser/linter result")

        structure_ref = ArtifactRef(
            artifact_id=handoff["structure_artifact_id"],
            sha256=handoff["structure_sha256"],
            source_system="Data_analysis",
        )
        input_ref = ArtifactRef(
            artifact_id=handoff["input_artifact_id"],
            sha256=handoff["input_sha256"],
            format_id="cp2k_input",
            source_system="Data_analysis",
        )
        structure_path = Path(self.da.resolve_artifact_path(structure_ref)).resolve(strict=True)
        input_path = Path(self.da.resolve_artifact_path(input_ref)).resolve(strict=True)
        if not structure_path.is_file() or _sha(structure_path).lower() != handoff["structure_sha256"]:
            raise RealWorkflowUnavailable("approved structure Artifact failed official resolver/SHA verification")
        if not input_path.is_file() or _sha(input_path).lower() != handoff["input_sha256"]:
            raise RealWorkflowUnavailable("prepared CP2K input Artifact failed official resolver/SHA verification")
        recorded_input_path = Path(handoff["input_resolved_path"]).expanduser().resolve(strict=True)
        if recorded_input_path != input_path:
            raise RealWorkflowUnavailable("Data_analysis resolver path differs from the recorded prepared input path")

        runtime_files = dict(self.runtime.get("input_files") or {})
        method = dict(self.plan.method)
        verified_dependencies = []
        for role, plan_name_key in (("basis", "basis_file_name"), ("potential", "potential_file_name")):
            supplied = runtime_files.get(role)
            if not supplied:
                raise RealWorkflowUnavailable(f"runtime input_files.{role} is required for prepared execution")
            candidate = Path(str(supplied)).expanduser()
            if candidate.is_symlink():
                raise RealWorkflowUnavailable(f"{role} dependency must not be a symlink")
            dependency_path = candidate.resolve(strict=True)
            if not dependency_path.is_file():
                raise RealWorkflowUnavailable(f"{role} dependency is not a regular file")
            expected_name = str(method[plan_name_key])
            if dependency_path.name != expected_name:
                raise RealWorkflowUnavailable(f"{role} dependency basename differs from the frozen CalculationPlan")
            dependency = next(item for item in handoff["dependencies"] if item["role"] == role)
            if (
                Path(dependency["path"]).expanduser().resolve(strict=True) != dependency_path
                or dependency["basename"] != dependency_path.name
                or dependency["size_bytes"] != dependency_path.stat().st_size
                or _sha(dependency_path).lower() != dependency["sha256"]
            ):
                raise RealWorkflowUnavailable(f"{role} dependency path/size/SHA differs from the prepared handoff")
            verified_dependencies.append({"role": role, "path": dependency_path, "name": dependency_path.name})

        return {
            "handoff": handoff,
            "structure_ref": structure_ref,
            "input_ref": input_ref,
            "structure_path": structure_path,
            "input_path": input_path,
            "dependencies": verified_dependencies,
        }

    def preflight_prepared(
        self, task: Mapping[str, Any], handoff: Mapping[str, Any], *, hpc_preflight: bool = True,
    ) -> Mapping[str, Any]:
        """Read-only preflight for a previously prepared Artifact; never builds or registers input.

        hpc_preflight=False is a local-only artifact acceptance mode. It verifies
        local inputs without invoking the backend; hpc_preflight=True also calls
        the selected backend's own read-only capability/preflight operations.
        """
        try:
            _real_cp2k_executor_spec(task.get("operation"))
            self._verify_prepared_input_handoff(task, handoff)
            self._prepared_execution = True
            if hpc_preflight:
                return self.preflight(task)
            if not self.project_root.is_dir() or not self.active_project_root.is_dir():
                raise RealWorkflowUnavailable("Data_analysis and local HPC project roots must both exist")
            return {
                "ready": True, "status": "LOCAL_PREPARED_INPUT_VERIFIED",
                "backend": self.backend_id, "resource_profile": self.plan.execution.get("resources", {}).get("profile"),
                "input_artifact_id": handoff.get("input_artifact_id"),
                "input_sha256": handoff.get("input_sha256"),
                "backend_invoked": False, "scheduler_submission": "NOT_REQUESTED",
            }
        except Exception as exc:
            return {"ready": False, "status": "BLOCKED", "reason": f"{type(exc).__name__}: {exc}"}

    def _prepare_prepared_task(
        self, task: Mapping[str, Any], runtime_state: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Build a versioned backend package around existing, SHA-verified Artifacts."""
        verified = self._verify_prepared_input_handoff(
            task, runtime_state["prepared_input_handoff"]
        )
        self._prepared_execution = True
        handoff = verified["handoff"]
        stage = self._stage_spec(task)
        executor_spec = _real_cp2k_executor_spec(task.get("operation"))
        stage_type = str(executor_spec["run_type"])
        input_name = "input.inp"
        output_files = dict(stage.get("output_files") or {})
        requested_outputs = list(output_files) or ["cp2k_output"]
        if "cp2k_output" not in requested_outputs:
            requested_outputs.insert(0, "cp2k_output")
        for required_role in executor_spec["required_output_roles"]:
            if required_role not in requested_outputs:
                requested_outputs.append(required_role)
        local_files = [{
            "path": str(verified["input_path"]),
            "name": input_name,
            "role": "primary_input",
        }]
        local_files.extend(
            {
                "path": str(item["path"]),
                "name": str(item["name"]),
                "role": str(item["role"]),
            }
            for item in verified["dependencies"]
        )
        structure_ref, input_ref = verified["structure_ref"], verified["input_ref"]
        authorization = dict(handoff.get("authorization") or {})
        authorization_source = (
            handoff.get("authorization_source")
            or authorization.get("authorization_source")
            or ("USER_SUPPLIED" if handoff.get("source_kind") == "USER_SUPPLIED" else None)
        )
        data = {
            "structure_artifact_id": structure_ref.artifact_id,
            "structure_sha256": structure_ref.sha256,
            "cp2k_input_artifact_id": input_ref.artifact_id,
            "cp2k_input_sha256": input_ref.sha256,
            "registered_input_artifacts": [
                {
                    "artifact_id": ref.artifact_id, "sha256": ref.sha256,
                    "uri": ref.uri, "format_id": ref.format_id,
                    "staged_name": input_name if ref.artifact_id == input_ref.artifact_id else None,
                }
                for ref in (structure_ref, input_ref)
            ],
            "local_files": local_files,
            "requested_outputs": requested_outputs,
            "input_filename": input_name,
            "calculation_operation": str(task["operation"]),
            "resource_profile": str(self.plan.execution.get("resources", {}).get("profile") or ""),
            "resource_overrides": dict(handoff.get("resource_overrides") or {}),
            "resources": {
                "backend_id": self.backend_id,
                "profile": str(self.plan.execution.get("resources", {}).get("profile") or ""),
            },
            "run_type": stage_type,
            "prepared_input_handoff": handoff,
            "prepared_input_reused": True,
            "backend_package": dict(handoff.get("backend_package") or {}),
            "pipeline_reference": {
                "project_run_id": str(handoff.get("project_run_id") or ""),
                "workflow_run_id": str(handoff.get("workflow_run_id") or ""),
                "task_id": str(task["task_id"]),
                "stage_id": str(task.get("stage_id") or ""),
            },
            "authorization": authorization,
            "authorization_source": authorization_source,
        }
        self._prepared[str(task["task_id"])] = data
        return data

    def execute_prepared(
        self,
        task: Mapping[str, Any],
        prepared_input_handoff: Mapping[str, Any],
        existing_job_id: str | None = None,
        *,
        runtime_state: Mapping[str, Any] | None = None,
        on_submission_intent: Callable[[Mapping[str, Any]], None] | None = None,
        on_job_submitted: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> ExecutionResult:
        """Public additive entry point for a pre-registered CP2K input Artifact."""
        state = dict(runtime_state or {})
        persisted = state.get("prepared_input_handoff")
        if persisted is not None and dict(persisted) != dict(prepared_input_handoff):
            return ExecutionResult(
                status="FAILED_PERMANENT",
                diagnostics=("persisted Prepared Input handoff differs from the explicit execution argument",),
                execution_mode="real",
            )
        state["prepared_input_handoff"] = dict(prepared_input_handoff)
        return self.execute(
            task, existing_job_id=existing_job_id, runtime_state=state,
            on_submission_intent=on_submission_intent,
            on_job_submitted=on_job_submitted,
        )

    def _hpc_manifest(self, task, prepared):
        refs = tuple(ArtifactRef(
            artifact_id=str(item["artifact_id"]), sha256=str(item["sha256"]),
            format_id=item.get("format_id"), uri=item.get("uri"), source_system="Data_analysis",
        ) for item in prepared["registered_input_artifacts"])
        payload = dict(prepared)
        payload["local_files"] = list(prepared["local_files"])
        return HpcTaskManifest(str(task["task_id"]), refs, payload=payload)

    def _register_retrieved(self, role: str, reference: ArtifactRef, job_id: str) -> ArtifactRef:
        staged_path = _file_uri_path(reference.uri or "")
        if not staged_path.is_file() or _sha(staged_path).lower() != str(reference.sha256).lower():
            raise RealWorkflowUnavailable(f"recovered {role} file failed local SHA256 verification")
        receipt = self.register_inputs(
            str(self.da_project_root), str(staged_path),
            source_class="computational_output",
            received_from=f"backend {self.backend_id} Job {job_id} output:{role}",
        )
        ids = list(receipt.get("artifact_ids") or []) if isinstance(receipt, Mapping) else []
        if not isinstance(receipt, Mapping) or receipt.get("failures") or len(ids) != 1:
            raise RealWorkflowUnavailable(
                f"Data_analysis failed to register retrieved {role}: " +
                json.dumps(receipt, ensure_ascii=False, default=str)[:1000]
            )
        artifact_id = str(ids[0])
        resolved = Path(self.da.resolve_artifact_path(ArtifactRef(artifact_id=artifact_id)))
        actual_hash = _sha(resolved)
        if actual_hash.lower() != reference.sha256.lower():
            raise RealWorkflowUnavailable(f"registered {role} Artifact SHA does not match retrieved bytes")
        return ArtifactRef(
            artifact_id=artifact_id, sha256=actual_hash,
            format_id=("cp2k_output" if role == "cp2k_output" else "extxyz" if role == "optimized_structure" else None),
            uri=resolved.as_uri(), source_system="Data_analysis",
        )

    def execute(
        self,
        task: Mapping[str, Any],
        existing_job_id: str | None = None,
        *,
        runtime_state: Mapping[str, Any] | None = None,
        on_submission_intent: Callable[[Mapping[str, Any]], None] | None = None,
        on_job_submitted: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> ExecutionResult:
        task_id = str(task["task_id"])
        state = dict(runtime_state or {})
        try:
            prepared = self._prepare_task(task, state)
            if not prepared.get("pipeline_reference"):
                prepared["pipeline_reference"] = dict(state.get("pipeline_reference") or {
                    "task_id": task_id, "stage_id": str(task.get("stage_id") or ""),
                })
            manifest = self._hpc_manifest(task, prepared)
            persisted_job_ref = state.get("backend_job_reference")
            if existing_job_id:
                self.hpc.attach_task(
                    manifest,
                    prepared_reference=state.get("prepared_reference"),
                    runtime_state=state,
                    backend_job_reference=persisted_job_ref or {"opaque_id": str(existing_job_id)},
                )
                from .models import JobReference
                job = JobReference(str(existing_job_id), task_id, self.backend_id)
            elif state.get("submission_intent"):
                self.hpc.attach_task(
                    manifest,
                    prepared_reference=state.get("prepared_reference"),
                    runtime_state=state,
                    backend_job_reference=persisted_job_ref,
                )
                invocation_id = str(state.get("invocation_id") or "")
                idempotency_key = str(state.get("idempotency_key") or "")
                package_sha = str(state.get("package_sha256") or "")
                pipeline_ref = dict(state.get("pipeline_reference") or prepared.get("pipeline_reference") or {})
                found = self.hpc.reconcile_submission(
                    invocation_id, idempotency_key, pipeline_ref, package_sha
                )
                if not found:
                    raise BackendSubmissionUnknown(
                        self.backend_id, invocation_id, idempotency_key,
                        "Backend could not yet reconcile the prior submit. The task remains SUBMISSION_UNKNOWN; no second submit was attempted.",
                    )
                from .models import JobReference
                job = JobReference(str(found), task_id, self.backend_id)
                if on_job_submitted:
                    on_job_submitted(str(found), self.hpc.execution_state(task_id))
            else:
                staged = self.hpc.stage_inputs(manifest)
                prepared_reference = staged.stage_reference
                job = self.hpc.submit(
                    manifest,
                    on_submission_intent=on_submission_intent,
                    on_job_submitted=on_job_submitted,
                )

            status = self.hpc.get_status(job)
            runtime_receipt = self.hpc.execution_state(task_id)
            state_name = str(status.state.value).upper()
            scheduler_state = str(status.scheduler_state or state_name).upper()
            if scheduler_state == "SUBMISSION_UNKNOWN":
                return ExecutionResult(
                    status="SUBMISSION_UNKNOWN", job_id=job.job_id,
                    scheduler_state=scheduler_state,
                    diagnostics=tuple(x.message for x in status.diagnostics),
                    execution_mode="real", runtime=runtime_receipt,
                )
            if state_name in {"SUBMITTED", "QUEUED", "RUNNING", "UNKNOWN"}:
                normalized = {
                    "SUBMITTED": "SUBMITTED",
                    "QUEUED": "QUEUED",
                    "RUNNING": "RUNNING",
                    "UNKNOWN": "UNAVAILABLE",
                }.get(state_name, "UNAVAILABLE")
                return ExecutionResult(
                    status=normalized, job_id=job.job_id, scheduler_state=scheduler_state,
                    output_artifacts=(), diagnostics=tuple(x.message for x in status.diagnostics),
                    execution_mode="real", runtime=runtime_receipt,
                )

            record = self.hpc.get_record(job)
            if str(record.scheduler_state).upper() != "COMPLETED":
                terminal_state = str(record.scheduler_state or scheduler_state).upper()
                if terminal_state == "CANCELLED":
                    outcome_status = "CANCELLED"
                elif terminal_state in {"FAILED", "TIMEOUT", "OUT_OF_MEMORY"}:
                    outcome_status = "FAILED_PERMANENT"
                else:
                    outcome_status = "FAILED_INFRASTRUCTURE"
                return ExecutionResult(
                    status=outcome_status, job_id=job.job_id,
                    scheduler_state=terminal_state,
                    application_exit_code=record.application_exit_code,
                    diagnostics=(f"Backend reports terminal state {terminal_state}; automatic resubmission is prohibited.",),
                    execution_mode="real", runtime=runtime_receipt,
                )
            if record.application_exit_code is None:
                return ExecutionResult(
                    status="INTERRUPTED_RECOVERY", job_id=job.job_id,
                    scheduler_state="COMPLETED",
                    diagnostics=("Backend reports scheduler completion but has not yet supplied application exit evidence; query the same opaque Job reference again.",),
                    execution_mode="real", runtime=runtime_receipt,
                )
            if record.application_exit_code != 0:
                return ExecutionResult(
                    status="FAILED_PERMANENT", job_id=job.job_id,
                    scheduler_state="COMPLETED",
                    application_exit_code=record.application_exit_code,
                    diagnostics=("Backend reports a non-zero CP2K application exit code",),
                    execution_mode="real", runtime=runtime_receipt,
                )

            output_roles = list(prepared.get("requested_outputs") or [])
            if "cp2k_output" not in output_roles:
                raise RealWorkflowUnavailable("backend package must request cp2k_output")
            staged_refs = tuple(self.hpc.retrieve_selected_outputs(job, output_roles))
            if len(staged_refs) != len(output_roles):
                raise RealWorkflowUnavailable("backend collect response count does not match the requested output roles")
            integrity = self.hpc.verify_hashes(staged_refs)
            if not integrity.verified:
                raise RealWorkflowUnavailable("retrieved backend output failed SHA-256: " + "; ".join(integrity.failures))

            staged_by_role: dict[str, ArtifactRef] = {}
            collection_candidates = []
            staged_paths: dict[str, Path] = {}
            for role, staged_ref in zip(output_roles, staged_refs):
                if role in staged_by_role:
                    raise RealWorkflowUnavailable(f"backend returned duplicate output role: {role}")
                staged_path = _file_uri_path(staged_ref.uri or "")
                staged_by_role[role] = staged_ref
                staged_paths[role] = staged_path
                collection_candidates.append({
                    "role": role,
                    "path": str(staged_path),
                    "sha256": str(staged_ref.sha256),
                })
            try:
                collection_root = Path(os.path.commonpath(
                    [str(path.parent) for path in staged_paths.values()]
                )).resolve(strict=True)
            except (OSError, ValueError) as exc:
                raise RealWorkflowUnavailable("retrieved output files do not share a safe collection root") from exc
            executor_spec = _real_cp2k_executor_spec(task.get("operation"))
            collection_plan = plan_output_collection(
                str(executor_spec["collection_type"]),
                declared_outputs=[
                    {
                        "role": role,
                        "required": (
                            role == "cp2k_output"
                            or role in executor_spec["required_output_roles"]
                        ),
                    }
                    for role in output_roles
                ],
                available_files=collection_candidates,
                output_root=collection_root,
            )
            if collection_plan["blockers"]:
                codes = ", ".join(
                    str(item.get("code") or "COLLECTION_BLOCKED")
                    for item in collection_plan["blockers"]
                )
                raise RealWorkflowUnavailable("bounded output collection is blocked: " + codes)
            accepted_roles = {
                str(item["role"]): staged_by_role[str(item["role"])]
                for item in collection_plan["files_to_collect"]
            }
            if "cp2k_output" not in accepted_roles:
                raise RealWorkflowUnavailable("bounded output collection did not retain cp2k_output")
            output_ref = self._register_retrieved("cp2k_output", accepted_roles["cp2k_output"], job.job_id)
            outputs = [{"artifact_id": output_ref.artifact_id, "sha256": output_ref.sha256, "kind": "cp2k_output"}]
            for log_role in ("slurm_stdout", "slurm_stderr"):
                if log_role in accepted_roles:
                    log_ref = self._register_retrieved(log_role, accepted_roles[log_role], job.job_id)
                    outputs.append({"artifact_id": log_ref.artifact_id, "sha256": log_ref.sha256, "kind": log_role})
            if "vibrational_analysis" in executor_spec["required_output_roles"]:
                if "vibrational_analysis" not in accepted_roles:
                    raise RealWorkflowUnavailable(
                        "VIBRATIONAL_ANALYSIS completed without its required .vibLog output"
                    )
                vibration_ref = self._register_retrieved(
                    "vibrational_analysis",
                    accepted_roles["vibrational_analysis"],
                    job.job_id,
                )
                outputs.append({
                    "artifact_id": vibration_ref.artifact_id,
                    "sha256": vibration_ref.sha256,
                    "kind": "vibrational_analysis",
                })

            # The stage-gated postprocess API can stop after bounded collection.
            # This path is used only by explicit collect-only requests; ordinary
            # workflow execution retains the established CST/QC gate below.
            selected_postprocess_stages = state.get("_postprocess_stages")
            if (
                isinstance(selected_postprocess_stages, (list, tuple))
                and "collect" in selected_postprocess_stages
                and "qc" not in selected_postprocess_stages
            ):
                # Collection is responsible for every bounded, hash-verified
                # declared output, including optimized structures, PDOS and
                # volumetric files. Do not leave any accepted role staged only
                # in the backend workspace.
                registered_roles = {
                    "cp2k_output", "slurm_stdout", "slurm_stderr",
                    "vibrational_analysis",
                }
                for role, staged_ref in accepted_roles.items():
                    if role in registered_roles:
                        continue
                    artifact_ref = self._register_retrieved(role, staged_ref, job.job_id)
                    outputs.append({
                        "artifact_id": artifact_ref.artifact_id,
                        "sha256": artifact_ref.sha256,
                        "kind": role,
                    })
                return ExecutionResult(
                    status="COMPLETED",
                    job_id=job.job_id,
                    scheduler_state="COMPLETED",
                    application_exit_code=0,
                    output_artifacts=tuple(outputs),
                    converged=None,
                    qc={"status": "NOT_RUN", "stage": "collect_only"},
                    diagnostics=(),
                    execution_mode="real",
                    runtime=runtime_receipt,
                )

            cst = self.cst.execute(CSTTaskRequest(
                task_id=task_id + "-output-qc",
                operation="cp2k.validate_output",
                input_artifacts=(output_ref,),
                parameters={"run_type": prepared["run_type"]},
                upstream_job_reference=job.job_id,
            ))
            if cst.status != TaskStatus.SUCCEEDED:
                return ExecutionResult(
                    status="FAILED_PERMANENT", job_id=job.job_id,
                    scheduler_state="COMPLETED", application_exit_code=0,
                    output_artifacts=({"artifact_id": output_ref.artifact_id, "sha256": output_ref.sha256, "kind": "cp2k_output"},),
                    diagnostics=(cst.error or "CST CP2K output validation failed",),
                    execution_mode="real", runtime=runtime_receipt,
                )
            raw_validation = cst.structured_result
            method_parameters = getattr(self.plan, "method", None)
            output_path = staged_paths["cp2k_output"]
            if _sha(output_path).lower() != str(output_ref.sha256).lower():
                raise RealWorkflowUnavailable("CP2K output bytes changed after Artifact registration")
            validation = extract_standardized_cp2k_summary(
                output_path=output_path,
                structured_result=raw_validation,
                input_parameters=method_parameters if isinstance(method_parameters, Mapping) else None,
                run_type=prepared.get("run_type"),
                allowed_root=collection_root,
            )
            if _sha(output_path).lower() != str(output_ref.sha256).lower():
                raise RealWorkflowUnavailable("CP2K output bytes changed while its standardized summary was extracted")
            validation["output_path"] = output_path.relative_to(collection_root).as_posix()
            expected_version = str(task.get("tool_version") or "")
            observed_version = str(validation.get("cp2k_version") or "")
            if not observed_version or (expected_version and expected_version not in observed_version):
                return ExecutionResult(
                    status="FAILED_PERMANENT", job_id=job.job_id,
                    scheduler_state="COMPLETED", application_exit_code=0,
                    output_artifacts=({"artifact_id": output_ref.artifact_id, "sha256": output_ref.sha256, "kind": "cp2k_output"},),
                    diagnostics=(f"CP2K output version {observed_version or 'missing'} does not match required {expected_version or 'unspecified'}",),
                    execution_mode="real", runtime=runtime_receipt,
                )
            if validation.get("program_normal_termination") is not True or validation.get("scf_converged") is not True:
                return ExecutionResult(
                    status="FAILED_PERMANENT", job_id=job.job_id,
                    scheduler_state="COMPLETED", application_exit_code=0,
                    output_artifacts=({"artifact_id": output_ref.artifact_id, "sha256": output_ref.sha256, "kind": "cp2k_output"},),
                    diagnostics=("CP2K normal termination or SCF convergence was not confirmed",),
                    execution_mode="real", runtime=runtime_receipt,
                )
            converged = True
            if executor_spec["requires_geometry_optimization_completion"]:
                if validation.get("geometry_optimization_completed") is not True:
                    return ExecutionResult(
                        status="FAILED_PERMANENT", job_id=job.job_id,
                        scheduler_state="COMPLETED", application_exit_code=0,
                        output_artifacts=tuple(outputs), converged=False,
                        qc={"cst": dict(validation), "scientific_qc": "not_assessed"},
                        diagnostics=("CP2K output did not report GEOMETRY OPTIMIZATION COMPLETED",),
                        execution_mode="real", runtime=runtime_receipt,
                    )
                if "optimized_structure" not in accepted_roles:
                    raise RealWorkflowUnavailable("GEO_OPT requires a declared optimized_structure output")
                structure_ref = self._register_retrieved("optimized_structure", accepted_roles["optimized_structure"], job.job_id)
                outputs.append({
                    "artifact_id": structure_ref.artifact_id,
                    "sha256": structure_ref.sha256,
                    "kind": "optimized_structure",
                })
            for required_role in executor_spec["required_output_roles"]:
                if required_role == "optimized_structure":
                    continue
                if required_role not in accepted_roles:
                    raise RealWorkflowUnavailable(
                        f"{task['operation']} requires a declared {required_role} output"
                    )
                required_ref = self._register_retrieved(
                    required_role, accepted_roles[required_role], job.job_id,
                )
                outputs.append({
                    "artifact_id": required_ref.artifact_id,
                    "sha256": required_ref.sha256,
                    "kind": required_role,
                })
            return ExecutionResult(
                status="COMPLETED", job_id=job.job_id, scheduler_state="COMPLETED",
                application_exit_code=0, output_artifacts=tuple(outputs), converged=converged,
                qc={"cst": dict(validation), "scientific_qc": "not_assessed"},
                diagnostics=(), execution_mode="real", runtime=runtime_receipt,
            )
        except BackendSubmissionUnknown:
            raise
        except BackendCallableBlocked as exc:
            return ExecutionResult(
                status="BLOCKED", job_id=existing_job_id,
                diagnostics=(f"{type(exc).__name__}: {exc}",),
                execution_mode="real",
                runtime=self.hpc.execution_state(task_id) if hasattr(self.hpc, "execution_state") else {},
            )
        except BackendCallableUnavailable as exc:
            return ExecutionResult(
                status="UNAVAILABLE", job_id=existing_job_id,
                diagnostics=(f"{type(exc).__name__}: {exc}",),
                execution_mode="real",
                runtime=self.hpc.execution_state(task_id) if hasattr(self.hpc, "execution_state") else {},
            )
        except BackendCallableError as exc:
            return ExecutionResult(
                status="BLOCKED", job_id=existing_job_id,
                diagnostics=(f"{type(exc).__name__}: {exc}",),
                execution_mode="real",
                runtime=self.hpc.execution_state(task_id) if hasattr(self.hpc, "execution_state") else {},
            )
        except (ConnectionError, TimeoutError):
            raise
        except Exception as exc:
            return ExecutionResult(
                status="FAILED_PERMANENT", job_id=existing_job_id,
                diagnostics=(f"{type(exc).__name__}: {exc}",), execution_mode="real",
                runtime=self.hpc.execution_state(task_id) if hasattr(self.hpc, "execution_state") else {},
            )

    def synchronize_job_status(
        self,
        task: Mapping[str, Any],
        existing_job_id: str,
        *,
        runtime_state: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        """Attach to and poll an existing Job without submission, retrieval or QC."""
        from .models import JobReference

        if not isinstance(existing_job_id, str) or not existing_job_id.strip():
            raise ValueError("status synchronization requires a persisted Job ID")
        state = dict(runtime_state or {})
        try:
            prepared = self._prepare_task(task, state)
        except BackendCallableBlocked as exc:
            return {
                "status": "BLOCKED", "job_id": existing_job_id,
                "diagnostics": [f"{type(exc).__name__}: {exc}"],
                "runtime": {},
            }
        if not prepared.get("pipeline_reference"):
            prepared["pipeline_reference"] = dict(state.get("pipeline_reference") or {
                "task_id": str(task["task_id"]),
                "stage_id": str(task.get("stage_id") or ""),
            })
        manifest = self._hpc_manifest(task, prepared)
        persisted_ref = state.get("backend_job_reference") or {"opaque_id": existing_job_id}
        self.hpc.attach_task(
            manifest,
            prepared_reference=state.get("prepared_reference"),
            runtime_state=state,
            backend_job_reference=persisted_ref,
        )
        job = JobReference(existing_job_id, str(task["task_id"]), self.backend_id)
        status = self.hpc.get_status(job)
        runtime_receipt = self.hpc.execution_state(str(task["task_id"]))
        state_name = str(status.state.value).upper()
        scheduler_state = str(status.scheduler_state or state_name).upper()
        normalized = {
            "SUBMITTED": "SUBMITTED",
            "QUEUED": "QUEUED",
            "RUNNING": "RUNNING",
            "UNKNOWN": "UNAVAILABLE",
            "SUBMISSION_UNKNOWN": "SUBMISSION_UNKNOWN",
        }.get(state_name, state_name)
        if scheduler_state == "SUBMISSION_UNKNOWN":
            normalized = "SUBMISSION_UNKNOWN"
        elif state_name in {"SUBMITTED", "QUEUED", "RUNNING", "UNKNOWN"}:
            normalized = {
                "SUBMITTED": "SUBMITTED",
                "QUEUED": "QUEUED",
                "RUNNING": "RUNNING",
                "UNKNOWN": "UNAVAILABLE",
            }[state_name]
        elif scheduler_state == "COMPLETED":
            record = self.hpc.get_record(job)
            if record.application_exit_code is None:
                normalized = "INTERRUPTED_RECOVERY"
            elif record.application_exit_code == 0:
                normalized = "COMPLETED"
            else:
                normalized = "FAILED_PERMANENT"
        elif scheduler_state == "CANCELLED":
            normalized = "CANCELLED"
        elif scheduler_state in {"FAILED", "TIMEOUT", "OUT_OF_MEMORY"}:
            normalized = "FAILED_PERMANENT"
        return {
            "status": normalized,
            "job_id": existing_job_id,
            "scheduler_state": scheduler_state,
            "diagnostics": [item.message for item in status.diagnostics],
            "runtime": dict(runtime_receipt or {}),
        }

    def qc_task(
        self,
        task: Mapping[str, Any],
        artifacts: Sequence[Mapping[str, Any]],
        *,
        runtime_state: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        """Run only the independent RealCSTAdapter output validation for one task."""
        try:
            prepared = self._prepare_task(task, dict(runtime_state or {}))
            output_item = next(
                (item for item in artifacts if str(item.get("kind") or item.get("artifact_kind") or "") == "cp2k_output"),
                None,
            )
            if not isinstance(output_item, Mapping):
                raise RealWorkflowUnavailable("QC requires a registered cp2k_output Artifact")
            artifact = ArtifactRef(
                artifact_id=str(output_item.get("artifact_id") or ""),
                sha256=str(output_item.get("sha256") or ""),
                format_id="cp2k_output",
                source_system="Data_analysis",
            )
            output_path = Path(self.da.resolve_artifact_path(artifact)).expanduser().resolve(strict=True)
            if not output_path.is_file() or _sha(output_path).lower() != artifact.sha256.lower():
                raise RealWorkflowUnavailable("cp2k_output Artifact failed SHA-256 verification before QC")
            cst = self.cst.execute(CSTTaskRequest(
                task_id=str(task["task_id"]) + "-postprocess-qc",
                operation="cp2k.validate_output",
                input_artifacts=(artifact,),
                parameters={"run_type": prepared["run_type"]},
                upstream_job_reference=str(task.get("_upstream_job_reference") or ""),
            ))
            if cst.status != TaskStatus.SUCCEEDED:
                return {
                    "status": "FAILED_QC",
                    "qc": {"status": "FAILED", "cst_error": cst.error or "RealCSTAdapter validation failed"},
                    "diagnostics": [cst.error or "RealCSTAdapter validation failed"],
                }
            raw_validation = cst.structured_result
            method_parameters = getattr(self.plan, "method", None)
            validation = extract_standardized_cp2k_summary(
                output_path=output_path,
                structured_result=raw_validation,
                input_parameters=method_parameters if isinstance(method_parameters, Mapping) else None,
                run_type=prepared.get("run_type"),
                allowed_root=output_path.parent,
            )
            if _sha(output_path).lower() != artifact.sha256.lower():
                raise RealWorkflowUnavailable("cp2k_output bytes changed while standardized QC summary was extracted")
            validation["output_path"] = output_path.name
            expected_version = str(task.get("tool_version") or "")
            observed_version = str(validation.get("cp2k_version") or "")
            if not observed_version or (expected_version and expected_version not in observed_version):
                return {
                    "status": "FAILED_QC",
                    "qc": {"status": "FAILED", "cst": dict(validation)},
                    "diagnostics": [
                        f"CP2K output version {observed_version or 'missing'} does not match required {expected_version or 'unspecified'}"
                    ],
                }
            passed = (
                validation.get("program_normal_termination") is True
                and validation.get("scf_converged") is True
            )
            executor_spec = _real_cp2k_executor_spec(task.get("operation"))
            if executor_spec["requires_geometry_optimization_completion"]:
                passed = passed and validation.get("geometry_optimization_completed") is True
            return {
                "status": "COMPLETED" if passed else "FAILED_QC",
                "converged": passed,
                "qc": {
                    "status": "PASS" if passed else "FAIL",
                    "cst": dict(validation),
                    "scientific_qc": "not_assessed",
                },
                "diagnostics": [] if passed else [
                    "CP2K normal termination, SCF convergence, or geometry optimization completion was not confirmed"
                ],
            }
        except BackendCallableBlocked as exc:
            diagnostic = f"{type(exc).__name__}: {exc}"
            return {
                "status": "BLOCKED",
                "qc": {"status": "BLOCKED", "error": diagnostic},
                "diagnostics": [diagnostic],
            }
        except Exception as exc:
            return {
                "status": "FAILED_QC",
                "qc": {"status": "FAILED", "error": f"{type(exc).__name__}: {exc}"},
                "diagnostics": [f"{type(exc).__name__}: {exc}"],
            }

    def analyze(self, task: Mapping[str, Any], artifacts: tuple[Mapping[str, Any], ...]) -> ExecutionResult:
        try:
            cp2k_output = next((x for x in artifacts if x.get("kind") == "cp2k_output"), None)
            if cp2k_output is None:
                raise RealWorkflowUnavailable("Data_analysis requires the registered CP2K output Artifact")
            artifact = ArtifactRef(
                artifact_id=str(cp2k_output["artifact_id"]), sha256=str(cp2k_output["sha256"]),
                format_id="cp2k_output", source_system="Data_analysis",
            )
            context = self._prepared.get(str(task["task_id"]), {})
            structure_id = context.get("structure_artifact_id")
            structure_sha = context.get("structure_sha256")
            request = AnalysisRequest(
                task_id=str(task["task_id"]) + "-analysis",
                operation="dft.artifact.read",
                input_artifacts=(artifact,),
                analysis_task={
                    "operation_id": self.plan.analysis.get("operation", "dft.artifact.read"),
                    "question": self.plan.scientific_question,
                },
                parameters={
                    "reader_id": self.plan.analysis.get("reader_id", "cp2k-output-tools"),
                    "format_id": "cp2k_output",
                },
                structure_metadata={
                    "structure_artifact_id": structure_id,
                    "structure_sha256": structure_sha,
                    "environment": {"cp2k_version": str(task.get("tool_version"))},
                },
                upstream_job_reference=str(task.get("_upstream_job_reference") or ""),
            )
            outcome = self.da.analyze(request)
            successful = outcome.status in {TaskStatus.SUCCEEDED, TaskStatus.WARNING}
            if not successful or not outcome.analysis_run_id or not outcome.evidence_package:
                raise RealWorkflowUnavailable(outcome.error or "Data_analysis did not return Analysis Run and Evidence Package")
            return ExecutionResult(
                status="COMPLETED",
                output_artifacts=tuple({
                    "artifact_id": x.artifact_id, "sha256": x.sha256, "kind": "analysis_derived"
                } for x in outcome.output_artifacts),
                analysis_run_id=outcome.analysis_run_id,
                evidence_package_id=outcome.evidence_package.get("evidence_package_id"),
                execution_mode="real",
                qc={"qc_status": outcome.qc_status, "warnings": list(outcome.warnings)},
            )
        except Exception as exc:
            return ExecutionResult(
                status="FAILED_PERMANENT", diagnostics=(f"{type(exc).__name__}: {exc}",),
                execution_mode="real",
            )


class UserSuppliedRealCP2KWorkflowAdapter(RealCP2KWorkflowAdapter):
    """Execute immutable user-authored decks through the existing guarded CP2K/HPC adapter.

    This adapter intentionally skips only the Pipeline model-builder and input-generator
    path. It retains the existing runtime configuration validator, Skill Slurm backend,
    submission lock/intent/job-id recovery, output hash checks and CP2K output validator.
    """

    def __init__(self, plan: Any, project_root: str | Path,
                 runtime_config: Mapping[str, Any] | str | Path, **injections: Any):
        from .user_supplied import canonical_sha256

        original = load_runtime_config(runtime_config) if isinstance(runtime_config, (str, Path)) else dict(runtime_config)
        if str((getattr(plan, "metadata", {}) or {}).get("source_kind") or "") != "USER_SUPPLIED":
            raise RealWorkflowUnavailable("USER_SUPPLIED adapter requires an explicitly tagged user package plan")
        dependencies = list((getattr(plan, "metadata", {}) or {}).get("dependencies") or [])
        by_role = {str(item.get("role")): item for item in dependencies if isinstance(item, Mapping)}
        if set(by_role) != {"basis", "potential"}:
            raise RealWorkflowUnavailable("USER_SUPPLIED plan must bind explicit BASIS and POTENTIAL dependencies")
        configured = dict(original)
        input_files = dict(configured.get("input_files") or {})
        for role in ("basis", "potential"):
            value = by_role[role]
            path = Path(str(value.get("path") or "")).expanduser()
            if path.is_symlink() or not path.is_file() or _sha(path) != str(value.get("sha256") or ""):
                raise RealWorkflowUnavailable(f"USER_SUPPLIED {role} dependency is unavailable or its SHA-256 changed")
            input_files[role] = str(path.resolve(strict=True))
        configured["input_files"] = input_files
        if "cst_adapter" not in injections:
            # User-authored inputs are validated and executed directly. Keep the
            # existing CP2K input/output workflow functions, but never import the
            # finite-system Builder or visualization style modules for this route.
            workflows = importlib.import_module("my_sci_toolkit.simulation.cp2k.dft_workflows")
            injections["cst_adapter"] = RealCSTAdapter(
                builder_cls=object, workflows=workflows, style=object(),
            )
        super().__init__(plan, project_root, configured, **injections)
        self._user_supplied_runtime = original
        self._user_supplied_runtime_digest = canonical_sha256(original)
        self._user_supplied_package = None
        self._prepared_execution = True

    def _verify_user_supplied_handoff(self, task: Mapping[str, Any], handoff: Mapping[str, Any]) -> dict[str, Any]:
        import json
        from .user_supplied import UserSuppliedPackage, canonical_sha256
        from .models import ArtifactRef

        value = dict(handoff)
        supplied_digest = value.pop("handoff_digest", None)
        if supplied_digest != canonical_sha256(value):
            raise RealWorkflowUnavailable("USER_SUPPLIED handoff digest is invalid")
        if value.get("schema_version") != "1.0.0" or value.get("source_kind") != "USER_SUPPLIED":
            raise RealWorkflowUnavailable("USER_SUPPLIED handoff schema/source marker is invalid")
        package_path = Path(str(value.get("package_path") or "")).expanduser()
        if package_path.is_symlink():
            raise RealWorkflowUnavailable("USER_SUPPLIED package root must not be a symlink")
        package = UserSuppliedPackage(package_path)
        if package.package_path.name != value.get("package_id") or package.package_digest != value.get("package_digest"):
            raise RealWorkflowUnavailable("USER_SUPPLIED package identity/digest differs from its workflow handoff")
        if package.manifest.get("project_id") != value.get("project_id") or package.manifest.get("run_id") != value.get("project_run_id"):
            raise RealWorkflowUnavailable("USER_SUPPLIED project/Run binding differs from the immutable package manifest")
        if value.get("runtime_config_sha256") != self._user_supplied_runtime_digest:
            raise RealWorkflowUnavailable("USER_SUPPLIED execution authorization is stale for the runtime configuration")
        if value.get("backend_id") != self.backend_id:
            raise RealWorkflowUnavailable("USER_SUPPLIED execution backend differs from its confirmed authorization")
        resource_profile = str(self.plan.execution.get("resources", {}).get("profile") or "")
        if value.get("resource_profile") != resource_profile:
            raise RealWorkflowUnavailable("USER_SUPPLIED resource profile differs from its confirmed authorization")
        if value.get("cp2k_version") != str(task.get("tool_version") or ""):
            raise RealWorkflowUnavailable("USER_SUPPLIED CP2K version differs from the task's declared target")
        if value.get("case_id") != str(task.get("stage_id") or ""):
            raise RealWorkflowUnavailable("USER_SUPPLIED case/task identity mismatch")
        parameters = dict(task.get("parameters") or {})
        if parameters.get("source_kind") != "USER_SUPPLIED" or parameters.get("package_digest") != package.package_digest:
            raise RealWorkflowUnavailable("Workflow task does not preserve USER_SUPPLIED package lineage")
        if parameters.get("deck_sha256") != value.get("deck_sha256"):
            raise RealWorkflowUnavailable("USER_SUPPLIED deck SHA differs from the persisted Workflow task")

        report_digest = str(value.get("validation_report_digest") or "")
        if len(report_digest) != 64:
            raise RealWorkflowUnavailable("USER_SUPPLIED validation report digest is invalid")
        report_directory = package.package_path / "validation_reports"
        authorization_directory = package.package_path / "authorizations"
        for directory in (report_directory, authorization_directory):
            if directory.is_symlink() or not directory.is_dir():
                raise RealWorkflowUnavailable("USER_SUPPLIED report/authorization directories must be real package directories")
        report_path = report_directory / (report_digest + ".json")
        authorization_path = authorization_directory / (str(value.get("authorization_id") or "") + ".json")
        for path, root in ((report_path, report_directory), (authorization_path, authorization_directory)):
            if path.is_symlink() or not path.is_file():
                raise RealWorkflowUnavailable("USER_SUPPLIED authorization/report evidence is missing or symlinked")
            try:
                path.resolve(strict=True).relative_to(root.resolve(strict=True))
            except ValueError as exc:
                raise RealWorkflowUnavailable("USER_SUPPLIED authorization/report evidence escapes its package") from exc
        report = json.loads(report_path.read_text(encoding="utf-8"))
        authorization = json.loads(authorization_path.read_text(encoding="utf-8"))
        if report.get("report_digest") != report_digest or report.get("status") != "READY_FOR_USER_CONFIRMATION":
            raise RealWorkflowUnavailable("USER_SUPPLIED technical validation report is invalid or blocked")
        if authorization.get("authorization_id") != value.get("authorization_id") or authorization.get("authorization_digest") != value.get("authorization_digest"):
            raise RealWorkflowUnavailable("USER_SUPPLIED execution authorization record identity/digest mismatch")
        package.verify_execution_authorization(
            authorization, runtime_config=self._user_supplied_runtime, report=report,
        )
        cases = {str(item.get("case_id")): item for item in report.get("cases", [])}
        case = cases.get(str(value.get("case_id")))
        if not case or case.get("deck_sha256") != value.get("deck_sha256"):
            raise RealWorkflowUnavailable("USER_SUPPLIED case is not present in its confirmed validation report")
        expected_task_id = str(case["case_id"]) + "-" + canonical_sha256(
            {"package": package.package_digest, "case": str(case["case_id"])}
        )[:12]
        object_ref = dict(value.get("structure_object_ref") or {})
        task_input = dict(task.get("input") or {})
        provenance = dict(value.get("structure_provenance") or {})
        locator = dict(value.get("structure_locator") or {})
        structure_id = str(object_ref.get("object_id") or "")
        if (
            str(task.get("task_id")) != expected_task_id
            or str(task.get("stage_id")) != str(case["case_id"])
            or str(task.get("operation")) != str(case.get("workflow_operation"))
            or task.get("execution_input_mode") != "USER_SUPPLIED"
            or str(task_input.get("artifact_id")) != structure_id
            or str(task_input.get("sha256")) != str(value.get("structure_sha256"))
            or dict(task_input.get("object_ref") or {}) != object_ref
            or set(object_ref) != {"object_type", "object_id", "schema_version", "sha256"}
            or object_ref.get("object_type") != "DataAnalysisArtifact"
            or object_ref.get("sha256") != value.get("structure_sha256")
            or str(task.get("tool_version")) != str(report.get("target_cp2k_version"))
            or str(task.get("backend")) != str(value.get("backend_id"))
            or (task.get("resources") or {}).get("profile") != value.get("resource_profile")
            or str(parameters.get("multiplicity")) != str(case.get("multiplicity"))
            or str(parameters.get("charge")) != str(case.get("charge"))
            or dict(parameters.get("key_parameters") or {}) != dict(case.get("key_parameters") or {})
        ):
            raise RealWorkflowUnavailable("persisted Workflow task identity/parameters or canonical Structure ObjectRef differ from the confirmed USER_SUPPLIED case")
        if case.get("run_type") != parameters.get("run_type"):
            raise RealWorkflowUnavailable("USER_SUPPLIED RUN_TYPE differs from the confirmed deck")
        if case.get("status") != "READY_FOR_USER_CONFIRMATION":
            raise RealWorkflowUnavailable("USER_SUPPLIED case did not reach READY_FOR_USER_CONFIRMATION")

        structure_rel = str(value.get("structure_path") or "")
        deck_rel = str(value.get("deck_path") or "")
        if structure_rel != package.manifest.get("structure_path") or deck_rel != case.get("deck_path"):
            raise RealWorkflowUnavailable("USER_SUPPLIED structure/deck paths differ from the immutable package")
        structure_path = package.package_path.joinpath(*Path(structure_rel).parts).resolve(strict=True)
        deck_path = package.package_path.joinpath(*Path(deck_rel).parts).resolve(strict=True)
        if _sha(structure_path) != value.get("structure_sha256") or _sha(deck_path) != value.get("deck_sha256"):
            raise RealWorkflowUnavailable("USER_SUPPLIED structure or deck bytes changed after confirmation")
        if (
            str(value.get("structure_target_id") or "") != str(report.get("structure_target_id") or "")
            or provenance.get("project_id") != package.manifest["project_id"]
            or provenance.get("project_run_id") != package.manifest["run_id"]
            or provenance.get("target_id") != report.get("structure_target_id")
            or provenance.get("source_type") != "USER_SUPPLIED"
            or provenance.get("source_sha256") != report["structure"]["sha256"]
            or provenance.get("structure_artifact_id") != str(value.get("structure_source_artifact_id") or "")
            or provenance.get("validation_report_sha256") != str(value.get("structure_validation_report_sha256") or "")
            or provenance.get("binding_sha256") != str(value.get("structure_binding_sha256") or "")
        ):
            raise RealWorkflowUnavailable("canonical StructureArtifact provenance does not match the exact package Project/Run/target and bytes")

        deck_id = str(value.get("deck_artifact_id") or "")
        if not structure_id or not deck_id:
            raise RealWorkflowUnavailable("USER_SUPPLIED canonical structure ObjectRef and deck require official Data_analysis Artifact IDs")
        structure_artifact_path = Path(self.da.resolve_artifact_path(
            ArtifactRef(artifact_id=structure_id, sha256=value["structure_sha256"], source_system="Data_analysis")
        )).resolve(strict=True)
        deck_artifact_path = Path(self.da.resolve_artifact_path(
            ArtifactRef(artifact_id=deck_id, sha256=value["deck_sha256"], format_id="cp2k_input", source_system="Data_analysis")
        )).resolve(strict=True)
        structure_ref = ArtifactRef(
            artifact_id=structure_id, sha256=value["structure_sha256"],
            uri=structure_artifact_path.as_uri(), source_system="Data_analysis",
        )
        deck_ref = ArtifactRef(
            artifact_id=deck_id, sha256=value["deck_sha256"],
            format_id="cp2k_input", uri=deck_artifact_path.as_uri(), source_system="Data_analysis",
        )
        read_record = getattr(self.da_api, "read_artifact_record", None)
        if not callable(read_record):
            raise RealWorkflowUnavailable("Data_analysis Artifact record reader is required for USER_SUPPLIED lineage validation")
        deck_record = read_record(str(self.da_project_root), deck_id)
        if (
            deck_record.get("custody_class") != "original_as_received"
            or deck_record.get("source_class") != "other"
            or deck_record.get("received_from") != f"USER_SUPPLIED package {package.package_path.name}: {deck_rel}"
            or deck_record.get("format_id") != "cp2k_input"
            or deck_record.get("sha256") != value["deck_sha256"]
        ):
            raise RealWorkflowUnavailable("USER_SUPPLIED deck original-custody/source-class/format/SHA differs from authorized package")
        try:
            from .model_plugins.structure.data_analysis_artifact_bridge import make_structure_artifact_registrar
        except ImportError as exc:
            raise RealWorkflowUnavailable(
                "canonical #256 StructureArtifact → DataAnalysisArtifact bridge is unavailable in this checkout"
            ) from exc
        custody_root = str(value.get("structure_custody_root") or "")
        structure_artifact = _read_structure_custody_json(
            custody_root, str(value.get("structure_artifact_record_path") or ""),
            digest_field="record_sha256",
            expected_digest=str(value.get("structure_artifact_record_sha256") or ""),
            label="StructureArtifact",
        )
        structure_validation_report = _read_structure_custody_json(
            custody_root, str(value.get("structure_validation_report_path") or ""),
            digest_field="report_sha256",
            expected_digest=str(value.get("structure_validation_report_sha256") or ""),
            label="StructureArtifact validation report",
        )
        structure_binding = _read_structure_custody_json(
            custody_root, str(value.get("structure_binding_path") or ""),
            digest_field="binding_sha256",
            expected_digest=str(value.get("structure_binding_sha256") or ""),
            label="StructureArtifact Run/target binding",
        )
        registrar = make_structure_artifact_registrar(
            custody_root=custody_root,
            data_analysis_api=self.da_api,
            data_analysis_project_root=self.da_project_root,
        )
        canonical_bridge = registrar.register_with_provenance(
            structure_artifact, structure_validation_report, structure_binding,
        )
        structure_record = read_record(str(self.da_project_root), structure_id)
        if (
            dict(canonical_bridge.get("object_ref") or {}) != object_ref
            or dict(canonical_bridge.get("provenance") or {}) != provenance
            or str((canonical_bridge.get("locator") or {}).get("resolved_path") or "")
                != str(structure_artifact_path)
            or structure_record.get("artifact_id") != structure_id
            or structure_record.get("schema_version") != object_ref.get("schema_version")
            or structure_record.get("custody_class") != "original_as_received"
            or structure_record.get("source_class") != "other"
            or structure_record.get("sha256") != value["structure_sha256"]
        ):
            raise RealWorkflowUnavailable("canonical StructureArtifact custody/report/binding/ObjectRef read-back differs from the Workflow handoff")
        if (
            _sha(Path(structure_artifact_path)) != value["structure_sha256"]
            or _sha(Path(deck_artifact_path)) != value["deck_sha256"]
            or Path(locator.get("resolved_path") or "").resolve(strict=True) != Path(structure_artifact_path)
        ):
            raise RealWorkflowUnavailable("Data_analysis structure/deck Artifact bytes or canonical locator differ from the confirmed user files")

        dependencies = []
        case_deps = {str(item["path"]): item for item in case.get("dependencies", [])}
        handoff_deps = list(value.get("dependencies") or [])
        if {str(x.get("path")) for x in handoff_deps} != set(case_deps):
            raise RealWorkflowUnavailable("USER_SUPPLIED dependency list differs from the confirmed dependency closure")
        for dependency in handoff_deps:
            relative = str(dependency.get("path") or "")
            observed = case_deps.get(relative)
            if not observed or observed.get("sha256") != dependency.get("sha256"):
                raise RealWorkflowUnavailable(f"USER_SUPPLIED dependency SHA differs from technical report: {relative}")
            artifact_id = str(dependency.get("artifact_id") or "")
            if not artifact_id:
                raise RealWorkflowUnavailable(f"USER_SUPPLIED dependency has no official Artifact ID: {relative}")
            path = package.package_path.joinpath(*Path(relative).parts).resolve(strict=True)
            if path.is_symlink() or _sha(path) != str(dependency["sha256"]):
                raise RealWorkflowUnavailable(f"USER_SUPPLIED dependency bytes changed: {relative}")
            reference = ArtifactRef(artifact_id=artifact_id, sha256=dependency["sha256"], source_system="Data_analysis")
            registered = Path(self.da.resolve_artifact_path(reference)).resolve(strict=True)
            dependency_record = read_record(str(self.da_project_root), artifact_id)
            if (dependency_record.get("custody_class") != "original_as_received"
                    or dependency_record.get("source_class") != "other"
                    or dependency_record.get("received_from") != f"USER_SUPPLIED package {package.package_path.name}: {relative}"
                    or dependency_record.get("sha256") != dependency["sha256"]
                    or _sha(registered) != dependency["sha256"]):
                raise RealWorkflowUnavailable(f"Data_analysis dependency Artifact differs from package: {relative}")
            dependencies.append({"path": relative, "path_object": path, "artifact_id": artifact_id,
                                 "sha256": dependency["sha256"], "registered_path": registered})
        self._user_supplied_package = package
        return {
            "package": package, "report": report, "authorization": authorization,
            "authorization_path": Path(authorization_path),
            "structure_path": Path(structure_path), "deck_path": Path(deck_path),
            "structure_ref": structure_ref, "deck_ref": deck_ref,
            "structure_artifact_path": Path(structure_artifact_path),
            "deck_artifact_path": Path(deck_artifact_path), "dependencies": dependencies,
            "case": case,
        }

    def _assert_confirmed_cp2k_executable(
        self, verified: Mapping[str, Any], task: Mapping[str, Any],
    ) -> None:
        selected = dict((verified.get("case") or {}).get("linter") or {})
        expected_path = str(selected.get("cp2k_executable_path") or "")
        expected_sha = str(selected.get("cp2k_executable_sha256") or "").lower()
        expected_version = str((verified.get("report") or {}).get("target_cp2k_version") or "")
        if not expected_path or not re.fullmatch(r"[0-9a-f]{64}", expected_sha) or not expected_version:
            raise RealWorkflowUnavailable("USER_SUPPLIED validation report does not bind the remote CP2K executable identity/version")
        validate_input = getattr(self.hpc, "validate_user_supplied_input", None)
        if not callable(validate_input):
            raise RealWorkflowUnavailable("selected HPC backend does not expose the native validate_input operation")
        observed = dict(validate_input(
            task, verified,
            resource_profile=str(self.plan.execution.get("resources", {}).get("profile") or ""),
        ))
        observed_sha = str(observed.get("cp2k_executable_sha256") or "").lower()
        observed_version = str(observed.get("cp2k_version") or "")
        version_pattern = r"[0-9]+(?:\.[0-9]+){1,2}"
        observed_version_match = re.search(version_pattern, observed_version)
        expected_version_match = re.search(version_pattern, expected_version)
        observed_path = str(observed.get("cp2k_executable_path") or "")
        expected_exe_name = PurePosixPath(expected_path.replace("\\", "/")).name
        observed_exe_name = observed_path.rsplit("/", 1)[-1]
        if (
            observed_sha != expected_sha
            or not observed_version_match
            or not expected_version_match
            or observed_version_match.group(0) != expected_version_match.group(0)
            or observed_exe_name != expected_exe_name
            or str(observed.get("cp2k_check_status") or "").lower() != "passed"
        ):
            raise RealWorkflowUnavailable(
                "backend validate_input evidence differs from the exact CP2K executable/version/parser identity approved for this USER_SUPPLIED case"
            )

    def preflight_user_supplied(
        self, task: Mapping[str, Any], handoff: Mapping[str, Any],
        existing_job_id: str | None = None,
    ) -> Mapping[str, Any]:
        try:
            # Local immutable handoff/package/report/authorization/deck/dependency
            # hashes are checked on every pass. A durable Job ID changes only the
            # remote executable validation: it has already been confirmed for the
            # exact authorized package and must not be staged/checked again.
            verified = self._verify_user_supplied_handoff(task, handoff)
            self._prepared_execution = True
            base = self.preflight(task)
            if not base.get("ready"):
                return base
            if not existing_job_id:
                self._assert_confirmed_cp2k_executable(verified, task)
            return {**dict(base), "status": "USER_SUPPLIED_TECHNICAL_PREFLIGHT_PASSED",
                    "source_kind": "USER_SUPPLIED", "scientific_review": "NOT_ASSESSED",
                    "scientific_approval": "NOT_CLAIMED"}
        except (BackendCallableUnavailable, ConnectionError, TimeoutError) as exc:
            return {"ready": False, "status": "UNAVAILABLE", "reason": f"{type(exc).__name__}: {exc}"}
        except Exception as exc:
            return {"ready": False, "status": "BLOCKED", "reason": f"{type(exc).__name__}: {exc}"}

    def execute_user_supplied(
        self, task: Mapping[str, Any], handoff: Mapping[str, Any],
        existing_job_id: str | None = None, *,
        runtime_state: Mapping[str, Any] | None = None,
        on_submission_intent: Callable[[Mapping[str, Any]], None] | None = None,
        on_job_submitted: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> ExecutionResult:
        state = dict(runtime_state or {})
        persisted = state.get("user_supplied_input_handoff")
        if persisted is not None and dict(persisted) != dict(handoff):
            return ExecutionResult("FAILED_PERMANENT", job_id=existing_job_id,
                diagnostics=("persisted USER_SUPPLIED handoff differs from the explicit task handoff",),
                execution_mode="real")
        state["user_supplied_input_handoff"] = dict(handoff)
        try:
            # This remains a local read-only integrity check even when resuming
            # an already-submitted task. Never repeat remote validate_input for
            # a persisted Job ID.
            verified = self._verify_user_supplied_handoff(task, handoff)
            if not existing_job_id:
                self._assert_confirmed_cp2k_executable(verified, task)
            return self.execute(
                task, existing_job_id=existing_job_id, runtime_state=state,
                on_submission_intent=on_submission_intent, on_job_submitted=on_job_submitted,
            )
        except (BackendCallableUnavailable, ConnectionError, TimeoutError) as exc:
            return ExecutionResult(
                "UNAVAILABLE", job_id=getattr(exc, "job_id", None) or existing_job_id,
                diagnostics=(f"{type(exc).__name__}: {exc}",), execution_mode="real",
            )
        except BackendSubmissionUnknown:
            raise
        except Exception as exc:
            return ExecutionResult("FAILED_PERMANENT", job_id=existing_job_id,
                diagnostics=(f"{type(exc).__name__}: {exc}",), execution_mode="real")

    def _prepare_task(self, task: Mapping[str, Any], runtime_state: Mapping[str, Any] | None) -> dict[str, Any]:
        executor_spec = _real_cp2k_executor_spec(task.get("operation"))
        handoff = dict(runtime_state or {}).get("user_supplied_input_handoff")
        if handoff is None:
            return super()._prepare_task(task, runtime_state)
        verified = self._verify_user_supplied_handoff(task, handoff)
        case = verified["case"]
        stage = self._stage_spec(task)
        deck_relative = str(handoff["deck_path"])
        input_name = PurePosixPath(deck_relative).name
        output_files = dict(stage.get("output_files") or {})
        requested_outputs = list(output_files) or ["cp2k_output"]
        if "cp2k_output" not in requested_outputs:
            requested_outputs.insert(0, "cp2k_output")
        for required_role in executor_spec["required_output_roles"]:
            if required_role not in requested_outputs:
                requested_outputs.append(required_role)
        local_files = [{
            "path": str(verified["deck_path"]),
            "name": deck_relative,
            "role": "primary_input",
        }]
        registered_inputs = [
            {
                "artifact_id": verified["structure_ref"].artifact_id,
                "sha256": verified["structure_ref"].sha256,
                "uri": verified["structure_ref"].uri,
                "format_id": None,
            },
            {
                "artifact_id": verified["deck_ref"].artifact_id,
                "sha256": verified["deck_ref"].sha256,
                "uri": verified["deck_ref"].uri,
                "format_id": "cp2k_input",
                "staged_name": deck_relative,
            },
        ]
        dependencies = []
        for dependency in verified["dependencies"]:
            local_files.append({
                "path": str(dependency["path_object"]),
                "name": dependency["path"],
                "role": str(dependency["path"]),
            })
            dependency_ref = {
                "reference": str(dependency["artifact_id"]),
                "sha256": str(dependency["sha256"]),
                "format_id": None,
                "role": str(dependency["path"]),
                "name": str(dependency["path"]),
            }
            dependencies.append(dependency_ref)
            registered_inputs.append({
                "artifact_id": dependency["artifact_id"],
                "sha256": dependency["sha256"],
                "uri": dependency["registered_path"].as_uri(),
                "format_id": None,
                "staged_name": str(dependency["path"]),
            })
        package = verified["package"]
        authorization = verified["authorization"]
        package_digest = str(package.package_digest)
        authorization_payload = {
            "authorization_ref": str(authorization.get("authorization_id") or ""),
            "authorization_digest": str(authorization.get("authorization_digest") or ""),
            "authorization_path": str(verified.get("authorization_path") or ""),
            "package_sha256": package_digest,
            "calculation_operation": str(task["operation"]),
            "source_kind": "USER_SUPPLIED",
            # The backend verifies the same persisted confirmation record and
            # validation report that this adapter has just verified. These
            # absolute paths live only in the private local request JSON.
            "receipt": {
                "source_kind": "USER_SUPPLIED",
                "package_path": str(package.package_path),
                "authorization_path": str(verified.get("authorization_path") or ""),
                "validation_report_path": str(handoff.get("validation_report_path") or ""),
                "authorization_id": str(authorization.get("authorization_id") or ""),
                "authorization_digest": str(authorization.get("authorization_digest") or ""),
                "validation_report_digest": str(handoff.get("validation_report_digest") or ""),
                "package_digest": package_digest,
                "runtime_config_sha256": str(handoff.get("runtime_config_sha256") or ""),
                "case_id": str(handoff.get("case_id") or ""),
                "deck_sha256": str(verified["case"].get("deck_sha256") or ""),
                "dependencies": [
                    {"path": str(item["path"]), "sha256": str(item["sha256"])}
                    for item in verified["dependencies"]
                ],
                "backend_id": self.backend_id,
                "resource_profile": str(self.plan.execution.get("resources", {}).get("profile") or ""),
            },
        }
        data = {
            "structure_artifact_id": verified["structure_ref"].artifact_id,
            "structure_sha256": verified["structure_ref"].sha256,
            "cp2k_input_artifact_id": verified["deck_ref"].artifact_id,
            "cp2k_input_sha256": verified["deck_ref"].sha256,
            "registered_input_artifacts": registered_inputs,
            "local_files": local_files,
            "requested_outputs": requested_outputs,
            "input_filename": input_name,
            "calculation_operation": str(task["operation"]),
            "resource_profile": str(self.plan.execution.get("resources", {}).get("profile") or ""),
            "resources": {
                "backend_id": self.backend_id,
                "profile": str(self.plan.execution.get("resources", {}).get("profile") or ""),
            },
            "run_type": str(case["run_type"]).upper(),
            "source_kind": "USER_SUPPLIED",
            "user_supplied_input_handoff": dict(handoff),
            "authorization": authorization_payload,
            "backend_package": {
                "source_kind": "USER_SUPPLIED",
                "package_id": str(package.package_path.name),
                # Parent package digest is the user-confirmed authorization
                # scope. BackendCallableHpcAdapter derives a separate
                # execution-package digest from this case's deck/dependencies.
                "parent_package_sha256": package_digest,
                "calculation_operation": str(task["operation"]),
                "resource_profile": str(self.plan.execution.get("resources", {}).get("profile") or ""),
                "inputs": [{
                    "artifact_id": verified["deck_ref"].artifact_id,
                    "sha256": verified["deck_ref"].sha256,
                    "format_id": "cp2k_input",
                    "role": "primary_input",
                }],
                "dependencies": dependencies,
                "requested_outputs": requested_outputs,
            },
            "pipeline_reference": {
                "project_run_id": str(handoff.get("project_run_id") or ""),
                "workflow_run_id": str(handoff.get("workflow_run_id") or ""),
                "task_id": str(task["task_id"]),
                "stage_id": str(task.get("stage_id") or ""),
            },
        }
        self._prepared[str(task["task_id"])] = data
        return data

class UnavailableWorkflowAdapter:
    execution_mode = "real"

    def __init__(self, reason: str):
        self.reason = reason

    def preflight(self, task: Mapping[str, Any]) -> Mapping[str, Any]:
        return {"ready": False, "status": "UNAVAILABLE", "reason": self.reason}

    def execute(self, task: Mapping[str, Any], existing_job_id: str | None = None, **kwargs: Any) -> ExecutionResult:
        return ExecutionResult("UNAVAILABLE", job_id=existing_job_id, diagnostics=(self.reason,), execution_mode="real")

    def analyze(self, task: Mapping[str, Any], artifacts: tuple[Mapping[str, Any], ...]) -> ExecutionResult:
        return ExecutionResult("UNAVAILABLE", diagnostics=(self.reason,), execution_mode="real")


def build_real_workflow_adapter(
    plan: Any,
    project_root: str | Path,
    runtime_config: Mapping[str, Any] | str | Path,
    *,
    engine_name: str | None = None,
    **injections: Any,
) -> RealCP2KWorkflowAdapter | RealMultiEngineWorkflowAdapter | UnavailableWorkflowAdapter:
    """Dispatch explicitly to CP2K or the ORCA/LAMMPS real workflow.

    Existing CP2K construction is intentionally unchanged. Unknown, missing or
    conflicting engine bindings return an explicit UNAVAILABLE adapter; there
    is no engine-to-CP2K fallback.
    """
    try:
        from .calculation_input import resolve_plan_backend_id
        selected = str(engine_name or resolve_plan_backend_id(plan)).strip().casefold()
        declared = resolve_plan_backend_id(plan)
        if selected != declared:
            raise RealWorkflowUnavailable(
                f"explicit engine_name {selected!r} conflicts with CalculationPlan backend {declared!r}"
            )
        if selected == "cp2k":
            return RealCP2KWorkflowAdapter(plan, project_root, runtime_config, **injections)
        if selected in {"orca", "lammps"}:
            return RealMultiEngineWorkflowAdapter(
                plan, project_root, runtime_config, engine_name=selected, **injections
            )
        raise RealWorkflowUnavailable(
            f"no real workflow adapter is registered for engine_name={selected!r}; CP2K fallback is disabled"
        )
    except Exception as exc:
        return UnavailableWorkflowAdapter(str(exc))


class RealMultiEngineWorkflowAdapter:
    """Real ORCA/LAMMPS workflow over the existing input and native-HPC contracts.

    The adapter deliberately does not inherit from RealCP2KWorkflowAdapter:
    ORCA and LAMMPS have different input artifacts, runtime validation and
    output semantics. They still share the versioned native HPC callable.
    """

    execution_mode = "real"

    def __init__(
        self,
        plan: Any,
        project_root: str | Path,
        runtime_config: Mapping[str, Any] | str | Path,
        *,
        engine_name: str,
        hpc_backend: Any | None = None,
        command_runner: Any | None = None,
    ):
        from .calculation_input import get_calculation_input_backend, resolve_plan_backend_id
        from .hpc_callable import BackendCallableHpcAdapter

        selected = str(engine_name or "").strip().casefold()
        if selected not in {"orca", "lammps"}:
            raise RealWorkflowUnavailable(
                "RealMultiEngineWorkflowAdapter accepts only explicit engine_name='orca' or 'lammps'"
            )
        if not callable(getattr(plan, "as_dict", None)) or not getattr(plan, "sha256", None):
            raise RealWorkflowUnavailable("a frozen CalculationPlan with as_dict() and sha256 is required")
        plan_engine = resolve_plan_backend_id(plan)
        if plan_engine != selected:
            raise RealWorkflowUnavailable(
                f"engine_name {selected!r} does not match CalculationPlan input backend {plan_engine!r}"
            )
        operations = {
            str(stage.get("operation") or "").strip().casefold()
            for stage in (getattr(plan, "calculations", ()) or ())
            if isinstance(stage, Mapping)
        }
        if not operations or any(not operation.startswith(selected + ".") for operation in operations):
            raise RealWorkflowUnavailable(
                f"CalculationPlan operations do not consistently belong to engine {selected!r}"
            )
        validator = getattr(plan, "validate", None)
        if callable(validator):
            plan_issues = list(validator())
            if plan_issues:
                raise RealWorkflowUnavailable(
                    "frozen CalculationPlan validation failed: " + "; ".join(str(item) for item in plan_issues)
                )
        else:
            require_valid = getattr(plan, "require_valid", None)
            if callable(require_valid):
                require_valid()
            else:
                raise RealWorkflowUnavailable(
                    "frozen CalculationPlan must expose validate() or require_valid()"
                )

        self.plan = plan
        self.plan_sha256 = str(plan.sha256)
        self.engine_name = selected
        self.input_backend = get_calculation_input_backend(selected)
        self.project_root = Path(project_root).expanduser().resolve()
        if not self.project_root.is_dir():
            raise RealWorkflowUnavailable(f"project_root does not exist: {self.project_root}")
        plan_root = Path(str(getattr(plan, "project_root", "") or "")).expanduser().resolve()
        if plan_root != self.project_root:
            raise RealWorkflowUnavailable(
                "CLI project_root must match the frozen CalculationPlan.project_root"
            )
        if isinstance(runtime_config, (str, Path)):
            self.runtime = load_runtime_config(runtime_config)
        else:
            self.runtime = dict(runtime_config)
        configured_root = Path(
            (self.runtime.get("data_analysis") or {}).get("project_root") or self.project_root
        ).expanduser().resolve()
        if configured_root != self.project_root:
            raise RealWorkflowUnavailable(
                "CLI project_root must match data_analysis.project_root in runtime.local.json"
            )
        self.active_project_root = Path(
            self.runtime.get("active_project_root") or self.project_root
        ).expanduser().resolve()
        if not self.active_project_root.is_dir():
            raise RealWorkflowUnavailable(
                f"active local HPC project root does not exist: {self.active_project_root}"
            )

        self.backend_id = str(self.plan.execution.get("backend") or "").strip()
        profile_ref = (self.plan.execution.get("resources") or {}).get("profile")
        if not profile_ref:
            raise RealWorkflowUnavailable("CalculationPlan execution.resources.profile is required")
        try:
            self.backend_config, self.resources = validate_runtime_for_backend(
                self.runtime, self.backend_id, str(profile_ref)
            )
        except Exception as exc:
            raise RealWorkflowUnavailable(str(exc)) from exc
        if hpc_backend is not None:
            self.hpc = hpc_backend
        else:
            self.hpc = BackendCallableHpcAdapter(
                self.backend_id, self.backend_config,
                project_root=self.active_project_root,
                command_runner=command_runner,
            )
        if not callable(getattr(getattr(self.hpc, "client", None), "invoke", None)):
            raise RealWorkflowUnavailable(
                "multi-engine real execution requires the configured BackendCallableHpcAdapter client"
            )
        self.resource_profile = str(profile_ref)
        self._prepared: dict[str, dict[str, Any]] = {}
        self._validated: dict[str, dict[str, Any]] = {}

    def _assert_frozen_plan(self) -> None:
        current = str(getattr(self.plan, "sha256", "") or "")
        if current != self.plan_sha256:
            raise RealWorkflowUnavailable(
                "CalculationPlan changed after the real multi-engine adapter was created"
            )

    def _stage_spec(self, task: Mapping[str, Any]) -> dict[str, Any]:
        operation = str(task.get("operation") or "").strip().casefold()
        if not operation.startswith(self.engine_name + "."):
            raise RealWorkflowUnavailable(
                f"task operation {operation!r} does not belong to engine {self.engine_name!r}"
            )
        stage_id = str(task.get("stage_id") or "")
        stage = next(
            (item for item in self.plan.calculations if str(item.get("id") or "") == stage_id),
            None,
        )
        if stage is None:
            matches = [
                item for item in self.plan.calculations
                if str(item.get("operation") or "").strip().casefold() == operation
            ]
            if len(matches) != 1:
                raise RealWorkflowUnavailable(
                    f"CalculationPlan has no unique stage declaration for {operation!r}"
                )
            stage = matches[0]
        if str(stage.get("operation") or "").strip().casefold() != operation:
            raise RealWorkflowUnavailable(
                "Workflow task operation differs from the frozen CalculationPlan stage"
            )
        return dict(stage)

    def _engine_version(self, stage: Mapping[str, Any], task: Mapping[str, Any]) -> str:
        version = str(stage.get("tool_version") or task.get("tool_version") or "").strip()
        if self.engine_name == "orca":
            accepted = {"5.0.1", "5.0.4", "6.1.0"}
        else:
            accepted = {"7 Aug 2019", "22 Jul 2025", "4 Jul 2026"}
        if version not in accepted:
            raise BackendCallableBlocked(
                f"{self.engine_name.upper()} runtime version {version or '(missing)'!r} is not an explicitly supported frozen-plan target"
            )
        return version

    @staticmethod
    def _safe_task_component(task_id: str) -> str:
        import re
        value = str(task_id or "")
        if not value or not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", value) or value in {".", ".."}:
            raise RealWorkflowUnavailable("task_id must be a safe filesystem component")
        return value

    @staticmethod
    def _artifact_id(task_id: str, role: str, digest: str) -> str:
        from .hpc_callable import canonical_sha256
        return "PIPE-" + canonical_sha256({
            "task_id": str(task_id), "role": str(role), "sha256": str(digest),
        })[:24].upper()

    def _requested_outputs(self, stage: Mapping[str, Any]) -> list[str]:
        raw = stage.get("output_files")
        if isinstance(raw, Mapping):
            values = list(raw.keys())
        elif isinstance(raw, (list, tuple)):
            values = list(raw)
        else:
            values = list(stage.get("outputs") or [])
        if not values:
            values = ["orca_output" if self.engine_name == "orca" else "lammps_output"]
        result = [str(item).strip() for item in values]
        if any(not item for item in result) or len(set(result)) != len(result):
            raise RealWorkflowUnavailable("CalculationPlan output role declarations must be non-empty and unique")
        return result

    def _build_generated_package(
        self,
        task: Mapping[str, Any],
        stage: Mapping[str, Any],
        records: list[dict[str, Any]],
    ) -> dict[str, Any]:
        primary = next((item for item in records if item.get("role") == "primary_input"), None)
        if primary is None:
            raise RealWorkflowUnavailable("generated multi-engine package has no primary input")
        inputs = [{
            "artifact_id": primary["artifact_id"],
            "sha256": primary["sha256"],
            "format_id": primary["format_id"],
            "role": "primary_input",
            "name": primary["name"],
            "local_path": primary["path"],
        }]
        dependencies = []
        local_files = []
        artifact_refs = []
        from .models import ArtifactRef
        for item in records:
            local_files.append({
                "path": item["path"], "name": item["name"], "role": item["role"],
            })
            artifact_refs.append(ArtifactRef(
                artifact_id=item["artifact_id"],
                sha256=item["sha256"],
                format_id=item["format_id"],
                uri=Path(item["path"]).resolve(strict=True).as_uri(),
                source_system="Computation--pipeline:generated",
            ))
            if item["role"] != "primary_input":
                dependencies.append({
                    "reference": "sha256:" + item["sha256"],
                    "sha256": item["sha256"],
                    "format_id": item["format_id"],
                    "role": item["role"],
                    "name": item["name"],
                    "local_path": item["path"],
                })
        package = {
            "engine_name": self.engine_name,
            "calculation_operation": str(task["operation"]),
            "resource_profile": self.resource_profile,
            "inputs": inputs,
            "dependencies": dependencies,
            "requested_outputs": self._requested_outputs(stage),
        }
        pipeline_reference = {
            "task_id": str(task["task_id"]),
            "stage_id": str(task.get("stage_id") or stage.get("id") or ""),
        }
        for key, value in (
            ("project_run_id", task.get("project_run_id")),
            ("workflow_run_id", task.get("workflow_run_id") or task.get("run_id")),
        ):
            if value:
                pipeline_reference[key] = str(value)
        return {
            "backend_package": package,
            "local_files": local_files,
            "input_filename": primary["name"],
            "calculation_operation": str(task["operation"]),
            "resource_profile": self.resource_profile,
            "requested_outputs": list(package["requested_outputs"]),
            "engine_name": self.engine_name,
            "engine_version": str(stage.get("tool_version") or task.get("tool_version") or ""),
            "pipeline_reference": pipeline_reference,
            "registered_input_artifacts": [
                {
                    "artifact_id": item["artifact_id"],
                    "sha256": item["sha256"],
                    "format_id": item["format_id"],
                    "staged_name": item["name"],
                }
                for item in records
            ],
            "_artifact_refs": tuple(artifact_refs),
            "generated_inputs": [dict(item) for item in records],
            "calculation_plan_sha256": self.plan_sha256,
        }

    def _restore_generated(self, task: Mapping[str, Any], stage: Mapping[str, Any], state: Mapping[str, Any]) -> dict[str, Any] | None:
        saved = state.get("generated_inputs")
        if (
            state.get("calculation_plan_sha256") != self.plan_sha256
            or state.get("engine_name") != self.engine_name
            or not isinstance(saved, list) or not saved
        ):
            return None
        records: list[dict[str, Any]] = []
        for item in saved:
            if not isinstance(item, Mapping):
                return None
            path_raw = item.get("path")
            path = Path(str(path_raw or "")).expanduser()
            if path.is_symlink() or not path.is_file():
                return None
            resolved = path.resolve(strict=True)
            digest = _sha(resolved)
            if digest != str(item.get("sha256") or ""):
                raise RealWorkflowUnavailable(
                    f"persisted generated input {item.get('name')!r} changed after its SHA-256 receipt"
                )
            records.append({
                "path": str(resolved), "name": str(item.get("name") or resolved.name),
                "role": str(item.get("role") or ""), "sha256": digest,
                "format_id": str(item.get("format_id") or ""),
                "artifact_id": str(item.get("artifact_id") or self._artifact_id(str(task["task_id"]), str(item.get("role") or ""), digest)),
            })
        if not any(item["role"] == "primary_input" for item in records):
            return None
        return self._build_generated_package(task, stage, records)

    def _prepare_task(
        self, task: Mapping[str, Any], runtime_state: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        self._assert_frozen_plan()
        task_id = str(task.get("task_id") or "")
        if not task_id:
            raise RealWorkflowUnavailable("Workflow task_id is required")
        cached = self._prepared.get(task_id)
        if cached is not None:
            return cached
        stage = self._stage_spec(task)
        self._engine_version(stage, task)
        restored = self._restore_generated(task, stage, dict(runtime_state or {}))
        if restored is not None:
            self._prepared[task_id] = restored
            return restored

        from .hpc_callable import local_file_descriptor
        plan_component = self._safe_task_component(str(self.plan.plan_id))
        work_root = self.project_root / ".pipeline" / "real-workflow" / plan_component
        task_root = work_root / self._safe_task_component(task_id)
        for directory in (self.project_root / ".pipeline", work_root, task_root):
            if directory.is_symlink():
                raise RealWorkflowUnavailable(f"refusing symlinked multi-engine output directory: {directory}")
            directory.mkdir(parents=True, exist_ok=True)
            resolved = directory.resolve(strict=True)
            try:
                resolved.relative_to(self.project_root)
            except ValueError as exc:
                raise RealWorkflowUnavailable("generated input directory escapes project_root") from exc

        input_name = "input.inp" if self.engine_name == "orca" else "in.lammps"
        input_path = task_root / input_name
        saved_manifest = task_root / ".pipeline-generated-inputs.json"
        if saved_manifest.is_symlink():
            raise RealWorkflowUnavailable("generated-input receipt must not be a symlink")
        if saved_manifest.is_file():
            try:
                saved = json.loads(saved_manifest.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise RealWorkflowUnavailable("persisted generated-input receipt is unreadable") from exc
            if not isinstance(saved, Mapping):
                raise RealWorkflowUnavailable("persisted generated-input receipt is invalid")
            restored = self._restore_generated(task, stage, saved)
            if restored is not None:
                self._prepared[task_id] = restored
                return restored
        if input_path.exists() or input_path.is_symlink():
            raise RealWorkflowUnavailable(
                f"refusing to overwrite existing generated input {input_path}; its immutable receipt is missing or stale"
            )
        context: dict[str, Any] = {
            "resources": dict(self.plan.execution.get("resources") or {}),
            "operation": str(task["operation"]),
            "calculation_plan": self.plan,
            "target_runtime": dict(self.plan.execution.get("target_runtime") or {}),
        }
        if self.engine_name == "lammps":
            context["output_path"] = str(input_path)
        try:
            generated = self.input_backend.generate_input(self.plan, stage, context=context)
            payload = generated.encode("utf-8") if isinstance(generated, str) else bytes(generated)
            with input_path.open("xb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
        except Exception:
            input_path.unlink(missing_ok=True)
            raise

        records: list[dict[str, Any]] = []
        primary_descriptor = local_file_descriptor(
            input_path,
            role="primary_input",
            format_id="orca_input" if self.engine_name == "orca" else "lammps_input",
            name=input_name,
        )
        primary_digest = primary_descriptor["sha256"]
        records.append({
            "path": primary_descriptor["local_path"], "name": input_name,
            "role": "primary_input", "sha256": primary_digest,
            "format_id": primary_descriptor["format_id"],
            "artifact_id": self._artifact_id(task_id, "primary_input", primary_digest),
        })

        generated_sidecars = tuple(getattr(generated, "generated_artifacts", ()) or ())
        for item in generated_sidecars:
            if not isinstance(item, Mapping):
                raise RealWorkflowUnavailable("input backend returned an invalid generated sidecar descriptor")
            sidecar = Path(str(item.get("path") or "")).expanduser()
            if sidecar.is_symlink() or not sidecar.is_file():
                raise RealWorkflowUnavailable("generated LAMMPS sidecar is missing or symlinked")
            sidecar = sidecar.resolve(strict=True)
            try:
                sidecar.relative_to(task_root.resolve(strict=True))
            except ValueError as exc:
                raise RealWorkflowUnavailable("generated LAMMPS sidecar escapes its task workspace") from exc
            role = str(item.get("role") or "")
            if not role:
                raise RealWorkflowUnavailable("generated LAMMPS sidecar has no declared role")
            descriptor = local_file_descriptor(
                sidecar, role=role,
                format_id="lammps_data" if role == "structure_data" else "lammps_potential",
                name=sidecar.name,
            )
            if item.get("sha256") and item["sha256"] != descriptor["sha256"]:
                raise RealWorkflowUnavailable(f"generated sidecar {sidecar.name!r} SHA-256 receipt mismatch")
            records.append({
                "path": descriptor["local_path"], "name": sidecar.name,
                "role": role, "sha256": descriptor["sha256"],
                "format_id": descriptor["format_id"],
                "artifact_id": self._artifact_id(task_id, role + ":" + sidecar.name, descriptor["sha256"]),
            })
        if self.engine_name == "lammps" and not any(item["role"] == "structure_data" for item in records):
            raise RealWorkflowUnavailable("LAMMPS generation must produce the paired structure.data sidecar")
        prepared = self._build_generated_package(task, stage, records)
        receipt = {
            "engine_name": self.engine_name,
            "calculation_plan_sha256": self.plan_sha256,
            "generated_inputs": records,
        }
        try:
            with saved_manifest.open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(receipt, stream, ensure_ascii=False, sort_keys=True, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError as exc:
            raise RealWorkflowUnavailable("generated-input receipt already exists; refusing to replace it") from exc
        self._prepared[task_id] = prepared
        return prepared

    def _manifest(
        self, task: Mapping[str, Any], prepared: Mapping[str, Any],
        runtime_state: Mapping[str, Any] | None = None,
        authorization: Mapping[str, Any] | None = None,
    ) -> Any:
        from .models import HpcTaskManifest
        payload = {
            key: value for key, value in prepared.items()
            if key != "_artifact_refs"
        }
        payload["pipeline_reference"] = dict(prepared["pipeline_reference"])
        payload["authorization"] = dict(authorization or {})
        state = dict(runtime_state or {})
        payload["resource_overrides"] = dict(state.get("resource_overrides") or {})
        return HpcTaskManifest(
            str(task["task_id"]),
            tuple(prepared["_artifact_refs"]),
            payload=payload,
        )

    def _call_package(
        self, operation: str, task: Mapping[str, Any], prepared: Mapping[str, Any],
        *, authorization: Mapping[str, Any] | None = None,
        prepared_reference: str | None = None,
        backend_job_reference: Mapping[str, Any] | None = None,
    ) -> Any:
        from .hpc_callable import package_identity, stable_idempotency_key
        package = dict(prepared["backend_package"])
        _package_id, digest = package_identity(package)
        pipeline_reference = dict(prepared["pipeline_reference"])
        idempotency_key = stable_idempotency_key(self.backend_id, pipeline_reference, digest)
        invocation_id = "inv-" + uuid.uuid5(uuid.NAMESPACE_URL, idempotency_key).hex
        if operation == "validate_input":
            invocation_id += "-validate"
            idempotency_key = hashlib.sha256((idempotency_key + ":validate_input").encode("utf-8")).hexdigest()
        return self.hpc.client.invoke(
            operation,
            invocation_id=invocation_id,
            idempotency_key=idempotency_key,
            pipeline_reference=pipeline_reference,
            package=package,
            package_sha256=digest,
            authorization=dict(authorization or {}) if authorization is not None else None,
            prepared_reference=prepared_reference,
            backend_job_reference=dict(backend_job_reference) if backend_job_reference is not None else None,
            engine_name=self.engine_name,
        )

    def preflight(self, task: Mapping[str, Any]) -> Mapping[str, Any]:
        from .hpc_callable import extract_supported_operations, package_identity
        task_id = str(task.get("task_id") or "")
        try:
            self._assert_frozen_plan()
            prepared = self._prepare_task(task)
            pipe_ref = dict(prepared["pipeline_reference"])
            caps = self.hpc.client.invoke(
                "capabilities",
                invocation_id="inv-capabilities-" + self.engine_name,
                idempotency_key=hashlib.sha256(
                    (self.backend_id + ":" + self.engine_name + ":capabilities").encode("utf-8")
                ).hexdigest(),
                pipeline_reference=pipe_ref,
                engine_name=self.engine_name,
            )
            available = extract_supported_operations(caps)
            required = {"capabilities", "preflight", "prepare", "submit", "status", "reconcile", "collect"}
            # UCAS implements engine-specific ORCA/LAMMPS validate_input. BeiLong's
            # shared validate_input remains CP2K-only; its ORCA/LAMMPS executable
            # evidence is checked by its persisted USER_SUPPLIED owner report at submit.
            if self.backend_id == "ucas":
                required.add("validate_input")
            missing = sorted(required - available)
            if missing:
                raise BackendCallableBlocked(
                    "selected HPC callable is missing required multi-engine operation(s): " + ", ".join(missing)
                )
            caps_data = (caps.raw or {}).get("capabilities") or {}
            engine_names = (
                caps_data.get("engine_names")
                or caps_data.get("supported_engine_names")
                or caps_data.get("supported_engines")
                if isinstance(caps_data, Mapping) else None
            )
            if isinstance(engine_names, (list, tuple, set)) and self.engine_name not in {
                str(item).strip().casefold() for item in engine_names
            }:
                raise BackendCallableBlocked(
                    f"selected HPC callable does not declare engine {self.engine_name!r}"
                )

            preflight = self._call_package("preflight", task, prepared)
            if preflight.state != "READY":
                detail = "; ".join(
                    str(item.get("message") or item.get("code") or "preflight blocked")
                    for item in preflight.diagnostics
                )
                raise BackendCallableBlocked(
                    f"{self.backend_id} {self.engine_name} package preflight returned {preflight.state}: {detail}"
                )
            if self.backend_id == "ucas":
                validation = self._call_package("validate_input", task, prepared)
                if validation.state != "VALIDATED":
                    detail = "; ".join(
                        str(item.get("message") or item.get("code") or "input validation blocked")
                        for item in validation.diagnostics
                    )
                    raise BackendCallableBlocked(
                        f"{self.backend_id} {self.engine_name} engine-specific validate_input returned {validation.state}: {detail}"
                    )
                validation_receipt = dict(validation.raw or {})
            else:
                # BeiLong's validate_input route is CP2K-specific. Its
                # ORCA/LAMMPS validation evidence must be present in the
                # existing owner-issued validation report; never run CP2K
                # --check against a non-CP2K deck or fabricate that report.
                validation_receipt = {
                    "status": "OWNER_VALIDATION_REPORT_REQUIRED",
                    "engine_name": self.engine_name,
                    "source": "BeiLong_HPC existing owner authorization gate",
                }
            self._validated[task_id] = validation_receipt
            _package_id, digest = package_identity(prepared["backend_package"])
            return {
                "ready": True,
                "status": "READY",
                "backend": self.backend_id,
                "engine_name": self.engine_name,
                "resource_profile": self.resource_profile,
                "package_sha256": digest,
                "input_files": [
                    {"role": item["role"], "name": item["name"], "sha256": item["sha256"]}
                    for item in prepared["generated_inputs"]
                ],
                "validation": dict(validation_receipt),
                "execution_mode": "real",
            }
        except BackendCallableBlocked as exc:
            return {"ready": False, "status": "BLOCKED", "reason": str(exc)}
        except BackendCallableUnavailable as exc:
            return {"ready": False, "status": "UNAVAILABLE", "reason": str(exc)}
        except Exception as exc:
            return {
                "ready": False, "status": "BLOCKED",
                "reason": f"{type(exc).__name__}: {exc}",
            }

    def execute(
        self,
        task: Mapping[str, Any],
        existing_job_id: str | None = None,
        *,
        runtime_state: Mapping[str, Any] | None = None,
        on_submission_intent: Callable[[Mapping[str, Any]], None] | None = None,
        on_job_submitted: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> ExecutionResult:
        from .hpc_callable import (
            BackendSubmissionUnknown, BackendCallableBlocked, BackendCallableUnavailable,
        )
        from .models import HpcState, JobReference
        task_id = str(task["task_id"])
        state = dict(runtime_state or {})
        try:
            self._assert_frozen_plan()
            prepared = self._prepare_task(task, state)
            if task_id not in self._validated:
                preflight = self.preflight(task)
                if not preflight.get("ready"):
                    status = str(preflight.get("status") or "BLOCKED")
                    return ExecutionResult(
                        status="UNAVAILABLE" if status == "UNAVAILABLE" else "BLOCKED",
                        diagnostics=(str(preflight.get("reason") or "multi-engine preflight failed"),),
                        execution_mode="real",
                        runtime={
                            "engine_name": self.engine_name,
                            "calculation_plan_sha256": self.plan_sha256,
                            "generated_inputs": list(prepared["generated_inputs"]),
                        },
                    )

            authorization = state.get("authorization") or state.get("owner_authorization") or task.get("authorization")
            authorization = dict(authorization) if isinstance(authorization, Mapping) else {}
            manifest = self._manifest(task, prepared, state, authorization)
            persisted_job_ref = state.get("backend_job_reference")
            if existing_job_id:
                self.hpc.attach_task(
                    manifest,
                    prepared_reference=state.get("prepared_reference"),
                    runtime_state=state,
                    backend_job_reference=persisted_job_ref or {"opaque_id": str(existing_job_id)},
                )
                job = JobReference(str(existing_job_id), task_id, self.backend_id)
            elif state.get("submission_intent"):
                self.hpc.attach_task(
                    manifest,
                    prepared_reference=state.get("prepared_reference"),
                    runtime_state=state,
                    backend_job_reference=persisted_job_ref,
                )
                found = self.hpc.reconcile_submission(
                    str(state.get("invocation_id") or ""),
                    str(state.get("idempotency_key") or ""),
                    dict(state.get("pipeline_reference") or prepared["pipeline_reference"]),
                    str(state.get("package_sha256") or ""),
                )
                if not found:
                    raise BackendSubmissionUnknown(
                        self.backend_id,
                        str(state.get("invocation_id") or ""),
                        str(state.get("idempotency_key") or ""),
                        "The prior multi-engine submit remains uncertain; reconcile this invocation and do not resubmit.",
                    )
                job = JobReference(str(found), task_id, self.backend_id)
                if on_job_submitted:
                    on_job_submitted(str(found), self.hpc.execution_state(task_id))
            else:
                persisted_prepared = state.get("prepared_reference")
                if persisted_prepared:
                    self.hpc.attach_task(
                        manifest,
                        prepared_reference=str(persisted_prepared),
                        runtime_state=state,
                        backend_job_reference=persisted_job_ref,
                    )
                else:
                    self.hpc.stage_inputs(manifest)
                if not authorization:
                    receipt = self.hpc.execution_state(task_id)
                    return ExecutionResult(
                        status="BLOCKED",
                        diagnostics=(
                            "Owner authorization is required after successful preflight, engine-specific validation and prepare; no scheduler submission was attempted.",
                        ),
                        execution_mode="real",
                        runtime={
                            **receipt,
                            "engine_name": self.engine_name,
                            "calculation_plan_sha256": self.plan_sha256,
                            "generated_inputs": list(prepared["generated_inputs"]),
                            "validation": dict(self._validated.get(task_id) or {}),
                        },
                    )
                job = self.hpc.submit(
                    manifest,
                    on_submission_intent=on_submission_intent,
                    on_job_submitted=on_job_submitted,
                )

            status = self.hpc.get_status(job)
            receipt = self.hpc.execution_state(task_id)
            runtime = {
                **receipt,
                "engine_name": self.engine_name,
                "calculation_plan_sha256": self.plan_sha256,
                "generated_inputs": list(prepared["generated_inputs"]),
                "validation": dict(self._validated.get(task_id) or state.get("validation") or {}),
            }
            if status.state in {HpcState.SUBMITTED, HpcState.QUEUED, HpcState.RUNNING, HpcState.UNKNOWN}:
                normalized = {
                    HpcState.SUBMITTED: "SUBMITTED",
                    HpcState.QUEUED: "QUEUED",
                    HpcState.RUNNING: "RUNNING",
                    HpcState.UNKNOWN: "UNAVAILABLE",
                }[status.state]
                return ExecutionResult(
                    status=normalized,
                    job_id=job.job_id,
                    scheduler_state=str(status.scheduler_state or normalized),
                    diagnostics=tuple(item.message for item in status.diagnostics),
                    execution_mode="real",
                    runtime=runtime,
                )
            record = self.hpc.get_record(job)
            if str(record.scheduler_state).upper() != "COMPLETED":
                terminal = str(record.scheduler_state or status.scheduler_state).upper()
                outcome = "CANCELLED" if terminal == "CANCELLED" else (
                    "FAILED_PERMANENT" if terminal in {"FAILED", "TIMEOUT", "OUT_OF_MEMORY"} else "FAILED_INFRASTRUCTURE"
                )
                return ExecutionResult(
                    status=outcome,
                    job_id=job.job_id,
                    scheduler_state=terminal,
                    application_exit_code=record.application_exit_code,
                    diagnostics=(f"Backend reports terminal state {terminal}; automatic resubmission is prohibited.",),
                    execution_mode="real",
                    runtime=runtime,
                )
            if record.application_exit_code is None:
                return ExecutionResult(
                    status="INTERRUPTED_RECOVERY",
                    job_id=job.job_id,
                    scheduler_state="COMPLETED",
                    diagnostics=("Backend completion lacks application exit evidence; query the same opaque job reference again.",),
                    execution_mode="real",
                    runtime=runtime,
                )
            if record.application_exit_code != 0:
                return ExecutionResult(
                    status="FAILED_PERMANENT",
                    job_id=job.job_id,
                    scheduler_state="COMPLETED",
                    application_exit_code=record.application_exit_code,
                    diagnostics=(f"{self.engine_name.upper()} application returned a non-zero exit code.",),
                    execution_mode="real",
                    runtime=runtime,
                )
            output_roles = list(prepared["requested_outputs"])
            staged = tuple(self.hpc.retrieve_selected_outputs(job, output_roles))
            if len(staged) != len(output_roles):
                raise RealWorkflowUnavailable(
                    "backend collect count does not match the declared output role list"
                )
            integrity = self.hpc.verify_hashes(staged)
            if not integrity.verified:
                raise RealWorkflowUnavailable(
                    "collected multi-engine output failed SHA-256 verification: " + "; ".join(integrity.failures)
                )
            outputs = [
                {"artifact_id": item.artifact_id, "sha256": item.sha256, "kind": role}
                for role, item in zip(output_roles, staged)
            ]
            return ExecutionResult(
                status="COMPLETED",
                job_id=job.job_id,
                scheduler_state="COMPLETED",
                application_exit_code=0,
                output_artifacts=tuple(outputs),
                converged=None,
                qc={
                    "status": "NOT_ASSESSED",
                    "engine": self.engine_name,
                    "note": "Execution and byte integrity were verified; scientific QC and owner acceptance remain separate gates.",
                },
                diagnostics=(),
                execution_mode="real",
                runtime=runtime,
            )
        except BackendSubmissionUnknown:
            raise
        except BackendCallableBlocked as exc:
            return ExecutionResult(
                status="BLOCKED", diagnostics=(str(exc),), execution_mode="real",
                runtime={
                    "engine_name": self.engine_name,
                    "calculation_plan_sha256": self.plan_sha256,
                    "generated_inputs": list(self._prepared.get(task_id, {}).get("generated_inputs") or []),
                },
            )
        except BackendCallableUnavailable as exc:
            return ExecutionResult(
                status="UNAVAILABLE", diagnostics=(str(exc),), execution_mode="real",
            )
        except Exception as exc:
            return ExecutionResult(
                status="FAILED_PERMANENT",
                diagnostics=(f"{type(exc).__name__}: {exc}",),
                execution_mode="real",
            )

    def analyze(self, task: Mapping[str, Any], artifacts: tuple[Mapping[str, Any], ...]) -> ExecutionResult:
        return ExecutionResult(
            status="COMPLETED",
            output_artifacts=tuple(dict(item) for item in artifacts),
            qc={"status": "NOT_ASSESSED", "engine": self.engine_name},
            diagnostics=("Data_analysis post-processing is a separate engine-specific integration step.",),
            execution_mode="real",
        )


