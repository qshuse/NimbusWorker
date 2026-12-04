import functools
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pika
from pika.adapters.blocking_connection import BlockingChannel

from .config import Settings
from .errors import DependencyUnavailableError, PermanentError
from .processor import FileProcessor

log = logging.getLogger(__name__)


class FileEventConsumer:
    """
    Consume upload/delete events trên queue `nimbus.file-uploaded` (Nimbus API khai báo quorum + DLQ).

    - Message xử lý trong thread riêng -> convert file lớn không chặn heartbeat của RabbitMQ.
    - Thành công: ack.
    - PermanentError: nack(requeue=False) -> DLQ ngay.
    - Lỗi khác: retry MAX_ATTEMPTS lần (backoff) rồi -> DLQ.
    - DependencyUnavailableError (LightRAG/MinIO down, sai key...): chờ rồi requeue, KHÔNG đẩy vào DLQ.
      (Không dùng requeue cho lỗi của message: RabbitMQ 4.x không tăng delivery-count khi requeue -> lặp vô hạn.)
    """

    def __init__(self, settings: Settings, processor: FileProcessor):
        self._settings = settings
        self._processor = processor
        # Chỉ một handler chạy tại một thời điểm để queue giữ thứ tự upload -> delete.
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rag")
        self._stopping = threading.Event()
        self._connection: pika.BlockingConnection | None = None
        self._dependency_backoff = 0.0

    def run_forever(self) -> None:
        while not self._stopping.is_set():
            try:
                self._consume()
            except pika.exceptions.ProbableAuthenticationError:
                log.critical("RabbitMQ từ chối đăng nhập, kiểm tra RABBITMQ_URL")
                self._stopping.wait(30)
            except pika.exceptions.ChannelClosedByBroker as ex:
                # vd: queue chưa tồn tại (Nimbus API chưa khai báo)
                log.warning("RabbitMQ đóng channel: %s. Thử lại sau 10s", ex)
                self._stopping.wait(10)
            except pika.exceptions.AMQPError as ex:
                if self._stopping.is_set():
                    break
                log.warning("Mất kết nối RabbitMQ (%s). Kết nối lại sau 5s", ex.__class__.__name__)
                self._stopping.wait(5)
        self._executor.shutdown(wait=True)
        log.info("Worker đã dừng")

    def stop(self) -> None:
        self._stopping.set()
        connection = self._connection
        if connection and connection.is_open:
            connection.add_callback_threadsafe(connection.close)

    def _consume(self) -> None:
        params = pika.URLParameters(self._settings.rabbitmq_url)
        params.heartbeat = 60
        params.client_properties = {"connection_name": "nimbus-rag-worker"}
        self._connection = pika.BlockingConnection(params)
        channel = self._connection.channel()
        # passive=True: queue (quorum + DLX) do Nimbus API khai báo, worker không tự tạo để tránh lệch arguments
        channel.queue_declare(self._settings.rabbitmq_queue, passive=True)
        channel.basic_qos(prefetch_count=self._settings.rabbitmq_prefetch)
        channel.basic_consume(self._settings.rabbitmq_queue, self._on_message)
        log.info("Đang lắng nghe queue %s", self._settings.rabbitmq_queue)
        try:
            channel.start_consuming()
        finally:
            if self._connection.is_open:
                self._connection.close()

    # ---- chạy trên thread của pika ----
    def _on_message(self, channel: BlockingChannel, method, properties, body: bytes) -> None:
        self._executor.submit(self._handle, channel, method.delivery_tag, properties.message_id, body)

    # ---- chạy trên worker thread ----
    def _handle(self, channel: BlockingChannel, delivery_tag: int, message_id: str | None, body: bytes) -> None:
        try:
            event = json.loads(body)
        except ValueError:
            log.error("Message %s không phải JSON hợp lệ -> DLQ", message_id)
            self._reply(channel, delivery_tag, ack=False, requeue=False)
            return

        for attempt in range(1, self._settings.max_attempts + 1):
            try:
                self._processor.process(event)
                self._dependency_backoff = 0
                self._reply(channel, delivery_tag, ack=True)
                return
            except PermanentError as ex:
                log.error("File %s (%s): %s -> DLQ", event.get("file_name"), event.get("file_id"), ex)
                break
            except DependencyUnavailableError as ex:
                self._dependency_backoff = min(60.0, max(5.0, self._dependency_backoff * 2))
                log.warning("%s. Trả message về queue, thử lại sau %.0fs", ex, self._dependency_backoff)
                self._stopping.wait(self._dependency_backoff)
                self._reply(channel, delivery_tag, ack=False, requeue=True)
                return
            except Exception:
                log.exception("Xử lý file %s thất bại (lần %d/%d)", event.get("file_name"), attempt, self._settings.max_attempts)
                if attempt < self._settings.max_attempts and not self._stopping.wait(2 ** attempt):
                    continue
                if self._stopping.is_set():
                    self._reply(channel, delivery_tag, ack=False, requeue=True)
                    return

        self._reply(channel, delivery_tag, ack=False, requeue=False)

    def _reply(self, channel: BlockingChannel, delivery_tag: int, ack: bool, requeue: bool = False) -> None:
        """pika không thread-safe: ack/nack phải chạy trên thread của connection."""
        if ack:
            callback = functools.partial(channel.basic_ack, delivery_tag)
        else:
            callback = functools.partial(channel.basic_nack, delivery_tag, requeue=requeue)
        try:
            self._connection.add_callback_threadsafe(callback)
        except Exception as ex:  # connection đã đóng -> broker tự giao lại message
            log.warning("Không gửi được ack/nack cho delivery %s: %s", delivery_tag, ex)
