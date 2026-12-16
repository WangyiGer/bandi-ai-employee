# 小臭屋 · AI 员工经营系统（代码级还原）

这是对《秦莉杭-班底AI员工经营系统-项目表述》的一套**可运行、可对拍、可验收**的还原实现。目标不是做界面 demo，而是把文档里的经营系统落到可执行的控制面、编排层、账本和门禁上。

- 工程署名：WangyiGer
- 还原范围：Java M1 控制面 + Python V2 编排层 + 冻结契约 + 双端 golden 对拍 + 两级验收 + 只读控制台
- 默认完全本地运行，不依赖云模型、飞书凭据或外部数据库

## 1. 它解决什么问题

文档里的系统要同时管住五件事：

1. **一个任务只能有一个状态真相**：9 态 run、合法转移、终态与禁止自动重试。
2. **钱和副作用必须先记账**：整数 micro-USD 预算、reserve/charge/release、issued/acked 副作用账本。
3. **危险动作必须过人**：PEP ToolPolicy、审批挂起、拒绝后零副作用、审批通过只产生一次 attempt。
4. **跨 run 的活不能塞进单 run 状态机**：派单队列、治理闸、池大小、飞书卡片、交付门禁放在 V2。
5. **改自己之前先隔离**：确定性审查器 + git worktree 自开发 + 人工审补丁，不自动改主工作区。

## 2. 目录

```
D:\WangyiGer\AI员工
├─ m1/                         Java M1 控制面（JDK HttpServer + Jackson + SQLite）
│  ├─ pom.xml
│  └─ src/main/java/com/bandi/m1/...
├─ v2/                         Python V2 编排层
│  ├─ bandi/                   jcs / contract / m1client / dispatch / governance /
│  │                           feishu / worker / scheduler
│  ├─ tests/                   374 条 pytest
│  ├─ delivery_gate.py         八步交付门禁
│  └─ verify.py                两级验收（runtime + policy）
├─ console/readonly_console.py 只读控制台（tkinter，可 --json）
├─ vendor/m1-contract/         冻结契约 + 14 个 golden fixtures + FREEZE.sha256
├─ docs/                       分析、架构、门禁、回滚
├─ .handoff/                   TASK / RESULT 回执
├─ tools/                      Maven 本地发行版与脚本
└─ var/                        运行时数据（git 忽略）
```

## 3. 快速开始

### 3.1 环境

- Windows + PowerShell 7
- JDK 17（本机 `D:\develop\JDK17`；文档原要求 Java 21，见“已知偏差”）
- Python 3.13+（本机 3.14.6）
- Maven 3.9.9（已放在 `tools/apache-maven-3.9.9`，无需系统 PATH）

换盘或换机后先跑一次体检（只读，不启动服务）：

```powershell
.\tools\doctor.ps1                                  # 人读表格
.\tools\doctor.ps1 -Json -OutFile .\var\delivery\doctor.json
```

检查目录结构、venv、`lark_oapi`/`requests`/`pytest`、JDK、M1 jar、24 个契约哈希、`.env` 必填项、M1 健康、飞书心跳与最近入站消息、Git 状态；required 项失败时退出码 1。迁移步骤见 `docs/06-部署与运维SOP.md` 第 6 节。

`tools\` 下的 `.ps1` 必须存成 UTF-8 with BOM：Windows PowerShell 5.1 会按 ANSI 读无 BOM 脚本，中文注释足以把函数体解析坏（第 7 节有实例）。自启动生成的 `feishu.cmd` 调用 `tools\open-feishu-service.ps1` 而不是直接起 Python，由启动器负责读 `var\feishu-uat\.env`。

桌面快捷方式（换盘后重跑即可，会顺带生成 `var\assets\bandi.ico`）：

```powershell
.\tools\install-desktop-shortcut.ps1
```

### 3.2 跑测试

```powershell
# Java：124 条 JUnit
.\tools\mvn.ps1 -f .\m1\pom.xml -B test

