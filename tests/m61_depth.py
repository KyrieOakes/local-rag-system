"""固定输入、顺序轮转的本地精排实验，仅 dev。采集子进程不读问答标注。"""

import argparse
import sys
from dataclasses import replace
from pathlib import Path
from time import perf_counter

from tests.office_collect import (
    _local_only,
    backend_hash,
    collect,
    ledger,
    ranked,
    references,
    request_body,
    verify_spans,
)
from tests.office_source import CLOCK, DIGEST, ROOT, load_snapshot, save, sha, verify

DEPTHS = (5, 10, 15, 20)
TAG = "M6.1-depth"


def validate_prefix(pool, order, depth, applied):
    if (
        depth not in DEPTHS
        or len(order) != len(pool)
        or order[depth:] != pool[depth:]
        or any(x not in pool[:depth] or x in order[:j] for j, x in enumerate(order[:depth]))
        or (not applied and order != pool)
    ):
        raise ValueError("重排越过候选前缀、重复、漏项或降级后改变原序")


class Pairs:
    def __init__(self, folder):
        self.rows = {}
        self.folder = folder

    def __call__(self, server, offset, client, q, data, reverse, originals, traces, row, detail):
        from backend.app.models import load_local_embedding, load_local_reranker
        from backend.app.retrieval import SearchRange
        from backend.app.search import SearchRequest, _rerank, plan

        if row["status"] != "ok":
            raise ValueError("对照请求失败")
        pool = detail["top30"]["fused"]
        body = SearchRequest(**request_body(q, data, "retrieval"))
        query, scope = plan(body)
        area = SearchRange(
            server.settings,
            q["user_id"],
            body.space_id,
            scope,
            load_local_embedding({"LOCAL_EMBEDDING_ENABLED": "true"}),
        )
        snapshot, _, _ = area.describe(False, 10, 0)
        if len(traces) != int(bool(pool)) or bool(pool) != bool(query and snapshot.count):
            raise ValueError("对照候选与当前范围不一致")
        hits = traces[0]["fused"] if pool else []
        if ranked(hits, reverse) != pool:
            raise ValueError("实际待排输入与原始融合顺序不一致")
        event_order = len(self.rows) % len(DEPTHS)
        records = {}
        for depth in DEPTHS[event_order:] + DEPTHS[:event_order]:
            ranker = load_local_reranker({"RERANK_CANDIDATE_LIMIT": str(depth)})
            diag = {"rerank_applied": False, "rerank_attempted": False}
            started = perf_counter()
            ordered = (
                _rerank(area, snapshot, ranker, query, hits, len(hits), diag)[0] if hits else []
            )
            elapsed = round((perf_counter() - started) * 1000, 3)
            area.confirm(snapshot)
            references(ordered, data, reverse)
            verify_spans(ordered, originals, "body")
            actual = ranked(ordered, reverse)
            validate_prefix(pool, actual, depth, diag["rerank_applied"])
            events = ledger(server, offset)
            if (
                len(events) != int(bool(hits))
                or bool(hits) != diag["rerank_attempted"]
                or any(
                    e["provider"] != "local_rerank"
                    or e["model"] != ranker.model
                    or e["operation"] != "rerank"
                    or e["item_count"] != min(depth, len(hits))
                    or e["status"] != ("success" if diag["rerank_applied"] else "failed")
                    or e["actual_cny"] is not None
                    or e["estimated_cny"] != 0
                    or e["run_id"] != TAG
                    for e in events
                )
            ):
                save(self.folder / "interrupted.json", ledger(server, 0))
                raise ValueError("本机精排用量不符")
            records[depth] = {
                "order": actual,
                "events": events,
                "applied": diag["rerank_applied"],
                "elapsed_ms": elapsed,
            }
            offset += len(events)
        self.rows[q["id"]] = records
        return offset


def main(output):
    sys.addaudithook(_local_only)
    output.mkdir(parents=True, exist_ok=False)
    save(output / "validation.json", verify())
    from backend.testing import isolated_settings
    from tests.m6_collect import _health

    source, files = backend_hash(ROOT / "backend")
    adapters = [
        Path(__file__),
        *sorted((ROOT / "tests").glob("office_*.py")),
        ROOT / "evaluation/M6.1判读实验设计.md",
    ]
    stamp = {p.name: sha(p) for p in adapters}
    save(output / "source.json", {"source_sha256": source, "files": files})
    save(
        output / "environment.json",
        {
            "stage": "M6.1",
            "dataset_sha256": DIGEST,
            "clock": CLOCK,
            "split": "dev",
            "depths": DEPTHS,
            "initially_loaded": _health(),
            "adapters": stamp,
        },
    )
    pairs = Pairs(output)
    with isolated_settings() as settings:
        collect(
            load_snapshot("dev"),
            output,
            ["retrieval"],
            True,
            settings=replace(settings, run_id=TAG),
            pair=pairs,
        )
    if backend_hash(ROOT / "backend")[0] != source or stamp != {p.name: sha(p) for p in adapters}:
        save(output / "interrupted.json", pairs.rows)
        raise ValueError("实验期间源码发生变化")
    save(output / "depths.json", pairs.rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    main(parser.parse_args().output.resolve())
