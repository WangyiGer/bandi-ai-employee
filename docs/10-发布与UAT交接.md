# 10 · 发布与真实飞书 UAT 交接

> 工程署名：WangyiGer
> 当前是 `v1.0.0-rc.32` 代码级候选，不是正式生产发布；没有真实 UAT 签字前不得打 `v1.0.0` tag。
> 2026-12-13 在 RC.30 上完成发布清单自动化，RC.31 收口，RC.32 把发布说明生成与证据产物绑定打包进候选：`build-result.json` + verify/smoke/rollback `-OutFile` + `finalize-release.ps1` 生成 `release.json`；RC.32 候选包 16,896,911 字节、SHA-256 `DFD7343F0306DB4FEB07B8E7227B7AA2C345837E62B0A53D1B1CBD19C8C8A608`。Python 363 / Maven 124；`var/releases/bandi-v1.0.0-rc.32.zip` 是当前代码的候选包。

## 1. 当前可交付物

| 产物 | 路径 | 说明 |
|---|---|---|
| 候选包 | `var/releases/bandi-v1.0.0-rc.32.zip` | 最新 RC；字节数与 SHA-256 见 `var/releases/v1.0.0-rc.32/release.json` |
| M1 jar | `var/releases/v1.0.0-rc.32/m1.jar` | JDK 17；SHA-256 见 `release.json` |
| 源码包 | `var/releases/v1.0.0-rc.32/bandi-src.zip` | 源码归档；SHA-256 见 `release.json` |
| 候选清单 | `var/releases/v1.0.0-rc.32/release.json` | `production_release=false` |
| 验收记录 | `docs/07-验收记录.md` | 363 pytest / 124 Maven / 门禁 8/8 / 发布清单自动生成 + 能力根真实路径包含判断 + 飞书启动器根目录/M1 端口 + 飞书陈旧 PID 快速判定 + 飞书依赖探测修复 + 自启动 Auto 权限自适应 + 飞书启动器后端选择 + 启动器端口/根目录参数 + 一键发布打包 + 自启动后端选择 + 模型后端选择 + 启动器就绪门 + 发布工具自检 + M1 jar 解析 + 就绪探针 + 飞书预检 + 通知一致性修正 + P0/P1 + 双审 + 渐进授权 + Agent 评测集 |

候选包代码 HEAD 与构建证据以 `release.json` 为准；`tools/verify-release.ps1` 对候选包做解包、源码校验和 jar 健康检查。`tools/smoke-release.ps1` 进一步从候选 zip 解包，独立端口启动 M1 + 本地 Web，跑一条 `qwen3-gpu:latest` 只读任务，再用 `/api/session/leave` 验证页面关闭后 Web 与本次启动的 M1 都退出。

RC.32 内容：把发布说明生成与证据绑定打包进候选。`finalize-release.ps1` 在生成 `release.json` 前逐件校验 `m1.jar`、`bandi-src.zip`、候选包的字节数与 SHA-256，并要求 verify/smoke/rollback 指向同一候选包、源码包 SHA 与 verify 一致；随后自动写 `RELEASE-NOTES.md`。本版用 RC.32 五份证据自举，验证自动说明与清单一致。保留 RC.31 的短/长 HEAD 前缀比较、强制重打包替换旧 zip、门禁日志落盘、能力根真实路径判断和取消等待窗口。Python 363、Maven 124、门禁 8/8。

RC.31 内容：在 RC.30 基础上自动化发布清单。`build-release.ps1` 默认写 `build-result.json`；verify/smoke/rollback 支持 `-OutFile`；`finalize-release.ps1` 读五份证据，校验 HEAD/version，生成 artifacts、verification、blockers、evidence 和 `production_release=false`。用 RC.30 证据实测生成清单，三项产物字节与 SHA-256 与人工清单一致。Python 363 / 106.06s、Maven 124、门禁 8/8 / 131.2s、smoke 109.4s、回滚 47 events；候选包 16,893,624 字节 SHA-256 `8B7C113414EB551F33BA2BBD5B58759499918A0EAC084E20A5CA123A45BD9054`，源码包 518,275 字节 SHA-256 `5A24FE628CBD605A2BC2E2421D88C8B115DEABACE9A99A093BB145CC162AB309`；取消用例等待窗口放宽到 30s。保留 RC.30 能力根真实路径判断及更早基线。

