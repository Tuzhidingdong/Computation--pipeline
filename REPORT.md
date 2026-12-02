# Issue #232 本地 live 验收：Cu13 downstream handoff（PR #226 绑定 + PR #224 导入尝试）

**结论：真实输入/真实 custody/官方入口全部实际执行。#224 导入按设计 fail-closed，第一个精确 gate 是 `ValueError: both producer and consumer must retain an official candidate-bound Selection/CandidateSet`——生产侧（#206）Selection 只有 target 范围（其候选绑定只是 `LOCAL_EXECUTION_BINDING_ONLY` 本地 receipt，不是官方 Selection），消费侧也无法建立 candidate-bound Selection。阻断链的根因在 PR #226 绑定入口：次要来源 EvidenceRef 不是本 Run Manifest 的 evidence 行。**

执行者：本机 Windows Local Agent，tester-only。未改任何源码/测试/配置/依赖/PR 分支；未 push/merge；历史 #206/#219 数据只读（same-DB 测试使用一次性副本，原库原目录从未被写入）；未重跑 Builder；未 CP2K/DFT/xTB/MACE/弛豫/HPC；未 Artifact Approval/模型 Approval/Freeze；未提交 Owner DecisionRecord。

## A. 组合代码基线与祖先核验

| 项 | 值 |
|---|---|
| worktree（脱敏） | `<TEMP>/opencode/cp232_wt`（detached，clean） |
| 集成 base | `integration/cu13-owner-intake-selection-decisionrecords-20261201` @ `3d307cc25afe48454d369dca987c592aac906e4c` |
| merge #226 | `b32dfc61fbc8a558ecaf098989b65b80cc5404c6`（secondary evidence binding） |
| merge #231 | `0062f21240a1e4f7c5ee92a42fe9dd670ec6ccd4`（含 PR #224 `8c79aa4938147268561959c8bfc2fe4b2817e252`） |
| **本地组合 HEAD** | **`08f032266fc91a7c282ed037dc1edda76929c484`** |
| 祖先核验 | `#224` 是 `#231` 的祖先 ✓；集成 base 是 #226/#231 共同祖先 ✓；三次合并无冲突、无源码改写 |
| 解释器 | 隔离 venv：CPython 3.12.4；ase 3.30.0、pymatgen 2026.10.24、jsonschema 4.26.0、numpy 2.5.5 |

## B. 不可变输入核验（#206，只读）

| 项 | 实测 |
|---|---|
| 结构 extxyz | **6610 B，SHA-256 `e51b5231…857c`，与钉扎值一致** |
| Validator receipt 文件 | **SHA-256 `bf076353…cffa`，一致**；内容 `schema_version=StructureValidationReport/1.0.0`，`status=PASS`，12 项 checks 全 PASS，`violations=[]`，`blockers=[]` |
| CandidateSet | 官方 `validate_finite_cluster_candidate_set`（schema+fingerprint）**PASS**；ID/SHA 与钉扎一致 |
| 三份 deck（只读引用） | `cu13_M2_energy.inp` `161e128b…9269` ✓、`cu13_M4_energy.inp` `78fefb93…0f19` ✓、`cu13_M6_energy.inp` `ca76c4e8…ee5b` ✓；均为 `RUN_TYPE ENERGY` + `PREVIEW_NOT_FOR_EXECUTION`，未执行、未改 GEO_OPT |

## C. #206 Validator receipt 内容级独立核验（Issue #232 步骤 1）

| 检查项 | 结果 |
|---|---|
| `output_sha256s.builder_structure` == 结构 SHA | **一致** ✓ |
| `input_sha256s`（manifest/inventory/selection/candidate_set）== 钉扎值 | **一致** ✓ |
| `input_ids` / `provenance.project_run_binding` 内嵌生产 Run 绑定 | **存在**（project-df70061a019647ea；manifest/inventory/selection ID+SHA） |
| `report_id` 规范公式核验 | **不一致**：记录 `validation-report-06e1ccbcc2769ecf8cc5d758`；按 importer 规范（`validation-report-` + canonical_sha256(report 去 report_id/output_report_sha256)[:24]）应为 `validation-report-3d03713bd967c78666c47f08` |
| `output_report_sha256` 内容摘要核验 | **不一致**：记录 `1c6a82237cc3c6c98b506a7a424fe294b55712f71d5ab7aafc686587f449107f`；按同规范重算（用 #195 生产 checkout 与 #232 importer checkout 两套 `canonical_sha256`，结果相同）为 `de6c4c22e7d385bbcb4096c7bffb05c2aab62e43a1b1cc4a527442e74930737c` |

即：该 receipt 的 `output_report_sha256`/`report_id` 与其当前内容不自洽——若到达 PR #224 的 receipt 摘要门，将 fail-closed 并报 `Validator output_report_sha256 does not match the actual report contents (recorded=1c6a8223…, calculated=de6c4c22…)`。本次未改写/重封该 receipt。

## D. 真实 Data_analysis resolver / custody 结果（步骤 2）

集成 `build_data_analysis_integration` @ pin `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`（**AVAILABLE**）：

| 来源 | Artifact ID | registry custody | resolver 结果 |
|---|---|---|---|
| secondary DOCX | `ART-E438DC49CFF44C83` | `original_as_received` / `literature_document` | 解析路径/大小/SHA 与注册记录**一致** ✓ |
| secondary PDF | `ART-3B045D7D61BA4FBB` | 同上 | **一致** ✓ |

未重复注册（直接使用既有 Artifact ID），未复制/上传私有文档。

## E. PR #226 次要来源绑定尝试（真实 API + 真实已注册 Artifact）

