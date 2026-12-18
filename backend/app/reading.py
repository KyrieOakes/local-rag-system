"""先锁定上传清单，再按就绪顺序分派工作，按原清单顺序返回已核验的引用。"""

import asyncio
import json
import logging
import re
import time
from collections import Counter
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StrictBool

from .access import Problem, User, require_access
from .chat import PROMPT_VERSION, ChatError, load_chat
from .database import connect
from .index_checks import InvalidBuild, location, verified_source
from .models import load_embedding
from .query_evidence import checked_claim, conflict_sources
from .query_graph import execute
from .query_plan import Key, ModelId, Question
from .query_service import QueryRun, empty_result
from .search_scope import SearchScope

router = APIRouter()
LOG = logging.getLogger(__name__)
SUMMARY_QUESTION = "请总结这份资料，保留进展、待办、风险和原有的时间及条件。"
_TERMINAL = {"scope_changed", "cancelled", "failed", "completed"}
_UNCERTAIN = "上次生成已登记但未保存结果，请核对用量。未自动重发。"
_POLL_SECONDS = 1.0
_HEARTBEAT_SECONDS = 10.0
_LINE_BREAK = re.compile(r"\r\n?|\n")


class ReadingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    space_id: Key
    batch_id: UUID
    model_id: ModelId | None = None
    allow_cloud: StrictBool = True
    ready_only: StrictBool = False


class RetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: PositiveInt
    positions: list[PositiveInt] | None = Field(default=None, min_length=1, max_length=100)


def _db(settings):
    return connect(settings, row_factory=dict_row)


def _profile(chat, model_id, allow):
    if not allow:
        return "local-extract-v1"
    try:
        return chat.profile(model_id, "summary")
    except ChatError:
        return f"{PROMPT_VERSION}-unconfigured"


def _task(conn, user, key):
    row = conn.execute(
        "SELECT * FROM reading_tasks WHERE id=%s AND user_id=%s FOR UPDATE", (key, user)
    ).fetchone()
    if not row:
        raise Problem(404, "not_found", "阅读任务不可用。")
    require_access(conn, user, row["space_id"])
    return row


def _items(conn, task):
    return conn.execute(
        """
        SELECT i.*,u.relative_path AS filename,u.status AS upload,u.message AS detail,
               u.document_id AS target,u.version_id AS version,b.id AS build,b.status AS published,
               d.active_version_id AS active,d.active_build_id AS active_build,
               v.storage_key,v.size_bytes,v.content_hash,v.media_type,p.payload,p.digest,
               CASE WHEN b.processing_mode='cloud' AND latest.processing_mode='cloud'
                    THEN 'cloud' ELSE 'local' END AS current_mode
        FROM reading_items i JOIN upload_items u ON u.batch_id=%s AND u.position=i.position
        LEFT JOIN documents d ON d.id=u.document_id AND d.space_id=%s
        LEFT JOIN document_versions v ON v.document_id=d.id AND v.id=u.version_id
        LEFT JOIN index_builds b ON b.document_id=d.id AND b.version_id=v.id AND b.profile=v.index_profile
        LEFT JOIN index_builds latest ON latest.document_id=d.id AND latest.version_id=d.latest_received_version_id
        LEFT JOIN parsed_documents p ON p.build_id=b.id
        WHERE i.task_id=%s ORDER BY i.position
    """,
        (task["batch_id"], task["space_id"], task["id"]),
    ).fetchall()


def _ready(row):
    return (
        row["published"] == "ready"
        and row["active"] == row["version"]
        and row["active_build"] == row["build"]
    )


def _changed(row):
    return row["build_id"] and (
        not _ready(row)
        or row["build_id"] != row["build"]
        or row["mode"] != row["current_mode"]
        or row["document_id"] != row["target"]
        or row["version_id"] != row["version"]
    )


def _set_task(conn, task, status, *, changed=False):
    if status != task["status"] or changed:
        task.update(
            conn.execute(
                """UPDATE reading_tasks SET status=%s,updated_at=clock_timestamp(),
                      revision=revision+1,retry_round=%s WHERE id=%s
               RETURNING status,revision,updated_at""",
                (status, task["retry_round"], task["id"]),
            ).fetchone()
        )


