# Local Agent — 本地真实执行与 HPC 提交验收报告（2026-11-29）

依据：PR #15 评论 `issuecomment-7250414893`（Local Agent 唯一负责本地真实执行）。角色边界：只做测试与诊断，未开发算法、未修改 Pipeline/CST/DA 源代码，未修改 main/PR #15/PR #19，未修改任何原始输入。所有结论区分 Hosted CI / Mock / 真实本地 API/Builder / 真实 HPC 提交。

## 0. 逐项结论

| # | 项目 | 结果 |
|---|---|---|
| 1 | 原始 Frozen DOCX / Original Manifest / Resolved Manifest 按 SHA 定位与核对 | **PASS**（3/3，运行前后字节不变） |
| 2 | PR #15 精确 HEAD 干净 checkout + `project start-resolved` + 8 项断言 | **PASS**（9/9 断言，`project-3b1b9d79f0a24618`） |
| 3 | PR #19 精确 HEAD 的 Manifest → ModelSpec → ASE 结构文件链 | **BLOCKED**（真实 CLI 在 `EVIDENCE_REVIEW` 门禁前 fail closed；Resolved Manifest 无 `model_specifications`；无已批准 transform config/父 Artifact） |
| 4 | `freeze-plan` → `prepare-inputs` → CP2K `.inp` 注册/resolver/SHA | **NOT RUN**（前置条件 3 未通过；无已批准结构 Artifact） |
| 5 | UCAS_HPC / BeiLong_HPC 实际提交 | **NOT RUN**（门 3/4 未通过且无用户明确批准；未连接集群、未提交 Slurm） |
| 6 | GitHub 证据回传（独立分支 + Draft PR + PR 评论） | **PASS**（见本报告末尾 Delivery） |

没有把 synthetic fixture 当作生产验收。本报告未包含真实 HPC Job ID，因为第 4 节门禁未通过，按评论要求停止提交。

## 1. 环境与精确 pinned HEAD

Windows 本地，Python 3.12.4（Anaconda 64-bit），pytest 9.2.0，ASE 3.29.0，jsonschema 4.26.0，Pillow 10.3.0，numpy 1.26.4。所有 pytest 使用 `TEMP/TMP=C:\t` 与短 `--basetemp`。

| 代码 | 要求 HEAD | 实测 HEAD | `git status --porcelain` |
|---|---|---|---|
| Pipeline PR #15 | `19e86b85a81da9dab0f8e065effdbb5e01a40a21` | 同 | 空 |
| Pipeline PR #19 | `b0b6d6ddecc9b55f90b1fb6304af57704bd55373` | 同 | 空 |
| Data_analysis PR #11 | `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11` | 同 | 空 |
| chem-scitoolkit PR #1 | `fcdb0405b0336a50bab46947039a700505a2a00a` | 同 | 空 |

四个 checkout 均为独立 detached worktree，与既有项目工作区隔离。未安装/调用本地 CP2K 可执行文件；未读取 SSH 密钥、Cookie 或凭据；未调用 HPC Skill。

## 2. 第 1 节：真实原始输入验证

按 SHA-256 搜索本地文件（非按文件名），逐个复算并二次核对：

| 文件 | 要求/实测 SHA-256 | 使用的本地绝对路径 | 结果 |
|---|---|---|---|
| Resolved Manifest | `b0b0ee8da94f54eb9b1dfd9179fe5d7c34a40742a08537f66ec2f980195f183c` | `F:\cp2k practical\outputs\wp1_resolution_20261128\manifest_wp1_resolved.json` | 匹配 |
| Original Parent Manifest | `89cc15f4e1dcebc5bb336073b509d0fb0cd1eecb91368b2089d956c472d896fa` | `F:\cp2k practical\hyy\real_docx_data_analysis_acceptance_20261128\outputs\project-1020e2056fa24f06\manifest.json` | 匹配 |
| Frozen DOCX | `eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6` | `F:\cp2k practical\hyy\real_docx_data_analysis_acceptance_20261128\inputs\CORR_DFT_Computational_Plan_v4.1_Frozen.docx`（330696 bytes） | 匹配 |

