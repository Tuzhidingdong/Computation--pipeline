# Issue #208 本地下游执行：已验证 Cu13 结构通过现有 Review handoff 的真实到达点

**结论：没有生成 candidate Artifact，也没有生成 Review package。真实下游链在第一步就被 fail-closed：PR #179 的 Evidence Review gate 对 owner-intake Manifest 返回 `EVIDENCE_REVIEW_BLOCKED`（2570 个 blocker，主体是本栈 `project_manifest.schema.json` 仍按 DOCX 血统校验 owner-intake Manifest）；即使绕过该观察点直接调 `generate_models`（接上真实 Data_analysis API），也在 PLANNING 阶段被 ModelRecipe Planner 的 `MODEL_FAMILY_UNRESOLVED` + `MODEL_SCIENTIFIC_ROLE_MISSING` 挡下，`no_builder_invoked=true`、`no_artifact_registered=true`——**没有重跑 Builder**（#206 原文件与 Validator receipt 仅被重新核验并作为输入引用）。后续 `attach_independent_validation_reports` 因缺少 candidate Artifact 登记而不可达，`review()` 无 Review package。**

执行者：本机 Windows Local Agent，tester-only。未改任何源码/测试/配置/依赖/PR 分支；未 push/merge；未新建 Run（复用 #206 同一 Run）；未提交或模拟 Approval、未 Freeze、未手工改 stage 状态；未运行 CP2K/DFT/xTB/MACE/能量/弛豫/HPC；未上传 extxyz、私有 TOML/DOCX 正文、原始日志或本机绝对路径。

## A. 隔离代码基线（一次性 worktree，无冲突）

| 项 | 值 |
|---|---|
| worktree（脱敏） | `<TEMP>/opencode/cp208_wt`（detached，clean） |
| 起点 | PR #179 exact HEAD `0255236947327357e0e1f881048973fdb43e3895`（`integration/model-review-approval-freeze-20261201`） |
| 合并 | PR #195 exact HEAD `7e0f2da27bfd897cfd94bca0a412828166495404`（`git merge`，**无冲突**） |
| 本地临时 merge SHA | `aeaaf233ac479099b533a3fabe222a32c67cba07` |
| 共同基线 | `c22dba8f7635059f9e085ea6c9440b9eae4ed8e` |
| 解释器 | 隔离 venv：Python 3.12.4；ase 3.30.0、pymatgen 2026.10.24、jsonschema 4.26.0、numpy 2.5.5 |

## B. 输入重核验（#206 产物，全部通过；未重跑 Builder）

| 项 | 值 | 核验 |
|---|---|---|
| 结构文件 | SHA-256 `e51b5231dd4a2853d78c457c4c036f2bf4b16e86b883a61763daf5d74e4a857c`，6610 B，extxyz | **一致**（文件字节 SHA） |
| 独立 Validator receipt | SHA-256 `bf076353a5d43851df5e16d2d46e14bf6d408c6830421a00d000da9360c1cffa` | **一致**（文件字节 SHA） |
| candidate-selection receipt | canonical SHA `c332776bb5ab83ad8ff2fec987a31b5376d327d4a4ff2b527da166e20ac0df08`（LOCAL_EXECUTION_BINDING） | **一致**（canonical 内容 SHA；文件字节 SHA 为 `757e5df9…`，二者语义不同已记录） |
| Project Run | `project-df70061a019647ea`（#206 同一 Run，未新建） | Manifest 文件 SHA `5260448d…9b17` **一致** |
| Inventory | record SHA `db903fb265cd4a9c07e38fe5e8054321e9f91cd23f99e6610feb4cd5c7bd4198`（`INVENTORY_READY`，12 targets，`source_type=owner_intake`、`frozen_docx_sha256=null`） | **一致** |
| Selection | record SHA `1b41cc69572f0011719bf2b08ed672e823ee4f8652de88b946a805493ce5274a`（SPECIFIED rev 1，target `target-cluster-321ffd8734`） | **一致** |
| Lifecycle 兼容性 | #206 的 workflow.sqlite 在 #179 代码上正常打开，stage 读取/写入正常 | 通过 |

## C. 下游逐步执行（官方公共入口，逐条记录）

| # | 入口 | 结果 |
|---|---|---|
| 1 | `pipeline.build_manifest_evidence_review(run_id)` | **`EVIDENCE_REVIEW_BLOCKED`**。package `evidence-review-ad459b88af8ce8bd8726`（package SHA `23737b1a5b814a34aa2b2a388b330a1dbc027c1db9a581b60bad992be0b84de1`，JSON+MD 落在 Run 的 `evidence_review_packages/`）。gate blockers 共 **2570**：`SOURCE_EVIDENCE_MISSING` 2074、`OWNER_CONFIRMATION_REQUIRED` 215、`SOURCE_BACKED_FACT` 163、`SCIENTIFIC_DECISION_REQUIRED` 105、`SOURCE_CONFLICT` 13。`no_builder_invoked=true`、`no_artifact_registered=true`、`workflow_created=false`、`calculation_plan_created=false`。stage `EVIDENCE_REVIEW`: RUNNING → **BLOCKED** |
| 2a | `pipeline.generate_models(run_id, {}, data_analysis_api=None, …)` | **`IMPLEMENTATION_GAP`**（stage `DATA_ANALYSIS_INTEGRATION`；diagnostic `DATA_ANALYSIS_ARTIFACT_API_UNAVAILABLE`）——未提供 API 时的设计内失败 |
| 2b | `pipeline.generate_models(run_id, {}, data_analysis_api=<pinned 1edf2d28 API>, data_analysis_project_root=…)` | **`BLOCKED`**（stage `PLANNING`）：ModelRecipe Planner `BLOCKED`，`evidence_gaps = MODEL_SCIENTIFIC_ROLE_MISSING (model_recipe.target_definition.scientific_role) + MODEL_FAMILY_UNRESOLVED (model_recipe.model_type)`；`no_builder_invoked=true`、`no_artifact_registered=true`、`workflow_created=false`、`calculation_plan_created=false`。**未调用 Builder**（#206 结构未被重生成） |
| 3 | `pipeline.attach_independent_validation_reports(run_id, candidate_id=finite-cluster-acbde1b1ec16076e3221, independent_validation_reports=[#206 receipt])` | **不可达**：`RuntimeError: independent reports can only be attached after candidate Artifact registration and a blocked MODEL_VALIDATE`（本 Run `MODEL_GENERATE=PENDING`、`MODEL_VALIDATE=PENDING`） |
| 4 | `pipeline.review(run_id)` | **`BLOCKED`**；`model_review_package=null`——未生成 target-scoped Review package |