RC.30 内容：在 RC.29 基础上修能力根静态绕过并加固门禁。`RunCapabilities` 用 `toRealPath()` 解析根和目标；目标不存在时递归解析最近已存在祖先，再把不存在的尾部拼回；无法解析则 fail closed。Windows junction 指向根外时 `fs.read` 被 403。`CapabilitiesTest` 新增 junction 用例，Maven 124、Python 363。`delivery_gate.py` 把 pytest 输出写入 `var/delivery/pytest.log`，并记录临时目录不能放在仓库 `var/` 下的边界。门禁 8/8、120s；保留 RC.29 飞书启动器 Root/M1Port 及更早基线。

RC.29 内容：在 RC.28 基础上让 `tools/open-feishu-service.ps1` 支持 `-Root`、`-M1Port`，默认仓库根和 18080；`v2`、日志、pid、`.env`、M1 健康检查、M1 启动参数、`BANDI_M1_URL` 都使用参数。`-CheckOnly` 输出 M1 基地址。用 18094 实测 `-CheckOnly` 退出 0 并显示该地址。保留 RC.28 陈旧 pid 快速判定、RC.27 find_spec 及更早基线。Python 363、Maven 123、门禁 8/8。

RC.28 内容：在 RC.27 基础上让 `open-feishu-service.ps1` 的 `Get-ServiceProcess` 先用廉价 `Get-Process -Id` 判断 pid 是否存在，陈旧 `service.pid` 不再触发 CIM 查询；进程存在时仍用 `Win32_Process` 命令行确认服务身份。当前陈旧 pid 13756 下 `-CheckOnly` 观测约 8.2s，退出 0。保留 RC.27 find_spec、RC.26 自启动 Auto、RC.25 飞书后端选择及更早基线。Python 363、Maven 123、门禁 8/8。

RC.27 内容：在 RC.26 基础上把 `open-feishu-service.ps1` 的 `Test-LarkPython` 从导入 `lark_oapi` 改为 `importlib.util.find_spec`，只探测包存在，避免 `-CheckOnly` 触发导入副作用；`preflight.py` 原本已是同一口径。用占位 App 凭据实测 `-CheckOnly` 退出 0。保留 RC.26 自启动 Auto、RC.25 飞书后端选择、RC.24 启动器端口/根目录参数及更早基线。Python 363、Maven 123、门禁 8/8。

RC.26 内容：在 RC.25 基础上把 `install-autostart.ps1` 的 `-Mode` 默认改为 `Auto`：检测到管理员权限选 Task，否则选 Startup；`Status` 增加 `mode_requested`。当前非管理员环境实测 Auto 生成 M1/LocalWeb/Feishu 三个 VBS、未注册计划任务；显式 `-Mode Task` 退出 1 并提示改用 Startup。保留 RC.25 飞书启动器后端选择、RC.24 启动器端口/根目录参数及更早基线。Python 363、Maven 123、门禁 8/8。

RC.25 内容：在 RC.24 基础上让 `tools/open-feishu-service.ps1` 支持 `-Backend sensenova|ollama`、`-Model`、`-BaseUrl`，在读取 `.env` 前写入 `FEISHU_AGENT_PROVIDER`、`FEISHU_AGENT_MODEL`、`FEISHU_AGENT_BASE_URL`；`install-autostart.ps1` 的 `feishu.cmd` 写入同一组值，Sensetime 额外写 `FEISHU_AGENT_API_KEY_ENV=SENSENOVA_API_KEY`。用占位 App 凭据验证 `-CheckOnly` 退出 0；隔离 Root 检查 Ollama 与 Sensetime 两种 `feishu.cmd`。保留 RC.24 启动器端口/根目录参数及更早基线。Python 363、Maven 123、门禁 8/8。

