# CORR Cu13 / Cu-20 / SnCu-20 科学输入证据审计

- 审计日期：2026-11-29
- 仓库：`Tuzhidingdong/Computation--pipeline`
- 审计类型：只读证据核查；不改生产代码，不生成结构，不运行 CP2K/HPC/Slurm
- 固定审计基线：`6a500eef7558b862d61198da505a44800ab828bb`
- 对应任务：PR #26 评论 `7254798676`
- 结论状态：**仓库可见证据审计已完成；原始 DOCX / 原始实验来源 / Artifact 谱系未能独立复验，故整体科学结构验收仍为 NOT VERIFIED**

## 1. 执行结论

这次审计没有把“计算计划写了什么”偷换成“实验已经证明什么”，也没有从总化学式反推三维结构。

目前能从 run_04 的 Frozen DOCX 摘录中确认：

1. **Cu13 的模型意图确实写明为二十面体（icosahedral）**，不是本次审计自行推断：段落 18（`docx-block-000062`）写“同一二十面体 Cu13 团簇”；英文 Computational Details 表格也写明两个载体上放置 identical icosahedral Cu13（`docx-block-000155`，table 9 / row 2 / col 1）。因此“冻结方案的意图形貌”有直接计划文字依据。
2. 但没有找到 Cu13 的母体晶体、晶格参数、空间群、真实团簇坐标、生成来源或外部结构证据。因此二十面体目前是**计划指定的有限团簇模型假设**，不是由已登记晶体学数据或 EXAFS 唯一反演出来的实验事实。不能因为文档写了形状，就自动造一套坐标并声称已验证真实活性团簇。
3. Cu-20 的四没食子酸双核配位支持模型，以及 SnCu-20 的 Sn(IV) 含氧配位多酚支持模型，都有 Frozen DOCX 文字描述；但没有 atom-indexed 键图、供体 O 原子编号、完整质子化/配位连接表和 3D 坐标。化学式和原子数不能唯一确定这些连接关系。
4. SnCu-20 的方案描述把 Sn(IV) 放在**支持体的氧配位多酚局域环境中**，并明确排除 Cu-Sn 合金化和独立 SnO₂/SnO 体相模型。这是计划级模型边界；没有原始 XAS/EXAFS/XPS 拟合与结构文件，不能把它升级为已被实验唯一证明的 Sn 空间分布或相结构。
5. 仓库没有发现实际 Cu13/Cu-20/SnCu-20 的 XYZ、CIF、POSCAR、extXYZ、已批准 ModelSpec 或已注册结构 Artifact。当前仓库交付的是 Profile、Schema、Builder 代码和诊断摘录，不是已完成的原子结构。

**所以当前阻断点不是缺少用户提供的坐标文件，而是现有证据尚未唯一确定若干化学拓扑与几何选择。Pipeline 应先给出有来源的候选及其影响，不能自行补出一套“看起来合理”的结构。**

## 2. 证据等级与来源边界

本报告使用以下等级：

- **D1 — 冻结计划直接陈述**：run_04 从 Frozen DOCX 提取的原文，且有 evidence ID 和 DOCX XML 位置。证明“计划写了这个要求”，不自动证明实验真实结构。
- **D2 — 项目配置/Profile**：仓库中的 `project_profile.json`。证明当前软件配置存了什么；若 Profile reconciliation 不是 `consistent`，不能当成 DOCX 的独立确认。
- **D3 — 派生审计记录**：run_04 evidence inventory / reconciliation CSV / 报告。可追踪摘录位置和历史处理，但不是原始 DOCX 或原始实验数据。
- **E — 独立实验/文献/晶体结构证据**：原始论文、Supporting Information、原始拟合数据、CIF 等。**本次仓库和已登记 Artifact 检查未找到可核验的此类输入。**

关键限制：PR #3 的 run_04 诊断分支包含抽取文字和 XML 位置，但不含 Frozen DOCX 二进制文件，也不含完整 160-block 提取包。已提交的报告明确说明它不是重新将原始 DOCX 输入 `read_frozen_docx()` 的完整端到端复验。当前未取得原始 DOCX 的 SHA-256，因此**不能把诊断报告 Git blob SHA 冒充原始 DOCX SHA**。

