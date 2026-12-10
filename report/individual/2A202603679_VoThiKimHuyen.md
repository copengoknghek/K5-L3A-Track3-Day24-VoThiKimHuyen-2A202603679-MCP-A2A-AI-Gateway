# Báo cáo Day 24 · Track 3 · Vo Thi Kim Huyen · 2A202603679

Fork: https://github.com/copengoknghek/K5-L3A-Track3-Day24-VoThiKimHuyen-2A202603679-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `bc1a67f`

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Server không tiêm lỗi 503, toàn bộ ~342 lời gọi MCP đều thành công ngay lần thử đầu tiên nên không có retry và không có case nào bị fallback. |
| `fault=0.05` | 15–22 (kỳ vọng ~18) | 0 (tối đa 1) | Với `fault_rate = 0.05` và 342 logical requests, kỳ vọng số lần retry là $342 \times (0.05 + 0.05^2) \approx 18$. Xác suất một request lỗi cả 3 lần liên tiếp là $0.05^3 = 0.000125$, nên kỳ vọng số case fallback $\approx 0.04 \approx 0$. |
| `fault=0.2` | 70–95 (kỳ vọng ~82) | 2–4 (kỳ vọng ~3) | Với `fault_rate = 0.2`, kỳ vọng số retry là $342 \times (0.2 + 0.2^2) \approx 82$. Xác suất thất bại cả 3 lần là $0.2^3 = 0.008$, tương ứng $342 \times 0.008 \approx 2.7$ request hết retry, dẫn tới khoảng 2–4 case bị rơi vào fallback `insufficient_evidence`. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- Mức `fault=0` (`retries=0`, `fallback_cases=0`) và `fault=0.05` (`retries=15`, `fallback_cases=0`) khớp hoàn toàn với khoảng dự đoán.
- Ở mức `fault=0.2`, `retries=95` nằm đúng biên trên dự đoán (70–95), còn `fallback_cases=1` thấp hơn khoảng dự đoán (2–4). Nguyên nhân do phân phối ngẫu nhiên nhị thức trên số mẫu hữu hạn (340 request, xác suất $p^3 = 0.008$ có phương sai đáng kể nên 1 case fallback nằm trong dao động tự nhiên) và một phần do khi 1 case dừng sớm sau 3 lần lỗi thì nó không phát sinh thêm 2 request tiếp theo (nên `requests` giảm từ 342 xuống 340).

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `82221e4ce0ef` | 342 | 342 | 0 | 0 | 0 |
| `fault=0.05` | `82221e4ce0ef` | 342 | 357 | 15 | 0 | 0 |
| `fault=0.2` | `82221e4ce0ef` | 340 | 435 | 95 | 1 | 1 |
| `final` | `82221e4ce0ef` | 342 | 342 | 0 | 0 | 0 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở `fault=0.05`, `ResilientGateway` thực hiện `15` retry và che phủ hoàn toàn 100% lỗi (`failures=0`, `fallback_cases=0` trên 100 case). Lên tới `fault=0.2`, `95` retry vẫn cứu được hầu hết lỗi nhưng có `1` request thất bại cả 3 lần liên tiếp (`failures=1`, `fallback_cases=1`).
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** Mỗi lần retry tạo thêm 1 lời gọi thật lên server mà không tăng số logical request (`server_calls = requests + retries`). Cụ thể: tại `fault=0`, chênh lệch là `342 - 342 = 0`; tại `fault=0.05`, chênh lệch là `357 - 342 = 15` (tăng 4,4%); tại `fault=0.2`, chênh lệch là `435 - 340 = 95` (tăng 27,9%).
- **Case bị fallback ở `fault=0.2` và ảnh hưởng tới kết luận:** Khi 1 request hết 3 lần retry (`GatewayError(transient)`), CLI ghi fallback `primary_issue = insufficient_evidence`, `case_status = needs_investigation`, `confidence = 0.2`, `recommended_refund_brl = 0` và dừng các lời gọi tool còn lại của case đó (khiến `requests` còn 340 thay vì 342). Kết luận an toàn vì không đoán dữ liệu, nhưng nếu nộp kết quả của lần chạy này thì case fallback sẽ mất evidence bắt buộc và có nguy cơ 0 điểm; do đó cần chạy lại bản `final` ở `fault=0` (`fallback_cases=0`) trước khi đóng gói.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -             
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -             
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -             
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- Với `server_503_twice`, hệ `naive` crash ngay ở lần gọi đầu (`calls=1`) do lỗi `503 service unavailable`; `ResilientGateway._call_with_retry()` phân loại lỗi qua `classify()` thành `ErrorKind.TRANSIENT`, tự retry có exponential backoff + jitter tối đa `max_attempts=3` (thực hiện `retry=2`, `calls=4`) và hoàn thành `OK`.
- Với `duplicate_calls`, hệ `naive` gọi lặp 5 lần (`calls=5`); `ResilientGateway` dùng `idempotency_key(case_id, tool_name, arguments)` cùng cache `_results` và gộp in-flight `_inflight`, giảm xuống còn `calls=2` (`dedup=3`).

