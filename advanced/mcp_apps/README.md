# Bonus 1 · MCP Apps (`case-review`)

MCP server đọc `outputs/` và `traces/` để người vận hành duyệt kết quả điều tra trước khi nộp, gắn giao diện HTML tự chứa theo extension `io.modelcontextprotocol/ui`.

## Cách chạy

```powershell
# Chạy MCP Apps server (Streamable HTTP)
.\.venv\Scripts\python.exe advanced\mcp_apps\server.py

# Chạy local MCP Apps Host demo tại http://127.0.0.1:8003 (iframe + JSON-RPC postMessage)
.\.venv\Scripts\python.exe advanced\mcp_apps\host_demo.py

# Chạy test in-process bằng MCP Client
.\.venv\Scripts\pytest.exe -q advanced\mcp_apps\test_mcp_apps.py
```

## Tính năng đã cài đặt

- `review_case(case_id)` gắn `_meta.ui.resourceUri = "ui://case-review/review.html"`, trả cả `content` text (cho host không hỗ trợ Apps) và `structuredContent` gồm `assessment`, `financial_resolution`, `responsible_parties`, `data_conflicts`, `timeline` trace, và `evidence_linkage` (phát hiện `evidence_ref` không có `tool_result_consumed`).
- `flag_case(case_id, reason_code)` có `_meta.ui.visibility = ["app"]`, idempotent, ghi vào `review/flags.jsonl` mà không sửa `outputs/`.
- `list_cases()` và `list_flagged()` cho model.
- Chặn path traversal bằng `CASE_ID_PATTERN` và kiểm `reason_code` theo `^[A-Z][A-Z0-9_]{2,79}$`.
- UI HTML tự chứa (không CDN), chỉ nhận `event.source === window.parent`, render thuần bằng `textContent` (không dùng `innerHTML`).

## Trả lời câu hỏi thảo luận

1. **Vì sao tách server duyệt khỏi Evidence Gateway?** Để tách biệt trách nhiệm và quyền truy cập (least privilege): server duyệt chỉ có quyền đọc `outputs/` và `traces/` đã chốt, không bao giờ gọi được Evidence Gateway hay sinh thêm `evidence_ref`/audit giả làm sai lệch provenance.
2. **Khi nào nên để con người duyệt trước khi hoàn tiền?** Khi `confidence < 0.7` (hoặc `needs_investigation`), khi có `data_conflicts`, khi số tiền hoàn vượt ngưỡng rủi ro (ví dụ > 200 BRL), hoặc khi phát hiện `unlinked_evidence_refs` không có `tool_result_consumed`.
3. **Dữ liệu nào không được đi qua kênh `postMessage`?** API key (`.env`, `MCP_API_KEY`), token xác thực, prompt hệ thống, chain-of-thought nội bộ và PII nhạy cảm của khách hàng không cần thiết cho việc duyệt.
