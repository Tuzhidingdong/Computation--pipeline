# Issue #206 本地执行：source-backed Cu13 Cartesian Builder 通过 PR #195 全链路成功

**结论：成功。通过官方 ModelPluginRegistry 调用 PR #195 的 `build_finite_metal_cluster`（source-backed Cartesian seed 路线）生成了真实 .extxyz 文件，同一 Registry 的独立 Validator `validate_finite_cluster_build_readback` 从磁盘重读同一文件并返回 PASS（12/12 项检查）。产物的 13-Cu 验收摘要见 D 节；结构状态为 IDEALIZED_UNRELAXED_NOT_APPROVED（未弛豫、未批准、未 Freeze、未注册 Artifact）。**

执行者：本机 Windows Local Agent，tester-only。未改任何源码/测试/配置/依赖/PR 分支；未 push/merge；未运行 CP2K/DFT/xTB/MACE/能量计算/弛豫/HPC；未做 Artifact Approval/Freeze/科学批准；未上传私有 TOML/DOCX 正文、坐标文件、原始日志或本机绝对路径。

## A. 环境与代码固定

| 项 | 实测 |
|---|---|
| Pipeline worktree（脱敏） | `<TEMP>/opencode/cp195_wt`，detached，HEAD `7e0f2da27bfd897cfd94bca0a412828166495404`（PR #195 exact HEAD，`git status` 空） |
| PR #195 基线 | `integration/modelrecipe-construction-dag-20261201` @ `c22dba8f…`（#178 线，含 #167/#174；**不含** #185/#186/#187） |
| 入料分支/提交 | `qa/local-cu13-cartesian-builder-input-20261201` @ `0da7c4f3b389ae91e99163e63061059d02362969`（分支 tip） |
| 入料文件 | `docs/qa/local_inputs/cu13_cartesian_builder_input.json`，git blob SHA-1 `10cf45820b96be27792b21936f4b227c80ec55af`（**已逐字节核验一致**；注：issue 所称 "Git blob SHA" 为 40 位 SHA-1 git 对象哈希） |
| Data_analysis（custody API） | `<TEMP>/opencode/da_pinned_wt` @ 固定 `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`（集成硬 pin；工作区沿用 #189 已注册 custody） |
| 解释器 | 隔离 venv：CPython 3.12.4；ase 3.30.0、pymatgen 2026.10.24、jsonschema 4.26.0、numpy 2.5.5 |

## B. 输入 SHA 与 custody 解析

| 输入 | SHA-256 | 核验 |
|---|---|---|
| Owner Intake TOML | `ccfeb6cc…bad48` | 与 Manifest `intake_source.sha256` 一致 |
| Frozen Rev1 DOCX | `39b9573f…315`（331499 B） | 一致 |
| Chalmers 2016 PDF | `64071af2…06e`（2435597 B） | 一致 |
| 入料 JSON（git blob） | blob SHA-1 `10cf4582…55af`（8538 B） | 一致 |

通过官方 Data_analysis `resolve_artifact_path` 解析入料引用的两个 literature custody Artifact：DOCX `ART-E438DC49CFF44C83`、PDF `ART-3B045D7D61BA4FBB`，解析后字节 SHA 与 EvidenceRef 的 `source_sha256` **全部一致**。候选集 schema + fingerprint 验证 **PASS**（candidate_set_id `finite-cluster-set-4861501e1718c42d3adc`，candidate_set_sha256 `4861501e…9be6`；选中候选 `finite-cluster-acbde1b1ec16076e3221`，candidate sha `acbde1b1…8e23`，count_probe 为 `NON_PHYSICAL_UNIT_SCALE_FOR_ATOM_COUNT_ONLY`、`coordinates_exported=false`，未被当作物理尺度）。

## C. 新 Run 绑定（同一 Run，未复用 #189 的任何 ID）

| 项 | 值 |
|---|---|
| Project Run ID | `project-df70061a019647ea`（新建，RUNNING） |
| Manifest 文件 SHA-256 | `5260448de0f09955e5621bfa15e46c2674ed10f4418db9111f2fd9ebe6598b17` |
| Inventory SHA-256 | `db903fb265cd4a9c07e38fe5e8054321e9f91cd23f99e6610feb4cd5c7bd4198`（`INVENTORY_READY`，12 targets，`source_type=owner_intake`、`frozen_docx_sha256=null`） |
| Selection SHA-256 | `1b41cc69572f0011719bf2b08ed672e823ee4f8652de88b946a805493ce5274a`（`SPECIFIED`，revision 1，唯一 target `target-cluster-321ffd8734`） |
| 官方 Selection 的候选记录能力 | 官方入口 `select_structure_targets` **只能记录 target，不能记录 candidate ID** |
| 本地 QA candidate-selection receipt | `candidate_selection_receipt_c332776bb5ab83ad.json`，receipt SHA-256 `c332776bb5ab83ad8ff2fec987a31b5376d327d4a4ff2b527da166e20ac0df08`，分类 **LOCAL_EXECUTION_BINDING**（内容寻址；不是官方 Data_analysis Artifact、不是 Selection Artifact、不是审批记录） |
| 绑定 ID 说明 | 官方记录只带 SHA-256、不带对象 ID；`manifest_id/inventory_id/selection_id` 为本地导出的内容地址 `<record>@<sha256[:16]>`，已在 receipt 中注明派生规则 |

