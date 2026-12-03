# Issue #225 真机算力提交验收：后端只读验收全部通过；`prepare`/`submit` **未执行**（main 无 USER_SUPPLIED 执行入口 + 旧授权在 main 上失效 + M=2 无法经后端对账）

tester-only；在独立隔离 worktree 中按 Owner 顺序执行，命中首个产品级阻塞即停。**未提交任何 Slurm 作业；未执行 prepare/submit；无 ENERGY、无 smoke；未新建包/Run/授权；未改任何源码/测试/依赖/配置值。**

## A. 隔离与实时 HEAD

| 仓库 | 实时 HEAD | 说明 |
|---|---|---|
| Pipeline `main` | `1a18e94f0efcbb645ca1a178070dffd6025d0a8c` | Owner 给定 `93cbce1ed8bd0099d4a7b7636c42223dd459bb2e` 经实时 fetch 核实一致；本轮执行期间 main 前移（PR #312 (docs-only: README.md, STATUS.md; 2 files, +18/-4); no change under pipeline_contracts/, tests/, docs/, .github/, .pipeline/, projects/）；隔离 worktree 已同步到实时 HEAD，代码零差异 |
| BeiLong_HPC PR #5 | `f55572e0701a0a943887d172155aa873047b666d` | `feat/direct-callable-interface-issue-4`，与 Owner 给定一致；较上轮 `c652dc6` 新增 6 个提交 |

两个 worktree（`cp225_main_wt` / `bl225_pr5_wt`，均为本任务专属目录）全程 clean；未触碰任何 #276 相关的 worktree、进程或临时目录；SSH / Tailscale / SSPNET 配置原状。

## B. CI 与本地验收

| 对象 | CI | 本地 |
|---|---|---|
| PR #5 `f55572e0701a` | 2/2 success | `unittest discover -s tests/unit` → 50 tests OK；接口 `py_compile` OK |
| Pipeline `main`（`93cbce1e` 与 `1a18e94f`） | 合并提交本身无 check-run；PR #311 head 7/7、PR #310 head 8/8 success；PR #311 head 的树与 `93cbce1e` 合并提交的树完全相同 | `compileall` exit 0；7 文件接口套件 **76 passed, 4 subtests passed**（上轮 PR #300 head 为 73 passed, 2 failed (two Windows path failures; both fixed on main)） |

注：PR #309 head（Wave 1）有一个失败且未重跑的工作流运行：Issue 256 Structure to Data_analysis Artifact bridge (run 47049813864; jobs linux + native-windows; attempt 1; not re-run on that head)；其余检查名最新结论均为 success。

## C. callable-config 与复用校验

- 沿用本地已配好的 `.hpc/callable-config.json`，逐字节复制到隔离 worktree（SHA-256 `eccac819c8458a9145e16f6cba65ad902a689ad8beece793cebce1642e27fc3a`；git 忽略；私有，不发布）。profile `beilong-cpu`：module `cp2k/cp2k-2025.2-plumed` / `cp2k.psmp`（期望版本 `2025.2`），partition `amd_256`、1 node / 64 tasks / 1 CPU、`16G`、`00:30:00`，account 为私有值（仅本地）。**与 Owner 批准资源逐项一致**。
- 包 `usp-ee598f2fbcf4b47cb917`（digest `ee598f2fbcf4b47c…`）：6/6 个文件 SHA-256 与清单一致；授权 `usa-b1aa86a7…`（digest `5f6dd614a8a562f0…`）重算一致；校验报告 `fddbe8f0b31a98b1…` 重算一致，状态 `READY_FOR_USER_CONFIRMATION`，M=2/4/6 三 case 均 READY。
- 旧 ENERGY 包 `usp-61f7134723e6ec20a303`：无授权记录，未校验、未 prepare、未提交；本轮无任何 smoke/ENERGY 操作。

## D. M=2 只读对账

