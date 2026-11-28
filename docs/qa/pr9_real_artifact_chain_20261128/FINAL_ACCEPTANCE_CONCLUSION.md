# PR #9 真实 Artifact 链本机验收结论

## 总体结论

`FAIL` —— 真实 API 集成测试 **FAIL（1 failed，非 SKIP、非 PASS）**；相关回归 **FAIL（8 failed / 22 passed）**。
未合并 PR、未修改任何源码、未提交/推送代码分支（交付分支仅含报告，见发布说明）。

## 版本与工作区

- Pipeline PR #9 checkout HEAD：`885df9eee2d3233b99de807474bdf190afafd05c`（与指定完全一致，clean）
- Data_analysis HEAD：`489ac0da2999e002add50d8181d8cb92274c7d05`（独立 checkout，clean）
- 原有 Pipeline 工作区 `5e6e26f...` 未修改；测试后环境变量 `PIPELINE_DATA_ANALYSIS_SOURCE_ROOT` 已清除。

## 必答项

| 项目 | 结果 |
|---|---|
| 集成测试 PASS/FAIL/SKIP | **FAIL**（未 skip，真实 API 已调用） |
| MAIN / SI 分别登记 `literature_document` | **是**（测试断言通过；registry 记录 `ART-4523A79DAE14439C`、`ART-E178ACAA6D754F90`，`source_class=literature_document`） |
| Artifact ID 与原始 SHA 一致 | **是**（MAIN SHA `eb27fdd5…72b5`，SI ZIP SHA `8dd94776…d9c5`，resolver 反查一致） |
| 派生文件在 `data/derived`、父 ID 正确、resolver SHA 一致 | **是**（`ART-315AF8FBE612463F` 父为 MAIN；`ART-E78D51C3BB654AFB` 父为 SI ZIP；SHA 均一致） |
| Literature Evidence Package 登记为真实 Artifact | **是**（`ART-461A7EF7A7C64123`，父 ID 含 MAIN/SI/派生/SI-member，SHA 一致） |
| Dossier 登记为真实 Artifact | **未验证**：测试在 Dossier body 构造处 `KeyError: 'package_id'` 失败，未执行到登记 |
| WorkflowStore 保存 Artifact ID/SHA/父子引用 | **未验证**：测试在 Dossier 之前失败，WorkflowStore 断言未执行 |
| 拒绝未登记父 Artifact / `data/derived` 外路径 / 文件篡改 | **未验证**：负向测试位于失败点之后，未执行 |
| 回归测试 | **FAIL**：8 failed / 22 passed；8 项均为 Windows 临时路径过长（WinError 206/3）导致，非 Data_analysis API 缺陷 |

## 首个失败节点与根因

- 节点：`tests/integration/test_data_analysis_pr11_artifact_chain.py:206`
- 异常：`KeyError: 'package_id'`
- 源码位置：`pipeline_contracts/literature_acquisition/literature_evidence.py:239-246`，`persist_literature_evidence_package()` 返回值无 `package_id` 键。
- 归属：Pipeline PR #9 测试与实现的返回契约不一致；交 Agent B 修复。本 Agent 未修改代码。

## 环境阻塞

回归 8 项失败源于 QA 临时目录层级过深导致 Windows 路径长度超限；不是科学或 API 逻辑错误。未通过缩短路径重跑来规避，未修改源码。

## 未执行 / 未验证

未访问 WebVPN/出版社/Cookie；未下载真实论文；未运行 CP2K/HPC/Slurm；未调用真实科研项目；未进入真实计算。

## 交付文件（本地）

同目录：`ENVIRONMENT_AND_GIT_BASELINE.md`、`INTEGRATION_TEST_RESULT.md`、`REGRESSION_TEST_RESULT.md`、`FINAL_ACCEPTANCE_CONCLUSION.md`、`pr9_acceptance_diagnostics.json`、`pytest_run1_stdout.txt`/`stderr`、`pytest_run2_stdout.txt`/`stderr`，以及去敏后的 GitHub 交付副本。

## 最终判定

`PR9_ARTIFACT_CHAIN_NOT_ACCEPTED` —— 真实 API 已证明可完成 MAIN/SI 原始登记、派生登记、Evidence Package 真实 Artifact 登记；但 Dossier/WorkflowStore/负向拒绝未验证，集成测试整体 FAIL，回归受环境路径长度阻塞。不得描述为真实 Artifact 链端到端通过。
