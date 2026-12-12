"""真实 Agent loop：模型 -> 工具 -> 回执 -> 下一轮，最终只产出结构化结果。

调度器/worker 运行时可以复用这里的 outcome；M1 仍是工具是否放行的权威。
"""

from __future__ import annotations

import json
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from .providers.base import Provider, ProviderError, ProviderResponse, ToolCall, Usage
from .reason import outcome_for_reason
from .tools.executor import DANGEROUS, ToolExecutor, tool_schemas

ToolGate = Callable[[str, dict[str, Any]], dict[str, Any]]
RECOVERABLE_TOOLS = frozenset({"fs.read", "fs.list", "git.status"})


def default_system_prompt(boundary: dict[str, Any] | None = None) -> str:
    boundary = boundary or {}
    return (
        "你是小臭屋的 AI 员工 worker。你只处理当前任务，不能越权。\n"
        "规则：\n"
        "1. 只使用提供的工具；不要编造工具结果。\n"
        "2. 文件操作必须在 boundary allow 内，deny 内一律拒绝。\n"
        "3. 危险工具（fs.delete/shell.exec/mail.send/db.drop）由 M1 审批："
        "你可以发起工具调用，M1 返回 approval_required 后停止并等待审批，不要绕过或假装已执行。\n"
        "4. 每次工具调用后等待真实回执，再决定下一步。\n"
        "5. 完成后用简洁中文说明改了什么、测试结果；不要输出 JSONL 之外的协议内容。\n"
        f"当前 boundary: {json.dumps(boundary, ensure_ascii=False, sort_keys=True)}"
    )


def _recover_text_tool_calls(content: str, schemas: list[dict[str, Any]]) -> list[ToolCall]:
    """把严格 JSON 形态的“文本工具调用”还原成真实 ToolCall。

    只接受完整 JSON，不猜自然语言；只还原只读工具，绝不还原 fs.write 等有副作用的调用。
    这是给不支持稳定 tools 协议的小模型的兼容层，默认关闭。
    """
    text = str(content or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        return []
    if isinstance(value, dict):
        if isinstance(value.get("tool_calls"), list):
            raw = value["tool_calls"]
        elif value.get("name") and isinstance(value.get("arguments"), (dict, str)):
            raw = [value]
        elif isinstance(value.get("function"), dict):
            raw = [value]
        else:
            return []
    elif isinstance(value, list):
        raw = value
    else:
        return []
    allowed = {item.get("function", {}).get("name") for item in schemas
               if isinstance(item, dict) and isinstance(item.get("function"), dict)}
    calls: list[ToolCall] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        function = item.get("function") if isinstance(item.get("function"), dict) else item
        name = str(function.get("name") or item.get("name") or "")
        if not name or name not in allowed or name not in RECOVERABLE_TOOLS:
            continue
        args = function.get("arguments", item.get("arguments"))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                continue
        if not isinstance(args, dict):
            continue
        calls.append(ToolCall(
            call_id=str(item.get("id") or f"recovered-{index}"),
            name=name,
            arguments=args,
        ))
    return calls


@dataclass
class AgentConfig:
    max_turns: int = 8
    max_cost_micro_usd: int = 300_000
    max_output_chars: int = 8_000
    max_history_chars: int = 12_000
    recover_text_tool_calls: bool = False
    system_prompt: str = ""
    allowed_tools: set[str] | None = None


@dataclass
class AgentRunResult:
    reason_kind: str
    outcome: str
    known_reason: bool
    events: list[dict[str, Any]] = field(default_factory=list)
    attempts: list[dict[str, Any]] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    final_content: str = ""
    error: str = ""
    pending: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "reason_kind": self.reason_kind,
            "outcome": self.outcome,
            "known_reason": self.known_reason,
            "events": self.events,
            "attempts": self.attempts,
            "usage": {"prompt_tokens": self.usage.prompt_tokens,
                      "completion_tokens": self.usage.completion_tokens,
                      "cost_micro_usd": self.usage.cost_micro_usd},
            "final_content": self.final_content,
            "error": self.error,
            "pending": self.pending,
        }


