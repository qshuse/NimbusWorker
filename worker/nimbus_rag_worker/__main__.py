import logging
import signal
import sys

from .config import Settings
from .consumer import FileEventConsumer
from .converter import MarkdownConverter
from .lightrag_client import LightRagClient
from .processor import FileProcessor
from .storage import FileStorage


def main() -> int:
    settings = Settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    for noisy in ("pika", "httpx", "httpcore", "pdfminer"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    lightrag = LightRagClient(settings)
    processor = FileProcessor(settings, FileStorage(settings), MarkdownConverter(), lightrag)
    consumer = FileEventConsumer(settings, processor)

    def shutdown(signum, _frame):
        logging.getLogger(__name__).info("Nhận tín hiệu %s, đang dừng...", signal.Signals(signum).name)
        consumer.stop()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    try:
        consumer.run_forever()
    finally:
        lightrag.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
