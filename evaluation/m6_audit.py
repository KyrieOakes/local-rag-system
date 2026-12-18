"""复验 M6 正式全量实测。与 M5.6 的旧配置搜索和冻结审计分开。"""

import argparse
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import mean

from evaluation.e6 import REFERENCE
from evaluation.m6_board import payload, render
from evaluation.office_v1 import score
from evaluation.rrf_replay import coverage, group_ranks, load_candidates
from tests.office_report import consistent
from tests.office_source import (
    CLOCK,
    DIGEST,
    OFFICE,
    SCALES,
    load_snapshot,
    read,
    save,
    sha,
    verify,
)

DEFAULTS = {
    "chunk_profile": "structure-600-0-v1",
    "model": "text-embedding-qwen3-embedding-4b",
    "dimensions": 2560,
    "per_branch": 30,
    "fusion": REFERENCE.name,
    "navigation": False,
    "rerank": "off",
}


def verify_lock(lock, current, env):
    """只允许开发组确认过的代码、采集口径和默认全序进入正式复验。"""
    if (
        lock["dataset_sha256"] != DIGEST
        or lock["defaults"] != DEFAULTS
        or datetime.fromisoformat(lock["created_at"]) >= datetime.fromisoformat(env["created_at"])
        or lock["source_sha256"] != read(current / "source.json")["source_sha256"]
        or lock["adapters"] != env["adapters"]
        or lock["dev_top30_sha256"] != sha(current / "dev-retrieval.top30.json")
        or env["retrieval"] != {"limit": 10, "allow_cloud": False, "allow_rerank": False}
        or env["answer"] != {"allow_cloud": False, "stream": False, "feedback": False}
    ):
        raise ValueError("正式实测未复现事先锁定的开发组配置或全序")


def verify_environment(previous, current):
    expected = {
        "version": "office-v1",
        "suite": "all",
        "mode": "local",
        "clock": CLOCK,
        "timezone": "Asia/Shanghai",
        "dataset_sha256": DIGEST,
    }
    for env, stage in ((previous, "M5.6"), (current, "M6")):
        if env.get("stage") != stage or any(env.get(k) != v for k, v in expected.items()):
            raise ValueError("只接受相同快照的 M5.6 和 M6 正式全量实测")


def evidence_paths(groups, record, answer):
    """检索问句可能被问答改写或走目录，两个池分别按实际观测统计。"""
    ranks = {k: group_ranks(record[k], groups) for k in ("keyword", "dense", "fused")}
    pools = answer["topic_pools"] if answer is not None else []
    if any(len(pool) > 20 for pool in pools):
        raise ValueError("问答候选超出预算")
    observed = [group_ranks(pool, groups) for pool in pools]
    cited = group_ranks(answer["citations"], groups) if answer is not None else None
    paths = []
    for i, rank in enumerate(ranks["fused"]):
        found = ranks["keyword"][i] or ranks["dense"][i]
        if not found:
            loss = "absent"
        elif rank is None:
            loss = "deduplicated"
        elif rank <= 5:
            loss = "top5"
        elif rank <= 20:
            loss = "rank6_20"
        else:
            loss = "after20"
        paths.append(
            {
                **{name: order[i] for name, order in ranks.items()},
                "loss": loss,
                "topic": bool(pools) if answer is not None else None,
                "topic_rank": min((row[i] for row in observed if row[i]), default=None),
                "cited": cited[i] is not None if cited is not None else None,
            }
        )
    return paths


def _answers(folder, suite, key):
    name = f"{key}-answer"
    details = read(folder / f"{name}.details.json")
    rows = read(folder / f"{name}.observations.json")
    checks = read(folder / f"{name}.evidence.json")
    consistent(rows, details, suite, "answer", True)
    good = {row["id"] for row in rows if row["status"] == "ok"}
    if checks.keys() != details.keys() or any(c["invalid_source"] for c in checks.values()):
        raise ValueError("问答来源或计分行异常")
    if any("topic_pools" not in d for d in details.values()):
        raise ValueError("缺少问答检索观测")
    if any(
        len(d["topic_pools"]) != len(d["events"]) or any(not pool for pool in d["topic_pools"])
        for d in details.values()
    ):
        raise ValueError("问答主题检索和向量查询次数不一致")
    positive = [
        c for c in checks.values() if c["target"] == "answer" and c["measured"] and c["groups"]
    ]
    complete = [c for c in positive if c["all_hit"]]
    return {i: details[i] for i in good}, {
        "success": len(good),
        "failed": sorted(details.keys() - good),
        "query_calls": sum(len(d["events"]) for d in details.values()),
        "eligible": len(positive),
        "cited_coverage": mean(c["coverage"] for c in positive),
        "complete": len(complete),
        "extra": sum(bool(c["extra_spans"]) for c in complete),
    }


