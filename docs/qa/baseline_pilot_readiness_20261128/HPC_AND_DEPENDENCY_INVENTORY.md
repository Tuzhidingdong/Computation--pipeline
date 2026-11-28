# HPC / 依赖只读盘点

## HPC

- SSH alias 名称（仅名称，未读取密钥、未连接）：`hpc`、`bscc-a`（另有 `master`、`node1`、`node2`、`ucas-hpc`）。
- Skill 路径存在：`UCAS_hpc`（`.agents/skills/hpc-remote-workflow`）、`Beilong_HPC`（`.agents/skills/bscc-a-hpc-workflow`），含提交脚本、Job Record 脚本与 Slurm 模板。
- `runtime.local.json` 全盘不存在 → 无 backend 被启用、无 remote_root/account/partition/模块绑定。
- 未查询队列、未检查远端 CP2K 版本、未做远端只读 preflight（缺少配置，且本轮已因审批阻塞停止）。
- 未提交 Slurm Job，未创建 Job Record。

## 依赖 / 计算链组件

| 组件 | 状态 |
|---|---|
| Python | 3.12.4 |
| ASE | 3.29.0 已安装 |
| chem-scitoolkit | dev 分支 `dc1290a6...` 源码在 `Computation--pipeline\.pipeline\local_preflight\upstream_sources\chem-scitoolkit`；`CP2KInputBuilder.build_finite_system` 可导入 |
| cp2klint | `...\pint0262_candidate_20261127\site\bin\cp2klint.exe` 存在 |
| cp2k-output-tools | 固定源码 `403cc709...` 存在；reader 在 Data_analysis 注册表登记 |
| Data_analysis | 独立 checkout `489ac0da...`；`dft.artifact.read`、`dft.normalized_result.package` 在 operations.json 中 `implemented`；真实项目根未找到 |
| CP2K 可执行文件 | 本机 `<REDACTED_LOCAL_PATH> 存在（版本 7.1 路径，未运行 `--version`）；无已审批计划所需版本绑定 |
| Basis / Pseudopotential | `<REDACTED_LOCAL_PATH> 存在；未找到 q11/q14 专用文件；未与任何已审批 Plan 绑定 |

## 说明

计算链组件自身可用不等于允许执行：缺少模型审批、结构 Artifact、CalculationPlan 与 runtime 配置，且本轮授权要求全部通过后才提交。组件清单仅作后续 Pilot 准备记录。
