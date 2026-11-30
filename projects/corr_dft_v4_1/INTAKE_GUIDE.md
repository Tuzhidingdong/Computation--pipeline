# CORR DFT v4.1 Intake 填写指南

## 1. 这份文件做什么

`intake_template.toml` 是 CORR DFT v4.1 的负责人结构化入料文件。它是普通 UTF-8 文本，适合 Windows 记事本编辑；程序使用 Python 标准库 `tomllib` 读取。它的目标是把项目定义、体系对象、计算方法、WP 任务、ModelRecipe 构建输入和待决事项表达为明确字段，减少从 Word 排版和自然语言推断字段归属。

它不替代原始 Frozen DOCX，也不把 DOCX 内容自动带入 owner input。旧的 `compile-v41-docx` 路径继续保留。TOML、DOCX、Project Profile 是不同来源，必须分别保存文件名、SHA-256 和来源类型；不能将 Profile 值伪装成负责人填写的 TOML claim。

模板只预填固定元数据 `schema_version`、`project_id` 和 `template_version`。其它注释中的尖括号都是说明，不是值；没有填入的字段按字段目录规则保持 pending。不要为了让文件“看起来完整”而填写猜测值。

## 2. 用记事本编辑

1. 用 Windows 记事本打开 `intake_template.toml`，保持 UTF-8 编码，另存时确保扩展名是 `.toml`，而不是 `.toml.txt`。
2. 找到对应 section，把需要提交的注释键复制/取消注释，并替换为有来源依据的 TOML 值。注释中的 `<...>` 不是合法 TOML 值；不能原样取消注释。
3. 字符串用双引号；布尔值只能写 `true` 或 `false`；整数和小数直接写数字；数组用方括号；对象按 TOML table 表达。字符串内的 `#` 不会开始注释，字符串外的 `#` 才会。
4. 不使用 TOML `null`（TOML 没有 null）、`TBD`、空字符串伪装科学值、虚构的 0、猜测的公式/电荷/自旋/原子图或坐标。字段未定就省略；需解释时增加 `[[pending_fields]]`。
5. 保留 `systems."Cu-20"` 和 `systems."SnCu-20"` 的引号。系统 ID 含连字符，不能改成另一个名称。cluster、support、complete_model 三个对象各自填写，不能共用公式、原子数、电荷或 multiplicity。
6. 每个需要负责人确认的选择，还要单独维护 `[[decision_records]]`。写入一个值不等于批准；`status` 为 pending 时不能声称已经批准。

## 3. 关键字段与路径说明

字段目录 `projects/corr_dft_v4_1/intake_field_catalog.json` 是唯一机器字段字典。每条目录记录都定义 `path`、`type`、`unit`、`allowed_values`、`description_zh`、`owner_confirmation_required`、`stage`、`applicability`、`missing_behavior`、`profile_path` 和 `scope_dimensions`。下表解释模板中当前可见的主要路径；编译和验收以字段目录中的**完整 canonical path** 为准，不得在 TOML 中自行创造同义字段。对目录中 `owner_confirmation_required=false` 的字段，也仍需满足对应 source/evidence 要求。

