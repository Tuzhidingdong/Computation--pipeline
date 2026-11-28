# Baseline Pilot 最终决定

## 结论

`BLOCKED_BEFORE_PILOT_PLAN` —— 未创建 Pilot Plan，未创建 Pilot Run/WorkflowStore，未提交任何 Slurm Job（实际提交数 0）。

## 必须交付项逐项状态

| # | 项目 | 状态 |
|---|---|---|
| 1 | Repo / branch / commit SHA | 当前 Pipeline 工作区 `5e6e26f...`（分支 `agent-b/pipeline-mock-contracts-20261127`）；PR #6 checkout `54a8a942...`；PR #9 checkout `885df9ee...`。未选择 Pilot 代码版本（阻塞前置） |
| 2 | Project Run / Pilot Run ID | **未创建** |
| 3 | Pilot Plan JSON + SHA | **未创建**（缺审批模型、结构 Artifact、完整参数） |
| 4 | 结构与模型 Artifact ID/SHA | **无**（不存在已登记/已审批候选） |
| 5 | 真实 CP2K 输入 Artifact ID/SHA | **无** |
| 6 | Slurm Job ID / 提交时间 / 状态 | **无**（未提交） |
| 7 | CP2K 输出及 Artifact ID/SHA | **无** |
| 8 | Analysis Run / Evidence Package ID | **无** |
| 9 | WorkflowStore 事件与任务状态 | **无**（未创建独立 Store） |
| 10 | 实际提交 Job 数 | **0** |
| 11 | 失败与未验证项 | 见 `MISSING_INPUTS_AND_CANDIDATES.md` |

## 阻塞根因

1. 无有效模型审批记录（`approval_record=None`、`MODEL_APPROVAL=PENDING`、唯一 model recipe `BLOCKED`/`artifact_ref=None`）。
2. 无结构/模型 Artifact ID/SHA，无完整 CalculationPlan。
3. 无 `runtime.local.json`；Real adapter preflight 实测 `UnavailableWorkflowAdapter`。
4. 无已批准 HPC 资源/队列配置；未连接远端。
5. CP2K 版本与 Basis/Pseudopotential 未由已审批计划绑定。

## 正确处理

按任务书“如果不存在有效的模型审批记录，或关键科学参数没有来源依据，停止提交，只输出缺失项和已有候选，不能绕过审批”执行。未自行批准模型、未猜测参数、未构造占位 Plan、未使用示例 Plan 提交、未把 Literature Evidence 的 `package_id` 缺陷当作放行理由，也未把它误判为计算链不可用（计算链接口已独立盘点为可用）。

## 交付

本地目录：`outputs/baseline_pilot_readiness_20261128/reports/`（本报告、PILOT_INVENTORY.json、MISSING_INPUTS_AND_CANDIDATES.md、REAL_ADAPTER_PREFLIGHT.json、HPC_AND_DEPENDENCY_INVENTORY.md、去敏发布副本）。

GitHub 交付分支与 commit SHA 见最终汇报。本轮未提交 Git commit 到任何既有 PR 分支，未合并、未修改源码。
