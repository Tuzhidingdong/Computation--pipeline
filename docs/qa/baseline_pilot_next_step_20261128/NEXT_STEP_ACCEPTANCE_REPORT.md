# Baseline Pilot 前置决策与环境准备报告（下一步）

结论：`BLOCKED_BEFORE_PILOT_PLAN` 仍成立。本轮只做只读提取与路径确认；未创建 Pilot Run/WorkflowStore，未批准模型，未连接 HPC，未提交 Job，未修改任何源码或科学资料。

固定 SHA 已复核：DOCX `eaa4044…315aec8`、Manifest `89cc15f4…d896fa`、Profile `c4f069ba…9e6cd96`，与上一轮完全一致；工作区 clean。

## 1. 两项 WP1 决策（需要用户明确批准）

| 决策 ID | 字段 | 原文事实 | 候选选项 | 需要用户确认 |
|---|---|---|---|---|
| `WP1_ORIENTATION_SCOPE_UNRESOLVED` | `tasks.WP1.orientation_scope` | DOCX table 7 row 2 col 2/3、paragraph 11：ASE+MACE 预筛多种停靠方位，每催化剂保留 3–4 个差异化候选，2×(3~4)=6~8 次全弛豫；DOCX **无 “15”**。TASK_PLAN:192 给出 15 但要求 Manifest 明确 scope，不得从措辞推断 | `per_catalyst` / `across_both_systems`（来自 TASK_PLAN 与 Profile/CLI，不是 DOCX 明示方案清单） | 选择一个值 + rationale；若需要按体系拆分，须给出拆分依据 |
| `WP1_FRAGMENT_SPIN_COUNT_MISMATCH` | `tasks.WP1.isolated_fragment_spin_candidate_count` | DOCX table 5 row 6 col2/3 与 table 3 row7 col3 明确六个孤立碎片候选；table 7 row2 col3 汇总写“4 单点”。TASK_PLAN:204/206/928 要求保留所列候选并对账，不得静默删减 | `retain_all_six` / `select_four_explicitly`；后者必须给出精确四个 ID | 选择对账方式；若选四项，列出四个候选 ID（Cu13:M2/M4/M6、Cu20_support:M1/M3、SnCu20_support:M2 中的四个） |

完整原文、Evidence ID（`docx-block-000121/000122/000037/000079/000080/000030/000122`）、TASK_PLAN 行号、影响与缺证见 `WP1_DECISION_BRIEF.md`、`WP1_DECISION_SOURCE_MAP.json`、`WP1_UNRESOLVED_FIELDS.json`。
Agent 未选择任何值，未调用 `resolve-v41-planning`。

## 2. 模型生成 / Artifact / 审批 / CalculationPlan 实际路径

源码验证（PR #6 checkout `54a8a942`）：
- WP1 决策：`resolve-v41-planning` CLI（`cli.py:156-162,200-213`）→ `confirm_v41_resolutions()`（`plan_rules.py:95-126`）写 `confirmed_resolutions`。
- 新不可变 Project Run：`project start <docx> --project-id corr_dft_v4_1 --compiler corr_dft_v4_1 --plan-version v4.1 --state-db <new> --output-root <new>`（`project_pipeline.py:268-322`）。
- 证据确认：`project confirm`（`cli.py:123-127`、`project_pipeline.py:344-398`），仅当 `PLAN_COMPILE=COMPLETED`。
- 模型候选：`project resume ... --mode mock --integration-factory <module:function> --model-spec <json>`（`cli.py:141-146`）；`generate_models()`（`project_pipeline.py:400-449`）→ `model_plugin/pipeline.py:15 generate_validate_review()`，候选登记经 `model_plugin/artifacts.py:44/55` 调用真实 Data_analysis `register_derived_artifact()`，写 `<run>/model_candidates/` 与 `<run>/model_pipeline_result.json`，状态 `AWAITING_APPROVAL`。
- 用户审批：`project approve <run> --candidate-id <id> --approver <name> --approve`（`cli.py:137-140`）；`approve_model()`（`project_pipeline.py:463-505`）写 `<run>/approval/approval_record.json` 并冻结 Artifact ID/SHA。
- CalculationPlan：审批后 `resume_mock()`（`project_pipeline.py:637-721`）用 `compile_runtime_calculation_plan()` 生成 `<run>/calculation_plan.json` 并创建 **Mock** Workflow Run；真实执行另走 `run <plan> --runtime-config <runtime.local.json> --state-db <new>`（`cli.py`）。
- **实际限制**：CLI 没有“用 resolved manifest 启动新 Run”的子命令；测试用 API `start_from_compilation(..., CompilationResult(...))`（`test_project_pipeline_e2e.py:195-208`）。需由 owner/Agent B 决定如何接入，不得自行设计命令。

