# Issue #225 — Owner-authorized USER_SUPPLIED execution attempt（tester-only）：package 已导入并本地验证，提交被缺失的 backend/runtime 配置阻断

**结论：按 Owner 最新指令在 PR #265 的 pinned commit 上完成本地验收；新建 USER_SUPPLIED package 导入成功、deck 副本仅移除 preview marker 一行、本地 parser 与几何一致性预检全部通过；但官方 validate 阶段因本机没有可用的目标 backend/runtime 配置而 fail-closed，因此**未确认、未提交、未进入任何队列**。本次执行尝试不构成科学批准，结果科学有效性仍为 NOT_ASSESSED。**

执行者：本机 Windows Local Agent，tester-only。未改任何源码/测试/配置/依赖/BAT；未合并 PR #265；未推送产品分支；未提交 Owner DecisionRecord；未调用 CP2K/DFT；未 SSH/SCP/Slurm/HPC；未注册 Artifact；未 Approval/Freeze。

## A. 代码基线与本机测试

| 项 | 值 |
|---|---|
| worktree（脱敏） | `<TEMP>/opencode/cp265_wt`（detached，clean） |
| pinned commit（Owner 指令） | `8573af8f05af443c7d513f1ff7819fe39b5bcd2d`（PR #265 分支 `fix/issue260-user-supplied-stabilization-20261202`） |
| PR #265 head（fetch 时） | `163862ccd4992c9c56d67efbf7d0a4a081cd71f0`（pinned commit 为其祖先） |
| `compileall -q pipeline_contracts` | **exit 0** |
| Windows contract suite（pinned commit） | **38 passed, 1 failed, 4 subtests**（exit 1） |
| 唯一失败 | `test_three_cases_may_keep_independent_basis_and_dependency_closures`（fixture 断言与命名 deck case 对齐问题，`KeyError`；正是 pinned commit 自身提交信息所处理的夹具对齐） |
| 同一 suite（PR head `163862cc`） | **39 passed, 4 subtests**（exit 0）——两 commit 间仅差测试断言，实现契约相同 |

## B. 新建 USER_SUPPLIED package（原件只读）

- 官方 CLI `user-supplied import`：**exit 0，`IMPORTED`，`source_kind=USER_SUPPLIED`，3 个独立 deck case**，`scientific_review=NOT_ASSESSED`
- 结构：原始 producer-run 结构文件的逐字节副本（原件 SHA/size 复验不变）
- deck 副本：与原三份 preview 的**唯一差异是各移除一行 `# PREVIEW_NOT_FOR_EXECUTION` 标记**（行级 diff 验证：无其他注释、关键字、数值、坐标、结构或依赖内容改动）；`IDEALIZED_UNRELAXED_NOT_APPROVED` 状态头保留
- 原始 preview 文件与原始结构文件运行后复验 SHA 不变（原件只读）
- 依赖：deck 引用的两个本地 CP2K 数据文件的逐字节副本（size/digest 与此前发布值一致）
- 这与 #265 工作流文档一致：不得删除旧 preview 文件中的 marker，而是新建单独复核的 input package——原件未改写

## C. 本地技术预检（仅 parser/结构一致性，非计算）

- `cp2klint`（cp2k-input-tools 0.9.3）对三份 deck 副本：**全部 exit 0**（"All done! Happy calculating!"）
- 结构读回：13 Cu、PBC false
- deck↔结构一致性：元素顺序一致；全体原子单一共同刚性平移；团内距离最大变化 2.7e-15 Å；有限立方执行盒与 PERIODIC NONE 保持
- 注：这些是技术性 parser 检查，不是科学验证

## D. 官方 validate 阶段 —— 环境 blocker（fail-closed）

- 命令：`user-supplied validate --package … --runtime-config … --backend ucas --resource-profile ucas-cpu --cp2k-version … --structure-target-id target-cluster-321ffd8734 --output …`
- **exit 1，`RuntimeConfigError: Real execution configuration not found`**（本机不存在 `.pipeline/runtime.local.json`）
- 环境事实（均本机核验）：
  - USER_SUPPLIED 执行器仅支持 `ucas`/`beilong` 两个 Slurm/HPC backend（SSH/SCP），**无本地 backend**
  - 两个 backend 均未配置（无 ssh/scp 可执行、alias、remote root、skill root、job record script、Slurm account）
  - 本机没有 CP2K 可执行文件（仅有 CP2K data 目录）
- 按 Owner 指令作为环境 blocker 报告；未猜值、未伪造配置、未假装提交

## E. 未执行的阶段（fail-closed）

- `user-supplied confirm --confirm-exact-package`：未运行（validate 未产出 READY_FOR_USER_CONFIRMATION 报告）
- `user-supplied run --authorize-submit`：**未运行**——无调度提交、无 Workflow Run、无 task/job ID、未进入任何队列
- 未 CP2K/DFT 执行、未弛豫、未 MACE/xTB、未 SSH/SCP/Slurm/HPC、未注册 Data_analysis Artifact、未 Approval/Freeze、未提交 Owner DecisionRecord
- 未伪造 CandidateSet/ModelRecipe/Owner Approval/Freeze，未弱化门、未绕过执行层 lock/duplicate-submit/输出校验
- 未改源码/测试/配置/依赖/BAT，未推送产品提交，未合并 PR #265

## F. 科学状态

NOT_ASSESSED——语法检查/parser PASS/成功的调度执行均不构成科学批准；本次执行授权尝试亦不代表科学批准。

## G. 最小下一步

1. 提供可用的目标 backend/runtime 配置（启用的 backend：ssh/scp、skill root、job record script、Slurm account，及可达的目标 CP2K 版本/可执行），再跑官方 validate。
2. validate 产出 READY_FOR_USER_CONFIRMATION 后，按 Owner 授权对确切的 package/report/runtime digest 执行 `user-supplied confirm --confirm-exact-package`，再显式 `user-supplied run --authorize-submit`。
3. 可选择在 PR head `163862cc` 上重跑同一验收（该 commit 上 Windows contract suite 全绿）。

按 Owner 要求，本报告与 evidence.json 仅含脱敏状态（阶段结论、exit code、blocker 类别、代码分支/commit、测试结论），不含体系参数、文件摘要/digest、绝对路径、原始日志。
