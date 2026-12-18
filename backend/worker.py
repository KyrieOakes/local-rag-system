"""本机入库进程。只从数据库领取已接收版本，不通过请求线程解析原件。"""

import logging
import os
import signal
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from random import uniform
from uuid import NAMESPACE_URL, uuid4, uuid5

import psycopg
from dotenv import dotenv_values
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .app.config import ROOT, Settings
from .app.database import connect
from .app.index_checks import InvalidBuild, original_bytes, verify_build
from .app.ingestion.formats import CHUNKER, PDF, SIGNATURES, parse_profile
from .app.ingestion.model import IngestionError, Parsed, Part
from .app.ingestion.projection import fingerprint, parse_binary, project, versions
from .app.models import EmbeddingError, load_embedding
from .app.search_scope import extract_metadata, make_scoped_chunks
from .app.text_index import keywords, parse_text
from .app.usage import Meter

LOG = logging.getLogger(__name__)
MAX_ATTEMPTS = 3


class LostLease(Exception):
    pass


class ProcessingError(Exception):
    def __init__(self, code, message, retryable=False, review=False):
        super().__init__(message)
        self.code, self.message, self.retryable, self.review = code, message, retryable, review


JOB_ERRORS = (
    ProcessingError,
    LostLease,
    InvalidBuild,
    EmbeddingError,
    psycopg.Error,
    OSError,
    ValueError,
    OverflowError,
    UnicodeError,
)


def db(settings):
    return connect(settings, row_factory=dict_row)


def claim(settings, limit=20):
    """过期租约可再次领取。每轮新的随机租约阻止旧进程迟到写入。"""
    lease = uuid4()
    with db(settings) as conn:
        return conn.execute(
            """
           WITH candidates AS (
             SELECT id FROM index_builds
             WHERE (status='queued' AND next_run_at<=now()) OR
                (status IN ('parsing','indexing','validating') AND lease_until<now())
             ORDER BY next_run_at,created_at,id FOR UPDATE SKIP LOCKED LIMIT %s
           )
           UPDATE index_builds b SET status='parsing', attempts=attempts+1,
              lease_id=%s, lease_until=now()+interval '120 seconds', error_code=NULL,index_error=NULL
           FROM candidates q WHERE b.id=q.id RETURNING b.*
        """,
            (limit, lease),
        ).fetchall()


def _authorize(conn, job, settings, *, publish=False):
    """同一事务内重查原件、最新版本、租约、成员，发布时先锁住文档。"""
    lock = "UPDATE" if publish else "SHARE"
    doc = conn.execute(
        f"""
        SELECT * FROM documents WHERE id=%s AND latest_received_version_id=%s FOR {lock}
    """,
        (job["document_id"], job["version_id"]),
    ).fetchone()
    if not doc:
        raise ProcessingError("superseded", "已有更新的原件。")
    current = conn.execute(
        """
        SELECT b.*,v.storage_key,v.media_type,v.content_hash,v.size_bytes,v.uploaded_by
        FROM index_builds b JOIN document_versions v
        ON v.id=b.version_id AND v.document_id=b.document_id AND v.index_profile=b.profile
        WHERE b.id=%s AND b.lease_id=%s AND b.lease_until>clock_timestamp()
        AND b.status IN ('parsing','indexing','validating')
        AND b.document_id=%s AND b.version_id=%s AND b.processing_mode=%s AND b.profile=%s
        FOR SHARE OF b
    """,
        (
            job["id"],
            job["lease_id"],
            doc["id"],
            job["version_id"],
            job["processing_mode"],
            job["profile"],
        ),
    ).fetchone()
    if not current:
        raise LostLease
    if (current["parser_profile"], current["chunk_profile"], current["keyword_profile"]) != (
        parse_profile(current["media_type"]),
        CHUNKER if current["media_type"] in SIGNATURES else settings.text_profile,
        "zh-v1",
    ):
        raise ProcessingError("profile_changed", "当前处理配置与原构建不兼容，暂不发布。")
    if not conn.execute(
        """
        SELECT 1 FROM memberships WHERE space_id=%s AND user_id=%s
        AND enabled AND role='owner' FOR SHARE
    """,
        (doc["space_id"], current["uploaded_by"]),
    ).fetchone():
        raise ProcessingError("access_revoked", "处理权限已变更，请核对空间授权。")
    return {**doc, **current}


