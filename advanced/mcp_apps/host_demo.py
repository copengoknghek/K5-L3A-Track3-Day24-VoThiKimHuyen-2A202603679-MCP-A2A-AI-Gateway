"""Minimal local MCP Apps Host for previewing and demoing ``case-review``.

Connects in-process to ``build_case_review_server()`` via ``mcp.Client``, renders
``ui://case-review/review.html`` in a sandboxed iframe, and bridges the MCP Apps
JSON-RPC ``postMessage`` protocol (``ui/initialize``, ``tool-input``, ``tool-result``,
``tools/call`` for ``flag_case``, and ``size-changed``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from server import UI_RESOURCE_URI, build_case_review_server

HOST_HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="utf-8" />
  <title>MCP Apps Host · Case Review Demo</title>
  <style>
    :root { font-family: system-ui, -apple-system, sans-serif; color: #0f172a; background: #e2e8f0; }
    body { margin: 0; padding: 16px; }
    .wrap { max-width: 1024px; margin: 0 auto; display: flex; flex-direction: column; gap: 12px; }
    .bar { background: #fff; border: 1px solid #cbd5e1; border-radius: 10px; padding: 12px 16px; display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
    h1 { font-size: 16px; margin: 0; margin-right: auto; }
    select, button { padding: 7px 10px; border-radius: 6px; border: 1px solid #cbd5e1; font-size: 13px; }
    button { background: #0f766e; color: #fff; border-color: #0f766e; cursor: pointer; font-weight: 600; }
    iframe { width: 100%; min-height: 540px; border: 1px solid #cbd5e1; border-radius: 10px; background: #f8fafc; }
    .log { background: #0f172a; color: #e2e8f0; border-radius: 8px; padding: 10px 12px; font-family: ui-monospace, monospace; font-size: 12px; max-height: 140px; overflow-y: auto; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="bar">
      <h1>MCP Apps Host · case-review</h1>
      <select id="caseSelect">
        <option value="L3A_MOCK_021">L3A_MOCK_021 (data_conflicts + late_delivery_logistics)</option>
        <option value="L3A_MOCK_022">L3A_MOCK_022 (2 sellers + data_conflicts)</option>
        <option value="L3A_MOCK_007">L3A_MOCK_007 (insufficient_evidence)</option>
        <option value="L3A_MOCK_001">L3A_MOCK_001 (canceled_order_paid)</option>
      </select>
      <button id="openBtn" type="button">Mở review_case</button>
    </div>
    <iframe id="appFrame" sandbox="allow-scripts" src="/resource"></iframe>
    <div class="log" id="rpcLog">Host ready. Waiting for iframe ui/initialize...</div>
  </div>

  <script>
    (function () {
      const frame = document.getElementById("appFrame");
      const rpcLog = document.getElementById("rpcLog");
      let initialized = false;

      function log(line) {
        rpcLog.textContent += "\\n" + line;
        rpcLog.scrollTop = rpcLog.scrollHeight;
      }

      async function openCase(caseId) {
        log("Host -> View: ui/notifications/tool-input (" + caseId + ")");
        frame.contentWindow.postMessage({
          jsonrpc: "2.0",
          method: "ui/notifications/tool-input",
          params: { arguments: { case_id: caseId } }
        }, "*");

        const resp = await fetch("/api/call", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: "review_case", arguments: { case_id: caseId } })
        });
        const result = await resp.json();
        log("Host -> View: ui/notifications/tool-result (" + caseId + ")");
        frame.contentWindow.postMessage({
          jsonrpc: "2.0",
          method: "ui/notifications/tool-result",
          params: result
        }, "*");
      }

      window.addEventListener("message", async (event) => {
        if (event.source !== frame.contentWindow) return;
        const msg = event.data;
        if (!msg || msg.jsonrpc !== "2.0") return;

        if (msg.method === "ui/initialize") {
          log("View -> Host: ui/initialize (protocolVersion=" + (msg.params && msg.params.protocolVersion) + ")");
          frame.contentWindow.postMessage({
            jsonrpc: "2.0",
            id: msg.id,
            result: { protocolVersion: "2026-01-26", hostInfo: { name: "day24-local-host", version: "1.0.0" }, hostCapabilities: {} }
          }, "*");
        } else if (msg.method === "ui/notifications/initialized") {
          log("View -> Host: ui/notifications/initialized");
          if (!initialized) {
            initialized = true;
            await openCase(document.getElementById("caseSelect").value);
          }
        } else if (msg.method === "ui/notifications/size-changed") {
          const h = msg.params && msg.params.height;
          if (h && h > 200) frame.style.height = (h + 24) + "px";
        } else if (msg.method === "tools/call") {
          log("View -> Host: tools/call " + JSON.stringify(msg.params));
          const resp = await fetch("/api/call", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(msg.params)
          });
          const result = await resp.json();
          frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result }, "*");
          log("Host -> View: tools/call result -> " + JSON.stringify(result.structuredContent || result));
        }
      });

      document.getElementById("openBtn").addEventListener("click", () => {
        openCase(document.getElementById("caseSelect").value);
      });
    })();
  </script>
</body>
</html>
"""


def create_host_app(root: Path | None = None) -> Starlette:
    mcp_server = build_case_review_server(root or Path.cwd())

    async def index(_request: Request) -> HTMLResponse:
        return HTMLResponse(HOST_HTML)

    async def resource(_request: Request) -> HTMLResponse:
        async with Client(mcp_server) as client:
            res = await client.read_resource(UI_RESOURCE_URI)
            return HTMLResponse(res.contents[0].text)

    async def call_tool(request: Request) -> JSONResponse:
        body: dict[str, Any] = await request.json()
        name = str(body.get("name") or "")
        args = body.get("arguments") or {}
        async with Client(mcp_server) as client:
            res = await client.call_tool(name, args)
            return JSONResponse(
                {
                    "isError": bool(res.is_error),
                    "content": [
                        {"type": "text", "text": getattr(b, "text", "")} for b in res.content
                    ],
                    "structuredContent": res.structured_content,
                }
            )

    return Starlette(
        routes=[
            Route("/", index),
            Route("/resource", resource),
            Route("/api/call", call_tool, methods=["POST"]),
        ]
    )


def main() -> None:
    import uvicorn

    uvicorn.run(create_host_app(Path.cwd()), host="127.0.0.1", port=8003)


if __name__ == "__main__":
    main()
