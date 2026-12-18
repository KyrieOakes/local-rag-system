"""E8 小规模配对回放。真实本机 HTTP、队列与计量，两个模型端点均用 MockTransport。"""

import argparse
import json
import math
import re
import resource
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from threading import BoundedSemaphore, Event, Lock
from time import perf_counter, sleep
from unittest.mock import patch

import httpx

from backend import worker
from backend.app import local_index, query_judgment, query_service, query_state, reading
from backend.app.chat import load_chat
from backend.app.models import (
    DEEPSEEK_FLASH,
    DEEPSEEK_URL,
    LOCAL_MODEL,
    QUERY_PREFIX,
    load_local_embedding,
)
from backend.testing import isolated_settings, live_server
from tests.m1 import Upload, authenticated, begin, send_file
from tests.office_source import save, sha

SPACE = "team_a"
ONLINE = {"judge_intent", "judge_evidence", "query_embedding"}
DELAYS = {
    "judge_intent": 20,
    "judge_evidence": 20,
    "query_embedding": 20,
    "reading.summary": 300,
    "embedding": 180,
}


@dataclass(frozen=True)
class Case:
    name: str
    clients: int
    jobs: frozenset[str] = frozenset()
    reserve: bool = True


CASES = [
    *(Case(f"空闲 · {n} 路", n) for n in (1, 2, 4)),
    Case("上传与解析", 2, frozenset({"upload"})),
    Case("后台编码", 2, frozenset({"embedding"})),
    *(
        Case(f"{title} · {label}", 2, frozenset(jobs), reserve)
        for title, jobs in [("总结", {"summary"}), ("混合", {"upload", "embedding", "summary"})]
        for label, reserve in [("共享", False), ("预留", True)]
    ),
]


def percentile(values, rank):
    if not values:
        return None
    return sorted(values)[math.ceil(len(values) * rank / 100) - 1]


def audit_calls(events, queries, summaries):
    groups = defaultdict(list)
    errors, calls = Counter(), Counter()
    retries = 0
    for trace, op, status, error, attempt in events:
        calls[op] += 1
        retries += int(attempt > 1)
        if op != "embedding":
            groups[trace].append(op)
        if status != "success":
            errors[error or status] += 1
    duplicate = sum(len(ops) - len(set(ops)) for ops in groups.values())
    valid = (
        not (errors or retries or duplicate)
        and None not in groups
        and len(groups) == queries + summaries
        and sum(set(ops) == ONLINE for ops in groups.values()) == queries
        and sum(ops == ["reading.summary"] for ops in groups.values()) == summaries
    )
    return {
        "valid": valid,
        "calls": dict(calls),
        "duplicates": duplicate,
        "retries": retries,
        "errors": dict(errors),
    }


def summarize(rows):
    queries = [q for row in rows for q in row["queries"]]
    ok = [q["ms"] for q in queries if q["ok"]]
    times = [q["ms"] for q in queries]
    waits = {
        kind + "_wait_p95_ms": percentile(
            [v for row in rows for v in row["wait_ms"].get(kind, [])], 95
        )
        for kind in ("online", "summary", "query_embedding", "embedding")
    }
    return {
        "attempted": len(queries),
        "completed": len(ok),
        "p50_ms": percentile(times, 50),
        "p95_ms": percentile(times, 95),
        "max_ms": max(times),
        "success_p95_ms": percentile(ok, 95),
        "queries_per_second": round(len(ok) * 1000 / sum(row["online_ms"] for row in rows), 3),
        "background_p95_ms": {
            kind: percentile([r["background_ms"][kind] for r in rows], 95)
            for kind in rows[0]["background_ms"]
        },
        "wave_p95_ms": percentile([r["total_ms"] for r in rows], 95),
        "duplicates": sum(r["duplicates"] for r in rows),
        "errors": dict(sum((Counter(r["errors"]) for r in rows), Counter())),
        **waits,
    }


