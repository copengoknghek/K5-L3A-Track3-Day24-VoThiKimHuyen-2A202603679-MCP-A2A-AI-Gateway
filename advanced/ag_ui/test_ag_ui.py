from __future__ import annotations

import asyncio
import copy
import json
import sys
from pathlib import Path
from typing import Any

from ag_ui.core import EventType, RunAgentInput, UserMessage

from student_agent.contracts import Contracts
from student_agent.resilience import ResilientGateway
from student_agent.trace import TraceWriter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app import stream_investigation  # noqa: E402

REPO = Path(__file__).resolve().parents[2]


class _MockSource:
    async def list_tools(self) -> list[str]:
        return ["get_order", "get_payments", "get_policy"]

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        del case_id, arguments
        if tool_name == "get_order":
            return {
                "schema_version": "day24-mcp-evidence-v1",
                "evidence_ref": "ev_MOCK_" + "1" * 24,
                "result_hash": "0" * 64,
                "domain": "order",
                "data": {"order_id": "ord_1", "order_status": "canceled", "found": True},
            }
        if tool_name == "get_payments":
            return {
                "schema_version": "day24-mcp-evidence-v1",
                "evidence_ref": "ev_MOCK_" + "2" * 24,
                "result_hash": "1" * 64,
                "domain": "payment",
                "data": {
                    "found": True,
                    "payments": [
                        {
                            "payment_reference": "pay_1",
                            "payment_value": 50.0,
                            "status": "captured",
                        }
                    ],
                },
            }
        return {
            "schema_version": "day24-mcp-evidence-v1",
            "evidence_ref": "ev_MOCK_" + "3" * 24,
            "result_hash": "2" * 64,
            "domain": "policy",
            "data": {"topic": "refund"},
        }


def _apply_json_patch(state: dict[str, Any], ops: list[Any]) -> None:
    for raw in ops:
        op = raw.model_dump() if hasattr(raw, "model_dump") else raw
        if op["op"] == "add" and op["path"] == "/timeline/-":
            state["timeline"].append(op["value"])
        elif op["op"] == "replace" and op["path"] == "/output":
            state["output"] = op["value"]
        elif op["op"] == "replace" and op["path"] == "/status":
            state["status"] = op["value"]


def _run_input(thread_id: str, run_id: str, text: str, mode: str) -> RunAgentInput:
    return RunAgentInput(
        thread_id=thread_id,
        run_id=run_id,
        state={},
        messages=[UserMessage(id="u1", content=text)],
        tools=[],
        context=[],
        forwarded_props={"mode": mode},
    )


