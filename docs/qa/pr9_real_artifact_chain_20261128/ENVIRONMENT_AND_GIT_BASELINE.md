# 环境与 Git 基线

| 项 | 值 |
|---|---|
| Pipeline 仓库 | `Tuzhidingdong/Computation--pipeline` |
| PR / 分支 | #9 / `agent-b/scientific-reasoning-literature-engine-20261128` |
| 验收 HEAD | `885df9eee2d3233b99de807474bdf190afafd05c`（checkout 实际 HEAD 完全一致） |
| QA Pipeline checkout | `outputs/pipeline_pr9_artifact_chain_20261128/pipeline`（独立 clone，未覆盖用户工作区） |
| QA checkout 状态 | `git status --short` 空 |
| 原有 Pipeline 工作区 | `<REDACTED_LOCAL_PATH> practical\Computation--pipeline`，HEAD `5e6e26fdf94efbac54182f819f4879c1aafb1d4d`，分支 `agent-b/pipeline-mock-contracts-20261127`，clean；未修改 |
| Data_analysis 仓库 | `Tuzhidingdong/Data_analysis` |
| Data_analysis 指定/实际 HEAD | `489ac0da2999e002add50d8181d8cb92274c7d05`（独立临时 checkout，clean） |
| Python | `3.12.4`，`<REDACTED_LOCAL_PATH> |
| 进程级环境变量 | `PIPELINE_DATA_ANALYSIS_SOURCE_ROOT=<QA>\data_analysis`；测试后已 `Remove-Item Env:...` 并确认 cleared |
| 其他进程级设置 | `PYTHONDONTWRITEBYTECODE=1`、`PYTHONIOENCODING=utf-8`、`TEMP/TMP=<QA>\tmp`；未修改全局环境 |

测试命令：
1. `python -m pytest -q tests/integration/test_data_analysis_pr11_artifact_chain.py`
2. `python -m pytest -q tests/test_data_analysis_factory.py tests/test_literature_acquisition.py tests/test_preprocessing_pipeline.py`

完整 stdout/stderr 分别保存在同目录 `pytest_run1_stdout.txt`/`pytest_run1_stderr.txt`、`pytest_run2_stdout.txt`/`pytest_run2_stderr.txt`。

本轮未访问 WebVPN/出版社/Cookie，未下载真实论文，未运行 CP2K/HPC/Slurm，未修改任何仓库代码。