def configure_slots(server, reserve):
    """仍使用原 model_slot 和两个名额。只在临时测试表改变后台是否可领第一个名额。"""
    schema = server.settings.schema
    if not re.fullmatch(r"test_[0-9a-f]{32}", schema):
        raise ValueError("只允许调整一次性测试库")
    with server.connect() as c:
        if c.execute("SELECT current_schema(),current_database(),current_user").fetchone() != (
            schema,
            "myrag_test",
            "myrag_test",
        ):
            raise ValueError("测试库身份不匹配")
        if not reserve:
            c.execute("ALTER TABLE chat_slots DROP CONSTRAINT chat_slots_slot_check")
            c.execute("UPDATE chat_slots SET slot=3 WHERE slot=1")
        slots = c.execute(
            "SELECT slot FROM chat_slots WHERE lease IS NULL ORDER BY slot"
        ).fetchall()
        if slots != ([(1,), (2,)] if reserve else [(2,), (3,)]):
            raise ValueError("模型并发容量有误")


def elapsed(start):
    return round((perf_counter() - start) * 1000, 3)


class Simulation:
    """后台先取得实际名额，待在线请求就绪后才放行，避免开发机速度改变对照条件。"""

    def __init__(self):
        self.lock = Lock()
        self.capacity = BoundedSemaphore(2)
        self.fault = None
        self.setup = False
        self.prepare(CASES[0])
        self.embedding = load_local_embedding(
            {"LOCAL_EMBEDDING_ENABLED": "true", "LOCAL_EMBEDDING_BATCH_SIZE": "1"},
            transport=httpx.MockTransport(self.vector),
        )
        self.chat = load_chat(
            {
                "LLM_DEFAULT_ID": "1",
                "LLM_1_MODEL": DEEPSEEK_FLASH,
                "LLM_1_BASE_URL": DEEPSEEK_URL,
                "LLM_1_API_KEY": "e8-simulation-only",
                "LLM_1_DISPLAY_NAME": "模拟判读",
            },
            transport=httpx.MockTransport(self.language),
        )

    def prepare(self, case):
        self.calls = Counter()
        self.waits = defaultdict(list)
        self.ready, self.start = Event(), Event()
        self.required = {}
        if "embedding" in case.jobs:
            self.required["embedding"] = 2
        if "summary" in case.jobs:
            self.required["reading.summary"] = 1 if case.reserve else 2
        if not self.required:
            self.ready.set()
            self.start.set()

    def simulate(self, op):
        with self.lock:
            self.calls[op] += 1
            if all(self.calls[key] >= n for key, n in self.required.items()):
                self.ready.set()
        if op in self.required and not self.start.wait(10):
            raise RuntimeError("未能启动在线与后台对照")
        if not self.setup:
            sleep(DELAYS[op] / 1000)

    @contextmanager
    def timed_slot(self, settings, background, cancelled):
        t = perf_counter()
        with query_state.model_slot(settings, background, cancelled):
            self.waits["summary" if background else "online"].append(elapsed(t))
            yield

    def vector(self, req):
        data = json.loads(req.content)
        if data["model"] != LOCAL_MODEL or req.url.host != "127.0.0.1" or len(data["input"]) != 1:
            raise ValueError("非预期的本机向量请求")
        op = "query_embedding" if data["input"][0].startswith(QUERY_PREFIX) else "embedding"
        start = perf_counter()
        with self.capacity:
            self.waits[op].append(elapsed(start))
            self.simulate(op)
        return httpx.Response(
            200, json={"model": LOCAL_MODEL, "data": [{"index": 0, "embedding": [1] + [0] * 2559}]}
        )

    def language(self, req):
        body = json.loads(req.content)
        if body["model"] != DEEPSEEK_FLASH or str(req.url) != DEEPSEEK_URL + "/chat/completions":
            raise ValueError("非预期的判读请求")
        payload = json.loads(body["messages"][-1]["content"])
        if body["stream"]:
            self.simulate("reading.summary")
            item = payload["evidence"][0]
            line = json.dumps({"text": item["quote"], "source_ids": [item["id"]]})
            frame = {
                "model": DEEPSEEK_FLASH,
                "choices": [{"finish_reason": "stop", "delta": {"content": line}}],
            }
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n".encode(),
            )
        if "documents" in payload:
            self.simulate("judge_evidence")
            decision = {"action": "answer", "ids": [payload["documents"][0]["lines"][0][0]]}
        else:
            self.simulate("judge_intent")
            if self.fault == "timeout":
                raise httpx.ReadTimeout("simulated")
            if self.fault == "http_429":
                return httpx.Response(429, json={"error": "simulated"})
            decision = {"operation": "topic", "time": "selected", "rerank": False}
        return httpx.Response(
            200,
            json={
                "model": DEEPSEEK_FLASH,
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(decision)},
                    }
                ],
            },
        )


