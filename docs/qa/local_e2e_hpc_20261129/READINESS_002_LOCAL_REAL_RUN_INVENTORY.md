# Erratum — 002 因果表述纠正（2026-11-29）

**重要：本报告原文中“WP1 两个科学问题未解决导致 EVIDENCE_REVIEW=RUNNING”的因果表述是错误的，本 Erratum 为准；原始测试事实、Run ID、阶段与 SHAs 均保留，不重写历史报告。**

## 实测事实（只读）

- 按 SHA 重新定位并核对：Resolved Manifest `b0b0ee8da94f54eb9b1dfd9179fe5d7c34a40742a08537f66ec2f980195f183c`；Parent Manifest `89cc15f4e1dcebc5bb336073b509d0fb0cd1eecb91368b2089d956c472d896fa`；Frozen DOCX `eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6`；三者全部匹配。
- Resolved Manifest 的 `confirmed_resolutions` 已包含：`wp1_orientation_scope = per_catalyst`、`wp1_fragment_spin_count_resolution = retain_all_six`，六个候选按序为 `Cu13:M2, Cu13:M4, Cu13:M6, Cu20_support:M1, Cu20_support:M3, SnCu20_support:M2`（6 个唯一）。
- `compilation_status = NEEDS_REVIEW`，`diagnostics = []`（已解决后无阻断诊断）。
- 但 `unresolved_definitions` 仍有 130 条；manifest **没有** `confirmations` 字段；205 条 claims 中 `requires_confirmation = 130`、`mention_only = 75`。这不意味着 160 条 Evidence 必须逐条确认，只说明仍有待确认的 claim 集合。

## 两条路径不可混淆

- `project start <DOCX>`：独立验证原 Frozen DOCX → Parent Manifest 的编译入口；会重新运行 DOCX compiler，原始 Word 中的 WP1 决策自然仍未解决（这是该路径的输出，不是 002 使用的输入）。
- `project start-resolved <resolved-manifest> ...`（002 实际消费路径）：加载 Resolved Manifest，DOCX 只做 SHA/大小/来源血缘核验，**不重新解析 DOCX**。`start_from_resolved_manifest()` 在 `PLAN_COMPILE=COMPLETED` 后按设计把 `EVIDENCE_REVIEW` 置为 `RUNNING`；只有 `confirm_evidence()` 写入 Manifest `confirmations` 并在 `unresolved_definitions` 清空后才置为 `COMPLETED`；`generate_models()` 要求该阶段为 `COMPLETED`。

## EVIDENCE_REVIEW=RUNNING 的真实原因

Run `project-3b1b9d79f0a24618` 停留在 `EVIDENCE_REVIEW=RUNNING` 是因为 `start-resolved` 路径尚未执行 `confirm_evidence()`，且 Resolved Manifest 中仍有 130 条 `unresolved_definitions` / 130 条 `requires_confirmation` claims、无 `confirmations` 字段。**不是** WP1 两项科学决策未解决（那两项已在 Resolved Manifest 中确认）。

## 仍独立的缺项（不得与 WP1 混淆）

该 Run 仍缺：可用于模型生成的 `model_specifications`（原子/坐标/键/fragment 等）、owner-approved 且版本化的 transformation config、已注册 parent Artifact。这些是后续建模输入/工具链的独立缺口，与 WP1 决策无关。

## 结论

状态维持 **BLOCKED_NO_ELIGIBLE_REAL_RUN**，但根因改为“Evidence Review 未确认完成（130 条未解决定义 + 无 confirmations），且模型输入/审批链未建立”，而非“WP1 未解决”。

---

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

