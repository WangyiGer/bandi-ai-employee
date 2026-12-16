# GitHub 参考项目对照：Agent 治理、审批与任务生命周期

本文件记录对 6 个同类项目的源码阅读结论，以及它们对当前 `D:\WangyiGer\AI员工`（Java M1 控制面 + Python V2 编排层）的具体影响。目标不是“像谁”，而是判断哪些机制能补上当前系统的真实缺口，哪些只适合留作后续演进。互联网厂商的公开工程文档与安全标准另见 `13-互联网实践参考.md`（本文件只管 GitHub 源码）。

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
| 审批改参 | Claude Agent SDK `canUseTool` 允许修改 input 后批准 | M1 原 `resolve` 只能同意/拒绝 | 操作员想改路径只能拒绝重来 | 已补 `edited_args` + 重算 digest |
| 运行级能力 | Cordum 五值裁决 / OWASP 最小权限 | M1 原只有 `capability_tier` | 无法按 run 限工具/路径/外发 | 已补 `capabilities` + fail closed |
| 不可信输入闸 | Simon Willison 致命三要素 / Sierra 四层防御 | M1 原无 taint 状态 | 读过外网内容后仍可直接外发 | 已补 `run_taint` + 外发强制审批 |
| trace | OTel GenAI / OpenAI tracing | M1 只有审计链与 usage | 看不出模型/工具耗时与调用树 | 已补本地 JSONL span |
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
cd D:\WangyiGer\AI员工
.\tools\mvn.ps1 -f .\m1\pom.xml -B test

