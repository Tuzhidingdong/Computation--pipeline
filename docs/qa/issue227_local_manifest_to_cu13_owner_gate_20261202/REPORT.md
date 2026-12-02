# Issue #227 本地真实验收：Manifest → DOCX/PDF Evidence binding → Candidate Selection → Planner

**结论：`BLOCKED` —— 第一个真实 blocker 位于 PR #226 正式 secondary-evidence binding。**

本任务为 LOCAL / P0 / tester-only。未修改任何源码、配置或依赖；未创建产品 PR；未向 #220/#226/#218/#219/#206/#225/main 推送；未绕过运行时检查；未提交 Owner DecisionRecord；未调用 Builder；未登记 Artifact；未做 Approval/Freeze；未做任何计算。

| 检查项 | 结果 |
| --- | --- |
| 固定代码版本 / 祖先关系 | **PASS**（PR #226 exact HEAD，worktree detached 且 clean） |
| 真实 TOML / DOCX / PDF 字节与 SHA | **PASS** |
| 官方 Data_analysis resolver / custody | **PASS** |
| 全新 disposable Run / Manifest | **PASS** |
| 官方 Structure Inventory（含 Cu13 target） | **PASS**（`INVENTORY_READY`，12 targets） |
| 官方 secondary DOCX/PDF binding | **BLOCKED**（Python API 与 CLI 同一 fail-closed 错误） |
| Evidence Review / candidate-bound Selection / Planner | 未执行（按要求在第一个 blocker 停止） |

---

## 1. 固定版本与环境

| 项目 | 精确值 |
| --- | --- |
| PR #226（执行版本） | `b32dfc61fbc8a558ecaf098989b65b80cc5404c6` |
| PR #220（#226 base） | `3d307cc25afe48454d369dca987c592aac906e4c` |
| 祖先校验 | `git merge-base --is-ancestor 3d307cc2… b32dfc61…` → **true** |
| 执行 worktree | detached at #226 HEAD，`git status --porcelain` 为空 |
| 数据侧 pin（Data_analysis） | `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`，独立 clean worktree |
| Python | CPython 3.12.4（Anaconda，MSC v.1929 64-bit） |
| 依赖 | ase 3.30.0 / pymatgen 2026.10.24 / jsonschema 4.26.0 / numpy 2.5.5 |

所有 SHA、大小、URI、basename 与 custody 均在执行时从本机原始文件与真实 Data_analysis registry 重新计算；Issue 中的缩写 SHA 仅作定位。

## 2. 真实来源与官方 custody

主来源为 Owner Intake TOML；DOCX 与 PDF 是独立 source identity，不与 TOML 混同 SHA/locator。

| 角色 | Artifact ID | 大小 (bytes) | SHA-256 | custody_class / source_class | 官方 resolver 复核 |
| --- | --- | --- | --- | --- | --- |
| Owner Intake TOML（主来源） | — | 66650 | `ccfeb6ccf20df750b4a5b7c5ab735ecf6f8de7623947544eca2e137bdbfbad48` | — | Run 保留副本字节一致 |
| Frozen Rev1 DOCX（secondary） | `ART-E438DC49CFF44C83` | 331499 | `39b9573f7c4a0e7acb5310546b8422fdad2059cbe14b1b8174ce46c1c0386315` | `original_as_received` / `literature_document` | basename、size、SHA 与 registry record 一致 |
| 文献 PDF（secondary） | `ART-3B045D7D61BA4FBB` | 2435597 | `64071af2b1e46cb0705f29a53ae29768e018993b10039a119a732118e78da06e` | `original_as_received` / `literature_document` | basename、size、SHA 与 registry record 一致 |

- 官方入口：`pipeline_contracts.integrations.data_analysis.build_data_analysis_integration(...)` 暴露的 `read_artifact_record` + `resolve_artifact_path`。
- resolver 返回路径必须位于 Data_analysis project root 内、与 `stored_relative_path` 完全对应；两项均通过。
- 未把 registry record 或文档内容写入任何 Run Manifest；binding 只保存 Artifact 元数据快照与 SHA 链。

## 3. 全新 disposable Run

