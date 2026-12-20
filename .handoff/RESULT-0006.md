# RESULT-0006 · 自查与自开发

## 改动文件

- `v2/bandi/selfdev/review.py`：确定性审查器；语法、裸 except、shell=True、eval/exec、pickle、硬编码密钥、R2 单入口、TODO 注释、diff 空白错误；可选 pytest/Maven；输出 JSON/Markdown。
- `v2/bandi/selfdev/workspace.py`：`git worktree` 隔离、clean 主工作区校验、`git add -A` 后捕获 `changes.patch`、worktree 清理。
- `v2/bandi/selfdev/agent.py`：自开发 runner；M1 run 使用 `source=desktop`；安全工具白名单；失败时清理无主 worktree；不自动 commit/apply。
- `v2/bandi/selfdev/__main__.py`：`review` / `develop` / `worktrees` CLI。
- `v2/bandi/selfdev/__init__.py`：导出审查、worktree、自开发 API。
- `v2/bandi/local_web.py`：任务表 `mode` 迁移；`task/review/develop` 分支；`review` 强制只读且不创建 M1 run；`POST /api/tasks` 接收 `mode`。
- `v2/bandi/web/index.html`：模式下拉、任务模式标签、审查/自开发详情渲染、非 task 模式自动锁定写/危险开关。
- `v2/tests/test_selfdev.py`：7 条；含真实 worktree、审查规则、失败清理、fake provider 自开发。
- `v2/tests/test_local_web.py`：新增 review/develop 两条。
- `v2/tests/test_delivery_gate.py`：私钥夹具改为拼接，避免自审查器误报。
- `README.md`、`docs/01`、`docs/04`、`docs/07`、`docs/09`：能力说明、计数同步、验收记录。

## 已验证

### 全仓审查

- 命令：`python -m bandi.selfdev review --root bandi-ai-employee --json --out bandi-ai-employee\var\selfdev\review-latest`
- 结果：0 error / 0 warn / 0 info；pytest 与 Maven 均通过。
- 报告：`var/selfdev/review-latest/review.json`、`review.md`。

### 本地 Web 审查模式

- 主 Web：`127.0.0.1:18888`，新代码已重启加载。
- 任务：`task-979677c7bcd6`，`mode=review`，`status=succeeded`。
- 摘要：`审查通过：0 条提示，2 组测试通过`；tests `pytest:true`、`mvn-test:true`。
- 无头 Chrome（CDP）：`#mode` 为 `task/review/develop`；详情标题“审查详情”，`.test-line` 2 条，`.finding` 0 条；未使用桌面控制或全屏截图。

### 真实自开发

- 仓库：`bandi-ai-employee\var\selfdev-demo\repo`（commit `3bf0dd1`）。
- 模型：本机 Ollama `qwen3:4b`；M1：真实 HTTP `127.0.0.1:18080`。
- `task_id=sd-demo-real`，`run_id=run-7A4S3N631V1Z4J0J2Y64`，`status=succeeded`。
- 需求：在 `v2/bandi/calc.py` 新增 `multiply(a, b)`，保持 `add` 不变。
- 补丁：只改 `v2/bandi/calc.py`，3 行新增；`var/selfdev-demo/run/changes.patch`。
- 主工作区：临时仓的 `calc.py` 未被改写，证明写入只发生在 worktree。

## 测试

| 项 | 结果 |
|---|---|
| Python pytest | 204 passed |
| `test_selfdev.py` + `test_local_web.py` | 21 passed |
| Java JUnit | 82 tests, 0 failures, 0 errors |
| 全仓自查 | 0 error / 0 warn / 0 info |
| 八步门禁 | 见 `var/delivery/latest.json` |

## 花费

- 模型为本机 Ollama `qwen3:4b`，无外部模型 API 费用；仅消耗本机 CPU/GPU 与人工验证时间。
- 本轮未产生可计费云端 token。

## 已知限制

- 自开发不自动 commit/merge/apply；补丁必须人工审阅后合入。
- 自开发没有“先审计划再执行”阶段；当前是先执行、后审 diff。
- 自开发不安装依赖、不访问外网；需要新依赖时由人预先安装。
- `qwen3:4b` 只适合最小改动；复杂重构需更强模型或人工拆分任务。
- 本地 Web 无登录体系，仅监听 `127.0.0.1`。
- 主仓真实自开发尚未作为日常流程运行；本次真实验证在临时仓完成。
