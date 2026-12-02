# Issue #189 本地重试：显式 icosahedral 文献种子参数的 Cu13 结构候选尝试

**结论：仍未生成物理 Cu13 结构文件——程序在 Builder preflight 前被逐项 fail-closed，但本轮拿到了三件新的真实证据：(1) Frozen Rev1 DOCX 与 Chalmers 文献 PDF 已通过**官方** Data_analysis Artifact custody 注册（各自 SHA 校验通过）；(2) 把 custody 背书的 DOCX shape EvidenceRef 直接交给生产候选引擎时，13 原子 icosahedron 候选被唯一确定（count-only，1 个候选）；(3) 该 shape claim 在**同一 Run 作用域**仍被混合来源边界拒绝（`FINITE_CLUSTER_SHAPE_UNSUPPORTED`），与 #188 结论一致且在 custody 背书下依旧成立。物理几何的最后一道门是 Builder preflight：`lattice_constant_angstrom must be an explicit positive finite number`——项目来源中没有可引用的晶格常数/相（文献只给 NN 距离，任务明确禁止把 2.322/2.441 当作 FCC 晶格常数）。**

执行者：本机 Windows Local Agent，tester-only。未改代码/测试/配置/依赖/远端 PR 分支/用户 TOML/DOCX/旧 Run/Manifest；未注入假 provider；未绕过 Registry；未把 count-only 候选或 1.0 Å 尺度冒充物理结构；未运行 CP2K/DFT/xTB/MACE/能量计算/HPC；未 Artifact Approval/Freeze；未上传私有正文/坐标/绝对路径/原始日志。

## A. 本地集成与环境

| 项 | 实测 |
|---|---|
| Pipeline worktree（脱敏） | `<TEMP>/opencode/cp189_wt`，detached，HEAD `550860e7cd7f4734c36bc1f0450e6e62b807855d` |
| 合成图 | 起点 #167 `1034309796…`；#185 `db9dd265…`（fast-forward）；merge #186 / #187 / #174 / #178（全部无冲突）；远端分支未动、无 push/merge |
| Data_analysis（custody API） | `<TEMP>/opencode/da_pinned_wt` @ 固定 commit `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`（集成模块硬 pin；checkout 必须 clean——运行前需清掉 import 产生的 `__pycache__`，这是本地环境细节） |
| 解释器 | 隔离 venv：CPython 3.12.4；ase 3.30.0、pymatgen 2026.10.24、jsonschema 4.26.0、numpy 2.5.5 |

## B. 输入 SHA 核验（全部通过）

| 输入 | SHA-256 | 额外核验 |
|---|---|---|
| Owner Intake TOML | `ccfeb6ccf20df750b4a5b7c5ab735ecf6f8de7623947544eca2e137bdbfbad48` | 与 Manifest `intake_source.sha256` 一致 |
| Frozen Rev1 DOCX | `39b9573f7c4a0e7acb5310546b8422fdad2059cbe14b1b8174ce46c1c0386315` | 331499 bytes（符合） |
| Chalmers 2016 文献 PDF | `64071af2b1e46cb0705f29a53ae29768e018993b10039a119a732118e78da06e` | 58 页；printed p.27（PDF p.38）§3.3.1/Table 3.7/Figure 3.13：Cu13 GA-GM，Cu–Cu_internal 2.322 Å、Cu–Cu_external 2.441 Å，"The copper thirteen icosahedral structure was unequivocally found to be the global minimum." |
| owner 提供的 idealized seed 文本 | 行文本 SHA-256 `26658c8973ffcb261d937f250261b3dafb813cafe63bf645c0e508aa9c9224bc` | 见 F 节独立核验 |

## C. 执行链（真实结果）