## 3. Phân tích 3 case

### 3.1 Một case `insufficient_evidence`: `L3A_MOCK_007`

- **Lời khách:** `"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"`
- **Luồng agent & tool:** `coordinator` giao `order-agent` (`LOOKUP_ORDER`) → `order-agent` gọi `get_order(order_id="17730abfa8d9d28e57620c6e99043790")` → server trả `data.found = false` kèm `evidence_ref`: `ev_MOCK_CYS1hmc_nVYyN0JWoI-yVZ7GSqoT3BGH`.
- **Kết luận & confidence:** Vì đơn không tồn tại trong hệ thống, đây là bằng chứng của sự vắng mặt. `order-agent` handoff `ORDER_NOT_FOUND`, `verifier` duyệt `PASS`, hệ thống trả `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.2`, `recommended_refund_brl = 0`, `resolution_actions = ["ESCALATE_TO_MANUAL_REVIEW"]`, và trích dẫn đúng `ev_MOCK_CYS1hmc_nVYyN0JWoI-yVZ7GSqoT3BGH`.

### 3.2 Một case có `data_conflicts`: `L3A_MOCK_021`

- **Lời khách:** `"Order be8e82214fcaada34c6b645f54e20737 arrived 22 days late. I want compensation."`
- **Luồng agent & tool:**
  - `order-agent` gọi `get_order` (`ev_MOCK_hIw3vyoLhcQrirUZ8pAbiZGHoM7nYqAJ`) và sau đó `get_order_items` (`ev_MOCK_0ODLCUeF4haxWofuDQQsvrANBjE2Q-Cz`, lấy `freight_value = 14.1` và `shipping_limit_date`).
  - `shipment-agent` gọi `get_shipment` (`ev_MOCK_iEwwsPZWXZ4DF9iK9wCw5nyrUxq2SHN9`), phát hiện `order.order_delivered_customer_date` khác với `shipment.delivered_at`.
  - `policy-agent` gọi `get_policy(topic="data_sources")` (`ev_MOCK_ZXWY6-Nr3QrBPx6Y6Yyoiq-UTY_W9srT`) → chọn `shipment` làm nguồn chính thức và ghi vào `data_conflicts` (`field="delivered_at"`, `sources=["order", "shipment"]`, `selected_source="shipment"`, `resolution_code="CARRIER_TRACKING_AUTHORITATIVE"`).
  - `policy-agent` gọi tiếp `get_policy(topic="late_delivery")` (`ev_MOCK_LbSKy-Jrx3c3akRkGZGQ-l6ehYZD_pN9`).
- **Kết luận & confidence:** Giao trễ so với ngày hẹn (tính theo ngày lịch), seller bàn giao đúng hạn nên lỗi thuộc hãng vận chuyển `carrier_loggi` → `primary_issue = "late_delivery_logistics"`, `case_status = "action_required"`, `confidence = 0.95`, hoàn `14.1` BRL tiền ship (`entity_id = "be8e82214fcaada34c6b645f54e20737"`).

### 3.3 Một case dễ sai / từng cần chỉnh sửa: `L3A_MOCK_022`

