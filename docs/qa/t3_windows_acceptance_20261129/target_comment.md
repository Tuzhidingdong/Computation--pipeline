## T3-WINDOWS 执行派单（对应上方任务 comment 7254798338）

请由本地 **Windows Agent 以 tester 身份执行**。这是只读验收，不是开发任务。

### 固定检出版本
请使用隔离 worktree/独立检出，逐一按 commit SHA 固定，不要跟随浮动分支：
- T3：PR #23，`666d8cfe70eba8d719bb9b23bc56f3fcc641cdac`
- T2 Planner：PR #25，`3dddebb3480927ff5d16d2b9a0a48b50cc7bfdc4`
- T2→T3 组合：PR #29，`cf7c90d1bfa53ba816b4b152755bebd931409943`

开始前记录每个检出点的 `git rev-parse HEAD` 和 `git status --short`。任何一个 SHA 不匹配就停止该检出点，不要自行切到其他提交。

### 执行要求
1. 在 Windows PowerShell 中使用机器上**现有** Python 环境和仓库现有依赖；记录 Python、pytest、ASE 版本。不得安装/升级依赖，不得修改生产代码、测试代码或配置。若 ASE/pytest 缺失，按实际情况报告 BLOCKED/TOOL_UNAVAILABLE，不要临时补装。
2. T3 独立检出运行：
   `python -m pytest -q tests/scientific_planning/test_structure_generation_adapter.py`
   并实际检查注册路由 `plugin_routes()["finite metal cluster"]` 与调用链 `MODEL_PLUGIN_REGISTRY.invoke("build_finite_metal_cluster", ...)` / `execute_model_recipe(...)`。不能只凭 CI 结果宣称 Windows 通过。
3. 在 T3/组合检出中分别实际执行 ASE 原生四条路径：Icosahedron、Decahedron、Octahedron、Wulff。使用仓库测试/文档中的明确 synthetic 参数；Wulff 的 Miller 面与 surface energies 必须明确给出并标注 SYNTHETIC，不能引用或伪称 CORR 参数。检查结果文件存在、SHA-256、原子数、元素组成、有限坐标、PBC=False、ASE read-back 坐标一致性。
4. 组合 PR #29 检出运行：
   `python -m pytest -q tests/scientific_planning/test_structure_generation_adapter.py tests/scientific_planning/test_model_recipe_planner.py`
   并实际检查 Planner→标准 ModelRecipe→注册 Builder 的调用结果。测试多元素 `{"Cu": 12, "Sn": 1}` 必须明确阻断为 TOOL_UNAVAILABLE/等价状态且不得产生候选文件；不能把它降级成 unary Cu 成功。
5. 检查 Planner 对 Cu13 缺少形貌/晶格参数的行为：缺少必需参数应 BLOCKED；有多个冲突/候选科学声明时应 DECISION_REQUIRED 并保持空 construction_steps。不得自行补默认形貌、晶格参数或 surface energies。
6. 不运行 CP2K/HPC，不注册或提交任何计算，不把 synthetic 结构称为真实 CORR 结构或科学批准。

### 交付（必须回传 GitHub）
- 创建独立 diagnostics 分支（不要碰生产分支），上传完整报告、PowerShell 命令/日志、环境版本、四条路径的真实输出结构、SHA/原子数/组成/read-back 检查结果，以及 SnCu 与 Planner 阻断证据；关键截图可选。
- 报告必须区分各 SHA 的 PASS / FAIL / BLOCKED，注明未覆盖项和实际失败点，不要只报测试数量。
- 在 PR #23 回复本派单及原任务 comment，附 diagnostics 分支/commit/文件链接和精确被测 SHA。
- 不合并 PR，不覆盖任何已有分支，不修改源代码。

本任务是 Windows 本地环境验收；GitHub Actions 的 Ubuntu success 只能作为补充证据，不能替代本机结果。
