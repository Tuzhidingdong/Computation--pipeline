# Issue #276 路线 B 真机验收（PR #305 集成 HEAD）：H2 / H2CCO 自主生成停在 provider blocker；私有 Data_analysis live 读回 PASS

**结论：隔离 worktree 在本机 Windows 编译与聚焦测试基本可运行；两条原文经官方 `project start-input --mode TEXT` 提交后 `BLOCKED`，并列两个真实 blocker——`SEMANTIC_PROVIDER_UNAVAILABLE`（本机不存在任何 LLM API 凭据，指令假设的“本机已有环境变量”经验证不存在）与 `PROJECT_PROFILE_MISSING`（需 Owner 授权的 profile clarification）。因此四阶段全部未达到（生成 0 / 验证 0 / 登记 0），H2CCO 异构体 clarification 门与 MODEL_SELECTION 均未能实测。任务二（私有 Data_analysis live 读回）在 pin `2a167cd0` 上 **两个真实 Artifact 全部 PASS**。**

执行者：本机 Windows Local Agent，tester-only。未改源码/测试/配置/依赖；未合并 PR；未创建、复制或提交任何凭据；未提供 XYZ/坐标/SMILES；未运行 CP2K/DFT/xTB/MACE/HPC；未创建 Owner 审批/Freeze；未伪造任何 PASS。

## A. 基线与本机测试

| 项 | 值 |
|---|---|
| worktree | `<TEMP>/opencode/cp305_wt`（detached，clean） |
| **实时 HEAD** | `43a100989ffe99b043fc7eb81dfd7262f2f4ee79`（PR #305 分支已前移至指令引用值 `efdbe127…` 之后；以实时检出为准） |
| 分支 | `integration/issue288-projectpipeline-e2e-20261203`（Draft/open，未合并） |
| `compileall -q pipeline_contracts` | **exit 0** |
| 聚焦组 1（input router / readback / result intake / delivery） | **51 passed, 1 failed** |
| 聚焦组 2（text intake / user answer / next step） | **52 passed** |

失败与偏差（Windows 本机）：
1. `test_docx_resume_uses_lifecycle_frontier_and_keeps_owner_authorization_separate`：断言 `'BLOCKED_TECHNICAL' == 'WAITING_FOR_NEXT_STEP_INPUT'`——集成分支 DOCX NEXT_STEP resume 行为与测试断言不一致。
2. `test_project_model_flow.py`：4 failed（`UnboundLocalError: core_planner_result` ×2、状态码断言差异 ×2、1 次 sqlite 清理 `WinError 32` 竞态）。
3. `test_structure_generation_adapter.py`：4 failed（状态码断言差异：`IMPLEMENTATION_GAP vs TOOL_UNAVAILABLE`、`BUILDER_UNAVAILABLE vs STRUCTURE_ROUTE_MISMATCH`、artifact `object_type` 列表差异）。
4. `test_data_analysis_artifact_bridge.py`：默认深 TEMP 路径下 8 failed——`os.open(O_CREAT|O_EXCL)` 报 `FileNotFoundError`，实测生成路径长 **263 字符 > Windows MAX_PATH(260)**；改为短 basetemp 后 **20 passed**。属本机长 TEMP 路径的环境限制（实现无长路径支持），非逻辑缺陷。

以上 2/3/4 需线上核对（该 HEAD 的 CI run 尚在排队）。

## B. 任务一：两条原文的真实流转

入口（官方）：`python -m pipeline_contracts.cli project start-input --mode TEXT --project-id … --text "…" --state-db … --output-root …`

| 目标 | Run ID | exit | status | semantic_intent | planning_status |
|---|---|---|---|---|---|
| H2 | `project-a5f1c28f8f454bc2` | 2 | `BLOCKED` | `BLOCKED` | `NOT_RUN` |
| H2CCO | `project-acb7caa782d64218` | 2 | `BLOCKED` | `BLOCKED` | `NOT_RUN` |

