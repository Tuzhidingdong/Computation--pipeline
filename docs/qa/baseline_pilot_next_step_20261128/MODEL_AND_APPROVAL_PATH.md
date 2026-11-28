# 模型生成 / Artifact 登记 / 审批 / CalculationPlan 现有路径（只读源码验证）

基线：PR #6 checkout `54a8a942773fbbb31421181ae23b04e11e6a3f2f`（含 ProjectLifecycle 与 Scientific Planning）。当前 PR #1 工作区 `5e6e26f...` 不含这些命令。以下均为源码中真实存在的命令/函数，未设计新命令。

## 1. WP1 决策确认后负责重新编译的命令

CLI（源码 `pipeline_contracts/cli.py:156-162, 200-213`）：
```
python -m pipeline_contracts.cli resolve-v41-planning <manifest_file> \
  --orientation-scope <per_catalyst|across_both_systems> \
  --fragment-spin-resolution <retain_all_six|select_four_explicitly> \
  [--fragment-spin-candidate <CANDIDATE_ID> ...] \
  --confirmed-by <name> --rationale <text> --output <resolved_manifest.json>
```
实现：`projects/corr_dft_v4_1/plan_rules.py:95-126` 的 `confirm_v41_resolutions()`，写入 `confirmed_resolutions`。
`audit_v41_plan()`（`plan_rules.py:16-82`）读取该字段判定两项 blocker 是否解除。

**实际限制**：CLI 没有“用已解析 manifest 启动 Project Run”的子命令。`ProjectPipeline.start_docx()`（`project_pipeline.py:268-280`）总是从 DOCX 重新编译；测试 `tests/test_project_pipeline_e2e.py:195-208` 用 API 级 `start_from_compilation(source, project_id, compilation=CompilationResult(...), compiler=...)` 注入编译结果（`project_pipeline.py:282-322`）。本轮未修改代码，也不虚构 CLI。

## 2. 创建新的不可变 Project Run（保留原 Run）

CLI（`cli.py:113-117`、`project_pipeline.py:268-322`）：
```
python -m pipeline_contracts.cli project start <frozen_docx> \
  --project-id corr_dft_v4_1 --compiler corr_dft_v4_1 --plan-version v4.1 \
  --state-db <new_qa_state.sqlite> --output-root <new_qa_output_root>
```
`start_from_compilation()` 调用 `lifecycle.create()` 生成新 `project_run_id`，在 `output_root/<run_id>/` 下写 `source/`、`manifest.json`、`compile_diagnostics.json`，并设 `DOCX_INGEST=COMPLETED`；若仍有 blocker，`PLAN_COMPILE=BLOCKED`。原 Run 不覆盖。

## 3. 生成真实模型候选

前置（源码 `project_pipeline.py:400-408`）：`EVIDENCE_REVIEW=COMPLETED` 且 Manifest 无 blocking diagnostics / unresolved_definitions。
生成入口：`generate_models()`（`project_pipeline.py:400-449`）调用 `projects/corr_dft_v4_1/model_plugin/pipeline.py:15` 的 `generate_validate_review()`。
CLI 入口（`cli.py:141-146, 547-572`）：
```
python -m pipeline_contracts.cli project resume <run_id> \
  --state-db <state_db> --output-root <output_root> \
  --mode mock --integration-factory <module:function> \
  --model-spec <model_spec_bundle.json>
```
`resume_mock()` 首次调用把 model_spec 存为 `<run_root>/model_spec_bundle.json`，并要求 integration factory 提供 `preview_renderer`。**`--mode mock` 是 Mock workflow 入口，不是真实 CP2K 执行入口**；本轮不用它提交任务。候选来自完整 ModelSpec 与公开 Data_analysis API（非 Fake）。

## 4. 候选结构如何登记到 Data_analysis

`projects/corr_dft_v4_1/model_plugin/artifacts.py:44 register_candidate_structure()`、`:55 register_candidate_package()` 调用 `data_analysis_api.register_derived_artifact(...)`，带 `parent_artifact_ids`、`format_id`、`parser_id/version`、`provenance`；登记后由 `resolve_artifact_path()` 反查并校验 SHA。生成目录：`<run_root>/model_candidates/`。

## 5. 生成后得到什么

`generate_models()`（`project_pipeline.py:434-443`）写 `<run_root>/model_pipeline_result.json`，含 `candidate_results`（每候选 artifact_ref/structure_path/validation_report）、`review_package`；状态 `AWAITING_APPROVAL` 时把 `MODEL_APPROVAL` 置为 `AWAITING_APPROVAL`。结构文件、验证报告与预览在 `model_candidates/` 下。

## 6. 用户明确审批步骤

CLI（`cli.py:137-140`）：
```
python -m pipeline_contracts.cli project approve <run_id> \
  --state-db <state_db> --output-root <output_root> \
  --candidate-id <candidate_id> --approver <name> --approve
```
实现 `ProjectPipeline.approve_model()`（`project_pipeline.py:463-505`）：必须 `MODEL_APPROVAL=AWAITING_APPROVAL`；创建 `<run_root>/approval/approval_record.json`（`model_plugin/approval.py:11 create_approval_record`），冻结 Artifact ID/SHA，转 `MODEL_ARTIFACT_FREEZE=COMPLETED`。**本轮不执行**。

## 7. 审批后如何产生 CalculationPlan

`resume_mock()` 首次 Workflow Run 分支（`project_pipeline.py:637-721`）：
- Scientific Planning Core 模式：调用 `scientific_planning/calculation_plan_compiler.py` 的 `compile_runtime_calculation_plan()`（`:668`）与 `build_frozen_calculation_plan_object()`，写 `calculation_plan_object.json`、`calculation_plan_object.index.json`、`calculation_plan_input.json`、最终 `calculation_plan.json`（`:701-715`）。
- 非 Planning Core：`_bind_approved_calculation_plan()`（`:507-517`）把审批 Artifact ID/SHA 写入 `structure` 后 `compile_confirmed_manifest()`。
- 最终 `plan.require_valid()`，写 `<run_root>/calculation_plan.json` 并创建 Workflow Run。**该 Workflow Run 是 Mock adapter**（`:718`）；真实执行另走 CLI `python -m pipeline_contracts.cli run <plan> --runtime-config <runtime.local.json> --state-db <new_workflow.sqlite>`（PR #1 `cli.py`），不在本轮执行。

## 结论

WP1 决策解除与模型生成/审批路径均已在源码中确认；本轮只输出路径、不执行任何需要用户审批的状态变更。