# Python：374 条 pytest
cd .\v2
$env:PYTHONPATH = (Resolve-Path .)
python -m pytest -q
```

### 3.2.1 跑 Agent 评测

```powershell
# 开发自测：Stub M1，20 个 case ×1
cd .\v2
python -m bandi.eval --provider ollama --model qwen3-gpu:latest --trials 1 --m1-mode stub

# Nightly：自起独立 M1，3 trials，pass^3 低于 0.9 退出 1
.\tools\eval-nightly.ps1 -Model qwen3-gpu:latest -Trials 3 -MinPassRate 0.9
```

评测定义与限制见 `docs/14-Agent评测集.md`；当前基线 `qwen3-gpu:latest` 20/20 ×1，真 M1 冒烟 3 case ×3 = 9/9。

### 3.3 启动 M1

```powershell
$env:BANDI_M1_TOKEN = "<set-in-environment>"
java -jar .\m1\target\m1.jar `
  --port 18080 `
  --data .\var\m1 `
  --contracts .\vendor\m1-contract
```

M1 只监听 `127.0.0.1`。默认 `GET /runs` 返回 `404 not_wired`，这是刻意的：不提供会骗人的空列表，调用方必须退回“队列 + 单个 GET /runs/{id}”。

**鉴权是强制项**：M1 启动时要求 `BANDI_M1_TOKEN` 非空，否则拒绝启动；除 `GET /health` 外的接口都要求 `Authorization: Bearer <token>`。V2 从同一环境变量读取并自动附加。本地 Web 使用 `--m1-mode http` 或 `feishu.service` 启动时也要求同一变量。

### 3.4 两级验收

```powershell
python .\v2\verify.py --level all
```

- runtime 4 项：health、完整成功闭环、重复投递只执行一次、审批拒绝零副作用
- policy 5 项：R1 单一状态机、R2 单一 M1 入口、R6 只看 turn_end、回执、touchstone 零密钥

### 3.5 八步交付门禁

```powershell
python .\v2\delivery_gate.py --task .\.handoff\TASK-0001.md --strict-docs
```

退出码：`0` 全过 / `2` 代码判红 / `1` 环境错误。结果写到 `var/delivery/<head12>.json` 与 `var/delivery/latest.json`。

### 3.6 只读控制台

```powershell
python .\console\readonly_console.py --json          # 无窗口，适合脚本
python .\console\readonly_console.py --gui           # tkinter 只读窗口
```

控制台只有 GET 和文件读取，没有写入口；这是对 Tauri 控制台“只读”语义的复刻。

### 3.7 真实飞书 / 真实模型（可选）

先安装锁定依赖：

```powershell
python -m pip install -r .\v2\requirements.txt
```

飞书变量：`FEISHU_APP_ID`、`FEISHU_APP_SECRET`、`FEISHU_DOMAIN`、`FEISHU_ENCRYPT_KEY`、`FEISHU_VERIFICATION_TOKEN`、`FEISHU_RECEIVE_ID_TYPE`、`FEISHU_OPERATOR_ALLOWLIST`。
DeepSeek 变量：`DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL`、`DEEPSEEK_MODEL`、`BANDI_MODEL_MAX_TURNS`、`BANDI_MODEL_TIMEOUT_SEC`、`BANDI_MODEL_MAX_COST_MICRO_USD`。

真实值只放环境变量，不写入仓库。当前代码的离线测试覆盖发送体、长连接回调、DeepSeek 响应解析、工具边界与审批；真实租户/真实模型 E2E 仍需按 `docs/05-环境与凭证清单.md` 提供凭证后执行。

### 3.7.1 飞书文本 Agent 与危险审批

普通文本默认走只读 Agent，`派单:` / `执行:` 默认仍走确定性调度；显式设置 `FEISHU_AGENT_PROVIDER` 并设置 `BANDI_SCHEDULER_AGENT=1` 后，派单调度会改用真实 `AgentWorker`（模型循环 + M1 工具回执 + 审批挂起/恢复）。需要提升权限时，只对当前一条消息使用显式前缀：

