# Issue #295 本地只读发现报告：**BeiLong_HPC Agent Skill 的本机调用机制**

**结论**：本机 Agent 运行时是 **OpenCode v2.2.6**；已安装 Skill 为 `bscc-a-hpc-workflow`（目录型 `SKILL.md`，位于工作区 project-compatibility 目录 `.agents/skills`）。
**唯一受支持的原生调用机制是“agent 中介”**：模型调用 `skill` 工具（`{"id":"bscc-a-hpc-workflow"}`）或在提示中写 `@bscc-a-hpc-workflow`，OpenCode 随即将 `SKILL.md` 正文加入会话并提供基目录与最多十个支撑文件路径；Skill 本身**不是** Python 模块，也没有统一 `submit()` API。外部进程只能通过 `opencode run` / `opencode acp` / `opencode api`（HTTP/SDK）**借助 agent** 调用它。因此最小改动是在 **BeiLong_HPC 内加一个薄入口点**，委托给既有 Skill 序列/助手脚本，而不是在 Pipeline 重建后端。

## A. Agent 运行时与版本

| 项 | 值 |
|---|---|
| 运行时 | OpenCode v2.2.6 |
| CLI | npm global CLI (user profile) |
| 已验证的程序化入口 | `opencode run [flags] [<message...>]  (--format json|default, --session, --agent, --model, --file, --auto)`; `opencode acp  (Agent Client Protocol server)`; `opencode api <method> <path> | <operation>  (HTTP API against the background service)`; `opencode session list|export|import  (session persistence)`; `TUI/desktop app (interactive)` |
| Skill 权限模型 | permissions[].action='skill' with resource=skill id; allow/ask/deny |

未发现其它 Agent CLI（antigravity/codex/claude/gemini 均不在 PATH）。

## B. 已安装 Skill 与版本比对

| 项 | 值 |
|---|---|
| Skill ID | `bscc-a-hpc-workflow` |
| 发现范围 | project compatibility directory '.agents/skills' (documented OpenCode discovery source) |
| 安装路径类别 | <workspace>/.agents/skills/bscc-a-hpc-workflow (directory with SKILL.md)（不含个人盘符/用户名） |
| 是否 git 仓库 | False（纯拷贝） |
| 文件数 | 17 |
| frontmatter | name/description 齐全，`autoinvoke=false`：False（可被模型自动发现） |

仓库侧：`<workspace>/BeiLong_HPC (git repository, branch main)`，本地 HEAD 与已跟踪 `origin` 引用均为 `f6581eae1a03…`（0 ahead / 0 behind）。

** staleness 比对**：SHA-256 comparison of every file in the installed Skill subtree against the BeiLong_HPC main checkout；比对仓库文件 16 个，**内容完全一致 16 个，差异 0 个**；安装目录多出的唯一文件是 .hpc/job-records/<one local job record> (gitignored operational data, not Skill content)。

远程复核：本会话执行 `git fetch origin main` 失败（transport failure (connection reset) - remote comparison could not be refreshed in this session），因此无法排除上游已发布比 `f6581eae` 更新的修订。

**结论：在有可用证据范围内，安装的 Skill 与 BeiLong_HPC main `f6581eae1a03…` 逐字节一致，不视为过期。**

## C. 原生调用机制（已从安装文档 + CLI 帮助 + 本会话实测验证）

- 机制：OpenCode loads a Skill only through the agent: the model calls the `skill` tool with the exact id, or the user mentions `@skill-id` in a prompt. Loading appends the SKILL.md body (without frontmatter) to the conversation and exposes the Skill base directory plus up to ten supporting file paths.
- `skill` 工具入参形状：`{"id": "bscc-a-hpc-workflow"}`
- 直接 Python 调用：The Skill is not a Python module and exposes no submit()/call() API; its scripts are executed by the agent through its shell tools while following SKILL.md.

## D. 外部进程调用能力

- 是否支持：**agent-mediated only**

| 路由 | 形态 | 说明 |
|---|---|---|
| `opencode run "<prompt mentioning @bscc-a-hpc-workflow>" --format json` | one-shot headless agent run; JSON output available | suitable for a thin handoff; the prompt carries the task manifest |
| `opencode acp` | Agent Client Protocol server for a programmatic client |  |
| `opencode api / HTTP API (+ @opencode/client SDK, in-process SDK)` | session/message control against the background service |  |