def _fail(settings, job, exc):
    if isinstance(exc, LostLease):
        return
    if isinstance(exc, InvalidBuild):
        exc = ProcessingError("integrity", "原件或索引校验失败，请核对原件后重试。")
    if not isinstance(exc, (ProcessingError, EmbeddingError)):
        LOG.warning("入库异常类型 %s", type(exc).__name__)
        exc = ProcessingError(
            "index_error", "索引构建中断，请稍后重试。", isinstance(exc, psycopg.OperationalError)
        )
    retry = exc.retryable and job["attempts"] < MAX_ATTEMPTS
    state = "queued" if retry else "needs_review" if getattr(exc, "review", False) else "failed"
    with db(settings) as conn:
        conn.execute(
            """
            UPDATE index_builds SET status=%s, error_code=%s, index_error=%s,
               lease_id=NULL,lease_until=NULL,next_run_at=now()+%s*interval '1 second'
            WHERE id=%s AND lease_id=%s
        """,
            (
                state,
                exc.code,
                exc.message,
                max(getattr(exc, "retry_after", None) or 0, 2 ** min(job["attempts"], 3))
                + uniform(0, 0.5),
                job["id"],
                job["lease_id"],
            ),
        )


def _metadata(blocks, relative_path=""):
    return extract_metadata(blocks, relative_path)


def _pdf(settings, job, current, raw):
    """每页独立提交，在 OCR 期间不持有事务。租约过期不能写入后继任务。"""
    key = job["id"]
    cached = {}
    with db(settings) as conn:
        conn.autocommit = True
        with conn.transaction():
            _authorize(conn, job, settings)
            rows = conn.execute("SELECT * FROM parsed_pages WHERE build_id=%s", (key,)).fetchall()
        for row in rows:
            page, payload = row["page"], row["payload"]
            if (
                payload.get("packages") == versions()
                and fingerprint(key, current["content_hash"], payload, page=page) == row["digest"]
            ):
                cached[page] = Parsed(
                    parts=[Part(**item) for item in payload["parts"]], pages=payload["pages"]
                )

        def checkpoint(page, result):
            payload = {**asdict(result), "packages": versions()}
            digest = fingerprint(key, current["content_hash"], payload, page=page)
            with conn.transaction():
                _authorize(conn, job, settings)
                conn.execute(
                    """
                    INSERT INTO parsed_pages (build_id,page,payload,digest) VALUES (%s,%s,%s,%s)
                    ON CONFLICT (build_id,page) DO UPDATE
                    SET payload=EXCLUDED.payload,digest=EXCLUDED.digest
                """,
                    (key, page, Jsonb(payload), digest),
                )

        return parse_binary(raw, PDF, cached=cached, checkpoint=checkpoint)


def _parse_office(settings, job, current, raw):
    try:
        media = current["media_type"]
        parsed = _pdf(settings, job, current, raw) if media == PDF else parse_binary(raw, media)
        blocks, payload = project(parsed, media)
    except IngestionError as exc:
        raise ProcessingError("office_parse", str(exc), review=True) from None
    except ImportError:
        raise ProcessingError(
            "parser_unavailable", "本机解析组件不可用，请检查依赖后重试。"
        ) from None
    digest = fingerprint(job["id"], current["content_hash"], payload)
    with db(settings) as conn:
        _authorize(conn, job, settings)
        conn.execute(
            """
            INSERT INTO parsed_documents (build_id,payload,digest) VALUES (%s,%s,%s)
            ON CONFLICT (build_id) DO UPDATE SET payload=EXCLUDED.payload,digest=EXCLUDED.digest
        """,
            (job["id"], Jsonb(payload), digest),
        )
    if payload["review"]:
        issues = " ".join(payload["review"][:3])
        raise ProcessingError("office_review", issues, review=True)
    return blocks


