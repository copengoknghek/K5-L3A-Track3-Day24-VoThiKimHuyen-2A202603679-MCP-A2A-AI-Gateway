# Báo cáo Day 24 · Track 3 · Vo Thi Kim Huyen · 2A202603679

Fork: https://github.com/copengoknghek/K5-L3A-Track3-Day24-VoThiKimHuyen-2A202603679-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit sau khi commit>

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Server không tiêm lỗi 503, toàn bộ ~342 lời gọi MCP đều thành công ngay lần thử đầu tiên nên không có retry và không có case nào bị fallback. |
| `fault=0.05` | 15–22 (kỳ vọng ~18) | 0 (tối đa 1) | Với `fault_rate = 0.05` và 342 logical requests, kỳ vọng số lần retry là $342 \times (0.05 + 0.05^2) \approx 18$. Xác suất một request lỗi cả 3 lần liên tiếp là $0.05^3 = 0.000125$, nên kỳ vọng số case fallback $\approx 0.04 \approx 0$. |
| `fault=0.2` | 70–95 (kỳ vọng ~82) | 2–4 (kỳ vọng ~3) | Với `fault_rate = 0.2`, kỳ vọng số retry là $342 \times (0.2 + 0.2^2) \approx 82$. Xác suất thất bại cả 3 lần là $0.2^3 = 0.008$, tương ứng $342 \times 0.008 \approx 2.7$ request hết retry, dẫn tới khoảng 2–4 case bị rơi vào fallback `insufficient_evidence`. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu sau khi chạy thí nghiệm>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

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
- Công cụ AI hỗ trợ (Antigravity / Gemini): hỗ trợ thiết kế cấu trúc multi-agent trong `src/student_agent/workflow.py`, kiểm tra các edge case (nhiều seller, xung đột nguồn dữ liệu `data_conflicts`, `unavailable_order_paid` không có item), rà soát schema/lint và tổng hợp cấu trúc báo cáo. Toàn bộ logic và kết quả chạy đã được kiểm tra và chạy thực tế trên máy cá nhân.

## 6. Bonus (nếu làm)

Không làm phần bonus trong đợt nộp này.