def _set_item(conn, row, status, message, *, retryable=False):
    row.update(status=status, message=message, retryable=retryable)
    conn.execute(
        """UPDATE reading_items SET status=%(status)s,message=%(message)s,
                  retryable=%(retryable)s,retry_round=%(retry_round)s
           WHERE task_id=%(task_id)s AND position=%(position)s""",
        row,
    )


def _invalidate(conn, task):
    _set_task(conn, task, "scope_changed")
    conn.execute("UPDATE reading_items SET outcome=NULL WHERE task_id=%s", (task["id"],))
    conn.execute("UPDATE reading_tasks SET lease=NULL,lease_until=NULL WHERE id=%s", (task["id"],))


def _refresh(conn, task, rows, *, initial=False):
    if any(_changed(row) for row in rows):
        _invalidate(conn, task)
        return
    if task["status"] in _TERMINAL:
        return
    old = [r["status"] for r in rows]
    next_round = task["retry_round"] + 1
    seen = set()
    for row in rows:
        if row["status"] in ("skipped", "cancelled"):
            continue
        if _ready(row):
            if row["build"] in seen and not row["build_id"]:
                _set_item(conn, row, "skipped", "本批相同资料已去重。")
            elif row["status"] == "failed" and not row["build_id"]:
                # 只让重新入库成功的项归队，不自动重放已发生过的生成请求。
                row["retry_round"] = task["retry_round"] = next_round
                _set_item(conn, row, "pending", "重新入库完成，等待读取。")
            seen.add(row["build"])
            continue
        if row["status"] != "pending":
            continue
        if initial and task["ready_only"]:
            _set_item(conn, row, "skipped", "仅总结创建时已就绪的资料。")
        elif row["upload"] in ("failed", "skipped"):
            _set_item(conn, row, row["upload"], row["detail"] or "资料未成功上传。")
        elif row["published"] in ("failed", "needs_review", "rolled_back", "superseded", "ready"):
            _set_item(conn, row, "failed", "原件待复核或此版本已不可用。")
    counts = Counter(row["status"] for row in rows)
    if counts["pending"]:
        status = "running" if counts["read"] or task["lease"] else "queued"
    elif counts["failed"] or any((r["outcome"] or {}).get("status") == "partial" for r in rows):
        status = "partial"
    else:
        status = "completed"
    _set_task(conn, task, status, changed=old != [r["status"] for r in rows])


def _verified(settings, row, record=None):
    """回放与复用都对照本批目标、发布构建、原件摘要、原文位置和结论绑定。"""
    record = record if record is not None else row
    part = record["outcome"]
    if not _ready(row) or not part:
        return False
    doc = str(row["target"])
    binding = {
        "document_id": doc,
        "version_id": str(row["version"]),
        "build_id": str(row["build"]),
    }
    try:
        if (
            part["operation"] != "summary"
            or part["trace_id"] != str(record["trace_id"])
            or part["scope"]["document_ids"] != [doc]
            or part["matched_ids"] != [doc]
            or part["read_ids"] != [doc]
            or len(part["documents"]) != 1
        ):
            return False
        text, anchors = verified_source(settings, row, row["build"])
        for item in [*part["documents"], *part["sources"]]:
            if any(item[key] != value for key, value in binding.items()):
                return False
        sources = {}
        cursor, line = 0, 1
        for source in part["sources"]:
            loc = source["locator"]
            start, end = loc["start_char"], loc["end_char"]
            if source["id"] in sources or not cursor <= start < end <= len(text):
                return False
            line += sum(1 for _ in _LINE_BREAK.finditer(text, cursor, start))
            if text[start:end] != source["quote"] or loc["start_line"] != line:
                return False
            line += sum(1 for _ in _LINE_BREAK.finditer(text, start, end))
            if loc["end_line"] != line:
                return False
            if anchors:
                info = location(anchors, start, end)
                binding = {
                    k: v
                    for k, v in loc.items()
                    if k not in {"start_char", "end_char", "start_line", "end_line"}
                }
                if (
                    info["locator"] != binding
                    or info["source"] != source.get("source")
                    or info["confidence"] != source.get("confidence")
                ):
                    return False
            cursor = end
            sources[source["id"]] = source
        return all(checked_claim(claim, sources) is not None for claim in part["claims"])
    except (InvalidBuild, UnicodeError, KeyError, TypeError):
        return False


