# Issue #225 USER_SUPPLIED 执行尝试（Beilong 后端）：**实体机/live 探针通过、runtime.local.json 仅用已核实值写就、官方 validate 在 VERSION_COMPATIBLE 被真实 blocker 拦住**

**结论**：按 Owner 指示，本轮只做 tester-only 本地执行检查。BSCC-A Skill 已在当前 Windows 工作站安装，专用 OpenSSH/ssh-agent 配置可用，**live 登录成功**；据此仅用“实际安装的 Skill + 当前工作站 + live 观测”敲定本地 `runtime.local.json`（不模板化填充任何未知项），并跑官方 `user-supplied validate --backend beilong`。三个 deck 的 parser-only 目标机复检**全部通过**（远岸 CP2K 7.1 `--check` 成功、可执行文件 SHA-256 已记录），但全部停在 `VERSION_COMPATIBLE`：**真实 blocker = `chem-scitoolkit` 未以发行版安装，导致 linter 的 `tool_version='unknown'`**。未安装依赖、未改源码/配置、未伪造版本、未改 deck 科学设置；未 confirm、未 run、未提交任何作业。

## A. 实现 pin 与本地测试

| 项 | 值 |
|---|---|
| 实现 | PR #265 `fix/issue260-user-supplied-stabilization-20261202`，exact HEAD `8573af8f05af443c7d513f1ff7819fe39b5bcd2d`（detached worktree，clean） |
| `python -m compileall -q pipeline_contracts` | exit **0** |
| Windows contract suite（pinned commit） | 38 passed / 1 failed / 4 subtests |
| 唯一失败 | `tests/test_user_supplied.py::UserSuppliedPackageTests::test_three_cases_may_keep_independent_basis_and_dependency_closures` |
| 失败原因 | test fixture KeyError 'case-beta' at tests/test_user_supplied.py:528; resolved one commit later at PR head 163862cc (39 passed) |

## B. Beilong live 探针（只读、权限内、BatchMode）

方法：Windows OpenSSH dedicated config, alias bscc-a, BatchMode=yes, bounded ConnectTimeout, read-only commands only; SSPNET/TUN/Tailscale/WireGuard processes were recorded but never stopped or modified。

| 探针项 | 结果 |
|---|---|
| 私有 Skill 是否已安装 | 是 |
| Windows OpenSSH / ssh-agent | 可用，agent 运行中 |
| 专用配置中的预期密钥是否已加载 | 是 |
| live 登录 | 成功（whoami 校验通过，ssh exit 0） |
| 远程专用 workspace 根目录 | 存在 |
| module init 文件 | 可读且可 source |
| Slurm 工具 | sbatch, squeue, sacct, sinfo 全部可用 |
| scp | 可用 |
| Slurm 分区（live） | amd_256 (up, MaxTime UNLIMITED, 1362 nodes, 87168 CPUs, per-node memory ~256 GB); MS1; MS2; amd_test (up, 30:00 limit) |
| 账户关联（live） | 已确认 |

live CP2K 模块（节选）：

- `cp2k/7.1-icc18-lcc -> cp2k.popt, 'CP2K version 7.1' (git:e635599)`
- `cp2k/7.1-icc18-lcc-new -> cp2k.popt only`
- `cp2k/2025.1-gcc-openmpi-openblas-plumed -> cp2k.psmp present`
- `cp2k/cp2k-2025.2-plumed -> cp2k.psmp present`

选择：`cp2k/7.1-icc18-lcc` + `cp2k.popt`。理由：the decks are CP2K 7.1 inputs; the 7.1 module on this cluster installs only the cp2k.popt binary (no cp2k.psmp), and its --version prints the pinned version string。

## C. 本地 `runtime.local.json`（仅本地，不入库）

路径：`<WORKDIR>/.pipeline/runtime.local.json`，`local_only_not_committed=True`。

