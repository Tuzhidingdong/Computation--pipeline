# CORR DFT v4.1 Intake：中文填写指南

## 1. 文件定位与版本

本指南对应 `projects/corr_dft_v4_1/intake_template.toml`。模板是 UTF-8 普通 TOML，可用 Windows 记事本编辑，目标解析器是 Python 3.11+ 标准库 `tomllib`。

**唯一字段字典**：`projects/corr_dft_v4_1/intake_field_catalog.json`，catalog schema `1.0.0`，Intake schema `1.0.0`，项目 ID `corr_dft_v4_1`，当前共 **190 个字段路径**。本指南下方逐项列出全部路径及目录元数据。路径、类型和字段语义以该 JSON 目录为唯一依据；不要为方便填写而创造别名或压平 system/WP/model scope。

本集成分支包含 v4.1 Intake Compiler 与 CLI。可使用 `python -m pipeline_contracts.cli compile-v41-intake projects/corr_dft_v4_1/intake_template.toml --output <manifest.json>` 编译实际模板；预期得到可审查的 pending/review Manifest，而不是 chemistry-ready 结果。

原始 Frozen DOCX 仍位于指定私有 Data_analysis 仓库的后续交接范围。本指南没有读取该 DOCX，也没有迁移它；不得将私有 DOCX 上传到公开 Computation--pipeline。

## 2. 记事本编辑方法

1. 用 Windows 记事本打开 TOML，使用 UTF-8 保存，扩展名必须是 `.toml`。
2. 找到模板中完整 canonical path 对应的注释槽位；只对已有目录路径取消注释并填入真实、来源可追溯的值。
3. 字符串使用双引号；整数写整数；数值写十进制/科学计数法；布尔值只能是 `true` / `false`；数组用方括号；对象只能使用目录/编译器明确规定的成员结构。
4. 不要把注释里的占位符原样取消注释。不要使用 TOML 不支持的 `null`，也不要使用 `TBD`、空字符串伪装已知值、猜测的零、推断公式/电荷/自旋、合成 atom graph 或猜测坐标。
5. 字段缺失时保持注释/省略；可以在文件末尾增加 `[[pending_fields]]`，填写准确 `field_path` 和 `reason`。省略字段按目录的 `missing_behavior` 保留 pending 或相应状态。
6. 需要负责人决定的事项要另建 `[[decision_records]]`，包括 `decision_id`、`decision`、`status`；`value` 在 `confirmed` 时必填；`confirmed_by`、非空 `rationale`、指向已存在 Evidence ID 的非空 `evidence_refs` 在 `confirmed` 时均必填。`pending` 可省略 value；`rejected` 不得被当作批准。其中 `decision` 用 canonical owner field path（例如 `tasks.WP1.orientation_scope`），WP1 spin 保留决策使用既有 Resolver key `wp1_fragment_spin_count_resolution`，其 `value` 必须为 `retain_all_six`，且 `selected_fragment_spin_candidates` 必须按 PR #66 的顺序精确等于 `Cu13:M2`、`Cu13:M4`、`Cu13:M6`、`Cu20_support:M1`、`Cu20_support:M3`、`SnCu20_support:M2`；决策说明写在 rationale/说明文字中，不将自然语言句子当成 decision 标识。确认记录还应通过 `evidence_refs` 指向已存在的证据 ID。仅仅把一个值填进 TOML，不等于同意/批准。

## 3. 三类对象必须分开

对 `Cu-20` 和 `SnCu-20` 分别维护其目录下的 `cluster`、`support`、`complete_model` 三类对象：
- cluster：有限团簇自身的 formula、atom_count、charge、multiplicities 等。
- support：支撑体自身的 formula/组成、atom_count、charge、multiplicities 等；support motif 不能用来代替 cluster formula。
- complete_model：完整模型的公式/组成、原子数、电荷、电子数和 multiplicity；不能简单复制 cluster 或 support 数值。

每个对象另有 atom IDs、elements、covalent bonds、coordination bonds、donor atom IDs、formal charges、spin candidates、coordinates 和 construction constraints 等目录字段。化学式或结构基元不等于 atom-indexed graph。不同对象的 spin/multiplicity 不能互相继承。

`systems.<system-id>.construction.*` 存放特定系统的 construction model type、element、shape、shape parameters、lattice constant、vacuum 等参数。它们必须按模型类型适用性判断；晶格常数不是所有有限团簇的通用必填项。

## 4. WP1 字段特别说明

目录将以下字段分别编码，不能互相替代：
- `tasks.WP1.orientation_count`：取向数量。
- `tasks.WP1.orientation_scope`：字符串枚举，只允许 `per_catalyst`（每个催化剂分别计数）或 `across_both_systems`（两个体系合计计数）。填写该值只记录 Intake 声明；只有 Owner 明确确认 `per_catalyst`，并在独立 `DecisionRecord` 中提供 `value="per_catalyst"`、确认人、非空理由和有效证据，才满足现有 Resolver 的方向范围条件。`across_both_systems` 可保留为 Owner 声明，但保持 review/pending，不传给 Resolver，也不得自动转换。
- `tasks.WP1.isolated_fragment_spin_candidates.Cu13`、`.Cu20_support`、`.SnCu20_support`：三个 fragment 自旋候选数组，分开记录。
- `tasks.WP1.isolated_fragment_spin_candidate_count`：候选项总数。
- `tasks.WP1.summary_fragment_single_point_count`：摘要中的 single-point 计算数量。候选总数不自动等于计算数量；共享 fragment 是否计一次、如何分配，须有明确的任务计划/DecisionRecord。
- `tasks.WP1.retained_structurally_distinct_candidates_per_catalyst`：每个催化剂保留结构候选的范围对象，与初始取向数量不同。


## 对象字段 Schema 状态（集成审计）