| 步骤 | 结果 |
|---|---|
| `compile_v41_intake` | **PASS**：`NEEDS_REVIEW`，owner_intake，TOML SHA 一致；claims=70，evidence=70，pending=185；**Manifest 无 `evidence_sources` 字段**（owner-intake 编译器不产出次要来源声明） |
| `start_from_compilation` | **PASS**：新 Run `project-e2efc2207f584783`；Manifest 文件 SHA `724f96b334dd7bd5840c00d4f9d93b30c4a55f82c91f994ece3b05c3658accdb`（与 #188 Run 逐字节一致，确定性） |
| `build_structure_inventory` | **PASS**：`INVENTORY_READY`，12 targets，inventory SHA `8ff4f3fa39a407f6f0d3deefa95589c51830fa0b7d09395bb62849faa6506adf`；provenance `source_type=owner_intake`、`frozen_docx_sha256=null` |
| `select_structure_targets` SPECIFIED=[`target-cluster-321ffd8734`] | **PASS**，selection SHA `ad1df74aeae4124af232ca1e35b26617ad5ff56022d07f0afcee63960836e96f`；未触发 Builder/Artifact |
| Planner（custody 接线，baseline） | **BLOCKED**：`MODEL_FAMILY_UNRESOLVED`、`MODEL_SCIENTIFIC_ROLE_MISSING` |
| Planner（owner-confirmed overlay + 显式 shape/seed claims） | **BLOCKED**：`FINITE_CLUSTER_COMPOSITION_MISSING` + **`FINITE_CLUSTER_SHAPE_UNSUPPORTED`**；ComponentPlan `BLOCKED/SEMANTIC_INPUT_TOO_LARGE`；候选管线 `NOT_RUN_COMPONENT_PLAN_UNAVAILABLE` |

`FINITE_CLUSTER_SHAPE_UNSUPPORTED` 是混合来源边界缺陷在 Planner 层的直接显形：shape claim 存在（custody 背书的 DOCX EvidenceRef），但其 source_type/source_sha256 与 Run 单一主来源（owner_intake/TOML SHA）不匹配，无法进入选中 target 的 claim 作用域。

## D. Artifact custody 状态（官方 API，本轮新达成）

| 来源 | Artifact ID | custody 记录 | 解析校验 |
|---|---|---|---|
| Frozen Rev1 DOCX | `ART-E438DC49CFF44C83` | `original_as_received` / `literature_document` / schema 1.0.0 / sha `39b9573f…315` / 331499 B / batch `BATCH-20261201T081724Z-678325ED` | resolve 后 SHA **一致** |
| Chalmers 文献 PDF | `ART-3B045D7D61BA4FBB` | 同上（sha `64071af2…06e` / 2435597 B / batch `BATCH-20261201T081724Z-5DAA93E8`） | resolve 后 SHA **一致** |

**但没有任何官方入口把这些 custody 记录绑到本 Run**：owner-intake 编译器不写 `manifest.evidence_sources`，Manifest 不可变，且集成栈中不存在"为既有 owner-intake Run 登记次要来源"的公开入口（`_create_source_resolution_revision` 是 DOCX 血统专用）。因此 DOCX 处于"已在 Data_analysis custody、未绑定本 Run"状态——不能声称 DOCX 已绑定到 Run。

## E. 显式科学输入 → 官方入口的实际接受度

1. **组成** Cu13/Cu/13：**接受**。确定性路径 composition_record `PARSED`（source：`systems.Cu-20.cluster.formula@line=281`，field locator + TOML SHA）。
2. **形状** icosahedral（custody 背书 DOCX EvidenceRef，paragraph=17）：**同一 Run 作用域拒绝**（混合来源边界，探针 A/B 均排除；排除条件实测：source_type document vs owner_intake、source_sha256 DOCX vs TOML 双重不匹配）。直接把该 EvidenceRef 作为 shape constraint 交给生产引擎 `enumerate_ase_cluster_candidates` 时：**接受**，返回 `CANDIDATES_READY_SHAPE_CONSTRAINED`、**恰好 1 个候选** icosahedron number_of_shells=2 → 13 atoms（`finite-cluster-acbde1b1ec16076e3221`，candidate sha `acbde1b1…c8e23`，schema 验证 PASS，count-only lattice=1.0、`coordinates_exported=false`、NOT_SELECTED、scientific_approval=false）。即：边界一修，形状即可唯一确定几何族。
3. **number_of_shells=2**：由生产引擎 exact-count 枚举独立确认（ASE 3.30 `Icosahedron('Cu',2)`=13 atoms），非猜测。
4. **Cartesian seed**：**无官方公开入口接收**。`build_finite_metal_cluster` 的 recipe 契约为 shape/element/lattice_constant_angstrom/vacuum_padding_per_side_angstrom/shape-specific 参数，没有坐标输入；`build_explicit_coordination_complex` 是 stk 金属-配体复配路线（需 coordination recipe + stk 依赖），不适用于裸 Cu13 种子。按任务要求报告接口阻塞，未绕过 Registry。
5. **lattice 参考**：resolver 请求（element=Cu，crystal_structure/phase 均无，target_constructor=ase.cluster.Icosahedron，含文献已注册但无相/原型）→ **PENDING** `EXPLICIT_CRYSTAL_STRUCTURE_OR_PHASE_CONTEXT_REQUIRED`。文献 Table 3.7 只给 NN 平均距离，不提供相/原型/晶格常数；未假设 fcc、未用 ASE 默认值。

