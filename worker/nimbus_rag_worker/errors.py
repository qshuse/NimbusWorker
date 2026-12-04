class PermanentError(Exception):
    """Lỗi của chính message (định dạng không hỗ trợ, file rỗng, dữ liệu sai...).
    Retry vô ích -> chuyển thẳng vào dead-letter queue."""


class TransientError(Exception):
    """Lỗi tạm thời khi xử lý message -> retry MAX_ATTEMPTS lần rồi vào dead-letter queue."""


class DependencyUnavailableError(Exception):
    """Hệ thống phụ thuộc (LightRAG, MinIO) đang down / sai cấu hình xác thực / đang bận.
    Không phải lỗi của message -> trả message về queue và chờ, KHÔNG đẩy vào DLQ."""
