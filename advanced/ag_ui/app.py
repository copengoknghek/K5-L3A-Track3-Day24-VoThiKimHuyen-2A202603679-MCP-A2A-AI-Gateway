"""Bonus 2 · AG-UI two-pane real-time investigation timeline and follow-up chat.

Wraps ``solve_case`` without modifying it by observing ``ResilientGateway`` and ``TraceWriter``
and streaming AG-UI Server-Sent Events (SSE) using ``ag_ui.core`` and ``ag_ui.encoder``.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

from ag_ui.core import (
    BaseEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import CASE_ID_PATTERN, load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import ResilientGateway, ToolOutcome
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

SolverFn = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]


class ObservingGateway:
    """Wrapper around ResilientGateway that emits AG-UI TOOL_CALL_* events."""

    def __init__(self, inner: ResilientGateway, queue: asyncio.Queue[BaseEvent | None]) -> None:
        self._inner = inner
        self._queue = queue

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        tool_call_id = f"tc_{secrets.token_hex(8)}"
        self._queue.put_nowait(
            ToolCallStartEvent(tool_call_id=tool_call_id, tool_call_name=tool_name)
        )
        self._queue.put_nowait(
            ToolCallArgsEvent(
                tool_call_id=tool_call_id,
                delta=json.dumps({"case_id": case_id, **arguments}, ensure_ascii=False),
            )
        )
        self._queue.put_nowait(ToolCallEndEvent(tool_call_id=tool_call_id))

        evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        data = evidence.get("data") or {}
        summary = {
            "evidence_ref": evidence.get("evidence_ref"),
            "domain": evidence.get("domain"),
            "found": data.get("found", True),
        }
        self._queue.put_nowait(
            ToolCallResultEvent(
                message_id=f"msg_{secrets.token_hex(8)}",
                tool_call_id=tool_call_id,
                content=json.dumps(summary, ensure_ascii=False),
                role="tool",
            )
        )
        return evidence

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> ToolOutcome:
        try:
            evidence = await self.call(tool_name, case_id=case_id, **arguments)
        except Exception as exc:
            return ToolOutcome(False, None, getattr(exc, "kind", None), str(exc), "")
        return ToolOutcome(True, evidence, None, None, "")


class ObservingTrace:
    """Wrapper around TraceWriter that mirrors trace events to AG-UI STEP_* & STATE_DELTA."""

    def __init__(self, inner: TraceWriter, queue: asyncio.Queue[BaseEvent | None]) -> None:
        self._inner = inner
        self._queue = queue
        self._open_steps: list[str] = []

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._inner.emit(**kwargs)
        event_type = event.get("event_type")

        if event_type == "task_assigned":
            step_name = str(event.get("target") or "specialist")
            self._open_steps.append(step_name)
            self._queue.put_nowait(StepStartedEvent(step_name=step_name))
        elif event_type == "handoff":
            step_name = str(event.get("actor") or "specialist")
            if step_name in self._open_steps:
                self._open_steps.remove(step_name)
                self._queue.put_nowait(StepFinishedEvent(step_name=step_name))

        timeline_item = {
            "occurred_at": event.get("occurred_at"),
            "actor": event.get("actor"),
            "event_type": event_type,
            "target": event.get("target"),
            "decision_code": event.get("decision_code"),
            "tool_name": event.get("tool_name"),
            "evidence_refs": event.get("evidence_refs") or [],
        }
        self._queue.put_nowait(
            StateDeltaEvent(
                delta=[{"op": "add", "path": "/timeline/-", "value": timeline_item}]
            )
        )
        return event

    def close_open_steps(self) -> None:
        while self._open_steps:
            step_name = self._open_steps.pop()
            self._queue.put_nowait(StepFinishedEvent(step_name=step_name))


def answer_followup(question: str, output: dict[str, Any]) -> str:
    """Answer a follow-up question strictly from the solved case output."""
    q = question.lower()
    cid = output.get("case_id", "")
    a = output.get("assessment") or {}
    fin = output.get("financial_resolution") or {}
    rca = output.get("root_cause_analysis") or {}
    parties = rca.get("responsible_parties") or []
    refs = output.get("evidence_refs") or []
    conflicts = output.get("data_conflicts") or []
    actions = output.get("resolution_actions") or []

    if any(k in q for k in ("hoàn", "bao nhiêu", "refund", "tiền", "brl")):
        lines = fin.get("refund_lines") or []
        detail = ", ".join(
            f"{ln.get('reason_code')}: {ln.get('amount_brl')} BRL ({ln.get('entity_id')})"
            for ln in lines
        )
        return (
            f"Case {cid}: số tiền hoàn đề xuất là {fin.get('recommended_refund_brl', 0)} BRL"
            + (f" ({detail})." if detail else " (không hoàn tiền).")
        )
    if any(k in q for k in ("ai", "chịu trách nhiệm", "responsible", "party", "lỗi")):
        text = ", ".join(
            f"{p.get('party_type')}" + (f" ({p.get('party_id')})" if p.get("party_id") else "")
            for p in parties
        )
        return f"Case {cid}: bên chịu trách nhiệm là {text or 'unknown'}."
    if any(k in q for k in ("bằng chứng", "evidence", "ref")):
        return f"Case {cid}: sử dụng {len(refs)} evidence_ref: {', '.join(refs) or 'không có'}."
    if any(k in q for k in ("xung đột", "conflict")):
        if not conflicts:
            return f"Case {cid}: không có xung đột nguồn dữ liệu (data_conflicts rỗng)."
        desc = "; ".join(
            f"{c.get('field')} ({' vs '.join(c.get('sources') or [])} -> {c.get('selected_source')})"
            for c in conflicts
        )
        return f"Case {cid}: phát hiện xung đột dữ liệu: {desc}."
    if any(k in q for k in ("hành động", "action", "làm gì")):
        return f"Case {cid}: hành động đề xuất: {', '.join(actions) or 'không có'}."

    return (
        f"Case {cid}: primary_issue={a.get('primary_issue')}, "
        f"case_status={a.get('case_status')}, confidence={a.get('confidence')}, "
        f"refund={fin.get('recommended_refund_brl', 0)} BRL, "
        f"actions={', '.join(actions)}."
    )


def _extract_last_user_message(run_input: RunAgentInput) -> str:
    for msg in reversed(run_input.messages or []):
        role = getattr(msg, "role", None)
        if role == "user":
            content = getattr(msg, "content", "")
            if isinstance(content, str):
                return content.strip()
    return ""


async def stream_investigation(
    *,
    run_input: RunAgentInput,
    case: dict[str, Any] | None,
    gateway: ResilientGateway | None,
    trace_writer: TraceWriter | None,
    thread_outputs: dict[str, dict[str, Any]],
    solver: SolverFn = solve_case,
) -> AsyncIterator[BaseEvent]:
    """Yield ordered AG-UI events for either a case investigation or a follow-up chat."""
    thread_id = run_input.thread_id
    run_id = run_input.run_id
    yield RunStartedEvent(thread_id=thread_id, run_id=run_id)

    # Follow-up chat mode when this thread already has a solved output and no new case requested
    user_text = _extract_last_user_message(run_input)
    forwarded = run_input.forwarded_props if isinstance(run_input.forwarded_props, dict) else {}
    mode = forwarded.get("mode")

    if mode == "chat" or (case is None and thread_id in thread_outputs and user_text):
        existing = thread_outputs.get(thread_id)
        if existing is None:
            yield RunErrorEvent(
                message="Chưa có kết quả điều tra trong thread này. Hãy chạy điều tra một case trước."
            )
            return
        reply = answer_followup(user_text, existing)
        msg_id = f"msg_{secrets.token_hex(8)}"
        yield TextMessageStartEvent(message_id=msg_id, role="assistant")
        yield TextMessageContentEvent(message_id=msg_id, delta=reply)
        yield TextMessageEndEvent(message_id=msg_id)
        yield RunFinishedEvent(thread_id=thread_id, run_id=run_id)
        return

    if case is None or gateway is None or trace_writer is None:
        yield RunErrorEvent(message="Thiếu case_id hợp lệ hoặc kết nối gateway.")
        return

    cid = case["case_id"]
    yield StateSnapshotEvent(
        snapshot={"case_id": cid, "status": "running", "timeline": [], "output": None}
    )

    queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()
    obs_gateway = ObservingGateway(gateway, queue)
    obs_trace = ObservingTrace(trace_writer, queue)
    result_box: dict[str, Any] = {}
    error_box: list[BaseException] = []

    async def _worker() -> None:
        try:
            obs_trace.emit(case_id=cid, event_type="case_received", actor="coordinator")
            output = await solver(case, obs_gateway, obs_trace)
            obs_trace.close_open_steps()
            obs_trace.emit(
                case_id=cid,
                event_type="case_finalized",
                actor="coordinator",
                decision_code=str((output.get("assessment") or {}).get("primary_issue") or "DONE"),
                evidence_refs=output.get("evidence_refs") or None,
            )
            result_box["output"] = output
        except BaseException as exc:  # noqa: BLE001
            obs_trace.close_open_steps()
            error_box.append(exc)
        finally:
            await queue.put(None)

    task = asyncio.create_task(_worker())
    try:
        while True:
            ev = await queue.get()
            if ev is None:
                break
            yield ev
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    if error_box:
        exc = error_box[0]
        yield RunErrorEvent(message=f"{type(exc).__name__}: {exc}")
        return

    output = result_box["output"]
    thread_outputs[thread_id] = output

    yield StateDeltaEvent(
        delta=[
            {"op": "replace", "path": "/output", "value": output},
            {"op": "replace", "path": "/status", "value": "done"},
        ]
    )

    summary = answer_followup("summary", output)
    msg_id = f"msg_{secrets.token_hex(8)}"
    yield TextMessageStartEvent(message_id=msg_id, role="assistant")
    yield TextMessageContentEvent(message_id=msg_id, delta=summary)
    yield TextMessageEndEvent(message_id=msg_id)
    yield RunFinishedEvent(thread_id=thread_id, run_id=run_id)


INDEX_HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="utf-8" />
  <title>Day 24 · AG-UI Timeline &amp; Chat</title>
  <style>
    :root { font-family: system-ui, -apple-system, sans-serif; color: #0f172a; background: #f1f5f9; }
    body { margin: 0; padding: 16px; }
    .layout { display: grid; grid-template-columns: 1.25fr 1fr; gap: 16px; max-width: 1280px; margin: 0 auto; }
    .pane { background: #fff; border: 1px solid #cbd5e1; border-radius: 12px; padding: 16px; display: flex; flex-direction: column; gap: 12px; }
    h1 { font-size: 18px; margin: 0; }
    h2 { font-size: 14px; margin: 0; color: #334155; text-transform: uppercase; letter-spacing: 0.03em; }
    .row { display: flex; gap: 8px; }
    input, button { padding: 8px 10px; border-radius: 8px; border: 1px solid #cbd5e1; font-size: 14px; }
    input { flex: 1; }
    button { background: #2563eb; color: #fff; border-color: #2563eb; cursor: pointer; font-weight: 600; }
    button:disabled { opacity: 0.6; cursor: default; }
    .box { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 10px; max-height: 280px; overflow-y: auto; font-size: 13px; }
    .item { padding: 5px 0; border-bottom: 1px solid #e2e8f0; }
    .item:last-child { border-bottom: none; }
    .msg { padding: 8px 10px; border-radius: 8px; margin-bottom: 8px; font-size: 14px; }
    .msg.user { background: #dbeafe; align-self: flex-end; }
    .msg.assistant { background: #f1f5f9; }
    pre { margin: 0; white-space: pre-wrap; word-break: break-word; font-size: 12px; }
  </style>
</head>
<body>
  <div class="layout">
    <section class="pane">
      <h1>1. Timeline điều tra (AG-UI SSE)</h1>
      <div class="row">
        <input id="caseInput" value="L3A_MOCK_021" placeholder="Nhập case_id (vd: L3A_MOCK_021)" />
        <button id="runBtn" type="button">Chạy điều tra</button>
      </div>
      <div id="runStatus">Sẵn sàng.</div>
      <h2>Tool Calls &amp; Steps</h2>
      <div class="box" id="eventsBox"></div>
      <h2>State Timeline (JSON Patch)</h2>
      <div class="box" id="timelineBox"></div>
      <h2>Output cuối</h2>
      <div class="box"><pre id="outputPre">-</pre></div>
    </section>

    <section class="pane">
      <h1>2. Chat hỏi đáp theo Output</h1>
      <div class="box" id="chatBox" style="flex: 1; min-height: 420px;"></div>
      <div class="row">
        <input id="chatInput" placeholder="Hỏi: hoàn bao nhiêu? ai chịu trách nhiệm? bằng chứng nào?" />
        <button id="sendBtn" type="button">Gửi</button>
      </div>
    </section>
  </div>

  <script>
    (function () {
      let threadId = "thr_" + Math.random().toString(16).slice(2, 10);
      let state = { case_id: null, status: "idle", timeline: [], output: null };
      let currentMsgEl = null;

      function appendLine(box, text) {
        const div = document.createElement("div");
        div.className = "item";
        div.textContent = text;
        box.appendChild(div);
        box.scrollTop = box.scrollHeight;
      }

      function applyPatch(doc, ops) {
        for (const op of ops) {
          if (op.op === "add" && op.path === "/timeline/-") {
            doc.timeline.push(op.value);
          } else if (op.op === "replace" && op.path === "/output") {
            doc.output = op.value;
          } else if (op.op === "replace" && op.path === "/status") {
            doc.status = op.value;
          }
        }
      }

      function renderState() {
        const tlBox = document.getElementById("timelineBox");
        while (tlBox.firstChild) tlBox.removeChild(tlBox.firstChild);
        for (const ev of state.timeline || []) {
          appendLine(tlBox, `[${ev.actor}] ${ev.event_type} ${ev.decision_code || ev.tool_name || ""}`);
        }
        document.getElementById("outputPre").textContent = state.output ? JSON.stringify(state.output, null, 2) : "-";
        document.getElementById("runStatus").textContent = `Case: ${state.case_id || "-"} · Status: ${state.status}`;
      }

      function addChatMsg(role, text) {
        const chatBox = document.getElementById("chatBox");
        const div = document.createElement("div");
        div.className = "msg " + role;
        div.textContent = text;
        chatBox.appendChild(div);
        chatBox.scrollTop = chatBox.scrollHeight;
        return div;
      }

      async function streamAgUi(payload) {
        const eventsBox = document.getElementById("eventsBox");
        document.getElementById("runStatus").textContent = "Đang chạy...";
        try {
          const resp = await fetch("/ag-ui", {
            method: "POST",
            headers: { "Content-Type": "application/json", "Accept": "text/event-stream" },
            body: JSON.stringify(payload)
          });
          if (!resp.ok || !resp.body) {
            throw new Error("HTTP " + resp.status);
          }
          const reader = resp.body.getReader();
          const decoder = new TextDecoder();
          let buffer = "";

          while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            const frames = buffer.split("\\n\\n");
            buffer = frames.pop() || "";
            for (const frame of frames) {
              for (const line of frame.split("\\n")) {
                if (!line.startsWith("data:")) continue;
                const ev = JSON.parse(line.slice(5).trim());
                if (ev.type === "STATE_SNAPSHOT") {
                  state = ev.snapshot;
                  renderState();
                } else if (ev.type === "STATE_DELTA") {
                  applyPatch(state, ev.delta || []);
                  renderState();
                } else if (ev.type === "TOOL_CALL_START") {
                  appendLine(eventsBox, `TOOL_CALL_START: ${ev.toolCallName}`);
                } else if (ev.type === "TOOL_CALL_RESULT") {
                  appendLine(eventsBox, `TOOL_CALL_RESULT: ${ev.content}`);
                } else if (ev.type === "STEP_STARTED" || ev.type === "STEP_FINISHED") {
                  appendLine(eventsBox, `${ev.type}: ${ev.stepName}`);
                } else if (ev.type === "TEXT_MESSAGE_START") {
                  currentMsgEl = addChatMsg("assistant", "");
                } else if (ev.type === "TEXT_MESSAGE_CONTENT" && currentMsgEl) {
                  currentMsgEl.textContent += ev.delta || "";
                } else if (ev.type === "TEXT_MESSAGE_END") {
                  currentMsgEl = null;
                } else if (ev.type === "RUN_ERROR") {
                  appendLine(eventsBox, `RUN_ERROR: ${ev.message}`);
                  document.getElementById("runStatus").textContent = "ERROR: " + ev.message;
                }
              }
            }
          }
        } catch (err) {
          appendLine(eventsBox, "ERROR: " + String(err));
          document.getElementById("runStatus").textContent = "ERROR: " + String(err);
        }
      }

      document.getElementById("runBtn").addEventListener("click", async () => {
        const cid = document.getElementById("caseInput").value.trim();
        if (!cid) return;
        threadId = "thr_" + cid + "_" + Math.random().toString(16).slice(2, 6);
        const eventsBox = document.getElementById("eventsBox");
        while (eventsBox.firstChild) eventsBox.removeChild(eventsBox.firstChild);
        await streamAgUi({
          threadId,
          runId: "run_" + Date.now(),
          state: {},
          messages: [{ id: "u1", role: "user", content: "Investigate " + cid }],
          tools: [],
          context: [],
          forwardedProps: { mode: "investigate", case_id: cid }
        });
      });

      document.getElementById("sendBtn").addEventListener("click", async () => {
        const input = document.getElementById("chatInput");
        const text = input.value.trim();
        if (!text) return;
        input.value = "";
        addChatMsg("user", text);
        await streamAgUi({
          threadId,
          runId: "run_" + Date.now(),
          state: {},
          messages: [{ id: "u_" + Date.now(), role: "user", content: text }],
          tools: [],
          context: [],
          forwardedProps: { mode: "chat" }
        });
      });
      document.getElementById("caseInput").addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          document.getElementById("runBtn").click();
        }
      });

      document.getElementById("chatInput").addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          document.getElementById("sendBtn").click();
        }
      });
    })();
  </script>
</body>
</html>
"""