class AgentLoop:
    def __init__(self, provider: Provider, *, executor: ToolExecutor | None = None,
                 config: AgentConfig | None = None, tool_gate: ToolGate | None = None,
                 tool_ack: Callable[[str, int, dict[str, Any]], None] | None = None,
                 cancel_event: threading.Event | None = None,
                 trace: Any | None = None):
        self.provider = provider
        self.executor = executor
        self.config = config or AgentConfig()
        self.tool_gate = tool_gate
        self.tool_ack = tool_ack
        self.cancel_event = cancel_event
        self.trace = trace
        self._active_span: str | None = None

    def _cancel_requested(self) -> bool:
        return bool(self.cancel_event is not None and self.cancel_event.is_set())

    def _cancelled(self, *, events: list[dict[str, Any]],
                   attempts: list[dict[str, Any]], usage: Usage) -> AgentRunResult:
        events.append({"type": "turn_end", "reason": {"kind": "cancelled"}})
        return self._result("cancelled", events=events, attempts=attempts,
                            usage=usage, error="cancelled")

    def _result(self, reason: str, *, events: list[dict[str, Any]],
                attempts: list[dict[str, Any]], usage: Usage,
                content: str = "", error: str = "",
                pending: dict[str, Any] | None = None) -> AgentRunResult:
        outcome, known = outcome_for_reason(reason)
        return AgentRunResult(reason, outcome, known, events, attempts, usage,
                              content, error, pending)

    def _pending_state(self, *, tool: str, args: dict[str, Any], call_id: str,
                       approval_id: str | None, turn: int,
                       messages: list[dict[str, Any]], events: list[dict[str, Any]],
                       attempts: list[dict[str, Any]], usage: Usage) -> dict[str, Any]:
        return {
            "tool": tool,
            "args": args,
            "call_id": call_id,
            "approval_id": approval_id,
            "turn": turn,
            "messages": messages,
            "events": events,
            "attempts": attempts,
            "usage": {"prompt_tokens": usage.prompt_tokens,
                      "completion_tokens": usage.completion_tokens,
                      "cost_micro_usd": usage.cost_micro_usd},
            "allowed_tools": (sorted(self.config.allowed_tools)
                              if self.config.allowed_tools is not None else None),
        }

    def run(self, task_text: str, *, boundary: dict[str, Any] | None = None) -> AgentRunResult:
        if self.trace is None:
            return self._run(task_text, boundary=boundary)
        with self.trace.span("invoke_agent", "invoke_agent") as span:
            previous = self._active_span
            self._active_span = span["span_id"]
            try:
                return self._run(task_text, boundary=boundary)
            finally:
                self._active_span = previous

    def _run(self, task_text: str, *, boundary: dict[str, Any] | None = None) -> AgentRunResult:
        system_prompt = self.config.system_prompt or default_system_prompt(boundary)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": task_text},
        ]
        return self._loop(
            messages,
            start_turn=1,
            events=[],
            attempts=[],
            usage=Usage(),
            schemas=tool_schemas(self.config.allowed_tools),
        )

    def _trim_history(self, messages: list[dict[str, Any]]) -> None:
        """把最旧的工具输出压到上下文预算内，保持 assistant/tool 配对完整。"""
        limit = int(self.config.max_history_chars or 0)
        if limit <= 0:
            return

        def size(message: dict[str, Any]) -> int:
            content = str(message.get("content") or "")
            calls = json.dumps(message.get("tool_calls") or [], ensure_ascii=False)
            return len(content) + len(calls)

        total = sum(size(message) for message in messages)
        if total <= limit:
            return
        for message in messages[2:]:
            if total <= limit:
                break
            if message.get("role") != "tool":
                continue
            content = str(message.get("content") or "")
            keep = max(0, len(content) - (total - limit))
            if keep >= len(content):
                continue
            message["content"] = content[:keep] + "\n[truncated to fit context budget]"
            total = sum(size(item) for item in messages)

    def _chat(self, messages: list[dict[str, Any]],
              schemas: list[dict[str, Any]]) -> ProviderResponse:
        if self.trace is None:
            return self.provider.chat(messages, tools=schemas)
        with self.trace.span("chat", "chat", parent_span_id=self._active_span) as span:
            response = self.provider.chat(messages, tools=schemas)
            span["gen_ai.usage.input_tokens"] = response.usage.prompt_tokens
            span["gen_ai.usage.output_tokens"] = response.usage.completion_tokens
            span["gen_ai.usage.cost_micro_usd"] = response.usage.cost_micro_usd
            return response

    def _loop(self, messages: list[dict[str, Any]], *, start_turn: int,
              events: list[dict[str, Any]], attempts: list[dict[str, Any]],
              usage: Usage, schemas: list[dict[str, Any]]) -> AgentRunResult:
        for turn in range(start_turn, self.config.max_turns + 1):
            if self._cancel_requested():
                return self._cancelled(events=events, attempts=attempts, usage=usage)
            try:
                response: ProviderResponse = self._chat(messages, schemas)
            except ProviderError as exc:
                events.append({"type": "error", "message": str(exc)})
                return self._result("provider_error", events=events, attempts=attempts,
                                    usage=usage, error=str(exc))
            except Exception as exc:  # noqa: BLE001 - provider 边界必须结构化失败
                message = f"provider error: {type(exc).__name__}: {exc}"
                events.append({"type": "error", "message": message})
                return self._result("provider_error", events=events, attempts=attempts,
                                    usage=usage, error=message)
            usage.prompt_tokens += response.usage.prompt_tokens
            usage.completion_tokens += response.usage.completion_tokens
            usage.cost_micro_usd += response.usage.cost_micro_usd
            if usage.cost_micro_usd > self.config.max_cost_micro_usd:
                events.append({"type": "error", "message": "model cost budget exceeded"})
                return self._result("budget_exceeded", events=events, attempts=attempts,
                                    usage=usage, error="budget_exceeded")
            if self._cancel_requested():
                return self._cancelled(events=events, attempts=attempts, usage=usage)

            events.append({"type": "turn", "turn": turn, "text": response.content})
            tool_calls = list(response.tool_calls)
            if not tool_calls and self.config.recover_text_tool_calls:
                tool_calls = _recover_text_tool_calls(response.content, schemas)
                if tool_calls:
                    events.append({"type": "tool_call_recovered", "count": len(tool_calls)})
                    response.content = ""
            if not tool_calls:
                events.append({"type": "turn_end", "reason": {"kind": "completed"}})
                return self._result("completed", events=events, attempts=attempts,
                                    usage=usage, content=response.content)

            assistant_message: dict[str, Any] = {
                "role": "assistant",
                "content": response.content or "",
                "tool_calls": [
                    {"id": call.call_id, "type": "function",
                     "function": {"name": call.name,
                                  "arguments": json.dumps(call.arguments, ensure_ascii=False)}}
                    for call in tool_calls
                ],
            }
            messages.append(assistant_message)

            for call in tool_calls:
                if self._cancel_requested():
                    return self._cancelled(events=events, attempts=attempts, usage=usage)
                events.append({"type": "tool_call", "tool": call.name, "args": call.arguments})
                result = self._run_tool(call, turn=turn, messages=messages,
                                        events=events, attempts=attempts, usage=usage)
                if isinstance(result, AgentRunResult):
                    return result
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.call_id,
                    "content": json.dumps(result, ensure_ascii=False)[: self.config.max_output_chars],
                })
                self._trim_history(messages)

        events.append({"type": "turn_end", "reason": {"kind": "max_turns"}})
        return self._result("max_turns", events=events, attempts=attempts,
                            usage=usage, error="max turns reached")

    def _run_tool(self, call, *, turn: int, messages: list[dict[str, Any]],
                  events: list[dict[str, Any]], attempts: list[dict[str, Any]],
                  usage: Usage, approval_id: str | None = None):
        """执行一个工具；成功返回 tool result dict，需要挂起/终止时返回 AgentRunResult。"""
        if self._cancel_requested():
            return self._cancelled(events=events, attempts=attempts, usage=usage)
        if self.config.allowed_tools is not None and call.name not in self.config.allowed_tools:
            result = {"ok": False, "error": f"tool not allowed: {call.name}"}
            events.append({"type": "tool_result", "tool": call.name, **result})
            return result

        try:
            gate = self.tool_gate(call.name, call.arguments) if self.tool_gate else {"decision": "allowed"}
        except Exception as exc:  # noqa: BLE001 - M1 拒绝/不可达要变成结构化结果
            code = str(getattr(exc, "code", "") or "")
            reason = "budget_exceeded" if code == "budget_exceeded" else "m1_error"
            events.append({"type": "error", "message": f"{reason}: {type(exc).__name__}"})
            return self._result(reason, events=events, attempts=attempts,
                                usage=usage, error=str(exc))

        if self._cancel_requested():
            return self._cancelled(events=events, attempts=attempts, usage=usage)

        decision = str((gate or {}).get("decision") or "allowed")
        if decision == "approval_required":
            pending = self._pending_state(
                tool=call.name, args=call.arguments, call_id=call.call_id,
                approval_id=gate.get("approval_id"), turn=turn, messages=messages,
                events=events, attempts=attempts, usage=usage,
            )
            events.append({"type": "approval_required", "tool": call.name,
                           "args": call.arguments, "approval_id": gate.get("approval_id")})
            return self._result("approval_required", events=events, attempts=attempts,
                                usage=usage, pending=pending)
        if decision != "allowed":
            events.append({"type": "error", "message": f"tool denied: {call.name}"})
            return self._result("denied", events=events, attempts=attempts,
                                usage=usage, error=f"tool denied: {call.name}")
        approved = (gate or {}).get("approval_id") or approval_id
        if call.name in DANGEROUS and not approved:
            events.append({"type": "error", "message": f"dangerous tool without approval: {call.name}"})
            return self._result("denied", events=events, attempts=attempts,
                                usage=usage, error="dangerous tool without approval")
        if self._cancel_requested():
            return self._cancelled(events=events, attempts=attempts, usage=usage)
        if self.executor is None:
            result = {"ok": False, "error": "no tool executor configured"}
        else:
            try:
                if self.trace is None:
                    result = self.executor.execute(call.name, call.arguments,
                                                   approval_id=approved).to_dict()
                else:
                    with self.trace.span("execute_tool", "execute_tool",
                                         parent_span_id=self._active_span,
                                         attributes={"gen_ai.tool.name": call.name}) as span:
                        tool_result = self.executor.execute(
                            call.name, call.arguments, approval_id=approved)
                        span["gen_ai.tool.success"] = bool(tool_result.ok)
                        result = tool_result.to_dict()
            except Exception as exc:  # noqa: BLE001 - 工具异常不拖垮整个 worker
                events.append({"type": "error",
                               "message": f"tool execution failed: {type(exc).__name__}"})
                return self._result("failed", events=events, attempts=attempts,
                                    usage=usage, error=str(exc))
            attempt_no = int((gate or {}).get("attempt_no") or len(attempts) + 1)
            receipt = {"ok": bool(result.get("ok")), "tool": call.name}
            if (result.get("metadata") or {}).get("untrusted"):
                receipt["untrusted"] = True
            attempts.append({"attempt_no": attempt_no, "tool": call.name,
                              "args": dict(call.arguments or {}), "receipt": receipt})
            if self.tool_ack is not None and (gate or {}).get("attempt_no"):
                try:
                    self.tool_ack(call.name, attempt_no, receipt)
                except Exception as exc:  # noqa: BLE001
                    events.append({"type": "error",
                                   "message": f"tool ack failed: {type(exc).__name__}"})
                    return self._result("failed", events=events, attempts=attempts,
                                        usage=usage, error=f"tool ack failed: {exc}")
            if self._cancel_requested():
                return self._cancelled(events=events, attempts=attempts, usage=usage)
        events.append({"type": "tool_result", "tool": call.name, **result})
        return result

    def resume(self, state: dict[str, Any], *, approval_id: str | None = None) -> AgentRunResult:
        if self.trace is None:
            return self._resume(state, approval_id=approval_id)
        with self.trace.span("invoke_agent", "invoke_agent", attributes={"resume": True}) as span:
            previous = self._active_span
            self._active_span = span["span_id"]
            try:
                return self._resume(state, approval_id=approval_id)
            finally:
                self._active_span = previous

    def _resume(self, state: dict[str, Any], *, approval_id: str | None = None) -> AgentRunResult:
        """审批通过后从挂起点继续；state 来自 AgentRunResult.pending。"""
        if not isinstance(state, dict) or not state.get("tool"):
            raise ValueError("invalid pending state")
        messages = list(state.get("messages") or [])
        events = list(state.get("events") or [])
        attempts = list(state.get("attempts") or [])
        usage = Usage(**dict(state.get("usage") or {}))
        turn = int(state.get("turn") or 1)
        allowed = state.get("allowed_tools")
        if allowed is not None:
            self.config.allowed_tools = set(allowed)
        call = type("PendingCall", (), {
            "call_id": state.get("call_id") or f"resume-{uuid.uuid4().hex[:8]}",
            "name": state["tool"],
            "arguments": state.get("args") or {},
        })()
        result = self._run_tool(call, turn=turn, messages=messages, events=events,
                                attempts=attempts, usage=usage, approval_id=approval_id)
        if isinstance(result, AgentRunResult):
            return result
        messages.append({
            "role": "tool",
            "tool_call_id": call.call_id,
            "content": json.dumps(result, ensure_ascii=False)[: self.config.max_output_chars],
        })
        return self._loop(messages, start_turn=turn + 1, events=events,
                          attempts=attempts, usage=usage,
                          schemas=tool_schemas(self.config.allowed_tools))