## 3. 逐项科学输入证据矩阵

| 对象 / 主张 | 可追溯来源与位置 | 证据强度 | 审计结论 | 对建模的影响 |
|---|---|---|---|---|
| Cu13 元素组成及原子数 | Frozen DOCX 英文 Computational Details，`docx-block-000155`，`word/document.xml` table 9 / row 2 / col 1；Profile `systems.Cu-20.cluster.formula=Cu13`、`atom_count=13` | D1 + D2；无 E | **明确给出：Cu13、13 个 Cu 原子**。这是模型组成，不是坐标。 | 可作为模型化学计量输入；仍不能由此得到每个原子的坐标、连接或团簇取向。 |
| Cu13 团簇形貌 | Frozen DOCX 段落 18，`docx-block-000062`；英文方法段 `docx-block-000155`（table 9 / row 2 / col 1）均明确写 icosahedral / 二十面体 | D1；无 E | **冻结计划明确指定二十面体**；不是本审计推导。但未找到母体晶体、原始结构文献或实验拟合能唯一证明真实催化剂一定为二十面体。 | 软件不得把“文档指定的理想模型”写成“实验已验证形貌”。如按冻结方案构造，应保留该假设及其来源，并对几何/表面选择作为显式模型输入，不得默默套用未经确认的坐标模板。 |
| Cu13 的母体晶体 / 晶格 / 晶面来源 | 已检查基线仓库树、模型 Profile、run_04 证据目录；未发现 parent CIF/POSCAR、晶格常数、空间群、晶面索引或 source Artifact ID | 无 E；D3 仅说明摘录范围 | **仓库内无证据**。二十面体有限团簇也没有在现有资料中被映射到某个母体晶体晶格。 | 不得虚构 fcc/bcc 母相、晶格参数、晶面或晶格截取方法。若选用晶格构造，必须先有具体来源及候选比较。 |
| Cu13 尺寸 / 几何跨度 | Profile 只给 13 atoms；Frozen DOCX 给 30 Å / 34 Å 计算盒子及团簇 Cu-Cu 键长比较目标；没有 Cu13 坐标或直径 | D1 + D2；无 E | **原子数明确；绝对尺寸、半径、直径和坐标缺失**。30/34 Å 是计算盒子，不是团簇尺寸。 | 不能从 13 原子数或盒子尺寸猜测团簇半径。尺寸必须由明确候选坐标生成并报告，而非硬编码。 |
| Cu-20 支持体化学模型 | `docx-block-000062` 段落 18：四个没食子酸单体经酚羟基/羧酸氧与金属中心配位；`docx-block-000155` table 9 / row 2 / col 1：`[Cu2(C7H5O5)4]^0 + Cu13`、70 support atoms、83 total atoms、417 valence electrons、net charge 0 | D1；Profile reconciliation 对 support motif / support atom count / total atom count / electrons / charge 标为 consistent | **模型类型、局域化学计量描述和原子数有直接计划证据**。这不是天然单宁酸完整高分子网络；DOCX 明确说不含 depside 酯键、不代表完整聚合物网络。 | 可据此识别“有限四没食子酸双核配位局域模型”；不能把它当成完整 tannic-acid slab 或从天然高分子直接切割出的唯一片段。 |
| Cu-20 支持体 atom graph / donor O / 连接拓扑 | 同上文档描述金属-配体配位类型；Profile 的 topology 要求包括 explicit atom IDs / covalent bonds / coordination bonds / donor atoms；reconciliation 将相应 topology 字段列为 needs_review | D1 仅定性；D2 / D3 显示未解析 | **定性配位描述存在；完整原子连接图不存在**。不能确定每个 gallate 的具体配位 O、桥联方式、键连接顺序和原子编号。 | 这是实质建模阻断：多个连接拓扑可能符合相同分子式/金属计量。Builder 必须保留并比较合理拓扑，不能用分子式直接生成唯一结构。 |
| Cu-20 支持体“表面切割” / 晶面 | DOCX 定义的是局域四没食子酸双核配位 motif；仓库没有母体晶体、切割面、周期 slab 或晶面索引 | 无 E | **没有证据表明 Cu-20 是从某个周期载体表面按晶面切出来的**。现有描述更接近有限分子型局域支持体，而非已定义晶面 slab。 | 不得擅自建立周期表面或指定晶面。先按有限局域模型范围处理；若科学上确需表面模型，应作为新决策而不是 Builder 默认行为。 |
| Cu13–Cu-20 锚定 / 接口 | `docx-block-000062` 写团簇放在配位口袋上方；`docx-block-000155` 写 Cu13 anchored on support、筛选 cluster-support orientations | D1；无 atom-specific map | **接口存在于概念描述；原子级锚定位点和键接关系未给出**。没有明确 Cu13 哪些原子与哪些 O/金属位点接触。 | docking orientation 属于需搜索的候选维度；应依据距离、配位、重叠和结构稳定性生成并比较候选，不得自动挑一个界面。 |
| WP1 15 个 docking orientations 的数量与范围 | Profile `tasks.WP1.support_cluster_docking_orientation_count=15`、`orientation_scope=null`；最终 reconciliation CSV 将该项标为 `needs_review`，相关证据指向 `docx-block-000155` | D2；D1 有相关 orientation 筛选描述但不足以确认 Profile 精确数值及范围 | **15 未被独立确认；scope 明确为空**（每个体系 15 个，还是两个体系合计 15 个，无法判定）。DOCX 的 3–4 structurally distinct DFT candidates per system 是另一项候选保留描述，不能代替 15 的 scope。 | 当前 WP1 orientation blocker 应保留；不得按 15×2 或 15 total 任一方式静默展开任务数。 |
| SnCu-20 支持体的模型定位 | `docx-block-000006` 段落 5：Sn(IV)-containing oxygen-coordinated polyphenol environment，由多酚 O 与配位水构成局部配位，不声称独立 SnO₂/SnO 体相；`docx-block-000155` table 9 / row 2 / col 1：Cu²⁺ 与 Sn⁴⁺ 的含氧多酚局域 motif、配体去质子化及 H₂O | D1；无 E | **计划明确把 Sn(IV) 放在含氧配位多酚支持体中，而不是 Cu13 簇内的 Sn 掺杂或独立 SnOx 体相**。这是明确的模型定义边界，不是实验空间分布的完整解析。 | Pipeline 应按支持体 Sn(IV) motif 建模候选；不得把 Sn 放入 Cu13 合金簇，也不得生成 SnO₂/SnO 晶相来替代计划中的局域配位 motif。 |
| SnCu-20 支持体组成与原子数 | `docx-block-000155` 描述 `[CuSn(C7H5O5)2(C7H4O5)2(H2O)]^0 + Cu13`、71 support atoms、84 total atoms、426 valence electrons、charge 0；Profile 对 motif / support atoms / total atoms / electrons / charge 标为 consistent | D1 + D2；complete_formula 在最终 reconciliation 中为 needs_review | **71-atom support、84-atom full model、Cu13、整体中性和价电子数有计划证据；Profile 的完整总元素式字符串未被 DOCX 精确确认**。 | 应从确定的 atom graph 重新数原子/电子并校验，不能只把 Profile 里的完整式当成结构输入。 |
| Sn 的位置 / 配位数 / 有序方式 / 连接 O | DOCX 只给 Sn(IV) 含氧配位多酚、Cu²⁺/Sn⁴⁺、配体去质子化与 H₂O；没有 Sn 坐标、atom ID、具体 O donor 映射、桥联方向或完整连接图 | D1 定性；无 E | **Sn 在支持体这一模型区域明确；Sn 的三维位置和局部配位拓扑不唯一**。分子式和形式氧化态不能消除所有合理连接异构体。 | 至少需要把配位数、O donor 选择、配体去质子化位置、水分子配位方向作为候选拓扑维度；不得将 Sn 放到任意一个几何位置。 |
| 是否存在 Cu-Sn 合金 / 独立 SnOx 相 | Frozen DOCX 英文方法段 `docx-block-000155` 明确写 without Cu-Sn alloying or discrete oxide phases；段落 5 说明不是独立 SnO₂/SnO 体相 | D1；无独立 E | **当前计算模型明确排除合金键与离散 SnOx 相**。但这不能被误读为原始样品的全部物相已由本仓库数据验证。 | 作为当前计算模型范围约束；若原始实验存在相反证据，应先做科学决策修订，不要让 Builder 自行改模型定义。 |
| EXAFS Cu–O / Cu–Cu 对照 | `docx-block-000144` 段落 33：Cu-20 / SnCu-20 平均 Cu–O 目标约 1.92 / 1.93 Å，Cu13 Cu–Cu 对照约 2.59 Å；并明确提醒有限团簇配位数不等同实验系综平均配位数 | D1；没有原始 EXAFS 拟合文件 / 原始数据 Artifact | **这些是 Frozen DOCX 指定的结构合理性对照目标，不是原始拟合数据本身，也不能唯一反演 Cu13 的形貌或支持体拓扑**。 | 需把它们用作候选优化后的验证指标，而不是用于倒推出唯一 atom graph、晶格或 cluster geometry。 |
| *HCCO 活性位 / Cu13 top-edge site | `docx-block-000145` 段落 34：比较顶部位点与团簇边缘位点代表性构型；`docx-block-000155` 提及 representative top and cluster-edge sites | D1；无 atom index | **有 top / edge 两类待比较的位点类别；没有确定哪个具体 Cu atom 或哪个具体 top/edge 位置是活性位**。 | 必须作为候选吸附位点生成与比较，不得把某个固定原子号视为冻结已知事实。 |

