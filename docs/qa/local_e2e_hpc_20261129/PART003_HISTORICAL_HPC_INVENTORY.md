# Part 003 历史 HPC 计算实例只读盘点（PR #1 `issuecomment-7251599075` / PR #20 `issuecomment-7251599489`）

本轮**只盘点、不下载、不修改、不重跑、不提交**。未连接传输通道以外写操作，未读取私钥/SSH config/runtime JSON/账号机密；报告中不含主机名、用户名、私有绝对目录、原始日志片段、轨迹或原始计算数据。交付后停止，等待用户选定实例。

## 1. 访问结果与范围

| 后端 | 结果 | 范围 |
|---|---|---|
| UCAS_HPC | **ACCESSIBLE**（`ssh hpc`，BatchMode，一次成功） | 本地 Job Record 指向的 `projects/zwf/HLY`；`projects` 顶层浅表；`sacct -u <user> --starttime=2026-11-01`；未遍历全文件系统 |
| BeiLong_HPC | **NOT_ACCESSIBLE**（专用 config + alias，BatchMode，15s/30s 两次均 `Connection timed out during banner exchange`） | 远端未盘点；仅有本地 Job Record `12479862`（smoke PASS，H2O-64 MD 10 步） |

只读命令：`sacct`、`squeue`、`ls -la --time-style=long-iso`、`sha256sum`、`grep -m`、`head`、`tail`、`cat slurm-*.out`。未对 RUNNING 作业做内容扫描（本轮 `squeue -u <user>` 为空）。

UCAS 自 2026-11-01 起 `sacct` 共 87 条：**COMPLETED 11、FAILED 45、CANCELLED 28、TIMEOUT 3、RUNNING 0**。其中 CP2K 已完成作业：`172047`、`172158`、`175918`；其余 CP2K 作业为 FAILED/CANCELLED。

## 2. 候选实例（路径已相对化、账户已脱敏）

### UCAS-C1（推荐首选）：Job `172158` / `M0_MD`
- 状态 `COMPLETED`、`ExitCode 0:0`、`End 2026-11-11T10:43:49`；CP2K 2025.2（module `cp2k/2025.2-openmpi`），MD，64 MPI，08:00:07；本地 Job Record 标记 production/PASS。
- 相对目录：`projects/zwf/HLY`。关联证据：Job Record 把 `.inp`/`.slurm`/输出/Slurm 日志与 Job ID、工作目录绑定到同一实例；`sacct -j 172158` 一致；远端正文中 `RUN_TYPE MD`、`PROGRAM ENDED AT 2026-11-11 10:44:04.759`，尾部 3000 行中 `SCF run converged` 计数 3（仅登记布尔/计数，不上传原文）。
- 文件（远端流式 `sha256sum`，未下载）：

| 文件 | 大小 | mtime | SHA-256 |
|---|---:|---|---|
| `M0(1).inp` | 25,588 | 2026-11-10 22:51 | `c14a036c2d26f44383a232c3f24c348508735ec5beec664fbf32dc2f5ed06fb7` |
| `job.slurm` | 1,125 | 2026-11-10 22:52 | `42a0a39b8a48b51f6c7963ebaa932e5694774225dad0e8d5562284bcbd70110c` |
| `slurm-172158.out` | 409 | 2026-11-11 10:44 | `bf7a3d68cf18df32af1ec06a7d51a2288121e01968556a08bbb13f4401a83985` |
| `slurm-172158.err` | 0 | 2026-11-11 02:43 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| `M0.out` | 369,148,536 | 2026-11-11 10:44 | `2bdb9517352bc265f923b3a3cb18ec78aa0af1dcbfd18dc58380957f4a09763f` |
| `M0-1.ener` | 19,912 | 2026-11-11 10:44 | `0453242c3e054d0e97868d69fba580ea4019cddafca2fdebefa7757fc07dd54a` |
| `M0-1.restart` | 66,684 | 2026-11-11 10:44 | `b2814d1333860bcc93b9a1b518ae8584952f60d243f4fc16e1ebe3b54620333f` |
| `M0-pos-1.xyz` | 3,543,970 | 2026-11-11 10:44 | `4f3def857f08ece1768ba6af7b95ddb0812d710806bc25fd922ce0ed76d80aa5` |
| `M0-frc-1.xyz` | 3,543,970 | 2026-11-11 10:44 | `b4e86af9bf4a8f94bd87558b042a01864d1f0d01bfe7aad7ba82efae87c674ca` |

