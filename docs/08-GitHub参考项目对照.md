# GitHub 参考项目对照：Agent 治理、审批与任务生命周期

本文件记录对 6 个同类项目的源码阅读结论，以及它们对当前 `E:\Ai员工`（Java M1 控制面 + Python V2 编排层）的具体影响。目标不是“像谁”，而是判断哪些机制能补上当前系统的真实缺口，哪些只适合留作后续演进。

## 1. 阅读方式与限制

- `github.com:443` 在当前网络不可达，`git clone` 失败；`gh` CLI 未安装，`raw.githubusercontent.com` SSL 握手失败。
- 改用可访问的 `api.github.com` 拉取 README、仓库文件树和关键源码，保存在 `var/refs/`。
- 因此本轮是“按文件精读关键路径”，不是完整仓库克隆；结论以已下载文件为准，不把未读代码当成已理解。
- `var/refs/` 位于 `.gitignore` 覆盖的 `var/` 下，不进入主仓库，也不影响交付边界。

参考仓库与许可：

| 项目 | 仓库 | 许可 | 主要参考面 |
| --- | --- | --- | --- |
| HumanLayer | `humanlayer/humanlayer` | Apache-2.0 | 审批、会话、多端同步、执行宿主 |
| OpenAI Agents SDK | `openai/openai-agents-python` | MIT | agent / tool / guardrail / HITL / tracing 框架 |
| Governor | `sandeepmb/agent-governor` | MIT | 运行时治理、L1-L5 自治、审批队列、预算引擎、审计 |
| OpenEmployee | `smashini/OpenEmployee` | MIT | 员工权限、deny-by-default、CHECK/RECORD、SoD |
| Camelot | `T0ha/camelot` | GPL-2.0 | 任务看板、计划审批、问题持久化、恢复 |
| Connector | `GlobalSushrut/connector-oss` | Apache-2.0 | admission、Cease 停止权、receipts |

> Camelot 是 GPL-2.0。当前只参考其状态机与契约思路，不复制代码；若未来要复制，需要单独评估传染性。

## 2. 六个项目的核心逻辑

### 2.1 Governor：把“治理”做成每次工具调用的固定管线

Governor 的 gateway 顺序非常清楚：

```
identity.validate
  -> registry/scope check
  -> policy.classify（action_class + risk + category）
  -> authorize（L1-L5 × 三类动作）
  -> guardrails
  -> auto-forward 或 approval queue
  -> audit
  -> budget tick
```

关键点：

1. **审批不是绕过治理的旁路**。`always_approve` 类别固定包含生产部署、外部通信、资金交易、数据删除、权限变更；即使 L5 也不能自动执行。L5 在代码注释里明确标注 `demo-only`。
2. **审批单保存 `params`，执行时使用审批单里的参数**，而不是信任调用方重新传入的参数。`ApprovalQueue.submit` 存 `params_json`，`_execute_approved` 用 `request.params` 构造 `ToolCall`。
3. **审批有 TTL**。默认 30 分钟，过期视为拒绝并记录 `expired`；`await_approval` 轮询时遇到 `DENIED/EXPIRED` 直接返回拒绝结果。
4. **审批队列是 SQLite，跨进程可操作**。人工可以从另一个 CLI 进程 `warden approvals approve <id>`，不需要和 agent 同进程。
5. **预算引擎是“自治预算”**。6 个 SLO（任务完成率、工具成功率、恢复率、p99 延迟、guardrail 触发率、trace 落地分）在滚动窗口内评估；连续 breach 降级，连续干净记录升级；严重信号触发 kill switch，后续调用全部拒绝。
6. **审计回答“谁授权、什么等级、什么策略版本、谁批准、理由是什么”**。`ActionRecord` 把这些字段串在一条 action 上，`warden audit <action_id>` 可以还原完整决策链。

### 2.2 OpenEmployee：CHECK 与 RECORD 分开，失败关闭

OpenEmployee 的 OpenClaw 插件在工具执行前做 `TrustedToolPolicy.evaluate`：

