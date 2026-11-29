> 最小勘误（2026-11-29）：本盘点使用的是 **Resolved Manifest**（`b0b0ee8d…f183c`），其 `confirmed_resolutions` 已含 WP1 的 `per_catalyst` 与 `retain_all_six` 六候选；`project start-resolved` 不重新编译 DOCX。文中“无 atom graph / coordinates / bonds / transform config / parent Artifact”的结论仅指模型生成输入，与 WP1 决策无关，保持不变。

# 模型输入权威来源只读排查（PR #20 评论 `issuecomment-7250665797`）

角色：独立测试/验收 Agent。本轮**只读**：未改原始文件、未创建结构、未注册 Artifact、未运行 `generate-models` 之外的生产写操作；未 `freeze-plan`、未 `prepare-inputs`、未连接 HPC、未提交任务。结论：**未找到可为 Cu-20 / SnCu-20 提供完整原子图的权威来源**。

## 0. 基线（按 PR #20 报告固定 SHA）

| 文件 | SHA-256 | 结果 |
|---|---|---|
| Frozen DOCX | `eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6` | 匹配 |
| 原始 Manifest | `89cc15f4e1dcebc5bb336073b509d0fb0cd1eecb91368b2089d956c472d896fa` | 匹配 |
| Resolved Manifest | `b0b0ee8da94f54eb9b1dfd9179fe5d7c34a40742a08537f66ec2f980195f183c` | 匹配 |

排查根目录（只读遍历）：`<WORKSPACE>\hyy`、`<WORKSPACE>\outputs`、`<WORKSPACE>\Computation--pipeline`；跳过 `__pycache__`、`.git`、`site-packages`，单文件上限 20 MB。

## 1. 原始 DOCX / Manifest 中的权威结构数据 — 仅部分描述，无原子图

- DOCX：160 段？实际扫描 45 段、10 表；命中结构关键词段落 2 处、表格行 26 处。内容为**化学式、原子数、电荷、壳层/盒子约束和ASE/CP2K方法描述**，例如 `Cu13`、`[Cu2(C7H5O5)4]0`、`[CuSn(C7H5O5)2(C7H4O5)2(H2O)]0`、83/84 原子、417/426 价电子、30/34 Å 盒子。**未发现包含 atom_id + x/y/z 的原子坐标表**（`full_atom_graph_table_found=false`）。
- Resolved Manifest：`evidence=160`、`claims` 的 status 仅有 `requires_confirmation` / `mention_only`，**无 `confirmations` 字段**；`model_specifications` 不存在。
- PR #20 报告已有的只读编译诊断 `section_b_compiler_blockers.json` 记录了 14 个“最接近的字段”（均由 `docx-block-000155` 支撑）：support motif、cluster formula、原子数、价电子数、电荷等。**这些是化学式/计数，不是坐标、键、拓扑、fragment 成员、donor mapping 或 transform。**

结论：问题 1 的权威数据**不存在**；不能用化学式、计数、示意图或模型推断补坐标/键/变换。

## 2. 结构文件与 Artifact Registry — 只有合成/测试产物

- 扫描到 8 个结构类文件（`*.xyz` / `*.extxyz` 等）：
  - 6 个为 `cp2k-output-tools` 测试 fixture：`minimal.xyz`、`one_restart.xyz`、`restart_before_first.xyz`（SHA 分别 `ad2922aba3a4…`、`659090892ebc…`、`f1030f66bfd4…`，两套重复路径）。
  - 2 个为本 QA 会话早前 API 级探针生成的合成 Cu2 结构：`...\pr15_phase2_acceptance_20261129\reports\section_c\structures\cu2-c1\structure.extxyz` 与其 DA 副本，SHA `39a210554555600d636668002fa18396f25799782e2fae4f9470cf43b66a9912`。**非权威、非 owner 批准。**
- 扫描 28 条 Artifact registry 记录；唯一 `format_id=extxyz` 的记录 `ART-E35BA7A3120A452F`（SHA 与上述合成结构一致）来自同一探针，parent Artifact 也是测试替身注册的合成源。
- 真实 Data_analysis 项目 registry 中没有 Cu-20/SnCu-20 的已批准结构 Artifact。

