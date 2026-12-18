"""原件类型白名单。接收层只做文件头检查，结构和完整性由 Worker 复核。"""

from pathlib import PurePosixPath

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PDF = "application/pdf"
MEDIA = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".docx": DOCX,
    ".pdf": PDF,
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
SIGNATURES = {
    PDF: b"%PDF-",
    DOCX: b"PK\x03\x04",
    "image/png": b"\x89PNG\r\n\x1a\n",
    "image/jpeg": b"\xff\xd8\xff",
}
PARSER = "office-v2"
CHUNKER = "office-600-0-v1"


def media_type(path: str) -> str:
    return MEDIA.get(PurePosixPath(path).suffix.lower(), "")


def parse_profile(media: str) -> str:
    return PARSER if media in SIGNATURES else "text-v1"
