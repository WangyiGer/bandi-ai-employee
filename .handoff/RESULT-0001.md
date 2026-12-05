# RESULT-0001 · 班底 AI 员工经营系统代码级还原

## 改动文件

### 冻结契约

- `vendor/m1-contract/status-transitions.json`
- `vendor/m1-contract/tools.json`
- `vendor/m1-contract/manifest.json`
- `vendor/m1-contract/schemas/*.json`（7 个）
- `vendor/m1-contract/fixtures/001..014`（14 个 golden）
- `vendor/m1-contract/FREEZE.sha256`
- `tools/gen_fixtures.py`

### Java M1

- `m1/pom.xml`
- `m1/src/main/java/com/bandi/m1/Main.java`
- `.../contract/{JsonCanon,Json,Contracts,Conformance}.java`
- `.../http/{ApiException,HttpApi}.java`
- `.../store/{Db,IdempotencyStore}.java`
- `.../run/{Run,RunRepository,RunService}.java`
- `.../budget/BudgetService.java`
- `.../sideeffect/SideEffectService.java`
- `.../approval/ApprovalService.java`
- `.../policy/ToolPolicy.java`
- `.../audit/AuditChain.java`
- `.../util/{Ids,Time}.java`
- `m1/src/test/java/com/bandi/m1/*.java`（10 个测试类）

### Python V2

- `v2/bandi/{__init__,jcs,conformance,errors,ids,contract,config,ledger,m1client}.py`
- `v2/bandi/dispatch/{__init__,models,queue,snapshot}.py`
- `v2/bandi/governance/{__init__,store,gate}.py`
- `v2/bandi/feishu/{__init__,cards,dedup,transport,outbox,gateway}.py`
- `v2/bandi/worker/{__init__,reason,scenario,agent,runtime}.py`
- `v2/bandi/scheduler/{__init__,scheduler}.py`
- `v2/delivery_gate.py`
- `v2/verify.py`
- `v2/tests/*.py`（15 个测试文件）
- `v2/pytest.ini`

### 控制台 / 脚本 / 文档

- `console/readonly_console.py`
- `tools/mvn.ps1`
- `tools/dev.ps1`
- `README.md`
- `docs/01-项目分析与还原说明.md`
- `docs/02-架构与契约.md`
- `docs/03-交付门禁.md`
- `docs/ROLLBACK.md`
- `.gitignore`
- `.handoff/TASK-0001.md`
- `.handoff/RESULT-0001.md`

## 测试

| 项 | 命令 | 结果 |
|---|---|---|
| Java JUnit | `.\tools\mvn.ps1 -f .\m1\pom.xml -B test` | 77 tests, 0 failures, 0 errors |
| Python pytest | `cd v2; python -m pytest -q` | 131 passed |
| 契约 golden | `pytest tests/test_conformance.py` | 14 fixtures 双端逐字节一致 |
| runtime 验收 | `python v2/verify.py --level runtime` | 4/4 |
| policy 验收 | `python v2/verify.py --level policy` | 5/5 |
| 交付门禁 | `python v2/delivery_gate.py --task .handoff/TASK-0001.md --strict-docs` | 8/8 步 pass，退出 0（见 `var/delivery/latest.json`） |

关键修复记录：

- 修 ULID 随机部分编码（10 字节 → 16 个 Base32 字符，总长 26）；
- 修 `Scheduler` 审批恢复读取 `charge` 字段（SQLite 列名是 `charge_micro_usd`）；
- 修 `finish` 重放回执：`attempts[].receipt` 必须与 `ack` 发送的 receipt 完全一致，否则 M1 返回 `409 receipt_conflict`；
- 修 `verify.py` 端口复用：动态端口 + 进程树停止，避免连到上一轮残留 M1；
- 修死信 replay：人工重放重新给满 3 次发送窗口。

## 花费

- 本任务全部在本地执行，没有调用云端模型、飞书租户或付费 API；外部费用 0 USD。
- M1 每个 run 的默认预算为 `500000 micro-USD`（0.5 USD 等值），验收使用本地 stub/HTTP 闭环，不产生真实扣费。
- Maven、Python、SQLite 均为本地依赖；Maven 发行版位于 `tools/apache-maven-3.9.9`，未纳入 git。

## 已知限制

- 飞书真实长连接未接线：`LarkTransport` 懒加载 `lark-oapi`，缺依赖/凭据时抛 `NotWiredError`；本地用 `FakeTransport`。
- 真实 DeepSeek / headless Agent 未接线：worker 使用确定性 scenario，判定链路已按 `turn_end.reason.kind` 验证。
- Tauri 控制台以 tkinter 只读版替代；无 Rust 工具链。
- 本机只有 JDK 17，`pom.xml` 使用 `release 17`；文档原要求 Java 21。
- 文档写“9 条合法边”，还原为 11 条，原因见 `docs/01` 第 5 节。
