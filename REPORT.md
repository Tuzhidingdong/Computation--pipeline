# Issue #227 retry（Issue #234 实现 / PR #235）本地 Windows live acceptance 报告

**结论：#235 的 custody-backed secondary Evidence 绑定契约在真实输入上完整可执行——但绑定之后的所有重建（Evidence Review / Structure Inventory / candidate-bound Selection）在本机 Windows 上全部 fail-closed，第一个精确 gate 是 `ValueError: secondary Evidence binding is not anchored by this Run's Lifecycle record or its revision has changed`，根因是 lifecycle anchor 的路径分隔符在 Windows 上不一致（`project_pipeline.py:2485` 存反斜杠相对路径，`:1869-1870` 用正斜杠字面量比较）。Hosted CI（Linux）6/6 通过，无法暴露此缺陷。另：doc 处方的 shape claim 在本 Run 无 source-backed 取值（`TARGET_CLAIM_VALUE_UNAVAILABLE`），按设计 fail-closed、未合成历史 paragraph-17 形状 EvidenceRef。**

执行者：本机 Windows Local Agent，tester-only。未改任何源码/测试/配置/依赖/PR 分支；未 push/merge；历史 #206/#219/#227 Run 与 pinned Data_analysis workspace 只读（tamper 检查仅用一次性副本）；未提交 Owner DecisionRecord；未调用 Builder；未 Approval/Freeze；未登记 Artifact；未做 CP2K/DFT/xTB/MACE/弛豫/HPC/Workflow。

## A. 代码基线与依赖（已核对祖先与干净状态）

| 项 | 值 |
|---|---|
| worktree（脱敏） | `<TEMP>/opencode/cp227retry_wt`（detached，clean） |
| **验收实现 HEAD** | **PR #235 `a0704dcb0dafc6ae6ff154150966faf0225d5184`**（Draft/open，基于 #226 精确 head） |
| 祖先核验 | #226 `b32dfc61fbc8a558ecaf098989b65b80cc5404c6` 是 #235 head 的祖先 ✓ |
| Hosted CI（该 exact SHA） | 6/6 completed success（contract-tests、independent-validators、windows-utf8-provenance、owner-intake-to-modelrecipe、dft-profile-validation、skill-conformance） |
| Data_analysis pin | `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`（clean） |
| 解释器/依赖 | CPython 3.12.4；PyMuPDF 2.2、python-docx、ase 3.30.0、numpy 2.5.5、jsonschema 4.26.0、pymatgen；`PYTHONUTF8=1`、`PYTHONDONTWRITEBYTECODE=1` |

## B. 真实输入（全部本机重算，未照抄简写）

| 来源 | Artifact ID | registry custody | 重算 size/SHA | 结果 |
|---|---|---|---|---|
| Owner Intake TOML | —（`<OWNER_INTAKE_TOML>`） | — | 66650 B / `ccfeb6cc…bad48` | ✓ 与 #227 记录一致 |
| secondary DOCX | `ART-E438DC49CFF44C83` | `original_as_received` / `literature_document` | 331499 B / `39b9573f…6315` | ✓ registry、resolver 路径、basename、size、SHA 全一致 |
| secondary PDF | `ART-3B045D7D61BA4FBB` | 同上 | 2435597 B / `64071af2…06e` | ✓ 同上 |

未重复注册（直接使用既有 Artifact ID），未复制/上传私有文档。

## C. 真实内容 probe（只读，仅用于设定预期）

- DOCX：161 个 parser block；含 `Cu13` 的 7 个（paragraph 5/18/27/33/35/38/46 及表格单元格）；含 `icosahedron/icosahedral` 的 **0 个**。
- PDF：58 页；含 `Cu13` 的 7 页；含 `icosahedron*` 的 9 页；**两者同时出现的 5 页：9、37、38、39、40**。
- 推论：历史 `docx-art-e438dc49cff44c83-paragraph-17` 形状 EvidenceRef 不被实际 DOCX 内容支持（paragraph 17 两者都不含）——与 #234"不得未经内容核验就把 paragraph 17 登记成形状主张"一致。

