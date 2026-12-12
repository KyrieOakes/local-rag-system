"""
RAG 查询服务层（核心编排 — 含 RAG 路由门控、会话上下文、Rerank 精排）。

query_rag() 编排完整的 RAG 查询流水线：
STEP 1 — 接收用户输入（在 API 层完成）
STEP 2 — 查询预处理 + RAG 路由门控（query_processor）
  - Layer 0: 关键词预过滤（问候语等，零 LLM 调用）
  - Layer 1: LLM 统一路由：决定是否需要检索 + 意图检测 + 改写/直接回答
  - 分流：needs_rag=False → 跳过 STEP 3，直接返回 LLM 回答
STEP 3 — Dense / BM25 / Hybrid 检索（仅 needs_rag=True 时执行）
  - 若 rerank 启用：检索 reranker_candidate_top_n 条候选（如 20）
  - 若 rerank 禁用：检索 top_k 条（如 5）
STEP 3.5 — Rerank 精排（仅 reranker_type != "none" 时执行）
  - Cross-Encoder / HybridFusion 对候选重排序
  - 保留 reranker_final_top_k 条
STEP 4 — 构建提示词
STEP 5 — LLM 生成答案
STEP 6 — 组装响应 + 记录日志
"""

import asyncio
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass

from app.core.background_tasks import submit_background_task
from app.core.config import settings
from app.core.inference_coordinator import inference_coordinator
from app.rag.candidate_aggregator import MIN_RECOVERY_WIDTH, aggregate_candidates
from app.schemas.clarification import Feedback, RecoveryQuery, RecoveryTask
from app.rag.clarification_store import StaleChoice
from app.rag.feedback import enabled, resume, verify_versions
from app.rag.recovery_pipeline import resolve
from app.rag.chain import generate_answer, generate_answer_stream
from app.rag.context_manager import (
    ContextWindowExceededError,
    prepare_generation_context,
    prepare_routing_memory,
    resolve_conversation_memory,
)
from app.rag.conversation_store import get_conversation_store
from app.rag.memory_worker import notify_memory_worker
from app.rag.query_processor import QUERY_PROCESSING_SYSTEM_PROMPT, process_query
from app.rag.query_logger import log_rag_query
from app.rag.reranker import build_rerank_candidates, get_reranker
from app.rag.retriever import retrieve_relevant_documents
from app.schemas.rag import QueryResponse, SourceChunk
from app.services import document_catalog, document_tasks, recent_uploads
from app.services.workspace import lookup, reading

logger = logging.getLogger(__name__)

_STREAM_ERROR_MESSAGES = {
    "context": "Unable to prepare conversation context.",
    "routing": "Unable to route the request.",
    "retrieval": "Unable to retrieve relevant documents.",
    "rerank": "Unable to rerank retrieved documents.",
    "generation": "Unable to generate the answer.",
}
DIRECT_STREAM_CHUNK_CHARS = 12


def _persist_completed_exchange(
    conversation_id: str,
    user_message: str,
    assistant_message: str,
    sources: list,
    routing: str,
    turn_id: str | None = None,
) -> bool:
    """Persist a completed answer before success is reported to the client."""
    try:
        store = get_conversation_store()
        sources_raw = [s.model_dump() if hasattr(s, "model_dump") else s for s in sources]
        saved = store.save_exchange(
            conversation_id=conversation_id,
            user_message=user_message,
            assistant_message=assistant_message,
            sources=sources_raw,
            routing=routing,
            turn_id=turn_id,
        )
        if saved:
            notify_memory_worker()
        return bool(saved)
    except Exception:
        logger.exception("Failed to persist conversation %s", conversation_id)
        return False


@dataclass(frozen=True)
class RetrievalPlan:
    width: int
    final_k: int
    rerank: bool
    recovery: RecoveryQuery | None

    def should_rerank(self, count: int) -> bool:
        return self.rerank and count > (1 if self.recovery else self.final_k)

    def finish(self, ranked):
        groups = aggregate_candidates(ranked, self.recovery) if self.recovery else None
        return ranked[:self.final_k], groups


def retrieval_plan(processed: dict, top_k: int) -> RetrievalPlan:
    """Use a wide ranking for group discovery and a separate generation budget."""
    recovery = processed.get("recovery")
    enabled = settings.reranker_type.lower() not in ("none", "")
    final_k = settings.reranker_final_top_k if enabled else top_k
    width = settings.reranker_candidate_top_n if enabled else final_k
    if recovery:
        width = max(width, MIN_RECOVERY_WIDTH)
    return RetrievalPlan(width, final_k, enabled, recovery)


def _rerank_results(
    retrieval_query: str,
    retrieved_results: list,
    top_k: int,
    rank_all: bool = False,
) -> list:
    """Run the configured reranker behind one stable service boundary."""
    reranker = get_reranker()
    candidates = build_rerank_candidates(retrieved_results)
    return reranker.rerank(
        query=retrieval_query,
        candidates=candidates,
        top_k=top_k,
        rank_all=rank_all,
    )


def _schedule_query_trace(
    *,
    conversation_id: str,
    turn_id: str,
    question: str,
    answer: str,
    routing: str,
    rewritten_query: str,
    intent: str,
    retrieved_results: list,
    top_k: int,
    stage_timings: dict[str, float],
) -> None:
    """Queue non-critical trace logging after an answer fully completes."""
    logging_future = submit_background_task(
        log_rag_query,
        question,
        rewritten_query,
        intent,
        retrieved_results,
        answer,
        top_k,
        conversation_id=conversation_id,
        routing=routing,
        stage_timings=stage_timings,
        turn_id=turn_id,
    )
    if logging_future is None:
        logger.error(
            "Query trace was not queued for conversation=%s turn=%s",
            conversation_id,
            turn_id,
        )


