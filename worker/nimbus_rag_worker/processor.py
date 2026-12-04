import logging
import tempfile
import time
from pathlib import Path

from .config import Settings
from .converter import MarkdownConverter
from .errors import PermanentError
from .lightrag_client import LightRagClient
from .storage import FileStorage

log = logging.getLogger(__name__)

REQUIRED_FIELDS = ("file_id", "file_name", "bucket", "object_key")


class FileProcessor:
    """Xử lý file.uploaded (MinIO -> Markdown -> LightRAG) và file.deleted (gỡ khỏi LightRAG)."""

    def __init__(self, settings: Settings, storage: FileStorage, converter: MarkdownConverter, lightrag: LightRagClient):
        self._settings = settings
        self._storage = storage
        self._converter = converter
        self._lightrag = lightrag

    @staticmethod
    def file_source(event: dict) -> str:
        # Duy nhất theo file_id -> 2 file trùng tên không đè nhau, message giao lại thì nhận ra đã có
        return f"{event['file_id']}_{event['file_name']}"

    def process(self, event: dict) -> None:
        event_type = event.get("event_type")
        if event_type == "file.deleted":
            self.process_delete(event)
            return
        if event_type not in (None, "file.uploaded"):
            raise PermanentError(f"Event không hỗ trợ: {event_type}")

        missing = [f for f in REQUIRED_FIELDS if not event.get(f)]
        if missing:
            raise PermanentError(f"Message thiếu trường {missing}")

        started = time.perf_counter()
        extension = event.get("extension") or Path(event["file_name"]).suffix

        with tempfile.TemporaryDirectory(prefix="nimbus-rag-") as tmp:
            local = Path(tmp) / f"source{extension}"
            size = self._storage.download(event["bucket"], event["object_key"], local)
            markdown = self._converter.convert(local, extension)

        if self._settings.include_metadata_header:
            markdown = self._converter.with_metadata_header(markdown, event)
        self._save_debug_copy(event, markdown)

        result = self._lightrag.insert_text(markdown, self.file_source(event))
        elapsed = time.perf_counter() - started
        if result.already_exists:
            log.info("File %s (%s) đã có trong LightRAG, bỏ qua", event["file_name"], event["file_id"])
        else:
            log.info(
                "Đã gửi %s (%s bytes -> %s ký tự markdown) vào LightRAG, track_id=%s (%.1fs)",
                event["file_name"], size, len(markdown), result.track_id, elapsed,
            )

    def process_delete(self, event: dict) -> None:
        missing = [f for f in ("file_id", "file_name") if not event.get(f)]
        if missing:
            raise PermanentError(f"Message xóa thiếu trường {missing}")

        file_source = self.file_source(event)
        deleted = self._lightrag.delete_document_by_file_source(file_source)
        if deleted:
            log.info("Đã xóa document %s (%s) khỏi LightRAG", event["file_name"], event["file_id"])
        else:
            # Xử lý idempotent: document chưa được ingest hoặc đã bị xóa trước đó.
            log.info("Document %s (%s) không còn trong LightRAG", event["file_name"], event["file_id"])

    def _save_debug_copy(self, event: dict, markdown: str) -> None:
        if not self._settings.markdown_output_dir:
            return
        # Chỉ phục vụ debug: lỗi ghi file không được làm hỏng việc xử lý
        try:
            out_dir = Path(self._settings.markdown_output_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{event['file_id']}.md").write_text(markdown, encoding="utf-8")
        except OSError as ex:
            log.warning("Không lưu được bản markdown debug: %s", ex)