## D. R1：doc 原样处方路径（shape claim）→ 正确 fail-closed

新 disposable Run `project-654fd81ea9ad4ca0`（fresh state DB；Manifest SHA 与 #206/#219 编译输出一致）。

- 官方 CLI `project bind-secondary-evidence`（claim_bindings：`target_id=target-cluster-321ffd8734`、`field_path=systems.Cu-20.cluster.shape`，DOCX+PDF 两个已注册 Artifact）：**exit 0，`SECONDARY_EVIDENCE_BOUND`，revision 1，evidence_ref_count=0**。
- 两个来源均 `SOURCE_EVIDENCE_MISSING`，reason=`TARGET_CLAIM_VALUE_UNAVAILABLE`：本 Run Inventory target 的 `parameters={}`、TOML 无 shape 字段 → 无 source-backed claim 取值，API 拒绝编造，**未生成任何 EvidenceRef，未合成/别名历史 paragraph-17 ID**。
- 绑定后 `manifest.json` 字节与 SHA 不变 ✓。
- 按验收标准：未创建 CandidateSet、未记录 Selection（正确 fail-closed，非可绕过的测试失败）。
- Planner（只读）：BLOCKED，两条 `NEEDS_OWNER_DECISION`（`model_recipe.model_type`，allowed_values 含 `FINITE_CLUSTER`；`model_recipe.target_definition.scientific_role`）；`decision_records=0`。

## E. R2：同一官方 API + 真实 composition claim（Cu13）→ 绑定成功，重建被 Windows 缺陷阻断

第二个 fresh disposable Run `project-07b5d3913a444c16`（同一 fresh state DB）。

- 绑定（`field_path=systems.Cu-20.cluster.formula`，DOCX+PDF）：**exit 0，`SECONDARY_EVIDENCE_BOUND`，revision 1，`evidence_ref_count=32`，claim `SUPPORTED`**。生成的 Evidence row 使用**真实 parser locator**（DOCX paragraph/table-cell：如 paragraph 5、table 2 row1 col1、table 3 row6 col2/col3 等；PDF page locator），带 parser id/version、support_status、excerpt 摘要 SHA；**未合成历史 paragraph-17 ID**（`legacy_shape_id_synthesized=false`）。绑定前重验 registry 记录与真实字节（basename/size/SHA）。
- 绑定后 `manifest.json` 字节/SHA 不变 ✓；rows 只存在于 append-only `secondary_evidence_bindings/binding_revision_0001.json` 与内存 overlay。
- **绑定后重建全部 fail-closed**（第一个真实 blocker）：
  - `project evidence-review`：exit 2，`EVIDENCE_REVIEW_BUILD_FAILED`，diagnostic 即本 blocker 错误；未写 package。
  - `project structure-inventory`：invocation 报同一错误；**Inventory SHA 前后相同（`334b11c9…50bb`），target 未保留 32 条生成 ref**（仍只有 4 条 TOML ref）。
  - `project select-structures`（candidate-bound）：exit 1，同一错误（在 `select_structure_targets → build_structure_inventory` 内抛出）。
- Planner（只读，仍在绑定后运行）：BLOCKED，同上两条 `NEEDS_OWNER_DECISION`。

## F. 第一个真实 blocker：Windows lifecycle-anchor 路径分隔符缺陷

`pipeline_contracts/project_pipeline.py`：