## 4. 仓库 / Manifest / Artifact 实物检查

固定基线 `6a500eef7558b862d61198da505a44800ab828bb` 的递归仓库树检查没有发现实际结构文件或结构 Artifact；`projects/corr_dft_v4_1/` 下有 Profile、Builder/Validation 源码和 Schema，但没有本项目的 Cu13/Cu-20/SnCu-20 坐标资产。仓库也没有可用于本次核验的已批准 `ModelSpec`、结构 SHA 清单或 Data_analysis Artifact ID / parent lineage。

当前 Profile（`projects/corr_dft_v4_1/project_profile.json`，blob SHA `218b3a05eaa012bba7ef68d64ea0c9a64d1df9b9`）记录了：
- Cu-20：70 support atoms + Cu13 = 83 atoms；417 valence electrons；charge 0。
- SnCu-20：71 support atoms + Cu13 = 84 atoms；426 valence electrons；charge 0。
- Cu13 spin candidates M=2/4/6；Cu-20 support M=1/3；SnCu-20 support M=2。
- WP1 orientation count = 15，但 `orientation_scope=null`。
- topology requirements 本身要求显式 atom IDs、键、配位键、donor atoms、formal charges 和 3D constraints，说明项目设计已承认公式不足以定义结构。

最终 Profile reconciliation（`PR3_PROFILE_RECONCILIATION_AFTER_FIX.csv`）对系统组成相关字段的判定是：
- support motif / support atom count / total atom count / electrons / charge：consistent；
- Cu-20、SnCu-20 的完整总元素式：needs_review；
- WP1 orientation count 与 scope：needs_review；
- topology 的 donor atoms / coordination bonds / covalent bonds / 3D construction constraints：needs_review。

