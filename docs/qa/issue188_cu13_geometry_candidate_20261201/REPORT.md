# Issue #188 本地真实回放 + 首个 Cu13 几何候选尝试（集成栈 #167+#185-#187+#174+#178）

**结论：没有生成物理 Cu13 结构文件——所有生产 gate 均被正确 fail-closed。本次交付真实 immutable Project Run、通过校验的确定性候选集（count-only）与逐项精确 blocker。#181 的 Planner 停止点已推进：#186 的 `kind=field` locator 与 #185 的 WP1 profile 修复在真实输入上验证通过；新的软件 gate 是 #187 部分 ComponentPlan 的 `SEMANTIC_INPUT_TOO_LARGE`（语义上下文 304,907 bytes > 192 KiB 上限，planning input 自身 287,267 bytes，其中 unresolved_or_unmapped 159,307 bytes）。物理几何仍缺：有来源的 shape EvidenceRef（DOCX 声明无法进入 candidate 作用域——混合来源边界缺陷已实证）、 lattice phase/prototype（PENDING）、Builder 路由（PLANNABLE_ONLY）。**

执行者：本机 Windows Local Agent，tester-only。未改任何源码/测试/配置/依赖/远端 PR 分支/用户 TOML/旧 Run/旧 Manifest；未注入假 semantic provider；未造假 1.0 Å 结构；未把 count-only 候选集称作 XYZ；未运行 Calculator/xTB/MACE/CP2K/DFT/HPC；未 Artifact Approval/Freeze；未上传私有正文/坐标/绝对路径/原始日志。

## A. 本地集成（一次性 worktree，未推送、未合并）

| 项 | 实测 |
|---|---|
| worktree（脱敏） | `<TEMP>/opencode/cp188_wt`（detached，`git status --short` 空） |
| 集成 HEAD | `38f07a72dc3b0ed13f4a14fef7f82582b142a8df` |
| 合成方式 | 起点 PR #167 `1034309796c6609cfb0632c21c6954d2022dc1a4`；#185 `db9dd265d0cc31a2977ad5cffe738ea57af22eea`（fast-forward，first-parent 命中 `db9dd26`）；随后 merge #186（`fe04355`）、#187（`e501b9c`）、#174（`e8a43d8`）、#178（`38f07a7`）——**全部无冲突合并** |
| 远端分支 | 全部原样未动；无 push、无 merge 到 GitHub |
| 解释器 | 本地隔离 venv（CPython 3.12.4；ase 3.30.0、pymatgen 2026.10.24、jsonschema 4.26.0、numpy 2.5.5） |
| 来源核验 | TOML SHA-256 `ccfeb6ccf20df750b4a5b7c5ab735ecf6f8de7623947544eca2e137bdbfbad48`（匹配）；Frozen Rev1 DOCX 本地存在，331499 bytes、SHA-256 `39b9573f7c4a0e7acb5310546b8422fdad2059cbe14b1b8174ce46c1c0386315`（匹配） |

## B. 执行链（真实结果）