- `:2485` 绑定写入 `str(binding_path.relative_to(run_root))` → Windows 下为 `secondary_evidence_bindings\binding_revision_0001.json`（反斜杠，bond result JSON 亦为反斜杠）。
- `:1869-1870` 校验使用正斜杠字面量 `secondary_evidence_bindings/binding_revision_0001.json` → **永不相等**。
- 实测复现（T8）：两字符串 `equal=false`。影响：绑定 revision 1 之后，Evidence Review / Structure Inventory / Selection 全部 fail-closed；第二 revision（append-only）无法提交；Inventory 永不保留生成 ref。
- **Hosted CI 盲区**：该 exact SHA 在 Linux runner 6/6 通过；本机仓库合成测试直接暴露（见 G）。

## G. 本机合成测试对比（#235 head vs #226 base，同机同 venv）

| 树 | 结果 |
|---|---|
| #235 head `a0704dcb` | `tests/scientific_planning`：**405 passed / 9 failed** / 5 skipped / 28 subtests |
| #226 base `b32dfc61` | 同目录：**399 passed / 8 failed** / 5 skipped |

- #234 相对 base **新增 1 个 Windows 失败**：`test_structure_inventory.py::test_owner_intake_claim_binding_generates_hash_chained_docx_pdf_rows_and_selects_only_supported_target`（正是 anchor 缺陷）。
- 共有失败 `test_project_run_secondary_docx_pdf_binding_flows_to_inventory_and_candidate_selection`：base 即已失败（`KeyError: 'package'`），head 改为 anchor 错误。
- 其余 7 个失败两树完全一致（环境性，与本任务无关）：lattice/COD cache ×4、Issue 170 construction-step DAG ×1、PDB/SDF fixture ×2。

## H. Tamper / 负向检查（仅一次性副本，原件未写）

| 检查 | exit | 结果 |
|---|---|---|
| T1 改动 revision 文件 1 字节 | 1 | `secondary Evidence binding revision SHA-256 verification failed`（哈希链有效） |
| T1b 还原后重建 | 1 | anchor 错误（同上缺陷） |
| T2 重复 source identity | 1 | 被 anchor 错误先拦（Windows 上无法到达重复性校验） |
| T3 错误 `expected_manifest_sha256` | 1 | `expected_manifest_sha256 does not match the exact retained Project Run Manifest bytes`（该校验先于 anchor） |
| T4 伪造 target_id | 1 | 被 anchor 错误先拦 |
| T5 追加新 source_id（revision 2） | 1 | 被 anchor 错误先拦 |
| T6 未注册 Artifact ID | 1 | 被 anchor 错误先拦 |
| T7 篡改副本 DOCX 字节（vs registry） | 1 | 被 anchor 错误先拦 |

副本原 Run 的 `binding_revision_0001.json` SHA 在所有检查后不变 ✓。

## I. 命令与 exit code（本机）

```
set PYTHONUTF8=1
set PYTHONDONTWRITEBYTECODE=1     # 防止 pinned checkout 因 __pycache__ 被判脏
cd <TEMP>/opencode/cp227retry_wt
<WORKSPACE>/outputs/cp_issue227retry_20261202/venv/Scripts/python.exe <WORKSPACE>/outputs/cp_issue227retry_20261202/run_acceptance.py     # exit 0
<WORKSPACE>/outputs/cp_issue227retry_20261202/venv/Scripts/python.exe <WORKSPACE>/outputs/cp_issue227retry_20261202/run_tamper.py         # exit 0
<WORKSPACE>/outputs/cp_issue227retry_20261202/venv/Scripts/python.exe -m pytest tests/scientific_planning -q          # exit 1（405 passed/9 failed）
```

官方入口均经 CLI 实跑：`project structure-inventory` / `project bind-secondary-evidence`（`--binding-json`、`--expected-manifest-sha256`、`--data-analysis-source-root`、`--data-analysis-project-root`）/ `project evidence-review` / `project select-structures`（`--confirm-selection`、candidate-set 参数）。结构化结果：`outputs/*.json`（未上传）。

## K. 集成 HEAD（PR #240 / Issue #239，`61f146770140a6e85b85cc526347373d56386510`）追加核验

