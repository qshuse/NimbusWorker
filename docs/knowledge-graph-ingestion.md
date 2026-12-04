# Luồng nạp Knowledge Graph (Nimbus → LightRAG)

Tài liệu mô tả đường đi của một file từ lúc người dùng upload đến lúc trở thành **chunk, vector và knowledge graph** trong LightRAG, cùng cách vận hành và xử lý sự cố.

> Phạm vi: `ChatBotAI` (Nimbus API .NET 11), `NimbusRAG` (worker Python + LightRAG), PostgreSQL / MinIO / RabbitMQ dùng chung.

---

## 1. Tổng quan

```mermaid
flowchart LR
    FE["Client<br/>(nimbus-web / FE)"] -->|"1. upload<br/>multipart/form-data<br/>hoặc chunked"| API["Nimbus API<br/>.NET 11"]
    API -->|2. lưu object| MINIO[("MinIO<br/>bucket nimbus")]
    API -->|"3. file_objects + outbox_messages<br/>(cùng transaction)"| PG[("PostgreSQL<br/>NimbusDb")]
    API -->|"4. OutboxPublisher<br/>publish + confirm"| MQ{{"RabbitMQ<br/>nimbus.files"}}
    MQ -->|"file.uploaded / file.deleted"| Q[["queue<br/>nimbus.file-uploaded"]]
    Q --> W["NimbusRAG worker<br/>Python"]
    W -->|5. tải file| MINIO
    W -->|"6. MarkItDown → Markdown"| W
    W -->|"7. POST /documents/text"| LR["LightRAG Server"]
    LR -->|8. embedding| OL["Ollama<br/>bge-m3"]
    LR -->|9. trích thực thể/quan hệ| LLM["LLM<br/>(Groq / DeepSeek / Gemini / Ollama)"]
    LR -->|10. lưu| PGR[("PostgreSQL<br/>DB lightrag (pgvector)")]
```

| Thành phần | Vai trò | Vị trí |
|---|---|---|
| Nimbus API | Nhận upload, lưu MinIO, ghi metadata, phát event | `ChatBotAI/` – port 5112 |
| MinIO | Lưu file gốc | `nimbus-minio` – 9000 (S3), 9001 (console) |
| RabbitMQ | Chuyển event `file.uploaded` / `file.deleted` | `nimbus-rabbitmq` – 5672, 15672 (UI) |
| Worker | Tải file → Markdown → gửi LightRAG | `NimbusRAG/worker` – container `nimbus-rag-worker` |
| LightRAG Server | Chunk, embedding, trích xuất graph, truy vấn | `nimbus-rag-lightrag` – port 9621 |
| Ollama | Embedding `bge-m3` (1024 chiều) | `nimbus-rag-ollama` |
| PostgreSQL | `NimbusDb` (Nimbus) + `lightrag` (LightRAG, pgvector) | `nimbus-postgres` – 5432 |

---

## 2. Chi tiết từng bước

```mermaid
sequenceDiagram
    autonumber
    participant FE as Client
    participant API as Nimbus API
    participant M as MinIO
    participant DB as NimbusDb
    participant OB as OutboxPublisher
    participant MQ as RabbitMQ
    participant W as Worker
    participant LR as LightRAG
    participant E as Ollama (bge-m3)
    participant L as LLM

    FE->>API: POST /api/files/upload (hoặc multipart initiate/parts/complete)
    API->>M: PutObject / CompleteMultipartUpload
    API->>DB: INSERT file_objects (Completed) + outbox_messages (1 transaction)
    API-->>FE: 201 / 200 (status = Completed)
    loop mỗi 2s
        OB->>DB: SELECT outbox chưa gửi
        OB->>MQ: publish file.uploaded (chờ broker confirm)
        OB->>DB: ProcessedAt = now
    end
    MQ->>W: deliver message
    alt file.uploaded
        W->>M: stat + get object (bucket, object_key)
        W->>W: MarkItDown → Markdown + đầu trang nguồn
        W->>LR: POST /documents/text {text, file_source}
        LR-->>W: 200 {track_id} (hoặc 409 = đã có)
    else file.deleted
        W->>LR: POST /documents/paginated, tìm file_source
        W->>LR: DELETE /documents/delete_document {doc_ids}
    end
    W->>MQ: ack
    Note over LR: Xử lý nền (pipeline)
    LR->>LR: cắt chunk (~1.200 token)
    LR->>E: embed chunks
    LR->>L: trích thực thể + quan hệ (mỗi chunk)
    LR->>L: gộp / tóm tắt mô tả thực thể trùng
    LR->>E: embed thực thể, quan hệ
    LR->>LR: ghi graph + vector, status = processed
```

