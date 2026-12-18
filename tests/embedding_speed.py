"""本机合成片段，并发实测不保存原始文本和向量。"""

import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

from backend.app.database import connect
from backend.app.models import load_local_embedding
from backend.app.usage import Meter
from backend.testing import isolated_settings


def run():
    client = load_local_embedding({"LOCAL_EMBEDDING_ENABLED": "true"})
    data = [
        f"虚构测试团队第{i}次进展记录。"
        + "产品评审会议移到周五上午，请提前准备需求表格与测试记录。下周复核导入结果与缺失项。" * 3
        for i in range(32)
    ]
    batches = [data[i : i + 8] for i in range(0, len(data), 8)]
    rows = []
    with isolated_settings() as settings:

        def call(batch):
            meter = Meter(
                settings, "u1", "team_a", "M5.5-speed", f"speed.{workers}", scope="evaluation"
            )
            return client.embed(batch, meter=meter).vectors

        workers = 0
        call(data[:1])
        baseline = None
        for workers in (1, 2, 4, 4, 2, 1):
            start = perf_counter()
            with ThreadPoolExecutor(max_workers=workers) as pool:
                out = [v for group in pool.map(call, batches) for v in group]
            seconds = perf_counter() - start
            baseline = baseline or out
            cosine = min(
                sum(x * y for x, y in zip(a, b, strict=True)) / math.hypot(*a) / math.hypot(*b)
                for a, b in zip(baseline, out, strict=True)
            )
            row = {
                "workers": workers,
                "batch_size": 8,
                "chunks": len(out),
                "elapsed_s": round(seconds, 3),
                "chunks_per_s": round(len(out) / seconds, 2),
                "min_cosine": round(cosine, 8),
            }
            print(row, flush=True)
            rows.append(row)
        with connect(settings) as conn:
            events = conn.execute(
                "select profile,status,item_count,latency_ms,total_tokens,token_source from model_usage order by started_at"
            ).fetchall()
    return {"model": client.model, "revision": client.revision, "results": rows, "events": events}


if __name__ == "__main__":
    dest = Path(sys.argv[1])
    dest.mkdir(parents=True, exist_ok=True)
    with (dest / "speed.json").open("x") as stream:
        json.dump(run(), stream, indent=2)
