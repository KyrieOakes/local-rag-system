"""M7.5 仅回放 M7 开发检索与重复规模题。默认内存复核，--output 只写新文件。"""

import argparse
import hashlib
from collections import Counter
from pathlib import Path
from statistics import mean

from backend.app.fusion import Policy, _protect, fuse
from evaluation.office_v1 import score
from evaluation.rrf_replay import FIELDS, group_ranks, load_candidates, measure, reconstruct
from tests.office_source import DIGEST, OFFICE, ROOT, SCALES, checked, read, save, sha

RUN = ROOT / "reports/M7/20261217-172810-办公集与规模"
ARCHIVE = ROOT / "reports/M7.5/20261217-180720-规模诊断/metrics.json"
POLICY = Policy(5, 50, "dense1")
# 本次离线诊断用四类输入的联合摘要复核来源。各文件摘要另列在结果中。
INPUTS = {
    "dev": "c274334aa682d0dd8171a805732f04eff2a1d9804a2358b7f5922979678cc2c6",
    "scale-100": "3960775fa757c35f017f39a69bee452b31e3395e631a4ec4c6d20c27bc6873c8",
    "scale-250": "a16bcf36874495f17f8070d051cb8752de3adbffe73ca67636a9ffba25a1ff28",
    "scale-500": "5cd69136dec2487ca938185ce8f2656cdc3a424eb3507e32f6a5d0ab658c48f4",
    "scale-1000": "af6b443f69dc9c32e107c5d07124a03cdf71f61d4b5b55401b72f459d27d28ab",
}


def load(scale=None):
    name = "dev" if scale is None else f"scale-{scale}"
    expected = INPUTS[name]
    hashes = read(checked(OFFICE, "sha256.json", DIGEST))
    files = [
        "manifest.json",
        "core.py",
        "score.py",
        "dev/documents.jsonl",
        "dev/questions.jsonl",
        "dev/gold.jsonl",
    ]
    if scale:
        files.extend(
            ["scale/manifest.json", "scale/selection.jsonl", f"scale/{scale}/documents.jsonl"]
        )
    for path in files:
        checked(OFFICE, path, hashes[path])
    sums = {}
    for kind in ("top30", "observations", "run", "scores"):
        path = RUN / f"{name}-retrieval.{kind}.json"
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"检索输入缺失或为链接 {path.name}")
        sums[path.name] = sha(path)
    blob = "".join(f"{k} {v}\n" for k, v in sorted(sums.items()))
    if hashlib.sha256(blob.encode()).hexdigest() != expected:
        raise ValueError(f"检索输入摘要改变 {name}")

    suite = score.load_suite(OFFICE, "dev", scale=scale)
    questions = {
        k: q["question"] for k, q in suite.questions.items() if "retrieval" in q["eval_tracks"]
    }
    raw = load_candidates(RUN, name, questions, POLICY)
    for i, rec in raw.items():
        for h in rec["keyword"] + rec["dense"]:
            doc = suite.documents.get(h["version_id"])
            if (
                not doc
                or doc["doc_id"] != h["doc_id"]
                or not score.in_scope(doc, suite.questions[i])
                or not 0 <= h["start_char"] < h["end_char"] <= doc["char_count"]
            ):
                raise ValueError(f"候选版本、范围或区间无效 {i}")
    run = read(RUN / f"{name}-retrieval.run.json")
    scores = read(RUN / f"{name}-retrieval.scores.json")
    if (
        len(raw) != (100 if scale else 144)
        or run["mode"] != "measured"
        or run["observations"] != read(RUN / f"{name}-retrieval.observations.json")
        or score.score_run(suite, run) != scores
        or scores["status"]["ok"] != len(raw)
        or scores["status"]["failed"]
    ):
        raise ValueError(f"分母、采集或复算不一致 {name}")
    return suite, raw, scores["rows"], sums


def support_tie(record):
    """先保留原去重结果，仅在 RRF 浮点分相同时优先两路支持，其次较差名次更好。"""
    rows = fuse(reconstruct(record["keyword"]), reconstruct(record["dense"]), Policy(5, 50))

    def order(h):
        k, d = h["keyword_rank"], h["dense_rank"]
        return (-h["score"], max(k, d) if k and d else float("inf"))

    ordered = _protect(sorted(rows, key=order), POLICY.guard)
    return [{k: h[k] for k in FIELDS} for h in ordered]


