"""以一次真实搜索的三路候选比较关键词、向量和 RRF。默认只用本地模拟向量。"""

import hashlib
import json
import math
from statistics import mean, median
from time import perf_counter

from backend.testing import live_server
from backend.worker import run_once
from evaluation import e1
from tests.m1 import MANIFEST, Upload, authenticated, directory
from tests.m2 import send
from tests.m3 import simulated_embedding

ROUTES = {"keyword": "关键词", "dense": "向量", "fused": "RRF 融合"}
METRICS = (*e1.METRICS, "document_exact_at_5")
FROZEN_SHA256 = "d30c8805a2392653b368fef6c3139c55010b77b9e3909cdc65ca332dc6a86b03"


def _dataset():
    files = {name: (e1.ROOT / "fixtures" / name).read_bytes() for name in e1.FILES}
    questions = (e1.ROOT / "questions.json").read_bytes()
    sha = hashlib.sha256(questions)
    for name, raw in files.items():
        sha.update(name.encode() + b"\0" + hashlib.sha256(raw).digest())
    if sha.hexdigest() != FROZEN_SHA256:
        raise ValueError("E1 原件或问题已变化，停止回放")
    sources = {k: raw.decode("utf-8-sig") for k, raw in files.items()}
    questions = json.loads(questions)
    gold = {q["id"]: [e1.locate(sources, ref) for ref in q["evidence"]] for q in questions}
    return (
        files,
        sources,
        questions,
        {
            "version": "e1-v1",
            "sha256": sha.hexdigest(),
            "documents": len(files),
            "questions": len(questions),
            "groups": sum(map(len, gold.values())),
            "gold": gold,
        },
    )


def _profile(hits, docs, sources):
    spans = []
    for hit in hits:
        doc = docs[hit["document_id"]]
        assert hit["version_id"] == doc["version_id"] == doc["active_version_id"]
        assert hit["build_id"] == doc["active_build_id"]
        name = doc["relative_path"]
        source = sources[name]
        start, end = hit["start_char"], hit["end_char"]
        assert 0 <= start < end <= len(source) and source[start:end] == hit["body"]
        spans.append((name, start, end))
    return spans


def _score(spans, gold, milliseconds):
    exact = {item[0] for item in spans[:5]} == {item[0] for item in gold}
    return {
        **e1.score_hits(spans, gold),
        "document_exact_at_5": exact,
        "count": len(spans),
        "top_10": spans[:10],
        "elapsed_ms": milliseconds,
    }


def _stats(entries):
    times = sorted(row["elapsed_ms"] for row in entries)
    return {
        "questions": len(entries),
        "p50_ms": median(times),
        "p95_ms": times[math.ceil(len(times) * 0.95) - 1],
        "empty": sum(not row["count"] for row in entries),
        **{metric: mean(row[metric] for row in entries) for metric in METRICS},
    }


def _aggregate(scores):
    routes = {}
    for route in ROUTES:
        groups = {}
        for row in scores.values():
            groups.setdefault(row["category"], []).append(row[route])
        routes[route] = {
            **_stats([row[route] for row in scores.values()]),
            "categories": {k: _stats(values) for k, values in groups.items()},
        }
    return routes


def _query(http, question, traces, docs, sources, gold):
    started = perf_counter()
    result = (
        http.post(
            "search",
            json={
                "space_id": MANIFEST["space_id"],
                "question": question["query"],
                "scope": {},
                "allow_cloud": True,
                "allow_rerank": False,
                "limit": 10,
            },
            timeout=90,
        )
        .raise_for_status()
        .json()
    )
    wall_ms = round((perf_counter() - started) * 1000, 3)
    diag = result["diagnostics"]
    if (
        result["mode"] != "hybrid"
        or result["status"] != "ok"
        or result["count"] != len(docs)
        or not diag["keyword_ran"]
        or not diag["dense_ran"]
        or diag["rerank_attempted"]
        or diag["rerank_applied"]
    ):
        raise RuntimeError("双路检索未完整执行，无法同条件比较")
    [trace] = traces
    traces.clear()
    spans = {route: _profile(trace[route], docs, sources) for route in ROUTES}
    assert (
        len(spans["keyword"]) == diag["keyword_count"]
        and len(spans["dense"]) == diag["dense_count"]
    )
    assert _profile(result["hits"], docs, sources) == spans["fused"][:10]
    times = {"keyword": diag["keyword_ms"], "dense": diag["dense_ms"], "fused": diag["elapsed_ms"]}
    return {
        "category": question["category"],
        "http_ms": wall_ms,
        "scope_count": result["count"],
        **{k: _score(spans[k], gold, times[k]) for k in ROUTES},
    }


