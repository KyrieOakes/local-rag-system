"""独立本地 HTTP 采集器。只读题面、仿真条件和原件，不加载评分或答案表。"""

import argparse
import hashlib
import os
import re
import socket
import sys
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from time import perf_counter

import httpx

from tests.office_judge import DEFAULT_LIMIT, RUN_IDS, CloudBudget, config_for, measure, uses_cloud
from tests.office_parallel import concurrency, parallel_answers
from tests.office_source import (
    HYBRID_STAGES,
    OFFICE,
    ROOT,
    SCALES,
    STAGES,
    load_snapshot,
    read,
    save,
    sha,
)

SCOPES = {
    "document_ids",
    "batch_id",
    "project",
    "kind",
    "date_field",
    "date_from",
    "date_to",
    "uploaded_by_me",
}


class ObservationError(ValueError):
    """只保存错误类别，不回显服务端错误或任何资料内容。"""


def request_body(question, data, track, *, judged=False, review_mode=None):
    scope = question["scope"].copy()
    if scope.keys() - SCOPES or track not in {"answer", "retrieval"}:
        raise ValueError("未知筛选或轨道")
    try:
        if "document_ids" in scope:
            scope["document_ids"] = [data.documents[d] for d in scope["document_ids"]]
        if "batch_id" in scope:
            scope["batch_id"] = data.batches[scope["batch_id"]]
    except KeyError:
        raise ValueError("未能解析明示选择，不能放宽范围") from None
    payload = {
        "question": question["question"],
        "space_id": question["space_id"],
        "scope": scope,
        "allow_cloud": False,
    }
    if track == "retrieval":
        payload.update(limit=10, allow_rerank=False)
    if judged:
        if track != "answer":
            raise ValueError("判读只用于问答")
        payload.update(allow_cloud=True, rerank_mode="off")
    if review_mode is not None:
        if not judged or review_mode != "basic":
            raise ValueError("办公评测只运行首次基础判读")
        payload["review_mode"] = review_mode
    return payload


def ranked(hits, reverse):
    rows = []
    for h in hits:
        if h["version_id"] not in reverse:
            raise ObservationError("unknown_version")
        doc, version = reverse[h["version_id"]]
        rows.append(
            {
                "doc_id": doc,
                "version_id": version,
                "start_char": h["start_char"],
                "end_char": h["end_char"],
            }
        )
    return rows


def references(result, data, reverse):
    # 警告、引用或未进入最终结论的来源也要核对。绝不删除无效候选再递补。
    docs = {data.documents[d] for d, _ in reverse.values()}

    def check(value):
        if isinstance(value, list):
            for item in value:
                check(item)
        if not isinstance(value, dict):
            return
        if "version_id" in value:
            pair = reverse.get(value["version_id"])
            if pair is None:
                raise ObservationError("unknown_version")
            doc, version = pair
            if (
                value.get("document_id") != data.documents[doc]
                or value.get("build_id") != data.builds[version]
            ):
                raise ObservationError("mismatched_version")
        if "document_id" in value and value["document_id"] not in docs:
            raise ObservationError("unknown_document")
        for key in ("matched_ids", "read_ids", "document_ids"):
            if key in value and not set(value[key]) <= docs:
                raise ObservationError("unknown_document")
        for item in value.values():
            check(item)

    check(result)


def verify_spans(items, originals, field):
    for item in items:
        text = originals[item["version_id"]]
        location = item.get("locator", item)
        a, b = location["start_char"], location["end_char"]
        if not 0 <= a < b <= len(text) or text[a:b] != item[field]:
            raise ObservationError("span_mismatch")
        for key, offset in (("start_line", a), ("end_line", b - 1)):
            if location[key] != 1 + len(re.findall(r"\r\n?|\n", text[:offset])):
                raise ObservationError("line_mismatch")


