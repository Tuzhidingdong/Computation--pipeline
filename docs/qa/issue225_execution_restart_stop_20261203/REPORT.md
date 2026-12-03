# Issue #225 全流程重启执行：**预提交门全部检查完成；因 CI 未全绿 + 本地接口测试 2 失败，未提交任何作业**

按 Owner“从头重新执行”的指示，本轮回过头做完全部前置步骤（实时 HEAD、本地执行、复用校验、M=2 对账、能力探针）。**在提交前命中三条独立停止条件，因此没有执行任何 prepare/validate_input/submit，没有提交任何作业，没有 ENERGY，没有 smoke，没有新建包。**

## A. 实时 HEAD（重新获取，非缓存）

| 仓库/PR | 分支 | 实时 HEAD | 隔离 worktree |
|---|---|---|---|
| Pipeline PR #300 | `feat/issue295-native-hpc-callable-20261203` | `e41f8e91bd81…` | clean |
| BeiLong_HPC PR #5 | `feat/direct-callable-interface-issue-4` | `c652dc6062aa…` | clean |

两者均为重新 fetch 后确认，isolated worktree 状态 clean；未修改任何接口/契约。

## B. 本地执行（PR #300 HEAD）

| 检查 | 结果 |
|---|---|
| `compileall -q pipeline_contracts` | exit **0** |
| 接口层测试套件 | 73 passed, 2 failed, 4 subtests passed，exit **1** |

失败项（均为本地真实失败，未信任 CI 代替本地执行）：

- `tests/test_real_workflow.py::RealWorkflowArtifactLifecycleTests::test_fake_real_adapter_completes_geo_opt_energy_with_real_artifact_references`
- `tests/test_real_workflow.py::RealWorkflowArtifactLifecycleTests::test_real_workflow_resumes_known_job_id_without_second_submission`

细节：OSError [Errno 22] Invalid argument while writing a retrieved output under a path with a doubled separator on Windows; one of the two failures is exactly the resume-without-second-submission behaviour required for the M=2 recovery

## C. CI 状态

| PR | 检查数 | success | queued | failed |
|---|---|---|---|---|
| Pipeline #300 | 8 | 0 | 8 | 0 |
| BeiLong #5 | 2 | 0 | 0 | 2 |

**门结论：NOT MET - neither PR is all-success**（PR #300 的 8 个检查全部 queued；PR #5 的两个检查 `windows-powershell`、`python-and-shell` 均 failure）。

## D. 复用校验（原 Workflow/package/authorization/validation report/原始文件）

| 项 | 结果 |
|---|---|
| 包内 6 个文件 SHA-256 与清单一致 | 6/6 |
| authorization digest 重算一致 | `True`（`usa-b1aa86a7…`） |
| validation report digest 重算一致 | `True`，状态 `READY_FOR_USER_CONFIRMATION` |
| 三个 case | `cu13_M2_geo_opt.inp` (M=2), `cu13_M4_geo_opt.inp` (M=4), `cu13_M6_geo_opt.inp` (M=6) 全部 READY |
| 旧 ENERGY 包 | not confirmed, not submitted (no authorization record) |

## E. M=2 `SUBMISSION_UNKNOWN` 对账（实时只读）

- 方法：live read-only squeue for this user, sacct since the attempt date, workflow job/intent record and file directory
- `squeue` 行数 = **0**；`sacct`（自尝试日起）行数 = **0**；workflow 记录 Job ID = `None`
- 结论：**no matching Job ID exists; M=2 is NOT submitted; no duplicate submission**（not applicable - there is no Job ID to query）

## F. 能力探针（PR #5 实时 HEAD，本地、不连集群）

- `capabilities` → state `READY`，backend interface `1.0.0`，workflow revision `bscc-a-hpc-workflow@callable-1.0.0`
- supported_operations：`capabilities`, `preflight`, `prepare`, `validate_input`, `submit`, `status`, `reconcile`, `collect`
- 授权：required=True，noninteractive_submission=**ALLOWED_WITH_VERIFIED_USER_SUPPLIED_RECEIPT**（verifies the existing Pipeline USER_SUPPLIED authorization/report digests, exact case/dependency bytes, backend and resource binding）
- `reconcile`：read-only exact Slurm comment lookup; never resubmits
- `validate_input`：stages only the exact input/dependency manifest into a private temporary workspace, runs CP2K --version and --check, removes the workspace; never writes a job record or submits
- `collect`：returns same-workstation local_path only for a regular non-symlink file
- 需要本地配置：<project>/.agents/skills/bscc-a-hpc-workflow/.hpc/callable-config.json
- 注意：this supersedes the stale statement in PR #300's contract document, which recorded the then PR #5 head as lacking validate_input and denying non-interactive submission

## G. 目标运行时与资源

- CP2K `cp2k/cp2k-2025.2-plumed` / `cp2k.psmp`：`CP2K version 2025.2`（git:3158929），SHA-256 `bd84d37d0cd2eb1923cdd519314a5d899f740ac7a788ff1630f5c7668c67438e`，与上轮一致：`True`
- Owner 批准资源：partition `amd_256`、1/64/1、`16G`、`00:30:00`，account/QoS 为当前会话 live 核验值（仅本地保存）
- 架构说明：at PR #300 the resources moved out of Pipeline's runtime config into the backend-owned profile; no resource value was changed or invented

## H. 提交决定：**未提交**

- Pipeline PR #300 CI: 8 checks queued, none success
- BeiLong PR #5 CI: 2 checks failed
- local interface tests at PR #300 HEAD: 2 failures, one of them the resume-without-second-submission path

未执行：prepare, validate_input, submit, any ENERGY work, any smoke job, any new package or Run

## I. 再次提交前必须完成

1. Pipeline PR #300: fix the two Windows retrieved-path/resume failures and get all 8 CI checks green
2. BeiLong PR #5: get both CI checks green at its live HEAD
3. create the local-only callable configuration for the installed Skill (private, never published)
4. re-run the same local acceptance at the new green HEAD
5. recover M=2 through the backend's read-only reconcile operation, then submit M2/M4/M6 one at a time with squeue/sacct Job-ID verification

**科学状态：NOT_ASSESSED**。未修改 main / 任何产品分支 / 任何 PR；未写私有机器信息到 Git 或 Issue。
