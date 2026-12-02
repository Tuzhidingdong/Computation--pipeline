# Issue #227 retry on PR #244 (Windows lifecycle anchor + parser-backed Evidence) — live acceptance

**结论：真实输入/真实 custody/官方 parser-backed claim_bindings 完整贯通，并在本机 Windows 上完成了链路：绑定 → 绑定 anchor round-trip → Evidence Review / Structure Inventory 重建 → 官方 candidate-bound Selection `SELECTED` → Planner Owner gate。shape 证据边界保持 `SOURCE_EVIDENCE_MISSING`，未制造或别名任何形状证据。**

执行者：本机 Windows Local Agent，tester-only。未改任何源码/测试/配置/依赖/BAT；未 push/merge 产品分支；未提交 Owner DecisionRecord；未调用 Builder；未生产结构；未 Approval/Freeze/登记 Artifact；未 CP2K/DFT/xTB/MACE/弛豫/HPC/Workflow。历史 #206/#219/之前 #227 Run 及 PR #240/#244 源分支未改动。

## A. 代码基线与环境

| 项 | 值 |
|---|---|
| worktree（脱敏） | `<TEMP>/opencode/cp244_wt`（detached，clean） |
| exact HEAD | `1243b8cd78e6212155e88337fa564c97d742ca5e`（与固定值一致） |
| 分支 | `fix/issue243-windows-lifecycle-platform-20261202`（PR #244，Draft/open，未 merge） |
| 祖先 | #226 当前头 `8e550136…` 是该 HEAD 的祖先 ✓ |
| Data_analysis checkout | `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`（clean） |
| 解释器/依赖 | CPython 3.12.4；PyMuPDF 2.2、python-docx、ase 3.30.0、numpy 2.5.5、jsonschema 4.26.0、pymatgen |
| 编码 | `PYTHONUTF8=1`、`PYTHONDONTWRITEBYTECODE=1`（GBK 与 pinned checkout 脏写防护） |

## B. 真实输入（全部本机重算，未照抄简写）

| 来源 | 实测 size / SHA-256 | 结果 |
|---|---|---|
| Owner Intake TOML | 66650 B / `ccfeb6cc…bad48` | ✓ 与钉扎值一致 |
| secondary DOCX `ART-E438DC49CFF44C83` | 331499 B / `39b9573f…6315` | ✓ registry custody、resolver 路径、basename、size、SHA 全一致 |
| secondary PDF `ART-3B045D7D61BA4FBB` | 2435597 B / `64071af2…06e` | ✓ 同上 |

集成 `build_data_analysis_integration` @ pin `1edf2d28…`：`AVAILABLE`。未重复注册，未复制私有文档。

## C. FRESH disposable Run

- 新 Run：`project-4732a6fd01114f09`（fresh state DB，未复用任何历史 Run）
- 状态：`RUNNING`；`DOCX_INGEST=COMPLETED`、`PLAN_COMPILE=COMPLETED`
- Manifest 文件 SHA：`5260448de0f09955e5621bfa15e46c2674ed10f4418db9111f2fd9ebe6598b17`（与确定性编译输出一致）
- 复制进 Run 的 TOML 字节 SHA：`ccfeb6cc…bad48`（与原件一致）

## D. 官方 parser-backed claim_bindings 绑定（DOCX + PDF）

命令：`project bind-secondary-evidence $RunId --binding-json … --expected-manifest-sha256 … --data-analysis-source-root … --data-analysis-project-root …`

| 结果 | 值 |
|---|---|
| exit code | 0 |
| status | `SECONDARY_EVIDENCE_BOUND` |
| binding revision | 1 |
| binding SHA-256 | `80b17a7ab7f6735ec2065f2fbbbe6f9a2f8123b4ce6d1da781b3bdfb4f7b8d78` |
| evidence ref count | 32 |
| generated evidence rows | 32（所有 row 均来自真实 parser locator + parser id/version + excerpt 摘要 SHA） |
| manifest 字节/SHA | 绑定后不变 ✓ |
| TOML 字节/SHA | 不变 ✓ |
| no_builder_invoked / no_artifact_registered | true / true |

逐来源 target/claim 绑定（官方 parser 判定，未人工造证）：
- DOCX `systems.Cu-20.cluster.formula` → `SUPPORTED`（期望值 `Cu13`，真实 paragraph/table-cell locator）
- PDF `systems.Cu-20.cluster.formula` → `SUPPORTED`（真实 page locator；5 页共现 Cu13 与 icosahedron，但 per-source 支持保持逐来源，不全局挂页）
- DOCX `systems.Cu-20.cluster.shape` → `SOURCE_EVIDENCE_MISSING` / `TARGET_CLAIM_VALUE_UNAVAILABLE`
- PDF `systems.Cu-20.cluster.shape` → `SOURCE_EVIDENCE_MISSING` / `TARGET_CLAIM_VALUE_UNAVAILABLE`