- 工具到 `skillRef` 是 deny-by-default 白名单；未映射直接 block。
- `ContentGuard` 在 `proxy.check` 之前做确定性 DLP；guard 抛异常也 block（fail closed）。
- `proxy.check` 返回不允许、或授权服务不可达，都 block；只有允许时才把 `checkId` 暂存到 `toolCallId`。
- 工具执行后由独立的 `after_tool_call` hook 做 `proxy.record`，用 `toolCallId` 把 CHECK 和 RECORD 关联起来。

它 README 自己指出的限制很有价值：RECORD 是 fire-and-forget；如果进程在 CHECK 和 RECORD 之间死掉，会留下“有决策、无结果”的记录，必须按 `outcome_unknown` 处理，并由服务端 reaper 收尾。这和当前 M1 的 `issued/acked`、`outcome_unknown` 是同一类问题。

另外两个机制：

- **SoD（职责分离）**：控制面约束“同一 session 不能同时扮演提交者和审批者”这类角色冲突。
- **hash-chained、签名审计**：审计不是普通日志，而是可验证的链。

### 2.3 Camelot：任务生命周期和“计划是一等产物”

Camelot 把任务拆成两个维度：

```
Stage（看板列）: draft -> todo -> planning -> executing -> pr -> done
                 任意阶段 -> cancelled
State（列内状态）: queued / in_progress / waiting_for_input / error / paused
```

关键点：

1. **先 planning，再人工批准计划，之后才 executing**。`submit_plan` 要求 `stage=planning`、`state=in_progress`、`plan` 非空；`approve_plan` 要求 `stage=planning`、`state=waiting_for_input`、`plan` 非空，然后才 `stage=executing`、`state=queued`。
2. **计划和问题都必须持久化**。planning 输出通过 `--json-schema` 约束为 `decision: "plan" | "question"`；走 question 分支必须写 `TaskMessage`，避免 UI 只看到一句“等您决定”。
3. **`plan_comment_id` 防止旧审批放行新计划**。每次 `submit_plan` 清空 `plan_comment_id`；旧计划评论上的 👍 不能批准新计划。
4. **恢复区分“基础设施中断”和“agent 错误”**。`requeue_interrupted` 把任务放回 `queued` 并清掉 `runner_handle`，让调度器从当前 stage 继续；`mark_error` 则进入 `error` 等人工处理。
5. **额度限制是暂停，不是失败**。`paused` + `paused_until` + `pause_reason`，额度恢复后 `resume_paused`。
6. **阻塞关系**：blocker 到达 `pr` 就解除对依赖任务的阻塞，不必等 `done`。

### 2.4 Connector：操作员的“停止权”必须独立于模型

Connector 的 PATE admission 返回 `Proceed / Ask / Defer / Quarantine / Block`，admission 通过后仍要运行时 enforcement。它的 `Cease` 不依赖模型配合，能 fence 当前 generation、清空上下文、停止后续 admission；receipts 把 admission、执行、观察到的后果串起来。

这个思路对当前系统的直接启发是：**停止不能只靠 agent 自己调用 `finish(failed)`**。需要一个控制面侧、模型无法绕过的停止路径。

### 2.5 HumanLayer / OpenAI Agents SDK

- HumanLayer 是桌面端/Web/daemon 多端同步的任务、session、plan、review 体系。它更偏产品与执行宿主，不是治理策略核心；当前代码量大，不整体引入。
- OpenAI Agents SDK 把 agents、tools、guardrails、human-in-the-loop、sessions、tracing 作为框架一等能力。它证明审批/会话/追踪应该是运行时基础设施，但它没有 M1 这种独立控制面、预算账本和审计链，不能替代当前架构。

## 3. 对照当前 M1/V2

