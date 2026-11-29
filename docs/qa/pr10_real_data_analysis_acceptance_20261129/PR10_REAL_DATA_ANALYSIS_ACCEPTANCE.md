# PR #10 精确提交上的 Windows 真实 Data_analysis API 验收（2026-11-29）

## 结论：FAIL（不是 SKIP；旧缺陷已修复，出现新的测试断言失败）

- PR #10 `097dedba…` 已修复 `package_id`：真实 API 测试中 `package_ref["package_id"] == package["package_id"]` 等断言全部通过。
- 但完整测试文件仍在后面的**负向断言**处失败：API 以 `path escapes project root` 拒绝文件，测试却期望匹配 `data/derived`。
- 因此本轮**不能宣称真实 Data_analysis API 完整 PASS**。Mock / Synthetic 结果不计入真实 API 验收。

本轮未运行 CP2K、未连接 HPC、未提交 Slurm、未读取 Cookie、未访问出版社、未启动浏览器；未修改 Pipeline / Data_analysis / chem-scitoolkit 生产代码；未修改 PR #9、PR #10、main。

## 1. 精确提交与 checkout 状态

创建三个全新独立 clone（位于独立 QA 目录 `<WORKSPACE>\outputs\pr10_real_da_acceptance_20261129`）：

| 检出的代码 | 完整 HEAD | 状态 |
|---|---|---|
| Pipeline PR #10（分支 `agent-b/scientific-reasoning-vertical-slice-20261129`） | `097dedba00f3f6c562ca8df57ca06ff639a3794f` | clean |
| Data_analysis（依赖） | `489ac0da2999e002add50d8181d8cb92274c7d05` | clean |
| Pipeline PR #9（仅用于版本对比） | `885df9eee2d3233b99de807474bdf190afafd05c` | clean |

远端校验：`refs/heads/agent-b/scientific-reasoning-vertical-slice-20261129` 与 `refs/pull/10/head` 均为 `097dedba00f3f6c562ca8df57ca06ff639a3794f`。

## 2. 每条测试命令、退出码与结果

所有 pytest 均设置 `TEMP=TMP=<SHORT_TEMP>`，并使用短 `--basetemp`；运行结束后恢复环境变量。

| Phase | 命令（在 PR #10 checkout 下执行） | 退出码 | 结果 |
|---|---|---|---|
| A | `python -m pytest -q --basetemp <SHORT_TEMP>\da-api tests/integration/test_data_analysis_pr11_artifact_chain.py`（`PIPELINE_DATA_ANALYSIS_SOURCE_ROOT` 指向 pinned Data_analysis） | 1 | `1 failed, 5 warnings` |
| B | `python -m pytest -q --basetemp <SHORT_TEMP>\da-factory tests/test_data_analysis_factory.py` | 0 | `2 passed` |
| B | `python -m pytest -q --basetemp <SHORT_TEMP>\da-literature tests/test_literature_acquisition.py` | 1 | `1 failed, 32 passed, 5 warnings` |
| B | `python -m pytest -q --basetemp <SHORT_TEMP>\da-preprocessor tests/test_source_preprocessor.py` | 0 | `2 passed` |
| B | `python -m pytest -q --basetemp <SHORT_TEMP>\da-pipeline tests/test_preprocessing_pipeline.py` | 0 | `2 passed` |

**PASS/FAIL/SKIP 汇总：** PASS 36 项（2 + 32 + 2 + 2）；FAIL 2 项（Phase A 1 项、Phase B 1 项）；SKIP 0 项。Phase A 测试文件被完整执行（不是只跑 `package_id` 断言）。

附加诊断（不计入验收结果）：同一失败 literature 测试在 `--basetemp <SHORT_TEMP>\q2` 与 `--basetemp <SHORT_TEMP>` 下均失败；另用运行时包装（未修改文件）捕获内部 traceback，见 `literature_inner_traceback.txt`。

## 3. Phase A 真实 API 断言逐项结果

测试在 PR #10 上执行到 `tests/integration/test_data_analysis_pr11_artifact_chain.py:260` 才失败，因此此前所有断言均通过：

