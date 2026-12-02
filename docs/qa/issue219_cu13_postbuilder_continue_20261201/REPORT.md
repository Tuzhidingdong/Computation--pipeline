# Issue #219 本地下游续跑：已验证 Cu13 结构 → Selection → Evidence Review → Planner 真实到达点

**结论：结构/receipt/CandidateSet 全部重核验通过；新建 disposable Run 成功；**第一个精确 blocker 出现在正式 candidate-bound Selection**（PR #215）：`ValueError: CandidateSet EvidenceRef is not retained unchanged by selected Inventory target`（`structure_inventory.py:954`）——CandidateSet 的 DOCX 形状 EvidenceRef 没有被选中 Inventory target 保留，而当前没有任何官方入口能把 secondary DOCX 源绑定到 owner-intake Run。绕过该 gate 之后（改用官方纯 target Selection），Evidence Review 与 Planner 均真实执行：Evidence Review `EVIDENCE_REVIEW_BLOCKED`（1073 项，主体是 owner 确认/科学决策待办）；**Planner 明确停在 Owner Decision gate**：`owner_decision_requirements` 两条 `NEEDS_OWNER_DECISION`（`model_recipe.target_definition.scientific_role`、`model_recipe.model_type`），并列出每项必需字段。全程未重跑 Builder、未登记 candidate Artifact、未提交任何 Owner 决定/Approval/Freeze。**

执行者：本机 Windows Local Agent，tester-only。未改任何源码/测试/配置/依赖/PR 分支；未 push/merge；未改历史 #206 Run（只读）；未上传 TOML/DOCX/PDF 正文、结构坐标、原始日志或本机绝对路径。

## A. 临时组合代码基线（一次性 worktree，无冲突）

| 项 | 值 |
|---|---|
| worktree（脱敏） | `<TEMP>/opencode/cp219_wt`（detached，clean） |
| 起点 | PR #214 exact HEAD `86cbeb61f43256b896fb20627fa29459f56168be`（Owner Intake + mixed-source Evidence Review） |
| 合并 1 | PR #215 exact HEAD `41549b6834c213756d0d7666d8f5c931f7c2d7fd`（UTF-8 Builder 输出 + 正式 candidate-bound Selection）→ merge `943d073` |
| 合并 2 | PR #216 exact HEAD `241fbab453b19f0de62015f002be8b40fafea6b2`（Owner DecisionRecords + Planner handoff）→ merge `0584677a587c92093af164773571178fa2048220` |
| 冲突 | **无**（三次均为 clean merge；保留三源 HEAD 祖先关系） |
| 解释器 | 隔离 venv：Python 3.12.4；ase 3.30.0、pymatgen 2026.10.24、jsonschema 4.26.0、numpy 2.5.5 |

## B. 原结构/原 receipt/CandidateSet 重核验（只读，全部通过）

| 项 | 值 | 结果 |
|---|---|---|
| 结构文件 | SHA-256 `e51b5231dd4a2853d78c457c4c036f2bf4b16e86b883a61763daf5d74e4a857c`，6610 B | **一致**（未重跑 Builder、未复制改写） |
| 原 Validator receipt | SHA-256 `bf076353a5d43851df5e16d2d46e14bf6d408c6830421a00d000da9360c1cffa`，status **PASS** | **一致** |
| CandidateSet | ID `finite-cluster-set-4861501e1718c42d3adc`，SHA `4861501e…9be6`；官方 `validate_finite_cluster_candidate_set`（schema+fingerprint） | **PASS** |
| 选中 candidate | `finite-cluster-acbde1b1ec16076e3221`，candidate SHA `acbde1b1…8e23`，membership=1 | **一致** |
| 历史 Run（只读） | `project-df70061a019647ea`；Manifest SHA `5260448d…9b17` ✓、Inventory record SHA `db903fb2…198` ✓、Selection record SHA `1b41cc69…74a` ✓ | 全部一致，未改动 |

## C. 真实来源接入（官方 Data_analysis resolver/custody）

| 来源 | 身份 | 核验 |
|---|---|---|
| 主来源（Owner Intake TOML） | `source_type=owner_intake`，SHA `ccfeb6cc…bad48`，66650 B | 旧 Run 保留副本（`DOCX_INGEST.outputs.source_intake`）与本机 TOML **字节一致** |
| secondary DOCX | custody Artifact `ART-E438DC49CFF44C83`，`original_as_received`/`literature_document` | 官方 resolver 解析：basename `CORR_DFT_Computational_Plan_v4.1_Frozen_Rev1.docx`，SHA `39b9573f…315`、331499 B，**SHA/size 匹配** |
| secondary 文献 PDF | custody Artifact `ART-3B045D7D61BA4FBB`，同上 | resolver 解析：SHA `64071af2…06e`、2435597 B，**SHA/size 匹配** |
| **Run 绑定状态** | — | **未绑定**：新 Run 的 Manifest 无 `evidence_sources` 字段（owner-intake 编译器不产出次要来源声明），且不存在"为既有 owner-intake Run 登记 secondary source"的官方入口。因此 DOCX/PDF 是**外部 custody 已验证**、**非 Run 绑定**——不得声称已绑定 |

