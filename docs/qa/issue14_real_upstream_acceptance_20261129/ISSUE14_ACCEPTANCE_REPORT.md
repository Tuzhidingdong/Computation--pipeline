# Issue #14 — Windows 真实环境与跨仓库集成验收报告

日期：2026-11-29。角色：独立测试/验收 Agent（只测试、诊断、发布证据；不开发算法、不改生产代码）。

## 0. 结论摘要

| 环节 | 状态 | 结论 |
|---|---|---|
| chem-scitoolkit PR #1（`dc1290a6`） | TESTED | 完整测试 `27 passed`；`CP2KInputBuilder.build_finite_system` 可导入；未运行 CP2K |
| Data_analysis PR #11（`489ac0d`） | TESTED / 部分 FAIL | 完整测试 `10 failed, 101 passed`；Artifact API 定向测试全过 |
| PR #10 真实 Data_analysis API 集成（`097dedb`） | FAIL | `package_id` 已修复并通过；测试在更后面的负向断言处失败（1 failed） |
| 新 Agent B 分支（`19e86b85`） | TESTED | 新增 `project start-resolved` 7 项测试全过；真实 WP1 输入已成功创建 Project Run |
| 三段链路 1：DOCX → Manifest | TESTED / NEEDS_REVIEW | 真实 DOCX 编译与 resolved Manifest → Project Run 均有本地证据 |
| 三段链路 2：Manifest → 真实结构 → Artifact | BLOCKED | Packmol 插件在真实 Windows Packmol 18.169 上 `PACKING_FAILED`；无真实结构 Artifact；模型批准记录 0 |
| 三段链路 3：已批准 Artifact → CP2K 输入 | BLOCKED | 无已批准结构 Artifact / CalculationPlan / Sn-q14 基组势；未生成输入、未运行 CP2K |

所有失败已保留命令、完整 traceback、环境与输入 SHA；可复现缺陷证据将随本报告发布，交由线上 Agent 修复。未连接 HPC、未提交 Slurm/CP2K、未读 Cookie、未合并 PR、未覆盖 main。

## 1. 隔离 checkout 与固定基线

使用 `<WORKSPACE>\outputs\audit_real_upstream_20261129` 下的全新 clone 与 detached worktree，未触碰用户现有工作区。

| 项目 | 期望 HEAD | 实测 HEAD | 状态 |
|---|---|---|---|
| chem-scitoolkit PR #1 | `dc1290a6c58aa9291b1b5d28503ac9a95ffbc4ba` | 同 | clean |
| Data_analysis PR #11 | `489ac0da2999e002add50d8181d8cb92274c7d05` | 同 | clean |
| Pipeline PR #3 | `58d3b06be63b7d9fd778ae39522908e0df6391a4` | 同 | clean |
| Pipeline PR #5 | `23e664acaae01ee55f77e252bfa6eb838bd35db1` | 同 | clean |
| Pipeline PR #6 | `54a8a942773fbbb31421181ae23b04e11e6a3f2f` | 同 | clean |
| Pipeline PR #7 | `79d421b2d0d2290f9f37848cd04d3858e6e2ce67` | 同 | clean |
| Pipeline PR #8 | `bd441d6a13e000480a5a56589ca4dea9efa07fb0` | 同 | clean |
| Pipeline PR #10 | `097dedba00f3f6c562ca8df57ca06ff639a3794f` | 同 | clean |
| Agent B 新分支（步骤 6） | `19e86b85a81da9dab0f8e065effdbb5e01a40a21` | 同 | clean |

远端复核：`refs/pull/1..10` 与 Issue #14 固定 SHA 完全一致；Data_analysis `refs/pull/11/head = 489ac0d…`；chem-scitoolkit `refs/pull/1/head = dc1290a6…`。

## 2. 环境

Python `3.12.4`（Anaconda，Windows 64-bit）；pytest `9.2.0`；ASE `3.29.0`；pymupdf `1.24.14`；jsonschema `4.26.0`；pandas `2.2.2`；numpy `1.26.4`；python-docx `1.2.0`。未安装 pymatgen、cp2k-input-tools（全局环境）。所有 pytest 设 `TEMP/TMP=<SHORT_TEMP>` 并使用短 `--basetemp`。完整 `pip freeze` 见 `reports\environment.json`。

## 3. 命令与精确结果