| 确认项 | 结果 |
|---|---|
| `api_commit == 489ac0da…`，模块来源位于 pinned checkout 的 `src/` | PASS |
| 真实 API 注册原始 Artifact（MAIN / SI_ARCHIVE），resolver 返回文件 SHA 与源文件一致 | PASS |
| 真实 API 注册 derived Artifact（MAIN_ANALYSIS / SI_ARCHIVE_MEMBER），parent 关系正确 | PASS |
| Literature Evidence Package 经真实 Data_analysis API 注册 | PASS |
| `package_ref["status"] == "REGISTERED"` | PASS |
| `package_ref["package_id"] == package["package_id"]`（`LIT-EV-7a58cb62b459d1f911e4`） | PASS |
| `package_ref["sha256"] == _sha(resolved_path)` | PASS |
| Package 的 parent Artifact ID 关系完整（4 个父项） | PASS |
| Dossier Artifact 经真实 API 注册，SHA 与 canonical SHA 不同，parent 关系正确 | PASS |
| WorkflowStore 保存 Artifact 来源引用（见第 5 节） | PASS |
| 负向：未授权 Artifact 注册被阻止 | **部分**：确实抛出 `ValueError`，但消息不匹配测试正则，断言失败 |
| 负向：未注册 parent 被拒绝 | NOT_RUN（测试在前一断言处中止） |
| resolver 篡改检测（SHA-256 mismatch） | NOT_RUN（测试在前一断言处中止） |
| 完全重复输入获得独立 Artifact | NOT_RUN（测试在前一断言处中止） |

## 4. 真实 Artifact ID 与 SHA-256 核验结果

均来自本次真实 API 测试生成的 Data_analysis registry（已复制到 `reports/phase_a_registry/`）：

| Artifact | ID | SHA-256 | 角色 / parent |
|---|---|---|---|
| 原始 MAIN | `ART-71158CAE0B404BA5` | `daba166df016e084f22caaadc7fb3b58e4b22062c97b05e5a8ecb8fb68452a7d` | role=MAIN，无 parent |
| 原始 SI_ARCHIVE | `ART-6B4A1C42A6FA4480` | `ab4100c05288f2671df8ad251b11a8d36096aa78713c18de1aedbd1dc7c8f8d8` | role=SI_ARCHIVE，无 parent |
| derived MAIN_ANALYSIS | `ART-F92C7D261ECF448E` | `c15dc28ee5abfb842cc888a53a3cd3d616239935c4206faade903b3271c249f3` | parent = MAIN |
| derived SI member | `ART-CA2013C790E541B6` | `c621cabe3954370d531a558acb17dfa435c54b36572cc110f5aeb24ac126b6ee` | parent = SI_ARCHIVE |
| Evidence Package | `ART-DF34BB60153D4F8E` | `6f0aebb7f7e7f3bb9fe2ba7d353df9a32c7b15df6d01f51df89c24bf410ec1b4` | parents = MAIN, SI_ARCHIVE, 2 derived |
| Decision Dossier | `ART-D36BEAC85190418E` | `c986e71f7e942631aa3abc3b9cf73a7bf0b0733f243b4a46db06f89d9e83b927` | parents = MAIN, SI_ARCHIVE, Evidence Package |

Evidence Package：`package_id = LIT-EV-7a58cb62b459d1f911e4`，`canonical_sha256 = 17a6eb242642de7f33af1834772734921a839003c607412bc42f9431b786364c`。resolver 返回文件重新计算的 SHA-256 与 `package_ref["sha256"]` 完全一致（`6f0aebb7…`）。Dossier：`dossier_canonical_sha256 = 4e091ed327d23879477b3c7bbe402f3c8c42904b81641a00dc65b2d2cf303039`，文件 SHA 与上表一致。

## 5. WorkflowStore 证据

从生成的 `workflow.sqlite` 复制件（`reports/phase_a_workflow.sqlite`）读取：

- `project_lifecycle_runs`：`project_run_id = project-fc5bff4998b84390`，`project_id = synthetic-project`，`status = PENDING`。
- `scientific_research_dossiers`：`dossier_id = synthetic-dossier`，`dossier_sha256 = 4e091ed327…f303039`。
- `metadata_json` 中保存了：
  - `dossier_artifact.artifact_id = ART-D36BEAC85190418E`
  - `dossier_artifact.sha256 = c986e71f7e942631aa3abc3b9cf73a7bf0b0733f243b4a46db06f89d9e83b927`
  - `literature_evidence_packages[0].artifact_id = ART-DF34BB60153D4F8E`，`package_id = LIT-EV-7a58cb62b459d1f911e4`
  - `raw_source_artifact_ids = [ART-71158CAE0B404BA5, ART-6B4A1C42A6FA4480]`

测试对以上字段的断言全部通过。

## 6. 失败项逐条分类

### 6.1 Phase A：`test_data_analysis_pr11_artifact_chain.py` — 测试期望不匹配（非生产代码缺陷）

失败位置 `tests/integration/test_data_analysis_pr11_artifact_chain.py:260`：

```text
with pytest.raises(ValueError, match="data/derived"):
    api.register_derived_artifact(..., str(outside), ...)
E AssertionError: Regex pattern did not match.
E   Expected regex: 'data/derived'
E   Actual message: 'path escapes project root: <SHORT_TEMP>\da-api\test_pr11_real_data_analysis_a0\outside.json'
```

