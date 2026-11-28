# WP1 两项科学决策简报（供用户直接决定）

版本基准：DOCX SHA `eaa4044…315aec8`；Manifest SHA `89cc15f4…d896fa`；Profile SHA `c4f069ba…9e6cd96`；Planning Bundle `bundle-c0754c30b3143ad15315`。
本简报只呈现原始来源与现有选项，**不由 Agent 选择**；未调用 `resolve-v41-planning`，未确认 Evidence Review，未批准模型。

---

## 决策 1：`WP1_ORIENTATION_SCOPE_UNRESOLVED`

### 1. 名称 / ID / 关联科学问题
- 字段：`tasks.WP1.orientation_scope`
- 关联：WP1（Stage 1 门控：support/cluster 构建与自旋校验），影响 Q1（界面电子调控）与后续 Q2（吸附态分叉）所用代表性模型。
- 诊断：`blocks_execution=true`，Manifest `compilation_status=BLOCKED`。

### 2. DOCX 原文与定位
- `table 7 row 2 col 2`（Manifest evidence `docx-block-000121`）：
  > 3. ASE+MACE 预筛多种停靠方位（不单凭 MACE 淘汰拓扑），按化学合理性保留 3–4 个差异化候选送 CP2K（对角化+FD+Broyden）全弛豫，对比 Cu-20（M=2 vs 4）与 SnCu-20（M=1 vs 3）锁定基态。
- `table 7 row 2 col 3`（`docx-block-000122`）：
  > 碎片自旋校验（4 单点）+ 2 × (3~4) = 6~8 个基态候选全弛豫 + 自旋对比。
- `paragraph 11`（`docx-block-000037`）：两阶段门控；Stage 1 完成两个基态模型试算，门控通过后才放行 Stage 2 六个吸附态与 Sub-Hessian。
- **DOCX 没有给出“15”这个方向数量**；原文只写“多种停靠方位”。Manifest 中“15”仅来自 TASK_PLAN/Profile。

### 3. TASK_PLAN 原文与定位
- `TASK_PLAN_v1.0.0.md:192`：
  > pre-screen the v4.1-configured set of 15 support/cluster docking orientations; retain 3–4 structurally distinct candidates for DFT relaxation for each catalyst. The manifest must explicitly state whether “15 orientations” applies per catalyst or across both systems before calculating the task count; do not infer this from prose. MACE is a geometry pre-screen only, with the configured `fmax < 0.05 eV/Å`, and cannot be the sole basis for discarding a chemically distinct topology.
- `:435/:436/:437`：生成配置的有限方向集合；ML 仅预筛；每催化剂保留 3–4 个差异化候选做 DFT 弛豫。

### 4. 原文明确事实
- 两个体系独立：Cu-20 83 原子/417 e⁻，SnCu-20 84 原子/426 e⁻；锁定 Cu-q11 与 Sn-q14。
- 每催化剂保留 3–4 个差异化候选送 CP2K 全弛豫；总弛豫数 6–8。
- MACE 仅几何预筛（`fmax < 0.05 eV/Å`），不得单独淘汰差异化拓扑。

### 5. 当前候选选项（来自 Profile / CLI，不是 DOCX 原文）
- `per_catalyst` —— TASK_PLAN:192 的 “per catalyst” 表述，Profile `known_blockers` 的候选值，CLI `--orientation-scope` 选项。
- `across_both_systems` —— TASK_PLAN:192 的 “across both systems” 表述，Profile `known_blockers` 的候选值，CLI `--orientation-scope` 选项。
- **原文没有列出第三个选项**；候选来自 Pipeline 对歧义的结构化表达，不是 Frozen DOCX 明示的方案清单。

### 6. 不同选项的影响
- `per_catalyst`：15 个初始方向按每个催化剂计；需按每体系分别生成/筛选并保留 3–4 个候选，任务数量按两体系分别核算。
- `across_both_systems`：15 个初始方向为两个体系共享池；每个体系分到多少方向未在原文定义，任务数量与候选密度会随之改变。
- 两者都会改变模型生成的候选集合、Structure Artifact 数量、后续 DFT 任务数；必须显式记账，不得由 Agent 从惯例推断。

### 7. 尚缺少的证据
- 原始 v4.1 设计中“15 个方向”的基数定义与作用域（每个体系/全部体系）的明确记录或负责人决定。
- 若存在被引用方法/数据集，需要其文献或设计说明；当前 DOCX 与 TASK_PLAN 均无 DOI/参考文献支撑该 scope。

### 8. 必须由用户明确确认
- 选择 `per_catalyst` 或 `across_both_systems`，并提供 rationale。
- 记录到 Manifest 的字段：`confirmed_resolutions.wp1_orientation_scope`。
- 现有命令：`python -m pipeline_contracts.cli resolve-v41-planning <manifest> --orientation-scope <value> --fragment-spin-resolution <...> --confirmed-by <name> --rationale <text> --output <resolved-manifest>`。
  **注意**：本轮不执行该命令。

---

