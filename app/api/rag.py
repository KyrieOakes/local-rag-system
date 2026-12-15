"""
RAG 查询 API 路由模块。

提供以下端点：
- GET /rag/model、GET /rag/models — 默认回答模型和可选项
- POST /rag/query — 标准 RAG 查询，返回完整 JSON 响应
- POST /rag/query/stream — SSE 流式 RAG 查询，逐 token 返回

两个查询端点共享相同的请求体，串联了查询处理→路由门控→向量检索→答案生成的完整流水线。
"""

import logging
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

from app.api.model import select_model
from app.core.background_tasks import shutdown_background_tasks
from app.core.config import settings
from app.llm.providers import configured_model
from app.schemas.rag import QueryRequest, QueryResponse
from app.services.rag_service import query_rag, query_rag_stream
from app.rag.clarification_store import StaleChoice
from app.rag.context_manager import ContextWindowExceededError


router = APIRouter(prefix="/rag", tags=["RAG"])
logger = logging.getLogger(__name__)


@router.on_event("shutdown")
def shutdown_rag_background_tasks() -> None:
    """Drain accepted non-critical query trace writes during app shutdown."""
    shutdown_background_tasks(wait=True)


@router.get("/model")
def chat_model() -> dict[str, str]:
    """只返回当前回答模型的提供方和标识。"""
    model = configured_model(settings.llm_provider)
    return {"provider": model.provider, "model": model.model}


@router.get("/models")
def chat_models(response: Response):
    """Describe configured options without probing endpoints or exposing credentials."""
    response.headers["Cache-Control"] = "private, no-store"
    options = []
    for provider in ("local", "cloud"):
        model = configured_model(provider)
        options.append({"provider": provider, "model": model.model,
                        "remote": not model.on_device, "issue": model.issue})
    return {"default": settings.llm_provider, "options": options}


async def chat_request(payload: QueryRequest):
    # A request-scoped async dependency survives StreamingResponse iteration
    # and propagates into both FastAPI's sync worker and asyncio.to_thread.
    with select_model(payload.provider):
        yield payload


ChatRequest = Annotated[QueryRequest, Depends(chat_request, scope="request")]


@router.post("/query", response_model=QueryResponse)
def rag_query(payload: ChatRequest, request: Request):
    try:
        step1_start = time.perf_counter()
        logger.info("[RAG][STEP 1] 用户输入接收开始")
        logger.info("[RAG][STEP 1] 用户输入接收完成，耗时 %.3fs", time.perf_counter() - step1_start)
        return query_rag(
            question=payload.question,
            top_k=settings.top_k,
            conversation_id=payload.conversation_id,
            history=payload.history,
            force_rag=payload.force_rag,
            feedback=payload.feedback,
            upload_batch_id=payload.upload_batch_id,
            allow_remote_upload=payload.allow_remote_upload,
            allow_remote_fields=payload.allow_remote_fields,
            turn_id=getattr(request.state, "request_id", None),
        )

    except StaleChoice as error:
        raise HTTPException(status_code=409, detail=str(error))
    except ContextWindowExceededError as error:
        raise HTTPException(status_code=413, detail=str(error))
    except Exception:
        logger.exception(
            "Synchronous RAG query failed request_id=%s",
            getattr(request.state, "request_id", "unknown"),
        )
        raise HTTPException(status_code=500, detail="RAG query failed.")


@router.post("/query/stream")
async def rag_query_stream(payload: ChatRequest, request: Request):
    """Stream RAG response via Server-Sent Events.

    Events emitted:
    - routing: {routing, conversation_id}
    - status: {phase, state, message, elapsed_ms?, detail?, metadata?}
                                      -- factual pipeline progress
    - recovery: optional pre-generation candidates for memory recovery only
    - token: "<string>"                -- individual answer token (JSON-encoded)
    - sources: [...SourceChunk]
    - done: {elapsed_ms, conversation_persisted}
    - error: {message, phase}          -- emitted on streaming failure
    """
    try:
        logger.info("[RAG][STREAM] 流式查询开始")
        return StreamingResponse(
            query_rag_stream(
                question=payload.question,
                top_k=settings.top_k,
                conversation_id=payload.conversation_id,
                history=payload.history,
                force_rag=payload.force_rag,
                feedback=payload.feedback,
                upload_batch_id=payload.upload_batch_id,
                allow_remote_upload=payload.allow_remote_upload,
                allow_remote_fields=payload.allow_remote_fields,
                turn_id=getattr(request.state, "request_id", None),
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
    except Exception:
        logger.exception(
            "Failed to initialize streaming RAG response request_id=%s",
            getattr(request.state, "request_id", "unknown"),
        )
        raise HTTPException(status_code=500, detail="Streaming RAG query failed.")
