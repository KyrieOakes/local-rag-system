"""M5.5 真实回环服务与临时库，固定虚构输入。不开启云端问答和精排。"""

import json
import sys
import threading
import time
from pathlib import Path

from psycopg.rows import dict_row

from backend.app.models import load_local_embedding
from backend.testing import live_server
from backend.worker import serve
from tests.m1 import Upload, authenticated
from tests.m2 import send


def collect():
    from tests.office_collect import _local_only

    sys.addaudithook(_local_only)
    lm = load_local_embedding({"LOCAL_EMBEDDING_ENABLED": "true"})
    data = {"space_id": "team_a", "question": "项目评审时间定在周几？"}
    stop = threading.Event()
    with live_server(embedding=lm) as server, authenticated(server) as c:
        send(c, [Upload("虚构甲.txt", "本轮项目评审时间定在周五上午。".encode())])
        send(c, [Upload("虚构乙.txt", "园区餐厅供应水果和蔬菜。".encode())], mode="cloud")
        worker = threading.Thread(target=serve, args=(server.settings, stop, lm), daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                with server.connect() as conn:
                    if conn.execute("select count(*) from local_embeddings").fetchone()[0] == 2:
                        break
                time.sleep(0.25)
            else:
                raise TimeoutError("后台索引未就绪")
            observations = []
            for mode in ("off", "cloud", "local"):
                result = (
                    c.post("search", json=dict(data, rerank_mode=mode), timeout=45)
                    .raise_for_status()
                    .json()
                )
                d = result["diagnostics"]
                observations.append(
                    {
                        "mode": mode,
                        "status": result["status"],
                        "reason": d["reason"],
                        "hybrid": result["mode"] == "hybrid",
                        "attempted": d["rerank_attempted"],
                        "applied": d["rerank_applied"],
                        "target_first": result["hits"][0]["filename"] == "虚构甲.txt",
                    }
                )
            answers = []
            for route in ["query", "query/stream"]:
                r = c.post(
                    route, json=dict(data, rerank_mode="local"), timeout=45
                ).raise_for_status()
                result = (
                    r.json()
                    if route == "query"
                    else [
                        json.loads(line[5:])
                        for line in r.text.splitlines()
                        if line.startswith("data:")
                    ][-1]["result"]
                )
                answers.append(
                    {
                        "route": route,
                        "status": result["status"],
                        "has_source": bool(result["sources"]),
                    }
                )
            with server.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
                cur.execute("""select provider,model,operation,status,item_count,token_source,input_tokens,total_tokens,
                    estimated_cny::float,actual_cny::float,latency_ms,error_code from model_usage order by started_at""")
                events = cur.fetchall()
            assert all(e["provider"] in ("lmstudio", "local_rerank") for e in events)
            counts = {
                k: sum(e["operation"] == k and e["status"] == "success" for e in events)
                for k in ("embedding", "query_embedding", "rerank")
            }
            passed = (
                all(o["hybrid"] and o["target_first"] for o in observations)
                and not observations[0]["attempted"]
                and not observations[1]["attempted"]
                and observations[2]["applied"]
                and counts["query_embedding"] == 5
                and counts["rerank"] == 3
                and all(a["has_source"] for a in answers)
            )
            return {"passed": passed, "search": observations, "answers": answers, "events": events}
        finally:
            stop.set()
            worker.join(timeout=8)


if __name__ == "__main__":
    target = Path(sys.argv[1])
    target.mkdir(exist_ok=False, parents=True)
    results = collect()
    (target / "local.json").write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n")
    print(results["search"], results["answers"])
    raise SystemExit(0 if results["passed"] else 1)