详见 `MODEL_AND_APPROVAL_PATH.md`。

## 3. CP2K / Basis / Pseudopotential

- 本机 `cp2k.psmp`/`cp2k.popt` 是 **Linux ELF 二进制**，Windows 无法执行；`--version` 检查失败，未取得运行时版本。不能把路径中的 7.1 当作验证版本，也不能认为满足冻结计划 CP2K 2024+。
- `BASIS_MOLOPT` 有 Cu q11；`GTH_POTENTIALS` 有 Cu GTH-PBE-q11。
- **Sn-q14 缺失**：本地 Sn 只有 q4 基组与 GTH-PBE-q4 赝势；不能用 q4 替代 q14。需用户提供批准的数据文件/安装目录。未下载、未安装。
- 详见 `CP2K_BASIS_RUNTIME_READINESS.md`。

## 4. Data_analysis 真实项目根

- 找到 PR #11 精确源码 checkout（`Data_analysis_489ac0`），但**未找到用户真实项目根**（无真实 `registry/artifacts/`、`data/original_received/`）。
- 仅存在 QA 合成项目，不得冒充真实项目。未创建空项目根。
- 详见 `DATA_ANALYSIS_PROJECT_ROOT_READINESS.md`。

## 5. UCAS / BeiLong 配置选择与缺项

- 两套 alias/skill/脚本/模板都存在；UCAS 模板有示例 account/partition/module，BeiLong 模板 account/partition 为 null 并要求 live discovery。
- 未选定后端；`runtime.local.json` 不存在；backend、remote_root、skill 脚本、account、partition、module、nodes/tasks/mem/time 全部缺失。示例值不是真实配置。
- 未连接远端、未查询队列。详见 `HPC_BACKEND_CONFIGURATION_OPTIONS.md`、`RUNTIME_MISSING_FIELDS.json`。

## 6. 用户决策后的下一步命令（未执行，占位符需 owner 填写）

```powershell
# 1) 写入两项 WP1 决策（PR#6 checkout）
python -m pipeline_contracts.cli resolve-v41-planning <manifest.json> `
  --orientation-scope <per_catalyst|across_both_systems> `
  --fragment-spin-resolution <retain_all_six|select_four_explicitly> `
  [--fragment-spin-candidate <CANDIDATE_ID> ...] `
  --confirmed-by <owner> --rationale <text> --output <resolved_manifest.json>

# 2) 新建独立 Project Run（保留原 Run）
python -m pipeline_contracts.cli project start <frozen_docx> `
  --project-id corr_dft_v4_1 --compiler corr_dft_v4_1 --plan-version v4.1 `
  --state-db <new_qa_state.sqlite> --output-root <new_qa_output_root>

# 3) 证据确认 → 模型生成（Mock workflow 入口，仅用于候选生成）
python -m pipeline_contracts.cli project confirm <run_id> --state-db <db> --output-root <root> `
  --evidence-id <id> --confirmed-by <owner> --rationale <text> --changes <json>
python -m pipeline_contracts.cli project resume <run_id> --state-db <db> --output-root <root> `
  --mode mock --integration-factory <module:function> --model-spec <model_spec_bundle.json>

# 4) 用户明确审批（不可由 Agent 执行）
python -m pipeline_contracts.cli project approve <run_id> --state-db <db> --output-root <root> `
  --candidate-id <id> --approver <owner> --approve

# 5) 真实执行（需真实 runtime.local.json，另行授权）
python -m pipeline_contracts.cli run <calculation_plan.json> --runtime-config <runtime.local.json> --state-db <new_workflow.sqlite>
```
注意：`--mode mock` 只用于候选生成/Planning，不是真实 CP2K 执行入口；`resolved_manifest.json` 如何接入新 Run 目前只有 API 级路径，需 owner/Agent B 确认。

## 7. 仍然阻断 Pilot 的条件

1. WP1 两项科学决策未确认；
2. 无有效模型审批记录/候选 Artifact ID·SHA；
3. 无真实 Data_analysis 项目根与结构 Artifact；
4. 无完整 CalculationPlan；
5. 无真实 `runtime.local.json` 与已批准 HPC 资源；
6. CP2K 2024+ 运行时与 Sn-q14 basis/pseudopotential 缺失。

上述任一项未解决，均不得进入模型生成、Plan 编译或真实提交。
