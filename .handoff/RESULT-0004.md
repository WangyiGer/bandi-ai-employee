# RESULT-0004 · 本地 Web 接真实 M1 HTTP 与跨进程审批

## 改动文件

- `v2/bandi/local_agent.py`：危险任务创建 run 时 `capability_tier=2`，符合 M1 契约对 `fs.delete/shell.exec` 的最低 tier。
- `v2/bandi/local_web.py`：UI 的 `rejected` 映射为 M1 的 `denied`；审批失败返回 502，不再让 HTTP 连接半途断开。
- `v2/tests/test_local_agent.py`：新增 tier 0/1/2 权限映射测试。
- `v2/tests/test_local_web.py`：拒绝审批时断言 M1 收到 `denied`。
- `README.md`、`docs/01`、`docs/04`、`docs/07`：补充真实 M1 HTTP 启动方式与验收结果。

## 真实链路

### 通过

- 任务：`task-54df1e71872a`，删除 `console/m1_http_approval_test.txt`。
- M1 run：`run-3P2P2J391X1W044F691D`；approval：`apv-7A793475715K0B2G6C3V`。
- 第一次：`waiting_approval`，M1 run 同为 `waiting_approval`。
- 在等待态同时重启本地 Web 与 `m1.jar`，任务仍是 `waiting_approval`，审批记录仍在。
- 通过后：`succeeded`，attempt 1 条，文件已删除。

### 拒绝

- 任务：`task-548140ff2d08`，删除 `console/m1_http_reject_test.txt`。
- M1 run：`run-1N5W6F0C7R7X7B5R0H3Q`；approval：`apv-5522615K0G1N4F1B1R1G`。
- 拒绝后：本地任务 `cancelled`，M1 run `cancelled`，文件仍存在。
- M1 审计：4 条事件，最后一条 `approval_resolved`，`decision=denied`，`operator=local-ui`，`side_effects=0`。

### 修复的根因

1. 危险任务此前用 tier 1，M1 直接 `403 tool_denied: capability_tier`；改为 tier 2 后才进入审批。
2. 本地 Web 发送 `rejected`，M1 只接受 `approved/denied`，导致 400；改为映射 `rejected -> denied`。
3. 审批异常从 HTTP handler 逸出导致连接提前结束；改为返回 502 JSON。

## 测试

| 项 | 结果 |
|---|---|
| Python pytest | 189 passed |
| Java JUnit | 77 tests, 0 failures, 0 errors |
| 真实 M1 HTTP 审批通过 | `succeeded`，attempt 1，文件删除 |
| 真实 M1 HTTP 审批拒绝 | `cancelled`，文件保留，审计 4 条 |
| 跨进程重启 | Web + M1 同时重启后仍可审批 |
| 八步门禁 | 8/8 pass（见 `var/delivery/latest.json`） |

## 花费

- 全部本地执行；本机 Ollama + 本地 M1，无云端费用。

## 已知限制

- 飞书真实租户、卡片回调仍未验收。
- 本地 Web 仍是无登录/无权限的单机控制台。
- 崩溃恢复只验证了“等待审批 + 服务重启”；未做杀进程导致 `outcome_unknown` 的完整演练。
- `shell.exec`/`mail.send`/`db.drop` 未逐项真实验收；本次只验 `fs.delete`。
- 生产部署、Windows 服务化、M5 UAT 未做。
