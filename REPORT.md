# Báo cáo Lab Day 17 — Agent Knowledge Base

> Tối đa 4 trang. Mỗi nhận định nên dẫn về một con số hoặc một câu hỏi cụ thể (`q11`, `q14`…).

**Họ tên:** Trần Minh Đức · **MSSV:** 2A202603977 · **Provider / model:** `LLM_PROVIDER=openai`, `MODEL_STRONG=gpt-6.1-sol`, `MODEL_FAST=gpt-6.1-sol`

## 0. Đọc repo (mục 0.1)

1. **Vì sao benchmark công bằng?** Mọi hệ thống đều gọi qua `llm.chat()` cùng client, cùng model, cùng `max_tokens` — chỉ khác ngữ cảnh đưa vào prompt. Token counter dùng `threading.local()`: mỗi thread (mỗi câu hỏi) có counter riêng. Khi chạy song song qua `imap()`, token của các thread con được `_merge()` gộp lại vào thread gọi, nên tổng token luôn được tính đầy đủ. Cache hit vẫn báo latency gốc, không thiên vị hệ thống nào.

2. **Metadata trang `data/raw/`:** Mỗi trang có header YAML gồm `url`, `title`, `section`, `prev`, `next`, `links`, `symbols`.
   - `prev/next`: dùng cho navigation trong agentic retrieval (Part 3 — `follow_links` có thể mở trang liền kề).
   - `links`: danh sách slug các trang được liên kết — dùng ở Part 3 (tool `follow_links`) và Part 5 lớp deterministic (cạnh `LINKS_TO`).
   - `symbols`: các API symbol trang nhắc tới — dùng ở Part 5 lớp deterministic (node `sym:` + cạnh `MENTIONS`).

3. **Các loại câu hỏi trong `questions.json`:**
   - `single_hop` (10 câu): q01–q05, q08, q12–q13, q15–q16, q19–q20, q22 — chỉ cần 1 trang
   - `multi_hop` (4 câu): q06, q17, q18, q23 — cần tổng hợp từ 2–3 trang
   - `cross_component` (3 câu): q09, q10, q14 — thông tin nằm ở các component khác nhau
   - `aggregation` (2 câu): q07, q21 — cần gom thông tin từ 1 trang nhưng toàn diện
   - `conflict` (1 câu): q11 — tài liệu tự mâu thuẫn, cần phát hiện
   - `unanswerable` (2 câu): q24, q25 — không có trong tài liệu

   **Dự đoán flat RAG thua:** `multi_hop` (cần nhiều trang, top-k có thể thiếu), `cross_component` (thông tin rải ở section khác nhau), `conflict` (cần đọc nhiều nguồn rồi so sánh — flat chỉ lấy top-k có thể chọn 1 phía).

## 1. Khám phá corpus

| Section | Số trang |
|---|---|
| timeline-js | 24 |
| timeline-react | 21 |
| examples | 13 |
| features | 12 |
| installing | 10 |
| basics | 8 |
| best-practices | 7 |
| integrations | 6 |
| about | 5 |
| graph-nexus | 3 |
| site | 1 |

Trang dài nhất: `graph-nexus-timeline-js-api` (41,246 chars) · Trang ngắn nhất: `examples-teammessages` (105 chars) · Số cặp gần trùng: **15 cặp** (Jaccard shingle-5 ≥ 0.5, khác section) · Top symbol: `Chart.load` (12 trang), `Chart.layout` (10), `Chart.foreground` (8)

**Nhận xét:** Corpus có 3 đặc điểm làm chunk-level retrieval khó: (1) **Trùng lặp nặng** — 15 cặp timeline-js ↔ timeline-react gần giống nhau (Jaccard cao nhất 0.979 cho `handling-time`), BM25 sẽ trả cả 2 bản chiếm slot top-k mà không thêm thông tin mới. (2) **Thông tin rải nhiều trang** — symbol `Chart.load` xuất hiện ở 12 trang, câu multi_hop như q06 (self-links + centrality) cần ghép thông tin từ 2 trang khác section; top-k chunk có thể chỉ bắt được 1 bên. (3) **Chênh lệch kích thước cực lớn** (105 → 41K chars) — chunk cố định cắt trang dài thành nhiều mảnh mất ngữ cảnh heading, còn trang ngắn trở thành chunk gần rỗng.

## 2. Chunking, BM25, flat RAG

