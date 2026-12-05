# 06 · 部署与运维 SOP（Windows v1）

> 只记录操作步骤和变量名，不记录真实密钥。
> 当前状态：代码级适配完成；真实飞书租户、DeepSeek key、目标服务器仍未提供。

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
```

可选：`FEISHU_DOMAIN`、`FEISHU_ENCRYPT_KEY`、`FEISHU_VERIFICATION_TOKEN`、`BANDI_POOL_SIZE`、`BANDI_MODEL_MAX_COST_MICRO_USD`、`BANDI_APPROVAL_TTL_SECONDS`（默认 1800）。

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
- 未做 Windows 服务安装脚本（NSSM/计划任务），先用前台进程 + 进程守护验证。
