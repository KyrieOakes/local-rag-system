"""应用工厂。启动服务只接入已迁移的库，不自动修改数据库结构。"""

import secrets
import tempfile
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import access, conversations, library, query, reading, search, uploads, usage_api, versions
from .access import Problem
from .chat import load_chat
from .config import MAX_ITEM, Settings
from .database import connect
from .models import load_embedding, load_local_reranker, load_reranker


def utcnow():
    return datetime.now(UTC)


def error_response(request: Request, error: Problem):
    return JSONResponse(
        status_code=error.status,
        content={
            "code": error.code,
            "message": error.message,
            "request_id": request.state.request_id,
            "retryable": error.retryable,
        },
    )


def create_app(
    settings: Settings | None = None,
    *,
    clock=utcnow,
    embedding=None,
    reranker=None,
    search_observer=None,
    chat=None,
    query_observer=None,
    planner_mode="semantic",
) -> FastAPI:
    app = FastAPI(title="myRAG · 本地资料库", version="3.0.0", docs_url=None, redoc_url=None)
    settings = settings or Settings.load()
    app.state.settings = settings
    app.state.live_queries = {}
    app.state.clock = clock
    model_values = None if settings.schema == "app" else {}
    app.state.embedding = embedding or load_embedding(model_values)
    app.state.reranker = reranker or load_reranker(model_values)
    app.state.local_reranker = load_local_reranker(model_values)
    app.state.search_observer = search_observer
    app.state.chat = chat or load_chat(model_values)
    app.state.query_observer = query_observer if settings.schema != "app" else None
    app.state.planner_mode = planner_mode if settings.schema != "app" else "semantic"
    registry = app.state.chat.registry
    app.state.tokens = {user: secrets.token_urlsafe(32) for user in ("u1", "u2")}
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]"])

    @app.middleware("http")
    async def request_context(request, call_next):
        request.state.request_id = uuid4().hex
        # 浏览器按清单上传有限大小的 File。解析 multipart 之前先限制请求体。
        if request.method in {"PUT", "POST"}:
            limit = MAX_ITEM + 64 * 1024 if request.method == "PUT" else 512 * 1024
            size = request.headers.get("content-length", "")
            if not size.isdecimal() or "transfer-encoding" in request.headers:
                return error_response(request, Problem(411, "length_required", "缺少请求长度。"))
            if len(size) > 10 or int(size) > limit:
                return error_response(request, Problem(413, "request_too_large", "请求内容过大。"))
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    app.add_exception_handler(Problem, error_response)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        if request.url.path.startswith(("/api/v1/query", "/api/v1/reading-tasks")):
            return error_response(
                request, Problem(422, "invalid_input", "请核对问题、模型编号和资料范围。")
            )
        if request.url.path == "/api/v1/search":
            return error_response(
                request, Problem(422, "invalid_input", "检索参数无效，请核对日期和范围。")
            )
        return error_response(
            request, Problem(422, "invalid_input", "参数无效，请核对清单和文件。")
        )

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return error_response(
            request, Problem(exc.status_code, "http_error", "请求格式或地址无效。")
        )

    @app.exception_handler(psycopg.Error)
    async def db_error(request, exc):
        return error_response(
            request, Problem(503, "database_error", "资料库操作失败，请稍后重试。", True)
        )

    @app.get("/api/v1/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/v1/health/ready")
    def ready(request: Request):
        worker = {"online": False}
        try:
            with connect(settings) as conn:
                database = conn.execute(
                    """
                    SELECT to_regtype('vector') IS NOT NULL
                       AND NOT EXISTS (
                         SELECT 1 FROM unnest(ARRAY[
                           'index_builds', 'model_usage', 'query_steps', 'query_choices',
                           'chat_slots', 'reading_tasks', 'reading_items', 'checkpoints',
                           'conversations','conversation_turns',
                           'checkpoint_writes', 'checkpoint_blobs', 'parsed_documents', 'parsed_pages'
                         ]) AS required(name) WHERE to_regclass(name) IS NULL
                       )
                    """
                ).fetchone()[0]
                worker["online"] = conn.execute(
                    "SELECT coalesce(seen_at>now()-interval '20 seconds',false) FROM worker_heartbeat"
                ).fetchone()[0]
                if request.headers.get("authorization"):
                    actor = access.identity(request)
                    pending, last = conn.execute(
                        """
                      SELECT count(*) FILTER(WHERE b.status IN ('queued','parsing','indexing','validating')),
                             max(b.published_at)
                      FROM index_builds b JOIN documents d ON b.document_id=d.id
                      JOIN memberships m ON m.space_id=d.space_id AND m.enabled AND m.user_id=%s
                    """,
                        (actor,),
                    ).fetchone()
                    worker.update(pending=pending, last_success=last.isoformat() if last else None)
        except psycopg.Error:
            database = False
        try:
            with tempfile.TemporaryFile(dir=settings.files):
                storage = True
        except OSError:
            storage = False
        ok = database and storage
        return JSONResponse(
            status_code=200 if ok else 503,
            content={
                "status": "ok" if ok else "unavailable",
                "database": database,
                "storage": storage,
                "worker": worker,
            },
        )

    @app.get("/api/v1/models")
    def models(user: access.User):
        return registry

    for route in (
        access.router,
        library.router,
        uploads.router,
        usage_api.router,
        search.router,
        query.router,
        conversations.router,
        versions.router,
        reading.router,
    ):
        app.include_router(route, prefix="/api/v1")
    return app
