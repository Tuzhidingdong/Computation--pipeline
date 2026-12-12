"""Default Data_analysis visualization dispatch and manuscript-grade deliverables.

This layer composes the existing final-report verifier/generator. It does not
create a second Artifact registry, re-parse scientific outputs, or infer
undeclared calculation parameters.
"""
from __future__ import annotations

import importlib
import json
import math
import re
import sys
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .project_result_delivery import VisualizationRequest

from .final_project_report import (
    FinalProjectReportError,
    FinalProjectReportRequest,
    FinalProjectReportResult,
    _parsed_result,
    _subtask_rows,
    _task_status,
    generate_final_project_report,
)

_UNDECLARED = "[未在已验证输入中声明]"
_AVAILABLE_CAPABILITY_STATUSES = {
    "implemented",
    "synthetic_validated",
    "sample_validated",
    "vendor_verified",
}
_VISUALIZATION_SUFFIXES = {".plot"}
_DFT_PUBLICATION_PLOT_OPERATIONS = frozenset({
    "dft.plot.reaction_pathway",
    "dft.plot.pdos_dband",
    "dft.plot.cdd_planar",
    "dft.plot.group_comparison",
})
_VISUALIZATION_OUTPUT_TOKENS = ("figure", "plot", "visual", "chart", "nyquist", "bode")
_EIS_PLOT_ARGUMENTS = {
    "export_mode",
    "style_path",
    "dataset_id",
    "sample_id",
    "analysis_run_id",
    "legend_mode",
}


def _is_visualization_operation(operation: Mapping[str, Any]) -> bool:
    operation_id = str(operation.get("operation_id") or "")
    if operation_id in _DFT_PUBLICATION_PLOT_OPERATIONS:
        return True
    if operation_id.endswith(tuple(_VISUALIZATION_SUFFIXES)):
        return True
    # Figure preflight validates existing assets; it does not render them.
    if operation_id == "figure.preflight":
        return False
    outputs = operation.get("outputs") or ()
    if not isinstance(outputs, (list, tuple)):
        return False
    return operation_id.startswith(("visualization.", "plot.")) and any(
        any(token in str(output).casefold() for token in _VISUALIZATION_OUTPUT_TOKENS)
        for output in outputs
    )


_DELIVERY_ONLY_VISUALIZATION_KEYS = frozenset({
    "table_ids", "figure_caption", "figure_number", "related_structures",
})


def _strip_delivery_metadata(parameters: Mapping[str, Any]) -> dict[str, Any]:
    """Remove packaging-only fields before dispatching scientific plotting operations."""
    return {
        str(key): value for key, value in parameters.items()
        if str(key) not in _DELIVERY_ONLY_VISUALIZATION_KEYS
    }


