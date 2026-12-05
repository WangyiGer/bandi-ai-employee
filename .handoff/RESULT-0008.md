# RESULT-0008 · 本地 Web 错误传播与 M1 收尾自优化

## 改动文件

- `v2/bandi/local_web.py`：`_save_result` 不再无条件把 `task.error` 置空，而是把结果里的 `error` 写回任务；`succeeded` 时清空，避免成功任务挂着错误提示。
- `v2/bandi/local_web.py`：`approve()` 把 M1 网络调用移出全局锁，只用一个内存中的 per-task 集合做重复审批去重；审批慢时不再阻塞任务列表读取和其他任务。
- `v2/bandi/selfdev/agent.py`：记录 `run_closed`，审批取消后不再重复 `finish_run`；`finish_run` 失败不再静默吞掉，而是把结果降级为 `degraded`，写入 `m1 finish failed: ...` 并重写 `result.json`，避免“任务说成功、M1 run 未收尾”。
- `v2/bandi/local_agent.py`：`run_task()` / `resume_task()` 在创建、启动或 Agent 执行异常时，调用 `_close_run()` 把 M1 run 收到 `failed`；不再只依赖重启恢复。
- `v2/bandi/web/index.html`：删除静态“执行详情”头，详情头只由 `renderDetail()` 动态生成；新增 `result.error` 展示，并纳入空态判断，自开发无改动等降级原因现在可见。
- `v2/tests/test_local_web.py`：新增结果错误传播、审批慢请求不阻塞读取/重复审批被拒绝的测试。
- `v2/tests/test_local_agent.py`：新增启动失败、Agent 异常、resume 异常三条 M1 收尾测试。
- `v2/tests/test_selfdev.py`：新增 `test_selfdev_marks_degraded_when_m1_finish_fails`。
- `README.md`、`docs/01`、`docs/03`、`docs/04`、`docs/07`：同步 Python 基线 214 passed；`docs/03` 的 131 旧基线一并修正。
- `docs/09`：补充 `finish_run` 失败降级语义。

## 验证

| 项 | 结果 |
|---|---|
| Python pytest | 214 passed |
| 聚焦测试 | `test_local_web.py` 16 passed，`test_local_agent.py` 4 passed |
| 确定性静态审查 | 0 error / 0 warn / 0 info |
| 八步门禁 | 8/8 pass，exit 0（`var/delivery/latest.json`） |

## 花费

- 本轮为本机测试与自优化，无外部模型 API 费用；仅消耗本机资源与人工验证时间。
- 本轮未产生可计费云端 token。

## 已知限制

- `TaskStore.list()` 仍为全量查询；任务量大时需要分页/筛选。
- 审批网络成功但进程在本地状态落库前崩溃时，任务可能仍停在 `waiting_approval`；需要人工重试并依赖 M1 的审批幂等/冲突返回。
- 本轮改动已作为一次独立提交保存，等待人工复核实际 diff。
