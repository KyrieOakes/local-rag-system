"""只在开发检索的隔离进程复用同一次本机问题向量，观测授权文档和章节。"""

import sys
from dataclasses import replace
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from backend.app import search
from backend.app.local_index import MATCH
from backend.app.retrieval import BRANCH_N, SearchRange
from backend.app.search_scope import chunk_date_sql, scope_sql
from backend.testing import isolated_settings
from tests.office_collect import (
    _local_only,
    backend_hash,
    collect,
    ranked,
    references,
    verify_spans,
)
from tests.office_source import ROOT, load_snapshot, save, verify


def _leaders(area, snapshot, vector, section):
    if area.settings.schema == "app" or not area.client.local:
        raise ValueError("仅允许测试库本机向量")
    sql, params = scope_sql(area.user, area.space, area.scope)
    group = "c.build_id, c.heading_path" if section else "c.build_id"
    condition = "cardinality(c.heading_path)>0" if section else "true"
    with area.checked(snapshot) as (conn, _):
        return conn.execute(
            f"""
          WITH scoped AS ({sql}), groups AS (
            SELECT c.document_id::text, c.version_id::text, c.build_id::text, c.ordinal,
                   c.start_char,c.end_char,c.start_line,c.end_line,c.body,
                   s.filename,
                   avg(l2_normalize(e.embedding)) OVER (PARTITION BY {group}) AS center,
                   row_number() OVER (PARTITION BY {group}
                       ORDER BY e.embedding <=> %(vector)s::vector, c.ordinal) AS pos
            FROM scoped s JOIN published_chunks c ON c.build_id=s.build_id
                AND c.version_id=s.version_id AND c.document_id=s.document_id
                AND {chunk_date_sql(area.scope)}
            JOIN local_embeddings e ON {MATCH}
            WHERE {condition}
          )
          SELECT document_id,version_id,build_id,ordinal,start_char,end_char,start_line,end_line,body
          FROM groups WHERE pos=1 AND vector_norm(center)>0
          ORDER BY center <=> %(vector)s::vector, filename COLLATE "C", start_char, document_id
          LIMIT %(depth)s""",
            dict(params, profile=area.client.profile, vector=str(vector), depth=BRANCH_N),
        ).fetchall()


def probe(calls):
    class ParentRange(SearchRange):
        def dense(self, snapshot, vector):
            hits = super().dense(snapshot, vector)
            trace = {}
            for name in ("document", "section"):
                t = perf_counter()
                trace[name] = _leaders(self, snapshot, vector, name == "section")
                trace[name + "_ms"] = round((perf_counter() - t) * 1000, 3)
            calls.append(trace)
            return hits

    return ParentRange


def run(output):
    sys.addaudithook(_local_only)
    verify()
    calls = []
    result = {}

    def capture(server, offset, client, q, data, reverse, originals, traces, row, detail):
        if row["status"] != "ok" or len(calls) != int(detail["diagnostics"]["dense_ran"]):
            raise ValueError("原文检索与新候选未对齐")
        group = calls.pop() if calls else {}
        for name in ("document", "section"):
            hits = group.get(name, [])
            references(hits, data, reverse)
            verify_spans(hits, originals, "body")
            group[name] = ranked(hits, reverse)
        result[row["id"]] = group
        return offset

    initial, files = backend_hash(ROOT / "backend")
    save(output / "source.json", {"source_sha256": initial, "files": files})
    with isolated_settings() as settings, patch.object(search, "SearchRange", probe(calls)):
        collect(
            load_snapshot("dev"),
            output,
            ["retrieval"],
            True,
            settings=replace(settings, run_id="M6-parents-600-0"),
            pair=capture,
        )
    if initial != backend_hash(ROOT / "backend")[0] or calls:
        raise ValueError("实测期间后端变化或存在未对齐的额外调用")
    save(output / "parents.json", result)


if __name__ == "__main__":
    run(Path(sys.argv[1]))
