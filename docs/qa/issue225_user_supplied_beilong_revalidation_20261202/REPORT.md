# Issue #225 USER_SUPPLIED 再验证（PR #281 HEAD `47f05fa`）：**目标机发现 PASS + 本地验收 PASS + 版本修复确认；在“资源依据” blocker 处停止，未跑 validate**

**结论**：按 Owner 指示执行三步。① 只读 live 发现完成：CP2K 2025.2 的 `cp2k.psmp`、精确版本串、可执行文件 SHA-256 已记录，**三个不可变 deck 的目标机 parser-only 复检全部通过**（未使用 CP2K 7.1 回退）。② PR #281 必需 CI 全绿后，在隔离 worktree 上跑本地验收：compileall exit 0、验收套件 **41 passed / 4 subtests**、版本发现测试 **5 passed**；并实测 `my_sci_toolkit.__version__` → `('0.1.0', 'module.__version__')`，`tool_version` 不再为 unknown，未知版本仍 fail-closed。③ 在跑官方 validate 前发现**没有已批准/当前的资源依据**（现存两条作业记录均为 `purpose=smoke`，无含资源的项目配置），按“不得猜测”的规则**停在该 blocker 并上报**；未确认、未提交、未跑任何计算。

## A. 实现 pin 与 CI

| 项 | 值 |
|---|---|
| PR | #281 `fix/issue280-source-module-version-detection-20261202` |
| exact HEAD | `47f05fa6b9a28daf11b88e87b646ddef5f6893d1`（隔离 worktree，clean） |
| commit | test: cover lazy source version discovery and provenance |
| CI `user-supplied-windows-paths` | completed / **success** |
| CI `contract-tests` | completed / **success** |

## B. Beilong 只读目标机发现（CP2K 2025.2 优先，无 7.1 回退）

- 模块：`cp2k/cp2k-2025.2-plumed`；可执行文件：`cp2k.psmp`；`--version`：**CP2K version 2025.2**（git:3158929）
- 可执行文件 SHA-256：`bd84d37d0cd2eb1923cdd519314a5d899f740ac7a788ff1630f5c7668c67438e`
- 方法：live read-only probe with the dedicated SSH config, BatchMode, bounded timeouts; the three immutable USER_SUPPLIED decks plus the package's own basis/potential files were staged into an opaque private run directory, CP2K_DATA_DIR pointed at that directory, and only the target CP2K parser-only --check was executed。

三个不可变 deck 的目标机 parser-only 复检：

| deck | exit code | 解析成功标记 |
|---|---|---|
| `cu13_M2_energy.inp` | 0 | SUCCESS, the input could be parsed correctly. |
| `cu13_M4_energy.inp` | 0 | SUCCESS, the input could be parsed correctly. |
| `cu13_M6_energy.inp` | 0 | SUCCESS, the input could be parsed correctly. |

- 暂存文件 SHA-256 与不可变包逐字节一致：`True`
- 暂存清理：`CLEAN_OK`；新增远端残留 **0**；历史作业目录未触碰：`True`

## C. PR #281 本地验收

| 命令 | 退出码 | 结果 |
|---|---|---|
| `python -m compileall -q pipeline_contracts` | **0** | 无输出 |
| `python -m pytest -q tests/test_user_supplied.py tests/test_hpc_runtime.py tests/test_calculation_input_backend.py tests/model_plugins/structure/test_user_supplied_structure_generic.py` | **0** | 41 passed, 4 subtests passed |
| `python -m pytest -q tests/test_real_adapters.py -k 'version or chem_scitoolkit or toolkit_version or lazy'` | **0** | 5 passed, 15 deselected |

说明：`tests/test_real_adapters.py::DataAnalysisRealAdapterTests (6 tests)` 有 6 个失败，原因为these Data_analysis-adapter tests require a configured Data_analysis API; they are outside the acceptance list and unrelated to source version discovery；不在本次验收清单内，与版本发现无关。

## D. 版本修复确认

- 实际加载的 `my_sci_toolkit.__version__` = **0.1.0**
- `_resolve_package_version('chem-scitoolkit', module_name='my_sci_toolkit')` = (`0.1.0`, `module.__version__`）
- `RealCSTAdapter` 报告 `chem_scitoolkit_version=0.1.0`，`chem_scitoolkit_version_source=module.__version__` → `tool_version` 合格：`True`
- 未知版本仍 fail-closed：**True**（机制：_resolve_package_version('chem-scitoolkit', module_name='my_sci_toolkit') prefers installed distribution metadata, then the already-loaded module's __version__ (source 'module.__version__'), and otherwise returns ('unknown','unavailable'); _declared_module_version rejects non-string, empty and 'unknown' tokens）

## E. 官方 validate：未运行

原因：no approved/current resource basis exists, so validate_runtime_for_backend could not be satisfied without guessing

## F. 第一个 blocker：没有已批准/当前的资源依据

规则：only a current project config or a verifiable existing approved resource record may be used; smoke-template-derived values are not valid and unknown values must not be guessed

| 调查项 | 结果 |
|---|---|
| 当前含资源的项目配置 | **不存在**（`.pipeline/` 目录均不存在；模板里 account/partition/root 均为空） |
| 既有作业记录 | job `12477543`（purpose=smoke, status=FAIL）; job `12479862`（purpose=smoke, status=PASS） |
| live 分区事实 | up, MaxTime=UNLIMITED, TotalNodes=1362, TotalCPUs=87168, ~256000 MB/node, OverSubscribe=NO |
| 账户/QoS 关联 | live-verified for this user (literal values recorded locally only) |

Skill 自身定义“Purpose defaults to smoke. Set production explicitly only for real scientific calculations.”，因此现存两条 smoke 记录**不构成已批准的生产资源依据**。为避免猜测，在此停止。

供 Owner 一次性决策的候选证据（仅此一条 PASS smoke 记录，未采用）：

| 字段 | 值 |
|---|---|
| job_id | `12479862` |
| module | `cp2k/cp2p-placeholder` |
| partition | `amd_256` |
| nodes | `1` |
| ntasks | `64` |
| cpus_per_task | `1` |
| memory_requested | `16G` |
| time_limit | `00:30:00` |

需要的决策：explicitly approve a resource basis (partition, account/QoS, nodes/ntasks/cpus, memory, time) for the Cu13 ENERGY decks, or supply the current project configuration。

## G. 未执行阶段

- official validate for the three decks (stopped at the resource-basis blocker)
- user-supplied confirm --confirm-exact-package
- user-supplied run --authorize-submit
- any Slurm submission, Workflow Run, task/job ID
- any CP2K calculation, DFT, geometry relaxation, MACE/xTB
- any Data_analysis Artifact registration or approval
- any Owner DecisionRecord, Model Approval or Freeze

## H. 字节与边界

- 包摘要 `61f7134723e6ec20a30303f2fab89c12376cc65ea94637ce92922ed63dd5ba9f`；包内文件未变：`True`；原始结构与原始 preview deck 未变：`True`
- 未改动任何 deck 的科学设置/坐标/依赖。
- **科学状态：NOT_ASSESSED**
- 未修改 main、未合并 PR；本轮只是 revalidation。

## I. 最小下一步

1. Owner approves a resource basis (or supplies the current project configuration).
2. Update only the local runtime target/module/executable to CP2K 2025.2 / cp2k.psmp and the approved resources, then run the official validate for all three immutable cases.
3. Revalidation only: no confirm, no run, no sbatch, no CP2K calculation, even if all cases reach READY_FOR_USER_CONFIRMATION.
