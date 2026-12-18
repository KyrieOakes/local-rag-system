"""显式执行一次 LM Studio 联通性回放。仅上传两份写死的虚构短文本，禁止从外部指定语料。"""

import argparse
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.app.local_index import index_batch
from backend.app.models import load_embedding
from backend.testing import live_server
from backend.worker import run_once
from tests.m1 import Upload, authenticated
from tests.m2 import send


def probe():
    model = load_embedding()
    if not model.configured or model.batch_size < 2:
        raise SystemExit("请先核对 LM Studio 向量配置。实测需要单次至少允许两条输入。")
    files = [
        Upload("sample-a.txt", "虚构样例，青松会议安排在周五。".encode()),
        Upload("sample-b.txt", "虚构样例，海棠项目已完成验收。".encode()),
    ]
    with live_server(embedding=model) as server, authenticated(server) as c:
        sent = send(c, files)
        if [item["status"] for item in sent] != ["received", "received"]:
            raise RuntimeError("本地样本未全部接收")
        run_once(server.settings, model)
        index_batch(server.settings, model)
        with server.connect() as db:
            events = db.execute(
                "select item_count,total_tokens,latency_ms,status from model_usage"
            ).fetchall()
            rows = db.execute("""
                SELECT count(*),min(vector_dims(e.embedding)),max(vector_dims(e.embedding)),
                       count(distinct document_id),count(distinct e.embedding::text)
                FROM published_chunks c JOIN local_embeddings e USING(build_id,ordinal)
            """).fetchone()
            errors = db.execute(
                "select distinct error_code from index_builds where error_code is not null"
            ).fetchall()
    return {
        "time": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "provider": "lmstudio",
        "market": model.market,
        "model": model.model,
        "revision": model.revision,
        "input_count": len(files),
        "requests": len(events),
        "published_chunks": rows[0],
        "dimensions": rows[1],
        "published_documents": rows[3],
        "distinct_vectors": rows[4],
        "usage": [
            {"items": n, "tokens": t, "elapsed_ms": ms, "outcome": x} for n, t, ms, x in events
        ],
        "failure_codes": [e[0] for e in errors],
        "passed": len(events) == 1
        and events[0][0] == 2
        and events[0][3] == "success"
        and rows == (2, model.dimensions, model.dimensions, 2, 2),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x", encoding="utf-8") as f:
        result = probe()
        json.dump(result, f, indent=2, ensure_ascii=False)
        f.write("\n")
        print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(0 if result["passed"] else 1)
