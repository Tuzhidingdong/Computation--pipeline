# WP1 决策执行与验收

## 1. 基线 SHA（先核验，全部匹配）

| 文件 | SHA-256 |
|---|---|
| Frozen DOCX | `eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6` |
| 原始 Manifest | `89cc15f4e1dcebc5bb336073b509d0fb0cd1eecb91368b2089d956c472d896fa` |
| Profile | `c4f069ba50d1629d16da8322f976347fd46c154bc3fca541471994b509e6cd96` |

原始三文件未修改；未覆盖原 Manifest，未触碰原 Project Run。

## 2. 已执行授权命令

使用 PR #6 checkout（`54a8a942773fbbb31421181ae23b04e11e6a3f2f`）中现有 CLI：
```
python -m pipeline_contracts.cli resolve-v41-planning "<原始Manifest>" `
  --orientation-scope per_catalyst `
  --fragment-spin-resolution retain_all_six `
  --confirmed-by project_owner `
  --rationale "每个催化剂分别预筛15个停靠方位，符合TASK_PLAN对每个体系分别保留3至4个差异化候选的要求；DOCX明确列出六个孤立片段自旋候选而没有权威六选四依据，因此保留全部六项并按六项对账。" `
  --output "<独立输出目录>\manifest_wp1_resolved.json"
```
实际退出码：`0`。CLI stdout：`compilation_status = NEEDS_REVIEW`，`remaining_blockers = []`。
完整 stdout/stderr：`reports/resolve_stdout.txt`、`reports/resolve_stderr.txt`。

## 3. 决策值与验证结果

| 检查 | 结果 |
|---|---|
| `confirmed_resolutions.wp1_orientation_scope` | `per_catalyst` ✅ |
| `confirmed_resolutions.wp1_fragment_spin_count_resolution` | `retain_all_six` ✅ |
| `wp1_selected_fragment_spin_candidates` | `Cu13:M2`、`Cu13:M4`、`Cu13:M6`、`Cu20_support:M1`、`Cu20_support:M3`、`SnCu20_support:M2`；数量 6，去重后 6 ✅ |
| 原始 evidence ID 序列 | 与原 Manifest 完全一致 ✅ |
| `source_document`（含 DOCX SHA） | 与原 Manifest 完全一致 ✅ |
| `profile_reconciliation` | 与原 Manifest 完全一致 ✅ |
| 原始 blocking diagnostics | 原：`WP1_ORIENTATION_SCOPE_UNRESOLVED`、`WP1_FRAGMENT_SPIN_COUNT_MISMATCH`（均 `blocks_execution=true`） |
| 解析后 diagnostics | **空数组**，无隐藏、无新增 ✅ |
| `compilation_status` | `NEEDS_REVIEW`（不是 `ACCEPTED`） |
| 新 Manifest SHA-256 | `b0b0ee8da94f54eb9b1dfd9179fe5d7c34a40742a08537f66ec2f980195f183c` |
| 原 Manifest SHA-256（执行后） | `89cc15f4…d896fa`，未变 ✅ |

## 4. 记账口径（按授权决策）

- Cu-20：15 个初始停靠方向；SnCu-20：15 个初始停靠方向（per_catalyst）。
- MACE 仅几何预筛，不单独淘汰化学上不同的拓扑。
- 两个体系分别保留 3–4 个差异化候选，合计 6–8 个 CP2K 全弛豫候选。
- 孤立片段自旋单点：六项，全部执行并按六项对账。
- 完整体系自旋多重度仍按原始 DOCX：Cu-20 M=2/4、SnCu-20 M=1/3，M=5 仅在原文规定条件下考虑。

## 5. 没有绕过 Pipeline 创建 Run

- 未运行普通 `project start`（会重新编译 DOCX 并丢失 resolved 决策）。
- 未使用 `resume --mode mock` 冒充真实模型生成或真实执行。
- 未手工拼接 WorkflowStore 状态；未修改旧 Run、原始 Manifest、Planning Bundle。
- PR #10 head `097dedba00f3f6c562ca8df57ca06ff639a3794f` 的 `cli.py` 仍**没有** `project start-resolved`（已只读核对 raw 源码），因此本轮不创建新 Project Run。

## 6. 剩余阻断

1. `NEEDS_REVIEW`：仍需 Evidence Review 完成后才能进入模型生成。
2. 无已审批模型候选 / Artifact ID·SHA；无真实 Data_analysis 项目根。
3. 无真实结构文件与可追溯 Artifact；无完整 CalculationPlan。
4. 无真实 `runtime.local.json` 与选定 HPC 配置；CP2K 2025 运行时及 q14/UZH basis-potential 未找到。

本轮只完成决策记录与输入准备检查，未批准模型、未冻结 Plan、未提交任何计算任务。