运行 `project start-resolved` 前后三个 SHA 完全相同，原始文件未被改写。**PASS。**

## 3. 第 1 节续：`project start-resolved` 全新 WorkflowStore

在 PR #15 pinned checkout 上执行（完整命令与 stdout/stderr 见 `logs/section_a_console.txt`、`logs/section_a_start_resolved.txt`）：

```powershell
python -m pipeline_contracts.cli project start-resolved <resolved> `
  --parent-manifest-file <parent> --docx-file <docx> `
  --project-id corr_dft_v4_1 `
  --project-profile .\projects\corr_dft_v4_1\project_profile.json `
  --expected-resolved-manifest-sha256 b0b0ee8d...f183c `
  --expected-parent-manifest-sha256 89cc15f4...896fa `
  --expected-frozen-docx-sha256 eaa40442...3ef6 `
  --state-db <全新目录>\workflow.sqlite --output-root <全新目录>\project_runs
```

- 退出码：`0`
- `project_run_id`：`project-3b1b9d79f0a24618`，`project_id`：`corr_dft_v4_1`
- 随后 `project status` / `project review` / `project report` 退出码均为 `0`，均返回同一 Run ID。

断言（脚本 `section_a_assert.py`，结果 `section_a_results.json`）：

| # | 断言 | 结果 |
|---|---|---|
| 1 | 返回 ID/project ID 与三个 SHA 精确匹配；Profile SHA `c4f069ba50d1629d16da8322f976347fd46c154bc3fca541471994b509e6cd96` | PASS |
| 2 | `source_lineage.json` 记录 Pipeline commit `19e86b85...` 与四个精确源 SHA | PASS |
| 3 | parent relation = `RECONSTRUCTED_CONFIRM_V41_RESOLUTIONS_EXACT_MATCH` | PASS |
| 4 | WP1 决策 `per_catalyst` / `retain_all_six`，六个唯一候选按 profile 顺序：`Cu13:M2, Cu13:M4, Cu13:M6, Cu20_support:M1, Cu20_support:M3, SnCu20_support:M2` | PASS |
| 5 | 160 个 Evidence ID 与父 Manifest 顺序完全一致 | PASS |
| 6 | `manifest.json` = resolved SHA；parent/DOCX/Profile 副本 SHA 一致（无字节改写） | PASS |
| 7 | 门禁边界见下表 | PASS |
| 8 | status/review/report 找到同一 Run；原始输入 SHA 不变 | PASS |
| 9 | WorkflowStore `workflow_runs = 0`、`model_approval_records = 0` | PASS |

阶段状态（失败调用 `generate-models` 后再次查询仍完全一致）：

| 阶段 | 状态 |
|---|---|
| DOCX_INGEST / PLAN_COMPILE | COMPLETED |
| EVIDENCE_REVIEW | RUNNING |
| MODEL_GENERATE / MODEL_VALIDATE / MODEL_REVIEW / MODEL_APPROVAL / MODEL_ARTIFACT_FREEZE / CALCULATION_PLAN / WORKFLOW_EXECUTION / RESULT_DELIVERY | PENDING |

`compilation_status = NEEDS_REVIEW`，`workflow_run_id = null`。`source_lineage.json` SHA-256：`c5753d4f0eb55470a9209f6f15cc718464ecf14d9e4e3fdc26232fb8dddab224`。**9/9 PASS。**

## 4. 第 2 节：PR #19 真实模型创建链（BLOCKED）

在 PR #19 pinned checkout 上对上面这个真实 Run 调用生产 CLI（命令全文与 stderr 见 `logs/section_b_generate_models.txt`）：

```powershell
python -m pipeline_contracts.cli project generate-models project-3b1b9d79f0a24618 `
  --state-db <section_a>\workflow.sqlite --output-root <section_a>\project_runs `
  --model-generation-config reports\model_generation_config.diagnostic.json `
  --integration-factory pipeline_contracts.integrations.data_analysis:build_data_analysis_integration `
  --data-analysis-source-root <checkouts\da> --data-analysis-project-root <section_b\da_project>