## D. 新建 disposable Project Run

| 项 | 值 |
|---|---|
| Run ID | `project-6ffc30faa1e141e2`（新建，RUNNING；历史 Run 只读未动） |
| Manifest 文件 SHA-256 | `5260448de0f09955e5621bfa15e46c2674ed10f4418db9111f2fd9ebe6598b17`（与 #206 Run Manifest 逐字节一致，编译确定性） |
| Manifest `evidence_sources` | **无**（如实记录） |
| Inventory | `INVENTORY_READY`，12 targets，Inventory SHA `2dbc6dcc6e5ad721e9b2284b131e0cb10f169187dd90fe4cb2337b5b59e3d0fb`；`source_type=owner_intake`、`frozen_docx_sha256=null`；唯一 FINITE_CLUSTER target `target-cluster-321ffd8734` |

## E. 正式 candidate-bound Selection（PR #215）——**第一个精确 blocker**

调用：`select_structure_targets(mode="SPECIFIED", target_ids/selected_target_id=target-cluster-321ffd8734, candidate_set=<原 CandidateSet>, selected_candidate_id=finite-cluster-acbde1b1ec16076e3221, expected_candidate_set_sha256=4861501e…9be6, selected_by="local-qa-tester-issue219", …)`（操作者如实标注为本地 QA/test principal，非 Owner）。

结果：**`ValueError: CandidateSet EvidenceRef is not retained unchanged by selected Inventory target`**，位置 `pipeline_contracts/scientific_planning/structure_inventory.py:954`（`create_selection_record`）。Gate 规则：CandidateSet `source_evidence_refs` 中每条 EvidenceRef 必须被选中 Inventory target 的 `source_evidence_refs` **逐字保留**。

| CandidateSet 要求的 EvidenceRef | Inventory target 实际保留 |
|---|---|
| `docx-art-e438dc49cff44c83-paragraph-17`（DOCX 形状，P17/T4R1） | **缺失** |
| `intake-field-3848c59e4486b4e3599d`（TOML formula@line=281） | 保留 |

target 的 `source_evidence_ids` 只有 4 条 TOML intake-field ID，source_records 为 `project_profile.systems.Cu-20.cluster` 与 4 条 model_requirements claims。**根因**：DOCX 形状 EvidenceRef 属于 secondary source，而没有任何官方入口把 secondary source 挂到 owner-intake Run 的 Manifest/Inventory target 上（与 #206/#208 的发现一致，本任务再次实证）。

随后按官方入口做了**纯 target SPECIFIED Selection**（用于让下游 Evidence Review/Planner 可继续被真实执行）：`SELECTION_RECORDED`，revision 1，Selection SHA `7a91aca38d6aadbbde8d22c93d7f5d979c7982cc11723a167117d35e8e4c37fe`，`candidate_selection_status=NOT_SELECTED`，`builder_invoked=false`、`artifact_registered=false`，scientific_approval=NOT_GRANTED_BY_SCOPE_SELECTION。

## F. pending candidate Artifact / Validator handoff

- **不存在**可以登记"既有、未批准结构"的官方公共入口（已核对 `generate_models`（会经 DAG 重新调用 Builder——本任务不授权）、`attach_independent_validation_reports`（要求 MODEL_GENERATE COMPLETED + MODEL_VALIDATE BLOCKED 的候选登记）、`register_derived_artifact`（仅经 generate_models 可达））。
- 因此：新 Run **未登记** candidate Artifact；**未**把原 Validator receipt 附加到新 Run；原 receipt 仍绑定 #206 Run，**不声称**已对新 Run 重新验证。

## G. Evidence Review（官方，PR #214 owner-intake + mixed-source）

`build_manifest_evidence_review(run_id)` → **`EVIDENCE_REVIEW_BLOCKED`**。package `evidence-review-0014433a598fb797ed7e`（JSON+MD 落在新 Run 的 `evidence_review_packages/`，package SHA `ba3625c320bababc80428f63216d050d84977bcea68760ae8fdf9719d56b4184`）。gate blockers 共 **1073**（#208 同代码线为 2570——owner-intake schema 支持已把系统性 schema 拒绝降到残余 227 项）：

| 类别 | 数量 |
|---|---|
| OWNER_CONFIRMATION_REQUIRED | 331 |
| SOURCE_EVIDENCE_MISSING | 412 |
| SOURCE_BACKED_FACT | 212 |
| SCIENTIFIC_DECISION_REQUIRED | 105 |
| SOURCE_CONFLICT | 13 |

