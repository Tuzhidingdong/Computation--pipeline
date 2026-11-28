# Data_analysis 项目根目录就绪盘点

## 1. 三类路径必须区分

| 类别 | 发现 | 角色 |
|---|---|---|
| PR #11 精确源码 checkout | `<REDACTED_LOCAL_PATH> practical\Computation--pipeline\.pipeline\local_preflight\validation_sources\Data_analysis_489ac0`，HEAD `489ac0da2999e002add50d8181d8cb92274c7d05` | **源码/API 实现**，不是用户真实项目根 |
| 用户真实项目工作区 | **未找到** | 缺少含真实 `registry/artifacts/`、`data/original_received/`、真实结构文件的项目根 |
| QA 合成/临时项目 | `outputs\data_analysis_api_e2e_20261128\projects\synthetic_project_01`、`format_project`，以及 PR #9 pytest 临时目录 | 虚构测试产物，**不得冒充真实项目** |

全盘只读搜索 `registry/artifacts` 与 `data/original_received` 仅命中上述 QA 合成/临时目录。

## 2. 结论

- 无法定位真实 Data_analysis 项目根目录。
- 无法定位用户已有的真实结构 Artifact、原始 Artifact 与注册表（除 QA 合成数据外）。
- 未自行建立新的空项目根冒充真实项目；未调用任何真实项目写 API。

## 3. 与计算链的关系

Data_analysis 的公开 API 在 489ac0 源码 checkout 中可用（`dft.artifact.read`、`dft.normalized_result.package` 为 `implemented`），但这只说明接口实现存在；真实计算链还需要 owner 提供真实项目根、已有结构 Artifact ID/SHA、模型审批记录。当前均缺失。

## 4. 需要用户/owner 提供

- 真实 Data_analysis 项目根目录（含 registry 与 original_received）。
- 该项目中已登记的结构 Artifact ID 与 SHA-256，或批准后生成候选的 Artifact 命名空间。
- 不允许把 QA 合成项目复制/改名为真实项目。
