# Architecture Record · Day 24 · Track 3

Tài liệu mô tả kiến trúc hệ multi-agent điều tra khiếu nại thương mại điện tử trong `src/student_agent/workflow.py`.

## 1. System overview

Luồng xử lý một case từ `inputs/<case_id>.json` đến kết quả và trace:

```text
inputs/<case_id>.json
        │
        ▼
   Coordinator (_classify_intent, điều phối theo order_status & intent)
        ├──► order-agent     (get_order, get_order_items, get_seller)
        ├──► payment-agent   (get_payments)
        ├──► shipment-agent  (get_shipment)
        ├──► refund-agent    (get_refunds)
        └──► policy-agent    (get_policy: refund, late_delivery, refund_sla, payments, data_sources)
                │
                ▼ (tất cả gọi qua ResilientGateway → MCP Evidence Gateway)
            Verifier (_verify_output: kiểm invariants trước khi chốt)
                │
                ▼
     outputs/<case_id>.json  +  traces/trace.jsonl  +  results/runs.csv
```

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (`case_id`, `referenced_order_ids`, `customer_message`) | Phân loại sơ bộ intent từ lời khiếu nại (`_classify_intent`), giao việc theo thứ tự ưu tiên evidence, tổng hợp kết quả nháp và gửi Verifier | `task_assigned` cho từng specialist; output cuối sau khi Verifier duyệt |
| Order/item | `case_id`, `order_id`, (tuỳ chọn `seller_id`) | Gọi `get_order`, `get_order_items` và `get_seller` (chỉ khi `unavailable_order_paid` có `seller_id`); kiểm tra đơn tồn tại, trạng thái đơn, tổng tiền hàng + phí ship, `shipping_limit_date` | `ORDER_FOUND_*` / `ORDER_NOT_FOUND` / `ITEMS_*` kèm `evidence_ref` |
| Payment | `case_id`, `order_id` | Chỉ gọi `get_payments`; tổng hợp các giao dịch `captured`, phát hiện `duplicate_charge` (cùng `authorization_id` và số tiền), `payment_mismatch` (thu thừa so với tổng item + freight), hoặc `valid_split_payment` | `DUPLICATE_CAPTURE_DETECTED` / `PAYMENT_OVERCHARGE_DETECTED` / `VALID_SPLIT_PAYMENT_CONFIRMED` / `CAPTURED_PAYMENTS_FOUND` |
| Shipment | `case_id`, `order_id` | Chỉ gọi `get_shipment`; kiểm tra xung đột ngày giao giữa `order` và `shipment`, xác định trễ theo ngày lịch (`delivered_at.date() > estimated_delivery_date.date()`), phân định lỗi seller hay hãng vận chuyển theo mốc thời gian đầy đủ `handed_to_carrier_at > latest shipping_limit_date` | `DELIVERED_ON_TIME` / `LATE_DELIVERY_SELLER_FAULT` / `LATE_DELIVERY_LOGISTICS_FAULT` / `SHIPMENT_NOT_FOUND` |
| Refund | `case_id`, `order_id` | Chỉ gọi `get_refunds`; kiểm tra trạng thái hoàn tiền (`failed` hoặc `pending` trong hạn SLA 15 ngày) | `REFUND_FAILED_DETECTED` / `REFUND_PENDING_WITHIN_SLA` / `NO_ACTIVE_REFUND_RECORD` |
| Policy | `case_id`, `topic` | Chỉ gọi `get_policy(topic)` cho đúng miền (`refund`, `late_delivery`, `refund_sla`, `payments`, `data_sources`) để lấy luật hoàn tiền, bên chịu trách nhiệm và nguồn ưu tiên khi xung đột | Emit `policy_decided` và `handoff` kèm `evidence_ref` |
| Verifier | Output nháp và tập `cited_refs` thu được trong case | Không gọi tool MCP; kiểm tra chéo toàn bộ invariant về tiền hoàn, trạng thái, `evidence_refs`, và `confidence`; hạ cấp về `insufficient_evidence` nếu vi phạm | Emit `verification_completed` (`PASS` hoặc `DOWNGRADED_VERIFICATION_FAILED`) |

Phân quyền tool chặt chẽ: Coordinator và Verifier không bao giờ gọi MCP tool; mỗi specialist chỉ được gọi đúng tool thuộc miền của mình; không gọi `get_customer` hay `get_product` khi không cần thiết để đảm bảo precision của evidence.

## 3. Giao tiếp giữa các agent

