import logging
from dataclasses import dataclass

import httpx

from .config import Settings
from .errors import DependencyUnavailableError, PermanentError, TransientError

log = logging.getLogger(__name__)

_ALREADY_EXISTS = "Document storage already contains"


@dataclass
class InsertResult:
    track_id: str | None
    already_exists: bool = False


class LightRagClient:
    """Gọi LightRAG REST API để nạp và xóa document."""

    def __init__(self, settings: Settings):
        headers = {"X-API-Key": settings.lightrag_api_key} if settings.lightrag_api_key else {}
        self._http = httpx.Client(
            base_url=settings.lightrag_url,
            headers=headers,
            timeout=httpx.Timeout(settings.lightrag_timeout_seconds, connect=10),
        )

    def close(self) -> None:
        self._http.close()

    def health(self) -> dict:
        response = self._http.get("/health")
        response.raise_for_status()
        return response.json()

    def insert_text(self, text: str, file_source: str) -> InsertResult:
        try:
            response = self._http.post("/documents/text", json={"text": text, "file_source": file_source})
        except httpx.TimeoutException as ex:
            raise TransientError(f"LightRAG timeout: {ex}") from ex
        except httpx.TransportError as ex:
            raise DependencyUnavailableError(f"Không kết nối được LightRAG: {ex}") from ex

        detail = _detail(response)
        status = response.status_code

        if status == 200:
            body = response.json()
            if body.get("status") == "failure":
                raise TransientError(f"LightRAG từ chối: {body.get('message')}")
            return InsertResult(track_id=body.get("track_id"))
        if status == 409 and detail.startswith(_ALREADY_EXISTS):
            # Message giao lại (at-least-once) -> tài liệu đã có, coi như thành công
            return InsertResult(track_id=None, already_exists=True)
        if status in (401, 403):
            raise DependencyUnavailableError(f"LightRAG từ chối xác thực ({status}), kiểm tra LIGHTRAG_API_KEY")
        if status in (409, 429, 502, 503, 504):
            # 409: pipeline đang scan/xoá; 429: rate limit; 5xx: server chưa sẵn sàng
            raise DependencyUnavailableError(f"LightRAG tạm thời không nhận ({status}): {detail}")
        if status in (400, 413, 422):
            raise PermanentError(f"LightRAG không chấp nhận tài liệu ({status}): {detail}")
        raise TransientError(f"LightRAG lỗi {status}: {detail}")

    def delete_document_by_file_source(self, file_source: str) -> bool:
        """Tìm doc_id theo file_source rồi gỡ document khỏi LightRAG; không thấy thì coi như đã xóa."""
        page = 1
        page_size = 50

        while True:
            try:
                response = self._http.post(
                    "/documents/paginated",
                    json={"page": page, "page_size": page_size, "sort_field": "updated_at", "sort_direction": "desc"},
                )
            except httpx.TimeoutException as ex:
                raise TransientError(f"LightRAG timeout khi tìm document: {ex}") from ex
            except httpx.TransportError as ex:
                raise DependencyUnavailableError(f"Không kết nối được LightRAG: {ex}") from ex

            self._raise_for_delete_response(response, "tìm document")
            result = response.json()
            documents = result.get("documents", [])
            match = next((doc for doc in documents if doc.get("file_path") == file_source), None)

            if match:
                doc_id = match.get("id")
                if not doc_id:
                    raise PermanentError(f"LightRAG document không có id: {file_source}")
                try:
                    deleted = self._http.request(
                        "DELETE", "/documents/delete_document", json={"doc_ids": [doc_id]}
                    )
                except httpx.TimeoutException as ex:
                    raise TransientError(f"LightRAG timeout khi xóa document: {ex}") from ex
                except httpx.TransportError as ex:
                    raise DependencyUnavailableError(f"Không kết nối được LightRAG: {ex}") from ex
                if deleted.status_code == 404:
                    return True  # document đã được xóa trước đó
                self._raise_for_delete_response(deleted, "xóa document")
                body = deleted.json() if deleted.content else {}
                if isinstance(body, dict) and body.get("status") == "failure":
                    raise TransientError(f"LightRAG không xóa được document: {body.get('message', body)}")
                return True

            pagination = result.get("pagination", {})
            total_pages = int(pagination.get("total_pages", 1))
            if page >= total_pages or not documents:
                return False
            page += 1

    @staticmethod
    def _raise_for_delete_response(response: httpx.Response, action: str) -> None:
        status = response.status_code
        if status < 400:
            return
        detail = _detail(response)
        if status in (401, 403, 409, 429, 502, 503, 504):
            raise DependencyUnavailableError(f"LightRAG tạm thời không thể {action} ({status}): {detail}")
        if status in (400, 404, 413, 422):
            raise PermanentError(f"LightRAG không thể {action} ({status}): {detail}")
        raise TransientError(f"LightRAG lỗi khi {action} ({status}): {detail}")


def _detail(response: httpx.Response) -> str:
    try:
        body = response.json()
        detail = body.get("detail", body) if isinstance(body, dict) else body
        return detail if isinstance(detail, str) else str(detail)
    except ValueError:
        return response.text[:500]