| 项目 | 值 |
| --- | --- |
| Project Run ID | `project-77a9d7e3a2ed44e1` |
| Run 状态 | `RUNNING` |
| Manifest 大小 | 466082 bytes |
| Manifest SHA-256 | `5260448de0f09955e5621bfa15e46c2674ed10f4418db9111f2fd9ebe6598b17` |
| Manifest Evidence 行数 | 70（全部 `intake-field-*`，`source_type=owner_intake`） |
| Manifest `evidence_sources` | **不存在** |
| DOCX_INGEST / PLAN_COMPILE | `COMPLETED` / `COMPLETED` |
| EVIDENCE_REVIEW | `RUNNING`（编译完成后由官方流程置位） |

说明：同一不可变 TOML 字节的 v4.1 编译是确定性的，因此本 Run 的 Manifest 文件与 #206 / #219 历史 Run 的 Manifest 逐字节一致（同 SHA）。这是预期行为；本 Run 使用独立 Run ID 与独立 run root，仅对 #206 / #219 的 Manifest 做了只读 SHA 比对，未修改其任何状态，也未覆盖任何历史。

## 4. 绑定前官方 Inventory

官方 `build_structure_inventory` 结果：

| 项目 | 值 |
| --- | --- |
| 状态 | `INVENTORY_READY` |
| `inventory_sha256` | `2e7d322e9ef1e8208b09b09e889e1f842d49ac66956cc17f3daa8263bc3628c7` |
| target 总数 | 12 |
| FINITE_CLUSTER target | 唯一：`target-cluster-321ffd8734` |
| Inventory revision 0001 JSON SHA | `ee5c661c3568393b565402ed4273d78a450f706a5a8fecd1362340e78daa3568` |
| Task-1 input revision 0001 SHA | `2e6f27bcf4843e55a6cc0ae80c5d6b4a3b385834cf57413df4d2489b052d6c73` |

Cu13 target 的 `source_evidence_refs`（绑定前）：

| Evidence ID | source_type | locator |
| --- | --- | --- |
| `intake-field-3848c59e4486b4e3599d` | `owner_intake` | `field: systems.Cu-20.cluster.formula@line=281` |
| `intake-field-8fe8eb58a13847b42ce8` | `owner_intake` | `field: systems.Cu-20.cluster.atom_count@line=261` |
| `intake-field-abd424699ba301ddd530` | `owner_intake` | `field: systems.Cu-20.cluster.charge@line=265` |
| `intake-field-b2edd68ee9a26a857031` | `owner_intake` | `field: systems.Cu-20.cluster.multiplicities@line=283` |

**TOML 字段 locator 保留原样（PASS）**；四条 ref 的 `source_sha256` 均为 TOML 的 `ccfeb6cc…bad48`。
**DOCX paragraph / PDF page locator 不存在**：本 Run Manifest 没有任何 secondary Evidence 行，因此 target 上没有可保留的 DOCX/PDF ref。

## 5. 第一个真实 blocker：官方 secondary-evidence binding

### 5.1 精确 API

- Python：`ProjectPipeline.bind_secondary_evidence_sources(run_id, sources, expected_manifest_sha256=…, data_analysis_api=…, data_analysis_project_root=…)`
- CLI：`python -m pipeline_contracts.cli project bind-secondary-evidence <RUN_ID> --state-db … --output-root … --binding-json … --expected-manifest-sha256 … --data-analysis-source-root … --data-analysis-project-root …`
- 检查点：`pipeline_contracts/project_pipeline.py:2054-2058`

### 5.2 输入对象（原样）

```json
{
  "sources": [
    {
      "source_id": "frozen-plan-docx",
      "source_type": "document",
      "artifact_id": "ART-E438DC49CFF44C83",
      "evidence_ids": ["docx-art-e438dc49cff44c83-paragraph-17"]
    },
    {
      "source_id": "literature-pdf",
      "source_type": "document",
      "artifact_id": "ART-3B045D7D61BA4FBB",
      "evidence_ids": ["pdf-art-3b045d7d61ba4fbb-page-38"]
    }
  ]
}
```

