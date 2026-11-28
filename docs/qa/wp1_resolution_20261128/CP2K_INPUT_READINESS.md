# CP2K 输入准备状态（只读）

## 1. 版本与文件要求

- 目标 CP2K 版本：**2025**（冻结资料与 Skill 模板 `cp2k/2025.2-openmpi` 一致）；本机未找到可执行的 CP2K 2025。此前发现的 `cp2k-7.1` 二进制为 Linux ELF，Windows 不可执行；`Beilong_HPC/tests/.../cp2k-2025.2*` 只是 Slurm/input 测试样本，不是运行时。
- Cu：冻结资料指定 `GTH-PBE-q11` + `DZVP-MOLOPT-SR-GTH-q11`（TASK_PLAN:179、DOCX table 6 row 4）。
- Sn：必须使用 `GTH-PBE-q14` + `DZVP-MOLOPT-SR-GTH-q14`（TASK_PLAN:179），**禁止以 q4 替代**。
- C/O/H：匹配 q4/q6/q1 的 GTH 赝势与 MOLOPT 基组。
- 不新选 basis 名称；不从惯例改科学参数。

## 2. 本地文件盘点

| 文件/项 | 结果 |
|---|---|
| `BASIS_MOLOPT` | 存在，`<REDACTED_LOCAL_PATH> `Cu DZVP-MOLOPT-SR-GTH-q11`（行 971）；**Sn 只有 q4**（行 1365），无 q14 |
| `GTH_POTENTIALS` | 存在，同目录；含 `Cu GTH-PBE-q11`（行 2742）；**Sn 只有 GTH-PBE-q4**（行 3060），无 q14 |
| `POTENTIAL_UZH` | **NOT_FOUND**（全 F: 盘只读搜索） |
| `BASIS_MOLOPT_UZH` | **NOT_FOUND**（全 F: 盘只读搜索） |
| CP2K 2025 配套数据目录 | NOT_FOUND；仅有 CP2K 7.1 data 与 Beilong 测试样本 |
| BASIS/POTENTIAL 与 Plan 绑定 | 未绑定：没有冻结 CalculationPlan，只有冻结方法字段 |

## 3. 输入文件生成状态

**未生成任何真实 CP2K `.inp`。**
原因：
1. 无真实结构/坐标（见 `REAL_STRUCTURE_INPUT_INVENTORY.md`）；
2. 无 Sn-q14 basis/potential 与 UZH 文件；
3. 无已审批模型候选与 Artifact ID/SHA；
4. 无完整 CalculationPlan 与 runtime 配置。

不制作带占位几何或 q4 替代 q14 的“成功输入”。

## 4. Skill 侧输入组织（只读）

- UCAS Skill：`templates/slurm/cp2k-2025.2-openmpi.slurm` 期望作业目录内 `cp2k.inp`（可由 `$1` 指定输出名），`module load cp2k/2025.2-openmpi`，`cp2k.psmp -i <input> -o <output>`；本地 input 用 SCP 上传到专属远端 job 目录，结果回传主输入所在目录。
- BeiLong Skill：`templates/slurm/bscc-a-smoke.slurm` 与 `templates/slurm-privacy-header.sbatch`；专用 `config_bscc_a`、job name 隐私约束、remote workdir 受 allowed_workspace_root 限制。
- 两个 Skill 都要求由 HPC Skill 生成/适配提交脚本；本地 Agent 未另写调度脚本、未连接远端。

## 5. 缺失与可信来源

- 缺失：Sn-q14 基组与 GTH-PBE-q14 赝势；CP2K 2025 数据文件 `POTENTIAL_UZH`/`BASIS_MOLOPT_UZH`（若项目使用）；真实结构与模型 Artifact。
- 可信来源：owner 批准的 CP2K 2025 安装数据目录或项目批准的数据文件；不得下载、替换或用 q4 冒充 q14。
- 未运行 CP2K、未连接 HPC、未提交 Job。