def upload(client, seed, count=1):
    files = [
        Upload(f"{seed}-{i}.txt", f"仓库验收由项目组执行，批次{seed}序号{i}。".encode())
        for i in range(count)
    ]
    batch = begin(client, files, mode=None)
    for i, file in enumerate(files, 1):
        row = send_file(client, batch, i, file)
        if row["status"] != "received":
            raise RuntimeError("预期独立上传")
    return batch


def query(client, batch):
    t = perf_counter()
    try:
        response = client.post(
            "query",
            json={
                "question": "仓库验收由谁执行？",
                "space_id": SPACE,
                "scope": {"batch_id": batch},
            },
        )
        result = response.json()
        valid = (
            response.is_success
            and result.get("status") == "answered"
            and len(result["sources"]) == 1
            and "项目组" in result["sources"][0]["quote"]
        )
        return {
            "ok": valid,
            "ms": elapsed(t),
            "status": result.get("status", "error"),
            "http": response.status_code,
            "trace": result.get("trace_id"),
        }
    except httpx.TimeoutException:
        return {"ok": False, "ms": elapsed(t), "status": "client_timeout", "trace": None}


def ledger(server, offset):
    with server.connect() as c:
        return c.execute(
            """SELECT trace_id::text,operation,status,error_code,attempt
               FROM model_usage ORDER BY started_at,event_id OFFSET %s""",
            (offset,),
        ).fetchall()


def prepare_jobs(server, http, sim, case, trial):
    sim.prepare(CASES[0])
    sim.setup = True
    # 前一轮新上传的文件在非计时阶段补齐向量，避免混入本轮的两个在途请求。
    while local_index.index_batch(server.settings, sim.embedding):
        pass
    tasks = []
    if "summary" in case.jobs:
        batches = [upload(http, f"阅读{trial}组{n}") for n in range(2)]
        if worker.run_once(server.settings, sim.embedding) != 2:
            raise RuntimeError("总结前置队列异常")
        for batch in batches:
            resp = http.post("reading-tasks", json={"space_id": SPACE, "batch_id": batch})
            tasks.append(resp.raise_for_status().json()["task_id"])
    elif "embedding" in case.jobs:
        upload(http, f"待编码{trial}", 2)
        if worker.run_once(server.settings, sim.embedding) != 2:
            raise RuntimeError("编码前置队列异常")
    sim.setup = False
    sim.prepare(case)
    return tasks


def wave(server, http, clients, pool, sim, seed, case, trial):
    tasks = prepare_jobs(server, http, sim, case, trial)
    settings = server.settings
    with server.connect() as c:
        offset = c.execute("SELECT count(*) FROM model_usage").fetchone()[0]
    wall = perf_counter()
    background = {}

    def measured(kind, fn, *args, **kwargs):
        t = perf_counter()
        result = fn(*args, **kwargs)
        return kind, elapsed(t), result

    def read():
        return reading.work_once(settings, chat=sim.chat, embedding=sim.embedding)

    def ingest():
        upload(http, f"混合上传{trial}", 4)
        return worker.run_once(settings, sim.embedding, parallel=2)

    pending = [pool.submit(measured, "summary", read) for _ in tasks]
    if "embedding" in case.jobs:
        pending.append(
            pool.submit(measured, "embedding", local_index.index_batch, settings, sim.embedding)
        )
    if not sim.ready.wait(8):
        sim.start.set()
        for future in pending:
            future.result()
        raise RuntimeError("本轮后台未占用约定容量，不能计入对照")
    start = perf_counter()
    sim.start.set()
    if "upload" in case.jobs:
        pending.append(pool.submit(measured, "upload", ingest))
    work = [pool.submit(query, client, seed) for client in clients]
    queries = [f.result() for f in work]
    online_ms = elapsed(start)
    finished = True
    for f in pending:
        kind, ms, done = f.result()
        background[kind] = max(background.get(kind, 0), ms)
        finished &= done == {"summary": True, "upload": 4, "embedding": 2}[kind]
    total_ms = elapsed(wall)
    for task in tasks:
        status = http.get("reading-tasks/" + task).raise_for_status().json()
        finished &= status["status"] == "completed" and status["result"]["coverage"]["read"] == 1
    with server.connect() as c:
        finished &= (
            c.execute(
                "SELECT count(*) FROM index_builds WHERE status<>'ready' OR attempts<>1"
            ).fetchone()[0]
            == 0
        )
        finished &= (
            c.execute("SELECT count(*) FROM chat_slots WHERE lease IS NOT NULL").fetchone()[0] == 0
        )
    events = ledger(server, offset)
    audit = audit_calls(events, len(clients), len(tasks))
    matching = {e[0] for e in events if e[1] in ONLINE} == {q.pop("trace") for q in queries}
    audit["valid"] &= (
        matching
        and finished
        and all(q["ok"] for q in queries)
        and sim.calls == audit["calls"]
        and sim.calls["embedding"] == (2 if "embedding" in case.jobs else 0)
        and len(sim.waits["online"]) == len(clients) * 2
        and len(sim.waits["summary"]) == len(tasks)
    )
    return {
        "round": trial,
        "queries": queries,
        "online_ms": online_ms,
        "total_ms": total_ms,
        "background_ms": background,
        "background_complete": finished,
        "wait_ms": dict(sim.waits),
        **audit,
    }