def _track(previous, current, snapshot, suite):
    prefix = snapshot.key
    key = prefix + "-retrieval"
    qs = {q["id"]: q["question"] for q in snapshot.track("retrieval")}
    before = load_candidates(previous, prefix, qs, REFERENCE)
    actual = load_candidates(current, prefix, qs, REFERENCE)
    old = read(previous / f"{prefix}.import.json")
    new = read(current / f"{prefix}.import.json")
    diag = new["diagnostics"]
    if (
        old["boundaries"] != new["boundaries"]
        or old["diagnostics"]["index_profile"] != diag["index_profile"]
        or diag["chunk_profile"] != DEFAULTS["chunk_profile"]
        or diag["dimensions"] != DEFAULTS["dimensions"]
    ):
        raise ValueError("原文切块或向量空间有变化，不能沿用同配置审计")
    index = read(current / f"{prefix}.embedding.json")
    if (
        len(index) != diag["index_calls"]
        or sum(e["item_count"] for e in index) != diag["active_chunk_count"]
        or any(
            e["provider"] != "lmstudio"
            or e["model"] != DEFAULTS["model"]
            or e["profile"] != "index." + diag["index_profile"]
            or e["operation"] != "embedding"
            or e["status"] != "success"
            or e["run_id"] != "M6-evaluation"
            for e in index
        )
    ):
        raise ValueError("索引调用、模型或阶段标签与实测不一致")
    rows = read(current / f"{key}.observations.json")
    details = read(current / f"{key}.details.json")
    consistent(rows, details, suite, "retrieval", True)
    branch = read(current / f"{key}.branches.json")
    scores = read(current / f"{key}.scores.json")
    answers, outcome = ({}, None) if snapshot.scale else _answers(current, suite, prefix)
    paths = {}
    totals = Counter()
    delta = Counter()
    for i, r in actual.items():
        diag = details[i]["diagnostics"]
        if diag["dense_ran"] and diag["fusion"] != REFERENCE.name:
            raise ValueError("实际融合策略不匹配")
        groups = suite.gold[i]["evidence_groups"]
        paths[i] = evidence_paths(groups, r, answers.get(i))
        for b in ("keyword", "dense", "fused"):
            if before[i][b] != r[b]:
                delta[b] += 1
            s = scores if b == "fused" else branch[b]
            m = s["rows"][i]["metrics"]
            if (
                m["invalid_source"]
                or m["privacy_leak"]
                or coverage([p[b] for p in paths[i]], 5) != m["recall_at_5"]
                or (b != "fused" and details[i][b] != r[b][:10])
            ):
                raise ValueError("单路或融合评分、来源与全序不一致")
        for p in paths[i]:
            totals[p["loss"]] += 1
            if p["topic"]:
                totals["topic"] += 1
                if p["topic_rank"]:
                    totals["in_topic"] += 1
                    totals["cited_in_topic"] += int(p["cited"])
    return {
        "queries": len(actual),
        "order_changes": dict(delta),
        "counts": dict(totals),
        "r20": mean(coverage([p["fused"] for p in v], 20) for v in paths.values()),
        "union": mean(mean(p["loss"] != "absent" for p in v) for v in paths.values()),
        "index_calls": len(index),
        "query_calls": sum(len(d["events"]) for d in details.values()),
        "answer": outcome,
        "sha256": sha(current / f"{key}.top30.json"),
    }, paths


def loss_cases(arms, dev_paths):
    """逐题保留实验回退，验证正式路径仍复现开发对照。相同题号只建一条记录。"""
    cases = {}
    for name, arm in arms.items():
        for qid, base, trial, *_ in arm["rows"]:
            if base != coverage([p["fused"] for p in dev_paths[qid]], 5):
                raise ValueError("开发组对照与正式实测不一致")
            if trial < base:
                case = cases.setdefault(qid, {"default": base, "losses": {}})
                case["losses"][name] = trial
    return cases


