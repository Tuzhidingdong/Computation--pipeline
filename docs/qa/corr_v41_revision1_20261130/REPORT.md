# CORR v4.1 Rev1（负责人已批准两项口径）本地真实验收报告

任务：Computation--pipeline Issue #43。tester only：未修改 Pipeline/Data_analysis/chem-scitoolkit 源码、测试、配置、依赖或项目 Profile；未改 PR #37/#40/main；未覆盖 Issue #39 产物；未调用确认命令替用户选择；未用 synthetic/Mock/手写坐标/旧结构；未运行 MACE/CP2K/HPC/Slurm/SSH/SCP。

## 0. 结论摘要

| 阶段 | 状态 |
|---|---|
| 原始 DOCX 只读核验 | PASS |
| Rev1 版本化修订副本（仅两项批准口径） | PASS |
| Rev1 → 新 Project Run / Manifest / 同级副本 | PASS（Manifest 仍为 BLOCKED，诊断原样保留） |
| structure-inventory | PASS |
| Selection Record（显式全目标范围，仅诊断用） | PASS（未授予科学审批） |
| generate-models → Builder → 结构 / ASE read-back / Artifact / PNG | **BLOCKED**（Evidence Review 未完成；且多目标执行器接口缺口） |
| MACE 预筛 / CP2K | NOT RUN |

## 1. 固定版本与原始输入

- Pipeline：`Tuzhidingdong/Computation--pipeline`，PR #37 集成分支 `integration/manifest-prepared-input-handoff-20261130`，exact HEAD `8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c`（PR head 与分支 head 一致，clean）。
- Data_analysis：`1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`（clean）；chem-scitoolkit pin `fcdb0405b0336a50bab46947039a700505a2a00a`（本轮未调用 Builder，未安装/加载）。
- 原始 DOCX：`hyy/CORR_DFT_Computational_Plan_v4.1_Frozen.docx`，size 330,696，SHA-256 `eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6`；创建 Rev1 前后 SHA 未变。
- 环境：Windows 10；Python 3.12.4；ASE 3.29.0；Pillow 10.3.0；jsonschema 4.26.0。

## 2. Rev1 修订副本（仅两项）

`hyy/CORR_DFT_Computational_Plan_v4.1_Frozen_Rev1.docx`，size 与 SHA-256 见 evidence.json（SHA `39b9573f…6315`）。只改动 5 个表格单元格并追加 1 段修订说明；逐段/逐格对比确认其他正文、计算方法、约束、编号与冻结条款不变。

### 已录入的批准口径
1. **Docking orientations**：Cu-20 与 SnCu-20 各自独立生成并预筛 15 种初始停靠方位，合计 30 个初始构型；30 个构型只在 ASE + MACE-MP-0 阶段预弛豫/预筛，不进入逐个 CP2K 全弛豫；每个体系按化学合理性与结构差异各保留 3–4 个代表性候选，最终 6–8 个进入 CP2K。取向覆盖两种局域口袋（Cu-20 双 Cu²⁺ 对称/准对称；SnCu-20 Cu²⁺/Sn⁴⁺/H₂O 异核不对称），并覆盖 Cu13 靠近不同配位氧及靠近 Cu²⁺ 或 Sn⁴⁺ 一侧。原子数口径 70+13=83、71+13=84。
2. **孤立片段自旋**：6 个独立单点——中性 Cu13 M=2/4/6（3 点，两套体系共用、不重复计数）；Cu-20 中性 70 原子基底 [Cu2(C7H5O5)4]^0 的 M=1（反铁磁）/M=3（铁磁）（2 点）；SnCu-20 中性 71 原子基底 [CuSn(C7H5O5)2(C7H4O5)2(H2O)]^0（Cu²⁺ d9 + Sn⁴⁺ d10）M=2（1 点）。计算量表条目改为 `碎片自旋校验（6 单点：Cu13×3 + Cu-20基底×2 + SnCu20基底×1）`；正文、表格、计算量合计一致。

修订说明段落明确标记“负责人确认的 v4.1 基线口径修订”，并说明 Rev1 不替代原始文件。

## 3. Word → Manifest（Rev1）

命令：PR #37 `python -m pipeline_contracts.cli project start <Rev1 DOCX> --project-id corr_dft_v4_1 --compiler corr_dft_v4_1 --state-db <hyy/_corr_v41_revision1_acceptance/workflow.sqlite> --output-root <.../runs>`。

