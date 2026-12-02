# Issue #227 重试（Issue #239 集成 HEAD，PR #240）：**官方 claim 绑定 PASS；绑定后 Evidence Review / Inventory 重建 BLOCKED（Windows 分隔符缺陷）**

**结论**：在 comment 7334474270 指定的新 pin（PR #240 `61f14677…`，取代旧 #226 pin）上重跑，本地点真实 TOML/DOCX/PDF 全链路已推进到：
真实 custody 复核 ✅ → 全新 disposable Run ✅ → 官方 Inventory ✅ → **官方 parser-backed claim 绑定成功**（revision 1，32 行）→ **第一个真实 blocker：绑定后任何重建 API 全部 fail-closed**。
根因是实现内 Windows 路径分隔符不一致（非输入写法、非 custody、非 test 绕过），已按“记录并停止”处理：未打补丁、未绕过、未提交 Owner DecisionRecord、未调用 Builder、未登记/审批 Artifact、未 Approval/Freeze、未计算。

## A. 版本与固定

| 项 | 值 |
|---|---|
| 实现 | PR #240 `integration/issue239-secondary-evidence-owner-dag-20261202` |
| exact HEAD | `61f146770140a6e85b85cc526347373d56386510`（detached worktree，clean=True） |
| #226 旧 pin | `b32dfc61…` 已确认是该 HEAD 的祖先（`pr226_is_ancestor=True`），本任务未再使用 |
| Data_analysis pin | `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`（clean=True） |
| 解释器 | `3.12.4 | packaged by Anaconda, Inc. | (main, Jun 18 2024, 15:03:56) [MSC v.1929 64 bit (AMD64)]` |

## B. 真实来源 custody（从原始文件与真实 registry 重算）

| 来源 | Artifact ID | registry 记录与原始字节一致 | 与 Issue 固定 SHA/size 一致 | custody_class / source_class |
|---|---|---|---|---|
| Owner Intake TOML | （主源） | ✅ 66650 B，`ccfeb6ccf20df750…` | ✅ | `owner_intake` |
| secondary DOCX | `ART-E438DC49CFF44C83` | ✅ 331499 B，registry 与 resolver 字节一致 | ✅ `sha_matches=True` | `original_as_received` / `literature_document` |
| secondary PDF | `ART-3B045D7D61BA4FBB` | ✅ 2435597 B，registry 与 resolver 字节一致 | ✅ `sha_matches=True` | `original_as_received` / `literature_document` |

TOML 的 `intake_source.sha256`、`size_bytes` 与真实字节逐项相符；DOCX/PDF 的 resolver 校验的 basename/size/SHA 与 registry 记录一致。

## C. 全新 disposable Run（未复用 #206/#219/上一次 #227 Run）

| 项 | 值 |
|---|---|
| Project Run | `project-733747d5bd7d4997` |
| Manifest | `5260448de0f09955e5621bfa15e46c2674ed10f4418db9111f2fd9ebe6598b17`（466082 B；与 #206/#219 同一 TOML 的确定性结果逐字节一致） |
| 绑定后 Manifest 是否变更 | `True`（未变更） |
| 绑定前 Inventory | `86824f476f2c42d0dd7dede7236da1ae8ab4883bdce81af7d4e6996f82c5c4e2` |

`target-cluster-321ffd8734`：`model_family=FINITE_CLUSTER`，`composition={'Cu': 13}`，`atom_count=13`，`parameters={}`，`status=MISSING_PARAMETERS`，`evidence_status=VERIFIED`，`blocking_reasons=['REQUIRED_BUILDER_PARAMETERS_MISSING']`。
绑定前该 target 的 `source_evidence_refs` 只有 4 条 TOML field ref，且 TOML locator 原样保留：

- `intake-field-3848c59e4486b4e3599d` — `owner_intake` — `field` `systems.Cu-20.cluster.formula@line=281`
- `intake-field-8fe8eb58a13847b42ce8` — `owner_intake` — `field` `systems.Cu-20.cluster.atom_count@line=261`
- `intake-field-abd424699ba301ddd530` — `owner_intake` — `field` `systems.Cu-20.cluster.charge@line=265`
- `intake-field-b2edd68ee9a26a857031` — `owner_intake` — `field` `systems.Cu-20.cluster.multiplicities@line=283`

## D. 官方 parser-backed claim 绑定（`bind-secondary-evidence`，exit 0）

绑定请求只包含 Artifact ID + `claim_bindings=[{target_id, field_path}]`；未传 `evidence_rows`、未编造 excerpt/locator/Evidence ID。