cd .\v2
$env:PYTHONPATH = (Resolve-Path .)
python -m pytest -q
```

## 7. 结论

当前系统最值得先补的不是“更多 agent 框架”，而是**审批的精确范围**和**审批生命周期**。这两点直接决定“老板点通过”到底授权了什么，以及无人处理时系统会不会永久占着预算。Governor 和 OpenEmployee 给出了成熟答案：审批单保存参数、绑定一次性 action、过期即拒绝、决策与结果分开记录。

计划审批（Camelot）和运行时停止权（Connector）是下一阶段的高价值方向，但都需要改动任务状态机和 worker 生命周期，应与 M5 的真实 UAT 一起设计，而不是在本轮顺手塞入。

## 8. 第 2 轮（2026-12-12）：控制面、预执行防火墙与持久执行

第 1 轮看的是 HumanLayer、Governor、OpenEmployee 这类"HITL 外壳"；这一轮换成**把治理做在派发边界上的控制面**、**预执行防火墙**，以及**同语言的持久执行框架**。选样标准只有一条：它是否解决我们已经踩到的坑（审批重放、假回执、预算占款、outcome_unknown、声明过度）。

### 8.1 本轮样本与许可

| 项目 | 仓库 | 规模 | 语言 | 许可 | 为什么看它 |
| --- | --- | --- | --- | --- | --- |
| Cordum | `cordum-io/cordum` | 502★ | Go | BUSL-1.1 | 明确自述为"Agent Control Plane"，在 dispatch 边界做 policy/approval/audit |
| AEGIS | `Justin0504/Aegis` | 522★ | TS/Python | MIT | 预执行防火墙：五段流水线、决策收据、Merkle 审计 |
| AgentFlow4J | `datallmhub/agentflow4j` | 146★ | Java 17 + Spring AI | Apache-2.0 | 与 M1 同语言；ToolPolicy/StatePolicy/ApprovalGate/BudgetPolicy 四策略 |
| Conductor | `conductor-oss/conductor` | 32.6k★ | Java | Apache-2.0 | Netflix 出身，durable workflow/task 状态机与重试 |
| OpenHands | `OpenHands/OpenHands` | 95.4k★ | TS/Python | MIT | 运行时容器隔离 + confirmation 模式的工业实现 |
| Letta | `letta-ai/letta` | 25.7k★ | Python | Apache-2.0 | 状态化 agent，记忆/工具规则/审批 |
| manor-ai | `manor-os/manor-ai` | 134★ | Python/FastAPI | 自定义 | 自托管"AI 员工工作台"，产品形态与我们最接近 |
| workflowbuilder | `synergycodes/workflowbuilder` | 461★ | TS | Apache-2.0 | Temporal 上的 durable execution + 人工审批步 |

许可提醒：**Cordum 是 BUSL-1.1，属于 source-available 而不是 OSI 开源**。本轮只读它的机制文档，不复制代码、不做派生。AF4J/AEGIS/Conductor 是 Apache-2.0/MIT，若未来借用实现需保留版权与许可声明。

### 8.2 Cordum：治理必须落在"派发"那一个点

它的核心论证值得直接抄进我们的设计说明：另外三层都管不住真正的授权——

- **运行时沙箱隔离主机，不隔离权限**：容器限制了进程能碰什么，但没有限制 agent 用它合法持有的凭据能做什么。
- **可观测性在动作之后记录**：trace 能解释事故，但拦不住造成事故的那一次调用。
- **模型/提示词护栏在 LLM 边界**：检查进出的文本，真正执行工具的是派发代码。

于是它把策略判定放在 dispatch 边界，具体机制：

1. **规范化 + 哈希**：审批门控的 job、MCP 工具调用（tenant/server/tool/target path）、Edge 求值请求，各自归约为 canonical form 再 SHA-256。审计里存的是"这个动作"的指纹，不是一段自由文本。
2. **显式 verdict 枚举**：`ALLOW` / `DENY` / `REQUIRE_APPROVAL` / `THROTTLE` / `ALLOW_WITH_CONSTRAINTS`。**未知 verdict 在转换点一律按 `DENY` 处理**。
3. **哈希绑定的审批**：按 tenant + `approval_ref` 查；`action_hash` 不一致直接 `approval_mismatch`；自批、过期、已消费全部拒绝。
4. **默认拒绝**：`config/safety.yaml` 里 `default_decision: deny`，未命中规则不放行。
5. **ProvenanceGate**：审批重试路径要求"同一 tenant / ref / hash 的 **resolved** approval 审计事件"；**只有 requested 事件不算批准证据**。这条几乎就是我们"点过按钮"问题的标准答案。
6. **确定性审计**：记录 verdict、rule id、policy version、reason，而不是模型推理。
7. **策略模拟器**：上线前拿历史数据回放规则。
8. **claims register**（`docs/contract/claims.yaml`）：把"机制存在"和"防护已被验证"分开记账。这跟我们 `production_release=false` 的诚实口径是同一个思路，但更结构化。
9. 其他：输出隔离（PII/密钥）、kill switch、circuit breaker、worker 信任握手 fail-closed。

对我们的判断：**M1 的位置本来就是对的**（它就是派发边界），差的不是架构而是语义精度——verdict 只有二值、审批"已解决"与"已请求"没有区分、默认拒绝缺显式测试。

### 8.3 AEGIS：五段流水线，以及"严格最严"的结构性保证

- 流水线固定五段：`classify`（按工具名+参数归类）→ `anomaly`（行为基线）→ `evaluate`（AJV 规则 + 注入/外泄检测）→ `match DSL`（租户规则）→ `decide`。
- **决策公式是结构性的**：`final = strictest(AJV, anomaly, DSL)`。DSL 只能收紧，`allow` 永远覆盖不了上游的 `block`；配置缺失按 block 处理（fail-safe）。
- **决策收据**：每次 allow 附带 Ed25519 签名收据，绑定 check、agent、tool 和参数哈希；执行器可离线用网关公钥验证。这样"agent 自称网关放行了"不再成立——**这正是我们 HTTP M1 模式下 worker 与 M1 之间的缺口**。
- **Merkle 透明日志**：RFC 6962，签名根 + inclusion proof，第三方可离线验证"这条审计在某日已存在"。
- **审批是证据优先的**：hold 携带用户原话、agent 读到的原文片段（高亮被归因的值）、参数按字段展开、以及一句人话理由。作者的原话是"只给 agent id 和 JSON blob，审批人会默认点通过"。
- **指令溯源**：标记哪些上下文片段来自用户、哪些跨了信任边界，用"哪个通道授权了这次调用的词汇"来判断，不做模型调用。
- **预算守卫**：日/月/per-agent/per-session 四级 USD 上限，warn/block 两档。
- **kill switch**：累计 N 次违规自动吊销 agent。
- **MCP 工具钉扎**：工具名/描述/schema 首次见到即固定，描述被改或被写成指令就拒绝（OWASP MCP03）。
- **冷启动**：前 200 条 trace 只学习不阻断。
- 难得的是**它把成本写在明面上**：0.44ms 中位检查延迟；AgentDojo 攻击成功率 29.7%→1.4%，但干净任务效用 69.1%→38.1%；误 hold 20.7% 的两步 benign 调用。

对我们的判断：receipt 与 Merkle 是 P2/P3，但"严格最严"和"证据优先的审批卡"可以低成本吸收；它的"诚实成本表"也提醒我们，任何拦截率都要同时报效用损失。

### 8.4 AgentFlow4J：一张图上四个策略，顺序写死

这是本轮**最贴近 M1 的参照**（Java 17 + Spring AI，同样是"框架内跑，不额外部署服务"）。

- 四个策略组合在同一张 graph 上，执行顺序固定：**ApprovalGate → BudgetPolicy → node → StatePolicy**。注释里给了理由：gate 最便宜且不调模型，先跑。
- **审批复用已有的 InterruptRequest + checkpoint**，不新增持久层、不新增 resume 协议。暂停时落 checkpoint，返回 interrupted 结果；`resume(runId, ofApproval(node))` 从断点继续。
- **谁能批是应用的事**：`ApprovalVerifier` 在标记任何东西之前逐节点校验，抛异常则 run 保持暂停；`approvedBy` 只记录"谁批的"，**框架不认证这个身份**。这条边界划得很干净。
- **审批标记可被节点伪造**：内部键 `__approval.granted`；用 `StatePolicy` 禁止节点写它，或加 verifier 同时关掉"节点写入"和"启动上下文预置"两条路。这是很少见的、把"审批标记自身也是攻击面"写进测试的项目。
- **exclusiveResume**：同一 run 同时只允许一个调用者恢复；抢不到的那个在下一个节点前停下；**mid-node 崩溃的 run 先标为 in doubt，直到被接管**。这跟我们的 `outcome_unknown` 是同一语义，但它把"接管"做成了显式动作。
- **预算要能 reserve/release**：分层预算下，并行分支共享 run 预算，"并发 reservation 永不超上限"有专门测试。限制也写清楚了：预算在节点前检查，不拦模型正在生成的那一次。
- **按原因重试**：budget / permanent 不重试，transient 才重试；无法分类的失败按 permanent 处理。
- **validation.md 是最大的方法论收获**：G-01…G-13，每条 = 断言 + 对应测试名 + 限制 + "这个测试没证明什么"；证据分三级（checked by test / checked against a stand-in / documented not tested）。它还专门标注：审批 verifier 是 `@Experimental`；跨进程恢复只在 PostgreSQL 上测过；数据库崩溃/切换未测。

对我们的判断：我们的 `docs/07` 有一堆"实测通过"，但没有"每条保证 + 它没证明什么"。这恰好是我们最该补的一块，而且**零代码风险**。

### 8.5 持久执行与"AI 员工"产品形态

- **Conductor（Netflix，Java）**：把一次执行拆成 workflow + task 的状态机，重试、超时、补偿都在引擎层；适合"跨 run 的编排"，不适合塞进单 run 状态机。
- **workflowbuilder**：durable execution 跑在用户自己的 Temporal 上，人工审批是工作流里的一个 step，配 live run view。它的定位说明"审批步"可以是编排原语，而不是外挂。
- **OpenHands**：agent 跑在容器 runtime 里，confirmation 模式按风险等级决定"要不要人点"。它的价值是证明"沙箱 + 确认"要分层，而不是二选一。
- **Letta**：状态化 agent，记忆与工具规则是一等公民；审批是工具规则的一部分。
- **manor-ai**：自托管、小团队、BYOK、workflows + human approvals，定位是"AI 员工工作台"。产品形态上和我们最像，但它没有 M1 这种独立控制面、预算账本和审计链。
- **LongHorizon-Harness**：长时程任务的 durable verified state + independent auditing + recoverable progress，和我们"跨进程恢复"是同一类问题。

对我们的判断：这些都不该替换 M1。M1 的 9 态 run、预算账本、`issued/acked` 是资产；跨 run 编排（派单队列、池、补偿）本来就在 V2，不在 M1。

### 8.6 差距对照（只列真实差距）

| 能力 | 参考实现 | 当前 M1/V2 | 差距 | 建议 |
| --- | --- | --- | --- | --- |
| verdict 语义 | Cordum 五值 + 未知即 DENY | M1 三值（allow / approval_required / deny），`ContractsTest.unknownToolIsDenied` 已覆盖未登记工具 | 缺 THROTTLE 与 ALLOW_WITH_CONSTRAINTS；HTTP 入口无 unknown tool 用例 | P3（单租户、无限流需求，暂不引入） |
| 审批是“已解决事件” | Cordum ProvenanceGate：requested ≠ approved | `approval_requested` / `approval_resolved` / `approval_expired` 已写入审计链 | 原判为缺口是只读 README 的误判 | 已闭合（2026-12-12 补两个用例） |
| 审批绑定动作指纹 | Cordum `action_hash`；AEGIS receipt | M1 `args_digest`（规范化 SHA-256） | 已有；缺跨进程"放行凭证" | P2 |
| 审计不可否认 | AEGIS Merkle + Ed25519；Cordum verifiable chain | M1 SHA-256 hash chain | 缺签名与外部 inclusion proof | P3 |
| 策略只能收紧 | AEGIS `strictest()` | M1 单层判定 | 缺多层策略取最严的结构性保证 | P2 |
| fail-safe 默认 | Cordum `default_decision: deny`；AF4J `rejectUngovernedTools` | M1 依赖 `tools.json` | 缺显式默认拒绝 | P1 |
| 预算层级 | AEGIS 日/月/agent/session；AF4J hierarchical reserve | M1 仅 per-run + reserve | 缺日/月/agent 上限与并发 reservation 上限 | P1 |
| 停止权 | AEGIS kill switch；Connector Cease | M1 全局 halt（`/admin/halt`，落库、进程重开仍生效、幂等）；V2 调度器 `tick()` 与本地 Web 已接（`/api/halt` + 页面按钮）；agent 级吊销仍无 | agent 级吊销 | 已闭合（M1 + V2 入口，2026-12-12） |
| 运行中接管 | AF4J `exclusiveResume` + in-doubt takeover | M1 running 重启→failed/`outcome_unknown` | 语义接近；缺"双 worker 抢同一 run"的原子拒绝测试 | P1 |
| 重试按原因 | AF4J reason-aware retry | V2 只有人工 retry | 缺 transient 自动重试 vs permanent 不重试 | P2 |
| 审批证据呈现 | AEGIS evidence-first hold | Web 审批卡展示 args JSON | 缺"请求原文 + 被读片段 + 归因值 + 人话理由" | P2 |
| 声明与证据分级 | AF4J `validation.md`；Cordum `claims.yaml` | `docs/07` 是流水式验收记录 | 缺"保证 → 测试 → 限制 → 未证明"结构化表 | P1（纯文档） |
| 工具描述防篡改 | AEGIS MCP pinning | 无 MCP | v1 不接 MCP，不适用 | 暂不引入 |

### 8.7 建议落地顺序

1. **`docs/12-能力声明与证据分级.md`（G-01…）**（已完成，22 条声明 / A18 B2 A+C2）：纯文档，零代码风险
2. ~~M1 verdict 三值化 + 未登记工具默认拒绝~~ **已确认本就存在**：三值裁决 + `ContractsTest.unknownToolIsDenied` 在 `ba9329d` 已有；仅缺 THROTTLE/约束类裁决，按 P3 暂不引入。
3. ~~审批 requested/resolved 审计事件区分~~ **已闭合**（2026-12-12）：事件原本就写入，补 `ApprovalTest.approvalLifecycleIsAuditedAsRequestedThenResolved` 与 `expiredApprovalIsAuditedAsExpiredAndNeverResolved`，Maven 91 tests 全绿。
4. **预算层级**：M1 增加日/agent 上限配置（默认关闭），拒绝路径先行；reservation 并发上限单独测。
5. **exclusiveResume / takeover**：M1 已有 run 唯一性；补"两个 worker 同时 `start` 同一 run"的原子拒绝测试，并把失败口径写成 `in_doubt → 需人工接管`。
6. **decision receipt（本地版）**：先做 HMAC/Ed25519 收据，worker 执行前验证；不引入 Merkle，不做对外证明。
7. **kill switch**：~~全局 halt 标志 + 拒绝新 run~~ **已交付**（2026-12-12）：`HaltService` + `/admin/halt`，只冻结新工作、存量可平账；V2 调度器与本地 Web（含页面按钮）已接；agent 级吊销仍待做。

**暂不引入**：Merkle 透明日志、MCP 工具钉扎、行为基线异常检测、L1-L5 自治预算、Saga 补偿。理由分别是：无外部审计需求、v1 不接 MCP、样本不足以校准基线、无稳定运行数据、无跨服务事务。

### 8.8 明确不做的架构替换

- 不整体引入 Cordum：BUSL-1.1 + 七个服务 + NATS/Redis，和单机 M1 的部署形态不匹配；只借机制。
- 不引入 AEGIS 的 anomaly/alignment 判定：需要 embedding 与模型判定，解释性和成本都不适合当前阶段。
- 不把 M1 换成 Spring AI/AF4J：契约冻结、9 态转移、`issued/acked` 账本是这个项目最值钱的部分。
- 不在 v1 做 saga/补偿：没有跨服务事务，补偿只会增加状态分支。

### 8.9 本轮阅读路径

只读了 README 与两份关键文档，未读源码实现，因此不把"文档写了"当成"代码已验证"：

- `cordum-io/cordum` → `README.md`
- `Justin0504/Aegis` → `README.md`
- `datallmhub/agentflow4j` → `README.md`、`docs/approval-gate.md`、`docs/validation.md`
- `OpenHands/OpenHands`、`letta-ai/letta`、`conductor-oss/conductor`、`manor-os/manor-ai`、`synergycodes/workflowbuilder`、`AMAP-ML/LongHorizon-Harness` → 仓库元数据与描述

复核方式：在 GitHub 仓库页直接读上述文件；星数与许可取自仓库元数据，会随时间变化，不作为结论依据。

### 8.10 复核后修正（2026-12-12）

§8.6 与 §8.7 的第 1 版是“只读 README 就下结论”。随后核对 M1 源码，发现两处误判：

- **verdict 不是二值**：`Contracts.java` 已产出 `allow / approval_required / deny` 三值，`ContractsTest.unknownToolIsDenied` 已经覆盖“未登记工具一律拒绝”。真正的缺口只剩 `THROTTLE` 与 `ALLOW_WITH_CONSTRAINTS`，在单租户、无限流需求的当前形态下没有收益，降为 P3。
- **审批审计事件不是缺失**：`ApprovalService` 在请求时写 `approval_requested`（带 `approval_id/tool/args_digest/expires_at/from_status/to_status`），裁决时写 `approval_resolved`（带 `decision/operator/tool`），过期时写 `approval_expired`（`reason=approval_timeout`）。缺的只是**证明这些事件存在的测试**，已于 2026-12-12 补上。

教训留在文里而不是删掉：对照表的价值取决于读到的层次。读 README 得到机制宣称，读源码得到当前实现；凡是没有落到测试名的“缺口”，都应先按未核实处理。
