# Issue #225 GEO_OPT 提交尝试（Owner 已授权）：**三个 GEO_OPT 包 validate READY + 授权完成；提交被 sbatch 拒绝（生成的批处理脚本缺少解释器行），未产生任何作业**

**结论**：按 Owner 7348413565 只做三个 GEO_OPT（ENERGY 轨道已取消）。三个不可变 ENERGY deck 生成三个 GEO_OPT successor deck（唯一科学改动 `RUN_TYPE ENERGY`→`GEO_OPT`，`&MOTION/&GEO_OPT/OPTIMIZER BFGS` 取自 pinned chem-scitoolkit builder，轨迹 `&PRINT` 取自实现自身的 GEO_OPT 输出请求，未添加任何其它控制），导入为独立包 `usp-ee598f2fbcf4b47cb917`，官方 validate **三个 case 全部 READY_FOR_USER_CONFIRMATION**（PARSED/DEPENDENCIES_RESOLVED/STRUCTURE_MATCHED/VERSION_COMPATIBLE 全 PASS，目标机 CP2K 2025.2 `--check` 通过并记录可执行文件 SHA-256），随后 `confirm --confirm-exact-package` 得到 `AUTHORIZED_FOR_EXECUTION`，再执行 Owner 授权的 `run --authorize-submit`。
**结果：** 第一个 task 到 `SUBMISSION_UNKNOWN`，实时核验（squeue/sacct/日志）证明**没有任何 Slurm 作业被创建**；根因是对暂存脚本做 `sbatch --test-only`（干跑，不提交）返回 `The first line must start with #!`，即 `render_beilong_cp2k_script` 生成的批处理脚本缺少解释器行。未改源码、未手写脚本、未重投、未提交 ENERGY、未跑任何计算。

## A. GEO_OPT successor deck（原 ENERGY deck 未改动）

| 新 deck | 大小 | SHA-256 | MULTIPLICITY |
|---|---|---|---|
| `cu13_M2_geo_opt.inp` | 2467 | `3d62696cc34bcd87916a2fc6c3fae3767c70dfd599cfac63664cbf428db1efb2` | 2 |
| `cu13_M4_geo_opt.inp` | 2467 | `72cc52cb3caeb519173ff0bef370d8beda66f1b1e4f47a7726ade241964d3312` | 4 |
| `cu13_M6_geo_opt.inp` | 2467 | `1944e036b244dfb68ce0c2652641240ebdb52f2cf30a3b1a02c782f2af2872d5` | 6 |

- 唯一科学改动：RUN_TYPE ENERGY -> RUN_TYPE GEO_OPT
- `&MOTION/&GEO_OPT` 来源：chem-scitoolkit build_from_structure @ 2f5a65d6: &MOTION/&GEO_OPT/OPTIMIZER BFGS, no other optimizer control
- 轨迹输出来源：pipeline_contracts/real_workflow.py GEO_OPT output request (optimized_structure.xyz, EACH GEO_OPT 1)
- 未添加：convergence thresholds, MAX_ITER, constraints, cell changes, SCF or method changes
- 原 ENERGY deck / 原始结构 / 原始数据文件字节未变：`True`；原 ENERGY 包无任何授权记录（未被确认、未被提交）

## B. 目标与资源（Owner 批准的依据）

| 项 | 值 |
|---|---|
| 模块 / 可执行文件 | `cp2k/cp2k-2025.2-plumed` / `cp2k.psmp` |
| `--version` | CP2K version 2025.2 |
| 可执行文件 SHA-256 | `bd84d37d0cd2eb1923cdd519314a5d899f740ac7a788ff1630f5c7668c67438e` |
| partition / nodes / ntasks / cpus-per-task | amd_256 / 1 / 64 / 1 |
| mem / time | 16G / 00:30:00 |
| account/QoS | live-verified for this user (literal values kept local) |
| 无 7.1 回退 | `True` |

## C. Import / Validate / Confirm

| 步骤 | 退出码 | 结果 |
|---|---|---|
| `user-supplied import` | 0 | `IMPORTED`，package `usp-ee598f2fbcf4b47cb917`，digest `ee598f2fbcf4b47cb917d3f003fc2381b69c8082a912fb1ad3798c21f20042e0` |
| `user-supplied validate --backend beilong` | 0 | **READY_FOR_USER_CONFIRMATION**，report digest `fddbe8f0b31a98b129634075a35453e609c8dc4be0e3b8eb0186e2c1df3ee01a` |
| `user-supplied confirm --confirm-exact-package` | 0 | **AUTHORIZED_FOR_EXECUTION**，`usa-b1aa86a7a3d04073834942c6558a7364` |

