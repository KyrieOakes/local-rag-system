"""办公问答的并发调度。每个工作线程独占一个测试 API、时钟和账本标签。"""

import re
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack
from dataclasses import replace
from time import perf_counter

from tests.office_source import save


def concurrency(value):
    if not re.fullmatch(r"(?:[1-9]|1[0-2])", str(value)):
        raise ValueError("OFFICE_CONCURRENCY 需要 1 到 12 的整数")
    return int(value)


def dispatch(questions, lanes, ask, on_complete, *, paused=lambda: False):
    """仅补充刚空出的通道。达到观察线或收到暂停时不再提交排队任务。"""
    queue = iter(enumerate(questions))
    ready = list(lanes)
    pending, results = {}, {}
    if not ready:
        raise ValueError("没有问答通道")
    with ThreadPoolExecutor(max_workers=len(ready), thread_name_prefix="office") as pool:
        while ready or pending:
            while ready and not paused():
                item = next(queue, None)
                if item is None:
                    break
                index, question = item
                lane = ready.pop()
                pending[pool.submit(ask, lane, question)] = index, lane
            if not pending:
                break
            completed, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in sorted(completed, key=lambda f: pending[f][0]):
                index, lane = pending.pop(future)
                result = future.result()
                results[index] = result
                on_complete(result)
                ready.append(lane)
    if paused():
        raise RuntimeError("已暂停问答，等待中的题目未派发")
    return [results[i] for i in range(len(results))]


def expand_slots(server, n):
    """只扩充本次隔离评测库的空闲名额。开发库仍维持原有两个名额。"""
    n = concurrency(n)
    if not re.fullmatch(r"test_[0-9a-f]{32}", server.settings.schema):
        raise ValueError("只能调整临时测试库")
    if n <= 2:
        return
    with server.connect() as conn:
        if conn.execute("SELECT current_database(), current_user, current_schema()").fetchone() != (
            "myrag_test",
            "myrag_test",
            server.settings.schema,
        ):
            raise ValueError("评测库或租户不符")
        if conn.execute(
            "SELECT slot,lease FROM chat_slots ORDER BY slot FOR UPDATE"
        ).fetchall() != [(1, None), (2, None)]:
            raise ValueError("调度名额已被占用或状态不一致")
        conn.execute("ALTER TABLE chat_slots DROP CONSTRAINT chat_slots_slot_check")
        conn.execute(f"ALTER TABLE chat_slots ADD CHECK (slot BETWEEN 1 AND {n})")
        conn.execute("INSERT INTO chat_slots(slot) SELECT generate_series(3,%s)", (n,))


def validated_events(events, expected, *, http_error=False):
    if not events:
        return []
    trace = events[0].get("trace_id")
    if (
        not isinstance(trace, str)
        or not trace.strip()
        or any(e.get("trace_id") != trace for e in events)
        or (not (http_error and expected is None) and expected != trace)
    ):
        raise ValueError("同一题的计量跟踪编号不一致")
    return [{k: v for k, v in event.items() if k != "trace_id"} for event in events]


def parallel_answers(
    server, chat, config, snap, questions, data, originals, output, observed, details, budget
):
    from backend.app.models import load_local_embedding
    from backend.testing import live_server
    from tests.m1 import authenticated
    from tests.office_collect import ledger, observe, record_judgment, usage

    count = concurrency(config["concurrency"])
    expand_slots(server, count)
    key = snap.key
    with ExitStack() as stack:
        lanes = {}
        offsets = {}
        for worker in range(1, count + 1):
            traces, notices = [], []
            active = stack.enter_context(
                live_server(
                    settings=replace(server.settings, run_id=f"{server.settings.run_id}-w{worker}"),
                    chat=chat,
                    planner_mode=config["planner_mode"],
                    embedding=load_local_embedding({"LOCAL_EMBEDDING_ENABLED": "true"}),
                    query_observer=notices.append,
                    search_observer=traces.append,
                )
            )
            clients = {
                user: stack.enter_context(authenticated(active, user))
                for user in sorted({q["user_id"] for q in questions})
            }
            lanes[worker] = (active, clients, traces, notices)
            offsets[worker] = 0

        def ask(worker, q):
            active, clients, traces, notices = lanes[worker]
            active.set_time(q["now"])
            traces.clear()
            notices.clear()
            reverse = {
                data.versions[d["version_id"]]: (d["doc_id"], d["version_id"])
                for d in snap.documents
                if d["space_id"] == q["space_id"] and d["active"]
            }
            row, detail = observe(
                clients[q["user_id"]],
                q,
                data,
                "answer",
                reverse,
                originals,
                traces,
                judged=True,
                verify_trace=True,
                review_mode=config.get("review_mode"),
            )
            label = active.settings.run_id
            # HTTP 层面失败可能没有响应编号。收到正常响应后必须能和账本配对。
            http_error = (
                row["status"] == "failed" and "_trace_id" not in detail and "error" in detail
            )
            calls = validated_events(
                ledger(active, offsets[worker], run_id=label),
                detail.pop("_trace_id", None),
                http_error=http_error,
            )
            offsets[worker] += len(calls)
            detail["worker"] = worker
            record_judgment(
                row, detail, calls, notices, traces, config, label, data, reverse, originals
            )
            row["usage"] = usage(calls)
            return row, detail

        def settle(result):
            row, detail = result
            observed.append(row)
            details[row["id"]] = detail
            budget.observe(detail["events"])
            n = len(observed)
            if n == 1 or n % 10 == 0 or n == len(questions):
                print(
                    f"{key} · 问答 {n}/{len(questions)} · 并发 {count} · "
                    f"执行失败 {sum(x['status'] != 'ok' for x in observed)} · "
                    f"已知标价估算 {budget.spent} 元",
                    flush=True,
                )

        print(f"{key} · 启动 {count} 路独立云端问答 · 检索轨道仍按题顺序执行", flush=True)
        start = perf_counter()
        ordered = dispatch(questions, lanes, ask, settle, paused=(output / "PAUSE").exists)
        elapsed = perf_counter() - start
        observed[:] = [row for row, _ in ordered]
        if [row["id"] for row in observed] != [q["id"] for q in questions]:
            raise ValueError("问答派发与原始题序不一致")
        save(
            output / f"{key}-answer.parallel.json",
            {
                "concurrency": count,
                "elapsed_seconds": round(elapsed, 3),
                "queries_per_second": round(len(ordered) / elapsed, 3),
                "questions": len(ordered),
                "events_per_worker": offsets,
                "questions_per_worker": {
                    i: sum(d["worker"] == i for _, d in ordered) for i in lanes
                },
                "test_slots": max(2, count),
            },
        )
        return sum(offsets.values())
