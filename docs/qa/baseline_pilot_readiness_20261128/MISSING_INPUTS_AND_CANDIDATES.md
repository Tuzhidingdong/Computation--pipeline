# 缺失项与已有候选（只读盘点）

## 硬性阻塞

1. **不存在有效的模型审批记录**：`final_project_report.json` 中 `approval_record=None`、`approval_integrity_verified=False`、`MODEL_APPROVAL=PENDING`；`planning_bundle.json` 中 `model_recipes[0].status=BLOCKED`、`artifact_ref=None`。全工作区无 `approval_record.json`。按指令不得由 Agent 自行批准模型，不得提交。
2. **不存在结构 Artifact ID/SHA 与模型 Artifact ID/SHA**：无已登记的真实结构文件与审批绑定。
3. **不存在完整 CalculationPlan**：`scientific_calculation_plan=None`，全工作区无 `calculation_plan.json`；Pilot Plan 无法从权威来源编译。
4. **不存在 `runtime.local.json`**：全盘仅有 `runtime.local.example.json`。Real CP2K adapter 实测返回 `UnavailableWorkflowAdapter`，preflight `ready=false`：
   `Real execution configuration not found: .pipeline/runtime.local.json`
5. **远端 HPC 资源/队列未配置**：虽有 `hpc`、`bscc-a` alias 与两套 Skill，但无 runtime 配置、无已批准资源申请；未连接集群，未查询队列。
6. **CP2K 版本与基组/赝势未由已审批计划绑定**：本机有 CP2K 7.1 二进制与 `BASIS_MOLOPT`/`GTH_POTENTIALS`，但无 q11/q14 专用文件，也无法确认目标版本（冻结计划要求 CP2K 2024+）。

## 已有候选（不视为可提交）

- 唯一已有的模型 recipe：`planning_bundle.json` 中 1 条 `model_recipes`，状态 `BLOCKED`，`artifact_ref=None`。不是已审批候选。
- 唯一已有的项目级 Planning Bundle：`bundle-c0754c30b3143ad15315`，状态 `BLOCKED`。
- 公开示例 `examples/cp2k_geo_opt_energy_plan.json` 为 `example_only`，不能用于真实提交。
- 冻结 DOCX / Manifest / Profile 存在且 SHA 已核验，但 Manifest 本身处于 `BLOCKED`（WP1 两项科学决策未决）。

## 可以确认的计算链能力（独立检查，不构成放行）

- Data_analysis `dft.artifact.read`、`dft.normalized_result.package` 在 `operations.json` 中为 `implemented`；`cp2k-output-tools` reader 已登记。
- `register_inputs` / `register_derived_artifact` / `resolve_artifact_path` 真实 API 此前已在合成项目中跑通闭环（与本轮无关但说明计算链自身接口可用）。
- chem-scitoolkit 输入构建器（`CP2KInputBuilder.build_finite_system`）、ASE 3.29.0、cp2klint、cp2k-output-tools 源码均可用。
- 这些能力不能替代模型审批、Artifact 绑定和 runtime 配置；因此仍不得提交。

## 结论

`BLOCKED_BEFORE_PILOT_PLAN`：未创建 `pilot_plan.json`、`pilot_plan_source_map.json`、`pilot_plan_validation.json`、`pilot_preflight_report.json`；未创建 Pilot Run / WorkflowStore；未提交任何 Slurm Job。等待用户提供已审批模型候选、结构 Artifact、完整 CalculationPlan 与真实 runtime 配置后再建立新 Pilot Run。
