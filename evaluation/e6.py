"""M6 开发组分层回放和各实验共用的独立计分。"""

import argparse
from math import ceil
from pathlib import Path
from statistics import mean
from time import perf_counter

from backend.app.fusion import Policy, fuse
from backend.app.search_scope import extract_metadata, make_scoped_chunks
from backend.app.text_index import parse_text
from evaluation.m6_navigation import navigate
from evaluation.office_v1.core import in_scope
from evaluation.rrf_replay import FIELDS, load_candidates, measure, reconstruct
from tests.office_source import DIGEST, OFFICE, ROOT, load_snapshot, read, save, sha, verify

PLAN = ROOT / "evaluation/M6检索实验设计.md"
REFERENCE = Policy(5, 50, "dense1")


def percentile(samples, p):
    return round(sorted(samples)[ceil(p * len(samples)) - 1], 3) if samples else None


def compare(suite, variants):
    stats, metrics = {}, {}
    expected = {k for k, q in suite.questions.items() if "retrieval" in q["eval_tracks"]}
    for name, rankings in variants.items():
        if rankings.keys() != expected:
            raise ValueError("实验缺题或有额外记录")
        stats[name], metrics[name] = measure(suite, name, rankings)
    ref = next(iter(variants))
    for name, rows in metrics.items():
        base = metrics[ref]
        for direction, sign in [("better", 1), ("worse", -1)]:
            stats[name][direction] = [i for i in rows if sign * (rows[i]["r5"] - base[i]["r5"]) > 0]
        stats[name]["same"] = len(rows) - len(stats[name]["better"]) - len(stats[name]["worse"])
    return stats, metrics


def score_table(stats):
    lines = [
        "| 方案 | 证据 Recall@5 | 文档 Recall@5 | MRR@10 | 证据覆盖@20 | 改善 / 退步 / 持平 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, r in stats.items():
        lines.append(
            f"| {name} | {r['r5']:.2%} | {r['doc5']:.2%} | {r['mrr10']:.4f} | {r['r20']:.2%} | "
            f"{len(r['better'])} / {len(r['worse'])} / {r['same']} |"
        )
    return lines


def _render(snapshot, capture):
    """只读开发组白名单原件。按真实切块边界恢复标题路径，不使用标签或标准答案。"""
    boundaries = read(capture / "dev.import.json")["boundaries"]
    chunks = {}
    for d in snapshot.documents:
        if not d["active"]:
            continue
        version = d["version_id"]
        title = Path(d["relative_path"]).name
        blocks = parse_text(title, (OFFICE / d["path"]).read_bytes())
        meta = extract_metadata(blocks, d["relative_path"])
        parts = make_scoped_chunks(blocks, meta, target=600)
        if [[c.start_char, c.end_char] for c in parts] != boundaries[version]:
            raise ValueError("原件重建的切块区间与实测不一致")
        for c in parts:
            chunks[version, c.start_char, c.end_char] = (d, c, title)
    return chunks


def _rank(snapshot, capture):
    questions = {q["id"]: q for q in snapshot.track("retrieval")}
    raw = load_candidates(
        capture, "dev", {i: q["question"] for i, q in questions.items()}, REFERENCE
    )
    chunks = _render(snapshot, capture)
    variants = {"原文": {i: r["fused"] for i, r in raw.items()}, "文档": {}, "文档和章节": {}}
    times = {}
    for i, record in raw.items():
        q = questions[i]
        hits = fuse(reconstruct(record["keyword"]), reconstruct(record["dense"]), REFERENCE)
        for h in hits:
            d, c, title = chunks[h["version_id"], h["start_char"], h["end_char"]]
            if not in_scope(d, q) or d["doc_id"] != h["doc_id"]:
                raise ValueError("候选不在当前授权版本或题面范围内")
            h.update(title=title, heading_path=c.heading_path, body=c.text)
        times[i] = {}
        for name in ("文档", "文档和章节"):
            t = perf_counter()
            ordered = navigate(hits, q["question"], sections=name == "文档和章节")
            times[i][name] = round((perf_counter() - t) * 1000, 4)
            if sorted(map(id, ordered)) != sorted(map(id, hits)):
                raise ValueError("导航改变了原文集合")
            variants[name][i] = [{k: h[k] for k in FIELDS} for h in ordered]
    return variants, times


def run(capture, reference, output):
    verify()
    config = read(capture / "environment.json")
    previous = read(reference / "environment.json")
    top = "dev-retrieval.top30.json"
    if (
        config["stage"] != "M6"
        or config["suite"] != "dev"
        or previous["stage"] != "M5.6"
        or config["dataset_sha256"] != DIGEST
        or previous["dataset_sha256"] != DIGEST
        or sha(capture / top) != sha(reference / top)
    ):
        raise ValueError("只接受复现 M5.6 全序的 M6 开发组实测")
    variants, times = _rank(load_snapshot("dev"), capture)
    # 完整排序在评分前锁定并写出。隔离计分，禁止落盘原件、问题或摘要。
    output.mkdir(exist_ok=False, parents=True)
    save(output / "orders.json", variants)
    save(output / "timing.json", times)
    from evaluation.office_v1 import score

    stats, rows = compare(score.load_suite(OFFICE, "dev"), variants)
    save(output / "metrics.json", stats)
    save(output / "per-question.json", rows)
    save(
        output / "manifest.json",
        {
            "capture": capture.name,
            "reference": reference.name,
            "candidates_sha256": sha(capture / top),
            "plan_sha256": sha(PLAN),
            "dataset_sha256": DIGEST,
            "orders_sha256": sha(output / "orders.json"),
            "script_sha256": sha(Path(__file__)),
            "navigation_sha256": sha(Path(__file__).with_name("m6_navigation.py")),
            "calls": 0,
        },
    )
    lines = [
        "# M6 · E6 分层导航",
        "",
        (
            f"开发组 {len(times)} 题，使用 [本机实测](../{capture.name}/summary.md) 的冻结候选。"
            "逐题复原两路全序和标题路径，与上阶段两个分支及融合排序完全一致。"
            "摘要取自同一授权候选内的标题、章节和开头原句，仅向原文代表投票，保留向量首位保护。"
        ),
        "",
        *score_table(stats),
        "",
        (
            "按题与原文顺序配对。以下为单次离线增量耗时，不含解析、原始 HTTP 检索与计分。"
            "无新增索引、持久化摘要或模型调用。"
        ),
        "",
    ]
    for name in ("文档", "文档和章节"):
        samples = [t[name] for t in times.values()]
        lines += [
            (
                f"- {name}平均 {mean(samples):.2f} ms，P95 {percentile(samples, 0.95)} ms。"
                f"退步题 {'、'.join(stats[name]['worse']) or '无'}。"
            )
        ]
    lines += [
        "",
        "[全序](orders.json) · [逐题指标](per-question.json) · [耗时](timing.json) · [摘要核验](manifest.json)",
    ]
    (output / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("capture", "reference", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    run(args.capture, args.reference, args.output)