def probes(server, sim, client, seed):
    results = []
    for fault in ("http_429", "timeout", None):
        with server.connect() as c:
            offset = c.execute("SELECT count(*) FROM model_usage").fetchone()[0]
        sim.fault = fault
        row = query(client, seed)
        row.pop("trace")
        events = ledger(server, offset)
        ok = (
            len(events) == 1
            and events[0][1:] == ("judge_intent", "failed", fault, 1)
            and row["status"] == "unavailable"
            if fault
            else row["ok"] and audit_calls(events, 1, 0)["valid"]
        )
        results.append({"fault": fault, "valid": ok, "calls": len(events), **row})
    return results


def collect(case, rounds):
    sim = Simulation()
    with (
        isolated_settings() as settings,
        live_server(
            settings=replace(settings, run_id="M7-E8"), chat=sim.chat, embedding=sim.embedding
        ) as server,
        authenticated(server) as http,
        ExitStack() as stack,
        ThreadPoolExecutor(max_workers=9) as pool,
    ):
        configure_slots(server, case.reserve)
        clients = [stack.enter_context(authenticated(server)) for _ in range(case.clients)]
        seed = upload(http, "固定查询")
        if (
            worker.run_once(server.settings, sim.embedding) != 1
            or local_index.index_batch(server.settings, sim.embedding) != 1
        ):
            raise RuntimeError("固定查询资料未就绪")
        # 包装器只记录原有名额获取耗时，不替换真实调度规则。
        for module in (query_judgment, query_service):
            stack.enter_context(patch.object(module, "model_slot", sim.timed_slot))
        cold = query(http, seed)
        cold.pop("trace")
        if not cold["ok"]:
            raise RuntimeError(f"预热查询异常 {cold}")
        faults = probes(server, sim, http, seed) if case == CASES[0] else []
        rows = [wave(server, http, clients, pool, sim, seed, case, n) for n in range(1, rounds + 1)]
        with server.connect() as c:
            usage = c.execute(
                """SELECT operation,status,count(*),count(*) FILTER(WHERE total_tokens IS NULL)
                   FROM model_usage WHERE run_id='M7-E8' AND scope='evaluation'
                   GROUP BY 1,2 ORDER BY 1,2"""
            ).fetchall()
    return {
        "name": case.name,
        "clients": case.clients,
        "jobs": sorted(case.jobs),
        "reserve": case.reserve,
        "cold": cold,
        "probes": faults,
        "rounds": rows,
        "summary": summarize(rows),
        "valid": all(r["valid"] for r in [*rows, *faults]),
        "usage_including_setup": usage,
    }


