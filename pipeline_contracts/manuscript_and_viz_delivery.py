"""Default Data_analysis visualization dispatch and manuscript-grade deliverables.

This layer composes the existing final-report verifier/generator. It does not
create a second Artifact registry, re-parse scientific outputs, or infer
undeclared calculation parameters.
"""
from __future__ import annotations

import importlib
import json
import math
import sys
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .final_project_report import (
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


class DefaultDataAnalysisVisualizationExecutor:
    """Dispatch only plot operations declared by Data_analysis and backed by a renderer.

    The pinned Data_analysis checkout currently exposes EIS plotting as the
    public data_analysis.eis.plot_eis function. Other plot operations are
    exposed only when a callable runner is explicitly supplied or a future
    public adapter exists. Registration metadata alone is never treated as a
    working renderer.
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
        return None

    def list_registered_operations(self) -> Sequence[Mapping[str, Any]]:
        """Return only upstream-registered plot operations, with runtime availability."""
        if self._catalog_cache is not None:
            return tuple(dict(item) for item in self._catalog_cache)

        operations_registry = self._load_registry("operations.json")
        capabilities_registry = self._load_registry("capabilities.json")
        operation_rows = operations_registry.get("operations")
        capability_rows = capabilities_registry.get("capabilities")
        if not isinstance(operation_rows, list) or not isinstance(capability_rows, list):
            raise RuntimeError("Data_analysis registry is missing operations/capabilities arrays")

        capabilities = {
            str(item.get("capability_id")): item
            for item in capability_rows
            if isinstance(item, Mapping) and item.get("capability_id")
        }
        catalog: list[dict[str, Any]] = []
        for raw in operation_rows:
            if not isinstance(raw, Mapping):
                continue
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
                    descriptor["runtime_unavailable_reason"] = (
                        "the upstream operation is registered but no callable public renderer is available"
                    )
            catalog.append(descriptor)

        self._catalog_cache = catalog
        return tuple(dict(item) for item in catalog)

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
        return {
            "source_artifact_ids": list(parameters.get("source_artifact_ids") or ()),
            "outputs": outputs,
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
        return runner(
            descriptor,
            input_paths=input_paths,
            output_dir=output_dir,
            parameters=parameters,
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

    plan_id = request.calculation_plan.get("plan_id") or _UNDECLARED
    sentences = [
        "本研究的计算任务依据已冻结的计算方案 "
        + json.dumps(plan_id, ensure_ascii=False, default=str)
        + " 组织和执行。以下方法叙述仅复述冻结方案、显式输入参数及已验真结果记录中能够追溯的信息。",
        "软件及计算环境记录为"
        + show("软件及版本", ("cp2k_version", "software_version", "program_version", "version"))
        + "。",
        "理论与模型设置记录为："
        + "；".join((
            show("交换-相关泛函", ("functional", "xc_functional", "exchange_correlation", "xc")),
            show("色散校正", ("dispersion_correction", "dispersion", "vdw_method", "vdw")),
            show("基组", ("basis_set", "basis_sets", "orbital_basis", "basis")),
            show("赝势", ("pseudopotential", "pseudo_potential", "potential_file", "potential")),
        ))
        + "。",
        "数值计算参数记录为："
        + "；".join((
            show("CUTOFF", ("cutoff", "cutoff_ry", "cutoff_ev", "plane_wave_cutoff")),
            show("REL_CUTOFF", ("rel_cutoff", "relative_cutoff", "rel_cutoff_ry")),
            show("SCF 收敛判据", ("eps_scf", "scf_tolerance", "scf_convergence", "convergence_criteria")),
            show("展宽参数", ("smearing", "smearing_width", "electronic_temperature", "fermi_dirac")),
            show("混合参数", ("mixing", "mixing_parameter", "alpha", "broyden_mixing")),
        ))
        + "。",
        "结构与优化设置记录为："
        + "；".join((
            show("周期性/边界条件", ("periodicity", "boundary_conditions")),
            show("Poisson 求解器", ("poisson_solver", "poisson", "mt")),
            show("晶胞参数", ("cell", "cell_parameters", "lattice", "lattice_vectors", "abc")),
            show("几何优化器", ("optimizer", "optimization", "geometry_optimizer", "geo_opt")),
        ))
        + "。",
        "参数核对表中的未声明标记表示当前已验证输入没有提供该字段；本草稿不以软件默认值、经验值或推测补齐。",
    ]
    return "## 学术方法叙述草稿\n\n" + "\n\n".join(sentences)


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
    )


__all__ = [
    "DefaultDataAnalysisVisualizationExecutor",
    "build_manuscript_grade_deliverables",
]
