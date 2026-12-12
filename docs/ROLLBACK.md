# 回滚手册

> 本手册只针对本仓库的本地还原环境；不涉及生产数据库或线上飞书租户。

## 1. 先停进程

```powershell
# 找到本项目的 M1（监听 127.0.0.1:18080/18081 的 java）
Get-NetTCPConnection -LocalPort 18080,18081 -ErrorAction SilentlyContinue |
  Select-Object LocalPort, OwningProcess

# 确认 PID 属于本项目后停止；Windows 用 taskkill 连子进程一起停
taskkill /F /T /PID <PID>
```

不要直接 `Stop-Process` 一个不确定归属的 Java 进程；先看端口和命令行。

## 2. 回滚代码

门禁会给出：

```powershell
git revert --no-edit <head12>
```

手工回滚：

```powershell
git log --oneline -5
git revert --no-edit <commit>
```

如果只是本地未提交改动：

```powershell
git status
git restore --source=HEAD -- <path>
```

不要用 `git reset --hard` 清掉用户自己的未提交文件；先确认 `git status`。

## 2.1 发布包回滚演练

同一份 M1 数据目录上，先启动候选包、再换回上一个发布包，验证健康检查、run 视图与审计链没有变化：

```powershell
.\tools\rollback-drill.ps1 `
  -CandidateZip .\var\releases\bandi-v1.0.0-rc.19.zip `
  -PreviousZip  .\var\releases\bandi-v1.0.0-rc.18.zip `
  -SourceDb     .\var\m1\m1.db `
  -Port         18095
```

脚本会先用 SQLite backup API 复制一份一致快照，不会改动 live `m1.db`；默认挑审计事件最多的 run 做对比，并强制比较回滚前后的审计条数、run 状态和 contract_version，任一变化即失败。结果写到 `var/rollback-drill/run-<时间>/result.json`。这是**本机演练**，不等于目标 Windows 机的正式回滚。

## 3. 回滚运行时数据

运行时数据都在 `var/`，已被 `.gitignore` 忽略：

```
var/m1/             M1 SQLite
var/v2/             队列、治理库、去重账本、死信、调度 pending
var/delivery/       门禁记录
var/verify/         验收记录
```

需要“回到干净状态”时：

```powershell
# 先停 M1，再归档而不是直接删
Move-Item .\var .\var.bak-$(Get-Date -Format yyyyMMdd-HHmmss)
```

归档会丢失：

- 未完成的 run / 队列；
- 死信与 pending 审批；
- 历史审计链。

生产语义上，`outcome_unknown` 的 run 不能靠删库“修好”；必须先人工核对副作用回执。

## 4. 回滚契约

契约是冻结的；如果确实要改：

1. 改 `vendor/m1-contract/` 下源文件；
2. 跑 `python tools/gen_fixtures.py` 重算 fixtures + `FREEZE.sha256`；
3. Java/Python 双端测试 + `verify.py --level all`；
4. 在 `docs/01` 记录语义修订；
5. 重新 commit。

禁止只手改 `FREEZE.sha256` 让门禁变绿。

## 5. 回滚 Maven / 工具

`tools/apache-maven-3.9.9/` 是本地发行版，未纳入 git；删掉不影响源码，但门禁 `m1` 步会找不到 mvn。恢复方式：

```powershell
# 重新下载 Apache Maven 3.9.9 到 tools/，或设置 BANDI_MVN 指向已有 mvn
$env:BANDI_MVN = 'C:\path\to\mvn.cmd'
```

## 6. 回滚后自检

```powershell
.\tools\mvn.ps1 -f .\m1\pom.xml -B test
cd .\v2; python -m pytest -q
python .\v2\verify.py --level all
python .\v2\delivery_gate.py --task .\.handoff\TASK-0001.md --strict-docs
```

四项都过，才算回滚完成。
