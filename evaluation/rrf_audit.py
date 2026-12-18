"""M5.6 锁定之后的独立复核。只验证既定配置，不在固定组和规模组搜索参数。"""

import argparse
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from statistics import mean

from backend.app.fusion import BASELINE, Policy
from evaluation.office_v1 import score
from evaluation.rrf_replay import PLAN, coverage, group_ranks, load_candidates, replay
from tests.office_source import DIGEST, OFFICE, ROOT, SCALES, load_snapshot, read, save, sha, verify


def audit_track(old, new, prefix, policy, snapshot, suite):
    questions = {q["id"]: q["question"] for q in snapshot.track("retrieval")}
    key = prefix + "-retrieval"
    branches = read(old / f"{key}.details.json")
    old_rows = {r["id"]: r["ranked"] for r in read(old / f"{key}.observations.json")}
    before = read(old / f"{key}.scores.json")
    after = read(new / f"{key}.scores.json")
    old_import = read(old / f"{prefix}.import.json")
    new_import = read(new / f"{prefix}.import.json")
    if (
        before["snapshot_id"] != after["snapshot_id"]
        or before["snapshot_id"] != suite.meta["snapshot_id"]
        or old_import["boundaries"] != new_import["boundaries"]
        or old_import["diagnostics"]["index_profile"] != new_import["diagnostics"]["index_profile"]
    ):
        raise ValueError("快照、切块或向量配置不一致")
    raw = load_candidates(new, prefix, questions, policy)
    details = read(new / f"{key}.details.json")
    changed = Counter()
    rows = {}
    counts = Counter()
    for i, r in raw.items():
        diag = details[i]["diagnostics"]
        if (
            diag.get("rerank_attempted")
            or diag.get("reason")
            or (diag["dense_ran"] and diag["fusion"] != policy.name)
        ):
            raise ValueError("出现精排、降级或错误策略")
        groups = suite.gold[i]["evidence_groups"]
        base = replay(r, BASELINE, questions[i])
        unguarded = replay(r, Policy(policy.k, policy.bm25_pct), questions[i])
        diff = [b for b in ("keyword", "dense") if r[b][:10] != branches[i][b]]
        if base[:10] != old_rows[i]:
            diff.append("baseline")
        changed.update(diff)
        ranks = {
            b: group_ranks(hits, groups)
            for b, hits in {
                "bm25": r["keyword"],
                "dense": r["dense"],
                "k60": base,
                "unguarded": unguarded,
                "actual": r["fused"],
            }.items()
        }
        actual = coverage(ranks["actual"], 5)
        historical = before["rows"][i]["metrics"]["recall_at_5"]
        measured = after["rows"][i]["metrics"]["recall_at_5"]
        if measured != actual or historical is None:
            raise ValueError("复算与官方计分不一致")
        visible = [bool(b or d) for b, d in zip(ranks["bm25"], ranks["dense"], strict=True)]
        counts["groups"] += len(groups)
        counts["outside"] += visible.count(False)
        for old_rank, new_rank, dense_rank in zip(
            ranks["k60"], ranks["actual"], ranks["dense"], strict=True
        ):
            counts["old_miss"] += int((old_rank or 100) > 5)
            counts["new_miss"] += int((new_rank or 100) > 5)
            counts["dense1_old_miss"] += int(dense_rank == 1 and (old_rank or 100) > 5)
            counts["dense1_new_miss"] += int(dense_rank == 1 and (new_rank or 100) > 5)
        rows[i] = {
            "task": after["rows"][i]["task"],
            "ranks": ranks,
            "historical": historical,
            "baseline": coverage(ranks["k60"], 5),
            "actual": actual,
            "coverage20": coverage(ranks["actual"], 20),
            "union": mean(visible),
            "changed_top10": diff,
            "protected": unguarded != r["fused"],
        }
    summary = {
        "questions": len(rows),
        "top10_changes": dict(changed),
        "counts": dict(counts),
        "guarded": [i for i, r in rows.items() if r["protected"]],
        "gains": [i for i, r in rows.items() if r["actual"] > r["historical"]],
        "losses": [i for i, r in rows.items() if r["actual"] < r["historical"]],
        "mean": {
            k: mean(r[k] for r in rows.values())
            for k in ("historical", "baseline", "actual", "coverage20", "union")
        },
        "top30_sha256": sha(new / f"{key}.top30.json"),
    }
    return summary, rows


def audit(old, new, capture, selection, output):
    verify()
    lock = read(selection / "lock.json")
    policy = Policy(**lock["winner"]["policy"])
    if (
        lock["dataset_sha256"] != DIGEST
        or sha(PLAN) != lock["plan_sha256"]
        or lock["fusion_sha256"] != sha(ROOT / "backend/app/fusion.py")
        or lock["replay_sha256"] != sha(ROOT / "evaluation/rrf_replay.py")
        or lock["candidates_sha256"] != sha(capture / "dev-retrieval.top30.json")
        or read(new / "source.json")["files"]["backend/app/fusion.py"] != lock["fusion_sha256"]
    ):
        raise ValueError("实验冻结摘要不一致")
    for path, stage in ((old, "M5.5"), (new, "M5.6")):
        env = read(path / "environment.json")
        if env["dataset_sha256"] != DIGEST or env["stage"] != stage or env["suite"] != "all":
            raise ValueError("只接受同一数据包的两次完整实测")
    initial = read(capture / "dev-retrieval.top30.json")
    final = read(new / "dev-retrieval.top30.json")
    if initial.keys() != final.keys() or any(
        initial[i][b] != final[i][b] for i in final for b in ("keyword", "dense")
    ):
        raise ValueError("开发组候选发生漂移")
    summary = {}
    pairs = {}
    for split, scale in [("dev", None), ("fixed", None), *(("dev", s) for s in SCALES)]:
        snap = load_snapshot(split, scale)
        suite = score.load_suite(OFFICE, split, scale=scale)
        summary[snap.key], pairs[snap.key] = audit_track(old, new, snap.key, policy, snap, suite)
    if summary["dev"]["mean"]["actual"] != lock["winner"]["r5"]:
        raise ValueError("开发组实测与选型不一致")
    output.mkdir(exist_ok=False, parents=True)
    save(
        output / "verification.json",
        {
            "policy": asdict(policy),
            "selection": selection.name,
            "previous": old.name,
            "current": new.name,
            "tracks": summary,
        },
    )
    save(output / "evidence-ranks.json", pairs)
    print("正式排序逐题复现", sum(len(v) for v in pairs.values()), "次")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("old", "new", "capture", "selection", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    audit(**vars(parser.parse_args()))
