# 10 · 发布与真实飞书 UAT 交接

> 工程署名：WangyiGer
> 当前是 `v1.0.0-rc.1` 代码级候选，不是正式生产发布；没有真实 UAT 签字前不得打 `v1.0.0` tag。

## 1. 当前可交付物

| 产物 | 路径 | 说明 |
|---|---|---|
| 候选包 | `var/releases/bandi-v1.0.0-rc.1.zip` | 最终 zip，SHA-256 `034ECFE3DD9007694E5370C6494EFB4BB5B0B443C27A63CD819082FA59670187` |
| M1 jar | `var/releases/v1.0.0-rc.1/m1.jar` | JDK 17 |
| 源码包 | `var/releases/v1.0.0-rc.1/bandi-src.zip` | SHA-256 `83C5D13EF6888244B81E6F4F7231BB5EA3D938DB0090CFBABDC76C77CDFA20FB` |
| 候选清单 | `var/releases/v1.0.0-rc.1/release.json` | `production_release=false` |
| 验收记录 | `docs/07-验收记录.md` | 256 pytest / 82 Maven / 门禁 8/8 / 本机部署演练 |

候选包代码 HEAD 为 `c733811`；当前主仓 head 之后的提交仅为文档更新。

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

- 本机没有 `FEISHU_APP_ID`、`FEISHU_APP_SECRET`、测试群 `chat_id`、审批人 `open_id`。
- 目标 Windows 机器的服务化、开机自启、计划任务备份和正式部署尚未执行。
- 因此 `release.json` 仍为 `production_release=false`，不得对外宣称正式发布。
