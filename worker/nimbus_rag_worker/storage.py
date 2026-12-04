import logging
from pathlib import Path

import urllib3
from minio import Minio
from minio.error import S3Error

from .config import Settings
from .errors import DependencyUnavailableError, PermanentError

log = logging.getLogger(__name__)


class FileStorage:
    """Tải file từ MinIO theo bucket + object_key trong message."""

    def __init__(self, settings: Settings):
        self._settings = settings
        self._client = Minio(
            settings.minio_endpoint,
            access_key=settings.minio_access_key,
            secret_key=settings.minio_secret_key,
            secure=settings.minio_secure,
        )

    def download(self, bucket: str, object_key: str, destination: Path) -> int:
        try:
            stat = self._client.stat_object(bucket, object_key)
            if stat.size and stat.size > self._settings.max_file_size_bytes:
                raise PermanentError(
                    f"File {stat.size} bytes vượt MAX_FILE_SIZE_MB={self._settings.max_file_size_mb}"
                )
            self._client.fget_object(bucket, object_key, str(destination))
            return destination.stat().st_size
        except S3Error as ex:
            if ex.code in {"NoSuchKey", "NoSuchBucket"}:
                # File đã bị xoá khỏi MinIO -> không thể xử lý
                raise PermanentError(f"Không tìm thấy {bucket}/{object_key} trên MinIO") from ex
            if ex.code in {"AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch"}:
                raise DependencyUnavailableError(f"MinIO từ chối truy cập ({ex.code}), kiểm tra credential") from ex
            raise DependencyUnavailableError(f"MinIO lỗi {ex.code}: {ex.message}") from ex
        except urllib3.exceptions.HTTPError as ex:
            raise DependencyUnavailableError(f"Không kết nối được MinIO: {ex}") from ex