```

- 退出码：`1`
- 精确失败：`RuntimeError: model generation requires completed evidence review`（`pipeline_contracts/project_pipeline.py:821`）
- 副作用快照：新增 Run 文件 `0`，修改 Run 文件 `0`，新增 Data_analysis 项目文件 `0`。**未创建任何结构文件或 Artifact。**

`model_generation_config.diagnostic.json` 仅为诊断探针：`approved=false`、无 transform/format/valence/parent 断言，未声称任何科研批准。

进一步以只读方式调用 pinned 的真实 `compile_project_model_specs()`（`section_b_compile_diagnostic.py`，结果 `section_b_compiler_blockers.json`），得到 `status=BLOCKED`、`model_specs=0`：

| code | field | message |
|---|---|---|
| `GENUINE_SCIENTIFIC_DECISION` | `model_generation_plugin.transformation_config.approved` | candidate transforms require an explicit approved-by decision |
| `NEEDS_MODEL_SPECIFICATION` | `model_generation_plugin.transformation_config` | transformation config_id and version are required |
| `NEEDS_MODEL_SPECIFICATION` | `manifest.model_specifications` | Manifest has no explicit atom IDs, elements, 3D coordinates, bonds, fragments and expected composition; formula/prose alone is insufficient |
| `NEEDS_MODEL_SPECIFICATION` | `model_generation_plugin.parent_artifact_ids` | at least one registered source Artifact parent is required for candidate registration |

字段级证据盘点（真实 Resolved Manifest SHA `b0b0ee8d...f183c`）：

- 顶层 key 中**不存在** `model_specifications`；`compilation_status = NEEDS_REVIEW`。
- `field_provenance` 共 62 个 key；其中与原子图/几何/拓扑相关的 key 数为 **0**（无 atoms/coordinates/bonds/fragments/donor mapping/constraints/transform 字段）。
- 可用的最接近字段仅为组成层面的 `models.Cu-20.cluster_formula`、`models.Cu-20.cluster_atom_count`、`models.Cu-20.complete_atom_count`、`models.Cu-20.charge` 以及 `SnCu-20` 对应字段（证据 ID 见 `section_b_compiler_blockers.json` 的 `nearest_available_model_fields`）；化学式与计数不能推出坐标、键级、位点或候选变换。
- 未发现任何 `approved_by` 的 transform config；因此不能调用 ASE Builder 创建结构文件，也不能生成预览交给用户批准。

该结果**不是**测试夹具结果，而是生产 Manifest + pinned 生产编译器。代码本身在 pinned HEAD 可用：专注测试 `tests/test_manifest_model_real_input_handoffs.py` **11 passed**（日志 `logs/section_b_focused_tests.txt`），`python -m compileall -q pipeline_contracts tests examples` 退出 `0`。这些测试使用显式测试夹具，不能替代上面的生产数据结论。

## 5. 第 3 节：CP2K 输入文件生成链（NOT RUN）

按评论要求，只有模型被明确批准后才继续。当前不存在已批准结构 Artifact，也不存在冻结的 CalculationPlan，因此**未执行** `project freeze-plan`、未执行 `project prepare-inputs`、未调用 pinned CST `CP2KInputBuilder.build_finite_system()` 或 linter、未注册任何 `.inp` 派生 Artifact。

阻断项（唯一/具体）：`EVIDENCE_REVIEW=RUNNING` → `MODEL_GENERATE` 无法进入；`manifest.model_specifications` 缺失且无已批准 transform config → 无候选结构 → 无 `MODEL_APPROVAL`；无批准记录 → 不能冻结 Plan 或生成生产输入。

Data_analysis `1edf2d28` 与 chem-scitoolkit `fcdb0405` 干净 checkout 已就绪并用于第 4 节的集成工厂导入校验，但未执行 CP2K 文本生成（前置条件不足）。

## 6. 第 4 节：真实 HPC 提交（NOT RUN）

未连接 UCAS_HPC / BeiLong_HPC，未做 SSH/SCP，未检查远端 module/版本，未创建 scheduler script，未提交 Slurm，未取得 Job ID。因此没有“已提交”结论。

前置条件不足清单：无已批准结构 Artifact、无冻结 CalculationPlan、无已验证 `.inp`、无用户对候选结构/预览的明确批准。按评论“若任一前置条件不足，停止提交”执行。**NOT RUN，非 FAIL。**

## 7. 边界与最小修复建议（交线上 Agent B / A）

- 需要将 `EVIDENCE_REVIEW` 从 RUNNING 推进到 COMPLETED 的**显式、可审计**门禁动作（由项目所有者完成证据复核），否则生产 CLI 无法进入模型生成。
- Resolved Manifest 必须新增 `model_specifications[]`，每个模型提供带字段级 provenance 的 atoms（唯一 atom_id/element/有限坐标）、bonds、fragments、expected（atom count/charge/multiplicity/candidate count/composition）、donor_atoms、build_constraints；证据需引用现有 Evidence ID、Claim ID 与文档段落/表格位置并经确认。不得由化学式或文字推断。
- 需要单独批准且版本化的 transformation config（`config_id`、`version`、`approved=true`、`approved_by`）以及已注册父 Artifact ID。缺少时当前 fail-closed 行为正确，无需修改算法。
- PR #19 pinned HEAD `b0b6d6d` 的专注测试已通过（11 passed），无需重试该测试；后续应以真实 Manifest 补齐后再跑完整链路。

未运行：CP2K、HPC、Slurm、SSH、Cookie/浏览器、生产计算；未修改生产代码、PR #15/PR #19 或 main。

## 8. 证据清单

- `section_a_results.json`：9 项断言、阶段状态、副本 SHA、WorkflowStore 计数。
- `section_b_compiler_blockers.json`：pinned 编译器真实 blocker、字段盘点、Manifest/Profile SHA。
- `section_b_results.json`：PR19/DA/CST HEAD、generate-models 退出码与副作用快照。
- `acceptance_summary.json`：逐项 PASS/BLOCKED/NOT RUN 机器可读汇总。
- `logs/`：完整命令、stdout/stderr、三个 CLI 查询输出、专注测试结果。
- `section_a_run.ps1`、`section_a_assert.py`、`section_b_run.ps1`、`section_b_compile_diagnostic.py`、`model_generation_config.diagnostic.json`：可复现脚本与配置。

## 9. Delivery（GitHub 回传）

- 独立分支：`diagnostics/local-e2e-hpc-20261129`（从 main `cf5adb90cd2e1fc24da2d08fcff160d63cf3574a` 创建；未覆盖 main / PR #15 / PR #19）
- 证据 commit：`4cee0681e3c163aab96174b9573a9364ed92082a`（补入 Delivery 后 amend，最终 SHA 见下方 PR 评论）
- Draft PR：https://github.com/Tuzhidingdong/Computation--pipeline/pull/20 （target `main`，不合并）
- 报告 URL：https://github.com/Tuzhidingdong/Computation--pipeline/blob/diagnostics/local-e2e-hpc-20261129/docs/qa/local_e2e_hpc_20261129/LOCAL_E2E_HPC_ACCEPTANCE_20261129.md
- 证据目录 URL：https://github.com/Tuzhidingdong/Computation--pipeline/tree/diagnostics/local-e2e-hpc-20261129/docs/qa/local_e2e_hpc_20261129
- 已在 PR #19 与 PR #15 留下链接与结论评论。
