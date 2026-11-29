# PR #15 今日 P0 真实验收与 HPC 提交门禁报告

依据：PR #15 `issuecomment-7250414893`。日期：2026-11-29。角色：独立测试/验收 Agent，不开发代码、不修改任何 PR/main。

## 结论：**HPC 作业未提交（NOT_RUN）**

门禁条件未全部满足：原始 Resolved Manifest **不具备**字段级确认的 atom graph / coordinates / bonds / fragments / donor map / build constraints / expected values / owner-approved transform config；WorkflowStore 中 `model_approval_records=0`、`workflow_runs=0`、`CALCULATION_PLAN=PENDING`。按评论要求“缺项就报告精确缺项；不得推断、编造、临时补值”，本轮在此停止，未生成真实结构 Artifact、未生成/注册 `.inp`、未连接 HPC、未提交 Slurm。

## 1. 固定 HEAD 与 checkout 状态

| 代码 | 固定 SHA | 实测 HEAD | status |
|---|---|---|---|
| Pipeline PR #19 | `b0b6d6ddecc9b55f90b1fb6304af57704bd55373` | 同 | clean |
| Pipeline PR #15 | `19e86b85a81da9dab0f8e065effdbb5e01a40a21` | 同 | clean |
| Data_analysis PR #11 | `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11` | 同 | clean |
| chem-scitoolkit PR #1 | `fcdb0405b0336a50bab46947039a700505a2a00a` | 同 | clean |

均为全新隔离 clone / worktree；未触碰用户现有工作区。环境：Windows，Python 3.12.4，pytest 9.2.0，ASE 3.29.0；pytest 均设 `TEMP/TMP=<SHORT_TEMP>` 并使用短 `--basetemp`。

## 2. A 部分：原始输入真实验收 — PASS

按 SHA 定位三个原始文件并逐个验证，全部匹配：

| 文件 | SHA-256 |
|---|---|
| Frozen DOCX | `eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6` |
| 原始 Manifest | `89cc15f4e1dcebc5bb336073b509d0fb0cd1eecb91368b2089d956c472d896fa` |
| Resolved Manifest | `b0b0ee8da94f54eb9b1dfd9179fe5d7c34a40742a08537f66ec2f980195f183c` |

在 PR #19 精确 HEAD 上用全新 `workflow.sqlite` / `project_runs` 执行 `project start-resolved`，退出码 0：

- `project_run_id = project-3a9e23ffedfe4ad4`
- 三个 SHA 精确匹配，`project_id=corr_dft_v4_1`
- `compilation_status=NEEDS_REVIEW`、`review_status=RUNNING`
- `source_lineage.json`：`pipeline_git_commit=b0b6d6dd…`，parent relation `RECONSTRUCTED_CONFIRM_V41_RESOLUTIONS_EXACT_MATCH`，WP1 `per_catalyst` + `retain_all_six` 与六个唯一候选
- `source_lineage.json` SHA `85c8e8c6197797a4049cdd88f8b2f39e7c30f09f14f06b7de2735537a9456379`
- `project status|review|report` 退出码均 0 且指向同一 Run
- 原始输入文件运行前后 SHA 未变

证据：`reports/section_a/`、`section_a_results.json`、`section_a_input_sha.json`。

## 3. B 部分：两条新链路验收

### 3.1 原始 Resolved Manifest 字段审计 — BLOCKED（精确缺项）

对真实 `manifest_wp1_resolved.json`（SHA `b0b0ee8d…f183c`）和仓库 v4.1 Profile 逐字段检查，结果 `BLOCKED_REAL_INPUT_INCOMPLETE`：

- `manifest.model_specifications[]`：**不存在**（count=0）。因此 `model_id`、`atoms[]`（unique atom_id / element / finite position）、`bonds[]`（endpoints / kind / distance_range / covalent order）、`fragments`（atom ID membership）、`expected`（atom_count / charge / multiplicity / candidate_count / composition）、`donor_atoms[]`、`build_constraints`、`field_provenance`（atoms/bonds/fragments/expected/donor mapping 的证据/claim/locator/confirmation）全部缺失。
- Project Profile 中 `model_generation_plugin`：**不存在**；因此 `parent_artifact_ids`、owner-approved `transformation_config`（`approved=true`、`approved_by`、`config_id`、`version`、`candidate_transforms_by_model`、`random_seed_by_model`）均缺失。
- Manifest 有 160 条 evidence，但没有可供自动编译的模型图与已批准 transform 配置。

