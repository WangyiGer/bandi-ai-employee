"""M1 HTTP 客户端：标准库 urllib，零三方依赖；默认 stub，显式切换才连真控制面。"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import config
from .errors import ConflictError, LocalInputError, M1InteractionError, NotFoundError

logger = logging.getLogger(__name__)


def _parse_body(raw: bytes) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise M1InteractionError(f"invalid JSON from M1: {exc}") from exc
    if not isinstance(value, dict):
        raise M1InteractionError("M1 returned a non-object JSON body")
    return value


class HttpM1Client:
    def __init__(self, base_url: str | None = None, timeout: float | None = None,
                 token: str | None = None):
        self.base_url = (base_url or config.M1_URL).rstrip("/")
        self.timeout = timeout or config.M1_TIMEOUT
        self.token = (config.M1_TOKEN if token is None else token).strip()

    def _request(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        data = None
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        request = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.status, _parse_body(response.read())
        except urllib.error.HTTPError as exc:
            body = _parse_body(exc.read())
            message = str(body.get("message") or body.get("error") or exc.reason)
            code = str(body.get("error") or "")
            if exc.code == 404:
                raise NotFoundError(message, status=exc.code, code=code, body=body) from exc
            if exc.code == 409:
                raise ConflictError(message, status=exc.code, code=code, body=body) from exc
            raise M1InteractionError(message, status=exc.code, code=code, body=body) from exc
        except urllib.error.URLError as exc:
            raise M1InteractionError(f"cannot reach M1 at {self.base_url}: {exc.reason}") from exc

    def health(self) -> dict:
        return self._request("GET", "/health")[1]

    def halt(self, operator: str, reason: str = "") -> dict:
        """全局停止权：只冻结新工作，不会取消在途 run。"""
        return self._request("POST", "/admin/halt",
                             {"operator": operator, "reason": reason})[1]

    def resume(self, operator: str) -> dict:
        return self._request("POST", "/admin/resume", {"operator": operator})[1]

    def halt_state(self) -> dict:
        return self._request("GET", "/admin/halt")[1]

    def create_run(self, idempotency_key: str, dispatch_id: str, assignee: str,
                   capability_tier: int, budget_micro_usd: int,
                   contract_version: str | None = None, source: str | None = None,
                   priority: int | None = None, capabilities: dict | None = None) -> dict:
        if not idempotency_key:
            raise LocalInputError("idempotency_key is required")
        payload = {
            "idempotency_key": idempotency_key,
            "dispatch_id": dispatch_id,
            "assignee": assignee,
            "capability_tier": int(capability_tier),
            "budget_micro_usd": int(budget_micro_usd),
        }
        if contract_version:
            payload["contract_version"] = contract_version
        if source:
            payload["source"] = source
        if priority is not None:
            payload["priority"] = int(priority)
        if capabilities is not None:
            payload["capabilities"] = capabilities
        return self._request("POST", "/runs", payload)[1]

    def get_run(self, run_id: str) -> dict:
        return self._request("GET", f"/runs/{urllib.parse.quote(run_id)}")[1]

    def start_run(self, run_id: str, idempotency_key: str,
                  reserve_micro_usd: int | None = None) -> dict:
        payload: dict[str, Any] = {"idempotency_key": idempotency_key}
        if reserve_micro_usd is not None:
            payload["reserve_micro_usd"] = int(reserve_micro_usd)
        return self._request("POST", f"/runs/{urllib.parse.quote(run_id)}/start", payload)[1]

    def resume_run(self, run_id: str, idempotency_key: str,
                   from_seq: int | None = None) -> dict:
        payload: dict[str, Any] = {"idempotency_key": idempotency_key}
        if from_seq is not None:
            payload["from_seq"] = int(from_seq)
        return self._request("POST", f"/runs/{urllib.parse.quote(run_id)}/resume", payload)[1]

    def finish_run(self, run_id: str, idempotency_key: str, outcome: str,
                   charge_micro_usd: int, attempts: list[dict]) -> dict:
        payload = {
            "idempotency_key": idempotency_key,
            "outcome": outcome,
            "charge_micro_usd": int(charge_micro_usd),
            "attempts": attempts,
        }
        return self._request("POST", f"/runs/{urllib.parse.quote(run_id)}/finish", payload)[1]

    def cancel_run(self, run_id: str, idempotency_key: str, reason: str = "manual_cancel") -> dict:
        return self._request("POST", f"/runs/{urllib.parse.quote(run_id)}/cancel",
                             {"idempotency_key": idempotency_key, "reason": reason})[1]

    def tool_call(self, run_id: str, tool: str, args: dict | None = None,
                  approval_id: str | None = None) -> dict:
        payload: dict[str, Any] = {"tool": tool, "args": args or {}}
        if approval_id:
            payload["approval_id"] = approval_id
        return self._request("POST", f"/runs/{urllib.parse.quote(run_id)}/tool-calls", payload)[1]

    def ack_tool(self, run_id: str, attempt_no: int, receipt: dict) -> dict:
        return self._request(
            "POST",
            f"/runs/{urllib.parse.quote(run_id)}/tool-calls/{int(attempt_no)}/ack",
            {"receipt": receipt},
        )[1]

    def resolve_approval(self, run_id: str, approval_id: str, decision: str,
                         operator: str, idempotency_key: str,
                         edited_args: dict | None = None) -> dict:
        payload = {
            "approval_id": approval_id,
            "decision": decision,
            "operator": operator,
            "idempotency_key": idempotency_key,
        }
        if edited_args is not None:
            payload["edited_args"] = edited_args
        return self._request(
            "POST",
            f"/approvals/{urllib.parse.quote(run_id)}/resolve",
            payload,
        )[1]

    def audit(self, run_id: str) -> dict:
        return self._request("GET", f"/runs/{urllib.parse.quote(run_id)}/audit")[1]

    def list_runs(self, since: str | None = None, status: str | None = None) -> list[dict] | None:
        """Optional 语义：端点未落地返回 None，真的没有 run 才返回 []。"""
        query = {}
        if since:
            query["since"] = since
        if status:
            query["status"] = status
        suffix = ("?" + urllib.parse.urlencode(query)) if query else ""
        try:
            _, body = self._request("GET", "/runs" + suffix)
        except NotFoundError:
            return None
        except M1InteractionError as exc:
            if exc.status in (404, 501):
                return None
            raise
        runs = body.get("runs")
        if runs is None:
            return None
        if not isinstance(runs, list):
            raise M1InteractionError("M1 list response missing runs array")
        return runs


class StubM1Client:
    """确定性测试替身：默认模式；不参与生产闭环，不复制状态机。"""

    def __init__(self):
        self.runs: dict[str, dict] = {}
        self.keys: dict[str, str] = {}
        self.approvals: dict[str, dict] = {}
        self.control: dict = {"halted": False, "events": 0}
        self.tainted: set[str] = set()
        self._seq = 0

    def _next(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-stub-{self._seq:04d}"

    def health(self) -> dict:
        return {"status": "ok", "contract_version": "v0.5.1", "mode": "stub"}

    def halt(self, operator: str, reason: str = "") -> dict:
        changed = not self.control.get("halted", False)
        self.control = {"halted": True, "last_action": "halt", "operator": operator,
                        "reason": reason, "since": "2026-12-05T00:00:00+08:00",
                        "events": int(self.control.get("events") or 0) + (1 if changed else 0)}
        return {"changed": changed, "state": dict(self.control)}

    def resume(self, operator: str) -> dict:
        changed = bool(self.control.get("halted", False))
        self.control = {"halted": False, "last_action": "resume", "operator": operator,
                        "reason": "", "since": "2026-12-05T00:00:00+08:00",
                        "events": int(self.control.get("events") or 0) + (1 if changed else 0)}
        return {"changed": changed, "state": dict(self.control)}

    def halt_state(self) -> dict:
        return dict(self.control)

    def create_run(self, idempotency_key: str, dispatch_id: str, assignee: str,
                   capability_tier: int, budget_micro_usd: int,
                   contract_version: str | None = None, source: str | None = None,
                   priority: int | None = None, capabilities: dict | None = None) -> dict:
        if not idempotency_key:
            raise LocalInputError("idempotency_key is required")
        if self.control.get("halted"):
            raise ConflictError("control plane is halted", status=409, code="halted")
        if idempotency_key in self.keys:
            run_id = self.keys[idempotency_key]
            return {"run_id": run_id, "status": self.runs[run_id]["status"],
                    "created": False, "idempotency_key": idempotency_key}
        run_id = self._next("run")
        self.keys[idempotency_key] = run_id
        self.runs[run_id] = {
            "run_id": run_id,
            "status": "created",
            "assignee": assignee,
            "capability_tier": capability_tier,
            "budget": {"limit": budget_micro_usd, "spent": 0, "reserved": 0,
                       "remaining": budget_micro_usd},
            "last_event_seq": 1,
            "audit_head": "0" * 64,
            "contract_version": contract_version or "v0.5.1",
            "created_at": "2026-12-05T00:00:00+08:00",
            "updated_at": "2026-12-05T00:00:00+08:00",
        }
        if capabilities is not None:
            self.runs[run_id]["capabilities"] = dict(capabilities)
        return {"run_id": run_id, "status": "created", "created": True,
                "idempotency_key": idempotency_key}

    def get_run(self, run_id: str) -> dict:
        if run_id not in self.runs:
            raise NotFoundError("run not found", status=404, code="run_not_found")
        return dict(self.runs[run_id])

    def start_run(self, run_id: str, idempotency_key: str,
                  reserve_micro_usd: int | None = None) -> dict:
        if self.control.get("halted"):
            raise ConflictError("control plane is halted", status=409, code="halted")
        run = self.get_run(run_id)
        if run["status"] not in ("created", "paused"):
            raise ConflictError("illegal transition", status=409, code="illegal_transition")
        reserve = reserve_micro_usd if reserve_micro_usd is not None else run["budget"]["remaining"]
        run["status"] = "running"
        run["budget"]["reserved"] = reserve
        run["budget"]["remaining"] = run["budget"]["limit"] - run["budget"]["spent"] - reserve
        self.runs[run_id] = run
        return {"run_id": run_id, "status": "running",
                "allowed_tools": ["fs.read", "fs.write", "shell.test"],
                "budget": run["budget"]}

    def resume_run(self, run_id: str, idempotency_key: str, from_seq: int | None = None) -> dict:
        run = self.get_run(run_id)
        if run["status"] in ("succeeded", "failed", "cancelled", "outcome_unknown", "degraded"):
            raise ConflictError("run is already terminal", status=409, code="already_terminal")
        return {"run_id": run_id, "status": "running", "resumed_from_seq": run["last_event_seq"]}

    def finish_run(self, run_id: str, idempotency_key: str, outcome: str,
                   charge_micro_usd: int, attempts: list[dict]) -> dict:
        run = self.get_run(run_id)
        run["status"] = outcome
        run["budget"]["spent"] += charge_micro_usd
        run["budget"]["reserved"] = 0
        run["budget"]["remaining"] = run["budget"]["limit"] - run["budget"]["spent"]
        run["last_event_seq"] += 1
        run["audit_head"] = f"{run['last_event_seq']:064x}"
        self.runs[run_id] = run
        return {"run_id": run_id, "status": outcome, "spent_micro_usd": run["budget"]["spent"],
                "audit_head": run["audit_head"]}

    def cancel_run(self, run_id: str, idempotency_key: str, reason: str = "manual_cancel") -> dict:
        run = self.get_run(run_id)
        run["status"] = "cancelled"
        run["budget"]["reserved"] = 0
        self.runs[run_id] = run
        return {"run_id": run_id, "status": "cancelled", "released_micro_usd": 0}

    def tool_call(self, run_id: str, tool: str, args: dict | None = None,
                  approval_id: str | None = None) -> dict:
        self.get_run(run_id)
        if self.control.get("halted"):
            raise ConflictError("control plane is halted", status=409, code="halted")
        if (approval_id is None and tool in ("http.get", "mail.send")
                and run_id in self.tainted):
            approval_id = self._next("apv")
            self.approvals[approval_id] = {"run_id": run_id, "decision": "pending"}
            self.runs[run_id]["status"] = "waiting_approval"
            return {"decision": "approval_required", "run_id": run_id, "tool": tool,
                    "approval_id": approval_id, "run_status": "waiting_approval",
                    "reason": "run_tainted_egress"}
        if approval_id is None and tool in ("fs.delete", "shell.exec", "mail.send", "db.drop"):
            approval_id = self._next("apv")
            self.approvals[approval_id] = {"run_id": run_id, "decision": "pending"}
            self.runs[run_id]["status"] = "waiting_approval"
            return {"decision": "approval_required", "run_id": run_id, "tool": tool,
                    "approval_id": approval_id, "run_status": "waiting_approval"}
        attempt_no = int(self.runs[run_id]["last_event_seq"]) + 1
        self.runs[run_id]["last_event_seq"] = attempt_no
        return {"decision": "allowed", "run_id": run_id, "tool": tool, "attempt_no": attempt_no}

    def ack_tool(self, run_id: str, attempt_no: int, receipt: dict) -> dict:
        self.get_run(run_id)
        if (receipt or {}).get("untrusted"):
            self.tainted.add(run_id)
        return {"run_id": run_id, "attempt_no": attempt_no, "status": "acked"}

    def resolve_approval(self, run_id: str, approval_id: str, decision: str,
                         operator: str, idempotency_key: str,
                         edited_args: dict | None = None) -> dict:
        approval = self.approvals.get(approval_id)
        if approval is None:
            raise NotFoundError("approval not found", status=404, code="approval_not_found")
        approval["decision"] = decision
        self.runs[run_id]["status"] = "running" if decision == "approved" else "cancelled"
        toast = "已放行"
        if decision == "approved" and edited_args is not None:
            toast = "已按修改后的参数放行"
        return {"run_id": run_id, "run_status": self.runs[run_id]["status"],
                "side_effects": 0, "edited_args": edited_args is not None,
                "card": {"toast": toast}}

    def audit(self, run_id: str) -> dict:
        return {"run_id": run_id, "ok": True, "events": 1, "head": "0" * 64, "items": []}

    def list_runs(self, since: str | None = None, status: str | None = None) -> list[dict] | None:
        return None


def make_client(mode: str | None = None):
    mode = (mode or config.M1_MODE).lower()
    if mode == "http":
        return HttpM1Client()
    if mode == "stub":
        return StubM1Client()
    raise LocalInputError(f"unknown BANDI_M1_MODE: {mode}")