| 项 | 值 |
|---|---|
| status | `SECONDARY_EVIDENCE_BOUND` |
| revision | `1`（`previous_binding_sha256=None`） |
| binding_sha256 | `acf2417305f67108ccf7527a2aadef3885e0646b12fadf1ae2b6ba19302fa154` |
| CLI 返回的 binding_path | `secondary_evidence_bindings\binding_revision_0001.json`（注意：Windows 反斜杠，见 blocker） |
| 生成 Evidence 行 | `32` |
| supported_claim_count | `2` |
| missing_claim_count | `2` |
| Manifest SHA 未变 | `True` |
| legacy `docx-art-…-paragraph-17` 是否被合成/别名 | **`False`（未合成）** |

逐 claim 的 parser 真实判定（不是人工指定）：

- `systems.Cu-20.cluster.shape` ← `ART-E438DC49CFF44C83`：**SOURCE_EVIDENCE_MISSING**（TARGET_CLAIM_VALUE_UNAVAILABLE，0 行）
- `systems.Cu-20.cluster.formula` ← `ART-E438DC49CFF44C83`：**SUPPORTED**（Exact claim value and target composition were found in parser-derived locators.，25 行）
- `systems.Cu-20.cluster.shape` ← `ART-3B045D7D61BA4FBB`：**SOURCE_EVIDENCE_MISSING**（TARGET_CLAIM_VALUE_UNAVAILABLE，0 行）
- `systems.Cu-20.cluster.formula` ← `ART-3B045D7D61BA4FBB`：**SUPPORTED**（Exact claim value and target composition were found in parser-derived locators.，7 行）

- **shape claim（`…cluster.shape`）→ `TARGET_CLAIM_VALUE_UNAVAILABLE`**：本 Run Inventory 的 target `parameters` 中没有 shape 值可取，因此 parser 未臆造任何 shape 证据行，`SOURCE_EVIDENCE_MISSING` 被正确保留。这与 #239 的记录一致：DOCX 第 17 段**不**构成 Cu13/二十面体的既有支持。
- **formula claim（`…cluster.formula`）→ `SUPPORTED`**：DOCX 与 PDF 两侧都由 parser 在真实块/页里同时找到 claim 值与组成上下文。

生成的 32 行全部带真实 parser locator，且无任何正文内容被上传：

- DOCX：25 行，parser=[['pipeline.plan_compiler.docx_reader', '1.0.0']]，locator 类型=段落/表格单元格
- PDF：7 行，parser=[['PyMuPDF', '2.2']]，locator 类型=页码

（只读 lexical 探针，用于设定预期，不发布任何文档内容：DOCX 共 161 个带 locator 的块；PDF 共 58 页；同时出现 Cu13 与 icosahedron 的 PDF 页：[9, 37, 38, 39, 40]；DOCX 中同现段落：[]。）

## E. 第一个真实 blocker：绑定后重建 fail-closed（Windows 路径分隔符）

绑定成功后，官方管线在**把 revision 1 作为 Manifest overlay 应用**时立即拒绝，因此无法继续 Evidence Review → Inventory → Selection。四个后续官方命令的精确结果：

| 官方命令 | 退出码 | 结果 |
|---|---|---|
| `python -m pipeline_contracts.cli project structure-inventory project-733747d5bd7d4997` | **1** | `ValueError: secondary Evidence binding is not anchored by this Run's Lifecycle record or its revision has changed` |
| `python -m pipeline_contracts.cli project bind-secondary-evidence project-733747d5bd7d4997` | **2** | `computation-pipeline project bind-secondary-evidence: error: the following arguments are required: --binding-json, --expected-manifest-sha256, --data-analysis-source-root, --data-analysis-project-root` |
| `python -m pipeline_contracts.cli project evidence-review project-733747d5bd7d4997` | **2** | `(see evidence.json)` |
| `python -m pipeline_contracts.cli project structure-inventory project-733747d5bd7d4997` | **1** | `ValueError: secondary Evidence binding is not anchored by this Run's Lifecycle record or its revision has changed` |
| `python -m pipeline_contracts.cli project select-structures project-733747d5bd7d4997` | **1** | `ValueError: secondary Evidence binding is not anchored by this Run's Lifecycle record or its revision has changed` |

`evidence-review` 的包本身也如实记录了 blocker：`EVIDENCE_REVIEW_BUILD_FAILED` / `SOURCE_CONFLICT`，`reason=ValueError: secondary Evidence binding is not anchored by this Run's Lifecycle record or its revision has changed`。

### 根因（已用该 Run 的 Lifecycle 记录逐字段比对）

