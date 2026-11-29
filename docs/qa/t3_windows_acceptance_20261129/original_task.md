## Task T3-WINDOWS — 本地 Windows 验证最新 ASE 原生簇 Builder

**与 T4-FIX 并行**，不依赖 PR #24 的修复。

**固定被测版本**
- T3 PR #23 HEAD：`666d8cfe70eba8d719bb9b23bc56f3fcc641cdac`
- T2 Planner PR #25 HEAD：`3dddebb3480927ff5d16d2b9a0a48b50cc7bfdc4`
- T2→T3 组合 PR #29 HEAD：`cf7c90d1bfa53ba816b4b152755bebd931409943`

**验证范围**
1. 在 Windows 本地按仓库现有安装方式准备依赖；记录 Python/ASE/依赖版本，不改算法、不开发新 Builder。
2. 实际调用注册发现的 T3 Builder 路由，验证 ASE 原生 Icosahedron、Decahedron、Octahedron、Wulff 路径（仅验证当前声明支持的 unary isolated cluster）。
3. 检查原子数、元素组成、几何有效性、写出/读回、Artifact SHA 一致性；保留真实输出结构和诊断。
4. 对多元素 SnCu 输入，确认当前接口是否明确返回 TOOL_UNAVAILABLE/等价阻断；不得伪装成功或自行补造合金排序。
5. 说明 Cu13 形貌/晶格参数缺失时 Planner 是否按预期 DECISION_REQUIRED/BLOCKED，不得把任意形貌当作 CORR 科学结构。

**边界**
- 这是测试任务，不得让本地 Agent 修改算法或生产代码。
- 不运行 CP2K/HPC，不消耗真实计算资源。
- 不声称合成 Cu13 通过就代表真实 Cu13/Cu20 或 SnCu20 已解决。

**交付**
- 完整测试报告、命令、环境、原始结构/关键图片（如有）发布到独立 diagnostics 分支。
- 回链本 PR，注明精确被测 SHA、PASS/FAIL/BLOCKED 和未覆盖项。
- 不合并、不覆盖现有分支。