| 机制 | 参考实现 | 当前系统 | 差距 | 本轮决策 |
| --- | --- | --- | --- | --- |
| 审批绑定工具 | Governor `ApprovalQueue` 存 `tool` | M1 `approvals.tool_name` | 已有，但消费时未校验 | 已补校验 |
| 审批绑定参数 | Governor 存 `params_json`，执行用审批单参数 | 原 M1 只存 tool，不存 args | 审批可通过后换参数执行 | 已补 `args_digest` 绑定 |
| 审批 TTL | Governor 默认 30 分钟，过期视为拒绝 | 原 M1 pending 永久有效 | 无人处理会永久占预算 | 已补默认 1800s + 过期收尾 |
| 审批单一次性 | Governor 审批后执行一次 | M1 `side_effects.approval_id` 唯一索引 | 已有 | 保留 |
| 跨进程审批 | Governor SQLite 队列 + CLI | M1 HTTP + 本地 Web | 已有 HTTP 入口 | 保留 |
| CHECK/RECORD | OpenEmployee 前置 `check`、后置 `record`，`toolCallId` 关联 | M1 `tool_issued` + `ack`，`attempt_no` 关联 | 语义接近；缺“check 无 record”自动 reaper | 已有 `outcome_unknown`，后续补 reaper |
| deny-by-default | OpenEmployee 工具到 skillRef 白名单 | M1 `tools.json` + capability_tier | 已有；缺“未登记工具默认拒绝”的显式测试 | 后续补 |
| SoD | OpenEmployee 控制面约束 | 当前无 | 审批人和提交人可以是同一本地用户 | 后续补 |
| 审计链 | Governor / OpenEmployee 可查询、可验证 | M1 hash chain + `audit` | 已有，但缺签名 | 保留，后续评估签名 |
| 自治等级 | Governor L1-L5 × 风险矩阵 | M1 capability_tier 0-3 | 有“能力级别”，没有“运行时升降级” | 后续引入 |
| 自治预算 | Governor 6 SLO + 降级/升级/kill switch | M1 只有金额预算 | 缺“按表现调整自治” | 后续引入 |
| 计划审批 | Camelot planning -> approve -> executing | 当前只有 submit -> run -> approval | 缺 plan 阶段 | 后续引入 |
| 问题持久化 | Camelot question 必须写 TaskMessage | 当前 agent 可直接输出文本 | 问题可能丢失 | 后续引入 |
| 额度暂停 | Camelot paused + paused_until | 当前预算不足直接失败 | 长任务无法等待额度恢复 | 后续评估 |
| 停止权 | Connector Cease 独立于模型 | M1 已支持 `running -> cancelled`（无未回执工具）和 `running -> outcome_unknown`（有 issued）；本地 Web 对 `queued/running/waiting_approval` 均可取消 | 运行中协作取消已落地；真实模型长任务取消仍需 UAT |
| 多端同步 | HumanLayer daemon/桌面/Web | 当前单机 Web | 不是当前阶段重点 | 暂不引入 |

## 4. 本轮已落地

### 4.1 审批绑定到“工具 + 参数摘要”

M1 的 `approvals` 表新增：

- `args_json`：审批时的规范化参数，留作审计与人工核对；
- `args_digest`：RFC 8785 风格规范化的 SHA-256，消费时比对；
- `expires_at`：审批过期时间。

`ToolPolicy` 在消费审批单时依次校验：

1. 审批单属于当前 run；
2. 审批未过期；
3. 审批已 approved；
4. 审批的 tool 与本次请求一致；
5. 审批的 `args_digest` 与本次请求一致；
6. 旧审批没有 `args_digest` 时失败关闭，要求重新发起审批。

这样即使模型在审批通过后试图把 `fs.delete(old.log)` 换成 `fs.delete(other.log)`，也会得到 `409 approval_args_mismatch`，不会产生副作用。

同时补了“等待中的审批不能被另一个工具/参数复用”：如果 run 已经在 `waiting_approval`，模型再次发起不同 tool 或不同 args 的调用，返回 `409 approval_scope_mismatch`，必须先处理当前审批。

### 4.2 审批过期与收尾

