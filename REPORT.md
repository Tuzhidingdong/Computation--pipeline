# Issue #225 战报：BeiLong 原生链（绿CI pins）——**validate_input 被远端父目录路径缺陷阻断；未提交任何作业**

按 Owner 指示，在绿 CI 的两个精确 HEAD 上重启并逐环节执行。**结果：capabilities/preflight/M=2 对账全部通过；M=2 `validate_input` fail-closed，根因是 PR #5 接口脚本 `ensure_remote_parent()` 的绝对路径双斜杠缺陷（真实远端才暴露，合成测试与 hosted CI 无法覆盖）。prepare/submit 未到达，M=4/M=6 未开始，无任何作业提交。** tester-only：未改任何源码/测试/依赖；未合并 PR；未新建包或授权；未改任何计算参数/结构/deck；未提交 Owner 决定；未 Approval/Freeze；未运行 CP2K/DFT/弛豫/HPC 计算（parser-only 检查也未通过）。

## A. 代码基线与 CI 核验

| 项 | 值 |
|---|---|
| Pipeline worktree | `<TEMP>/opencode/cp300_wt`（detached，clean） |
| PR #300 分支/HEAD | `feat/issue295-native-hpc-callable-20261203` @ **`7880072a6143d41f48797e56af7ef8abb560caf2`** |
| BeiLong worktree | `<TEMP>/opencode/bl5_wt`（detached，clean） |
| PR #5 分支/HEAD | `feat/direct-callable-interface-issue-4` @ **`8920acc228e1bc11c059500ba3aced8e35b686fd`**（分支最新 tip 仍等于该 pin） |
| Hosted CI（该 exact SHA） | PR #300 **8/8 success**；PR #5 **2/2 success** |
| 本机测试 | `compileall -q pipeline_contracts` **exit 0**；`tests/test_real_workflow.py` **9 passed**（上轮 2 个 Windows 失败——双分隔符输出路径写与 resume-不重复提交——在此 HEAD 已修复） |
| 解释器 | CPython 3.12.4 / `PYTHONUTF8=1` / `PYTHONDONTWRITEBYTECODE=1` |

## B. 本地 backend 配置（仅本机，未入 Git）
在 BeiLong worktree 的 `.agents/skills/bscc-a-hpc-workflow/.hpc/callable-config.json` 创建 profile `beilong-cpu`：partition `amd_256`、1 node / 64 tasks / 1 CPU-per-task、`16G`、`00:30:00`、`cp2k/cp2k-2025.2-plumed`、`cp2k.psmp`、`expected_cp2k_version=2025.2`（接口比对用的归一化版本号）、`launch_command_template=mpirun -np {ntasks} {executable} -i {input} -o {stdout}`（与此前已验证作业脚本同型）、`application_check{stdout=cp2k.out, success_marker=PROGRAM ENDED AT}`、outputs `cp2k_output→cp2k.out`、`optimized_structure→optimized_structure.xyz`。account 取自既有本机私有配置（不公开）。该文件被 repo `.hpc/.gitignore` 第 3 行忽略，**未提交、未公开**。

## C. 只读探针与 M=2 对账（提交前）
- `capabilities` → **READY**，interface `1.0.0`，8 项操作齐全，authorization `ALLOWED_WITH_VERIFIED_USER_SUPPLIED_RECEIPT`。
- `preflight`（M2/M4/M6）→ **READY**（SSH 身份与远端 workspace 核验通过）。
- M=2 对账：live `squeue` **0 行**；live `sacct`（当日）**0 行**；原生 `reconcile` → 类型化 `INVOCATION_NOT_FOUND`；远端 jobs 目录仅有既往目录（上轮 M=2 暂存目录与一段更早的无关作业），今日无新目录 → **M=2 无在途作业，无重复提交风险**。

## D. 三个 case 的真实阶段
| case | validate_input | prepare | submit |
|---|---|---|---|
| M2 | **FAILED**（exit 4，`REMOTE_COMMAND_FAILED: Create/check remote subdirectory [backend-private-path] failed (1): no diagnostic`） | 未到达 | **未到达——无 Job ID、未提交** |
| M4 | 未开始（链在 M=2 blocker 处按序停止） | — | — |
| M6 | 未开始 | — | — |

## E. 第一个精确 blocker（根因，已定位到代码行）
`bscc_a_interface.py` 的 `ensure_remote_parent()`（第 1086 行）被两个调用点（`do_validate_input` 第 1514 行、prepare 暂存循环第 1250 行）传入**绝对远端路径**；`PurePosixPath(绝对路径).parent.parts` 含前导 `'/'`，首次循环即拼出 `job_dir//`（双斜杠）；远端 `realpath -e` 会归一化双斜杠，末行 `test "$resolved" = "$d"` 静默失败 → rc=1、stdout/stderr 全空 → 呈现为无诊断的 `REMOTE_COMMAND_FAILED`。**影响**：真实集群上每次文件上传都失败（validate_input 与 prepare 暂存双双阻断）。**为什么 CI 全绿**：契约测试用合成 fixture + mock 执行器，此路径只在真实远端失败。**最小修复**：`ensure_remote_parent()` 去掉 parts 中的前导 `'/'`（或改用 `relative_to('/')` 派生组件），并补一条 live-path 回归测试；修复后在同 HEAD 重跑 M2（对账后）→ M4 → M6。

## F. 次要发现（Pipeline 驱动路线在本 HEAD 被过期绑定阻断）
`user-supplied run` 在 PR #300 HEAD 的授权复核处被拒：本机 `runtime.local.json` 在授权 `usa-b1aa86a7…` 确认（14:54Z）后被修改（22:51Z），其 canonical 摘要与授权记录内的绑定不再一致，且现文件也缺少 PR #300 要求的 `hpc_backends.beilong.command`。因此本次按指令改用 **BeiLong 原生 CLI**（其对授权记录/report 摘要做校验，不读 Pipeline runtime 配置）；**未新建授权，包与授权原样复用**。

## G. 已验证未触发
无 CP2K 执行/DFT/弛豫/能量计算；无 sbatch/Job ID/入队；无 smoke、无 ENERGY；无新包/新授权/Owner DecisionRecord/Approval/Freeze；未改任何计算参数、结构、deck、依赖（字节与包清单逐条复验一致）；远端私有临时目录已清理、无残留、队列为空；未改 Pipeline/BeiLong 源码/测试/依赖；未合并或推送任何产品分支。

## H. 最小下一步
1. （线上）修 `ensure_remote_parent()` 绝对路径处理 + live-path 回归测试。
2. 修复 HEAD 上重跑本验收：M2（对账后）→ M4 → M6，逐个 `squeue`/`sacct` 复核 Job ID。
3. （可选）恢复 runtime 配置至授权时状态或重新确认授权，以启用 Pipeline 驱动路线。

**科学状态：NOT_ASSESSED。** 本次执行授权尝试不构成科学批准。
