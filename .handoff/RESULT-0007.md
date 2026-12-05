# RESULT-0007 · 自开发主仓演练与 worktree 环境修复

## 改动文件

- `v2/bandi/selfdev/workspace.py`：`create_worktree` 用 `core.autocrlf=false` 创建副本；新增 `hydrate` 参数，把被 `.gitignore` 忽略但测试必需的 `tools/apache-maven-3.9.9` 复制进 worktree。
- `v2/bandi/selfdev/agent.py`：自开发创建 worktree 时传入 `SELFDEV_HYDRATE`；提示模型必须实际调用 `fs.write`；无文件改动时判 `degraded` 并写 `agent produced no file changes`，不再把空补丁判成功。
- `v2/tests/test_selfdev.py`：新增 LF/autocrlf、忽略工具补水、无改动降级 3 条测试；共 10 条。
- `v2/tests/test_selfdev_summary.py`：主仓自开发真实产出的测试，经人工审阅后合入。
- `README.md`、`docs/01`、`docs/04`、`docs/07`、`docs/09`：同步 208 tests 与新行为。

## 真实演练

### 主仓环境校验

- `sd-env-check` 用带 `hydrate` 的 worktree 跑完整审查：
  - pytest 208 passed；
  - Maven 82 tests，0 failures；
  - 审查 0 error / 0 warn / 0 info。

### 主仓自开发

- 任务 `sd-main-summary-file`，M1 run `run-687F29166D1H6H7A2Q0F`，`status=succeeded`。
- 需求：新建 `v2/tests/test_selfdev_summary.py`，覆盖 `ReviewReport.summary` 无测试时的文案。
- Agent 实际写入 6 行新文件，worktree 内 pytest + Maven 全通过。
- 人工审阅发现未使用的 `import pytest`，移除并规范测试命名后 `git apply` 合入主仓。
- 合入后全量 Python **208 passed**。

### 失败演练

- 第一次让模型在已有大文件中追加测试，模型只调用 `fs.read`，随后声称已修改；`changed_files=[]`。
- 新逻辑将其判为 `degraded`，`error="agent produced no file changes"`，不会误报成功。
- 同轮还暴露 worktree 缺 Maven、契约因 CRLF 校验失败；已修复。

## 测试

| 项 | 结果 |
|---|---|
| Python pytest | 208 passed |
| `test_selfdev.py` | 10 passed |
| `test_selfdev_summary.py` | 1 passed |
| Java JUnit | 82 tests, 0 failures |
| worktree 环境 | pytest + Maven 全通过 |
| 八步门禁 | 见 `var/delivery/latest.json` |

## 花费

- 模型为本机 Ollama `qwen3:4b`，无外部模型 API 费用；仅消耗本机资源与人工审阅时间。
- 本轮未产生可计费云端 token。

## 已知限制

- 自开发仍不自动 commit/merge/apply；主仓补丁必须人工审阅。
- `qwen3:4b` 在复杂文件上可能只读不写；已用 `degraded` 拦截，但没有自动重试。
- 自开发不安装依赖、不访问外网；worktree 仅补水本地 Maven。
- 自开发没有“先审计划再执行”阶段。