- 默认 TTL 1800 秒，可用 `BANDI_APPROVAL_TTL_SECONDS` 覆盖。
- M1 HTTP 入口在每次请求前执行 `sweepExpired()`；过期 pending 审批标记为 `expired`，run 从 `waiting_approval` 收尾为 `cancelled`，释放 reserved 预算，并写 `approval_expired` 审计事件。
- `findPending` 只返回未过期审批，避免过期单被再次取出。
- V2 本地 Web 在用户点击“通过”但 M1 返回 `approval_expired` 时，把任务标记为 `cancelled`，提示“审批超时，任务已取消”，不再留下假 waiting 状态。

### 4.3 审批卡片展示真实参数

本地 Web 的审批卡片现在展示 `pending.args` 的格式化 JSON，老板看到的是“要删哪个路径 / 要执行什么命令”，而不是只有一个工具名。这与 Governor 把 `params` 放进审批单的思路一致。

## 5. 暂不引入及原因

1. **Governor 的 L1-L5 自治预算**：需要长期运行样本、SLO 定义和降级/升级策略，当前本地闭环样本不足以校准；强行引入会变成“拍脑袋等级”。建议在 M5 有稳定运行数据后再做。
2. **Camelot 的完整 plan 阶段**：会改变当前任务 API 和 UI 的信息架构，属于产品级变更；本轮先把审批范围补安全，再单独设计 plan/approve/execute 三段式。
3. **Connector 的 Cease**：本轮已补控制面运行中取消：M1 新增 `running -> cancelled`，无未回执 attempt 时干净取消并释放预算，有 issued 时落 `outcome_unknown`；V2 `AgentLoop` 用每任务取消令牌在模型/工具边界停止，本地 Web 已把 `running` 纳入取消入口。真实模型长任务中断和自开发取消仍需 UAT。
4. **OpenEmployee 的签名审计**：当前 hash chain 已能发现篡改，签名需要密钥管理和轮换，暂不作为本轮范围。
5. **HumanLayer 的多端同步/daemon**：当前是单机闭环，多端同步不是瓶颈。

## 6. 复现与阅读路径

已下载的参考材料：

```
var/refs/readmes/
  humanlayer__humanlayer.md
  openai__openai-agents-python.md
  sandeepmb__agent-governor.md
  smashini__OpenEmployee.md
  T0ha__camelot.md
  GlobalSushrut__connector-oss.md

var/refs/files/
  sandeepmb__agent-governor__docs__architecture.md
  sandeepmb__agent-governor__src__agent_governor__warden__gateway.py
  sandeepmb__agent-governor__src__agent_governor__warden__authz.py
  sandeepmb__agent-governor__src__agent_governor__warden__approvals.py
  sandeepmb__agent-governor__src__agent_governor__warden__budget.py
  sandeepmb__agent-governor__src__agent_governor__warden__audit.py
  smashini__OpenEmployee__docs__ARCHITECTURE.md
  smashini__OpenEmployee__packages__connector-openclaw__src__governance.ts
  smashini__OpenEmployee__packages__connector-openclaw__src__guard.ts
  smashini__OpenEmployee__packages__employee__src__onboard.ts
  T0ha__camelot__docs__planning-output-contract.md
  T0ha__camelot__lib__camelot__board__task.ex
  T0ha__camelot__lib__camelot__runtime__runner.ex
  T0ha__camelot__lib__camelot__runtime__task_registry.ex

var/refs/*-tree.json
```

复核命令：

```powershell
cd E:\Ai员工
.\tools\mvn.ps1 -f .\m1\pom.xml -B test

cd .\v2
$env:PYTHONPATH = (Resolve-Path .)
python -m pytest -q
```

## 7. 结论

当前系统最值得先补的不是“更多 agent 框架”，而是**审批的精确范围**和**审批生命周期**。这两点直接决定“老板点通过”到底授权了什么，以及无人处理时系统会不会永久占着预算。Governor 和 OpenEmployee 给出了成熟答案：审批单保存参数、绑定一次性 action、过期即拒绝、决策与结果分开记录。

计划审批（Camelot）和运行时停止权（Connector）是下一阶段的高价值方向，但都需要改动任务状态机和 worker 生命周期，应与 M5 的真实 UAT 一起设计，而不是在本轮顺手塞入。
