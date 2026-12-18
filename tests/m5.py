"""E5 采集。隔离库按正常上传、入库和检索路径运行，只有比较组关闭特定解析步骤。"""

import hashlib
import json
import statistics
import subprocess
import sys
from collections import Counter
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from PIL import Image

from backend import worker
from backend.testing import live_server
from evaluation.e5 import ARMS, QUESTIONS, cases, grade, normal
from evaluation.parse.check import ROOT, validate
from tests.m1 import Upload, authenticated, directory
from tests.m2 import send, simulate
from tests.run_m1 import save


def _sample(arm, out, inputs):
    path = out / f"{arm}-probe.json"
    before = perf_counter()
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "evaluation.e5_probe",
            arm,
            str(path),
            *[str(ROOT / c["path"]) for c in inputs.values()],
        ],
        check=True,
        timeout=300,
    )
    values = json.loads(path.read_bytes())
    values["elapsed_ms"] = round(1000 * (perf_counter() - before), 3)
    return values


def _parser(arm):
    if arm == "hybrid":
        return nullcontext()
    actual = worker.parse_binary

    def compare(*args, **kwargs):
        return actual(*args, hybrid=False, layout=arm == "layout", **kwargs)

    return patch.object(worker, "parse_binary", compare)


def _check_preview(client, other, record, source, arm):
    ready = record["index_status"] == "ready"
    assert ready or record["index_status"] == "needs_review"
    prefix = "documents/" + record["document_id"]
    params = {"version_id": record["version_id"]}
    assert client.get(prefix + "/content", params=params).raise_for_status().content == source
    if ready:
        assert record["active_version_id"] == record["version_id"] and record["chunk_count"] > 0
        params["build_id"] = record["active_build_id"]
    else:
        assert record["active_version_id"] is None and not record["chunk_count"]
    assert other.get(prefix + "/parsed", params=params).status_code == 404
    doc = client.get(prefix + "/parsed", params=params).raise_for_status().json()
    assert doc["version_id"] == record["version_id"] and doc["document_id"] == record["document_id"]
    assert (doc["quality"] == "ok") == ready
    if ready:
        assert doc["build_id"] == record["active_build_id"]
    else:
        assert (
            client.get(
                prefix + "/parsed", params=dict(params, build_id=doc["build_id"])
            ).status_code
            == 409
        )
    chunks = client.get(prefix + "/index", params=params).raise_for_status().json()["chunks"]
    assert len(chunks) == record["chunk_count"]
    for chunk in chunks:
        assert doc["text"][chunk["start_char"] : chunk["end_char"]] == chunk["text"]
        assert _points_back(doc, chunk, chunk["text"])
    preview = {}
    if arm == "hybrid":
        count = len(doc["pages"]) or len(doc["metrics"].get("figures", []))
        pages = range(1, count + 1) if count <= 5 else [1, 10, 50, 99, 100]
        for number in pages:
            path = f"{prefix}/pages/{number}"
            png = client.get(path, params=params).raise_for_status()
            assert png.headers["X-Document-Version"] == doc["version_id"]
            assert png.headers["X-Build-Id"] == doc["build_id"]
            with Image.open(BytesIO(png.content)) as image:
                assert image.format == "PNG" and min(image.size) > 0
                image.verify()
                preview[number] = {
                    "size": image.size,
                    "sha256": hashlib.sha256(png.content).hexdigest(),
                }
        assert other.get(prefix + "/pages/1", params=params).status_code == 404
    return doc, preview


def _points_back(doc, hit, body):
    loc = hit["locator"]
    # 命中与问答引用的字符均基于原始解析结果，坐标相对未裁剪的原图。
    start, end = (
        (hit if "start_char" in hit else loc)["start_char"],
        (hit if "end_char" in hit else loc)["end_char"],
    )
    selected = [b for b in doc["blocks"] if b["start_char"] < end and start < b["end_char"]]
    if not selected:
        return False
    first, last = selected[0], selected[-1]
    if len(selected) > 1:
        # 跨行只允许在同一图、同一区域且连续可见的 OCR 原文中展开。
        keys = ("page", "region", "column", "figure", "paragraph")
        if len(selected) > 3 or not all(
            b["kind"] == "ocr" and all(b["locator"].get(k) == first["locator"].get(k) for k in keys)
            for b in selected
        ):
            return False
        if hit["confidence"] != min(b["confidence"] for b in selected):
            return False
    return (
        doc["document_id"] == hit.get("document_id", doc["document_id"])
        and doc["version_id"] == hit.get("version_id", doc["version_id"])
        and doc["build_id"] == hit.get("build_id", doc["build_id"])
        and doc["text"][start:end] == body
        and first["start_char"] <= start < end <= last["end_char"]
        and first["source"] == hit["source"]
        and all(loc.get(k) == v for k, v in first["locator"].items())
    )


