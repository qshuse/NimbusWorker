# NimbusRAG — hướng dẫn đọc lại và chạy

## Vai trò

`NimbusRAG` nhận event từ Nimbus API qua RabbitMQ. Worker Python xử lý upload bằng luồng MinIO → Markdown → LightRAG; event xóa sẽ gỡ document tương ứng khỏi LightRAG. LightRAG dùng Ollama để tạo embedding và lưu knowledge graph, vectors, chunks cùng trạng thái tài liệu trong PostgreSQL database `lightrag`.

```text
ChatBotAI API → outbox → RabbitMQ → NimbusRAG worker → LightRAG → PostgreSQL lightrag
                         file.uploaded   MinIO → Markdown → POST /documents/text
                         file.deleted    tìm file_source → DELETE document
```

Hai event dùng queue `nimbus.file-uploaded` để giữ thứ tự upload rồi delete. Consumer xử lý idempotent; lỗi phụ thuộc tạm thời sẽ được retry/requeue, lỗi dữ liệu sẽ vào DLQ.

## Thành phần chính

- `docker-compose.yml`: Ollama, LightRAG và worker; dùng external network `nimbus_default` do `ChatBotAI` tạo.
- `worker/nimbus_rag_worker/consumer.py`: RabbitMQ consumer, ACK/NACK và retry.
- `worker/nimbus_rag_worker/processor.py`: điều phối event upload/delete.
- `worker/nimbus_rag_worker/lightrag_client.py`: gọi REST API của LightRAG.
- `lightrag/.env.example`, `worker/.env.example`: mẫu cấu hình; file `.env` thật không commit.
- `docs/knowledge-graph-ingestion.md`: sơ đồ và chi tiết pipeline.

## Cấu hình lần đầu

Nếu chưa có file cấu hình local, sao chép mẫu rồi điền giá trị:

```bash
cp lightrag/.env.example lightrag/.env
cp worker/.env.example worker/.env
```

Đặt cùng giá trị `LIGHTRAG_API_KEY` trong hai file. LightRAG dùng Ollama nội bộ cho LLM (`qwen3.5:4b`) và embedding (`bge-m3`); worker cần URL/credential RabbitMQ, MinIO và LightRAG. Không commit `.env`, dữ liệu `lightrag/data/` hoặc `output/`.

## Build và chạy

Khởi động backend trước để tạo network và các dependency dùng chung:

```bash
cd ~/ChatBotAI
docker compose up -d --build

cd ~/NimbusRAG
docker compose up -d --build
docker compose ps
```

LightRAG WebUI/API: <http://localhost:9621>  
Swagger: <http://localhost:9621/docs>

Worker chỉ khởi động khi LightRAG healthy. Ollama có thể cần thời gian tải embedding model ở lần đầu.

## Log và xử lý sự cố

```bash
cd ~/NimbusRAG
docker compose logs -f worker
docker compose logs -f lightrag
```

Xem hàng đợi và DLQ:

```bash
docker exec nimbus-rabbitmq rabbitmqctl list_queues name messages consumers
```

Queue xử lý upload và delete là `nimbus.file-uploaded`; DLQ là `nimbus.file-uploaded.dlq`. LightRAG lưu dữ liệu chính trong PostgreSQL, còn `lightrag/data/` giữ working data/anchor; không xóa thư mục này khi chỉ muốn rebuild container.

## Cập nhật riêng worker

```bash
cd ~/NimbusRAG
docker compose up -d --build worker
```

Trên server, dùng các env file đặt trong `/etc/django` bằng cách truyền `LIGHTRAG_ENV_FILE` và `WORKER_ENV_FILE` khi chạy Compose. Jenkinsfile trong repo này chỉ deploy LightRAG và worker; cấu hình ba pipeline xem `ChatBotAI/DEPLOYMENT.md`.

Quy ước branch/commit xem trong [`CONTRIBUTING.md`](CONTRIBUTING.md).
