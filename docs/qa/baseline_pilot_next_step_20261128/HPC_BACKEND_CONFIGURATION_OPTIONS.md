# UCAS / BeiLong 两套 HPC 配置选项（模板与缺项，只读）

本文件只列**模板字段与缺项**，不记录真实账户、密钥、认证信息，不连接远端，不查询队列，不创建 `runtime.local.json`。

## 1. UCAS（`hpc` alias）

- Skill：`<REDACTED_LOCAL_PATH> practical\UCAS_hpc\.agents\skills\hpc-remote-workflow`
- 关键脚本：`hpc_probe.sh`、`hpc_job_record.py`、`job_status.sh`、`log_tail.sh`、`software_module_inventory.sh`
- Slurm 模板：`templates/slurm/cp2k-2025.2-openmpi.slurm`
- 项目配置模板：`templates/project-config/hpc-project.example.json`
- 模板字段：
  - `connection_alias`
  - `slurm.account`、`slurm.default_partition`、`slurm.default_qos_observed`
  - `storage.remote_project_root`、`storage.create_remote_directories_only_on_explicit_project_setup`
  - `project.slug`、`project.remote_directory`、`project.default_policy`
  - `transfer.method`、SHA 校验与冲突策略
  - `software.preferred_modules.cp2k`、`software.never_assume_gpu_support`
- 模板中的值只是示例；**未找到用户批准的项目级 `hpc-project.json` 或 `runtime.local.json`**。不得把模板 example 当作真实 account/partition/module。

## 2. BeiLong（`bscc-a` alias，专用 config_bscc_a）

- Skill：`<REDACTED_LOCAL_PATH> practical\Beilong_HPC\.agents\skills\bscc-a-hpc-workflow`
- 关键脚本：`bscc_a_probe.sh`、`bscc_a_job_record.py`、`bscc_a_log_tail.sh`、`bscc_a_resource_advisor.py`、`normalize_slurm.ps1`
- Slurm 模板：`templates/slurm/bscc-a-smoke.slurm`、隐私头 `templates/slurm-privacy-header.sbatch`
- 项目配置模板：`templates/project-config/hpc-project.example.json`
- 模板字段：
  - `connection_alias`、`ssh.config_file/host/port/login_name/...`（认证相关字段只记录字段名，值不在本报告发布）
  - `cluster.partition_context`
  - `slurm.account`（模板为 null）、`slurm.default_partition`（null）、`slurm.default_qos`（null）、`require_live_discovery_before_submission`
  - `storage.remote_project_root`（null）、module init by mount、quota 字段
  - `project.slug/local_workspace_root/remote_directory`
  - `transfer.method=scp-via-dedicated-ssh-config`、`ssh_config_argument`
  - `software.candidate_modules`（模板值标注为未验证）、`never_assume_gpu_support`
  - `safety` 字段
- 模板中 account/partition 明确为 null，且要求提交前 live discovery；**没有可用真实资源配置**。

## 3. 两套共同缺失

- 未选定后端（UCAS 或 BeiLong）。
- 无 `runtime.local.json`：alias、SSH/SCP 可执行文件、remote_root、skill_root、job_record_script、slurm_template、account、partition、module、nodes/ntasks/cpus_per_task/mem/time 全部缺失。
- 无已批准项目级远程工作目录与资源申请。
- 未做远端连接、队列查询、模块验证。

## 4. 不得做

不把示例 alias/account/partition/module 当作真实配置；不推断队列；不连接远端；不创建 runtime 配置；不提交任务。