Catalog 中 41 个 `type=object` 字段均已显式标注 `schema_status=unspecified_pending`，`schema_source=null`。本轮没有找到足以规范其成员结构的权威现有契约，因此不发明 atom record、bond order、坐标或 construction 参数格式。若 Intake 提供这些对象，Compiler 会保留原始对象、源文件行号、EvidenceRef 和规范化对象 SHA-256，但不生成已验证的科学 Claim；Manifest 中保持 pending，不能作为 construction-ready 输入。只有在仓库已有正式契约可引用后，才可逐字段升级为 supported schema。

## 5. 全字段目录（190 项）

下面各表逐项复制当前 #113 字段目录。字段含义、类型、单位、allowed values、负责人确认、阶段、适用条件和缺失行为均以此目录版本为准。目录中的 `profile_path` 只表示可能的 Profile 对账来源，不意味着可将 Profile 数值复制成 owner input。

### intake_schema_version（1 项）

| canonical path | 含义 | 类型 | 单位 | allowed_values | 负责人确认 | 阶段 | applicability | missing_behavior | Profile path / scope |
|---|---|---|---|---|---|---|---|---|---|
| `intake_schema_version` | Intake 文件所遵循的 schema 版本。 | 字符串 (`string`) | — | ["1.0.0"] | 否 | 入料 (`intake`) | ["project"] | input_error（文件/字段输入错误） | — / [] |

### method（19 项）

