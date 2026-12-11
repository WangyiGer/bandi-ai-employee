from __future__ import annotations

from bandi.trace import TraceRecorder, read_trace


def test_trace_writes_nested_spans_and_filters_by_run(tmp_path):
    recorder = TraceRecorder("run-1", model="qwen3:4b", directory=tmp_path)
    with recorder.span("invoke_agent", "invoke_agent") as root:
        with recorder.span("chat", "chat", parent_span_id=root["span_id"]) as chat:
            chat["gen_ai.usage.input_tokens"] = 11
            chat["gen_ai.usage.output_tokens"] = 3
        with recorder.span("execute_tool", "execute_tool",
                           parent_span_id=root["span_id"],
                           attributes={"gen_ai.tool.name": "fs.read"}):
            pass
    other = TraceRecorder("run-2", directory=tmp_path)
    with other.span("invoke_agent", "invoke_agent"):
        pass

    events = read_trace("run-1", tmp_path)
    names = [item["name"] for item in events]
    assert names == ["invoke_agent", "chat", "execute_tool"]
    invoke, chat, tool = events
    assert chat["parent_span_id"] == invoke["span_id"]
    assert tool["parent_span_id"] == invoke["span_id"]
    assert chat["gen_ai.usage.input_tokens"] == 11
    assert tool["gen_ai.tool.name"] == "fs.read"
    assert all(item["run_id"] == "run-1" for item in events)
    assert all(item["duration_ms"] >= 0 for item in events)
    assert all(item["trace_id"] == events[0]["trace_id"] for item in events)


def test_error_span_is_marked(tmp_path):
    recorder = TraceRecorder("run-err", directory=tmp_path)
    try:
        with recorder.span("invoke_agent", "invoke_agent"):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    event = read_trace("run-err", tmp_path)[0]
    assert event["status"] == "ERROR"