def test_ag_ui_event_ordering_state_patch_and_followup_chat(tmp_path: Path) -> None:
    contracts = Contracts(REPO / "contracts" / "schemas")
    trace = TraceWriter(tmp_path / "agui-trace.jsonl", contracts)
    gateway = ResilientGateway(_MockSource())
    case = {
        "case_id": "L3A_MOCK_001",
        "referenced_order_ids": ["ord_1"],
        "customer_message": "My order ord_1 was canceled but I was still charged R$ 50.00.",
    }
    thread_outputs: dict[str, dict[str, Any]] = {}

    async def _collect() -> tuple[list[Any], list[Any]]:
        ev1 = [
            ev
            async for ev in stream_investigation(
                run_input=_run_input("thr_1", "run_1", "Investigate L3A_MOCK_001", "investigate"),
                case=case,
                gateway=gateway,
                trace_writer=trace,
                thread_outputs=thread_outputs,
            )
        ]
        ev2 = [
            ev
            async for ev in stream_investigation(
                run_input=_run_input("thr_1", "run_2", "hoàn bao nhiêu?", "chat"),
                case=None,
                gateway=None,
                trace_writer=None,
                thread_outputs=thread_outputs,
            )
        ]
        return ev1, ev2

    events, chat_events = asyncio.run(_collect())

    # 1. Event ordering invariants
    assert events[0].type == EventType.RUN_STARTED
    assert events[-1].type == EventType.RUN_FINISHED
    assert not any(ev.type == EventType.RUN_ERROR for ev in events)

    # Tool calls: each toolCallId has START -> ARGS -> END -> RESULT, and RESULT is summary only
    tc_seq: dict[str, list[EventType]] = {}
    for ev in events:
        if ev.type in {
            EventType.TOOL_CALL_START,
            EventType.TOOL_CALL_ARGS,
            EventType.TOOL_CALL_END,
            EventType.TOOL_CALL_RESULT,
        }:
            tc_seq.setdefault(ev.tool_call_id, []).append(ev.type)
            if ev.type == EventType.TOOL_CALL_RESULT:
                payload = json.loads(ev.content)
                assert set(payload.keys()) == {"evidence_ref", "domain", "found"}
    assert len(tc_seq) == 3
    for seq in tc_seq.values():
        assert seq == [
            EventType.TOOL_CALL_START,
            EventType.TOOL_CALL_ARGS,
            EventType.TOOL_CALL_END,
            EventType.TOOL_CALL_RESULT,
        ]

    # Steps: every STEP_STARTED matches STEP_FINISHED
    open_steps: list[str] = []
    for ev in events:
        if ev.type == EventType.STEP_STARTED:
            open_steps.append(ev.step_name)
        elif ev.type == EventType.STEP_FINISHED:
            assert ev.step_name in open_steps
            open_steps.remove(ev.step_name)
    assert open_steps == []

    # Text message sequence
    msg_types = [
        ev.type
        for ev in events
        if ev.type
        in {
            EventType.TEXT_MESSAGE_START,
            EventType.TEXT_MESSAGE_CONTENT,
            EventType.TEXT_MESSAGE_END,
        }
    ]
    assert msg_types == [
        EventType.TEXT_MESSAGE_START,
        EventType.TEXT_MESSAGE_CONTENT,
        EventType.TEXT_MESSAGE_END,
    ]

    # 2. Applying STATE_SNAPSHOT + STATE_DELTA yields status=done, output.case_id, 5 required events
    state: dict[str, Any] = {}
    for ev in events:
        if ev.type == EventType.STATE_SNAPSHOT:
            state = copy.deepcopy(ev.snapshot)
        elif ev.type == EventType.STATE_DELTA:
            _apply_json_patch(state, ev.delta)

    assert state["status"] == "done"
    assert state["output"]["case_id"] == "L3A_MOCK_001"
    timeline_types = {item["event_type"] for item in state["timeline"]}
    assert {
        "case_received",
        "task_assigned",
        "handoff",
        "verification_completed",
        "case_finalized",
    }.issubset(timeline_types)

    # 3. Follow-up chat in same threadId answers from solved output
    assert chat_events[0].type == EventType.RUN_STARTED
    assert chat_events[-1].type == EventType.RUN_FINISHED
    reply = "".join(
        ev.delta for ev in chat_events if ev.type == EventType.TEXT_MESSAGE_CONTENT
    )
    assert "50.0 BRL" in reply


def test_ag_ui_solver_error_emits_run_error_and_stops(tmp_path: Path) -> None:
    contracts = Contracts(REPO / "contracts" / "schemas")
    trace = TraceWriter(tmp_path / "agui-error-trace.jsonl", contracts)
    gateway = ResilientGateway(_MockSource())

    async def _failing_solver(case: dict[str, Any], gw: Any, tr: Any) -> dict[str, Any]:
        del case, gw, tr
        raise NotImplementedError("boom")

    async def _collect() -> list[Any]:
        return [
            ev
            async for ev in stream_investigation(
                run_input=_run_input("thr_err", "run_err", "Investigate", "investigate"),
                case={"case_id": "L3A_MOCK_001", "referenced_order_ids": ["ord_1"]},
                gateway=gateway,
                trace_writer=trace,
                thread_outputs={},
                solver=_failing_solver,
            )
        ]

    events = asyncio.run(_collect())
    assert events[0].type == EventType.RUN_STARTED
    assert events[-1].type == EventType.RUN_ERROR
    assert "NotImplementedError" in events[-1].message
    assert not any(ev.type == EventType.RUN_FINISHED for ev in events)
