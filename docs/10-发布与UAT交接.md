# 10 · 发布与真实飞书 UAT 交接

> 工程署名：WangyiGer
> 当前是 `v1.0.0-rc.2` 代码级候选，不是正式生产发布；没有真实 UAT 签字前不得打 `v1.0.0` tag。

## 1. 当前可交付物

| 产物 | 路径 | 说明 |
|---|---|---|
| 候选包 | `var/releases/bandi-v1.0.0-rc.2.zip` | 最新 RC，16,632,867 字节，SHA-256 `A5A2BA3A43C24DD8B35CE8A7F082AA5C13BD57D965A02C6F161E04F1844A0BDA` |
| M1 jar | `var/releases/v1.0.0-rc.2/m1.jar` | JDK 17，SHA-256 `974AA9A7F15F32D00DF3611B85A118A243FD766F9D945F6290A9D265B599C7FE` |
| 源码包 | `var/releases/v1.0.0-rc.2/bandi-src.zip` | 290,797 字节，SHA-256 `FA71C3BD332105FFC31AF75B5E59214B3380F79C8D26BBA1EBEEF527E57BAEBA` |
| 候选清单 | `var/releases/v1.0.0-rc.2/release.json` | `production_release=false` |
| 验收记录 | `docs/07-验收记录.md` | 257 pytest / 82 Maven / 门禁 8/8 / 本机部署演练 |

候选包代码 HEAD 为 `4daf114`；`tools/verify-release.ps1` 对 RC.2 返回 `ok=true`、`contract_validate=ok`、`m1_status=ok`。

## 2. 启动前必须提供

以下四项缺一不可，未提供时只能做本机只读/审批演练，不能做真实飞书 UAT：

1. `FEISHU_APP_ID`
2. `FEISHU_APP_SECRET`
3. 测试群 `chat_id`
4. 审批人 `open_id`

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
$env:SENSENOVA_API_KEY = "<set-in-environment>"
$env:FEISHU_APP_ID = "<test-app-id>"
$env:FEISHU_APP_SECRET = "<test-app-secret>"
$env:FEISHU_TEST_CHAT_ID = "<test-chat-id>"
$env:FEISHU_APPROVER_OPEN_ID = "<approver-open-id>"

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

预期：`status=ok`、`model_ready=true`、`m1_ready=true`、`provider=openai`。

### 3.1 候选包一键预检

不改业务数据、只做临时目录验证：

```powershell
.\tools\verify-release.ps1 -PackageZip .\var\releases\bandi-v1.0.0-rc.1.zip -Port 18089
```

成功输出 `ok=true`、`contract_validate=ok`、`m1_status=ok`；脚本会检查端口、解包、执行 `bandi.ops validate`、启动 jar 做健康检查并在 finally 中清理临时目录和进程。

### 3.2 飞书服务（只读 Agent 模式）

普通文本走只读 Agent，`派单:` / `执行:` 保留原确定性调度路径：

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

验收标准：单聊发“你的能力有哪些”，先收到“🤖 已接活”，再收到带回答内容的“✅ 已完成”卡片；M1 日志有对应 run。当前只读，写/删/危险操作尚未接入飞书审批卡。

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

1. 在 M1 与 Web 运行中执行包内 `tools/backup.ps1`。
2. 解压备份，对全部 `.db` 执行 `PRAGMA integrity_check`。
3. 用恢复数据启动 M1，检查已知 run 与 `/audit` 链。

通过标准：全部 DB `ok`；已知 run 状态不变；审计 `ok=true`、`first_bad_seq=null`。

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

- 真实飞书 Agent 问答回卡尚未触发；U1–U7 尚未执行和签字。
- `card.action.trigger` 卡片回传回调未验证；飞书写/危险操作还没接审批卡。
- `im:chat:readonly` 等列群权限仍缺，只能使用已捕获的单聊，不能主动列机器人所在群。
- 目标 Windows 机器的服务化、开机自启、计划任务备份和正式部署尚未执行。
- 因此 `release.json` 仍为 `production_release=false`，不得对外宣称正式发布。
