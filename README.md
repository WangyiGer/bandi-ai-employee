# 小臭屋 · AI 员工经营系统

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Java 17](https://img.shields.io/badge/Java-17-ED8B00?logo=openjdk&logoColor=white)](https://openjdk.org/)
[![Python 3.13+](https://img.shields.io/badge/Python-3.13%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PowerShell 7+](https://img.shields.io/badge/PowerShell-7%2B-5391FE?logo=powershell&logoColor=white)](https://github.com/PowerShell/PowerShell)
[![Tests](https://img.shields.io/badge/Tests-JUnit%20%2B%20pytest-brightgreen)](./v2/tests)

一个可运行、可验证的 AI 员工经营系统参考实现：Java 17 M1 控制面负责单 run 状态机、预算与副作用账本、审批和审计链；Python V2 编排层负责派单队列、治理闸、Worker 池、飞书接入与交付门禁。默认完全本地运行，不依赖云模型、飞书凭据或外部数据库。

> 本项目为独立工程实现，基于公开业务需求整理，不代表任何第三方官方产品。

## 核心能力

- **单一状态真相**：9 态 run、12 条合法转移、终态与禁止自动重试（`outcome_unknown → running` 被明确禁止）。
- **钱与副作用先记账**：整数 micro-USD 预算，支持 `reserve / charge / release`；`issued / acked` 副作用账本保证“先记账、后动手”。
- **危险动作必须过人**：PEP ToolPolicy、审批挂起 `waiting_approval`、拒绝后零副作用、审批通过只产生一次 attempt。
- **跨 run 编排**：派单队列、治理闸、Worker 池、飞书卡片与交付门禁放在 V2，不塞进单 run 状态机。
- **自开发隔离**：确定性审查器 + git worktree 隔离开发 + 人工审补丁，不自动修改主工作区。
- **本地优先**：支持 stub M1、本地 Ollama、本地 Web 控制台；飞书与云端模型为可选增强。

## 系统架构

```text
飞书消息 / 本地 Web 控制台 / CLI
                │
                ▼
┌──────────────────────────────────────────────┐
│ V2 编排层（Python）                          │
│ 派单 · 治理 · Scheduler · AgentWorker        │
│ 交付门禁 · 评测 · 只读控制台                  │
└──────────────────┬───────────────────────────┘
                   │ HTTP + Bearer Token
                   ▼
┌──────────────────────────────────────────────┐
│ M1 控制面（Java 17 + SQLite）                │
│ 9 态 run 状态机 · 预算账本 · 审批 · 审计链     │
└──────────────────────────────────────────────┘
```

M1 只监听 `127.0.0.1`，启动时强制要求非空 `BANDI_M1_TOKEN`；除 `GET /health` 外所有接口都需要 `Authorization: Bearer <token>`。

## 技术栈

| 层 | 技术 |
| --- | --- |
| M1 控制面 | Java 17、JDK HttpServer、Jackson、SQLite、JUnit 5 |
| V2 编排层 | Python 3.13+、pytest、标准库 HTTP/SQLite |
| 本地控制台 | tkinter 只读控制台、本地 Web（loopback） |
| 运行时脚本 | PowerShell 7、Maven Wrapper/脚本 |
| 可选集成 | 飞书长连接（`lark-oapi`）、Ollama / OpenAI 兼容接口 |

## 目录结构

```text
bandi-ai-employee/
├── m1/                        # Java M1 控制面（JDK HttpServer + Jackson + SQLite）
├── v2/                        # Python V2 编排层
│   ├── bandi/                 # jcs / contract / m1client / dispatch / governance / worker / scheduler
│   ├── tests/                 # pytest 测试套件
│   ├── delivery_gate.py       # 八步交付门禁
│   └── verify.py              # 两级验收（runtime + policy）
├── console/readonly_console.py# 只读控制台（tkinter，可 --json）
├── vendor/m1-contract/        # 冻结契约 + golden fixtures + FREEZE.sha256
├── tools/                     # 运行脚本、体检脚本、Maven 本地发行版
├── docs/                      # 分析、架构、门禁、部署与验收文档
├── .handoff/                  # TASK / RESULT 回执
├── pytest.ini
└── README.md
```

## 环境要求

- Windows 10/11 + PowerShell 7（`pwsh`）
- JDK 17+（`m1/pom.xml` 使用 `release 17`）
- Python 3.13+（已在 Python 3.14 环境验证）
- Maven 3.9+；仓库 `tools/` 内提供本地 Maven 与 `tools/mvn.ps1` 包装脚本，无需系统 PATH
- 可选：Ollama（本地模型）、飞书应用凭据、OpenAI 兼容模型 Key

换机或换盘后先运行只读体检：

```powershell
.\tools\doctor.ps1
```

## 快速开始

```powershell
git clone https://github.com/WangyiGer/bandi-ai-employee.git
cd bandi-ai-employee

# 1. 只读体检（目录、依赖、JDK、jar、契约、Git 状态）
.\tools\doctor.ps1

# 2. Java M1 测试
.\tools\mvn.ps1 -f .\m1\pom.xml -B test

# 3. Python V2 测试
cd .\v2
$env:PYTHONPATH = (Resolve-Path .)
python -m pytest -q
```

### 启动 M1 控制面

```powershell
# 构建 M1 jar
.\tools\mvn.ps1 -f .\m1\pom.xml -B package -DskipTests

# 启动（必须设置非空 token）
$env:BANDI_M1_TOKEN = "<set-in-environment>"
java -jar .\m1\target\m1.jar `
  --port 18080 `
  --data .\var\m1 `
  --contracts .\vendor\m1-contract
```

默认 `GET /runs` 返回 `404 not_wired`，这是刻意设计：不提供会骗人的空列表，调用方通过队列与 `GET /runs/{id}` 查询单个 run。

### 启动本地 Web 控制台

```powershell
cd bandi-ai-employee
$env:PYTHONPATH = "$PWD\v2"
python -m bandi.local_web --port 18888
```

浏览器打开 <http://127.0.0.1:18888>。默认使用 stub M1，适合只读/离线演示；连接真实 M1 时追加 `--m1-mode http`。推荐使用 ` .\tools\open-local-web.ps1` 启动，脚本会负责 M1 进程回收与空闲退出。

### 只读控制台

```powershell
python .\console\readonly_console.py --json   # 无窗口，适合脚本
python .\console\readonly_console.py --gui    # tkinter 只读窗口
```

控制台只有 GET 与文件读取，没有写入口。

## 测试与验收

```powershell
# 两级验收（runtime + policy）
python .\v2\verify.py --level all

# 八步交付门禁
python .\v2\delivery_gate.py --task .\.handoff\TASK-0001.md --strict-docs
```

- **Java 测试**：`.\tools\mvn.ps1 -f .\m1\pom.xml -B test`
- **Python 测试**：进入 `v2` 后运行 `python -m pytest -q`
- **契约对拍**：`vendor/m1-contract/` 提供冻结契约、14 个 golden fixtures 与 `FREEZE.sha256`
- **Agent 评测**：`python -m bandi.eval` 或 `.\tools\eval-nightly.ps1`，说明见 [`docs/14-Agent评测集.md`](docs/14-Agent评测集.md)
- **交付门禁**：`delivery_gate.py` 退出码 `0` 全过 / `2` 代码判红 / `1` 环境错误，结果落 `var/delivery/`

## 可选集成

### 本机 Ollama 真实 Agent（无飞书、无云端 Key）

```powershell
cd bandi-ai-employee
$env:PYTHONPATH = "$PWD\v2"
python -m bandi.local_agent --task "读取 README.md，用一句话说明这个项目是什么。只读，不要修改任何文件。"
```

默认只读（`fs.read/fs.list/git.status`）；需要写文件或跑测试时显式加 `--write`，`shell.test` 受 `BANDI_ALLOW_UNSANDBOXED_TESTS=1` 门控，危险工具仍要求 M1 审批。

### 飞书与 OpenAI 兼容模型（可选）

安装可选依赖（`v2/requirements.txt`）后，通过环境变量提供：

- 飞书：`FEISHU_APP_ID`、`FEISHU_APP_SECRET`、`FEISHU_DOMAIN`、`FEISHU_ENCRYPT_KEY`、`FEISHU_VERIFICATION_TOKEN`、`FEISHU_RECEIVE_ID_TYPE`、`FEISHU_OPERATOR_ALLOWLIST`
- 模型：`DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL`、`DEEPSEEK_MODEL`、`BANDI_MODEL_MAX_TURNS`、`BANDI_MODEL_TIMEOUT_SEC`、`BANDI_MODEL_MAX_COST_MICRO_USD`

真实值只放环境变量，不写入仓库；环境与凭据清单见 [`docs/05-环境与凭证清单.md`](docs/05-环境与凭证清单.md)。

## 安全边界

- M1 只监听 `127.0.0.1`，所有非健康检查接口强制 Bearer Token。
- 危险工具默认关闭；需要时在任务中显式授权，并在详情页核对 `run_id + approval_id` 后人工审批。
- 本地 Web 无登录体系，仅适合单机开发/验收，不应暴露到公网。
- 默认 `BANDI_M1_MODE=stub`，测试不会误连真实控制面。
- 审查器与自开发只开放受控工具；Agent 只在临时 `git worktree` 写代码，不自动 commit/merge/apply。

## 已知边界

- 以 Java 17 替代原文档的 Java 21，`pom.xml` 使用 `release 17`。
- 状态机新增 3 条显式合法边，使 `degraded`、运行中取消与 `outcome_unknown → cancelled` 可达（共 12 条）。
- `GET /runs` 故意返回 `404 not_wired`，避免把“没查到”误当“没有任务”。
- 只读控制台使用 tkinter 复刻 Tauri 的只读语义。
- 真实飞书租户、真实 DeepSeek 调用需自备凭据后按文档验收；`mail.send` / `db.drop` 只保留受控 stub。

## 文档

- [项目分析与还原说明](docs/01-项目分析与还原说明.md)
- [架构与契约](docs/02-架构与契约.md)
- [交付门禁](docs/03-交付门禁.md)
- [生产化记录](docs/04-生产化记录.md)
- [环境与凭证清单](docs/05-环境与凭证清单.md)
- [部署与运维 SOP](docs/06-部署与运维SOP.md)
- [验收记录](docs/07-验收记录.md)
- [自查与自开发](docs/09-自查与自开发.md)
- [Agent 评测集](docs/14-Agent评测集.md)
- [回滚手册](docs/ROLLBACK.md)

## 贡献

欢迎通过 Issue 反馈问题或提交 Pull Request。提交前请运行 Java 测试、Python pytest 与 `verify.py --level all`（或说明本机无法运行的部分），并在 PR 中写明改动范围与验证结果；请勿提交任何凭据或本机私有路径。

## License

本项目采用 [MIT License](./LICENSE)，Copyright (c) 2026 WangyiGer。