def run(*, client=None, settings=None) -> dict:
    """注入客户端时必须复用调用者持有的空隔离环境，调用者负责授权和计量。"""
    if client is not None and settings is None:
        raise ValueError("注入模型客户端须提供调用方持有的隔离测试环境")
    if not __debug__:
        raise RuntimeError("请启用 Python 断言后再评测")
    transport = "mock" if client is None else "injected"
    batches = []
    provider = simulated_embedding(batches) if client is None else client
    files, sources, questions, dataset = _dataset()
    scores = {}
    traces = []
    with (
        live_server(embedding=provider, settings=settings, search_observer=traces.append) as server,
        authenticated(server) as http,
    ):
        server.set_time(MANIFEST["now"])
        with server.connect() as conn:
            if conn.execute("SELECT EXISTS (SELECT FROM documents)").fetchone()[0]:
                raise ValueError("E2 只允许使用空测试库")
        start = perf_counter()
        uploaded = send(http, [Upload(name, raw) for name, raw in files.items()], "cloud")
        assert all(item["status"] == "received" for item in uploaded)
        run_once(server.settings, provider)
        docs = {item["document_id"]: item for item in directory(http)}
        if len(docs) != len(files) or any(doc["index_status"] != "ready" for doc in docs.values()):
            raise RuntimeError("E2 资料尚未全部发布，已停止查询")
        publish_ms = round((perf_counter() - start) * 1000, 3)
        boundary = len(batches)
        with server.connect() as conn:
            profiles = conn.execute("""
                SELECT DISTINCT chunk_profile,keyword_profile,model,dimensions
                  FROM index_builds WHERE status='ready'
            """).fetchall()
        [(chunk_profile, keyword_profile, model, dimensions)] = profiles
        for q in questions:
            scores[q["id"]] = _query(http, q, traces, docs, sources, dataset["gold"][q["id"]])
    assert len(scores) == len(questions)
    return {
        "dataset": dataset,
        "transport": transport,
        "mock_batches": {"index": batches[:boundary], "search": batches[boundary:]}
        if transport == "mock"
        else None,
        "queries": len(scores),
        "clock": MANIFEST["now"],
        "rerank": False,
        "index": {
            "chunk_profile": chunk_profile,
            "keyword_profile": keyword_profile,
            "chunks": sum(d["chunk_count"] for d in docs.values()),
            "model": model,
            "dimensions": dimensions,
            "publish_ms": publish_ms,
        },
        "routes": _aggregate(scores),
        "scores": scores,
    }


def summary(result: dict) -> str:
    ds, profile = result["dataset"], result["index"]
    transport = (
        (
            "向量由本地 MockTransport 返回，分词后用 SHA-256 将词频映射到 1,024 维。"
            "该组检验工程行为，无法判断真实语义模型效果。"
        )
        if result["transport"] == "mock"
        else (
            "向量由调用者注入的客户端产生。真实模型标识、用量、费用及网络状态以同轮调用记录为准。"
        )
    )
    lines = [
        "## E2 · 关闭精排的三路对照",
        "",
        (
            f"复用 {ds['version']} 的 {ds['documents']} 份虚构原件、{ds['questions']} 道有答案题、"
            f"{ds['groups']} 组证据。入库配置 {profile['chunk_profile']} 和 {profile['keyword_profile']}，"
            f"共 {profile['chunks']} 个片段。{transport}"
        ),
        "",
        (
            "每题经实际搜索入口调用一次，采集同一资料范围、版本和权限下的原始关键词、原始向量及融合候选。"
            "通过原件字符区间核对片段，前五条中的重复证据只记一次，前十条无正确结果计零。"
            "文件集合全等按前五个片段去重后的文件集合与标准集合比较。"
        ),
        "",
        "| 路径 | 证据 Recall@5 | 证据 MRR@10 | 文件 Recall@5 | 文件 MRR@10 | 文件集合全等@5 | 空结果 | P50 / P95（ms） |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    routes = result["routes"]
    for key, label in ROUTES.items():
        row = routes[key]
        lines.append(
            f"| {label} | {row['recall_at_5']:.1%} | {row['mrr_at_10']:.3f} | "
            f"{row['document_recall_at_5']:.1%} | {row['document_mrr_at_10']:.3f} | "
            f"{row['document_exact_at_5']:.1%} | {row['empty']} | {row['p50_ms']:.2f} / {row['p95_ms']:.2f} |"
        )
    lines.extend(
        [
            "",
            (
                "耗时取服务端诊断，关键词和向量是并行分支各自的实际用时，不能直接相加。RRF 一行记录整个双路请求用时。"
                "P50 为中位数，P95 取升序第 ⌈0.95 × 样本数⌉ 项。20 题取第 19 项，分组均不足 20 题，取组内最大值。"
                "单轮固定顺序，无额外预热，未测独立关闭另一分支时的速度。"
                "样本有限，未覆盖无证据拒答、生成或桌面端渲染。"
            ),
            "",
            "### 分组证据 Recall@5 与 P95（ms）",
            "",
            "| 分组 | 题数 | 关键词召回率 / 用时 | 向量召回率 / 用时 | RRF 召回率 / 总用时 |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for group, stats in routes["keyword"]["categories"].items():
        group_rows = [routes[r]["categories"][group] for r in ROUTES]
        values = [f"{row['recall_at_5']:.1%} / {row['p95_ms']:.2f}" for row in group_rows]
        lines.append(f"| {group} | {stats['questions']} | {' | '.join(values)} |")
    lines.extend(["", "### 融合对各分支的改善与退步", ""])
    for key in ("keyword", "dense"):
        delta = 100 * (routes["fused"]["recall_at_5"] - routes[key]["recall_at_5"])
        diff = {
            qid: row["fused"]["recall_at_5"] - row[key]["recall_at_5"]
            for qid, row in result["scores"].items()
        }
        gain = "、".join(qid for qid, d in diff.items() if d > 0) or "无"
        loss = "、".join(qid for qid, d in diff.items() if d < 0) or "无"
        lines.append(
            f"- 相对{ROUTES[key]}分支，RRF 的证据 Recall@5 变化 {delta:+.1f} 个百分点。改善题号 {gain}。退步题号 {loss}。"
        )
    if result["mock_batches"] is not None:
        batches = result["mock_batches"]
        lines.extend(
            [
                "",
                f"模拟向量入库 {len(batches['index'])} 次请求，共 {sum(batches['index'])} 条。查询 {len(batches['search'])} 次请求，无真实模型调用或费用。",
            ]
        )
    return "\n".join(lines)