def _merge(settings, task, rows):
    bid = str(task["batch_id"])
    result = empty_result(
        str(task["id"]), task["model_id"], SearchScope(batch_id=task["batch_id"]), "summary"
    )
    status = task["status"]
    snapshot = {
        "task_id": str(task["id"]),
        "batch_id": bid,
        "revision": task["revision"],
        "retryable_count": 0,
        "status": status,
        "result": result,
        "items": [],
    }
    if status == "scope_changed":
        result.update(status=status, message="资料版本或授权范围已改变，请重新选择。")
        return snapshot
    counts = result["coverage"]
    counts["matched"] = len(rows)
    supported = set()
    hidden = 0
    for row in rows:
        item = {k: row[k] for k in ("position", "filename", "status", "message")}
        if item["status"] == "read" and not _verified(settings, row):
            # 只改变本次可见快照。原件恢复且摘要一致时可重新核验，无需再次请求模型。
            item.update(status="failed", message="原件或引用暂时无法核验，恢复后请刷新。")
            hidden += 1
        if item["status"] == "failed" and row["target"] and row["version"] and row["build"]:
            item.update(document_id=str(row["target"]), version_id=str(row["version"]))
            if row["published"] == "needs_review":
                item.update(needs_review=True, message="原件待复核，未计入已读。")
        item["retryable"] = bool(row["retryable"] and status == "partial")
        snapshot["retryable_count"] += int(item["retryable"])
        item["added"] = bool(
            item["status"] == "read"
            and row["retry_round"]
            and row["retry_round"] == task["retry_round"]
        )
        if row["trace_id"] and row["status"] != "pending":
            item["trace_id"] = str(row["trace_id"])
        snapshot["items"].append(item)
        counts["skipped" if item["status"] == "cancelled" else item["status"]] += 1
        if row["document_id"]:
            result["matched_ids"].append(str(row["document_id"]))
        if item["status"] != "read":
            continue
        part = row["outcome"]
        result["documents"].extend(part["documents"])
        result["read_ids"].extend(part["read_ids"])
        remap = {}
        for source in part["sources"]:
            ref = f"p{row['position']}-{source['id']}"
            remap[source["id"]] = ref
            result["sources"].append({**source, "id": ref})
        for claim in part["claims"]:
            supported.add(row["target"])
            result["claims"].append(
                {
                    "id": f"p{row['position']}-{claim['id']}",
                    "text": claim["text"],
                    "source_ids": [remap[k] for k in claim["source_ids"]],
                }
            )
        result["warnings"].extend(part["warnings"])
    counts["supported"] = len(supported)
    if hidden:
        result["warnings"].append(f"有 {hidden} 份资料暂时无法核验，已隐藏对应结论与引用。")
        if status == "completed":
            snapshot["status"] = status = "partial"
    if conflict_sources(result["sources"]):
        result["warnings"].append(
            "本批资料中的排期有分歧，已保留各自说法和原文，尚不能确定最终安排。"
        )
    if counts["skipped"]:
        result["warnings"].append(f"有 {counts['skipped']} 项已跳过或取消。")
    added = [str(i["position"]) for i in snapshot["items"] if i["added"]]
    if added:
        result["warnings"].append(f"本次恢复新增已读清单第 {'、'.join(added)} 项。")
    if status == "cancelled":
        result["status"] = "cancelled"
    elif status != "completed":
        result["status"] = "partial" if status != "failed" else "unavailable"
    elif not counts["supported"]:
        result["status"] = "no_evidence"
    result["warnings"] = list(dict.fromkeys(result["warnings"]))
    result["message"] = (
        f"本批 {len(rows)} 份，已读 {counts['read']} 份，待处理 {counts['pending']} 份，"
        f"失败 {counts['failed']} 份。"
    )
    return snapshot


def _view(conn, settings, task, rows):
    current = _merge(settings, task, rows)
    if task["status"] != "scope_changed":
        # 只保存不可见项的位置。活动订阅须推进游标，终态重连始终获得完整 done。
        hidden = [
            r["position"]
            for r, shown in zip(rows, current["items"], strict=True)
            if r["status"] == "read" and shown["status"] == "failed"
        ]
        if hidden != task["hidden_positions"]:
            current["revision"] = conn.execute(
                """UPDATE reading_tasks SET hidden_positions=%s,
                   revision=revision+CASE WHEN status IN ('running','queued') THEN 1 ELSE 0 END
                   WHERE id=%s RETURNING revision""",
                (hidden, task["id"]),
            ).fetchone()["revision"]
    return current


