"""将已完成的 dev 本机精排实测与同题判读建议配对，离线复算。"""

import argparse
from pathlib import Path

from evaluation.e6 import REFERENCE, compare, percentile, score_table
from evaluation.office_v1 import score
from evaluation.rrf_replay import load_candidates
from tests.m61_depth import DEPTHS, TAG, validate_prefix
from tests.office_judge import PROVIDER_NAMES, cloud_run, totals
from tests.office_report import consistent
from tests.office_source import CLOCK, DIGEST, OFFICE, load_snapshot, read, save, sha, verify


def run(capture, judged, output):
    verify()
    settings = read(capture / "environment.json")
    env = read(judged / "office.json")
    if (
        settings["depths"] != list(DEPTHS)
        or settings["split"] != "dev"
        or env["suite"] != "dev"
        or not cloud_run(env)
        or any(
            x["stage"] != "M6.1" or x["clock"] != CLOCK or x["dataset_sha256"] != DIGEST
            for x in [env, settings]
        )
    ):
        raise ValueError("精排选型仅接受 M6.1 开发组和相同快照")
    suite = score.load_suite(OFFICE, "dev")
    queries = {q["id"]: q["question"] for q in load_snapshot("dev").track("retrieval")}
    pools = load_candidates(capture, "dev", queries, REFERENCE)
    if pools != load_candidates(judged, "dev", queries, REFERENCE):
        raise ValueError("两轮开发组实测的融合候选不一致")
    base = read(capture / "dev-retrieval.observations.json")
    consistent(base, read(capture / "dev-retrieval.details.json"), suite, "retrieval", True)
    ms = {r["id"]: r["latency_ms"] for r in base}
    entries = read(capture / "depths.json")
    if entries.keys() != queries.keys():
        raise ValueError("精排缺题或多题")
    detail = read(judged / "dev-answer.details.json")
    consistent(
        read(judged / "dev-answer.observations.json"),
        detail,
        suite,
        "answer",
        True,
        judged=env["answer"],
    )
    original = {q: pools[q]["fused"] for q in queries}
    advice = {q: detail[q].get("intent", {}).get("rerank") for q in queries}
    missing = [q for q, v in advice.items() if v is None and original[q]]
    intents = [e for q in queries for e in detail[q]["events"] if e["operation"] == "judge_intent"]
    planning = totals(intents)
    provider = env["answer"]["provider"]
    provider_name = PROVIDER_NAMES[provider]
    concurrency = env["answer"].get("concurrency", 1)
    plan_ms = {
        q: sum(e["latency_ms"] for e in detail[q]["events"] if e["operation"] == "judge_intent")
        for q in queries
    }
    variants = {"不精排": original}
    costs = {}
    for depth in DEPTHS:
        for optional in [False, True]:
            name = ("按建议 " if optional else "固定 ") + str(depth)
            rankings, times, spent, calls, failures = {}, [], [], [], []
            for q, pool in original.items():
                use = bool(pool) and (not optional or advice[q])
                arm = entries[q][str(depth)]
                validate_prefix(pool, arm["order"], depth, arm["applied"])
                if len(arm["events"]) != int(bool(pool)) or any(
                    e["item_count"] != min(depth, len(pool))
                    or e["run_id"] != TAG
                    or e["model"] != "BAAI/bge-reranker-v2-m3"
                    or e["operation"] != "rerank"
                    or e["provider"] != "local_rerank"
                    or e["scope"] != "evaluation"
                    or e["estimated_cny"] != 0
                    or e["actual_cny"] is not None
                    or e["status"] != ("success" if arm["applied"] else "failed")
                    for e in arm["events"]
                ):
                    raise ValueError("精排前缀与计量不一致")
                rankings[q] = arm["order"] if use else pool
                extra = arm["elapsed_ms"] if use else 0
                if use:
                    spent.append(extra)
                    calls.extend(arm["events"])
                    if not arm["applied"]:
                        failures.append(q)
                times.append(ms[q] + extra + (plan_ms[q] if optional else 0))
            variants[name] = rankings
            amounts = [c["total_tokens"] for c in calls]
            costs[name] = {
                "calls": len(calls),
                "failures": failures,
                "p50": percentile(spent, 0.5),
                "p95": percentile(spent, 0.95),
                "replay_ms_p95": percentile(times, 0.95),
                "tokens": sum(amounts) if None not in amounts else None,
            }
    stats, rows = compare(suite, variants)
    output.mkdir(exist_ok=False, parents=True)
    save(
        output / "measurement.json",
        {
            "quality": stats,
            "costs": costs,
            "advice": advice,
            "without_advice": missing,
            f"{provider}_intent": planning,
            "answer_concurrency": concurrency,
            "rows": rows,
            "capture": capture.name,
            "dev": judged.name,
            "depths_sha256": sha(capture / "depths.json"),
            "intent_sha256": sha(judged / "dev-answer.details.json"),
            "planner_p95": percentile(list(plan_ms.values()), 0.95),
        },
    )
    lines = [
        f"# M6.1 · 开发组本机精排深度与按需选择 · {provider_name} 问答并发 {concurrency}",
        "",
        (
            f"开发组 {len(queries)} 题。{provider_name} 意图判断建议 {sum(bool(x) for x in advice.values())} 题精排。"
            "检索逐题执行，按冻结顺序汇总。"
            f"有候选但无建议 {len(missing)} 题，回放保留原序。"
            f"先核验两轮完整候选顺序，保留前缀之后全部原序。首轮精排权重已加载状态为 {settings['initially_loaded']}。"
        ),
        "",
        *score_table(stats),
        "",
        "| 方案 | 采用的精排次数 | 失败 | 精排段 P50 / P95 ms | 总耗时回放 P95 ms | 精排 Token |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, c in costs.items():
        lines.append(
            f"| {name} | {c['calls']} | {len(c['failures'])} | {c['p50']} / {c['p95']} | {c['replay_ms_p95']} | {c['tokens'] if c['tokens'] is not None else '未知'} |"
        )
    lines += [
        "",
        (
            f"基线检索 HTTP P95 为 {percentile(list(ms.values()), 0.95)} ms。每道题的四种前缀轮转调用同一个本机 BGE，"
            "对相同问题与候选各做一次真实精排。按建议的各行复用这些结果，没有额外发模型请求。"
            "总耗时是同题检索、精排段以及按需组的意图请求相加后取分位数，未含判断以外的问答步骤，不能用作在线 P95。"
        ),
        "",
        (
            "前五内部重排只能改变次序。上表只衡量检索，不说明问答正确。固定组不用于选型。"
            f"本机精排估算零元。按建议回放复用本次开发组问答中的 {provider_name} 意图判断，"
            f"共 {planning['calls']} 次，其中失败 {planning['failures']} 次，已知估算 {planning['known_cny']:.8f} 元，"
            f"缺价 {planning['unpriced']} 次，实扣未知。费用不重复累计。逐题变化见[实测与回放](measurement.json)。"
        ),
        "",
        f"[原始顺序与用量](../{capture.name}/depths.json) · [判读建议](../{judged.name}/dev-answer.details.json)",
    ]
    (output / "summary.md").write_text("\n".join(lines) + "\n")
    print(output / "summary.md")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("capture", "judged", "output"):
        p.add_argument("--" + arg, type=Path, required=True)
    run(**vars(p.parse_args()))
