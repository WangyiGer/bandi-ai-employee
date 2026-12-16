# 06 · 部署与运维 SOP（Windows v1）

> 只记录操作步骤和变量名，不记录真实密钥。
> 当前状态：代码级适配完成；已提供 Windows 计划任务/启动文件夹安装脚本，启动文件夹模式已验证，真实目标机计划任务安装待执行；真实飞书租户、DeepSeek key、目标服务器仍未提供。
> 2026-12-15：项目从 `E:\Ai员工` 迁到 `K:\Ai员工`；2026-12-16 再迁到 `D:\WangyiGer\AI员工`（K: 盘已移除，代码从 GitHub `5cfdcd7` 恢复重建）。换盘后按第 6 节重建 venv 并通过 `tools\doctor.ps1` 体检。

## 1. 前置条件

| 项 | 要求 |
|---|---|
| 系统 | Windows 10/11 或 Windows Server |
| Python | 3.11+（本机 3.14.6） |
| JDK | 17+（本机 `D:\develop\JDK17`） |
| 依赖 | `python -m pip install -r v2\requirements.txt`，pytest 另外装 |
| 端口 | M1 默认 `127.0.0.1:18080`，只监听本机 |
| 数据 | `D:\WangyiGer\AI员工\var`，不要放进代码目录或同步盘 |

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
BANDI_M1_TOKEN=<required-local-token>
BANDI_HTTP_ALLOW=
FEISHU_AGENT_PROVIDER=
BANDI_SCHEDULER_AGENT=0
```

必填：`BANDI_M1_TOKEN`。M1 启动时会拒绝空 token；除 `GET /health` 外的所有 M1 接口都要求 `Authorization: Bearer <token>`。M1 和 V2 必须使用同一个值；token 只放服务账号环境变量，不写仓库、日志或命令行历史。`tools\open-local-web.ps1`、`tools\open-feishu-service.ps1` 和自启动包装器会优先使用显式环境变量，其次读取 `var\autostart\m1-token.txt`。`shell.test` 默认关闭，只有受信主机显式设置 `BANDI_ALLOW_UNSANDBOXED_TESTS=1` 才允许运行测试命令；worktree 不是进程沙箱。`BANDI_HTTP_ALLOW` 是逗号分隔的 `http.get` 主机白名单；留空表示 Agent 不能发起外网请求，填入域名时仍会拒绝私有地址和 3xx 重定向。`BANDI_SCHEDULER_AGENT=1` 会让飞书派单调度使用真实模型 Agent，必须同时配置 `FEISHU_AGENT_PROVIDER` 和对应 provider 密钥；留空/0 时仍使用确定性场景。

本地临时工作台用 `tools\open-local-web.ps1` 启动时，页面每 15 秒调用 `/api/session/ping`；关闭标签页会发送 pagehide 离开信号，约 5 秒后 Web 自动退出并停掉本次启动的 M1，退出时最多等 3 秒让任务收尾后强制结束进程；没有收到离开信号时按 90 秒心跳超时兜底。`--exit-on-idle`/`--page-close-grace` 可调整超时；通过自启动注册的常驻服务不启用该退出策略。

`open-local-web.ps1`、`open-feishu-service.ps1` 和 `install-autostart.ps1` 共用 `tools\resolve-m1-jar.ps1` 查找 M1 jar，顺序为：`BANDI_M1_JAR` → 当前目录 `m1.jar` → 上级目录 `m1.jar`（候选包源码根）→ `m1\target\m1.jar`（开发机）→ `var\releases` 中 rc 编号最大的 `m1.jar`。这样在候选包中解压源码后不需要手工复制 jar，也不会回退到旧 RC。

审批过期：M1 在每次 HTTP 请求前清理过期的 pending 审批；过期单视为拒绝，run 收尾为 `cancelled` 并释放 reserved 预算。审批卡片的有效期由 `BANDI_APPROVAL_TTL_SECONDS` 控制，生产环境不建议设置过长。

校验（不连接飞书）：

```powershell
cd D:\WangyiGer\AI员工
$env:PYTHONPATH = "D:\WangyiGer\AI员工\v2"
python -m bandi.ops validate
python -m bandi.ops validate --feishu --model
```

缺配置时退出码非 0，错误信息只包含变量名。

## 3. 启动顺序

1. 启动 M1（先设置非空 token；M1 与后续 V2 进程必须一致）：

```powershell
$env:BANDI_M1_TOKEN = "<required-local-token>"
java -jar .\m1\target\m1.jar --port 18080 --data .\var\m1 --contracts .\vendor\m1-contract
```

2. 健康检查：

```powershell
.\tools\healthcheck.ps1 -BaseUrl http://127.0.0.1:18080
```

本地 Web 的健康与就绪分开：`GET /api/health` 始终返回 200，`status=degraded` 表示依赖异常，适合诊断；`GET /api/ready` 在模型不可用、M1 不可达或人工停机时返回 **503 not_ready**，正常时返回 **200 ready**。启动脚本、守护进程和外部探针应轮询 `/api/ready`，不要只看 `/api/health`。

```powershell
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:18888/api/ready
```

3. 启动飞书网关 + 调度循环（会阻塞）：

```powershell
cd D:\WangyiGer\AI员工
$env:PYTHONPATH = "D:\WangyiGer\AI员工\v2"
python -m bandi.feishu.service
```

本地 Web 启动时先恢复中断任务：只读 M1 状态，不自动重试可能已产生副作用的 run。M1 `waiting_approval` 回到等待审批；终态直接同步；`running/created` 用 `finish(failed)` 收尾，预算释放，有未回执 attempt 时落 `outcome_unknown`。飞书调度器仍使用既有的 `recover_interrupted()` 死信策略。飞书服务启动时会获取 `var\feishu-service.lock` 单实例锁；已有实例运行时新进程以退出码 3 退出，避免两个长连接同时消费同一租户事件。

### 3.1 开机自启动（计划任务）

`tools/install-autostart.ps1` 把 M1 和本地 Web 注册为当前用户登录时启动的计划任务；默认只做 dry-run，必须显式 `-Apply` 才写文件和注册任务。

```powershell
# 查看状态
.\tools\install-autostart.ps1 -Action Status

