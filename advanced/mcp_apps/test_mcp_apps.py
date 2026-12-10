from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import Client
from mcp.server.apps import APP_MIME_TYPE

sys.path.insert(0, str(Path(__file__).resolve().parent))
from server import UI_RESOURCE_URI, build_case_review_server  # noqa: E402


def _write_sample_case(root: Path, case_id: str, *, include_unlinked: bool = False) -> None:
    outputs = root / "outputs"
    traces = root / "traces"
    outputs.mkdir(parents=True, exist_ok=True)
    traces.mkdir(parents=True, exist_ok=True)

    ref_linked = "ev_MOCK_" + "a" * 24
    ref_unlinked = "ev_MOCK_" + "b" * 24
    refs = [ref_linked, ref_unlinked] if include_unlinked else [ref_linked]

    output = {
        "schema_version": "day24-l3a-output-v2",
        "case_id": case_id,
        "assessment": {
            "primary_issue": "late_delivery_logistics",
            "case_status": "action_required",
            "confidence": 0.95,
        },
        "affected_entities": {
            "order_ids": ["ord_1"],
            "item_ids": [],
            "seller_ids": [],
            "payment_references": [],
            "shipment_ids": ["shp_1"],
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": "CARRIER_TRANSIT_DELAY", "rank": 1}],
            "responsible_parties": [{"party_type": "logistics_provider", "party_id": "carrier_1"}],
        },
        "evidence_refs": refs,
        "data_conflicts": [],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": 14.1,
            "refund_lines": [
                {"reason_code": "LATE_DELIVERY_FREIGHT_REFUND", "amount_brl": 14.1, "entity_id": "ord_1"}
            ],
        },
        "resolution_actions": ["REFUND_FREIGHT"],
    }
    (outputs / f"{case_id}.json").write_text(json.dumps(output), encoding="utf-8")

    trace_event = {
        "schema_version": "day24-trace-event-v1",
        "event_id": "evt_1234567890abcdef",
        "case_id": case_id,
        "event_type": "tool_result_consumed",
        "occurred_at": "2026-12-10T04:00:00Z",
        "actor": "shipment-agent",
        "tool_name": "get_shipment",
        "evidence_refs": [ref_linked],
    }
    (traces / "trace.jsonl").write_text(json.dumps(trace_event) + "\n", encoding="utf-8")


def test_mcp_apps_tools_resource_and_behaviors(tmp_path: Path) -> None:
    _write_sample_case(tmp_path, "L3A_MOCK_021", include_unlinked=True)
    server = build_case_review_server(tmp_path)

    async def _run() -> None:
        async with Client(server) as client:
            tools_resp = await client.list_tools()
            by_name = {t.name: t for t in tools_resp.tools}
            assert "review_case" in by_name
            assert "flag_case" in by_name
            assert "list_cases" in by_name
            assert "list_flagged" in by_name

            review_meta = (by_name["review_case"].meta or {}).get("ui") or {}
            assert review_meta.get("resourceUri") == UI_RESOURCE_URI

            flag_meta = (by_name["flag_case"].meta or {}).get("ui") or {}
            assert flag_meta.get("visibility") == ["app"]

            res = await client.read_resource(UI_RESOURCE_URI)
            assert len(res.contents) == 1
            assert res.contents[0].mime_type == APP_MIME_TYPE
            assert "ui/initialize" in res.contents[0].text
            assert "innerHTML" not in res.contents[0].text

            # review_case detects unlinked evidence_ref
            review_res = await client.call_tool("review_case", {"case_id": "L3A_MOCK_021"})
            assert not review_res.is_error
            sc = review_res.structured_content
            assert sc is not None
            assert sc["case_id"] == "L3A_MOCK_021"
            assert sc["unlinked_evidence_refs"] == ["ev_MOCK_" + "b" * 24]
            assert len(sc["timeline"]) == 1

            # path traversal rejected
            bad = await client.call_tool("review_case", {"case_id": "../secrets"})
            assert bad.is_error

            # flag_case is idempotent
            f1 = await client.call_tool(
                "flag_case",
                {"case_id": "L3A_MOCK_021", "reason_code": "UNLINKED_EVIDENCE"},
            )
            f2 = await client.call_tool(
                "flag_case",
                {"case_id": "L3A_MOCK_021", "reason_code": "UNLINKED_EVIDENCE"},
            )
            assert not f1.is_error and not f2.is_error
            assert f1.structured_content["created"] is True
            assert f2.structured_content["created"] is False

            flags_file = tmp_path / "review" / "flags.jsonl"
            lines = [ln for ln in flags_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
            assert len(lines) == 1

            listed = await client.call_tool("list_cases", {})
            assert listed.structured_content["cases"] == ["L3A_MOCK_021"]

            flagged = await client.call_tool("list_flagged", {})
            assert flagged.structured_content["count"] == 1

    asyncio.run(_run())
