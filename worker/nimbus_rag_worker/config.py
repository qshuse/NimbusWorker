import os
from dataclasses import dataclass, field


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    rabbitmq_url: str = field(default_factory=lambda: os.getenv("RABBITMQ_URL", "amqp://admin:admin@localhost:5672/%2F"))
    rabbitmq_queue: str = field(default_factory=lambda: os.getenv("RABBITMQ_QUEUE", "nimbus.file-uploaded"))
    rabbitmq_prefetch: int = field(default_factory=lambda: int(os.getenv("RABBITMQ_PREFETCH", "1")))

    minio_endpoint: str = field(default_factory=lambda: os.getenv("MINIO_ENDPOINT", "localhost:9000"))
    minio_access_key: str = field(default_factory=lambda: os.getenv("MINIO_ACCESS_KEY", "minioadmin"))
    minio_secret_key: str = field(default_factory=lambda: os.getenv("MINIO_SECRET_KEY", "minioadmin"))
    minio_secure: bool = field(default_factory=lambda: _bool("MINIO_SECURE", False))

    lightrag_url: str = field(default_factory=lambda: os.getenv("LIGHTRAG_URL", "http://localhost:9621").rstrip("/"))
    lightrag_api_key: str = field(default_factory=lambda: os.getenv("LIGHTRAG_API_KEY", ""))
    lightrag_timeout_seconds: float = field(default_factory=lambda: float(os.getenv("LIGHTRAG_TIMEOUT_SECONDS", "120")))

    max_attempts: int = field(default_factory=lambda: int(os.getenv("MAX_ATTEMPTS", "3")))
    max_file_size_mb: int = field(default_factory=lambda: int(os.getenv("MAX_FILE_SIZE_MB", "200")))
    include_metadata_header: bool = field(default_factory=lambda: _bool("INCLUDE_METADATA_HEADER", True))
    markdown_output_dir: str = field(default_factory=lambda: os.getenv("MARKDOWN_OUTPUT_DIR", "").strip())
    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO").upper())

    @property
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * 1024 * 1024