## F. owner seed 独立核验（仅内存算术，未写任何文件）

13 个 Cu、坐标全部有限；中心→外层距离 min=max=**2.322 Å**（与文献 Cu–Cu_internal 一致）；外层最近邻 min=**2.441495 Å**（≈文献 2.441）、max=4.644 Å。与文献距离尺度的理想正二十面体自洽。明确：这是 owner 提供的 idealized unrelaxed seed，不是论文章弛豫坐标、不是 Builder 输出、未注册、未批准。

## G. Builder preflight 与 validator 状态（精确）

| 项 | 实测 |
|---|---|
| Builder 调用（显式 shape=icosahedron、element=Cu、number_of_shells=2、expected_composition={Cu:13}；**未提供 lattice**） | `NEEDS_DECISION: ["lattice_constant_angstrom must be an explicit positive finite number"]`；**未写出任何文件**（output_exists=false） |
| descriptor `pipeline.structure.finite_cluster_construction` | 版本 **1.0.1**，`integration_status=PLANNABLE_ONLY`，`execution_status=PLANNABLE_ONLY`，`validator_operation_id=null`；reason：需显式选中候选 + 注册独立 build/read-back validator |
| `query_operations(FINITE_CLUSTER, elements=[Cu], geometry=icosahedron)` | selected=[]；rejected：enumerate "element applicability is not verified"；build "element applicability is not verified; geometry 'icosahedron' is not declared" |
| 已注册 validator 操作 | source_structure_provenance / fragment_atom_provenance / coordination_topology / candidate_topology / candidate_geometry / geometry_report_lineage / topology_report_lineage——**没有** finite-cluster build read-back validator |
| vacuum | 仅 OPERATION_DEFAULT 15.0 Å（策略兜底，非科学证据；descriptor 1.0.1，materialize 实跑确认） |

## H. 命令与日志（本地）

```
# 集成（一次性 worktree；da_pinned_wt 运行前须清 __pycache__ 以保持 clean）
python outputs/cp_issue189_20261201/run_issue189.py    # 核验+custody+链+显式输入+候选+Builder preflight+seed 核验
```
日志：`outputs/cp_issue189_20261201/reports/run_stdout.txt`、`run_stderr.txt`；结构化结果：`outputs/*.json`（均未上传）；custody 工作区：`outputs/cp_issue189_20261201/da_workspace`（本机）。

## I. 程序停在哪、最小下一步

程序停在 **Builder preflight（显式正数 `lattice_constant_angstrom` 缺失）**；其上游还依次压着：混合来源边界（shape EvidenceRef 无法进入 Run 作用域）、`SEMANTIC_INPUT_TOO_LARGE`（Planner 内候选管线不运行）、Builder 描述符 `PLANNABLE_ONLY` + 元素适用性未验证 + 未声明 geometry + 无独立 read-back validator。

**最小下一步（唯一必须由 owner 提供的科学输入）**：给出一个有出处的 `lattice_constant_angstrom` 及其 phase/prototype 上下文（文献 NN 距离不可当晶格常数）；或者由 owner 明确批准"显式 Cartesian seed / NN 距离尺度"作为本团簇 Builder 的合法输入路线（需线上按该契约注册新 Builder 入口）。在此之外，线上必须：①修 `finite_cluster_planning._claims_for_target()` 混合来源边界（按 ref 自身 source_type/SHA 判定）；②提供 owner-intake Run 的 `evidence_sources` 官方登记入口；③修 `SEMANTIC_INPUT_TOO_LARGE`；④把 Builder 路由脱离 PLANNABLE_ONLY（元素适用性、geometry 声明、独立 read-back validator）。

**未生成结构文件（无 .extxyz/XYZ/CIF）；已交付真实 Run、custody 注册 receipt、唯一化后的 count-only 候选与上述精确 blocker。**