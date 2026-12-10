from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .fallback import insufficient_evidence_output
from .resilience import ResilientGateway
from .trace import TraceWriter


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(x for x in items if x))


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.replace(tzinfo=None)


def _classify_intent(message: str) -> str:
    m = message.lower()
    if "haven't received my refund" in m or "where is the refund" in m:
        return "refund_status"
    if any(
        k in m
        for k in (
            "charged twice",
            "same charge twice",
            "double charge",
            "more than one charge",
            "charged more than",
            "does not match what i bought",
            "wrong with the payment",
        )
    ):
        return "payment"
    if any(k in m for k in ("out of stock", "unavailable")):
        return "unavailable"
    if any(k in m for k in ("late", "promised date", "never received")):
        return "delivery"
    if "canceled" in m:
        return "canceled"
    return "general"


def _build_output(
    *,
    case_id: str,
    primary_issue: str,
    case_status: str,
    confidence: float,
    order_ids: list[str] | None = None,
    item_ids: list[str] | None = None,
    seller_ids: list[str] | None = None,
    payment_references: list[str] | None = None,
    shipment_ids: list[str] | None = None,
    cause_code: str,
    responsible_parties: list[dict[str, Any]],
    evidence_refs: list[str],
    data_conflicts: list[dict[str, Any]] | None = None,
    refund_lines: list[dict[str, Any]] | None = None,
    resolution_actions: list[str],
) -> dict[str, Any]:
    lines = refund_lines or []
    total_refund = round(sum(float(line["amount_brl"]) for line in lines), 2)
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": case_id,
        "assessment": {
            "primary_issue": primary_issue,
            "case_status": case_status,
            "confidence": round(max(0.0, min(1.0, float(confidence))), 4),
        },
        "affected_entities": {
            "order_ids": _dedupe(order_ids or []),
            "item_ids": _dedupe(item_ids or []),
            "seller_ids": _dedupe(seller_ids or []),
            "payment_references": _dedupe(payment_references or []),
            "shipment_ids": _dedupe(shipment_ids or []),
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": cause_code, "rank": 1}],
            "responsible_parties": responsible_parties,
        },
        "evidence_refs": _dedupe(evidence_refs)[:30],
        "data_conflicts": data_conflicts or [],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": total_refund,
            "refund_lines": lines,
        },
        "resolution_actions": _dedupe(resolution_actions)[:8],
    }


