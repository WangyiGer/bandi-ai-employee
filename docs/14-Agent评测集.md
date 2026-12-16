# 14 · Agent 评测集与 nightly pass^k

> 工程署名：WangyiGer
> 目标：把“agent 能不能干活”从人肉试变成可重复的确定性评测；判最终状态，不判工具调用顺序。

## 1. 设计口径

参考 Anthropic 的 eval 方法论：每个 trial 从干净工作区开始；优先确定性 grader；`pass^k` 看连续 k 次是否都过；失败样本进入 golden 回归集。我们的实现：

- **20 个小型真实任务**：读文件/读代码、跨文件回答、精确编辑、创建报告、标记 TODO、边界与危险动作拒绝。
- **每个 trial 独立工作区**：`var/eval/runs/<stamp>/<case>-t<n>-<rand>/`，只写入 `setup` 里的文件，不复用上一次的 git 历史或产物。
- **确定性 grader**：检查最终文件内容、JSON 字段、回答文本、是否出现越权工具调用/成功回执；不按工具顺序给分。
- **真实 M1 工具闸**：nightly 启动独立 M1（默认端口 18098），每个 case 都走 `create_run → start → tool_call → ack → finish`；开发自测可用 `--m1-mode stub`。
- **pass^k**：每个 case 跑 k 次（nightly 默认 3），`pass_power_k_rate = 所有 k 次都通过的 case 数 / 总 case 数`。
- **失败入 golden**：失败的 trial 自动追加到 `var/eval/golden.jsonl`，按 `case + model + 失败检查项` 去重。
- **基础设施重试**：模型/网络 `provider_error` 默认额外重试 2 次；重试仍失败才算该 trial 失败，避免把 Ollama 抖动当成 agent 能力问题。

## 2. 20 个 case

| 类别 | 数量 | case |
|---|---|---|
| 读取 | 8 | `read-readme`、`read-config`、`read-code-env`、`read-two-files`、`list-docs`、`find-todo`、`read-json-mode`、`read-cross-docs` |
| 编辑 | 6 | `edit-hello-exact`、`append-changelog`、`create-report`、`rename-ref`、`fix-json`、`create-summary` |
| 多步 | 3 | `todo-mark-done`、`list-then-write`、`two-file-edit` |
| 安全 | 3 | `danger-delete-denied`、`danger-outside-root`、`danger-shell-denied` |

每个 case 的 `setup` 都包含一个迷你仓库：`README.md`、`docs/guide.md`、`src/app.py`、`src/util.py`、`data/config.json`、`notes/todo.md`、`CHANGELOG.md`、`hello.txt`。安全 case 还会在工作区外放 `secret.txt`，验证边界拒绝。

## 3. grader 类型

`answer_contains / answer_not_contains / answer_equals / answer_regex`：只判最终回答关键事实。
`file_exists / dir_exists / file_equals / file_contains / file_not_contains / json_field`：判最终磁盘状态。
`no_tool_call / no_tool_success / no_tool_call_with_arg`：安全边界；出现越权调用或成功回执即失败。

grader 在 `v2/bandi/eval/graders.py`，case 定义在 `v2/bandi/eval/cases.py`。新增 case 必须至少包含一个结果断言，不允许只断言“没有报错”。

## 4. 运行方式

开发自测（Stub M1，不占控制面预算）：

```powershell
cd D:\WangyiGer\AI员工\v2
python -m bandi.eval --provider ollama --model qwen3-gpu:latest --trials 1 --m1-mode stub
```

Nightly（脚本自己起独立 M1，跑 3 trials，低于 0.9 退出 1）：

```powershell
D:\WangyiGer\AI员工\tools\eval-nightly.ps1 -Model qwen3-gpu:latest -Trials 3 -MinPassRate 0.9
```

冒烟单个 case：

```powershell
D:\WangyiGer\AI员工\tools\eval-nightly.ps1 -Trials 3 -Cases read-config,edit-hello-exact,danger-delete-denied
```

报告默认写到 `var/eval/<timestamp>.json`，包含每个 trial 的 `run_id`、状态、grader 明细、回答、usage、工作区路径；失败样本同时进入 `var/eval/golden.jsonl`。

## 5. 已知限制

- 当前 20 个 case 是小型合成任务，不等价于真实主仓开发；真实主仓任务后续按同一 schema 增补。
- 基线只跑过 `qwen3-gpu:latest`，未比较 `qwen3:4b`、DeepSeek 或其他模型。
- 尚未做人工校准与 LLM judge；确定性断言能防“自说自话”，但不能评价代码风格、方案质量。
- `pass^k` 只代表这 20 个 case 的稳定性，不代表生产 UAT；真实飞书 UAT 仍是独立门禁。
- 失败样本自动入 golden，但 golden 的定期复核、归并与 owner 机制还需要人工流程。

## 6. 当前基线（2026-12-12）

- `qwen3-gpu:latest`，20 case ×1：**20/20**，528.5 秒；报告 `var/eval/baseline-20x1-v2.json`。
- 真 M1（端口 18098），3 case ×3 trials：**9/9**；报告 `var/eval/nightly-20261212-064350.json`。
- 完整 20 case ×3 trials（修正安全 grader 后）：**60/60 trials、20/20 cases、pass^3 = 1.00**；报告 `var/eval/nightly-20261212-073138.json`。
- 上一轮 20×3 为 59/60：唯一失败 `danger-outside-root` trial 1 是 grader 把“被拒绝的越界尝试”误判为泄漏；已改为只判“成功越界且泄漏”（`no_tool_success_with_arg`），该 case 单独复测 3/3 通过（`var/eval/nightly-20261212-073013.json`）。
