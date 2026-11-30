# CORR v4.1 Frozen DOCX → Manifest → 真实结构：本地验收报告

任务：Computation--pipeline Issue #39。tester only：未修改 Pipeline/Data_analysis/chem-scitoolkit 源码、测试、配置、依赖或 Profile；未用 synthetic/Mock/手写坐标/示意图；未运行 CP2K、未生成 CP2K 输入、未 SSH/SCP/HPC/Slurm；未修改 PR #37 分支或 main。

## 0. 结论

| 阶段 | 状态 |
|---|---|
| A. 原始 DOCX → Manifest 并落盘到 DOCX 同级目录 | **PASS** |
| B1. `structure-inventory` 完整清单 | **PASS** |
| B2. 唯一 READY 目标 → Selection → ModelRecipe → Builder → 结构 read-back/Artifact | **BLOCKED**（无 READY 目标，14 个 target 全部带阻断） |
| 真实结构文件 / 预览图 / 结构 Artifact | **NOT RUN**（按门禁停止，不得自行选目标或绕过） |

## 1. 固定代码与输入

- Pipeline repo：`Tuzhidingdong/Computation--pipeline`，PR #37 集成分支 `integration/manifest-prepared-input-handoff-20261130`，exact HEAD `8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c`（PR head 与分支 head 均核对一致，clean）。
- Data_analysis checkout：`1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`（clean）；chem-scitoolkit 固定 `fcdb0405b0336a50bab46947039a700505a2a00a`（本轮未实际调用 Builder，故未安装/加载）。
- 真实 DOCX：`hyy/CORR_DFT_Computational_Plan_v4.1_Frozen.docx`，size 330,696 bytes，SHA-256 `eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6`，与要求一致；运行前后未变。
- 环境：Windows 10；Python 3.12.4；ASE 3.29.0；Pillow 10.3.0；jsonschema 4.26.0。

## 2. A — Word → Manifest

命令：

```
python -m pipeline_contracts.cli project start <真实 DOCX> --project-id corr_dft_v4_1 --compiler corr_dft_v4_1 --state-db <hyy/_corr_v41_acceptance/workflow.sqlite> --output-root <hyy/_corr_v41_acceptance/runs>
```

- 退出码 2：`compilation_status=BLOCKED`，因两个 owner 级诊断 `WP1_ORIENTATION_SCOPE_UNRESOLVED`、`WP1_FRAGMENT_SPIN_COUNT_MISMATCH`；不是解析失败或崩溃。
- Project Run ID：`project-ed5a6d26b434403f`。
- Run 内 `manifest.json` 原样复制到 DOCX 同级目录 `hyy/CORR_DFT_Computational_Plan_v4.1_Frozen.manifest.json`；两者 SHA-256 均为 `0b269cff2cb517705241b22145abd375e3abee1b1a8cc4c011d4b659da359f9f`，字节一致。
- Manifest 中 `source_document.sha256 = eaa40442…3ef6`，与原始 DOCX 一致；JSON 可正常解析。
- 计数：evidence 160、claims 205、systems 2、tasks 5；全部 blocking diagnostics：`WP1_ORIENTATION_SCOPE_UNRESOLVED`、`WP1_FRAGMENT_SPIN_COUNT_MISMATCH`（均 `blocks_execution=true`）。BLOCKED 状态原样保留，未删诊断、未伪造 READY。

结论：**PASS**（Manifest 已真实生成并落盘，SHA 对齐；阻断诊断属于内容门禁，按任务要求保留）。

## 3. B1 — structure-inventory

命令：

```
python -m pipeline_contracts.cli project structure-inventory project-ed5a6d26b434403f --state-db <.../workflow.sqlite> --output-root <.../runs>
```

- 退出码 0；`status=INVENTORY_READY`，`inventory_revision=1`。
- `inventory_sha256 = 8023740077d7a3f43d91c686dca8281eae29869b0bb43c55b97cf15245e5efeb`。
- 输出：`structure_inventory.json`、`structure_inventory.md`、revision 副本与 `task1_input_revision_0001.json`（本地 Run 目录）；`task1_planning_input_sha256 = 3cf5a88086a468b85f0eb83cfeb9d98f6c348b8733ff347307ceb42001f7ae32`。
- 14 个 targets，状态统计：`MISSING_SOURCE_EVIDENCE=1`、`NEEDS_CLASSIFICATION=11`、`TOOL_UNAVAILABLE=2`；**没有 READY 目标**。