RC.24 内容：在 RC.23 基础上给 `tools/open-local-web.ps1` 增加 `-Root`、`-M1Port`、`-WebPort`，默认行为不变；启动前检查 Web/M1 端口占用，冲突时给出 PID 并拒绝启动。用 18094/18894 实测启动、`ready=true` 与 `/api/session/leave` 退出，冲突 Web 端口会在拉起 M1 前失败。保留 RC.23 发布打包脚本、RC.22 自启动后端选择、RC.21 启动器后端选择及更早基线。Python 363、Maven 123、门禁 8/8。

RC.23 内容：在 RC.22 基础上新增 `tools/build-release.ps1`，只允许当前 HEAD 和干净工作区，按 tracked 文件字节复制打包并输出 artifacts JSON；默认复用最新 RC 的 `m1.jar`，拒绝非 HEAD/脏工作区。隔离 OutDir 试运行 213 个 tracked 文件，正式 RC.23 也由该脚本生成。保留 RC.22 自启动后端选择、RC.21 启动器后端选择、RC.20 就绪门、RC.19 发布工具自检、RC.18 jar 解析、RC.17 就绪探针、RC.16 飞书预检与 RC.15 通知一致性修正。Python 363、Maven 123、门禁 8/8。

RC.22 内容：在 RC.21 基础上让 `install-autostart.ps1` 支持 `-Backend sensenova|ollama`、`-Model`、`-BaseUrl`，生成的 `web.cmd` 与 `Status` 使用对应参数；Ollama 包装不依赖 Sensetime Key。隔离 Root 实测 `web.cmd` 为 provider=ollama、模型 qwen3-gpu:latest、无 api-key-env，Install/Status/Uninstall 通过。保留 RC.21 启动器后端选择、RC.20 就绪门、RC.19 发布工具自检、RC.18 jar 解析、RC.17 就绪探针、RC.16 飞书预检与 RC.15 通知一致性修正。Python 363、Maven 123、门禁 8/8。

RC.21 内容：在 RC.20 基础上让 `open-local-web.ps1` 支持 `-Backend sensenova|ollama`、`-Model` 与 `-BaseUrl`；Sensetime 缺 Key 时启动前报错，Ollama 默认 `qwen3-gpu:latest` 且不需要 Key。实测 Ollama 后端启动 M1 与 Web 后 `/api/ready` 返回 ready=true、model_ready=true、m1_ready=true。保留 RC.20 的浏览器就绪门、RC.19 发布工具自检、RC.18 jar 解析、RC.17 就绪探针、RC.16 飞书预检与 RC.15 通知一致性修正。Python 363、Maven 123、门禁 8/8。

RC.20 内容：在 RC.19 基础上让 `open-local-web.ps1` 在打开浏览器前轮询 `/api/ready`，不再只看 `/api/health`；已在运行的 Web 给 10 秒预热宽限，仍不就绪则输出 reasons 并失败，新启动 Web 等 30 秒 ready。用 mock HTTP 验证 ready 分支退出 0、not_ready 503 reasons=model 分支退出 1 且不启动 M1/Web。保留 RC.19 发布工具自检、RC.18 jar 解析、RC.17 就绪探针、RC.16 飞书预检与 RC.15 通知一致性修正。Python 363、Maven 123、门禁 8/8。

RC.19 内容：在 RC.18 基础上加固发布工具：`verify-release.ps1` 优先使用 `v2\.venv` 的 Python，支持 `-Python`，并把源码包解压到候选包根 `src` 后断言 `resolve-m1-jar.ps1` 解析到包根 `m1.jar`；`rollback-drill.ps1` 默认自动取 `var/releases` 中 rc 编号最大的两个候选包，不再写死 RC.14/RC.13。实测 RC.18 验证 `package_jar` 正确、回滚演练自动选 RC.18→RC.17 且 47 条审计事件一致。保留 RC.18 的 jar 解析、RC.17 就绪探针、RC.16 飞书预检与 RC.15 通知一致性修正。Python 363、Maven 123、门禁 8/8。

RC.18 内容：在 RC.17 基础上新增 `tools/resolve-m1-jar.ps1`，修复 `open-local-web.ps1`、`open-feishu-service.ps1` 和 `install-autostart.ps1` 在候选包源码根找不到包根 `m1.jar`、或回退旧 RC 的问题；查找顺序为 BANDI_M1_JAR → 当前/上级 m1.jar → m1\target → var\releases 最新 rc。保留 RC.17 的就绪探针、RC.16 的飞书 UAT 预检与 RC.15 的通知一致性修正。Python 363、Maven 123、门禁 8/8。

