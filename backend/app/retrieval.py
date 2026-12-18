"""在已授权的发布范围内检索。两路共用同一份目录 SQL 与章节条件。"""

from contextlib import contextmanager
from dataclasses import dataclass
from time import perf_counter
from uuid import UUID

from psycopg.rows import dict_row

from .access import Problem, require_access
from .bm25 import scores
from .config import Settings
from .database import connect
from .fusion import BASELINE
from .index_checks import InvalidBuild, location, verified_source
from .local_index import MATCH
from .models import EmbeddingClient
from .search_scope import SearchScope, chunk_date_sql, heading_path_sql, scope_sql, unknown_dates
from .text_index import keywords

BRANCH_N = 30
RRF_K = BASELINE.k
FINGERPRINT = "md5(string_agg(s.build_id::text || s.processing_mode, ',' ORDER BY s.build_id))"


def scope_fingerprint(conn, user, space, scope):
    sql, params = scope_sql(user, space, scope)
    return conn.execute(
        f"WITH scoped AS ({sql}) SELECT {FINGERPRINT} AS fingerprint FROM scoped s", params
    ).fetchone()["fingerprint"]


def elapsed(start):
    return round(1000 * (perf_counter() - start), 3)


def _tokens(text: str) -> list[str]:
    # 使用与入库一致的规范化。单字作为极短查询的后备，优先双字和完整编号。
    tokens = list(dict.fromkeys(keywords(text)))
    preferred = [t for t in tokens if len(t) > 1 or t.isascii()]
    return (preferred or tokens)[:128]


def _terms(text: str) -> str:
    # 词法分析仅产生单词、标识符与数字，不把用户输入当作 tsquery 表达式。
    return " | ".join("'" + t.replace("'", "''") + "'" for t in _tokens(text))


@dataclass(frozen=True)
class Snapshot:
    count: int
    cloud: int
    compatible: bool
    fingerprint: str | None
    blocked: bool = False
    pending: int = 0
    failed: int = 0
    excluded: int = 0


