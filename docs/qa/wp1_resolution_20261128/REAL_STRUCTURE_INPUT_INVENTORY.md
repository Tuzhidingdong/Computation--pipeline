# 真实结构 / Artifact 输入盘点

## 1. 结果

在 `<REDACTED_LOCAL_PATH> practical\hyy` 与 `<REDACTED_LOCAL_PATH> practical\outputs` 下（深度 8）只读搜索
`.xyz`/`.extxyz`/`.cif`/`.pos`/`.pdb`：

**未找到任何结构文件。**（`NOT_FOUND`）

`registry/artifacts` 与 `data/original_received` 仅存在于 QA 合成项目与 pytest 临时目录，均非真实项目数据，不得作为 Pilot 输入。

## 2. 缺失项

| 项目 | 状态 |
|---|---|
| Cu-20 真实几何（83 原子/417 e⁻） | NOT_FOUND |
| SnCu-20 真实几何（84 原子/426 e⁻） | NOT_FOUND |
| Cu13 孤立团簇几何 | NOT_FOUND |
| 基底/support 几何与化学拓扑（含 explicit atom IDs、bond graph、donor atoms） | NOT_FOUND |
| 结构文件的 Data_analysis Artifact ID / SHA-256 | NOT_FOUND |
| 已审批 Model Candidate 与 Artifact | NOT_FOUND |
| 15 个初始停靠方向对应的真实构型 | NOT_FOUND |
| 每体系 3–4 个差异化候选的实构型 | NOT_FOUND |
| ZIP 中 SI member 等文献来源结构 | NOT_FOUND |

## 3. 不得做

- 未用 QA 合成结构、Mock Artifact 或占位几何冒充真实结构。
- 未手工生成 `.xyz`/`.cif`；未伪造 Artifact ID/SHA。
- 未把冻结 DOCX 的分子式（Cu15C28H20O20、Cu14SnC28H20O21）当作 3D 结构。
- 未创建空 Data_analysis 项目根来“容纳”结构。

## 4. 对 CP2K 输入的影响

没有真实结构就无法生成真实 CP2K `.inp`：Builder 需要原子坐标、元素、cell（30 Å）与真实 KIND 定义。本轮**未生成任何 `.inp`**，详见 `CP2K_INPUT_READINESS.md`。

## 5. 需要 owner 提供

- 真实结构文件（或两个体系的完整建模输入，由 Agent B 的 Model Plugin 在审批后生成）。
- 对应 Data_analysis Artifact ID/SHA 与模型审批记录，或经授权的 source package。
- 方向/候选的真实几何来源（MACE 预筛输入与保留的 3–4 个候选）。

本轮未提交任何计算，未连接 HPC。
