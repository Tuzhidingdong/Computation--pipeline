# Issue #181 本地真实输入验收：PR #167 Owner Intake → Run → Inventory → Selection → Planner

**结论：#163 的 DOCX-only identity gate 已在 PR #167 修复——compile→Run→Inventory→Selection 全部 PASS（`source_type=owner_intake`、`frozen_docx_sha256=null`）。Owner Intake TOML 的 field/line EvidenceRef 全部进入 planning input（70/70，locator 为 `record` 类 `line=N;field=<path>`）。Planner 仍 BLOCKED：baseline 两项 owner 确认缺口 + 复用 owner 已确认值后为 `FINITE_CLUSTER_COMPOSITION_MISSING`，候选引擎因**语义 ComponentPlan provider 未配置**（`PIPELINE_SEMANTIC_LLM_*` 未设置）fail-closed，未进入。Cu-20 目标证据现为 VERIFIED；真正科学输入缺口（shape/element/lattice_constant/vacuum/shape_parameters、SnCu-20 cluster formula）在 TOML 中确实不存在（与 Data_analysis Issue #81 一致），不是适配器丢失。**

执行者：本机 Windows Local Agent，tester-only 真实输入验收（按 PR #167 runbook `docs/qa/issue166-owner-intake-finite-cluster-bridge.md`）。未改代码/测试/配置/依赖/PR 分支/用户 TOML；未调用 geometry generation / `generate_models` / Builder 写结构；未注册 Artifact、未 Approval/Freeze；未运行 Calculator/xTB/MACE/CP2K/DFT/HPC/Slurm；未猜任何科学值；未上传私有正文/路径/原始日志。

## A. 代码与输入基线

| 项 | 实测 |
|---|---|
| PR | #167 `feat/owner-intake-finite-cluster-bridge-20261201`，HEAD `1034309796c6609cfb0632c21c6954d2022dc1a4`，base PR #165 `45193b8596722a6bc7bdfac284f183df05d6fb00`，open/Draft，未合并 |
| 代码获取 | GitHub API tarball（tarball SHA-256 `5264a7dcda8df4b476df1082a243ef3afebb5e86bffbddae79a6c5c2f4c3eac2`），本地提取目录（无 `.git`），未触碰用户工作树 |
| 解释器 | 本地隔离 venv（CPython 3.12.4；ase 3.30.0、pymatgen 2026.10.24、jsonschema 4.26.0） |
| 真实输入 TOML | `<OWNER_INTAKE_TOML>`，SHA-256 `ccfeb6ccf20df750b4a5b7c5ab735ecf6f8de7623947544eca2e137bdbfbad48`（与 Issue #163 及此前记录一致；未修改） |
| TOML SHA vs Manifest | 编译 Manifest `intake_source.sha256` == TOML SHA == Run Manifest `intake_source.sha256`，**字节一致** |

## B. 执行链（runbook 步骤 1-3）

| 步骤 | 结果 |
|---|---|
| 1. `compile_v41_intake(TOML)` | **PASS**：`NEEDS_REVIEW`，`source_type=owner_intake`，保留原文件名与 SHA；claims=70，evidence=70，pending_fields=185，diagnostics=13（全部 `blocks_execution=false`） |
| 2. `start_from_compilation()` | **PASS**：新 Run `project-380104988e794459`，Manifest 文件 SHA `9241e3b2f41292235b345fe3294d45b8153ae5198858974aa7203e1ea7aa89ff`，canonical SHA `99a9a24d29363ae274054529c3e3a4d7cd9e270a4616ce85e75d200e28b02aab`；`DOCX_INGEST` 输出键为 `source_intake/source_sha256/source_size_bytes`（未被标为 DOCX） |
| 2. `build_structure_inventory(run)` | **PASS（#163 gate 已修复）**：`INVENTORY_READY`，12 targets，inventory SHA `adac047f04e821aeb30b6bb1ba9ffdb2adfce8bd55dc3661a091f5fb51e54806`；provenance `source_type=owner_intake`、`frozen_docx_sha256=null`、`source_document_sha256=ccfeb6cc…bad48` |
| 3. `select_structure_targets(mode=SPECIFIED, target_ids=[target-cluster-321ffd8734])` | **PASS**：`SELECTION_RECORDED`，排除 11 个 target，`builder_invoked=false`，`artifact_registered=false` |
| 3. `prepare_manifest_model_planning(..., capability_routes=plugin_routes())`（baseline） | **BLOCKED**：`MODEL_FAMILY_UNRESOLVED`、`MODEL_SCIENTIFIC_ROLE_MISSING`（planner provenance 正确保留 `source_type=owner_intake`、`frozen_docx_sha256=null`） |
| 3b. `plan_model_recipe_from_context(overlay, semantic_context=…)`（overlay=复用 owner 已确认 `model_type=FINITE_CLUSTER` + `scientific_role`，SHA 绑定 user-statement EvidenceRef，同 Issue #80/#163 做法） | **BLOCKED**：`FINITE_CLUSTER_COMPOSITION_MISSING`；候选引擎 `NOT_RUN_COMPONENT_PLAN_UNAVAILABLE` |

