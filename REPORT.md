# Issue #163 本地真实执行：CORR Cu-20 / SnCu-20 结构候选生成尝试

**结论：没有生成任何真实结构文件。Cu-20 与 SnCu-20 均被具体证据/代码缺口阻塞。当前不存在任何可用的生产代码路径能同时（a）接受真实 owner-intake TOML Run 与（b）运行有限团簇候选引擎；最直接的上游前提是把 owner-intake 修复线（PR #148，`cec2b131…`）与有限团簇实现线（PR #124/#162，`a28e5a36…`/`00e37822…`）合并/rebase。阻塞不是"缺资料"四个字，下文逐项给出缺的具体对象、负责的上游 PR/issue/API 与最小动作。**

执行者：本机 Windows Local Agent，tester-only 真实输入执行。未改任何代码/测试/配置/依赖/在线 PR 分支；未改用户 TOML/Manifest；未运行 CP2K/DFT/xTB/MACE/Calculator/弛豫/全局搜索/HPC/Slurm；未做 Artifact 注册/Approval/Freeze；未伪造 provenance；未把私有内容上传公开仓库。

## A. 本机 repo / branch / HEAD

| 项 | 实测 |
|---|---|
| 本地主 checkout（脱敏） | `<WORKSPACE>/Computation--pipeline`，branch `qa/manifest-modelrecipe-real-run-20261130`，HEAD `70850c97daef550c7939ee316e3adf5ec73492e5` |
| owner-intake 线 checkout（脱敏） | `<TEMP>/opencode/cp148_wt`，detached，HEAD `cec2b1317d56418fc7fc22c6ce7dd4b295169c67`（PR #148，Draft） |
| 有限团簇线代码来源 | PR #162 tarball（GitHub API `tarball/00e37822a03d5722f8bfed49bfed72a1eb5f672e`），tarball SHA-256 `4da501deb8151d050ff618cc873ef0021bc8f886702932784b3642d2dfdcf11a`（本地提取目录，无 `.git`），PR 状态 open/Draft，未合并 |
| PR #124（#112 集成） | HEAD `a28e5a36abe9d449181aa6a05d0ef789248f7aad`，Draft；**不含** owner-intake 编译器，且同样带 legacy DOCX 身份守卫 |
| 执行解释器 | `outputs/cp_issue163_20261201/venv`（Python 3.12.4；ase 3.30.0、pymatgen 2026.10.24、jsonschema 已按 `requirements-finite-cluster-modelrecipe.txt` 安装） |

## B. 真实输入与 Project Run 身份核验

| 项 | 实测 |
|---|---|
| 真实输入 TOML | `<OWNER_INTAKE_TOML>`，SHA-256 `ccfeb6ccf20df750b4a5b7c5ab735ecf6f8de7623947544eca2e137bdbfbad48`（与 Issue #74/#79/#80/#81 记录一致；未修改） |
| 编译方式 | owner-intake 编译器只存在于 owner-intake 线；已在 **PR #148 checkout** 上用 `compile_v41_intake` 对同一 TOML 做确定性编译（只读），产物在 **PR #162 代码**上回放创建 Run |
| 编译确定性核验 | 新编译 Manifest 与 Issue #80 Run 保留 Manifest 的 canonical SHA 唯一差异为 `source_document.compiler` 记账键（由 `start_from_compilation` 重新写入） |
| 本次新建 Run | `project-d20a45b755b942ae`（脱敏路径 `<WORKSPACE>/outputs/cp_issue163_20261201/runs/project_runs/project-d20a45b755b942ae`） |
| 新 Run Manifest | 文件 SHA-256 `b275da4df1980aa18ee11c1462a143059c460b9d319c6caa5b38d34a92f1c4cd`；canonical SHA `0cb029762522c4477ed2c70470c6e3ead1fba804220eb825277f3f63b718047b`，与 Issue #80 Run（`project-dbd951668355435c`）保留 Manifest canonical SHA **完全一致** |
| `intake_source.sha256` == TOML SHA | 是（`owner_intake`） |
| Inventory provenance（PR #148 代码生成） | `source_type=owner_intake`，`frozen_docx_sha256=null`，inventory SHA `962795f16ea8ff61ce4bb8a812bd4c17f600e7ec01b3511ba3f085714a41f566`，12 targets |
| Selection | `mode=SPECIFIED`，唯一选中 `target-cluster-321ffd8734`（FINITE_CLUSTER），`builder_invoked=false`，`artifact_registered=false` |
| 历史 Run | `project-9db8a87d64fc4888`、Issue #80 Run `project-dbd951668355435c` 均未修改 |