#239 的 Draft PR #240 把 #226 新头 `8e550136`（含 #236 append-only secondary rows）、#235 `a0704dcb`、#233 `543be8b9` 以两个真实 merge commit 集成（`122cbaf`、`1b4c5ea`），final HEAD `61f1467`；三源 SHA 均已本地核验为祖先。线上记录该 HEAD 的 Hosted CI 12/12、全仓 pytest 879 passed / 19 skipped（Linux runner）。本机 Windows 复跑：

- `tests/scientific_planning`：**449 passed / 12 failed** / 5 skipped / 28 subtests。
- **anchor 缺陷未修复**：`test_owner_intake_claim_binding_generates_hash_chained_docx_pdf_rows_and_selects_only_supported_target` 仍报同一 `ValueError: secondary Evidence binding is not anchored…`；`test_project_run_secondary_docx_pdf_binding_flows…` 同样仍失败（base 即已失败，`KeyError: 'package'`）。
- **新增 3 个失败**（#233 集成引入）：`test_modelrecipe_finite_cluster_integration.py` 的 3 个 Builder/Validator 用例 → `BUILDER_DAG_FAILED`，根因是 `construction_step_orchestrator.py:333` 要求 provider descriptor 声明当前平台，而 FINITE_CLUSTER typed Builder descriptor（`adapters.py:503`，platforms 在 `:542`）与其独立 validator descriptor（`adapters.py:556`，platforms 在 `:590`）都只声明 `platforms=["linux"]` → win32 上 fail-closed（本机 ASE 实际可运行，早前本地 Builder/Validator 任务已证明）。
- **live 确认**（integration HEAD，fresh disposable Run `project-e80c55aa461c4dab`）：`bind-secondary-evidence` **exit 0、`SECONDARY_EVIDENCE_BOUND`、revision 1、evidence_ref_count=32、generated_evidence_row_count=32、supported_claim_count=2、no_builder_invoked=true、no_artifact_registered=true**，绑定后 manifest 字节不变；随后 `evidence-review` exit 2、`structure-inventory` exit 1，同一 anchor 错误（`project_pipeline.py:1872`）。

**结论：绑定生产者（#235/#236）在 Windows 上工作正常；但 post-binding 重建门与 typed Builder/Validator 平台声明在集成 HEAD 上仍对 Windows fail-closed。Hosted CI 的 12/12 不能代表本机验收。**

## L. 最小下一步（线上，按依赖）

1. **修 anchor 路径比较**（最小解锁点）：`:2485` 存 `relative_to(run_root).as_posix()`（或比较时归一化分隔符），并加一个 Windows 回归测试：绑定 revision 后锚点往返相等。
2. 同一改动中：要么在 FINITE_CLUSTER typed Builder/validator descriptor 声明 win32（adapters.py:542/590，附已验证 Windows scope），要么在验收契约中明确这些 operation 为 Linux-only（ASE 本身在本机可运行，已有本地 Builder/Validator 实跑证明）。
3. 修复后重跑本验收：绑定后 Evidence Review + Structure Inventory 必须让 Cu13 target 保留生成 ref；随后官方 candidate-bound Selection 达到 `SELECTED`；再到 Planner Owner 门。
4. **shape claim 路径决策**：要么把 source-backed shape 值以 custody 可验证方式送入 Run Inventory（owner-intake field 或 profile），要么改换 claim 范围。若提供 shape 值：真实内容 probe 显示只有 PDF（9/37–40 页）icosahedron 与 Cu13 共现，DOCX 不含；per-source 支持必须保持逐来源，不得全局挂页面/段落。
5. 同 PR 内顺带修 base 即存在的 Windows 失败 `test_project_run_secondary_docx_pdf_binding_flows_to_inventory_and_candidate_selection`（`KeyError: 'package'`）。
6. 两条 Owner 决定只能走官方 Owner DecisionRecord 路径提交。