- `权限:写 <任务>`：开放 `fs.write/shell.test/http.get`；`shell.test` 默认关闭，只有显式设置 `BANDI_ALLOW_UNSANDBOXED_TESTS=1` 的受信主机才可运行，`http.get` 还需要非空 `BANDI_HTTP_ALLOW` 域名白名单。
- `权限:危险 <任务>`：开放危险工具，每次危险调用都由 M1 审批。
- `权限:写+危险 <任务>`：同时开放写和危险能力；危险权限本身不隐含写权限。

也支持更短的别名：`改:` 等同 `权限:写`，`危险:` 等同 `权限:危险`，`写:` 等同 `权限:写`，`改+危险:` 等同 `权限:写+危险`。本地 Web 对应提供“可写 / 危险（需审批）”开关；危险任务会先进入 `waiting_approval`，必须在右侧运行详情核对 `run_id + approval_id` 后放行，审批不会复用。

写/危险提交人与审批操作人都必须在非空 `FEISHU_OPERATOR_ALLOWLIST` 中。任务、pending 和原 `chat_id` 持久化到 `var/v2/feishu-agent-tasks.db`；审批卡展示真实工具参数，通过、拒绝或过期后结果回到原会话。按钮点击后原审批卡会替换为只读处理结果卡，不再保留可点击按钮；重复点击不重复执行，旧卡不能批准新动作，第二个危险动作会生成新审批。真实飞书按钮回调和卡片渲染仍需测试租户 UAT。

在配置好飞书变量的 PowerShell 中，可直接运行 `.\tools\open-feishu-service.ps1` 后台启动长连接；脚本会检查 M1、选择已安装 `lark-oapi` 的 Python（优先 `v2\.venv`）、写入 `service.pid` 并等待 `feishu long connection starting`/`connected to wss://`。`-CheckOnly` 只检查变量与 Python 依赖，`-Stop` 停止服务。

### 3.8 本机 Ollama 真实 Agent（无飞书 / 无云端 key）

本机已安装 Ollama 时，可以不申请飞书应用、不充值云端模型，先跑真实“模型 → 工具 → 回执”闭环：

```powershell
# 确认 Ollama 已启动，模型已拉取
ollama list

cd D:\WangyiGer\AI员工
$env:PYTHONPATH = "D:\WangyiGer\AI员工\v2"
python -m bandi.local_agent --task "读取 README.md，用一句话说明这个项目是什么。只读，不要修改任何文件。"
```

默认只读（`fs.read/fs.list/git.status`）。需要改文件或跑测试时显式加 `--write`；`shell.test` 仍受 `BANDI_ALLOW_UNSANDBOXED_TESTS=1` 门控，危险工具仍要求 M1 审批。当前本机验证模型为 `qwen3:4b`，支持 OpenAI 兼容 tools 协议。

常用参数：`--model qwen3:4b`、`--base-url http://127.0.0.1:11434/v1`、`--m1-mode stub|http`、`--max-turns 6`。

如需改用 OpenAI 兼容的强模型，显式传 provider 和密钥环境变量：

```powershell
python -m bandi.local_agent `
  --provider openai `
  --api-key-env SENSENOVA_API_KEY `
  --base-url https://token.sensenova.cn/v1 `
  --model sensenova-6.8-flash-lite `
  --task "读取 README.md，用一句话说明这个项目是什么。" --m1-mode http
```

### 3.9 本地 Web 控制台（替代飞书，推荐先跑这个）

不依赖飞书、不需要 App ID/Secret，只在本机启动一个页面：

```powershell
cd D:\WangyiGer\AI员工
$env:PYTHONPATH = "D:\WangyiGer\AI员工\v2"
python -m bandi.local_web --port 18888
```

默认用 stub M1，适合只读/离线演示。要验证“审批跨进程持久化”，先启动真实 M1，再让 Web 连过去：