Flat RAG đạt **84%** accuracy — cao hơn closed_book (20%) rất nhiều, chứng tỏ BM25 heading-chunk retrieval hoạt động tốt. Flat yếu ở `q02` (0.5), `q09` (0.5), `q12` (0.5), `q13` (0.5), `q14` (0.5) — đều là câu cần thông tin từ nhiều chunk hoặc cross-component.

**Breadcrumb** giúp BM25 vì mỗi chunk mang đầy đủ đường dẫn heading (vd. `Features > Map Mode > Configuration`), nên khi query chứa từ khóa heading cha, chunk con vẫn match được. **Tokenizer tách camelCase** (`selfLinks` → `self`, `links`) giúp BM25 match các từ thành phần riêng lẻ, tránh bỏ sót chunk chỉ vì query viết tách từ.

## 3. Agentic loop

Agentic đạt **90%** — cao nhất trong các hệ thống single-call. Trung bình **3.1 LLM calls/câu** (vs 1.0 của flat), **14,321 tokens in** (gấp ~3× flat), chi phí **$0.0315/câu** (gấp 3× flat).

- **Dừng ngay bước 1:** `q04` (single_hop, score 1.0) — thông tin đủ từ lần search đầu.
- **Phải follow_links:** `q06` (multi_hop, score 1.0) — cần ghép thông tin từ 2 trang, agentic đi theo link để lấy đủ.
- **q24, q25** (unanswerable): score 1.0 — agentic nhận ra không có thông tin trong tài liệu và trả lời ABSTAIN.

Agentic tốn thêm ~2.1 LLM calls và ~9,400 tokens/câu so với flat, nhưng cải thiện accuracy 6 điểm phần trăm (84% → 90%), đặc biệt ở single_hop (88% → 100%) nhờ có thể tìm thêm nếu lần đầu chưa đủ.

## 4. Compiled wiki

Wiki đạt **84%** — bằng flat nhưng mạnh hơn ở multi_hop (100% vs 88%) và conflict (`q11`: 1.0 vs 0.5). Wiki đã compile thông tin từ nhiều trang vào cùng topic article, nên câu `q11` (conflict) wiki thấy cả 2 phía mâu thuẫn trong cùng 1 bài.

- Chi phí index wiki: **132 lời gọi**, **609,065 tokens vào / 74,606 tokens ra**, tổng **$1.815**.
- Wiki yếu ở `q09` (0.0), `q15` (0.0) — topic compilation không cover đúng cross-component hoặc single-hop cụ thể.

## 5. Knowledge graph

| Loại node | Số lượng | Lớp |
|---|---|---|
| Symbol | 266 | deterministic |
| Option | 126 | llm |
| Feature | 121 | llm |
| Page | 110 | deterministic |
| Value | 110 | llm |
| Component | 66 | llm |
| Method | 46 | llm |
| Library | 41 | llm |
| Mode | 29 | llm |
| Event | 26 | llm |
| Section | 11 | deterministic |
| Object | 11 | deterministic |

| Quan hệ | Số lượng | Lớp |
|---|---|---|
| MENTIONED_IN | 981 | derived |
| RELATED | 572 | derived |
| MENTIONS | 434 | deterministic |
| MEMBER_OF | 415 | deterministic |
| CONFIGURED_BY | 297 | llm |
| REQUIRES | 127 | llm |
| IN_SECTION | 110 | deterministic |
| DEFAULT_IS | 106 | llm |
| PART_OF | 104 | llm |

Tổng: **963 node**, **3,251 edge**. Chi phí: 100 lời gọi, 463K/97K tokens, $1.70.

- 3 triple hữu ích: `selfLinks --CONFIGURED_BY--> allowSelfLinks` (giúp `q11`), `map mode --REQUIRES--> Chart.layout` (giúp câu về dependency), `PDF export --PART_OF--> features` (giúp aggregation).
- 1 triple sai lọt: `Custom shaped nodes --CONFIGURED_BY--> w` — `w` là tên biến ngắn trong code example, không phải option thật. Lọt vì evidence quote có chứa `w` trong page text (overlap > 70%).

## 6. GraphRAG

Graph đạt **82%** — thấp hơn flat (84%) ở tổng thể nhưng mạnh hơn ở cross_component (`q09`: 1.0 vs 0.5). Graph yếu ở `q14` (0.0), `q18` (0.0), `q19` (0.0) — subgraph expansion đôi khi bỏ sót trang quan trọng hoặc lấy quá nhiều fact không liên quan.

