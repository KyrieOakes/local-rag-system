"""只读取已完成的 M6 采集，逐题校验双路实测，归档独立计分。"""

from pathlib import Path

from evaluation.e6 import PLAN, REFERENCE, compare, percentile, score_table
from evaluation.office_v1 import score
from evaluation.rrf_replay import load_candidates, measure
from tests.m6_collect import ARMS, validate_events, validate_pair
from tests.office_report import consistent, indexed
from tests.office_source import CLOCK, DIGEST, OFFICE, load_snapshot, read, save, sha


def _arm(path, suite, questions, key, experiment):
    rows = read(path / "dev-retrieval.observations.json")
    detail = read(path / "dev-retrieval.details.json")
    consistent(rows, detail, suite, "retrieval", True)
    pools = load_candidates(path, "dev", questions, REFERENCE)
    snapshot = read(path / "dev.import.json")
    diag = snapshot["diagnostics"]
    index = read(path / "dev.embedding.json")
    tag = f"M6-{experiment}-{key}"
    if (
        diag["chunk_profile"] != f"structure-{key}-v1"
        or any(e["run_id"] != tag for e in index)
        or any(e["run_id"] != tag for d in detail.values() for e in d["events"])
        or diag["dimensions"] != 2560
        or diag["index_calls"] != len(index)
        or diag["active_chunk_count"] != sum(e["item_count"] for e in index)
    ):
        raise ValueError("切块、建库调用或维度不符")
    for q, record in pools.items():
        info = detail[q]
        for branch in ("keyword", "dense"):
            if info[branch] != record[branch][:10]:
                raise ValueError("两路实测名次变化")
        if record["dense"] and info["diagnostics"].get("fusion") != REFERENCE.name:
            raise ValueError("非预定融合策略")
    metrics = {}
    for branch in ("keyword", "dense"):
        metrics[branch], _ = measure(suite, branch, {q: r[branch] for q, r in pools.items()})
    metrics.update(
        indexed=indexed(suite, snapshot),
        probes=len(rows),
        p50=percentile([r["latency_ms"] for r in rows], 0.5),
        p95=percentile([r["latency_ms"] for r in rows], 0.95),
        index_ms=diag["index_ms"],
        total_ms=diag["total_ms"],
        index_calls=len(index),
        query_calls=sum(r["usage"]["calls"] for r in rows),
        active_chunks=diag["active_chunk_count"],
        active_tokens=diag["active_token_count"],
        index_profile=diag["index_profile"],
        candidates_sha256=sha(path / "dev-retrieval.top30.json"),
    )
    return {q: r["fused"] for q, r in pools.items()}, metrics


def _paired(path, reference):
    paired = read(path / "paired.json")
    rows = paired["rows"]
    if rows.keys() != reference.keys():
        raise ValueError("配对精排缺题")
    ranks, latency, model, failures = {}, [], [], []
    tokens = []
    for q, pool in reference.items():
        row = rows[q]
        applied = row["diagnostics"]["rerank_applied"]
        if not row["same_order_before_rerank"] or row["candidates"] != min(len(pool), 20):
            raise ValueError("精排前的候选变化")
        validate_pair(pool, row["ranked"], applied=applied)
        validate_events(row["events"], len(pool), applied, "M6-rerank-600-0")
        ranks[q] = row["ranked"]
        latency.append(row["latency_ms"])
        if pool:
            event = row["events"][-1]
            model.append(event["latency_ms"])
            tokens.append(event["total_tokens"])
            if not applied:
                failures.append(q)
    if not model:
        raise ValueError("没有本机精排记录")
    return ranks, {
        "initially_loaded": paired["initially_loaded"],
        "first_ms": model[0],
        "follow_p50_ms": percentile(model[1:], 0.5),
        "follow_p95_ms": percentile(model[1:], 0.95),
        "p50": percentile(latency, 0.5),
        "p95": percentile(latency, 0.95),
        "model_calls": len(model),
        "query_calls": sum(len(r["events"]) for r in rows.values()) - len(model),
        "known_tokens": sum(n for n in tokens if n is not None),
        "unknown_tokens": sum(n is None for n in tokens),
        "fallback": failures,
    }


def _rerank_text(pair):
    return [
        "",
        "## 固定候选精排",
        "",
        (
            f"逐题核对两次请求的原始两路和融合全序。每题最多 20 个候选交给 BAAI/bge-reranker-v2-m3，"
            f"返回前十。额外查询向量 {pair['query_calls']} 次，本机精排 {pair['model_calls']} 次，"
            f"保序回退 {len(pair['fallback'])} 次（{len(pair['fallback']) / pair['model_calls']:.2%}）。"
        ),
        "",
        (
            f"首个非空请求前模型{'已加载' if pair['initially_loaded'] else '未加载'}，首调 {pair['first_ms']} ms。"
            f"后续精排请求 P50 / P95 为 {pair['follow_p50_ms']} / {pair['follow_p95_ms']} ms。"
            f"开启精排的完整 HTTP P50 / P95 为 {pair['p50']} / {pair['p95']} ms。"
            f"精排已知 Token {pair['known_tokens']}，缺用量 {pair['unknown_tokens']} 次。"
        ),
        "",
        "失败并保序的题号 " + ("、".join(pair["fallback"]) or "无"),
        "",
        "[逐题精排结果与用量](600-0/paired.json)",
    ]


