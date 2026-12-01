"""Real CP2K workflow bridge: CST builder → Skill HPC → Data_analysis Artifact/Evidence."""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import unquote, urlparse

from .hpc_runtime import (
    BeiLongHPCAdapter, UCASHPCAdapter, HpcRuntimeError, SubmissionUnknown,
    render_beilong_cp2k_script, render_ucas_cp2k_script, sha256_file,
)
from .models import (
    AnalysisRequest, ArtifactRef, CSTTaskRequest, HpcTaskManifest, TaskStatus,
)
from .real_adapters import RealCSTAdapter, RealDataAnalysisAdapter, load_data_analysis_api
from .runtime_config import load_runtime_config, validate_runtime_for_backend
from .workflow import ExecutionResult
from .prepared_input import validate_prepared_input_handoff
from .job_records import JOB_RECORD_SCHEMA_VERSION


class RealWorkflowUnavailable(RuntimeError):
    pass


def _add_source_root(path: str | None) -> None:
    if not path:
        return
    root = Path(path).expanduser().resolve(strict=True)
    candidates = [root, root / "src"]
    for candidate in candidates:
        if candidate.is_dir() and str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))


def _sha(path: Path) -> str:
    return sha256_file(path)


def _pipeline_producer_identity() -> dict[str, str]:
    """Identify the exact Pipeline checkout that is issuing the Job Analysis request."""
    repository_root = Path(__file__).resolve().parents[1]

    def git_value(*args: str) -> str | None:
        try:
            completed = subprocess.run(
                ["git", "-C", str(repository_root), *args],
                check=True, capture_output=True, text=True, timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        value = completed.stdout.strip()
        return value or None

    repository = os.environ.get("GITHUB_REPOSITORY") or "Tuzhidingdong/Computation--pipeline"
    branch = (
        os.environ.get("GITHUB_HEAD_REF")
        or os.environ.get("GITHUB_REF_NAME")
        or git_value("branch", "--show-current")
    )
    commit = git_value("rev-parse", "HEAD") or os.environ.get("GITHUB_SHA")
    if not branch:
        raise RealWorkflowUnavailable(
            "Cannot identify the Pipeline producer branch; set GITHUB_HEAD_REF/GITHUB_REF_NAME or run from a named Git branch."
        )
    if not commit or not re.fullmatch(r"[0-9a-fA-F]{40,64}", commit):
        raise RealWorkflowUnavailable(
            "Cannot identify the exact Pipeline producer commit; refusing an untraceable Job Analysis request."
        )
    return {
        "pipeline_repository": repository,
        "pipeline_branch": branch,
        "pipeline_commit": commit.lower(),
        "job_record_schema_version": JOB_RECORD_SCHEMA_VERSION,
    }


def _file_uri_path(uri: str) -> Path:
    parsed = urlparse(uri or "")
    if parsed.scheme != "file":
        raise RealWorkflowUnavailable("expected a local file URI from the HPC staging adapter")
    value = unquote(parsed.path)
    if os.name == "nt" and len(value) >= 3 and value[0] == "/" and value[2] == ":":
        value = value[1:]
    return Path(value)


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
        self.backend_config["resource_profile"] = dict(self.resources)
        self.backend_config["basis_file_name"] = str(method_cfg["basis_file_name"])
        geo_opt_stage = next(x for x in self.plan.calculations if x.get("operation") == "cp2k.geo_opt")
        self.backend_config["required_cp2k_version"] = str(geo_opt_stage["tool_version"])
        self.backend_config["potential_file_name"] = str(method_cfg["potential_file_name"])
        if hpc_backend is not None:
            self.hpc = hpc_backend
        else:
            common = {
                "local_project_root": self.active_project_root,
                "command_runner": command_runner,
                "command_timeout_seconds": self.backend_config.get("command_timeout_seconds", 45),
            }
            if self.backend_id == "beilong":
                self.hpc = BeiLongHPCAdapter(self.backend_config, **common)
            elif self.backend_id == "ucas":
                self.hpc = UCASHPCAdapter(self.backend_config, **common)
            else:
                raise RealWorkflowUnavailable(
                    f"Unsupported HPC backend {self.backend_id!r}; registered backends: beilong, ucas"
                )
        self._prepared: dict[str, dict[str, Any]] = {}
        self.initial_structure_ref: ArtifactRef | None = None
        self._run_context: dict[str, dict[str, Any]] = {}
        self._preflight_error: str | None = None

    def preflight(self, task: Mapping[str, Any]) -> Mapping[str, Any]:
        try:
            if not self.project_root.is_dir():
                raise RealWorkflowUnavailable(f"Data_analysis project root does not exist: {self.project_root}")
            if not self.active_project_root.is_dir():
                raise RealWorkflowUnavailable(
                    f"Active local HPC project root does not exist: {self.active_project_root}"
                )
            # Validate exact public upstream callables without creating Artifacts or submitting jobs.
            builder_cls, workflows, _style = self.cst._load_components()
            prepared_mode = bool(getattr(self, "_prepared_execution", False))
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
            if task.get("operation") not in {"cp2k.geo_opt", "cp2k.energy"}:
                raise RealWorkflowUnavailable(f"no real CP2K executor is registered for {task.get('operation')!r}")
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
        if runtime_state and runtime_state.get("prepared_input_handoff"):
            return self._prepare_prepared_task(task, runtime_state)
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
        atoms, cell = self._read_structure(structure, read_index=-1 if task["operation"] == "cp2k.energy" else 0)
        method = dict(self.plan.method)
        kind_defs = dict(method["kind_definitions"])
        stage_type = "GEO_OPT" if task["operation"] == "cp2k.geo_opt" else "ENERGY"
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
            {"path": str(resolved_input), "name": input_name},
        ]
        for key in ("basis", "potential"):
            supplied = runtime_files.get(key)
            if supplied:
                basis_path = Path(str(supplied)).expanduser().resolve(strict=True)
                staged.append({"path": str(basis_path), "name": basis_path.name})
        output_files = dict(stage.get("output_files") or {})
        if "cp2k_output" not in output_files:
            output_files["cp2k_output"] = "cp2k.out"
        stdout_name = "wcl-JOB_ID.out" if self.backend_id == "beilong" else "slurm-JOB_ID.out"
        stderr_name = "wcl-JOB_ID.err" if self.backend_id == "beilong" else "slurm-JOB_ID.err"
        output_files.setdefault("slurm_stdout", stdout_name)
        output_files.setdefault("slurm_stderr", stderr_name)
        if task["operation"] == "cp2k.geo_opt" and "optimized_structure" not in output_files:
            output_files["optimized_structure"] = "optimized_structure.xyz"
        script_name = "job.slurm"
        script_path = self.active_project_root / ".pipeline" / "staging" / str(task["task_id"]) / script_name
        script_path.parent.mkdir(parents=True, exist_ok=True)
        if self.backend_id == "beilong":
            profile = self.backend_config
            header = Path(str(profile["privacy_header_template"])).read_text(encoding="utf-8")
            script = render_beilong_cp2k_script(
                header, allowed_workspace_root=str(profile["allowed_workspace_root"]),
                remote_workdir=str((runtime_state or {}).get("remote_workdir") or self.hpc._new_remote_workdir(str(task["task_id"]))),
                resources=self.resources, module_init_path=str(profile["module_init_path"]),
                input_name=input_name, output_name=str(output_files["cp2k_output"]),
                cp2k_executable=str(profile.get("cp2k_executable", "cp2k.psmp")),
                cp2k_data_dir=(
                    "__WORKDIR__" if runtime_files.get("basis") else
                    str(profile.get("remote_cp2k_data_dir")) if profile.get("remote_cp2k_data_dir") else None
                ),
            )
        else:
            template = Path(str(self.backend_config["slurm_template"])).read_text(encoding="utf-8")
            script = render_ucas_cp2k_script(
                template, resources=self.resources, input_name=input_name,
                output_name=str(output_files["cp2k_output"]),
                cp2k_data_dir=(
                    "__WORKDIR__" if runtime_files.get("basis") else
                    str(self.backend_config.get("remote_cp2k_data_dir")) if self.backend_config.get("remote_cp2k_data_dir") else None
                ),
            )
        _atomic_new_file(script_path, script.encode("utf-8"))
        staged.append({"path": str(script_path), "name": script_name})
        input_refs = (structure, derived_input_ref)
        data = {
            "structure_artifact_id": structure.artifact_id,
            "structure_sha256": structure.sha256,
            "cp2k_input_artifact_id": derived_input_ref.artifact_id,
            "cp2k_input_sha256": derived_input_ref.sha256,
            "registered_input_artifacts": [
                {
                    "artifact_id": ref.artifact_id, "sha256": ref.sha256,
                    "uri": ref.uri, "format_id": ref.format_id,
                    "role": (
                        "optimized_structure"
                        if task["operation"] == "cp2k.energy" and index == 0
                        else "structure" if index == 0 else "cp2k_input"
                    ),
                    "size_bytes": ref.size_bytes,
                    "parent_artifact_ids": list(ref.parent_artifact_ids) if ref.parent_artifact_ids else None,
                    "direction": "input",
                }
                for index, ref in enumerate(input_refs)
            ],
            "local_files": staged,
            "output_files": output_files,
            "input_filename": input_name,
            "job_script_name": script_name,
            "resources": self.resources,
            "python_executable": self.runtime.get("python_executable") or sys.executable,
            "run_type": stage_type,
        }
        self._prepared[str(task["task_id"])] = data
        return data

    def _verify_prepared_input_handoff(self, task: Mapping[str, Any], value: Mapping[str, Any]) -> dict[str, Any]:
        """Re-resolve the exact input and approved parent through Data_analysis before staging."""
        from .prepared_input import canonical_json_sha256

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

        hpc_preflight=False is the local Windows API/SHA acceptance mode: it verifies
        all local inputs and configuration without opening an SSH/SCP connection.
        """
        try:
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
                "ssh_or_scp_opened": False, "scheduler_submission": "NOT_REQUESTED",
            }
        except Exception as exc:
            return {"ready": False, "status": "BLOCKED", "reason": f"{type(exc).__name__}: {exc}"}

    def _prepare_prepared_task(
        self, task: Mapping[str, Any], runtime_state: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Build only the HPC staging manifest around existing, SHA-verified Artifacts."""
        verified = self._verify_prepared_input_handoff(
            task, runtime_state["prepared_input_handoff"]
        )
        self._prepared_execution = True
        handoff = verified["handoff"]
        stage = self._stage_spec(task)
        stage_type = "GEO_OPT" if task["operation"] == "cp2k.geo_opt" else "ENERGY"
        input_name = "input.inp"
        output_files = dict(stage.get("output_files") or {})
        output_files.setdefault("cp2k_output", "cp2k.out")
        output_files.setdefault("slurm_stdout", "wcl-JOB_ID.out" if self.backend_id == "beilong" else "slurm-JOB_ID.out")
        output_files.setdefault("slurm_stderr", "wcl-JOB_ID.err" if self.backend_id == "beilong" else "slurm-JOB_ID.err")
        if task["operation"] == "cp2k.geo_opt":
            output_files.setdefault("optimized_structure", "optimized_structure.xyz")
        runtime_files = dict(self.runtime.get("input_files") or {})
        script_name = "job.slurm"
        script_path = self.active_project_root / ".pipeline" / "staging" / str(task["task_id"]) / script_name
        if self.backend_id == "beilong":
            profile = self.backend_config
            header = Path(str(profile["privacy_header_template"])).read_text(encoding="utf-8")
            script = render_beilong_cp2k_script(
                header, allowed_workspace_root=str(profile["allowed_workspace_root"]),
                remote_workdir=str((runtime_state or {}).get("remote_workdir") or self.hpc._new_remote_workdir(str(task["task_id"]))),
                resources=self.resources, module_init_path=str(profile["module_init_path"]),
                input_name=input_name, output_name=str(output_files["cp2k_output"]),
                cp2k_executable=str(profile.get("cp2k_executable", "cp2k.psmp")),
                cp2k_data_dir="__WORKDIR__" if runtime_files.get("basis") else (
                    str(profile.get("remote_cp2k_data_dir")) if profile.get("remote_cp2k_data_dir") else None
                ),
            )
        else:
            template = Path(str(self.backend_config["slurm_template"])).read_text(encoding="utf-8")
            script = render_ucas_cp2k_script(
                template, resources=self.resources, input_name=input_name,
                output_name=str(output_files["cp2k_output"]),
                cp2k_data_dir="__WORKDIR__" if runtime_files.get("basis") else (
                    str(self.backend_config.get("remote_cp2k_data_dir")) if self.backend_config.get("remote_cp2k_data_dir") else None
                ),
            )
        script_bytes = script.encode("utf-8")
        script_path.parent.mkdir(parents=True, exist_ok=True)
        if script_path.is_symlink():
            raise RealWorkflowUnavailable("refusing a symlink prepared job script")
        if script_path.exists():
            if not script_path.is_file() or _sha(script_path).lower() != hashlib.sha256(script_bytes).hexdigest():
                raise RealWorkflowUnavailable("existing prepared job script differs from the frozen runtime/backend profile")
        else:
            _atomic_new_file(script_path, script_bytes)

        local_files = [{"path": str(verified["input_path"]), "name": input_name}]
        local_files.extend(
            {"path": str(item["path"]), "name": str(item["name"])}
            for item in verified["dependencies"]
        )
        local_files.append({"path": str(script_path.resolve(strict=True)), "name": script_name})
        structure_ref, input_ref = verified["structure_ref"], verified["input_ref"]
        data = {
            "structure_artifact_id": structure_ref.artifact_id,
            "structure_sha256": structure_ref.sha256,
            "cp2k_input_artifact_id": input_ref.artifact_id,
            "cp2k_input_sha256": input_ref.sha256,
            "registered_input_artifacts": [
                {
                    "artifact_id": ref.artifact_id, "sha256": ref.sha256,
                    "uri": ref.uri, "format_id": ref.format_id,
                    "role": "structure" if index == 0 else "cp2k_input",
                    "size_bytes": ref.size_bytes,
                    "parent_artifact_ids": list(ref.parent_artifact_ids) if ref.parent_artifact_ids else None,
                    "direction": "input",
                }
                for index, ref in enumerate((structure_ref, input_ref))
            ],
            "local_files": local_files,
            "output_files": output_files,
            "input_filename": input_name,
            "job_script_name": script_name,
            "job_script_sha256": hashlib.sha256(script_bytes).hexdigest(),
            "resources": self.resources,
            "python_executable": self.runtime.get("python_executable") or sys.executable,
            "run_type": stage_type,
            "prepared_input_handoff": handoff,
            "prepared_input_reused": True,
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

    def _rehydrate_job_context(self, task, runtime_state, job_id):
        prepared = self._prepare_task(task, runtime_state)
        manifest = self._hpc_manifest(task, prepared)
        workdir = runtime_state.get("remote_workdir") if runtime_state else None
        if not workdir:
            raise SubmissionUnknown("", "persisted HPC Job ID has no persisted remote_workdir; refusing unsafe re-submit")
        self.hpc.attach_task(manifest, str(workdir))
        return prepared, manifest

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
            received_from=f"{self.backend_id} Slurm Job {job_id} output:{role}",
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

    def _registered_job_artifact(self, reference: Mapping[str, Any], *, role: str, direction: str) -> dict[str, Any]:
        """Build a manifest member only from a registered Artifact record and its verified bytes."""
        loader = getattr(self.da_api, "load_artifact_record", None)
        if not callable(loader):
            raise RealWorkflowUnavailable(
                "Data_analysis official load_artifact_record API is unavailable; Job Manifest cannot be frozen"
            )
        artifact_id = str(reference.get("artifact_id") or "")
        if not artifact_id:
            raise RealWorkflowUnavailable("registered Job Artifact descriptor has no Artifact ID")
        record = loader(str(self.da_project_root), artifact_id)
        if not isinstance(record, Mapping) or record.get("artifact_id") != artifact_id:
            raise RealWorkflowUnavailable(f"Data_analysis registry record identity mismatch for {artifact_id}")
        registry_sha = str(record.get("sha256") or "").lower()
        expected_sha = str(reference.get("sha256") or "").lower()
        if not registry_sha or registry_sha != expected_sha:
            raise RealWorkflowUnavailable(f"Data_analysis registry SHA-256 mismatch for {artifact_id}")
        format_id = record.get("format_id")
        size_bytes = record.get("size_bytes")
        if not isinstance(format_id, str) or not format_id.strip():
            raise RealWorkflowUnavailable(f"Data_analysis registry has no exact format_id for {artifact_id}")
        if reference.get("format_id") not in (None, format_id):
            raise RealWorkflowUnavailable(f"registered Artifact format differs from the Pipeline reference for {artifact_id}")
        if type(size_bytes) is not int or size_bytes < 0:
            raise RealWorkflowUnavailable(f"Data_analysis registry has no valid size_bytes for {artifact_id}")
        if reference.get("size_bytes") is not None and reference.get("size_bytes") != size_bytes:
            raise RealWorkflowUnavailable(f"registered Artifact size differs from the Pipeline reference for {artifact_id}")
        parents = record.get("parent_artifact_ids", [])
        if not isinstance(parents, list) or any(not isinstance(item, str) or not item.strip() for item in parents):
            raise RealWorkflowUnavailable(f"Data_analysis registry has invalid parent_artifact_ids for {artifact_id}")
        reference_parents = reference.get("parent_artifact_ids")
        if reference_parents is not None and sorted(reference_parents) != sorted(parents):
            raise RealWorkflowUnavailable(f"registered Artifact parents differ from the Pipeline reference for {artifact_id}")
        parents = sorted(parents)
        resolved = Path(self.da.resolve_artifact_path(ArtifactRef(artifact_id=artifact_id))).resolve(strict=True)
        if not resolved.is_file() or resolved.stat().st_size != size_bytes:
            raise RealWorkflowUnavailable(f"registered Job Artifact size verification failed for {artifact_id}")
        if _sha(resolved).lower() != registry_sha:
            raise RealWorkflowUnavailable(f"registered Job Artifact byte SHA-256 verification failed for {artifact_id}")
        return {
            "artifact_id": artifact_id,
            "sha256": registry_sha,
            "format_id": format_id,
            "role": role,
            "size_bytes": size_bytes,
            "parent_artifact_ids": list(parents),
            "direction": direction,
        }

    @staticmethod
    def _job_artifact_role(role: str) -> str:
        return {"slurm_stdout": "stdout", "slurm_stderr": "stderr"}.get(role, role)

    def _build_job_artifact_members(
        self, prepared: Mapping[str, Any], outputs: tuple[Mapping[str, Any], ...] | list[Mapping[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[str]]:
        members: list[dict[str, Any]] = []
        for reference in prepared.get("registered_input_artifacts") or ():
            role = str(reference.get("role") or "")
            if not role or reference.get("direction") != "input":
                raise RealWorkflowUnavailable("registered input Artifact is missing its explicit semantic role/direction")
            members.append(self._registered_job_artifact(reference, role=role, direction="input"))
        for output in outputs:
            source_role = str(output.get("kind") or "")
            role = self._job_artifact_role(source_role)
            if not role:
                raise RealWorkflowUnavailable("registered output Artifact has no explicit semantic role")
            members.append(self._registered_job_artifact(output, role=role, direction="output"))
        expected = [
            self._job_artifact_role(str(role))
            for role in (prepared.get("output_files") or {}).keys()
        ]
        return members, expected

    def _job_reference(self, job_id: str, task: Mapping[str, Any], runtime_state: Mapping[str, Any] | None):
        from .models import JobReference

        state = dict(runtime_state or {})
        stage_id = task.get("stage_id")
        return JobReference(
            str(job_id), str(task["task_id"]), self.backend_id,
            job_record_id=state.get("job_record_id"),
            workflow_run_id=state.get("workflow_run_id"),
            project_run_id=state.get("project_run_id"),
            stage_id=str(stage_id) if stage_id else None,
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
        from .hpc_runtime import SubmissionUnknown
        try:
            prepared = self._prepare_task(task, runtime_state)
            manifest = self._hpc_manifest(task, prepared)
            if existing_job_id:
                prepared, manifest = self._rehydrate_job_context(task, {**prepared, **dict(runtime_state or {})}, existing_job_id)
                job = self._job_reference(existing_job_id, task, runtime_state)
            else:
                # If the persisted run already contains a submission intent but no Job
                # ID, reconcile that intent; never create another remote directory or sbatch.
                intent = dict(runtime_state or {})
                if intent.get("submission_intent") or intent.get("remote_workdir"):
                    workdir = str(intent.get("remote_workdir") or "")
                    if not workdir:
                        raise SubmissionUnknown("", "submission intent has no recoverable remote work directory")
                    self.hpc.attach_task(manifest, workdir)
                    found = self.hpc.reconcile_submission(workdir, str(intent.get("submission_time") or ""))
                    if not found:
                        raise SubmissionUnknown(workdir, "submission could not be reconciled; no duplicate sbatch attempted")
                    job = self._job_reference(found, task, intent)
                    if on_job_submitted:
                        on_job_submitted(found, {**intent, "remote_workdir": workdir})
                else:
                    staged = self.hpc.stage_inputs(manifest)
                    prepared["remote_workdir"] = staged.stage_reference
                    self._prepared[str(task["task_id"])] = prepared
                    details = {
                        **prepared,
                        "remote_workdir": staged.stage_reference,
                        "submission_time": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
                        "input_hashes": {
                            Path(item["name"]).name: _sha(Path(item["path"]))
                            for item in prepared["local_files"]
                        },
                        "backend_id": self.backend_id,
                    }
                    if on_submission_intent:
                        on_submission_intent(details)
                    submitted = self.hpc.submit(
                        manifest, on_submission_intent=None, on_job_submitted=on_job_submitted
                    )
                    job = self._job_reference(submitted.job_id, task, runtime_state)
            self.hpc.attach_task(manifest, str(prepared.get("remote_workdir") or (runtime_state or {}).get("remote_workdir")))
            status = self.hpc.get_status(job)
            if status.state in {__import__("pipeline_contracts.models", fromlist=["HpcState"]).HpcState.SUBMITTED,
                                 __import__("pipeline_contracts.models", fromlist=["HpcState"]).HpcState.QUEUED,
                                 __import__("pipeline_contracts.models", fromlist=["HpcState"]).HpcState.RUNNING,
                                 __import__("pipeline_contracts.models", fromlist=["HpcState"]).HpcState.UNKNOWN}:
                normalized = {
                    "submitted": "SUBMITTED", "queued": "QUEUED", "running": "RUNNING",
                    "unknown": "INTERRUPTED_RECOVERY",
                }.get(status.state.value, "INTERRUPTED_RECOVERY")
                return ExecutionResult(
                    status=normalized, job_id=job.job_id, scheduler_state=status.scheduler_state,
                    output_artifacts=(), diagnostics=tuple(x.message for x in status.diagnostics),
                    execution_mode="real", runtime={
                        "remote_workdir": prepared.get("remote_workdir") or (runtime_state or {}).get("remote_workdir"),
                        **prepared,
                    },
                )
            record = self.hpc.get_record(job)
            if record.scheduler_state != "COMPLETED":
                scheduler_state = str(record.scheduler_state).upper()
                if scheduler_state == "CANCELLED":
                    outcome_status = "CANCELLED"
                elif scheduler_state == "FAILED" and record.application_exit_code not in (None, 0):
                    outcome_status = "FAILED_PERMANENT"
                else:
                    outcome_status = "FAILED_INFRASTRUCTURE"
                return ExecutionResult(
                    status=outcome_status, job_id=job.job_id,
                    scheduler_state=scheduler_state,
                    application_exit_code=record.application_exit_code,
                    diagnostics=(f"Slurm terminal state is {scheduler_state}; no automatic resubmission is permitted.",),
                    execution_mode="real",
                )
            if record.application_exit_code is None:
                return ExecutionResult(
                    status="INTERRUPTED_RECOVERY", job_id=job.job_id,
                    scheduler_state=record.scheduler_state,
                    diagnostics=("Slurm terminal state is visible but its allocation exit code is not yet available; "
                                 "the same Job ID will be queried again, with no resubmission.",),
                    execution_mode="real",
                    runtime={**prepared, "remote_workdir": prepared.get("remote_workdir"), "job_id": job.job_id},
                )
            if record.application_exit_code != 0:
                return ExecutionResult(
                    status="FAILED_PERMANENT", job_id=job.job_id,
                    scheduler_state=record.scheduler_state,
                    application_exit_code=record.application_exit_code,
                    diagnostics=("Slurm reports a non-zero CP2K application exit code",),
                    execution_mode="real",
                )
            output_roles = list(prepared["output_files"])
            staged_refs = self.hpc.retrieve_selected_outputs(job, output_roles)
            integrity = self.hpc.verify_hashes(staged_refs)
            if not integrity.verified:
                raise RealWorkflowUnavailable("retrieved CP2K output failed SHA256: " + "; ".join(integrity.failures))
            by_role = dict(zip(output_roles, staged_refs))
            if "cp2k_output" not in by_role:
                raise RealWorkflowUnavailable("CalculationPlan output_files must declare cp2k_output")
            output_ref = self._register_retrieved("cp2k_output", by_role["cp2k_output"], job.job_id)
            outputs = [{"artifact_id": output_ref.artifact_id, "sha256": output_ref.sha256, "kind": "cp2k_output"}]
            for log_role in ("slurm_stdout", "slurm_stderr"):
                if log_role in by_role:
                    log_ref = self._register_retrieved(log_role, by_role[log_role], job.job_id)
                    outputs.append({"artifact_id": log_ref.artifact_id, "sha256": log_ref.sha256, "kind": log_role})
            cst = self.cst.execute(CSTTaskRequest(
                task_id=str(task["task_id"]) + "-output-qc",
                operation="cp2k.validate_output",
                input_artifacts=(output_ref,),
                parameters={"run_type": prepared["run_type"]},
                upstream_job_reference=job.job_id,
            ))
            if cst.status != TaskStatus.SUCCEEDED:
                self.hpc.update_application_record(job.job_id, success=False, marker="CP2K_OUTPUT_VALIDATION_FAILED")
                return ExecutionResult(
                    status="FAILED_PERMANENT", job_id=job.job_id,
                    scheduler_state=record.scheduler_state, application_exit_code=record.application_exit_code,
                    output_artifacts=({"artifact_id": output_ref.artifact_id, "sha256": output_ref.sha256, "kind": "cp2k_output"},),
                    diagnostics=(cst.error or "CST CP2K output validation failed",), execution_mode="real",
                )
            validation = cst.structured_result
            expected_version = str(task.get("tool_version") or "")
            observed_version = str(validation.get("cp2k_version") or "")
            if not observed_version or (expected_version and expected_version not in observed_version):
                self.hpc.update_application_record(job.job_id, success=False, marker="CP2K_VERSION_MISMATCH")
                return ExecutionResult(
                    status="FAILED_PERMANENT", job_id=job.job_id,
                    scheduler_state=record.scheduler_state, application_exit_code=record.application_exit_code,
                    output_artifacts=({"artifact_id": output_ref.artifact_id, "sha256": output_ref.sha256, "kind": "cp2k_output"},),
                    diagnostics=(f"CP2K output version {observed_version or 'missing'} does not match required {expected_version or 'unspecified'}",),
                    execution_mode="real",
                )
            if validation.get("program_normal_termination") is not True or validation.get("scf_converged") is not True:
                self.hpc.update_application_record(job.job_id, success=False, marker="CP2K_NORMAL_TERMINATION_OR_SCF_FAILED")
                return ExecutionResult(
                    status="FAILED_PERMANENT", job_id=job.job_id,
                    scheduler_state=record.scheduler_state, application_exit_code=record.application_exit_code,
                    output_artifacts=({"artifact_id": output_ref.artifact_id, "sha256": output_ref.sha256, "kind": "cp2k_output"},),
                    diagnostics=("CP2K normal termination or SCF convergence was not confirmed",), execution_mode="real",
                )
            converged = True
            if task["operation"] == "cp2k.geo_opt":
                if validation.get("geometry_optimization_completed") is not True:
                    self.hpc.update_application_record(job.job_id, success=False, marker="GEO_OPT_NOT_CONVERGED")
                    return ExecutionResult(
                        status="FAILED_PERMANENT", job_id=job.job_id,
                        scheduler_state=record.scheduler_state, application_exit_code=record.application_exit_code,
                        output_artifacts=tuple(outputs), converged=False,
                        diagnostics=("CP2K output did not report GEOMETRY OPTIMIZATION COMPLETED",), execution_mode="real",
                    )
                if "optimized_structure" not in by_role:
                    raise RealWorkflowUnavailable("GEO_OPT requires a declared optimized_structure output")
                structure_ref = self._register_retrieved("optimized_structure", by_role["optimized_structure"], job.job_id)
                outputs.append({"artifact_id": structure_ref.artifact_id, "sha256": structure_ref.sha256, "kind": "optimized_structure"})
                converged = True
            remote_workdir = str(prepared.get("remote_workdir") or "")
            if self.backend_id == "beilong":
                log_root = str(self.backend_config["allowed_workspace_root"]).rstrip("/") + "/hpc/logs"
                stdout_remote = log_root + "/wcl-" + job.job_id + ".out"
                stderr_remote = log_root + "/wcl-" + job.job_id + ".err"
            else:
                stdout_remote = remote_workdir.rstrip("/") + "/slurm-" + job.job_id + ".out"
                stderr_remote = remote_workdir.rstrip("/") + "/slurm-" + job.job_id + ".err"
            local_result_files = [str(_file_uri_path(ref.uri or "")) for ref in staged_refs]
            self.hpc.update_application_record(
                job.job_id, success=True, marker="PROGRAM ENDED AT; CST OUTPUT CHECK PASSED",
                result_files=local_result_files, stdout_path=stdout_remote, stderr_path=stderr_remote,
            )
            job_artifact_members: list[dict[str, Any]] = []
            expected_job_output_roles: list[str] = []
            job_artifact_manifest_error = None
            try:
                job_artifact_members, expected_job_output_roles = self._build_job_artifact_members(
                    prepared, outputs,
                )
            except Exception as exc:
                # Preserve the calculation result, but do not report a ready manifest
                # when any registered member lacks authoritative registry evidence.
                job_artifact_manifest_error = f"{type(exc).__name__}: {exc}"
            return ExecutionResult(
                status="COMPLETED", job_id=job.job_id, scheduler_state=record.scheduler_state,
                application_exit_code=0, output_artifacts=tuple(outputs), converged=converged,
                qc={"cst": dict(validation), "scientific_qc": "not_assessed"},
                diagnostics=(), execution_mode="real", runtime={
                    **prepared, "remote_workdir": prepared.get("remote_workdir"), "job_id": job.job_id,
                    "job_artifacts": job_artifact_members,
                    "expected_job_output_roles": expected_job_output_roles,
                    "job_artifact_manifest_error": job_artifact_manifest_error,
                },
            )
        except SubmissionUnknown:
            raise
        except (ConnectionError, TimeoutError):
            raise
        except HpcRuntimeError as exc:
            # Transport/accounting/download errors are infrastructure conditions;
            # preserve the current Job ID and resume by querying/retrieving it.
            raise ConnectionError(f"HPC Skill operation temporarily unavailable: {exc}") from exc
        except Exception as exc:
            return ExecutionResult(
                status="FAILED_PERMANENT", job_id=existing_job_id,
                diagnostics=(f"{type(exc).__name__}: {exc}",), execution_mode="real",
            )

    def analyze(self, task: Mapping[str, Any], artifacts: tuple[Mapping[str, Any], ...]) -> ExecutionResult:
        try:
            job_record_id = task.get("_job_record_id")
            job_artifacts = tuple(dict(item) for item in (task.get("_job_artifacts") or ()))
            job_manifest_sha256 = task.get("_job_artifact_manifest_sha256")
            job_reference = dict(task.get("_job_reference") or {})
            producer_provenance = dict(task.get("_job_producer_provenance") or {})
            if not job_record_id or not job_artifacts or not job_manifest_sha256:
                raise RealWorkflowUnavailable(
                    "Data_analysis requires a ready stable Job Record and its complete same-Job Artifact Manifest"
                )
            if job_reference.get("job_record_id") != job_record_id:
                raise RealWorkflowUnavailable("Data_analysis Job Record reference does not match the selected Job Record ID")
            if not producer_provenance:
                raise RealWorkflowUnavailable("Data_analysis Job Record source provenance is missing")

            analysis_config = dict(self.plan.analysis or {})
            operation_id = str(
                analysis_config.get("operation_id")
                or analysis_config.get("operation")
                or "dft.artifact.read"
            )
            selected_ids = analysis_config.get("selected_input_artifact_ids")
            if selected_ids is None:
                if operation_id != "dft.artifact.read":
                    raise RealWorkflowUnavailable(
                        f"{operation_id} requires explicit analysis.selected_input_artifact_ids; Pipeline will not guess MD/operation inputs."
                    )
                candidates = [
                    item for item in job_artifacts
                    if item.get("direction") == "output" and item.get("role") == "cp2k_output"
                ]
                if len(candidates) != 1:
                    raise RealWorkflowUnavailable(
                        "dft.artifact.read requires exactly one registered cp2k_output member or an explicit selected_input_artifact_ids."
                    )
                selected_ids = [candidates[0]["artifact_id"]]
            if not isinstance(selected_ids, (list, tuple)) or not selected_ids:
                raise RealWorkflowUnavailable("analysis.selected_input_artifact_ids must be a non-empty ID list.")
            if any(not isinstance(item, str) or not item.strip() for item in selected_ids):
                raise RealWorkflowUnavailable("analysis.selected_input_artifact_ids contains an invalid Artifact ID.")
            if len(set(selected_ids)) != len(selected_ids):
                raise RealWorkflowUnavailable("analysis.selected_input_artifact_ids contains duplicate Artifact IDs.")

            members_by_id = {item.get("artifact_id"): item for item in job_artifacts}
            selected_members = []
            for artifact_id in selected_ids:
                member = members_by_id.get(artifact_id)
                if member is None:
                    raise RealWorkflowUnavailable(
                        f"Selected Artifact {artifact_id!r} is not in the complete same-Job Manifest."
                    )
                selected_members.append(member)
            selected_artifacts = tuple(
                ArtifactRef(
                    artifact_id=str(item["artifact_id"]),
                    sha256=str(item["sha256"]),
                    format_id=str(item["format_id"]),
                    source_system="Data_analysis",
                    size_bytes=item["size_bytes"],
                    parent_artifact_ids=tuple(item["parent_artifact_ids"]),
                )
                for item in selected_members
            )

            operation_version = analysis_config.get("operation_version")
            if not operation_version:
                descriptor = None
                for getter_name in ("get_job_operation", "get_operation", "get_dft_operation"):
                    getter = getattr(self.da_api, getter_name, None)
                    if callable(getter):
                        try:
                            descriptor = getter(operation_id)
                        except (KeyError, LookupError, ValueError):
                            descriptor = None
                        if isinstance(descriptor, Mapping) and descriptor.get("operation_version"):
                            break
                operation_version = (
                    descriptor.get("operation_version")
                    if isinstance(descriptor, Mapping) else None
                )
            if not isinstance(operation_version, str) or not operation_version.strip():
                raise RealWorkflowUnavailable(
                    f"Data_analysis has not published an operation_version for {operation_id!r}; Pipeline will not invent one."
                )

            producer_provenance.update(_pipeline_producer_identity())
            context = self._prepared.get(str(task["task_id"]), {})
            structure_metadata = {
                "structure_artifact_id": context.get("structure_artifact_id"),
                "structure_sha256": context.get("structure_sha256"),
                "environment": {"cp2k_version": str(task.get("tool_version"))},
            }
            parameters = dict(analysis_config.get("parameters") or {})
            if operation_id == "dft.artifact.read":
                parameters.setdefault("reader_id", analysis_config.get("reader_id", "cp2k-output-tools"))
            request = AnalysisRequest(
                task_id=str(task["task_id"]) + "-analysis",
                operation=operation_id,
                input_artifacts=selected_artifacts,
                analysis_task={
                    "operation_id": operation_id,
                    "question": self.plan.scientific_question,
                },
                parameters=parameters,
                structure_metadata=structure_metadata,
                metadata=dict(analysis_config.get("confirmed_metadata") or {}),
                upstream_job_reference=str(task.get("_upstream_job_reference") or job_reference.get("scheduler_job_id") or ""),
                job_record_id=job_record_id,
                job_artifacts=job_artifacts,
                job_artifact_manifest_sha256=job_manifest_sha256,
                job_reference=job_reference,
                producer_provenance=producer_provenance,
                operation_version=operation_version,
                output_policy=dict(analysis_config.get("output_policy") or {}),
            )
            outcome = self.da.analyze(request)
            job_result = dict(outcome.result or {})
            job_request = job_result.get("job_analysis_request")
            job_response = job_result.get("job_analysis_response")
            response = dict(job_response) if isinstance(job_response, Mapping) else {}
            request_payload = dict(job_request) if isinstance(job_request, Mapping) else {}
            evidence = dict(outcome.evidence_package or {})
            qc = dict(outcome.qc or {})
            receipt = {
                "contract_id": request_payload.get("contract_id", "pipeline-job-analysis"),
                "contract_version": request_payload.get("contract_version", "1.0.0"),
                "request_id": request_payload.get("request_id"),
                "idempotency_key": request_payload.get("idempotency_key"),
                "job_record_id": job_record_id,
                "job_reference": job_reference,
                "job_artifact_manifest_sha256": job_manifest_sha256,
                "producer_provenance": producer_provenance,
                "operation": dict(response["operation"]) if isinstance(response.get("operation"), Mapping) else {
                    "operation_id": operation_id,
                    "operation_version": operation_version,
                },
                "analysis_run_id": outcome.analysis_run_id,
                "analysis_run_locator": response.get("analysis_run_locator"),
                "consumed_input_artifacts": list(response.get("consumed_input_artifacts") or []),
                "derived_artifacts": list(response.get("derived_artifacts") or []),
                "qc": qc,
                "evidence_package": evidence,
                "warnings": list(outcome.warnings or []),
                "blocking_reasons": list(response.get("blocking_reasons") or []),
                "response": response or None,
                "error": outcome.error,
            }
            # Preserve blocked/failed API responses and their stable blockers too.
            # WorkflowStore persists this receipt in the existing Task result_json.
            json.dumps(receipt, ensure_ascii=False, sort_keys=True, allow_nan=False)
            successful = outcome.status in {TaskStatus.SUCCEEDED, TaskStatus.WARNING}
            if (
                not successful
                or not outcome.analysis_run_id
                or not evidence.get("evidence_package_id")
                or not isinstance(job_request, Mapping)
                or not isinstance(job_response, Mapping)
            ):
                return ExecutionResult(
                    status="FAILED_PERMANENT",
                    job_id=str(job_reference.get("scheduler_job_id") or task.get("_upstream_job_reference") or ""),
                    analysis_run_id=outcome.analysis_run_id,
                    evidence_package_id=evidence.get("evidence_package_id"),
                    diagnostics=(outcome.error or "Data_analysis did not return a validated AnalysisRun and Evidence Package.",),
                    execution_mode="real",
                    qc={"qc_status": outcome.qc_status, "qc": qc, "warnings": list(outcome.warnings or [])},
                    analysis_receipt=receipt,
                )
            return ExecutionResult(
                status="COMPLETED",
                job_id=str(job_reference.get("scheduler_job_id") or task.get("_upstream_job_reference") or ""),
                output_artifacts=tuple({
                    "artifact_id": x.artifact_id,
                    "sha256": x.sha256,
                    "format_id": x.format_id,
                    "parent_artifact_ids": list(x.parent_artifact_ids),
                    "kind": "analysis_derived",
                } for x in outcome.output_artifacts),
                analysis_run_id=outcome.analysis_run_id,
                evidence_package_id=evidence.get("evidence_package_id"),
                execution_mode="real",
                qc={
                    "qc_status": outcome.qc_status,
                    "qc": qc,
                    "warnings": list(outcome.warnings or []),
                },
                analysis_receipt=receipt,
            )
        except Exception as exc:
            return ExecutionResult(
                status="FAILED_PERMANENT",
                diagnostics=(f"{type(exc).__name__}: {exc}",),
                execution_mode="real",
            )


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
    **injections: Any,
) -> RealCP2KWorkflowAdapter | UnavailableWorkflowAdapter:
    """Build a real-mode adapter or an explicit UNAVAILABLE adapter; never fall back to Mock."""
    try:
        adapter = RealCP2KWorkflowAdapter(plan, project_root, runtime_config, **injections)
        return adapter
    except Exception as exc:
        return UnavailableWorkflowAdapter(str(exc))
