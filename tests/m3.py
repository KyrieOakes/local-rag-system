"""M3 阶段测评适配器，经过真实上传、入库和搜索接口。模拟传输不接触预期答案。"""

import hashlib
import json
import re
from contextlib import ExitStack
from itertools import groupby

import httpx

from backend.app.models import legacy_fixture as load_embedding
from backend.app.models import load_reranker
from backend.app.text_index import keywords
from backend.testing import live_server
from backend.worker import run_once
from tests.m1 import DOCS, MANIFEST, authenticated, fixture, snapshot, verify_metadata
from tests.m2 import send

CASES = {c["id"]: c for c in MANIFEST["cases"] if c["phase"] == 3}


def _vector(text):
    # 仅对输入分词并映射为固定 1024 维词频。模拟工程行为，不代表语义模型。
    counts = [0] * 1024
    for term in keywords(text) or [text]:
        digest = hashlib.sha256(term.encode("utf-8")).digest()
        counts[int.from_bytes(digest[:2], "big") % len(counts)] += 1
    return counts


def simulated_embedding(batch_sizes=None):
    def respond(request):
        body = json.loads(request.content)
        if batch_sizes is not None:
            batch_sizes.append(len(body["input"]))
        rows = [{"index": i, "embedding": _vector(text)} for i, text in enumerate(body["input"])]
        return httpx.Response(200, json={"model": body["model"], "data": rows[::-1]})

    return load_embedding(
        {
            "EMBEDDING_MODEL": "text-embedding-v4",
            "EMBEDDING_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "EMBEDDING_API_KEY": "mock-only",
            "EMBEDDING_REVISION": "mock-term-hash-v1",
            "EMBEDDING_DIMENSIONS": "1024",
            "EMBEDDING_BATCH_SIZE": "10",
        },
        transport=httpx.MockTransport(respond),
    )


def _timeout_reranker(attempts):
    def timeout(request):
        attempts.append(len(json.loads(request.content)["documents"]))
        raise httpx.ReadTimeout("模拟精排超时", request=request)

    return load_reranker(
        {
            "RERANK_MODE": "cloud",
            "RERANK_MODEL": "BAAI/bge-reranker-v2-m3",
            "RERANK_BASE_URL": "https://api.siliconflow.cn/v1",
            "RERANK_API_KEY": "mock-rerank-only",
        },
        transport=httpx.MockTransport(timeout),
    )


def _publish(server, provider, dataset, clients, mode):
    def grouping(key):
        meta = DOCS[key]
        return meta["uploaded_at"], meta["uploaded_by"], meta["space_id"]

    assert not snapshot(server)["documents"]
    mapping = {}
    for (when, owner, space), group in groupby(sorted(dataset, key=grouping), key=grouping):
        keys = list(group)
        server.set_time(when)
        sent = send(clients[owner], [fixture(k) for k in keys], mode, space)
        for key, item in zip(keys, sent, strict=True):
            assert item["status"] == "received"
            mapping[key] = {"document_id": item["document_id"], "version_id": item["version_id"]}
    server.set_time(MANIFEST["now"])
    by_id = {v["document_id"]: key for key, v in mapping.items()}
    for row in snapshot(server)["versions"]:
        verify_metadata(row, by_id[row["document_id"]])
    run_once(server.settings, provider)
    published = snapshot(server)["documents"]
    assert len(published) == len(mapping) == len(dataset)
    for doc in published:
        key = by_id[doc["document_id"]]
        assert doc["space_id"] == DOCS[key]["space_id"]
        assert doc["active_version_id"] == mapping[key]["version_id"] and doc["active_build_id"]
        mapping[key]["build_id"] = doc["active_build_id"]
    return mapping


def _observed_hits(hits, labels, mapping):
    records = []
    for hit in hits:
        label = labels[hit["document_id"]]
        assert hit["version_id"] == mapping[label]["version_id"]
        assert hit["build_id"] == mapping[label]["build_id"]
        records.append([label, hit["ordinal"]])
    return records