class DefaultDataAnalysisVisualizationExecutor:
    """Dispatch registered Data_analysis renderers and DFT visualization operations.

    DFT operations are discovered through the public list_dft_operations API
    (with the checked-out registry as a read-only fallback). Execution remains
    delegated to Data_analysis; this adapter does not implement scientific
    parsers or plot generation itself.
    """

    _REQUIRED_CAPABILITIES = {
        "eis.plot": "figure.academic.manifest_preflight",
    }

    def __init__(
        self,
        data_analysis_api: Any,
        *,
        source_root: str | Path | None = None,
        operation_runners: Mapping[str, Callable[..., Mapping[str, Any]]] | None = None,
    ) -> None:
        self.data_analysis_api = data_analysis_api
        supplied_root = source_root or getattr(data_analysis_api, "checkout_root", None)
        self.checkout_root = (
            Path(supplied_root).expanduser().resolve()
            if supplied_root is not None else None
        )
        self.operation_runners = dict(operation_runners or {})
        self._eis_plot_function: Callable[..., Any] | None = None
        self._eis_plot_error: str | None = None
        self._catalog_cache: list[dict[str, Any]] | None = None

    def _load_registry(self, name: str) -> dict[str, Any]:
        if self.checkout_root is None:
            raise RuntimeError(
                "Data_analysis checkout_root/source_root is unavailable; "
                "the upstream operation registry cannot be inspected"
            )
        path = self.checkout_root / "registries" / name
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(f"Data_analysis registry is missing: {path}")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"Data_analysis registry could not be read ({name}): {type(exc).__name__}: {exc}"
            ) from exc
        if not isinstance(payload, Mapping):
            raise RuntimeError(f"Data_analysis registry root is not an object: {name}")
        return dict(payload)

    def _load_eis_plot_function(self) -> Callable[..., Any]:
        if self._eis_plot_function is not None:
            return self._eis_plot_function
        if self._eis_plot_error is not None:
            raise RuntimeError(self._eis_plot_error)
        if self.checkout_root is None:
            self._eis_plot_error = "Data_analysis checkout root is unavailable for eis.plot"
            raise RuntimeError(self._eis_plot_error)

        package_root = (self.checkout_root / "src").resolve()
        expected_module = package_root / "data_analysis" / "eis.py"
        if not expected_module.is_file():
            self._eis_plot_error = (
                "Data_analysis public renderer data_analysis.eis.plot_eis is not present "
                f"under {package_root}"
            )
            raise RuntimeError(self._eis_plot_error)

        loaded_package = sys.modules.get("data_analysis")
        loaded_file = getattr(loaded_package, "__file__", None) if loaded_package else None
        if loaded_file:
            try:
                Path(loaded_file).resolve().relative_to(package_root)
            except ValueError as exc:
                self._eis_plot_error = (
                    "data_analysis is already imported from a different checkout; "
                    f"refusing renderer from {loaded_file}"
                )
                raise RuntimeError(self._eis_plot_error) from exc

        package_text = str(package_root)
        if package_text not in sys.path:
            sys.path.insert(0, package_text)
        importlib.invalidate_caches()
        try:
            module = importlib.import_module("data_analysis.eis")
            module_file = Path(module.__file__).resolve()
            module_file.relative_to(package_root)
            renderer = getattr(module, "plot_eis")
        except (ImportError, AttributeError, OSError, ValueError) as exc:
            self._eis_plot_error = (
                "Data_analysis public renderer data_analysis.eis.plot_eis "
                f"could not be loaded: {type(exc).__name__}: {exc}"
            )
            raise RuntimeError(self._eis_plot_error) from exc
        if not callable(renderer):
            self._eis_plot_error = "Data_analysis data_analysis.eis.plot_eis is not callable"
            raise RuntimeError(self._eis_plot_error)
        self._eis_plot_function = renderer
        return renderer

    def _list_dft_operations(self) -> list[dict[str, Any]]:
        """Read DFT operation descriptors from the Provider public API first."""
        listing = getattr(self.data_analysis_api, "list_dft_operations", None)
        if callable(listing):
            rows = listing()
            if not isinstance(rows, (list, tuple)):
                raise RuntimeError("Data_analysis list_dft_operations() must return an array")
            return [dict(item) for item in rows if isinstance(item, Mapping)]

        if self.checkout_root is None:
            return []
        registry = self._load_registry("operations.json")
        rows = registry.get("operations")
        if not isinstance(rows, list):
            raise RuntimeError("Data_analysis operations registry is missing its operations array")
        return [
            dict(item) for item in rows
            if isinstance(item, Mapping)
            and str(item.get("operation_id") or "").startswith("dft.")
        ]

    def _runner_for(self, operation_id: str) -> Callable[..., Mapping[str, Any]] | None:
        supplied = self.operation_runners.get(operation_id)
        if callable(supplied):
            return supplied
        if operation_id == "eis.plot":
            try:
                self._load_eis_plot_function()
            except RuntimeError:
                return None
            return self._execute_eis_plot
        if operation_id.startswith("dft.") and callable(
            getattr(self.data_analysis_api, "run_dft_operation", None)
        ):
            if operation_id == "dft.cube.slice.plot":
                read_descriptor = self._dft_operation_descriptors.get("dft.cube.read")
                if not isinstance(read_descriptor, Mapping) or read_descriptor.get("status") != "implemented":
                    return None
            return self._execute_dft_plot
        return None

    def list_registered_operations(self) -> Sequence[Mapping[str, Any]]:
        """Return registry-backed plot operations with real runtime availability."""
        if self._catalog_cache is not None:
            return tuple(dict(item) for item in self._catalog_cache)

        operation_rows: list[dict[str, Any]] = []
        capability_rows: list[Mapping[str, Any]] = []
        registry_error = ""
        if self.checkout_root is not None:
            try:
                operations_registry = self._load_registry("operations.json")
                raw_operations = operations_registry.get("operations")
                if not isinstance(raw_operations, list):
                    raise RuntimeError("Data_analysis operations registry is missing its operations array")
                operation_rows.extend(
                    dict(item) for item in raw_operations if isinstance(item, Mapping)
                )
            except Exception as exc:
                registry_error = f"{type(exc).__name__}: {exc}"
            try:
                capabilities_registry = self._load_registry("capabilities.json")
                raw_capabilities = capabilities_registry.get("capabilities")
                if isinstance(raw_capabilities, list):
                    capability_rows = [
                        item for item in raw_capabilities if isinstance(item, Mapping)
                    ]
            except Exception:
                # DFT operations do not require a separately declared capability
                # unless their own descriptor explicitly names one.
                capability_rows = []

        dft_rows = self._list_dft_operations()
        by_id = {
            str(item.get("operation_id")): item
            for item in operation_rows
            if item.get("operation_id")
        }
        # Public DFT API metadata is authoritative when it is available.
        for item in dft_rows:
            if item.get("operation_id"):
                by_id[str(item["operation_id"])] = dict(item)
        self._dft_operation_descriptors = {
            operation_id: dict(item)
            for operation_id, item in by_id.items()
            if operation_id.startswith("dft.")
        }

        capabilities = {
            str(item.get("capability_id")): item
            for item in capability_rows
            if item.get("capability_id")
        }
        catalog: list[dict[str, Any]] = []
        for raw in by_id.values():
            operation_id = str(raw.get("operation_id") or "")
            if not _is_visualization_operation(raw):
                continue
            descriptor = dict(raw)
            descriptor["delivery_kind"] = "visualization"
            descriptor["operation_version"] = str(raw.get("operation_version") or "1.0.0")

            if raw.get("status") != "implemented":
                descriptor["runtime_unavailable_reason"] = (
                    f"upstream operation status is {raw.get('status')!r}, not implemented"
                )
            else:
                required_capability = (
                    raw.get("required_capability")
                    or self._REQUIRED_CAPABILITIES.get(operation_id)
                )
                capability = capabilities.get(str(required_capability)) if required_capability else None
                if required_capability and capability is None:
                    descriptor["status"] = "capability_unavailable"
                    descriptor["runtime_unavailable_reason"] = (
                        f"required Data_analysis capability is not registered: {required_capability}"
                    )
                elif capability and capability.get("status") not in _AVAILABLE_CAPABILITY_STATUSES:
                    descriptor["status"] = "capability_unavailable"
                    descriptor["runtime_unavailable_reason"] = (
                        f"Data_analysis capability {required_capability} has status "
                        f"{capability.get('status')!r}"
                    )
                elif self._runner_for(operation_id) is None:
                    descriptor["status"] = "renderer_unavailable"
                    prerequisite = (
                        "dft.cube.read is not registered with status implemented"
                        if operation_id == "dft.cube.slice.plot"
                        else "the upstream operation has no callable public dispatcher"
                    )
                    descriptor["runtime_unavailable_reason"] = prerequisite
            catalog.append(descriptor)

        if not catalog and registry_error and not dft_rows:
            raise RuntimeError(f"Data_analysis visualization registry is unavailable: {registry_error}")
        self._catalog_cache = catalog
        return tuple(dict(item) for item in catalog)

    def build_default_requests(
        self,
        verified_artifacts: Mapping[str, Any],
        *,
        requested_plots: Sequence[str] | None = None,
        task_ids_by_artifact: Mapping[str, str] | None = None,
        project_root: str | Path | None = None,
    ) -> tuple[VisualizationRequest, ...]:
        """Build explicit plot requests; PDOS files are grouped per subtask/projection."""
        plot_aliases = {
            "scf": "dft.scf.convergence.plot",
            "pdos": "dft.pdos.plot",
            "cube": "dft.cube.slice.plot",
            "reaction_pathway": "dft.plot.reaction_pathway",
            "pdos_dband": "dft.plot.pdos_dband",
            "cdd_planar": "dft.plot.cdd_planar",
            "group_comparison": "dft.plot.group_comparison",
            "dft.scf.convergence.plot": "dft.scf.convergence.plot",
            "dft.pdos.plot": "dft.pdos.plot",
            "dft.cube.slice.plot": "dft.cube.slice.plot",
            "dft.plot.reaction_pathway": "dft.plot.reaction_pathway",
            "dft.plot.pdos_dband": "dft.plot.pdos_dband",
            "dft.plot.cdd_planar": "dft.plot.cdd_planar",
            "dft.plot.group_comparison": "dft.plot.group_comparison",
        }
        default_operations = {
            "dft.scf.convergence.plot", "dft.pdos.plot", "dft.cube.slice.plot",
        }
        selected = (
            default_operations
            if requested_plots is None
            else {plot_aliases[item] for item in requested_plots if item in plot_aliases}
        )
        unknown = [] if requested_plots is None else [
            item for item in requested_plots if item not in plot_aliases
        ]
        if unknown:
            raise ValueError("unsupported requested plot(s): " + ", ".join(unknown))
        descriptors = {
            str(item.get("operation_id")): item
            for item in self.list_registered_operations()
            if isinstance(item, Mapping) and item.get("operation_id")
        }
        task_map = dict(task_ids_by_artifact or {})
        requests: list[VisualizationRequest] = []
        pdos_groups: dict[tuple[str, str], list[str]] = {}
        for artifact_id, artifact in verified_artifacts.items():
            reference = getattr(artifact, "reference", None)
            format_id = str(getattr(reference, "format_id", "") or "")
            if format_id == "cp2k_pdos" and "dft.pdos.plot" in selected:
                record_loader = getattr(self.data_analysis_api, "load_artifact_record", None)
                if not callable(record_loader):
                    record_loader = getattr(self.data_analysis_api, "read_artifact_record", None)
                if not callable(record_loader):
                    raise RuntimeError("Data_analysis canonical Artifact reader is unavailable for PDOS grouping")
                record = {}
                if project_root is not None:
                    record = record_loader(str(project_root), str(artifact_id))
                original_name = str(record.get("original_name") or getattr(getattr(artifact, "path", None), "name", ""))
                lowered = original_name.casefold()
                if re.search(r"-k[^/]*\.pdos$", lowered):
                    projection_group = "pdos_by_kind"
                elif "-list" in lowered and lowered.endswith(".pdos"):
                    projection_group = "pdos_by_list"
                else:
                    projection_group = "pdos_other"
                task_key = str(
                    task_map.get(str(artifact_id))
                    or record.get("task_id")
                    or record.get("subtask_id")
                    or (record.get("provenance") or {}).get("task_id")
                    or record.get("batch_id")
                    or "unscoped"
                )
                pdos_groups.setdefault((task_key, projection_group), []).append(str(artifact_id))
                continue
            operation_id = {
                "cp2k_output": "dft.scf.convergence.plot",
                "gaussian_cube": "dft.cube.slice.plot",
            }.get(format_id)
            if operation_id is None or operation_id not in selected:
                continue
            descriptor = descriptors.get(operation_id) or {}
            version = str(descriptor.get("operation_version") or "1.0.0")
            parameters: dict[str, Any] = {"explicitly_requested": requested_plots is not None}
            if operation_id == "dft.cube.slice.plot":
                parameters.update({"axis": "Z", "slice_position": "center"})
            requests.append(VisualizationRequest(
                operation_id=operation_id,
                operation_version=version,
                input_artifact_ids=(str(artifact_id),),
                parameters=parameters,
            ))
        for (task_key, group_name), artifact_ids in sorted(pdos_groups.items()):
            descriptor = descriptors.get("dft.pdos.plot") or {}
            requests.append(VisualizationRequest(
                operation_id="dft.pdos.plot",
                operation_version=str(descriptor.get("operation_version") or "1.0.0"),
                input_artifact_ids=tuple(artifact_ids),
                parameters={
                    "plot_group": group_name,
                    "subtask_group": task_key,
                    "explicitly_requested": requested_plots is not None,
                },
            ))
        return tuple(requests)

    @staticmethod
    def _artifact_id(item: Any) -> str | None:
        if isinstance(item, str) and item.strip():
            return item.strip()
        if isinstance(item, Mapping):
            nested = item.get("object_ref")
            if isinstance(nested, Mapping) and nested.get("object_id"):
                return str(nested["object_id"])
            value = item.get("artifact_id") or item.get("object_id")
            return str(value) if value else None
        return None

    @staticmethod
    def _successful_operation(result: Any, operation_id: str) -> Mapping[str, Any]:
        if not isinstance(result, Mapping):
            raise RuntimeError(f"Data_analysis {operation_id} returned a non-object result")
        status = str(result.get("status") or "").casefold()
        success = {
            "dft.cube.read": {"parsed", "completed"},
            "dft.cube.slice.plot": {"completed", "completed_with_warnings"},
            "dft.pdos.plot": {"completed"},
            "dft.scf.convergence.plot": {"completed"},
            **{operation_id: {"completed"} for operation_id in _DFT_PUBLICATION_PLOT_OPERATIONS},
        }.get(operation_id, {"completed", "parsed"})
        if status not in success:
            raise RuntimeError(
                f"Data_analysis {operation_id} did not complete (status={result.get('status')!r}): "
                f"{result.get('error') or result.get('message') or 'no further diagnostic'}"
            )
        return result

    def _is_image_artifact(self, artifact_id: str, project_root: Path) -> bool:
        loader = getattr(self.data_analysis_api, "load_artifact_record", None)
        if not callable(loader):
            loader = getattr(self.data_analysis_api, "read_artifact_record", None)
        if not callable(loader):
            raise RuntimeError("Data_analysis canonical Artifact record reader is unavailable")
        record = loader(str(project_root), artifact_id)
        if not isinstance(record, Mapping):
            raise RuntimeError(f"Data_analysis Artifact record is invalid: {artifact_id}")
        format_id = str(record.get("format_id") or "").casefold()
        role = str(record.get("role") or "").casefold()
        locator = str(record.get("stored_relative_path") or record.get("relative_path") or "")
        original_name = str(record.get("original_name") or "")
        suffix = Path(original_name or locator).suffix.casefold()
        image_formats = {
            "png_image", "svg_image", "tiff_image", "jpg_image", "jpeg_image",
            "pdf_image", "png", "svg", "tif", "tiff", "jpg", "jpeg", "pdf",
        }
        return (
            format_id in image_formats
            or role in {"figure", "visualization", "image"}
            or suffix in {".png", ".svg", ".tif", ".tiff", ".jpg", ".jpeg", ".pdf"}
        )

    def _execute_publication_plot(
        self,
        operation: Mapping[str, Any],
        *,
        output_dir: Path,
        project_root: Path,
        source_ids: Sequence[str],
        parameters: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Run a pinned Data_analysis publication plot and register every deliverable."""
        operation_id = str(operation.get("operation_id") or "")
        api_runner = getattr(self.data_analysis_api, "run_dft_operation", None)
        registrar = getattr(self.data_analysis_api, "register_derived_artifact", None)
        if not callable(api_runner) or not callable(registrar):
            raise RuntimeError("Data_analysis public DFT dispatcher and derived-Artifact registrar are required")
        # Each invocation owns a unique subdirectory: upstream exports a fixed
        # visual_qa_report.json name that must never be overwritten by another plot.
        safe_operation = re.sub(r"[^A-Za-z0-9_.-]+", "_", operation_id)
        operation_output_dir = output_dir / safe_operation / uuid.uuid4().hex[:12]
        operation_output_dir.mkdir(parents=True, exist_ok=False)
        execution_parameters = {
            key: value for key, value in _strip_delivery_metadata(parameters).items()
            if key not in {"source_artifact_ids", "_project_root", "project_root", "output_dir"}
        }
        execution_parameters.update({
            "project_root": str(project_root),
            "output_dir": str(operation_output_dir),
        })
        response = self._successful_operation(
            api_runner(operation_id, **execution_parameters), operation_id,
        )
        raw_outputs = response.get("outputs")
        if not isinstance(raw_outputs, Mapping):
            raise RuntimeError(f"Data_analysis {operation_id} did not return its publication output map")
        qa = response.get("visual_qa_report")
        if not isinstance(qa, Mapping):
            qa_path_value = raw_outputs.get("visual_qa_report")
            if not qa_path_value:
                raise RuntimeError(f"Data_analysis {operation_id} did not return visual_qa_report.v1.0.0")
            qa_path = self._safe_output_path(qa_path_value, operation_output_dir)
            try:
                qa = json.loads(qa_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"Data_analysis {operation_id} Visual QA report is unreadable") from exc
        if not isinstance(qa, Mapping):
            raise RuntimeError(f"Data_analysis {operation_id} Visual QA report is not an object")
        qa = dict(qa)
        if qa.get("schema") != "visual_qa_report.v1.0.0" or qa.get("schema_version") != "1.0.0":
            raise RuntimeError(f"Data_analysis {operation_id} returned an incompatible Visual QA schema")
        if qa.get("passed") is not True:
            raise RuntimeError(f"Data_analysis {operation_id} failed its Visual QA gate")

        required = ("png", "pdf", "source_data_csv", "visual_qa_report")
        missing = [name for name in required if not raw_outputs.get(name)]
        if missing:
            raise RuntimeError(f"Data_analysis {operation_id} omitted required publication outputs: {missing}")
        output_specs = (
            ("png", "png", "figure"),
            ("pdf", "pdf", "figure"),
            ("source_data_csv", "csv", "source_data"),
            ("visual_qa_report", "json", "visual_qa_report"),
        )
        registered_figures: list[dict[str, Any]] = []
        source_data_artifacts: list[dict[str, Any]] = []
        qa_artifact_id: str | None = None
        from .data_analysis_artifact_readback import read_data_analysis_artifact
        for output_key, format_id, role in output_specs:
            path = self._safe_output_path(raw_outputs[output_key], operation_output_dir)
            expected_suffix = {"png": {".png"}, "pdf": {".pdf"}, "csv": {".csv"}, "json": {".json"}}[format_id]
            if path.suffix.casefold() not in expected_suffix or path.stat().st_size <= 0:
                raise RuntimeError(f"Data_analysis {operation_id} {role} output has an invalid format or is empty")
            descriptor = registrar(
                str(project_root), str(path),
                source_artifact_ids=list(source_ids),
                format_id=format_id,
                provenance={
                    "operation_id": operation_id,
                    "operation_version": str(operation.get("operation_version") or "1.0.0"),
                    "output_role": role,
                    **({"visual_qa_report": qa} if role in {"figure", "visual_qa_report"} else {}),
                },
                quality_status="passed" if role in {"figure", "visual_qa_report"} else "not_assessed",
            )
            if not isinstance(descriptor, Mapping) or not descriptor.get("artifact_id"):
                raise RuntimeError(f"Data_analysis failed to register the {role} output for {operation_id}")
            artifact_id = str(descriptor["artifact_id"])
            expected_sha = str(descriptor.get("sha256") or "") or None
            readback = read_data_analysis_artifact(
                artifact_id,
                project_root=project_root,
                api=self.data_analysis_api,
                expected_sha256=expected_sha,
                expected_format_id=format_id,
                expected_source_class="computational_output",
            )
            if not readback.verified or not set(source_ids).issubset(set(readback.parent_artifact_ids)):
                raise RuntimeError(f"Registered {role} Artifact {artifact_id} failed independent SHA/lineage read-back")
            if role == "figure":
                registered_figures.append({
                    "artifact_id": readback.artifact_id,
                    "sha256": readback.sha256,
                    "format_id": readback.format_id,
                    "role": "figure",
                    "visual_qa_report": qa,
                    "visual_qa_report_artifact_id": None,
                })
            elif role == "source_data":
                source_data_artifacts.append({
                    "source_data_artifact_id": readback.artifact_id,
                    "source_data_sha256": readback.sha256,
                    "source_data_format": readback.format_id,
                    "verified_readback": True,
                    "readback": readback.to_receipt(),
                })
            else:
                qa_artifact_id = readback.artifact_id
        if not registered_figures or not source_data_artifacts or not qa_artifact_id:
            raise RuntimeError(f"Data_analysis {operation_id} did not register a complete publication output set")
        for item in registered_figures:
            item["visual_qa_report_artifact_id"] = qa_artifact_id
        return {
            "registered_artifacts": registered_figures,
            "source_artifact_ids": list(source_ids),
            "source_data_artifacts": source_data_artifacts,
            "visual_qa_report": qa,
            "visual_qa_report_artifact_id": qa_artifact_id,
            "warnings": [str(item) for item in (response.get("warnings") or ())],
            "operation_response_status": "completed",
        }

    def _execute_dft_plot(
        self,
        operation: Mapping[str, Any],
        *,
        input_paths: Sequence[Path],
        output_dir: Path,
        parameters: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        del input_paths  # Data_analysis dispatch is by verified Artifact ID, never an untrusted path.
        api_runner = getattr(self.data_analysis_api, "run_dft_operation", None)
        if not callable(api_runner):
            raise RuntimeError("Data_analysis public run_dft_operation() is unavailable")
        operation_id = str(operation.get("operation_id") or "")
        project_root_value = parameters.get("_project_root")
        if not isinstance(project_root_value, str) or not project_root_value.strip():
            raise RuntimeError("internal project_root was not supplied to the DFT visualization executor")
        project_root = Path(project_root_value).expanduser().resolve(strict=True)
        source_ids = parameters.get("source_artifact_ids") or ()
        if not isinstance(source_ids, (list, tuple)) or not source_ids:
            raise RuntimeError("DFT visualization requires verified source Artifact IDs")
        if any(not isinstance(item, str) or not item for item in source_ids):
            raise RuntimeError("DFT visualization source Artifact IDs are invalid")

        warnings: list[Any] = []
        image_ids: list[str] = []
        if operation_id in _DFT_PUBLICATION_PLOT_OPERATIONS:
            return self._execute_publication_plot(
                operation,
                output_dir=output_dir,
                project_root=project_root,
                source_ids=source_ids,
                parameters=parameters,
            )
        if operation_id == "dft.scf.convergence.plot":
            kwargs: dict[str, Any] = {
                "project_root": str(project_root),
                "source_artifact_id": source_ids[0],
            }
            if "dpi" in parameters:
                kwargs["dpi"] = parameters["dpi"]
            result = self._successful_operation(api_runner(operation_id, **kwargs), operation_id)
            warnings.extend(result.get("warnings") or ())
            candidates = result.get("derived_artifacts") or ()
            if not isinstance(candidates, (list, tuple)):
                raise RuntimeError("Data_analysis SCF derived_artifacts must be an array")
            for item in candidates:
                artifact_id = self._artifact_id(item)
                if artifact_id and self._is_image_artifact(artifact_id, project_root):
                    image_ids.append(artifact_id)

        elif operation_id == "dft.pdos.plot":
            result = self._successful_operation(api_runner(
                operation_id,
                project_root=str(project_root),
                artifact_ids=list(source_ids),
            ), operation_id)
            details = result.get("result")
            if not isinstance(details, Mapping):
                raise RuntimeError("Data_analysis PDOS plot did not return its result descriptor")
            warnings.extend(details.get("warnings") or ())
            candidates = (
                details.get("figure_outputs")
                or details.get("figure_artifacts")
                or result.get("outputs")
                or ()
            )
            if not isinstance(candidates, (list, tuple)):
                raise RuntimeError("Data_analysis PDOS figure_outputs/figure_artifacts must be an array")
            for item in candidates:
                artifact_id = self._artifact_id(item)
                if artifact_id and self._is_image_artifact(artifact_id, project_root):
                    image_ids.append(artifact_id)

        elif operation_id == "dft.cube.slice.plot":
            read_result = self._successful_operation(api_runner(
                "dft.cube.read",
                project_root=str(project_root),
                source_artifact_id=source_ids[0],
                output_dir=str(output_dir / "cube-volume"),
            ), "dft.cube.read")
            data = read_result.get("data")
            if not isinstance(data, Mapping):
                raise RuntimeError("Data_analysis Cube read did not return volume metadata")
            volume_id = data.get("volume_artifact_id")
            metadata_id = data.get("metadata_artifact_id")
            shape = data.get("shape")
            if (
                not isinstance(volume_id, str) or not volume_id
                or not isinstance(metadata_id, str) or not metadata_id
                or not isinstance(shape, (list, tuple)) or len(shape) != 3
                or any(type(value) is not int or value < 1 for value in shape)
            ):
                raise RuntimeError("Data_analysis Cube read did not return valid registered volume and metadata Artifacts")
            axis = parameters.get("axis", "Z")
            axis_number = {"X": 0, "Y": 1, "Z": 2}.get(str(axis).upper(), axis if type(axis) is int else None)
            if type(axis_number) is not int or axis_number not in (0, 1, 2):
                raise ValueError("Cube slice axis must be X, Y, Z or integer 0, 1, 2")
            slice_kwargs: dict[str, Any] = {
                "project_root": str(project_root),
                "volume_artifact_id": volume_id,
                "metadata_artifact_id": metadata_id,
                "axis": axis,
                "output_dir": str(output_dir / "cube-slices"),
                "export_mode": str(parameters.get("export_mode") or "draft"),
            }
            coordinate = parameters.get("coordinate_angstrom")
            index = parameters.get("index")
            if coordinate is not None and index is not None:
                raise ValueError("Cube slice accepts exactly one of index or coordinate_angstrom")
            if coordinate is not None:
                slice_kwargs["coordinate_angstrom"] = coordinate
            else:
                if index is None:
                    index = shape[axis_number] // 2
                slice_kwargs["index"] = index
            plot_result = self._successful_operation(
                api_runner("dft.cube.slice.plot", **slice_kwargs),
                "dft.cube.slice.plot",
            )
            result = {
                "status": plot_result.get("status"),
                "result": plot_result.get("result") or {},
                "evidence": plot_result.get("evidence") or {},
                "output_artifacts": plot_result.get("output_artifacts") or {},
                "warnings": list(read_result.get("warnings") or ()) + list(plot_result.get("warnings") or ()),
            }
            warnings.extend(read_result.get("warnings") or ())
            warnings.extend(plot_result.get("warnings") or ())
            generated = plot_result.get("output_artifacts")
            if not isinstance(generated, Mapping):
                raise RuntimeError("Data_analysis Cube slice output_artifacts must be an object")
            for key in ("png", "tiff", "svg"):
                artifact_id = self._artifact_id(generated.get(key))
                if artifact_id:
                    image_ids.append(artifact_id)
        else:
            raise RuntimeError(f"unsupported default DFT visualization operation: {operation_id}")

        image_ids = list(dict.fromkeys(image_ids))
        if not image_ids:
            raise RuntimeError(
                f"Data_analysis {operation_id} produced no registered image Artifacts; no placeholder was created"
            )

        # The current Data_analysis Source Data contract exposes descriptors in
        # evidence, outputs, and operation-specific result payloads. Normalize
        # those shapes here, then independently verify the canonical record and
        # bytes before claiming a plot is source-data complete.
        containers: list[Mapping[str, Any]] = []
        for candidate in (
            result,
            result.get("result") if isinstance(result, Mapping) else None,
            result.get("evidence") if isinstance(result, Mapping) else None,
            (result.get("result") or {}).get("evidence")
            if isinstance(result, Mapping) and isinstance(result.get("result"), Mapping) else None,
        ):
            if isinstance(candidate, Mapping):
                containers.append(candidate)
        source_candidates: dict[str, str | None] = {}
        for container in containers:
            artifact_id = container.get("source_data_artifact_id")
            digest = container.get("source_data_sha256")
            if isinstance(artifact_id, str) and artifact_id:
                source_candidates[artifact_id] = str(digest) if digest else None
            for key in ("source_data_artifacts", "source_data_artifact_links"):
                items = container.get(key) or ()
                if isinstance(items, (list, tuple)):
                    for item in items:
                        if isinstance(item, Mapping):
                            source_id = self._artifact_id(item)
                            source_sha = item.get("source_data_sha256") or item.get("sha256")
                            if source_id:
                                source_candidates[source_id] = str(source_sha) if source_sha else None
            output_artifacts = container.get("output_artifacts")
            if isinstance(output_artifacts, Mapping):
                item = output_artifacts.get("source_data")
                if isinstance(item, Mapping):
                    source_id = self._artifact_id(item)
                    if source_id:
                        source_candidates[source_id] = str(item.get("sha256")) if item.get("sha256") else None
            outputs = container.get("outputs") or ()
            if isinstance(outputs, (list, tuple)):
                for item in outputs:
                    if not isinstance(item, Mapping):
                        continue
                    has_source_data_artifact_id = "source_data_artifact_id" in item
                    is_source_data_role = str(item.get("role") or "").casefold() == "source_data"
                    if has_source_data_artifact_id:
                        # Real Data_analysis output entries can be figure Artifacts
                        # that carry a pointer to their accompanying Source Data.
                        # Never interpret the figure's own artifact_id as Source Data.
                        source_id = item.get("source_data_artifact_id")
                    elif is_source_data_role:
                        # Legacy/source-only rows may identify themselves as Source Data.
                        source_id = self._artifact_id(item)
                    else:
                        continue
                    source_sha = item.get("source_data_sha256") or item.get("sha256")
                    if source_id:
                        source_candidates[str(source_id)] = str(source_sha) if source_sha else None

        source_data_artifacts: list[dict[str, Any]] = []
        if source_candidates:
            from .data_analysis_artifact_readback import read_data_analysis_artifact
            for source_id, expected_sha in source_candidates.items():
                readback = read_data_analysis_artifact(
                    source_id,
                    project_root=project_root,
                    api=self.data_analysis_api,
                    expected_sha256=expected_sha,
                )
                if not readback.verified:
                    raise RuntimeError(f"Data_analysis Source Data Artifact failed independent read-back: {source_id}")
                if not set(source_ids).issubset(set(readback.parent_artifact_ids)):
                    raise RuntimeError(
                        f"Source Data Artifact {source_id} does not retain every selected input parent"
                    )
                source_data_artifacts.append({
                    "source_data_artifact_id": readback.artifact_id,
                    "source_data_sha256": readback.sha256,
                    "source_data_format": readback.format_id,
                    "verified_readback": True,
                    "readback": readback.to_receipt(),
                })
        group_name = str(parameters.get("plot_group") or "")
        return {
            "registered_artifacts": image_ids,
            "source_artifact_ids": list(source_ids),
            "source_data_artifacts": source_data_artifacts,
            "plot_group": group_name or None,
            "warnings": [str(item) for item in warnings],
            "operation_response_status": "completed",
        }

    @staticmethod
    def _safe_output_path(raw_path: Any, output_root: Path) -> Path:
        candidate = Path(str(raw_path)).expanduser()
        if not candidate.is_absolute():
            candidate = output_root / candidate
        path = candidate.resolve(strict=True)
        try:
            path.relative_to(output_root.resolve(strict=True))
        except ValueError as exc:
            raise ValueError("Data_analysis renderer output escapes its assigned output directory") from exc
        if candidate.is_symlink() or not path.is_file():
            raise ValueError("Data_analysis renderer output is not a regular non-symlink file")
        return path

    @staticmethod
    def _output_role(path: Path) -> str:
        name = path.name.casefold()
        if "preflight" in name:
            return "figure_preflight_report"
        if "manifest" in name:
            return "figure_manifest"
        if name == "eis_plot_report.json":
            return "plot_report"
        if name == "palette_registry.json":
            return "figure_palette_registry"
        if path.suffix.casefold() in {".tif", ".tiff", ".svg", ".png", ".pdf"}:
            return "figure"
        return "visualization_supporting_artifact"

    def _execute_eis_plot(
        self,
        operation: Mapping[str, Any],
        *,
        input_paths: Sequence[Path],
        output_dir: Path,
        parameters: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        if len(input_paths) != 1:
            raise ValueError("eis.plot requires exactly one verified canonical EIS spectrum Artifact")
        source = Path(input_paths[0]).expanduser().resolve(strict=True)
        if not source.is_file():
            raise FileNotFoundError(f"eis.plot input Artifact is not a regular file: {source}")

        operation_dir = output_dir / f"eis-plot-{uuid.uuid4().hex[:10]}"
        operation_dir.mkdir(parents=True, exist_ok=False)
        renderer = self._load_eis_plot_function()
        renderer_parameters = {
            key: value for key, value in parameters.items()
            if key in _EIS_PLOT_ARGUMENTS
        }
        renderer_parameters["analysis_run_dir"] = str(operation_dir / "analysis_run")
        result = renderer(
            str(source),
            str(operation_dir),
            **renderer_parameters,
        )
        if not isinstance(result, Mapping):
            raise RuntimeError("Data_analysis eis.plot returned a non-object result")

        raw_plot_files = result.get("plot_files") or ()
        if not isinstance(raw_plot_files, (list, tuple)):
            raise RuntimeError("Data_analysis eis.plot plot_files must be an array")
        raw_summaries = result.get("figure_summaries") or ()
        if not isinstance(raw_summaries, (list, tuple)):
            raise RuntimeError("Data_analysis eis.plot figure_summaries must be an array")

        candidates: list[Any] = list(raw_plot_files)
        for summary in raw_summaries:
            if isinstance(summary, Mapping):
                candidates.extend(
                    summary.get(key)
                    for key in ("manifest_path", "preflight_report_path")
                    if summary.get(key)
                )
        if result.get("report_path"):
            candidates.append(result["report_path"])
        palette_path = operation_dir / "analysis_run" / "palette_registry.json"
        if palette_path.is_file():
            candidates.append(palette_path)

        outputs: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in candidates:
            path = self._safe_output_path(item, operation_dir)
            key = str(path)
            if key in seen:
                continue
            seen.add(key)
            suffix = path.suffix.lower().lstrip(".")
            if not suffix:
                raise ValueError(f"Data_analysis renderer output has no file extension: {path.name}")
            outputs.append({
                "path": str(path),
                "format_id": suffix,
                "role": self._output_role(path),
            })

        figure_outputs = [item for item in outputs if item["role"] == "figure"]
        if not figure_outputs:
            raise RuntimeError(
                "Data_analysis eis.plot produced no registered figure files; "
                "no visualization Artifact will be fabricated"
            )
        warnings = list(result.get("warnings") or ())
        status = str(result.get("status") or "unknown").upper()
        if status not in {"PASS", "COMPLETED"}:
            warnings.append(f"Data_analysis eis.plot reported preflight status {status}")
        source_ids = list(parameters.get("source_artifact_ids") or ())
        source_data_artifacts: list[dict[str, Any]] = []
        evidence = result.get("evidence") if isinstance(result.get("evidence"), Mapping) else {}
        source_links = (
            evidence.get("source_data_artifact_links")
            or result.get("source_data_artifact_links")
            or ()
        )
        if isinstance(source_links, (list, tuple)):
            from .data_analysis_artifact_readback import read_data_analysis_artifact
            for link in source_links:
                if not isinstance(link, Mapping):
                    continue
                source_id = str(link.get("source_data_artifact_id") or "")
                source_sha = str(link.get("source_data_sha256") or "")
                if not source_id or len(source_sha) != 64:
                    continue
                readback = read_data_analysis_artifact(
                    source_id, project_root=Path(str(parameters.get("_project_root") or "")),
                    api=self.data_analysis_api, expected_sha256=source_sha,
                )
                if not readback.verified or not set(source_ids).issubset(set(readback.parent_artifact_ids)):
                    raise RuntimeError(f"EIS Source Data Artifact {source_id} failed independent read-back/lineage")
                source_data_artifacts.append({
                    "source_data_artifact_id": readback.artifact_id,
                    "source_data_sha256": readback.sha256,
                    "source_data_format": readback.format_id,
                    "verified_readback": True,
                    "readback": readback.to_receipt(),
                })
        return {
            "source_artifact_ids": source_ids,
            "outputs": outputs,
            "source_data_artifacts": source_data_artifacts,
            "warnings": warnings,
        }

    def execute(
        self,
        operation: Mapping[str, Any],
        *,
        input_paths: Sequence[Path],
        output_dir: Path,
        parameters: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        operation_id = str(operation.get("operation_id") or "")
        registered = {
            str(item.get("operation_id")): item
            for item in self.list_registered_operations()
            if isinstance(item, Mapping) and item.get("operation_id")
        }
        descriptor = registered.get(operation_id)
        if descriptor is None:
            raise RuntimeError(f"visualization operation is not registered by Data_analysis: {operation_id}")
        if descriptor.get("status") != "implemented":
            reason = descriptor.get("runtime_unavailable_reason") or (
                f"Data_analysis operation status is {descriptor.get('status')!r}"
            )
            raise RuntimeError(reason)
        runner = self._runner_for(operation_id)
        if runner is None:
            raise RuntimeError(
                f"registered Data_analysis visualization has no available renderer: {operation_id}"
            )
        execution_parameters = dict(parameters)
        execution_parameters.setdefault("source_artifact_ids", list(parameters.get("source_artifact_ids") or ()))
        execution_parameters["_project_root"] = str(parameters.get("_project_root") or "")
        return runner(
            descriptor,
            input_paths=input_paths,
            output_dir=output_dir,
            parameters=execution_parameters,
        )


def _normalise_key(value: str) -> str:
    return "".join(character.lower() for character in value if character.isalnum())


def _flatten(sources: Sequence[Mapping[str, Any]]) -> list[tuple[str, Any]]:
    rows: list[tuple[str, Any]] = []
    for source in sources:
        for key, value in source.items():
            rows.append((str(key), value))
            if isinstance(value, Mapping):
                rows.extend(_flatten((value,)))
    return rows


def _first_declared(
    sources: Sequence[Mapping[str, Any]],
    aliases: Sequence[str],
) -> Any:
    wanted = {_normalise_key(item) for item in aliases}
    for key, value in _flatten(sources):
        if _normalise_key(key) in wanted and value is not None and value != "":
            return value
    return None


def _receipt_artifact_ids(receipt: Mapping[str, Any]) -> set[str]:
    found: set[str] = set()
    for direction in ("consumed_input_artifacts", "derived_artifacts"):
        values = receipt.get(direction) or ()
        if not isinstance(values, (list, tuple)):
            continue
        for item in values:
            if not isinstance(item, Mapping):
                continue
            nested = item.get("object_ref")
            reference = nested if isinstance(nested, Mapping) else item
            artifact_id = reference.get("object_id") or item.get("artifact_id")
            if artifact_id:
                found.add(str(artifact_id))
    return found


def _method_narrative(request: FinalProjectReportRequest) -> str:
    verified_ids = _receipt_artifact_ids(request.analysis_receipt)
    _, trusted_results = _subtask_rows(request.subtasks, verified_ids)
    sources: list[Mapping[str, Any]] = [request.input_deck_parameters]
    for section in ("method", "structure", "execution"):
        value = request.calculation_plan.get(section)
        if isinstance(value, Mapping):
            sources.append(value)
    operation = request.analysis_receipt.get("operation")
    if isinstance(operation, Mapping) and isinstance(operation.get("effective_parameters"), Mapping):
        sources.append(operation["effective_parameters"])
    sources.extend(trusted_results)

    def show(label: str, aliases: Sequence[str]) -> str:
        value = _first_declared(sources, aliases)
        rendered = _UNDECLARED if value is None else json.dumps(
            value, ensure_ascii=False, sort_keys=True, default=str,
        )
        return f"{label}：{rendered}"

    candidates: list[Any] = []
    for source in sources:
        candidates.extend(source.get(key) for key in ("engine_name", "engine", "software", "program"))
    execution = request.calculation_plan.get("execution")
    if isinstance(execution, Mapping):
        candidates.extend((execution.get("engine_name"), execution.get("backend")))
    method = request.calculation_plan.get("method") if isinstance(request.calculation_plan.get("method"), Mapping) else {}
    execution = request.calculation_plan.get("execution") if isinstance(request.calculation_plan.get("execution"), Mapping) else {}
    metadata = request.calculation_plan.get("metadata") if isinstance(request.calculation_plan.get("metadata"), Mapping) else {}
    explicit_engine_values = [
        method.get("engine_name"),
        request.calculation_plan.get("engine_name"),
        execution.get("engine_name"),
        metadata.get("engine_name"),
        *(source.get("engine_name") for source in sources),
    ]
    explicit_engine = next((value for value in explicit_engine_values if value not in (None, "")), None)
    if explicit_engine is not None:
        explicit_token = str(explicit_engine).casefold()
        if "orca" in explicit_token:
            engine_name = "orca"
        elif "lammps" in explicit_token:
            engine_name = "lammps"
        elif "cp2k" in explicit_token:
            engine_name = "cp2k"
        else:
            raise FinalProjectReportError(
                f"unsupported engine_name {explicit_engine!r}; refusing CP2K narrative fallback"
            )
    else:
        for candidate in candidates:
            token = str(candidate or "").casefold()
            if "orca" in token:
                engine_name = "orca"
                break
            if "lammps" in token:
                engine_name = "lammps"
                break
            if "cp2k" in token:
                engine_name = "cp2k"
                break
        else:
            engine_name = "cp2k"

    plan_id = request.calculation_plan.get("plan_id") or _UNDECLARED
    sentences = [
        "本研究的计算任务依据已冻结的计算方案 "
        + json.dumps(plan_id, ensure_ascii=False, default=str)
        + " 组织和执行。以下方法叙述仅复述冻结方案、显式输入参数及已验真结果记录中能够追溯的信息。",
    ]
    if engine_name == "orca":
        groups = (
            ("软件及版本", ("software_version", "program_version", "version")),
            ("任务类型", ("task_type", "operation", "calculation_type")),
            ("分子电荷", ("charge", "molecular_charge")),
            ("自旋多重度", ("multiplicity", "spin_multiplicity")),
            ("交换-相关泛函", ("functional", "xc_functional", "exchange_correlation", "xc")),
            ("色散校正", ("dispersion_correction", "dispersion", "dispersion_model")),
            ("基组", ("basis_set", "basis_sets", "basis")),
            ("溶剂化模型", ("solvation_model", "solvation", "solvent_model")),
            ("积分网格", ("grid", "defgrid", "integration_grid")),
            ("RI/RIJCOSX 近似与辅助基组", ("ri_approximation", "ri", "rijcosx", "aux_basis", "auxiliary_basis")),
            ("收敛判据", ("convergence_criteria", "convergence")),
            ("热化学温度/压力/低频截断", ("temperature", "pressure", "low_frequency_cutoff", "quasi_harmonic_cutoff")),
            ("波函数与电子结构分析", ("orca_2mkl", "molden_export", "population_analysis", "bond_order_analysis", "analysis_modules")),
        )
        sentences.append("ORCA 方法字段记录为：" + "；".join(show(label, aliases) for label, aliases in groups) + "。")
    elif engine_name == "lammps":
        groups = (
            ("软件及版本", ("software_version", "version", "lammps_version")),
            ("力场家族", ("force_field_family", "family")),
            ("势函数文件", ("potential_files", "potential_file_hashes", "files")),
            ("编译包", ("required_packages", "packages")),
            ("单位制/原子类型", ("units", "unit_style", "atom_style")),
            ("边界条件/模拟盒", ("boundary", "periodicity", "box_dimensions", "simulation_box")),
            ("系综/控温/控压", ("ensemble", "thermostat", "barostat")),
            ("时间步长/截断半径", ("timestep", "pair_cutoff", "pair_style_cutoff")),
            ("长程静电求解器与精度", ("kspace_style", "kspace_accuracy", "kspace_tolerance")),
            ("能量最小化收敛判据", ("etol", "ftol", "maxiter", "maxeval")),
            ("平衡与生产采样步数", ("run_steps", "equilibration_steps", "production_steps")),
        )
        sentences.append("LAMMPS 方法字段记录为：" + "；".join(show(label, aliases) for label, aliases in groups) + "。")
    else:
        sentences.extend([
            "软件及计算环境记录为" + show("软件及版本", ("cp2k_version", "software_version", "program_version", "version")) + "。",
            "理论与模型设置记录为：" + "；".join((
                show("交换-相关泛函", ("functional", "xc_functional", "exchange_correlation", "xc")),
                show("色散校正", ("dispersion_correction", "dispersion", "vdw_method", "vdw")),
                show("基组", ("basis_set", "basis_sets", "orbital_basis", "basis")),
                show("赝势", ("pseudopotential", "pseudo_potential", "potential_file", "potential")),
            )) + "。",
            "数值计算参数记录为：" + "；".join((
                show("CUTOFF", ("cutoff", "cutoff_ry", "cutoff_ev", "plane_wave_cutoff")),
                show("REL_CUTOFF", ("rel_cutoff", "relative_cutoff", "rel_cutoff_ry")),
                show("SCF 收敛判据", ("eps_scf", "scf_tolerance", "scf_convergence", "convergence_criteria")),
                show("展宽参数", ("smearing", "smearing_width", "electronic_temperature", "fermi_dirac")),
                show("混合参数", ("mixing", "mixing_parameter", "alpha", "broyden_mixing")),
            )) + "。",
            "结构与优化设置记录为：" + "；".join((
                show("周期性/边界条件", ("periodicity", "boundary_conditions")),
                show("Poisson 求解器", ("poisson_solver", "poisson", "mt")),
                show("晶胞参数", ("cell", "cell_parameters", "lattice", "lattice_vectors", "abc")),
                show("几何优化器", ("optimizer", "optimization", "geometry_optimizer", "geo_opt")),
            )) + "。",
        ])
    sentences.append("参数核对表中的未声明标记表示当前已验证输入没有提供该字段；本草稿不以软件默认值、经验值或推测补齐。")

    citation_spec: dict[str, Any] = {}
    for source in sources:
        citation_spec.update(source)
    citation_spec["engine_name"] = engine_name
    from .method_citations import resolve_method_citations
    resolved = resolve_method_citations(engine_name, citation_spec)
    if resolved["citation_numbers"]:
        sentences.append("对应的软件与方法学文献编号为 " + ", ".join(resolved["citation_numbers"].values()) + "。")
    body = "## 学术方法叙述草稿\n\n" + "\n\n".join(sentences)
    body += "\n\n" + resolved["references_markdown"].rstrip()
    if resolved["unresolved_citations"]:
        body += "\n\n## Citations requiring author action\n\n"
        body += "\n".join(f"- {item}" for item in resolved["unresolved_citations"])
    return body + "\n"



def _method_sources_for_comparison(
    request: FinalProjectReportRequest,
) -> tuple[list[dict[str, Any]], list[Mapping[str, Any]]]:
    verified_ids = _receipt_artifact_ids(request.analysis_receipt)
    return _subtask_rows(request.subtasks, verified_ids)


def _objective_comparison_block(request: FinalProjectReportRequest) -> str:
    task_rows, _ = _method_sources_for_comparison(request)
    groups: dict[tuple[str, ...], list[tuple[str, float]]] = {}
    eligible_records = 0
    for task, row in zip(request.subtasks, task_rows):
        if not row.get("result_trusted") or _task_status(task) != "COMPLETED":
            continue
        energy = row.get("total_energy_ha")
        if isinstance(energy, bool) or not isinstance(energy, (int, float)):
            continue
        parsed = _parsed_result(task)
        metadata_sources = [task, parsed]
        system = row.get("system")
        structure_id = _first_declared(
            metadata_sources,
            ("structure_id", "model_id", "structure_hash", "structure_sha256", "geometry_id"),
        )
        charge = _first_declared(metadata_sources, ("charge", "total_charge", "net_charge"))
        spin = row.get("spin_multiplicity")
        calculation_type = row.get("calculation_type")
        software_version = row.get("cp2k_version")
        # A comparison is emitted only for records with explicit matching identity
        # and method metadata. Missing values are never treated as equal defaults.
        method = request.calculation_plan.get("method")
        method = method if isinstance(method, Mapping) else {}
        method_sources: list[Mapping[str, Any]] = [request.input_deck_parameters, method]
        method_signature = (
            _first_declared(method_sources, ("functional", "xc_functional", "exchange_correlation", "xc")),
            _first_declared(method_sources, ("basis_set", "basis_sets", "orbital_basis", "basis")),
            _first_declared(method_sources, ("pseudopotential", "pseudo_potential", "potential_file", "potential")),
            _first_declared(method_sources, ("cutoff", "cutoff_ry", "cutoff_ev", "plane_wave_cutoff")),
            _first_declared(method_sources, ("eps_scf", "scf_tolerance", "scf_convergence", "convergence_criteria")),
            _first_declared(method_sources, ("dispersion_correction", "dispersion", "vdw_method", "vdw")),
        )
        signature_values = (
            system, structure_id, charge, spin, calculation_type, software_version,
            *method_signature,
        )
        if any(value is None or value == "" for value in signature_values):
            continue
        eligible_records += 1
        signature = tuple(str(value) for value in signature_values)
        groups.setdefault(signature, []).append((str(row.get("task_id")), float(energy)))

    comparable = [(key, values) for key, values in groups.items() if len(values) >= 2]
    lines = [
        "## 同条件数值对照",
        "",
        "仅在体系、结构标识、净电荷、自旋多重度、计算类型和软件版本均显式一致时，才并列比较已验真总能量；下表的差值仅为记录间数值跨度，不代表统计显著性或自动形成稳定性结论。",
    ]
    if comparable:
        lines += [
            "",
            "| 可比条件 | 记录数 | 最低总能量 (Ha) | 最高总能量 (Ha) | 数值跨度 (Ha) |",
            "|---|---:|---:|---:|---:|",
        ]
        for key, values in comparable:
            energies = [item[1] for item in values]
            condition = " / ".join(key)
            lines.append(
                f"| {condition} | {len(values)} | {min(energies):.10g} | "
                f"{max(energies):.10g} | {max(energies) - min(energies):.10g} |"
            )
    else:
        lines += [
            "",
            f"- 含有限总能量且关联到已验真 Artifact 的完整子任务记录：{eligible_records} 条。",
            "- 当前没有至少两条记录同时满足上述全部可比性字段，因此不计算组间能量差值，也不生成自旋态/稳定性排序。",
        ]
    return "\n".join(lines)


def _insert_section(content_path: str | Path, heading: str, block: str) -> None:
    path = Path(content_path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"manuscript draft is not a regular generated file: {path}")
    current = path.read_text(encoding="utf-8")
    if block.splitlines()[0] in current:
        return
    if heading in current:
        current = current.replace(heading, block + "\n\n" + heading, 1)
    else:
        current = current.rstrip() + "\n\n" + block + "\n"
    path.write_text(current, encoding="utf-8")


def _json_safe_metrics(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return "[NON_FINITE_NUMERIC_VALUE]"
    if isinstance(value, Mapping):
        return {str(key): _json_safe_metrics(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe_metrics(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _flatten_metric_values(value: Any, prefix: str = "") -> dict[str, Any]:
    flattened: dict[str, Any] = {}
    if isinstance(value, Mapping):
        for key, item in value.items():
            name = f"{prefix}.{key}" if prefix else str(key)
            flattened.update(_flatten_metric_values(item, name))
        return flattened
    safe = _json_safe_metrics(value)
    if isinstance(safe, (dict, list)):
        safe = json.dumps(safe, ensure_ascii=False, sort_keys=True, default=str)
    if isinstance(safe, str) and len(safe) > 32000:
        safe = safe[:31980] + "...[truncated in Excel cell; full value retained in JSON]"
    flattened[prefix or "value"] = safe
    return flattened


def _enrich_workbook_with_verified_metrics(
    workbook_path: str | Path,
    request: FinalProjectReportRequest,
) -> None:
    """Add every QC-passed, Artifact-linked parsed result to the task worksheet."""
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError("openpyxl is required to enrich the full results workbook") from exc

    verified_ids = _receipt_artifact_ids(request.analysis_receipt)
    task_rows, _ = _subtask_rows(request.subtasks, verified_ids)
    enriched: list[dict[str, Any]] = []
    metric_columns: set[str] = set()
    for task, row in zip(request.subtasks, task_rows):
        trusted = row.get("result_trusted") is True and _task_status(task) == "COMPLETED"
        parsed = _parsed_result(task) if trusted else {}
        flattened = _flatten_metric_values(parsed)
        metric_columns.update(f"metric.{key}" for key in flattened)
        enriched.append({
            "verified_metrics_json": json.dumps(
                _json_safe_metrics(parsed),
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            ) if trusted else None,
            **{f"metric.{key}": value for key, value in flattened.items()},
        })

    path = Path(workbook_path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"generated results workbook is not a regular file: {path}")
    workbook = load_workbook(path)
    try:
        if "Subtask_Results" not in workbook.sheetnames:
            raise ValueError("generated results workbook is missing Subtask_Results")
        sheet = workbook["Subtask_Results"]
        headers = [cell.value for cell in sheet[1]]
        required_headers = ["verified_metrics_json", *sorted(metric_columns)]
        column_indices: dict[str, int] = {}
        for name in required_headers:
            if name not in headers:
                headers.append(name)
                sheet.cell(row=1, column=len(headers), value=name)
            column_indices[name] = headers.index(name) + 1

        for index, values in enumerate(enriched, start=2):
            for name in required_headers:
                sheet.cell(row=index, column=column_indices[name], value=values.get(name))
        sheet.freeze_panes = "A2"
        if sheet.max_row > 1 and sheet.max_column > 0:
            sheet.auto_filter.ref = sheet.dimensions
        workbook.save(path)
    finally:
        workbook.close()


class _ManuscriptArtifactAPIProxy:
    """Enrich generated Markdown before the existing API registers and hashes it."""

    def __init__(self, delegate: Any, request: FinalProjectReportRequest) -> None:
        self._delegate = delegate
        self._request = request

    def __getattr__(self, name: str) -> Any:
        return getattr(self._delegate, name)

    def register_derived_artifact(
        self,
        project_root: str | Path,
        file_path: str | Path,
        **kwargs: Any,
    ) -> Mapping[str, Any]:
        provenance = kwargs.get("provenance")
        provenance = provenance if isinstance(provenance, Mapping) else {}
        operation = provenance.get("operation")
        operation = operation if isinstance(operation, Mapping) else {}
        deliverable = operation.get("deliverable")
        if deliverable == "computational_methods.md":
            _insert_section(
                file_path,
                "## 方法信息边界",
                _method_narrative(self._request),
            )
        elif deliverable == "project_results_summary.xlsx":
            _enrich_workbook_with_verified_metrics(file_path, self._request)
        elif deliverable == "scientific_conclusions.md":
            _insert_section(
                file_path,
                "## 科学解释边界",
                _objective_comparison_block(self._request),
            )
        return self._delegate.register_derived_artifact(
            project_root,
            file_path,
            **kwargs,
        )


def build_manuscript_grade_deliverables(
    request: FinalProjectReportRequest | Mapping[str, Any],
    *,
    data_analysis_api: Any,
    project_root: str | Path,
    visualization_executor: Any | None = None,
    data_analysis_source_root: str | Path | None = None,
    auto_discover_visualizations: bool = False,
) -> FinalProjectReportResult:
    """Build the four manuscript deliverables from verified records.

    Final/partial/blocked gating, Artifact verification, registration and
    read-back remain delegated to the established final_project_report
    contract. When no executor is supplied, the Data_analysis registry-backed
    default executor is used automatically.
    """
    selected = (
        request
        if isinstance(request, FinalProjectReportRequest)
        else FinalProjectReportRequest.from_mapping(request)
    )
    executor = visualization_executor or DefaultDataAnalysisVisualizationExecutor(
        data_analysis_api,
        source_root=data_analysis_source_root,
    )
    api_proxy = _ManuscriptArtifactAPIProxy(data_analysis_api, selected)
    return generate_final_project_report(
        selected,
        data_analysis_api=api_proxy,
        project_root=project_root,
        visualization_executor=executor,
        auto_discover_visualizations=auto_discover_visualizations,
    )


__all__ = [
    "DefaultDataAnalysisVisualizationExecutor",
    "build_manuscript_grade_deliverables",
]