三个 case：

| case | deck | PARSED | DEPENDENCIES_RESOLVED | STRUCTURE_MATCHED | VERSION_COMPATIBLE | 状态 |
|---|---|---|---|---|---|---|
| `case-001-253a072e1a5d` | `cu13_M2_geo_opt.inp` | PASS | PASS | PASS | PASS | READY_FOR_USER_CONFIRMATION |
| `case-002-cba688e84744` | `cu13_M4_geo_opt.inp` | PASS | PASS | PASS | PASS | READY_FOR_USER_CONFIRMATION |
| `case-003-c65e16af1ead` | `cu13_M6_geo_opt.inp` | PASS | PASS | PASS | PASS | READY_FOR_USER_CONFIRMATION |

linter：`passed` / exit 0；`tool_version=0.1.0`（source `module.__version__`）；目标 CP2K `--check` passed，含 `SUCCESS, the input could be parsed correctly.`；可执行文件 SHA-256 `bd84d37d0cd2eb1923cdd519314a5d899f740ac7a788ff1630f5c7668c67438e`。

## D. 授权提交与实时核验

- `user-supplied run --authorize-submit` → exit 1，workflow run `wf-13ecc4d731b54a0f`，独立 task 数 3。

| task | 操作 | 状态 | Job ID |
|---|---|---|---|
| `case-001-253a072e1a5d-c845ec223916` | cp2k.geo_opt | **SUBMISSION_UNKNOWN** | None |
| `case-002-cba688e84744-d9d86a0b26da` | cp2k.geo_opt | **PENDING** | None |
| `case-003-c65e16af1ead-f565b5b6f268` | cp2k.geo_opt | **PENDING** | None |

第一个 task 的实现记录错误：`The sbatch response was lost and no matching job could be reconciled by its unique working directory. The workflow is SUBMISSION_UNKNOWN; do not resubmit.`

实时核验（不使用 CLI 退出码当作提交证据）：

- `squeue -u <user>`：empty (header only)
- `squeue -p amd_256`：empty
- `sacct`：no job records
- Slurm 日志：no new Slurm stdout/stderr in the private logs directory
- 远端暂存目录：deck + BASIS/POTENTIAL + rendered job.slurm present; no cp2k output

非提交性诊断：`sbatch --test-only job.slurm (dry run, no submission)` → `sbatch: error: This does not look like a batch script. The first line must start with #! followed by the path to an interpreter.`

## E. 第一个真实 blocker

- 类别：`IMPLEMENTATION_DEFECT_SCRIPT_INTERPRETER_LINE`，位置：USER_SUPPLIED run -> Skill submit -> sbatch
- 根因：render_beilong_cp2k_script (pipeline_contracts/hpc_runtime.py at commit 47f05fa) returns privacy-header + #SBATCH directives + body with no interpreter line, so Slurm rejects every generated BeiLong batch script with 'The first line must start with #!'.
- 后果：sbatch exits non-zero, no Job ID is printed, and the implementation's reconciliation cannot find a job -> SUBMISSION_UNKNOWN, 'do not resubmit'.
- 未做：no source/config edit, no hand-authored batch script, no resubmission, no ENERGY task, no extra smoke job

## F. 未执行

- any successful Slurm submission (no job ID exists)
- any CP2K calculation, DFT, geometry relaxation, MACE/xTB
- tasks 2 and 3 were never attempted after task 1 reached SUBMISSION_UNKNOWN

**科学状态：NOT_ASSESSED**。未提交 ENERGY、未跑额外 smoke、未修改 main/合并 PR。

## G. 最小下一步（线上）

1. Add the interpreter line (e.g. '#!/bin/sh') as the first line of the rendered BeiLong script in render_beilong_cp2k_script, keeping the privacy header and all directives.
2. Then recover with 'user-supplied resume' on the already-authorized package (never a fresh run) so the SUBMISSION_UNKNOWN task reconciles without duplicate submissions.
3. Re-verify live queue/accounting records before reporting any task as submitted.
