"""跨 run 调度器：M1 只管单 run，V2 负责资源治理与跨 run 编排。"""

from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import config
from ..dispatch.models import Dispatch
from ..dispatch.queue import FileDispatchQueue
from ..dispatch.snapshot import budget_for, to_create_run
from ..feishu import cards
from ..feishu.outbox import CardOutbox
from ..governance.store import GovernanceStore
from ..worker import runtime as worker_runtime
from ..worker.scenario import default_scenario
from ..worker.tools.executor import ToolExecutor

CST = timezone(timedelta(hours=8))
TERMINAL = {"succeeded", "failed", "cancelled", "outcome_unknown", "degraded"}


class PendingStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.connection = sqlite3.connect(self.path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        with self._lock, self.connection:
            self.connection.execute("""
                CREATE TABLE IF NOT EXISTS pending_runs (
                  run_id TEXT PRIMARY KEY,
                  dispatch_id TEXT NOT NULL,
                  cursor INTEGER NOT NULL DEFAULT 0,
                  scenario_json TEXT NOT NULL,
                  charge_micro_usd INTEGER NOT NULL DEFAULT 0,
                  attempts_json TEXT NOT NULL DEFAULT '[]',
                  kind TEXT NOT NULL DEFAULT 'scenario',
                  agent_state_json TEXT,
                  created_at TEXT NOT NULL
                )
            """)
            columns = {row[1] for row in self.connection.execute(
                "PRAGMA table_info(pending_runs)")}
            if "kind" not in columns:
                self.connection.execute(
                    "ALTER TABLE pending_runs ADD COLUMN kind TEXT NOT NULL DEFAULT 'scenario'")
            if "agent_state_json" not in columns:
                self.connection.execute(
                    "ALTER TABLE pending_runs ADD COLUMN agent_state_json TEXT")

    def save(self, run_id: str, dispatch_id: str, cursor: int, scenario: dict,
             charge: int, attempts: list[dict]) -> None:
        with self._lock, self.connection:
            self.connection.execute("""
                INSERT OR REPLACE INTO pending_runs
                  (run_id, dispatch_id, cursor, scenario_json, charge_micro_usd,
                   attempts_json, kind, agent_state_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'scenario', NULL, ?)
            """, (run_id, dispatch_id, cursor, json.dumps(scenario, ensure_ascii=False),
                  charge, json.dumps(attempts, ensure_ascii=False),
                  datetime.now(CST).isoformat(timespec="seconds")))

    def save_agent(self, run_id: str, dispatch_id: str, state: dict,
                   charge: int, attempts: list[dict]) -> None:
        with self._lock, self.connection:
            self.connection.execute("""
                INSERT OR REPLACE INTO pending_runs
                  (run_id, dispatch_id, cursor, scenario_json, charge_micro_usd,
                   attempts_json, kind, agent_state_json, created_at)
                VALUES (?, ?, 0, '{}', ?, ?, 'agent', ?, ?)
            """, (run_id, dispatch_id, charge, json.dumps(attempts, ensure_ascii=False),
                  json.dumps(state, ensure_ascii=False),
                  datetime.now(CST).isoformat(timespec="seconds")))

    def get(self, run_id: str) -> dict | None:
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM pending_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["scenario"] = json.loads(item.pop("scenario_json"))
        item["attempts"] = json.loads(item.pop("attempts_json"))
        item["charge"] = int(item.get("charge_micro_usd") or 0)
        raw_state = item.pop("agent_state_json", None)
        item["agent_state"] = json.loads(raw_state) if raw_state else None
        item["kind"] = str(item.get("kind") or "scenario")
        return item

    def delete(self, run_id: str) -> None:
        with self._lock, self.connection:
            self.connection.execute("DELETE FROM pending_runs WHERE run_id = ?", (run_id,))

    def close(self) -> None:
        with self._lock:
            self.connection.close()


@dataclass
class RunContext:
    run_id: str
    dispatch: Dispatch
    scenario: dict[str, Any]
    charge: int
    attempts: list[dict]
    changes: list[str] = field(default_factory=list)


class Scheduler:
    def __init__(self, queue: FileDispatchQueue, client, gate, outbox: CardOutbox,
                 metrics: GovernanceStore, *, pool_size: int | None = None,
                 pending_store: PendingStore | None = None,
                 run_agent: bool = False, executor: ToolExecutor | None = None,
                 agent_worker=None):
        self.queue = queue
        self.client = client
        self.gate = gate
        self.outbox = outbox
        self.metrics = metrics
        self.pool_size = pool_size or config.POOL_SIZE
        self.pending = pending_store or PendingStore(config.SCHEDULER_DB)
        self.run_agent = run_agent
        self.executor = executor
        self.agent_worker = agent_worker
        self._agent_cancel_events: dict[str, threading.Event] = {}
        self._active: set[str] = set()
        self._used_slots: set[int] = set()
        self._lock = threading.RLock()
        self._run_slots = threading.BoundedSemaphore(max(1, self.pool_size))
        self._pool = ThreadPoolExecutor(
            max_workers=max(1, self.pool_size),
            thread_name_prefix="bandi-scheduler",
        )

    # ---------- 对外入口 ----------

    def tick(self) -> int:
        if self._halted():
            return 0
        claimed: list[tuple[Any, int]] = []
        with self._lock:
            while len(self._active) < self.pool_size:
                slot = self._free_slot()
                dispatch = self.queue.claim_next(slot)
                if dispatch is None:
                    break
                self._active.add(dispatch.dispatch_id)
                self._used_slots.add(slot)
                claimed.append((dispatch, slot))
        if not claimed:
            return 0

        futures = {}
        for dispatch, slot in claimed:
            try:
                futures[self._pool.submit(self._run_dispatch, dispatch, slot)] = (dispatch, slot)
            except RuntimeError:
                # Scheduler is closing; put the state back so a restart can recover.
                with self._lock:
                    self._active.discard(dispatch.dispatch_id)
                    self._used_slots.discard(slot)
                self.queue.mark_dead(dispatch.dispatch_id, "scheduler_closed")
        for future in as_completed(futures):
            future.result()
        return len(claimed)

    def _run_dispatch(self, dispatch: Dispatch, slot: int) -> None:
        try:
            with self._run_slots:
                self._execute(dispatch)
        except Exception as exc:  # noqa: BLE001 - 单张派单失败不拖垮调度器
            self.queue.mark_dead(dispatch.dispatch_id, f"{type(exc).__name__}: {exc}")
            self._notify(dispatch, cards.alert_card(None, "派单执行失败", str(exc)[:300]),
                         card_type="alert")
        finally:
            with self._lock:
                self._active.discard(dispatch.dispatch_id)
                self._used_slots.discard(slot)

    def close(self, *, wait: bool = True) -> None:
        self._pool.shutdown(wait=wait)
        self.pending.close()

    # ---------- 全局停止权 ----------

    def halt_state(self) -> dict[str, Any]:
        probe = getattr(self.client, "halt_state", None)
        if not callable(probe):
            return {"halted": False}
        return probe()

    def halt(self, operator: str, reason: str = "") -> dict[str, Any]:
        return self.client.halt(operator, reason)

    def resume(self, operator: str) -> dict[str, Any]:
        return self.client.resume(operator)

    def _halted(self) -> bool:
        """停机时不再从队列认领新派单；认领失败的探测不阻断调度。

        真正的准入由 M1 兜底：即使这里探测不到，create/start/tool-calls 仍会 409。
        """
        try:
            return bool(self.halt_state().get("halted"))
        except Exception:  # noqa: BLE001 - 探测失败不应让整个调度器停摆
            return False

    def run_until_idle(self, max_rounds: int = 20) -> int:
        total = 0
        for _ in range(max_rounds):
            processed = self.tick()
            total += processed
            if processed == 0:
                break
        return total

    def on_approval_resolved(self, run_id: str, approval_id: str, decision: str,
                             operator: str) -> dict[str, Any]:
        pending = self.pending.get(run_id)
        if pending is None:
            return {"run_id": run_id, "continued": False, "reason": "no_pending_run"}
        dispatch = self._find_dispatch(pending["dispatch_id"])
        if dispatch is None:
            self.pending.delete(run_id)
            return {"run_id": run_id, "continued": False, "reason": "dispatch_missing"}
        if decision != "approved":
            self.pending.delete(run_id)
            self.queue.mark_dead(dispatch.dispatch_id, f"approval denied by {operator}")
            self._record_usage(dispatch, "cancelled", 0, 0, 0)
            return {"run_id": run_id, "continued": False, "reason": "denied"}
        if str(pending.get("kind") or "scenario") == "agent":
            return self._resume_agent_approval(
                run_id, dispatch, pending, approval_id)
        self.queue.mark_running(dispatch.dispatch_id, slot=0)
        context = RunContext(
            run_id, dispatch, pending["scenario"], pending["charge"], pending["attempts"],
            changes=self._planned_changes(pending["scenario"]) if self.run_agent else [],
        )
        cursor = int(pending["cursor"])
        scenario_tools = self._tool_steps(context.scenario)
        tool = scenario_tools[cursor]
        with self._run_slots:
            try:
                response = self.client.tool_call(run_id, tool["tool"], tool.get("args") or {},
                                                 approval_id=approval_id)
                if response.get("decision") != "allowed":
                    self.queue.mark_waiting(dispatch.dispatch_id, run_id, approval_id)
                    return {"run_id": run_id, "continued": False, "reason": "still_waiting"}
                self._apply_tool(context, tool, response, approval_id=approval_id)
            except Exception as exc:  # noqa: BLE001 - 审批恢复失败也要收尾
                self._fail_run(run_id, started=True, context=context)
                self.queue.mark_dead(dispatch.dispatch_id, f"approval_resume_failed: {exc}")
                self._notify(dispatch, cards.alert_card(
                    run_id, "审批恢复执行失败", str(exc)[:300]), card_type="alert")
                return {"run_id": run_id, "continued": False, "reason": "execution_failed"}
            cursor += 1
            return self._advance(context, cursor)

    def _resume_agent_approval(self, run_id: str, dispatch: Dispatch,
                               pending: dict[str, Any], approval_id: str) -> dict[str, Any]:
        state = pending.get("agent_state")
        if not isinstance(state, dict) or not state.get("tool"):
            self.pending.delete(run_id)
            self.queue.mark_dead(dispatch.dispatch_id, "agent pending state missing")
            self._fail_run(run_id, started=True, context=None)
            return {"run_id": run_id, "continued": False, "reason": "pending_state_missing"}
        self.queue.mark_running(dispatch.dispatch_id, slot=0)
        context = RunContext(
            run_id, dispatch, {}, int(pending.get("charge") or 0),
            list(pending.get("attempts") or []), changes=[],
        )
        with self._run_slots:
            try:
                return self._advance_agent(context, state=state, approval_id=approval_id)
            except Exception as exc:  # noqa: BLE001 - approval resume must close the run
                self._fail_run(run_id, started=True, context=context)
                self.queue.mark_dead(dispatch.dispatch_id,
                                     f"agent_approval_resume_failed: {exc}")
                self._notify(dispatch, cards.alert_card(
                    run_id, "Agent 审批恢复失败", str(exc)[:300]), card_type="alert")
                return {"run_id": run_id, "continued": False,
                        "reason": "execution_failed"}

    def replay_dead(self, dispatch_id: str) -> dict[str, Any]:
        payload = self.queue.replay(dispatch_id)
        self.tick()
        return payload

    def recover_interrupted(self) -> dict[str, Any]:
        """重启后的保守恢复：只读 M1 状态，不自动重试可能已产生副作用的 run。

        - M1 终态：队列标 done；
        - M1 waiting_approval：队列标 awaiting_approval，等待人工审批；
        - M1 running/created 或不可达：标 dead，保留 run_id 供人工排查/取消，不自动 replay。
        """
        recovered: list[dict[str, Any]] = []
        for payload in self.queue.list_payloads("running"):
            dispatch = Dispatch.from_dict(payload["dispatch"])
            run_id = str((payload.get("_queue") or {}).get("run_id") or "")
            item = {"dispatch_id": dispatch.dispatch_id, "run_id": run_id}
            if not run_id:
                self.queue.mark_dead(dispatch.dispatch_id, "interrupted before run_id")
                item["result"] = "dead_no_run"
                recovered.append(item)
                continue
            try:
                view = self.client.get_run(run_id)
            except Exception as exc:  # noqa: BLE001
                self.queue.mark_dead(dispatch.dispatch_id, f"m1_unreachable: {type(exc).__name__}")
                item["result"] = "dead_m1_unreachable"
                recovered.append(item)
                continue
            status = str(view.get("status") or "")
            if status in TERMINAL:
                self.queue.mark_done(dispatch.dispatch_id, run_id)
                item["result"] = "done"
            elif status == "waiting_approval":
                approval_id = str((payload.get("_queue") or {}).get("approval_id")
                                  or view.get("approval_id") or "")
                self.queue.mark_waiting(dispatch.dispatch_id, run_id, approval_id)
                item["result"] = "waiting_approval"
            else:
                self.queue.mark_dead(dispatch.dispatch_id,
                                     f"interrupted_run_status={status}; manual replay required")
                item["result"] = "dead_interrupted"
            recovered.append(item)
        return {"recovered": recovered, "count": len(recovered)}

    # ---------- 执行 ----------

    def _execute(self, dispatch: Dispatch) -> None:
        if self.agent_worker is None and self.run_agent and self.executor is None:
            raise RuntimeError("real scheduler mode requires a ToolExecutor")
        request = to_create_run(dispatch)
        run = self.client.create_run(**request)
        run_id = str(run["run_id"])
        self.queue.update_run_id(dispatch.dispatch_id, run_id)
        started = False
        context: RunContext | None = None
        try:
            view = self.client.get_run(run_id)
            if view.get("status") in TERMINAL:
                self.queue.mark_done(dispatch.dispatch_id, run_id)
                return
            if view.get("status") == "created":
                self.client.start_run(run_id, f"start-{run_id}",
                                      reserve_micro_usd=budget_for(dispatch))
            started = True
            if self.agent_worker is not None:
                context = RunContext(
                    run_id, dispatch, {}, budget_for(dispatch), [], changes=[],
                )
                self._advance_agent(context)
                return
            scenario = default_scenario(dispatch)
            charge = min(budget_for(dispatch), 15000 + 5000 * len(self._tool_steps(scenario)))
            context = RunContext(
                run_id, dispatch, scenario, charge, [],
                changes=self._planned_changes(scenario) if self.run_agent else [],
            )
            self._advance(context, 0)
        except Exception:
            self._fail_run(run_id, started=started, context=context)
            raise

    def _advance_agent(self, context: RunContext, *,
                       state: dict[str, Any] | None = None,
                       approval_id: str | None = None) -> dict[str, Any]:
        """Run/resume the real AgentLoop on the M1 run created above."""
        cancel_event = threading.Event()
        self._agent_cancel_events[context.run_id] = cancel_event
        try:
            if state is None:
                result = self.agent_worker.run(
                    context.dispatch, self.client, context.run_id,
                    cancel_event=cancel_event,
                )
            else:
                result = self.agent_worker.resume(
                    context.dispatch, self.client, context.run_id, state,
                    approval_id=approval_id, cancel_event=cancel_event,
                )
        finally:
            self._agent_cancel_events.pop(context.run_id, None)

        if result.pending:
            pending_tool = str(result.pending.get("tool") or "")
            pending_approval = str(result.pending.get("approval_id") or "")
            self.pending.save_agent(
                context.run_id, context.dispatch.dispatch_id, result.pending,
                context.charge, result.attempts,
            )
            self.queue.mark_waiting(
                context.dispatch.dispatch_id, context.run_id, pending_approval)
            self._notify(context.dispatch, cards.approval_card(
                context.run_id, pending_approval, pending_tool,
                context.dispatch.task_title()), card_type="approval")
            return {"run_id": context.run_id, "status": "waiting_approval",
                    "approval_id": pending_approval}

        if not result.known_reason:
            self._notify(context.dispatch, cards.alert_card(
                context.run_id, "未知 turn_end.reason", result.reason_kind), card_type="alert")

        view = self.client.get_run(context.run_id)
        status = str(view.get("status") or "")
        outcome = str(result.outcome or "failed")
        charge = min(max(0, int(context.charge)),
                     max(0, int(result.usage.cost_micro_usd)))
        if status not in TERMINAL:
            if outcome == "cancelled":
                self.client.cancel_run(
                    context.run_id, f"agent-cancel-{context.run_id}", "agent_cancelled")
            else:
                self.client.finish_run(
                    context.run_id, f"agent-finish-{context.run_id}", outcome,
                    charge, result.attempts,
                )
            view = self.client.get_run(context.run_id)

        self.queue.mark_done(context.dispatch.dispatch_id, context.run_id)
        self.pending.delete(context.run_id)
        self._record_usage(context.dispatch, str(view.get("status") or outcome),
                           charge, len(result.attempts),
                           result.usage.prompt_tokens + result.usage.completion_tokens)
        self._notify(context.dispatch, cards.result_card(view, {
            "changes": self._changes_from_events(result.events),
            "tests": {
                "summary": "真实 Agent 执行；测试结果以工具回执为准",
                "ok": None,
            },
        }))
        return {"run_id": context.run_id, "status": view.get("status") or outcome}

    @staticmethod
    def _changes_from_events(events: list[dict[str, Any]]) -> list[str]:
        changes: list[str] = []
        for event in events or []:
            if event.get("type") != "tool_call" or event.get("tool") != "fs.write":
                continue
            args = event.get("args") if isinstance(event.get("args"), dict) else {}
            path = str(args.get("path") or "")
            if path and path not in changes:
                changes.append(path)
        return changes

    def _advance(self, context: RunContext, cursor: int) -> dict[str, Any]:
        tools = self._tool_steps(context.scenario)
        while cursor < len(tools):
            tool = tools[cursor]
            response = self.client.tool_call(context.run_id, tool["tool"], tool.get("args") or {})
            if response.get("decision") == "approval_required":
                approval_id = str(response.get("approval_id"))
                self.pending.save(context.run_id, context.dispatch.dispatch_id, cursor,
                                  context.scenario, context.charge, context.attempts)
                self.queue.mark_waiting(context.dispatch.dispatch_id, context.run_id, approval_id)
                self._notify(context.dispatch, cards.approval_card(
                    context.run_id, approval_id, tool["tool"], context.dispatch.task_title()),
                    card_type="approval")
                return {"run_id": context.run_id, "status": "waiting_approval",
                        "approval_id": approval_id}
            if response.get("decision") != "allowed":
                raise RuntimeError(f"tool denied by PEP: {response}")
            self._apply_tool(context, tool, response)
            cursor += 1

        result = worker_runtime.run_scenario(context.scenario) if self.run_agent else None
        outcome = result.outcome if result is not None else "succeeded"
        if result is not None and not result.known_reason:
            self._notify(context.dispatch, cards.alert_card(
                context.run_id, "未知 turn_end.reason", result.reason_kind), card_type="alert")
        finish = self.client.finish_run(
            context.run_id, f"finish-{context.run_id}", outcome,
            context.charge, context.attempts,
        )
        view = self.client.get_run(context.run_id)
        self.queue.mark_done(context.dispatch.dispatch_id, context.run_id)
        self.pending.delete(context.run_id)
        self._record_usage(context.dispatch, outcome, finish.get("spent_micro_usd", context.charge),
                           len(context.attempts), 0)
        self._notify(context.dispatch, cards.result_card(view, {
            "changes": context.changes,
            "tests": {"summary": (
                "未运行测试（确定性场景）" if self.run_agent
                else "模拟执行，未运行测试"
            ), "ok": None},
        }))
        return {"run_id": context.run_id, "status": outcome, "finish": finish}

    def _apply_tool(self, context: RunContext, tool: dict, response: dict,
                    approval_id: str | None = None) -> None:
        tool_name = str(tool["tool"])
        args = tool.get("args") or {}
        if self.run_agent:
            if self.executor is None:
                raise RuntimeError("real scheduler mode requires a ToolExecutor")
            result = self.executor.execute(
                tool_name, args, approval_id=approval_id or response.get("approval_id"))
            if not result.ok:
                raise RuntimeError(f"tool {tool_name} failed: {result.error}")
            receipt = {
                "ok": True,
                "tool": tool_name,
                "output": result.output[:2000],
                "metadata": result.metadata,
            }
        else:
            receipt = {"ok": True, "tool": tool_name, "simulated": True}
        self._ack(context, response, receipt)
        context.attempts.append({"attempt_no": response["attempt_no"],
                                 "tool": tool_name, "receipt": receipt})

    def _ack(self, context: RunContext, response: dict, receipt: dict | None = None) -> None:
        attempt_no = int(response["attempt_no"])
        self.client.ack_tool(context.run_id, attempt_no,
                             receipt or {"ok": True})

    def _fail_run(self, run_id: str, *, started: bool,
                  context: RunContext | None) -> None:
        """Best-effort reconciliation after a scheduler failure.

        A failed dispatch must never leave M1 in running/created with reserved
        budget just because the queue was moved to dead.
        """
        try:
            view = self.client.get_run(run_id)
            status = str(view.get("status") or "")
            if status in TERMINAL:
                return
            if status == "created":
                self.client.start_run(run_id, f"fail-start-{run_id}", reserve_micro_usd=0)
                status = "running"
            attempts = list(context.attempts) if context is not None else []
            if status == "waiting_approval":
                self.client.cancel_run(run_id, f"fail-cancel-{run_id}", "scheduler_error")
            else:
                self.client.finish_run(run_id, f"fail-finish-{run_id}", "failed", 0, attempts)
        except Exception:  # noqa: BLE001 - 收尾不能覆盖原始异常
            pass

    def _planned_changes(self, scenario: dict) -> list[str]:
        changes: list[str] = []
        for tool in self._tool_steps(scenario):
            if tool.get("tool") != "fs.write":
                continue
            path = str((tool.get("args") or {}).get("path") or "")
            if path.startswith("var/v2/work/") and path not in changes:
                changes.append(path)
        return changes

    def _record_usage(self, dispatch: Dispatch, outcome: str, cost: int,
                      attempts: int, tokens: int) -> None:
        today = datetime.now(CST).date().isoformat()
        self.metrics.record_usage(
            dispatch.assignee, today, runs=1,
            input_tokens=tokens, output_tokens=0,
            cost_micro_usd=max(0, int(cost)),
            rejected=outcome in ("failed", "outcome_unknown"),
        )

    def _notify(self, dispatch: Dispatch, card: dict, *, card_type: str = "result") -> None:
        self.outbox.send(dispatch.requester, card, card_type=card_type, run_id=None)

    def _find_dispatch(self, dispatch_id: str) -> Dispatch | None:
        payload = self.queue.find(dispatch_id)
        if payload is None:
            return None
        return Dispatch.from_dict(payload["dispatch"])

    @staticmethod
    def _tool_steps(scenario: dict) -> list[dict]:
        return [step for step in scenario.get("steps") or [] if step.get("type") == "tool"]

    def _free_slot(self) -> int:
        for slot in range(self.pool_size):
            if slot not in self._used_slots:
                return slot
        return 0