| canonical path / path family | 含义与类型 | 单位 / 合法值 | 负责人确认 | 阶段 / 适用范围 | 缺失行为 |
|---|---|---|---|---|---|
| `schema_version` | Intake schema 版本，string | 固定 `1.0.0` | 否，模板元数据 | intake / 全项目 | 版本不匹配属于输入错误 |
| `project_id` | 项目标识，string | 固定 `corr_dft_v4_1` | 否，模板元数据 | intake / 全项目 | 错误项目属于输入错误 |
| `template_version` | 模板版本，string | 当前 `1.0.0` | 否，模板元数据 | intake / 全项目 | 按目录版本规则处理 |
| `project.*` | 项目名称、科学角色、模型类型/家族、研究目标、负责人、来源文件标识等 | string 或目录声明的类型；枚举以目录为准 | 通常是 | intake/planning / 全项目 | pending 或阶段性 blocker，以目录为准 |
| `scientific_scope.*`（包括 `scientific_scope.prohibited`）| 研究目的、反应/中间体/产物、热力学范围、禁止事项和假设 | string、boolean、string_array；化学表达必须有来源 | 是（科学边界） | planning / 全项目 | pending；执行前需要的边界字段才成为阶段 blocker |
| `systems."<system-id>".*` | Cu-20 或 SnCu-20 系统级标识、总电荷、电子数等 | integer/number/string；电荷为 e，电子数为 count | 是 | planning / 对应 system_id | pending；不从其他对象继承 |
| `systems."<system-id>".cluster.*` | 有限团簇本身的 formula、atom_count、charge、electron_count、multiplicities | 公式无单位；原子/电子为 count；电荷为 e；multiplicity 为正整数候选数组 | 是 | planning/selection / 对应系统的 cluster | pending；不得用 support 或 complete_model 代填 |
| `systems."<system-id>".support.*` | 支撑体组成/结构基元、atom_count、charge、electron_count、multiplicities | 组成/基元为 string；count；电荷为 e；multiplicity 候选数组 | 是 | planning/selection / 对应系统的 support | pending；不得把 support motif 当 cluster formula |
| `systems."<system-id>".complete_model.*` | 完整 cluster+support 模型的 composition/formula、atom_count、charge、electron_count、multiplicities | 组成/公式无单位；count；电荷为 e；multiplicity 候选数组 | 是 | planning/selection / 完整模型 | pending；不可用 cluster 或 support 单独数据代替 |
| `method.engine`, `method.version` | 计算引擎和版本 | string；精确软件/版本 | 是 | calculation / 适用计算任务 | pending；到计算阶段再阻塞 |
| `method.xc`, `method.dispersion`, `method.basis_set`, `method.pseudopotential` | 泛函、色散、基组、赝势 | string；按目录枚举/受支持值 | 是 | calculation / 相应模型和元素 | pending；到计算阶段再阻塞 |
| `method.cutoff_ry`, `method.rel_cutoff_ry` | 网格截断能 | Ry，正数 | 是 | calculation / GPW 等适用方法 | pending；到计算阶段再阻塞 |
| `method.periodicity`, `method.poisson_solver` | 周期性和 Poisson 求解器 | 目录枚举；不能把 NONE 当成通用默认 | 是 | calculation / 模型类型相关 | pending；到计算阶段再阻塞 |
| `method.cell_sizes_angstrom`, `method.vacuum_angstrom` | 晶胞尺寸/真空层与轴向约定 | Å；必须说明 x/y/z 或适用方向 | 是 | construction/calculation / 适用模型 | pending；只对需要 cell/vacuum 的模型适用 |
| `method.spin_polarized`, `method.smearing_method`, `method.smearing_temperature_K`, `method.mixing_*`, `method.max_scf_iterations` | 自旋极化、展宽、混合和 SCF 设置 | boolean/string/number/integer；温度 K；迭代 count | 是 | calculation / 相应电子结构任务 | pending；到计算阶段再阻塞 |
| `method.scf_eps_scf_ha.geometry_optimization`, `method.scf_eps_scf_ha.local_hessian_force` | 不同任务阶段的 SCF 收敛阈值 | Ha，正数；几何优化与 Hessian/力任务分开记录 | 是 | calculation / 对应 task scope | pending；不得把不同阶段阈值合并 |
| `method.geometry_optimizer`, `method.force_threshold_ev_per_angstrom` | 几何优化器和力收敛阈值 | string；eV/Å，正数 | 是 | calculation / 优化任务 | pending；到计算阶段再阻塞 |
| `method.local_hessian.displacement_angstrom`, `method.local_hessian.frozen_support_and_Cu13` | Hessian 位移和冻结原子等设置 | Å；稳定 atom IDs；boolean | 是 | calculation / Hessian 子任务 | pending；到 Hessian 阶段再阻塞 |
| `method.che.temperature_K`, `method.che.potential_v_vs_rhe`, `method.sccs_dielectric`, `method.basis_sensitivity` | CHE 温度/电位、介电常数、基组敏感性 | K、V vs RHE、无量纲、string | 是 | calculation/reporting / 对应分析 | pending；只在所选分析适用时成为 blocker |
| `tasks.WP1.support_cluster_docking_orientation_count` | WP1 docking orientation 数量 | integer，count | 是 | planning/selection / WP1 + system scope | pending；WP1 执行前 blocker |
| `tasks.WP1.orientation_scope` | orientation 数量口径 | `per_catalyst` 或 `across_both_systems`（最终以目录 enum 为准） | **必须** | planning/selection / WP1；scope 不得丢失 | pending；WP1 blocker，不能静默默认 |
| `tasks.WP1.fragment_spin_candidates` | 按 fragment 分组的 isolated-fragment multiplicity 候选 | object；fragment ID → integer array；正整数 | 是，且需独立 DecisionRecord | selection / WP1 + fragment scope | pending；不能将 Profile 候选自动当 owner approval |
| `tasks.WP1.isolated_fragment_spin_candidate_count` | 候选项总数 | integer，count | 是 | selection / WP1 | pending；需与明细候选核对 |
| `tasks.WP1.summary_fragment_single_point_count` | 摘要中实际 single-point 数 | integer，calculation count | 是 | planning/calculation / WP1 | pending；不得从候选列表条数自动推断 |
| `tasks.WP1.retained_structurally_distinct_candidates_per_catalyst` | 每个系统保留的结构候选数范围 | object，`min`/`max` integer | 是 | selection / 每个 catalyst | pending；不能和 orientation 数混淆 |
| `tasks.WP1.mace_fmax_ev_per_angstrom` | MACE 预筛选力阈值 | eV/Å，正数 | 是 | selection / WP1 prescreen | pending；适用时才阻塞 |
| `tasks.WP2.*` | WP2 的目标、晶胞、SnCu 代表模型数、依赖、产物、资源界限 | 依字段：string/number/array；Å、count | 是 | planning/construction / WP2 | pending；WP2 阶段需要时 blocker |
| `tasks.WP3.*` | WP3 的 HCCO 候选数、质子化产物数、气相参考、依赖、产物和资源 | count、string_array 等 | 是 | planning/selection/calculation / WP3 | pending；WP3 阶段需要时 blocker |
| `tasks.WP4.*` | WP4 的吸附态 Hessian 数、每体系吸附物原子数和总力评估数 | count、integer_array；具体顺序需说明 | 是 | calculation / WP4 | pending；WP4 阶段需要时 blocker |
| `tasks.WP5.*` | WP5 的 SCCS/TZV2P single points、可选 Sn 配位模型数量 | count | 是 | calculation/reporting / WP5 | pending；WP5 阶段需要时 blocker |
| `model_recipe.model_type`, `model_recipe.model_family`, `model_recipe.shape`, `model_recipe.element` | 构建对象类别、家族、形状和元素 | string / 目录枚举 | 是 | construction / 具体 model_id | pending；构建阶段 blocker |
| `model_recipe.lattice_constant_angstrom` | 晶格常数 | Å，正数；仅适用于目录声明的周期/晶体模型 | 是 | construction / applicable model only | 不适用时 not_applicable；不能对有限团簇强制要求 |
| `model_recipe.vacuum_angstrom`, `model_recipe.shape_parameters` | 真空和 shape-specific 参数 | Å 或目录定义的 object/number | 是 | construction / 依 model_type 与 shape | pending 或 not_applicable，按目录条件判断 |
| `model_recipe.topology.*` | atom IDs、元素、共价键/键级、配位键、donor IDs、形式电荷、自旋候选、质子化和来源引用 | object/array；键关联稳定 atom IDs；形式电荷以 e；multiplicity 为正整数 | 是 | construction / fragment/model scope | pending；需要构建该模型时才 blocker |
| `model_recipe.construction_constraints.*` | 坐标系、坐标、锚定/冻结/可动原子、键长/角度区间、平面/对称和 cluster-support 间距 | Å、degree、atom IDs；坐标为三维数值 | 是 | construction / 对应 model_id | pending；不得根据化学常识补坐标 |
| `resources.*` | CPU、内存、walltime、并行度、GPU、scratch、软件白名单和禁止操作 | cores、GB、min、task count、目录枚举 | 是（资源所有者） | planning / WP/task scope | pending；资源调度前 blocker |

