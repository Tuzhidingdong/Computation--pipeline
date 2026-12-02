# Issue #276 验收：两条模糊自然语言需求 → Pipeline 自主生成气相 H2 / H2CCO 结构——**停在入口解析 blocker，未生成、未伪造**

**结论：当前本机启用的 Pipeline 端到端入口（DOCX intake）把两句 prompt 逐字保留为 evidence，但没有把它们解释为任何分子模型（claims/systems/models 全为 0），Structure Inventory 因缺少 Project Profile overlay 无法启动；唯一具备“模糊语义解析”能力的实现（semantic intent frontend）只存在于未合并的 PR #265 分支且需要本机未配置的 HTTPS LLM provider（`SEMANTIC_PROVIDER_UNAVAILABLE`）。因此结构生成在 Planner 之前即停止：未生成 0 份、验证通过 0 份、登记 0 份。未手工补 XYZ、未改代码、未伪造任何 PASS。**

## A. 环境（按要求记录）

| 项 | 值 |
|---|---|
| 本地 checkout 分支 | `qa/manifest-modelrecipe-real-run-20261130` |
| 本地 checkout HEAD | `70850c97daef550c7939ee316e3adf5ec73492e5` |
| upstream main HEAD | `8f0603abd69770a138f42315782c8dfc76db15c0`（**该分支不含 `pipeline_contracts`**，产品代码只在 feature/QA 分支；本机实际启用的 Pipeline 代码即上述本地 checkout） |
| 解释器 | CPython 3.12.4 (Windows)，`PYTHONUTF8=1` |
| 另核查的最新未合并实现 | PR #265 分支 `fix/issue260-user-supplied-stabilization-20261202` @ `8573af8f05af443c7d513f1ff7819fe39b5bcd2d`（含 semantic intent frontend） |

输入仅两句（issue 原文），分别作为两个独立目标提交；未提供任何坐标/XYZ/POSCAR/键长/键角/晶胞/模板/Builder 参数。

## B. 阶段报告（严格区分，不冒充）

| 阶段 | 结果 |
|---|---|
| `PROMPT_PARSED` | **否**（仅字面保留：prompt 作为单个 DOCX evidence block 入库，无结构化解释） |
| `CANDIDATE_GENERATED` | 否（0 份） |
| `VALIDATOR_PASS` | 否（0 份） |
| `ARTIFACT_REGISTERED` | 否（0 份） |

## C. 路径 A：当前启用 Pipeline 的官方 end-user 入口

**入口 1：`project start`（generic DOCX intake，当前 checkout 唯一的端到端用户文档入口）**
- 两句 prompt 各建一个独立 Project Run；`DOCX_INGEST=COMPLETED`、`PLAN_COMPILE=COMPLETED`
- Manifest：`claims=0`、`systems=0`、`models=0`，`compilation_status=NEEDS_REVIEW`；prompt 逐字保留为 paragraph-1 evidence
- 下一步 `build_structure_inventory` 直接失败：`FileNotFoundError: No run-owned Project Profile copy or verifiable Manifest profile_overlay.values is available`
- → **第一个精确 blocker：端到端入口没有“自由文本→模型”的解释能力**，Planner/Buildere 路径在开始前即断

**入口 2：`compile-v41-docx`（v4.1 intake 编译器）**
- `compilation_status=BLOCKED`，同样 0 systems / 0 models / 0 claims
- diagnostics：`WP1_ORIENTATION_SCOPE_UNRESOLVED`、`WP1_FRAGMENT_SPIN_COUNT_MISMATCH`（corr_dft_v4_1 项目 WP1 专用诊断，与分子识别无关）

## D. 路径 B：唯一的模糊语义前端（未合并分支）

- `compile_semantic_intent`（Issue #196 frontend，仅存在于 PR #265 血统）→ **`BLOCKED / SEMANTIC_PROVIDER_UNAVAILABLE`**：缺少 `PIPELINE_SEMANTIC_LLM_ENDPOINT` / `PIPELINE_SEMANTIC_LLM_MODEL` / `PIPELINE_SEMANTIC_LLM_API_KEY`
- 契约明示：provider 未配置时**不 mock、不推断**；且该 frontend 是 non-executable intent（不生成坐标、不调用 Builder）

## E. Builder 侧能力事实（供线上评估）

- `molecule/conformer` route 已注册；Builder 为 `build_molecule_conformer_from_smiles(smiles, random_seed, ...)`——**需要 SMILES 与种子**
- prompt 未提供 SMILES；H2CCO 存在异构体身份歧义（如 ketene H2C=C=O），按 issue 要求必须走现有 clarification/Owner gate，不得悄悄选定
- 未到达任何“有来源的分子几何数据”路径，也未编造

## F. 依从性

未预制 XYZ/坐标；未运行 CP2K/DFT/xTB/MACE；未几何优化；未 SSH/Slurm/HPC/Workflow；未创建 Owner DecisionRecord/Approval/Freeze；未改 Pipeline 源码/算法/依赖/测试；未本地开发绕行算法；未伪造 Validator PASS；真实坐标/文件/哈希/路径/日志仅留本机。

## G. 最小下一步（线上，按依赖）

1. 在启用分支提供自然语言能力：(a) 部署 semantic intent frontend 并配置 HTTPS provider（`PIPELINE_SEMANTIC_LLM_*`）且将其输出接入现有 Planner；或 (b) 扩展 intake 编译器，使其从自由文本识别“分子 vs 周期晶体、气相、化学式、原子数”并产出模型声明。
2. MOLECULE 声明到达 Builder 路径时，须有来源化几何输入（如来源材料引用的 SMILES），异构体歧义走 clarification/Owner gate。
3. 决定纯自由文本 intake 的 Project Profile 来源（当前 Inventory 因无 profile overlay 无法构建）。
4. 线上修复后用同样两句 verbatim prompt 重跑本验收。
