# RESULT-0005 · 强杀恢复与 outcome_unknown 收尾

## 改动文件

- `v2/bandi/local_web.py`：启动时按 M1 状态恢复任务；running/created run 用 `finish(failed)` 收尾；实现 `run_id` 早期持久化；健康页探测模型与 M1。
- `v2/bandi/local_agent.py`：`run_task` 支持 `on_run` 回调，创建 M1 run 后立即回写任务。
- `v2/bandi/web/index.html`：健康条显示模型/M1 是否可达，而不是固定“在线”。
- `v2/tests/test_local_web.py`：新增等待审批保留、running 收尾、created 收尾、早期 run_id 回调、模型不可达健康测试。
- `README.md`、`docs/01`、`docs/04`、`docs/07`：同步恢复行为与 194 tests。

## 真实演练

### 等待审批时强杀

- 任务 `task-771fbd98c588`，run `run-7V0J7T2H70512V5K030E`，approval `apv-4D34517K2E4W6M4S1C50`。
- 强杀 Web PID 与 M1 PID，重启后任务仍 `waiting_approval`。
- 批准后 `succeeded`，`fs.delete` attempt 1 条，文件删除。

### 运行中强杀

- 任务 `task-ef9dde5799cf`，run `run-4X2B6K250P7S2M1Y2Z4K`。
- 拿到早期持久化的 `run_id` 后强杀 Web；重启后 Web 识别 M1 run 仍 `running`，调用 `finish(failed)`。
- 任务 `failed`，M1 run `failed`，预算 `remaining=500000, reserved=0`。

### outcome_unknown

- 手工让 M1 发出 `fs.read` attempt（`run-0C0Q1Q3D170X41225270`）但不 ack，插入 running 任务后重启 Web。
- Web 收尾时 M1 因存在未回执 attempt 落 `outcome_unknown`。
- 任务同为 `outcome_unknown`，预算 `remaining=500000, reserved=0`，未自动重试。

### created

- 用 M1 `create_run` 创建但未 `start` 的 run，插入 running 任务后重启 Web。
- 恢复逻辑先 `start(reserve=0)` 再 `finish(failed)`；任务 `failed`，M1 run `failed`，预算 `500000/0/0`。

## 花费

- 模型：本机 Ollama `qwen3:4b`，无云 API 费用；20 单回费用量按 0 micro-USD 记录。
- M1：每单预算上限 500000 micro-USD；审批拒绝与恢复场景均释放预留，实际 `spent=0`。
- 外部服务：飞书/DeepSeek 未调用，无外部计费。

## 测试

| 项 | 结果 |
|---|---|
| Python pytest | 194 passed |
| 等待审批强杀恢复 | `waiting_approval -> succeeded`，文件删除 |
| 运行中强杀恢复 | `failed`，预算释放 |
| outcome_unknown | 任务/M1 均 `outcome_unknown`，预算释放 |
| created 收尾 | `failed`，预算释放 |
| 20 单混合回归 | 20/20 通过（5 读 + 5 写 + 5 审批通过 + 5 拒绝，真实 `qwen3:4b` + M1 HTTP，约 656 秒） |
| runtime/policy | 4/4、5/5（2026-12-06 复跑） |
| 八步门禁 | 8/8 pass（见 `var/delivery/latest.json`） |

## 已知限制

- 恢复只覆盖本地 Web；飞书调度器的 `recover_interrupted` 仍是既有逻辑。
- 飞书真实租户、Windows 服务化、M5 UAT 未做。