@dataclass(frozen=True)
class SearchRange:
    settings: Settings
    user: str
    space: str
    scope: SearchScope
    client: EmbeddingClient
    trace_id: UUID | None = None

    def _availability(self, conn):
        """未发布资料没有向量和目录行，外发判定仍须覆盖用户选中的原件。"""
        selected = list(set(self.scope.document_ids))
        row = conn.execute(
            """
            WITH targets AS (
              SELECT d.id, d.active_build_id IS NULL AS missing,
                     (b.processing_mode<>'cloud' OR coalesce(a.processing_mode,'cloud')<>'cloud') AS private,
                     b.status IN ('queued','parsing','indexing','validating') AS waiting
              FROM documents d
              JOIN index_builds b ON b.version_id=d.latest_received_version_id AND b.document_id=d.id
              LEFT JOIN index_builds a ON a.id=d.active_build_id
              WHERE d.space_id=%(space)s
                AND (%(all)s OR d.id=ANY(%(ids)s::uuid[]))
                AND (%(batch)s::uuid IS NULL OR EXISTS (
                    SELECT 1 FROM upload_items ui JOIN upload_batches ub ON ub.id=ui.batch_id
                    WHERE ui.batch_id=%(batch)s AND ui.document_id=d.id AND ub.user_id=%(user)s
                      AND ub.space_id=d.space_id AND ui.version_id=coalesce(d.active_version_id,d.latest_received_version_id)))
            )
            SELECT count(*) AS targets,
                coalesce(bool_or(private AND missing AND NOT %(only)s),false) AS blocked,
                count(*) FILTER (WHERE missing AND waiting AND NOT (private AND %(only)s)) AS pending,
                count(*) FILTER (WHERE missing AND NOT waiting AND NOT (private AND %(only)s)) AS failed,
                count(*) FILTER (WHERE private AND %(only)s) AS excluded
            FROM targets
        """,
            {
                "space": self.space,
                "user": self.user,
                "ids": selected,
                "all": not selected,
                "batch": self.scope.batch_id,
                "only": self.scope.cloud_only,
            },
        ).fetchone()
        total = row.pop("targets")
        if selected and total != len(selected):
            raise Problem(
                409, "scope_changed", "所选资料不可用或不属于当前范围，请重新选择。", True
            )
        return row

    def _snapshot(self, conn):
        sql, params = scope_sql(self.user, self.space, self.scope)
        # 只传回范围摘要，无需在 Web 层保存或拼接全库 ID。新发布或收紧外发均使旧请求失效。
        row = conn.execute(
            f"""
            WITH scoped AS ({sql})
            SELECT count(*) AS count, count(*) FILTER (WHERE s.processing_mode='cloud') AS cloud,
                coalesce(bool_and(s.profile=%(profile)s AND b.model=%(model)s
                  AND b.revision=%(revision)s AND b.dimensions=%(dimensions)s),false) AS compatible,
                {FINGERPRINT} AS fingerprint
            FROM scoped s JOIN index_builds b ON b.id=s.build_id
        """,
            dict(
                params,
                profile="cloud-text-v1:" + self.client.profile,
                model=self.client.model,
                revision=self.client.revision,
                dimensions=self.client.dimensions,
            ),
        ).fetchone()
        return Snapshot(**row, **self._availability(conn))

    @contextmanager
    def checked(self, expected=None):
        # 不在等待云 API 期间持有行锁。每次读取候选与检查范围共享一个数据库快照。
        with connect(self.settings, row_factory=dict_row) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            require_access(conn, self.user, self.space)
            current = self._snapshot(conn)
            if expected is not None and current != expected:
                raise Problem(409, "scope_changed", "资料范围或发布版本已改变，请重新检索。", True)
            yield conn, current

    def describe(self, catalog, limit, offset):
        with self.checked() as (conn, snapshot):
            missing = unknown_dates(conn, self.user, self.space, self.scope)
            docs = []
            if catalog:
                sql, params = scope_sql(self.user, self.space, self.scope)
                docs = conn.execute(
                    f"""
                    WITH scoped AS ({sql})
                    SELECT document_id,version_id,build_id,title,filename,kind,project,business_date,uploaded_at
                    FROM scoped ORDER BY uploaded_at DESC, filename COLLATE "C", document_id
                    LIMIT %(limit)s OFFSET %(offset)s
                """,
                    dict(params, limit=limit, offset=offset),
                ).fetchall()
            return snapshot, missing, docs

    def confirm(self, snapshot):
        with self.checked(snapshot):
            pass

    def coverage(self, snapshot):
        sql, params = scope_sql(self.user, self.space, self.scope)
        with self.checked(snapshot) as (conn, _):
            return conn.execute(
                f"""
                WITH scoped AS ({sql})
                SELECT count(*) AS total, count(e.ordinal) AS ready
                FROM scoped s JOIN published_chunks c ON c.build_id=s.build_id
                 AND c.version_id=s.version_id AND c.document_id=s.document_id
                 AND {chunk_date_sql(self.scope)}
                LEFT JOIN local_embeddings e ON {MATCH}
            """,
                dict(params, profile=self.client.profile),
            ).fetchone()

    def _bm25(self, conn, sql, params, question):
        terms = _terms(question)
        if not terms:
            return []
        # 词频只取查询词，所有可见片段（包括零匹配）参与长度与 IDF 计算。
        rows = conn.execute(
            f"""
            WITH scoped AS ({sql}), q AS (SELECT to_tsquery('simple',%(terms)s) AS term)
            SELECT c.build_id,c.ordinal,k.bm25_length AS length,
              (c.ordinal=1 AND strpos(lower(s.filename),lower(%(name_query)s))>0) AS named,
              CASE WHEN c.search_terms @@ q.term THEN (
                SELECT jsonb_object_agg(lexeme,cardinality(positions)) FROM unnest(c.search_terms)
                WHERE lexeme=ANY(tsvector_to_array(to_tsvector('simple',%(words)s)))
              ) END AS tf
            FROM scoped s JOIN published_chunks c ON c.build_id=s.build_id
              AND c.version_id=s.version_id AND c.document_id=s.document_id
              AND {chunk_date_sql(self.scope)}
            JOIN chunks k ON k.build_id=c.build_id AND k.ordinal=c.ordinal CROSS JOIN q
            ORDER BY s.filename COLLATE "C", c.start_char, s.document_id
        """,
            dict(params, terms=terms, name_query=question, words=" ".join(_tokens(question))),
        ).fetchall()
        counts = [r["tf"] or {} for r in rows]
        ranks = scores(
            counts, [r["length"] for r in rows], {term for row in counts for term in row}
        )
        # 文件名命中仅补首段，保持明确编号与文件名可查。
        hits = [
            (r["build_id"], r["ordinal"], value + float(r["named"]))
            for r, value in zip(rows, ranks, strict=True)
            if value or r["named"]
        ]
        return sorted(hits, key=lambda h: -h[2])[:BRANCH_N]

    def _branch(self, snapshot, *, vector=None, question=""):
        sql, params = scope_sql(self.user, self.space, self.scope)
        if vector is None:
            source = """JOIN unnest(%(ids)s::uuid[],%(ords)s::int[],%(scores)s::float8[])
                        AS ranks(id,ord,score) ON ranks.id=c.build_id AND ranks.ord=c.ordinal"""
            score, condition = "ranks.score", "true"
        else:
            params["vector"] = str(vector)
            if self.client.local:
                params["profile"] = self.client.profile
                source = f"JOIN local_embeddings e ON {MATCH}"
                score, condition = "1 - (e.embedding <=> %(vector)s::vector)", "true"
            else:
                source = ""
                score = "1 - (c.embedding <=> %(vector)s::vector)"
                condition = "c.embedding IS NOT NULL"
        with self.checked(snapshot) as (conn, _):
            if vector is None:
                ranked = self._bm25(conn, sql, params, question)
                if not ranked:
                    return []
                params["ids"], params["ords"], params["scores"] = map(
                    list, zip(*ranked, strict=True)
                )
            hits = conn.execute(
                f"""
                WITH scoped AS ({sql})
                SELECT s.document_id::text, s.version_id::text, s.build_id::text, s.title, s.filename,
                       c.ordinal, c.body, {heading_path_sql(self.scope)} AS heading_path,
                       c.start_char, c.end_char, c.start_line,
                       c.end_line, c.block_ordinal,b.parser_profile, {score} AS score
                FROM scoped s JOIN published_chunks c ON c.build_id=s.build_id
                  AND c.version_id=s.version_id AND c.document_id=s.document_id
                  AND {chunk_date_sql(self.scope)}
                JOIN index_builds b ON b.id=c.build_id
                {source}
                WHERE {condition}
                ORDER BY score DESC, s.filename COLLATE "C", c.start_char, s.document_id
                LIMIT %(top_n)s
            """,
                dict(params, top_n=BRANCH_N),
            ).fetchall()
            # 办公原件先核对版本、正文与位置，再将命中交给精排或展示。
            checked = {}
            for hit in hits:
                anchor = hit.pop("block_ordinal")
                if hit.pop("parser_profile") == "text-v1":
                    continue
                key = hit["build_id"]
                try:
                    if key not in checked:
                        raw = conn.execute(
                            """
                            SELECT v.storage_key,v.size_bytes,v.content_hash,v.media_type,p.payload,p.digest
                            FROM index_builds b JOIN document_versions v ON v.id=b.version_id
                            LEFT JOIN parsed_documents p ON p.build_id=b.id WHERE b.id=%s
                        """,
                            (key,),
                        ).fetchone()
                        if not raw:
                            raise InvalidBuild()
                        checked[key] = verified_source(self.settings, raw, key)
                    text, blocks = checked[key]
                    start, end = hit["start_char"], hit["end_char"]
                    if text[start:end] != hit["body"]:
                        raise InvalidBuild()
                    hit.update(location(blocks, start, end, anchor or -1))
                except InvalidBuild:
                    raise Problem(
                        503, "integrity_error", "命中片段或原件位置暂时无法核验。"
                    ) from None
            return hits

    def keyword(self, snapshot, question):
        start = perf_counter()
        hits = self._branch(snapshot, question=question)
        return hits, elapsed(start)

    def dense(self, snapshot, vector):
        return self._branch(snapshot, vector=vector)