```powershell
java -jar .\m1\target\m1.jar --port 18080 --data .\var\m1 --contracts .\vendor\m1-contract
python -m bandi.local_web --port 18888 --m1-mode http
```

Web 也可以用强模型启动；任务和“自开发”共用同一个 provider：

```powershell
# 先在当前终端设置 SENSENOVA_API_KEY，不要把密钥写入仓库
python -m bandi.local_web --port 18888 --m1-mode http `
  --provider openai --api-key-env SENSENOVA_API_KEY `
  --base-url https://token.sensenova.cn/v1 --model sensenova-6.8-flash-lite
```

浏览器打开 `http://127.0.0.1:18888`。推荐用 `.\tools\open-local-web.ps1` 启动：它会记录自己启动的 M1 PID，并给 Web 传 `--exit-on-idle 90`；页面每 15 秒发一次 `/api/session/ping`，关闭标签页时还会发 `pagehide` 离开信号，约 5 秒后 Web 自动退出并一并停掉本次启动的 M1；退出时最多等 3 秒让任务收尾，然后强制结束进程释放内存。如果浏览器没有发出离开信号，则 90 秒心跳超时兜底。直接运行 `python -m bandi.local_web` 默认不自动退出，可显式加 `--exit-on-idle 90`；通过 `install-autostart.ps1` 注册的后台常驻服务不受页面关闭影响。

- 输入自然语言任务并提交；
- 任务模式支持“执行任务 / 代码审查 / 自开发”：审查默认只读且不跑测试，先给确定性问题清单；自开发走隔离 worktree，结果页分别展示审查报告或补丁信息；
- 看任务状态、工具调用、模型用量和最终结果；
- 任务历史写入 `var/local_web/tasks.db`，服务重启后仍能查看；
- 默认只读，勾选“允许写文件 / 跑测试”后才开放 `fs.write/shell.test/http.get`；`shell.test` 还需受信主机显式设置 `BANDI_ALLOW_UNSANDBOXED_TESTS=1`；
- 危险工具默认关闭；勾选“危险工具（需审批）”后，详情页会出现“通过/拒绝”，通过后从 `AgentLoop` 挂起点继续执行。
- 危险任务自动使用 M1 tier 2；M1 侧审批记录落 `var/m1/m1.db`，Web/M1 都重启后仍能审批。
- 任务刚创建就把 `run_id` 写入 SQLite；Web 启动时会核对 M1：`waiting_approval` 保留，终态同步，`running/created` 用 `finish(failed)` 收尾，有未回执 attempt 的落 `outcome_unknown`，不会自动重试。
- 详情页对 `queued` / `running` / `waiting_approval` 任务提供“取消任务”：排队任务本地直接取消；运行中任务先让 M1 落 `cancelled`（无未回执工具）或 `outcome_unknown`（已有 issued 工具），再通知 worker 的取消令牌停止后续模型/工具调用；等待审批任务先调用 M1 `cancel` 释放预算，再把本地任务落 `cancelled`。晚到的结果不会覆盖取消终态。
- 终态任务提供“重试任务 / 再跑一次”：用原任务文本、模式和权限新建一条任务，旧记录保留，新记录 `context.retry_of` 指向原任务；危险工具会在新任务里重新进入审批。`outcome_unknown` 不提供一键重试，必须先人工复核可能的副作用。
- 新增生命周期 API：`POST /api/tasks/{id}/cancel`、`POST /api/tasks/{id}/retry`；后者返回 202 和新任务记录，前者返回 200 和取消后的记录。
- `/api/health` 会探测 Ollama 与 M1；依赖掉线时返回 `degraded`，页面健康条显示“模型不可达 / M1 不可达”，不再固定显示在线。
- `/api/health` 同时返回 `feishu_ready` 与 `feishu_age_seconds`：飞书长连接进程每 5 秒刷新 `var/feishu-uat/service.heartbeat`，页面“Feishu”标签显示“已连接 / 心跳超时 / 未启动”。