原因：测试把 `outside.json` 放在 `tmp_path`，而 `project_root = tmp_path / "data-analysis-project"`，两者是同级目录。pinned Data_analysis 的 `src/data_analysis/artifact_store.py` 在 `_project_file()` 中先调用 `_reject_symlink_components()`（第 40–45 行，抛 `path escapes project root`），之后才在第 165–169 行检查 `data/derived`。因此**未授权文件确实被 ValueError 拒绝**，只是错误消息与 PR #10 新增负向断言的正则不一致。这是测试断言适配问题，不能据此声称生产代码允许未授权注册；但完整测试仍为 FAIL。

应用排除：`WinError 3/206` 无关；缺少依赖无关；Cookie/出版社无关。后续 3 个负向/篡改/重复输入断言因测试在此中止而 NOT_RUN。

### 6.2 Phase B：`test_source_package_registration_e2e_marks_mock_artifacts_and_links_evidence` — 测试临时目录过长（Windows MAX_PATH）

`report["status"]` 得到 `PARTIAL` 而非 `COMPLETE`；诊断来自预处理阶段：

```text
FileNotFoundError: [WinError 3/206]
...\acquisition\source_packages\.10.1016_j.mock.2026.1-<hash>.staging\processed\
10.1016_j.mock.2026.1\01_preprocessing\supplementary\
mock-literature-original-0002\figures\embedded_images
```

用运行时包装捕获的内部 traceback 指向 `source_preprocessor.py:513` 的 `embedded_dir.mkdir(parents=True, exist_ok=True)`。该生成路径长度为 258–261 字符，超过 Windows `MAX_PATH=260`。在 `<SHORT_TEMP>\da-literature`、`<SHORT_TEMP>\q2`、`<SHORT_TEMP>` 三种 basetemp 下均复现（后两者仍为 WinError 3/206），因为测试自身构造了带长哈希后缀的隐藏 staging 目录名，pytest 又附加了 30 字符的测试目录名，无法再通过缩短 basetemp 规避。

分类：**测试临时目录过长 / 环境限制**，不是生产代码缺陷。该测试使用 mock publisher contract；报告中 `cookie_contents_logged=false`、`cookie_contents_artifacted=false`、`publisher_access_blocked=false`，未读取 Cookie，也未访问出版社。

### 6.3 其他 Phase B 失败

无。采用短路径后，原先（旧 PR #9 轮次）因长路径失败的 7 项现已通过；本轮 Phase B 仅剩上述 1 项。未发现缺少可选依赖导致的失败；未发现需要授权 Cookie 的其他失败。

## 7. 版本对比：`package_id` 在哪个提交加入

| 版本 | `persist_literature_evidence_package()` 返回字段 |
|---|---|
| PR #9 `885df9eee2d3233b99de807474bdf190afafd05c` | `status`, `artifact_id`, `sha256`, `canonical_sha256`, `path`, `resolved_path`, `parent_artifact_ids`, `source_system`, `mock` — **无 `package_id`** |
| PR #10 `097dedba00f3f6c562ca8df57ca06ff639a3794f` | 上述字段 + **`package_id`**（`{"status": "REGISTERED", "package_id": package_id, …}`） |

加入 `package_id` 的提交：`c83e70596df11cb1865876741c730d29959fc320`，提交信息 `fix(literature): return registered evidence package identity`（2026-11-28）。`git merge-base --is-ancestor` 验证：该提交在 PR #10 祖先中，不在 PR #9 祖先中。

因此上一轮 `KeyError: 'package_id'` 是旧版本缺陷，本轮未复现；本轮失败是不同位置的新断言问题，**不是把旧失败重复报告为新缺陷**。

## 8. 交付物与边界

- 完整日志与机器可读结果：`<WORKSPACE>\outputs\pr10_real_da_acceptance_20261129\reports\`
  - `test_results.json`、`acceptance_results.json`、`phase_a_evidence.json`
  - `A_real_api_stdout.txt` / `_stderr.txt`，`B_*_stdout.txt` / `_stderr.txt`
  - `phase_a_registry\`（真实 API 生成的 registry 记录）、`phase_a_workflow.sqlite`
  - `literature_inner_traceback.txt`、`B_literature_shortpath_stdout.txt`、`B_literature_root_basetemp_stdout.txt`
- 独立 QA 分支：`qa/pr10-real-data-analysis-acceptance-20261129`，commit 与链接见报告末尾交付说明。
- 本轮未运行 CP2K，未连接 HPC，未提交 Slurm，未做模型批准、Plan 冻结或 Artifact 伪造。

