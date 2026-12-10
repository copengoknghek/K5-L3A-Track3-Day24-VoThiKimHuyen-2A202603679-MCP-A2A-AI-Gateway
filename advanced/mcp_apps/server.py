"""Bonus 1 · MCP Apps server (`case-review`) for human-in-the-loop case review.

Reads only ``outputs/`` and ``traces/`` (never touches the Evidence Gateway or ``mock-data/``),
serves a self-contained MCP Apps HTML UI at ``ui://case-review/review.html``, and writes
idempotent operator review flags to ``review/flags.jsonl``.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer

from student_agent.cases import CASE_ID_PATTERN

UI_RESOURCE_URI = "ui://case-review/review.html"
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")

REVIEW_HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="utf-8" />
  <title>Case Review · MCP Apps</title>
  <style>
    :root { font-family: system-ui, -apple-system, sans-serif; color: #182230; background: #f8fafc; }
    body { margin: 0; padding: 16px; }
    .card { background: #fff; border: 1px solid #d0d7de; border-radius: 10px; padding: 14px 16px; margin-bottom: 12px; }
    h1 { font-size: 18px; margin: 0 0 8px 0; }
    h2 { font-size: 14px; margin: 0 0 8px 0; color: #334155; text-transform: uppercase; letter-spacing: 0.03em; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 8px; }
    .kpi { background: #f1f5f9; border-radius: 8px; padding: 8px 10px; }
    .kpi-label { font-size: 11px; color: #475569; }
    .kpi-val { font-size: 14px; font-weight: 600; margin-top: 2px; word-break: break-word; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; border-bottom: 1px solid #e2e8f0; padding: 6px 8px; vertical-align: top; }
    th { color: #475569; font-weight: 600; background: #f8fafc; }
    .badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 600; }
    .ok { background: #dcfce7; color: #166534; }
    .warn { background: #fef3c7; color: #92400e; }
    .err { background: #fee2e2; color: #991b1b; }
    .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
    select, button { padding: 7px 10px; border-radius: 6px; border: 1px solid #cbd5e1; font-size: 13px; }
    button { background: #1d4ed8; color: #fff; border-color: #1d4ed8; cursor: pointer; font-weight: 600; }
    button:disabled { opacity: 0.6; cursor: default; }
    #status { font-size: 13px; color: #334155; margin-top: 8px; }
  </style>
</head>
<body>
  <div class="card">
    <h1 id="title">Case Review</h1>
    <div class="grid">
      <div class="kpi"><div class="kpi-label">Primary Issue</div><div class="kpi-val" id="primaryIssue">-</div></div>
      <div class="kpi"><div class="kpi-label">Case Status</div><div class="kpi-val" id="caseStatus">-</div></div>
      <div class="kpi"><div class="kpi-label">Confidence</div><div class="kpi-val" id="confidence">-</div></div>
      <div class="kpi"><div class="kpi-label">Refund (BRL)</div><div class="kpi-val" id="refundTotal">-</div></div>
    </div>
  </div>

  <div class="card">
    <h2>Responsible Parties &amp; Data Conflicts</h2>
    <div id="parties">-</div>
    <div id="conflicts" style="margin-top:6px;">-</div>
  </div>

  <div class="card">
    <h2>Evidence Refs &amp; Trace Linkage</h2>
    <table>
      <thead><tr><th>Evidence Ref</th><th>Consumed By</th><th>Status</th></tr></thead>
      <tbody id="evidenceBody"></tbody>
    </table>
  </div>

  <div class="card">
    <h2>Trace Timeline</h2>
    <table>
      <thead><tr><th>Time</th><th>Actor</th><th>Event</th><th>Decision / Tool</th></tr></thead>
      <tbody id="timelineBody"></tbody>
    </table>
  </div>

  <div class="card">
    <h2>Operator Action (UI-only)</h2>
    <div class="row">
      <select id="reasonSelect">
        <option value="NEEDS_SUPERVISOR_CHECK">NEEDS_SUPERVISOR_CHECK</option>
        <option value="HIGH_REFUND_VERIFY">HIGH_REFUND_VERIFY</option>
        <option value="DATA_CONFLICT_REVIEW">DATA_CONFLICT_REVIEW</option>
        <option value="UNLINKED_EVIDENCE">UNLINKED_EVIDENCE</option>
      </select>
      <button id="flagBtn" type="button">Flag Case</button>
    </div>
    <div id="status">Waiting for tool-result...</div>
  </div>

  <script>
    (function () {
      let currentCaseId = null;
      let nextId = 1;
      const pending = new Map();

      function postRpc(payload) {
        if (window.parent && window.parent !== window) {
          window.parent.postMessage(payload, "*");
        }
      }

      function sendRequest(method, params) {
        const id = nextId++;
        return new Promise((resolve, reject) => {
          pending.set(id, { resolve, reject });
          postRpc({ jsonrpc: "2.0", id, method, params });
        });
      }

      function sendNotification(method, params) {
        postRpc({ jsonrpc: "2.0", method, params });
      }

      function notifySize() {
        sendNotification("ui/notifications/size-changed", {
          width: document.documentElement.scrollWidth,
          height: document.documentElement.scrollHeight
        });
      }

      function clearNode(node) {
        while (node.firstChild) node.removeChild(node.firstChild);
      }

      function addCell(tr, text, badgeClass) {
        const td = document.createElement("td");
        if (badgeClass) {
          const span = document.createElement("span");
          span.className = "badge " + badgeClass;
          span.textContent = text;
          td.appendChild(span);
        } else {
          td.textContent = text;
        }
        tr.appendChild(td);
      }

      function renderCase(data) {
        if (!data) return;
        currentCaseId = data.case_id || null;
        document.getElementById("title").textContent = "Case Review · " + (currentCaseId || "Unknown");
        const a = data.assessment || {};
        document.getElementById("primaryIssue").textContent = String(a.primary_issue || "-");
        document.getElementById("caseStatus").textContent = String(a.case_status || "-");
        document.getElementById("confidence").textContent = String(a.confidence ?? "-");
        const fin = data.financial_resolution || {};
        document.getElementById("refundTotal").textContent = String(fin.recommended_refund_brl ?? 0) + " BRL";

        const parties = (data.responsible_parties || []).map(p => (p.party_type || "unknown") + (p.party_id ? " (" + p.party_id + ")" : ""));
        document.getElementById("parties").textContent = "Responsible: " + (parties.length ? parties.join(", ") : "none");

        const conflicts = (data.data_conflicts || []).map(c => c.field + ": " + (c.sources || []).join(" vs ") + " -> " + c.selected_source);
        document.getElementById("conflicts").textContent = "Conflicts: " + (conflicts.length ? conflicts.join("; ") : "none");

        const evBody = document.getElementById("evidenceBody");
        clearNode(evBody);
        for (const item of data.evidence_linkage || []) {
          const tr = document.createElement("tr");
          addCell(tr, String(item.evidence_ref || ""));
          addCell(tr, (item.consumed_by || []).join(", ") || "không liên kết");
          addCell(tr, item.linked ? "LINKED" : "UNLINKED", item.linked ? "ok" : "err");
          evBody.appendChild(tr);
        }

        const tlBody = document.getElementById("timelineBody");
        clearNode(tlBody);
        for (const ev of data.timeline || []) {
          const tr = document.createElement("tr");
          addCell(tr, String(ev.occurred_at || ""));
          addCell(tr, String(ev.actor || ""));
          addCell(tr, String(ev.event_type || ""));
          addCell(tr, String(ev.decision_code || ev.tool_name || "-"));
          tlBody.appendChild(tr);
        }

        document.getElementById("status").textContent = "Loaded case " + (currentCaseId || "");
        notifySize();
      }

      document.getElementById("flagBtn").addEventListener("click", async () => {
        if (!currentCaseId) return;
        const reason = document.getElementById("reasonSelect").value;
        const btn = document.getElementById("flagBtn");
        const status = document.getElementById("status");
        btn.disabled = true;
        status.textContent = "Flagging " + currentCaseId + " (" + reason + ")...";
        try {
          await sendRequest("tools/call", {
            name: "flag_case",
            arguments: { case_id: currentCaseId, reason_code: reason }
          });
          status.textContent = "Flagged " + currentCaseId + " with " + reason + ".";
        } catch (err) {
          status.textContent = "Flag failed: " + String(err);
        } finally {
          btn.disabled = false;
          notifySize();
        }
      });

      window.addEventListener("message", (event) => {
        if (event.source !== window.parent) return;
        const msg = event.data;
        if (!msg || msg.jsonrpc !== "2.0") return;

        if (msg.id !== undefined && pending.has(msg.id)) {
          const h = pending.get(msg.id);
          pending.delete(msg.id);
          if (msg.error) h.reject(msg.error.message || "RPC error");
          else h.resolve(msg.result);
          return;
        }

        if (msg.method === "ui/notifications/tool-input") {
          const cid = msg.params && msg.params.arguments && msg.params.arguments.case_id;
          if (cid) document.getElementById("status").textContent = "Loading case " + cid + "...";
        } else if (msg.method === "ui/notifications/tool-result") {
          const sc = msg.params && msg.params.structuredContent;
          if (sc) renderCase(sc);
        }
      });

      sendRequest("ui/initialize", {
        protocolVersion: "2026-01-26",
        appInfo: { name: "case-review-ui", version: "1.0.0" },
        appCapabilities: {}
      }).then(() => {
        sendNotification("ui/notifications/initialized", {});
        notifySize();
      }).catch(() => {});
    })();
  </script>
</body>
</html>
"""


