"""只在开发组冻结候选上选型。不导入应用服务，不发起模型请求。"""

import argparse
from collections import Counter
from dataclasses import asdict
from itertools import product
from pathlib import Path
from statistics import mean
from time import perf_counter

from backend.app.fusion import BASELINE, Policy, fuse
from evaluation.office_v1 import score
from tests.office_source import DIGEST, OFFICE, ROOT, load_snapshot, read, save, sha, verify

FIELDS = ("doc_id", "version_id", "start_char", "end_char")
PLAN = ROOT / "evaluation/M5.6融合实验设计.md"


def matrix():
    return [
        Policy(k, pct, guard)
        for k, pct, guard in product(
            (60, 30, 20, 10, 5, 1), (50, 40, 30, 20, 60, None), ("off", "pool", "dense1")
        )
    ]


def pref(row):
    p = row["policy"]
    return (
        row["r5"],
        row["mrr10"],
        row["r20"],
        p["guard"] == "off",
        p["bm25_pct"] is not None,
        p["bm25_pct"] == 50,
    )


def reconstruct(rows):
    # 每个版本只允许一个活动构建，区间唯一。去掉临时库 UUID 后仍可一致回放。
    return [
        dict(h, build_id=h["version_id"], ordinal=(h["start_char"], h["end_char"])) for h in rows
    ]


def replay(record, policy, query):
    rows = fuse(reconstruct(record["keyword"]), reconstruct(record["dense"]), policy, query)
    return [{k: h[k] for k in FIELDS} for h in rows]


def group_ranks(rows, groups):
    return [
        next(
            (
                i
                for i, h in enumerate(rows, 1)
                if any(
                    h["doc_id"] == a["doc_id"]
                    and h["version_id"] == a["version_id"]
                    and h["start_char"] <= a["start_char"]
                    and h["end_char"] >= a["end_char"]
                    for a in g["alternatives"]
                )
            ),
            None,
        )
        for g in groups
    ]


def coverage(ranks, limit):
    return mean(int(r is not None and r <= limit) for r in ranks)


def load_candidates(folder, prefix, questions, policy):
    rows = read(folder / f"{prefix}-retrieval.top30.json")
    obs = read(folder / f"{prefix}-retrieval.observations.json")
    actual = {q["id"]: q["ranked"] for q in obs if q["status"] == "ok"}
    if len(obs) != len(rows) or actual.keys() != rows.keys() or rows.keys() != questions.keys():
        raise ValueError("漏题、失败或多余题号")
    for i, record in rows.items():
        for b in ("keyword", "dense"):
            branch = record[b]
            if len(branch) > 30 or len({tuple(h[k] for k in FIELDS) for h in branch}) != len(
                branch
            ):
                raise ValueError("候选超限或重复")
        if (
            record["fused"][:10] != actual[i]
            or replay(record, policy, questions[i]) != record["fused"]
        ):
            raise ValueError(f"离线与实测排序不一致 {i}")
    return rows


def measure(suite, name, rankings):
    run = dict(
        **suite.meta,
        run_id=name,
        mode="simulation",
        observations=[{"id": i, "status": "ok", "ranked": r[:10]} for i, r in rankings.items()],
    )
    result = score.score_run(suite, run)
    rows = {}
    for i, ranking in rankings.items():
        r = result["rows"][i]
        m = r["metrics"]
        ranks = group_ranks(ranking, suite.gold[i]["evidence_groups"])
        if m["invalid_source"] or m["privacy_leak"] or m["recall_at_5"] != coverage(ranks, 5):
            raise ValueError("来源或计分口径异常")
        rows[i] = {
            "r5": m["recall_at_5"],
            "mrr10": m["mrr_at_10"],
            "doc5": m["document_recall_at_5"],
            "r20": coverage(ranks, 20),
        }
    summary = {k: mean(r[k] for r in rows.values()) for k in ("r5", "mrr10", "doc5", "r20")}
    summary["tasks"] = {
        k: v["metrics"]["recall_at_5"]["mean"]
        for k, v in result["by_task"].items()
        if v["metrics"].get("recall_at_5", {}).get("n")
    }
    return dict(name=name, **summary), rows


def run(folder, output):
    verify()
    env = read(folder / "environment.json")
    top = folder / "dev-retrieval.top30.json"
    if (
        env["stage"] != "M5.6"
        or env["suite"] != "candidates"
        or env["dataset_sha256"] != DIGEST
        or sha(top) != read(folder / "capture.json")["sha256"]
    ):
        raise ValueError("仅接受原始开发组候选")
    questions = {q["id"]: q["question"] for q in load_snapshot("dev").track("retrieval")}
    raw = load_candidates(folder, "dev", questions, BASELINE)
    suite = score.load_suite(OFFICE, "dev")
    start = perf_counter()
    output.mkdir(parents=True, exist_ok=False)
    results, per_question, singles = [], {}, []
    for b in ("keyword", "dense"):
        line, per_question[b] = measure(suite, b, {i: r[b] for i, r in raw.items()})
        singles.append(line)
    for policy in matrix():
        rankings = {i: replay(r, policy, questions[i]) for i, r in raw.items()}
        line, detail = measure(suite, policy.name, rankings)
        per_question[policy.name] = detail
        changed = 0
        if policy.guard != "off":
            unguarded = Policy(policy.k, policy.bm25_pct)
            changed = sum(r != replay(raw[i], unguarded, questions[i]) for i, r in rankings.items())
        results.append(dict(line, policy=asdict(policy), protected_queries=changed))
    results.sort(key=pref, reverse=True)
    best = results[0]
    lock = {
        "capture": folder.name,
        "candidates_sha256": sha(top),
        "dataset_sha256": DIGEST,
        "plan_sha256": sha(PLAN),
        "replay_sha256": sha(Path(__file__)),
        "fusion_sha256": sha(ROOT / "backend/app/fusion.py"),
        "questions": len(raw),
        "policies": len(results),
        "winner": best,
        "baseline": BASELINE.name,
        "routes": dict(Counter(Policy(5, None).route(q)[0] for q in questions.values())),
        "elapsed_s": round(perf_counter() - start, 3),
        "model_calls": 0,
    }
    save(output / "lock.json", lock)
    save(output / "matrix.json", results)
    save(output / "singles.json", singles)
    save(output / "per-question.json", per_question)
    lines = [
        "# M5.6 开发组离线选型",
        "",
        f"冻结 {len(raw)} 题，旧版全序逐题复现。{len(results)} 种方案共用同一批候选。离线阶段模型请求为 0。胜出配置为 **{best['name']}**。",
        "",
        "名称依次表示 k、BM25 权重百分比与保护方式。dynamic 仅用题面。off 不补位，pool 保护前二十，dense1 保护向量第一进入前五。单路列在最前供对照，不参与双路选型。补位题数按全序发生变化统计。",
        "",
        "[冻结配置](lock.json) · [全部结果](matrix.json) · [逐题得分](per-question.json) · [单路](singles.json) · [预先约定](../../../evaluation/M5.6融合实验设计.md)",
        "",
        "|方案|证据 Recall@5|MRR@10|文档 Recall@5|证据覆盖@20|补位题数|",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for r in singles + results:
        lines.append(
            f"|{r['name']}|{r['r5']:.2%}|{r['mrr10']:.4f}|{r['doc5']:.2%}|{r['r20']:.2%}|{r.get('protected_queries', '—')}|"
        )
    (output / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(lock)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    run(args.capture, args.output)
