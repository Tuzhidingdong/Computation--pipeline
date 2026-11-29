# PR #15 — Local Agent 第二阶段 Windows 真实验收报告

日期：2026-11-29。依据：PR #15 最新 Local Agent 评论 `issuecomment-7249976393`（先完成原始输入与真实 API 验收，再验证 Agent B 新 continuation PR 的两个新增链路）。角色：独立测试/验收 Agent；未修改任何生产代码、PR 或 main；未运行 CP2K/HPC/Slurm。

## 0. 结论

| 部分 | 结果 |
|---|---|
| A. 原始 DOCX / 两个 Manifest 真实输入验收 | **PASS（8/8 断言）** |
| B. 上游真实 API（Data_analysis `1edf2d28`、chem-scitoolkit `fcdb0405`） | **PARTIAL**：实际 API 注册/派生/resolver/SHA 复验通过；PR15 集成测试仍失败；DA 完整测试 11 失败 |
| C. Agent B 两条新增链路 | **API 级 PASS（head `103eb79`）**；**PR #19 精确 head `2d0029d8` 专用测试 7 项中 4 项因测试期望不匹配失败、3 项 fail-closed 通过**；生产链路仍需线上 Agent 修正测试/接口 |

## 1. 环境与精确 HEAD

Python 3.12.4（Anaconda，Windows 64-bit），pytest 9.2.0，ASE 3.29.0，pymupdf 1.24.14，jsonschema 4.26.0，pandas 2.2.2，numpy 1.26.4，python-docx 1.2.0；pymatgen / cp2k-input-tools 未安装（cp2klint 可执行文件在既有 pint site 中，仅用于输入语法校验）。所有 pytest 设 `TEMP/TMP=<SHORT_TEMP>` 并使用短 `--basetemp`。完整 `pip freeze` 见 `reports/environment.json`。

| 代码 | 期望 HEAD | 实测 HEAD | 状态 |
|---|---|---|---|
| PR #15 checkout | `19e86b85a81da9dab0f8e065effdbb5e01a40a21` | 同 | clean |
| Data_analysis PR #11 最新审阅 HEAD | `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11` | 同 | clean |
| chem-scitoolkit PR #1 最新审阅 HEAD | `fcdb0405b0336a50bab46947039a700505a2a00a` | 同 | clean |
| Agent B continuation（已测） | `103eb792e1608b96dcb878581584da9105cb734c` | 同 | clean |
| Agent B continuation（远端最终探测） | `d282c61a59d7d72d84f950e626f9c80d31bc847e` | 分支持续前进，无 PR | clean（独立 worktree） |

远端探测：`refs/pull/19/head`、`refs/pull/20/head` 均不存在；`refs/heads/agent-b/manifest-model-real-input-20261129` 在验收期间持续前进（已测 `103eb79…` → 探测到 `d282c61…` → 最终探测 `7308de506d60d33673dbdc1995e411338764625d`），**新 PR 尚未创建**。因此 C 部分按“分支精确 HEAD 的预备验收”报告，不声称已完成新 PR 验收。

## 2. A 部分：原始输入真实验收

按 SHA 定位（非按文件名）并逐个验证：

| 文件 | SHA-256 | 结果 |
|---|---|---|
| 原始 Manifest | `89cc15f4e1dcebc5bb336073b509d0fb0cd1eecb91368b2089d956c472d896fa` | 匹配 |
| Resolved Manifest | `b0b0ee8da94f54eb9b1dfd9179fe5d7c34a40742a08537f66ec2f980195f183c` | 匹配 |
| Frozen DOCX | `eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6` | 匹配 |

在 PR #15 精确 checkout 上用**全新** state/output 目录执行：

```
python -m pipeline_contracts.cli project start-resolved <resolved> \
  --parent-manifest-file <parent> --docx-file <docx> --project-id corr_dft_v4_1 \
  --project-profile .\projects\corr_dft_v4_1\project_profile.json \
  --expected-resolved-manifest-sha256 b0b0ee8d…f183c \
  --expected-parent-manifest-sha256 89cc15f4…896fa \
  --expected-frozen-docx-sha256 eaa40442…3ef6 \
  --state-db <new>\workflow.sqlite --output-root <new>\project_runs
```

