"""仅为显式会话保存本地快照。重连、重入和历史不会再次调用模型。"""

from fastapi import APIRouter, Query, Request
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .access import Problem, User, require_access
from .context_window import RECENT, digest, encode, estimate, pack_history, shorten
from .database import connect
from .query_plan import Key, QueryScope, Question, outside_account
from .query_state import consume_choice, stale
from .retrieval import scope_fingerprint
from .versions import SHANGHAI, confirm_refs

router = APIRouter()

_MATCH = "user_id=%s AND space_id=%s AND conversation_id=%s"
_LIVE = """status='running' AND created_at>now()-
    CASE WHEN original->>'answer_style'='natural' THEN interval '620 seconds'
    ELSE interval '100 seconds' END"""


def _key(run):
    body = run.original
    return run.user, body.space_id, body.conversation_id


def _missing():
    return Problem(404, "not_found", "当前空间没有这条会话记录。")


def _choice_open(conn, row):
    choice = row["result"].get("clarification")
    return bool(
        choice
        and conn.execute(
            """SELECT 1 FROM query_choices
        WHERE id=%s AND user_id=%s AND space_id=%s AND revision=%s AND expires_at>now()""",
            (choice["id"], row["user_id"], row["space_id"], choice["revision"]),
        ).fetchone()
    )


def _latest(conn, key):
    return conn.execute(
        f"""SELECT * FROM conversation_turns
        WHERE {_MATCH} AND status='done' AND result->>'route'<>'quick'
        ORDER BY seq DESC LIMIT 1""",
        key,
    ).fetchone()


def _validate(conn, settings, row, cache=None):
    context = row["context"]
    if choice := context.get("choice_scope"):
        scope = QueryScope.model_validate(choice["scope"])
        if scope_fingerprint(conn, row["user_id"], row["space_id"], scope) != choice["fingerprint"]:
            raise stale()
    confirm_refs(
        conn,
        settings,
        row["user_id"],
        row["space_id"],
        context["refs"],
        row["result"].get("sources", ()),
        cache,
    )


def _entry(original, result):
    # 不把更早轮次的摘要嵌入本轮。只带原始提问、可定位标题和有限的已核验结论。
    entry = {"question": original["question"]}
    titles = list(dict.fromkeys(s["title"][:64] for s in result["sources"]))
    if titles:
        entry["titles"] = titles[:3]
    facts = [c["text"] for c in result["claims"] if c.get("source_ids") and len(c["text"]) <= 160]
    if facts:
        entry["answer"] = " ".join(facts[:2])
    return entry


def _recent(conn, settings, key):
    rows = conn.execute(
        f"""SELECT * FROM conversation_turns
        WHERE {_MATCH} AND status='done' AND result->>'route'<>'quick'
        ORDER BY seq DESC LIMIT %s""",
        (*key, RECENT),
    ).fetchall()
    window = []
    for item in rows:
        if (
            item["result"]["status"] in ("denied", "clarify")
            or item["original"].get("answer_style") != "natural"
        ):
            break
        try:
            _validate(conn, settings, item)
        except Problem as exc:
            if exc.code != "scope_changed":
                raise
            break
        window.append(item)
        if not item["context"].get("carry"):
            break
    return window[::-1]


def _packed(rows):
    entries = [
        r["context"]["summary"]
        if r["context"].get("compressed")
        else _entry(r["original"], r["result"])
        for r in rows
    ]
    items, count = pack_history(entries)
    compressed = sum(
        i < count or r["context"].get("compressed", False)
        for i, r in enumerate(rows)
        if i >= len(rows) - len(items)
    )
    return items, compressed


def _has_filters(scope):
    return bool(
        scope.clear
        or scope.version_refs
        or scope.document_ids
        or scope.batch_id
        or scope.kind
        or scope.project
        or scope.upload_from
        or scope.upload_to
        or scope.date_from
        or scope.date_to
        or scope.cloud_only
        or scope.uploaded_by_me
    )