| 步骤 | 结果 |
|---|---|
| `compile_v41_intake(TOML)` | **PASS**：`NEEDS_REVIEW`，`source_type=owner_intake`，TOML SHA == `intake_source.sha256`；claims=70，evidence=70，pending_fields=185，diagnostics=12（全部 `INTAKE_PROFILE_CONFLICT`，`blocks_execution=false`） |
| **#185 修复核验** | `wp1_spin_conflict_present=false`——陈旧的 4-vs-6 spin-count 冲突已消除（#181 时为 13 条 diagnostic）；剩余 known blocker 仅 `WP1_ORIENTATION_SCOPE_UNRESOLVED`（`blocks_execution=true`，与任务说明一致） |
| `start_from_compilation()` | **PASS**：新 Run `project-20df9dd182dd43cc`；Manifest 文件 SHA `724f96b334dd7bd5840c00d4f9d93b30c4a55f82c91f994ece3b05c3658accdb`，canonical `ad6e70b6b74fd2b3bdd38b729560c2bcc9f1b34096ad36a3e8674223ef4ac0b4` |
| `build_structure_inventory(run)` | **PASS**：`INVENTORY_READY`，12 targets，inventory SHA `c66a544578b11d6edeb09d1bd4b4d5e2894a0ac12f02517bd0bbd977935bdb6e`；provenance `source_type=owner_intake`、`frozen_docx_sha256=null`、`source_document_sha256=ccfeb6cc…bad48` |
| `select_structure_targets(mode="SPECIFIED", target_ids=["target-cluster-321ffd8734"])` | **PASS**：`SELECTION_RECORDED`，selection SHA `a5cfd9e2da43719764ae7a1d010eb53c2e911a26ad4f2fdb38947d02ecc53c7f`；`builder_invoked=false`、`artifact_registered=false`（范围记录，非科学批准） |
| `prepare_manifest_model_planning(..., capability_routes=plugin_routes())`（baseline） | **BLOCKED**：`MODEL_FAMILY_UNRESOLVED`、`MODEL_SCIENTIFIC_ROLE_MISSING`；ComponentPlan `NOT_APPLICABLE_FOR_MODEL_FAMILY` |
| `plan_model_recipe_from_context(overlay, semantic_context=…, capability_routes=…)`（overlay=复用 owner 已确认 model_type=FINITE_CLUSTER + scientific_role，SHA 绑定 user-statement EvidenceRef） | **BLOCKED**：`FINITE_CLUSTER_COMPOSITION_MISSING`；ComponentPlan/candidate pipeline **`NOT_RUN_COMPONENT_PLAN_UNAVAILABLE`**，唯一 blocker `SEMANTIC_INPUT_TOO_LARGE` |

`SEMANTIC_INPUT_TOO_LARGE` 明细：payload 304,907 bytes > limit 196,608 bytes；component_bytes：planning_input 287,267、structure_inventory 13,578、structure_selection 1,128、project_profile 2,743；planning_input 字段字节：unresolved_or_unmapped 159,307、model_requirements 32,374、task_intents 27,045、evidence_refs 27,168、method_requirements 20,716。这是**软件接口缺陷**（Task 1 planning input 把全部 unresolved/pending 记录带入语义预算），不是用户资料问题。

## C. Owner Intake field locator（#186）核验

| 检查项 | 实测 |
|---|---|
| EvidenceRef 总数 | 70 |
| locator kind 分布 | **`field`: 70**（无 record/paragraph 等混杂） |
| 形态 | `{"kind":"field","value":"<canonical field path>@line=<n>"}`，例：`intake_schema_version@line=16`、`method.cell_sizes_angstrom@line=25` |
| Cu13 formula ref | `intake-field-3848c59e4486b4e3599d`，`systems.Cu-20.cluster.formula@line=281`，`source_type=owner_intake`，`source_sha256=ccfeb6cc…bad48` |
| 全部 field locator 的 source_type/source_sha256 | 100% `owner_intake` + 预期 TOML SHA（`all_field_locators_match_toml_sha=true`） |
| unresolved | 0 条 TOML EvidenceRef 丢失 |

**reviewer 要求的 locator 契约已在真实输入上验证生效。**

## D. Cu-20 目标与确定性候选路径（真实 same-Run 对象）

- 选中 target：`target-cluster-321ffd8734`（唯一 FINITE_CLUSTER；composition `{Cu:13}`；builder `SUPPORTED`/`build_finite_metal_cluster`；`blocking_reasons=[REQUIRED_BUILDER_PARAMETERS_MISSING]`；缺失参数 `lattice_constant_angstrom / shape / shape-specific geometry / vacuum_angstrom`）。
- composition_record：**PARSED** `Cu13`，`{Cu:13}`，13 atoms，element `Cu`，is_alloy=false；source：`owner_intake` + TOML SHA + locator `systems.Cu-20.cluster.formula@line=281`。
- candidate_set：`finite-cluster-set-5c15bdab74cfcdd0f29f`，status `CANDIDATES_READY_SHAPE_UNRESOLVED`，模式验证 PASS；3 个**count-only**候选（全部 `NON_PHYSICAL_UNIT_SCALE_FOR_ATOM_COUNT_ONLY`，lattice=1.0，`coordinates_exported=false`，无 lattice evidence）：
  - `finite-cluster-acbde1b1ec16076e3221` icosahedron number_of_shells=2 → 13 atoms（ASE 3.30 记法：2 shells=13）；
  - `finite-cluster-34040f13db8832619253` decahedron p=2,q=2,r=0 → 13；
  - `finite-cluster-480df56eff477faff4c5` cuboctahedron length=3,cutoff=1 → 13。
  generation：deterministic，constructor_calls=136，truncated=false。
