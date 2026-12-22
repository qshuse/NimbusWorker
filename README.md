# NimbusRAG

Nhận event `file.uploaded` và `file.deleted` từ Nimbus (../ChatBotAI) qua RabbitMQ. Worker tải file upload từ MinIO, chuyển Markdown rồi đưa vào **LightRAG**; với event xóa, worker gỡ document tương ứng khỏi LightRAG. Toàn bộ dữ liệu LightRAG (KV, vector, graph, doc status) lưu trong PostgreSQL của Nimbus, database `lightrag`.

```
Nimbus API ──outbox──► RabbitMQ nimbus.files ──file.uploaded / file.deleted──► queue nimbus.file-uploaded
                                                                    │
                                              worker (Python) ◄─────┘
                                                │ 1. tải file:  MinIO bucket/object_key
                                                │ 2. convert:   MarkItDown → Markdown (+ đầu trang nguồn)
                         │ 3. gửi:       POST LightRAG /documents/text
                                                ▼
                         LightRAG Server ──LLM: Ollama qwen3.5:4b
                                         ──Embedding: Ollama bge-m3 (1024d)
                                         ──Storage: PostgreSQL "lightrag" (pgvector)
```

Chi tiết luồng nạp knowledge graph, xử lý lỗi và vận hành: [docs/knowledge-graph-ingestion.md](docs/knowledge-graph-ingestion.md)

## Cấu trúc

```
NimbusRAG/
├── docker-compose.yml        # LightRAG, worker (dùng chung network nimbus_default)
├── docker-compose.ollama.yml # Ollama + model LLM và embedding, cài riêng một lần
├── lightrag/
│   ├── .env.example          # cấu hình LightRAG (LLM, embedding, Postgres storage)
│   ├── .env                  # bản thật, KHÔNG commit
│   └── data/                 # working dir của LightRAG (anchor config, phải giữ lại)
├── worker/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── .env.example / .env
│   └── nimbus_rag_worker/
│       ├── __main__.py       # entrypoint, xử lý SIGTERM
│       ├── config.py         # đọc biến môi trường
│       ├── consumer.py       # RabbitMQ consumer (thread riêng, ack/nack, retry, DLQ)
│       ├── processor.py      # MinIO → Markdown → LightRAG
│       ├── storage.py        # MinIO
│       ├── converter.py      # MarkItDown
│       ├── lightrag_client.py# REST API LightRAG
│       └── errors.py
└── output/                   # bản .md để debug (MARKDOWN_OUTPUT_DIR)
```

## Chạy

```bash
cd ../ChatBotAI && docker compose up -d          # Postgres (pgvector), RabbitMQ, MinIO, Nimbus API
cd ../NimbusRAG
cp lightrag/.env.example lightrag/.env
cp worker/.env.example worker/.env
docker compose -f docker-compose.ollama.yml up -d # Ollama + tải bge-m3 và qwen3.5:4b lần đầu
docker compose -f docker-compose.ollama.yml logs -f ollama-init # chờ tải model xong
docker compose up -d --build
```

Jenkins chỉ build và triển khai LightRAG cùng worker qua `docker-compose.yml`; Ollama cùng model `bge-m3` và `qwen3.5:4b` được cài riêng bằng `docker-compose.ollama.yml`. `ollama-init` thoát với mã 0 sau khi model tải xong. Jenkins kiểm tra Ollama/model đã sẵn sàng trước khi deploy.

- LightRAG API + WebUI: http://localhost:9621 (header `X-API-Key` = `LIGHTRAG_API_KEY`), Swagger: http://localhost:9621/docs
- Đổi `LIGHTRAG_API_KEY` thì đổi ở **cả** `lightrag/.env` và `worker/.env`.
- Xử lý lại các tài liệu lỗi: `curl -X POST -H "X-API-Key: <key>" http://localhost:9621/documents/reprocess_failed`

## Xử lý lỗi của worker

| Lỗi | Hành vi |
|---|---|
| Upload thành công / tài liệu đã có (giao lại) / document đã bị xóa hoặc không tồn tại | ack |
| File không hỗ trợ, rỗng, scan không có text, quá `MAX_FILE_SIZE_MB` | vào `nimbus.file-uploaded.dlq` ngay |
| Lỗi tạm thời (timeout, 5xx) | retry `MAX_ATTEMPTS` lần rồi vào DLQ |
| LightRAG/MinIO down, sai API key, LightRAG đang bận | trả message về queue, chờ (5s → 60s), **không** vào DLQ |

`file_source` trong LightRAG = `{file_id}_{file_name}` → không đè file trùng tên, message giao lại được nhận ra và bỏ qua.

## Lưu ý

- **Embedding cố định**: bảng vector có tên theo model + số chiều (`..._bge_m3_latest_1024d`). Đổi embedding model thì phải index lại toàn bộ.
- **LLM**: LightRAG trích thực thể bằng `qwen3.5:4b` chạy trên Ollama nội bộ, không gửi tài liệu ra dịch vụ bên ngoài. Model cần context ≥ 32K (`OLLAMA_LLM_NUM_CTX=32768`).
- **MinIO**: nên tạo user chỉ đọc bucket `nimbus` cho worker thay vì `minioadmin`.
- Định dạng hỗ trợ (MarkItDown): pdf, docx, pptx, xlsx, xls, html, csv, json, xml, txt, md... PDF scan (ảnh) cần OCR, hiện vào DLQ.
