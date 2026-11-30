# 通用结构建模 Capability / Operation 架构契约（草案）

- 基线仓库：\`Tuzhidingdong/Computation--pipeline\`
- 基线提交：\`8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c\`（PR #37 HEAD）
- 文档状态：架构草案；不代表代码已实现或任何 capability 已获准用于真实科研模型
- 范围：Pipeline 001 对结构建模能力的描述、规划、组合、验收和状态治理
- 非目标：本文件不实现 Builder/Validator，不注册新插件，不引入依赖，不生成/批准任何科研结构

## 1. 设计结论与不可突破的边界

**结构建模不是一个单一的“多元素 Builder”操作。** 至少要区分以下 operation；不同 operation 可以由不同的成熟工具提供，并在一个 ModelRecipe 中显式串联：

| operation_type | 职责 | 必须输入 | 不得冒充 |
|---|---|---|---|
| \`SEED_GEOMETRY_GENERATION\` | 按明确模型定义创建初始几何/种子结构 | 模型族、形状/晶格/尺寸/边界等适用参数及其来源；或明确引用已有父结构 | 不得从化学式猜形状、晶格、拓扑、支撑体或吸附构型 |
| \`COMPOSITION_OCCUPANCY_ORDERING\` | 在**已经存在且 SHA 验证的 seed** 上分配元素占位、枚举有序候选 | seed Artifact、精确整数组成、eligible/fixed sites、身份映射和候选搜索约束 | 不得创建 seed geometry；不得改变 seed 几何来掩盖缺少 seed |
| \`SUBSTITUTION_DOPING\` | 在明确位点上执行取代、装饰或掺杂 | 输入结构 Artifact、替换规则、允许位点、组成变化和固定约束 | 不得擅自选择掺杂位置、浓度或化学环境 |
| \`STRUCTURE_TRANSFORMATION\` | 超胞、表面、吸附、界面、溶剂组装、初始反应路径等结构变换 | 输入结构 Artifact、变换参数、原子映射及变换不变量 | 不得把初始路径/装配结果称为优化后的稳定结构 |
| \`GEOMETRY_OPTIMIZATION\` | 使用明确 calculator/势函数优化坐标 | 结构 Artifact、calculator/版本、参数、约束、收敛标准和执行环境 | 不得由候选生成、ASE read-back 或几何验证冒充 |
| \`ENERGY_EVALUATION\` | 对明确结构执行能量/性质计算 | 结构 Artifact、calculator/方法/版本、电子态、边界条件、收敛和运行证据 | 不得由模型排序、经验规则或无实际计算结果的估计冒充 |

### 1.1 当前基线可复用内容

下列事实按上述精确提交核对：

1. 已有唯一的 Scientific Planning schema，包含 \`ModelRecipe\`、\`DecisionRecord\`、\`EvidenceRef\`、\`ObjectRef\`、\`Provenance\` 和 PlanningBundle；不需要再创建平行 Recipe schema。
2. Manifest adapter 将 Manifest Claims/Evidence 转换为 planning input，并保留无法无损映射的数据为 unresolved；Claim 的存在不会自动升级为科学确认。
3. ModelRecipe Planner 负责形成有证据的构建计划，不直接生成坐标、不猜拓扑、不调用 Builder、不注册 Data_analysis Artifact。
4. \`pipeline_contracts/model_plugins/structure/adapters.py\` 的 \`plugin_routes()\` 是当前结构插件路由声明来源；\`ModelPluginRegistry\` 是薄 facade；\`structure_generation_adapter\` 按 operation 路由并验证调用参数。
5. 现有 ASE finite-cluster 路由仅声明 **unary isolated cluster**。它不是 alloy seed Builder，也不是 alloy occupancy ordering。
6. ACAT 属于在已有 ASE seed/Atoms 上生成组成占位候选的 ordering capability，不是从模型定义创建 seed geometry 的 capability。**在本基线 PR #37 的结构插件路由中，ACAT 尚未注册**；PR #32 的实现和回归/独立复审必须按其自己的 SHA 与验收状态处理，不能因本文描述而宣称已集成。
7. 项目已有 Data_analysis 的 Artifact 注册/解析接口和候选 Review/Approval 路径，但目前部分候选 Review/Approval 代码位于 CORR v4.1 项目插件中。通用能力必须复用现有门禁/Artifact owner，不得复制出第二套 Registry、Artifact Store 或审批数据库。

### 1.2 代码基线索引

- [Scientific Planning schema](https://github.com/Tuzhidingdong/Computation--pipeline/blob/8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c/docs/architecture/schemas/scientific-planning.schema.json)
- [Manifest adapter](https://github.com/Tuzhidingdong/Computation--pipeline/blob/8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c/pipeline_contracts/scientific_planning/manifest_adapter.py)
- [ModelRecipe Planner](https://github.com/Tuzhidingdong/Computation--pipeline/blob/8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c/pipeline_contracts/scientific_planning/model_recipe_planner.py)
- [Structure plugin routes and ASE builders](https://github.com/Tuzhidingdong/Computation--pipeline/blob/8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c/pipeline_contracts/model_plugins/structure/adapters.py)
- [Structure plugin registry facade](https://github.com/Tuzhidingdong/Computation--pipeline/blob/8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c/pipeline_contracts/scientific_planning/plugin_registry.py)
- [Structure generation adapter](https://github.com/Tuzhidingdong/Computation--pipeline/blob/8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c/pipeline_contracts/scientific_planning/structure_generation_adapter.py)
- [Finite-cluster ModelRecipe notes](https://github.com/Tuzhidingdong/Computation--pipeline/blob/8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c/docs/architecture/FINITE_CLUSTER_MODEL_RECIPE.md)
- [ProjectPipeline orchestration](https://github.com/Tuzhidingdong/Computation--pipeline/blob/8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c/pipeline_contracts/project_pipeline.py)
- [Existing candidate Review package](https://github.com/Tuzhidingdong/Computation--pipeline/blob/8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c/projects/corr_dft_v4_1/model_plugin/review.py)
- [Existing explicit Approval record](https://github.com/Tuzhidingdong/Computation--pipeline/blob/8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c/projects/corr_dft_v4_1/model_plugin/approval.py)
- [Data_analysis Artifact bridge](https://github.com/Tuzhidingdong/Computation--pipeline/blob/8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c/projects/corr_dft_v4_1/model_plugin/artifacts.py)

## 2. Capability 与 Operation 的契约

Capability 表示一个可复用工具/适配器在明确范围内提供的一组能力；Operation 是其中可被 Recipe 调度的最小、可验证动作。一个 Capability 可声明多个 Operation；同一 Operation type 也可以有多个 Capability 实现。不能把 provider 名称、模型族或 Python 包名称本身当成能力证明。

### 2.1 Capability descriptor（字段级契约）

| 字段 | 类型 | 必需 | 含义/校验 |
|---|---|---:|---|
| \`schema_version\` | string | 是 | Capability descriptor schema 版本；与 Python 包版本分开 |
| \`capability_id\` | string | 是 | 稳定、全局唯一 ID；版本升级不随意更名 |
| \`capability_version\` | string | 是 | 契约/适配器版本；不可用运行时包版本替代 |
| \`provider\` | object | 是 | \`provider_id\`、软件/项目名、可调用适配器 entrypoint |
| \`provider.version\` | string/null | 是 | 实际检测版本；未检测到时为 null/unknown，不伪造 |
| \`model_families\` | string[] | 是 | 支持模型族，如 MOLECULE、FINITE_CLUSTER、CRYSTAL、SURFACE、INTERFACE |
| \`supported_elements\` | object | 否 | 元素集合/周期表范围及限制；未知必须显式表示，不得默认“全部支持” |
| \`operations\` | OperationDeclaration[] | 是 | 本 capability 实际实现的操作声明，至少一项 |
| \`dependencies\` | Dependency[] | 是 | 依赖声明；允许空数组；必须区分 required/optional |
| \`source_evidence_refs\` | EvidenceRef[] | 是 | 官方 API、版本、许可、测试或本地验证的可追踪证据 |
| \`applicability\` | object | 是 | 适用模型族、几何类型、PBC、输入 Artifact、角色/前置条件 |
| \`invariants\` | string[] | 是 | capability 层必须始终保持的不变量 |
| \`limitations\` | string[] | 是 | 已知不支持场景；不得只写在 README 而不进入可查询声明 |
| \`license\` | object | 是 | SPDX ID/许可证文件来源/分发限制；不明时标为 UNKNOWN 并阻止引入 |
| \`integration_status\` | enum | 是 | \`NOT_REGISTERED\` / \`PLANNABLE_ONLY\` / \`IMPLEMENTED_UNVERIFIED\` / \`VERIFIED_FOR_SCOPE\` / \`DEPRECATED\` |
| \`availability\` | object | 是 | 当前运行环境依赖探测结果、平台、版本兼容结果；动态结果不得写成静态支持承诺 |
| \`errors\` | ErrorDeclaration[] | 是 | 已知错误代码、失败阶段、可否安全重试；可为空数组 |

Capability 不因软件安装而自动成为 \`VERIFIED_FOR_SCOPE\`。只有公开 API、固定版本、适配器、针对该 operation 的测试/验证证据全部闭合后，才能在对应适用范围内升级状态。能力声明可以是“可规划但不能执行”，不能把 \`PLANNABLE_ONLY\` 映射成可执行。

### 2.2 OperationDeclaration（字段级契约）

| 字段 | 类型 | 必需 | 含义/校验 |
|---|---|---:|---|
| \`operation_id\` | string | 是 | 稳定唯一 ID，例如 \`build_cluster_seed_geometry\`；不能仅靠模型族推导 |
| \`operation_type\` | enum | 是 | 只能取第 1 节定义的六类之一 |
| \`input_contract\` | object | 是 | 命名输入、类型、schema/version、是否必需、Artifact/来源要求 |
| \`output_contract\` | object | 是 | 输出角色、格式、结构 schema、是否为 candidate/intermediate |
| \`parameter_contract\` | object | 是 | 必需/可选参数、类型/单位/范围、来源要求、是否科学决策字段 |
| \`applicability\` | object | 是 | 模型族、组成/元素范围、PBC、结构/站点前置条件、排除条件 |
| \`source_evidence_refs\` | EvidenceRef[] | 是 | operation 级 API/算法/版本/许可依据，可继承 capability 证据但不可省略关键依据 |
| \`dependencies\` | Dependency[] | 是 | operation 特有依赖；精确运行版本必须写入执行 receipt |
| \`invariants\` | string[] | 是 | operation 必须验证的输入/输出不变量 |
| \`limits\` | object | 是 | 搜索空间、候选数、原子数、内存/平台限制；无上限也必须明确说明 |
| \`side_effects\` | enum[] | 是 | \`READ_ONLY\`、\`LOCAL_FILES\`、\`ARTIFACT_REGISTRATION\`、\`REMOTE_EXECUTION\` 等 |
| \`execution_status\` | enum | 是 | \`PLANNABLE_ONLY\`、\`AVAILABLE\`、\`UNAVAILABLE\`、\`INCOMPATIBLE\`、\`DISABLED\` |
| \`failure_modes\` | ErrorDeclaration[] | 是 | 已知失败及确定性处理方式 |

### 2.3 Dependency 与 ErrorDeclaration

Dependency 至少包含：

- \`distribution\`、\`import_name\`：包分发名和 import 名分别记录。
- \`required\`：缺失是否阻断当前 operation；optional 不表示可以静默换算法。
- \`version_constraint\`：允许范围；\`exact_version\`：运行时实际解析版本。
- \`applies_to_operations\`：精确到依赖该包的 operation。
- \`platforms\`、\`python_constraint\`：兼容范围；未核验值标记 unknown。

ErrorDeclaration 至少包含 \`code\`、\`stage\`、\`classification\`、\`retryable\`、\`user_action_required\`。运行期错误实例还须包含 \`message\`、\`details\`、\`attempt_id\` 和相关输入 Artifact SHA。不能用空 catch、无差别 fallback 或“换一个工具试试”掩盖失败。

## 3. 六类 operation 的输入输出边界

### 3.1 Seed geometry generation

**目的：** 从有来源、完整且明确的 ModelRecipe 参数创建 seed 几何。

输入通常包括：\`target_id\`、\`model_family\`、显式形状/晶格/尺寸/晶胞/PBC/真空层、精确元素/组成（若该 Builder 支持）、科学角色、约束及每个决定性参数的来源。

输出：结构文件、结构 read-back、seed 元数据、Builder provenance、原子身份初始映射。输出状态是 \`CANDIDATE\`，不是优化结构或 approved model。

当前已验证的 ASE finite-cluster route 只覆盖显式参数化的 unary isolated cluster：shape、element、lattice constant、vacuum 以及 shape-specific 参数。它不承担 alloy occupancy ordering、支撑体组装、吸附构型、几何优化或能量评估。Wulff surface energy 也不能由工具默认值或元素符号推断。

### 3.2 Composition / occupancy ordering（ACAT 所属类别）

**前置条件：** 必须有一个已存在、可解析、SHA 与 Data_analysis Artifact 身份可核对的 seed Artifact。输入只引用路径而没有 SHA，不能满足前置条件。

最小输入：

- \`seed_artifact_ref\`：\`source_system=Data_analysis\`、\`artifact_id\`、\`sha256\`、\`format_id\`。
- \`target_composition\`：规范化元素符号到**正整数计数**的映射；原子总数必须等于 seed atom count。
- \`eligible_site_ids\`：允许被重新赋值的显式 site/atom identity 列表。
- \`fixed_site_ids\`：必须保持元素身份不变的 site 列表；与 eligible sites 不得冲突。
- \`atom_identity_map\`：输入 seed index/stable atom ID 与输出候选 index/stable atom ID 的一一对应关系。
- \`uniqueness_policy\`：候选等价判据、对称操作来源、容差和 canonicalization 版本。
- \`search_policy\`：最大候选数、搜索预算、是否穷尽、随机种子（若随机）、排序策略来源。

硬性不变量：

1. 输出原子数与 seed 相同；元素计数与 \`target_composition\` 精确相等，不允许浮点比例或近似计数。
2. 只有 eligible sites 可以更换元素；fixed sites 的原子身份/元素必须保持。
3. 输出原子身份映射必须一一对应、无重复、无丢失；任何无法确定的 atom identity mapping 都阻断。
4. ordering 不改变坐标、晶胞和 PBC。序列化/read-back 允许的数值误差必须由格式和 validator 明确给出；不能用容差掩盖真实几何变换。
5. 候选唯一性只在明确记录的 \`uniqueness_policy\` 下成立。没有对称性定义时，不得宣称已按物理对称性去重。
6. 达到 search limit 时输出 \`SEARCH_LIMIT_REACHED\`/incomplete 状态和实际已检查空间；不得声称 exhaustive。
7. 每个候选保留完整 atom-to-site identity mapping、组成、原始 seed SHA 和算法版本。

**ACAT 的归属：** ACAT ordering generator 的输入是已有 ASE Atoms/纳米颗粒模板及其站点，输出为元素占位候选。它是 \`COMPOSITION_OCCUPANCY_ORDERING\` capability，不是 seed geometry generation capability。只有 PR #32 的回归修复和独立技术复审在确切 SHA 上通过、依赖版本/许可明确且适配器进入本仓库现有结构插件路由后，才可将该 capability 标记为可执行。本文件不把 ACAT 标为当前 PR #37 已集成。

### 3.3 Substitution / doping

输入：已注册结构 Artifact、明确的 site identity/eligible set、替换规则（旧元素→新元素）、目标组成或组成增量、固定站点和来源证据。

必须检查：原子数是否应保持、替换前后组成差是否精确、指定 sites 是否存在且不重叠、固定 sites 是否未改、映射是否可追溯。允许原子数变化的操作必须声明为另一个明确 operation，不能隐藏在 substitution 中。

选择 dopant、位点、浓度、表面/体相偏好属于科学决策；多个方案同时可行时 Planner 应形成 DecisionRecord 候选而不是按第一个站点自动执行。

### 3.4 Structure transformation

超胞、slab、吸附、interface、solvent packing、NEB 初始路径等应各自具有独立 operation ID 和输入输出合同。每个变换必须说明哪些量保持、哪些量允许改变、如何映射 atom IDs，以及输出是否只是初始几何/候选。

例如：\`build_supercell\` 必须记录 supercell matrix 和 parent Artifact；\`generate_slabs\` 必须记录 Miller index、厚度、真空层、termination/对称筛选政策；\`build_adsorbate_candidates\` 必须记录 slab Artifact、adsorbate mapping、位点和朝向候选。不能把这些不同科学选择合并成一个含糊的 \`build_structure\`。

### 3.5 Geometry optimization 与 Energy evaluation

这两项不能由当前的结构构造插件隐式提供。只有存在明确 Calculator/DFT/HPC adapter、准确版本、输入参数、电子态/边界条件、收敛标准、执行 receipt 和 read-back/输出验证时，才能声明实现。

- Optimization 输出至少包含优化后结构、初始/最终结构 SHA、calculator 及版本、约束、收敛判据、力/步数/终止原因和日志来源。
- Energy evaluation 输出至少包含被计算结构 SHA、calculator/方法/版本、电子态、总能量及单位、收敛/失败状态和计算输出 Artifact SHA。
- 无 calculator、未运行、未收敛、输出无法与输入结构绑定时，不得生成可信能量字段或按能量排序候选。

## 4. Planner 路由规则

Planner 输入必须来自现有 Manifest-first 线路，而不是化学式字符串或用户未确认的自由文本猜测。

### 4.1 输入上下文

每个 target 的路由上下文至少包含：

- \`project_id\`、\`project_run_id\`、\`target_id\` 和 Manifest SHA。
- \`model_family\`、\`scientific_role\`、目标用途及模型来源（SUPPLIED / REPRODUCED / DATABASE_DERIVED / DESIGNED / RECONSTRUCTED / GENERATED）。
- 规范化组成及每个元素计数的 Claim/Evidence 状态。
- 已有 seed/parent Artifact refs（如有），包括 Data_analysis Artifact ID + SHA + format。
- 参数完整度矩阵：required/optional、值、单位、source evidence refs、是否存在冲突、是否需要批准。
- eligible/fixed sites、拓扑/几何/PBC 等结构事实及来源。
- 可用 capability 声明、运行时依赖探测、精确版本、平台和适用范围。
- 当前 Recipe/DecisionRecord/Approval 状态及上游对象 SHA。

### 4.2 候选路由生成与选择

1. 先依据 operation type 和模型族筛选声明范围；再核对输入 Artifact、元素、PBC、参数和依赖，不能仅凭 plugin 名称匹配。
2. 区分 \`PLANNABLE_ONLY\`、\`AVAILABLE\`、\`UNAVAILABLE\`、\`INCOMPATIBLE\`；不可执行 capability 不能进入 executable construction steps。
3. 为每个 route candidate 输出 capability/operation ID+版本、匹配字段、缺口、依赖结果、适用限制、证据链接和不匹配原因。
4. 当多个工具实现**同一个已批准的 operation**，且差异仅为已有技术策略明确定义的非科学因素时，才允许按项目级技术策略选择；记录策略版本和选择理由。不能按注册顺序、字典顺序或“第一个可用”静默选择。
5. 多个路线会导致不同形状、晶格、表面终止、元素位点、掺杂位置、吸附构型、溶剂结构或其他科学模型差异时，形成 DecisionRecord：列出候选、证据、优缺点/影响、缺失信息，\`selected_value=null\`、\`requires_user_approval=true\`，Recipe 不生成可执行步骤。
6. 缺少唯一 seed、来源证据、决定性参数、位点映射或兼容工具时，返回 \`BLOCKED\`、\`DECISION_REQUIRED\`、\`TOOL_UNAVAILABLE\` 或 \`IMPLEMENTATION_GAP\`，并给出字段级阻断原因。不得静默降级为另一种 operation。

### 4.3 统一状态含义

| 状态 | 含义 | 是否允许执行 |
|---|---|---:|
| \`READY\`（Planner route） | operation 的来源、参数、输入和可用工具均已闭合 | 可进入执行前验证 |
| \`DECISION_REQUIRED\` | 存在多个科学选择或缺失的决定性信息 | 否 |
| \`BLOCKED\` | 输入/来源/不变量或约束不满足 | 否 |
| \`TOOL_UNAVAILABLE\` | 没有适用于该 operation 的已注册可执行工具 | 否 |
| \`IMPLEMENTATION_GAP\` | 契约/适配器/验证实现不足，不能安全执行 | 否 |

这些是规划结果状态；不能与 capability 声明状态、operation 运行状态、候选审批状态混用。

## 5. 一个 ModelRecipe 表达多 operation graph

当前 \`ModelRecipe\` v1.0.0 已有 \`construction_steps[]\`，每项含 \`step_id\`、\`operation_id\`、\`inputs[]\`、\`parameters\`、\`expected_artifacts[]\`。这可表达简单顺序，但没有显式 \`depends_on\` 和 typed input/output binding，尚不足以严格表达可分支/汇合 DAG。

因此建议**演进现有 ModelRecipe schema 定义**，不新建第二套 Recipe：

- 保留 \`model_recipes\`、\`ModelRecipe\`、\`construction_steps\` 的现有名称和单一对象身份。
- 在同一 schema 的下一个兼容版本（建议 \`1.1.0\`）为 step 增加 \`depends_on\`、\`capability_ref\`、\`input_bindings\`、\`output_bindings\` 和 \`parameter_sources\`。更新现有 schema 的 \`additionalProperties\` 规则；旧 v1.0.0 Recipe 继续按旧语义读取。
- 每个 step 的 \`capability_ref\` 指向现有结构插件注册路由中的 \`capability_id + capability_version + operation_id\`，不是第二套 capability registry。
- \`input_bindings\` 只能引用上游 step 的明确输出或已存在的外部 Data_analysis Artifact；DAG 必须无环、所有引用必须唯一解析。
- \`output_bindings\` 声明 artifact role、format/schema version、是否 intermediate/candidate，以及对应 validator。
- 旧 \`plugin_id/plugin_version\` 保留为兼容字段；多工具 graph 的权威工具身份必须落在每个 step 的 \`capability_ref\`，不能把整个 graph 错写成单个插件。

### 5.1 Step 扩展字段

| 字段 | 类型 | 含义 |
|---|---|---|
| \`depends_on\` | string[] | 明确依赖的 step IDs；无依赖为空数组 |
| \`capability_ref\` | object | \`capability_id\`、\`capability_version\`、\`operation_id\`、\`provider_id\` |
| \`input_bindings\` | object[] | \`input_name\`、\`source_kind\`（STEP_OUTPUT / DATA_ANALYSIS_ARTIFACT）、\`source_ref\`、\`expected_format_id\`、\`expected_sha256\` |
| \`output_bindings\` | object[] | \`output_name\`、\`artifact_role\`、\`format_id\`、\`schema_version\`、\`validator_operation_id\`、\`candidate_state\` |
| \`parameter_sources\` | object[] | \`parameter_path\`、\`source_kind\`、\`evidence_ids\`、\`decision_id\` 或 \`policy_ref\`、\`manifest_pointer\`、\`value_sha256\` |

参数来源类型限定为 \`MANIFEST_EVIDENCE\`、\`APPROVED_DECISION\`、\`APPROVED_POLICY\`、\`ARTIFACT_METADATA\`。只有值与来源绑定且经现有证据校验的参数才能进入 READY step。不能把 Planner 内部推断或软件默认值伪装成 source evidence。

### 5.2 合成示例（占位符，不是可执行科研 Recipe）

以下示例只展示 graph 关系；尖括号内容是 schema 占位符，不是元素、形状或推荐参数。示例中的 ACAT route 在本基线尚未注册，因此这个 graph 不可执行。

~~~json
{
  "schema_version": "1.1.0",
  "recipe_id": "recipe-placeholder",
  "model_type": "FINITE_CLUSTER",
  "plugin_id": "multi-operation-graph",
  "plugin_version": "1.1.0",
  "target_definition": {
    "scientific_role": "<evidence-backed role>",
    "model_origin": "GENERATED"
  },
  "composition": {
    "<element_symbol_1>": "<exact_positive_integer>",
    "<element_symbol_2>": "<exact_positive_integer>"
  },
  "construction_steps": [
    {
      "step_id": "seed",
      "operation_id": "build_cluster_seed_geometry",
      "depends_on": [],
      "capability_ref": {
        "capability_id": "<registered-seed-capability>",
        "capability_version": "<exact-contract-version>",
        "operation_id": "build_cluster_seed_geometry",
        "provider_id": "<verified-provider>"
      },
      "inputs": ["source_backed_target_definition"],
      "input_bindings": [],
      "parameters": {
        "shape": "<source-backed-or-approved-shape>",
        "lattice": "<source-backed-or-approved-lattice>"
      },
      "parameter_sources": [
        {
          "parameter_path": "shape",
          "source_kind": "APPROVED_DECISION",
          "decision_id": "<existing-decision-id>",
          "evidence_ids": ["<evidence-id>"]
        }
      ],
      "expected_artifacts": ["seed_structure"],
      "output_bindings": [
        {
          "output_name": "seed_structure",
          "artifact_role": "seed_structure",
          "format_id": "<registered-structure-format>",
          "candidate_state": "CANDIDATE"
        }
      ]
    },
    {
      "step_id": "ordering",
      "operation_id": "order_seed_composition",
      "depends_on": ["seed"],
      "capability_ref": {
        "capability_id": "<ACAT-ordering-capability-not-registered-at-this-baseline>",
        "capability_version": "<verified-version>",
        "operation_id": "order_seed_composition",
        "provider_id": "ACAT"
      },
      "inputs": ["seed_structure", "source_backed_composition", "eligible_sites", "fixed_sites"],
      "input_bindings": [
        {
          "input_name": "seed_artifact",
          "source_kind": "STEP_OUTPUT",
          "source_ref": "seed.seed_structure",
          "expected_format_id": "<registered-structure-format>"
        }
      ],
      "parameters": {
        "target_composition": "<exact-integer-map>",
        "eligible_site_ids": ["<explicit-site-id>"],
        "fixed_site_ids": ["<explicit-fixed-site-id>"],
        "random_seed": "<explicit-or-not-applicable>",
        "max_candidates": "<explicit-positive-integer>"
      },
      "parameter_sources": [
        {
          "parameter_path": "target_composition",
          "source_kind": "MANIFEST_EVIDENCE",
          "evidence_ids": ["<evidence-id>"]
        }
      ],
      "expected_artifacts": ["ordered_candidates"],
      "output_bindings": [
        {
          "output_name": "ordered_candidates",
          "artifact_role": "structure_candidates",
          "format_id": "<registered-structure-format>",
          "candidate_state": "CANDIDATE"
        }
      ]
    },
    {
      "step_id": "validate",
      "operation_id": "validate_structure_candidates",
      "depends_on": ["ordering"],
      "capability_ref": {
        "capability_id": "<registered-validator-capability>",
        "capability_version": "<exact-contract-version>",
        "operation_id": "validate_structure_candidates",
        "provider_id": "<verified-provider>"
      },
      "inputs": ["ordered_candidates", "seed_structure", "invariant_contract"],
      "input_bindings": [
        {
          "input_name": "ordered_candidates",
          "source_kind": "STEP_OUTPUT",
          "source_ref": "ordering.ordered_candidates"
        },
        {
          "input_name": "seed_structure",
          "source_kind": "STEP_OUTPUT",
          "source_ref": "seed.seed_structure"
        }
      ],
      "parameters": {},
      "parameter_sources": [],
      "expected_artifacts": ["validation_reports"],
      "output_bindings": [
        {
          "output_name": "validation_reports",
          "artifact_role": "candidate_validation",
          "format_id": "<registered-json-format>",
          "candidate_state": "VALIDATED_CANDIDATE"
        }
      ]
    },
    {
      "step_id": "register",
      "operation_id": "register_candidate_artifacts",
      "depends_on": ["validate"],
      "capability_ref": {
        "capability_id": "<existing-data-analysis-bridge>",
        "capability_version": "<verified-contract-version>",
        "operation_id": "register_candidate_artifacts",
        "provider_id": "Data_analysis"
      },
      "inputs": ["validated_structure_bytes", "validation_reports", "provenance_receipt"],
      "input_bindings": [
        {
          "input_name": "validation_reports",
          "source_kind": "STEP_OUTPUT",
          "source_ref": "validate.validation_reports"
        }
      ],
      "parameters": {},
      "parameter_sources": [],
      "expected_artifacts": ["registered_candidate_artifacts"],
      "output_bindings": [
        {
          "output_name": "registered_candidate_artifacts",
          "artifact_role": "candidate_artifact_refs",
          "format_id": "<Data-analysis-format>",
          "candidate_state": "VALIDATED_CANDIDATE"
        }
      ]
    }
  ],
  "status": "READY_FOR_REVIEW"
}
~~~

示例的 \`READY_FOR_REVIEW\` 仅表示 Recipe/候选包进入人工 Review 门槛，不表示候选已经通过 Review，更不表示 approved 或 frozen。实际 schema 还必须包含现有 ModelRecipe 要求的电子态、约束、evidence gaps、DecisionRecords 和 provenance 字段；上面的片段不是可提交的完整 ModelRecipe。

### 5.3 Graph 执行约束

- 先对 DAG 做 schema、引用解析、无环、输入类型和 Artifact SHA 校验，再启动任何 Builder。
- 每个 step 使用独立 attempt/receipt；一个 step 失败不得污染其他 target 或其他独立 graph。
- step 输出必须先写入当前 Project Run 的隔离目录；经 read-back/validation 后才允许调用 Data_analysis 注册。
- 下游只使用上游 receipt 中的 Artifact ID + SHA，不从文件名、目录最新文件或 glob 结果推断输入。
- Validator 是显式 operation；不能把 Builder 自己返回的 \`status=PASS\` 当作独立验证证据。
- Artifact registration 是显式的最后阶段；不允许 Builder 自行写入第二个本地 Artifact Store。

## 6. Candidate、Validation、Approval、Freeze 状态机

候选生命周期必须与 ModelRecipe 规划状态、Artifact 注册状态分开。建议采用以下唯一单向转换：

~~~mermaid
stateDiagram-v2
    [*] --> CANDIDATE
    CANDIDATE --> VALIDATED_CANDIDATE: independent validator PASS
    CANDIDATE --> REJECTED: validator FAIL / invariant violation
    VALIDATED_CANDIDATE --> AWAITING_HUMAN_APPROVAL: review package complete
    AWAITING_HUMAN_APPROVAL --> HUMAN_APPROVED: explicit approver + exact Artifact SHA
    AWAITING_HUMAN_APPROVAL --> REJECTED: reviewer rejects
    HUMAN_APPROVED --> FROZEN: explicit freeze action + immutable approval lineage
    REJECTED --> [*]
    FROZEN --> [*]
~~~

| 状态 | 进入条件 | 允许的责任方 | 禁止事项 |
|---|---|---|---|
| \`CANDIDATE\` | Builder 产物已写出，原始输出/seed/tool 参数 receipt 存在 | Builder / graph executor | 不得声明验证通过或批准 |
| \`VALIDATED_CANDIDATE\` | 独立 Validator 通过组成、位点、身份映射、几何/PBC、唯一性和 SHA read-back | Validator | 不得自动批准 |
| \`AWAITING_HUMAN_APPROVAL\` | Review package 完整，预览/证据/Artifact 已可打开，Review 明确待处理 | Review package builder | 不得把“已生成 review package”当作已批准 |
| \`HUMAN_APPROVED\` | 有身份可追溯的人工审批记录，绑定 candidate ID、Data_analysis Artifact ID+SHA、validation report SHA | 现有 Review/Approval 门禁 | Builder、Validator、CI、Planner 均无权设置 |
| \`FROZEN\` | 明确的 freeze action，锁定 approved Artifact、Recipe、approval 和所有上游 SHA | 现有项目生命周期/授权审批方 | 不得由测试、PR merge 或 Artifact 注册自动触发 |

现有 schema 中 \`ModelRecipe.status=APPROVED\` 与 PlanningBundle \`FROZEN\` 是对象状态，不应被结构 Builder 赋值。Recipe 的 \`READY_FOR_REVIEW\` 不能映射成 candidate \`VALIDATED_CANDIDATE\`；candidate validator PASS 也不能映射成 \`HUMAN_APPROVED\`。必要时需在 schema 中明确区分 Recipe status 与 candidate lifecycle status。

当前 Review/Approval 的可复用语义是：Review package 需要对应 candidate 的 PASS validation 和完整预览；Approval record 必须由明确 approver 创建，并固定 candidate ID、Data_analysis ArtifactRef、结构 SHA 和 validation report SHA。该实现目前位于 CORR v4.1 项目插件路径，通用化时应复用现有 Review/Approval ownership 和门禁语义，通过适配边界调用，不得将 CORR 专属实现复制为第二套全局审批系统。

## 7. 统一 provenance / receipt

每个 operation attempt 都必须有不可歧义、可校验的 receipt。建议 receipt schema 的最小字段如下：

| 字段 | 说明 |
|---|---|
| \`receipt_schema_version\`、\`receipt_id\`、\`attempt_id\` | 版本、唯一 receipt、重试 attempt |
| \`project_id\`、\`project_run_id\`、\`target_id\` | 全局对象和 Run ownership；防止跨 Run 串用 |
| \`recipe_id\`、\`recipe_sha256\` | canonical JSON SHA；执行开始时冻结 |
| \`step_id\`、\`operation_id\`、\`operation_type\` | 实际执行步骤和职责类型 |
| \`capability_id\`、\`capability_version\`、\`provider_id\` | 适配器身份 |
| \`software_versions\` | Python、ASE/ACAT/pymatgen 等实际检测版本和平台；未检测字段明确 unknown |
| \`input_artifacts[]\` | 每个输入的 Artifact ID、SHA、format、父级引用、read-back SHA |
| \`seed_artifact_ref\` | ordering/substitution 的原始 seed Artifact ID + SHA；seed generation 可为空并写明原因 |
| \`parameter_values\` | 实际参数与规范化单位 |
| \`parameter_sources[]\` | 参数路径、EvidenceRef IDs、DecisionRecord ID/approval ref、Manifest JSON Pointer、值 hash |
| \`composition_before/after\` | 精确整数元素计数和 atom count |
| \`eligible_site_ids\`、\`fixed_site_ids\` | 位点约束和其来源 |
| \`atom_identity_mapping\` | 输入/输出原子或 site identity 对照及 mapping SHA |
| \`geometry_invariant_report\` | 坐标/晶胞/PBC 是否应保持、实际差异、采用的数值容差 |
| \`uniqueness_report\` | 去重政策、算法版本、比较数量、重复候选和搜索是否穷尽 |
| \`output_artifacts[]\` | 输出角色、Data_analysis Artifact ID + SHA + format、文件大小 |
| \`readback_validation\` | 解析器/validator 版本、PASS/FAIL、检查项、验证报告 Artifact ID + SHA |
| \`execution_status\`、\`errors[]\` | operation 结果、错误代码/分类、是否可重试、诊断详情 |
| \`started_at\`、\`finished_at\` | 时间戳 |

Artifact 注册必须调用现有 Data_analysis API：\`register_derived_artifact(...)\`，再调用 \`resolve_artifact_path(...)\` 对返回 Artifact 做字节级 SHA 回读。父子关系及 provenance 继续由 Data_analysis 管理。receipt 只保存 Artifact refs 和执行事实，不复制 Artifact 内容或建立新的全局 Store。

### 7.1 Idempotency 与重试

建议幂等键由 canonical \`project_run_id + target_id + recipe_sha256 + step_id + operation_id + capability_version + input Artifact SHA 列表 + 参数 canonical SHA\` 组成。

- 同一幂等键已成功且所有输出 Artifact SHA/read-back 相同：返回原 receipt，不重复生成/注册。
- 同一幂等键已有结果但输出字节不一致：以冲突失败，不能覆盖旧 Artifact 或偷偷生成第二份“成功”结果。
- transient I/O/临时依赖故障可创建新 attempt；scientific ambiguity、输入不一致、schema 错误、站点映射错误、组成失败不可自动重试。
- 进程中断留下的临时文件放入隔离/quarantine，不注册成 candidate Artifact。
- 每个 attempt 记录失败原因；不能删除之前的失败记录来制造一次性成功状态。
- 任何重试都重新核验所有输入 Artifact SHA、Recipe SHA、capability/version 和审批状态；不能使用“上次缓存的路径”跳过校验。

## 8. Fail-closed 条件和可读阻断原因

至少提供以下稳定错误代码（允许扩展，不允许改变既有含义）：

| code | 阻断原因 |
|---|---|
| \`CAPABILITY_NOT_REGISTERED\` | 当前唯一结构插件注册来源中不存在 capability/operation |
| \`CAPABILITY_NOT_EXECUTABLE\` | 仅 PLANNABLE_ONLY 或 runtime unavailable |
| \`DEPENDENCY_MISSING_OR_INCOMPATIBLE\` | required dependency 缺失或版本/平台不兼容 |
| \`SOURCE_EVIDENCE_MISSING\` | 决定性参数没有可验证 EvidenceRef/DecisionRecord |
| \`SCIENTIFIC_DECISION_REQUIRED\` | 多个科学上不同的可行选择没有批准 |
| \`SEED_ARTIFACT_REQUIRED\` | ordering/substitution 缺少已有 SHA-verified seed |
| \`COMPOSITION_NOT_EXACT\` | 组成不是精确整数映射或 atom count 不匹配 |
| \`ELIGIBLE_SITE_INVALID\` | eligible/fixed site 不存在、重叠或无来源 |
| \`ATOM_IDENTITY_MAPPING_INVALID\` | mapping 非一一对应或 read-back 后无法恢复 |
| \`GEOMETRY_INVARIANT_VIOLATION\` | 应保持的坐标/晶胞/PBC 被改变 |
| \`CANDIDATE_DUPLICATE_OR_EQUIVALENCE_UNDEFINED\` | 候选重复或 uniqueness policy 未定义 |
| \`SEARCH_LIMIT_REACHED\` | 达到搜索上限；必须显式标记 incomplete |
| \`OUTPUT_READBACK_FAILED\` | 输出无法解析或 read-back SHA 不匹配 |
| \`ARTIFACT_REGISTRATION_FAILED\` | Data_analysis 注册/resolve 失败或返回不同字节 |
| \`APPROVAL_LINEAGE_INVALID\` | Approval 不绑定当前 candidate、Artifact SHA 或 validation report SHA |
| \`IDEMPOTENCY_CONFLICT\` | 同一幂等键得到不同输入/输出身份 |

每个阻断响应都应包含 \`code\`、\`message\`、\`stage\`、\`target_id\`、\`step_id\`、受影响字段、需要补齐的证据/动作、是否可重试和相关 SHA。无法安全判断时宁可返回 BLOCKED，不得输出“近似成功”。

## 9. 与 PR #37 的最小映射

| 现有组件 | 继续承担的职责 | 本契约的最小接入点 | 必须保护 |
|---|---|---|---|
| Manifest / \`manifest_adapter\` | Manifest 解析、Claim/Evidence 来源、未映射字段保留 | Planner 输入增加规范化 target/参数来源索引；不丢失原始 Manifest pointer | Manifest SHA、DOCX SHA、EvidenceRef locator；不升级 Claim 状态 |
| Inventory / Selection | 只读盘点与明确 target 选择 | 将已选 target ID/Artifact refs 作为 Planner 上下文 | Builder 不得自动选择 target；Selection 不是 Approval |
| \`ModelRecipe\` / \`model_recipe_planner\` | 单一 Recipe 定义和证据决策 | 同一 schema 内增加 operation graph 依赖/typed binding/参数来源字段 | 不创建平行 Recipe；不推断 shape/topology/charge/spin/sites |
| \`model_plugins.structure.plugin_routes()\` | 现有结构 capability route 声明来源 | 在既有 route entry 中补齐 capability/operation 描述；ACAT 经独立验收后才登记 | 不创建第二个 registry；不把 engine 的 DFT capability registry 混作结构注册表 |
| \`MODEL_PLUGIN_REGISTRY\` / \`plugin_registry\` | 现有结构插件统一 facade | 增加只读 descriptor 查询/版本解析，执行仍走既有 adapter | 不绕过 plugin registry 直接 import 任意包 |
| \`structure_generation_adapter\` | ModelRecipe step 的 route、参数映射和执行入口 | 根据 \`capability_ref\`、typed bindings 解析 operation；输出 attempt receipt | 无 route、参数多余/冲突、SHA 不匹配均 fail-closed |
| Structure plugins / Validator | 可复用几何算法、read-back 与结构验证 | 各 operation 单独实现和声明 validator；Builder 与 Validator 分离 | 不把排序当生成；不把生成当优化/能量计算 |
| \`ProjectPipeline\` / WorkflowStore | Project Run 顺序、Run ownership、持久任务记录 | 在现有生命周期中记录 graph/attempt 状态与 receipt refs | 不创建第二套 Run ledger；不得跨 Run 复用未经核验 Artifact |
| Review / Approval | 人工查看、明确批准、审批 lineage | 通用 ModelRecipe candidate 通过现有 Review/Approval 门禁；必要时抽出适配接口 | Builder/Validator/CI 无权批准；审批必须绑定准确 Artifact SHA |
| Data_analysis Artifact API | Artifact 注册、父子来源、解析和 SHA | 注册通过验证的 candidate 文件/receipt；回读确认 ID+SHA | 不创建第二个 Artifact Store；不把本地路径当 Artifact ID |

注意：\`pipeline_contracts/scientific_planning/engines/capability_registry.json\` 是现有计算引擎/方法能力相关注册资料，不能未经边界审查就塞入结构生成能力。结构插件的现有路由入口是 \`pipeline_contracts/model_plugins/structure/adapters.py::plugin_routes()\`。本设计只扩展正确的既有 owner。

### 9.1 已知缺口

1. PR #37 的 ModelRecipe schema v1.0.0 没有 DAG 依赖与 typed input binding，需要一次向后兼容的 schema 升级。
2. 当前结构 route 描述字段较少，未形成完整的元素范围、operation schema、许可/证据和失败合同。
3. 当前 finite-cluster builder 是 unary；ACAT 在 PR #37 路由中未注册。二者不能合并成一个“多元素生成器”声明。
4. 现有 Review/Approval 实现处于项目插件路径；需要定义通用调用边界，但不能复制审批逻辑/记录存储。
5. 当前每个 operation 的统一 receipt、attempt 幂等键和 graph 级部分失败隔离尚需落地。
6. 优化/能量计算是否支持必须逐 operation 按实际 adapter、calculator、运行证据核实；本基线的结构构造 API 不证明这些能力存在。

## 10. 迁移阶段

| 阶段 | 交付 | 验收/退出条件 |
|---|---|---|
| 0. 契约审查 | 本文与现有 schema/owner 的映射审查 | 明确 Operation 分类、禁止推断和唯一 registry/store owner |
| 1. Schema 兼容升级 | 同一 ModelRecipe 定义升级，step 增加依赖、capability ref、typed bindings、parameter sources | v1.0 fixtures 仍可读；DAG 无环/引用/类型校验有正反例 |
| 2. Descriptor 补齐 | 扩展现有结构 plugin_routes 的声明字段和查询 facade | 每个已注册 operation 都有适用范围、依赖版本、证据、invariants、limits 和错误契约 |
| 3. Planner 多 operation 路由 | 按 Manifest evidence 和 Artifact refs 生成候选 graph/DecisionRecords | 无证据、冲突、多科学选择、工具缺失时稳定阻断；不会静默 fallback |
| 4. Executor/Validator/Receipt | 按 DAG 执行、独立验证、幂等/隔离、统一 provenance | 每个 step 有 attempt receipt，输入输出都能从 Data_analysis 以 SHA 回读 |
| 5. Review/Approval/Freeze | 复用既有审批 owner，绑定 candidate Artifact/validation/Recipe SHA | 无人工批准不能 approved；无明确 freeze action 不能 frozen |
| 6. Capability 扩展 | 按独立上游审计和真实回归结果逐个接入 ACAT 或其他工具 | 每个 operation 独立证据、版本和测试；不因一项通过而宣称整类模型均支持 |

阶段按顺序演进；不同工具的只读上游审计可以并行，但代码接入必须等对应 operation 契约、版本/许可与回归证据闭合。不得为赶进度放宽 fail-closed 或复用未经验证的结果。

## 11. 测试矩阵

| 层次 | 正向测试 | 必须失败/阻断的测试 |
|---|---|---|
| Descriptor/schema | 合法 capability/operation；版本和依赖格式正确 | 重复 ID、未知 operation type、缺证据/许可未知、必需依赖缺失 |
| Applicability | 支持模型族、元素范围和 PBC 的 route | 超出模型族/元素/平台范围；PLANNABLE_ONLY 被执行 |
| Manifest/Planner | 单一来源完整参数产生解释清楚的 route candidate | 缺来源、Claim 未确认、冲突、多个科学方案静默选择 |
| Seed generation | 显式参数下产生候选结构并可 read-back | 化学式推断形状/晶格；缺参数仍调用 Builder；错误输出身份 |
| Occupancy ordering | 已有 seed、精确计数、eligible/fixed sites 下输出唯一候选及完整映射 | 无 seed、计数不等、fixed site 改变、越界 sites、映射缺失、坐标/cell/PBC 改变 |
| Substitution/doping | 明确 sites/规则后精确组成变化 | 自动选择 dopant/site、组成变化不符、非 eligible site 被替换 |
| Transformation | 父 Artifact SHA 固定、参数明确、变换映射和不变量通过 | 父 Artifact 字节变化、参数冲突、atom mapping 丢失、变换边界不符 |
| Optimization/energy | 真实 calculator/版本/输入/输出/收敛证据绑定同一结构 | 无 calculator 却报告能量、未收敛当成功、能量与结构 SHA 不匹配 |
| Graph | 多步依赖/分支/汇合、顺序确定、引用解析 | cycle、悬空 step、歧义输出引用、错误格式、未完成上游仍执行下游 |
| Receipt/idempotency | 相同输入复用同一成功 receipt；重试有新 attempt | 同幂等键输出变化却覆盖；半成品注册；跨 Run 误复用 |
| Artifact | Data_analysis register/resolve 的 ID+SHA 完全一致 | 返回 SHA 不同、父 Artifact 缺失、resolve bytes 不一致 |
| Candidate lifecycle | Builder→Validator→Review→人工批准→显式 freeze | Builder/Validator/CI 自动批准；Review 未完成直接 freeze；审批绑定旧 SHA |
| Regression/safety | PR #37 既有 Inventory/Selection、Run ownership、DFT handoff 测试不变 | 改坏 Manifest evidence、Run identity、Artifact custody、HPC 授权门禁 |

合并门槛必须同时包括 schema/Planner/adapter 定向测试、既有模型流程回归和 CI。文档草案本身不声称以上测试已运行或通过。

## 12. 最终约束

- Pipeline 001 负责 Manifest 理解、科学问题拆解、证据和 DecisionRecords、Inventory/Selection、工具能力匹配、审批与全局编排。
- Pipeline 002 负责可复用结构算法/Builder/Validator。
- Pipeline 003（Data_analysis）继续负责 Artifact、SHA、QC/Evidence 和归档。
- 一项 operation 的通过不代表整个模型族或整个工具包均被支持。
- 一项候选生成成功不等于验证成功；验证成功不等于人工批准；人工批准不等于计算完成。
- 不凭化学式推断形状、晶格、拓扑、charge、spin、位点、支撑体或吸附构型。
- 不自动按能量/经验规则排名，除非真实计算数据和适用性证据已存在。
- 本草案不绑定论文、CORR 特定组成或任何真实科研模型，也不改变 CORR v4.1 当前任务定义。
