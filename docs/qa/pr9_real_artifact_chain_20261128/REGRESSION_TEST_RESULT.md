# 相关回归测试结果

命令：`python -m pytest -q tests/test_data_analysis_factory.py tests/test_literature_acquisition.py tests/test_preprocessing_pipeline.py`

## 结论

**FAIL**：`8 failed, 22 passed`，退出码 `1`。不是 SKIP。

## 失败原因（环境路径长度，非真实 API 缺陷）

所有 8 个失败均来自 `tests/test_literature_acquisition.py`，根因是 Windows 路径长度限制：
```
FileNotFoundError: [WinError 206] 文件名或扩展名太长:
'...\tmp\pytest-of-Wangchunli\pytest-1\test_source_package_main_only_0\packages\
 .10.1000_main-only-545457b9fdac.a3031c25e24c4d51b5221413474dd3e0.staging\
 processed\10.1000_main-only\01_preprocessing'
```
另一个变体 `[WinError 3] 系统找不到指定的路径`，同样发生在预处理 staging 目录下的深层路径创建。
失败位置示例：`pipeline_contracts/literature_acquisition/pipeline.py` 中 `preprocess_paired_corpus()` 的
`package_dir.mkdir(parents=True, exist_ok=True)`（由 pytest traceback 指向）。

失败测试：
1. `test_source_package_main_only_is_valid_and_reusable`
2. `test_source_package_si_docx_extracts_paragraphs_tables_media_contract`
3. `test_si_scanned_pages_are_explicitly_warned_and_grobid_falls_back`
4. `test_package_cache_rebuilds_if_an_extracted_asset_sha_changes`
5. `test_source_package_pages_tables_and_figures_become_evidence_with_artifactrefs`
6. `test_corrupt_si_pdf_is_preserved_but_main_only_package_survives`
7. `test_no_data_analysis_api_leaves_evidence_local_unregistered_without_fake_ids`
8. `test_source_package_registration_e2e_marks_mock_artifacts_and_links_evidence`

其中第 8 个测试的断言显示 acquisition status `UNAVAILABLE`，但其 diagnostics 明确为上述 `FileNotFoundError`——预处理阶段路径创建失败导致，不是 Data_analysis API 拒绝或 Artifact 注册失败。

## 通过情况

`tests/test_data_analysis_factory.py` 与 `tests/test_preprocessing_pipeline.py` 以及 `test_literature_acquisition.py` 中其余 22 项通过；无网络访问、无 Cookie 读取。

## 判定

回归失败属于**本机 QA 临时目录路径过长的环境阻塞**，不是 PR #9 代码或 Data_analysis 489ac0 真实 API 的功能失败证据。本 Agent 未通过缩短路径重跑来掩盖该问题，也未修改任何源码；完整输出已保留。