# 预览要注册的任务（不写文件、不注册）
.\tools\install-autostart.ps1 -Action Install

# 实际安装 Bandi-M1 / Bandi-LocalWeb
.\tools\install-autostart.ps1 -Action Install -Apply

# 连同飞书服务安装（飞书包装器会自行读取 var\feishu-uat\.env）
.\tools\install-autostart.ps1 -Action Install -Apply -IncludeFeishu

# 卸载计划任务和包装脚本
.\tools\install-autostart.ps1 -Action Uninstall -Apply
```

脚本在 `var\autostart\` 生成 `m1.cmd`、`web.cmd`，勾选 `-IncludeFeishu` 时再生成 `feishu.cmd`；包装器会从 `var\autostart\m1-token.txt` 读取同一个 `BANDI_M1_TOKEN`，避免把 token 写进命令行或仓库。`-Apply` 首次安装时会生成随机 token 文件；该文件属于运行时密钥，必须限制为当前服务账号可读，不能提交 Git。其他密钥（`SENSENOVA_API_KEY`、`FEISHU_*`）仍需提前放在服务账号的用户环境变量中，脚本只检查，不打印也不落盘。计划任务使用当前用户登录触发，失败后重试 3 次，执行时间不设上限。

`feishu.cmd` 不直接调 `python -m bandi.feishu.service`，而是 `powershell.exe -File tools\open-feishu-service.ps1`：登录时进程环境里没有 `FEISHU_APP_ID` / `FEISHU_APP_SECRET`，直接起 Python 会在 `transport` 抛 `NotWiredError`。启动器负责读 `var\feishu-uat\.env`、补齐 `FEISHU_AGENT_*` 默认值、M1 不健康时先拉起 M1、写 `service.pid` 与日志，幂等且已运行时不重复启动。飞书包装器的验证方式是把同一行命令追加 `-CheckOnly` 后用 `cmd /c` 跑通，不必真的连飞书。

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

# 飞书 UAT 预检（离线；凭据填好后加 --online --require-m1）
python -m bandi.feishu.preflight --env-file ..\var\feishu-uat\.env

# 死信列表 / 重放
python -m bandi.ops deadletter list
python -m bandi.ops deadletter replay --id 1

# 中断恢复
python -m bandi.ops recover

# 备份（Destination 必须在 var 外；默认排除 local-web/releases/verify/autostart 等测试与发布产物）
.\tools\backup.ps1 -Destination D:\backup\bandi
# 需要额外排除时重复传 -Exclude，例如：
.\tools\backup.ps1 -Destination D:\backup\bandi -Exclude 'selfdev*' -Exclude 'custom-cache'
```

回滚：`git revert --no-edit <commit>`；数据回滚见 `docs/ROLLBACK.md`。

## 5. 已知限制（v1 当前代码）

- `bandi.feishu.service` 的 worker 仍是确定性 scenario；真实 DeepSeek worker 需要通过 M3 的调度接线后才能在生产开关启用。
- `mail.send` / `db.drop` 只执行审批链 + stub，不接真实凭据。
- 长连接断线由 `lark-oapi` 自身重连；应用层未额外做指数退避。
- 已提供 `tools/install-autostart.ps1` 计划任务/启动文件夹安装脚本（默认 dry-run）；当前非管理员账户注册计划任务被拒绝，启动文件夹模式已验证；NSSM/Windows Service 安装脚本仍未做。

