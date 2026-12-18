"""批次以清单去重，逐位置接收。只写原件目录，不对外发布检索版本。"""

import hashlib
import re
import unicodedata
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, UploadFile
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field

from .access import Problem, User, require_access
from .config import MAX_BATCH, MAX_FILES, MAX_ITEM
from .database import connect
from .ingestion.formats import media_type
from .originals import receive, staged_original

router = APIRouter()
PUBLIC_FIELDS = (
    "position",
    "relative_path",
    "status",
    "document_id",
    "version_id",
    "error_code",
    "message",
    "retryable",
)


class FileSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    relative_path: str = Field(max_length=512)
    size_bytes: int = Field(ge=0, strict=True)
    conflict_policy: Literal["skip", "copy", "replace"] = "skip"
    expected_version_id: UUID | None = None


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    space_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,100}$")
    idempotency_key: str = Field(pattern=r"^[a-zA-Z0-9_.:-]{1,128}$")
    items: list[FileSpec] = Field(min_length=1, max_length=MAX_FILES)
    processing_mode: Literal["local", "cloud"] = "cloud"


def _initial_state(spec: FileSpec, path: str, seen: set[str]):
    if re.search(r"[\x00-\x1f\x7f\\:]", path) or any(
        p in {"", ".", ".."} or len(p.encode()) > 255 for p in path.split("/")
    ):
        return "failed", "invalid_path", "文件路径无效。"
    if path.lower().endswith(".doc"):
        return "failed", "legacy_doc", "旧版 Word 请先另存为 .docx 再上传。"
    if not media_type(path):
        return "failed", "unsupported_format", "支持 Markdown、TXT、DOCX、PDF、PNG 和 JPG。"
    if spec.size_bytes == 0:
        return "failed", "empty_file", "文件为空。"
    if spec.size_bytes > MAX_ITEM:
        return "failed", "file_too_large", "单个文件不能超过 10 MiB。"
    if spec.conflict_policy == "replace" and not spec.expected_version_id:
        return "failed", "version_required", "替换前请先核对当前版本。"
    if path in seen:
        return "skipped", "duplicate_path", "本批已有相同路径。"
    seen.add(path)
    return "pending", None, None


def _item(row):
    return {field: row[field] for field in PUBLIC_FIELDS}


def _snapshot(conn, batch_id):
    rows = conn.execute(
        "SELECT * FROM upload_items WHERE batch_id=%s ORDER BY position", (batch_id,)
    ).fetchall()
    return {"batch_id": batch_id, "items": [_item(row) for row in rows]}


def _authorized_batch(conn, batch_id: UUID, user: str, write=False):
    batch = conn.execute(
        "SELECT space_id,processing_mode FROM upload_batches WHERE id=%s AND user_id=%s",
        (batch_id, user),
    ).fetchone()
    if not batch:
        raise Problem(404, "not_found", "批次不可用。")
    require_access(conn, user, batch["space_id"], write=write)
    return batch


@router.post("/uploads", status_code=202)
def begin(request: Request, user: User, body: Manifest):
    if sum(item.size_bytes for item in body.items) > MAX_BATCH:
        raise Problem(413, "batch_too_large", "每批文件合计不能超过 200 MiB。")
    # M1 清单没有处理范围，继续视为仅本地并保留原幂等键。
    exclude = {"processing_mode"} if body.processing_mode == "local" else set()
    digest = hashlib.sha256(body.model_dump_json(exclude=exclude).encode()).hexdigest()
    key = user, body.space_id, body.idempotency_key
    batch_id = uuid4()
    with connect(request.app.state.settings, row_factory=dict_row) as conn:
        require_access(conn, user, body.space_id, write=True)
        created = conn.execute(
            """
            INSERT INTO upload_batches(id, user_id, space_id, idempotency_key, manifest_hash, created_at,processing_mode)
            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id
        """,
            (batch_id, *key, digest, request.app.state.clock(), body.processing_mode),
        ).fetchone()
        if not created:
            previous = conn.execute(
                """
                SELECT id, manifest_hash FROM upload_batches
                WHERE user_id=%s AND space_id=%s AND idempotency_key=%s
            """,
                key,
            ).fetchone()
            if previous["manifest_hash"] != digest:
                raise Problem(409, "manifest_conflict", "相同请求编号已用于另一批资料。")
            return _snapshot(conn, previous["id"])

        seen = set()
        values = []
        for position, spec in enumerate(body.items, 1):
            path = unicodedata.normalize("NFC", spec.relative_path)
            state = _initial_state(spec, path, seen)
            values.append(
                (
                    batch_id,
                    position,
                    path.replace("\x00", "�"),
                    spec.size_bytes,
                    spec.conflict_policy,
                    spec.expected_version_id,
                    *state,
                )
            )
        with conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO upload_items(batch_id, position, relative_path, size_bytes, conflict_policy,
                                         expected_version_id, status, error_code, message)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
                values,
            )
        return _snapshot(conn, batch_id)


@router.get("/uploads/{batch_id}")
def progress(request: Request, user: User, batch_id: UUID):
    with connect(request.app.state.settings, row_factory=dict_row) as conn:
        _authorized_batch(conn, batch_id, user)
        return _snapshot(conn, batch_id)


@router.put("/uploads/{batch_id}/items/{position}")
def put_file(request: Request, user: User, batch_id: UUID, position: int, file: UploadFile):
    state = request.app.state
    with (
        staged_original(state.settings, batch_id, position) as save,
        connect(state.settings, row_factory=dict_row) as conn,
    ):
        batch = _authorized_batch(conn, batch_id, user, write=True)
        item = conn.execute(
            """
            SELECT * FROM upload_items WHERE batch_id=%s AND position=%s FOR UPDATE
        """,
            (batch_id, position),
        ).fetchone()
        if not item:
            raise Problem(404, "not_found", "批次中没有此位置。")
        if item["status"] != "pending" and not item["retryable"]:
            # 重连重传和并发重复提交只返回首次已确认的结果。
            return _item(item)
        result = receive(
            conn,
            state.settings,
            item,
            user,
            batch["space_id"],
            file.file,
            state.clock(),
            save,
            mode=batch["processing_mode"],
            embedding=state.embedding,
        )
        updated = conn.execute(
            """
            UPDATE upload_items SET status=%s, error_code=%s, message=%s, retryable=%s,
                    document_id=%s, version_id=%s, relative_path=%s
            WHERE batch_id=%s AND position=%s RETURNING *
        """,
            (
                result.status,
                result.code,
                result.message,
                result.retryable,
                result.document_id,
                result.version_id,
                result.new_path or item["relative_path"],
                batch_id,
                position,
            ),
        ).fetchone()
        return _item(updated)