def simulate(suite, raw, baseline, strategy):
    alt = {i: strategy(rec) for i, rec in raw.items()}
    summary, scores = measure(suite, strategy.__name__, alt)
    gain, loss = [], []
    for i, ranking in alt.items():
        original = raw[i]["fused"]
        if sorted(ranking, key=row_key) != sorted(original, key=row_key):
            raise ValueError("对照篡改候选")
        before, after = baseline[i]["metrics"]["recall_at_5"], scores[i]["r5"]
        if before != after:
            (gain if after > before else loss).append(i)
    return {
        "summary": summary,
        "improved": gain,
        "worse": loss,
        "changes": {
            i: [baseline[i]["metrics"]["recall_at_5"], scores[i]["r5"]] for i in gain + loss
        },
        "changed_full": sum(alt[i] != r["fused"] for i, r in raw.items()),
        "changed_first5": sum(alt[i][:5] != r["fused"][:5] for i, r in raw.items()),
        "changed_members5": sum(
            {row_key(h) for h in alt[i][:5]} != {row_key(h) for h in r["fused"][:5]}
            for i, r in raw.items()
        ),
    }


def row_key(hit):
    return tuple(hit[k] for k in FIELDS)


def diversify(record):
    """复原此前的独立负例。保留融合和向量首位，优先不同文档，空位按原序补齐。"""
    rows = record["fused"]
    picked = {0} if rows else set()
    if record["dense"] and record["dense"][0] in rows:
        picked.add(rows.index(record["dense"][0]))
    docs = {rows[i]["doc_id"] for i in picked}
    for i, h in enumerate(rows):
        if len(picked) == 5:
            break
        if h["doc_id"] not in docs:
            picked.add(i)
            docs.add(h["doc_id"])
    for i in range(len(rows)):
        if len(picked) == 5:
            break
        picked.add(i)
    return [rows[i] for i in sorted(picked)] + [h for i, h in enumerate(rows) if i not in picked]


def diagnose(suite, raw, baseline, original_versions):
    rows = {}
    for i, rec in raw.items():
        groups = suite.gold[i]["evidence_groups"]
        ranks = [group_ranks(rec[b], groups) for b in ("keyword", "dense", "fused")]
        details = {}
        for g, k, d, f in zip(groups, *ranks, strict=True):
            source = "both" if k and d else "keyword" if k else "dense" if d else "none"
            if f:
                state = "hit" if f <= 5 else "rank"
            else:
                state = "dedup" if k or d else "outside"
            # 只描述原序中新增文档占位，不能据此重算 IDF 或推断重建索引的结果。
            old_rank = None
            if original_versions and f:
                old_rank = sum(h["version_id"] in original_versions for h in rec["fused"][:f])
            details[g["group_id"]] = {
                "state": state,
                "source": source,
                "rank": f,
                "old_rank": old_rank,
            }
        metrics = baseline[i]["metrics"]
        r5 = mean(int(g["state"] == "hit") for g in details.values())
        if r5 != metrics["recall_at_5"] or len(details) != len(groups):
            raise ValueError(f"证据组或召回不一致 {i}")
        rows[i] = {
            "task": baseline[i]["task"],
            "groups": details,
            "r5": r5,
            "doc5": metrics["document_recall_at_5"],
            "mrr10": metrics["mrr_at_10"],
        }
    return rows