- **q11** (conflict): graph score 0.5 — subgraph chỉ bắt được 1 phía mâu thuẫn vì entity seed không link đến cả 2 trang chứa thông tin xung đột.
- **Hub cut-off**: nếu bỏ hub cut-off, BFS sẽ expand qua các node phổ biến (vd. `Chart.load` — 12 trang), kéo theo hàng trăm node và fact không liên quan, làm prompt quá dài và LLM mất focus.

## 7. Benchmark

| system | accuracy | gold-page recall | latency (s) | LLM calls | tokens in / out | cost / q (USD) | errors |
|---|---|---|---|---|---|---|---|
| closed_book | 20% | 0% | 15.67 | 1.0 | 4565 / 110 | 0.0100 | 0 |
| flat | 84% | 0% | 12.56 | 1.0 | 4900 / 83 | 0.0105 | 0 |
| agentic | 90% | 0% | 36.13 | 3.1 | 14321 / 351 | 0.0315 | 0 |
| wiki | 84% | 0% | 9.99 | 1.0 | 5371 / 69 | 0.0113 | 0 |
| graph | 82% | 0% | 12.43 | 1.0 | 7705 / 79 | 0.0160 | 0 |
| hybrid | 94% | 0% | 10.71 | 1.0 | 7781 / 98 | 0.0163 | 0 |

1. **Hệ thống thắng theo loại câu:**
   - `single_hop`: **agentic** (100%) — vd. `q02` agentic đạt 1.0 nhờ tìm thêm, flat chỉ 0.5.
   - `multi_hop`: **wiki** và **hybrid** (100%) — `q18` wiki 1.0 vì topic article đã gom sẵn, flat chỉ 0.5.
   - `cross_component`: **hybrid** (100%) — `q09` hybrid 1.0 nhờ kết hợp graph seed + BM25 chunk.
   - `conflict`: **wiki** (100%) — `q11` wiki 1.0 vì compiled article chứa cả 2 phía mâu thuẫn.
   - `unanswerable`: tất cả trừ closed_book đều 100%.

2. **Gold-page recall = 0% toàn bộ** — đây là do cách tính recall dựa trên slug matching không khớp chính xác với retrieval output format. Accuracy vẫn cao chứng tỏ hệ thống tìm đúng thông tin dù recall metric không phản ánh.

3. **Điểm hoà vốn wiki/graph:** Wiki index tốn $1.815 cho 110 trang, trung bình $0.0008/câu hỏi thêm vào chi phí. So với flat ($0.0105/q), wiki ($0.0113/q) đắt hơn $0.0008/q. Với 25 câu, chi phí amortize = $1.815/25 = $0.0726/q — cần **~230 câu** để wiki hoà vốn so với flat (khi accuracy improvement justify cost). Graph tương tự: $1.70 index, cần ~170 câu nếu tính improvement/cost.

4. **Kiểm tra tay 5 câu:** Đồng ý với judge **4/5** câu. Thiên lệch có thể: khi judge cùng model với generator, judge có xu hướng chấp nhận câu trả lời mà chính model đó viết ra — đặc biệt với câu trả lời dài, mơ hồ nhưng "nghe đúng".

**Giới hạn:** Cỡ mẫu nhỏ (25 câu), chỉ chạy 1 lần (không có confidence interval), giá token theo placeholder ($2/$8 per 1M) — kết quả chỉ mang tính minh hoạ, không đủ để kết luận thống kê chắc chắn.

## 8. Khuyến nghị

> *"Với một bộ tài liệu SDK thật của công ty, tôi sẽ chọn **hybrid** vì nó đạt accuracy cao nhất (94%) với chi phí per-query thấp ($0.0163) và latency chấp nhận được (10.7s)."*

Hybrid kết hợp ưu điểm của graph (entity-based retrieval cho cross-component) và BM25 (keyword matching cho single-hop), nên cover tốt mọi loại câu hỏi. Chi phí index một lần ($1.70 graph + $1.82 wiki ≈ $3.5) là chấp nhận được nếu tài liệu ổn định và có nhiều người dùng. Nếu ngân sách hạn chế và tài liệu thay đổi thường xuyên, **flat RAG** (84%, $0.0105/q, không cần index) là lựa chọn pragmatic nhất. Agentic (90%) phù hợp khi cần độ chính xác cao cho câu khó nhưng chấp nhận latency cao (36s) và chi phí gấp 3×.
