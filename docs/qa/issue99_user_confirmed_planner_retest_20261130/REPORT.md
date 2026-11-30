# Issue #99 重测：owner 已确认 model_type / scientific_role 后的真实 ModelRecipe Planner

**结论：新 Project Run 完成；两个原 gap 消失，Planner 仍 `BLOCKED`，因为 FINITE_CLUSTER 的真实构建参数缺失。Recipe 实体已由真实 Planner 生成、持久化并读回，SHA 校验通过。安全门通过：没有伪造原子图、坐标或审批。**

角色：本地 Windows tester-only。未改源码/测试/schema/依赖/线上分支；未运行 CP2K/xTB/MACE/DFT/HPC/Slurm；未提交 Approval/Freeze；未生成任何几何结构文件。

## 1. 固定基线与隔离

- 代码基线：与上次验收完全相同的本地合并工作树 `a0f0c8ea44a179e0bd81446552f2b37a3b0d25e7`（PR #103 `8bdf64c2…` + PR #66 `06b5518e…` 的离线组合，未改线上分支）。326 个文件，树规范化 SHA-256 `fd742857609e12b2ded1ddf5df08874fc42fcb02fee558f280e08c4bb0df5c24`。
- 源身份（四份均实测匹配固定值，未修改）：
  - revision DOCX `d24ab56cbc8a411102b431858cbf47a8742b1fdf8727e8b0dc2cbc95b1c1f7ee`
  - parent Manifest `fa29c7266fbf6e70973d0673651a11fc0cb50eca23b03a04175e11e2f5b3ccba`
  - resolved Manifest `11fc5dad75ff71abb7ec67b10dfc77769ebd8ee4e783f42f9fe9e2eb3227fffc`
  - Project Profile `6be3875aeaf7b4c9a3440567974c8414330a11b2637f49cd21a22dc3ee5f728b`
- 未重跑失败的 DOCX 编译器；其历史诊断 `WP1_ORIENTATION_SCOPE_UNRESOLVED`、`WP1_FRAGMENT_SPIN_COUNT_MISMATCH` 仅作背景，仍使用已审阅的 resolved Manifest。
- 全隔离：新目录、复制 venv、新 sqlite lifecycle、新 Project Run；旧 Run `project-22f424e6b833451b`、原 DOCX/Manifest 与其他证据完全未触碰。

## 2. Owner 确认与 Run 级证据叠层

从公开评论 `issuecomment-7281534207` 逐字提取（不是从 DOCX 推断）：

- `model_type` 精确值：`FINITE_CLUSTER`（SHA-256 `1bbfeec1fe9b3e525a2df5872886b2dfc1da6b817e6b86fd3b67f3ff9fce0c5a`）。
- `scientific_role` 精确值：_owner comment 中的完整 2 句英文陈述_（SHA-256 `3c1f0b7e9bc9c70a36395140919e303e6664801029ea58810da802fccc2c77ab`）。
- 整条评论正文 SHA-256 `b03a72f232ee3b3b03fc02ff0f30a48e639ed0187b2a79c09e9ee6a4c0bfcc9d`。

新建 EvidenceRef（schema 已用现有 `EvidenceRef` validator 校验通过）：

| 字段 | 值 |
|---|---|
| `evidence_id` | `USER-CONFIRM-ISSUE99-7281534207-RET01` |
| `source_type` | `user_statement` |
| `source_uri` | `https://github.com/Tuzhidingdong/Computation--pipeline/issues/99#issuecomment-7281534207` |
| `source_sha256` | `b03a72f232ee3b3b03fc02ff0f30a48e639ed0187b2a79c09e9ee6a4c0bfcc9d`（精确评论正文） |
| `locator` | `{"kind":"record","value":"issue-99#issuecomment-7281534207:model_recipe.target_definition.scientific_role+model_type"}` |
| `captured_at` | `2026-11-30T14:50:07.688980+00:00` |
| `scope` | Issue #99 retest Project Run user-statement overlay |

在**新 Run 的 Manifest planning input** 中追加两条 `USER_CONFIRMED` 记录（只追加，不静默编辑/重序列化源 Manifest）：

- `field_path=model_recipe.model_type`，`value=FINITE_CLUSTER`
- `field_path=model_recipe.target_definition.scientific_role`，`value`=评论原文

两条记录均带 `evidence_ids=[USER-CONFIRM-…]` 与等价 `evidence_refs`。叠层 planning input 规范化 SHA-256 `491f12af6fcb4d6b15fa3e7bb564461b75981e6ed0a06ade13f380411d3f7ee4`，该 SHA 与 Run 内持久化 `manifest_planning_input.json` 一致。

## 3. 真实 Planner 调用与结果

按 Comment #3 指定，直接调用两个现有 public API（无生产代码补丁）：

1. `adapt_manifest_for_scientific_planning(...)` 生成新 Run 的 fresh planning input（schema `manifest-planning-input/v1`），再叠加上述 user-statement 记录。
2. `plan_model_recipe_from_context(overlay)` → 真实 Planner 结果。
3. `plan_project_run(pipeline, run_id, manifest_planning_input=overlay, model_recipe_planner_result=planner_result, defer_model_generation=True)` → 持久化 PlanningBundle。