| # | 命令（工作目录） | 退出码 | 结果 |
|---|---|---|---|
| 1 | `python -m pytest -q --basetemp <SHORT_TEMP>\chem tests/`（chem-scitoolkit） | 0 | 27 passed, 1 warning |
| 2 | `python -m pytest -q --basetemp <SHORT_TEMP>\da-full tests/`（Data_analysis） | 1 | 10 failed, 101 passed |
| 3 | `python -m pytest -q --basetemp <SHORT_TEMP>\issue14-da-artifact tests/test_dft_artifact_api.py`（Data_analysis） | 0 | 4 passed |
| 4 | `python -m pytest -q --basetemp <SHORT_TEMP>\issue14-da-register tests/test_register.py`（Data_analysis） | 0 | 4 passed |
| 5 | `python -m pytest -q --basetemp <SHORT_TEMP>\issue14-da-evidence tests/test_dft_evidence.py`（Data_analysis） | 0 | 1 passed |
| 6 | `python -m pytest -q --basetemp <SHORT_TEMP>\issue14-api tests/integration/test_data_analysis_pr11_artifact_chain.py`（PR #10，`PIPELINE_DATA_ANALYSIS_SOURCE_ROOT` 指向 pinned Data_analysis） | 1 | 1 failed, 5 warnings |
| 7 | `python -m pytest -q --basetemp <SHORT_TEMP>\i14-pr5 tests/test_project_pipeline_e2e.py`（PR #5） | 0 | 3 passed |
| 8 | `python -m pytest -q --basetemp <SHORT_TEMP>\i14-pr6 tests/test_scientific_planning_e2e.py`（PR #6） | 1 | 1 failed, 4 passed |
| 9 | `python -m pytest -q --basetemp <SHORT_TEMP>\i14-pr7 tests/model_plugins/structure/test_structure_plugins.py`（PR #7） | 1 | 1 failed, 19 passed, 4 subtests passed |
| 10 | `python -m pytest -q --basetemp <SHORT_TEMP>\i14-pr10-ra tests/test_real_adapters.py`（PR #10） | 1 | 6 failed, 7 passed, 2 skipped |
| 11 | `python -m pytest -q --basetemp <SHORT_TEMP>\i14-pr10-e2e tests/test_project_pipeline_e2e.py`（PR #10） | 0 | 3 passed |
| 11b | `python -m pytest -q --basetemp <SHORT_TEMP>\i14-pr8b tests/scientific_planning_engines`（PR #8） | 0 | 44 passed |
| 12 | `python -m pytest -q --basetemp <SHORT_TEMP>\agentb-tests tests/test_resolved_manifest_project_run.py`（新 Agent B 分支） | 0 | 7 passed |
| 13 | `python -m pytest -q --basetemp <SHORT_TEMP>\agentb-lifecycle-tests tests/test_project_lifecycle.py`（新分支） | 0 | 2 passed |
| 14 | `python -m pytest -q --basetemp <SHORT_TEMP>\agentb-e2e-tests tests/test_project_pipeline_e2e.py`（新分支） | 0 | 3 passed |
| 15 | `python -m pipeline_contracts.cli compile-v41-docx <真实 DOCX> --output reports\stage1\manifest.json`（PR #3） | 2 | `compilation_status=BLOCKED`，WP1 两项待决策诊断 |
| 16 | `python -m pipeline_contracts.cli resolve-v41-planning ... --orientation-scope per_catalyst --fragment-spin-resolution retain_all_six ...`（PR #3） | 0 | `NEEDS_REVIEW`，`remaining_blockers=[]` |
| 17 | `python -m pipeline_contracts.cli project start-resolved <真实 resolved Manifest> ...`（新 Agent B 分支，真实输入） | 0 | `project-cbc1ecdc733642ec`，`NEEDS_REVIEW`，review `RUNNING` |