- shape_resolution：`UNRESOLVED`（explicit_shape=null，evidence_ref=null，NOT_SELECTED）；unresolved_slots：`shape=MISSING, required_to_proceed=true`（TOML 无 shape claim）。
- lattice_reference_result：**PENDING**，`EXPLICIT_CRYSTAL_STRUCTURE_OR_PHASE_CONTEXT_REQUIRED`（项目来源中无 phase/prototype；未假设 fcc，未用 ASE 默认值）。

## E. 混合来源边界缺陷（Issue 评论 7303661146 要求逐项实测）——**已确认**

用**真实对象**做 in-memory 诊断（未改 Run/Manifest）：真实 DOCX 证据（SHA `39b9573f…315`，locator `word/document.xml#paragraph=17`）+ DOCX 原文 icosahedral-Cu13 声明。

| 探针 | DOCX shape claim 是否进入 candidate 作用域 | TOML formula claim |
|---|---|---|
| A：DOCX EvidenceRef 挂到同一选中 target（in-memory target 副本，`source_evidence_ids` 含该 ref） | **否**（`docx_shape_claim_scoped_in=false`） | 是 |
| B：DOCX claim 在 planning input 中、真实未改 target scope | **否** | 是 |

排除条件（生产谓词实测量）：`expected_source_type=owner_intake` vs ref `document` → `source_type_mismatch=true`；`expected_source_sha256=ccfeb6cc…（TOML）` vs `39b9573f…（DOCX）` → `source_sha256_mismatch=true`。即 `finite_cluster_planning._claims_for_target()` 仍把每条 evidence ref 与 Run 的**单一主来源**类型/SHA 比较，#186 的混合来源 EvidenceRef 会被静默丢弃。**需要线上适配器修复**（按 ref 自身 `source_type/source_sha256` 判定，而非 Run 单一主来源）。

## F. Frozen Rev1 DOCX  Secondary source 状态

- 本地字节核验通过（331499 bytes / SHA `39b9573f…315`）。
- **未**作为本 Run 的 secondary source 注册/附加：Run Manifest 无 `evidence_sources`；未走 Data_analysis Artifact custody 注册；DOCX 证据仅用于 E 节 in-memory 边界探针。因此 shape 声明没有 same-Run、selected-target、exact-DOCX-SHA 的 EvidenceRef。

## G. Builder / validator 注册现状与 preflight（集成栈实测）

| 项 | 实测 |
|---|---|
| route `finite metal cluster` | status `SUPPORTED`（route 层 READY） |
| 操作 descriptor `pipeline.structure.finite_cluster_construction` | 版本 **1.0.1**，`integration_status=PLANNABLE_ONLY`，`execution_status=PLANNABLE_ONLY`，`validator_operation_id=null`；reason："Construction remains PLANNABLE_ONLY until one geometry candidate is explicitly selected and the required independent build/read-back validator is registered" |
| enumerator descriptor | `integration_status=PLANNABLE_ONLY`（候选引擎仅规划用） |
| `query_operations(FINITE_CLUSTER, elements=[Cu], geometry=icosahedron)` | selected=[]；rejected：enumerate → "element applicability is not verified for the requested elements"；build → "element applicability is not verified…; geometry 'icosahedron' is not declared" |
| registry validator_operations | 已注册 source/fragment/topology/geometry 类 validator，但**没有** finite-cluster build/read-back validator；builder 自报 PASS 不被接受为独立验证 |

