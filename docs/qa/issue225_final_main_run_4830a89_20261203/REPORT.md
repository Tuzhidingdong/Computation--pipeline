# Issue #225 最终真机提交战报（main 4830a89）

## 结论
**BLOCKED（run preflight）- 零提交。** `validate` 与 `confirm --confirm-exact-package` 均成功；`run --authorize-submit` 在首个 case（M2）preflight 抛出 `NameError: name '_read_structure_custody_json' is not defined`，workflow 被标记 BLOCKED，M4/M6 保持 PENDING。**未提交任何 Slurm 作业**（squeue=0，sacct 当日=0）。

## 基线
| 项目 | 值 |
|---|---|
| Computation--pipeline origin/main | `4830a892eba939241186960ddfa7cba182880598`（forced fetch 核验，worktree detached clean） |
| BeiLong_HPC PR #5 | `f55572e0701a0a943887d172155aa873047b666d` |
| CLI | `user-supplied --help` PASS |

## 不可变包（复用，未改）
- `usp-ee598f2fbcf4b47cb917`（digest `ee598f2fbcf4b47cb917d3f003fc2381b69c8082a912fb1ad3798c21f20042e0`）
- 仅 M2/M4/M6 GEO_OPT（case-001/002/003）；无 ENERGY/smoke

## 执行结果
1. **validate**（exit 0）：`READY_FOR_USER_CONFIRMATION`，report_digest `eede3513712f85a1cd04a5c7b3cddfee630a854d36a4074e691edf39114d549e`，三例 PARSED/DEPENDENCIES_RESOLVED/STRUCTURE_MATCHED/VERSION_COMPATIBLE 全 PASS。
2. **confirm**（exit 0）：`AUTHORIZED_FOR_EXECUTION`，authorization `usa-bee5e207e2ff4a0f91b3c54cfcf821c2`，authorization_digest `391acf9a6c52c4b71276d2c8bf18b2219998715dba7ace9057a3c0a72529d281`，绑定同一 package_digest。
3. **run --authorize-submit**（exit 1）：`status=BLOCKED`，workflow `wf-1779b79063bf4d1c`。
   - case-001 (M2): `BLOCKED`，error `NameError: name '_read_structure_custody_json' is not defined`（PREFLIGHT_BLOCKED）
   - case-002 (M4): `PENDING`，无 job_id
   - case-003 (M6): `PENDING`，无 job_id
   - **jobs_submitted=0**

## 集群复核
- `squeue -u <user> -h | wc -l` = 0
- `sacct -u <user> --starttime=2026-12-03T00:00:00 -X` 当日 0 行

## 停止原因与约束
按规则：非 SUBMISSION_UNKNOWN 的代码级 blocker（NameError）导致 run BLOCKED；未盲目重投。tester-only 未修改任何源码/测试/依赖；未创建新包/Approval/Freeze/Owner DecisionRecord。

## 最小下一步
维护侧修复 `main@4830a89` 中 `_read_structure_custody_json` 未定义/未导入的 preflight 路径（USER_SUPPLIED run），在同一不可变包+新授权链上重跑 run（或从干净 state db 重跑），逐 Job ID `squeue`/`sacct` 复核；遇 SUBMISSION_UNKNOWN 停止只读对账。
