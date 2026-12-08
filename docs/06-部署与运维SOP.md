# 06 · 部署与运维 SOP（Windows v1）

> 只记录操作步骤和变量名，不记录真实密钥。
> 当前状态：代码级适配完成；已提供 Windows 计划任务/启动文件夹安装脚本，启动文件夹模式已验证，真实目标机计划任务安装待执行；真实飞书租户、DeepSeek key、目标服务器仍未提供。

## 1. 前置条件

| 项 | 要求 |
|---|---|
| 系统 | Windows 10/11 或 Windows Server |
| Python | 3.11+（本机 3.13） |
| JDK | 17+（本机 `D:\develop\JDK17`） |
| 依赖 | `python -m pip install -r v2\requirements.txt` |
| 端口 | M1 默认 `127.0.0.1:18080`，只监听本机 |
| 数据 | `E:\Ai员工\var`，不要放进代码目录或同步盘 |

## 2. 配置

在服务账号的环境变量中设置，不写入 `.ps1`、不写入仓库：

```text
FEISHU_APP_ID
FEISHU_APP_SECRET
FEISHU_OPERATOR_ALLOWLIST=ou_xxx,ou_yyy
DEEPSEEK_API_KEY
DEEPSEEK_MODEL=deepseek-flash
BANDI_M1_MODE=http
BANDI_M1_URL=http://127.0.0.1:18080
BANDI_M1_TOKEN=<optional-local-token>
```

可选：`BANDI_M1_TOKEN`。未设置时 M1 不校验授权头；设置后除 `GET /health` 外的所有 M1 接口都要求 `Authorization: Bearer <token>`。M1 和 V2 必须使用同一个值；token 只放服务账号环境变量，不写仓库、日志或命令行历史。

审批过期：M1 在每次 HTTP 请求前清理过期的 pending 审批；过期单视为拒绝，run 收尾为 `cancelled` 并释放 reserved 预算。审批卡片的有效期由 `BANDI_APPROVAL_TTL_SECONDS` 控制，生产环境不建议设置过长。

校验（不连接飞书）：

```powershell
cd E:\Ai员工
$env:PYTHONPATH = "E:\Ai员工\v2"
python -m bandi.ops validate
python -m bandi.ops validate --feishu --model
```

缺配置时退出码非 0，错误信息只包含变量名。

## 3. 启动顺序

1. 启动 M1：

```powershell
java -jar .\m1\target\m1.jar --port 18080 --data .\var\m1 --contracts .\vendor\m1-contract
```

2. 健康检查：

```powershell
.\tools\healthcheck.ps1 -BaseUrl http://127.0.0.1:18080
```

3. 启动飞书网关 + 调度循环（会阻塞）：

```powershell
cd E:\Ai员工
$env:PYTHONPATH = "E:\Ai员工\v2"
python -m bandi.feishu.service
```

本地 Web 启动时先恢复中断任务：只读 M1 状态，不自动重试可能已产生副作用的 run。M1 `waiting_approval` 回到等待审批；终态直接同步；`running/created` 用 `finish(failed)` 收尾，预算释放，有未回执 attempt 时落 `outcome_unknown`。飞书调度器仍使用既有的 `recover_interrupted()` 死信策略。

### 3.1 开机自启动（计划任务）

`tools/install-autostart.ps1` 把 M1 和本地 Web 注册为当前用户登录时启动的计划任务；默认只做 dry-run，必须显式 `-Apply` 才写文件和注册任务。

```powershell
# 查看状态
.\tools\install-autostart.ps1 -Action Status

# 预览要注册的任务（不写文件、不注册）
.\tools\install-autostart.ps1 -Action Install

# 实际安装 Bandi-M1 / Bandi-LocalWeb
.\tools\install-autostart.ps1 -Action Install -Apply

# 连同飞书服务安装（需已配置 FEISHU_* 环境变量）
.\tools\install-autostart.ps1 -Action Install -Apply -IncludeFeishu

# 卸载计划任务和包装脚本
.\tools\install-autostart.ps1 -Action Uninstall -Apply
```

脚本在 `var\autostart\` 生成 `m1.cmd`、`web.cmd`，勾选 `-IncludeFeishu` 时再生成 `feishu.cmd`；包装器不写入任何密钥。计划任务使用当前用户登录触发，失败后重试 3 次，执行时间不设上限。密钥必须提前放在服务账号的用户环境变量中（`SENSENOVA_API_KEY`、`FEISHU_*`），脚本只检查，不打印也不落盘。

注意：这是“登录时自启动”的计划任务，不是 NSSM/Windows Service 系统服务；真实目标机仍需验证注销/重启后的启动、日志轮转和失败告警。

当前开发机用非管理员账户实际注册 `Bandi-M1` 时返回 `Access is denied`；脚本现在会失败关闭，不会再打印虚假的 “installed”。没有管理员权限或任务计划服务受限时，改用当前用户的启动文件夹模式：

```powershell
.\tools\install-autostart.ps1 -Action Status -Mode Startup
.\tools\install-autostart.ps1 -Action Install -Mode Startup -Apply
.\tools\install-autostart.ps1 -Action Uninstall -Mode Startup -Apply
```

该模式在 `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup` 写入 `Bandi-M1.vbs` / `Bandi-LocalWeb.vbs`，由 WScript 隐藏启动同一套 `var\autostart\*.cmd` 包装器；不需要管理员，但依赖用户登录，注销后不会运行。已用临时 `-StartupDir` 完成安装/卸载测试，未在真实启动文件夹留下文件。

## 4. 日常运维

```powershell
# 队列/死信/治理指标（只读）
python -m bandi.ops metrics

# 死信列表 / 重放
python -m bandi.ops deadletter list
python -m bandi.ops deadletter replay --id 1

# 中断恢复
python -m bandi.ops recover

# 备份（建议先停服务；在线备份用 sqlite3 .backup）
.\tools\backup.ps1 -Destination D:\backup\bandi
```

回滚：`git revert --no-edit <commit>`；数据回滚见 `docs/ROLLBACK.md`。

## 5. 已知限制（v1 当前代码）

- `bandi.feishu.service` 的 worker 仍是确定性 scenario；真实 DeepSeek worker 需要通过 M3 的调度接线后才能在生产开关启用。
- `mail.send` / `db.drop` 只执行审批链 + stub，不接真实凭据。
- 长连接断线由 `lark-oapi` 自身重连；应用层未额外做指数退避。
- 已提供 `tools/install-autostart.ps1` 计划任务/启动文件夹安装脚本（默认 dry-run）；当前非管理员账户注册计划任务被拒绝，启动文件夹模式已验证；NSSM/Windows Service 安装脚本仍未做。