def observe(
    client,
    question,
    data,
    track,
    reverse,
    originals,
    traces=None,
    *,
    judged=False,
    verify_trace=False,
    review_mode=None,
):
    body = request_body(question, data, track, judged=judged, review_mode=review_mode)
    endpoint = "search" if track == "retrieval" else "query"
    started = perf_counter()
    elapsed = None
    received, trace_id = False, None
    try:
        response = client.post(endpoint, json=body, **({"timeout": 100} if judged else {}))
        elapsed = (perf_counter() - started) * 1000
        if response.status_code != 200 and not (track == "answer" and response.status_code == 403):
            code = response.json().get("code")
            category = (
                code
                if code
                in {
                    "conflicting_scope",
                    "invalid_date",
                    "multiple_dates",
                    "author_unknown",
                    "file_ambiguous",
                    "batch_required",
                    "invalid_input",
                    "scope_changed",
                }
                else "other"
            )
            raise ObservationError(f"http_{response.status_code}_{category}")
        received = True
        result = response.json()
        if verify_trace:
            trace_id = result.get("trace_id")
        references(result, data, reverse)
        if track == "retrieval":
            modes = (
                ("keyword", "catalog", "hybrid") if traces is not None else ("keyword", "catalog")
            )
            if result["mode"] not in modes or len(result["hits"]) > 10:
                raise ObservationError("unexpected_retrieval")
            verify_spans(result["hits"], originals, "body")
            row = {"status": "ok", "ranked": ranked(result["hits"], reverse)}
            detail = {
                "status": result["status"],
                "mode": result["mode"],
                "documents_in_scope": result["count"],
                "returned": len(row["ranked"]),
            }
            if traces is not None:
                diag = result["diagnostics"]
                if diag["reason"] or diag["rerank_attempted"] or len(traces) > 1:
                    raise ObservationError("hybrid_incomplete")
                if traces and diag.get("dense_coverage", {}).get("total") and not diag["dense_ran"]:
                    raise ObservationError("missing_dense")
                detail["diagnostics"] = diag
                detail["top30"] = {}
                for branch in ("keyword", "dense", "fused"):
                    hits = traces[0][branch] if traces else []
                    if len(hits) != diag.get(branch + "_count", 0) or (
                        branch != "fused" and len(hits) > 30
                    ):
                        raise ObservationError("candidate_count")
                    references(hits, data, reverse)
                    verify_spans(hits, originals, "body")
                    detail["top30"][branch] = ranked(hits, reverse)
                    if branch != "fused":
                        detail[branch] = detail["top30"][branch][:10]
                if row["ranked"] != detail["top30"]["fused"][:10]:
                    raise ObservationError("fusion_mismatch")
        else:
            from tests.office_answers import convert

            verify_spans(result.get("sources", []), originals, "quote")
            row, detail = convert(result, reverse)
            if judged and "judgment" in result:
                meta = result["judgment"]
                detail["judgment"] = {k: meta[k] for k in ("action", "candidates") if k in meta}
            if detail["invalid_source"]:
                raise ObservationError("invalid_source")
            lookup = {data.documents[d]: d for d, _ in reverse.values()}
            detail["selected_documents"] = [lookup[d] for d in result.get("matched_ids", [])]
            detail["read_documents"] = [lookup[d] for d in result.get("read_ids", [])]
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        row = {"status": "failed"}
        detail = {"error": str(exc) if isinstance(exc, ObservationError) else type(exc).__name__}
    if verify_trace and received:
        detail["_trace_id"] = trace_id
    row.update(
        id=question["id"],
        latency_ms=round(elapsed if elapsed is not None else (perf_counter() - started) * 1000, 3),
    )
    return row, detail


def backend_hash(backend):
    names = sorted(
        p
        for folder in (
            backend,
            backend / "app",
            backend / "app" / "ingestion",
            backend / "prompts",
            backend / "migrations",
        )
        for p in folder.glob("*")
        if p.suffix in {".py", ".sql", ".md", ".txt", ".json"} and p.is_file()
    )
    files = {str(p.relative_to(backend.parent)): sha(p) for p in names}
    return hashlib.sha256(
        "".join(f"{v}  {k}\n" for k, v in files.items()).encode()
    ).hexdigest(), files