## C. 执行链与真实结果（逐条命令见 F）

| 步骤 | 代码线 | 结果 |
|---|---|---|
| `compile_v41_intake(TOML)` | PR #148 | `NEEDS_REVIEW`，owner_intake，claims=70，evidence=70，diagnostics=12 |
| `start_from_compilation(...)` | PR #162 | 新 Run `RUNNING`，Manifest canonical 与 Issue #80 Run 一致 |
| `build_structure_inventory(run)` | **PR #162** | **异常**：`ValueError: Task 1 planning input does not preserve exact Project/Run/Manifest/DOCX identity`（`project_pipeline.py:950`） |
| `build_structure_inventory(run)` | PR #148 | `INVENTORY_READY`，12 targets（跨 checkout 兼容性已验证：sqlite/Manifest/Inventory 可互读） |
| `select_structure_targets(mode=SPECIFIED, target_ids=[target-cluster-321ffd8734])` | PR #148 | `SELECTION_RECORDED` |
| `prepare_manifest_model_planning(run)`（无 overlay） | PR #162 | `BLOCKED`，`MODEL_FAMILY_UNRESOLVED` + `MODEL_SCIENTIFIC_ROLE_MISSING` |
| `plan_model_recipe_from_context(overlay, semantic_context=…)`（overlay=owner 已确认 model_type/scientific_role，SHA 绑定 user-statement EvidenceRef） | PR #162 | `BLOCKED`，`FINITE_CLUSTER_COMPOSITION_MISSING`；候选引擎 `NOT_RUN`，blockers：`SEMANTIC_SCOPE_INVALID`（`ValueError: Structure Selection is stale: the retained Frozen DOCX SHA changed`，`project_pipeline.py:1128`）、`SEMANTIC_PROFILE_UNAVAILABLE`、`SEMANTIC_PROFILE_SHA_INVALID`、`SEMANTIC_PROVIDER_UNAVAILABLE` |
| `build_finite_metal_cluster(recipe)`（source-backed-only：element=Cu、expected_composition={Cu:13}） | PR #162 | `NEEDS_DECISION: ["shape must explicitly be icosahedron, decahedron, octahedron, or wulff"]`；**未写出任何文件**（`output_exists=false`） |

## D. Cu-20 / SnCu-20 状态（逐项）