Run 的 Manifest **没有** `evidence_sources` 字段（owner-intake 编译器不产出次要来源声明，且不存在为既有 Run 登记次要来源的官方入口）：DOCX/PDF 的 custody 身份通过 Builder 请求的 EvidenceRef 与输出 provenance/Validator lineage 进入本次执行，**未**被声明为 Run 级 Manifest secondary evidence（如实记录，不声称旧 Run 已有 secondary evidence）。

另注：PR #195 栈不含 #185，编译仍报 13 条 `INTAKE_PROFILE_CONFLICT`（含 #185 已修的 WP1 spin-count 4-vs-6，本栈 profile=4），均不阻断；Inventory 的 builder 参数检查仍反映旧 bulk-lattice 路线缺项（lattice/shape/vacuum），PR #195 Cartesian 路线以其自有类型契约（candidate set + source-backed distances）替代，二者不混用。

## D. Builder / 独立 Validator 结果与结构验收

**Builder（官方 Registry：`MODEL_PLUGIN_REGISTRY.invoke("build_finite_metal_cluster", request, output_dir=…)`）**
- 状态：**`STRUCTURE_BUILT_FOR_REVIEW`**（plugin `ase_finite_metal_cluster`，无 errors/decision_required）。
- output_record（本地，仅留本机未上传）：`<WORKSPACE>/outputs/cp_issue206_20261201/builder/ase_finite_metal_cluster.extxyz`；**文件 SHA-256 `e51b5231dd4a2853d78c457c4c036f2bf4b16e86b883a61763daf5d74e4a857c`，6610 bytes，extxyz（chemical/x-extxyz），role=builder_structure**。

**独立 Validator（同一 Registry：`validate_finite_cluster_build_readback`）**
- 状态：**PASS**；12/12 检查 PASS，violations=[]，blockers=[]，warnings=[]。
- 检查含：builder_structure_sha256 / builder_structure_size / extxyz_format / exact_cu13_composition（13 Cu）/ finite_cartesian_coordinates / isolated_nonperiodic_cluster（PBC 三轴 false）/ stable_atom_identity_and_order（`Cu13:center`+`Cu13:shell:01..12`）/ cartesian_seed_coordinates（max delta 4.65e-9 Å）/ center_shell_distance（12 条均 ≈2.322）/ icosahedral_shell_edge_network（30 条边、每顶点度数 5）/ isolated_cell_padding（cell 33.9504…³）/ embedded_run_candidate_evidence_lineage（候选 ID、Run ID、四份 EvidenceRef、construction parameters 与调用一致）。
- receipt（本地）：`<WORKSPACE>/outputs/cp_issue206_20261201/builder/validation/validate_finite_cluster_build_readback.json`，10015 bytes，SHA-256 `bf076353a5d43851df5e16d2d46e14bf6d408c6830421a00d000da9360c1cffa`。

**13-Cu 验收摘要（tester 独立重读，非 Builder 自报）**
- 13 个原子全部 Cu；坐标全部有限；PBC=[False,False,False]。
- 中心→外层 12 条距离：min 2.321999993 Å / max 2.322000007 Å（目标 2.322，容差 0.001 ✓）。
- 外层 30 条最近邻边：min 2.441495276 / max 2.441495290 Å（目标 2.441，容差 0.001 ✓；issue 预期 ≈2.4415 ✓）。
- 结构状态：`IDEALIZED_UNRELAXED_NOT_APPROVED`；scientific_approval=false；未弛豫、未批准、未 Freeze、未注册 Artifact。

## E. 精确命令、exit code、日志（本地）

```
# 隔离执行（Python UTF-8 模式，见 F 节说明）
set PYTHONUTF8=1
<WORKSPACE>/outputs/cp_issue206_20261201/venv/Scripts/python.exe <WORKSPACE>/outputs/cp_issue206_20261201/run_issue206.py
# exit code 0；日志：reports/run_stdout.txt、reports/run_stderr.txt
# 结构化结果：outputs/input_contract.json、custody_resolution.json、builder_request.json、
#            builder_result.json、validator_result.json、report_raw.json
# 本机交付：builder/ase_finite_metal_cluster.extxyz、receipts/candidate_selection_receipt_c332776bb5ab83ad.json、
#            builder/validation/validate_finite_cluster_build_readback.json
```

## F. 需要线上知晓的一个 Windows 端口性缺陷（不修改代码下的规避）

首次在默认 Windows 区域编码（GBK）下调用 Builder 时，PR #195 的 extxyz 写出因 provenance 文本含非 GBK 字符（`Å`，来自 EvidenceRef 文本）抛 `UnicodeEncodeError: 'gbk' codec can't encode character '\xc5'`，Builder 返回 FAILED。本次以 **`PYTHONUTF8=1` 环境模式**（PEP 540，仅改变运行时默认编码，不改代码、不旁路 Registry、不改变任何 Builder 校验/门禁）重跑成功。建议线上在写出路径显式使用 UTF-8 编码，使 Windows 默认区域设置下也能通过。

## G. 结论

真实结构文件已生成并通过独立验证：**unrelaxed、unapproved 的 13-Cu 理想化 icosahedral Cartesian seed（.extxyz，SHA-256 `e51b5231…857c`，6610 B）**，候选/候选集/Run/Manifest/Inventory/Selection/四份 EvidenceRef 的绑定在文件 provenance 与 Validator lineage 中一致可复核。最小后续（线上）：①显式 UTF-8 写出；②为官方 Selection 入口增加 candidate ID 记录能力，免除本地 receipt；③为 Manifest 记录对象 ID 或允许官方入口生成绑定 ID；④提供 owner-intake Run 的 `evidence_sources` 官方登记入口，使 DOCX/PDF custody 可绑定为 Run 级 secondary evidence。