| canonical path | 含义 | 类型 | 单位 | allowed_values | 负责人确认 | 阶段 | applicability | missing_behavior | Profile path / scope |
|---|---|---|---|---|---|---|---|---|---|
| `method.basis_sensitivity` | 字段 method.basis_sensitivity 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.basis_sensitivity` / [] |
| `method.cell_sizes_angstrom` | 字段 method.cell_sizes_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数数组 (`integer_array`) | Å | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.cell_sizes_angstrom` / [] |
| `method.che.potential_v_vs_rhe` | 字段 method.che.potential_v_vs_rhe 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | V vs RHE | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.che.potential_v_vs_rhe` / [] |
| `method.che.temperature_K` | 字段 method.che.temperature_K 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 数值 (`number`) | K | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.che.temperature_K` / [] |
| `method.cutoff_ry` | 字段 method.cutoff_ry 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | Ry | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.cutoff_ry` / [] |
| `method.dispersion` | 字段 method.dispersion 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.dispersion` / [] |
| `method.engine` | 字段 method.engine 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.engine` / [] |
| `method.force_threshold_ev_per_angstrom` | 字段 method.force_threshold_ev_per_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 数值 (`number`) | eV/Å | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.force_threshold_ev_per_angstrom` / [] |
| `method.local_hessian.displacement_angstrom` | 字段 method.local_hessian.displacement_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 数值 (`number`) | Å | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.local_hessian.displacement_angstrom` / [] |
| `method.local_hessian.frozen_support_and_Cu13` | 字段 method.local_hessian.frozen_support_and_Cu13 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 布尔值 (`boolean`) | — | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.local_hessian.frozen_support_and_Cu13` / [] |
| `method.periodicity` | 字段 method.periodicity 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.periodicity` / [] |
| `method.poisson_solver` | 字段 method.poisson_solver 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.poisson_solver` / [] |
| `method.rel_cutoff_ry` | 字段 method.rel_cutoff_ry 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | Ry | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.rel_cutoff_ry` / [] |
| `method.sccs_dielectric` | 字段 method.sccs_dielectric 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 数值 (`number`) | — | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.sccs_dielectric` / [] |
| `method.scf.geometry_optimization` | 字段 method.scf.geometry_optimization 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 数值 (`number`) | Ha | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.scf_eps_scf_ha.geometry_optimization` / [] |
| `method.scf.local_hessian_force` | 字段 method.scf.local_hessian_force 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 数值 (`number`) | Ha | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.scf_eps_scf_ha.local_hessian_force` / [] |
| `method.smearing_temperature_K` | 字段 method.smearing_temperature_K 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | K | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.smearing_temperature_K` / [] |
| `method.spin_polarized` | 字段 method.spin_polarized 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 布尔值 (`boolean`) | — | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.spin_polarized` / [] |
| `method.xc` | 字段 method.xc 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 计算 (`calculation`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `method.xc` / [] |

### model_recipe（3 项）

| canonical path | 含义 | 类型 | 单位 | allowed_values | 负责人确认 | 阶段 | applicability | missing_behavior | Profile path / scope |
|---|---|---|---|---|---|---|---|---|---|
| `model_recipe.model_type` | 字段 model_recipe.model_type 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | ["MOLECULE","CONFORMER","CRYSTAL","SURFACE","SLAB","ADSORPTION","INTERFACE","EXPLICIT_SOLVENT","IMPLICIT_SOLVATION_CONTEXT","TRANSITION_STATE_PATH","FINITE_CLUSTER"] | 是 | 选择 (`selection`) | ["model_recipe"] | stage_blocker（仅到对应阶段时阻塞） | — / ["model_id"] |
| `model_recipe.parameters` | 字段 model_recipe.parameters 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["model_recipe"] | stage_blocker（仅到对应阶段时阻塞） | — / ["model_id"] |
| `model_recipe.scientific_role` | 字段 model_recipe.scientific_role 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 选择 (`selection`) | ["model_recipe"] | stage_blocker（仅到对应阶段时阻塞） | — / ["model_id"] |

### plan_version（1 项）

| canonical path | 含义 | 类型 | 单位 | allowed_values | 负责人确认 | 阶段 | applicability | missing_behavior | Profile path / scope |
|---|---|---|---|---|---|---|---|---|---|
| `plan_version` | 字段 plan_version 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 否 | 入料 (`intake`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | — / [] |

### project_id（1 项）

| canonical path | 含义 | 类型 | 单位 | allowed_values | 负责人确认 | 阶段 | applicability | missing_behavior | Profile path / scope |
|---|---|---|---|---|---|---|---|---|---|
| `project_id` | 项目唯一标识，必须为 corr_dft_v4_1。 | 字符串 (`string`) | — | — | 否 | 入料 (`intake`) | ["project"] | input_error（文件/字段输入错误） | `project_id` / [] |

### project（4 项）

| canonical path | 含义 | 类型 | 单位 | allowed_values | 负责人确认 | 阶段 | applicability | missing_behavior | Profile path / scope |
|---|---|---|---|---|---|---|---|---|---|
| `project.model_family` | 字段 project.model_family 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 选择 (`selection`) | ["project"] | stage_blocker（仅到对应阶段时阻塞） | — / [] |
| `project.model_type` | 现有 ModelRecipe Planner 支持的模型类型。 | 字符串 (`string`) | — | ["MOLECULE","CONFORMER","CRYSTAL","SURFACE","SLAB","ADSORPTION","INTERFACE","EXPLICIT_SOLVENT","IMPLICIT_SOLVATION_CONTEXT","TRANSITION_STATE_PATH","FINITE_CLUSTER"] | 是 | 选择 (`selection`) | ["project"] | stage_blocker（仅到对应阶段时阻塞） | — / [] |
| `project.research_goal` | 研究目标/问题的明确表述；不从标题或 Profile 自动推断。 | 字符串 (`string`) | — | — | 是 | 规划 (`planning`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | — / [] |
| `project.scientific_role` | 说明希望生成或研究的模型在科学问题中的具体角色。 | 字符串 (`string`) | — | — | 是 | 选择 (`selection`) | ["project"] | stage_blocker（仅到对应阶段时阻塞） | — / [] |

### resources（35 项）

| canonical path | 含义 | 类型 | 单位 | allowed_values | 负责人确认 | 阶段 | applicability | missing_behavior | Profile path / scope |
|---|---|---|---|---|---|---|---|---|---|
| `resources.WP1.cpus` | resources.WP1.cpus：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP1.gpu` | resources.WP1.gpu：对应工作包资源需求。 | 字符串 (`string`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP1.memory_gb` | resources.WP1.memory_gb：对应工作包资源需求。 | 整数 (`integer`) | GB | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP1.nodes` | resources.WP1.nodes：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP1.partition` | resources.WP1.partition：对应工作包资源需求。 | 字符串 (`string`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP1.threads_per_task` | resources.WP1.threads_per_task：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP1.walltime_minutes` | resources.WP1.walltime_minutes：对应工作包资源需求。 | 整数 (`integer`) | min | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP2.cpus` | resources.WP2.cpus：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP2"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP2.gpu` | resources.WP2.gpu：对应工作包资源需求。 | 字符串 (`string`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP2"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP2.memory_gb` | resources.WP2.memory_gb：对应工作包资源需求。 | 整数 (`integer`) | GB | — | 是 | 规划 (`planning`) | ["work_package:WP2"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP2.nodes` | resources.WP2.nodes：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP2"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP2.partition` | resources.WP2.partition：对应工作包资源需求。 | 字符串 (`string`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP2"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP2.threads_per_task` | resources.WP2.threads_per_task：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP2"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP2.walltime_minutes` | resources.WP2.walltime_minutes：对应工作包资源需求。 | 整数 (`integer`) | min | — | 是 | 规划 (`planning`) | ["work_package:WP2"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP3.cpus` | resources.WP3.cpus：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP3"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP3.gpu` | resources.WP3.gpu：对应工作包资源需求。 | 字符串 (`string`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP3"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP3.memory_gb` | resources.WP3.memory_gb：对应工作包资源需求。 | 整数 (`integer`) | GB | — | 是 | 规划 (`planning`) | ["work_package:WP3"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP3.nodes` | resources.WP3.nodes：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP3"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP3.partition` | resources.WP3.partition：对应工作包资源需求。 | 字符串 (`string`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP3"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP3.threads_per_task` | resources.WP3.threads_per_task：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP3"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP3.walltime_minutes` | resources.WP3.walltime_minutes：对应工作包资源需求。 | 整数 (`integer`) | min | — | 是 | 规划 (`planning`) | ["work_package:WP3"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP4.cpus` | resources.WP4.cpus：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP4"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP4.gpu` | resources.WP4.gpu：对应工作包资源需求。 | 字符串 (`string`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP4"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP4.memory_gb` | resources.WP4.memory_gb：对应工作包资源需求。 | 整数 (`integer`) | GB | — | 是 | 规划 (`planning`) | ["work_package:WP4"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP4.nodes` | resources.WP4.nodes：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP4"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP4.partition` | resources.WP4.partition：对应工作包资源需求。 | 字符串 (`string`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP4"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP4.threads_per_task` | resources.WP4.threads_per_task：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP4"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP4.walltime_minutes` | resources.WP4.walltime_minutes：对应工作包资源需求。 | 整数 (`integer`) | min | — | 是 | 规划 (`planning`) | ["work_package:WP4"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP5.cpus` | resources.WP5.cpus：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP5"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP5.gpu` | resources.WP5.gpu：对应工作包资源需求。 | 字符串 (`string`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP5"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP5.memory_gb` | resources.WP5.memory_gb：对应工作包资源需求。 | 整数 (`integer`) | GB | — | 是 | 规划 (`planning`) | ["work_package:WP5"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP5.nodes` | resources.WP5.nodes：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP5"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP5.partition` | resources.WP5.partition：对应工作包资源需求。 | 字符串 (`string`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP5"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP5.threads_per_task` | resources.WP5.threads_per_task：对应工作包资源需求。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP5"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `resources.WP5.walltime_minutes` | resources.WP5.walltime_minutes：对应工作包资源需求。 | 整数 (`integer`) | min | — | 是 | 规划 (`planning`) | ["work_package:WP5"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |

### scientific_scope（4 项）

| canonical path | 含义 | 类型 | 单位 | allowed_values | 负责人确认 | 阶段 | applicability | missing_behavior | Profile path / scope |
|---|---|---|---|---|---|---|---|---|---|
| `scientific_scope.prohibited` | 字段 scientific_scope.prohibited 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 规划 (`planning`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `scientific_scope.prohibited` / [] |
| `scientific_scope.protonation_products` | 字段 scientific_scope.protonation_products 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 规划 (`planning`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `scientific_scope.protonation_products` / [] |
| `scientific_scope.reaction_intermediate` | 字段 scientific_scope.reaction_intermediate 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 规划 (`planning`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `scientific_scope.reaction_intermediate` / [] |
| `scientific_scope.thermodynamic_only` | 是否将研究范围明确限定为热力学分析。 | 布尔值 (`boolean`) | — | — | 是 | 规划 (`planning`) | ["project"] | pending（信息待补；部分 Intake 仍应编译） | `scientific_scope.thermodynamic_only` / [] |

### systems（92 项）

| canonical path | 含义 | 类型 | 单位 | allowed_values | 负责人确认 | 阶段 | applicability | missing_behavior | Profile path / scope |
|---|---|---|---|---|---|---|---|---|---|
| `systems.Cu-20.cluster.atom_count` | 字段 systems.Cu-20.cluster.atom_count 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 选择 (`selection`) | ["system:Cu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.Cu-20.cluster.atom_count` / ["system_id","model_id"] |
| `systems.Cu-20.cluster.atom_ids` | 字段 systems.Cu-20.cluster.atom_ids 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.cluster.charge` | 字段 systems.Cu-20.cluster.charge 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 选择 (`selection`) | ["system:Cu-20"] | pending（信息待补；部分 Intake 仍应编译） | — / ["system_id","model_id"] |
| `systems.Cu-20.cluster.construction_constraints` | 字段 systems.Cu-20.cluster.construction_constraints 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.cluster.coordinates_angstrom` | 字段 systems.Cu-20.cluster.coordinates_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | Å | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.cluster.coordination_bonds` | 字段 systems.Cu-20.cluster.coordination_bonds 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.cluster.covalent_bonds` | 字段 systems.Cu-20.cluster.covalent_bonds 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.cluster.donor_atom_ids` | 字段 systems.Cu-20.cluster.donor_atom_ids 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.cluster.elements` | 字段 systems.Cu-20.cluster.elements 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.cluster.formal_charges` | 字段 systems.Cu-20.cluster.formal_charges 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.cluster.formula` | Cu-20 体系中独立 Cu 团簇对象的化学式。 | 字符串 (`string`) | — | — | 是 | 选择 (`selection`) | ["system:Cu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.Cu-20.cluster.formula` / ["system_id","model_id"] |
| `systems.Cu-20.cluster.multiplicities` | Cu-20 独立团簇对象的自旋多重度候选；不能代替 support 或 complete_model 的自旋。 | 整数数组 (`integer_array`) | — | — | 是 | 选择 (`selection`) | ["system:Cu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.Cu-20.cluster.multiplicities` / ["system_id","model_id"] |
| `systems.Cu-20.cluster.spin_candidates` | 字段 systems.Cu-20.cluster.spin_candidates 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.complete_model.atom_count` | 字段 systems.Cu-20.complete_model.atom_count 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 选择 (`selection`) | ["system:Cu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.Cu-20.complete_atom_count` / ["system_id","model_id"] |
| `systems.Cu-20.complete_model.atom_ids` | 字段 systems.Cu-20.complete_model.atom_ids 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.complete_model.charge` | 字段 systems.Cu-20.complete_model.charge 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 选择 (`selection`) | ["system:Cu-20"] | pending（信息待补；部分 Intake 仍应编译） | — / ["system_id","model_id"] |
| `systems.Cu-20.complete_model.construction_constraints` | 字段 systems.Cu-20.complete_model.construction_constraints 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.complete_model.coordinates_angstrom` | 字段 systems.Cu-20.complete_model.coordinates_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | Å | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.complete_model.coordination_bonds` | 字段 systems.Cu-20.complete_model.coordination_bonds 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.complete_model.covalent_bonds` | 字段 systems.Cu-20.complete_model.covalent_bonds 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.complete_model.donor_atom_ids` | 字段 systems.Cu-20.complete_model.donor_atom_ids 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.complete_model.elements` | 字段 systems.Cu-20.complete_model.elements 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.complete_model.explicit_valence_electrons` | 字段 systems.Cu-20.complete_model.explicit_valence_electrons 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 选择 (`selection`) | ["system:Cu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.Cu-20.explicit_valence_electrons` / ["system_id","model_id"] |
| `systems.Cu-20.complete_model.formal_charges` | 字段 systems.Cu-20.complete_model.formal_charges 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.complete_model.formula` | 字段 systems.Cu-20.complete_model.formula 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 选择 (`selection`) | ["system:Cu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.Cu-20.complete_formula` / ["system_id","model_id"] |
| `systems.Cu-20.complete_model.multiplicities` | Cu-20 完整模型对象的自旋多重度候选。 | 整数数组 (`integer_array`) | — | — | 是 | 选择 (`selection`) | ["system:Cu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.Cu-20.complete_model_multiplicities` / ["system_id","model_id"] |
| `systems.Cu-20.complete_model.spin_candidates` | 字段 systems.Cu-20.complete_model.spin_candidates 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.construction.element` | 字段 systems.Cu-20.construction.element 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.construction.lattice_constant_angstrom` | 字段 systems.Cu-20.construction.lattice_constant_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 数值 (`number`) | Å | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.construction.model_type` | 字段 systems.Cu-20.construction.model_type 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | ["FINITE_CLUSTER","CRYSTAL","SURFACE","ADSORPTION"] | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.construction.shape` | 字段 systems.Cu-20.construction.shape 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.construction.shape_parameters` | 字段 systems.Cu-20.construction.shape_parameters 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.construction.vacuum_angstrom` | 字段 systems.Cu-20.construction.vacuum_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 数值 (`number`) | Å | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.support.atom_count` | 字段 systems.Cu-20.support.atom_count 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 选择 (`selection`) | ["system:Cu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.Cu-20.support_atom_count` / ["system_id","model_id"] |
| `systems.Cu-20.support.atom_ids` | 字段 systems.Cu-20.support.atom_ids 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.support.charge` | 字段 systems.Cu-20.support.charge 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 选择 (`selection`) | ["system:Cu-20"] | pending（信息待补；部分 Intake 仍应编译） | — / ["system_id","model_id"] |
| `systems.Cu-20.support.construction_constraints` | 字段 systems.Cu-20.support.construction_constraints 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.support.coordinates_angstrom` | 字段 systems.Cu-20.support.coordinates_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | Å | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.support.coordination_bonds` | 字段 systems.Cu-20.support.coordination_bonds 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.support.covalent_bonds` | 字段 systems.Cu-20.support.covalent_bonds 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.support.donor_atom_ids` | 字段 systems.Cu-20.support.donor_atom_ids 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.support.elements` | 字段 systems.Cu-20.support.elements 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.support.formal_charges` | 字段 systems.Cu-20.support.formal_charges 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.support.formula` | 字段 systems.Cu-20.support.formula 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 选择 (`selection`) | ["system:Cu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.Cu-20.support_motif` / ["system_id","model_id"] |
| `systems.Cu-20.support.multiplicities` | Cu-20 support 对象的自旋多重度候选。 | 整数数组 (`integer_array`) | — | — | 是 | 选择 (`selection`) | ["system:Cu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.Cu-20.support_multiplicities` / ["system_id","model_id"] |
| `systems.Cu-20.support.spin_candidates` | 字段 systems.Cu-20.support.spin_candidates 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:Cu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.Cu-20.system_id` | 字段 systems.Cu-20.system_id 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 否 | 选择 (`selection`) | ["system:Cu-20"] | pending（信息待补；部分 Intake 仍应编译） | — / ["system_id","model_id"] |
| `systems.SnCu-20.cluster.atom_ids` | 字段 systems.SnCu-20.cluster.atom_ids 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.cluster.charge` | 字段 systems.SnCu-20.cluster.charge 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 选择 (`selection`) | ["system:SnCu-20"] | pending（信息待补；部分 Intake 仍应编译） | — / ["system_id","model_id"] |
| `systems.SnCu-20.cluster.construction_constraints` | 字段 systems.SnCu-20.cluster.construction_constraints 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.cluster.coordinates_angstrom` | 字段 systems.SnCu-20.cluster.coordinates_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | Å | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.cluster.coordination_bonds` | 字段 systems.SnCu-20.cluster.coordination_bonds 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.cluster.covalent_bonds` | 字段 systems.SnCu-20.cluster.covalent_bonds 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.cluster.donor_atom_ids` | 字段 systems.SnCu-20.cluster.donor_atom_ids 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.cluster.elements` | 字段 systems.SnCu-20.cluster.elements 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.cluster.formal_charges` | 字段 systems.SnCu-20.cluster.formal_charges 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.cluster.spin_candidates` | 字段 systems.SnCu-20.cluster.spin_candidates 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.atom_count` | 字段 systems.SnCu-20.complete_model.atom_count 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 选择 (`selection`) | ["system:SnCu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.SnCu-20.complete_atom_count` / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.atom_ids` | 字段 systems.SnCu-20.complete_model.atom_ids 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.charge` | 字段 systems.SnCu-20.complete_model.charge 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 选择 (`selection`) | ["system:SnCu-20"] | pending（信息待补；部分 Intake 仍应编译） | — / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.conditional_multiplicity` | 字段 systems.SnCu-20.complete_model.conditional_multiplicity 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 选择 (`selection`) | ["system:SnCu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.SnCu-20.conditional_complete_model_multiplicity` / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.construction_constraints` | 字段 systems.SnCu-20.complete_model.construction_constraints 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.coordinates_angstrom` | 字段 systems.SnCu-20.complete_model.coordinates_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | Å | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.coordination_bonds` | 字段 systems.SnCu-20.complete_model.coordination_bonds 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.covalent_bonds` | 字段 systems.SnCu-20.complete_model.covalent_bonds 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.donor_atom_ids` | 字段 systems.SnCu-20.complete_model.donor_atom_ids 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.elements` | 字段 systems.SnCu-20.complete_model.elements 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.explicit_valence_electrons` | 字段 systems.SnCu-20.complete_model.explicit_valence_electrons 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 选择 (`selection`) | ["system:SnCu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.SnCu-20.explicit_valence_electrons` / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.formal_charges` | 字段 systems.SnCu-20.complete_model.formal_charges 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.formula` | 字段 systems.SnCu-20.complete_model.formula 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 选择 (`selection`) | ["system:SnCu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.SnCu-20.complete_formula` / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.multiplicities` | SnCu-20 完整模型对象的自旋多重度候选。 | 整数数组 (`integer_array`) | — | — | 是 | 选择 (`selection`) | ["system:SnCu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.SnCu-20.complete_model_multiplicities` / ["system_id","model_id"] |
| `systems.SnCu-20.complete_model.spin_candidates` | 字段 systems.SnCu-20.complete_model.spin_candidates 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.construction.element` | 字段 systems.SnCu-20.construction.element 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.construction.lattice_constant_angstrom` | 字段 systems.SnCu-20.construction.lattice_constant_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 数值 (`number`) | Å | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.construction.model_type` | 字段 systems.SnCu-20.construction.model_type 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | ["FINITE_CLUSTER","CRYSTAL","SURFACE","ADSORPTION"] | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.construction.shape` | 字段 systems.SnCu-20.construction.shape 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.construction.shape_parameters` | 字段 systems.SnCu-20.construction.shape_parameters 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.construction.vacuum_angstrom` | 字段 systems.SnCu-20.construction.vacuum_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 数值 (`number`) | Å | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.support.atom_count` | 字段 systems.SnCu-20.support.atom_count 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 选择 (`selection`) | ["system:SnCu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.SnCu-20.support_atom_count` / ["system_id","model_id"] |
| `systems.SnCu-20.support.atom_ids` | 字段 systems.SnCu-20.support.atom_ids 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.support.charge` | 字段 systems.SnCu-20.support.charge 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 选择 (`selection`) | ["system:SnCu-20"] | pending（信息待补；部分 Intake 仍应编译） | — / ["system_id","model_id"] |
| `systems.SnCu-20.support.construction_constraints` | 字段 systems.SnCu-20.support.construction_constraints 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.support.coordinates_angstrom` | 字段 systems.SnCu-20.support.coordinates_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | Å | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.support.coordination_bonds` | 字段 systems.SnCu-20.support.coordination_bonds 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.support.covalent_bonds` | 字段 systems.SnCu-20.support.covalent_bonds 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.support.donor_atom_ids` | 字段 systems.SnCu-20.support.donor_atom_ids 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.support.elements` | 字段 systems.SnCu-20.support.elements 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.support.formal_charges` | 字段 systems.SnCu-20.support.formal_charges 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.support.formula` | 字段 systems.SnCu-20.support.formula 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 是 | 选择 (`selection`) | ["system:SnCu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.SnCu-20.support_motif` / ["system_id","model_id"] |
| `systems.SnCu-20.support.multiplicities` | SnCu-20 support 对象的自旋多重度候选。 | 整数数组 (`integer_array`) | — | — | 是 | 选择 (`selection`) | ["system:SnCu-20"] | pending（信息待补；部分 Intake 仍应编译） | `systems.SnCu-20.support_multiplicities` / ["system_id","model_id"] |
| `systems.SnCu-20.support.spin_candidates` | 字段 systems.SnCu-20.support.spin_candidates 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 构建 (`construction`) | ["system:SnCu-20"] | stage_blocker（仅到对应阶段时阻塞） | — / ["system_id","model_id"] |
| `systems.SnCu-20.system_id` | 字段 systems.SnCu-20.system_id 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串 (`string`) | — | — | 否 | 选择 (`selection`) | ["system:SnCu-20"] | pending（信息待补；部分 Intake 仍应编译） | — / ["system_id","model_id"] |

### tasks（21 项）

| canonical path | 含义 | 类型 | 单位 | allowed_values | 负责人确认 | 阶段 | applicability | missing_behavior | Profile path / scope |
|---|---|---|---|---|---|---|---|---|---|
| `tasks.unscoped.adsorbate_atom_counts_per_catalyst` | 吸附物原子数及其催化剂对应关系；现有来源未确认 WP 归属。 | 对象 (`object`) | — | — | 是 | 规划 (`planning`) | ["work_package:unscoped"] | pending（信息待补；部分 Intake 仍应编译） | — / ["work_package"] |
| `tasks.WP1.isolated_fragment_spin_candidate_count` | WP1 独立片段自旋候选总数，需与详细列表核对。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP1.isolated_fragment_spin_candidate_count` / ["work_package"] |
| `tasks.WP1.isolated_fragment_spin_candidates.Cu13` | Cu13 独立片段的多重度候选。 | 整数数组 (`integer_array`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP1.isolated_fragment_spin_candidates.Cu13` / ["work_package"] |
| `tasks.WP1.isolated_fragment_spin_candidates.Cu20_support` | Cu-20 support 独立片段的多重度候选。 | 整数数组 (`integer_array`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP1.isolated_fragment_spin_candidates.Cu20_support` / ["work_package"] |
| `tasks.WP1.isolated_fragment_spin_candidates.SnCu20_support` | SnCu-20 support 独立片段的多重度候选。 | 整数数组 (`integer_array`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP1.isolated_fragment_spin_candidates.SnCu20_support` / ["work_package"] |
| `tasks.WP1.mace_fmax_ev_per_angstrom` | 字段 tasks.WP1.mace_fmax_ev_per_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 数值 (`number`) | eV/Å | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP1.mace_fmax_ev_per_angstrom` / ["work_package"] |
| `tasks.WP1.orientation_count` | WP1 cluster-support 初始取向数量；scope 必须单独填写。 | 整数 (`integer`) | orientations | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP1.support_cluster_docking_orientation_count` / ["work_package"] |
| `tasks.WP1.orientation_scope` | 15 个初始取向的计数范围。 | 字符串 (`string`) | — | ["per_catalyst","across_both_systems"] | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP1.orientation_scope` / ["work_package"] |
| `tasks.WP1.retained_structurally_distinct_candidates_per_catalyst` | 字段 tasks.WP1.retained_structurally_distinct_candidates_per_catalyst 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 对象 (`object`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP1.retained_structurally_distinct_candidates_per_catalyst` / ["work_package"] |
| `tasks.WP1.summary_fragment_single_point_count` | WP1 摘要中声明的片段单点计算数量，不自动等于已批准执行数。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP1"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP1.summary_fragment_single_point_count` / ["work_package"] |
| `tasks.WP2.cell_sizes_angstrom` | 字段 tasks.WP2.cell_sizes_angstrom 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数数组 (`integer_array`) | Å | — | 是 | 规划 (`planning`) | ["work_package:WP2"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP2.cell_sizes_angstrom` / ["work_package"] |
| `tasks.WP2.representative_sncu20_models` | 字段 tasks.WP2.representative_sncu20_models 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP2"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP2.representative_sncu20_models` / ["work_package"] |
| `tasks.WP3.gas_references` | 字段 tasks.WP3.gas_references 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 字符串数组 (`string_array`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP3"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP3.gas_references` / ["work_package"] |
| `tasks.WP3.hcco_candidates_per_catalyst` | 字段 tasks.WP3.hcco_candidates_per_catalyst 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP3"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP3.hcco_candidates_per_catalyst` / ["work_package"] |
| `tasks.WP3.protonation_products_per_catalyst` | 字段 tasks.WP3.protonation_products_per_catalyst 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP3"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP3.protonation_products_per_catalyst` / ["work_package"] |
| `tasks.WP4.adsorbate_atom_counts_per_catalyst` | 字段 tasks.WP4.adsorbate_atom_counts_per_catalyst 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数数组 (`integer_array`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP4"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP4.adsorbate_atom_counts_per_catalyst` / ["work_package"] |
| `tasks.WP4.adsorbed_state_hessians` | 字段 tasks.WP4.adsorbed_state_hessians 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP4"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP4.adsorbed_state_hessians` / ["work_package"] |
| `tasks.WP4.total_force_evaluations` | 字段 tasks.WP4.total_force_evaluations 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP4"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP4.total_force_evaluations` / ["work_package"] |
| `tasks.WP5.optional_alternative_sn_coordination_models_max` | 字段 tasks.WP5.optional_alternative_sn_coordination_models_max 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP5"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP5.optional_alternative_sn_coordination_models_max` / ["work_package"] |
| `tasks.WP5.sccs_single_points` | 字段 tasks.WP5.sccs_single_points 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP5"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP5.sccs_single_points` / ["work_package"] |
| `tasks.WP5.tzv2p_single_points` | 字段 tasks.WP5.tzv2p_single_points 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 整数 (`integer`) | — | — | 是 | 规划 (`planning`) | ["work_package:WP5"] | pending（信息待补；部分 Intake 仍应编译） | `tasks.WP5.tzv2p_single_points` / ["work_package"] |

### topology_requirements（9 项）

| canonical path | 含义 | 类型 | 单位 | allowed_values | 负责人确认 | 阶段 | applicability | missing_behavior | Profile path / scope |
|---|---|---|---|---|---|---|---|---|---|
| `topology_requirements.explicit_3d_construction_constraints` | 是否已提供可复现的 3D 构建约束。 | 布尔值 (`boolean`) | — | — | 是 | 构建 (`construction`) | ["model_construction"] | stage_blocker（仅到对应阶段时阻塞） | `topology_requirements.explicit_3d_construction_constraints` / [] |
| `topology_requirements.explicit_atom_ids` | 是否已提供可追溯的原子 ID 清单；true 不能代替实际 atom_ids。 | 布尔值 (`boolean`) | — | — | 是 | 构建 (`construction`) | ["model_construction"] | stage_blocker（仅到对应阶段时阻塞） | `topology_requirements.explicit_atom_ids` / [] |
| `topology_requirements.explicit_coordination_bonds` | 是否已提供逐原子配位键。 | 布尔值 (`boolean`) | — | — | 是 | 构建 (`construction`) | ["model_construction"] | stage_blocker（仅到对应阶段时阻塞） | `topology_requirements.explicit_coordination_bonds` / [] |
| `topology_requirements.explicit_covalent_bonds_and_orders` | 是否已提供逐原子共价键及键级。 | 布尔值 (`boolean`) | — | — | 是 | 构建 (`construction`) | ["model_construction"] | stage_blocker（仅到对应阶段时阻塞） | `topology_requirements.explicit_covalent_bonds_and_orders` / [] |
| `topology_requirements.explicit_donor_atoms` | 是否已提供 donor atom IDs。 | 布尔值 (`boolean`) | — | — | 是 | 构建 (`construction`) | ["model_construction"] | stage_blocker（仅到对应阶段时阻塞） | `topology_requirements.explicit_donor_atoms` / [] |
| `topology_requirements.explicit_elements` | 是否已提供逐原子元素映射；true 不能代替实际 elements。 | 布尔值 (`boolean`) | — | — | 是 | 构建 (`construction`) | ["model_construction"] | stage_blocker（仅到对应阶段时阻塞） | `topology_requirements.explicit_elements` / [] |
| `topology_requirements.explicit_formal_charges` | 是否已提供逐原子形式电荷。 | 布尔值 (`boolean`) | — | — | 是 | 构建 (`construction`) | ["model_construction"] | stage_blocker（仅到对应阶段时阻塞） | `topology_requirements.explicit_formal_charges` / [] |
| `topology_requirements.explicit_spin_candidates` | 是否已提供有明确对象 scope 的自旋候选。 | 布尔值 (`boolean`) | — | — | 是 | 构建 (`construction`) | ["model_construction"] | stage_blocker（仅到对应阶段时阻塞） | `topology_requirements.explicit_spin_candidates` / [] |
| `topology_requirements.formula_alone_is_insufficient` | 字段 topology_requirements.formula_alone_is_insufficient 的负责人输入值；应与项目 Profile 和来源证据逐项对账，不得以常识补值。 | 布尔值 (`boolean`) | — | — | 是 | 构建 (`construction`) | ["model_construction"] | stage_blocker（仅到对应阶段时阻塞） | `topology_requirements.formula_alone_is_insufficient` / [] |

## 6. 三种状态：输入错误、pending、阶段 blocker

- **input_error**：TOML 格式错误、重复键、未知路径、类型不匹配或不满足目录约束。这代表输入文件不可按契约解释，需修复。
- **pending**：字段未填写、只有参考值、或还没有负责人决定。有效的部分 Intake 必须仍然可以编译成 Manifest；未决信息应记录为 field-level pending/unresolved，而不是终止整个编译。
- **stage_blocker**：字段只在目录声明的阶段真正需要时成为 blocker。例如 atom IDs 或坐标缺失可以阻止 construction，但不应阻止先生成 intake Manifest。
- **not_applicable**：根据目录的 applicability 条件，当前 model/type/task 不适用。不能用猜测或空值自行宣告 not applicable。

目录中每一个字段的缺失行为已经逐项列出。不要把所有 pending 合并成一个全局门禁，也不要为了逻辑自洽让常规入料提前终止。

## 7. ModelRecipe 与 topology

#113 目录当前把通用模型字段放在 `model_recipe.model_type`、`model_recipe.scientific_role` 和 `model_recipe.parameters`。原子级拓扑并不在一个自创的 `model_recipe.topology` 表中，而是按对象 scope 放在 `systems.<system-id>.cluster`、`.support` 或 `.complete_model` 下。构建要求布尔标记位于 `topology_requirements.*`，例如 atom IDs、元素映射、共价键/键级、配位键、donor IDs、形式电荷、自旋候选和 3D constraints 是否已有来源支持。

布尔值 true 不能替代实际 ID、键、供体或坐标内容。真实对象数据必须进入对应 system/object 的字段，并附来源证据。不要通过元素清单、formula、文献 motif 或自然语言“有配位”来推断完整图结构。

## 8. Profile reconciliation、Evidence 与 SHA

Owner Intake、原始 DOCX 和 Project Profile 是不同 provenance：
- Intake 明确填写的值应作为 `owner_intake` 来源 claim/EvidenceRef，绑定原始 TOML SHA-256、文件名、字节大小、canonical path、类型、单位和源行号。
- Project Profile 只能作为独立 `profile` 来源展示，不能合并伪装成 Intake claim。
- DOCX 保持自己的原始 SHA 和段落/表格 locator；不能将 DOCX 内容混进 TOML 来源记录。
- Profile reconciliation 应逐字段区分一致、冲突、profile-only、both-missing 和 owner-decision-pending。冲突按同一 canonical path + 相同 system/WP/model/artifact scope 判断；不同 scope 的值不应冲突。
- DecisionRecord 是独立审计记录。字段里有值但没有确认记录时，状态仍可能是 owner-decision-pending。

修改 TOML 后，SHA 会改变；新 Manifest 必须记录新文件字节的 SHA，而不是复用旧 SHA。编译后要 read-back 对照源文件、line locator、EvidenceRef、Profile reconciliation 和 DecisionRecord。

## 9. 语法验证与编译入口

纯语法验证（Python 3.11+）：

```powershell
python -c "import pathlib,tomllib; p=pathlib.Path('projects/corr_dft_v4_1/intake_template.toml'); tomllib.loads(p.read_text(encoding='utf-8')); print('TOML syntax OK')"
```

目标编译入口（由并行 Issue #113 实现；当前分支尚未包含 API/CLI，因此这条命令在实现发布前不可视为已验证可用）：

```powershell
python -m pipeline_contracts.cli compile-v41-intake projects/corr_dft_v4_1/intake_template.toml --output manifest.json
```

可选参数：`--plan-version <version>`。有效的部分 Intake 必须生成现有 Project Manifest 格式，保留 pending 信息，不能因为构建阶段所需字段缺失就整体编译失败。Manifest 生成不代表 Builder、Calculator、DFT/HPC、Approval 或 Freeze 已授权。

## 10. Frozen DOCX 迁移清单（尚未执行）

指定的 Frozen DOCX 尚未在私有 Data_analysis 仓库约定位置提供。本指南没有检查原始文件，也没有完成迁移。待私有文件可用后：

- [ ] 对 Frozen 原件记录文件名、版本、字节数、SHA-256 和私有存储位置，原件不改写。
- [ ] 从正文/表格逐项提取 project identity、research goal、scientific role、科学边界和 prohibited scope，并保留精确 locator。
- [ ] 对 Cu-20 / SnCu-20 分别提取 cluster、support、complete_model 的公式/组成、原子数、电荷、电子数和 multiplicities；不可跨对象补全。
- [ ] 提取 WP1 orientation 数量和 scope、三个 fragment-spin candidate lists、candidate count、summary single-point count、候选保留范围及负责人决策。
- [ ] 把 WP2–WP5 任务、数量、依赖、输出、资源需求和尚未明确 WP 归属的内容逐项映射到目录路径。
- [ ] 提取 engine/version、XC、dispersion、cutoff、periodicity、Poisson、cell/vacuum、SCF、smearing、mixing、optimizer、force threshold、CHE/SCCS/basis settings，并保留原文单位。
- [ ] 收集 model_type、scientific_role、parameters、shape/model applicability 和适用时的 lattice/vacuum/shape 参数。
- [ ] 对每个 cluster/support/complete_model 收集原子 ID、元素、共价键/键级、配位键、donor IDs、formal charges、spin candidates 和有来源的 3D constraints。
- [ ] 没有来源、WP 归属不明、单位缺失、Profile-only、前后矛盾或需要负责人选择的字段全部保留 pending/conflict，不自行修补。
- [ ] 写入 TOML 后对照 Frozen DOCX 原文 locator 和 Profile reconciliation；分别保存 TOML 与 DOCX SHA。
- [ ] 编译有效的 partial Intake，read-back Manifest 核查 EvidenceRef、SHA、line locator、pending 原因和 DecisionRecord。
- [ ] 将差异和负责人待定事项独立报告；不修改 Frozen 原件，不将合成测试说成真实 DOCX 验收。

## 11. 提交前自检

- [ ] 文件是 UTF-8 TOML，标准库 `tomllib` 可解析。
- [ ] 使用本指南第 5 节目录中的 canonical path；没有自己造字段名。
- [ ] system/WP/model scope 完整保留，cluster/support/complete_model 字段不混用。
- [ ] WP1 orientation count/scope、三类 fragment spin candidates、候选总数、summary single-point count 分开。
- [ ] 没有将 Profile 值复制成 owner Intake claim。
- [ ] 所有缺失字段均保留 pending 或目录指定的状态。
- [ ] 负责人决策用独立 DecisionRecord 表示，未确认项没有标成 confirmed/approved。
- [ ] 原子图和三维约束均有证据；没有证据时保留 pending。
- [ ] Manifest 中 owner Intake、Profile、DOCX 来源及其 SHA/locator 仍可区分。