注意：上述 baseline/overlay 两 pass 中，**没有把孤立 Cu13 称作 Cu-20 完整模型**；Selection 的范围记录仅选择 Cu-20 的孤立簇组件 target，未代表科学批准。

## C. Owner Intake field/line EvidenceRef 定位核实（Issue #181 指定专项）

| 检查项 | 实测 |
|---|---|
| 原始 Manifest evidence 是否含 field / field_path / line | 是：`block_kind=toml_field`，evidence 顶层含 `field_path`/`original_field_name`/`raw_value`/`parsed_value`，`source={file, line, record:"line=N;field=<path>"}` |
| EvidenceRef 是否进入 planning input | **70/70 全部进入**；`evidence_ref_count=70`，`unresolved_structured_fields=0` |
| locator 实际形态 | 全部 `{"kind":"record","value":"line=16;field=intake_schema_version"}` 等——TOML 字段路径与行号以合并字符串保留；`source_type=owner_intake`、`source_sha256=ccfeb6cc…bad48`（TOML SHA）正确 |
| 关键 claim 解析 | `systems.Cu-20.cluster.formula/atom_count/multiplicities`、`project.research_goal`、`method.local_hessian.frozen_support_and_Cu13` 均 1/1 EvidenceRef 解析；support/complete_model formula claims 亦 1/1 解析 |
| 被错误列入 unresolved 的字段 | **无**（0 条） |
| **软件接口缺陷（ reviewer 已指出）** | `manifest_adapter._locator()` 只接受 paragraph/table/page/section/figure/record/uri/fixture/file，**未实现** reviewer 要求的显式 Owner Intake locator（`{kind:"field", value:"<field_path>@line=<n>"}`）及真实 compiler→adapter 测试。当前 field/line 仅以合并 `record` 字符串存活；未伪造 paragraph、未把 TOML 标为 DOCX |

## D. Cu-20 / SnCu-20 target / 组成 / EvidenceRef / DecisionRecord 状态

| target | model_family | 组成 | atoms | status | evidence_status | source_evidence_ids |
|---|---|---|---|---|---|---|
| `target-cluster-321ffd8734`（Cu-20 孤立簇组件，唯一 FINITE_CLUSTER target，已 SPECIFIED 选中） | FINITE_CLUSTER | {Cu:13} | 13 | **MISSING_PARAMETERS** | **VERIFIED** | 4 |
| `target-cu-20-8211c47d69`（Cu-20 complete model） | None | Cu15C28H20O20 | 83 | NEEDS_CLASSIFICATION | VERIFIED | 1 |
| `target-cu-20-support-c84861766f` | None | Cu2C28H20O20 | 70 | NEEDS_CLASSIFICATION | VERIFIED | 4 |
| `target-sncu-20-0b1e2faede`（SnCu-20 complete model） | None | Cu14SnC28H20O21 | 84 | NEEDS_CLASSIFICATION | VERIFIED | 1 |
| `target-sncu-20-support-cd594adc29` | None | CuSnC28H20O21 | 71 | NEEDS_CLASSIFICATION | VERIFIED | 4 |

- **Cu-20**：簇组成 claim `Cu13` 有可验证 EvidenceRef（`intake-field-3848c59e4486b4e3599d`，record locator `line=281;field=systems.Cu-20.cluster.formula`）。builder 参数（shape/element/lattice_constant_angstrom/vacuum_angstrom/shape_parameters/model_type）**在 TOML 中为注释模板、无 claim**（用户资料缺失，与 Data_analysis Issue #81 一致）。
- **SnCu-20**：**不存在** cluster-scoped target/formula claim（TOML 仅有 `systems.SnCu-20.cluster.charge`）；complete/support target 均为 `NEEDS_CLASSIFICATION`；多元素位点排序 unresolved，未推断合金占位。
- DecisionRecord：Run 无 approved scientific decisions（planner `decision_records=0`），与 baseline 一致。