`expected_manifest_sha256` = `5260448de0f09955e5621bfa15e46c2674ed10f4418db9111f2fd9ebe6598b17`。

### 5.3 结果（Python API 与 CLI 完全一致，fail-closed）

```text
ValueError: secondary binding evidence_id 'docx-art-e438dc49cff44c83-paragraph-17'
must resolve to exactly one row in this Run's Manifest
```

- Python API：抛出上述 `ValueError`，位置 `project_pipeline.py:2056`。
- CLI：`exit code 1`，traceback 终止于 `pipeline_contracts/cli.py:119` → `project_pipeline.py:2056`，错误文本相同。
- 失败发生在任何写入之前：Run 根目录下**没有** `secondary_evidence_bindings/`，没有新增 selection 文件；Manifest 文件 SHA 未变。

### 5.4 直接原因

PR #226 的 binding 只接受“**已经存在于该 Run 保留 Manifest 中、且恰好唯一**”的 `evidence_id`，然后为这些既有行注入 custody 校验过的 `source_id / source_type / source_sha256 / source_uri`。本 Run 的 Manifest 只有 70 条 `intake-field-*` 行，其中不存在 `docx-art-e438dc49cff44c83-paragraph-17`，也不存在任何 PDF page 行。

## 6. 排除替代路径（诊断，均 fail-closed）

为确认这不是输入写法问题，执行了以下只读/失败即停的探针：

| # | 探针 | 结果 |
| --- | --- | --- |
| 1 | 同时绑定 DOCX + PDF 的 artifact-scoped Evidence ID | 同一 `ValueError`（DOCX ID 先失败） |
| 2 | 仅绑定 DOCX 的 artifact-scoped Evidence ID | 同一 `ValueError` |
| 3 | 把 DOCX Artifact 绑定到已存在的 TOML 行 `intake-field-3848c59e4486b4e3599d` | `ValueError: Manifest Evidence 'intake-field-3848c59e4486b4e3599d' conflicts with its custody-verified Artifact binding`（正确拒绝把 TOML 行改标为 DOCX 证据） |
| 4 | 官方 v4.1 DOCX 编译（同一真实 DOCX） | 161 条 Evidence，ID 形如 `docx-block-000001…`；paragraph 17 → `docx-block-000061`（locator `part=word/document.xml, paragraph=17`）；**没有** `docx-art-*` ID，**没有** `evidence_sources` |
| 5 | 官方 v4.1 Intake 编译表面 | intake catalog 190 个字段，无任何 evidence 字段；真实 TOML 无 `evidence_sources` 表；两条 `decision_records` 的 `evidence_refs` 均为 `[]` |
| 6 | pinned tree 内 `docx-art-<artifact>-paragraph-<n>` ID 约定 | 无生产者；该 ID 仅存在于历史 #206 CandidateSet 输入（由 `source_evidence_refs` 直接携带） |

结论：**PR #226 提供了 binding 机制，但在 pinned tree 中缺少它所依赖的“owner-intake Manifest secondary Evidence 行”的官方生产者。** 唯一能产出正确 DOCX paragraph locator 的官方编译器（v4.1 DOCX compiler）产出的是 `docx-block-000061` 这一不同 ID，且其 Run 的 `source_type=document`，binding API 明确只接受 owner-intake Run（`project_pipeline.py:1944-1945`）。

因此 `docx-art-e438dc49cff44c83-paragraph-17` 无法被本 Run 的 Inventory target 保留，正式 candidate-bound Selection 无法达到 `SELECTED`。

## 7. CandidateSet 独立复核（只读）

| 项目 | 值 |
| --- | --- |
| CandidateSet | `finite-cluster-set-4861501e1718c42d3adc` |
| 声明 SHA | `4861501e1718c42d3adc94991ceeea54a6276fb15a49e5cf8b5f917869301be6` |
| 按官方 fingerprint 规则重算 SHA | `4861501e1718c42d3adc94991ceeea54a6276fb15a49e5cf8b5f917869301be6`（一致） |
| 官方 `validate_finite_cluster_candidate_set` | **PASS** |
| Candidate | `finite-cluster-acbde1b1ec16076e3221` |
| Candidate SHA | `acbde1b1ec16076e32215599afe86ae201649f32ef3b810385db4c58206c8e23` |
| Candidate 成员匹配数 | 1 |
| 候选输入文件 SHA | `7a0b3e1c331c1a5137d5892806d9214d61cb9aac8197070dbc95da0e3adf0dda` |