- 独立 state DB / output-root，未复用 Issue #39 run。
- 退出码 2（`BLOCKED`，诊断保留）；Project Run ID `project-9c5db4edf8994009`。
- Run `manifest.json` 原样复制到 `hyy/CORR_DFT_Computational_Plan_v4.1_Frozen_Rev1.manifest.json`；SHA-256 `60ad9e419d298ec94b0eac16c17b994f2006202662a2b155d3443dc97b29e163`，与 Run 副本字节一致。
- Manifest `source_document.sha256` 精确指向 Rev1 DOCX；JSON 可解析；claims 205、evidence 160、systems 2、tasks 5。
- 文本核验：15/体系、合计 30、MACE-only、6 单点、无“4 单点”均 PASS。
- **但** diagnostics 仍含 `WP1_ORIENTATION_SCOPE_UNRESOLVED` 与 `WP1_FRAGMENT_SPIN_COUNT_MISMATCH`。源码核查（`projects/corr_dft_v4_1/plan_rules.py:15-76`）：该审计读取 Manifest 的 `confirmed_resolutions` 和静态 `project_profile.json` 的 `summary_fragment_single_point_count`，**不读取 DOCX 正文修订文本**；因此 Rev1 文本正确但机器数据未同步。这属于线上契约/实现缺口，不是本轮重新打开已批准决策；未运行 resolve/confirm 命令、未改 Profile。

## 4. Manifest → Inventory → Selection → Builder

### Inventory
`project structure-inventory project-9c5db4edf8994009 ...` 退出码 0，`INVENTORY_READY`，SHA `8023740077d7a3f43d91c686dca8281eae29869b0bb43c55b97cf15245e5efeb`，14 targets：`MISSING_SOURCE_EVIDENCE=1`、`NEEDS_CLASSIFICATION=11`、`TOOL_UNAVAILABLE=2`，无 READY。

逐目标阻断（target ID | role | atoms | blockers）：
- `target-cluster-321ffd8734` | isolated_fragment | 13 | `SOURCE_EVIDENCE_NOT_VERIFIABLE`, `REQUIRED_BUILDER_PARAMETERS_MISSING`
- `target-cu-20-7f14d8e82d` / `-84d2537503` / `target-sncu-20-94c6146e3a` / `-d80692360a` | system_scope | — | `MODEL_FAMILY_NOT_DECLARED`
- `target-cu-20-8211c47d69` | complete_supported_model | 83 | `SOURCE_EVIDENCE_NOT_VERIFIABLE`, `MODEL_FAMILY_NOT_DECLARED`
- `target-sncu-20-0b1e2faede` | complete_supported_model | 84 | 同上
- `target-cu-20-support-c84861766f` | support_fragment | 70 | 同上
- `target-sncu-20-support-cd594adc29` | support_fragment | 71 | 同上
- `target-gas-reference-h2-9dab75a389` | reference_molecule | 2 | `SOURCE_EVIDENCE_NOT_VERIFIABLE`, `BUILDER_UNAVAILABLE`
- `target-gas-reference-h2cco-4a62af8b10` | reference_molecule | 5 | 同上
- `target-h2cco-885f83b487` / `target-hcco-dca30a7b62` / `target-hccoh-53c9110fe1` | adsorbed_state | — | `SOURCE_EVIDENCE_NOT_VERIFIABLE`, `MODEL_FAMILY_NOT_DECLARED`

详见 evidence.json。对应 EvidenceRef 来自 Manifest evidence IDs（均 `SOURCE_EVIDENCE_NOT_VERIFIABLE` 或模型族未声明）；所需 Builder 能力：可验证源证据、明确 model family、必填构建参数、可用 registered Builder。

### Selection
`project select-structures --mode all --confirm-selection --selected-by local-windows-agent --expected-inventory-sha256 ...` 退出码 0，Selection Record 记录全部 14 targets，SHA 见 evidence.json；事件明确 `scientific_approval=NOT_GRANTED_BY_SCOPE_SELECTION`。未把选择当作科学批准。

### generate-models
`project generate-models ...` 退出码 1，RuntimeError：`model generation requires completed evidence review`（因为 Manifest 仍 BLOCKED、EVIDENCE_REVIEW 未完成）。此外源码 `pipeline_contracts/project_pipeline.py:1198-1217` 明确：若 inventory/target 数不为 1，返回 `TARGET_SCOPED_EXECUTOR_NOT_IMPLEMENTED`，多目标执行器尚未实现。两处均为线上缺口，本轮未绕过。

## 5. 未执行项

MACE 未运行（未声称可用）；CP2K 输入未生成；无 `.inp`；无 `structure.extxyz`；无 ASE read-back；无 Data_analysis Artifact ID；无 `structure_preview.png`。不上传原始 DOCX、Manifest 全文、坐标、绝对路径或凭据。

## 6. 交给线上修复的最小缺口

1. PR #37 v4.1 审计应让已批准的 orientation/spin 口径以机器可验证方式进入新编译 Manifest（例如从修订文档结构化字段或 owner-approved 配置消费），而不是只靠静态 Profile/`confirmed_resolutions`，否则 Rev1 文本与 Manifest 机器数据永久不一致。
2. `TARGET_SCOPED_EXECUTOR_NOT_IMPLEMENTED`：Manifest-first 路径需支持多目标/显式 Selection 的 target-isolated 执行，或提供明确的多目标编排入口。
3. Inventory 的 14 个 targets 需补充可验证 EvidenceRef、model family、Builder 参数与 registered Builder 能力，才能进入真实结构生成；当前 fail-closed 行为正确。