退出码 0；`project_run_id = project-b2d8a3cc10454413`。随后 `project status|review|report` 均退出 0 并找到同一 Run。断言结果（全部 true）：

1. project ID 与三个 SHA 精确匹配；
2. `source_lineage.json` 记录 Pipeline commit `19e86b85…` 及原 manifest/resolved/DOCX/Profile 四个精确 SHA；
3. parent relation = `RECONSTRUCTED_CONFIRM_V41_RESOLUTIONS_EXACT_MATCH`；
4. WP1 决策 `per_catalyst` + `retain_all_six`，六个唯一候选按 profile 顺序保留；
5. 原始 Evidence ID 顺序与父 Manifest 完全一致；
6. `manifest.json` 与 resolved Manifest 字节相同；parent Manifest、DOCX、Profile 副本 SHA 一致；
7. `compilation_status=NEEDS_REVIEW`、EVIDENCE_REVIEW=`RUNNING`；其余 8 个阶段 `PENDING`，仅 DOCX_INGEST/PLAN_COMPILE=`COMPLETED`；
8. 原始输入文件运行前后 SHA 不变。

WorkflowStore：`workflow_runs = 0`、`model_approval_records = 0`。`source_lineage.json` SHA `4e2ebe81e2fbad88bf708838e6387337a5244550a2b4d48742a232d1f77cd621`（见 `reports/section_a_results.json`），全部输出 JSON 与副本哈希见 `reports/section_a/`。**A 部分无失败。**

## 3. B 部分：上游真实 API

### 3.1 Data_analysis 新 HEAD `1edf2d28`

| 命令 | 退出码 | 结果 |
|---|---|---|
| `python -m pytest -q --basetemp <SHORT_TEMP>\p15-da-full tests/` | 1 | 11 failed, 101 passed |
| `python -m pytest -q --basetemp <SHORT_TEMP>\p15-da-api tests/test_dft_artifact_api.py tests/test_register.py tests/test_dft_evidence.py tests/test_dft_provenance_storage.py` | 1 | 3 failed, 9 passed |

新增的第 11 项失败是**测试侧缺陷**：`tests/test_dft_artifact_api.py:164` 调用 `_sha(b"forged output")`，而 `_sha(path: Path)` 在 `:15` 使用 `path.read_bytes()`，抛 `AttributeError: 'bytes' object has no attribute 'read_bytes'`。其余 10 项与此前分类一致（3 项 CSV Sniffer 回退缺失、3 项生产缺陷、4 项测试期望不匹配；详见上一轮 `da_failures_analysis.md` 与本轮日志）。未把 Hosted CI 不可读日志当作通过或基础设施故障。

### 3.2 真实 API 注册/派生/resolver/hash 复验（新 HEAD）

使用真实 Data_analysis API（`register_inputs`、`register_derived_artifact`、`resolve_artifact_path`），以本地生成字节作为测试夹具（非真实项目数据）：

| 检查 | 结果 |
|---|---|
| 原始 Artifact 注册 SHA = 源文件 SHA = resolver 回读 SHA | PASS |
| 派生 Artifact 注册 SHA = 源文件 SHA = resolver 回读 SHA = registry SHA | PASS |
| parent_artifact_ids 精确指向原始 Artifact | PASS |
| 注册后篡改 resolver 返回文件 → `ValueError: registered Artifact SHA-256 mismatch` | PASS |
| 恢复字节后 SHA 再次一致 | PASS |

关键值：原始 `ART-06EF9A30C49F4555`，派生 `ART-9657FF180DC74146`，SHA `476a89bfdb6c27b493a06080dacabf51fc916f29b9d56b26d85231998c3c893a`。证据：`reports/real_api_probe_new_da.json`。

### 3.3 PR #15 集成测试

