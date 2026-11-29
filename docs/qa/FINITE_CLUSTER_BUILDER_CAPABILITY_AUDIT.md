# 有限金属簇 Builder 能力审计（Reuse-first）

**审计日期：** 2026-11-29  
**固定基线：** `agent-b/manifest-model-real-input-20261129` @ `6a500eef7558b862d61198da505a44800ab828bb`  
**联动接口快照：** Task 2 PR #25 @ `9beca7dce5e44a5e4f86c36d35947a05f0748765`；Task 3 PR #23 @ `f93d8d0850eb99d696fffd6e5e781124de0c3e55`  
**审计性质：** 只读源码/契约/已有测试审计；不实现几何算法，不生成科研结构，不修改 Manifest、Profile、Artifact 或审批记录。

## 1. 结论

**当前没有可由 Task 2/Task 3 直接调用、从高层 Manifest 或 bulk/crystal parent Artifact 自动生成有限金属簇候选的通用 route。**

这不是“缺少用户提供的完整 atom graph”这一输入问题。Task 2 已明确把 `FINITE_CLUSTER` 识别为能力缺口，并返回 `TOOL_UNAVAILABLE`；其诊断明确指出这是实现/工具缺口，不应要求用户手填坐标或 atom graph。参见 [Task 2 planner：有限簇分支](https://github.com/Tuzhidingdong/Computation--pipeline/blob/9beca7dce5e44a5e4f86c36d35947a05f0748765/pipeline_contracts/scientific_planning/model_recipe_planner.py#L627-L640) 及 [最终状态映射](https://github.com/Tuzhidingdong/Computation--pipeline/blob/9beca7dce5e44a5e4f86c36d35947a05f0748765/pipeline_contracts/scientific_planning/model_recipe_planner.py#L797-L817)。

现有工具有三个可复用但边界不同的能力：

1. **读取已有结构：** ASE loader 可以读入带来源 SHA 的结构文件，并保留已有坐标、元素、cell/PBC 及文件中已有的数组；它不从公式生成坐标，也不推导拓扑。
2. **生成周期结构/表面：** pymatgen 可以从有来源的周期结构生成 supercell 或 slab；当前没有从该结果切取有限纳米颗粒/金属簇的操作。
3. **写出已完整定义的有限簇候选：** v4.1 ASE Builder 可以对完整显式原子图执行已给定的片段刚体变换、写出 extxyz/topology/metadata 并验证；它不负责从高层化学描述构造原子图或初始坐标。

因此，**可复用的结构读写和验证能力已经存在，但通用有限簇构建算法/注册 route 不存在**。不能把 slab、molecule conformer 或显式 atom-graph writer 改名后当成有限簇 Builder。

## 2. 逐项能力矩阵

| 现有 operation / Builder | 实际输入契约与输出 | 对 finite cluster 的判断 |
|---|---|---|
| `load_structure_model`（ASE） | 输入本地结构文件 `path + sha256`；可选 Data_analysis `artifact_id + artifact_sha256` 必须成对且匹配文件字节。输出 ASE 结构 Mapping：species、已有 positions、cell/PBC、已有 arrays/constraints 和 source provenance。见 [来源校验与结构 Mapping](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/pipeline_contracts/model_plugins/structure/core.py#L103-L204)。 | **只读/规范化已有几何，不生成簇。** 若源文件已有 atom IDs，可以保留在 arrays；loader 不提供 covalent/coordination bond graph、donor map 或 fragment chemistry。Task 3 adapter 的 operation allow-list 也没有把它作为候选 Builder 暴露。 |
| `build_supercell`（pymatgen） | 输入有 SHA 的晶体文件及显式非奇异整数 3×3 supercell matrix；调用 `Structure.make_supercell`，输出仍是 periodic crystal/supercell。见 [实现](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/pipeline_contracts/model_plugins/structure/adapters.py#L171-L218)。 | **不是有限簇。** 只扩展周期晶格，不执行切割、形貌选择、边界终止或非周期化。 |
| `generate_slabs`（pymatgen SlabGenerator） | 输入有 SHA 的 bulk structure；必须显式提供 Miller index、slab/vacuum 厚度、centering、primitive、lattice reduction、reorientation、symmetry policy。见 [实现](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/pipeline_contracts/model_plugins/structure/adapters.py#L221-L285)。 | **不是有限簇。** 输出是 slab/surface 模型，不是孤立有限纳米颗粒；Task 3 adapter 还显式拒绝把 SlabGenerator 用作 finite-cluster target，见 [PR #23 preflight](https://github.com/Tuzhidingdong/Computation--pipeline/blob/f93d8d0850eb99d696fffd6e5e781124de0c3e55/pipeline_contracts/scientific_planning/structure_generation_adapter.py#L247-L249)。 |
| `find_adsorption_sites` / `build_adsorbate_candidates`（pymatgen） | 输入已有 slab、显式 site recipe；吸附物放置还要求已存在的 adsorbate species 与 Cartesian coordinates。 | **不是簇构建。** 前者返回吸附位点坐标；后者把已有吸附物放到 slab 上，不负责构建母体金属簇或配位拓扑。 |
| `build_molecule_conformer_from_smiles`（RDKit ETKDG + ASE） | 输入显式 SMILES、随机种子及可选力场优化设置；生成单分子 conformer。插件文档把此路由界定为 organic conformer，且明确没有 metal chemistry。 | **不适用于 Cu/Sn 配位金属簇构建。** 不能用有机分子构象生成器替代金属簇/金属—配体配位构建。 |
| `build_explicit_solvent_box`（Packmol + ASE） | 要求已有溶质结构、每种溶剂模板坐标与 SHA、箱体/PBC、分子数量或明确密度输入、seed 和 overlap 阈值。 | 只对已有分子进行初始装箱，不构建 solute/cluster 本身；输出也不是平衡溶剂结构。 |
| `build_neb_initial_path`（ASE NEB + IDPP） | 要求初末态结构文件、SHA、完整 atom mapping、image count、两端电荷/自旋/约束/方法 fingerprint。 | 只生成两份已存在结构之间的初始路径，与有限簇生成无关。 |
| v4.1 `build_candidates`（ASE explicit atom graph） | 要求完整 `ModelSpec`：逐原子 atom_id/element/3D position、键及距离范围、fragments、expected composition/count/charge/multiplicity、donor_atoms、candidate_transforms、seed、evidence；Builder 对已给出的片段坐标做旋转/平移后写出结构、topology、metadata。见 [Builder](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/projects/corr_dft_v4_1/model_plugin/builder.py#L1-L5) 和 [候选生成实现](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/projects/corr_dft_v4_1/model_plugin/builder.py#L71-L150)。 | **能写出/变换已完整定义的候选，不能从高层 Manifest 生成缺失的 atom graph/坐标。** 其 `ModelSpec.from_mapping` 在 build 前强制要求每个 atom 的 3D position、唯一 ID、bond endpoints/distance ranges、fragment atom IDs 和 transforms，见 [ModelSpec contract](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/projects/corr_dft_v4_1/model_plugin/spec.py#L68-L159)。 |

### 注册与依赖核查

- 基线 `plugin_routes()` 只注册 molecule/conformer、crystal/supercell、slab/surface、adsorption、explicit solvation、transition-state initial path；没有 finite-cluster route。未知 model type 返回 `UNSUPPORTED`，见 [structure registry](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/pipeline_contracts/model_plugins/structure/adapters.py#L24-L108)。
- `ModelPluginRegistry` 的调用层确实有 `load_structure_model`、`build_supercell`、`generate_slabs` 等现有操作，但没有 cluster-cut/build 操作，见 [plugin registry dispatch](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/pipeline_contracts/scientific_planning/plugin_registry.py#L24-L86)。
- 结构依赖文件声明 ASE、pymatgen、RDKit 和 Packmol；这只说明依赖集合，不代表其中有 finite-cluster 算法。顶层 v4.1 requirements 明确写明 molSimplify 和 MACE 是 optional adapters，且当前 Pipeline builder 不调用它们，见 [requirements-model-plugin.txt](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/requirements-model-plugin.txt#L1-L6)。`toolchain_report` 只是报告包版本/是否安装，不是调用 molSimplify 的执行接口，见 [toolchain.py](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/projects/corr_dft_v4_1/model_plugin/toolchain.py#L1-L34)。
- 本审计没有访问 Windows 私有运行环境，故没有声称 ASE/pymatgen/RDKit/molSimplify 在用户本机当前已安装；代码中的运行时依赖探测也不能替代真实本地验收。

## 3. Task 2 / Task 3 当前实际契约

### Task 2 — ModelRecipe Planner（PR #25）

Planner 的 operation map 有 molecule、crystal、surface/slab、adsorption、explicit solvent 和 transition-state path，没有 cluster；`_UNSUPPORTED_MODEL_FAMILIES` 明确包含 `CLUSTER`、`FINITE_CLUSTER`、`ATOM_CLUSTER`、`FINITE_ATOM_CLUSTER`。见 [operation map](https://github.com/Tuzhidingdong/Computation--pipeline/blob/9beca7dce5e44a5e4f86c36d35947a05f0748765/pipeline_contracts/scientific_planning/model_recipe_planner.py#L55-L90)。

对该 family，Planner 记录 `FINITE_CLUSTER_BUILDER_UNAVAILABLE`，并将 `structure_builder.finite_cluster` 标为 `UNSUPPORTED`；诊断明确写明“这是实现/工具缺口，不要求用户提供坐标或 graph”。其最终状态映射为 `TOOL_UNAVAILABLE`。见 [family handling](https://github.com/Tuzhidingdong/Computation--pipeline/blob/9beca7dce5e44a5e4f86c36d35947a05f0748765/pipeline_contracts/scientific_planning/model_recipe_planner.py#L627-L640) 和 [status mapping](https://github.com/Tuzhidingdong/Computation--pipeline/blob/9beca7dce5e44a5e4f86c36d35947a05f0748765/pipeline_contracts/scientific_planning/model_recipe_planner.py#L900-L927)。

代码注释也指出 cluster 不属于现有 `ModelRecipe.model_type` enum。当前 planner 在 model family 未能映射成已有类型时不会构造可执行的 `ModelRecipe`；因此这是显式能力阻断，不是缺一组普通 builder 参数。

### Task 3 — Structure Generation Adapter（PR #23）

Task 3 的普通 Builder allow-list 同样只有 RDKit conformer、pymatgen supercell/slab/adsorbate、Packmol 和 ASE IDPP；有限簇只允许特殊的 `build_v41_explicit_atom_graph` 入口。见 [operation allow-list](https://github.com/Tuzhidingdong/Computation--pipeline/blob/f93d8d0850eb99d696fffd6e5e781124de0c3e55/pipeline_contracts/scientific_planning/structure_generation_adapter.py#L29-L56)。

这个 v4.1 入口要求 `parameters.model_spec` 是完整 `ModelSpec`，还要有覆盖所有元素的 `pseudopotential_valence`；它随后直接调用现有 `build_candidates`。见 [v4.1 preflight](https://github.com/Tuzhidingdong/Computation--pipeline/blob/f93d8d0850eb99d696fffd6e5e781124de0c3e55/pipeline_contracts/scientific_planning/structure_generation_adapter.py#L254-L276) 和 [execution](https://github.com/Tuzhidingdong/Computation--pipeline/blob/f93d8d0850eb99d696fffd6e5e781124de0c3e55/pipeline_contracts/scientific_planning/structure_generation_adapter.py#L468-L492)。

因此，Task 3 是“完整原子图 → 候选文件”的 writer/validator adapter，不是“Manifest / parent crystal → finite cluster”的构建算法。把 v4.1 入口作为未来某个已有几何候选的验证/变换后端是可行的，但不能作为缺失的高层 Builder 解决方案。

## 4. CORR 已知高层字段映射

本节只映射仓库固定基线中提交的 `projects/corr_dft_v4_1/project_profile.json`，不推测未提交的本地 HPC 文件，也不把公式或原子数转换成坐标/连接关系。

| 已知字段 | 当前可用信息 | 对有限簇生成的意义 |
|---|---|---|
| Cu-20 support / complete system | support motif、70 support atoms；complete formula `Cu15C28H20O20`、83 atoms；charge 0、explicit valence electrons 417 | 是高层组成/电子态约束，不是结构坐标或 atom graph。 |
| Cu-20 metal cluster | `Cu13`、13 atoms；multiplicities 2/4/6 | 给出簇的组成/大小和自旋候选，但没有 Cu13 的 3D geometry、来源晶体/parent structure、形貌或原子连接。 |
| SnCu-20 support / complete system | support motif `[CuSn(C7H5O5)2(C7H4O5)2(H2O)]^0`、71 support atoms；complete formula `Cu14SnC28H20O21`、84 atoms；charge 0、valence electrons 426 | 有整体组成/电子态约束；此 Profile 没有独立的 SnCu-20 金属簇 formula/atom-count/parent geometry 条目，不能从整体公式推断簇组成或 Sn 所在位置。 |
| WP1 candidate scope | 15 docking orientations；保留每个 catalyst 3–4 个 structurally distinct candidates；`orientation_scope=null` | orientation scope（per catalyst 或 across both）仍是 Profile 明确标记的 blocker；候选几何/取向不能从数字自动推断。 |
| topology requirements | 明确要求 atom IDs、elements、covalent bonds/orders、coordination bonds、donor atoms、formal charges、spin candidates、3D construction constraints | 这些字段目前是“必须明确”的要求标志，不是对应的逐原子数据。Profile 自己声明 formula alone is insufficient。 |

来源：[Cu-20 / SnCu-20 Profile](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/projects/corr_dft_v4_1/project_profile.json#L6-L48)、[WP1 scope and counts](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/projects/corr_dft_v4_1/project_profile.json#L79-L103)、[topology requirements](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/projects/corr_dft_v4_1/project_profile.json#L167-L177)。

另一个现有 blocker 是 WP1 isolated-fragment spin candidate detailed count 为 6、summary count 为 4；这属于计划/证据口径冲突，需要沿既有证据审查流程解决，不应由 Builder 选择一个数字。Profile 的 `known_blockers` 已记录该冲突。

**源数据限制：** Profile 本身没有给出 Cu13/SnCu parent 的 CIF/POSCAR/坐标文件 ArtifactRef、文件 SHA、晶格数据或逐原子 topology。Manifest schema 允许 `systems/models/input_outputs` 等对象承载项目数据，但 schema 的宽松对象定义不等于当前 CORR Run 已经具有这些具体 Artifact。实际冻结 Manifest 和用户本机/HPC 文件不在本次仓库只读审计范围内，故这些来源当前标为 **NOT VERIFIED**。

## 5. 缺口分类（不可互相替代）

| 分类 | 本次确认的具体事项 | 含义 |
|---|---|---|
| `TOOL_UNAVAILABLE` | 没有注册/实现从 parent bulk/crystal 或高层模型描述生成有限金属簇的通用 Builder；Task 2 正确返回该状态。 | 需要补充或接入真实、受支持的构建工具/算法。不能要求用户手填完整坐标来掩盖缺失。 |
| `IMPLEMENTATION_GAP` | 已有 `load_structure_model` 可读取 SHA-pinned structure，但 Task 3 没有将其作为 finite-cluster candidate route；也没有通用的“已有 structure + 已有 topology/parent lineage → ModelSpec/candidate package”适配流程。 | 若在旧 HPC 文件中找到已经构建的结构，这条 read/import 路线值得复用；但仍需检查其 atom IDs、topology、来源和 SHA，不能把 loader 输出当成已验证的完整模型。 |
| `GENUINE_SCIENTIFIC_DECISION` | 只有在 source parent 和多个可行构建方案均已建立后，才需要决定晶面/形貌/截断范围/终止方式/保留位点/掺杂位置等有科学影响的选项。当前 WP1 `orientation_scope` 也明确未定。 | 决策应由证据和 DecisionRecord/Dossier 表达并经批准；不能把缺 Builder 本身提交成用户的科学选择。 |
| Evidence reconciliation（独立问题） | WP1 片段自旋候选数 6 与汇总数 4 不一致。 | 先回到来源证据消歧；不把它伪装为几何算法参数，也不允许 Builder 任意取值。 |

## 6. 最小通用补齐接口（仅建议，不在本 PR 实现）

未来应新增一个与论文体系无关、明确版本化的 route，例如 `finite_cluster_from_parent`，而不是扩展“用户传完整 ModelSpec”作为默认接口。最小契约应包含：

1. **来源：** parent structure 的 Artifact ID/SHA、格式、来源定位和结构类型；若为已存在 finite cluster，则传该 cluster 的 ArtifactRef。对周期 parent，必须能读回元素、坐标、晶格、PBC 和来源站点身份。
2. **构建策略：** 显式且可追溯的通用策略对象（例如所需形貌/晶面/截断边界/尺寸/终止规则/原子选择规则）；所有会改变科学模型的自由度都要成为可审查参数。缺少来源或选择不唯一时，Planner 输出 evidence gap / DecisionRecord，而不是补默认值。
3. **派生结构与拓扑：** Builder 输出非周期结构文件、稳定 atom IDs、parent-site/fragment lineage、逐原子元素和坐标；拓扑/配位必须来自可追溯的输入或经确认的构建规则，不能由化学式猜测。
4. **验证与登记：** ASE read-back、坐标/元素/atom ID 一致性、组成/原子数、拓扑引用完整性、几何异常和电子态约束检查；记录 Builder 版本、参数、seed、所有 parent Artifact、输出 SHA，再由现有 Data_analysis registry 登记。
5. **状态语义：** 无可用工具仍为 `TOOL_UNAVAILABLE`；已存在工具但 API 未接通为 `IMPLEMENTATION_GAP`；存在多个合理构建策略才为 `DECISION_REQUIRED`。不得把后两者合并。

这一接口只定义“可调用能力及数据交接”，不指定 Cu13 的形貌，不写入 Cu-20/SnCu-20 专用参数，也不实现新几何算法。

## 7. 现有测试证据与验收边界

已有测试能支撑的结论：

- [结构插件路由/未知 model type 测试](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/tests/model_plugins/structure/test_structure_plugins.py#L144-L176)：检查明确支持/不支持 route，并验证未知 route 不会被静默替代；没有 finite-cluster generation 测试。
- [ASE source Artifact identity 测试](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/tests/model_plugins/structure/test_structure_plugins.py#L82-L142)：检查来源文件 SHA、可选 Artifact ID/SHA 成对约束和 Mapping round-trip。
- [v4.1 explicit graph Builder 测试](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/tests/test_v41_model_plugin.py#L18-L44)：fixture 显式提供逐原子位置、coordination bond、fragment、transform 和 expected composition；证明的是“完整 ModelSpec 输入后的候选写出”，不是从 Manifest/bulk 自动构建。
- [Packmol 和 ASE IDPP 测试](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/tests/model_plugins/structure/test_structure_plugins.py#L315-L434) 与 [ASE IDPP real execution tests](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a500eef7558b862d61198da505a44800ab828bb/tests/model_plugins/structure/test_structure_plugins.py#L434-L519)：测试真实调用各自的既有算法，但不证明有限金属簇生成能力。

本审计通过 GitHub 源码读取与接口/测试审查形成结论；**未在本轮执行 Windows 本地 pytest、未检测用户本机可选依赖、未访问 HPC、未生成真实 CORR 结构、未运行 CP2K 或提交 Slurm**。Hosted CI 结果若由本 Draft PR 触发，只能作为仓库回归信号，不可写作真实 CORR/Windows/HPC 验收。

## 8. 当前 CORR Run 可安全推进到哪里

- **可以：** 继续完成 Manifest 冻结、Claim/Evidence/Profile 字段来源与冲突审查；让 Task 2 将有限簇缺口和 WP1 未决项如实写入 planning 结果；检索并清点是否存在可信的 parent structure/既有 cluster Artifact（需要对真实本地/HPC 数据单独授权和验收）。
- **若找到既有结构：** 可先用 SHA-pinned ASE loader 做只读导入/结构 read-back；再独立核验 atom IDs、topology、来源 lineage 和电子态字段。此步不等于已生成/批准候选。
- **当前不能：** 通过 Task 2/3 从当前 Profile 的公式/计数生成 Cu13 或 SnCu 有限簇；不能创建声称已验证的 candidate structure Artifact，也不能进入 `MODEL_APPROVAL`、freeze CalculationPlan、prepare CP2K input 或 HPC submission。
- **继续条件：** 找到可验证的已有结构和拓扑输入，或补齐并验收通用 finite-cluster Builder；并分别解决真正的科学选择和已有证据冲突。在此之前维持 fail-closed 是正确行为。

**最终判定：** Task 2 当前的 `TOOL_UNAVAILABLE` 是准确分类。现有代码可被复用作输入读取、周期结构/表面准备、显式图候选写出和验证后端；但没有满足用户正常使用方式（高层 Manifest → Pipeline 分析/决策 → 自动调用工具生成有限簇候选）的通用 finite-cluster 构建能力。