| 字段 | 取值 | 来源 |
|---|---|---|
| `alias` | `bscc-a` | Skill 专用配置 |
| `ssh_executable` / `scp_executable` | Windows OpenSSH（已核实存在） | 工作站 |
| `ssh_config` | 专用 SSH 配置（已核实存在） | Skill |
| `skill_root` | 已安装私有 Skill 根目录（已核实） | 实际安装 |
| `job_record_script` | `<skill_root>/scripts/bscc_a_job_record.py`（文件存在） | 实际安装 |
| `privacy_header_template` / `slurm_template` | Skill 自带模板（文件存在） | 实际安装 |
| `remote_root` / `allowed_workspace_root` | 专用私有 workspace 根（live 核实存在） | live |
| `module_init_path` | 远程 module init（live 可读、可 source） | live |
| `cp2k_executable` | `cp2k.popt` | live（7.1 模块只装该可执行文件） |
| `command_timeout_seconds` | 120 | 取实现允许范围内的确定性值 |
| 资源 profile `nodes/ntasks/cpus_per_task` | 1 / 1 / 1 | live 分区限制 + Skill smoke 模板形状 |
| `time` | `00:02:00` | Skill smoke 模板（`--time`） |
| `mem` | `4000` MB | 远低于 live 单节点内存的收敛取值（非科学设置） |
| `partition` | `amd_256` | live `sinfo`（up、无 30 分钟限制） |
| `module` | `cp2k/7.1-icc18-lcc` | live `module avail` |
| `account` | live-verified Slurm association for this user | live `sacctmgr` 关联（字面值只留本地） |

边界：no user credentials, gateway hostnames, key material or unknown fields were template-filled; anything not directly verified from the installed Skill, the workstation or a live observation was left empty。

## D. 官方 validate 实跑

命令（脱敏）：`python -m pipeline_contracts.cli user-supplied validate --package <PACKAGE> --runtime-config <WORKDIR>/.pipeline/runtime.local.json --backend beilong --resource-profile beilong-cpu --cp2k-version 'CP2K version 7.1' --structure-target-id target-cluster-321ffd8734 --output <REPORT>`

- exit code：**2**，耗时 78.6 s，`status=BLOCKED`
- `report_digest=f6f45cb57fc28cf14934e8b7d9958360c84562e64940fe49809d9f7322579fcc`，`package_digest=61f7134723e6ec20a30303f2fab89c12376cc65ea94637ce92922ed63dd5ba9f`
- `target_cp2k_version=CP2K version 7.1`，`structure_target_id=target-cluster-321ffd8734`
- `scientific_review=NOT_ASSESSED`，`scientific_approval=NOT_CLAIMED`

| deck | case | PARSED | DEPENDENCIES_RESOLVED | STRUCTURE_MATCHED | VERSION_COMPATIBLE | 状态 |
|---|---|---|---|---|---|---|
| `cu13_M2_energy.inp` | `case-001-1fa767f31f34` | PASS | PASS | PASS | **BLOCKED** | BLOCKED |
| `cu13_M4_energy.inp` | `case-002-a408f73912b3` | PASS | PASS | PASS | **BLOCKED** | BLOCKED |
| `cu13_M6_energy.inp` | `case-003-c3863ceb45c4` | PASS | PASS | PASS | **BLOCKED** | BLOCKED |

目标机 parser-only 复检证据（三个 deck 一致）：

- linter `status=passed`、`exit_code=0`、`cp2k_check_status=passed`
- 目标机输出含解析成功标记：`True`（“SUCCESS, the input could be parsed correctly.”）
- 目标机 CP2K 版本证据：`CP2K version 7.1`；可执行文件 `cp2k.popt`，SHA-256 `2e9c5af4fcf0ae4d662401a61ca713418d9cc10160d48a479f21afab12844568`
- 本地 parser 可执行文件 SHA-256 `b6aba2d93c8c9c1dceb05998cbbb9be20618af9e83a7d8550cecf8117cf32b5e`；`tool_name=chem-scitoolkit.cp2k.validate_cp2k_input+target-CP2K---check`；依赖文件检查数 2
- **`tool_version=unknown`** ← 唯一不合格项