这表示部分**文字级模型定义**已经被 Frozen DOCX 支持，但不表示结构图或坐标已经存在。

## 5. 目前真正未消除的科学选择及其后果

| 未解决项 | 需要 Pipeline 提出的候选 / 比较 | 未解决时禁止做什么 |
|---|---|---|
| icosahedral Cu13 的物理依据与坐标来源 | 把“Frozen DOCX 明确指定的理想二十面体”作为候选基线；同时检索并列出可追溯的原始簇结构/实验依据。若文献或实验不能支持唯一形貌，说明形貌选择对 Cu–Cu 配位、暴露位点和吸附趋势的影响，交由用户决定是否维持该假设 | 不得声称 EXAFS 已唯一证明二十面体；不得从 13 个 Cu 原子数自动生成并锁定某套未经审查坐标 |
| Cu-20 的四没食子酸配体连接图 | 基于 DOCX 所述四个 gallic-acid 单体、两个 Cu²⁺、O 配位和质子化约束，搜索/构造化学价态一致的连接异构体；逐个展示 donor O、配位数、形式电荷、H 数和原子数 | 不得只凭 `[Cu2(C7H5O5)4]^0` 自动选一个配位连接图 |
| SnCu-20 的 Sn(IV) 配位异构体 | 保留 DOCX 明确边界（Sn(IV) 在支持体氧配位多酚环境、配体去质子化、H₂O、非合金、非独立氧化物）；比较可行 donor O / 配体桥联 / 水配位组合，并验证电中性与价电子数 | 不得把 Sn 放进 Cu13，不得按总式猜 Sn 坐标或任意决定哪个 O 配位 |
| Cu13–support docking | 对每个已定义支持体拓扑生成几何不重叠的候选锚定取向，报告 Cu–O / Cu–Cu 相关距离、接触原子及候选差异；先厘清 15 的 scope | 不得把 15 默认为每个体系或两个体系合计；不得静默选择单一锚定位点 |
| 支持体是否为晶面/切割面 | 现有 Frozen DOCX 只定义局域分子型协调 motif。只有找到可追溯母体材料和晶面资料后，才考虑 slab/cut 建模 | 不得凭空造周期晶格、晶面或表面终止 |
| EXAFS/原始实验来源 | 获取论文、SI、拟合参数表、原始拟合输出或可追溯 Artifact，并核验 DOI/版本/文件 SHA；把“拟合目标”与“原始观测/拟合约束”分开 | 不得将 DOCX 中转述的 1.92/1.93/2.59 Å 当成已独立复验的原始数据 |