## E. 当前真实阻塞链（按生产代码实际 gate 顺序）

1. **`SEMANTIC_PROVIDER_UNAVAILABLE`**（`semantic_component_plan.compile_component_plan`，fail-closed）：本地未设置 `PIPELINE_SEMANTIC_LLM_ENDPOINT` / `PIPELINE_SEMANTIC_LLM_MODEL` / `PIPELINE_SEMANTIC_LLM_API_KEY`，也没有注入 `semantic_transport`。因此 ComponentPlan 不编译 → 候选引擎 `NOT_RUN`。设计上"不允许把确定性计划冒充语义推理"，tester 不伪造 provider。
2. （若 provider 就绪后的下一链）target 证据在 #167 已 **VERIFIED**（#163 时期的 `SOURCE_EVIDENCE_NOT_VERIFIABLE` 已被 bridge 修复）；随后进入 ComponentPlan 编译与 candidate 管线。
3. **用户资料缺失（非软件缺陷）**：Cu-20/SnCu-20 的 `construction.shape / element / lattice_constant_angstrom(+phase/prototype) / vacuum_angstrom / shape_parameters / model_type` 与 SnCu-20 cluster formula 在 TOML 中不存在；30/34 Å 是非周期盒子尺寸，不是晶格常数。
4. **软件接口缺陷（PR #167 后续）**：owner-intake 显式 `field` locator + compiler→adapter 测试（见 C 节）。

## F. 附带发现：#165/#167 栈内嵌 project_profile 漂移

#167 编译产物的 `profile_overlay.values` 中 `tasks.WP1.summary_fragment_single_point_count=4`，而 owner TOML 与 #148 baseline 内嵌 profile 均为 `6`：
- overlay canonical SHA：#167 `d9409e346305b663cd369b3f0f844e9c80b2d75035a4157102caf1aa47fd5659` vs #148 `87df8bd348eb905a9ea6d042f6afca9135382a1cef437d20aadfbbab40be20d5`；
- 编译 diagnostics 13（#167）vs 12（#148 baseline），多出的一条为 `INTAKE_PROFILE_CONFLICT: tasks.WP1.summary_fragment_single_point_count`（`blocks_execution=false`，两侧值均保留、不自动选择）；
- Run Manifest canonical SHA 因此与 Issue #80 Run（#148 编译）不同：`99a9a24d…0aab` vs `0cb02976…8047b`。需线上核对 #165 集成分支是否 intentional 改此 profile 值。

## G. 精确命令与日志（本地）

```
# 隔离环境
outputs/cp_issue181_20261201/venv/Scripts/python.exe   # ase 3.30.0 / pymatgen 2026.10.24 / jsonschema 4.26.0

# runbook 步骤 1-3（PR #167 提取目录入 sys.path）
python outputs/cp_issue181_20261201/run_issue181.py      # compile + Run + Inventory + SPECIFIED Selection + Planner(baseline)
python outputs/cp_issue181_20261201/analyze_locators.py  # EvidenceRef/claim 解析审计 + owner-confirmed overlay Planner
```
日志：`outputs/cp_issue181_20261201/reports/*_stdout.txt`、`*_stderr.txt`；结构化结果：`outputs/cp_issue181_20261201/outputs/*.json`（均未上传）。

## H. 唯一最小下一步建议

1. **（线上开发，PR #167 后续）** 在 `manifest_adapter._locator()` 增加显式 Owner Intake locator（`{kind:"field", value:"<field_path>@line=<n>"}`）并补真实 compiler→adapter 测试（reviewer comment `7301946340`）。
2. **（owner/环境决策）** 决定验收用的语义 ComponentPlan provider：配置 `PIPELINE_SEMANTIC_LLM_*` 或由线上提供受支持的 `semantic_transport` 注入点；tester 不伪造语义推理。
3. **（owner 科学输入，Data_analysis Issue #81）** 提供 Cu-20/SnCu-20 的 `construction.shape/element/lattice_constant_angstrom(+phase/prototype)/vacuum_angstrom/shape_parameters` 与 SnCu-20 cluster formula；这些不是软件缺陷，TOML 中确实没有。
4. **（线上开发）** 核对 #165/#167 内嵌 profile 的 `WP1.summary_fragment_single_point_count`（6 vs 4）漂移是否有意。