@router.post("/reading-tasks", status_code=202)
def create_task(request: Request, user: User, body: ReadingRequest):
    app = request.app.state
    model_id = body.model_id or app.chat.registry["default_id"]
    with _db(app.settings) as conn:
        require_access(conn, user, body.space_id)
        batch = conn.execute(
            """
            SELECT 1 FROM upload_batches
            WHERE id=%s AND user_id=%s AND space_id=%s FOR SHARE
        """,
            (body.batch_id, user, body.space_id),
        ).fetchone()
        if not batch:
            raise Problem(404, "not_found", "本次上传批次不可用。")
        allow = body.allow_cloud
        key = uuid4()
        task = conn.execute(
            """
            INSERT INTO reading_tasks(id,user_id,space_id,batch_id,model_id,profile,allow_cloud,ready_only)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(user_id,space_id,batch_id,model_id,profile,allow_cloud,ready_only)
            DO UPDATE SET id=reading_tasks.id RETURNING *
        """,
            (
                key,
                user,
                body.space_id,
                body.batch_id,
                model_id,
                _profile(app.chat, model_id, allow),
                allow,
                body.ready_only,
            ),
        ).fetchone()
        if task["id"] == key:
            conn.execute(
                """
                INSERT INTO reading_items(task_id,position)
                SELECT %s,position FROM upload_items WHERE batch_id=%s
            """,
                (key, body.batch_id),
            )
        rows = _items(conn, task)
        _refresh(conn, task, rows, initial=task["id"] == key)
        return _view(conn, app.settings, task, rows)


def snapshot(settings, user, task_id, *, cancel=False, cursor=0, heartbeat=True):
    with _db(settings) as conn:
        if not heartbeat:
            # 轮询只读任务游标与当前权限。进度变化、首次连接或心跳时才读取和复核原件。
            latest = conn.execute(
                """SELECT t.revision FROM reading_tasks t JOIN memberships m
                   ON m.space_id=t.space_id AND m.user_id=t.user_id AND m.enabled
                   WHERE t.id=%s AND t.user_id=%s""",
                (task_id, user),
            ).fetchone()
            if not latest:
                raise Problem(403, "forbidden", "无法继续访问任务。")
            if latest["revision"] == cursor:
                return None
        task = _task(conn, user, task_id)
        if cursor > task["revision"]:
            raise Problem(409, "reading_cursor", "任务游标无效，请重新载入。")
        rows = _items(conn, task)
        _refresh(conn, task, rows)
        if (
            cancel
            and task["status"] not in _TERMINAL
            and any(r["status"] == "pending" for r in rows)
        ):
            for row in rows:
                if row["status"] == "pending":
                    _set_item(conn, row, "cancelled", "已取消。")
            _set_task(conn, task, "cancelled")
            conn.execute(
                "UPDATE reading_tasks SET lease=NULL,lease_until=NULL WHERE id=%s", (task_id,)
            )
        return _view(conn, settings, task, rows)