并列 blocker（两条相同）：
1. `PROJECT_PROFILE_MISSING`：无 explicit/Project-owned/authorized Project Profile；clarification_request `scope=PROJECT_PROFILE`，且 `ordinary_answer_authorizes_profile_change=false`（普通回答不能改 profile，需 Owner 授权——tester 不能代答）。
2. `SEMANTIC_PROVIDER_UNAVAILABLE`：本机无 SemanticIntent provider。**指令假设的“本机已有真实 LLM API 环境变量”经全面核验不存在**：`PIPELINE_SEMANTIC_LLM_ENDPOINT/MODEL/API_KEY` 未设置；无 `.env`/profile/配置文件；`%LOCALAPPDATA%\ComputationPipeline\model_candidates.json` 不存在（仅 `.lock`）；OpenCode 配置无 provider key。未创建、未复制、未提交任何凭据。

安全标志（两条均为 true）：`no_builder_invoked` / `no_artifact_registered` / `no_scientific_approval`。

**阶段结论（严格区分）**：`PROMPT_PARSED=否`、`CANDIDATE_GENERATED=否`、`VALIDATOR_PASS=否`、`ARTIFACT_REGISTERED=否`；实际生成 0、验证通过 0、登记 0。
未到达项：`MODEL_SELECTION_REQUIRED`（#290 模型目录选择）未触发（run 在语义解析前即阻断，且本机无 catalog）；H2CCO 异构体歧义是否被 NEXT_STEP 精准拦截**未能实测**（semantic intent 解析未运行，不予猜测 SMILES）。

## C. 任务二：私有 Data_analysis live 读回（PASS）

- 测试：`tests/integration/test_data_analysis_artifact_readback_live.py`（opt-in：`PIPELINE_DATA_ANALYSIS_LIVE=1`）
- Pin：`2a167cd0a432e1925b657e34d9be0e27ad15d0f3`（worktree `da_live_wt`，clean）
- 两个真实已注册 Artifact（`ART-E438DC49CFF44C83`、`ART-3B045D7D61BA4FBB`）经 #303 `read_data_analysis_artifact` 官方 API：**`verified=True`、`bytes_sha256==sha256`、`bytes_size==size_bytes`、`open_bytes` 流式重算摘要一致**——脱离 Mock 跑通。
- 注意：该 live 测试首次因“imported data_analysis package is not a Git checkout”skip；将 pinned checkout 的 `src/` 置于 `PYTHONPATH` 后正常执行并通过。
- #258/#299 结构 Artifact 登记读回的 synthetic/bridge 测试（短 basetemp）：bridge 20 passed、structure generic 9 passed；molecule-conformer execution 通过；其 live  leg 需任务一打通后才能端到端实测。

## D. 最小下一步（按依赖）

1. **提供真实 SemanticIntent provider**（仅本地会话环境变量，严禁入 Git/输出）：`PIPELINE_SEMANTIC_LLM_ENDPOINT`（HTTPS、URL 不含凭据）、`PIPELINE_SEMANTIC_LLM_MODEL`、`PIPELINE_SEMANTIC_LLM_API_KEY`，然后 `resume-input --request-mode NEXT_STEP` 同 Run 续跑。
2. **提供或授权 Project Profile**（profile clarification 需 Owner 授权；`ordinary_answer_authorizes_profile_change=false`）。
3. 为结构 custody 写入增加长路径支持或文档化短路径要求（Windows MAX_PATH）。
4. 线上核对集成分支 9 个测试/实现行为偏差后方可宣称路线 B ready。
5. 上述打通后即可继续验收链：MODEL_SELECTION_REQUIRED → 选择模型 → `PROMPT_PARSED` → NEXT_STEP（H2CCO 异构体 clarification）→ #299 molecule-conformer Builder → 独立 ASE 读回 `VALIDATOR_PASS`（保持 `IDEALIZED_UNRELAXED_NOT_APPROVED`）。

按指令，本报告仅含脱敏状态：分支/commit、exit code、blocker 类别、测试计数、Run ID；不含 API Key、私有绝对路径、坐标或原始日志。