def _stream_error(
    phase: str,
    conversation_id: str,
) -> str:
    """Build the stable SSE error payload shared by all stream phases."""
    return _sse_event(
        "error",
        {
            "message": _STREAM_ERROR_MESSAGES.get(
                phase,
                "Unable to complete the request.",
            ),
            "phase": phase,
            "conversation_id": conversation_id,
        },
    )


def _status_event(
    phase: str,
    state: str,
    message: str,
    *,
    elapsed_seconds: float | None = None,
    detail: str | None = None,
    **metadata,
) -> str:
    """Build one factual pipeline-progress event for the SSE client."""
    payload = {
        "phase": phase,
        "state": state,
        "message": message,
    }
    if elapsed_seconds is not None:
        payload["elapsed_ms"] = max(0, round(elapsed_seconds * 1000))
    if detail:
        payload["detail"] = detail
    if metadata:
        payload["metadata"] = metadata
    return _sse_event("status", payload)


def _stream_context_limit_error(
    error: ContextWindowExceededError,
    conversation_id: str,
) -> str:
    """Expose the deliberate, user-actionable context limit error only."""
    return _sse_event(
        "error",
        {
            "message": str(error),
            "phase": "context",
            "conversation_id": conversation_id,
        },
    )


def _build_sources(retrieved_results: list) -> list[SourceChunk]:
    """Build SourceChunk list from retrieval results."""
    return [
        SourceChunk(
            content=document.page_content,
            document_id=document.metadata.get("document_id"),
            version_id=document.metadata.get("version_id"),
            source=document.metadata.get("source"),
            file_name=document.metadata.get("file_name"),
            file_path=document.metadata.get("file_path"),
            chunk_index=document.metadata.get("chunk_index"),
            page=document.metadata.get("page"),
            score=float(score) if score is not None else None,
        )
        for document, score in retrieved_results
    ]


def _iter_text_chunks(
    text: str,
    chunk_chars: int = DIRECT_STREAM_CHUNK_CHARS,
):
    """Yield small Unicode slices without dropping or inventing whitespace."""
    if chunk_chars < 1:
        raise ValueError("chunk_chars must be at least 1")
    for start in range(0, len(text), chunk_chars):
        yield text[start:start + chunk_chars]


def _local_route(question, conversation_id, feedback):
    # Resolve a pending choice first, even if its label looks like a question.
    resumed = resume(conversation_id, question, feedback)
    return resumed or (lookup.route(question, conversation_id) if enabled() else None)


def _routing_history(memory):
    return dict(history=memory.messages, conversation_summary=memory.summary,
                pending_history=getattr(memory, "pending_messages", []))


def _filter_for_answer(cid, results):
    hits = list(results)
    if not hits or reading.on_device():
        return hits
    protected = get_conversation_store().form_document_ids(cid) if cid else set()
    return document_catalog.general_hits(hits, protected)


def _recover(processed, top_k, cid=None):
    if "lookup" in processed:
        return lookup.answer(processed["lookup"])
    if "outcome" in processed:
        return processed["outcome"]
    task = processed.get("task") or RecoveryTask(
        session_id=uuid.uuid4().hex, collection=settings.qdrant_collection,
        query=processed["recovery"],
    )
    plan = retrieval_plan(processed, top_k)

    def search(text, state):
        hits = retrieve_relevant_documents(
            question=text, top_k=plan.width, group_id=state.selected_group,
            excluded_groups=tuple(state.excluded_groups),
        )
        hits = _filter_for_answer(cid, hits)
        if plan.should_rerank(len(hits)):
            try:
                hits = _rerank_results(text, hits, len(hits), True)
            except Exception:
                logger.exception("Recovery rerank failed, using retrieval order")
        return aggregate_candidates(hits, state.query)

    task.status = "SEARCHING"
    initial = search(processed.get("rewritten_query") or task.query.original_query, task)
    return resolve(task, initial, search, hint=processed.get("hint"))


def _commit_recovery(outcome, cid, turn_id, question):
    task = outcome.task
    refs = [c.evidence for c in outcome.citations]
    if task.pending:
        refs += [o.evidence for o in task.pending.options]
    verify_versions(task.collection, refs)
    sources = [
        SourceChunk(content=c.evidence.content, source=c.evidence.source,
                    document_id=c.evidence.document_id, version_id=c.evidence.version_id,
                    group_id=c.group_id, evidence_id=c.evidence.evidence_id,
                    claim_index=c.claim_index, quote=c.quote, utterance=c.evidence.utterance, page=c.evidence.page,
                    chunk_index=c.evidence.chunk_index)
        for c in outcome.citations
    ]
    saved = get_conversation_store().save_exchange(
        conversation_id=cid, user_message=question, assistant_message=outcome.answer,
        sources=[s.model_dump() for s in sources], routing="rag", turn_id=turn_id, task=task,
    )
    if not saved:
        raise RuntimeError("Recovery exchange was not persisted")
    notify_memory_worker()
    return QueryResponse(question=question, answer=outcome.answer, sources=sources,
                         conversation_id=cid, routing="rag", recovery=outcome.result,
                         clarification=task.pending, action=outcome.actions[-1])