runbook 第 78 行明确说明 v4.1 Profile 本身不包含完整 atom graph/geometry，缺失应保持 BLOCKED。本轮**未推断、未补值、未创建结构文件或 Artifact**。证据：`reports/manifest_field_audit.json`。

### 3.2 PR #19 专用测试（synthetic fixtures）— PASS，但不等于真实输入验收

```
python -m pytest -q --basetemp <SHORT_TEMP>\p0-pr19-tests tests/test_manifest_model_real_input_handoffs.py
```

退出码 0，`11 passed in 1.79s`。这些用例使用显式构造的测试 Manifest/Profile/config，证明 API/CLI 的 success 与 fail-closed 控制流可用；**不能替代原始 Resolved Manifest 的真实验收**。

### 3.3 真实 Data_analysis API — PASS（必须项已完成）

在 pinned `1edf2d28` 上以真实 `register_inputs` / `register_derived_artifact` / `resolve_artifact_path` 验证：

- 原始 Artifact 注册 SHA = 源文件 SHA；派生 Artifact 注册 SHA = 源文件 SHA = resolver 回读 SHA = registry SHA；
- `parent_artifact_ids` 精确指向原始 Artifact；
- 注册后篡改 resolver 文件 → `ValueError`（SHA-256 mismatch）被拒绝，恢复后一致。

关键值：原始 `ART-B9E3097DB09D468B`，派生 `ART-6E669EBCA02D43C7`，SHA `8018a46720807dfcaf90c9c429a55a77d56413dc1929658797177830125051b9`。证据：`reports/real_api_probe.json`。Hosted DA run `46217053906` 的 failure 与空 steps 未被当作 API 通过或基础设施结论。

### 3.4 CST Builder / lint 与 `.inp` 生成 — NOT_RUN

因 3.1 缺项且模型未批准、CalculationPlan 未冻结，按评论条件**未调用**真实 CST Builder/linter 生成项目 `.inp`，未注册输入 Artifact，未验证 parent/resolver SHA。此前 API 级探针仅证明 builder 接口可用，不能算真实项目输入。

## 4. C 部分：HPC 提交门禁 — 全部未满足，NOT_RUN

| 条件 | 状态 |
|---|---|
| A/B 真实验收通过 | 否（B 原始输入缺项） |
| 用户明确批准模型 | 否：`model_approval_records=0`，`MODEL_APPROVAL=PENDING` |
| CalculationPlan 完整且冻结 | 否：`CALCULATION_PLAN=PENDING`；未发现 owner-approved Plan 文件 |
| 输入通过 CST lint | 否：未生成真实项目 `.inp` |
| HPC Skill 远端 CP2K 版本/module、basis/potential 可用性检查 | 未执行（前置条件未满足，且不应跳过） |
| `runtime.local.json` / HPC backend | 不存在 |

因此**没有创建 scheduler script，没有 SSH/SCP，没有 Slurm 提交，没有 HPC job ID**。未读取凭据、未修改 HPC Skill。`UCAS_hpc` Skill 文件存在，但本轮未调用。证据：`reports/gate_audit.json`、`reports/hpc_prereq_scan.json`。

## 5. 交给 owner / 线上 Agent 的精确阻塞项

1. 提供并确认真实项目的 `model_specifications[]`：atom_id/element/3D position、bonds、fragments、expected（含 composition）、donor_atoms、build_constraints，以及每个字段的 Evidence ID / Claim ID / source location / confirmation。
2. 提供 owner-approved `model_generation_plugin` 配置：registered plugin id/version、registered source `parent_artifact_ids`、format IDs、valence map、`transformation_config`（approved/approved_by/config_id/version/candidate_transforms/random_seed）。
3. 完成真实的模型审查与显式批准、准备并冻结完整 CalculationPlan，然后通过 PR #19 CLI 生成/注册 `.inp` 并通过 CST lint。
4. 满足以上条件后，再由现有 UCAS_hpc / BeiLong_hpc Skill 完成远端版本/module 与 basis/potential 检查，随后才允许一次真实作业提交。

## 6. 交付

独立 diagnostics 分支 `diagnostics/pr15-p0-real-e2e-20261129`，含本报告、原始输入 SHA、CLI JSON、字段审计、真实 API 结果、PR #19 测试日志、门禁审计与 HPC 前置扫描。分支/commit/链接见 `DELIVERY.md`。发布内容脱敏，无凭据。