> 注意：本表是面向填写人的路径说明。字段类型、合法值、条件适用性和缺失行为的最终机器判定，必须与当前分支上的 `intake_field_catalog.json` 逐项一致。若发现不一致，以目录为准，并修订模板/本指南；不能为了让某个文件通过校验而改出第二套字段名。

## 4. 三类对象和电子态不能混用

每个系统分别维护 `cluster`、`support`、`complete_model`：

- `cluster` 是有限金属团簇对象；它有自己的组成/分子式、原子数、电荷、电子数和 multiplicity 候选。
- `support` 是支撑体对象；它有独立组成/结构基元、原子数、电荷、电子数和 multiplicity 候选。support motif 不是 cluster formula。
- `complete_model` 是实际完整模型；它的组成、原子数、电荷、电子数和 multiplicity 不能从 cluster 或 support 任意拼凑或继承。

同时保留 system 级字段和每个对象级字段。填写电荷时说明它属于哪个对象；填写 multiplicities 时说明对象、fragment 和候选含义。一个对象的自旋候选不能复制到另一个对象。

## 5. WP1 的四个独立概念

WP1 至少有四个不可互相替代的字段：

1. `support_cluster_docking_orientation_count`：orientation 的数值数量。
2. `orientation_scope`：数量口径，必须明确 `per_catalyst` 还是 `across_both_systems`。不能仅凭“15 orientations”猜测。
3. `fragment_spin_candidates` 与 `isolated_fragment_spin_candidate_count`：逐 fragment 的自旋候选明细和候选总数。每个候选 ID 的 fragment 与 multiplicity 必须可追溯。
4. `summary_fragment_single_point_count`：摘要中的 single-point 计算次数。它不是 spin 候选总数的别名；共享 fragment 是按一次还是按系统重复计数，必须在任务计划中说明。