def _scope_event(outcome):
    """Report the evidence available to this turn, never a made-up score."""
    task = outcome.task
    action = outcome.actions[-1]
    count = len(outcome.result.candidates)
    clues = "、".join(task.query.known_clues[:3])
    detail = f"已知线索“{clues}”。" if clues else ""
    if task.pending:
        message = "需要你确认"
        count = len(task.pending.options)
        detail += f"有 {count} 个候选。先确认你指的是哪一个，再回答。"
    elif action == "CANCELLED":
        message = "已停止查找"
    elif action == "ANSWER":
        message = "已核对原文"
        if task.selected_group:
            detail = "只在你选中的记录里查找。"
        else:
            detail += f"核对了 {count} 组候选，答案附有 {len(outcome.citations)} 处原文。"
    else:
        message = "依据不足"
        detail += f"核对了 {count} 组候选，仍无法确认。"
    return _status_event("scope", "completed", message, detail=detail, action=action, candidate_count=count)


def _upload_reply(reply, conversation_id, turn_id, question, request):
    task = request.transition
    reading = request.task in {"summary", "question", "extract"}
    if task and getattr(reply, "partial", False):
        task = task.model_copy(update={"status": "PARTIAL"})
    elif task and task.status == "COMPLETED" and reading and not reply.verified:
        # Confirming a file is not confirmation of the fact being asked about.
        task = task.model_copy(update={"status": "INSUFFICIENT"})
    if task:
        saved = get_conversation_store().save_exchange(
            conversation_id=conversation_id, user_message=question, assistant_message=reply.text,
            sources=[s.model_dump() for s in reply.sources], routing=reply.routing, turn_id=turn_id, task=task,
        )
        if not saved:
            raise RuntimeError("Document choice was not persisted")
        notify_memory_worker()
    else:
        saved = _persist_completed_exchange(
            conversation_id, question, reply.text, reply.sources, reply.routing, turn_id,
        )
    action = "INSUFFICIENT" if request.task == "no_match" else None
    if reading and request.scope:
        action = "ANSWER" if reply.verified else "INSUFFICIENT"
    if task:
        action = "CLARIFY" if task.pending else "ANSWER" if task.status == "COMPLETED" else task.status
    return QueryResponse(question=question, answer=reply.text, sources=reply.sources,
                         conversation_id=conversation_id, routing=reply.routing, conversation_persisted=saved,
                         clarification=task.pending if task else None, action=action)


def query_rag(
    question: str,
    top_k: int = 5,
    conversation_id: str | None = None,
    history: list | None = None,
    force_rag: bool = False,
    turn_id: str | None = None,
    feedback: Feedback | None = None,
    upload_batch_id: str | None = None,
    allow_remote_upload: bool = False,
    allow_remote_fields: bool = False,
) -> QueryResponse:
    """用户正在进行实时 RAG 查询的时候，让后台 Memory 工作暂时不要抢推理资源"""
    with inference_coordinator.interactive():
        return _query_rag_impl(
            question=question,
            top_k=top_k,
            conversation_id=conversation_id,
            history=history,
            force_rag=force_rag,
            feedback=feedback,
            upload_batch_id=upload_batch_id,
            allow_remote_upload=allow_remote_upload,
            allow_remote_fields=allow_remote_fields,
            turn_id=turn_id,
        )


