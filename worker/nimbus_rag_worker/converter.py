import logging
from pathlib import Path

from markitdown import MarkItDown
from markitdown._exceptions import FileConversionException, UnsupportedFormatException

from .errors import PermanentError

log = logging.getLogger(__name__)

# Đọc thẳng, không cần convert
_PLAIN_TEXT = {".md", ".markdown", ".txt", ".log"}


class MarkdownConverter:
    """Chuyển file (pdf, docx, pptx, xlsx, html, csv, json, txt...) sang Markdown bằng MarkItDown."""

    def __init__(self):
        self._markitdown = MarkItDown(enable_plugins=False)

    def convert(self, path: Path, extension: str) -> str:
        ext = extension.lower()
        try:
            if ext in _PLAIN_TEXT:
                text = path.read_text(encoding="utf-8", errors="replace")
            else:
                text = self._markitdown.convert(str(path)).text_content
        except UnsupportedFormatException as ex:
            raise PermanentError(f"Chưa hỗ trợ chuyển {ext or 'file không có extension'} sang Markdown") from ex
        except FileConversionException as ex:
            raise PermanentError(f"Không đọc được nội dung file ({ext}): {ex}") from ex

        text = (text or "").strip()
        if not text:
            # vd: PDF scan chỉ có ảnh -> cần OCR
            raise PermanentError(f"File {ext} không có nội dung text (có thể là ảnh/scan cần OCR)")
        return text

    @staticmethod
    def with_metadata_header(markdown: str, event: dict) -> str:
        """Thêm đầu trang mô tả nguồn để câu trả lời RAG trích dẫn được file gốc."""
        lines = [f"# {event['file_name']}", ""]
        meta = [f"Tên file: {event['file_name']}", f"File ID: {event['file_id']}"]
        if event.get("ref_name") and event.get("ref_key"):
            meta.append(f"Thuộc bản ghi: {event['ref_name']} (ID {event['ref_key']})")
        lines += [f"> {m}  " for m in meta] + ["", markdown]
        return "\n".join(lines)