安全边界：只监听 `127.0.0.1`，没有公网入口、没有登录体系，适合单机开发/验收；本地 Web 会拒绝 `Origin` 不在 loopback 的浏览器写请求（403），但不替代正式登录体系；多人使用应换成正式 Web 控制台或接回飞书。

### 3.10 自查与自开发（隔离 worktree）

小臭屋可以审查自己的仓库，也可以在隔离副本里改代码、跑测试、产出补丁：

```powershell
cd D:\WangyiGer\AI员工
$env:PYTHONPATH = "D:\WangyiGer\AI员工\v2"

# 确定性审查；--no-tests 只做静态检查
python -m bandi.selfdev review --root D:\WangyiGer\AI员工 --json --out .\var\selfdev\review-latest

# 在 git worktree 里自开发；主工作区必须 clean
python -m bandi.selfdev develop `
  --requirement "在 v2/bandi/calc.py 中新增 multiply(a, b) 函数，保持 add 不变" `
  --model qwen3:4b `
  --m1-mode http
```

安全边界：

- 只开放 `fs.read/fs.list/fs.write/git.status`；`shell.test` 受 `BANDI_ALLOW_UNSANDBOXED_TESTS=1` 门控，不开放删除、`shell.exec`、发邮件、删库；
- Agent 只在 `git worktree` 临时副本里写，主工作区不变；
- 不自动 commit / merge / apply；补丁落在 `var/selfdev/runs/<task_id>/changes.patch`，由人审阅后 `git apply`；
- 审查器按固定规则查语法、裸 `except`、`shell=True`、硬编码密钥、绕过 M1 入口、`TODO/FIXME`、diff 空白错误，并可选跑 pytest/Maven；
- 完整说明与人工合入步骤见 `docs/09-自查与自开发.md`。

## 4. 关键设计

### 4.1 状态机

- 9 态：`created / running / waiting_approval / paused / degraded / succeeded / failed / cancelled / outcome_unknown`
- 12 条合法边（文档写“9 条”，但为了让 `degraded`、`outcome_unknown -> cancelled` 和 `running -> cancelled` 可达，必须补 3 条；这是显式修订）
- 1 条显式禁止边：`outcome_unknown -> running`（R4，禁止自动重试）
- 终态：`succeeded / failed / cancelled / outcome_unknown / degraded`

### 4.2 钱

所有金额是整数 micro-USD，JCS 遇到 float 直接抛错：

- `limit = spent + reserved + remaining`
- `reserve` 只能从 remaining 里占
- `charge > reserved` 返回 `409 budget_exceeded`
- 拒绝审批时释放预算，`side_effects = 0`

### 4.3 副作用

- 工具放行先写 `issued`，拿到回执改 `acked`
- `finish` 时仍有 `issued`，run 落 `outcome_unknown`
- `outcome_unknown` 再 `resume` 返回 `409 already_terminal`
- 这是“先记账、后动手”的最小闭环

### 4.4 审批

- 危险工具返回 `202 approval_required`，run 进入 `waiting_approval`
- 拒绝：run `cancelled`，预算释放，副作用 0
- 通过：run 回 `running`，带 `approval_id` 重试，只产生一次 attempt

### 4.5 审计

- 摘要：`sha256(canonical({seq_no,event_type,run_id,payload,prev_digest}))`
- genesis：`"0"*64`
- `GET /runs/{id}/audit` 返回 `ok / events / head / items`
- JCS 键按 UTF-16 code unit 排序，Java/Python 双端独立实现并对拍

## 5. 已知偏差与边界

这些不是“漏做”，是为了在当前机器上可复现而做的显式取舍：

1. **Java 17 替代 Java 21**：本机只有 JDK 17，`pom.xml` 用 `release 17`；Maven 构建与 124 条测试全绿。
2. **12 条合法边替代文档的 9 条**：否则 `degraded`、`outcome_unknown -> cancelled` 与运行中取消不可达。
3. **`GET /runs` 故意 404**：不返回空列表，避免调用方把“没查到”当“没有任务”导致重复执行。
4. **Tauri -> tkinter 只读控制台**：环境没有 Rust 工具链；保留“只读、无写入口”的语义。
5. **飞书真实租户未验收**：`LarkTransport.send_card` 与 `LarkLongConnection` 已接 `lark-oapi 1.9.0`，但当前没有 `FEISHU_APP_ID/SECRET`、测试群和审批人；缺依赖/凭据仍抛 `NotWiredError`，本地用 `FakeTransport` 跑闭环。
6. **DeepSeek 真实调用未验收**：`DeepSeekProvider`（OpenAI 兼容 `/chat/completions`）、受控 `ToolExecutor`、`AgentLoop` 已实现；当前 DeepSeek key 余额不足，测试仍用注入的 `http_post`/fake provider。OpenAI 兼容路径已用商汤 `sensenova-6.8-flash-lite` 在自开发任务中真实验证。
7. **默认 `BANDI_M1_MODE=stub`**：测试不会误连真控制面；本地 Web 已用 `--m1-mode http` 对 `m1.jar` 跑通审批与跨进程重启，但生产部署仍需显式切换并做服务化。
8. **`mail.send` / `db.drop` 只做受控 stub**：v1 保留 M1 审批链与审计，但不接真实邮件/数据库凭据。

## 6. 验收基线

| 项 | 结果 |
|---|---|
| Java JUnit | 124 tests, 0 failures, 0 errors |
| Python pytest | 374 passed（当前工作区，含本机 Web/Ollama、飞书 Agent 危险审批链与卡片回写、真实 M1 HTTP、审批恢复、任务取消/重试、强杀恢复、自查与自开发测试、调度器真实 Agent 挂起/恢复、页面关闭自动退出、备份排除规则、M1 停止权与本地 Web 停机门、审批改参、run 级能力声明、能力根真实路径包含判断、不可信输入外发闸、最小 GenAI trace、日/月/agent 预算硬闸、双人审批、渐进授权、20 任务 Agent 评测集、飞书启动器根目录/M1 端口、飞书陈旧 PID 快速判定、飞书依赖探测、自启动 Auto 权限自适应、飞书启动器后端选择、启动器端口/根目录参数、一键发布打包 + 发布清单/说明自动生成 + 证据产物绑定校验、自启动后端选择、本地模型后端选择、启动器就绪门、发布工具自检、候选包 M1 jar 解析、本地 Web 就绪探针、飞书 UAT 预检与 allow-dot 边界、PowerShell 脚本 BOM 与 Python 解析探针守门） |
| 契约 golden | 14 fixtures 双端逐字节一致 |
| runtime 验收 | 4/4 |
| policy 验收 | 见 `var/verify/verify-*.json` 与门禁记录 |
| 交付门禁 | 见 `var/delivery/latest.json` |

## 7. 文档

- [项目分析与还原说明](docs/01-项目分析与还原说明.md)
- [架构与契约](docs/02-架构与契约.md)
- [交付门禁](docs/03-交付门禁.md)
- [生产化记录](docs/04-生产化记录.md)
- [环境与凭证清单](docs/05-环境与凭证清单.md)
- [部署与运维 SOP](docs/06-部署与运维SOP.md)
- [验收记录](docs/07-验收记录.md)
- [GitHub 参考项目对照](docs/08-GitHub参考项目对照.md)
- [自查与自开发](docs/09-自查与自开发.md)
- [发布与 UAT 交接](docs/10-发布与UAT交接.md)
- [代码审查报告](docs/11-代码审查报告-2026-12-08.md)
- [能力声明与证据分级](docs/12-能力声明与证据分级.md)
- [互联网实践参考](docs/13-互联网实践参考.md)
- [回滚手册](docs/ROLLBACK.md)