历史 `docx-art-e438dc49cff44c83-paragraph-17`：**未合成、未别名**；该段不含 Cu13/icosahedron（前探针已证实），按 Issue #243 禁止制造/别名形状证据，结果保持原样。

## E. 绑定 anchor 在 Windows 上 round-trip（原缺陷已修复）

- `project evidence-review`：exit 2（无 `ValueError: secondary Evidence binding is not anchored…` 诊断）
- `project structure-inventory`：exit 0（重建成功；#240/`61f1467` 上同命令曾 exit 1）
- 绑定 revision/SHA 链有效（`binding_revision_0001.json`，`previous_binding_sha256=null`，`binding_sha256` 与正文 canonical 摘要一致）

## F. 绑定后 Structure Inventory（同一 Run 目标保留生成行）

| 项 | 实测 |
|---|---|
| target | `target-cluster-321ffd8734`（FINITE_CLUSTER，composition Cu13，13 atoms） |
| target status | `MISSING_SOURCE_EVIDENCE`（因 shape 缺失；构建参数缺失） |
| evidence_status | `NOT_VERIFIED` |
| 保留的 source_evidence_ids | 4 条 TOML intake-field ref + 32 条 parser-backed 生成 ref |
| source_records | 包含 2 条 `secondary_document_claim`（DOCX / PDF，artifact_sha256 一致） |
| secondary_document_claim_bindings | formula `SUPPORTED` ×2；shape `SOURCE_EVIDENCE_MISSING` ×2 |
| source_evidence_missing_claims | shape 条目（`TARGET_CLAIM_VALUE_UNAVAILABLE`） |
| Inventory SHA-256 | `dfcad8ef3a944b78528c064f8b22925bd389e5a47c558b597e0b38aca30982e5` |

## G. 官方 CandidateSet + candidate-bound Selection

- CandidateSet：`finite-cluster-set-514bcb72f2257a96a1cc`（SHA `514bcb72f2257a96a1cc599e3e6c20803135b58bede91778255cafe51acece39`）
- 状态：`CANDIDATES_READY_SHAPE_UNRESOLVED`（shape 未解析，不影响 composition 候选）
- 候选：icosahedron `finite-cluster-acbde1b1ec16076e3221`（13 atoms）、decahedron、cuboctahedron（各 13 atoms）
- CandidateSet `source_evidence_refs`：**仅** TOML formula ref（`intake-field-3848c59e…`）；**无** shape ref（无 support，不造假）
- Selection：`project select-structures --mode specified … --confirm-selection`，**exit 0**
- 结果：`candidate_selection_status = SELECTED`；`selected_candidate_id = finite-cluster-acbde1b1ec16076e3221`；candidate-set SHA 一致；scientific approval 未授予

## H. Planner 读取（仅因 Selection 到达 SELECTED）

- `prepare_manifest_model_planning(...)`：`planner_status = BLOCKED`，`status = BLOCKED`
- `decision_records = 0`，`model_recipe_present = false`，`workflow_created = false`
- `owner_decision_requirements`（精确两项，等待 Owner，未提交）：
  1. `model_recipe.target_definition.scientific_role` = `NEEDS_OWNER_DECISION`
  2. `model_recipe.model_type` = `NEEDS_OWNER_DECISION`（allowed_values 含 `FINITE_CLUSTER`）

## I. 命令与 exit code（本机）

```
set PYTHONUTF8=1
set PYTHONDONTWRITEBYTECODE=1
cd <TEMP>/opencode/cp244_wt
<WORKSPACE>/outputs/cp_issue227retry2_20261202/venv/Scripts/python.exe <WORKSPACE>/outputs/cp_issue227retry2_20261202/run_acceptance244.py   # exit 0
```
官方入口均经 CLI 实跑：`project structure-inventory` / `project bind-secondary-evidence` / `project evidence-review` / `project structure-inventory` / `project select-structures`（`--confirm-selection`）。结构化结果：`outputs/report_raw.json`（未上传）。

## J. 未触发的禁止性副作用

无 Owner DecisionRecord；无 Builder/结构生成；无 Artifact 注册/模型 Approval/Freeze；无 CP2K/DFT/xTB/MACE/弛豫/HPC/Workflow；无代码/测试/配置/依赖/BAT 改动；无产品提交或 push；历史 Run 和源分支未动；未上传私有 TOML/DOCX/PDF 内容、摘录、坐标、凭据、原始日志、工作站路径。

## K. 最小下一步（线上，按依赖）

1. 通过官方 Owner DecisionRecord 路径提交两项 Owner 决策（`model_type=FINITE_CLUSTER`；`scientific_role` 由 Owner 指定），此处不代替 Owner。
2. 决策后，同一 fresh Run `project-4732a6fd01114f09` 可进入 Issue #239 的 Builder/Validator  leg（typed Cu13 icosahedron 路径）。
3. 若后续以 custody-verified 方式向 Run Inventory 补入 source-backed shape 值，再重跑 shape support；在此之前保持 `SOURCE_EVIDENCE_MISSING`。