- 实时 Slurm（只读）：`squeue` 0 行；`sacct`（自 2026-12-02）0 行；曾使用 round-C 暂存目录的作业数 0。round-C 的暂存目录（still present in the private jobs namespace）未触碰。
- Pipeline 侧（main HEAD 对 DB 副本只读 `status`，原 DB 未动）：workflow `wf-13ecc4d731b54a0f` = `SUBMISSION_UNKNOWN`；M=2 task `case-001-253a072e1a5d-c845ec223916` = `SUBMISSION_UNKNOWN`，job_id = 空；M=4/M=6 = `PENDING`/`PENDING`。
- 后端只读 `reconcile` → **`BACKEND_JOB_REFERENCE_REQUIRED (exit 2)`**：the round-C attempt was made by the retired Pipeline-owned runtime (hpc_runtime.py, removed on main); it produced no BeiLong job/prepared/record reference and no invocation intent exists in any BeiLong ledger。
- 结论：**M=2 was never submitted (no Slurm job exists); the Pipeline record stays SUBMISSION_UNKNOWN and cannot be reconciled or advanced by the backend-owned path**。未重投。

## E. 后端只读验收（PR #5 实时 HEAD；请求由 Pipeline main 自带 `BackendCallableHpcAdapter` 构造）

- `capabilities` → `READY`；interface `1.0.0`；revision `bscc-a-hpc-workflow@callable-1.0.0`；operations：`capabilities`, `preflight`, `prepare`, `validate_input`, `submit`, `status`, `reconcile`, `collect`；noninteractive_submission = `ALLOWED_WITH_VERIFIED_USER_SUPPLIED_RECEIPT`。
- `preflight`（无包）→ `READY`，diagnostics = []。
- `validate_input`：M=2 **VALIDATED**（69s）、M=4 **VALIDATED**（52s）、M=6 **VALIDATED**（62s）；CP2K `2025.2`，`module://cp2k%2Fcp2k-2025.2-plumed/cp2k.psmp`，SHA-256 `bd84d37d0cd2eb1923cdd519314a5d899f740ac7a788ff1630f5c7668c67438e`（与授权报告绑定的可执行身份一致：True），`cp2k_check_status = passed`。
- 副作用核查：job record 0、batch script 0、远端校验临时目录残留 0；之后 `squeue` 0 行、`sacct` 0 行。

## F. 三个 case 的真实阶段

| case | Pipeline 状态 | validate_input | prepare | submit | Slurm Job ID |
|---|---|---|---|---|---|
| M=2 | SUBMISSION_UNKNOWN (round C; unchanged) | **VALIDATED** | NOT_PERFORMED | NOT_PERFORMED | 无 |
| M=4 | PENDING | **VALIDATED** | NOT_PERFORMED | NOT_PERFORMED | 无 |
| M=6 | PENDING | **VALIDATED** | NOT_PERFORMED | NOT_PERFORMED | 无 |

## G. 阻塞点（精确）

### B1 [blocking] main has no reachable product entry for the USER_SUPPLIED execution lifecycle

- top-level CLI command set on main: project, compile-docx, compile-v41-docx, compile-v41-intake, confirm-manifest, resolve-v41-planning, compile-calculation-plan, plan, validate, preflight, run, status, resume, report; no `user-supplied`
- `user-supplied {import,validate,confirm,run,resume}` existed on the PR #300 branch head e41f8e91 and was dropped in merge commit e76828b (PR #300 into the Wave 2 release branch, merged via PR #310)
- docs/USER_SUPPLIED_CP2K_WORKFLOW.md on main still documents 5 `cli user-supplied` commands
- non-test callers on main: UserSuppliedRealCP2KWorkflowAdapter = 0, UserSuppliedPackage.build_workflow = 0, UserSuppliedPackage.confirm_execution = 0, WorkflowController.create_user_supplied = 0, BackendCallableHpcAdapter.validate_user_supplied_input = 0 (only inside the unwired adapter class)
- project start-input --mode STRUCTURE_AND_INPUTS is intake only (hpc_submission_attempted=false; does not pass target_cp2k_version/package_linter/package_store_root; creates a new Project Run)
- project execute-prepared-inputs is the Pipeline-generated route (requires MODEL_APPROVAL, MODEL_ARTIFACT_FREEZE, CALCULATION_PLAN) and builds an authorization object without `receipt`
- top-level run/resume build only the base RealCP2KWorkflowAdapter (no USER_SUPPLIED handoff verification); project resume is mock-only