def _retrieval(client, docs, ids, *, answer):
    rows = []
    for qid, (question, target, page, support) in enumerate(QUESTIONS, 1):
        query = {"space_id": "team_a", "question": question}
        start = perf_counter()
        result = client.post("search", json=dict(query, limit=5)).raise_for_status().json()
        duration = round(1000 * (perf_counter() - start), 3)
        ranked = []
        position = None
        for rank, hit in enumerate(result["hits"], 1):
            number = ids[hit["document_id"]]
            assert number != 10 and _points_back(docs[number], hit, hit["body"])
            ranked.append({"file": number, "ordinal": hit["ordinal"], "locator": hit["locator"]})
            if (
                target == number
                and hit["locator"].get("page", 1) == page
                and normal(support) in normal(hit["body"])
                and position is None
            ):
                position = rank
        row = {
            "qid": qid,
            "target": target,
            "rank_at_5": position,
            "elapsed_ms": duration,
            "observed": ranked,
        }
        if answer:
            response = client.post("query", json=query).raise_for_status().json()
            sources = response["sources"]
            claim_ids = {ident for c in response["claims"] for ident in c["source_ids"]}
            assert claim_ids.issubset({s["id"] for s in sources})
            cited = []
            other = 0
            for i, item in enumerate(sources, 1):
                number = ids[item["document_id"]]
                assert number != 10 and _points_back(docs[number], item, item["quote"])
                other += int(number != target)
                if (
                    number == target
                    and item["locator"].get("page", 1) == page
                    and normal(support) in normal(item["quote"])
                ):
                    assert item["id"] in claim_ids
                    assert any(
                        normal(support) in normal(c["text"]) and item["id"] in c["source_ids"]
                        for c in response["claims"]
                    )
                    cited.append(i)
            row.update(
                answer_status=response["status"],
                sources_verified=len(sources),
                target_cited=bool(cited),
                target_first=bool(cited and cited[0] == 1),
                non_target_sources=other,
                claims=len(response["claims"]),
            )
        rows.append(row)
    return rows


def _http(arm, inputs, observed):
    provider = simulate()
    with (
        live_server(embedding=provider.client) as server,
        authenticated(server) as client,
        authenticated(server, "u2") as other,
    ):
        # 去掉文件名中的标注编号。三个方案在独立 schema 里接收同样的字节、名称与时钟。
        files = {
            n: Upload(f"资料{n}" + Path(spec["path"]).suffix, (ROOT / spec["path"]).read_bytes())
            for n, spec in inputs.items()
        }
        items = send(client, list(files.values()))
        assert all(x["status"] == "received" for x in items)
        ids = {x["document_id"]: i for i, x in zip(files, items, strict=True)}
        with _parser(arm):
            start = perf_counter()
            assert worker.run_once(server.settings, provider.client, parallel=1) == len(inputs)
            worker_ms = round(1000 * (perf_counter() - start), 3)
        docs = {}
        checks = {}
        for row in directory(client):
            number = ids[row["document_id"]]
            case = inputs[number]
            doc, images = _check_preview(client, other, row, files[number].content, arm)
            docs[number] = doc
            result = grade(case, doc, row["index_status"] == "ready")
            measured = observed[Path(case["path"]).name]
            result.update(
                status=row["index_status"],
                previews=images,
                chunks=row["chunk_count"],
                byte_hash=hashlib.sha256(files[number].content).hexdigest(),
                same_as_probe=doc["blocks"] == measured["blocks"]
                and doc["quality"] == measured["quality"],
                ocr_calls=doc["metrics"]["ocr_calls"],
            )
            checks[number] = result
        assert set(docs) == set(inputs)
        questions = _retrieval(client, docs, ids, answer=arm == "hybrid")
        with server.connect() as conn:
            count = conn.execute("SELECT count(*) FROM model_usage").fetchone()[0]
        assert not count and not provider.calls
        return {
            "clock": server.now.isoformat(),
            "checks": checks,
            "requests": questions,
            "worker_ms": worker_ms,
            "model_calls": count,
            "cloud_tokens": 0,
        }