def _validate_case_id(case_id: str) -> str:
    if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
        raise ValueError(f"invalid case_id: {case_id!r}")
    return case_id


def _validate_reason_code(reason_code: str) -> str:
    if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
        raise ValueError(f"invalid reason_code: {reason_code!r}")
    return reason_code


def _load_trace_for_case(traces_dir: Path, case_id: str) -> list[dict[str, Any]]:
    trace_file = traces_dir / "trace.jsonl"
    if not trace_file.is_file():
        return []
    events: list[dict[str, Any]] = []
    for line in trace_file.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if event.get("case_id") == case_id:
            events.append(event)
    return events


def _load_flags(flags_path: Path) -> list[dict[str, Any]]:
    if not flags_path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in flags_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def build_case_review_server(root: Path | None = None) -> MCPServer:
    """Construct the read-only ``case-review`` MCP Apps server rooted at ``root``."""
    base = (root or Path.cwd()).resolve()
    outputs_dir = (base / "outputs").resolve()
    traces_dir = (base / "traces").resolve()
    flags_path = (base / "review" / "flags.jsonl").resolve()

    apps = Apps()
    apps.add_html_resource(
        UI_RESOURCE_URI,
        REVIEW_HTML,
        name="case-review-ui",
        title="Case Review UI",
        description="Human-in-the-loop review view for Day 24 agent outputs and traces.",
    )

    @apps.tool(
        resource_uri=UI_RESOURCE_URI,
        description="Inspect a solved case output, trace timeline, and evidence linkage.",
    )
    def review_case(case_id: str) -> types.CallToolResult:
        cid = _validate_case_id(case_id)
        output_path = (outputs_dir / f"{cid}.json").resolve()
        if output_path.parent != outputs_dir or not output_path.is_file():
            raise ValueError(f"output not found for case_id: {cid}")
        output = json.loads(output_path.read_text(encoding="utf-8"))
        trace_events = _load_trace_for_case(traces_dir, cid)

        consumed_map: dict[str, list[str]] = {}
        timeline: list[dict[str, Any]] = []
        for ev in trace_events:
            timeline.append(
                {
                    "occurred_at": ev.get("occurred_at"),
                    "actor": ev.get("actor"),
                    "event_type": ev.get("event_type"),
                    "decision_code": ev.get("decision_code"),
                    "tool_name": ev.get("tool_name"),
                }
            )
            if ev.get("event_type") == "tool_result_consumed":
                actor = str(ev.get("actor") or "unknown")
                for ref in ev.get("evidence_refs") or []:
                    consumed_map.setdefault(ref, [])
                    if actor not in consumed_map[ref]:
                        consumed_map[ref].append(actor)

        evidence_linkage: list[dict[str, Any]] = []
        unlinked_refs: list[str] = []
        for ref in output.get("evidence_refs") or []:
            actors = consumed_map.get(ref, [])
            linked = bool(actors)
            if not linked:
                unlinked_refs.append(ref)
            evidence_linkage.append(
                {
                    "evidence_ref": ref,
                    "consumed_by": actors,
                    "linked": linked,
                    "status": "linked" if linked else "không liên kết",
                }
            )

        payload: dict[str, Any] = {
            "case_id": cid,
            "assessment": output.get("assessment", {}),
            "financial_resolution": output.get("financial_resolution", {}),
            "responsible_parties": (output.get("root_cause_analysis") or {}).get(
                "responsible_parties", []
            ),
            "data_conflicts": output.get("data_conflicts", []),
            "timeline": timeline,
            "evidence_linkage": evidence_linkage,
            "unlinked_evidence_refs": unlinked_refs,
        }
        assessment = payload["assessment"]
        fin = payload["financial_resolution"]
        summary = (
            f"Case {cid}: {assessment.get('primary_issue')} "
            f"({assessment.get('case_status')}, confidence={assessment.get('confidence')}), "
            f"refund={fin.get('recommended_refund_brl', 0)} BRL, "
            f"evidence={len(evidence_linkage)} (unlinked={len(unlinked_refs)}), "
            f"trace_events={len(timeline)}."
        )
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=summary)],
            structured_content=payload,
        )

    @apps.tool(
        resource_uri=UI_RESOURCE_URI,
        visibility=["app"],
        description="Idempotently flag a case for manual follow-up (UI-only).",
    )
    def flag_case(case_id: str, reason_code: str) -> types.CallToolResult:
        cid = _validate_case_id(case_id)
        reason = _validate_reason_code(reason_code)
        flags_path.parent.mkdir(parents=True, exist_ok=True)
        existing = _load_flags(flags_path)
        for row in existing:
            if row.get("case_id") == cid and row.get("reason_code") == reason:
                return types.CallToolResult(
                    content=[
                        types.TextContent(
                            type="text",
                            text=f"Case {cid} already flagged with {reason}.",
                        )
                    ],
                    structured_content={"flagged": True, "created": False, "record": row},
                )
        record = {
            "case_id": cid,
            "reason_code": reason,
            "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        with flags_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return types.CallToolResult(
            content=[
                types.TextContent(
                    type="text",
                    text=f"Flagged case {cid} with {reason}.",
                )
            ],
            structured_content={"flagged": True, "created": True, "record": record},
        )

    mcp = MCPServer("case-review", extensions=[apps])

    @mcp.tool(description="List available solved case IDs in outputs/.")
    def list_cases() -> dict[str, Any]:
        if not outputs_dir.is_dir():
            return {"cases": []}
        ids = sorted(
            p.stem for p in outputs_dir.glob("*.json") if CASE_ID_PATTERN.fullmatch(p.stem)
        )
        return {"cases": ids, "count": len(ids)}

    @mcp.tool(description="List all flagged cases recorded in review/flags.jsonl.")
    def list_flagged() -> dict[str, Any]:
        flags = _load_flags(flags_path)
        return {"flags": flags, "count": len(flags)}

    return mcp


def main() -> None:
    server = build_case_review_server(Path.cwd())
    server.run(transport="streamable-http")


if __name__ == "__main__":
    main()
