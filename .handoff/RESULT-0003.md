# RESULT-0003 · 本地 Web 控制台、SQLite 持久化与审批恢复

## 改动文件

- `v2/bandi/worker/loop.py`：新增 `resume()`、`_pending_state()`、`_run_tool()`；审批通过后从 pending 继续，保留 messages/usage/attempts/events。
- `v2/bandi/worker/runner.py`：`M1ToolGate` 把 `approval_id` 传给 M1 `tool_call`，避免恢复时再次要求审批。
- `v2/bandi/local_agent.py`：共享 client、`dangerous` 参数、`resume_task()`。
- `v2/bandi/local_web.py`：SQLite `TaskStore`、任务持久化、审批 API、共享 client。
- `v2/bandi/web/index.html`：危险工具复选框、审批框、通过/拒绝按钮。
- `v2/tests/test_agent_loop.py`：`test_resume_after_approval_completes`。
- `v2/tests/test_local_web.py`：审批通过、拒绝、重启持久化测试。
- `README.md`、`docs/01`、`docs/04`、`docs/07`：同步 187 tests 与本机 Web/审批说明。

## 测试

| 项 | 结果 |
|---|---|
| Python pytest | 188 passed |
| 真实模型 | 本机 Ollama `qwen3:4b` 完成只读任务：`fs.read` 1 次、`succeeded` |
| 真实审批 | `fs.delete` 首次 `waiting_approval`；通过审批后 `resume()` → `succeeded`，文件已删除 |
| Web 审批全链路 | `POST /api/tasks` → `waiting_approval`；`POST .../approve` → `succeeded`，attempt 1 条，文件已删除 |
| 重启持久化 | 服务重启后同一任务仍为 `succeeded`，attempt 记录保留 |
| 本地 Web | `GET /api/health` → `mode=local`；`POST /api/tasks` → 轮询 `succeeded` |
| policy | 5/5 |
| runtime | 4/4 |
| 八步门禁 | 8/8 pass（见 `var/delivery/latest.json`） |

## 花费

- 全部本地执行；本机 Ollama，无云端费用。

## 已知限制

- 本机 Web 只监听 `127.0.0.1`，无登录/权限/审计，适合单机开发验收。
- 本地 Web 默认 M1 stub；服务重启后旧的 `waiting_approval` 依赖 M1 pending，stub 状态不跨进程，建议切 HTTP M1 做正式验收。
- 飞书真实租户、DeepSeek 真实额度、真实 M1 HTTP、M5 UAT 仍未完成。
- 危险工具仅验证 `fs.delete` 审批恢复；`shell.exec`/`mail.send`/`db.drop` 未逐项真实验收。
