"""按当前权限查看原件与索引。最近接收的版本与已发布版本分别呈现。"""

from hashlib import sha256
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict

from .access import Problem, User, require_access
from .database import connect
from .index_checks import InvalidBuild, checked_projection, location, original_bytes, verify_build
from .ingestion.formats import DOCX, PDF, SIGNATURES
from .ingestion.model import IngestionError
from .ingestion.projection import projected_text
from .versions import check_download

router = APIRouter()

# 列表与详情始终关联最新原件。旧版本仍可检索时，也不能把旧片段算到新版本。
_LATEST = """
    FROM documents d
    JOIN document_versions v ON v.document_id=d.id AND v.id=d.latest_received_version_id
    JOIN index_builds b ON b.document_id=d.id AND b.version_id=v.id
    JOIN memberships m ON m.space_id=d.space_id AND m.user_id=%s AND m.enabled
"""

_COMPATIBLE = """
    prev.id=b.previous_build_id AND prev.document_id=b.document_id
    AND prev.status='superseded' AND prev.published_at IS NOT NULL
    AND prev.processing_mode=b.processing_mode AND prev.profile=b.profile
    AND prev.parser_profile=b.parser_profile AND prev.chunk_profile=b.chunk_profile
    AND prev.keyword_profile=b.keyword_profile
    AND (prev.model,prev.revision,prev.dimensions)
        IS NOT DISTINCT FROM (b.model,b.revision,b.dimensions)
"""

_INDEX_FIELDS = f"""
    v.id AS version_id, d.active_version_id, d.active_build_id,
    b.processing_mode, b.status AS index_status, b.index_error,
    CASE WHEN d.active_build_id=b.id AND b.status='ready' THEN b.chunk_count ELSE 0 END AS chunk_count,
    m.role='owner' AND d.active_build_id=b.id AND b.status='ready'
    AND EXISTS (SELECT 1 FROM index_builds prev WHERE {_COMPATIBLE}) AS can_rollback
"""


