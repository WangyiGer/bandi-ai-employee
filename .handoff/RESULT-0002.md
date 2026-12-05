# RESULT-0002 · 生产化适配（M1/M2/M3 代码级）

## 改动文件

### 依赖与配置

- `v2/requirements.txt`：锁定 `lark-oapi==1.9.0`
- `v2/bandi/config.py`：飞书凭据、域名、日志级别、操作人 allowlist
- `v2/bandi/startup.py`：启动前路径/契约/凭证校验

### 飞书

- `v2/bandi/feishu/transport.py`：真实 `LarkTransport.send_card`、SDK client 注入、长连接委托
- `v2/bandi/feishu/longconn.py`：`lark.ws.Client`、消息/卡片事件转换、allowlist
- `v2/bandi/feishu/gateway.py`：卡片 `event_id` 去重；`run_long_connection` 委托
- `v2/bandi/feishu/service.py`：长连接 + 调度循环 + 启动恢复入口

### Worker

- `v2/bandi/worker/providers/{base,deepseek}.py`
- `v2/bandi/worker/tools/executor.py`
- `v2/bandi/worker/loop.py`
- `v2/bandi/worker/runner.py`
- `v2/bandi/worker/reason.py`：新增 `m1_error`

### 调度与恢复

- `v2/bandi/dispatch/queue.py`：`list_payloads()`
- `v2/bandi/scheduler/scheduler.py`：`recover_interrupted()`；审批 pending 可跨进程重开
- `v2/bandi/ops.py`：validate/recover/metrics/deadletter CLI
- `v2/bandi/observability.py`：只读队列/死信/治理指标快照

### 部署与文档

- `tools/healthcheck.ps1`
- `tools/backup.ps1`
- `docs/04-生产化记录.md`
- `docs/05-环境与凭证清单.md`
- `docs/06-部署与运维SOP.md`
- `docs/07-验收记录.md`
- `README.md`、`docs/01`、`docs/02`

## 测试

| 项 | 结果 |
|---|---|
| Java JUnit | 77 tests, 0 failures, 0 errors |
| Python pytest | 179 passed |
| policy | 5/5 |
| runtime | 4/4 |
| delivery gate | 8/8 pass，HEAD `71b01e74f47c` |

## 花费

- 全部本地执行；未调用真实飞书、DeepSeek 或付费 API，外部费用 0 USD。

## 已知限制

- 真实飞书租户/测试群/审批人未提供；`LarkTransport`/`LarkLongConnection` 仅通过离线 SDK 测试。
- 真实 `DEEPSEEK_API_KEY` 未提供；`DeepSeekProvider` 仅通过注入 `http_post` 测试。
- `Scheduler` 仍使用确定性 scenario；`AgentLoop`/`M1ToolGate` 已实现但尚未接调度器的审批恢复。
- `service.py` 的 worker 仍是 scenario，不能宣称已完成真实模型生产闭环。
- Tauri、Windows 服务化安装脚本、真实 UAT 未做。