def reserve(run):
    body = run.original
    if not body.conversation_id:
        return
    key = _key(run)
    rid = run.result["request_id"]
    payload = body.model_dump(mode="json")
    with connect(run.settings, row_factory=dict_row) as conn:
        require_access(conn, *key[:2])
        conn.execute(
            """INSERT INTO conversations(user_id,space_id,conversation_id)
            VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
            key,
        )
        conn.execute(f"SELECT 1 FROM conversations WHERE {_MATCH} FOR UPDATE", key)
        # API 进程被杀死时没有 finally，按在线请求的硬期限加余量释放占位。
        conn.execute(
            f"""UPDATE conversation_turns SET status='interrupted'
            WHERE {_MATCH} AND status='running' AND NOT ({_LIVE})""",
            key,
        )
        previous = conn.execute(
            """SELECT * FROM conversation_turns
            WHERE user_id=%s AND space_id=%s AND request_id=%s""",
            (*key[:2], rid),
        ).fetchone()
        if previous:
            if (
                dict({"answer_style": "extract"}, **previous["original"]) != payload
                or previous["conversation_id"] != body.conversation_id
            ):
                raise Problem(409, "request_conflict", "该请求编号已用于其他内容。")
            if previous["status"] != "done":
                raise Problem(
                    409, "request_pending", "请先恢复原请求。中断的请求请使用新编号。", True
                )
            _validate(conn, run.settings, previous)
            if previous["result"]["clarification"]:
                last = _latest(conn, key)
                if not last or last["seq"] != previous["seq"] or not _choice_open(conn, previous):
                    raise stale()
            run.replay = previous
            run.result = previous["result"]
            return
        if conn.execute(
            f"SELECT 1 FROM conversation_turns WHERE {_MATCH} AND {_LIVE}", key
        ).fetchone():
            raise Problem(409, "conversation_busy", "本会话仍有提问在处理，请稍后恢复。", True)
        if body.feedback or (
            not run.quick and not outside_account(body.question) and not _has_filters(body.scope)
        ):
            prior = _latest(conn, key)
            if prior:
                if prior["result"].get("clarification") and not _choice_open(conn, prior):
                    raise stale()
                _validate(conn, run.settings, prior)
                run.previous = prior
                if (
                    body.answer_style == "natural"
                    and not body.feedback
                    and body.allow_cloud
                    and run.chat_configured
                    and not prior["result"].get("clarification")
                ):
                    run.memory_rows = _recent(conn, run.settings, key)
                    run.recent, compressed = _packed(run.memory_rows)
                    run.window_stats.update(history_turns=len(run.recent), compressed=compressed)
                    # 约束另行继承，不能将窗口外的问题递归带回。
                    prior["context"]["topic"] = shorten(
                        run.recent[0]["question"] if run.recent else prior["original"]["question"],
                        192,
                    )
            if body.feedback:
                if (
                    not prior
                    or not _choice_open(conn, prior)
                    or prior["result"]["clarification"]["id"] != str(body.feedback.id)
                ):
                    raise stale()
                # 先按原请求核对反馈，再在图中恢复已裁定的查询范围。
                run.resume_body = Question.model_validate(prior["effective"])
        row = conn.execute(
            """INSERT INTO conversation_turns
            (user_id,space_id,conversation_id,request_id,trace_id,status,original)
            VALUES (%s,%s,%s,%s,%s,'running',%s)
            ON CONFLICT DO NOTHING RETURNING seq""",
            (*key, rid, run.trace_id, Jsonb(payload)),
        ).fetchone()
        if not row:
            raise Problem(409, "request_conflict", "该请求编号正在使用。")
        run.turn_seq = row["seq"]


def guard_turn(run):
    """推送或派发前复核使用过的会话内容及显式版本。"""
    # 无会话、无证据的阶段已有检索范围校验，无需再占用连接。
    if not (
        run.replay or run.previous or run.memory_rows or run.version_docs or run.inputs or run.quick
    ):
        return
    with connect(run.settings, row_factory=dict_row) as conn:
        require_access(conn, *_key(run)[:2])
        if run.replay or run.previous:
            _validate(conn, run.settings, run.replay or run.previous)
        for row in run.memory_rows:
            if not run.previous or row["seq"] != run.previous["seq"]:
                _validate(conn, run.settings, row)
        if not run.replay and (run.version_docs or run.inputs):
            confirm_refs(conn, run.settings, *_key(run)[:2], run.result["documents"], run.inputs)


def _refs(run):
    references = {}
    if run.inherited and run.previous and not run.previous["result"].get("clarification"):
        for ref in run.previous["context"]["refs"]:
            references[ref["build_id"]] = ref
    for doc in run.result["documents"]:
        references[doc["build_id"]] = {
            k: doc[k]
            for k in ("document_id", "version_id", "build_id", "historical", "active_build_id")
            if k in doc
        }
    return list(references.values())


def finish(run):
    if not run.turn_seq:
        return
    run.guard()
    key = _key(run)
    refs = _refs(run)
    scope = QueryScope.model_validate(run.result["scope"])
    focus = run.topic or run.body.question
    context = {
        "refs": refs,
        "choice_scope": run.choice_scope,
        "topic": focus,
        "scope": scope.model_dump(mode="json", exclude={"clear"}),
    }
    if (
        run.original.answer_style == "natural"
        and not run.quick
        and run.result["status"] not in ("denied", "clarify")
    ):
        context.update(
            summary=digest(_entry(run.original.model_dump(), run.result)), carry=run.inherited
        )
    with connect(run.settings, row_factory=dict_row) as conn:
        require_access(conn, *key[:2])
        confirm_refs(conn, run.settings, *key[:2], refs, run.result["sources"])
        run.check_cancel()
        consume_choice(conn, run)
        saved = conn.execute(
            """UPDATE conversation_turns SET status='done',effective=%s,
            context=%s,result=%s WHERE seq=%s AND status='running' AND trace_id=%s""",
            (
                Jsonb(run.body.model_dump(mode="json")),
                Jsonb(context),
                Jsonb(run.result),
                run.turn_seq,
                run.trace_id,
            ),
        )
        if not saved.rowcount:
            raise stale()
        conn.execute(f"UPDATE conversations SET updated_at=clock_timestamp() WHERE {_MATCH}", key)
    run.turn_seq = None


def interrupt_turn(run):
    if run.turn_seq:
        with connect(run.settings) as conn:
            conn.execute(
                """UPDATE conversation_turns SET status='interrupted'
                WHERE seq=%s AND status='running' AND trace_id=%s""",
                (run.turn_seq, run.trace_id),
            )
        run.turn_seq = None


def _public(conn, settings, row, latest, cache):
    status = row["status"]
    result = row["result"]
    original = row["original"]
    if status == "done":
        try:
            _validate(conn, settings, row, cache)
        except Problem as exc:
            if exc.code != "scope_changed":
                raise
            status = "scope_changed"
        else:
            if result.get("clarification") and (
                row["seq"] != latest or not _choice_open(conn, row)
            ):
                result = dict(
                    result, clarification=None, message="这轮选择已处理或已过期，请查看后续提问。"
                )
    elif status == "running" and not row["live"]:
        status = "interrupted"
    item = {k: row[k] for k in ("conversation_id", "request_id", "created_at", "seq")}
    item.update(status=status, result=result if status == "done" else None)
    if status in ("scope_changed", "interrupted", "running"):
        item.update(
            question="",
            scope={},
            model_id=None,
            allow_cloud=False,
            rerank_mode="off",
            review_mode="basic",
        )
    else:
        item.update(
            {
                k: original[k]
                for k in (
                    "question",
                    "scope",
                    "model_id",
                    "allow_cloud",
                    "rerank_mode",
                    "review_mode",
                )
            }
        )
    if status == "done":
        item["answer_style"] = original.get("answer_style", "extract")
    return item


@router.get("/conversations")
def list_conversations(
    request: Request,
    user: User,
    space_id: Key,
    limit: int = Query(40, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    with connect(request.app.state.settings, row_factory=dict_row) as conn:
        require_access(conn, user, space_id)
        rows = conn.execute(
            """SELECT c.conversation_id,c.updated_at,count(t.seq) AS turn_count,
            min(t.created_at) AS started FROM conversations c JOIN conversation_turns t
            USING(user_id,space_id,conversation_id) WHERE c.user_id=%s AND c.space_id=%s
            GROUP BY c.conversation_id,c.updated_at ORDER BY c.updated_at DESC,c.conversation_id
            LIMIT %s OFFSET %s""",
            (user, space_id, limit, offset),
        ).fetchall()
        # 列表只用开始时间及短编号命名，避免在批量列表泄露任何历史范围的题面。
        for row in rows:
            stamp = row.pop("started").astimezone(SHANGHAI)
            row["title"] = f"{stamp:%m-%d %H:%M} · {row['conversation_id'][:6]}"
        return {"items": rows}


def _load(settings, key, *, rid=None, limit=40, before=None):
    with connect(settings, row_factory=dict_row) as conn:
        require_access(conn, *key[:2])
        latest = _latest(conn, key)
        where = " AND request_id=%s" if rid else (" AND seq<%s" if before else "")
        params = (*key, rid or before, limit + 1) if where else (*key, limit + 1)
        rows = conn.execute(
            f"""SELECT *,({_LIVE}) AS live FROM conversation_turns
            WHERE {_MATCH}{where} ORDER BY seq DESC LIMIT %s""",
            params,
        ).fetchall()
        if not rows:
            raise _missing()
        cache = {}
        turns = [
            _public(conn, settings, row, latest["seq"] if latest else None, cache)
            for row in reversed(rows[:limit])
        ]
        return {"conversation_id": key[2], "turns": turns, "has_more": len(rows) > limit}


def _window_view(request, user, space_id, conversation_id, request_id=None):
    settings = request.app.state.settings
    key = user, space_id, conversation_id
    with connect(settings, row_factory=dict_row) as conn:
        require_access(conn, user, space_id)
        lock = "FOR UPDATE" if request_id else "FOR SHARE"
        if not conn.execute(f"SELECT 1 FROM conversations WHERE {_MATCH} {lock}", key).fetchone():
            raise _missing()
        rows = _recent(conn, settings, key)
        if request_id:
            if not rows or rows[-1]["request_id"] != request_id:
                raise stale()
            if conn.execute(
                f"SELECT 1 FROM conversation_turns WHERE {_MATCH} AND {_LIVE}", key
            ).fetchone():
                raise Problem(409, "conversation_busy", "请等本轮完成后再压缩。")
            for row in rows:
                context = row["context"]
                context.update(
                    summary=digest(_entry(row["original"], row["result"])), compressed=True
                )
                conn.execute(
                    f"UPDATE conversation_turns SET context=%s WHERE {_MATCH} AND seq=%s",
                    (Jsonb(context), *key, row["seq"]),
                )
        items, compressed = _packed(rows)
        return {
            "items": items,
            "compressed": compressed,
            "turn_limit": RECENT,
            "tokens": estimate(encode(items)) if items else 0,
            "request_id": rows[-1]["request_id"] if rows else None,
        }


@router.get("/conversations/{conversation_id}/context")
def view_window(request: Request, user: User, space_id: Key, conversation_id: Key):
    return _window_view(request, user, space_id, conversation_id)


@router.post("/conversations/{conversation_id}/context/compress")
def compress_window(
    request: Request, user: User, space_id: Key, conversation_id: Key, request_id: Key
):
    return _window_view(request, user, space_id, conversation_id, request_id)


@router.get("/conversations/{conversation_id}")
def load_conversation(
    request: Request,
    user: User,
    space_id: Key,
    conversation_id: Key,
    limit: int = Query(40, ge=1, le=100),
    before: int | None = Query(None, gt=0),
):
    return _load(
        request.app.state.settings, (user, space_id, conversation_id), limit=limit, before=before
    )


@router.get("/query/requests/{request_id}")
def load_request(
    request: Request, user: User, space_id: Key, conversation_id: Key, request_id: Key
):
    return _load(request.app.state.settings, (user, space_id, conversation_id), rid=request_id)[
        "turns"
    ][0]