def usage_count(server):
    with server.connect() as conn:
        return conn.execute("SELECT count(*) FROM model_usage").fetchone()[0]


def ledger(server, offset, *, run_id=None):
    from psycopg.rows import dict_row

    with server.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
           SELECT trace_id::text,provider,model,operation,status,profile,run_id,scope,item_count,input_tokens,output_tokens,
                  cached_tokens,reasoning_tokens,error_code,attempt,
                  price_version,input_rate::float,output_rate::float,cache_rate::float,
                  total_tokens,token_source,latency_ms,estimated_cny::float,actual_cny::float
           FROM model_usage WHERE (%s::text IS NULL OR run_id=%s) ORDER BY started_at,event_id OFFSET %s""",
            (run_id, run_id, offset),
        )
        rows = cur.fetchall()
        if run_id is None:
            for item in rows:
                item.pop("trace_id")
        return rows


def events(server, offset, operation):
    from backend.app.models import LOCAL_MODEL

    rows = ledger(server, offset)
    for r in rows:
        if (
            r["run_id"] != server.settings.run_id
            or r["provider"] != "lmstudio"
            or r["model"] != LOCAL_MODEL
            or r["operation"] != operation
            or r["status"] != "success"
            or r["estimated_cny"] != 0
            or r["actual_cny"] is not None
        ):
            raise ValueError("检测到非预期模型、请求失败或费用异常")
    return rows


def usage(entries):
    def total(field):
        return (
            sum(r[field] for r in entries) if all(r[field] is not None for r in entries) else None
        )

    return {
        "calls": len(entries),
        "input_tokens": total("input_tokens"),
        "output_tokens": total("output_tokens"),
        "estimated_cny": float(sum(Decimal(str(r["estimated_cny"])) for r in entries))
        if all(r["estimated_cny"] is not None for r in entries)
        else None,
        "charged_cny": None,
    }


@contextmanager
def preserve_answers(server, output, key, observed, details, budget):
    """退出隔离服务前落盘，防止故障中断后因丢失计量而重复实调。"""
    try:
        yield
    except (Exception, KeyboardInterrupt):
        save(output / f"{key}.interrupted.json", ledger(server, 0))
        save(
            output / f"{key}-answer.interrupted.json",
            {"observations": observed, "details": details, "known_cny": str(budget.spent)},
        )
        raise


def check_recall(traces, calls):
    # retrieve 只在有检索词且资料范围非空时触发观测。仅比较调用数会漏掉未发请求的降级。
    if len(calls) != len(traces) or any(not t["dense"] for t in traces):
        raise ValueError("向量召回缺失或与计量不匹配")


def topic_pools(traces, data, reverse, originals, *, limit=20):
    pools = []
    for trace in traces:
        hits = trace["fused"][:limit]
        references(hits, data, reverse)
        verify_spans(hits, originals, "body")
        pools.append(ranked(hits, reverse))
    return pools


def record_judgment(row, detail, calls, notices, traces, config, label, data, reverse, originals):
    embeddings = measure(detail, calls, notices, row["status"], label, config)
    check_recall(traces, embeddings)
    detail["events"] = calls
    if config.get("stage") in ("M7.5", "M7.6"):
        sent = [e["candidates"] for e in notices if e["event"] == "judge_evidence"]
        counts = [e["item_count"] for e in calls if e["operation"] == "judge_evidence"]
        if [len(group) for group in sent] != counts:
            raise ValueError("判读候选与模型计量数量不一致")
        spans = [span for group in sent for span in group]
        references(spans, data, reverse)
        for span in spans:
            text = originals[span["version_id"]]
            lo, hi = span["start_char"], span["end_char"]
            if (
                not (0 <= lo < hi <= len(text))
                or hashlib.sha256(text[lo:hi].encode()).hexdigest() != span["sha256"]
            ):
                raise ValueError("判读原句无法回到白名单原件")
        detail["evidence_candidates"] = ranked(spans, reverse)
    limits = [e["limit"] for e in notices if e["event"] == "topic_window"]
    if limits:
        if (
            config.get("stage") not in ("M7.5", "M7.6")
            or len(limits) != 1
            or len(traces) != 1
            or not detail.get("intent", {}).get("rerank")
            or not 20 < limits[0] <= min(30, len(traces[0]["fused"]))
        ):
            raise ValueError("扩读记录与判读或实际候选不一致")
        detail["topic_limit"] = limits[0]
    detail["topic_pools"] = topic_pools(
        traces, data, reverse, originals, limit=limits[0] if limits else 20
    )


def collect(
    snap, output, tracks, hybrid=False, *, settings=None, pair=None, judge=False, budget=None
):
    from backend.testing import isolated_settings, live_server
    from tests.m1 import authenticated
    from tests.office_import import import_documents

    print(f"{snap.key} · 正在导入 {len(snap.documents)} 个版本", flush=True)
    options = {}
    path = output / "environment.json"
    saved = read(path) if judge or (hybrid and path.is_file()) else {}
    stage = saved.get("stage")
    if pair is not None and (not hybrid or snap.key != "dev" or tracks != ["retrieval"]):
        raise ValueError("精排实验只允许开发组双路检索")
    notices = []
    if judge:
        from backend.app.chat import load_chat

        if (
            not hybrid
            or "answer" not in tracks
            or pair is not None
            or budget is None
            or snap.key not in ("dev", "fixed")
        ):
            raise ValueError("判读需要独立双路问答轨道")
        chat = load_chat()
        config = config_for(chat, stage=stage or "M6.1")
        if any(saved["answer"].get(k) != v for k, v in config.items()) or saved[
            "stop_after_cny"
        ] != str(budget.limit):
            raise ValueError("采集时云端配置与启动检查不符")
        config["concurrency"] = concurrency(saved["answer"].get("concurrency", 1))
        options.update(
            chat=chat, planner_mode=config["planner_mode"], query_observer=notices.append
        )
    traces = None
    if hybrid:
        from backend.app.local_index import index_batch
        from backend.app.models import load_local_embedding

        lm = load_local_embedding({"LOCAL_EMBEDDING_ENABLED": "true"})
        traces = []
        options.update(embedding=lm, search_observer=traces.append)
    with ExitStack() as stack:
        # 标签由本次里程碑决定，不能随应用默认版本漂移。
        if settings is None and stage in RUN_IDS:
            isolated = stack.enter_context(isolated_settings())
            settings = replace(isolated, run_id=RUN_IDS[stage])
        if settings is not None:
            options["settings"] = settings
        server = stack.enter_context(live_server(**options))
        if settings is not None and settings != server.settings:
            raise ValueError("采集服务未使用指定的隔离库与实验标签")
        clients = {
            u: stack.enter_context(authenticated(server, u))
            for u in sorted({q["user_id"] for q in snap.questions})
        }
        data = import_documents(server, snap.documents, root=OFFICE)
        if usage_count(server):
            raise ValueError("解析和切块阶段不得调用模型")
        offset = 0
        if hybrid:
            profiles = {d["chunk_profile"] for d in data.actual.values()}
            if profiles != {server.settings.text_profile}:
                raise ValueError("实际构建与声明的切块参数不一致")
            data.diagnostics.update(chunk_profile=server.settings.text_profile)
            start = perf_counter()
            count = 0
            try:
                while n := index_batch(server.settings, lm):
                    count += n
                    if count % 128 < n:
                        print(f"{snap.key} · 本机向量 {count}", flush=True)
            except (Exception, KeyboardInterrupt):
                save(output / f"{snap.key}.interrupted.json", ledger(server, 0))
                raise
            elapsed = round((perf_counter() - start) * 1000, 2)
            calls = events(server, 0, "embedding")
            offset = len(calls)
            if count != data.diagnostics["active_chunk_count"] or count != sum(
                r["item_count"] for r in calls
            ):
                raise ValueError("向量构建、计量与发布片段数量不一致")
            data.diagnostics.update(
                model_calls=offset,
                index_ms=elapsed,
                index_calls=offset,
                index_profile=lm.profile,
                dimensions=lm.dimensions,
                batch_size=lm.batch_size,
                concurrency=lm.concurrency,
                total_ms=round(data.diagnostics["total_ms"] + elapsed, 2),
            )
            save(output / f"{snap.key}.embedding.json", calls)
        with server.connect() as conn:
            pg, vector = conn.execute(
                "SELECT current_setting('server_version'), extversion FROM pg_extension WHERE extname='vector'"
            ).fetchone()
            chunks = conn.execute(
                "SELECT b.version_id::text, c.start_char, c.end_char FROM chunks c JOIN index_builds b ON b.id=c.build_id ORDER BY c.ordinal"
            ).fetchall()
        frozen = {v: k for k, v in data.versions.items()}
        boundaries = {key: [] for key in data.versions}
        for version, start, end in chunks:
            boundaries[frozen[version]].append([start, end])
        if any(len(v) != data.actual[k]["chunk_count"] for k, v in boundaries.items()):
            raise ValueError("切块数量不一致")
        save(
            output / f"{snap.key}.import.json",
            {
                "postgres": pg,
                "pgvector": vector,
                "diagnostics": data.diagnostics,
                "boundaries": boundaries,
                "fields": {
                    name: sum(
                        data.actual[d["version_id"]]["metadata"].get(name, {}).get("value")
                        == d[name]
                        for d in snap.documents
                        if d["active"]
                    )
                    for name in ("project", "kind", "business_date")
                },
            },
        )
        originals = {
            data.versions[d["version_id"]]: (OFFICE / d["path"]).read_bytes().decode("utf-8-sig")
            for d in snap.documents
            if d["active"]
        }
        for track in tracks:
            questions = snap.track(track)
            observed, details = [], {}
            judged = judge and track == "answer"
            if judged:
                stack.enter_context(
                    preserve_answers(server, output, snap.key, observed, details, budget)
                )
                if config["concurrency"] > 1:
                    offset += parallel_answers(
                        server,
                        chat,
                        config,
                        snap,
                        questions,
                        data,
                        originals,
                        output,
                        observed,
                        details,
                        budget,
                    )
                    questions = []
            for n, q in enumerate(questions, 1):
                if judged and (output / "PAUSE").exists():
                    raise RuntimeError("已暂停问答，等待中的题目未派发")
                server.set_time(q["now"])
                reverse = {
                    data.versions[d["version_id"]]: (d["doc_id"], d["version_id"])
                    for d in snap.documents
                    if d["space_id"] == q["space_id"] and d["active"]
                }
                if hybrid:
                    traces.clear()
                notices.clear()
                row, detail = observe(
                    clients[q["user_id"]],
                    q,
                    data,
                    track,
                    reverse,
                    originals,
                    traces,
                    judged=judged,
                    review_mode=config.get("review_mode") if judged else None,
                )
                if hybrid:
                    if judged:
                        calls = ledger(server, offset)
                        record_judgment(
                            row,
                            detail,
                            calls,
                            notices,
                            traces,
                            config,
                            server.settings.run_id,
                            data,
                            reverse,
                            originals,
                        )
                    else:
                        calls = events(server, offset, "query_embedding")
                        detail["events"] = calls
                        check_recall(traces, calls)
                        if track == "answer":
                            detail["topic_pools"] = topic_pools(traces, data, reverse, originals)
                    offset += len(calls)
                row["usage"] = usage(calls if hybrid else [])
                observed.append(row)
                details[row["id"]] = detail
                if judged:
                    budget.observe(calls)
                if pair is not None:
                    offset = pair(
                        server,
                        offset,
                        clients[q["user_id"]],
                        q,
                        data,
                        reverse,
                        originals,
                        traces,
                        row,
                        detail,
                    )
                if judged and (n == 1 or n % 10 == 0):
                    print(
                        f"{snap.key} · 问答 {n}/{len(questions)} · 执行失败 {sum(x['status'] != 'ok' for x in observed)} · 本题 {row['latency_ms']:.0f} ms · 已知标价估算 {budget.spent} 元",
                        flush=True,
                    )
                if n % 50 == 0 or n == len(questions):
                    print(f"{snap.key} · {track} {n}/{len(questions)}", flush=True)
            if usage_count(server) != offset:
                raise ValueError("隔离库存在未对账模型请求")
            if hybrid and track == "retrieval":
                save(
                    output / f"{snap.key}-retrieval.top30.json",
                    {i: d.pop("top30", None) for i, d in details.items()},
                )
            save(output / f"{snap.key}-{track}.details.json", details)
            save(output / f"{snap.key}-{track}.observations.json", observed)


def _local_only(event, args):
    if event == "socket.connect":
        sock, address = args
        if sock.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in (
            "127.0.0.1",
            "::1",
        ):
            raise RuntimeError("办公集仅允许回环地址")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--stage", required=True, choices=STAGES)
    parser.add_argument(
        "--suite",
        required=True,
        choices=("dev", "main", "scale", "all", "candidates", "chunks", "rerank"),
    )
    parser.add_argument("--source", required=True, type=Path)
    args = parser.parse_args()
    cloud = uses_cloud(args.stage, args.suite)
    environment = args.output / "environment.json"
    if args.stage in RUN_IDS and environment.is_file():
        meta = read(environment)
        if meta.get("stage") != args.stage or meta.get("suite") != args.suite:
            raise ValueError("命令行阶段或评测范围与运行配置不符")
    if cloud:
        budget = CloudBudget(os.getenv("OFFICE_CNY_LIMIT", DEFAULT_LIMIT))
    else:
        sys.addaudithook(_local_only)
    if args.stage == "M3":
        if args.source.resolve().parent != ROOT / ".local" or args.source.name[:10] != "office-m3-":
            parser.error("M3 仅可使用核准的提取目录")
        sys.path.insert(0, str(args.source))
    elif args.source.resolve() != ROOT:
        parser.error("当前版本仅支持项目根目录")
    import backend

    location = Path(backend.__file__).parent.resolve()
    if location != args.source.resolve() / "backend":
        raise ValueError("后端来源不匹配")
    digest, files = backend_hash(location)
    save(args.output / "source.json", {"source_sha256": digest, "files": files})
    tracks = ["retrieval"] if args.stage == "M3" else ["retrieval", "answer"]
    # 独立采集子进程，旧阶段与候选冻结只使用旧版等权基线。
    if args.stage == "M5.5" or args.suite == "candidates":
        from backend.app import search
        from backend.app.fusion import BASELINE

        search.POLICY = BASELINE
    hybrid = args.stage in HYBRID_STAGES
    if args.suite in ("chunks", "rerank"):
        if args.stage != "M6":
            parser.error("仅 M6 使用独立实验入口")
        from tests.m6_collect import experiment

        experiment(args.suite, args.output, collect)
    if args.suite == "candidates":
        if args.stage != "M5.6":
            parser.error("仅 M5.6 开发组采集候选")
        collect(load_snapshot("dev"), args.output, ["retrieval"], True)
    if args.suite in ("main", "all", "dev"):
        for split in ["dev"] if args.suite == "dev" else ["dev", "fixed"]:
            collect(
                load_snapshot(split),
                args.output,
                tracks,
                hybrid,
                judge=cloud,
                **({"budget": budget} if cloud else {}),
            )
    if args.suite in ("scale", "all"):
        for scale in SCALES:
            collect(load_snapshot("dev", scale), args.output, ["retrieval"], hybrid)
    if backend_hash(location)[0] != digest:
        raise ValueError("评测过程中后端源码发生变化")


if __name__ == "__main__":
    main()
