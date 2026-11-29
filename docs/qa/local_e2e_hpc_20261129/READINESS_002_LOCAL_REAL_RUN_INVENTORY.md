# 002 Windows 本地真实验收准备度只读盘点

依据：PR #20 评论 `issuecomment-7253064741`。本轮**只做只读 inventory**；未创建/修改/重生成模型、Artifact、Workflow Run 或 CP2K 输入，未改任何本地生产代码、registry、项目状态或 PR，未上传原始数据/坐标/私有路径。

## 0. 结论：**BLOCKED_NO_ELIGIBLE_REAL_RUN**

现有 Windows QA workspace 中**没有**任何真实 Project Run 同时满足 PR #21 prepared-input consumer 验收的六项前置条件。最早阻塞层：`EVIDENCE_REVIEW` 未完成——真实 DOCX 编译产生 `WP1_ORIENTATION_SCOPE_UNRESOLVED` 与 `WP1_FRAGMENT_SPIN_COUNT_MISMATCH`，后续 `start-resolved` Run 停留在 `EVIDENCE_REVIEW=RUNNING`，因此没有模型可进入明确批准、Artifact 冻结、CalculationPlan 冻结和 prepared-input 生成。

## 1. 固定 refs 复核（未使用浮动分支）

| PR | 固定 HEAD | `git ls-remote refs/pull/N/head` | 一致 |
|---|---|---|---|
| #19 | `6a500eef7558b862d61198da505a44800ab828bb` | 同 | PASS |
| #22 | `8a9615a1eb21e511b163ab38f2341cbcfff7fddf` | 同 | PASS |
| #25 | `9beca7dce5e44a5e4f86c36d35947a05f0748765` | 同 | PASS |
| #23 | `7395bd22b2f53246c3afbce28786e53866bdd19c` | 同 | PASS |
| #24 | `571b8f051d047babdae1b49aa1ad2dc598db2522` | 同 | PASS |
| #21 | `86cca4a219dd642e2e4c18819b3a4d204eaba4f2` | 同 | PASS |

## 2. 盘点范围与方法

只读遍历 `<WORKSPACE>` 下本地 QA workspace / Data_analysis registry / ProjectLifecycle SQLite（以 `file:...?mode=ro` URI 打开，不写入），共扫描 14 个含 lifecycle/workflow 表的 SQLite、8 个 Project Run、28 条 registry artifact 记录（其中 4 条命中 `cp2k_input` 格式）。未重新下载 HPC 数据。

## 3. 前置条件逐项实证

| 前置条件 | 状态 | 实证 |
|---|---|---|
| 1. 已完成真实 Evidence Review | **NOT_MET** | 没有任何 DB 的 `EVIDENCE_REVIEW=COMPLETED`；最接近的 Run（`project-cbc1ecdc733642ec`、`project-3b1b9d79f0a24618`、`project-3a9e23ffedfe4ad4`、`project-b2d8a3cc10454413`）均为 `RUNNING`；其余 `PENDING`，DOCX 编译 Run 为 `BLOCKED`。 |
| 2. MODEL_APPROVAL 由用户明确批准 | **NOT_MET** | 所有已扫描 WorkflowStore 的 `model_approval_records = 0`，`MODEL_APPROVAL=PENDING`。 |
| 3. MODEL_ARTIFACT_FREEZE 完成 | **NOT_MET** | 所有 Run 的 `MODEL_ARTIFACT_FREEZE=PENDING`。 |
| 4. 有效 CALCULATION_PLAN | **NOT_MET** | 所有 Run 的 `CALCULATION_PLAN=PENDING`；未见已冻结并绑定已批准结构的 Plan。 |
| 5. PREPARED_AND_REGISTERED CP2K input Artifact | **NOT_MET** | 无 artifact 记录 `status=PREPARED_AND_REGISTERED`，无 `cp2k_input_preparation.json`。命中的 4 条 `cp2k_input` 格式记录中：2 条是 throwaway custody 测试里注册的真实源文件（无 parent、无 preparation provenance），2 条是合成 QA 探针（`cu2.inp` / `cp2k.inp`，parent 为合成 Artifact）。均不合格。 |
| 6. Artifact ID/SHA/parent lineage/DA resolver 路径可回读 | **NOT_MET** | 真实样本 Artifact 没有 parent lineage/preparation provenance；探针 Artifact 虽有 parent，但属于临时 QA 项目与合成父项，不是生产 Project Run。 |

## 4. 代表性 Run 状态（脱敏）

- `project-1020e2056fa24f06`：`status=BLOCKED`，`DOCX_INGEST=COMPLETED`、`PLAN_COMPILE=BLOCKED`、`EVIDENCE_REVIEW=PENDING`。
- `project-a0c49dde569241de`（本轮真实 DOCX 编译）：`status=BLOCKED`，`PLAN_COMPILE=BLOCKED`，其余模型阶段 `PENDING`。
- `project-cbc1ecdc733642ec` / `project-3b1b9d79f0a24618` / `project-3a9e23ffedfe4ad4` / `project-b2d8a3cc10454413`：`DOCX_INGEST=COMPLETED`、`PLAN_COMPILE=COMPLETED`、`EVIDENCE_REVIEW=RUNNING`，后续所有阶段 `PENDING`；`model_approval_records=0`、`workflow_runs=0`。

## 5. 决策与后续

状态：**BLOCKED_NO_ELIGIBLE_REAL_RUN**。按指令停止：不生成模型、Artifact、Workflow Run 或 CP2K 输入；不连接 SSH/HPC/Slurm；不提交 HPC job；不伪造批准或补状态。等待 Agent C 对 PR #24 最新版本的独立复审后，再按 PR #21 runbook 做精确 SHA checkout 与真实 Data_analysis resolver / prepared-input consumer 验收。

## 6. 副作用

SQLite 全部以只读 URI 打开；未修改文件；未创建模型/Artifact；未运行 CP2K/Slurm/SSH；未读取凭据；未上传原始数据或本地绝对路径。

机器可读清单：`READINESS_002_LOCAL_REAL_RUN_INVENTORY.json`。