- **Lời khách:** `"Order e6b23db78d4473c921fb9315e04b5c0f arrived 11 days late. I want compensation."`
- **Vì sao từng dễ sai / không chắc:** Đơn này vừa có **xung đột nguồn dữ liệu** (`data_conflicts` trên `delivered_at`) vừa có **2 item từ 2 seller khác nhau** (`c1d1ebb4745cc43cb6f05e9c8a705c9a` và `cac4c8e7b1ca6252d8f20b2fc1a2e4af`). Ở phiên bản nháp đầu tiên của `workflow.py`, khi kết luận `late_delivery_seller`, code chỉ gán `responsible_parties` cho `seller_ids[0]`, bỏ sót seller thứ hai trong trường hợp cả hai item đều quá `shipping_limit_date` so với `handed_to_carrier_at`.
- **Cách đã sửa:** Cập nhật logic lọc tất cả các `seller_id` có `handed_to_carrier_at > item.shipping_limit_date` (so sánh đầy đủ ngày và giờ theo đúng `GUIDE.md`), đưa đầy đủ cả 2 seller vào `responsible_parties`, và dùng 5 `evidence_ref` (`ev_MOCK_a3C6hSFYK9fgEVEd0IEYCoSbQCM6fYRN`, `ev_MOCK_ZIEv3sbEI_cCDFz5KDfdBWEwRmaQjU46`, `ev_MOCK_q7-_yKwrOmSmDvS0G5Ffl1X6TViOTNqL`, `ev_MOCK_qd-hCP_BlYtYvqXZo5VOFS-u8IFX9JAJ`, `ev_MOCK_NWLuHWFolb3rdkAUg2xBTUx--bzni764`) để chốt `late_delivery_seller`, hoàn tổng `freight_value = 32.65` BRL, `confidence = 0.95`.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Kết quả phản ánh logic xử lý trên tập quy tắc sạch và đồng nhất; trong vận hành thực tế, dữ liệu hoàn tiền và giao dịch thẻ có nhiều trạng thái trung gian (chargeback, partial capture, hủy một phần) hơn nên luật hiện tại chưa bao quát hết. |
| Lời khiếu nại sinh từ mẫu câu | Bộ phân loại intent theo từ khóa đạt độ chính xác rất cao trên 18 mẫu câu tiếng Anh chuẩn, nhưng sẽ giảm mạnh với tin nhắn thực tế đa ngôn ngữ, viết tắt, sai chính tả hoặc ghép nhiều yêu cầu cùng lúc. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Mô hình lỗi 503 độc lập (i.i.d.) giúp retry có backoff che phủ tốt ở mức 0,05; nhưng ngoài thực tế lỗi thường xảy ra theo cụm (correlated outage/cascade), khi đó retry 3 lần sẽ không đủ và cần circuit breaker hoặc queue bất đồng bộ. |
| Chấm bằng scorer so với đáp án có sẵn | Điểm cao trên scorer chứng minh hệ tuân thủ schema, provenance và luật nội bộ, nhưng chưa đo được chất lượng giao tiếp với khách hàng hay xử lý các ngoại lệ chính sách cần phán đoán của nhân viên CSKH thật. |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