## E. 第一个真实 blocker

**位置**：official USER_SUPPLIED validate -> per-deck VERSION_COMPATIBLE

**现象**：all three decks: PARSED / DEPENDENCIES_RESOLVED / STRUCTURE_MATCHED = PASS, VERSION_COMPATIBLE = BLOCKED; single blocker 'target CP2K executable --check/parser/version evidence is incomplete or failed'

**根因**：RealCSTAdapter reports tool_version 'unknown' because _package_version('chem-scitoolkit') uses importlib.metadata.version, and the pinned chem-scitoolkit source checkout is consumed from source rather than installed as a distribution in the running venv. The linter's verification requires a tool_version that is neither empty nor 'unknown', so the gate can never pass on this workstation.

代码位置：
- `pipeline_contracts/real_adapters.py: RealCSTAdapter.chem_scitoolkit_version = _package_version('chem-scitoolkit')`
- `pipeline_contracts/real_adapters.py: _package_version returns 'unknown' on importlib.metadata.PackageNotFoundError`
- `pipeline_contracts/user_supplied.py: linter_verified requires tool_version not in {'', 'unknown'}`

证据：`tool_version_observed=unknown`、pinned `pyproject.toml` 声明版本 `0.1.0`、发行版是否安装 `False`。

为“通过”而未做的事：no dependency installation, no source/config edit, no fake version string, no weakened gate, no deck or scientific-setting change。

## F. 未执行阶段

- user-supplied confirm --confirm-exact-package
- user-supplied run --authorize-submit
- any Slurm submission, Workflow Run, task/job ID
- any CP2K execution, DFT, geometry relaxation, MACE/xTB
- any Data_analysis Artifact registration or approval
- any Owner DecisionRecord, Model Approval or Freeze

## G. 远端卫生与字节不变

- validate 每个 deck 的远端暂存目录已由实现自身清理，**新增残留 0 个**；the validate's per-deck staging directories under the private workspace were removed by the implementation's own cleanup; the only remaining entry is a historical job directory from the earlier Skill record (2026-11-13), which was not touched。
- 包内文件 SHA-256 与上轮导入时逐字节一致；原始 producer-run 结构、原始 preview deck、原始数据文件均未改动（重新哈希相符）。
- 未改动任何 deck 的 `CHARGE`/`MULTIPLICITY`/坐标/晶格/DFT 设置。

**科学状态：NOT_ASSESSED**（parser 通过不代表科学有效；执行授权与科学标准均未取得）

## H. 最小下一步

1. Make the chem-scitoolkit version discoverable for the pinned source checkout (install the distribution metadata, or derive the version from the checkout's pyproject.toml) so the existing linter gate can report a real tool_version.
2. Then re-run only the official validate on the same immutable package; if it reaches READY_FOR_USER_CONFIRMATION, present the complete package/report/runtime digest list for an explicit Owner authorization before any confirm/run.

## I. 精确命令与退出码（脱敏）

| 命令 | 退出码 |
|---|---|
| `python -m compileall -q pipeline_contracts`（pinned worktree） | 0 |
| `python -m pytest -q tests/test_user_supplied.py tests/test_hpc_runtime.py tests/test_calculation_input_backend.py tests/model_plugins/structure/test_user_supplied_structure_generic.py` | 1（38 passed / 1 failed / 4 subtests） |
| BSCC-A live 探针（专用配置、BatchMode、只读） | 0 |
| `user-supplied validate --backend beilong --resource-profile beilong-cpu` | **2** |
| `user-supplied confirm` / `user-supplied run` | **未执行** |

未上传任何私有 SSH 信息、域名、私钥/known_hosts 内容、本地绝对路径或原始日志；账户字面值只保留在本地私有报告中。
