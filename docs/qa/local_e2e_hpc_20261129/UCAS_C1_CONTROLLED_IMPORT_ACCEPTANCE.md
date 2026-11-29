# UCAS-C1 / Job 172158 受控样本导入与复用式真实数据验收

依据：PR #20 评论 `issuecomment-7251937422`（用户已批准 UCAS-C1 样本）。本轮为**只读远端检索 + 本地验证**，未开发 MD 算法、未修改业务代码、未运行 CP2K/Slurm、未改远端状态。标注：本样本是**真实历史计算数据**，不是 synthetic；但本轮只做来源托管与解析器兼容性诊断，不做科学解释。

## 0. PASS / BLOCKED / NOT RUN 汇总

| 项 | 结果 |
|---|---|
| 远端 Job Record / 精确工作目录解析 | PASS |
| 8 个指定文件 SCP 检索（不含 369 MB `M0.out`） | PASS（8/8，SHA 全匹配） |
| `M0.out` 下载 | NOT RUN（仅远端流式 SHA 已登记，本轮不需要解析） |
| chem-scitoolkit pinned `fcdb0405` API 复用 | PASS（energy parser）+ NOT RUN（COLVAR/diffusion 缺输入） |
| ASE extxyz 轨迹/力文件兼容性检查 | PASS（151 帧、360 原子、顺序一致；语义/单位限制见下） |
| MDAnalysis | NOT INSTALLED → 未使用 |
| Data_analysis `1edf2d28` 公共 API 注册/resolver/SHA | PASS（8 原始 + 1 派生；父 Artifact 与目录限制均 fail-closed） |
| RDF / MSD / 扩散系数科学结果 | NOT RUN（无 MSD 曲线；不得声称） |
| HPC 连接/提交/CP2K | NOT RUN |

## 1. 来源与检索

- 作业：Job `172158` / `M0_MD`，COMPLETED `0:0`，CP2K 2025.2，360 原子 slab MD，64 MPI，08:00:07。
- 工作目录由本地 UCAS Skill Job Record `172158.json` 解析（报告中已脱敏为 `<UCAS_C1_WORKDIR_FROM_JOB_RECORD>`）。
- 仅用现有 `hpc` alias + `scp -o BatchMode=yes`；远端未执行任何改变文件/权限/作业/调度状态的命令。首次 SCP 因引号写法失败（`No such file or directory`），修正远程路径写法后 8/8 成功；失败尝试未产生本地文件。
- 保留原始文件名；落入隔离本地 QA 目录；未上传原始数据或私有路径至 GitHub。

| 文件 | 大小 | 实测 SHA-256 = 期望 | 结果 |
|---|---:|---|---|
| `M0(1).inp` | 25,588 | `c14a036c…06fb7` | PASS |
| `job.slurm` | 1,125 | `42a0a39b…110c` | PASS |
| `slurm-172158.out` | 409 | `bf7a3d68…3985` | PASS |
| `slurm-172158.err` | 0 | `e3b0c442…b855` | PASS |
| `M0-1.ener` | 19,912 | `0453242c…d54a` | PASS |
| `M0-1.restart` | 66,684 | `b2814d13…333f` | PASS |
| `M0-pos-1.xyz` | 3,543,970 | `4f3def85…0aa5` | PASS |
| `M0-frc-1.xyz` | 3,543,970 | `b4e86af9…74ca` | PASS |

`M0.out`（369,148,536 bytes，SHA `2bdb9517…763f`）仍未下载；远端已流式哈希，本轮不解析。

## 2. 环境、版本、import origins

Windows 10，Python 3.12.4；ASE `3.29.0`（`ase.io` 来自本地 site-packages）；pandas `2.2.2`；numpy `1.26.4`；MDAnalysis **NOT_INSTALLED**；cp2k-input-tools **NOT_INSTALLED**；chem-scitoolkit pinned HEAD `fcdb0405b0336a50bab46947039a700505a2a00a`，`read_cp2k_energy_trajectory` 来自 `my_sci_toolkit/simulation/cp2k/parser.py`，`calculate_diffusion_coefficient` 来自 `my_sci_toolkit/md/analysis.py`；Data_analysis pinned HEAD `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`。