- 请求交接格式：the message/prompt (optionally with attached files via --file); a structured task manifest must therefore be carried in the prompt text or an attached file
- 结果返回：the agent's message output (JSON with --format json) plus persisted session state (opencode session export)
- 部分原生脚本面：scripts/bscc_a_job_record.py has subcommands create/update/list/sync/show and scripts/bscc_a_resource_advisor.py gives conservative resource advice. These are operational helpers only (local ledgers/advice); they are not a staging/submission/retrieval API and must not be treated as a Skill invocation boundary.

## E. 能力评估（不透明作业引用 / 状态 / preflight / 授权 / 恢复）

| 能力 | 结论 |
|---|---|
| 不透明作业引用 | yes, persisted by the Skill itself: bscc_a_job_record.py create writes .hpc/job-records/<job-id>.json with partition/nodes/ntasks/mem/time/module/remote directory/script and input hashes/scheduler state/application markers/result hashes |
| 状态轮询 | read-only squeue/sinfo/sacct/scontrol plus bscc_a_job_record.py sync/update/show |
| preflight 与提交分离 | explicitly separated by the Skill: read-only preflight (scripts/bscc_a_probe.sh and bounded read-only SSH identity/queue/module checks) versus an authorized sbatch submission |
| 授权闸门 | instruction-level gate in SKILL.md ('submit only when the user has authorized execution'; no scheduler-visible workload identity; umask 077). It is enforced by the agent, not by a programmatic interface |
| 流式 | not available; bounded command output, then selective SCP retrieval with SHA-256 verification |

## F. 超时/中断恢复

- Skill 规则：on a lost/interrupted response, reconcile instead of resubmitting: never issue a second sbatch; use squeue (by working directory), sacct and the local job record; a job disappearing from squeue is not proof of success; bscc_a_job_record.py sync/update refreshes scheduler and application state
- Agent 层：if the invoking agent run times out, the same read-only reconciliation can be re-issued in a new session; the Skill's job record and scheduler state are the durable references
- 实证：this exact pattern was used in Issue #225: a lost sbatch response was reconciled to 'no job exists' using squeue/sacct and the workflow stopped in SUBMISSION_UNKNOWN without a duplicate submission

## G. Blocker 与最小下一步

- No native programmatic Skill invocation surface exists (no unified submit() API), so a thin entry point inside BeiLong_HPC that delegates to the existing Skill sequence/helpers is the minimum required change.
- Live remote staleness re-check was blocked by a git transport failure in this session.

**最小下一步**：add a small documented callable entry point inside BeiLong_HPC that delegates to the existing Skill sequence/helpers (invocation boundary only); Pipeline then invokes it and translates the returned opaque job reference/status into Pipeline workflow state, failing closed with SKILL_INVOCATION_UNAVAILABLE instead of any Pipeline-owned renderer/submission path

## H. 本轮未执行

- no edit to Pipeline, BeiLong_HPC, SSH files, credentials, Skill files or job records
- no BSCC-A connection, no staging, no sbatch, no submission or resume
- no change to the Issue #225 authorized GEO_OPT package/run or its SUBMISSION_UNKNOWN state
- no ENERGY work

## I. 证据命令/文档（敏感值已删除）

| 证据 | 用途 |
|---|---|
| `opencode --version` / `opencode --help` / `opencode run --help` / `opencode acp --help` / `opencode session --help` / `opencode api --help` | 运行时与入口面 |
| 安装版 OpenCode 文档（Skills 页） | Skill 发现/调用/权限的权威说明 |
| `git -C <BeiLong_HPC> rev-parse HEAD`、`rev-parse origin/main`、`rev-list --count` 双向 | 仓库修订 |
| 全子树 SHA-256 比对（16 个仓库文件） | staleness |
| `python scripts/bscc_a_job_record.py --help`、`python scripts/bscc_a_resource_advisor.py --help` | 助手脚本能力面（仅本地，无网络） |
| 本会话中通过 `skill` 工具加载 `bscc-a-hpc-workflow` | 原生调用机制实证 |

未发布任何 SSH 配置、用户名/主机、私钥、token、个人绝对路径或科学输入；provider 配置中存在凭据，已按规则不外泄。