def _prepare(settings, job, client):
    with db(settings) as conn:
        current = _authorize(conn, job, settings)
    raw = original_bytes(settings, current)
    if job["attempts"] > MAX_ATTEMPTS:
        raise ProcessingError("lease_expired", "多次处理超时，请重试。")
    cloud = not client.local and job["processing_mode"] == "cloud"
    if cloud and job["profile"] != "cloud-text-v1:" + client.profile:
        raise ProcessingError("profile_changed", "向量配置已变更，请恢复原配置或确认替换后重建。")
    if current["chunk_count"]:
        # 已落地的切块和向量可复用，失败重试时只发送缺少向量的项。
        with db(settings) as conn:
            _authorize(conn, job, settings)
            conn.execute("UPDATE index_builds SET status='indexing' WHERE id=%s", (job["id"],))
        return current
    office = current["media_type"] in SIGNATURES
    if not office and raw.count(b"\n") + raw.count(b"\r") > 250_000:
        raise ProcessingError("too_many_lines", "原件行数过多，请拆分后替换。", review=True)
    try:
        blocks = (
            _parse_office(settings, job, current, raw)
            if office
            else parse_text(current["title"], raw)
        )
        if len(blocks) > 50000 or any(sum(len(h) for h in b.heading_path) > 2048 for b in blocks):
            raise ProcessingError("too_complex", "段落过多或标题过长，请拆分后替换。", review=True)
        metadata = _metadata(blocks, current["relative_path"])
        chunks = make_scoped_chunks(
            blocks,
            metadata,
            target=600 if office else settings.text_target,
            overlap=0 if office else settings.text_overlap_pct / 100,
        )
    except ValueError:
        raise ProcessingError(
            "parse_error", "无法可靠解析文本，请复核后替换。", review=True
        ) from None
    if not blocks or not chunks or len(chunks) > 50000:
        raise ProcessingError("incomplete", "片段为空或超过处理上限，请检查原件。", review=True)
    with db(settings) as conn:
        _authorize(conn, job, settings)
        with conn.cursor() as cursor:
            cursor.executemany(
                """
               INSERT INTO blocks(build_id,ordinal,kind,body,heading_level,heading_path,
                   start_line,end_line,start_char,end_char)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
                (
                    (
                        job["id"],
                        i,
                        b.kind,
                        b.text,
                        b.heading_level,
                        list(b.heading_path),
                        b.start_line,
                        b.end_line,
                        b.start_char,
                        b.end_char,
                    )
                    for i, b in enumerate(blocks, 1)
                ),
            )
            cursor.executemany(
                """
               INSERT INTO chunks(build_id,ordinal,body,heading_path,start_line,end_line,
                                  start_char,end_char,token_count,search_terms,block_ordinal)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,to_tsvector('simple',%s),%s)
            """,
                (
                    (
                        job["id"],
                        i,
                        c.text,
                        list(c.heading_path),
                        c.start_line,
                        c.end_line,
                        c.start_char,
                        c.end_char,
                        c.token_count,
                        " ".join(keywords(" ".join((*c.heading_path, c.text)))),
                        c.anchor or None,
                    )
                    for i, c in enumerate(chunks, 1)
                ),
            )
        conn.execute(
            """
            UPDATE index_builds SET status='indexing',block_count=%s,chunk_count=%s,
                 metadata=%s,model=%s,revision=%s,dimensions=%s WHERE id=%s
        """,
            (
                len(blocks),
                len(chunks),
                Jsonb(metadata),
                client.model if cloud else None,
                client.revision if cloud else None,
                client.dimensions if cloud else None,
                job["id"],
            ),
        )
    return current


def _publish(settings, job):
    with db(settings) as conn:
        _authorize(conn, job, settings)
        conn.execute("UPDATE index_builds SET status='validating' WHERE id=%s", (job["id"],))
    with db(settings) as conn:
        current = _authorize(conn, job, settings, publish=True)
        verify_build(conn, settings, job["id"])
        if current["media_type"] == PDF:
            conn.execute("DELETE FROM parsed_pages WHERE build_id=%s", (job["id"],))
        old = current["active_build_id"]
        if old:
            conn.execute("UPDATE index_builds SET status='superseded' WHERE id=%s", (old,))
        conn.execute(
            """
            UPDATE index_builds SET status='ready',previous_build_id=%s,
            published_at=clock_timestamp(),lease_id=NULL,lease_until=NULL WHERE id=%s
        """,
            (old, job["id"]),
        )
        conn.execute(
            """
            UPDATE documents SET active_version_id=%s,active_build_id=%s WHERE id=%s
        """,
            (job["version_id"], job["id"], job["document_id"]),
        )
        conn.execute("UPDATE worker_heartbeat SET last_success=clock_timestamp()")


def _embed_batch(settings, client, requests):
    """发出前和写回前分开检查，网络等待期间释放数据库连接与行锁。"""
    jobs = {job["id"]: job for job, _ in requests}
    blocked = {}
    permitted = {}
    with db(settings) as conn:
        for job in sorted(jobs.values(), key=lambda j: j["document_id"]):
            try:
                live = _authorize(conn, job, settings)
                if (
                    live["processing_mode"] != "cloud"
                    or live["profile"] != "cloud-text-v1:" + client.profile
                    or (live["model"], live["revision"], live["dimensions"])
                    != (client.model, client.revision, client.dimensions)
                ):
                    raise ProcessingError("policy", "处理范围或配置已变更。")
                permitted[job["id"]] = live
            except (LostLease, ProcessingError) as exc:
                blocked[job["id"]] = exc
    if not permitted:
        return blocked
    accepted = [(j, r) for j, r in requests if j["id"] in permitted]
    actors = {(row["uploaded_by"], row["space_id"]) for row in permitted.values()}
    if len(actors) != 1:
        raise ProcessingError("policy", "不能合并不同授权范围的请求。")
    user, space = actors.pop()
    inputs = sorted(f"{job['id']}:{r['ordinal']}" for job, r in accepted)
    request_group = uuid5(NAMESPACE_URL, "myrag/embedding/" + ",".join(inputs))

    def confirm_permitted():
        with db(settings) as conn:
            for job_id in permitted:
                _authorize(conn, jobs[job_id], settings)

    meter = Meter(
        settings,
        user,
        space,
        settings.run_id,
        f"{settings.text_profile.removesuffix('-v1')}.zh-v1.{client.dimensions}d.{client.profile[:12]}",
        market=client.market,
        scope="app" if settings.schema == "app" else "evaluation",
        request_group=request_group,
        build_ids=tuple(permitted),
        before_dispatch=confirm_permitted,
    )
    result = client.embed([r["body"] for _, r in accepted], meter=meter)
    with db(settings) as conn:
        for job_id in permitted:
            try:
                _authorize(conn, jobs[job_id], settings)
            except (LostLease, ProcessingError) as exc:
                blocked[job_id] = exc
        for (job, row), vector in zip(accepted, result.vectors, strict=True):
            if job["id"] in blocked:
                continue
            saved = conn.execute(
                """
              UPDATE chunks SET embedding=%s::vector
              WHERE build_id=%s AND ordinal=%s AND embedding IS NULL AND body=%s
            """,
                (str(vector), job["id"], row["ordinal"], row["body"]),
            )
            if saved.rowcount != 1:
                raise InvalidBuild()
    return blocked


def _embeddings(settings, client, group):
    # 同批交替选不同文档的片段，按稳定的 (build_id,ordinal) 绑定返回值。
    # 一份资料同一时刻只占一个请求，避免已失败的任务继续消耗额度。
    todo = deque()
    failed = set()
    for job in group:
        try:
            with db(settings) as conn:
                _authorize(conn, job, settings)
                verify_build(conn, settings, job["id"], staging=True)
                rows = conn.execute(
                    """
                    SELECT ordinal,body,start_char,end_char FROM chunks
                    WHERE build_id=%s AND embedding IS NULL ORDER BY ordinal
                """,
                    (job["id"],),
                ).fetchall()
        except JOB_ERRORS as exc:
            _fail(settings, job, exc)
            failed.add(job["id"])
            continue
        if rows:
            todo.append((job, deque(rows)))
    concurrency = min(2, max(1, client.concurrency))
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        while todo:
            running = []
            for _ in range(concurrency):
                if not todo:
                    break
                work = []
                retry = []
                size = min(10, max(1, client.batch_size))
                while todo and len(work) < size:
                    job, rows = todo.popleft()
                    work.append((job, rows.popleft()))
                    if rows:
                        todo.append((job, rows))
                ids = {job["id"]: job for job, _ in work}
                remaining = deque()
                while todo:
                    pair = todo.popleft()
                    if pair[0]["id"] in ids:
                        retry.append(pair)
                    else:
                        remaining.append(pair)
                todo = remaining

                running.append((pool.submit(_embed_batch, settings, client, work), ids, retry))
            for future, jobs, remain in running:
                try:
                    errors = future.result()
                except JOB_ERRORS as exc:
                    errors = {key: exc for key in jobs}
                for job_id, err in errors.items():
                    _fail(settings, jobs[job_id], err)
                    failed.add(job_id)
                todo.extend(pair for pair in remain if pair[0]["id"] not in failed)
    return failed


def _heartbeat(settings, lease, worker_id):
    if worker_id:
        with db(settings) as conn:
            updated = conn.execute(
                "UPDATE worker_heartbeat SET seen_at=clock_timestamp() WHERE worker_id=%s",
                (worker_id,),
            )
            if not updated.rowcount:
                return
    if lease:
        with db(settings) as conn:
            conn.execute(
                """
              UPDATE index_builds SET lease_until=clock_timestamp()+interval '120 seconds'
              WHERE id IN (SELECT id FROM index_builds
                 WHERE lease_id=%s AND lease_until>clock_timestamp() FOR UPDATE SKIP LOCKED)
            """,
                (lease,),
            )


def _pulse(settings, lease, stop, worker_id):
    while not stop.wait(5):
        try:
            _heartbeat(settings, lease, worker_id)
        except psycopg.Error:
            LOG.warning("任务续租失败，将在下一轮重试。")


def run_once(settings, client, *, parallel=2, worker_id=None):
    jobs = claim(settings)
    if not jobs:
        return 0
    stop = threading.Event()
    pulse = threading.Thread(
        target=_pulse, args=(settings, jobs[0]["lease_id"], stop, worker_id), daemon=True
    )
    pulse.start()
    try:
        groups = defaultdict(list)
        with ThreadPoolExecutor(max_workers=min(4, max(1, parallel))) as pool:
            tasks = [(j, pool.submit(_prepare, settings, j, client)) for j in jobs]
            for job, future in tasks:
                try:
                    current = future.result()
                    if client.local or job["processing_mode"] == "local":
                        _publish(settings, job)
                    elif not client.configured:
                        raise ProcessingError(
                            "embedding_config", "请配置百炼向量密钥和模型，重启服务后重试。"
                        )
                    else:
                        groups[
                            (current["space_id"], current["uploaded_by"], current["profile"])
                        ].append(job)
                except JOB_ERRORS as exc:
                    _fail(settings, job, exc)
        for group in groups.values():
            failed = _embeddings(settings, client, group)
            for job in group:
                if job["id"] not in failed:
                    try:
                        _publish(settings, job)
                    except JOB_ERRORS as exc:
                        _fail(settings, job, exc)
    finally:
        stop.set()
        pulse.join(timeout=5)
    return len(jobs)


def serve(settings, stop, client=None, *, chat=None):
    from .app import local_index, reading
    from .app.query_state import expire_choices

    local_test = settings.schema != "app"
    if client is None:
        client = load_embedding({} if local_test else None)
    workers = (
        "2"
        if local_test
        else (
            os.getenv("PARSE_CONCURRENCY")
            or dotenv_values(ROOT / ".env", interpolate=False).get("PARSE_CONCURRENCY", "2")
        )
    )
    parallel = int(workers) if workers in ("1", "2", "3", "4") else 2
    reader = threading.Thread(
        target=reading.serve, args=(settings, stop, client, chat), daemon=True
    )
    reader.start()
    indexer = threading.Thread(target=local_index.serve, args=(settings, client, stop), daemon=True)
    indexer.start()
    worker_id = uuid4()
    last = 0.0
    while not stop.is_set():
        try:
            # 短事务抢占单机调度权。调用外部服务时不占用数据库连接。
            if time.monotonic() - last >= 5 or not last:
                with db(settings) as conn:
                    elected = conn.execute(
                        """
                      UPDATE worker_heartbeat SET worker_id=%s,seen_at=clock_timestamp()
                      WHERE worker_id=%s OR seen_at IS NULL OR seen_at<now()-interval '20 seconds'
                    """,
                        (worker_id, worker_id),
                    )
                    if elected.rowcount:
                        expire_choices(conn)
                        conn.execute("""
                            UPDATE model_usage SET status='unknown',error_code='interrupted'
                            WHERE status='pending' AND started_at < now()-interval '1 hour'
                        """)
                if not elected.rowcount:
                    stop.wait(2)
                    continue
                last = time.monotonic()
            if not run_once(settings, client, parallel=parallel, worker_id=worker_id):
                stop.wait(0.75)
        except psycopg.Error:
            LOG.warning("数据库暂不可用，稍后重新连接。")
            last = 0.0
            stop.wait(3)
    reader.join(timeout=5)
    indexer.join(timeout=5)
    with db(settings) as conn:
        conn.execute(
            "UPDATE worker_heartbeat SET worker_id=NULL,seen_at=NULL WHERE worker_id=%s",
            (worker_id,),
        )


def main():
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    serve(Settings.load(), stop)


if __name__ == "__main__":
    main()