## 决策 2：`WP1_FRAGMENT_SPIN_COUNT_MISMATCH`

### 1. 名称 / ID / 关联科学问题
- 字段：`tasks.WP1.isolated_fragment_spin_candidate_count`
- 关联：WP1 孤立碎片自旋初态校验；决定哪些孤立碎片进入 single-point，以及完整体系基态比较前的任务清单。
- 诊断：`detailed_list_count=6`，`summary_count=4`，`blocks_execution=true`。

### 2. DOCX 原文与定位
- `table 5 row 6 col 2`（`docx-block-000079`）：
  > CHARGE = 0；先校验孤立中性 Cu13（M=2, 4, 6）与中性基底（2×Cu²⁺, M=1, 3）自旋初态，再对比完整奇数电子体系 M=2 与 M=4 锁定基态。
- `table 5 row 6 col 3`（`docx-block-000080`）：
  > CHARGE = 0；孤立中性基底（1×Cu²⁺ d⁹ + 闭壳层 Sn⁴⁺ d¹⁰, M=2）与 Cu13 组合后，对比完整偶数电子体系 M=1 与 M=3（必要时 M=5）锁定基态。
- `table 3 row 7 col 3`（`docx-block-000030`）：完整体系 Cu-20 M=2/4、SnCu-20 M=1/3；锁定 Cu-q11、Sn-q14。
- `table 7 row 2 col 3`（`docx-block-000122`）：
  > 碎片自旋校验（4 单点）+ 2 × (3~4) = 6~8 个基态候选全弛豫 + 自旋对比。

### 3. TASK_PLAN 原文与定位
- `:193`：isolated Cu13 M=2/4/6；Cu-20 support M=1/3；SnCu-20 support M=2；complete Cu-20 M=2/4；complete SnCu-20 M=1/3（M=5 仅条件性）。
- `:204`：六个 isolated-fragment 候选枚举六次 single-point checks，而 WP1 汇总行写四次；实现必须保留所列候选并报告对账数量，不得为凑总数静默删减。
- `:206`：不得信任与显式任务定义冲突的手写汇总数。
- `:928`：每个配置的 spin candidate 都必须在 run manifest 与最终报告中记账。

### 4. 原文明确事实（不是用户决策）
- 六个孤立碎片候选身份：`Cu13:M2`、`Cu13:M4`、`Cu13:M6`、`Cu20_support:M1`、`Cu20_support:M3`、`SnCu20_support:M2`。
- 完整体系多重度（Cu-20 M=2/4，SnCu-20 M=1/3，必要时 M=5）属于后续阶段，**不属于这六个孤立碎片候选**。
- CHARGE=0、Cu-q11、Sn-q14 为原文事实。

### 5. 当前候选选项（来自 Profile / CLI）
- `retain_all_six` —— 保留全部六个候选，汇总数字 4 作为近似值处理并显式报告对账数量。依据 TASK_PLAN:204/206/928。
- `select_four_explicitly` —— 由负责人明确指定四个候选 ID；原文没有说明是哪四个，Agent 不得代选。依据 Profile `allowed_resolutions` 与 CLI `--fragment-spin-candidate`。

### 6. 不同选项的影响
- `retain_all_six`：六个 isolated-fragment single-point 全部执行；自旋初态覆盖完整；任务数按六项记账。
- `select_four_explicitly`：仅指定的四项进入 single-point；被排除的两项需要负责人的明确选择记录；改变自旋初态覆盖范围与任务数。

### 7. 尚缺少的证据
- 若选择“四个”，缺少是哪四个的权威记录（DOCX/TASK_PLAN 均未指定）。
- 汇总数字 4 的原始来源仅是 DOCX 表 7 汇总行，没有可追溯的六选四依据。

### 8. 必须由用户明确确认
- 选择 `retain_all_six` 或 `select_four_explicitly`；若选后者需列出精确的四个候选 ID 与 rationale。
- 记录字段：`confirmed_resolutions.wp1_fragment_spin_count_resolution`、`wp1_selected_fragment_spin_candidates`。
- 现有命令同上 `resolve-v41-planning`，使用 `--fragment-spin-resolution` 与可选重复 `--fragment-spin-candidate`。
  **本轮不执行**。

---

## 严格分类

| 类别 | 内容 |
|---|---|
| 原文明确事实 | 83/84 原子、417/426 e⁻、Cu-q11/Sn-q14、六个碎片候选、每体系保留 3–4 个差异化候选、6–8 次全弛豫、MACE 仅预筛 |
| Pipeline 自动提取/解释 | Manifest evidence ID、Profile 字段命名、diagnostic code、候选值 `per_catalyst/across_both_systems`、`retain_all_six/select_four_explicitly` |
| 真正需要用户选择的科学决策 | orientation scope（`tasks.WP1.orientation_scope`）与 fragment spin resolution（`tasks.WP1.isolated_fragment_spin_candidate_count` 的 6/4 对账方式） |

本简报未使用行业惯例，未替用户选择任何值。