- Tài liệu đã đọc trong repo: `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `contracts/schemas/l3a-output-v2.schema.json`, `contracts/schemas/trace-event-v1.schema.json`.
- Công cụ AI hỗ trợ (Antigravity / Gemini): hỗ trợ thiết kế cấu trúc multi-agent trong `src/student_agent/workflow.py`, kiểm tra các edge case (nhiều seller, xung đột nguồn dữ liệu `data_conflicts`, `unavailable_order_paid` không có item), rà soát schema/lint và tổng hợp báo cáo từ số liệu chạy thực tế. Toàn bộ logic và kết quả đã được kiểm tra và chạy trực tiếp trên máy cá nhân.

## 6. Bonus (nếu làm)

Đã hoàn thành cả **2 bài nâng cao** trong thư mục `advanced/` (không sửa `workflow.py`, không ảnh hưởng `outputs/` hay `submission.zip`):

### 6.1 Bonus 1 · MCP Apps (`advanced/mcp_apps/`)

- **Thư mục & README:** `advanced/mcp_apps/server.py`, `advanced/mcp_apps/test_mcp_apps.py`, `advanced/mcp_apps/README.md`.
- **Kiến trúc:** MCP server `case-review` dùng `mcp.server.apps.Apps`, chỉ đọc `outputs/` và `traces/trace.jsonl`, phục vụ UI HTML tự chứa tại `ui://case-review/review.html` (MIME `text/html;profile=mcp-app`, thuần `textContent`, kiểm `event.source === window.parent`, hỗ trợ đầy đủ giao thức `ui/initialize` → `ui/notifications/initialized` → `tool-input`/`tool-result` → `tools/call` → `size-changed`).
  - `review_case(case_id)`: gắn `_meta.ui.resourceUri`, trả cả `content` text và `structuredContent`, phát hiện `evidence_ref` không có `tool_result_consumed` tương ứng, chặn path traversal (`../secrets`) bằng `CASE_ID_PATTERN`.
  - `flag_case(case_id, reason_code)`: gắn `_meta.ui.visibility = ["app"]`, idempotent, ghi vào `review/flags.jsonl`.
  - `list_cases()` và `list_flagged()` cho model.
- **Cách chạy & test:**
  - Chạy server: `.\.venv\Scripts\python.exe advanced\mcp_apps\server.py`
  - Chạy local MCP Apps Host demo tại `http://127.0.0.1:8003`: `.\.venv\Scripts\python.exe advanced\mcp_apps\host_demo.py`
  - Chạy test in-process (`mcp.Client`): `.\.venv\Scripts\pytest.exe -q advanced\mcp_apps\test_mcp_apps.py` → **1 passed**.
- **Ảnh chụp màn hình demo MCP Apps (`L3A_MOCK_021` — duyệt evidence linkage, trace timeline & `flag_case` qua JSON-RPC `postMessage`):**

![MCP Apps Demo - Evidence Linkage](mcp_apps_demo_1.png)

![MCP Apps Demo - Trace Timeline và Flag Case](mcp_apps_demo_2.jpg)

### 6.2 Bonus 2 · AG-UI (`advanced/ag_ui/`)

- **Thư mục & README:** `advanced/ag_ui/app.py`, `advanced/ag_ui/test_ag_ui.py`, `advanced/ag_ui/README.md`.
- **Kiến trúc:** Web app 2 khung (Starlette + `ag-ui-protocol` + SSE) bọc `solve_case` bằng `ObservingGateway` và `ObservingTrace`, ghi trace demo riêng ra `traces/agui-trace.jsonl`:
  - **Khung 1 (Timeline điều tra):** stream `RUN_STARTED`, `STATE_SNAPSHOT`, `TOOL_CALL_START/ARGS/END/RESULT` (chỉ mang tóm tắt `{evidence_ref, domain, found}`), `STEP_STARTED/FINISHED`, `STATE_DELTA` (JSON Patch), `TEXT_MESSAGE_*`, `RUN_FINISHED` (hoặc `RUN_ERROR` khi solver ném lỗi).
  - **Khung 2 (Chat):** hỏi tiếp trong cùng `threadId` (`hoàn bao nhiêu?`, `ai chịu trách nhiệm?`, `bằng chứng nào?`, `xung đột dữ liệu`), trả lời hoàn toàn từ `output` đã chốt.
- **Cách chạy & test:**
  - Chạy web app tại `http://127.0.0.1:8002`: `.\.venv\Scripts\python.exe advanced\ag_ui\app.py` (kèm `day24 mock-server --fault-rate 0.05` ở terminal riêng để quan sát retry theo thời gian thực).
  - Chạy test thứ tự sự kiện, JSON Patch, chat và `RUN_ERROR`: `.\.venv\Scripts\pytest.exe -q advanced\ag_ui\test_ag_ui.py` → **2 passed**.
- **Ảnh chụp màn hình demo AG-UI (`L3A_MOCK_021` — Timeline SSE + Chat hỏi đáp):**

![AG-UI Demo Timeline và Chat](ag_ui_demo.jpg)