完整 stdout/stderr、JSON 结果和复制的 registry/WorkflowStore 见 `reports\`。所有 checkout 在测试后仍为 clean。

## 4. 真实 Data_analysis API 集成验收

在 PR #10 精确 HEAD + Data_analysis 精确 HEAD 上完整执行集成测试文件（不是只跑 `package_id` 断言）：

- `api_commit == 489ac0d…`，模块来源位于 pinned checkout `src/`：PASS
- 原始/派生 Artifact 注册、resolver SHA、parentage：PASS
- Literature Evidence Package 经真实 API 注册、`status=REGISTERED`、`package_id == package["package_id"]`：PASS
- Package resolver 文件 SHA 与 `package_ref["sha256"]` 一致、parents 完整：PASS
- Dossier Artifact 注册与 parent 引用：PASS
- WorkflowStore 保存 dossier/package/raw source 的 Artifact ID 与 SHA：PASS（见 `reports\real_api_evidence.json`、`real_api_workflow.sqlite`）
- 负向测试：API 确实抛出 `ValueError` 拒绝文件，但消息为 `path escapes project root: …\outside.json`，测试要求匹配 `data/derived`，故 FAIL（测试断言适配问题，不是未授权注册成功）

本次真实 API 生成的关键值（每次运行 Artifact ID 按内容/时间变化，以下为本次运行值）：

| 项 | ID | SHA-256 |
|---|---|---|
| Evidence Package | `ART-F4C35896F8D9464E` | `aeb6d6408fe18cdcc64666e41143bcd902ecb7761154a710c103f02f4ea98847` |
| Decision Dossier | `ART-396ED7FFA50947D7` | `69fbc29ddfddfd28b890f048298a1ab2057a67319782cdf79544fbe0b0f51e3a` |
| Package ID | `LIT-EV-0d3ab1cf14e98c547ac7` | canonical `45031f73da71b88cbbeee6f29c82403284b4e17858712d512448e675b0927166` |
| Project Run（WorkflowStore） | `project-e6d536a2d2d648e1` | `manifest_json={}`, status `PENDING` |

结论：Data_analysis 真实 API 能力本身可用且 Artifact/SHA/parentage 正确；PR #10 集成测试整体为 FAIL，不能宣称完整 PASS。Mock/Synthetic 结果不计入真实集成通过。

## 5. 三段链路逐段结论

### 5.1 DOCX → Manifest：TESTED / NEEDS_REVIEW

- 真实入口（PR #3）：`pipeline_contracts.cli compile-v41-docx`，读取真实 Frozen DOCX（SHA `eaa40442…3ef6`）并生成 Manifest；输出 `compilation_status=BLOCKED` 并给出 `WP1_ORIENTATION_SCOPE_UNRESOLVED`、`WP1_FRAGMENT_SPIN_COUNT_MISMATCH` 两项 owner 决策诊断。
- 决策落地后（PR #3 `resolve-v41-planning`，`per_catalyst` + `retain_all_six`）状态为 `NEEDS_REVIEW`、`remaining_blockers=[]`，保留全部 Evidence ID 与原文位置。
- 新 Agent B 分支提供真实入口 `project start-resolved`（`project_pipeline.py:374-729` / `cli.py:180-193`），以真实 resolved Manifest（`b0b0ee8d…f183c`）、父 Manifest（`89cc15f4…896fa`）、DOCX（`eaa40442…3ef6`）、Profile（`c4f069ba…6cd96`）成功创建不可变 Project Run `project-cbc1ecdc733642ec`，并输出 source lineage、status/review/report JSON；`compilation_status` 保持 `NEEDS_REVIEW`。
- 证据：`reports\stage1\manifest.json`、`manifest_resolved.json`、`reports\stage1_real_run\`（含 `input_sha256.json`、`run_file_sha256.json`、三个查询输出）。

### 5.2 Manifest → ModelSpec → 真实结构 Artifact：BLOCKED

- 接口与 PR 实现存在：PR #5 `ProjectPipeline` 编排、PR #6 planning runtime、PR #7 structure plugins、PR #8 planners。
- 本地真实 Packmol 可执行文件存在（`<PACKMOL_HOME>\packmol.EXE`，版本 18.169），但插件生成的 `packmol.inp` 触发 `ERROR: Output file not (correctly?) specified.`，状态 `PACKING_FAILED`，导致 PR #6 与 PR #7 的真实结构测试失败；未生成可追踪结构 Artifact。
- 全盘只读扫描：真实催化剂结构文件 0 个（仅 6 个 `cp2k-output-tools` 测试 fixture `.xyz`）；Cu-20/SnCu-20 命名文件 0 个；所有 WorkflowStore 的 `model_approval_records` 均为 0 行。
- 没有把“读取已有结构文件”误报成“创建真实结构文件”。结论：接口 IMPLEMENTED_IN_PR，HOSTED_TESTED；真实结构创建与 Artifact 登记链路 BLOCKED。

### 5.3 已批准结构 Artifact → CP2K 输入：BLOCKED

- chem-scitoolkit `CP2KInputBuilder.build_finite_system` 可导入、签名完整（isolated checkout 实测 IMPORT_OK）；其单元测试使用合成 cluster fixture，不能算真实项目输入验收。
- 缺少已批准结构 Artifact ID/SHA、完整 CalculationPlan、Sn-q14 基组与势文件、`runtime.local.json`/HPC 后端。未生成任何 `.inp`，未运行 cp2klint 输入校验（无真实输入可校验），未运行 CP2K。
- 结论：builder IMPLEMENTED_IN_PR；真实 Workflow Adapter 调用链 INTEGRATED 但需要批准输入；本地验收 BLOCKED。

### 5.4 代码级链路追踪（26 个 file:line 引用）

完整追踪见 `reports\chain_trace.md`，关键结论：
- Manifest 不自动转 ModelSpec，必须外部提供完整 `model_specs`（`project_pipeline.py:818-820`）；
- 真实结构创建由 `projects/corr_dft_v4_1/model_plugin/builder.py:51-64,126-148` 通过 ASE 写 extxyz 并计算 SHA；`model_plugins/structure/adapters.py:95-108` 的 `load_structure_model` 仅读取既有结构，二者不可混同；
- 审批链在 `model_plugin/pipeline.py:15-125`，但本地 `model_approval_records` 为 0 行；
- 真实 adapter 在 `real_workflow.py:77-183`，builder 调用在 `real_adapters.py:791-800,867-877`，`.inp` 落盘与 Artifact 登记在 `real_workflow.py:494-519`，结构/输入 Artifact ID+SHA 连续传递在 `:580-597`；
- 但项目级编排 `project_pipeline.py:1430,1455-1462` 仅用 `MockCP2KWorkflowAdapter`，真实 adapter 只能从独立 CLI（`cli.py:320-351`）用预先存在的 plan 调用；二者尚未自动衔接。

## 6. 失败分类与交给线上 Agent 的最小复现

所有失败均保留完整 stdout/stderr traceback（见 `reports\` 下对应日志）。环境见第 2 节；测试动态生成的输入文件 SHA-256 见 `reports\da_failures_analysis.md` 第 4 节。

### 6.1 Data_analysis PR #11 完整测试：10 failed / 101 passed

分类（详细根因、`:line` 引用、最小复现命令与 fixture SHA 见 `reports\da_failures_analysis.md`）：

| 分类 | 失败项 | 交给线上 Agent 的修复点 |
|---|---|---|
| `csv.Sniffer` 对短/单列 CSV 抛错且生产代码缺少安全回退（3 项） | battery extra-fields；statistics missing/invalid；statistics extra-fields | `src/data_analysis/battery.py:42-52`、`statistics.py:61-71` 增加分隔符回退（可参考未合并分支 `origin/fix/windows-parser-regressions` 的 `724da3d`、`5672ecf`） |
| 生产代码缺陷（3 项） | EIS `mOhm`/`kHz` 表头无法识别（2）；XRD OpenReadout 路由缺失（1） | `eis.py:8-12,22-23`；`xrd.py:310-321`（可参考 `34f56fe`、`9087430`、`2ba011a`） |
| 测试期望不匹配（4 项） | force-table `.txt` 期望 `unknown` 实得 `delimited_text`；`run_dft_operation()` 重复传入 `operation_id`（2）；headerless EIS 错误顺序 | 修改测试 `tests/test_dft.py:41`、`tests/test_dft_provenance_storage.py:31,59,90`、`tests/test_eis.py:37-42`；不要改生产签名 |

最小复现（均在 pinned checkout，`TEMP/TMP=<SHORT_TEMP>`、短 basetemp）：
`python -m pytest -q --basetemp <SHORT_TEMP>\da-diag-A tests/test_battery.py::test_extra_table_fields_fail_instead_of_being_dropped tests/test_statistics.py::test_missing_and_invalid_values_are_counted tests/test_statistics.py::test_refuses_extra_fields_and_raw_output_path`（3 failed）；对应的 B/C/D 组复现命令见诊断报告第 2 节。

### 6.2 PR #10 真实 API 集成：负向断言期望与 API 校验顺序不一致

`tests/integration/test_data_analysis_pr11_artifact_chain.py:260`：`pytest.raises(ValueError, match="data/derived")` 实际收到 `path escapes project root`。pinned Data_analysis `artifact_store.py:40-45` 先做 project-root containment 校验，`:165-169` 才检查 `data/derived`。未授权文件确实被拒绝；属于测试断言适配问题。修复建议：测试放宽为“抛出 ValueError 且文件未注册”，或明确把“path escapes project root”列为可接受消息。后续 3 个负向/篡改/重复输入断言因测试中止未执行。

### 6.3 真实 Packmol 结构插件：PACKING_FAILED（真实可执行文件）

PR #6 `tests/test_scientific_planning_e2e.py` 与 PR #7 `tests/model_plugins/structure/test_structure_plugins.py` 均失败：状态 `PACKING_FAILED`，本地 Packmol `<PACKMOL_HOME>\packmol.EXE`（版本 18.169）输出：

```text
WARNING: File type not (correctly?) specified, using PDB
ERROR: Output file not (correctly?) specified.
```

生成的 `packmol.inp` SHA `7cd59a41fe905b6876ac96c9a56dff9a31536ed1eb1b414192cec38f133ba02b`（来自测试状态 JSON）。这是真实结构创建链路的阻塞点，交给线上 Agent B：需修正显式溶剂插件生成的 Packmol 输入（输出文件/文件类型指令），并在 Windows Packmol 18.169 上复跑。注意这不是 Mock 通过，不能当作真实结构创建验收。

### 6.4 PR #10 `test_real_adapters.py`：6 failed / 7 passed / 2 skipped（Fake API 单测）

使用 `FakeDataAnalysisAPI` 测试替身，非真实 API；失败不能计入真实集成。主要现象：
- `Analysis Run input hash for ART-SYNTHETIC-INPUT does not match the bytes read by Data_analysis`（`real_adapters.py:575`，2 项）；
- `DA_ARTIFACT_PROVENANCE_REJECTED` 取代预期的 `DFT_FORMAT_UNSUPPORTED`（`real_adapters.py:752` vs `:380`）；
- 期望 `WARNING` 实得 `FAILED`、`KeyError: 'status'` 等（3 项）。

分类：测试替身与当前 adapter 的严格 SHA/来源校验契约不匹配；交给线上 Agent B 复核测试期望或 adapter 的错误排序（`pipeline_contracts/real_adapters.py:575,752`，`tests/test_real_adapters.py:229-420`）。

### 6.5 测试临时目录过长（历史失败，已用短路径缓解）

此前长路径下 `tests/test_literature_acquisition.py` 的 8 项 `WinError 3/206` 失败，在本轮采用 `TEMP/TMP=<SHORT_TEMP>` 后降为 1 项；该残留项的生成路径仍达 258–261 字符（`...\01_preprocessing\supplementary\mock-literature-original-0002\figures\embedded_images`），属于 pytest 目录名 + 长哈希 staging 目录导致的 Windows MAX_PATH 限制，非生产缺陷。交由线上 Agent B 缩短测试内 staging 目录名或启用长路径支持。

### 6.6 交给线上 Agent 的证据包清单

- Data_analysis 维护者：`reports\da_failures_analysis.md`（10 项全分类、最小复现、fixture SHA、修复 commit 引用）；
- Agent B（PR #7/#6）：Packmol 输入生成缺陷 + 完整失败状态 JSON（`reports\pr7_structure_stdout.txt`、`reports\pr6_planning_stdout.txt`）；
- Agent B（PR #10）：真实 API 负向断言（`reports\pr10_real_api_stdout.txt`）、Fake API adapter 契约（`reports\pr10_real_adapters_stdout.txt`）、literature 长路径；
- 三段链路完整代码追踪：`reports\chain_trace.md`（26 个 `file:line` 引用、状态事实表、明确未声明项）。

## 7. 交付

独立分支：`audit/real-upstream-acceptance-20261129`（见报告末尾的 commit/链接）。报告、完整日志、机器可读结果、复制的 Artifact registry 与 WorkflowStore 均在该分支 `docs/qa/issue14_real_upstream_acceptance_20261129/`。发布内容已脱敏；未包含 Cookie、凭据或认证输出。