def run(previous, current, selection, output):
    verify()
    env = read(current / "environment.json")
    verify_environment(read(previous / "environment.json"), env)
    lock = read(selection)
    verify_lock(lock, current, env)
    stats, paths = {}, {}
    for split, scale in [("dev", None), ("fixed", None), *(("dev", s) for s in SCALES)]:
        snap = load_snapshot(split, scale)
        suite = score.load_suite(OFFICE, split, scale=scale)
        stats[snap.key], paths[snap.key] = _track(previous, current, snap, suite)
    n = sum(s["queries"] for s in stats.values())
    lines = [
        "# M6 · 两路全序与问答证据核验",
        "",
        f"已核对 {lock['created_at']} 锁定的开发组全序、后端源码和采集配置。",
        "",
        (
            f"逐题复算 {n} 次检索，核对实测前十、两路全序、实际构建、用量及原文版本。"
            "前五的遗漏分为排名 6～20、更后、去重移除和未进入任一路。下表按必要证据组计数。末两列按题平均。"
        ),
        "",
        "| 分组 | 次数 | 前五 | 6～20 | 20 后 | 去重 | 未召回 | 覆盖@20 | 两路并集 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    changes = []
    for key, d in stats.items():
        c = Counter(d["counts"])
        lines.append(
            f"| {key} | {d['queries']} | {c['top5']} | {c['rank6_20']} | {c['after20']} | "
            f"{c['deduplicated']} | {c['absent']} | {d['r20']:.2%} | {d['union']:.2%} |"
        )
        if d["order_changes"]:
            changes.append(f"{key} {d['order_changes']}")
    lines += [
        "",
        "对比 M5.6 两路和融合的全序变化 " + ("、".join(changes) or "0 次。"),
        "",
        "## 问答路径",
        "",
        (
            "只看实际走主题检索的应检索题，按当次问答的融合前二十原文区间统计。"
            "这里不含排期专用的关键词补查，也不代表逐条读过。"
            "问答规划可能改写查询或采用逐份阅读，因此前表的前二十不能代替问答候选。"
            "引用覆盖分母为有必要证据的已测应答题。额外引用的相关性需人工签核。"
        ),
        "",
    ]
    for key in ("dev", "fixed"):
        d = stats[key]
        c = Counter(d["counts"])
        a = d["answer"]
        lines.extend(
            [
                (
                    f"- {key} 问答执行成功 {a['success']}，失败 {len(a['failed'])}。"
                    f"主题检索涉及 {c['topic']} 个必要组，问答候选中有 {c['in_topic']} 组，其中 {c['cited_in_topic']} 组进入最终引用。"
                    f"引用覆盖 {a['cited_coverage']:.2%}（{a['eligible']} 题）。完全覆盖 {a['complete']} 题，其中 {a['extra']} 题含额外引用。"
                )
            ]
        )
    arms = payload(lock)
    cases = loss_cases(arms, paths["dev"])
    lines += [
        "",
        "## 增量回归",
        "",
        (
            f"开发组有 {len(cases)} 题在至少一组实验中出现前五退步。"
            "逐题重算正式默认路径，已与开发组原文对照核齐。"
            "保留[退步题号与各方案分数](regressions.json)，不改变冻结样本或计分分母。"
        ),
        "",
        "[开发组选型与证据去向交互页](index.html) · [各组核验](verification.json) · [逐题证据去向](evidence-paths.json)",
    ]
    board = render(arms, stats)
    output.mkdir(exist_ok=False, parents=True)
    save(
        output / "verification.json",
        {
            "previous": previous.name,
            "current": current.name,
            "selection_sha256": sha(selection),
            "tracks": stats,
        },
    )
    save(output / "evidence-paths.json", paths)
    save(output / "regressions.json", {"dataset_sha256": DIGEST, "split": "dev", "cases": cases})
    (output / "index.html").write_text(board, encoding="utf-8")
    (output / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    if changes:
        raise SystemExit("发现分支或融合名次变化，须另查原因")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("previous", "current", "selection", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    args = parser.parse_args()
    run(args.previous, args.current, args.selection, args.output)
