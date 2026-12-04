"""Standalone recovered-subtask QC and evidence-based next-step advisor."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
import hashlib
import inspect
from pathlib import Path
from typing import Any, Mapping, Sequence


class QCVerdict(str, Enum):
    PASSED_CONVERGED = "PASSED_CONVERGED"
    COMPLETED_NOT_CONVERGED = "COMPLETED_NOT_CONVERGED"
    SCF_OR_RUNTIME_FAILED = "SCF_OR_RUNTIME_FAILED"
    INTEGRITY_BLOCKED = "INTEGRITY_BLOCKED"


@dataclass(frozen=True)
class SubtaskPostprocessBrief:
    task_id: str
    case_id: str | None
    run_type: str
    qc_verdict: str
    cp2k_version: str | None = None
    program_normal_termination: bool | None = None
    scf_converged: bool | None = None
    geometry_optimization_completed: bool | None = None
    artifact_checks: Mapping[str, Any] = field(default_factory=dict)
    metrics: Mapping[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    factual_conclusions: tuple[str, ...] = ()
    next_actions: tuple[Mapping[str, Any], ...] = ()
    scientific_review: str = "NOT_ASSESSED"
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["warnings"] = list(self.warnings)
        value["factual_conclusions"] = list(self.factual_conclusions)
        value["next_actions"] = [dict(x) for x in self.next_actions]
        value["scientific_review"] = "NOT_ASSESSED"
        return value

    def to_markdown(self) -> str:
        def check(value: bool | None) -> str:
            return "☑ 是" if value is True else ("☐ 否" if value is False else "☐ 未知/未提供")
        lines = [
            "# 子任务收回质检报告：" + self.task_id, "",
            "- Case：" + str(self.case_id or "未提供"),
            "- 类型：" + self.run_type, "- 质检等级：**" + self.qc_verdict + "**",
            "- CP2K：" + str(self.cp2k_version or "未从质检数据获得"), "",
            "## 质量检测",
            "- 程序正常结束（PROGRAM ENDED AT）：" + check(self.program_normal_termination),
            "- SCF 收敛：" + check(self.scf_converged),
            "- 几何优化完成：" + check(self.geometry_optimization_completed),
            "", "## Artifact 完整性",
        ]
        for name, detail in self.artifact_checks.items():
            lines.append("- " + name + "：" + ("通过" if detail.get("verified") else "失败/未知")
                         + "（" + str(detail.get("artifact_id", "无 ID")) + "）")
        lines.extend(["", "## 已验证数值"])
        for key, value in self.metrics.items():
            lines.append("- " + key + "：" + (str(value) if value is not None else "未获得（None）"))
        lines.extend(["", "## 客观结论"])
        lines.extend("- " + x for x in self.factual_conclusions)
        if not self.factual_conclusions:
            lines.append("- 暂无可确认的数值结论")
        lines.extend(["", "## 后续推进"])
        for action in self.next_actions:
            lines.append("- **" + str(action.get("action", "待处理")) + "**：" + str(action.get("detail", "")))
            if action.get("task_id"):
                lines.append("  - 下游任务：" + str(action["task_id"]))
            if action.get("required_artifact_ids"):
                lines.append("  - 所需 Artifact：" + ", ".join(action["required_artifact_ids"]))
        if self.warnings:
            lines.extend(["", "## 警告"])
            lines.extend("- " + x for x in self.warnings)
        lines.extend(["", "- 科学审核：NOT_ASSESSED（本报告不替代科学审核）"])
        return "\n".join(lines) + "\n"


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_id(ref: Any) -> str:
    if isinstance(ref, str):
        return ref
    if isinstance(ref, Mapping):
        value = ref.get("artifact_id", ref.get("id"))
    else:
        value = getattr(ref, "artifact_id", getattr(ref, "id", None))
    if not isinstance(value, str) or not value:
        raise ValueError("Artifact 引用缺少 artifact_id")
    return value


def _verify_artifact(api: Any, root: str | Path, ref: Any) -> dict[str, Any]:
    # Canonical helper invokes load_artifact_record, resolve_artifact_path and
    # open_artifact, and verifies the provider-recorded SHA-256 and byte count.
    from .data_analysis_artifact_readback import read_data_analysis_artifact
    aid = _artifact_id(ref)
    checked = read_data_analysis_artifact(aid, project_root=root, api=api)
    resolved = Path(api.resolve_artifact_path(str(Path(root).resolve()), aid))
    if not resolved.is_file():
        raise ValueError("Artifact resolver did not return a regular file: " + aid)
    actual = _sha(resolved)
    if actual != checked.sha256 or actual != checked.bytes_sha256:
        raise ValueError("Artifact resolved bytes SHA-256 mismatch: " + aid)
    return {"artifact_id": aid, "sha256": actual, "record_sha256": checked.sha256,
            "verified": True, "format_id": checked.format_id, "size_bytes": checked.size_bytes}


def _parse_metrics(api: Any, root: str | Path, aid: str, warnings: list[str]) -> dict[str, Any]:
    keys = {
        "total_energy": ("total_energy", "total_energy_hartree", "energy_hartree", "final_energy"),
        "scf_steps": ("scf_steps", "scf_step_count", "number_of_scf_steps", "scf_iterations"),
        "optimization_steps": ("optimization_steps", "geo_opt_steps", "geometry_steps", "optimization_step_count"),
        "max_force": ("max_force", "maximum_force", "max_force_au"),
        "max_displacement": ("max_displacement", "maximum_displacement", "max_displacement_bohr"),
    }
    result = {key: None for key in keys}
    if getattr(api, "supports_dft_analysis", False) is not True:
        warnings.append("Data_analysis 未声明 supports_dft_analysis；未调用 DFT 解析操作。")
        return result
    try:
        operation = api.run_dft_operation
        # The pinned DataAnalysisArtifactAPI exposes
        # run_dft_operation(operation_id, **parameters). Keep compatibility
        # with older host adapters whose positional contract was
        # (project_root, operation_id, request).
        try:
            signature = inspect.signature(operation)
            parameters = signature.parameters
        except (TypeError, ValueError):
            parameters = {}
        names = set(parameters)
        accepts_kwargs = any(
            item.kind is inspect.Parameter.VAR_KEYWORD
            for item in parameters.values()
        ) if parameters else False
        if "request" in names or (
            "project_root" in names and "operation_id" in names and len(parameters) >= 3
        ):
            parsed = operation(
                str(root), "dft.artifact.read", {"artifact_id": aid}
            )
        elif "operation_id" in names or accepts_kwargs:
            parsed = operation(
                "dft.artifact.read", project_root=str(root), artifact_id=aid
            )
        else:
            # Positional-only/opaque wrappers: prefer the canonical positional
            # operation id with named API parameters rather than reviving the
            # incorrect (root, operation, request) call.
            parsed = operation(
                "dft.artifact.read", project_root=str(root), artifact_id=aid
            )
        def flatten(value: Any) -> dict[str, Any]:
            out: dict[str, Any] = {}
            if isinstance(value, Mapping):
                for key, item in value.items():
                    if isinstance(item, Mapping):
                        out.update(flatten(item))
                    else:
                        out[str(key).lower().replace("-", "_")] = item
            return out
        flat = flatten(parsed)
        for name, aliases in keys.items():
            value = next((v for k, v in flat.items() if k.rsplit(".", 1)[-1] in aliases
                          and isinstance(v, (int, float)) and not isinstance(v, bool)), None)
            result[name] = value
            if value is None:
                warnings.append("解析结果未提供 " + name + "；保留 None，不进行估算。")
    except Exception as exc:
        warnings.append("Data_analysis DFT 解析失败，数值指标保留 None：" + type(exc).__name__ + ": " + str(exc))
    return result


def _actions(verdict: QCVerdict, downstream: Sequence[Mapping[str, Any]],
             structure_id: str | None) -> list[dict[str, Any]]:
    if verdict is QCVerdict.PASSED_CONVERGED:
        actions = []
        for task in downstream:
            kind = str(task.get("run_type", task.get("type", ""))).upper()
            required = list(task.get("required_artifact_ids") or task.get("input_artifact_ids") or [])
            if structure_id and kind in {"ENERGY", "PDOS"} and structure_id not in required:
                required.append(structure_id)
            actions.append({"action": "UNLOCKED_AWAITING_OWNER_AUTHORIZATION",
                            "task_id": task.get("task_id", task.get("id")),
                            "required_artifact_ids": required,
                            "detail": "质检通过；实际提交必须等待用户/Owner 明确授权。",
                            "submission_authorized": False})
        return actions or [{"action": "NO_DOWNSTREAM_TASK", "detail": "未提供下游依赖任务；不自动创建任务。"}]
    if verdict is QCVerdict.COMPLETED_NOT_CONVERGED:
        detail = "程序正常结束但几何优化未完成。阻断下游；可评估从末步已登记结构续算并增加 MAX_ITER，或检查优化器/步长设置。"
    elif verdict is QCVerdict.INTEGRITY_BLOCKED:
        return [{"action": "BLOCK_ALL", "detail": "Artifact 登记/字节完整性未通过；修复来源与哈希链后重新质检。", "submission_authorized": False}]
    else:
        detail = "检查 PROGRAM ENDED AT、SCF 收敛记录、输出截断、walltime/作业退出码、输入参数及调度器日志。"
    return [{"action": "BLOCK_DOWNSTREAM", "detail": detail, "submission_authorized": False}]


def evaluate_recovered_subtask(
    subtask: Mapping[str, Any], artifacts: Mapping[str, Any], *,
    data_analysis_api: Any, project_root: str | Path, cst_qc: Mapping[str, Any],
    downstream_tasks: Sequence[Mapping[str, Any]] | None = None,
) -> SubtaskPostprocessBrief:
    """Read back registered artifacts, extract parser-backed metrics and advise next steps."""
    task_id = str(subtask.get("task_id") or "")
    run_type = str(subtask.get("run_type") or "").upper()
    if not task_id or run_type not in {"GEO_OPT", "ENERGY", "PDOS"}:
        raise ValueError("subtask.task_id and run_type (GEO_OPT/ENERGY/PDOS) are required")
    warnings: list[str] = []
    checks: dict[str, Any] = {}
    try:
        if "cp2k_output" not in artifacts:
            raise ValueError("缺少已登记的 cp2k_output Artifact 引用")
        checks["cp2k_output"] = _verify_artifact(data_analysis_api, project_root, artifacts["cp2k_output"])
        if artifacts.get("optimized_structure") is not None:
            checks["optimized_structure"] = _verify_artifact(data_analysis_api, project_root, artifacts["optimized_structure"])
    except Exception as exc:
        warnings.append("Artifact 完整性阻断：" + type(exc).__name__ + ": " + str(exc))
        verdict = QCVerdict.INTEGRITY_BLOCKED
        return SubtaskPostprocessBrief(task_id, subtask.get("case_id"), run_type, verdict.value,
            artifact_checks=checks, warnings=tuple(warnings),
            next_actions=tuple(_actions(verdict, (), None)))

    def flag(key: str) -> bool | None:
        value = cst_qc.get(key)
        return value if type(value) is bool else None
    normal, scf, geo = flag("program_normal_termination"), flag("scf_converged"), flag("geometry_optimization_completed")
    missing = [k for k, v in (("program_normal_termination", normal), ("scf_converged", scf)) if v is None]
    if normal is not True or scf is not True or missing:
        verdict = QCVerdict.SCF_OR_RUNTIME_FAILED
        if missing:
            warnings.append("关键质检字段缺失：" + ", ".join(missing))
    elif run_type == "GEO_OPT" and (geo is not True or "optimized_structure" not in checks):
        verdict = QCVerdict.COMPLETED_NOT_CONVERGED if geo is False else QCVerdict.SCF_OR_RUNTIME_FAILED
        if geo is None:
            warnings.append("缺少 geometry_optimization_completed 判据。")
        if "optimized_structure" not in checks:
            warnings.append("GEO_OPT 缺少已登记且通过 SHA-256 核验的 optimized_structure。")
    else:
        verdict = QCVerdict.PASSED_CONVERGED

    metrics = _parse_metrics(data_analysis_api, project_root, checks["cp2k_output"]["artifact_id"], warnings)
    facts: list[str] = []
    if metrics["total_energy"] is not None:
        facts.append("官方解析结果报告总能量 " + str(metrics["total_energy"]) + "（单位语义以 Data_analysis reader 为准）。")
    if metrics["optimization_steps"] is not None:
        facts.append("官方解析结果报告几何优化步数 " + str(metrics["optimization_steps"]) + "。")
    structure_id = checks.get("optimized_structure", {}).get("artifact_id")
    if structure_id:
        facts.append("末态结构 Artifact " + structure_id + " 已完成登记读回与 SHA-256 核验。")
    spin = subtask.get("spin_label") or subtask.get("spin")
    if spin:
        facts.append("本结果属于自旋标签 " + str(spin) + " 的独立平行计算；不跨自旋排序或选择基态。")
    return SubtaskPostprocessBrief(
        task_id, subtask.get("case_id"), run_type, verdict.value,
        cp2k_version=cst_qc.get("cp2k_version") if isinstance(cst_qc.get("cp2k_version"), str) else None,
        program_normal_termination=normal, scf_converged=scf,
        geometry_optimization_completed=geo, artifact_checks=checks, metrics=metrics,
        warnings=tuple(warnings), factual_conclusions=tuple(facts),
        next_actions=tuple(_actions(verdict, downstream_tasks or (), structure_id)),
        metadata={k: subtask[k] for k in ("system_label", "spin_label", "system", "spin") if k in subtask},
    )