### Bước 1–4: Upload và phát event (Nimbus API)

- **Upload thường** (`POST /api/files/upload`, field `Files`) cho file ≤ `MultipartThresholdMb` (20 MB); **multipart** (`/api/files/multipart/*`) cho file lớn hơn. FE đọc ngưỡng từ `GET /api/files/upload-config`.
- Có thể gắn file với một bản ghi: `RefName` = **tên bảng/entity** (vd `Product`), `RefKey` = **ID bản ghi** (vd `42`).
- File chỉ phát event khi đã **hoàn tất** (`Completed`): upload thường ngay khi lưu xong, multipart sau khi `complete` thành công.
- **Transactional outbox**: event được ghi vào bảng `outbox_messages` **cùng transaction** với `file_objects`. `OutboxPublisherService` đọc bảng này và publish lên RabbitMQ với publisher confirm. RabbitMQ chết → upload vẫn thành công, event được gửi khi broker lên lại (retry backoff 2s → 5 phút).

Code: `Nimbus.Infrastructure/Services/FileObjectService.cs`, `Messaging/IntegrationEvents.cs`, `Messaging/OutboxPublisherService.cs`, `Messaging/RabbitMqClient.cs`.

### Topology RabbitMQ

```
exchange nimbus.files (topic) ──file.uploaded / file.deleted──► queue nimbus.file-uploaded (quorum, x-delivery-limit=5)
                                                   └─ dead-letter ──► nimbus.files.dlx ──► nimbus.file-uploaded.dlq
```

`DELETE /api/files/{id}` ở Nimbus giữ nguyên việc soft-delete metadata và xóa object MinIO; đồng thời ghi event `file.deleted` vào outbox. Event này dùng cùng queue với upload để consumer xử lý đúng thứ tự. Worker dựng lại `file_source = "{file_id}_{file_name}"`, tìm `doc_id` trong LightRAG rồi gọi `DELETE /documents/delete_document`. Không tìm thấy document được coi là đã xóa để hỗ trợ giao message lại an toàn.

Tên khai báo bằng enum `RabbitExchange`, `RabbitRoutingKey`, `RabbitQueue` (`Nimbus.Domain/Constants/RabbitMq.cs`); `RabbitMqClient` tự khai báo exchange, queue, DLX, DLQ khi dùng lần đầu. Worker chỉ `queue_declare(passive=True)`.

### Message `file.uploaded`

JSON snake_case, `message_id` AMQP = `event_id`:

```json
{
  "event_id": "01a235e3-…",
  "event_type": "file.uploaded",
  "occurred_at": "2026-12-02T08:34:04Z",
  "file_id": "01a235e3-7c93-7690-bfca-81bfa0493374",
  "file_name": "mo-ta-san-pham.txt",
  "extension": ".txt",
  "content_type": "text/plain",
  "size": 183,
  "bucket": "nimbus",
  "object_key": "2026/12/02/01a235e37c937690bfca81bfa0493374.txt",
  "e_tag": "…",
  "ref_name": "Product",
  "ref_key": "42",
  "upload_type": "Direct"
}
```

Message **không** chứa credential MinIO; worker dùng credential riêng (`worker/.env`).

### Bước 5–7: Worker (NimbusRAG)

| Bước | Chi tiết | Code |
|---|---|---|
| Nhận message | Xử lý trên thread riêng để không chặn heartbeat RabbitMQ; `prefetch=1` | `consumer.py` |
| Tải file | `stat_object` kiểm tra `MAX_FILE_SIZE_MB` (200) rồi `fget_object` vào thư mục tạm | `storage.py` |
| Chuyển Markdown | MarkItDown: pdf, docx, pptx, xlsx, xls, html, csv, json…; `.txt/.md` đọc thẳng | `converter.py` |
| Thêm đầu trang | Tên file, File ID, `Thuộc bản ghi: Product (ID 42)` – giúp RAG trích dẫn và trả lời theo bản ghi | `converter.py` |
| Gửi LightRAG | `POST /documents/text`, `file_source = "{file_id}_{file_name}"` | `lightrag_client.py` |

`file_source` duy nhất theo `file_id` nên 2 file trùng tên không đè nhau, và message giao lại được LightRAG trả `409 Document storage already contains…` → worker coi là đã xử lý.

### Bước 8–10: LightRAG dựng knowledge graph

LightRAG trả `200` ngay khi nhận; phần dưới chạy nền trong pipeline:

