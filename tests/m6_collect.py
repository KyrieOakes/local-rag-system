"""开发组隔离实验。该子进程不载入标准答案、计分器或固定组。"""

from dataclasses import replace
from time import perf_counter

import httpx

from backend.app.models import LOCAL_MODEL, load_local_reranker
from backend.testing import isolated_settings
from tests.office_collect import ledger, ranked, references, request_body, verify_spans
from tests.office_source import load_snapshot, save

ARMS = ((600, 0), (300, 0), (300, 10), (600, 10))


def validate_pair(pool, returned, *, applied):
    if (
        len(returned) != min(len(pool), 10)
        or any(h not in pool[:20] for h in returned)
        or any(h in returned[:n] for n, h in enumerate(returned))
        or (not applied and returned != pool[:10])
    ):
        raise ValueError("精排越过前二十、漏项、重复或降级丢失原序")


def validate_events(events, count, applied, run_id):
    expected = (
        []
        if not count
        else [
            ("lmstudio", LOCAL_MODEL, "query_embedding", 1, "success"),
            (
                "local_rerank",
                load_local_reranker({}).model,
                "rerank",
                min(count, 20),
                "success" if applied else "failed",
            ),
        ]
    )
    fields = ("provider", "model", "operation", "item_count", "status")
    if [tuple(e[f] for f in fields) for e in events] != expected or any(
        e["estimated_cny"] != 0 or e["actual_cny"] is not None or e["run_id"] != run_id
        for e in events
    ):
        raise ValueError("精排请求、模型配置或费用与实际候选不符")


def _health():
    # 不加载模型，不改变正在运行的服务。仅观察首个请求前后的实际状态。
    with httpx.Client(trust_env=False, timeout=5) as c:
        status = c.get("http://127.0.0.1:8082/health").raise_for_status().json()
    if status.get("model") != load_local_reranker({}).model or not status.get("installed"):
        raise ValueError("本机精排权重未就绪")
    return bool(status["loaded"])


class Pairs:
    def __init__(self, folder):
        self.folder = folder
        self.rows = {}
        self.initially_loaded = None

    def __call__(self, server, offset, client, q, data, reverse, originals, traces, row, detail):
        if row["status"] != "ok":
            raise ValueError("对照请求未完成，不能配对")
        base = detail["top30"]
        pool = base["fused"]
        if pool and self.initially_loaded is None:
            self.initially_loaded = _health()
        traces.clear()
        body = dict(request_body(q, data, "retrieval"), rerank_mode="local")
        start = perf_counter()
        response = client.post("search", json=body, timeout=60)
        elapsed = round(1000 * (perf_counter() - start), 3)
        calls = ledger(server, offset)
        if response.status_code != 200:
            save(self.folder / "failure.json", {"status": response.status_code, "events": calls})
            raise ValueError("精排请求失败")
        result = response.json()
        references(result, data, reverse)
        verify_spans(result["hits"], originals, "body")
        actual = ranked(result["hits"], reverse)
        diag = result["diagnostics"]
        applied = diag["rerank_applied"]
        if (
            len(traces) != int(bool(pool))
            or (traces and any(ranked(traces[0][key], reverse) != base[key] for key in base))
            or bool(pool) != diag["dense_ran"]
            or bool(pool) != diag["rerank_attempted"]
            or (pool and diag.get("rerank_mode") != "local")
            or (applied and diag["reason"])
            or (pool and not applied and diag["reason"] != "rerank_unavailable")
        ):
            raise ValueError("同题两路候选、融合全序或精排执行状态不一致")
        validate_pair(pool, actual, applied=applied)
        validate_events(calls, len(pool), applied, server.settings.run_id)
        self.rows[q["id"]] = {
            "ranked": actual,
            "events": calls,
            "latency_ms": elapsed,
            "diagnostics": diag,
            "candidates": min(20, len(pool)),
            "same_order_before_rerank": True,
        }
        return offset + len(calls)


def experiment(suite, output, collect):
    snapshot = load_snapshot("dev")
    if suite == "chunks":
        arms = ARMS
    elif suite == "rerank":
        arms = (ARMS[0],)
    else:
        raise ValueError("未知实验")
    for target, overlap in arms:
        key = f"{target}-{overlap}"
        folder = output / key
        folder.mkdir()
        pairs = Pairs(folder) if suite == "rerank" else None
        with isolated_settings(text_target=target, text_overlap_pct=overlap) as settings:
            tag = f"M6-{suite}-{key}"
            collect(
                snapshot,
                folder,
                ["retrieval"],
                True,
                settings=replace(settings, run_id=tag),
                pair=pairs,
            )
        if pairs is not None:
            save(
                folder / "paired.json",
                {"initially_loaded": pairs.initially_loaded, "rows": pairs.rows},
            )