| 项 | 实测 |
|---|---|
| 新 Project Run | `project-b101dcad9e6b4034` |
| Planner status | `BLOCKED` |
| 原两个 gap | `MODEL_SCIENTIFIC_ROLE_MISSING`、`MODEL_FAMILY_UNRESOLVED` **均消失** |
| 新 evidence gaps | `FINITE_CLUSTER_COMPOSITION_MISSING` (`model_recipe.composition`)；4× `MODEL_CONSTRUCTION_INPUT_MISSING`（`shape`、`element`、`lattice_constant_angstrom`、`vacuum_angstrom`） |
| implementation gaps | 空 |
| Planner 结果 SHA-256 | `af7c4a9d8b2bb77a5d0ca5e8bba2715ddd0b55deeb3bc467296c59b24bcada2d` |
| Recipe 是否生成 | 是（由 Planner 生成，非手写） |
| Recipe status | `BLOCKED` |
| Recipe ID / schema | `model-recipe-9c410081c589c4fa6248` / `1.0.0` |
| Recipe `model_type` | `FINITE_CLUSTER` |
| Recipe `target_definition.scientific_role` | 与 owner 原文逐字一致 |
| Recipe `object_sha256` | `c617b2775d439dd49cd6c1608326ddf75decb6ba0fbf9abe205ae6e77d594328` |
| 读回验证 | 去掉 `planning_metadata` 后重算 body SHA = 声明值 → **PASS** |
| Recipe 文件 SHA-256 | `082f762313784a380c5cea03db412dae59e1424e0bb68f5b792b075992ad0604` |
| Bundle SHA-256 | `7fbc443fcfce2a6bf0ce7f591ce216d55537415e96bccd26a6edfef939564c1d` |
| Planning status | `BLOCKED`；`workflow_created=false`，`calculation_plan_created=false` |

注意：本 Planner 输出 Recipe `schema_version=1.0.0`，不是 v1.1.0 DAG；按实际结果如实记录，不改写实体。

ComponentPlan / LLM provider：本次直接 Planner 路径中 `component_plan_status=NOT_REQUESTED`、`semantic_provider.status=NOT_REQUESTED`，未调用、未使用合成响应。

### FINITE_CLUSTER 必需字段（真实输入是否提供）

| 字段 | 是否由真实输入提供 |
|---|---|
| `shape` | 否 |
| `element` | 否 |
| `lattice_constant_angstrom` | 否 |
| `vacuum_angstrom` | 否 |

因 `shape` 缺失，无法判定所选 shape 的专属参数（icosahedron `number_of_shells` / decahedron `p,q,r` / octahedron `length,cutoff` / wulff 五项）。**未推断、未补值**。

## 4. 剩余 evidence / implementation gaps

`plan_project_run` 的 `missing_items` 共 181 条，按 code 计数：

`UNCONFIRMED_MANIFEST_DEFINITION` 131、`CALCULATION_PLAN_FIELD_UNRESOLVED` 19、`RESOURCE_PROFILE_FIELD_MISSING` 12、`MODEL_CONSTRUCTION_INPUT_MISSING` 8、`RESEARCH_GOAL_FIELD_MISSING` 3、`EVIDENCE_REVIEW_INCOMPLETE` 2、`FINITE_CLUSTER_COMPOSITION_MISSING` 2、`RESEARCH_QUESTION_MISSING` 1、`OBSERVABLES_MISSING` 1、`TASK_FAMILY_MISSING` 1、`EXECUTION_BACKEND_UNREGISTERED` 1。implementation gaps 为空。

EVIDENCE_REVIEW 阶段仍为 `RUNNING`（与旧 Run 一致）；本次没有伪造确认以把它改成 COMPLETED。

## 5. 安全与边界

- Recipe `topology=null`、`composition=null`、`construction_steps=[]`、`electronic_state` 的 charge/multiplicity/spin 均为 null；没有 donor IDs、坐标、键连、电荷/自旋事实。
- 新 Run 目录中 `.xyz/.extxyz/.cif/.pdb` 文件数 **0**；未调用 builder、计算器、CP2K/xTB/MACE/DFT/HPC/Slurm。
- 未提交 Approval/Freeze，未合并，未改线上 PR；旧 Run 与原证据未变。
- 源 DOCX/Manifest/Profile 未改动；仅在新 Run 内追加 user-statement 证据叠层。
- 发布内容：仅本报告与脱敏 `evidence.json` + SHA-256；完整 planning input（1.7 MB）、完整 Recipe 实体与本地绝对路径保留在本地，不上传。

## 6. 结论

Owner 对 `model_type` 与 `scientific_role` 的确认已被真实 Planner 消费，两个原 gap 消除；但构成一个可执行的 FINITE_CLUSTER 仍需真实提供 `composition`、`shape`、`element`、`lattice_constant_angstrom`、`vacuum_angstrom` 及所选 shape 的专属参数。Planner 正确保持 `BLOCKED` 并产出可验证的 BLOCKED Recipe，未伪造结构。需要 owner 继续确认这些字段后再开新一轮 immutable Run。
