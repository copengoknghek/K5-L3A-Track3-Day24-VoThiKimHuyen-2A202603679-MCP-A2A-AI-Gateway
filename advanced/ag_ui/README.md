# Bonus 2 · AG-UI Timeline & Chat

Web app 2 khung chuẩn giao thức **AG-UI** (SSE) bọc quanh `solve_case` bằng `ObservingGateway` và `ObservingTrace` mà **không sửa `workflow.py`**.

## Cách chạy

```powershell
# 1. Đảm bảo day24 mock-server đang chạy (có thể thử --fault-rate 0.05)
.\.venv\Scripts\day24.exe mock-server --fault-rate 0.05

# 2. Chạy AG-UI web app tại http://127.0.0.1:8002
.\.venv\Scripts\python.exe advanced\ag_ui\app.py

# 3. Chạy bộ test thứ tự sự kiện, JSON Patch, chat và RUN_ERROR
.\.venv\Scripts\pytest.exe -q advanced\ag_ui\test_ag_ui.py
```

## Tính năng đã cài đặt

- **Khung 1 (Timeline điều tra)**: stream `RUN_STARTED`, `STATE_SNAPSHOT`, `TOOL_CALL_START/ARGS/END/RESULT` (chỉ gửi tóm tắt `{evidence_ref, domain, found}`), `STEP_STARTED/FINISHED`, `STATE_DELTA` (JSON Patch), `TEXT_MESSAGE_*`, `RUN_FINISHED` (hoặc `RUN_ERROR` nếu solver lỗi).
- **Khung 2 (Chat)**: hỏi tiếp trong cùng `threadId` (`hoàn bao nhiêu?`, `ai chịu trách nhiệm?`, `bằng chứng nào?`, `có xung đột dữ liệu không?`) — trả lời hoàn toàn từ `output` đã chốt.
- Ghi trace demo ra `traces/agui-trace.jsonl`, không trộn vào `traces/trace.jsonl` của bài nộp.
- Frontend tự parse SSE bằng `fetch` + `ReadableStream` và tự áp JSON Patch, không phụ thuộc CDN/framework ngoài.

## Trả lời câu hỏi thảo luận

1. **Vì sao `TOOL_CALL_RESULT` chỉ nên mang tóm tắt (`evidence_ref`, `domain`, `found`) thay vì toàn bộ dữ liệu?** Để giảm băng thông SSE và bảo vệ dữ liệu nhạy cảm (PII khách hàng, thông tin thẻ/thanh toán) không bị lộ ra trình duyệt frontend trong khi vẫn đủ thông tin kiểm chứng provenance.
2. **`STATE_SNAPSHOT` so với `STATE_DELTA`: khi nào nên gửi lại snapshot?** Gửi `STATE_SNAPSHOT` lúc khởi tạo run hoặc khi client kết nối lại/mất đồng bộ phiên; trong quá trình chạy dùng `STATE_DELTA` (JSON Patch) để cập nhật nhẹ từng phần tử timeline và output cuối.
3. **Nếu người dùng đóng tab giữa chừng, backend nên làm gì?** Khi kết nối SSE bị ngắt, vòng `finally` trong `stream_investigation` tự động `task.cancel()` worker đang chạy để giải phóng tài nguyên, đóng các step đang mở và tránh tiếp tục gọi MCP không cần thiết.