结论：问题 1/4 的“已批准结构文件及其来源目录”中**没有权威候选**；上述两个文件明确标注为合成探针，不计入来源。

## 3. Evidence ID / Claim ID / DOCX 定位 / Evidence Review — 无已完成审核

- DOCX 原文有 160 个 evidence block 和精确 locator（如 `word/document.xml` 段落/表格行列），Manifest 中 `claims` 也带 `evidence_ids` 与 `source`。
- 但这些证据只支撑**科学问题、计数、电荷、方法约束与 WP1 决策**；没有任何证据项提供逐原子的 element/coordinate/bond 或 donor mapping。
- WorkflowStore（`...\pr15_p0_e2e_20261129\reports\section_a\workflow.sqlite`）中 `EVIDENCE_REVIEW=RUNNING`，并非 `COMPLETED`；`MODEL_GENERATE/MODEL_REVIEW/MODEL_APPROVAL/CALCULATION_PLAN/WORKFLOW_EXECUTION` 均 `PENDING`；`model_approval_records=0`、`workflow_runs=0`。

结论：问题 2 的“一一对应的字段级证据 + 已完成的 Evidence Review 记录”**不存在**。

## 4. 转换配置与 parent Artifact — 仅有显式 `diagnostic_only` 占位

扫描到 13 个含 `transformation_config` / `config_id` / `approved_by` 等键的 JSON，全部位于 `outputs\` QA 目录或生成报告中，分类为 `GENERATED_QA_OR_SYNTHETIC`。其中 PR #20 分支已有的 `model_generation_config.diagnostic.json` 明确标记：

```json
"diagnostic_only": true,
"note": "NOT an owner approval...",
"transformation_config": {"approved": false, "candidate_transforms_by_model": {}, ...}
```

没有 `approved=true` + `approved_by` + `config_id`/`version` + 具体 candidate transform 的权威配置；也没有与真实结构 Artifact 对应的 `parent_artifact_ids` + SHA。

结论：问题 3 **不存在**已批准、版本化的 transformation config 与可追溯 parent Artifact。

## 5. 精确缺项（需用户提供/确认）

`manifest.model_specifications` 整体缺失，具体为：

1. `atoms[]`：每个模型的唯一 `atom_id`、元素、有限 3D `[x,y,z]` 坐标（Cu-20 83 原子、SnCu-20 84 原子）。
2. `bonds[]`：显式端点、`kind`（covalent/coordination）、`distance_range_angstrom`，covalent 还需 `order`。
3. `fragments`：命名 fragment 与显式 atom_id 成员。
4. `expected`：atom_count、charge、multiplicity、candidate_count 及 validator 要求的组成/公式。
5. `donor_atoms[]` 与 `build_constraints`（含确定性 candidate transforms / random seed）。
6. `field_provenance`：上述每个字段对应的 Evidence ID、Claim ID、DOCX 段落/表格 locator，且证据须已明确确认（当前 `EVIDENCE_REVIEW=RUNNING`）。
7. owner-approved 且版本化的 `model_generation_plugin.transformation_config`：`config_id`、`version`、`approved=true`、`approved_by`、`candidate_transforms_by_model`、`random_seed_by_model`。
8. 已注册的 source `parent_artifact_ids` 及其 SHA（用于候选结构 Artifact 登记）。

## 6. 排查命令与产物

- 基线 SHA：`Get-FileHash -Algorithm SHA256 <docx|original manifest|resolved manifest>`。
- 只读遍历：Python `pathlib.rglob` + `hashlib.sha256` 生成 `reports/model_input_inventory.json`（结构文件、Artifact 记录、配置候选、分类）。
- DOCX 只读解析：`python-docx.Document(...)` 遍历 paragraphs/tables，关键词命中与 locator 写入 JSON；未修改 DOCX。
- Artifact/WorkflowStore：`json.loads` 读取 registry，`sqlite3` 只读查询 stage/count；未写入。
- 机器可读结果：`MODEL_INPUT_SOURCE_INVENTORY.json`（与本报告同目录）。

**最终结论：`NO_AUTHORITATIVE_MODEL_INPUT_FOUND`。** 当前门禁未通过，不具备 `generate-models` 成功路径、`freeze-plan`、`prepare-inputs` 或 HPC 提交条件。

