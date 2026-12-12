"""Read an immutable snapshot of one registered document in the active collection."""
from hashlib import md5
from io import BytesIO
from pathlib import Path
import unicodedata
from zipfile import ZipFile

from app.core.config import settings
from app.rag.ingestion.checksum_store import ChecksumStore
from app.utils import file_utils

TYPES = {
    ".pdf": "application/pdf",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


class DocumentReadError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _registered_path(record: dict) -> Path:
    path = Path(record["stored_path"])
    if record["origin"] == "upload":
        root = file_utils.UPLOAD_DIR
    elif record["origin"] == "directory" and record.get("scan_root"):
        root = Path(record["scan_root"])
    else:
        raise DocumentReadError(404, "这份文档缺少原文件登记，请重新导入。")
    resolved = path.resolve()
    # Ingestion records the canonical path. Refuse subsequent symlink redirection.
    if (path.absolute() != resolved or not resolved.is_relative_to(root.resolve())
            or not resolved.is_file()):
        raise DocumentReadError(404, "原文件已移动或无法读取，请重新导入。")
    return resolved


# Some embedded PDF fonts encode Chinese characters as visually identical
# radicals. Keep one character per position and preserve original downloads.
_PDF_RADICALS = {code: unicodedata.normalize("NFKC", chr(code)) for code in range(0x2F00, 0x2FD6)}
_PDF_RADICALS.update(str.maketrans("⻔⻋⻅⻓⻝⻥⻰", "门车见长食鱼龙"))


def readable_pdf(text: str) -> str:
    return text.translate(_PDF_RADICALS)


def _extract(data: bytes, suffix: str, *, keep_empty_pages: bool = False) -> bytes:
    try:
        if suffix == ".docx":
            import docx2txt
            with ZipFile(BytesIO(data)) as archive:
                if sum(i.file_size for i in archive.infolist()) > settings.upload_max_bytes * 4:
                    raise DocumentReadError(413, "展开后的文档过大，请下载原件阅读。")
            text = docx2txt.process(BytesIO(data))
        else:
            from pypdf import PdfReader
            pages = PdfReader(BytesIO(data)).pages
            parts = []
            readable = False
            for i, page in enumerate(pages, 1):
                body = readable_pdf((page.extract_text() or "").strip())
                readable |= bool(body)
                if body or keep_empty_pages:
                    parts.append(f"第 {i} 页\n\n{body}")
            text = "\n\n".join(parts) if readable else ""
    except DocumentReadError:
        raise
    except Exception as exc:
        raise DocumentReadError(422, "无法提取文字，请下载原件阅读。") from exc
    if not text.strip():
        raise DocumentReadError(422, "没有可提取的文字，请查看原版或下载原件。")
    return text.encode("utf-8")


def read_document(document_id: str, *, as_text: bool = False,
                  expected_version: str | None = None,
                  keep_empty_pages: bool = False) -> tuple[bytes, str, str, str]:
    collection = settings.qdrant_collection
    store = ChecksumStore()
    record = store.get_by_document_id(document_id, collection)
    if not record or not record.get("version_id"):
        raise DocumentReadError(404, "找不到当前版本，请刷新文档列表。")
    if expected_version and expected_version != record["version_id"]:
        raise DocumentReadError(409, "这份原文已更新，请从文档列表打开新版本。")
    try:
        path = _registered_path(record)
        suffix = path.suffix.lower()
        name = Path(record["source"]).name
        if suffix not in TYPES or Path(name).suffix.lower() != suffix:
            raise DocumentReadError(415, "暂不支持此文件格式。")
        limit = settings.upload_max_bytes
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise DocumentReadError(413, "原文件过大，超出在线阅读限制。")
    except (OSError, RuntimeError) as exc:
        raise DocumentReadError(404, "无法读取原文件，请检查文件是否存在。") from exc
    if md5(data).hexdigest() != record["content_md5"]:
        raise DocumentReadError(409, "原文件已修改，请重新索引后查看。")
    media_type = TYPES[suffix]
    if as_text and suffix in {".pdf", ".docx"}:
        data = _extract(data, suffix, keep_empty_pages=keep_empty_pages)
        media_type, name = "text/plain", name + ".txt"
    current = store.get_by_document_id(document_id, collection)
    if not current or current.get("version_id") != record["version_id"]:
        raise DocumentReadError(409, "文档已更新，请刷新列表后再打开。")
    return data, media_type, name, record['version_id']