## 6. 需要保留的执行门控

在上述证据补齐或科学决策经用户批准之前：

- 保留 `WP1_ORIENTATION_SCOPE_UNRESOLVED`。
- 保留 topology / atom graph / donor atom 未确定的 blocker。
- 不生成 production-ready Cu13、Cu-20 或 SnCu-20 坐标。
- 不创建或冻结虚构的结构 Artifact ID / SHA。
- 不启动后续吸附、频率、CP2K 或 HPC 生产任务。
- 现有 `project_profile.json` 只能作为待验证的模型参数记录，不得替代已批准的原子结构。

## 7. 原始来源补证清单（当前缺口）

这份仓库审计不能访问用户 Windows 端的本地文件系统。要把本报告的 NOT VERIFIED 项提升为完整验收，需要将下列**现有源文件及其身份**登记到仓库 / Artifact Registry，而不是让用户手工给坐标：

1. 原始 `CORR_DFT_Computational_Plan_v4.1_Frozen.docx` 二进制文件及 SHA-256；保留完整 160-block extraction package 和版本身份。当前 GitHub diagnostics 只有摘录片段和 XML 位置。
2. 该计划引用的实验论文、Supporting Information、EXAFS 原始拟合表/报告，以及任何 Cu 团簇结构来源；每个文件独立登记 Artifact ID、原始 SHA-256、DOI/URL/版本和可定位页码/图表。
3. 如本地已经有 Cu13/Cu-20/SnCu-20 的候选 XYZ/CIF/POSCAR 或 VESTA 文件，登记其来源、生成方法、文件 SHA、候选身份和审批状态；不能把无 provenance 的坐标当成来源。
4. 对每个候选 atom graph 记录 atom IDs、元素、形式电荷、共价键及键级、金属配位连接、donor atoms、配体质子化/去质子化位置和 fragment membership；由程序独立重算分子式、原子数、赝势价电子数与自旋奇偶性。

## 8. 可复核的证据文件与 SHA

以下 SHA 均是**Git blob SHA（审计/摘录文件）**，不是 Frozen DOCX 原始文件 SHA：

