"""只消费已验收并发布的片段。本机模型不可用时保留 BM25，恢复后按缺失项补齐。"""

import logging
from concurrent.futures import ThreadPoolExecutor
from uuid import NAMESPACE_URL, uuid5

import psycopg
from psycopg.rows import dict_row

from .database import connect
from .index_checks import InvalidBuild, verify_build
from .models import EmbeddingError, LocalEmbeddingClient
from .usage import Meter

LOG = logging.getLogger(__name__)

AVAILABLE = """
 FROM published_chunks c
 JOIN document_versions v ON v.id=c.version_id
 JOIN memberships m ON m.space_id=c.space_id AND m.user_id=v.uploaded_by
   AND m.enabled AND m.role='owner'
"""
MATCH = """e.build_id=c.build_id AND e.ordinal=c.ordinal
           AND e.profile=%(profile)s AND e.source_hash=md5(c.body)"""


def _write_batch(settings, client, rows):
    builds = tuple(dict.fromkeys(r["build_id"] for r in rows))
    user, space = rows[0]["uploaded_by"], rows[0]["space_id"]

    def confirm(conn):
        current = conn.execute(
            f"""SELECT c.build_id,c.ordinal,md5(c.body) AS digest {AVAILABLE}
            WHERE c.build_id=ANY(%s) AND c.space_id=%s AND v.uploaded_by=%s
            FOR SHARE OF m""",
            (list(builds), space, user),
        ).fetchall()
        keys = {(r["build_id"], r["ordinal"], r["digest"]) for r in current}
        if not all((r["build_id"], r["ordinal"], r["digest"]) in keys for r in rows):
            raise EmbeddingError("stale", "资料范围已变更，跳过该批向量。")

    def before():
        with connect(settings, row_factory=dict_row) as conn:
            confirm(conn)
            for build in builds:
                try:
                    verify_build(conn, settings, build)
                except InvalidBuild as error:
                    error.build_id = build
                    raise

    meter = Meter(
        settings,
        user,
        space,
        settings.run_id,
        "index." + client.profile,
        scope="app" if settings.schema == "app" else "evaluation",
        market=client.market,
        request_group=uuid5(
            NAMESPACE_URL,
            client.profile
            + "/"
            + ",".join(f"{r['build_id']}/{r['ordinal']}/{r['digest']}" for r in rows),
        ),
        build_ids=builds,
        before_dispatch=before,
    )
    result = client.embed([r["body"] for r in rows], meter=meter)
    with connect(settings, row_factory=dict_row) as conn:
        confirm(conn)
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO local_embeddings(build_id,ordinal,profile,source_hash,embedding)
                VALUES(%s,%s,%s,%s,%s::vector)
                ON CONFLICT(build_id,ordinal) DO UPDATE SET
                   profile=excluded.profile,source_hash=excluded.source_hash,embedding=excluded.embedding
            """,
                [
                    (r["build_id"], r["ordinal"], client.profile, r["digest"], str(vec))
                    for r, vec in zip(rows, result.vectors, strict=True)
                ],
            )
    return len(rows)


def index_batch(settings, client, *, skip=()):
    if not isinstance(client, LocalEmbeddingClient) or not client.configured:
        raise EmbeddingError("embedding_config", "本机向量配置无效。")
    # 会话锁随连接释放。等待推理期间不持有事务或行锁。
    with connect(settings, row_factory=dict_row, autocommit=True) as conn:
        if not conn.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(current_schema(),55)) AS ok"
        ).fetchone()["ok"]:
            return 0
        pending = conn.execute(
            f"""
            SELECT c.build_id,c.ordinal,c.space_id,v.uploaded_by,c.body,md5(c.body) AS digest
            {AVAILABLE}
            WHERE NOT (c.build_id=ANY(%(skip)s::uuid[])) AND NOT EXISTS(SELECT 1 FROM local_embeddings e WHERE {MATCH})
            ORDER BY c.space_id,v.uploaded_by,v.uploaded_at,c.document_id,c.ordinal
            LIMIT %(limit)s""",
            {
                "profile": client.profile,
                "limit": client.batch_size * client.concurrency,
                "skip": list(skip),
            },
        ).fetchall()
        if not pending:
            return 0
        batch = [
            r
            for r in pending
            if (r["space_id"], r["uploaded_by"])
            == (pending[0]["space_id"], pending[0]["uploaded_by"])
        ]
        with ThreadPoolExecutor(max_workers=client.concurrency) as pool:
            tasks = [
                pool.submit(_write_batch, settings, client, batch[i : i + client.batch_size])
                for i in range(0, len(batch), client.batch_size)
            ]
            return sum(task.result() for task in tasks)


def serve(settings, client, stop):
    if not isinstance(client, LocalEmbeddingClient) or not client.configured:
        return
    delay = 3
    blocked = set()
    while not stop.is_set():
        try:
            if not index_batch(settings, client, skip=blocked):
                stop.wait(30 if blocked else 2)
                blocked.clear()
            delay = 3
        except InvalidBuild as error:
            # 损坏的原件不影响其他文档，下一轮空闲后重新核验。
            blocked.add(error.build_id)
            LOG.warning("已跳过无法核验的原件，等待重新核验。")
        except (EmbeddingError, psycopg.Error, OSError, ValueError):
            LOG.warning("本机向量暂未更新，保留 BM25，稍后重新检查。")
            stop.wait(delay)
            delay = min(120, delay * 2)
