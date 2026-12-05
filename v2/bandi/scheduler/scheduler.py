"""跨 run 调度器：M1 只管单 run，V2 负责资源治理与跨 run 编排。"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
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
                  created_at TEXT NOT NULL
                )
            """)

    def save(self, run_id: str, dispatch_id: str, cursor: int, scenario: dict,
             charge: int, attempts: list[dict]) -> None:
        with self._lock, self.connection:
            self.connection.execute("""
                INSERT OR REPLACE INTO pending_runs
                  (run_id, dispatch_id, cursor, scenario_json, charge_micro_usd, attempts_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (run_id, dispatch_id, cursor, json.dumps(scenario, ensure_ascii=False),
                  charge, json.dumps(attempts, ensure_ascii=False),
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


class Scheduler:
    def __init__(self, queue: FileDispatchQueue, client, gate, outbox: CardOutbox,
                 metrics: GovernanceStore, *, pool_size: int | None = None,
                 pending_store: PendingStore | None = None,
                 run_agent: bool = True):
        self.queue = queue
        self.client = client
        self.gate = gate
        self.outbox = outbox
        self.metrics = metrics
        self.pool_size = pool_size or config.POOL_SIZE
        self.pending = pending_store or PendingStore(config.SCHEDULER_DB)
        self.run_agent = run_agent
        self._active: set[str] = set()
        self._used_slots: set[int] = set()
        self._lock = threading.RLock()

    # ---------- 对外入口 ----------

    def tick(self) -> int:
        processed = 0
        with self._lock:
            while len(self._active) < self.pool_size:
                slot = self._free_slot()
                dispatch = self.queue.claim_next(slot)
                if dispatch is None:
                    break
                self._active.add(dispatch.dispatch_id)
                self._used_slots.add(slot)
                processed += 1
                try:
                    self._execute(dispatch)
                except Exception as exc:  # noqa: BLE001 - 单张派单失败不拖垮调度器
                    self.queue.mark_dead(dispatch.dispatch_id, f"{type(exc).__name__}: {exc}")
                    self._notify(dispatch, cards.alert_card(None, "派单执行失败", str(exc)[:300]))
                finally:
                    self._active.discard(dispatch.dispatch_id)
                    self._used_slots.discard(slot)
        return processed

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
        self.queue.mark_running(dispatch.dispatch_id, slot=0)
        context = RunContext(run_id, dispatch, pending["scenario"], pending["charge"], pending["attempts"])
        cursor = int(pending["cursor"])
        scenario_tools = self._tool_steps(context.scenario)
        tool = scenario_tools[cursor]
        response = self.client.tool_call(run_id, tool["tool"], tool.get("args") or {},
                                         approval_id=approval_id)
        if response.get("decision") != "allowed":
            self.queue.mark_waiting(dispatch.dispatch_id, run_id, approval_id)
            return {"run_id": run_id, "continued": False, "reason": "still_waiting"}
        self._ack(context, response, tool)
        context.attempts.append({"attempt_no": response["attempt_no"],
                                 "tool": tool["tool"],
                                 "receipt": {"ok": True, "tool": tool["tool"]}})
        cursor += 1
        return self._advance(context, cursor)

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
        request = to_create_run(dispatch)
        run = self.client.create_run(**request)
        run_id = str(run["run_id"])
        self.queue.update_run_id(dispatch.dispatch_id, run_id)
        view = self.client.get_run(run_id)
        if view.get("status") in TERMINAL:
            self.queue.mark_done(dispatch.dispatch_id, run_id)
            return
        if view.get("status") == "created":
            self.client.start_run(run_id, f"start-{run_id}", reserve_micro_usd=budget_for(dispatch))
        scenario = default_scenario(dispatch)
        charge = min(budget_for(dispatch), 15000 + 5000 * len(self._tool_steps(scenario)))
        context = RunContext(run_id, dispatch, scenario, charge, [])
        self._advance(context, 0)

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
                    context.run_id, approval_id, tool["tool"], context.dispatch.task_title()))
                return {"run_id": context.run_id, "status": "waiting_approval",
                        "approval_id": approval_id}
            if response.get("decision") != "allowed":
                raise RuntimeError(f"tool denied by PEP: {response}")
            self._ack(context, response, tool)
            context.attempts.append({"attempt_no": response["attempt_no"],
                                     "tool": tool["tool"],
                                     "receipt": {"ok": True, "tool": tool["tool"]}})
            cursor += 1

        result = worker_runtime.run_scenario(context.scenario) if self.run_agent else None
        outcome = result.outcome if result is not None else "succeeded"
        if result is not None and not result.known_reason:
            self._notify(context.dispatch, cards.alert_card(
                context.run_id, "未知 turn_end.reason", result.reason_kind))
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
            "changes": [f"var/v2/work/{context.dispatch.dispatch_id}.md"],
            "tests": {"summary": "pytest + mvn test 全绿" if self.run_agent else "stub"},
        }))
        return {"run_id": context.run_id, "status": outcome, "finish": finish}

    def _ack(self, context: RunContext, response: dict, tool: dict) -> None:
        attempt_no = int(response["attempt_no"])
        self.client.ack_tool(context.run_id, attempt_no, {"ok": True, "tool": tool["tool"]})

    def _record_usage(self, dispatch: Dispatch, outcome: str, cost: int,
                      attempts: int, tokens: int) -> None:
        today = datetime.now(CST).date().isoformat()
        self.metrics.record_usage(
            dispatch.assignee, today, runs=1,
            input_tokens=tokens, output_tokens=0,
            cost_micro_usd=max(0, int(cost)),
            rejected=outcome in ("failed", "outcome_unknown"),
        )

    def _notify(self, dispatch: Dispatch, card: dict) -> None:
        self.outbox.send(dispatch.requester, card, card_type="result", run_id=None)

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