## H. 物理几何 gate 核对（Issue 步骤 6）

| 条件 | 状态 |
|---|---|
| (a) source-backed selected-target Cu13 formula + Cu element | **MET**（composition_record PARSED，field locator + TOML SHA） |
| (b) 一个显式 shape + 自带 verified EvidenceRef | **NOT MET**（TOML 无 shape claim；DOCX 声明被混合来源边界拒绝且未注册 custody） |
| (c) number_of_shells 来自 exact-count ASE 结果 | **NOT MET as a selection**（13 原子有 3 个家族候选；shape 未定，无法唯一选定；且引擎 lattice 为 count-only） |
| (d) RESOLVED source-backed lattice reference（含 phase/prototype + 记录 ID + SHA） | **NOT MET**（PENDING：无 phase/prototype；不假设 fcc、不用 ASE 默认） |
| (e) 生产 registry/descriptor 允许 Builder 路由 + 独立 read-back validator | **NOT MET**（PLANNABLE_ONLY；元素适用性未验证；builder descriptor 未声明 geometry；无独立 validator） |

**结论：不写任何 .extxyz/XYZ/CIF；不把 count-only 候选集当作物理结构。**

## I. 命令与日志（本地）

```
# 集成（一次性 worktree，未推送）
git worktree add --detach <TEMP>/opencode/cp188_wt 1034309796c6609cfb0632c21c6954d2022dc1a4
git merge db9dd26… ; git merge f4971c83… ; git merge b9fb95f9… ; git merge 90c2b36e… ; git merge c22dba8f…

# 执行（隔离 venv：ase 3.30.0 / pymatgen 2026.10.24 / jsonschema / numpy）
python outputs/cp_issue188_20261201/run_issue188_chain.py    # compile+Run+Inventory+Selection+Planner+registry preflight
python outputs/cp_issue188_20261201/run_issue188_step2.py    # overlay Planner + 部分 ComponentPlan + 候选 pipeline
python outputs/cp_issue188_20261201/run_issue188_step3.py    # 确定性候选路径 + 混合来源边界探针 + count-only 枚举
```
日志：`outputs/cp_issue188_20261201/reports/*_stdout.txt`、`*_stderr.txt`；结构化结果：`outputs/*.json`（均未上传）。

## J. 最小下一步（按杠杆排序）

1. **（线上，最小代码动作）** 修 `SEMANTIC_INPUT_TOO_LARGE`：Task 1 planning input 的 159 KB `unresolved_or_unmapped` 记录被带入 192 KiB 语义预算；应由适配器只投影选中 target 所需 source facts（或在预算中剔除 unresolved 记录），使 #187 部分 ComponentPlan 与确定性候选路径能在 Planner 内跑通。负责：线上 agent（#187/#182 后续）。
2. **（线上）** 修 `finite_cluster_planning._claims_for_target()` 的混合来源边界：按每条 EvidenceRef 自身 `source_type/source_sha256` 判定，接受 #186 的 `evidence_sources` 次要来源；否则 DOCX shape 声明永远无法进入候选作用域。
3. **（owner 科学输入，Data_analysis Issue #81 结论）** 提供有来源的 `lattice_constant_angstrom` + phase/prototype（+单位/条件）；当前 PENDING，任何物理几何都不可能在没有它的情况下产生。
4. **（owner/流程）** 把 DOCX icosahedral-Cu13 声明经 Data_analysis Artifact custody 登记为本 Run secondary source，形成 same-Run/selected-target/exact-SHA 的 shape EvidenceRef。
5. **（线上）** 将 Builder descriptor 从 PLANNABLE_ONLY 提升：注册独立 build/read-back validator、元素适用性评估、builder descriptor 的 geometry 声明。

**未生成结构文件（无 .extxyz/XYZ/CIF）；已交付真实 Run、通过校验的确定性候选集（count-only）与上述精确 blocker。**