def _measure(arm, out, inputs):
    probe = _sample(arm, out, inputs)
    obs = probe["observed"]
    live = _http(arm, inputs, obs)
    save(out / f"{arm}-live.json", live)
    values = list(live["checks"].values())
    warm = probe["rounds"][1:]
    ms = [page["elapsed_ms"] for r in warm for f in r["files"] for page in f["pages"]]
    files = [doc["metrics"] for doc in obs.values()]
    pages = [p for doc in obs.values() for p in doc["pages"]]
    figures = [f for doc in obs.values() for f in doc["metrics"].get("figures", [])]
    routes = Counter(x["route"] for x in pages)
    rows = live["requests"]
    eligible = [v for v in values if v["format"] != "百页 PDF"]
    result = {
        "passed": all(x["passed"] and x["same_as_probe"] for x in values)
        and probe["stable_blocks"],
        "outcomes": dict(Counter(x["outcome"] for x in values)),
        "exact": sum(bool(x["rank_at_5"]) for x in rows),
        "hit_ids": [r["qid"] for r in rows if r["rank_at_5"]],
        "retrieval_count": len(rows),
        "first": sum(r["rank_at_5"] == 1 for r in rows),
        "retrieval_ms": statistics.median(r["elapsed_ms"] for r in rows),
        "ocr_calls": sum(m["ocr_calls"] for m in files),
        "ocr_pages": sum(x["ocr_calls"] > 0 for x in pages),
        "figures": len(figures),
        "figure_calls": sum(x["ocr_calls"] for x in figures),
        "region_calls": sum(p["ocr_calls"] for p in pages if p["route"] == "region_ocr"),
        "routes": dict(routes),
        "layout_pages": sum(bool(x.get("layout")) for x in pages),
        "native_ms": round(sum(m.get("native_ms", 0) for m in files), 3),
        "layout_ms": round(sum(m.get("layout_ms", 0) for m in files), 3),
        "ocr_ms": round(sum(m.get("ocr_ms", 0) for m in files), 3),
        "cold_ms": round(probe["cold_ms"], 3),
        "warm_ms": probe["warm_median_ms"],
        "rss_mib": probe["rss_mib"],
        "warm_page_p50": statistics.median(ms),
        "warm_page_p95": round(statistics.quantiles(ms, n=100, method="inclusive")[94], 3),
        "worker_ms": live["worker_ms"],
        "model_calls": live["model_calls"],
        "cloud_tokens": live["cloud_tokens"],
        "keys": sum(x["keys"] for x in eligible),
        "key_hits": sum(x["key_hits"] for x in eligible),
        "cells": sum(x["cells"] for x in values),
        "cell_hits": sum(x["cell_hits"] for x in values),
        "stable": probe["stable_blocks"],
        "preview_count": sum(len(x["previews"]) for x in values),
        "details": {
            i: {k: v for k, v in data.items() if k != "previews"}
            for i, data in sorted(live["checks"].items())
        },
    }
    if arm == "hybrid":
        result.update(
            sources_verified=sum(x["sources_verified"] for x in rows),
            target_cited=sum(x["target_cited"] for x in rows),
            target_first=sum(x["target_first"] for x in rows),
            non_target_sources=sum(x["non_target_sources"] for x in rows),
            response_status=dict(Counter(x["answer_status"] for x in rows)),
            claims=sum(x["claims"] for x in rows),
            citation_misses=[x["qid"] for x in rows if not x["target_cited"]],
        )
    return result


def run(out):
    validate()
    out.mkdir(parents=True, exist_ok=False)
    inputs = cases()
    arms = {}
    for arm in ARMS:
        print("E5", ARMS[arm], flush=True)
        result = _measure(arm, out, inputs)
        if arms:
            prior = arms[next(reversed(arms))]
            assert [v["byte_hash"] for v in prior["details"].values()] == [
                v["byte_hash"] for v in result["details"].values()
            ]
            result.update(
                improved=sorted(set(result["hit_ids"]) - set(prior["hit_ids"])),
                regressed=sorted(set(prior["hit_ids"]) - set(result["hit_ids"])),
            )
        arms[arm] = result
    save(out / "metrics.json", arms)
    return arms