| 锚点字段 | 记录值 | 期望值 | 是否相等 |
|---|---|---|---|
| `secondary_evidence_binding_revision` | 1 | 1 | ✅ |
| `secondary_evidence_binding_sha256` | `acf2417305f67108ccf7527a2aadef3885e0646b12fadf1ae2b6ba19302fa154` | 同一 SHA | ✅ |
| `secondary_evidence_binding_path` | `secondary_evidence_bindings\binding_revision_0001.json` | `secondary_evidence_bindings/binding_revision_0001.json` | ❌ **仅分隔符不同** |

- 写入侧 `project_pipeline.py:2485`：`str(binding_path.relative_to(run_root))` 在 Windows 产生反斜杠路径；
- 比较侧 `project_pipeline.py:1869-1870`：与 POSIX 字面量 `secondary_evidence_bindings/binding_revision_%04d.json` 比较；
- 因此在 Windows 上该等值判断**永远不可能通过**（Linux 上不存在此问题）；revision 与 SHA 均正确，说明这不是陈旧/缺失链，而是纯分隔符不一致。

影响面：绑定之后，`evidence-review`、`structure-inventory`、`select-structures`（连 target-only Selection 也无法记录）全部 fail-closed；因此本 Run 的官方 candidate-bound Selection 无法达到 `SELECTED`。

## F. CandidateSet（仅进程内只读复核）

用本 Run target 的真实 TOML formula EvidenceRef 走官方 enumerator 生成的 CandidateSet：

- ID `finite-cluster-set-514bcb72f2257a96a1cc`，SHA `514bcb72f2257a96a1cc599e3e6c20803135b58bede91778255cafe51acece39`，candidate 数 3；
- `source_evidence_refs` 仅 1 条，即 target 上原样的 TOML formula ref（未被删减）；
- `shape_resolution.status=UNRESOLVED`（shape 未解析，与 D 的 `TARGET_CLAIM_VALUE_UNAVAILABLE` 一致）；
- 该 CandidateSet **未能**通过官方 Selection API 绑定（被 E 的 blocker 阻止），因此不作为任何 Selection 记录。

- candidate `finite-cluster-acbde1b1ec16076e3221` — `ase.cluster.Icosahedron` — icosahedron，atom_count=13
- candidate `finite-cluster-34040f13db8832619253` — `ase.cluster.Decahedron` — decahedron，atom_count=13
- candidate `finite-cluster-480df56eff477faff4c5` — `ase.cluster.Octahedron` — cuboctahedron，atom_count=13

## G. Planner / Owner 闸门

| 项 | 值 |
|---|---|
| planning status | `BLOCKED` |
| planner status | `BLOCKED` |
| evidence gap | `MODEL_SCIENTIFIC_ROLE_MISSING` @ `model_recipe.target_definition.scientific_role` |
| evidence gap | `MODEL_FAMILY_UNRESOLVED` @ `model_recipe.model_type` |
| owner decision | `model_recipe.target_definition.scientific_role` = `NEEDS_OWNER_DECISION` |
| owner decision | `model_recipe.model_type` = `NEEDS_OWNER_DECISION` |
| decision_records | `0` |
| model_recipe 生成 | `False` |
| workflow 创建 | `False` |

即：**只差 Owner 决策确认**（`model_recipe.model_type` 与 `model_recipe.target_definition.scientific_role` 均为 `NEEDS_OWNER_DECISION`），本任务按要求未提交任何 DecisionRecord。Owner 预选值（`FINITE_CLUSTER` / `作为孤立、未弛豫的 Cu13 二十面体团簇初始几何模型…`）不在 #227 提交，后续 tester 任务为 #229。

## H. 未执行项

- Owner DecisionRecord submission
- Builder invocation
- Artifact registration/approval
- Model approval or Freeze
- Any calculation, DFT, relaxation, HPC/SSH/SCP/Slurm/Workflow run
- Any source/config/dependency product change or PR push

## I. 最小下一步（线上）

Fix the post-binding Lifecycle anchor so the recorded binding path and the anchor comparison use one separator convention (or compare basenames), then re-run a fresh disposable Run on the exact new implementation HEAD.具体地：把绑定写入侧的相对路径与锚点比较侧统一为同一分隔符约定（例如统一转 POSIX 或只比较 basename）。该修复后，用**新的 disposable Run + 新实现 HEAD** 重跑 #227：同一 target 需同时保留 formula claim 的 DOCX/PDF parser 行与 4 条 TOML field ref，CandidateSet refs 逐字节不变，官方 candidate-bound Selection 才能达到 `SELECTED`。
