# CORR DFT v4.1 TOML Intake 填写与编译说明

## 1. 用途与边界

intake_template.toml 是 CORR DFT v4.1 的结构化补充入口。编译器读取 TOML，生成现有 Project Manifest v1.0.0，不会另造 Manifest，也不会修改既有 DOCX Reader 或 compile-v41-docx 路径。

此入口只负责收集和保留信息，不替代科学审查：
- 不会把 Project Profile 的值复制为 Intake/Manifest 的事实；Profile 只进入独立的 profile_overlay 和逐字段对照记录。
- 不会根据化学式推算电子数、根据模型描述生成原子拓扑、推断 WP 数量或自动选择自旋态。
- 不会批准模型、冻结 CalculationPlan、调用 Builder、注册 Data_analysis Artifact、提交 CP2K/DFT/HPC/Slurm 作业。
- TOML 文件的 SHA-256、字段名、解析值、单位和源行号被分别保留。原文件字节会作为 Project Run 的 source 文件保留。

## 2. 填写规则

1. 只填写能够从已确认来源或明确 Owner 决策中支持的值。保持空白比猜测更好。
2. 空字符串、空数组、空表、TBD、PENDING、UNKNOWN 均表示未提供，不是科学数据。
3. 不要把单位附加到数值字符串。单位由字段名固定，例如 cutoff_ry = 500、cell_angstrom = [30, 34]、temperature_k = 300。cutoff_ry = "500 eV" 会作为类型/单位错误拒绝。
4. TOML 语法错误、重复键、未知字段、类型错误和非法枚举会给出字段路径及可用的源行号，并以输入错误退出；这与科学字段尚未填写不同。
5. 没填的科学字段进入 unresolved_structured_fields 和 unresolved_definitions，状态为 pending。这不会把整个 Manifest 标为 BLOCKED，也不会禁止当前阶段以外的工作。
6. 同一 system + work package + model scope 下同一规范字段有不同值时，保留所有 Claim 和 Evidence，输出 INTAKE_FIELD_CONFLICT。编译器不会静默选一个值。不同系统、不同 WP 或不同模型范围分别比较。
7. WP1 的摘要单点数与片段自旋候选数是不同字段，不能因为数值不相等就判为冲突；逐个候选和汇总计数都会保留。
8. decision、confirmed_by、rationale 和有效 evidence_refs 必须同时具备，Owner 决策记录才标为 OWNER_CONFIRMED。这只表示已记录 Owner 的选择，不等于模型批准、CalculationPlan 冻结或执行授权。

## 3. 字段目录

以下字段名与模板保持一致。— 表示无数值单位；枚举字段只接受列出的值。数组/表可以为空，空值会被记录为 pending。

### 3.1 项目与研究范围

| TOML 字段 | 含义 / 类型 | 单位或允许值 |
|---|---|---|
| project.project_id | 固定项目 ID | 必须为 corr_dft_v4_1 |
| project.schema_version | Intake schema 版本 | 1.0.0 |
| project.plan_version | 研究计划版本标签 | 字符串 |
| project.scientific_role | 本项目在研究中的科学角色 | 自由文本 |
| project.model_type / project.model_family | 目标模型类型和家族 | 自由文本；需与现有 Builder 能力匹配 |
| research_scope.purpose | 研究目的/待回答问题 | 自由文本 |
| research_scope.not_in_scope | 不做的任务、明确禁止的扩展 | 字符串数组 |

### 3.2 系统、模型层级与电子态

以下四层必须区分，不要把簇、载体和完整模型的值填进同一个字段：

- systems."Cu-20"、systems."SnCu-20"：系统整体信息。
- .cluster：孤立金属簇。
- .support：载体/支撑结构。
- .complete_model：包含载体与金属簇的完整模型。

每层可填写：

| 字段 | 含义 | 单位 / 类型 |
|---|---|---|
| chemical_formula | 化学式或明确的结构组成表达 | 字符串 |
| atom_count | 原子数 | atoms，整数 |
| total_charge | 总电荷 | e，数值 |
| electron_count | 价电子数/电子数；请在来源中确认口径 | electrons，整数 |
| multiplicities | 明确允许考虑的自旋多重度列表 | 2S+1 正整数数组 |

簇、载体和完整模型的多重度不可互相继承。不同系统的同名字段也不会合并。电子数口径不明时留空，并在来源中说明，不要从元素组成自行推算后当作已确认值。