def summarize(rows):
    def macro(condition):
        return mean(mean(int(condition(g)) for g in r["groups"].values()) for r in rows)

    groups = [g for r in rows for g in r["groups"].values()]
    misses = [g for g in groups if g["state"] != "hit"]
    positions = Counter()
    for g in misses:
        if g["state"] == "rank":
            f = g["rank"]
            positions[
                "6-10" if f <= 10 else "11-20" if f <= 20 else "21-30" if f <= 30 else "31+"
            ] += 1
    return {
        "questions": len(rows),
        "groups": len(groups),
        "missed_groups": len(misses),
        "affected_questions": sum(r["r5"] < 1 for r in rows),
        "r5": mean(r["r5"] for r in rows),
        "doc5": mean(r["doc5"] for r in rows),
        "mrr10": mean(r["mrr10"] for r in rows),
        "r10": macro(lambda g: g["rank"] is not None and g["rank"] <= 10),
        "r20": macro(lambda g: g["rank"] is not None and g["rank"] <= 20),
        "union": macro(lambda g: g["source"] != "none"),
        "missed_source": Counter(g["source"] for g in misses),
        "missed_rank": positions,
        "losses": {
            state: {
                "groups": sum(g["state"] == state for g in groups),
                "questions": sum(
                    any(g["state"] == state for g in r["groups"].values()) for r in rows
                ),
                "pp": 100 * macro(lambda g, state=state: g["state"] == state),
            }
            for state in ("rank", "outside", "dedup")
        },
    }


def contrast(rows):
    transitions, pp = Counter(), Counter()
    lost, gain, loss = [], [], []
    for i, a, b in rows:
        if a["groups"].keys() != b["groups"].keys() or a["task"] != b["task"]:
            raise ValueError("对照组身份变化")
        if a["r5"] != b["r5"]:
            (gain if a["r5"] < b["r5"] else loss).append(i)
        for key, old in a["groups"].items():
            new = b["groups"][key]
            label = old["state"] + "->" + new["state"]
            transitions[label] += 1
            pp[label] += 100 / len(rows) / len(a["groups"])
            if old["state"] == "hit" and new["state"] != "hit":
                lost.append(new)
    return {
        "pairs": len(rows),
        "improved": gain,
        "worse": loss,
        "net_pp": 100 * mean(b["r5"] - a["r5"] for _, a, b in rows),
        "transitions": transitions,
        "transition_pp": pp,
        "newly_lost_by_source": Counter(g["source"] for g in lost),
        "newly_lost_at_rank": Counter(str(g["rank"] or "absent") for g in lost),
        "newly_lost_in_first5_original_versions": sum(
            g["old_rank"] is not None and g["old_rank"] <= 5 for g in lost
        ),
    }


def report():
    hashes, stats, changes = {}, {}, {}
    first = versions = None
    for scale in (None, *SCALES):
        suite, raw, baseline, sums = load(scale)
        hashes.update(sums)
        if scale == 100:
            versions = set(suite.documents)
        if versions and not versions <= suite.documents.keys():
            raise ValueError("规模组不含原百份版本")
        rows = diagnose(suite, raw, baseline, versions)
        name = f"scale-{scale}" if scale else "dev"
        subsets = {"all": list(rows)}
        for i, r in rows.items():
            subsets.setdefault(r["task"], []).append(i)
        stats[name] = {
            "suite_sha256": suite.meta["suite_sha256"],
            "baseline": {t: summarize([rows[i] for i in ids]) for t, ids in subsets.items()},
            "earlier_diversity": simulate(suite, raw, baseline, diversify),
        }
        if not scale:
            stats[name]["support_tie"] = simulate(suite, raw, baseline, support_tie)
        elif scale == 100:
            first = rows
        else:
            if rows.keys() != first.keys():
                raise ValueError("规模组题号不一致")
            changes[name] = {
                t: contrast([(i, first[i], rows[i]) for i in ids]) for t, ids in subsets.items()
            }
    return {
        "run": RUN.name,
        "dataset_sha256": DIGEST,
        "report_sha256": hashes,
        "policy": POLICY.name,
        "model_calls": 0,
        "snapshots": stats,
        "versus100": changes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="写入新的 JSON 文件，默认与归档比较")
    args = parser.parse_args()
    result = report()
    if args.output is None:
        if read(ARCHIVE) != result:
            raise ValueError("当前复算与归档不一致")
        print("复算与归档一致")
    else:
        save(args.output, result)
    for name, group in result["snapshots"].items():
        r = group["baseline"]["all"]
        print(
            f"{name}  {r['questions']} 题  {r['groups']} 组  Recall@5 {r['r5']:.2%}  并集 {r['union']:.2%}"
        )


if __name__ == "__main__":
    main()