值写入 TOML 不等于负责人批准。特别是 `orientation_scope` 和“保留哪些 fragment-spin 候选”必须在独立 `[[decision_records]]` 中记录 decision、status、confirmed_by、rationale 和 evidence_refs。未完成的记录保持 `status = "pending"`。

## 6. ModelRecipe：拓扑和三维约束

不要把化学式、元素列表、结构基元或自然语言中的“配位”描述当成完整 atom graph。构建阶段所需信息应显式给出：

- 原子稳定 ID、元素、来源原子顺序/编号约定；
- 共价键及键级、金属配位关系、donor atom IDs；
- 每个适用对象的 formal charge、spin/multiplicity 候选和质子化状态；
- 坐标系与 Å 单位的三维坐标，anchor/frozen/movable atom ID 集合；
- 键长/角度区间、平面/对称、团簇-支撑体相对位置等 construction constraints；
- 与结构记录对应的 source Artifact/EvidenceRef、原始字节 SHA-256 和 locator。

`model_type`、`shape`、`element`、`lattice_constant_angstrom`、`vacuum_angstrom` 和 shape-specific 参数按目录的 applicability 条件填写。晶格常数不是所有有限团簇的必填项。尚无依据的字段保持 pending，而不是由 Profile、LLM 或常识猜测。

## 7. pending、输入错误和阶段 blocker

这三者不是一回事：

- **输入错误（input error）**：TOML 语法错误、重复键、未知字段、字段类型不合法、非法单位或不允许的 enum。它表示当前文件不能按约定解释，需要修正输入。
- **待补信息（pending）**：字段缺失、明确留空或由 `[[pending_fields]]` 标记。有效的部分 Intake 仍必须能够编译成 Manifest；pending 不应让整个编译器退出。
- **阶段性 blocker（stage blocker）**：只有当流程真正进入需要该字段的阶段，该字段才阻止对应阶段继续。例如 atom graph 缺失可以是 construction blocker，但不应阻止 intake Manifest 先生成。
- **not_applicable**：字段对当前模型类型/任务明确不适用。必须由目录条件判定，不能用空值伪装。

不能为了形式完整，把所有 pending 都升级为全局终止门禁。Manifest 应保留未决字段和原因，Planner/Resolver 在具体阶段读取相关状态。

## 8. Profile reconciliation、证据与 SHA

编译器对每个 canonical field path 应分别保留 owner Intake 和 Profile provenance，并逐项报告：

- `intake/profile consistent`：两种来源都有值且一致；
- `conflict`：同一字段、同一 system/WP/model/artifact scope 的值不一致；两份证据都要保留；
- `profile-only`：仅 Profile 有值，不等于负责人确认；
- `both missing`：两边都没有值；
- `owner-decision-pending`：字段值可能存在，但独立 DecisionRecord 未完成。

不同 system、WP、model 或 artifact scope 的值不能误判为冲突。不要把 Profile 值复制到 TOML owner input。若 Profile 中有参考值但未确认，应在 `[[pending_fields]]` 中解释“Profile reference only; owner confirmation required”，而不是把参考数字写成 owner claim。

每个提交字段都要能回溯到 TOML 的 source SHA-256、文件名/字节大小、canonical path、单位、源类型 `owner_intake` 和原始行号。Manifest 中的 `source_document` / `intake_source` 应指向 TOML；DOCX 和 Profile 各保留自己的来源身份。修改 TOML 后 SHA 会改变，应以新编译产物为准，不能沿用旧证据。

## 9. 检查、编译和查看结果

在 Python 3.11 或更高版本中，先做纯 TOML 语法检查：

```powershell
python -c "import pathlib,tomllib; p=pathlib.Path('projects/corr_dft_v4_1/intake_template.toml'); tomllib.loads(p.read_text(encoding='utf-8')); print('TOML syntax OK')"
```

然后使用仓库提供的 Intake 编译入口（由 Issue #113 实现）：

