"""JSON 和 POST SSE 共用一个图。流式只传递白名单事件，断开即通知生产者。"""

import asyncio
import json
import logging
import threading
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import UTC, datetime

import psycopg
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from .access import Problem, User, require_access
from .conversations import finish, guard_turn, interrupt_turn, reserve
from .database import connect
from .followup import prepare, resume
from .query_graph import execute
from .query_plan import Key, Question
from .query_service import QueryRun

router = APIRouter()
LOG = logging.getLogger(__name__)


def _start(state, user, body):
    run = QueryRun(state, user, body)
    reserve(run)
    try:
        run.extra_guard = lambda: guard_turn(run)
        if body.feedback and not run.replay:
            resume(run)
        return run
    except Exception:
        interrupt_turn(run)
        raise


def _complete(run):
    if run.replay:
        run.guard()
        return run.result
    prepare(run)
    result = execute(run)
    if run.body.answer_style == "natural" and not run.quick:
        result["window"] = run.window_stats
    finish(run)
    return result


@router.post("/query")
def ask(request: Request, body: Question, user: User):
    run = _start(request.app.state, user, body)
    try:
        result = _complete(run)
        run.guard()
        return result
    finally:
        interrupt_turn(run)


def _error(exc):
    if isinstance(exc, Problem):
        return {"message": exc.message, "code": exc.code, "retryable": exc.retryable}
    if isinstance(exc, psycopg.Error):
        return {
            "message": "资料库暂不可用，请稍后重试。",
            "code": "database_error",
            "retryable": True,
        }
    LOG.error("问答未能完成，异常类型 %s", type(exc).__name__)
    return {
        "message": "问答暂时不可用，仍可在资料库中查阅原件。",
        "code": "unavailable",
        "retryable": True,
    }


async def stream(run, progress_only):
    # 只有显式转后台的请求可以在 SSE 断开后继续。任务由本机 API 进程持有。
    disconnected = threading.Event()
    cancelled = threading.Event()
    run.cancelled = cancelled.is_set
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue(maxsize=1)
    seq = 0

    def detached():
        return run.detached and disconnected.is_set()

    def deliver(event, payload):
        if detached():
            return
        if progress_only and event in ("claim", "source", "clarification"):
            return
        run.check_cancel()
        # 发送确认形成背压。慢客户端不会在服务器堆积过期证据。
        sent = threading.Event()
        future = asyncio.run_coroutine_threadsafe(queue.put((event, payload, sent)), loop)
        try:
            while not detached():
                try:
                    future.result(0.25)
                    break
                except FutureTimeout:
                    run.check_cancel()
            while not detached() and not sent.wait(0.25):
                run.check_cancel()
        finally:
            if not future.done():
                future.cancel()

    run.public_send = deliver

    def produce():
        try:
            deliver("accepted", {"message": "已收到问题"})
            result = _complete(run)
            deliver("done", {"result": result})
        except Exception as exc:  # noqa: BLE001 每个流必须有安全终态，禁止把异常报文发给前端
            if not cancelled.is_set() and not detached():
                try:
                    deliver("error", _error(exc))
                except Problem:
                    # 查询已超时且无法再使用正常的截止时间，允许传递最后一个错误。
                    if not cancelled.is_set() and not disconnected.is_set():
                        asyncio.run_coroutine_threadsafe(
                            queue.put(("error", _error(exc), threading.Event())), loop
                        )

        finally:
            interrupt_turn(run)

    task = asyncio.create_task(asyncio.to_thread(produce))
    if run.turn_seq and run.original.answer_style == "natural":
        key = (
            run.user,
            run.original.space_id,
            run.original.conversation_id,
            run.result["request_id"],
        )
        run.app.live_queries[key] = run, cancelled, task
        task.add_done_callback(lambda _: run.app.live_queries.pop(key, None))
    try:
        while True:
            try:
                event, payload, sent = await asyncio.wait_for(queue.get(), timeout=5)
            except TimeoutError:
                if task.done():
                    return
                yield ": heartbeat\n\n"
                continue
            try:
                if event not in ("accepted", "error"):
                    try:
                        await run_in_threadpool(run.guard)
                    except (Problem, psycopg.Error) as exc:
                        cancelled.set()
                        event, payload = "error", _error(exc)
                seq += 1
                data = dict(
                    request_id=run.result["request_id"],
                    seq=seq,
                    timestamp=datetime.now(UTC).isoformat(),
                    **payload,
                )
                yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            finally:
                sent.set()
            if event in ("done", "error"):
                break
    finally:
        if not run.detached:
            cancelled.set()
        disconnected.set()


@router.post("/query/requests/{request_id}/{action}")
async def control_query(
    request: Request, request_id: Key, action: str, space_id: Key, conversation_id: Key, user: User
):
    app = request.app.state

    def check():
        with connect(app.settings) as conn:
            require_access(conn, user, space_id)

    await run_in_threadpool(check)
    current = app.live_queries.get((user, space_id, conversation_id, request_id))
    if not current or action not in ("background", "cancel"):
        raise Problem(404, "not_running", "请求已结束，请从历史会话查看结果。")
    run, cancelled, _ = current
    if action == "cancel":
        cancelled.set()
    elif run.turn_seq and not cancelled.is_set():
        run.detached = True
    else:
        raise Problem(409, "finished", "请求已结束，请从历史会话查看结果。")
    return {"request_id": request_id, "action": action}


@router.post("/query/stream")
async def ask_stream(request: Request, body: Question, user: User):
    run = await run_in_threadpool(_start, request.app.state, user, body)
    progress_only = run.settings.schema != "app" and request.headers.get("x-e4-mode") == "progress"
    return StreamingResponse(
        stream(run, progress_only),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