RC.17 内容：在 RC.16 基础上新增 `LocalTaskService.ready()` 与 `GET /api/ready`：检查 model_ready、m1_ready 与 halted，正常返回 200 ready，依赖不可用/人工停机返回 503 not_ready，并给出 reasons；`/api/health` 保持 200 仅用于诊断。新增 2 条测试。保留 RC.16 的飞书 UAT 预检、RC.15 的通知一致性修正、.env 启动脚本与 jar 优先级。Python 363、Maven 123、门禁 8/8。

RC.16 内容：在 RC.15 基础上新增 `v2/bandi/feishu/preflight.py` 与 9 条测试，支持离线检查 .env、App ID/Secret、审批人 open_id、provider key、lark-oapi，以及 `--online` 调 tenant_access_token / bot info、`--require-m1` 校验 M1 health 与 Bearer token；不打印 secret/token。保留 RC.15 的通知一致性修正、.env 启动脚本与 jar 优先级。Python 361、Maven 123、门禁 8/8。

RC.15 内容：在 RC.14 基础上修复通知路径审批卡漏发（更新后的记录直接交给通知，避免二次读库读到旧 running 状态），并让 open-feishu-service.ps1 支持 .env 读取与正确的 jar 优先级；保留 RC.14 启动项编码修正、RC.13 golden 隔离、RC.11 评测集、RC.10 渐进授权、RC.9 双审、RC.8 成本硬闸与 RC.7 P0 四项。Python 352、Maven 123、门禁 8/8；verify-release 与 qwen3-gpu 冒烟通过。

RC.5 内容：在 RC.4 安全加固基础上，强制 M1 Bearer token、调度器真实 AgentWorker、审批恢复、事件去重单实例锁、预算一致性、`fs.read` 分页、`http.get` 域名白名单与禁重定向、本地 Web 页面关闭自动退出（5 秒 pagehide + 90 秒心跳兜底，退出最多等 3 秒后强制结束），并修复中文 Windows 下 `taskkill` 本地化输出导致的解码异常。备份脚本新增排除规则，跳过 Chrome 配置、发布包、验收临时目录和 `autostart` token，避免只读 DB 或无关大文件拖垮备份。Java 89、Python 331、八步门禁 8/8；runtime 4/4、policy 5/5。

RC.4 内容：在 RC.3 的运行中取消基础上，新增 M1 可选 Bearer 鉴权、V2 客户端自动附加 token、本地 Web 跨站写请求 Origin 防护，以及 rc.4 jar 优先的自启动/启动脚本回退。Java 89、Python 309、八步门禁 8/8；真实 M1 token 冒烟和跨站 403 回归已通过。

## 2. 启动前必须提供

以下三项缺一不可，未提供时只能做本机只读/审批演练，不能做真实飞书 UAT：

1. `FEISHU_APP_ID`
2. `FEISHU_APP_SECRET`
3. 测试群（机器人入群后，chat_id 由消息事件自动带出）
4. 审批人 `open_id`（写入 `FEISHU_OPERATOR_ALLOWLIST`）

另需一个可用的强模型 key，当前验证通过的是：

- `SENSENOVA_API_KEY`
- endpoint：`https://token.sensenova.cn/v1`
- model：`sensenova-6.8-flash-lite`

密钥只放环境变量，不写进仓库、不打印、不写日志。

## 3. 启动

在候选包解压后的源码根目录执行。先启动 M1：

```powershell
java -jar .\m1.jar --port 18080 --data .\var\m1 --contracts .\vendor\m1-contract
```

另开终端启动 Web：

```powershell
$env:BANDI_M1_URL = "http://127.0.0.1:18080"
$env:BANDI_M1_MODE = "http"
# 可选：M1 与 Web 必须使用同一个值；未设置则不启用鉴权
$env:BANDI_M1_TOKEN = "<set-in-environment>"
$env:SENSENOVA_API_KEY = "<set-in-environment>"
$env:FEISHU_APP_ID = "<test-app-id>"
$env:FEISHU_APP_SECRET = "<test-app-secret>"
$env:FEISHU_OPERATOR_ALLOWLIST = "<approver-open-id>"

cd .\v2
python -m bandi.local_web --port 18888 --provider openai `
  --api-key-env SENSENOVA_API_KEY `
  --model sensenova-6.8-flash-lite `
  --base-url https://token.sensenova.cn/v1 `
  --m1-mode http --max-turns 12