@router.get("/reading-tasks")
def list_tasks(
    request: Request,
    user: User,
    space_id: Key,
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0, le=1_000_000),
):
    """列表只列用户自己在本空间的计数。重进单项时另行核验原件，列表不返回正文。"""
    with _db(request.app.state.settings) as conn:
        require_access(conn, user, space_id)
        page = conn.execute(
            """
            WITH own AS (
                SELECT id AS task_id,batch_id,model_id,allow_cloud,ready_only,
                       CASE WHEN status='completed' AND cardinality(hidden_positions)>0
                            THEN 'partial' ELSE status END AS status,
                       updated_at,revision,hidden_positions FROM reading_tasks
                WHERE user_id=%s AND space_id=%s
            ), page AS (
                SELECT * FROM own ORDER BY updated_at DESC,task_id LIMIT %s OFFSET %s
            )
            SELECT p.*,n.*,(SELECT count(*) FROM own) AS total
            FROM (SELECT 1) AS dummy LEFT JOIN page p ON true
            CROSS JOIN LATERAL (
                SELECT count(*) AS matched,
                  count(*) FILTER (WHERE i.status='read' AND NOT i.position=ANY(p.hidden_positions)) AS read,
                  count(*) FILTER (WHERE i.status='read'
                     AND NOT i.position=ANY(p.hidden_positions)
                     AND i.outcome->'claims'->0 IS NOT NULL) AS supported,
                  count(*) FILTER (WHERE i.status='pending') AS pending,
                  count(*) FILTER (WHERE i.status='failed' OR i.position=ANY(p.hidden_positions)) AS failed,
                  count(*) FILTER (WHERE i.status IN ('cancelled','skipped')) AS skipped,
                  count(*) FILTER (WHERE i.retryable AND p.status='partial') AS retryable_count
                FROM reading_items i WHERE i.task_id=p.task_id AND p.status<>'scope_changed'
            ) n ORDER BY p.updated_at DESC,p.task_id
            """,
            (user, space_id, limit, offset),
        ).fetchall()
    total = page[0]["total"]
    items = []
    for row in page:
        if row["task_id"]:
            row.pop("total")
            row.pop("hidden_positions")
            row["coverage"] = {
                k: row.pop(k)
                for k in ("matched", "read", "supported", "pending", "failed", "skipped")
            }
            items.append(row)
    return {"total": total, "items": items}


@router.get("/reading-tasks/{task_id}")
def get_task(request: Request, user: User, task_id: UUID):
    return snapshot(request.app.state.settings, user, task_id)


@router.post("/reading-tasks/{task_id}/cancel")
def cancel_task(request: Request, user: User, task_id: UUID):
    return snapshot(request.app.state.settings, user, task_id, cancel=True)


def _dispatch_status(conn, task, trace_id):
    """只重试未派发或明确被拒绝且未报告用量的请求。超时、断流和缺失结算一律保留。"""
    calls = conn.execute(
        """
        SELECT status,error_code,input_tokens,output_tokens,total_tokens,actual_cny,estimated_cny
        FROM model_usage WHERE user_id=%s AND space_id=%s AND trace_id=%s AND operation='reading.summary'
        """,
        (task["user_id"], task["space_id"], trace_id),
    ).fetchall()
    if not calls:
        return "unsent"
    if all(
        c["status"] == "failed"
        and c["error_code"] in ("http_429", "http_503")
        and not any(
            c[k]
            for k in (
                "input_tokens",
                "output_tokens",
                "total_tokens",
                "actual_cny",
                "estimated_cny",
            )
        )
        for c in calls
    ):
        return "rejected"
    return "recorded"


def _can_read(settings, row):
    try:
        verified_source(settings, row, row["build"])
        return True
    except (InvalidBuild, UnicodeError):
        return False


@router.post("/reading-tasks/{task_id}/retry", status_code=202)
def retry_task(request: Request, user: User, task_id: UUID, body: RetryRequest):
    app = request.app.state
    with _db(app.settings) as conn:
        task = _task(conn, user, task_id)
        rows = _items(conn, task)
        _refresh(conn, task, rows)
        if task["revision"] != body.revision:
            raise Problem(409, "reading_stale", "任务进度已改变，请刷新后重试。")
        failed = {r["position"]: r for r in rows if r["status"] == "failed" and r["retryable"]}
        positions = body.positions or list(failed)
        if (
            task["status"] != "partial"
            or task["lease"]
            or not positions
            or len(set(positions)) != len(positions)
            or not set(positions) <= failed.keys()
        ):
            raise Problem(409, "reading_not_retryable", "只能重试可恢复的失败项。")
        if _profile(app.chat, task["model_id"], task["allow_cloud"]) != task["profile"] or any(
            not _ready(row)
            or not _can_read(app.settings, row)
            or _dispatch_status(conn, task, row["trace_id"]) == "recorded"
            for row in (failed[p] for p in positions)
        ):
            raise Problem(409, "reading_unavailable", "原件、模型配置或用量未通过核验，请先核对。")
        task["retry_round"] += 1
        for position in positions:
            row = failed[position]
            row["retry_round"] = task["retry_round"]
            _set_item(conn, row, "pending", "已重新排队，仅重试此项。")
        _refresh(conn, task, rows)
        return _view(conn, app.settings, task, rows)


