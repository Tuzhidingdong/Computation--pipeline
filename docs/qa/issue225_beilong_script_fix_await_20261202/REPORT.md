# Issue #225 BeiLong 脚本渲染修正轮：**已验证参照资产与验收标准；修复实现尚未提交，按 Owner 指示只承担 tester/验收角色，等待线上修复**

**本轮结论**：按 Owner 7350230835，本地 Agent 只做测试/验收，**不自己实现算法或脚本**。我已只读核验 BeiLong_HPC main `f6581eae` 的四份参照资产（完整脚本的解释器行、模块初始化安全模式、privacy header 片段性质），确认 Pipeline 侧缺陷为 `render_beilong_cp2k_script` 不输出解释器行；并确认**当前仓库中没有任何修复该渲染器的 PR**，因此验收阶段尚不能开始。本轮未制作任何手工脚本、未跑 smoke、未提交/重投任何作业；实时核验集群仍无任何作业。已授权的 GEO_OPT 包与工作流状态保持原样，待修复后用 `user-supplied resume` 恢复。

## A. 参照资产核验（BeiLong_HPC main `f6581eae`，只读）

| 资产 | 首行 | 性质 / 要点 |
|---|---|---|
| `tests/smoke/cp2k-2025.2-h2/cp2k-2025.2-amd_test.slurm` | `#!/usr/bin/env bash` | 完整 CP2K 2025.2 Slurm 脚本 |
| `tests/batch/software-batch-v2/cp2k-2025.2/sub.sh` | `#!/bin/bash` | 完整 CP2K 2025.2 提交脚本；模块初始化模式见下 |
| `.agents/skills/bscc-a-hpc-workflow/templates/slurm/bscc-a-smoke.slurm` | `#!/usr/bin/env bash` | intentionally unset (partition/account/mem filled after live discovery) |
| `.agents/skills/bscc-a-hpc-workflow/templates/slurm-privacy-header.sbatch` | （片段，无 shebang） | comments + #SBATCH privacy directives + umask 077 only; not a complete script; no shebang |

**应复用的模块初始化安全模式**（来自 `tests/batch/software-batch-v2/cp2k-2025.2/sub.sh`，即与已批准资源同形状的真实成功脚本）：

```
# Do not enable nounset: BSCC Modules init references optional PAMENV.
set +u
source <MODULE_INIT>   # site module init resolved by the Skill mount mapping (exact path kept local)
module purge
module load cp2k/cp2k-2025.2-plumed
set -eo pipefail
```

该脚本中的历史标识（`-J bsm-cp252, --chdir=.../.hpc/software-batch-v2/...`）**不得复制**——隐私策略要求 `--job-name=wcl`、通用日志路径与 opaque 工作目录。

## B. 已确认的 Pipeline 侧缺陷

- 位置：`pipeline_contracts/hpc_runtime.py::render_beilong_cp2k_script at 47f05fa`
- 行为：returns privacy header + generated #SBATCH directives + bash body with no interpreter line, so Slurm rejects every generated BeiLong script
- 非提交性复现：`sbatch --test-only on the staged script -> 'The first line must start with #!'`（即上一轮暂存脚本的 `sbatch --test-only` 结果）

## C. 修复 PR 状态

- no PR in the repository currently fixes the BeiLong script renderer; the newest PRs are unrelated features. The tester/acceptance phase therefore cannot start.

## D. 修复的验收标准（供实现与后续验收使用）

1. line 1 of the rendered BeiLong script is an interpreter declaration, before the privacy header
2. privacy policy preserved: #SBATCH --job-name=wcl, generic Slurm logs under the private workspace hpc/logs/, opaque remote work directory, umask 077
3. the first #SBATCH directive follows the shebang (no directive may appear on line 1)
4. module initialization executes without nounset (set +u / no -u before sourcing the site module.sh), matching the Skill's documented PAMENV rule
5. the rendered script passes bash -n
6. resource directives come only from the approved profile (partition amd_256, 1/64/1, 16G, 00:30:00, module cp2k/cp2k-2025.2-plumed, cp2k.psmp launch, CP2K_DATA_DIR)
7. no legacy smoke job names, paths or partitions are copied
8. regression tests cover the first line, directive order, bash -n and nounset-free module init

## E. 当前本地状态（未改动）

| 项 | 值 |
|---|---|
| workflow run | `wf-13ecc4d731b54a0f` |
| package / digest | `usp-ee598f2fbcf4b47cb917` / `ee598f2fbcf4b47cb917d3f003fc2381b69c8082a912fb1ad3798c21f20042e0` |
| authorization | `usa-b1aa86a7a3d04073834942c6558a7364` |
| validation | `READY_FOR_USER_CONFIRMATION` |
| task1 / task2 / task3 | SUBMISSION_UNKNOWN (do not resubmit) / PENDING / PENDING |

实时核验：`NO_JOB_SUBMITTED`（squeue 用户/分区均空、`sacct` 无作业记录）——与上一轮一致，没有孤立或重复作业。

## F. 本轮未执行

- no manual/standalone batch script
- no extra smoke job
- no submission or resubmission (no new package, no new run)
- no source/config change of my own

## G. 修复后的恢复路径

1. use the documented user-supplied resume path on the already-authorized package only; do not create a new package or run
2. re-check scheduler and accounting evidence; require three distinct real Slurm Job IDs before reporting submission

**科学状态：NOT_ASSESSED**。未修改 main / BeiLong_HPC main / 任何产品分支。