| Giai đoạn | Dùng | Kết quả |
|---|---|---|
| 1. Cắt chunk | — | đoạn ~1.200 token, overlap 100 |
| 2. Embedding chunk | **bge-m3** | vector chunk |
| 3. Trích xuất | **LLM** (mỗi chunk 1 lượt, ~5–6K token) | thực thể (máy, quy trình, người, sản phẩm…) + quan hệ giữa chúng |
| 4. Gộp | **LLM** khi mô tả dài | thực thể trùng giữa các chunk được gộp, tóm tắt mô tả |
| 5. Embedding graph | **bge-m3** | vector thực thể, vector quan hệ |
| 6. Lưu | PostgreSQL | graph + vector + trạng thái `processed` |

> Vector do **embedding model** tạo; **LLM** chỉ dùng để dựng graph (giai đoạn 3–4) và để trả lời câu hỏi. Một tài liệu là **một khối**: lỗi LLM ở bất kỳ chunk nào → cả tài liệu `failed`, chưa tìm được kể cả ở mode `naive`.

Trạng thái tài liệu: `pending` → `analyzing/processing` → `processed` | `failed`.

### Dữ liệu trong PostgreSQL (DB `lightrag`, workspace `nimbus`)

| Bảng | Nội dung | Tạo bởi |
|---|---|---|
| `lightrag_doc_full`, `lightrag_doc_status` | nội dung gốc, trạng thái từng tài liệu | pipeline |
| `lightrag_doc_chunks` | text các chunk | pipeline |
| `lightrag_vdb_chunks_bge_m3_latest_1024d` | vector chunk | embedding |
| `lightrag_vdb_entity_…`, `lightrag_vdb_relation_…` | vector thực thể / quan hệ | LLM + embedding |
| `lightrag_graph_nodes`, `lightrag_graph_edges` | knowledge graph (`PGTableGraphStorage`, không cần Apache AGE) | LLM |
| `lightrag_full_entities`, `lightrag_full_relations`, `lightrag_entity_chunks`, `lightrag_relation_chunks` | liên kết thực thể/quan hệ ↔ tài liệu, chunk | LLM |
| `lightrag_llm_cache` | cache kết quả LLM (chạy lại không gọi lại chunk đã xong) | LLM |
| `lightrag_config` | cấu hình, baseline embedding | server |

Tên bảng vector gắn với model + số chiều (`bge_m3_latest_1024d`). **Đổi embedding model = phải nạp lại toàn bộ.** Đổi LLM thì không.

---

## 3. Xử lý lỗi

### Worker

| Tình huống | Hành vi |
|---|---|
| Thành công / tài liệu đã có (message giao lại) | `ack` |
| Định dạng không hỗ trợ, file rỗng, PDF scan không có text, quá dung lượng, file mất khỏi MinIO | `nack(requeue=False)` → **DLQ** ngay |
| Lỗi tạm thời (timeout, 5xx) | retry `MAX_ATTEMPTS` (3) lần, backoff → DLQ |
| LightRAG / MinIO down, sai API key, LightRAG bận (409/429/503) | chờ 5s → 60s rồi **requeue**, không vào DLQ |
| Worker crash khi đang xử lý | RabbitMQ giao lại; quá `x-delivery-limit` (5) → DLQ |

> Không dùng `nack(requeue=True)` cho lỗi của chính message: RabbitMQ 4.x không tăng delivery-count khi requeue → lặp vô hạn.

### LightRAG

Tài liệu `failed` giữ nguyên `error_msg`; xử lý lại bằng `POST /documents/reprocess_failed` (nút **“Xử lý lại”** trên tab LightRAG của nimbus-web). Nhờ `lightrag_llm_cache`, các chunk đã trích xuất xong không bị gọi LLM lại.

---

## 4. Cấu hình quan trọng (`NimbusRAG/lightrag/.env`)

| Nhóm | Biến | Giá trị hiện tại | Ghi chú |
|---|---|---|---|
| LLM | `LLM_BINDING`, `LLM_BINDING_HOST`, `LLM_MODEL` | `openai`, Groq, `openai/gpt-oss-120b` | Đổi nhà cung cấp chỉ cần sửa các biến này |
| | `MAX_ASYNC_LLM`, `MAX_PARALLEL_INSERT` | `1`, `1` | Thấp vì Groq free tier 8.000 TPM |
| Embedding | `EMBEDDING_BINDING`, `EMBEDDING_MODEL`, `EMBEDDING_DIM` | `ollama`, `bge-m3:latest`, `1024` | Đổi = nạp lại toàn bộ |
| | `EMBEDDING_TIMEOUT`, `EMBEDDING_FUNC_MAX_ASYNC`, `EMBEDDING_BATCH_NUM` | `180`, `2`, `8` | Cho embedding chạy CPU trong VM |
| Truy vấn | `MAX_TOTAL_TOKENS`, `MAX_ENTITY_TOKENS`, `MAX_RELATION_TOKENS`, `TOP_K`, `CHUNK_TOP_K` | `4000`, `1200`, `1200`, `15`, `5` | Hạ để vừa Groq free tier; mặc định LightRAG: `30000`, `6000`, `8000`, `40`, `20` |
| Storage | `LIGHTRAG_*_STORAGE` | `PGKVStorage`, `PGVectorStorage`, `PGTableGraphStorage`, `PGDocStatusStorage` | DB `lightrag` |
| | `WORKSPACE` | `nimbus` | Tách dữ liệu theo workspace |
| Bảo mật | `LIGHTRAG_API_KEY`, `AUTH_ACCOUNTS`, `TOKEN_SECRET` | — | API key cho worker / proxy; tài khoản cho WebUI |