def _query_rag_impl(
    question: str,
    top_k: int = 5,
    conversation_id: str | None = None,
    history: list | None = None,
    force_rag: bool = False,
    turn_id: str | None = None,
    feedback: Feedback | None = None,
    upload_batch_id: str | None = None,
    allow_remote_upload: bool = False,
    allow_remote_fields: bool = False,
) -> QueryResponse:
    total_start = time.perf_counter()
    stage_timings: dict[str, float] = {}
    history = history or []
    conversation_id = conversation_id or uuid.uuid4().hex[:12]
    turn_id = turn_id or uuid.uuid4().hex

    request = document_tasks.route(
        question, conversation_id, batch_id=upload_batch_id, allow_remote=allow_remote_upload,
        allow_fields=allow_remote_fields, feedback=feedback,
    )
    if request:
        return _upload_reply(document_tasks.execute(request), conversation_id, turn_id, question, request)

    context_start = time.perf_counter()
    memory = resolve_conversation_memory(conversation_id, history)
    routing_memory = prepare_routing_memory(
        question,
        memory,
        QUERY_PROCESSING_SYSTEM_PROMPT,
    )
    stage_timings["context"] = time.perf_counter() - context_start

    # STEP 2 — Query processing + RAG routing gate
    step2_start = time.perf_counter()
    logger.info("[RAG][STEP 2] Query processing + routing 开始")
    processed = _local_route(question, conversation_id, feedback) or process_query(
        question, **_routing_history(routing_memory),
    )
    stage_timings["routing"] = time.perf_counter() - step2_start

    needs_rag = processed["needs_rag"] or force_rag
    routing = "rag" if needs_rag else (
        "greeting" if processed["intent"] == "chitchat" else "direct"
    )

    logger.info(
        "[RAG][STEP 2] Query processing 完成，耗时 %.3fs, needs_rag=%s, intent=%s, routing=%s",
        time.perf_counter() - step2_start,
        needs_rag,
        processed["intent"],
        routing,
    )

    # Branch: non-RAG path — return direct answer immediately
    if not needs_rag:
        answer = processed.get("direct_answer") or "I'm not sure how to help with that."
        persistence_start = time.perf_counter()
        conversation_persisted = _persist_completed_exchange(
            conversation_id,
            question,
            answer,
            [],
            routing,
            turn_id,
        )
        stage_timings["persistence"] = time.perf_counter() - persistence_start
        response = QueryResponse(
            question=question,
            answer=answer,
            sources=[],
            conversation_id=conversation_id,
            routing=routing,
            conversation_persisted=conversation_persisted,
        )
        stage_timings["total"] = time.perf_counter() - total_start
        _schedule_query_trace(
            conversation_id=conversation_id,
            turn_id=turn_id,
            question=question,
            answer=answer,
            routing=routing,
            rewritten_query=processed.get("rewritten_query") or question,
            intent=processed["intent"],
            retrieved_results=[],
            top_k=top_k,
            stage_timings=stage_timings,
        )
        return response

    if enabled() and processed.get("recovery"):
        return _commit_recovery(_recover(processed, top_k, conversation_id), conversation_id, turn_id, question)

    # RAG path — full pipeline
    retrieval_query = processed["rewritten_query"] or question

    plan = retrieval_plan(processed, top_k)
    retrieval_k, final_top_k = plan.width, plan.final_k

    # STEP 3 — configured dense/BM25/hybrid retrieval
    step3_start = time.perf_counter()
    logger.info(
        "[RAG][STEP 3] 检索开始 (mode=%s, retrieval_k=%d, reranker=%s)",
        settings.retrieval_mode,
        retrieval_k,
        settings.reranker_type,
    )
    retrieved_results = retrieve_relevant_documents(
        question=retrieval_query,
        top_k=retrieval_k,
    )
    retrieved_results = _filter_for_answer(conversation_id, retrieved_results)
    step3_elapsed = time.perf_counter() - step3_start
    stage_timings["retrieval"] = step3_elapsed
    logger.info("[RAG][STEP 3] 一阶检索完成，命中 %d 条，耗时 %.3fs", len(retrieved_results), step3_elapsed)

    # STEP 3.5 — Rerank before narrowing the generation window.
    rerank_elapsed = 0.0
    if plan.should_rerank(len(retrieved_results)):
        rerank_k = len(retrieved_results) if plan.recovery else final_top_k
        step35_start = time.perf_counter()
        logger.info("[RAG][STEP 3.5] Rerank 开始")
        retrieved_results = _rerank_results(
            retrieval_query,
            retrieved_results,
            rerank_k,
            bool(plan.recovery),
        )
        rerank_elapsed = time.perf_counter() - step35_start
        stage_timings["rerank"] = rerank_elapsed
        logger.info("[RAG][STEP 3.5] Rerank 完成，保留 %d 条，耗时 %.3fs", len(retrieved_results), rerank_elapsed)

    retrieved_results, recovery = plan.finish(retrieved_results)
    documents = [document for document, _score in retrieved_results]
    generation_context_start = time.perf_counter()
    context_plan = prepare_generation_context(
        question=question,
        memory=memory,
        documents=documents,
    )
    stage_timings["generation_context"] = (
        time.perf_counter() - generation_context_start
    )
    retrieved_results = retrieved_results[:context_plan.included_document_count]

    # STEP 4+5 — Generate answer
    generation_start = time.perf_counter()
    answer = generate_answer(
        question=question,
        documents=context_plan.documents,
        history=context_plan.history,
        conversation_summary=context_plan.summary,
        pending_history=getattr(context_plan, "pending_history", []),
    )
    stage_timings["generation"] = time.perf_counter() - generation_start

    # STEP 6 — Assemble response
    step6_start = time.perf_counter()
    logger.info("[RAG][STEP 6] 返回结果开始")

    sources = _build_sources(retrieved_results)

    persistence_start = time.perf_counter()
    conversation_persisted = _persist_completed_exchange(
        conversation_id,
        question,
        answer,
        sources,
        routing,
        turn_id,
    )
    stage_timings["persistence"] = time.perf_counter() - persistence_start

    response = QueryResponse(
        question=question,
        answer=answer,
        sources=sources,
        conversation_id=conversation_id,
        routing=routing,
        conversation_persisted=conversation_persisted,
        recovery=recovery,
    )
    logger.info("[RAG][STEP 6] 返回结果完成，耗时 %.3fs", time.perf_counter() - step6_start)

    stage_timings["total"] = time.perf_counter() - total_start
    _schedule_query_trace(
        conversation_id=conversation_id,
        turn_id=turn_id,
        question=question,
        answer=answer,
        routing=routing,
        rewritten_query=retrieval_query,
        intent=processed["intent"],
        retrieved_results=retrieved_results,
        top_k=final_top_k,
        stage_timings=stage_timings,
    )

    return response


def _sse_event(event: str, data: dict | str) -> str:
    """Format a Server-Sent Event line. All data is JSON-encoded for consistency."""
    if isinstance(data, str):
        payload = json.dumps(data, ensure_ascii=False)
    else:
        payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


async def _upload_events(request):
    """Emit real per-file progress. Never stream unvalidated drafts."""
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()
    cancelled = threading.Event()

    def update(done, total):
        if not cancelled.is_set():
            loop.call_soon_threadsafe(queue.put_nowait, (done, total))

    work = asyncio.create_task(asyncio.to_thread(
        document_tasks.execute, request, progress=update, cancelled=cancelled,
    ))
    work.add_done_callback(lambda _: queue.put_nowait(None))
    try:
        while (progress := await queue.get()) is not None:
            done, total = progress
            yield _status_event("reading", "running", f"已处理 {done} / {total} 份",
                                completed_files=done, total_files=total)
        yield await work
    finally:
        cancelled.set()
        if not work.done():
            work.cancel()