```powershell
python -m pipeline_contracts.cli compile-v41-intake projects/corr_dft_v4_1/intake_template.toml --output manifest.json
```

需要指定计划版本时再加 `--plan-version <version>`。纯语法检查通过不代表字段目录校验通过；编译器还会校验 canonical path、类型、单位、allowed values、行号和 SHA 证据。一个字段很多仍 pending 的有效文件，也应该先输出 Manifest 和 pending 记录。

查看 Manifest 时重点检查：

1. `source_document` / `intake_source` 中的 TOML 文件名、byte size、SHA-256、parser；
2. owner input claims 的 `source_type`、canonical path、value、unit、source SHA、行号；
3. `unresolved` / `pending` 是否保留字段路径和原因；
4. `profile_overlay` 与 owner Intake 是否仍是两套来源；
5. `profile_reconciliation` 是否逐字段列出一致、冲突、Profile-only、两边缺失和 DecisionRecord pending；
6. `decision_records` 是否独立存在，且未确认项没有被标为 approved/confirmed；
7. read-back 后的 SHA、来源、字段值和证据定位是否一致。

编译到 Manifest 不是 Builder、Calculator、DFT 或 HPC 授权。它也不代表 scientific approval、Approval 或 Freeze。

## 10. 从原始 Frozen DOCX 迁移的清单

指定的原始 Frozen DOCX 尚未在私有 `Data_analysis` 仓库的约定位置提供。本指南没有读取它，也没有完成迁移。待负责人将文件放到经授权的私有位置后，按以下清单迁移；不要把私有 DOCX 上传到公开 `Computation--pipeline` 仓库。

- [ ] 记录 Frozen DOCX 的原始文件名、文件大小、SHA-256、版本和私有存储位置；保留原件不改写。
- [ ] 提取项目身份、scientific role、研究目标、研究边界、明确不做事项和假设，并分别记录段落/表格 locator。
- [ ] 对 Cu-20、SnCu-20 分别提取 cluster、support、complete_model 的 composition/formula、atom count、charge、electron count 和 multiplicity；不能跨对象推断。
- [ ] 对 WP1 记录 orientation 数量及 scope、逐 fragment spin candidates、候选总数、summary single-point count、保留候选范围和独立 owner decisions。
- [ ] 对 WP2–WP5 逐个记录目标、工作项、数量、依赖、输出、资源及哪些内容尚未明确归属到 WP。
- [ ] 逐项提取计算引擎/版本、XC、dispersion、basis/pseudopotential、cutoff、periodicity、Poisson、cell/vacuum、SCF、smearing、mixing、优化和力阈值，并保留原文单位。
- [ ] 为 ModelRecipe 收集 model type/family、shape、element、适用的 lattice constant/vacuum/shape 参数，以及 atom IDs、elements、bond graph、coordination/donor IDs、formal charge、spin candidate 和三维约束的真实来源。
- [ ] 对每个无法归属、数值不一致、缺少单位或只有 Profile 参考值的字段建立 pending/conflict，不自行修补。
- [ ] 将迁移值写入 TOML 后，逐字段对照 Frozen DOCX locator 与 Profile reconciliation；TOML source SHA 与 Frozen DOCX SHA 分别保留。
- [ ] 编译后 read-back Manifest，核实 evidence ID、source SHA、line locator、canonical path、DecisionRecord 和 pending 原因。
- [ ] 将迁移差异和负责人待决事项单独报告；不修改 Frozen 原件，不宣称合成测试等于真实 DOCX 验收。

## 11. 提交前核对

- [ ] TOML 是 UTF-8，使用标准 TOML 语法，未出现 `null` / `TBD` / 猜测值。
- [ ] system ID 和 WP ID 原样保留，canonical path 不另起别名。
- [ ] cluster、support、complete_model 的公式/组成、原子数、电荷、电子数和 multiplicity 分开。
- [ ] WP1 orientation scope、fragment spin candidates、candidate count 和 summary single-point count 分开。
- [ ] 需要负责人确认的值均有独立 DecisionRecord；仅填写值不代表批准。
- [ ] atom-indexed topology 和 3D constraints 都有真实来源；没有来源就保持 pending。
- [ ] Profile 参考值没有冒充 owner input；DOCX 也没有被上传到公开仓库。
- [ ] 纯 TOML 语法验证通过，随后编译结果包含逐字段 evidence/SHA/pending/reconciliation。
- [ ] 仅在对应阶段条件满足时处理 blocker；不因后续阶段缺项而阻止有效 Intake 编译。