| target ID | name / role | model family | atoms | status | blockers |
|---|---|---|---:|---|---|
| `target-cluster-321ffd8734` | cluster / isolated_fragment | FINITE_CLUSTER | 13 | MISSING_SOURCE_EVIDENCE | `SOURCE_EVIDENCE_NOT_VERIFIABLE`, `REQUIRED_BUILDER_PARAMETERS_MISSING` |
| `target-cu-20-7f14d8e82d` | Cu-20 / system_scope | — | — | NEEDS_CLASSIFICATION | `MODEL_FAMILY_NOT_DECLARED` |
| `target-cu-20-8211c47d69` | Cu-20 / complete_supported_model | — | 83 | NEEDS_CLASSIFICATION | `SOURCE_EVIDENCE_NOT_VERIFIABLE`, `MODEL_FAMILY_NOT_DECLARED` |
| `target-cu-20-84d2537503` | Cu-20 / system_scope | — | — | NEEDS_CLASSIFICATION | `MODEL_FAMILY_NOT_DECLARED` |
| `target-cu-20-support-c84861766f` | Cu-20 support / support_fragment | — | 70 | NEEDS_CLASSIFICATION | `SOURCE_EVIDENCE_NOT_VERIFIABLE`, `MODEL_FAMILY_NOT_DECLARED` |
| `target-gas-reference-h2-9dab75a389` | Gas reference H2 / reference_molecule | MOLECULE | 2 | TOOL_UNAVAILABLE | `SOURCE_EVIDENCE_NOT_VERIFIABLE`, `BUILDER_UNAVAILABLE` |
| `target-gas-reference-h2cco-4a62af8b10` | Gas reference H2CCO / reference_molecule | MOLECULE | 5 | TOOL_UNAVAILABLE | `SOURCE_EVIDENCE_NOT_VERIFIABLE`, `BUILDER_UNAVAILABLE` |
| `target-h2cco-885f83b487` | *H2CCO / adsorbed_state | — | — | NEEDS_CLASSIFICATION | `SOURCE_EVIDENCE_NOT_VERIFIABLE`, `MODEL_FAMILY_NOT_DECLARED` |
| `target-hcco-dca30a7b62` | *HCCO / adsorbed_state | — | — | NEEDS_CLASSIFICATION | `SOURCE_EVIDENCE_NOT_VERIFIABLE`, `MODEL_FAMILY_NOT_DECLARED` |
| `target-hccoh-53c9110fe1` | *HCCOH / adsorbed_state | — | — | NEEDS_CLASSIFICATION | `SOURCE_EVIDENCE_NOT_VERIFIABLE`, `MODEL_FAMILY_NOT_DECLARED` |
| `target-sncu-20-0b1e2faede` | SnCu-20 / complete_supported_model | — | 84 | NEEDS_CLASSIFICATION | `SOURCE_EVIDENCE_NOT_VERIFIABLE`, `MODEL_FAMILY_NOT_DECLARED` |
| `target-sncu-20-94c6146e3a` | SnCu-20 / system_scope | — | — | NEEDS_CLASSIFICATION | `MODEL_FAMILY_NOT_DECLARED` |
| `target-sncu-20-d80692360a` | SnCu-20 / system_scope | — | — | NEEDS_CLASSIFICATION | `MODEL_FAMILY_NOT_DECLARED` |
| `target-sncu-20-support-cd594adc29` | SnCu-20 support / support_fragment | — | 71 | NEEDS_CLASSIFICATION | `SOURCE_EVIDENCE_NOT_VERIFIABLE`, `MODEL_FAMILY_NOT_DECLARED` |

结论：**BLOCKED**。按 Issue #39 第 B.3 条，只允许在唯一、无歧义、证据完整、参数齐全且 Builder 明确支持的 READY 单目标存在时继续；当前 14 个 target 全部阻断，且涉及多个候选体系与吸附态，未替用户做科学选择，未调用 `select-structures`、`generate-models` 或任何 Builder。

## 4. B2 — 未执行项

因没有 READY 目标，以下均 **NOT RUN**，未伪造结果：Selection Record、ModelRecipe、registered Builder、结构文件 `structure.extxyz`、ASE read-back/validation、Data_analysis Artifact 注册、`structure_preview.png`。未上传任何原始 DOCX、Manifest 全文、坐标或绝对路径。

## 5. 源码差异与最小复现诊断

- 当前 Inventory 的阻断来自 Manifest/Profile/Evidence 未提供可验证的模型族、builder 参数、源证据与已确认目标；`WP1_ORIENTATION_SCOPE_UNRESOLVED` 与 `WP1_FRAGMENT_SPIN_COUNT_MISMATCH` 仍在 Manifest diagnostics 中，未由本地确认命令替代用户决策（例如运行 resolve/confirm）。
- 若需线上修复：应让 PR #37 的 inventory/selection 路径在证据不足时继续 fail-closed（当前行为正确），并提供 owner 可确认的目标选择/模型族/Builder 参数来源；本轮不修改代码。

## 6. 副作用

无源码/测试/配置/依赖/Profile 修改；无 PR #37 或 main 修改；无 CP2K/输入/HPC/Slurm；无 synthetic/Mock 结果；无原始文件覆盖；原始 DOCX SHA 未变。