def create_app(root: Path | None = None) -> Starlette:
    base = (root or Path.cwd()).resolve()
    thread_outputs: dict[str, dict[str, Any]] = {}
    encoder = EventEncoder()

    async def index(_request: Request) -> HTMLResponse:
        return HTMLResponse(INDEX_HTML)

    async def ag_ui_endpoint(request: Request) -> StreamingResponse:
        body = await request.json()
        run_input = RunAgentInput.model_validate(body)
        forwarded = (
            run_input.forwarded_props if isinstance(run_input.forwarded_props, dict) else {}
        )
        mode = forwarded.get("mode", "investigate")
        case_id = forwarded.get("case_id")

        async def _sse() -> AsyncIterator[str]:
            if mode == "chat":
                async for event in stream_investigation(
                    run_input=run_input,
                    case=None,
                    gateway=None,
                    trace_writer=None,
                    thread_outputs=thread_outputs,
                ):
                    yield encoder.encode(event)
                return

            if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
                yield encoder.encode(RunStartedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id))
                yield encoder.encode(RunErrorEvent(message=f"invalid case_id: {case_id!r}"))
                return

            settings = Settings.load(base)
            contracts = Contracts(base / "contracts" / "schemas")
            case = load_case_set(base).cases.get(case_id)
            if case is None:
                yield encoder.encode(RunStartedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id))
                yield encoder.encode(RunErrorEvent(message=f"case not found: {case_id}"))
                return

            trace_writer = TraceWriter(base / "traces" / "agui-trace.jsonl", contracts)
            try:
                async with connect_gateway(
                    settings.mcp_endpoint, settings.team_api_key, contracts
                ) as raw_gw:
                    resilient = ResilientGateway(raw_gw)
                    async for event in stream_investigation(
                        run_input=run_input,
                        case=case,
                        gateway=resilient,
                        trace_writer=trace_writer,
                        thread_outputs=thread_outputs,
                    ):
                        yield encoder.encode(event)
            except BaseException as exc:  # noqa: BLE001
                yield encoder.encode(
                    RunStartedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id)
                )
                yield encoder.encode(
                    RunErrorEvent(
                        message=(
                            f"Không kết nối được MCP server ({settings.mcp_endpoint}). "
                            f"Hãy bật `day24 mock-server` ở terminal riêng trước. ({type(exc).__name__})"
                        )
                    )
                )

        return StreamingResponse(_sse(), media_type="text/event-stream")

    return Starlette(routes=[Route("/", index), Route("/ag-ui", ag_ui_endpoint, methods=["POST"])])


def main() -> None:
    import uvicorn

    uvicorn.run(create_app(Path.cwd()), host="127.0.0.1", port=8002)


if __name__ == "__main__":
    main()