async def query_rag_stream(
    question: str,
    top_k: int = 5,
    conversation_id: str | None = None,
    history: list | None = None,
    force_rag: bool = False,
    turn_id: str | None = None,
    feedback: Feedback | None = None,
    upload_batch_id: str | None = None,
    allow_remote_upload: bool = False,
    allow_remote_fields: bool = False,
):
    """Stream one interactive query while background memory work stays idle."""
    with inference_coordinator.interactive():
        async for event in _query_rag_stream_impl(
            question=question,
            top_k=top_k,
            conversation_id=conversation_id,
            history=history,
            force_rag=force_rag,
            feedback=feedback,
            upload_batch_id=upload_batch_id,
            allow_remote_upload=allow_remote_upload,
            allow_remote_fields=allow_remote_fields,
            turn_id=turn_id,
        ):
            yield event


async def _query_rag_stream_impl(
    question: str,
    top_k: int = 5,
    conversation_id: str | None = None,
    history: list | None = None,
    force_rag: bool = False,
    turn_id: str | None = None,
    feedback: Feedback | None = None,
    upload_batch_id: str | None = None,
    allow_remote_upload: bool = False,
    allow_remote_fields: bool = False,
):
    """Async generator that yields SSE-formatted events for streaming RAG responses."""
    total_start = time.perf_counter()
    stage_timings: dict[str, float] = {}
    history = history or []
    conversation_id = conversation_id or uuid.uuid4().hex[:12]
    turn_id = turn_id or uuid.uuid4().hex

    try:
        request = await asyncio.to_thread(
            document_tasks.route, question, conversation_id, batch_id=upload_batch_id,
            allow_remote=allow_remote_upload,
            allow_fields=allow_remote_fields, feedback=feedback,
        )
        if request:
            start = time.perf_counter()
            if request.explanation:
                waiting = request.task == "clarify_documents"
                scope_label = {"clarify_documents": "需要你确认", "end_selection": "已停止查找", "no_match": "没有匹配的文件"}
                if waiting:
                    count = len(request.transition.pending.options)
                elif request.transition and request.transition.document_plan:
                    count = len(request.transition.document_plan.documents)
                else:
                    count = len(request.scope)
                yield _status_event("scope", "completed", scope_label.get(request.task, "已核对范围"),
                                    elapsed_seconds=start - total_start, detail=request.explanation,
                                    candidate_count=count, needs_confirmation=waiting)
            phase = "reading" if request.task in {"summary", "question", "extract"} else "uploads"
            if request.task not in {"clarify_documents", "end_selection", "no_match"}:
                message = "正在核对上传记录…" if phase == "uploads" else "正在核对上传文件和原文…"
                yield _status_event(phase, "running", "正在逐项整理字段…" if request.task == "extract" else message)
            async for event in _upload_events(request):
                if isinstance(event, recent_uploads.Reply):
                    reply = event
                else:
                    yield event
            response = await asyncio.to_thread(_upload_reply, reply, conversation_id, turn_id, question, request)
            yield _sse_event("routing", {"routing": reply.routing, "conversation_id": conversation_id})
            if request.task not in {"clarify_documents", "end_selection", "no_match"}:
                progress = "已核对上传记录" if phase == "uploads" else "已按文件版本核对"
                if request.task == "extract":
                    progress = "已逐项核对可读原文"
                if response.action == "PARTIAL":
                    progress = "已整理可核对的部分"
                if phase == "reading" and not reply.verified:
                    progress = "仅提供原文摘录" if any(s.quote for s in reply.sources) else "依据不足"
                yield _status_event(phase, "completed", progress, elapsed_seconds=time.perf_counter() - start,
                                    action=response.action)
            for part in _iter_text_chunks(reply.text):
                yield _sse_event("token", part)
                await asyncio.sleep(0)
            if response.clarification:
                yield _sse_event("clarification", response.clarification.model_dump())
            yield _sse_event("sources", [s.model_dump() for s in response.sources])
            yield _sse_event("done", dict(elapsed_ms=round(1000 * (time.perf_counter() - total_start)),
                                          conversation_persisted=response.conversation_persisted, action=response.action))
            return
    except StaleChoice as exc:
        yield _sse_event("error", dict(message=str(exc), phase="clarification"))
        return
    except Exception:
        logger.exception("Upload scope resolution failed")
        yield _sse_event("error", dict(message="没能确认文件范围，请刷新会话后重试。", phase="clarification"))
        return

    yield _status_event(
        "memory",
        "running",
        "Restoring conversation context…",
    )

    # Context restoration reads SQLite and tokenizes text, so keep it off the
    # event loop along with the explicitly blocking model/retrieval phases.
    context_start = time.perf_counter()
    try:
        memory = await asyncio.to_thread(
            resolve_conversation_memory,
            conversation_id,
            history,
        )
        routing_memory = await asyncio.to_thread(
            prepare_routing_memory,
            question,
            memory,
            QUERY_PROCESSING_SYSTEM_PROMPT,
        )
        stage_timings["context"] = time.perf_counter() - context_start
        recent_turn_count = getattr(
            routing_memory,
            "included_turns",
            len(routing_memory.messages) // 2,
        )
        yield _status_event(
            "memory",
            "completed",
            "Conversation context ready",
            elapsed_seconds=stage_timings["context"],
            detail=(
                f"{recent_turn_count} recent turns"
                + (
                    f" · {routing_memory.included_pending_turns} pending turns"
                    if getattr(routing_memory, "included_pending_turns", 0)
                    else ""
                )
                + (" · rolling summary restored" if routing_memory.summary else "")
            ),
            recent_turn_count=recent_turn_count,
            pending_turn_count=getattr(
                routing_memory,
                "included_pending_turns",
                0,
            ),
            message_count=(
                len(routing_memory.messages)
                + len(getattr(routing_memory, "pending_messages", []))
            ),
            has_summary=bool(routing_memory.summary),
            summary_revision=getattr(memory, "summary_revision", 0),
            summary_tokens=getattr(routing_memory, "summary_tokens", 0),
        )
    except asyncio.CancelledError:
        logger.info(
            "SSE request cancelled during context phase conversation=%s",
            conversation_id,
        )
        raise
    except ContextWindowExceededError as exc:
        yield _stream_context_limit_error(exc, conversation_id)
        yield _sse_event("done", {})
        return
    except Exception as exc:
        logger.exception(
            "SSE context preparation failed conversation=%s",
            conversation_id,
        )
        yield _stream_error("context", conversation_id)
        yield _sse_event("done", {})
        return

    # STEP 2 — Query processing + routing
    yield _status_event(
        "routing",
        "running",
        "Analyzing intent and rewriting the query…",
    )
    routing_start = time.perf_counter()
    try:
        local = None
        if enabled() or feedback:
            local = await asyncio.to_thread(_local_route, question, conversation_id, feedback)
        processed = local or await asyncio.to_thread(process_query, question, **_routing_history(routing_memory))
        stage_timings["routing"] = time.perf_counter() - routing_start
    except asyncio.CancelledError:
        logger.info(
            "SSE request cancelled during routing phase conversation=%s",
            conversation_id,
        )
        raise
    except StaleChoice as exc:
        yield _sse_event("error", dict(message=str(exc), phase="clarification"))
        return
    except Exception as exc:
        logger.exception("SSE routing failed conversation=%s", conversation_id)
        yield _stream_error("routing", conversation_id)
        yield _sse_event("done", {})
        return

    try:
        if not isinstance(processed, dict):
            raise TypeError("routing result must be a dictionary")
        needs_rag = processed["needs_rag"] or force_rag
        intent = processed.get("intent", "unknown")
        routing = "rag" if needs_rag else (
            "greeting" if intent == "chitchat" else "direct"
        )
    except Exception as exc:
        logger.exception(
            "SSE routing result was invalid conversation=%s",
            conversation_id,
        )
        yield _stream_error("routing", conversation_id)
        yield _sse_event("done", {})
        return

    rewritten_query = processed.get("rewritten_query") or question
    route_detail = f"Route: {routing.upper()} · intent: {intent}"
    if rewritten_query != question:
        route_detail += f" · rewritten: {rewritten_query[:180]}"
    yield _status_event(
        "routing",
        "completed",
        "Query analysis complete",
        elapsed_seconds=stage_timings["routing"],
        detail=route_detail,
        routing=routing,
        intent=intent,
        rewritten_query=rewritten_query,
    )

    # Yield routing event
    yield _sse_event("routing", {"routing": routing, "conversation_id": conversation_id})

    if enabled() and processed.get("recovery"):
        checking = "lookup" in processed
        started = time.perf_counter()
        yield _status_event("retrieval", "running", "正在核对项目记录…" if checking else "正在核对候选原文…")
        try:
            outcome = await asyncio.to_thread(_recover, processed, top_k, conversation_id)
            status = {"ANSWER": "已核对回答依据", "CLARIFY": "找到多个可能的来源",
                      "INSUFFICIENT": "暂未找到足够依据", "CANCELLED": "已结束查找"}
            if checking and outcome.citations and outcome.actions[-1] == "INSUFFICIENT":
                status["INSUFFICIENT"] = "项目记录仍需核对"
            yield _status_event("retrieval", "completed", status[outcome.actions[-1]],
                                elapsed_seconds=time.perf_counter() - started,
                                detail="按项目时间线核对，本次未调用模型" if checking else None)
            if not checking:
                yield _scope_event(outcome)
            for part in _iter_text_chunks(outcome.answer):
                yield _sse_event("token", part)
                await asyncio.sleep(0)
            response = await asyncio.to_thread(
                _commit_recovery, outcome, conversation_id, turn_id, question,
            )
        except StaleChoice as exc:
            yield _sse_event("error", dict(message=str(exc), phase="clarification"))
            return
        except Exception:
            logger.exception("Recovery failed")
            yield _sse_event("error", dict(message="本轮未完成，请重试。", phase="clarification"))
            return
        yield _sse_event("recovery", response.recovery.model_dump())
        if response.clarification:
            yield _sse_event("clarification", response.clarification.model_dump())
        yield _sse_event("sources", [s.model_dump() for s in response.sources])
        yield _sse_event("done", dict(elapsed_ms=round(1000*(time.perf_counter()-total_start)),
                                      conversation_persisted=True, action=response.action))
        return

    # Non-RAG path — stream direct answer in small, whitespace-preserving chunks
    if not needs_rag:
        answer = processed.get("direct_answer") or "I'm not sure how to help with that."
        responding_start = time.perf_counter()
        yield _status_event(
            "responding",
            "running",
            "Streaming the direct response…",
        )

        try:
            # Preserve newlines, repeated spaces, and languages without spaces.
            for token in _iter_text_chunks(answer):
                yield _sse_event("token", token)
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            logger.info(
                "SSE request cancelled while responding conversation=%s",
                conversation_id,
            )
            raise

        responding_elapsed = time.perf_counter() - responding_start
        stage_timings["responding"] = responding_elapsed
        yield _status_event(
            "responding",
            "completed",
            "Direct response complete",
            elapsed_seconds=responding_elapsed,
        )

        stage_timings["total"] = time.perf_counter() - total_start
        yield _status_event(
            "finalizing",
            "running",
            "Saving the conversation…",
        )
        persistence_start = time.perf_counter()
        conversation_persisted = await asyncio.to_thread(
            _persist_completed_exchange,
            conversation_id,
            question,
            answer,
            [],
            routing,
            turn_id,
        )
        stage_timings["persistence"] = time.perf_counter() - persistence_start
        _schedule_query_trace(
            conversation_id=conversation_id,
            turn_id=turn_id,
            question=question,
            answer=answer,
            routing=routing,
            rewritten_query=processed.get("rewritten_query") or question,
            intent=intent,
            retrieved_results=[],
            top_k=top_k,
            stage_timings=stage_timings,
        )
        yield _sse_event("sources", [])
        stage_timings["total"] = time.perf_counter() - total_start
        if conversation_persisted:
            yield _status_event(
                "finalizing",
                "completed",
                "Response saved",
                elapsed_seconds=stage_timings["persistence"],
                total_elapsed_ms=round(stage_timings["total"] * 1000),
            )
        else:
            yield _status_event(
                "finalizing",
                "warning",
                "Answer ready, but conversation history was not saved",
                elapsed_seconds=stage_timings["persistence"],
                detail="You can copy the answer and retry the question.",
                total_elapsed_ms=round(stage_timings["total"] * 1000),
            )
        yield _sse_event(
            "done",
            {
                "elapsed_ms": round(stage_timings["total"] * 1000),
                "conversation_persisted": conversation_persisted,
            },
        )
        return

    # RAG path — retrieve and stream
    retrieval_query = rewritten_query

    plan = retrieval_plan(processed, top_k)
    retrieval_k, final_top_k = plan.width, plan.final_k

    retrieval_description = settings.retrieval_mode.upper()
    if settings.retrieval_mode == "hybrid":
        retrieval_description = (
            f"Dense + BM25 ({settings.hybrid_fusion.upper()})"
        )
    yield _status_event(
        "retrieval",
        "running",
        "Searching the knowledge base…",
        detail=(
            f"{retrieval_description} · requesting up to "
            f"{retrieval_k} candidates"
        ),
        retrieval_mode=settings.retrieval_mode,
        fusion=(
            settings.hybrid_fusion
            if settings.retrieval_mode == "hybrid"
            else None
        ),
        requested_candidates=retrieval_k,
    )

    step3_start = time.perf_counter()
    logger.info(
        "[RAG][STREAM][STEP 3] 检索开始 (mode=%s, retrieval_k=%d, reranker=%s)",
        settings.retrieval_mode,
        retrieval_k,
        settings.reranker_type,
    )
    try:
        retrieved_results = await asyncio.to_thread(
            retrieve_relevant_documents,
            question=retrieval_query,
            top_k=retrieval_k,
        )
        retrieved_results = await asyncio.to_thread(_filter_for_answer, conversation_id, retrieved_results)
    except asyncio.CancelledError:
        logger.info(
            "SSE request cancelled during retrieval conversation=%s",
            conversation_id,
        )
        raise
    except Exception as exc:
        logger.exception("SSE retrieval failed conversation=%s", conversation_id)
        yield _stream_error("retrieval", conversation_id)
        yield _sse_event("done", {})
        return

    step3_elapsed = time.perf_counter() - step3_start
    stage_timings["retrieval"] = step3_elapsed
    logger.info("[RAG][STREAM][STEP 3] 一阶检索完成，命中 %d 条，耗时 %.3fs", len(retrieved_results), step3_elapsed)
    yield _status_event(
        "retrieval",
        "completed",
        "Knowledge-base search complete",
        elapsed_seconds=step3_elapsed,
        detail=f"{len(retrieved_results)} candidates retrieved",
        retrieved_candidates=len(retrieved_results),
    )

    # STEP 3.5 — Rerank
    rerank_elapsed = 0.0
    if plan.should_rerank(len(retrieved_results)):
        rerank_k = len(retrieved_results) if plan.recovery else final_top_k
        rerank_input_count = len(retrieved_results)
        yield _status_event(
            "rerank",
            "running",
            "Reranking retrieved evidence…",
            detail=(
                f"{settings.reranker_type} · {rerank_input_count} candidates"
                f" → top {rerank_k}"
            ),
            reranker=settings.reranker_type,
            input_candidates=rerank_input_count,
            target_candidates=rerank_k,
        )
        step35_start = time.perf_counter()
        logger.info("[RAG][STREAM][STEP 3.5] Rerank 开始")
        try:
            retrieved_results = await asyncio.to_thread(
                _rerank_results,
                retrieval_query,
                retrieved_results,
                rerank_k,
                bool(plan.recovery),
            )
            retrieved_results = list(retrieved_results)
        except asyncio.CancelledError:
            logger.info(
                "SSE request cancelled during rerank conversation=%s",
                conversation_id,
            )
            raise
        except Exception as exc:
            logger.exception("SSE rerank failed conversation=%s", conversation_id)
            yield _stream_error("rerank", conversation_id)
            yield _sse_event("done", {})
            return

        rerank_elapsed = time.perf_counter() - step35_start
        stage_timings["rerank"] = rerank_elapsed
        logger.info("[RAG][STREAM][STEP 3.5] Rerank 完成，保留 %d 条，耗时 %.3fs", len(retrieved_results), rerank_elapsed)
        yield _status_event(
            "rerank",
            "completed",
            "Evidence reranking complete",
            elapsed_seconds=rerank_elapsed,
            detail=f"Kept {len(retrieved_results)} highest-ranked chunks",
            output_candidates=len(retrieved_results),
        )
    elif plan.rerank:
        yield _status_event(
            "rerank",
            "skipped",
            "Reranking not needed",
            detail=(
                f"Only {len(retrieved_results)} candidates; target is "
                f"{final_top_k}"
            ),
        )

    yield _status_event(
        "context",
        "running",
        "Building the grounded answer context…",
        detail=f"Budgeting {min(final_top_k, len(retrieved_results))} retrieved chunks with chat memory",
    )
    generation_context_start = time.perf_counter()
    try:
        if plan.recovery:
            retrieved_results, recovery = await asyncio.to_thread(plan.finish, retrieved_results)
            yield _sse_event("recovery", recovery.model_dump())
        else:
            retrieved_results, _ = plan.finish(retrieved_results)
        documents = [document for document, _score in retrieved_results]
        context_plan = await asyncio.to_thread(
            prepare_generation_context,
            question=question,
            memory=memory,
            documents=documents,
        )
        stage_timings["generation_context"] = (
            time.perf_counter() - generation_context_start
        )
        retrieved_results = retrieved_results[
            :context_plan.included_document_count
        ]
        sources = _build_sources(retrieved_results)
        generation_context_elapsed = stage_timings["generation_context"]
        context_input_tokens = getattr(context_plan, "input_tokens", 0)
        dropped_documents = getattr(context_plan, "dropped_documents", 0)
        included_history_turns = getattr(context_plan, "included_history_turns", 0)
        dropped_history_turns = getattr(context_plan, "dropped_history_turns", 0)
        summary_tokens = getattr(context_plan, "summary_tokens", 0)
        included_pending_turns = getattr(
            context_plan,
            "included_pending_turns",
            0,
        )
        yield _status_event(
            "context",
            "completed",
            "Grounded context ready",
            elapsed_seconds=generation_context_elapsed,
            detail=(
                f"{context_plan.included_document_count} chunks · "
                f"{context_input_tokens} input tokens"
            ),
            included_documents=context_plan.included_document_count,
            input_tokens=context_input_tokens,
            dropped_documents=dropped_documents,
            included_history_turns=included_history_turns,
            included_pending_turns=included_pending_turns,
            dropped_history_turns=dropped_history_turns,
            summary_tokens=summary_tokens,
            summary_revision=getattr(context_plan, "summary_revision", 0),
        )
    except asyncio.CancelledError:
        logger.info(
            "SSE request cancelled during generation context conversation=%s",
            conversation_id,
        )
        raise
    except ContextWindowExceededError as exc:
        yield _stream_context_limit_error(exc, conversation_id)
        yield _sse_event("done", {})
        return
    except Exception as exc:
        logger.exception(
            "SSE generation context failed conversation=%s",
            conversation_id,
        )
        yield _stream_error("context", conversation_id)
        yield _sse_event("done", {})
        return

    yield _status_event(
        "generation",
        "running",
        "Generating the grounded answer…",
        detail=f"Using {len(sources)} selected evidence chunks",
        source_chunks=len(sources),
    )

    # Stream tokens from LLM
    full_answer = ""
    generation_start = time.perf_counter()
    try:
        async for token in generate_answer_stream(
            question=question,
            documents=context_plan.documents,
            history=context_plan.history,
            conversation_summary=context_plan.summary,
            pending_history=getattr(context_plan, "pending_history", []),
        ):
            full_answer += token
            yield _sse_event("token", token)
    except asyncio.CancelledError:
        logger.info(
            "SSE request cancelled during generation conversation=%s",
            conversation_id,
        )
        raise
    except Exception as exc:
        logger.exception(
            "LLM streaming failed mid-stream conversation=%s",
            conversation_id,
        )
        yield _stream_error("generation", conversation_id)
        yield _sse_event("done", {})
        return

    stage_timings["generation"] = time.perf_counter() - generation_start
    stage_timings["total"] = time.perf_counter() - total_start
    yield _status_event(
        "generation",
        "completed",
        "Answer generation complete",
        elapsed_seconds=stage_timings["generation"],
    )
    yield _status_event(
        "finalizing",
        "running",
        "Attaching sources and saving the conversation…",
    )
    persistence_start = time.perf_counter()
    conversation_persisted = await asyncio.to_thread(
        _persist_completed_exchange,
        conversation_id,
        question,
        full_answer,
        sources,
        routing,
        turn_id,
    )
    stage_timings["persistence"] = time.perf_counter() - persistence_start
    _schedule_query_trace(
        conversation_id=conversation_id,
        turn_id=turn_id,
        question=question,
        answer=full_answer,
        routing=routing,
        rewritten_query=retrieval_query,
        intent=intent,
        retrieved_results=retrieved_results,
        top_k=final_top_k,
        stage_timings=stage_timings,
    )

    # Only successfully completed answers produce sources, persistence, and a
    # normal terminal event. Failed/cancelled streams never save partial text.
    yield _sse_event("sources", [s.model_dump() for s in sources])
    stage_timings["total"] = time.perf_counter() - total_start
    if conversation_persisted:
        yield _status_event(
            "finalizing",
            "completed",
            "Response saved",
            elapsed_seconds=stage_timings["persistence"],
            detail=f"{len(sources)} source chunks attached",
            total_elapsed_ms=round(stage_timings["total"] * 1000),
            source_chunks=len(sources),
        )
    else:
        yield _status_event(
            "finalizing",
            "warning",
            "Answer ready, but conversation history was not saved",
            elapsed_seconds=stage_timings["persistence"],
            detail=f"{len(sources)} source chunks attached · copy the answer before retrying",
            total_elapsed_ms=round(stage_timings["total"] * 1000),
            source_chunks=len(sources),
        )
    yield _sse_event(
        "done",
        {
            "elapsed_ms": round(stage_timings["total"] * 1000),
            "conversation_persisted": conversation_persisted,
        },
    )