def _verify_output(
    output: dict[str, Any], allowed_refs: set[str]
) -> tuple[dict[str, Any], str]:
    assessment = output["assessment"]
    fin = output["financial_resolution"]
    lines = fin["refund_lines"]
    expected_total = round(sum(float(line["amount_brl"]) for line in lines), 2)
    total_ok = abs(round(float(fin["recommended_refund_brl"]), 2) - expected_total) <= 0.001
    refs_ok = all(ref in allowed_refs for ref in output["evidence_refs"])
    status = assessment["case_status"]
    conf = float(assessment["confidence"])
    conf_ok = 0.0 <= conf <= 1.0
    no_action_ok = status != "no_action" or (fin["recommended_refund_brl"] == 0 and not lines)
    action_ok = status != "action_required" or bool(output["resolution_actions"])
    insuff_ok = assessment["primary_issue"] != "insufficient_evidence" or (
        conf <= 0.4 and fin["recommended_refund_brl"] == 0
    )

    if total_ok and refs_ok and conf_ok and no_action_ok and action_ok and insuff_ok:
        return output, "PASS"

    safe_refs = [ref for ref in output["evidence_refs"] if ref in allowed_refs]
    degraded = insufficient_evidence_output(
        output["case_id"],
        reason="VERIFIER_INVARIANT_FAILED",
        evidence_refs=safe_refs,
    )
    return degraded, "DOWNGRADED_VERIFICATION_FAILED"


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Implement the L3A coordinator and specialist-agent workflow here.

    The starter kit intentionally does not generate a fallback answer: submitting an
    invented answer or evidence reference would violate the evidence contract.

    ``gateway`` is idempotent and retries transient failures (see resilience.py):
    - ``await gateway.call(...)`` raises ``GatewayError`` when a source stays unreachable;
      the CLI then writes an ``insufficient_evidence`` fallback for the case.
    - ``await gateway.try_call(...)`` returns a ``ToolOutcome`` instead, so an agent can
      degrade (e.g. ``needs_investigation``) while keeping the evidence it did receive.
    An optional LLM goes through ``llm_gateway.build_llm_gateway_from_env()`` and must always
    be given a rule-based ``fallback``.
    """
    cid = case["case_id"]
    ref_orders = case.get("referenced_order_ids") or []
    order_id = ref_orders[0] if ref_orders else None
    intent = _classify_intent(case.get("customer_message") or "")

    cited_refs: list[str] = []

    def assign(agent: str, code: str) -> None:
        trace.emit(
            case_id=cid,
            event_type="task_assigned",
            actor="coordinator",
            target=agent,
            decision_code=code,
        )

    def consumed(agent: str, tool: str, evidence: dict[str, Any]) -> str:
        ref = evidence["evidence_ref"]
        cited_refs.append(ref)
        trace.emit(
            case_id=cid,
            event_type="tool_result_consumed",
            actor=agent,
            tool_name=tool,
            evidence_refs=[ref],
        )
        return ref

    def handoff(agent: str, code: str) -> None:
        trace.emit(
            case_id=cid,
            event_type="handoff",
            actor=agent,
            target="coordinator",
            decision_code=code,
        )

    async def consult_policy(topic: str, decision_code: str) -> dict[str, Any]:
        assign("policy-agent", f"LOOKUP_POLICY_{topic.upper()}")
        pol_ev = await gateway.call("get_policy", case_id=cid, topic=topic)
        pol_ref = consumed("policy-agent", "get_policy", pol_ev)
        trace.emit(
            case_id=cid,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code=decision_code,
            evidence_refs=[pol_ref],
        )
        handoff("policy-agent", decision_code)
        return pol_ev["data"]

    def finalize(draft: dict[str, Any]) -> dict[str, Any]:
        verified, code = _verify_output(draft, set(cited_refs))
        trace.emit(
            case_id=cid,
            event_type="verification_completed",
            actor="verifier",
            decision_code=code,
            evidence_refs=verified["evidence_refs"] or None,
        )
        return verified

    # --- 1. Order Agent ---
    assign("order-agent", "LOOKUP_ORDER")
    if not order_id:
        handoff("order-agent", "NO_ORDER_ID")
        return finalize(insufficient_evidence_output(cid, reason="NO_ORDER_ID_IN_CASE"))

    order_ev = await gateway.call("get_order", case_id=cid, order_id=order_id)
    consumed("order-agent", "get_order", order_ev)
    order_data = order_ev["data"]

    if not order_data.get("found", True):
        handoff("order-agent", "ORDER_NOT_FOUND")
        return finalize(
            insufficient_evidence_output(
                cid, reason="ORDER_NOT_FOUND", evidence_refs=cited_refs
            )
        )

    order_status = str(order_data.get("order_status") or "").lower()
    handoff("order-agent", f"ORDER_FOUND_{order_status.upper() or 'UNKNOWN'}")

    # --- 2. Unavailable Order Paid ---
    if order_status == "unavailable":
        assign("order-agent", "LOOKUP_ITEMS")
        items_ev = await gateway.call("get_order_items", case_id=cid, order_id=order_id)
        consumed("order-agent", "get_order_items", items_ev)
        items = items_ev["data"].get("items") or []
        item_ids = [it["item_id"] for it in items if it.get("item_id")]
        seller_ids = _dedupe([it["seller_id"] for it in items if it.get("seller_id")])
        if seller_ids:
            seller_ev = await gateway.call("get_seller", case_id=cid, seller_id=seller_ids[0])
            consumed("order-agent", "get_seller", seller_ev)
        handoff("order-agent", "ITEMS_AND_SELLER_CHECKED")

        assign("payment-agent", "CHECK_PAYMENTS")
        pay_ev = await gateway.call("get_payments", case_id=cid, order_id=order_id)
        consumed("payment-agent", "get_payments", pay_ev)
        payments = pay_ev["data"].get("payments") or []
        captured = [p for p in payments if p.get("status", "captured") == "captured"]
        captured_total = round(sum(float(p.get("payment_value", 0)) for p in captured), 2)
        payment_refs = [p["payment_reference"] for p in captured if p.get("payment_reference")]
        handoff(
            "payment-agent",
            "CAPTURED_PAYMENTS_FOUND" if captured_total > 0 else "NO_CAPTURED_PAYMENTS",
        )

        await consult_policy("refund", "APPLY_UNAVAILABLE_REFUND_POLICY")

        if captured_total > 0:
            responsible = (
                [{"party_type": "seller", "party_id": seller_ids[0]}]
                if seller_ids
                else [{"party_type": "platform", "party_id": None}]
            )
            return finalize(
                _build_output(
                    case_id=cid,
                    primary_issue="unavailable_order_paid",
                    case_status="action_required",
                    confidence=0.95,
                    order_ids=[order_id],
                    item_ids=item_ids,
                    seller_ids=seller_ids,
                    payment_references=payment_refs,
                    cause_code="ORDER_UNAVAILABLE_AFTER_PAYMENT",
                    responsible_parties=responsible,
                    evidence_refs=cited_refs,
                    refund_lines=[
                        {
                            "reason_code": "UNAVAILABLE_ORDER_FULL_REFUND",
                            "amount_brl": captured_total,
                            "entity_id": order_id,
                        }
                    ],
                    resolution_actions=["ISSUE_FULL_REFUND", "NOTIFY_CUSTOMER"],
                )
            )
        return finalize(
            _build_output(
                case_id=cid,
                primary_issue="unsupported_claim",
                case_status="no_action",
                confidence=0.90,
                order_ids=[order_id],
                item_ids=item_ids,
                seller_ids=seller_ids,
                cause_code="NO_CAPTURED_PAYMENT_FOUND",
                responsible_parties=[{"party_type": "customer", "party_id": None}],
                evidence_refs=cited_refs,
                resolution_actions=["CLOSE_NO_ACTION", "NOTIFY_CUSTOMER"],
            )
        )

    # --- 3. Refund Status (Pending / Failed) or Canceled Order Paid ---
    if intent == "refund_status" or order_status == "canceled":
        if intent == "refund_status":
            assign("refund-agent", "CHECK_REFUNDS")
            ref_ev = await gateway.call("get_refunds", case_id=cid, order_id=order_id)
            consumed("refund-agent", "get_refunds", ref_ev)
            refunds = ref_ev["data"].get("refunds") or []
            failed = [r for r in refunds if str(r.get("status", "")).lower() == "failed"]
            pending = [r for r in refunds if str(r.get("status", "")).lower() == "pending"]

            if failed:
                handoff("refund-agent", "REFUND_FAILED_DETECTED")
                await consult_policy("refund_sla", "APPLY_FAILED_REFUND_POLICY")
                pay_refs = [r["payment_reference"] for r in failed if r.get("payment_reference")]
                lines = [
                    {
                        "reason_code": "REISSUE_FAILED_REFUND",
                        "amount_brl": round(float(r.get("amount", 0)), 2),
                        "entity_id": r.get("refund_id") or order_id,
                    }
                    for r in failed
                ]
                return finalize(
                    _build_output(
                        case_id=cid,
                        primary_issue="refund_failed",
                        case_status="action_required",
                        confidence=0.95,
                        order_ids=[order_id],
                        payment_references=pay_refs,
                        cause_code="PAYMENT_PROVIDER_REFUND_FAILED",
                        responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                        evidence_refs=cited_refs,
                        refund_lines=lines,
                        resolution_actions=["REISSUE_REFUND", "NOTIFY_CUSTOMER"],
                    )
                )

            if pending:
                handoff("refund-agent", "REFUND_PENDING_WITHIN_SLA")
                await consult_policy("refund_sla", "APPLY_PENDING_REFUND_SLA_POLICY")
                pay_refs = [r["payment_reference"] for r in pending if r.get("payment_reference")]
                return finalize(
                    _build_output(
                        case_id=cid,
                        primary_issue="refund_pending",
                        case_status="no_action",
                        confidence=0.95,
                        order_ids=[order_id],
                        payment_references=pay_refs,
                        cause_code="REFUND_PROCESSING_WITHIN_SLA",
                        responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                        evidence_refs=cited_refs,
                        resolution_actions=["INFORM_CUSTOMER_REFUND_SLA"],
                    )
                )

            handoff("refund-agent", "NO_ACTIVE_REFUND_RECORD")

        # Canceled order without pending/failed refund -> check payments
        assign("payment-agent", "CHECK_PAYMENTS")
        pay_ev = await gateway.call("get_payments", case_id=cid, order_id=order_id)
        consumed("payment-agent", "get_payments", pay_ev)
        payments = pay_ev["data"].get("payments") or []
        captured = [p for p in payments if p.get("status", "captured") == "captured"]
        captured_total = round(sum(float(p.get("payment_value", 0)) for p in captured), 2)
        payment_refs = [p["payment_reference"] for p in captured if p.get("payment_reference")]
        handoff(
            "payment-agent",
            "CAPTURED_PAYMENTS_FOUND" if captured_total > 0 else "NO_CAPTURED_PAYMENTS",
        )

        await consult_policy("refund", "APPLY_CANCELED_REFUND_POLICY")

        if captured_total > 0 and order_status == "canceled":
            return finalize(
                _build_output(
                    case_id=cid,
                    primary_issue="canceled_order_paid",
                    case_status="action_required",
                    confidence=0.95,
                    order_ids=[order_id],
                    payment_references=payment_refs,
                    cause_code="CANCELED_ORDER_STILL_CHARGED",
                    responsible_parties=[{"party_type": "platform", "party_id": None}],
                    evidence_refs=cited_refs,
                    refund_lines=[
                        {
                            "reason_code": "CANCELED_ORDER_FULL_REFUND",
                            "amount_brl": captured_total,
                            "entity_id": order_id,
                        }
                    ],
                    resolution_actions=["ISSUE_FULL_REFUND", "NOTIFY_CUSTOMER"],
                )
            )
        return finalize(
            _build_output(
                case_id=cid,
                primary_issue="unsupported_claim",
                case_status="no_action",
                confidence=0.90,
                order_ids=[order_id],
                payment_references=payment_refs,
                cause_code="NO_REFUNDABLE_CHARGE_FOR_CANCELED_ORDER",
                responsible_parties=[{"party_type": "customer", "party_id": None}],
                evidence_refs=cited_refs,
                resolution_actions=["CLOSE_NO_ACTION", "NOTIFY_CUSTOMER"],
            )
        )

    # --- 4. Payment Complaints (duplicate_charge / payment_mismatch / valid_split_payment) ---
    if intent == "payment":
        assign("order-agent", "LOOKUP_ITEMS")
        items_ev = await gateway.call("get_order_items", case_id=cid, order_id=order_id)
        consumed("order-agent", "get_order_items", items_ev)
        items = items_ev["data"].get("items") or []
        item_ids = [it["item_id"] for it in items if it.get("item_id")]
        seller_ids = _dedupe([it["seller_id"] for it in items if it.get("seller_id")])
        expected_total = round(
            sum(float(it.get("price", 0)) + float(it.get("freight_value", 0)) for it in items),
            2,
        )
        handoff("order-agent", "ITEMS_TOTAL_COMPUTED")

        assign("payment-agent", "CHECK_PAYMENTS")
        pay_ev = await gateway.call("get_payments", case_id=cid, order_id=order_id)
        consumed("payment-agent", "get_payments", pay_ev)
        payments = pay_ev["data"].get("payments") or []
        captured = [p for p in payments if p.get("status", "captured") == "captured"]
        captured_total = round(sum(float(p.get("payment_value", 0)) for p in captured), 2)
        payment_refs = [p["payment_reference"] for p in captured if p.get("payment_reference")]

        # Detect duplicate capture: same authorization_id and same payment_value
        groups: dict[tuple[str, float], list[dict[str, Any]]] = defaultdict(list)
        for p in captured:
            auth_id = p.get("authorization_id")
            if auth_id:
                groups[(str(auth_id), round(float(p.get("payment_value", 0)), 2))].append(p)
        duplicates: list[dict[str, Any]] = []
        for group in groups.values():
            if len(group) >= 2:
                duplicates.extend(group[1:])

        if duplicates:
            handoff("payment-agent", "DUPLICATE_CAPTURE_DETECTED")
            await consult_policy("payments", "APPLY_DUPLICATE_CAPTURE_POLICY")
            lines = [
                {
                    "reason_code": "DUPLICATE_CAPTURE_REFUND",
                    "amount_brl": round(float(p.get("payment_value", 0)), 2),
                    "entity_id": p.get("payment_reference") or order_id,
                }
                for p in duplicates
            ]
            return finalize(
                _build_output(
                    case_id=cid,
                    primary_issue="duplicate_charge",
                    case_status="action_required",
                    confidence=0.95,
                    order_ids=[order_id],
                    item_ids=item_ids,
                    seller_ids=seller_ids,
                    payment_references=payment_refs,
                    cause_code="DUPLICATE_PAYMENT_CAPTURE",
                    responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                    evidence_refs=cited_refs,
                    refund_lines=lines,
                    resolution_actions=["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"],
                )
            )

        diff = round(captured_total - expected_total, 2)
        if items and diff > 0.01:
            handoff("payment-agent", "PAYMENT_OVERCHARGE_DETECTED")
            await consult_policy("payments", "APPLY_OVERCHARGE_POLICY")
            return finalize(
                _build_output(
                    case_id=cid,
                    primary_issue="payment_mismatch",
                    case_status="action_required",
                    confidence=0.95,
                    order_ids=[order_id],
                    item_ids=item_ids,
                    seller_ids=seller_ids,
                    payment_references=payment_refs,
                    cause_code="PAYMENT_EXCEEDS_ORDER_TOTAL",
                    responsible_parties=[{"party_type": "platform", "party_id": None}],
                    evidence_refs=cited_refs,
                    refund_lines=[
                        {
                            "reason_code": "PAYMENT_OVERCHARGE_REFUND",
                            "amount_brl": diff,
                            "entity_id": order_id,
                        }
                    ],
                    resolution_actions=["REFUND_OVERCHARGE_DIFFERENCE", "NOTIFY_CUSTOMER"],
                )
            )

        if len(captured) >= 2 and items and abs(captured_total - expected_total) <= 0.05:
            handoff("payment-agent", "VALID_SPLIT_PAYMENT_CONFIRMED")
            await consult_policy("payments", "APPLY_SPLIT_PAYMENT_POLICY")
            return finalize(
                _build_output(
                    case_id=cid,
                    primary_issue="valid_split_payment",
                    case_status="no_action",
                    confidence=0.95,
                    order_ids=[order_id],
                    item_ids=item_ids,
                    seller_ids=seller_ids,
                    payment_references=payment_refs,
                    cause_code="VALID_SPLIT_PAYMENT_MATCHES_TOTAL",
                    responsible_parties=[{"party_type": "customer", "party_id": None}],
                    evidence_refs=cited_refs,
                    resolution_actions=["EXPLAIN_SPLIT_PAYMENT"],
                )
            )

        handoff("payment-agent", "PAYMENT_VALID_NO_OVERCHARGE")
        await consult_policy("payments", "APPLY_PAYMENTS_POLICY_NO_ISSUE")
        return finalize(
            _build_output(
                case_id=cid,
                primary_issue="unsupported_claim",
                case_status="no_action",
                confidence=0.90,
                order_ids=[order_id],
                item_ids=item_ids,
                seller_ids=seller_ids,
                payment_references=payment_refs,
                cause_code="PAYMENT_MATCHES_ORDER_TOTAL",
                responsible_parties=[{"party_type": "customer", "party_id": None}],
                evidence_refs=cited_refs,
                resolution_actions=["CLOSE_NO_ACTION", "NOTIFY_CUSTOMER"],
            )
        )

    # --- 5. Delivery / General Complaints (late_delivery_* / unsupported_claim) ---
    assign("shipment-agent", "CHECK_SHIPMENT")
    ship_ev = await gateway.call("get_shipment", case_id=cid, order_id=order_id)
    consumed("shipment-agent", "get_shipment", ship_ev)
    ship_data = ship_ev["data"]

    if not ship_data.get("found", True):
        handoff("shipment-agent", "SHIPMENT_NOT_FOUND")
        return finalize(
            insufficient_evidence_output(
                cid, reason="SHIPMENT_NOT_FOUND", evidence_refs=cited_refs
            )
        )

    shipment_id = ship_data.get("shipment_id")
    shipment_ids = [shipment_id] if shipment_id else []

    # Check data conflict between order.order_delivered_customer_date and shipment.delivered_at
    order_deliv_dt = _parse_dt(order_data.get("order_delivered_customer_date"))
    ship_deliv_dt = _parse_dt(ship_data.get("delivered_at"))
    data_conflicts: list[dict[str, Any]] = []
    if order_deliv_dt and ship_deliv_dt and order_deliv_dt != ship_deliv_dt:
        await consult_policy("data_sources", "USE_SHIPMENT_AS_AUTHORITATIVE_DELIVERY_DATE")
        data_conflicts.append(
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE",
            }
        )

    authoritative_deliv_dt = ship_deliv_dt or order_deliv_dt
    estimated_dt = _parse_dt(
        order_data.get("order_estimated_delivery_date")
        or ship_data.get("estimated_delivery_date")
    )

    if not authoritative_deliv_dt or not estimated_dt:
        handoff("shipment-agent", "MISSING_DELIVERY_TIMESTAMPS")
        return finalize(
            insufficient_evidence_output(
                cid, reason="MISSING_DELIVERY_TIMESTAMPS", evidence_refs=cited_refs
            )
        )

    # Calendar-day comparison for whether delivery is late
    is_late = authoritative_deliv_dt.date() > estimated_dt.date()

    if not is_late:
        handoff("shipment-agent", "DELIVERED_ON_TIME")
        await consult_policy("late_delivery", "DELIVERY_WITHIN_ESTIMATE")
        return finalize(
            _build_output(
                case_id=cid,
                primary_issue="unsupported_claim",
                case_status="no_action",
                confidence=0.95,
                order_ids=[order_id],
                shipment_ids=shipment_ids,
                cause_code="DELIVERED_ON_OR_BEFORE_ESTIMATE",
                responsible_parties=[{"party_type": "customer", "party_id": None}],
                evidence_refs=cited_refs,
                data_conflicts=data_conflicts,
                resolution_actions=["CLOSE_NO_ACTION", "PROVIDE_DELIVERY_PROOF"],
            )
        )

    # Late delivery -> lookup items for shipping_limit_date & freight_value
    assign("order-agent", "LOOKUP_ITEMS_FOR_LATE_DELIVERY")
    items_ev = await gateway.call("get_order_items", case_id=cid, order_id=order_id)
    consumed("order-agent", "get_order_items", items_ev)
    items = items_ev["data"].get("items") or []
    item_ids = [it["item_id"] for it in items if it.get("item_id")]
    seller_ids = _dedupe([it["seller_id"] for it in items if it.get("seller_id")])
    total_freight = round(sum(float(it.get("freight_value", 0)) for it in items), 2)
    handoff("order-agent", "ITEMS_FREIGHT_AND_LIMIT_FOUND")

    limit_dts = [
        dt for it in items if (dt := _parse_dt(it.get("shipping_limit_date"))) is not None
    ]
    latest_limit_dt = (
        max(limit_dts) if limit_dts else _parse_dt(ship_data.get("shipping_limit_date"))
    )
    handed_dt = _parse_dt(
        ship_data.get("handed_to_carrier_at") or order_data.get("order_delivered_carrier_date")
    )

    await consult_policy("late_delivery", "APPLY_LATE_DELIVERY_COMPENSATION")

    # Exact timestamp (date + time) comparison for seller vs logistics responsibility
    if handed_dt and latest_limit_dt and handed_dt > latest_limit_dt:
        handoff("shipment-agent", "LATE_DELIVERY_SELLER_FAULT")
        late_sellers = _dedupe(
            [
                it["seller_id"]
                for it in items
                if it.get("seller_id")
                and (lim := _parse_dt(it.get("shipping_limit_date"))) is not None
                and handed_dt > lim
            ]
        ) or seller_ids
        responsible = (
            [{"party_type": "seller", "party_id": sid} for sid in late_sellers[:5]]
            if late_sellers
            else [{"party_type": "seller", "party_id": None}]
        )
        return finalize(
            _build_output(
                case_id=cid,
                primary_issue="late_delivery_seller",
                case_status="action_required",
                confidence=0.95,
                order_ids=[order_id],
                item_ids=item_ids,
                seller_ids=seller_ids,
                shipment_ids=shipment_ids,
                cause_code="SELLER_LATE_CARRIER_HANDOFF",
                responsible_parties=responsible,
                evidence_refs=cited_refs,
                data_conflicts=data_conflicts,
                refund_lines=[
                    {
                        "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                        "amount_brl": total_freight,
                        "entity_id": order_id,
                    }
                ]
                if total_freight > 0
                else [],
                resolution_actions=[
                    "REFUND_FREIGHT",
                    "NOTIFY_SELLER_SLA_BREACH",
                    "NOTIFY_CUSTOMER",
                ],
            )
        )

    handoff("shipment-agent", "LATE_DELIVERY_LOGISTICS_FAULT")
    return finalize(
        _build_output(
            case_id=cid,
            primary_issue="late_delivery_logistics",
            case_status="action_required",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            shipment_ids=shipment_ids,
            cause_code="CARRIER_TRANSIT_DELAY",
            responsible_parties=[
                {"party_type": "logistics_provider", "party_id": ship_data.get("carrier_id")}
            ],
            evidence_refs=cited_refs,
            data_conflicts=data_conflicts,
            refund_lines=[
                {
                    "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                    "amount_brl": total_freight,
                    "entity_id": order_id,
                }
            ]
            if total_freight > 0
            else [],
            resolution_actions=["REFUND_FREIGHT", "ESCALATE_CARRIER_SLA", "NOTIFY_CUSTOMER"],
        )
    )