### Cu-20 孤立团簇组件（`target-cluster-321ffd8734`，Inventory 实测）
- 组成/原子数：`{Cu: 13}`，13 atoms —— source-backed（TOML `systems.Cu-20.cluster.formula=Cu13` line 281，EvidenceRef `intake-field-3848c59e4486b4e3599d`；Profile `systems.Cu-20.cluster`）。
- Builder 路由：`SUPPORTED`，entrypoint `build_finite_metal_cluster`（`ase.cluster.Icosahedron/…`）。
- `parameter_completeness.missing`：**`lattice_constant_angstrom`、`shape`、`shape-specific geometry`、`vacuum_angstrom`**。
- `status=MISSING_SOURCE_EVIDENCE`，`blocking_reasons=[SOURCE_EVIDENCE_NOT_VERIFIABLE, REQUIRED_BUILDER_PARAMETERS_MISSING]`：该 target 的 `source_evidence_ids=[]`、`source_evidence_refs=[]`，唯一 source record 是 Profile overlay（`project_profile.systems.Cu-20.cluster`，`source_sha256=87df8bd348eb905a9ea6d042f6afca9135382a1cef437d20aadfbbab40be20d5`），没有 hash-pinned EvidenceRef 成员，因此有限团簇引擎的 claim 作用域绑定（`_claims_for_target` 要求 claim EvidenceRef ∈ target.source_evidence_ids）无法成立。
- Builder 门（生产入口实跑）：缺 shape → `NEEDS_DECISION`。另按 Builder 合同（`adapters.py:931-963`）：`lattice_constant_angstrom` 必须为显式正数（无任何来源值，见 Data_analysis Issue #81：MISSING）；`vacuum_padding_per_side_angstrom` 必须有值 —— 现成可用的只有 OPERATION_DEFAULT 15.0 Å（descriptor `pipeline.structure.finite_cluster_construction` v1.0.0，SHA `12f250f2dca2e88f42bfc9631c3d414375ca90d75155748f18c4696db908dd1b`；策略兜底，不是科学证据）；icosahedron 还需显式 `number_of_shells`。

### SnCu-20
- Inventory 中**不存在** SnCu-20 的 FINITE_CLUSTER target（Profile 无 `systems.SnCu-20.cluster` 块）；仅有 SnCu-20 complete_model(84 atoms, Cu14SnC28H20O21)/support(71 atoms, CuSnC28H20O21) target（均 `NEEDS_CLASSIFICATION`，无 model_family）。
- 因此 SnCu-20 连"孤立团簇组件"都未被选中/清点；其"相同 Cu13 团簇"表述只存在于 DOCX 原文（Issue #81 审计：UNIQUELY_DERIVABLE），Run 计划输入中无对应 hash-pinned claim。
- 结论：**BLOCKED**，缺 SnCu-20 cluster-scoped formula claim + 对应 Inventory target + 同样四项 builder 参数。

### 完整 Cu-20 / SnCu-20 催化剂模型（83/84 原子）
- 需要 70/71 原子四没食子酸双核基底的 FragmentRecord（供体原子、配位键、锚点映射）与组装/放置管线；**不存在任何真实 FragmentRecord**。
- fragment-first 操作（`discover_standard_structure_sources`→`resolve_source_artifacts`→`extract_source_fragments`→`assemble_fragment_topology`→…）在 `adapters.py:26-94` 全部注册为 **PLANNABLE_ONLY 计划合同**（"remain PLANNABLE_ONLY until an adapter, licensed dependency, platform and scope-specific validation are registered and verified"），未实现。
- 每催化剂 15 种停靠方位需要 ASE+MACE 预筛；MACE 属于能量评估，**本任务未授权**。
- 结论：完整模型**BLOCKED**，不得用孤立 Cu13 冒充完整催化剂模型。

## E. 根因（唯一最小上游前提）

**没有任何可用的生产代码路径同时覆盖 owner-intake Run 与有限团簇候选引擎：**
1. 有限团簇线（PR #117/#118/#120/#124/#162）**不含** owner-intake 编译器，并携带 legacy DOCX 身份守卫：`project_pipeline.py:950`（Inventory）与 `project_pipeline.py:1128`（Selection staleness，要求 inventory provenance 的 `frozen_docx_sha256` 等于保留源文件 SHA；owner-intake Run 该值为 `null`）。
2. owner-intake 线（PR #148 `cec2b131`）已把对应守卫改为 source-type 分支（`project_pipeline.py:1027`，`...Manifest/source identity`，owner_intake 可过），但**不含**有限团簇候选引擎（Issue #80 实测：Planner `BLOCKED`，`FINITE_CLUSTER_COMPOSITION_MISSING` + 4× `MODEL_CONSTRUCTION_INPUT_MISSING`，无 recipe、无 builder 调用）。
3. 两条 Draft 线互不包含对方修复；PR #162 的 Skill 合同也自述"四个依赖 PR 仍为 Draft，API 与集成分支内容待调和"。