### 3.3 计算方法与数值设置

| TOML 字段 | 含义 | 单位 / 允许值 |
|---|---|---|
| method.engine | 计算引擎及接口 | 字符串 |
| method.xc / method.exchange_correlation | 交换-相关泛函；别名若同时填写会做冲突检查 | 字符串 |
| method.dispersion | 色散修正 | 字符串 |
| method.basis_set / method.pseudopotential | 基组、赝势 | 字符串 |
| method.cutoff_ry / method.rel_cutoff_ry | 截断参数 | Ry，数值 |
| method.periodicity | 周期性边界条件 | NONE、XYZ、XY、XZ、YZ |
| method.poisson_solver | Poisson 求解器 | 字符串 |
| method.cell_angstrom | 盒子/晶胞边长 | Å，数值数组 |
| method.vacuum_angstrom | 真空尺寸 | Å，数值 |
| method.spin_polarized | 是否自旋极化 | TOML 布尔值 |
| method.hessian_method | Hessian/振动方法 | 字符串 |
| method.scf.eps_scf_geometry_optimization_ha | 几何优化 SCF 阈值 | Ha，数值 |
| method.scf.eps_scf_local_hessian_force_ha | 局部 Hessian 力 SCF 阈值 | Ha，数值 |
| method.scf.max_cycles / added_mos | SCF 最大循环数、额外轨道数 | 整数 |
| method.smearing.method / temperature_k | 展宽方法和温度 | K，温度为数值 |
| method.mixing.method / alpha | 混合方法和系数 | 系数字段无单位 |
| method.optimization.force_threshold_ev_per_angstrom | 优化力阈值 | eV/Å |
| method.optimization.energy_tolerance_ha | 优化能量阈值 | Ha |
| method.optimization.max_steps | 最大优化步数 | steps，整数 |
| method.optimization.optimizer / constraints | 优化器和约束说明 | 字符串 |

数值算法参数必须与使用的程序版本、输入模板和方法来源对应。不要把不同阶段的阈值填到同一个键。

### 3.4 WP1—WP5 工作包

每个 tasks.WP1 至 tasks.WP5 都包含：

| 字段 | 含义 |
|---|---|
| task | 工作包目标/任务描述 |
| count | 该工作包明确声明的任务总量 |
| depends_on | 依赖的其他 WP ID 数组，如 ["WP1"] |
| inputs / outputs | 输入文件、数据、Artifact 和预期交付物 |
| resources | 资源表，例如 cpu_cores = 16、memory_gb = 64、walltime_hours = 24 |
| scope_limits | 工作包边界、限制与禁止事项 |

WP1 另有：

| 字段 | 含义 | 单位 / 允许值 |
|---|---|---|
| orientation_count | Orientation 数量 | 整数 |
| orientation_scope | 数量的统计范围 | per_catalyst 或 across_both_systems |
| fragment_spin_candidate_count | 独立片段自旋候选数 | 整数 |
| summary_single_point_count | 摘要中声明的单点计算数量 | 整数 |
| retained_candidates_min / retained_candidates_max | 每个催化剂保留候选数量范围 | 整数 |
| fragment_spin_candidates | 逐项候选表 | 每项含 candidate_id、fragment_id、system_id、model_scope、multiplicity |

model_scope 只能为 cluster、support、complete_model。每项候选必须有可追溯的 ID；不要只填总数而遗漏具体候选，也不要把摘要数量改写成逐项事实。

### 3.5 结构构建与拓扑

| 字段 | 含义 | 单位 / 类型 |
|---|---|---|
| structure.model_type / model_family | 结构构建类型与家族 | 字符串 |
| structure.shape | 形貌/几何形状 | 字符串；必须对应已注册构建能力 |
| structure.element | 单元素簇元素 | 元素符号 |
| structure.lattice_constant_angstrom | 晶格常数 | Å |
| structure.vacuum_angstrom | 真空尺寸 | Å |
| structure.shape_parameters | 形貌专属参数 | 各键的单位应在来源/说明中明确 |
| structure.donor_atom_ids | 显式配位供体原子 ID | 字符串数组 |
| structure.formal_charge | 模型形式电荷 | e |
| structure.multiplicity_candidates | 自旋多重度候选 | 2S+1 正整数数组 |
| structure.construction_constraints | 三维构建约束和限制 | 字符串数组 |
| structure.atoms | 原子逐项清单 | atom_id、element、formal_charge |
| structure.bonds | 键逐项清单 | atom_id_1、atom_id_2、bond_kind、bond_order；配位键另填 donor_atom_id、metal_atom_id |

