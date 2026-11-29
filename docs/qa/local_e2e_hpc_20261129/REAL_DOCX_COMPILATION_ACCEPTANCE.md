# 真实 Frozen DOCX → Manifest 编译验收（PR #20 评论 `issuecomment-7251084206`）

最高优先级任务已完成：在 PR #19 当前代码隔离 checkout 中，实际执行 `project start <DOCX>` 从原始 Frozen DOCX 生成全新 Manifest，并作为交付物提交到 PR #20 独立诊断分支。未使用 `start-resolved`，未复制 Original/Resolved Manifest，未修改原始 DOCX，未推进建模/freeze-plan/prepare-inputs/HPC。

## 0. 固定输入与代码

- 输入 DOCX：`<WORKSPACE>\hyy\CORR_DFT_Computational_Plan_v4.1_Frozen.docx`，实测 SHA-256 `eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6`，与要求一致。
- Pipeline PR #19 当前 HEAD：`6a500eef7558b862d61198da505a44800ab828bb`，clean。
- CLI help 已先核对（`project start --help`），真实支持 `docx_file`、`--project-id`、`--compiler {generic,corr_dft_v4_1}`、`--plan-version`、`--state-db`、`--output-root`。

## 1. 命令与结果

```powershell
python -m pipeline_contracts.cli project start "<DOCX>" `
  --project-id corr_dft_v4_1 --compiler corr_dft_v4_1 --plan-version v4.1 `
  --state-db <全新目录>\workflow.sqlite --output-root <全新目录>\project_runs
```

- 退出码：**2**（CLI 约定：存在 `blocks_execution=true` 诊断时返回 2；不是异常/崩溃）。
- stdout/stderr 已保留；stderr 为空。
- `project_run_id`：`project-a0c49dde569241de`
- `status`：`BLOCKED`；`compilation_status`：`BLOCKED`；`review_status`：`PENDING`；`source_lineage`：`null`。
- 阶段：`DOCX_INGEST=COMPLETED`、`PLAN_COMPILE=BLOCKED`、`EVIDENCE_REVIEW=PENDING`，其余模型/计划/执行阶段均 `PENDING`；`workflow_runs=0`、`model_approval_records=0`。

## 2. 新生成 Manifest

| 项 | 值 |
|---|---|
| 路径 | `reports/compile_run/project_runs/project-a0c49dde569241de/manifest.json` |
| SHA-256 | `89cc15f4e1dcebc5bb336073b509d0fb0cd1eecb91368b2089d956c472d896fa` |
| 大小 | 见机器可读 JSON |
| 源文件 SHA（Manifest 内记录） | `eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6` |
| 源文件名 / parser / compiler | `CORR_DFT_Computational_Plan_v4.1_Frozen.docx` / `pipeline_contracts.plan_compiler.docx_reader` / `corr_dft_v4_1` |

**新鲜性确认**：本轮命令只传入 DOCX，state/output 均为全新目录，Run ID 为本轮新建；Run 内 `source/` 的 DOCX 副本 SHA 与输入一致；Manifest SHA 与 Resolved Manifest（`b0b0ee8d…`）不同。它与历史 Original Manifest 的 SHA 相同，是因为同一 DOCX 经确定性编译器得到相同字节，**不是复制**：没有传入任何 Manifest 路径，且输出位于新建 Run 目录。原始 DOCX 运行前后 SHA 未变。

## 3. 字段摘要（不修改、不解读为 ACCEPTED）

- `schema_version=1.0.0`；`project_id=corr_dft_v4_1`、`plan_version=v4.1`、`source_format=docx`、`profile_version=1.0.0`。
- 结构：18 sections、2 systems（`Cu-20`、`SnCu-20`）、2 models、5 tasks、205 claims、160 evidence、62 field_provenance 项。
- 科学目标/体系：CO 还原制乙烯（H2CCO）的热力学选择性调控；Cu-20 为 83 原子（70 基底 + Cu13），SnCu-20 为 84 原子（71 基底 + Cu13），价电子 417/426，电荷 0。
- 模型要求：`support_motif` 分别为 `[Cu2(C7H5O5)4]0` 与 `[CuSn(C7H5O5)2(C7H4O5)2(H2O)]0`；cluster formula `Cu13`；两阶段门控（先基态、后吸附）；Cu-q11 / Sn-q14；PBE-D3(BJ)、MOLOPT-SR-GTH、30/34 Å 盒子与 MT 非周期泊松等约束。
- Evidence / Claim / locator：每条 evidence 有 `evidence_id`（如 `docx-block-000001`）与 `source.locator`（`word/document.xml` 的 `part/table/row/column/paragraph`）；claims 带 `evidence_ids`、`source_text` 与 `status`（`requires_confirmation` / `mention_only`）。字段级 `field_provenance` 共 62 项。
- 诊断（阻断）：`WP1_ORIENTATION_SCOPE_UNRESOLVED`、`WP1_FRAGMENT_SPIN_COUNT_MISMATCH`（6 个显式候选 vs 摘要 4），均 `blocks_execution=true`。因此 `compilation_status=BLOCKED`，**不是 ACCEPTED**。

## 4. 失败分类

不是 CLI/代码异常、不是 DOCX 解析失败（成功抽取 160 evidence / 205 claims / 62 provenance），而是**证据审核/科学决策门禁**：Frozen DOCX 中 WP1 的两个科学歧义未由 owner 决策，编译器按设计 fail closed。未通过修改 Manifest、确认状态或 config 绕过。

## 5. 边界

未运行 `generate-models` / `freeze-plan` / `prepare-inputs`；未注册 Artifact；未调用 CP2K、HPC、Slurm；未读取 Cookie/凭据；未开发或修改业务代码。

机器可读结果：`REAL_DOCX_COMPILATION_ACCEPTANCE.json`；完整 Manifest 原样交付：`artifacts/manifest_from_frozen_docx.json`。