## 3. 复用 API 的真实数据测试

### 3.1 `read_cp2k_energy_trajectory(M0-1.ener)` — PASS

- 复用 pinned chem-scitoolkit 现有函数，未新增解析逻辑。
- 实测：151 个时间点（time/temperature/total_energy 各 151），全部有限、时间单调；首行 `(0.0 ps, 298.15 K, -2928.04687037 a.u.)`，末行 `(3.0 ps, 295.242981082 K, -2928.046555994 a.u.)`。
- 耗时 0.0108 s，`tracemalloc` 峰值 293,331 bytes。
- Schema 说明：文件 6 列（Step / Time[fs] / Kin.[a.u.] / Temp[K] / Pot.[a.u.] / Cons Qty[a.u.] / UsedTime[s]，实际含注释头），函数返回 3 个数组；第三个数组是第 6 列“Cons Qty”，不是势能。extxyz 头里的 `E` 与文件 `Pot.[a.u.]` 一致，两者不能混用。

### 3.2 `read_cp2k_colvar` — NOT RUN

样本中无 COLVAR 文件；函数存在且可调用，但没有可解析输入。未伪造 COLVAR。

### 3.3 `calculate_diffusion_coefficient` — NOT RUN

该函数消耗**已给出的 MSD 曲线**（`time_ps`, `msd_angstrom2`），不是 MSD 计算器；样本未提供真实 MSD 曲线，因此不调用、不声称扩散系数或 RDF 结果。

## 4. ASE 轨迹兼容性（仅检查，不上传坐标）

- `M0-pos-1.xyz`：151 帧、每帧 360 原子；首帧元素计数 `Al 72 / H 120 / O 168`；extxyz info 键 `E`, `i`, `time`；`cell=[0,0,0]`、`pbc=[False,False,False]`。
- `M0-frc-1.xyz`：151 帧、每帧 360 原子；past/force 两文件前 3 帧元素顺序一致。
- **语义限制**：两个 extxyz 文件都只有 `numbers`/`positions` 两个 array；力值以坐标列形式存放在 `M0-frc-1.xyz`，extxyz 头未标注 `forces`，因此不能声称 ASE 读到了 `forces` array。
- **单位限制**：输入中 `RUN_TYPE MD`，存在 `TIMESTEP`/`&CELL`，但没有 `&UNITS`；extxyz `time` 与 `.ener` 的 `Time[fs]` 可对应，但正式单位（含速度/力单位）必须由输入/元数据明确给出；本轮不推断。无 MDAnalysis 可用，未做额外轨迹库解析。
- 结论：帧数/原子数/顺序一致性 PASS；力语义与完整单位体系为 typed blocker，未做 RDF/MSD/扩散。

## 5. Data_analysis 公共 API 托管验收（throwaway 项目）

用真实 `register_inputs()` 注册 8 个源文件，逐个 `resolve_artifact_path()` 并比对源文件/registry/resolver SHA：8/8 全部一致。再用 `register_derived_artifact()` 注册一份本地生成的 custody summary，parent 设为上述任一源 Artifact：派生 `ART-FD685E8B28674DA2`，SHA `faa552ce17b548d3c2a9a17519e56809e79eb7c658057dcbd7b6db5eb63317f6`，registry/resolver/文件三处一致，parent 精确为 `ART-FE99EC6BFA0049AB`。负向测试：未注册 parent 被 `FileNotFoundError` 拒绝；项目根目录外文件被 `ValueError: path escapes project root` 拒绝。未直接编辑 registry JSON，未写入真实研究项目。

## 6. 边界与未完成项

未运行 CP2K/Slurm/sbatch/scancel/srun；未改远端文件、权限、作业或调度状态；未改本地业务源码、既有仓库或 Job Record；未读凭据/私钥/SSH config；未上传原始文件、原始日志、坐标、私有路径或主机信息。

未完成：`M0.out` 未下载也未解析；COLVAR/diffusion 缺输入；力数组语义与完整单位需后续明确；MDAnalysis 未安装。以上均按准确原因报告，不臆测。