`bind_secondary_evidence_sources(...)` 两次调用均 **fail-closed**：

| 调用 | 结果 |
|---|---|
| DOCX（`docx-art-e438dc49cff44c83-paragraph-17` ← `ART-E438DC49CFF44C83`） | `ValueError: secondary binding evidence_id 'docx-art-e438dc49cff44c83-paragraph-17' must resolve to exactly one row in this Run's Manifest` |
| PDF（`chalmers-2016-cu13-table37` ← `ART-3B045D7D61BA4FBB`） | 同类拒绝 |

**根因**：该入口把次要来源绑定到**已存在于本 Run Manifest 的 evidence 行**上；而 owner-intake 编译器产出的 Manifest 只含 TOML field 行（70 条），DOCX/PDF 的 EvidenceRef 不是 Manifest 行。故 PR #226 目前无法把 custody 已验证的 DOCX/PDF 绑到 owner-intake Run 上——这是线上契约缺口，不是文件缺失。

## F. 一次性消费 Run 的真实下游状态

- 新 Run：`project-e648af789c134559`（fresh 独立 state DB）；Manifest 文件 SHA `5260448d…9b17`（与 #206 编译输出逐字节一致）。
- Inventory：`INVENTORY_READY`，12 targets；cluster target `target-cluster-321ffd8734` 的 `source_evidence_ids` 只有 4 条 TOML intake-field ID，**不含 DOCX EvidenceRef**。
- Evidence Review（官方）：`EVIDENCE_REVIEW_BLOCKED`，package `evidence-review-62375ec9dbca82246946`（SHA `4b41cb27…4528`），blockers **1073**（OWNER_CONFIRMATION_REQUIRED 331 / SOURCE_EVIDENCE_MISSING 412 / SOURCE_BACKED_FACT 212 / SCIENTIFIC_DECISION_REQUIRED 105 / SOURCE_CONFLICT 13），`no_builder_invoked=true`、`no_artifact_registered=true`。
- 官方 candidate-bound Selection（PR #215 入口 + #206 CandidateSet）：**BLOCKED** —— `ValueError: CandidateSet EvidenceRef is not retained unchanged by selected Inventory target`（DOCX 形状 EvidenceRef 未被 target 保留）。

## G. PR #224 `import_existing_structure_candidate(...)` 真实尝试

| 场景 | 结果 |
|---|---|
| fresh 独立 state DB | `KeyError: 'project-df70061a019647ea'`——importer 要求生产/消费 Run 在**同一 state DB** |
| same state DB（一次性副本：复制 #206 state DB + Run 目录，原库原目录从未写入；消费 Run `project-1d9abd6163dc4a09`，EVIDENCE_REVIEW=BLOCKED，官方 target-only Selection `e8b65ca7…338d`） | **`ValueError: both producer and consumer must retain an official candidate-bound Selection/CandidateSet`** |

Selection 状态（分别报告）：
- 生产侧 `project-df70061a019647ea`：Selection SHA `1b41cc69…74a`，`candidate_selection_status` 无该字段（即 NOT_SELECTED / target-only），`candidate_set_present=false`——其候选绑定只是 `LOCAL_EXECUTION_BINDING_ONLY` 本地 receipt（`c332776b…0df08`），不是官方 Selection Artifact。
- 消费侧 `project-1d9abd6163dc4a09`：`candidate_selection_status=NOT_SELECTED`（官方 target-only Selection）。

## H. Planner 只读检查

`prepare_manifest_model_planning(...)` → **BLOCKED**，仍缺正式 Owner DecisionRecords：
- `owner_decision_requirements`：`model_recipe.target_definition.scientific_role` = `NEEDS_OWNER_DECISION`；`model_recipe.model_type` = `NEEDS_OWNER_DECISION`（allowed_values 含 `FINITE_CLUSTER`）。
- `decision_records=0`，`model_recipe=None`，`workflow_created=false`。未提交任何 Owner DecisionRecord、未配置宽松授权验证器。

## I. 命令与 exit code（本机）

```
set PYTHONUTF8=1
<WORKSPACE>/outputs/cp_issue232_20261201/venv/Scripts/python.exe <WORKSPACE>/outputs/cp_issue232_20261201/run_issue232.py          # exit 0
<WORKSPACE>/outputs/cp_issue232_20261201/venv/Scripts/python.exe <WORKSPACE>/outputs/cp_issue232_20261201/run_import_same_db.py   # exit 0
```
日志：`reports/run_stdout.txt`、`run_stderr.txt`、`import_stdout.txt`、`import_stderr.txt`；结构化结果：`outputs/*.json`（均未上传）。

## J. 最小下一步（按依赖顺序）

1. **#226 契约扩展（最小解锁点）**：允许次要来源绑定为本 Run Manifest **新增** custody 验证过的 evidence 行（保留真实 locator：DOCX paragraph / TOML field+line / PDF table），或让 owner-intake 编译器产出这些行。这样才能使 Inventory target 保留 DOCX 形状 EvidenceRef。
2. **官方 candidate-bound Selection**：在消费 Run 上通过 PR #215 入口创建（当前被上一项阻塞）。
3. **#224 导入**：两端 candidate-bound Selection 就绪后重试；届时生产侧仍需一次"把 LOCAL_EXECUTION_BINDING 升级为官方 candidate-bound Selection”的合法动作（或 importer 接受该 revision 作为等价输入）。
4. **receipt 摘要门**：即使上述通过，#206 receipt 的 `output_report_sha256`/`report_id` 也需重新生成或与 importer 摘要契约对齐（见 C 节实测）。
5. **Owner 决定**：两条 `NEEDS_OWNER_DECISION` 才能过 Planner。