Worker: `NimbusRAG/worker/.env` (`RABBITMQ_*`, `MINIO_*`, `LIGHTRAG_URL`, `LIGHTRAG_API_KEY`, `MAX_ATTEMPTS`, `MAX_FILE_SIZE_MB`, `MARKDOWN_OUTPUT_DIR`).

---

## 5. Giới hạn hiện tại và hướng nâng cấp

| Vấn đề | Nguyên nhân | Hướng giải quyết |
|---|---|---|
| Tài liệu nhiều chunk `failed` với `429` | Groq free: 8.000 token/phút, mỗi chunk ~5–6K token | Ollama trên máy thật (RTX 3050), Groq trả phí, DeepSeek, Gemini Flash |
| Hỏi đáp `413` khi ngữ cảnh lớn | Request > 8.000 token bị Groq từ chối | Đã hạ `MAX_TOTAL_TOKENS=4000`; đổi LLM rồi trả về mặc định |
| Embedding timeout với tài liệu dài | bge-m3 chạy CPU trong VM | Đã giảm song song/batch, tăng timeout; tốt nhất chuyển Ollama sang GPU |
| PDF scan (ảnh) vào DLQ | MarkItDown không OCR | Thêm bước OCR (vd docling/tesseract) trong `converter.py` |

Khi đổi sang LLM không bị giới hạn chặt: tăng `MAX_ASYNC_LLM` (4), `MAX_PARALLEL_INSERT` (2), trả các biến truy vấn về mặc định rồi `reprocess_failed`.

---

## 6. Vận hành

### Kiểm tra nhanh

| Muốn xem | Ở đâu |
|---|---|
| File đã upload, trạng thái, ref | nimbus-web tab **Files** (http://localhost:3000) hoặc `GET /api/files` |
| Event đã gửi chưa | bảng `outbox_messages` (`ProcessedAt`, `Attempts`, `LastError`) trong `NimbusDb` |
| Message tồn / DLQ | RabbitMQ UI http://localhost:15672 (admin/admin) |
| Worker xử lý gì | `docker logs -f nimbus-rag-worker`; bản `.md` trong `NimbusRAG/output/` |
| Trạng thái tài liệu, graph | nimbus-web tab **LightRAG**, hoặc LightRAG WebUI http://localhost:9621 (Documents, Knowledge Graph) |
| Lỗi LightRAG | `docker logs nimbus-rag-lightrag`, tìm theo `error_id` |

### Lệnh hay dùng

```bash
# Xử lý lại tài liệu lỗi
curl -X POST -H "X-API-Key: <LIGHTRAG_API_KEY>" http://localhost:9621/documents/reprocess_failed

# Trạng thái tài liệu
curl -X POST -H "X-API-Key: <LIGHTRAG_API_KEY>" -H 'Content-Type: application/json' \
     -d '{"page":1,"page_size":20}' http://localhost:9621/documents/paginated

# Số message trong queue / DLQ
docker exec nimbus-rabbitmq rabbitmqctl list_queues name messages consumers

# Event outbox chưa gửi
docker exec nimbus-postgres psql -U postgres -d NimbusDb \
  -c 'SELECT "EventType","Attempts","LastError" FROM outbox_messages WHERE "ProcessedAt" IS NULL'

# Khởi động lại LightRAG sau khi sửa lightrag/.env
cd ~/NimbusRAG && docker compose up -d --force-recreate lightrag
```

### Thứ tự khởi động

```bash
cd ~/ChatBotAI  && docker compose up -d          # Postgres, MinIO, RabbitMQ, Nimbus API
cd ~/NimbusRAG  && docker compose up -d          # Ollama, LightRAG, worker
cd ~/nimbus-web && npm run dev                   # client test (port 3000)
```