适配度：output 完整且与 input/Job ID 关联、正常结束、SCF 收敛、有轨迹与 restart/能量；缺 Data_analysis Artifact ID（未注册）。大型 `M0.out` 保留在远端，不下载。

### UCAS-C2（第二选择）：Job `175918` / `cp2k-h2o`
- `COMPLETED`、`0:0`、`End 2026-11-16T20:51:51`，CP2K 2025.2，H2O-64 MD smoke；相对目录 `projects/GZX/test/cp2k_test_25_2`。
- 关键 SHA：`H2O-64.inp` `14def39e…ff948`、`H2O-64.out` `4925e166…ffeee9`、`H2O-64-1.ener` `cb0a6280…9a3c46`、`H2O-64-pos-1.xyz` `012bb47b…39c7`；`PROGRAM ENDED AT 2026-11-16 20:52:40.770`。
- 优点：文件小、闭环快；缺点：smoke 规模、无本地 Job Record。

### UCAS-C3（第三）：Job `172047` / `cp2k-h2o`
- `COMPLETED`、`0:0`、`End 2026-11-10T18:28:56`，同 H2O-64 smoke，较早副本；`H2O-64.out` SHA `d409b936…9235a`。优先级低于 C2。

### BeiLong
- 远端 NOT_ACCESSIBLE，无法给出远端候选。本地 Job Record `12479862`（CP2K 2025.2，H2O-64 NVE MD 10 步，smoke PASS，`0:0`）仅作已知记录，不作为远端盘点结果。

## 3. Data_analysis reader 可用性（pinned `1edf2d28`）

`list_dft_readers("cp2k_output")` 返回 1 个 candidate：`reader_id=cp2k-output-tools`、`registered_status=candidate`、`available=false`、`availability_reason=optional cp2k-output-tools Python module is not installed`、`package_version=0.5.0`，限制为“旧版本，需对当前 CP2K 输出变体做 fixture 验证”。`RealDataAnalysisAdapter` 从 PR #19 checkout 可导入，`analyze` 与 `resolve_artifact_path` 可调用。**不声称该 reader 已能解析上述任一真实输出**；精确解析留待用户选定后单独执行。

## 4. 推荐与等待

- UCAS 最佳：**UCAS-C1（Job 172158）** —— 唯一已完成的生产规模 CP2K MD，input/script/Job ID/输出对应明确，具备能量、restart、轨迹，能最大覆盖 Part 003 的输出登记、reader、Analysis Run、Evidence、可视化与报告链路。
- BeiLong 最佳：**不可用（NOT_ACCESSIBLE）**。
- 跨后端首测：**UCAS-C1**；若需小体积快速通路，备选 UCAS-C2。
- 所有候选均无 Data_analysis Artifact ID；若用户选定，后续需受控导入/登记，**本轮未注册**。

## 5. 副作用检查

无 SCP/下载；无远程或本地文件修改；无 `sbatch`/`scancel`/`srun`/CP2K；无 Job Record 变更；无 Pipeline/DA/CST/HPC Skill 代码或配置修改；无凭据读取；无运行中作业内容扫描。远端仅只读查询与受限文本片段。

## 6. 未完成项与准确原因

1. BeiLong 远端盘点未完成：专用 alias 的 SSH banner exchange 两次超时；未猜测路径或伪造结果。
2. 未验证 CP2K output reader 对具体实例的真实解析：reader 不可用且本轮不允许开始 Part 003 分析。
3. 未下载/登记任何结果；等待用户选定实例。

机器可读清单：`PART003_HISTORICAL_HPC_INVENTORY.json`。