```

只允许监听 `127.0.0.1`；不要暴露到公网。

健康检查：

```powershell
Invoke-RestMethod http://127.0.0.1:18888/api/health
```

预期：`status=ok`、`model_ready=true`、`m1_ready=true`、`provider=openai`；飞书服务在线时另有 `feishu_ready=true` 和小于 30 的 `feishu_age_seconds`。

任务生命周期（当前工作区）：

```powershell
# 取消排队中、运行中或等待审批的任务
Invoke-RestMethod -Method Post -ContentType application/json -Body '{}' `
  http://127.0.0.1:18888/api/tasks/<task-id>/cancel

# 用原参数创建新任务，返回 202 和新 task-id
Invoke-RestMethod -Method Post -ContentType application/json -Body '{}' `
  http://127.0.0.1:18888/api/tasks/<task-id>/retry
```

取消 `waiting_approval` 会先调用 M1 `cancel` 释放预算，再落本地 `cancelled`。取消 `running` 会先置协作取消令牌，M1 无未回执工具时落 `cancelled` 并释放预算；已有 `issued` 工具时落 `outcome_unknown` 且不释放预算，必须人工复核副作用。晚到的 worker 结果不会覆盖取消终态。

### 3.1 候选包一键预检

不改业务数据、只做临时目录验证：

```powershell
.\tools\verify-release.ps1 -PackageZip .\var\releases\bandi-v1.0.0-rc.5.zip -Port 18089
```

成功输出 `ok=true`、`contract_validate=ok`、`m1_status=ok`；脚本会检查端口、解包、执行 `bandi.ops validate`、启动 jar 做健康检查并在 finally 中清理临时目录和进程。

### 3.2 飞书服务（文本 Agent + 危险审批，当前工作区）

普通文本走只读 Agent，`派单:` / `执行:` 保留原确定性调度路径。当前工作区新增单任务权限前缀：`权限:写 <任务>`、`权限:危险 <任务>`、`权限:写+危险 <任务>`；危险权限不隐含写权限，提升权限不跨消息继承。快捷别名 `改:` / `写:` / `危险:` / `改+危险:` 与对应权限前缀等价。写/危险提交人与审批操作人都必须在非空 `FEISHU_OPERATOR_ALLOWLIST` 中。

Agent 任务和 pending 持久化到 `var/v2/feishu-agent-tasks.db`。危险调用会发送带真实参数的新审批卡；通过、拒绝或过期后结果回到原 chat，第二个危险动作必须重新审批。危险审批能力已包含在 RC.4 源码包中；RC.2 历史包不包含：

```powershell
$env:BANDI_M1_URL = "http://127.0.0.1:18080"
$env:FEISHU_APP_ID = "<test-app-id>"
$env:FEISHU_APP_SECRET = "<test-app-secret>"
$env:FEISHU_OPERATOR_ALLOWLIST = "<test-open-id>"
$env:FEISHU_AGENT_PROVIDER = "openai"
$env:FEISHU_AGENT_MODEL = "sensenova-6.8-flash-lite"
$env:FEISHU_AGENT_BASE_URL = "https://token.sensenova.cn/v1"
$env:FEISHU_AGENT_API_KEY_ENV = "SENSENOVA_API_KEY"
$env:SENSENOVA_API_KEY = "<set-in-environment>"