最终 stages：`EVIDENCE_REVIEW=BLOCKED`，`MODEL_GENERATE/MODEL_VALIDATE/MODEL_REVIEW/MODEL_APPROVAL/MODEL_ARTIFACT_FREEZE/CALCULATION_PLAN/WORKFLOW_EXECUTION/RESULT_DELIVERY` 全部 `PENDING`；Run 状态仍 `RUNNING`（未手工改动）。

## D. 第一个真实 blocker 的精确定位（源码级）

**主 blocker（Evidence Review gate）**：PR #179 的 `manifest_evidence_review` 用 `project_manifest.schema.json` 校验 Manifest。本栈（#179+#195，**不含** #185/#186/#187）的 schema 仍是 DOCX 血录契约，owner-intake Manifest 系统性不符，高频原因（次数）：`'docx_evidence_ids' is a required property`（190）、`'docx_status' is a required property`（190）、`'owner_intake' is not one of ['docx_evidence…']`（140）、`'owner_intake_pending'/'pending'/'catalog'/'catalog_only' is not one of ['docx_evidence…']`（约 478）、`None is not of type 'string'`（346）、`'both_missing' is not one of ['consistent'…]`（216）等；另有 `Profile reconciliation cites missing or unverified DOCX EvidenceRefs`（165）、`Structured record lacks a complete, current EvidenceRef set`（183）、`Absent or unknown profile provenance cannot be promoted to an approved baseline`（119）。
即：**本组合栈缺少 owner-intake Manifest 的 schema/适配扩展**（#186/#187 线的内容）；这与 #181/#189 中"#185/#186/#187 不在 #178/#195 栈内"的观察一致。

**次 blocker（若 gate 通过也会到达）**：本 Run 的 planning input 中没有 owner 确认的 `model_type`/`scientific_role`（此前任务仅以 in-memory overlay 使用，从未作为 DecisionRecord 落入本 Run），故官方 Manifest-first Planner 停在两个 baseline evidence gaps——这两项按设计必须由 owner 决策/批准流程提供，tester 不能注入。

**第三层（结构状态保持）**：`MODEL_APPROVAL`/Freeze 未授权；结构始终保持 `IDEALIZED_UNRELAXED_NOT_APPROVED`。

## E. 命令、exit code、日志（本机）

```
# 隔离执行（Python UTF-8 模式，规避 Windows GBK 写出问题；与 #206 一致）
set PYTHONUTF8=1
<WORKSPACE>/outputs/cp_issue208_20261201/venv/Scripts/python.exe <WORKSPACE>/outputs/cp_issue208_20261201/run_issue208.py      # exit 0
<WORKSPACE>/outputs/cp_issue208_20261201/venv/Scripts/python.exe <WORKSPACE>/outputs/cp_issue208_20261201/run_step2b.py       # exit 0
```
日志：`outputs/cp_issue208_20261201/reports/*_stdout.txt`、`*_stderr.txt`；结构化结果：`outputs/input_reverification.json`、`run_open.json`、`step1_evidence_review.json`、`step2_generate_models_no_api.json`、`step2b_generate_models_with_api.json`、`step4_review.json`、`report_raw.json`、`report_step2b.json`（均未上传）。 Evidence Review package（JSON/MD）位于 #206 Run 目录内，未上传。

## F. 最小下一步（按优先级）

1. **（线上，解锁主 blocker）** 将 owner-intake Manifest 的 schema/适配扩展（#186/#187 线的 `project_manifest.schema.json` 与 manifest adapter 变更）合入 #179/#195 组合栈，或在 #179 的 Evidence Review 中按 `source_type=owner_intake` 分支校验（PR #179 文档已声称支持 owner-intake Runs，但本栈 schema 实际仍拒绝）。
2. **（owner 决策）** 对 Evidence Review 的 `OWNER_CONFIRMATION_REQUIRED` 项（首要为 `intake_source.identity`、`project.plan_version`）以及 `model_recipe.model_type`/`scientific_role` 提供正式批准/确认记录（官方 Approval/Decision 入口）；tester 不代批准。
3. **（线上）** 为官方 Selection 入口增加 candidate ID 记录能力（免除本地 receipt），并使下游 candidate Artifact 登记入口接受"pending/unapproved candidate + 同 Run 完整绑定"的明确契约。
4. gate 与 Planner 均 READY 后，重试 `generate_models → attach_independent_validation_reports（挂接 #206 Validator receipt）→ review`；在那一层之前，#206 的结构文件与独立验证 receipt 只能作为已验证输入被引用，不能冒充已登记候选。