- 使用新 HEAD `1edf2d28` 时失败于版本守卫：`DATA_ANALYSIS_API_UNAVAILABLE: checkout revision mismatch: expected 489ac0da…, got 1edf2d28…`（测试硬编码旧 SHA）。
- 使用测试自身要求的 pinned `489ac0d…` checkout 时，所有 `package_id`、Artifact、SHA、parent、Dossier、WorkflowStore 断言均通过，但仍在负向断言 `tests/integration/test_data_analysis_pr11_artifact_chain.py:260` 失败：`pytest.raises(ValueError, match="data/derived")` 实际收到 `path escapes project root`。未授权文件确实被拒绝，属于测试断言适配问题。
- 结论：真实 Data_analysis API 能力可用；**PR #15 完整集成测试仍为 FAIL**。

### 3.4 chem-scitoolkit 新 HEAD `fcdb0405`

- 完整测试 `42 passed`；`tests/test_dft_workflows.py tests/test_simulation.py` `30 passed`。
- 新 HEAD 的 `build_finite_system` 要求每个 KIND 显式包含 `element`、`basis_set`、`potential`（旧名 `basis` 不再接受）。以这些键调用成功生成输入文本，长度 1046，SHA `2aff1ed2f9a5742a4c37413eb730520e843b37505a7b322c797bd686a4c949d2`，前缀 `&GLOBAL / PROJECT api_probe / RUN_TYPE ENERGY`。证据：`reports/chem_builder_probe.json`。
- 未执行 CP2K。

## 4. C 部分：Agent B 新增两条链路

### 4.1 已测 head `103eb79`（两提交：`a76437d` ModelSpec compiler、`103eb79` pinned CST Builder）

测试脚本 `reports/run_section_c.py`（只读生产代码，测试夹具显式证据来源）：

| 检查 | 结果 |
|---|---|
| `compile_project_model_specs()` 从显式证据支持的 Manifest/Profile/已批准 transform 配置产出 READY ModelSpec | PASS |
| `build_candidates()` 通过 ASE 真实写出新 `structure.extxyz`，SHA `39a210554555600d636668002fa18396f25799782e2fae4f9470cf43b66a9912` 与声明一致 | PASS |
| 缺少显式 atom graph → `BLOCKED` + `NEEDS_MODEL_SPECIFICATION`，无 spec、无输出目录、无 Artifact | PASS |
| `build_chem_scitoolkit_integration()` 仅加载 `fcdb0405` clean checkout，返回 AVAILABLE / builder / validator | PASS |
| pinned Builder 生成真实输入文本；`cp2klint` 校验 `status=passed, returncode=0` | PASS |
| 真实 DA API：源 → 结构候选 → CP2K 输入（parent 精确为已批准候选 Artifact），输入文件落盘、注册、resolver 回读 SHA 三处一致 | PASS |
| KIND 缺少 `element` → Builder 抛 ValueError，未生成输入 | PASS |

关键 Artifact：候选 `ART-E35BA7A3120A452F`，CP2K 输入 `ART-79EDC0EAAE1E4A9F`，输入 SHA `b9d375787a67f30e8495acadf8f39ec3545fba80cee50afbf115970d3b2195a1`。证据：`reports/section_c_results.json`、`reports/section_c/`。

**限定：** 这是 API 级组合验证（测试 harness），不是生产 CLI 链路通过；该 head 中没有 `ProjectPipeline` 调用这两个新模块，也没有对应仓库测试。

### 4.2 最新 head `d282c61`（分支继续前进，PR 仍未创建）

远端新增 17 个提交，把两条链接入生产：`f78d1a7` 连接 Manifest compiler 到 ProjectPipeline、`d1af593` 增加 gated 本地输入准备、`b6516d2` 暴露 CLI `project generate-models` / `freeze-plan` / `prepare-inputs` 等。但仓库测试中没有引用 `generate_models`、`prepare_cp2k_inputs`、`NEEDS_MODEL_SPECIFICATION` 的新增用例（`grep` 结果为空）。

在该 head 上运行：