### B2 [blocking] the reused authorization cannot pass the product's own gate on main

- UserSuppliedPackage.verify_execution_authorization -> `execution authorization is stale for this runtime/backend/resource configuration` for the existing runtime config and for any new-schema (protocol/command) config
- authorization execution_binding.runtime_config_sha256 = 9d52f6265d777bd9...; reproducible only with the PR #281 loader plus the injected `execution` block (match=true)
- PR #300/main load_runtime_config adds `command: []` to every backend profile, so the same unchanged file digests to e67369a1... (without execution block) / a37a14e4... (with it)
- the existing config has hpc_backends.beilong.command = [] -> validate_runtime_for_backend fails: `has no native callable command; expected ... command as a non-empty argv array`
- a compliant new-schema config necessarily has a different digest, so reuse of usa-b1aa86a7... is impossible on main; a re-validation/re-confirmation under the current loader would produce a new authorization digest, which was not requested

### B3 [blocking] M=2 SUBMISSION_UNKNOWN cannot be reconciled by the backend-owned path

- backend `reconcile` -> BACKEND_JOB_REFERENCE_REQUIRED; no BeiLong job/prepared/record reference and no invocation intent exist for the round-C attempt
- no migration exists for SUBMISSION_UNKNOWN records created by the retired Pipeline-owned runtime
- live Slurm evidence: no job exists; nothing was resubmitted

### N1 [note] documentation and portability observations (not the cause of this stop)

- docs/NATIVE_HPC_CALLABLE_CONTRACT_V1.md and docs/REAL_CP2K_HPC_INTEGRATION.md on main still cite superseded PR #5 heads and state that BeiLong lacks validate_input / denies non-interactive submission; live PR #5 HEAD advertises all of it
- PR #5 bscc_a_interface.py hard-codes the cluster username and private remote root as module constants (repo-wide convention, 26 files); `reconcile_remote` queries Slurm with that literal instead of the session user - harmless on this workstation, non-portable elsewhere
- PR #309 head carries one failed workflow run (Issue 256 bridge) that was not re-run; main merge commits have no check-runs of their own

## H. 提交决定：**未提交**

已执行：capabilities, preflight (no package), validate_input x3 (read-only), reconcile probe for M=2 (read-only, refused)。

未执行：prepare, submit, status, collect, any ENERGY or smoke work, any new package/Run/authorization, any edit to source/tests/dependencies or to configured values, any change to SSH/Tailscale/SSPNET configuration。

## I. 再次提交前必须完成

1. restore a product entry on main for the USER_SUPPLIED lifecycle (CLI or project route) that drives validate_input -> prepare -> submit through UserSuppliedRealCP2KWorkflowAdapter with a receipt-bearing authorization
2. decide how the existing authorization is to be used: migrate the loader-dependent runtime_config_sha256 binding, or explicitly re-validate/re-confirm under the current loader (new authorization digest)
3. decide the fate of the round-C M=2 SUBMISSION_UNKNOWN record (live evidence shows no job was ever submitted): migrate it or authorize a fresh start through the backend-owned path
4. align docs/USER_SUPPLIED_CP2K_WORKFLOW.md, NATIVE_HPC_CALLABLE_CONTRACT_V1.md and REAL_CP2K_HPC_INTEGRATION.md with main
5. re-run this local acceptance at the new green HEAD before the first prepare/submit

**科学状态：NOT_ASSESSED**。`--check` 通过只代表目标可执行文件能解析输入，不构成收敛性或科学性结论。