cd .\v2
python -m bandi.feishu.service
```

也可以回到项目根目录运行 `.\tools\open-feishu-service.ps1`：脚本会检查必需环境变量、选择已安装 `lark-oapi` 的 Python（优先 `v2\.venv`）和 M1，后台启动服务并把 PID/日志写到 `var\feishu-uat\`；`-CheckOnly` 只检查配置与 Python 依赖，`-Stop` 停止服务。

启动前建议先做预检（在 `v2` 目录）：

```powershell
cd .\v2
python -m bandi.feishu.preflight --env-file ..\var\feishu-uat\.env
# 凭据填好后，联网验证 App 凭据、bot 与 M1：
python -m bandi.feishu.preflight --env-file ..\var\feishu-uat\.env --online --require-m1
```

离线模式检查 `.env`、`FEISHU_APP_ID`/`FEISHU_APP_SECRET`、`FEISHU_OPERATOR_ALLOWLIST` 的 `ou_` 格式、provider key 与 `lark-oapi`；`--online` 只调用 tenant_access_token、bot info 和聊天列表，不发业务消息；`--require-m1` 把 M1 health 和 Bearer token 作为必检项。失败项以 `[FAIL]` 输出并返回退出码 1；`--json`/`--report` 可写机器可读结果。密钥和 token 不会打印。

验收标准：单聊发“你的能力有哪些”，先收到“🤖 已接活”，再收到带回答内容的“✅ 已完成”卡片；M1 日志有对应 run。发送 `权限:危险 删除专用测试文件` 时，应先看到带真实 `fs.delete` 参数的审批卡，通过或拒绝后原卡应替换为无按钮的处理结果卡，并收到对应结果卡；旧卡或过期卡应显示“已过期/已处理”。代码与离线测试已覆盖该链路，真实按钮回调仍需以下 UAT 验证。

## 4. 真实 UAT 用例

按顺序执行，每单记录任务 id、M1 run id、最终状态和证据路径。

### U1 文本任务 → 确认卡 → run → 结果卡

1. 在测试群 @ 机器人，发一条只读任务，例如“读取 README.md 第一段并总结”。
2. 确认卡片应展示任务、模式、权限和预算。
3. 点击确认后，M1 创建 run，Web 轮询到 `succeeded`。
4. 结果卡应回到同一群，包含摘要与 run id。

通过标准：任务 `succeeded`；`/api/tasks/{id}` 可查；M1 `/runs/{run_id}` 可查；结果卡可见。

### U2 危险工具审批通过

1. 发一条明确要求删除测试文件的任务。
2. 任务进入 `waiting_approval`，审批卡展示真实 `fs.delete` 参数。
3. 审批人点击通过。
4. 删除只执行一次，任务 `succeeded`，后续 `fs.list` 不携带旧审批。

通过标准：文件已删除；M1 审计含 approval 事件；无 `approval_tool_mismatch`。

### U3 审批拒绝

1. 重新创建测试文件并发起 `fs.delete`。
2. 审批人拒绝。
3. 任务应为 `cancelled`，文件保留。

通过标准：错误明确为审批拒绝；危险工具未执行；M1 run 为 `cancelled`。

### U4 审批超时

1. 用独立 M1 实例设置 `BANDI_APPROVAL_TTL_SECONDS=2`。
2. 发起危险任务但不审批。
3. TTL 后调用 approve 或等待收尾。

通过标准：任务 `cancelled`，文件保留，M1 审计含 `approval_expired`，预算释放。

### U5 等待审批时重启

1. 任务进入 `waiting_approval` 后，同时重启 Web 与 M1。
2. 重启后任务仍可查、审批仍可继续。
3. 通过后任务 `succeeded`。

通过标准：不重复执行副作用；审批 id 仍有效；恢复后状态一致。

### U6 运行中强杀与 `outcome_unknown`

按 `docs/07` 的强杀场景执行：等待审批强杀、运行中强杀、M1 issued 未 ack。通过标准：任务/M1 run 终态一致，预算 `reserved=0`，不自动重试副作用。

### U7 备份与恢复

1. 在 M1 与 Web 运行中执行包内 `tools/backup.ps1`；默认会排除 `local-web`、`releases`、`verify`、`smoke-release*`、`backups`、`delivery`、`ui-pagination`、`autostart` 等测试/发布产物。`-Destination` 必须放在 `var` 外。
2. 解压备份，对全部 `.db` 执行 `PRAGMA integrity_check`；确认备份内没有 `autostart/m1-token.txt`。
3. 用恢复数据启动 M1，检查已知 run 与 `/audit` 链；恢复环境没有 token 文件，必须重新设置 `BANDI_M1_TOKEN`。

通过标准：全部 DB `ok`；已知 run 状态不变；审计 `ok=true`、`first_bad_seq=null`；备份中无 `autostart` token。

### Agent 危险审批补充回归

- 普通文本要求写文件时仍只有只读工具；`权限:写` 只能影响当前任务，下一条普通消息不得继承权限。
- 同一任务出现第二个危险动作时必须产生新 approval，旧卡返回失效提示，不能批准新参数。
- 同一按钮重复点击、不同 event_id 重试均不得重复执行副作用；M1 暂不可达时保留 pending，恢复后可重试。
- 非白名单用户不能提交写/危险任务，也不能点击 Agent 审批卡。
- 两个 chat 各有等待任务时，审批和结果必须回到各自 chat；等待审批时重启飞书服务后可沿用原卡继续。

## 5. 验收签字

正式发布前需记录：

- 测试租户与测试群：
- 审批人：
- UAT 日期：
- U1-U7 结果：
- 未通过项与处理：
- 验收人：
- 发布 tag：`v1.0.0`（仅在上述完成后）

## 6. 当前阻塞

- 飞书长连接已用真实应用「AI应用」启动并在线；测试群「Bandi UAT 2026-12-13」已创建、机器人已入群，操作人 allowlist 已按该应用维度写入 `var\feishu-uat\.env`（未提交）。U1–U6 仍需操作人在群内实际发消息、点确认卡和审批卡；U7 的 M1 侧备份/恢复已完成（见 `07-验收记录.md` 2.57）。
- Agent 写/危险审批卡及 `card.action.trigger` 续跑已完成代码和离线测试，但真实飞书回调、按钮权限与重试时序未验证。
- `im:chat:readonly` 可列出机器人所在群，测试群已可被机器人读取；但该 scope 仍不足以主动建群或管理成员，测试群由操作人账号创建。
- 2026-12-15 项目迁到 `bandi-ai-employee`（本地 SSD），`import lark_oapi` 从 E: USB HDD 的 56 秒以上降到约 4.7 秒，之前“导入卡死”的根因就是慢盘。2026-12-16 K: 盘移除后项目落在 `bandi-ai-employee`：代码由 GitHub `5cfdcd7` 恢复，venv 重建、`m1.jar` 用 Maven 重打、`m1-token.txt` 重新生成；`var\feishu-uat\.env` 的 `FEISHU_APP_SECRET` 已补回本机 `.env`，联网预检 `bandi.feishu.preflight --online --require-m1` 14 项全 OK（tenant_token / bot=`AI应用` / chat scope / M1 health / M1 token）。`SENSENOVA_API_KEY` 已在系统级环境变量。M1 数据库与旧发布包不在 Git 中：2026-12-16 曾重建为空库并重出 `v1.0.0-rc.33` 候选包（见 `07-验收记录.md` 2.62/2.63）；2026-12-17 K: 盘恢复后已把历史数据迁回 D:：`var\releases` 补齐 rc.1–rc.32 原版包、`var\m1\m1.db` 恢复 72 条 run、`var\delivery` 恢复历史证据并重跑回滚演练（rc.33→原版 rc.32，47 events，见 2.64）。启动脚本的 Python 解析统一走 `tools\resolve-python.ps1`，`BANDI_PYTHON` 仍可覆盖。
- 2026-12-16 真实入站事件仍未确认：在线预检只验证凭据与 bot/群可读，不验证 `im.message.receive_v1` 能否送达；U1–U6 仍需操作人在测试群发消息并点确认/审批卡。
- 目标 Windows 机器的服务化、开机自启、计划任务备份和正式部署尚未执行；本机只完成启动项隔离演练与发布包回滚演练（见 `07-验收记录.md` 2.29/2.31）。
- 因此 `release.json` 仍为 `production_release=false`，不得对外宣称正式发布。
- Git 远端已配置为 `git@github.com:WangyiGer/bandi-ai-employee.git`（private），`master` 已推送；候选 tag `v1.0.0-rc.32` 随本版推送创建，指向本版最终提交。正式 `v1.0.0` tag 仍未打，等待真实 UAT 签字。
