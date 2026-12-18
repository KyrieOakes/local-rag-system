"""本机图检查点、澄清绑定和模型预算。运行时凭证、问题和证据都不进入图状态。"""

import json
from contextlib import contextmanager
from hashlib import sha256
from time import monotonic, sleep
from uuid import uuid4

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langsmith import tracing_context
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .access import Problem, require_access
from .chat import ChatError
from .database import connect, connection_options
from .judge import EVIDENCE, INTENT, VERIFY, WRITE


def stale():
    return Problem(409, "scope_changed", "选择已失效或资料已变更，请刷新并重新提问。", True)


def _binding(run):
    body, model_id = run.binding_body, run.model_id
    # 反馈需要重复原问题。只存其摘要，用户改问题、范围、模型、会话或外发选择时拒绝复用。
    payload = body.model_dump(mode="json", exclude={"feedback", "request_id"})
    payload["model_id"] = model_id
    if body.answer_style == "extract":
        payload.pop("answer_style")
    if body.allow_cloud:
        # 编号相同也可能切换模型、服务端点、提示或执行分支。只保存配置摘要。
        payload["planner_mode"] = run.app.planner_mode
        try:
            ops = (
                (INTENT, EVIDENCE, WRITE, VERIFY)
                if body.answer_style == "natural"
                else (INTENT, EVIDENCE)
            )
            payload["judge_profiles"] = [run.app.chat.profile(model_id, op) for op in ops]
        except ChatError:
            payload["judge_profiles"] = None
    return sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def open_thread(run):
    settings, user, body = run.settings, run.user, run.body
    with connect(settings, row_factory=dict_row) as conn:
        require_access(conn, user, body.space_id)
        if not body.feedback:
            return uuid4()
        fb = body.feedback
        row = conn.execute(
            """
          SELECT thread_id FROM query_choices
          WHERE id=%s AND revision=%s AND user_id=%s AND space_id=%s AND binding=%s
            AND expires_at>now() AND %s=ANY(option_ids) FOR UPDATE
        """,
            (fb.id, fb.revision, user, body.space_id, _binding(run), fb.option_id),
        ).fetchone()
        if not row:
            raise stale()
        if run.turn_seq:
            # 同会话已有唯一在途回合。新图只恢复旧的控制状态，旧选项在写入结果时才消费。
            run.source_thread_id = row["thread_id"]
            return uuid4()
        conn.execute("DELETE FROM query_choices WHERE id=%s", (fb.id,))
        return row["thread_id"]


def consume_choice(conn, run):
    if not run.source_thread_id:
        return
    consumed = conn.execute(
        """DELETE FROM query_choices
        WHERE id=%s AND thread_id=%s AND user_id=%s AND space_id=%s""",
        (run.body.feedback.id, run.source_thread_id, run.user, run.body.space_id),
    )
    if not consumed.rowcount:
        raise stale()
    _delete_threads(conn, [str(run.source_thread_id)])


def _delete_threads(conn, ids):
    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
        conn.execute(f"DELETE FROM {table} WHERE thread_id=ANY(%s::text[])", (ids,))


def save_choice(run):
    choice = run.result["clarification"]
    with connect(run.settings, row_factory=dict_row) as conn:
        require_access(conn, run.user, run.body.space_id)
        conn.execute(
            """
            INSERT INTO query_choices(id,thread_id,user_id,space_id,revision,binding,option_ids)
            VALUES(%s,%s,%s,%s,%s,%s,%s)
        """,
            (
                choice["id"],
                run.thread_id,
                run.user,
                run.body.space_id,
                choice["revision"],
                _binding(run),
                [x["id"] for x in choice["options"]],
            ),
        )


def expire_choices(conn):
    expired = conn.execute("""
        DELETE FROM query_choices WHERE expires_at<=now() RETURNING thread_id::text
    """).fetchall()
    if expired:
        _delete_threads(conn, [row["thread_id"] for row in expired])


@contextmanager
def local_saver(settings):
    # 本机短生命周期的池，网络调用无未提交事务。清理线程的工作在退出前完成。
    options = connection_options(settings)
    options.update(autocommit=True, row_factory=dict_row, prepare_threshold=0)
    with (
        tracing_context(enabled=False, parent=False),
        ConnectionPool(
            kwargs=options, min_size=0, max_size=1, num_workers=1, timeout=5, open=False
        ) as pool,
    ):
        yield PostgresSaver(pool, serde=JsonPlusSerializer(allowed_msgpack_modules=[]))


@contextmanager
def model_slot(settings, background, cancelled):
    """跨 API、Worker 的并发上限。外部 I/O 期间释放事务与连接。"""
    lease = uuid4()
    deadline = monotonic() + 4
    while True:
        if cancelled():
            raise ChatError("cancelled")
        with connect(settings) as conn:
            slot = conn.execute(
                """
              UPDATE chat_slots SET lease=%s,expires_at=now()+interval '120 seconds'
              WHERE slot=(SELECT slot FROM chat_slots
                 WHERE slot >= %s AND (lease IS NULL OR expires_at<=now())
                 ORDER BY slot FOR UPDATE SKIP LOCKED LIMIT 1)
              RETURNING slot
            """,
                (lease, 2 if background else 1),
            ).fetchone()
        if slot:
            break
        if monotonic() >= deadline:
            raise ChatError("chat_busy")
        sleep(0.1)
    try:
        yield
    finally:
        with connect(settings) as conn:
            conn.execute(
                "UPDATE chat_slots SET lease=NULL,expires_at=NULL WHERE lease=%s", (lease,)
            )


def record_steps(run):
    if not run.steps:
        return
    with connect(run.settings) as conn, conn.cursor() as cur:
        cur.executemany(
            """
          INSERT INTO query_steps(trace_id,seq,user_id,space_id,run_id,stage,item_count,elapsed_ms)
          VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
        """,
            [
                (run.trace_id, i, run.user, run.body.space_id, run.settings.run_id, *row)
                for i, row in enumerate(run.steps, 1)
            ],
        )