- Mọi giao tiếp trong `solve_case` đều gắn chặt `case_id` để correlation và tránh lẫn dữ liệu giữa các case.
- Luồng thông điệp tuân theo vòng đời một chiều, không có vòng lặp: `coordinator` emit `task_assigned` → specialist gọi `gateway.call(...)`, emit `tool_result_consumed` (gắn `evidence_refs`) → specialist emit `handoff` trả kết quả về `coordinator` → `policy-agent` emit `policy_decided` → `verifier` emit `verification_completed`.
- Mọi lời gọi MCP đều chịu giới hạn timeout 60s/lần gọi và tối đa 3 lần thử trong `ResilientGateway`, đảm bảo workflow luôn kết thúc hữu hạn.
- Trace chỉ ghi các sự kiện và `decision_code` quan sát được; không ghi prompt, dữ liệu cá nhân hay chain-of-thought.

## 4. Evidence lifecycle

1. Mọi dữ liệu được lấy qua `ResilientGateway`, đã tự động kiểm tra schema `day24-mcp-evidence-v1` tại `mcp_gateway.py`.
2. Mỗi lần specialist tiêu thụ kết quả từ tool, hàm `consumed()` lưu `evidence_ref` vào danh sách `cited_refs` cục bộ của riêng case đó và lập tức ghi event `tool_result_consumed` vào trace.
3. Khi entity trả `found=false` (ví dụ `get_order` không tìm thấy đơn), `evidence_ref` vẫn được trích dẫn làm bằng chứng của sự vắng mặt cho kết luận `insufficient_evidence`.
4. `ResilientGateway.forget_case(case_id)` xoá cache sau mỗi case; kết hợp với kiểm tra `refs_ok` của Verifier, đảm bảo không có `evidence_ref` nào bị tái sử dụng chéo case hoặc tự bịa.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần retry thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | `found=false` trả về như bằng chứng vắng mặt → `insufficient_evidence` với confidence `0.2`, không hoàn tiền | `handoff` (`ORDER_NOT_FOUND` / `SHIPMENT_NOT_FOUND`), `verification_completed` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `verification_completed`, `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Hệ hiện chạy rule-based thuần (`LLM_PROVIDER` trống), không phụ thuộc LLM | Không áp dụng (rule-based) |
| Source conflict | Không | Gọi `get_policy(topic="data_sources")`, chọn `shipment` làm nguồn chính thức cho `delivered_at` và ghi rõ vào `data_conflicts` | `policy_decided` (`USE_SHIPMENT_AS_AUTHORITATIVE_DELIVERY_DATE`) |
| Invalid specialist result | Không | Verifier (`_verify_output`) phát hiện vi phạm invariant và hạ cấp toàn bộ case về `insufficient_evidence` / `needs_investigation`, confidence `0.2`, refund `0` | `verification_completed`, `DOWNGRADED_VERIFICATION_FAILED` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

Retry có giới hạn (`max_attempts=3`) và idempotent theo `(case_id, tool, args)`. Hệ thống không bao giờ biến dữ liệu thiếu thành dữ liệu phỏng đoán.

## 6. Verification invariants

Trước khi finalize, `_verify_output()` kiểm tra đồng thời 6 invariant:
1. **Money totals**: `recommended_refund_brl` bằng tổng `refund_lines[].amount_brl` (sai số ≤ 0.001, làm tròn 2 chữ số thập phân).
2. **Evidence ownership**: Mọi `evidence_ref` trong output đều thuộc tập `cited_refs` thực sự nhận từ MCP trong chính case này.
3. **Status / refund consistency**: Nếu `case_status == "no_action"` thì `recommended_refund_brl == 0` và `refund_lines` rỗng.
4. **Action consistency**: Nếu `case_status == "action_required"` thì `resolution_actions` phải khác rỗng và không trùng lặp.
5. **Insufficient evidence guard**: Nếu `primary_issue == "insufficient_evidence"` thì `confidence <= 0.4` và `recommended_refund_brl == 0`.
6. **Confidence bounds & schema**: `0.0 <= confidence <= 1.0`, output tuân thủ nghiêm ngặt `contracts/schemas/l3a-output-v2.schema.json`.

## 7. Reproducibility

- **Mode / Config**: Rule-based thuần (`LLM_PROVIDER=` trống trong `.env`), không có yếu tố ngẫu nhiên trong suy luận nghiệp vụ; jitter backoff của `ResilientGateway` dùng cho retry mạng.
- **Môi trường**: Python 3.13 trong `.venv`, cài qua `pip install -e ".[dev]"` theo `pyproject.toml`.
- **Lệnh chạy chuẩn**:
  - Khởi động server: `day24 mock-server` (hoặc thêm `--fault-rate F` cho thí nghiệm độ bền).
  - Chạy toàn bộ 100 case: `day24 run --note "<mô tả>"`.
  - Kiểm tra hợp lệ: `day24 validate` và `day24 verify --mssv 2A202603679`.
- **Bảo mật**: Không ghi `MCP_API_KEY`, Kaggle token hay khoá API nào vào code, git hay báo cáo.
