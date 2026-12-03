# Issue #225 最终真机提交战报（main 85f7a20）

## 结论
**BLOCKED/UNAVAILABLE（run preflight）- 零提交。** 复用已签发授权 `usa-bee5e207e2ff4a0f91b3c54cfcf821c2` 执行 `user-supplied run --authorize-submit`，首个 case（M2）preflight 抛出 `AttributeError: 'DataAnalysisArtifactAPI' object has no attribute 'list_dft_readers'`，workflow `wf-9082ad4df522444c` 标记 UNAVAILABLE。M4/M6 PENDING。**未提交任何 Slurm 作业**（squeue=0，当日 sacct=0）。

## 基线
| 项目 | 值 |
|---|---|
| Computation--pipeline origin/main | `85f7a20e5d160c409b5c38b45c7938d07ff79e4e`（PR #320 合入后 forced fetch，worktree detached clean） |
| BeiLong_HPC PR #5 | `f55572e0701a0a943887d172155aa873047b666d` |
| 包 | `usp-ee598f2fbcf4b47cb917`（digest `ee598f2f...42e0`），仅 M2/M4/M6 GEO_OPT，无 ENERGY/smoke |
| 授权（复用） | `usa-bee5e207e2ff4a0f91b3c54cfcf821c2`（digest `391acf9a...d281`，绑定 report `eede3513...549e`） |

## 结果
- run --authorize-submit exit 1, status UNAVAILABLE, workflow `wf-9082ad4df522444c`
- M2 case-001: UNAVAILABLE, `AttributeError: 'DataAnalysisArtifactAPI' object has no attribute 'list_dft_readers'`
- M4 case-002: PENDING, no job_id
- M6 case-003: PENDING, no job_id
- jobs_submitted=0; squeue=0; sacct(today)=0

## 约束
tester-only 未改源码/测试/依赖；未盲目重投；未触达 SUBMISSION_UNKNOWN。

## 最小下一步
维护侧修复 main 与 DataAnalysisArtifactAPI 适配器的 API 不匹配（`list_dft_readers`），在同一不可变包+已签发授权上用干净 state db 重跑 run，逐 Job ID `squeue`/`sacct` 复核；遇 SUBMISSION_UNKNOWN 停止只读对账。