**解除阻塞的最小动作（按优先级）：**
1. **（线上开发，唯一代码前提）** 把 PR #148（`cec2b131…`，owner-intake handoff）合并/rebase 进 PR #124/#162 栈（或把 #162 restack 到 #128/#148 之后）；负责：Computation--pipeline 线上 agent，关联 Issue #146/#148 + #112/#161。在此之前，真实 owner-intake Run 无法在有限团簇线上通过 Inventory（`project_pipeline.py:950`）或 Selection 校验（`project_pipeline.py:1128`）。
2. **（owner 科学决定，Data_analysis Issue #81 已审计）** 提供 `lattice_constant_angstrom`（元素+相/原型+数值+单位+条件）：Cu-20/SnCu-20 均 MISSING；项目来源中 30/34 Å 是非周期盒子尺寸（PERIODIC NONE/MT），不是晶格常数；禁止用常见 Cu 晶格常数或外部数据库补值。
3. **（owner/流程）** 把 shape（DOCX“二十面体 Cu13”→schema token）与 SnCu-20 簇 formula（同一 Cu13）登记为 hash-pinned Run-scoped claim/EvidenceRef（例如 owner intake TOML 的 `systems.*.construction.shape`、`systems.SnCu-20.cluster.formula` 字段）；当前 Run 计划输入既无 shape claim 也无 SnCu-20 cluster claim。
4. **（线上开发）** Inventory target 证据绑定：为 Profile 派生的 target 组成铸造 hash-pinned EvidenceRef，使选中 target 的 `source_evidence_ids` 非空（当前 =0 → `SOURCE_EVIDENCE_NOT_VERIFIABLE`；有限团簇引擎要求 claim EvidenceRef 是 target scope 成员）。
5. **（线上开发，#104–#106）** 实现真实 support FragmentRecord + 拓扑/放置适配器（当前 PLANNABLE_ONLY）；另需授权 MACE 预筛路径才能做 15 取向。

## F. 精确命令与日志位置（本地）

```
# 环境（已按 requirements-finite-cluster-modelrecipe.txt 安装）
<WORKSPACE>/outputs/cp_issue163_20261201/venv/Scripts/python.exe   # ase 3.30.0, pymatgen 2026.10.24, jsonschema

# 1) 确定性编译（PR #148 checkout，只读 TOML）
python outputs/cp_issue163_20261201/compile_step.py
# 2) 建 Run + Inventory + SPECIFIED 单选（PR #162 建 Run / PR #148 建 Inventory+Selection）
python outputs/cp_issue163_20261201/run_issue163.py      # Run 创建与身份核验
python outputs/cp_issue163_20261201/probe_compat.py      # 跨 checkout Inventory/Selection
# 3) Planner + 候选引擎 + Builder 门（PR #162）
python outputs/cp_issue163_20261201/plan_step.py
python outputs/cp_issue163_20261201/plan_step_c.py
```
日志：`outputs/cp_issue163_20261201/reports/*_stdout.txt / *_stderr.txt`；结构化结果：`outputs/cp_issue163_20261201/outputs/*.json`（均含本地路径，未上传）。

## G. 交付物声明

- **未生成任何结构文件**（无 XYZ/EXTXYZ/CIF；Builder 门 `NEEDS_DECISION`，`output_exists=false`）。
- 未上传私有 TOML/Manifest/Evidence 正文、路径清单或原始日志；本报告仅含 basename、SHA-256、target ID、字段名与生产代码中的公开契约文本。
- 未做 Approval/Freeze/Artifact 注册；未运行任何 Calculator/DFT/HPC；未伪造 provenance；未改用户 TOML/Manifest/历史 Run。