结构行必须使用明确、唯一的原子 ID，并与键记录的端点一致。配位键与共价键要显式区分。Intake 只保留拓扑声明，不创建坐标、结构文件或 3D 预览。

### 3.6 Owner 决策

decisions.wp1_orientation_scope 的 decision 只能为 per_catalyst 或 across_both_systems。

decisions.wp1_fragment_spin_count 的 decision 只能为 retain_all_candidates 或 select_explicit_candidates。选择子集时在 selected_candidate_ids 中逐一列出候选 ID。

两个决策表都必须填写：
- confirmed_by：实际确认者；
- rationale：理由；
- evidence_refs：填写已存在的 TOML 字段路径，而不是任意文本或猜测的 Evidence ID。

只有决策内容、确认者、理由及有效证据引用全部齐备，才记录为 OWNER_CONFIRMED。记录仍会注明 approval_granted = false，不会替代模型批准或运行授权。

## 4. Profile 对照

编译器把现有 project_profile.json 保留在 Manifest 的 profile_overlay，并按字段生成 profile_reconciliation：

- intake_consistent：Intake 与 Profile 的值一致；
- intake_conflict：两者冲突，双方值和证据保留；
- profile_only：只有 Profile 有值，Intake 仍未填写；
- intake_only：只有 Intake 有值，Profile 未提供；
- both_missing：两边都没有值；
- owner_decision_pending：涉及 WP1 决策但 Owner 决策记录未完整。

Profile 值不会注入 Intake Claim，也不会覆盖 TOML。冲突需要在来源层面审查。

## 5. 编译与后续链路

只生成 Manifest（不创建 Project Run）：

~~~powershell
python -m pipeline_contracts.cli compile-v41-intake projects/corr_dft_v4_1/intake_template.toml --output artifacts/corr_dft_v4_1_manifest.json
~~~

创建保留 TOML 原字节的 Project Run：

~~~powershell
python -m pipeline_contracts.cli project start-intake projects/corr_dft_v4_1/intake_template.toml --state-db .pipeline/state.sqlite --output-root Project_Runs --plan-version v4.1
~~~

后续使用原有入口：

1. project structure-inventory：从同一 Run 的 Manifest 经现有 adapt_manifest_for_scientific_planning 生成 manifest-planning-input/v1，再建立只读 Structure Inventory。Intake 源 SHA 会用于 EvidenceRef 和 Inventory 来源校验。
2. project select-structures：记录明确的 ALL/SPECIFIED 范围选择；它不等于科学批准。
3. 现有 project generate-models：在已有 Inventory/Selection 后进入现有 ModelRecipe 规划入口。该阶段可能继续调用 Builder 进行候选准备，需遵守既有独立审批与执行边界；TOML 编译本身不会触发此命令。
4. 既有 project plan、科学决策、模型批准、CalculationPlan 冻结和计算准备仍按各自的状态与授权执行。

若要检查解析与 Inventory 适配，可使用模板空值生成的 NEEDS_REVIEW Manifest。空值会在 Inventory/Planner 输入中作为缺失证据保留，不会被当作已确认参数。

## 6. 编译结果与错误

正常但未填写完整的模板返回 compilation_status = NEEDS_REVIEW，并写出：
- source_document.intake_source：源类型、格式、schema 版本、原文件 SHA 和行数；
- evidence / claims：非空 TOML 值、原始字段名、解析值、单位、源行号和 SHA；
- field_provenance：每个 Intake 字段的来源状态；
- unresolved_structured_fields / unresolved_definitions：逐字段 pending 原因和适用阶段；
- profile_overlay / profile_reconciliation：独立的 Profile 来源与逐字段对照；
- intake_decision_records：Owner 决策状态及证据引用；
- diagnostics：同范围冲突等非静默诊断。

TOML 语法错误、重复键、未知字段、错误类型/单位或非法枚举会拒绝输入；修正输入文件后重新编译即可。冲突不会导致编译器擅自删除任一来源，也不会因为某个阶段字段缺失而全局封锁所有后续阶段。