| 文件 | Git blob SHA | 用途 |
|---|---|---|
| `projects/corr_dft_v4_1/project_profile.json` | `218b3a05eaa012bba7ef68d64ea0c9a64d1df9b9` | 当前模型与任务配置 |
| `docs/reports/real_docx_run04_20261127/PR3_PARAGRAPH_STYLE_INVENTORY.csv` | `b48e1d6b4051fbce5291849bf3f18dc44816ff8c` | 45 个段落摘录；包含 000006 / 000062 / 000144 / 000145 的原文和段落索引 |
| `docs/reports/real_docx_run04_20261127/PR3_CONFLICT_CLAIMS_DETAIL.json` | `f0a337b26ca09bb189f18e7961960c09e901e2da` | 表格 claim 原文与 XML 位置；包含 000155 的 table 9 / row 2 / col 1 来源 |
| `docs/reports/real_docx_run04_20261127/PR3_PROFILE_RECONCILIATION_AFTER_FIX.csv` | `53e3759ae460cf17deab667d92bea4ca063f19b0` | Profile 与 Frozen DOCX 的逐字段一致性分类 |
| `docs/reports/AGENT_B_RUN04_EVIDENCE_DRIVEN_PR3_FIX_20261128.md` | `ec50035e6d4f4572c1eacf1233a04918bf511986` | run_04 的完整复核边界和 104 条 Profile reconciliation 总结 |

直接链接：
- [Frozen DOCX 段落摘录与 XML 段落索引](https://github.com/Tuzhidingdong/Computation--pipeline/blob/diagnostics/pr3-real-docx-run04-evidence-20261127/docs/reports/real_docx_run04_20261127/PR3_PARAGRAPH_STYLE_INVENTORY.csv)
- [Frozen DOCX 表格摘录、claims 与 XML 位置](https://github.com/Tuzhidingdong/Computation--pipeline/blob/diagnostics/pr3-real-docx-run04-evidence-20261127/docs/reports/real_docx_run04_20261127/PR3_CONFLICT_CLAIMS_DETAIL.json)
- [Profile reconciliation 逐字段证据状态](https://github.com/Tuzhidingdong/Computation--pipeline/blob/agent-b/manifest-model-real-input-20261129/docs/reports/real_docx_run04_20261127/PR3_PROFILE_RECONCILIATION_AFTER_FIX.csv)
- [run_04 证据驱动修复及原始文件缺失说明](https://github.com/Tuzhidingdong/Computation--pipeline/blob/agent-b/manifest-model-real-input-20261129/docs/reports/AGENT_B_RUN04_EVIDENCE_DRIVEN_PR3_FIX_20261128.md)

## 9. 最终判定

- **计划中明确指定的内容**：Cu13 / 13 atoms / icosahedral；Cu-20 四没食子酸双核配位局域模型；SnCu-20 Sn(IV) 含氧配位多酚支持体、配位水、非 Cu-Sn 合金/非独立 SnOx 相；83/84 总原子数和相应电子数/中性条件；EXAFS 对照目标。
- **可从现有证据唯一推导的内容**：只能到上述模型级计量与定性边界；不能推导 atom-indexed connectivity 或 3D geometry。
- **有多个合理候选的内容**：Cu-20 配体连接拓扑、SnCu-20 donor-O / bridge / 水配位拓扑、Cu13 与支持体 docking orientation、具体 top/edge 活性 Cu 位点。
- **仓库内无证据的内容**：母体晶体/晶格/晶面来源、真实团簇几何坐标、Sn 的原子级三维排布、原始 EXAFS / XAS 结构拟合文件、原始 Frozen DOCX SHA 和完整提取包、已登记或已批准结构 Artifact。

**结论：目前不能把 Cu13 / Cu-20 / SnCu-20 当作已具备唯一原子结构定义的生产模型。Frozen DOCX 给出了重要模型假设，但证据链没有延伸到原始实验数据、唯一拓扑和 3D 坐标。应由 Pipeline 形成有出处的拓扑/构型候选与比较，再对无法被证据消除的真实科学选择提交用户批准；不能把这些缺口转嫁成“用户必须先给坐标”。**