高频原因（次数）：`None is not of type 'string'`（227，schema 残余）、`Structured record lacks a complete, current EvidenceRef set`（183）、`Absent or unknown profile provenance cannot be promoted to an approved baseline`（119）、`Neither Owner Intake nor the Project Profile supplies this field; it remains an owner decision`（108）、`unresolved scientific definition… requires literature/evidence comparison and an explicit Decision Dossier approval`（99）等。OWNER_CONFIRMATION_REQUIRED 首要字段：`intake_source.identity`、`project.plan_version`、`tasks.WP1.isolated_fragment_spin_candidate_count`、`tasks.WP1.orientation_scope`、`profile_overlay.values.*`、`method.*` 等。返回 `no_builder_invoked=true`、`no_artifact_registered=true`、`workflow_created=false`、`calculation_plan_created=false`。stage `EVIDENCE_REVIEW` → BLOCKED。

## H. Planner（官方）——明确停在 Owner Decision gate

`prepare_manifest_model_planning(pipeline, run_id, capability_routes=plugin_routes())` → **BLOCKED**：
- `evidence_gaps`：`MODEL_SCIENTIFIC_ROLE_MISSING`（`model_recipe.target_definition.scientific_role`）、`MODEL_FAMILY_UNRESOLVED`（`model_recipe.model_type`）。
- `owner_decision_requirements`（PR #216 新增，**即 pending Owner-decision gate 的精确契约**）：

| decision_key | status | 必需字段 | 问题 | 取值契约 |
|---|---|---|---|---|
| `model_recipe.target_definition.scientific_role` | `NEEDS_OWNER_DECISION` | decision_value, owner_identity, owner_authority, authorization_ref, rationale, source_evidence_ids | What scientific role must this exact target model represent? | 非空明确字符串；无推断默认 |
| `model_recipe.model_type` | `NEEDS_OWNER_DECISION` | 同上 | Which registered model family should represent this exact target? | 已注册 ModelRecipe model_type 之一（ADSORPTION/CONFORMER/COORDINATION_COMPLEX/CRYSTAL/EXPLICIT_SOLVATION/FINITE_CLUSTER/…/TRANSITION_STATE_PATH） |

- `decision_records=0`、`decision_proposals=0`、`model_recipe=None`、`workflow_created=false`；planner_result_sha256 `6f49f4fce03fa1c559623c2caaf27177984c2ddb20f8b3e16f9de4d5f25a8539`。
- **未**调用 Builder、**未**创建 CalculationPlan/Workflow、**未**登记 Artifact、**未** Approval/Freeze；结构状态保持 `IDEALIZED_UNRELAXED_NOT_APPROVED`。
- 最终 stages：`EVIDENCE_REVIEW=BLOCKED`；`MODEL_GENERATE → RESULT_DELIVERY` 全 PENDING；Run 仍 `RUNNING`（未手工改状态）。

## I. 命令、exit code、日志（本机）

```
set PYTHONUTF8=1
<WORKSPACE>/outputs/cp_issue219_20261201/venv/Scripts/python.exe <WORKSPACE>/outputs/cp_issue219_20261201/run_issue219.py   # exit 0
```
日志：`outputs/cp_issue219_20261201/reports/run_stdout.txt`、`run_stderr.txt`；结构化结果：`outputs/artifact_reverification.json`、`custody_verification.json`、`official_selection.json`、`official_selection_candidate_bound.json`、`evidence_review.json`、`planner_result.json`、`report_raw.json`（均未上传）。

## J. 最小下一步（按优先级）

1. **（线上，解锁第一个 blocker）**：提供"为 owner-intake Run 绑定 secondary source"的官方入口（Manifest `evidence_sources` 声明 + Inventory target EvidenceRef 保留），使 DOCX 形状 EvidenceRef 能被 `create_selection_record` 接受；在此之前，混合来源 CandidateSet 无法通过正式 candidate-bound Selection。
2. **（owner 决策）**：对 Evidence Review 的 331 项 OWNER_CONFIRMATION_REQUIRED（首要 `intake_source.identity`、`project.plan_version`）及 Planner 的两条 `NEEDS_OWNER_DECISION`（`model_recipe.model_type`、`model_recipe.target_definition.scientific_role`，含 owner_identity/authority/authorization_ref/rationale/source_evidence_ids）走官方 Owner DecisionRecord 入口（PR #216 `submit_owner_scientific_decision`）；tester 不得代填。
3. **（线上）**：为"既有未批准结构"提供登记/挂接契约（byte-identical 外部结构 + 原 Validator receipt 的跨 Run 引用规则），否则 post-Builder 结构无法进入 candidate Artifact 阶段。