CandidateSet 要求的两个 EvidenceRef：

| Evidence ID | source_type | source_sha256 | locator |
| --- | --- | --- | --- |
| `docx-art-e438dc49cff44c83-paragraph-17` | `document` | `39b9573f…6315` | `paragraph: word/document.xml#paragraph=17` |
| `intake-field-3848c59e4486b4e3599d` | `owner_intake` | `ccfeb6cc…bad48` | `field: systems.Cu-20.cluster.formula@line=281` |

第一行即本 Run 无法提供的那一条；第二行已在绑定前 Inventory target 上原样保留。

## 8. 未执行阶段与副作用声明

按要求在第一个真实 blocker 处停止，**没有**在验收 Run 上继续执行 Evidence Review、candidate-bound Selection 或 Planner：

- 未重建 Evidence Review package（Run 保持在 `EVIDENCE_REVIEW=RUNNING` 的干净续跑点）。
- 未调用 `select_structure_targets`；Run 中不存在 selection 文件。
- 未调用 Planner；不存在 ModelRecipe / Owner decision requirement 产物。
- 未提交任何 Owner DecisionRecord；未调用 Builder；未生成新结构；未登记 Artifact；未 Approval/Freeze；未执行任何计算或 HPC。

| 副作用 | 是否发生 |
| --- | --- |
| Builder invoked | 否 |
| structure regenerated | 否 |
| artifact registered | 否 |
| owner decision submitted | 否 |
| decision record created | 否 |
| approval / freeze | 否 |
| calculation / HPC | 否 |
| #206 / #219 Run 修改 | 否 |

最终 stage 状态：`DOCX_INGEST=COMPLETED`、`PLAN_COMPILE=COMPLETED`、`EVIDENCE_REVIEW=RUNNING`，`MODEL_*`、`CALCULATION_PLAN`、`WORKFLOW_EXECUTION`、`RESULT_DELIVERY` 全部 `PENDING`。

## 9. 最小下一步（线上实现侧）

1. 在 owner-intake Run 上提供官方 secondary-source Evidence 行生产者：要么由 binding API 依据 custody 校验过的 Artifact + 声明的 locator 派生并 append-only 记录 Evidence 行，要么由官方 mixed-source 编译入口把 DOCX paragraph / PDF page 行合并进 Run 的 Manifest overlay；两者都必须保持 TOML 原始字节与 SHA 不变。
2. 重跑 #227 时，同一 Cu13 target 必须同时保留 `docx-art-e438dc49cff44c83-paragraph-17`（paragraph locator）与 `intake-field-3848c59e4486b4e3599d`（field locator），且 refs 逐字节不变。
3. 不得削弱 custody / 同 Run / 同 target / 同 CandidateSet 的等值检查，也不得把无关 PDF 全局挂到 Cu13 target。

## 10. 本地复现入口（脚本名；日志与原始数据未上传）

| 脚本 | 作用 | 结果 |
| --- | --- | --- |
| `run_issue227.py` | 版本/来源/custody/Run/Inventory/binding 主流程 | 停在 binding，`BLOCKED` |
| `probe_binding.py` | Python API + CLI + 替代绑定探针 | 全部 fail-closed |
| `probe_manifest_surface.py` | DOCX/Intake 编译 Evidence 表面 | 见 §6 |
| `probe_docx_paragraph17.py` | 真实 DOCX paragraph 17 的官方 Evidence 行 | `docx-block-000061` |
| `probe_candidate_set.py` | CandidateSet 官方校验与 SHA 重算 | PASS / 一致 |
| `probe_run_artifacts.py` | Run 产物 SHA、binding/selection 目录存在性 | 无 binding、无 selection |

本报告未包含 TOML/DOCX/PDF 内容、结构坐标、原始日志、凭据或本机绝对路径。