## 6. 换盘/换机迁移清单

搬目录后 Git 历史、源码、契约和 `var` 数据都能跟着走，但下面四类东西会失效，按顺序重建：

1. **venv 必须重建**。`.venv` 被 `.gitignore` 排除，复制时通常不会带走；即使带走，`pyvenv.cfg` 与 `Scripts` 里的入口脚本也绑定旧路径。

   ```powershell
   & 'D:\develop\Python\python.exe' -m venv D:\WangyiGer\AI员工\v2\.venv
   & 'D:\WangyiGer\AI员工\v2\.venv\Scripts\python.exe' -m pip install -r D:\WangyiGer\AI员工\v2\requirements.txt pytest
   ```

2. **凭据文件确认在位**（不进 Git，必须手工带过去）：`var\feishu-uat\.env`、`var\autostart\m1-token.txt`。两份里的 `BANDI_M1_TOKEN` 必须一致。
3. **重新注册自启动和桌面快捷方式**（如果之前装过）：`tools\install-autostart.ps1 -TaskPrefix Bandi` 与桌面 `.lnk` 里都是绝对路径，换盘后要重勾；非管理员账户仍只能用启动文件夹模式。快捷方式重装一条命令：

   ```powershell
   .\tools\install-desktop-shortcut.ps1
   ```

   它默认把「AI员工项目」指向 `tools\open-local-web.ps1`，目标工作目录是本仓库根；`var\assets\bandi.ico` 不存在时按深色金色主视觉自动生成（`-NoIcon` 可跳过，`-Name` 可改快捷方式名）。
4. **体检 + 回归**：

   ```powershell
   .\tools\doctor.ps1 -OutFile .\var\delivery\doctor.json
   cd .\v2; .\.venv\Scripts\python.exe -m pytest -q
   ```

`tools\doctor.ps1` 覆盖：目录结构、venv、`lark_oapi`/`requests`/`pytest`、JDK、M1 jar、24 个契约哈希、`.env` 必填项、M1 健康、飞书心跳与最近入站消息、Git 状态。required 项失败时退出码 1，可直接接进发布门禁。

换盘经验：如果项目放在机械盘或慢速 USB 盘上，`import lark_oapi` 会因为逐文件 stat 卡几十秒甚至看起来像死锁（本次在 E: USB HDD 上实测超过 56 秒未完成）。把项目放到本地 SSD（本次 K: 盘），同一导入降到约 4.7 秒。启动脚本的 Python 解析已统一为 `tools\resolve-python.ps1`：`BANDI_PYTHON` → `v2\.venv` → PATH → 已知安装位置。

从 GitHub 重新克隆后注意两件事：.gitignore 排除了 2/.venv、m1/target、ar，克隆后必须按第 6 节重建；全局 core.autocrlf=true 会把 24 个冻结契约文件检出成 CRLF，FREEZE.sha256 哈希全部对不上（2026-12-16 实测 3 条 pytest 失败）。仓库根已加 .gitattributes（* text=auto eol=lf）强制 LF 检出；仍遇到时先 git config core.autocrlf false，再把工作区文件转回 LF。Maven 不必复制：可用 NTFS junction 把本机 Maven 挂到 	ools\apache-maven-3.9.9（	ools\mvn.ps1 与门禁按这个路径找 mvn.cmd）。

## 7. PowerShell 脚本编码约定（Windows PowerShell 5.1 必读）

仓库里带中文的 `.ps1` 必须保存为 **UTF-8 with BOM**。5.1 读无 BOM 脚本时按 ANSI 解码，中文注释会被解成乱码字节，足够把后面的函数体解析坏：本次 `tools\resolve-m1-jar.ps1` 就是这样在 5.1 下报 `Cannot bind argument to parameter 'LiteralPath' because it is null`，同一文件在 PowerShell 7 下正常。

两条配套规则：

1. 新增或修改 `.ps1` 后，用 `v2\tests\test_tooling_hygiene.py` 兜底：它会扫全仓 `.ps1`，只要含非 ASCII 字节却没有 BOM 就失败。
2. 从 PowerShell 调原生 exe 传字符串参数时，别在参数里放双引号。5.1 会把双引号剥掉，`python -c "...find_spec("lark_oapi")..."` 到 Python 手里变成 `find_spec(lark_oapi)` → `NameError` → 退出码 1，看起来像「依赖没装」。`tools\resolve-python.ps1` 的探针因此统一用单引号（`''lark_oapi''`），`test_python_probe_in_resolver_avoids_double_quotes` 守这条。

验证方式：`powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\tools\doctor.ps1` 与 `-File .\tools\install-autostart.ps1 -Action Status` 都要在 5.1 下跑通，不能只在 PowerShell 7 里过。