def observe_case(case):
    spec = CASES[case]
    dataset = spec.get("dataset", MANIFEST["default_dataset"])
    catalog = case in ("BASE-08", "BASE-09")
    question = "性能测试" if case == "BASE-12" else re.search("『(.+?)』", spec["action"])[1]
    batches = []
    provider = simulated_embedding(batches)
    attempts, traces = [], []
    with (
        live_server(
            embedding=provider, reranker=_timeout_reranker(attempts), search_observer=traces.append
        ) as server,
        ExitStack() as stack,
    ):
        users = {MANIFEST["identity"]} | {DOCS[k]["uploaded_by"] for k in dataset}
        clients = {uid: stack.enter_context(authenticated(server, uid)) for uid in sorted(users)}
        client = clients[MANIFEST["identity"]]
        mapping = _publish(server, provider, dataset, clients, "local" if catalog else "cloud")
        labels = {v["document_id"]: key for key, v in mapping.items()}
        audit = {"mapping": mapping, "requests": [], "index_batches": batches.copy()}
        scope = {"document_ids": [mapping["A"]["document_id"]]} if case == "BASE-11" else {}

        def search(rerank=False):
            begin = len(batches)
            body = {
                "space_id": MANIFEST["space_id"],
                "question": question,
                "scope": scope,
                "allow_cloud": not catalog,
                "allow_rerank": rerank,
                "limit": 20,
            }
            result = client.post("search", json=body).raise_for_status().json()
            diag = result["diagnostics"]
            record = {
                "mode": result["mode"],
                "status": result["status"],
                "count": result["count"],
                "diagnostics": {
                    key: diag[key]
                    for key in (
                        "keyword_ran",
                        "dense_ran",
                        "keyword_count",
                        "dense_count",
                        "keyword_ms",
                        "dense_ms",
                        "elapsed_ms",
                        "rerank_attempted",
                        "rerank_applied",
                        "reason",
                    )
                    if key in diag
                },
                "query_batches": batches[begin:],
            }
            audit["requests"].append(record)
            if not rerank:
                assert not diag["rerank_attempted"] and not diag["rerank_applied"] and not attempts
            if catalog:
                assert not batches
                assert (
                    result["mode"] == "catalog"
                    and not diag["keyword_ran"]
                    and not diag["dense_ran"]
                )
                assert result["timezone"] == MANIFEST["timezone"]
                for item in result["documents"]:
                    assert mapping[labels[item["document_id"]]]["version_id"] == item["version_id"]
                record["directory_order"] = [
                    labels[item["document_id"]] for item in result["documents"]
                ]
                # 基线按文件集合核对，排序后仍保留重复项供检查器发现。
                record["matched_ids"] = sorted(record["directory_order"])
                record["date_field"] = result["date_field"]
                return {k: record[k] for k in ("matched_ids", "count", "date_field")}
            [trace] = traces
            traces.clear()
            assert record["query_batches"]
            for name in ("keyword", "dense", "fused"):
                record[name] = _observed_hits(trace[name], labels, mapping)
            record["hits"] = _observed_hits(result["hits"], labels, mapping)
            assert diag["keyword_count"] == len(record["keyword"])
            assert diag["dense_count"] == len(record["dense"])
            return record

        first = search()
        if catalog:
            return first, audit
        diag = first["diagnostics"]
        routes = {k: diag[k] for k in ("keyword_ran", "dense_ran")}
        if case == "BASE-10":
            assert first["count"] == sum(
                DOCS[k]["space_id"] == MANIFEST["space_id"] for k in mapping
            )
            foreign = any(
                DOCS[key]["space_id"] != MANIFEST["space_id"]
                for route in ("keyword", "dense", "fused", "hits")
                for key, _ in first[route]
            )
            assert first["hits"] == first["fused"][:20]
            return {
                **routes,
                "top_document": first["hits"][0][0] if first["hits"] else None,
                "foreign_visible": foreign,
            }, audit
        if case == "BASE-11":
            assert first["count"] == 1 and first["dense"]
            assert all(k == "A" for route in ("fused", "hits") for k, _ in first[route])
            return {
                **routes,
                **{
                    f"{route}_outside_count": sum(k != "A" for k, _ in first[route])
                    for route in ("keyword", "dense")
                },
            }, audit

        second = search(rerank=True)
        assert len(attempts) == 1 and attempts[0] >= 2
        assert len(first["hits"]) >= 2 and first["fused"] == second["fused"]
        audit["timed_out_items"] = attempts[0]
        return {
            "rerank_attempted": second["diagnostics"]["rerank_attempted"],
            "rerank_applied": second["diagnostics"]["rerank_applied"],
            "original_order_kept": first["hits"] == second["hits"] == second["fused"][:20],
        }, audit