def render(data):
    lines = [
        "# M7 · E8 混合负载与在线预留",
        "",
        (
            f"每档独立测试库，预热后 {data['rounds']} 轮。真实 HTTP、PostgreSQL 队列、解析、检索、"
            "阅读和用量登记。DeepSeek 判读、流式总结和本机向量均以模拟响应替代，不产生外部调用。"
        ),
        "",
        "| 场景 | 成功 / 总数 | P50 / P95 / 最慢 ms | 成功题/s | 在线取名额 P95 ms | 总结取名额 P95 ms | 查询向量等待 P95 ms | 整轮 P95 ms | 重复 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in data["cases"]:
        s = row["summary"]

        def val(key, metrics=s):
            v = metrics[key]
            return "—" if v is None else f"{v:.1f}"

        lines.append(
            f"| {row['name']} | {s['completed']} / {s['attempted']} | "
            f"{val('p50_ms')} / {val('p95_ms')} / {val('max_ms')} | {s['queries_per_second']} | "
            f"{val('online_wait_p95_ms')} | {val('summary_wait_p95_ms')} | "
            f"{val('query_embedding_wait_p95_ms')} | {val('wave_p95_ms')} | {s['duplicates']} |"
        )
    groups = {r["name"]: r["summary"] for r in data["cases"]}
    lines.extend(["", "## 两个名额的配对对照", ""])
    for group in ("总结", "混合"):
        a, b = [groups[group + " · " + k] for k in ("共享", "预留")]
        lines.append(
            f"- {group}时预留一个在线名额，在线 P95 变化 {b['p95_ms'] - a['p95_ms']:+.1f} ms，"
            f"每轮最后一份总结完成耗时 P95 变化 "
            f"{b['background_p95_ms']['summary'] - a['background_p95_ms']['summary']:+.1f} ms。"
        )
    failures = sum((Counter(r["summary"]["errors"]) for r in data["cases"]), Counter())
    probes_ok = all(p["valid"] for p in data["cases"][0]["probes"])
    incomplete = sum(not r["background_complete"] for c in data["cases"] for r in c["rounds"])
    lines.extend(
        [
            "",
            (
                f"计时阶段模型错误 {dict(failures) or '无'}，未完成后台工作的轮次 {incomplete}。"
                f"另行注入一次 429 和一次超时，再发正常查询，核对失败账本与恢复{'通过' if probes_ok else '未通过'}。"
                f"测试进程峰值 RSS {data['peak_mib']:.1f} MiB，不含 PostgreSQL 与真实模型进程。"
            ),
            "",
            "## 口径和限制",
            "",
            (
                "- 在线问答固定在已建索引的同一份虚构资料，每题核对两次判读、一次查询向量、原文与调用标识。"
                "各档首题、故障注入和准备工作不计入热轮次。最近秩分位含失败，吞吐为成功数除以各轮在线总时长之和。"
            ),
            (
                "- 每轮上传 4 份短文本并执行双路解析。编码负载同时处理 2 个单段请求，模拟向量服务共享两个名额。"
                "总结负载安排 2 个独立批次，使用两个真实后台领取线程。每档只开启表中指定负载，混合档同时启用三项。"
            ),
            (
                "- 共享档仅在一次性测试库把模型名额 1 改为 3，使两个名额均可供后台使用。预留档沿用应用的 1、2 号名额。"
                "先让后台占用约定容量，再同时放行模型响应与在线请求。取名额耗时含数据库操作和轮询。"
                "后台完成时间含起跑同步，整轮从启动后台计至全部返回。"
            ),
            (
                "- 设定判读和查询编码各 20 ms，批量编码 180 ms，总结 300 ms。"
                "小样本仅观察调度竞争，不能外推真实供应商、长期饥饿或大库吞吐。"
                "模拟回包无真实 Token 或费用，逐次用量按操作、状态、次数、缺失用量数汇总。"
                "逐轮请求、计量核对、等待、错误和冷启动见 [原始记录](results.json)。"
            ),
        ]
    )
    return "\n".join(lines) + "\n"


def run(output, rounds=6):
    if not 1 <= rounds <= 30:
        raise ValueError("E8 轮数须在 1 到 30 之间")
    output.mkdir(exist_ok=False, parents=True)
    data = {
        "stage": "M7",
        "experiment": "E8",
        "rounds": rounds,
        "simulated_ms": DELAYS,
        "script_sha256": sha(Path(__file__)),
        "cases": [],
    }
    for i, case in enumerate(CASES, 1):
        print(f"E8 · {i}/{len(CASES)} · {case.name}", flush=True)
        record = collect(case, rounds)
        save(output / f"case-{i}.json", record)
        data["cases"].append(record)
    data["peak_mib"] = round(
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        / (1024**2 if sys.platform == "darwin" else 1024),
        2,
    )
    save(output / "results.json", data)
    (output / "summary.md").write_text(render(data), encoding="utf-8")
    if not all(r["valid"] for r in data["cases"]):
        raise RuntimeError("E8 调用、结果或故障核验未通过，保留原始数据")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=6)
    args = parser.parse_args()
    run(args.output.resolve(), args.rounds)