def report(output):
    config = read(output / "environment.json")
    if (
        config["stage"] != "M6"
        or config["split"] != "dev"
        or config["mode"] != "local"
        or config["dataset_sha256"] != DIGEST
        or config["clock"] != CLOCK
        or config["suite"] not in ("chunks", "rerank")
        or config["adapters"][PLAN.name] != sha(PLAN)
    ):
        raise ValueError("实验配置或选型约定不一致")
    suite = score.load_suite(OFFICE, "dev")
    questions = {q["id"]: q["question"] for q in load_snapshot("dev").track("retrieval")}
    paired = config["suite"] == "rerank"
    title = "E6 本机精排" if paired else "E1 与 E2 切块对照"
    variants, diagnostics = {}, {}
    lines = [
        f"# M6 · {title}",
        "",
        (
            f"office-v1 开发检索 {len(questions)} 题。冻结两路各 30 和 {REFERENCE.name}。"
            "每个独立库按原账号、批次、版本和时钟通过本机 HTTP 采集，关闭云端。"
        ),
        "",
        "| 结构切块 | BM25 | 纯向量 | 可定位组 | 片段 | 估算 Token | 入库 / 编码秒 | 索引 / 查询调用 | HTTP P50 / P95 毫秒 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for target, overlap in ARMS[:1] if paired else ARMS:
        key = f"{target}-{overlap}"
        ranks, d = _arm(output / key, suite, questions, key, config["suite"])
        variants[key] = ranks
        diagnostics[key] = d
        lines.append(
            f"| [{key}]({key}/dev.import.json) | {d['keyword']['r5']:.2%} | {d['dense']['r5']:.2%} | "
            f"{d['indexed'][0]}/{d['indexed'][1]} | {d['active_chunks']} | {d['active_tokens']} | "
            f"{d['total_ms'] / 1000:.2f} / {d['index_ms'] / 1000:.2f} | {d['index_calls']} / {d['query_calls']} | {d['p50']} / {d['p95']} |"
        )
    if len({d["index_profile"] for d in diagnostics.values()}) != 1:
        raise ValueError("向量配置变更")
    if paired:
        ranks, pair = _paired(output / "600-0", variants["600-0"])
        diagnostics["local"] = pair
        variants = {
            "关闭": {i: hits[:10] for i, hits in variants["600-0"].items()},
            "本机精排": ranks,
        }
    stats, rows = compare(suite, variants)
    lines.extend(["", "## 同题融合结果", ""])
    table = score_table(stats)
    if paired:
        # HTTP 只返回十条，不用未观测的第 11～20 条假装精排后的真实名次。
        table[0] = table[0].replace("覆盖@20", "覆盖@10")
        for mapping in [stats, *rows.values()]:
            for r in mapping.values():
                r["r10"] = r.pop("r20")
    lines.extend(table)
    for key, result in stats.items():
        if key != next(iter(stats)):
            lines.extend(["", f"- {key} 退步题 " + ("、".join(result["worse"]) or "无")])
    if paired:
        lines.extend(_rerank_text(pair))
    else:
        lines.extend(["", "## 单变量比较", ""])
        for a, b in (
            ("600-0", "300-0"),
            ("300-0", "300-10"),
            ("600-0", "600-10"),
            ("600-10", "300-10"),
        ):
            declines = [i for i in rows[b] if rows[b][i]["r5"] < rows[a][i]["r5"]]
            lines.append(
                f"- {a} → {b} 的证据 Recall@5 变化 {(stats[b]['r5'] - stats[a]['r5']) * 100:+.2f} 个百分点。"
                f"退步题 {'、'.join(declines) or '无'}。"
            )
    lines += [
        "",
        (
            "单路与融合在同次请求取数。Token 估算来自切块器。LM Studio 占位用量记未知。"
            "云 API 估算 0 元，实扣与本地电费未知。每组每题一次，耗时变化不推断为稳定提速。"
        ),
        "",
        "[环境](environment.json) · [源码清单](source.json) · [计分与诊断](metrics.json) · [逐题](per-question.json)",
    ]
    save(
        output / "metrics.json",
        {"stats": stats, "diagnostics": diagnostics, "scorer_sha256": sha(Path(__file__))},
    )
    save(output / "per-question.json", rows)
    (output / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