@router.get("/documents")
def catalog(
    request: Request,
    user: User,
    space_id: str = Query(max_length=100),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    q: str = Query("", max_length=512),
):
    if "\x00" in space_id or "\x00" in q:
        raise Problem(422, "invalid_query", "查询参数无效。")
    with connect(request.app.state.settings, row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        require_access(conn, user, space_id)
        where = "WHERE d.space_id=%s AND strpos(lower(d.relative_path),lower(%s)) > 0"
        params = (space_id, q)
        total = conn.execute("SELECT count(*) AS n FROM documents d " + where, params).fetchone()[
            "n"
        ]
        records = conn.execute(
            f"""
            SELECT d.id AS document_id, d.relative_path, d.title, d.space_id,
                   v.size_bytes, v.media_type, v.uploaded_at, v.uploaded_by, v.status, {_INDEX_FIELDS}
            {_LATEST}
        """
            + where
            + " ORDER BY v.uploaded_at DESC, d.id LIMIT %s OFFSET %s",
            (user, *params, limit, offset),
        ).fetchall()
    return {"items": records, "total": total}


class ExpectedIndex(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version_id: UUID
    expected_build_id: UUID | None


def _current_index(conn, user, document_id, expected: UUID | ExpectedIndex):
    # 先锁文档，再读最新构建。等待并发替换时单条 JOIN 的旧快照可能找不到新版本。
    write = isinstance(expected, ExpectedIndex)
    doc_lock = "FOR UPDATE OF d FOR SHARE OF m" if write else "FOR SHARE OF d,m"
    doc = conn.execute(
        f"""
        SELECT d.latest_received_version_id, d.active_build_id, m.role
        FROM documents d JOIN memberships m ON m.space_id=d.space_id
        WHERE d.id=%s AND m.user_id=%s AND m.enabled {doc_lock}
        """,
        (document_id, user),
    ).fetchone()
    if not doc:
        raise Problem(404, "not_found", "资料或版本不可用。")
    if write and doc["role"] != "owner":
        raise Problem(403, "forbidden", "没有权限变更此资料的索引。")
    version_id = expected.expected_version_id if write else expected
    if doc["latest_received_version_id"] != version_id or (
        write and doc["active_build_id"] != expected.expected_build_id
    ):
        raise Problem(409, "version_conflict", "原件或索引已变化，请刷新目录后重新核对。")
    lock = "FOR UPDATE OF b" if write else "FOR SHARE OF b"
    state = conn.execute(
        f"SELECT {_INDEX_FIELDS}, b.id AS build_id {_LATEST} WHERE d.id=%s {lock}",
        (user, document_id),
    ).fetchone()
    if not state:
        raise Problem(503, "missing_index", "暂时无法读取此版本的索引。")
    return state


@router.get("/documents/{document_id}/index")
def document_index(request: Request, user: User, document_id: UUID, version_id: UUID):
    with connect(request.app.state.settings, row_factory=dict_row) as conn:
        state = _current_index(conn, user, document_id, version_id)
        build_id = state.pop("build_id")
        chunks = []
        if state["active_build_id"] == build_id and state["index_status"] == "ready":
            chunks = conn.execute(
                """
                SELECT ordinal, body AS text, start_line, end_line, start_char, end_char, heading_path, block_ordinal
                FROM published_chunks
                WHERE document_id=%s AND version_id=%s AND build_id=%s
                ORDER BY ordinal
                """,
                (document_id, version_id, build_id),
            ).fetchall()
            if len(chunks) != state["chunk_count"]:
                raise Problem(503, "incomplete_index", "索引片段不完整，请检查索引。")
            if chunks and chunks[0]["block_ordinal"] is not None:
                _, _, payload = _preview(
                    conn, request.app.state.settings, user, document_id, version_id, build_id
                )
                for chunk in chunks:
                    chunk.update(
                        location(
                            payload["blocks"],
                            chunk["start_char"],
                            chunk["end_char"],
                            chunk["block_ordinal"],
                        )
                    )
            for chunk in chunks:
                chunk.pop("block_ordinal")
    return {**state, "chunks": chunks}


@router.post("/documents/{document_id}/retry", status_code=202)
def retry_index(request: Request, user: User, document_id: UUID, body: ExpectedIndex):
    with connect(request.app.state.settings, row_factory=dict_row) as conn:
        state = _current_index(conn, user, document_id, body)
        if state["index_status"] not in ("failed", "rolled_back", "needs_review"):
            raise Problem(409, "not_retryable", "当前状态无法重试，请刷新目录。")
        # 保留本次构建的处理策略和已成功的片段，防止重试改变授权范围。
        conn.execute(
            """
            UPDATE index_builds SET status='queued', attempts=0, next_run_at=now(),
                error_code=NULL, index_error=NULL, lease_id=NULL, lease_until=NULL
            WHERE id=%s
            """,
            (state["build_id"],),
        )
    return {"index_status": "queued"}


@router.post("/documents/{document_id}/rollback")
def rollback_index(request: Request, user: User, document_id: UUID, body: ExpectedIndex):
    settings = request.app.state.settings
    with connect(settings, row_factory=dict_row) as conn:
        state = _current_index(conn, user, document_id, body)
        if not state["can_rollback"]:
            raise Problem(409, "rollback_unavailable", "没有可回退的兼容索引。")
        previous = conn.execute(
            f"""
            SELECT prev.id, prev.version_id FROM index_builds prev
            JOIN index_builds b ON {_COMPATIBLE} WHERE b.id=%s FOR UPDATE OF prev
            """,
            (state["build_id"],),
        ).fetchone()
        if not previous:
            raise Problem(409, "rollback_unavailable", "旧索引已变化，请刷新目录后重新核对。")
        try:
            verify_build(conn, settings, previous["id"])
        except InvalidBuild:
            raise Problem(409, "rollback_unavailable", "旧版本校验失败，已保留当前索引。") from None
        conn.execute(
            "UPDATE index_builds SET status='rolled_back' WHERE id=%s", (state["build_id"],)
        )
        conn.execute("UPDATE index_builds SET status='ready' WHERE id=%s", (previous["id"],))
        conn.execute(
            "UPDATE documents SET active_version_id=%s, active_build_id=%s WHERE id=%s",
            (previous["version_id"], previous["id"], document_id),
        )
    return {
        "index_status": "rolled_back",
        "active_version_id": previous["version_id"],
        "active_build_id": previous["id"],
    }


@router.get("/documents/{document_id}/content")
def content(
    request: Request,
    user: User,
    document_id: UUID,
    version_id: UUID,
    build_id: UUID | None = None,
    historical: bool = False,
):
    settings = request.app.state.settings
    with connect(settings, row_factory=dict_row) as conn:
        version = conn.execute(
            """
            SELECT d.title, v.storage_key, v.size_bytes, v.content_hash, v.media_type,
                   d.active_version_id, d.active_build_id
            FROM documents d JOIN document_versions v ON v.document_id=d.id
            JOIN memberships m ON m.space_id=d.space_id
            WHERE m.user_id=%s AND m.enabled AND d.id=%s AND v.id=%s FOR SHARE OF d,m
        """,
            (user, document_id, version_id),
        ).fetchone()
        if not version:
            raise Problem(404, "not_found", "资料或版本不可用。")
        if historical:
            check_download(conn, user, document_id, version_id, build_id)
        elif build_id is not None and (
            version["active_version_id"] != version_id or version["active_build_id"] != build_id
        ):
            raise Problem(409, "scope_changed", "检索结果已过期，请重新检索。", True)
        try:
            with (settings.files / version["storage_key"].hex).open("rb") as source:
                data = source.read(version["size_bytes"] + 1)
        except OSError:
            raise Problem(503, "file_unavailable", "暂时无法读取原件。", True) from None
        if (
            len(data) != version["size_bytes"]
            or sha256(data).hexdigest() != version["content_hash"]
        ):
            raise Problem(503, "integrity_error", "原件校验失败，请检查本地存储。")
    return Response(
        data,
        media_type=version["media_type"]
        if version["media_type"] in SIGNATURES
        else "text/plain; charset=utf-8",
        headers={
            "X-Document-Version": str(version_id),
            "Content-Disposition": "attachment; filename*=UTF-8''"
            + quote(version["title"], safe=""),
        },
    )


def _preview(conn, settings, user, doc, version, build, historical=False):
    row = conn.execute(
        """
        SELECT d.latest_received_version_id,d.active_version_id,d.active_build_id,
               v.storage_key,v.size_bytes,v.content_hash,v.media_type,b.id,b.status,p.payload,p.digest
        FROM documents d JOIN document_versions v ON v.document_id=d.id
        JOIN memberships m ON m.space_id=d.space_id AND m.enabled
        JOIN index_builds b ON b.document_id=d.id AND b.version_id=v.id
        LEFT JOIN parsed_documents p ON p.build_id=b.id
        WHERE m.user_id=%s AND d.id=%s AND v.id=%s FOR SHARE OF d,m,b
    """,
        (user, doc, version),
    ).fetchone()
    if not row:
        raise Problem(404, "not_found", "资料或版本不可用。")
    if historical:
        check_download(conn, user, doc, version, build)
    elif build is not None:
        if (
            row["active_version_id"] != version
            or row["active_build_id"] != build
            or row["id"] != build
            or row["status"] != "ready"
        ):
            raise Problem(409, "scope_changed", "引用已过期，请重新查询。", True)
    elif row["latest_received_version_id"] != version:
        raise Problem(409, "version_conflict", "原件已变化，请刷新目录后查看。", True)
    if row["media_type"] not in SIGNATURES:
        raise Problem(422, "not_office_file", "文本资料请使用原件预览。")
    if (
        not historical and row["status"] not in ("ready", "needs_review", "rolled_back", "failed")
    ) or not row["payload"]:
        raise Problem(
            409, "preview_unavailable", "当前没有可预览的解析结果，请查看原件或检查处理状态。", True
        )
    try:
        raw = original_bytes(settings, row)
        payload = checked_projection(row, row["id"], review=build is None)
    except InvalidBuild:
        raise Problem(503, "integrity_error", "原件或解析结果校验失败。") from None
    return row, raw, payload


@router.get("/documents/{document_id}/parsed")
def parsed_document(
    request: Request,
    user: User,
    document_id: UUID,
    version_id: UUID,
    build_id: UUID | None = None,
    historical: bool = False,
):
    settings = request.app.state.settings
    with connect(settings, row_factory=dict_row) as conn:
        row, _, payload = _preview(
            conn, settings, user, document_id, version_id, build_id, historical
        )
        return dict(
            payload,
            document_id=document_id,
            version_id=version_id,
            build_id=row["id"],
            text=projected_text(payload),
        )


@router.get("/documents/{document_id}/pages/{page}")
def preview_page(
    request: Request,
    user: User,
    document_id: UUID,
    page: int,
    version_id: UUID,
    build_id: UUID | None = None,
    historical: bool = False,
):
    """只返回已核验原件的静态像素，不在浏览器内执行 PDF 或 Word 内容。"""
    settings = request.app.state.settings
    with connect(settings, row_factory=dict_row) as conn:
        row, raw, payload = _preview(
            conn, settings, user, document_id, version_id, build_id, historical
        )
        media = row["media_type"]
        pages = payload["metrics"].get("figures", []) if media == DOCX else payload["pages"]
        if page < 1 or page > len(pages):
            raise Problem(404, "page_not_found", "找不到这一页或图片。")
        try:
            if media == PDF:
                from .ingestion.pdf import render_page

                png = render_page(raw, page)
            elif media == DOCX:
                from .ingestion.word import render_figure

                png = render_figure(raw, page)
            else:
                from .ingestion.ocr import render_image

                png = render_image(raw)
        except IngestionError as exc:
            raise Problem(422, "page_unavailable", str(exc)) from None
        return Response(
            png,
            media_type="image/png",
            headers={
                "X-Document-Version": str(version_id),
                "X-Build-Id": str(row["id"]),
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