@router.get("/reading-tasks/{task_id}/events")
async def events(request: Request, user: User, task_id: UUID, after: int = Query(0, ge=0)):
    settings = request.app.state.settings
    last = request.headers.get("last-event-id", "0")
    if not re.fullmatch(r"[0-9]{1,19}", last):
        raise Problem(409, "reading_cursor", "任务游标无效，请重新载入。")
    cursor = max(after, int(last))
    first = await run_in_threadpool(snapshot, settings, user, task_id, cursor=cursor)

    async def changes():
        seq = cursor
        current = first
        request_id = str(task_id)
        heartbeat = time.monotonic()
        while True:
            done = current is not None and current["status"] not in ("running", "queued")
            if current is not None and (current["revision"] > seq or done):
                event = "done" if done else "progress"
                seq = current["revision"]
                payload = {
                    "request_id": request_id,
                    "task_id": str(task_id),
                    "seq": seq,
                    "timestamp": datetime.now(UTC).isoformat(),
                    "result": current,
                }
                yield f"id: {seq}\nevent: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                if event == "done":
                    return
                heartbeat = time.monotonic()
            elif current is not None:
                yield ": keep-alive\n\n"
                heartbeat = time.monotonic()
            await asyncio.sleep(_POLL_SECONDS)
            try:
                current = await run_in_threadpool(
                    snapshot,
                    settings,
                    user,
                    task_id,
                    cursor=seq,
                    heartbeat=time.monotonic() - heartbeat >= _HEARTBEAT_SECONDS,
                )
            except (Problem, psycopg.Error):
                error = {
                    "request_id": request_id,
                    "task_id": str(task_id),
                    "seq": seq + 1,
                    "timestamp": datetime.now(UTC).isoformat(),
                    "code": "scope_changed",
                    "message": "无法继续访问任务。",
                }
                yield f"event: error\ndata: {json.dumps(error, ensure_ascii=False)}\n\n"
                return

    return StreamingResponse(
        changes(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )


def _candidate(conn, examined):
    return conn.execute(
        """
          SELECT t.* FROM reading_tasks t
          WHERE t.status IN ('queued','running','partial') AND (t.lease IS NULL OR t.lease_until<=now())
          AND t.id <> ALL(%s::uuid[])
          AND EXISTS (
            SELECT 1 FROM reading_items i
            JOIN upload_items u ON u.batch_id=t.batch_id AND u.position=i.position
            LEFT JOIN index_builds b ON (b.document_id,b.version_id)=(u.document_id,u.version_id)
            WHERE i.task_id=t.id AND
             ((i.status='pending' AND (u.status IN ('failed','skipped') OR
                b.status IN ('ready','failed','needs_review','rolled_back','superseded'))) OR
              (i.status='failed' AND i.build_id IS NULL AND b.status='ready'
                AND EXISTS (SELECT 1 FROM documents d WHERE d.id=b.document_id AND d.active_build_id=b.id)))
          ) ORDER BY t.updated_at,t.id FOR UPDATE SKIP LOCKED LIMIT 1
        """,
        (examined,),
    ).fetchone()


def _previous(conn, task, row):
    """按分项核对复用边界。ready_only 与批号只决定本次选哪些资料。"""
    return conn.execute(
        """
        SELECT i.status,i.outcome,i.trace_id
        FROM reading_items i JOIN reading_tasks t ON t.id=i.task_id
        WHERE t.id<>%(id)s AND t.user_id=%(user_id)s AND t.space_id=%(space_id)s
          AND t.model_id=%(model_id)s AND t.profile=%(profile)s AND t.allow_cloud=%(allow_cloud)s
          AND i.document_id=%(doc)s AND i.version_id=%(version)s AND i.build_id=%(build)s
          AND i.mode=%(mode)s AND t.status IN ('queued','running','completed','partial','cancelled')
          AND ((i.status='pending' AND t.lease IS NOT NULL)
            OR (i.status IN ('failed','cancelled') AND NOT i.retryable AND EXISTS (
               SELECT 1 FROM model_usage m WHERE m.user_id=t.user_id AND m.space_id=t.space_id
                 AND m.trace_id=i.trace_id AND m.operation='reading.summary'))
            OR (i.status='read' AND i.trace_id IS NOT NULL AND (
               i.outcome->>'status'='answered' OR EXISTS (
               SELECT 1 FROM model_usage m WHERE m.user_id=t.user_id AND m.space_id=t.space_id
                 AND m.trace_id=i.trace_id AND m.operation='reading.summary'))))
        ORDER BY (i.status='pending') DESC,(i.status='read') DESC,t.updated_at DESC
        LIMIT 1
    """,
        dict(
            task,
            doc=row["target"],
            version=row["version"],
            build=row["build"],
            mode=row["current_mode"],
        ),
    ).fetchone()


def _recover(conn, task, rows):
    """仅接手已过期租约，区分未外发和已登记但未能交付结果的工作。"""
    task["lease"] = None
    conn.execute(
        "UPDATE reading_tasks SET lease=NULL,lease_until=NULL,updated_at=clock_timestamp() WHERE id=%s",
        (task["id"],),
    )
    for row in rows:
        if row["status"] != "pending" or not row["trace_id"]:
            continue
        dispatch = _dispatch_status(conn, task, row["trace_id"])
        if dispatch == "recorded":
            _set_item(conn, row, "failed", _UNCERTAIN)
        elif dispatch == "rejected":
            _set_item(conn, row, "failed", "模型服务拒绝了请求，可手动重试。", retryable=True)
    _set_task(conn, task, task["status"], changed=True)


def _claim(settings, chat):
    with _db(settings) as conn:
        examined = []
        while task := _candidate(conn, examined):
            # 同一轮每个候选只看一次。过期任务和等待复用的资料不能挡住其他批次。
            examined.append(task["id"])
            try:
                require_access(conn, task["user_id"], task["space_id"])
            except Problem:
                _invalidate(conn, task)
                continue
            if _profile(chat, task["model_id"], task["allow_cloud"]) != task["profile"]:
                _invalidate(conn, task)
                continue
            rows = _items(conn, task)
            if task["lease"]:
                _recover(conn, task, rows)
            _refresh(conn, task, rows)
            if task["status"] in _TERMINAL:
                continue
            for row in rows:
                if row["status"] != "pending" or not _ready(row):
                    continue
                # 在短事务中串行登记同一构建。提交后由租约拦截重复生成，不持锁等待模型。
                locked = conn.execute(
                    """
                    SELECT pg_try_advisory_xact_lock(
                        hashtextextended(current_schema() || '/reading/' || %s::text, 0)
                    ) AS acquired
                """,
                    (row["build"],),
                ).fetchone()
                if not locked["acquired"]:
                    continue
                previous = _previous(conn, task, row)
                if previous and previous["status"] == "pending":
                    continue
                task["lease"] = uuid4()
                # 先持久化调用标识，进程意外中断后才能与计量记录逐项对账。
                row["trace_id"] = uuid4()
                conn.execute(
                    """UPDATE reading_tasks SET lease=%s,lease_until=now()+interval '120 seconds',
                                  status='running',revision=revision+1,updated_at=clock_timestamp() WHERE id=%s""",
                    (task["lease"], task["id"]),
                )
                conn.execute(
                    """
                   UPDATE reading_items SET document_id=%s,version_id=%s,build_id=%s,mode=%s,trace_id=%s
                   WHERE task_id=%s AND position=%s
                """,
                    (
                        row["target"],
                        row["version"],
                        row["build"],
                        row["current_mode"],
                        row["trace_id"],
                        task["id"],
                        row["position"],
                    ),
                )
                return task, row, previous
    return None


def _still_owned(settings, task):
    with _db(settings) as conn:
        row = conn.execute(
            """
          SELECT 1 FROM reading_tasks t JOIN memberships m
            ON t.space_id=m.space_id AND t.user_id=m.user_id AND m.enabled
          WHERE t.id=%s AND t.lease=%s AND t.lease_until>now() AND t.status='running'
        """,
            (task["id"], task["lease"]),
        ).fetchone()
    return bool(row)


def _commit(settings, task, row, result, trace_id, *, message=None):
    with _db(settings) as conn:
        current = conn.execute(
            """
            SELECT * FROM reading_tasks WHERE id=%s AND lease=%s AND lease_until>now() FOR UPDATE
        """,
            (task["id"], task["lease"]),
        ).fetchone()
        if not current:
            return
        try:
            require_access(conn, current["user_id"], current["space_id"])
        except Problem:
            _invalidate(conn, current)
            return
        if any(_changed(i) for i in _items(conn, current)):
            _invalidate(conn, current)
            return
        dispatch = _dispatch_status(conn, current, trace_id)
        if result and result["status"] == "unavailable":
            message = message or result["message"]
        read = bool(
            result
            and result["coverage"]["read"]
            and result["status"] in ("answered", "partial", "no_evidence")
        )
        retryable = False
        if dispatch == "rejected":
            read, retryable = False, True
            message = "模型服务限流或暂不可用，可手动重试此项。"
        elif dispatch == "unsent" and not read:
            if not _can_read(settings, row):
                retryable = True
                message = "原件暂时无法核验，恢复原件后可重试此项。"
            elif result is None and not message:
                retryable = True
                message = "读取已中断，尚未请求模型，可手动重试。"
        conn.execute(
            """
           UPDATE reading_items SET status=%s,message=%s,outcome=%s,trace_id=%s,retryable=%s
           WHERE task_id=%s AND position=%s AND status='pending'
        """,
            (
                "read" if read else "failed",
                message or ("已核对原件。" if read else "未能完成阅读或核验。"),
                Jsonb(result) if read else None,
                trace_id,
                retryable,
                task["id"],
                row["position"],
            ),
        )
        conn.execute(
            """
            UPDATE reading_tasks SET lease=NULL,lease_until=NULL,revision=revision+1,updated_at=clock_timestamp()
            WHERE id=%s
        """,
            (task["id"],),
        )
        current["lease"] = None
        _refresh(conn, current, _items(conn, current))


def work_once(settings, *, chat=None, embedding=None):
    values = None if settings.schema == "app" else {}
    chat = chat or load_chat(values)
    job = _claim(settings, chat)
    if not job:
        return False
    task, row, previous = job
    if previous and previous["status"] in ("failed", "cancelled"):
        # 结果未确认时，别让当时已经排队的重复任务绕开用量核对。
        _commit(settings, task, row, None, previous["trace_id"], message=_UNCERTAIN)
        return True
    if previous and _verified(settings, row, previous):
        part = previous["outcome"]
        part["scope"]["batch_id"] = str(task["batch_id"])
        _commit(
            settings, task, row, part, previous["trace_id"], message="已复用同版本要点并核对原件。"
        )
        return True
    if previous and task["allow_cloud"]:
        # 已有同版本付费结果，引用无法复核时不能静默再次生成。
        _commit(settings, task, row, None, previous["trace_id"], message=_UNCERTAIN)
        return True
    body = Question(
        space_id=task["space_id"],
        question=SUMMARY_QUESTION,
        scope=SearchScope(batch_id=task["batch_id"], document_ids=[row["target"]]),
        model_id=task["model_id"],
        allow_cloud=task["allow_cloud"],
    )
    state = SimpleNamespace(
        settings=settings,
        chat=chat,
        embedding=embedding or load_embedding(values),
        clock=lambda: datetime.now(UTC),
        query_observer=None,
        search_observer=None,
        planner_mode="rule",
    )
    last_check = 0.0
    stopped = False

    def cancelled():
        nonlocal last_check, stopped
        if not stopped and time.monotonic() - last_check > 0.25:
            stopped = not _still_owned(settings, task)
            last_check = time.monotonic()
        return stopped

    def guard():
        if not _still_owned(settings, task):
            raise Problem(409, "cancelled", "该任务已停止。")

    run = QueryRun(
        state,
        task["user_id"],
        body,
        background=True,
        cancelled=cancelled,
        extra_guard=guard,
        trace_id=row["trace_id"],
    )
    try:
        result = execute(run)
    except Problem:
        result = None
    _commit(settings, task, row, result, run.trace_id)
    return True


def serve(settings, stop, embedding, chat=None):
    chat = chat or load_chat(None if settings.schema == "app" else {})
    while not stop.is_set():
        try:
            if work_once(settings, embedding=embedding, chat=chat):
                continue
        except Exception as exc:  # noqa: BLE001 单项故障不能让独立的阅读线程退出
            LOG.warning("后台阅读暂不可用，异常类型 %s", type(exc).__name__)
        stop.wait(0.75)