| 命令 | 退出码 | 结果 |
|---|---|---|
| `python -m pytest -q --basetemp <SHORT_TEMP>\p15-latest-full tests/` | 1 | 22 failed, 263 passed, 112 subtests passed |
| `python -m pytest -q --basetemp <SHORT_TEMP>\p15-latest-model tests/test_v41_model_pipeline.py tests/test_v41_model_plugin.py` | 0 | 11 passed |
| `python -m pytest -q --basetemp <SHORT_TEMP>\p15-latest-builder tests/test_real_adapters.py -k live_cst_finite_builder` | 0 | 1 passed, 14 deselected |
| `python -m pytest -q --basetemp <SHORT_TEMP>\p15-latest-api tests/integration/test_data_analysis_pr11_artifact_chain.py` | 1 | 1 failed（同一负向断言） |

22 项失败分类：已知 10 项（1 真实 API 负向断言、2 Packmol `PACKING_FAILED`、1 literature MAX_PATH、6 FakeAPI adapter 契约）；新增 12 项中 6 项为 Windows sqlite 文件锁 `PermissionError: [WinError 32]`（测试临时目录清理顺序），其余 6 项分别为 DA live `unsupported source_class: synthetic_test`、2 项 real workflow `FAILED != COMPLETED`、1 项 reasoning E2E `None != 'option-b'`、1 项 `KeyError: 'execution_class'`、1 项 vendored SKILL.md SHA-256 mismatch。完整 traceback 见 `reports/latest_full_stdout.txt`；未擅自归因或修复，交由线上 Agent 复核。


### 4.3 PR #19 精确 head `2d0029d88a61c7684a49ad42ca6d9e02e448b572`

PR #19 已在验收期间发布，新增专用测试 `tests/test_manifest_model_real_input_handoffs.py`（7 项）及本地验收 runbook。精确 checkout 实测：

| 命令 | 退出码 | 结果 |
|---|---|---|
| `python -m pytest -q --basetemp <SHORT_TEMP>\pr19-handoffs tests/test_manifest_model_real_input_handoffs.py` | 1 | 4 failed, 7 passed |
| `python -m pytest -q --basetemp <SHORT_TEMP>\pr19-model tests/test_v41_model_pipeline.py tests/test_v41_model_plugin.py` | 0 | 11 passed |
| `python -m pytest -q --basetemp <SHORT_TEMP>\pr19-full tests/` | 1 | 26 failed, 270 passed, 112 subtests |

通过的 3 项覆盖 fail-closed：`missing_topology_or_unconfirmed_coordinates_blocks_before_output_or_artifact_side_effects`、`model_spec_compiler_returns_typed_blockers_for_ambiguous_or_unconfirmed_inputs`、`prepare_cp2k_inputs_requires_explicit_approval_and_complete_kind_references` —— 未写出文件、未注册 Artifact。

4 项失败均为测试期望/接口不匹配，交由线上 Agent 修正：
- 成功路径测试用 `synthetic-preview-image` 作为 preview renderer 输出，却断言 `\x89PNG` 签名（`test_manifest_model_specs_generate_real_ase_structure_and_preserve_field_provenance`）；
- 两项测试访问不存在的 `CalculationPlan.REQUIRED_METHOD` 类属性（freeze/prepare 成功路径与 bad-linter 分支）；
- 修改 Plan 的负向测试期望消息 `CalculationPlan file SHA-256`，实际得到 `on-disk CalculationPlan differs from the lifecycle-frozen Plan`（两者都正确 fail-closed，仅消息不匹配）。

结论：PR #19 的两条链路在生产代码中已有 CLI/API 与专用测试，但精确 head 上**未达到完整 PASS**；失败集中在测试期望与接口常量，不是未授权 Artifact 生成成功。未运行 CP2K/HPC/Slurm。

## 5. 边界与交付

- 未运行 CP2K、未连接 HPC、未提交 Slurm、未读 Cookie、未启动浏览器、未修改任何生产代码/PR/main。
- 未把 Mock/Synthetic 用例当作真实集成通过；A 部分使用真实字节，B/C 部分明确标注测试夹具。
- 交付到独立验收分支 `audit/pr15-phase2-acceptance-20261129`，含报告、全部日志、机器可读结果、真实 CLI JSON 输出、复制文件哈希与 Artifact 记录。分支/commit/链接见报告末尾 `DELIVERY.md`。

