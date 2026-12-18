"""扩大授权文档和章节的导航范围，验证原文两路中没有出现的证据。"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from backend.app.fusion import _protect
from evaluation.e6 import compare, percentile, score_table
from evaluation.e6_report import _arm
from evaluation.office_v1 import score
from evaluation.office_v1.core import in_scope
from evaluation.rrf_replay import group_ranks
from tests.office_source import DIGEST, OFFICE, ROOT, load_snapshot, read, save, sha, verify


def _id(hit):
    return hit["version_id"], hit["start_char"], hit["end_char"]


def expand(raw, parents):
    pool, weight = {}, {}
    for layer, hits in enumerate([raw["fused"], *parents]):
        if len({_id(h) for h in hits}) != len(hits) or (layer and len(hits) > 30):
            raise ValueError("分层候选超限或重复")
        for rank, h in enumerate(hits, 1):
            key = _id(h)
            pool.setdefault(key, h)
            weight[key] = weight.get(key, 0) + (0.5 if layer else 1) / (5 + rank)
    # 600/0 的单版本片段不重叠。完全相同的原文坐标只保留一次。
    first = raw["dense"][:1]
    entries = [
        {
            "dense_rank": 1 if first and i == _id(first[0]) else None,
            "keyword_rank": None,
            "hit": pool[i],
        }
        for i in sorted(pool, key=lambda i: -weight[i])
    ]
    return [item["hit"] for item in _protect(entries, "dense1")]


def report(folder, capture):
    queries = {q["id"]: q for q in load_snapshot("dev").track("retrieval")}
    suite = score.load_suite(OFFICE, "dev")
    base, d = _arm(
        folder, suite, {i: q["question"] for i, q in queries.items()}, "600-0", "parents"
    )
    if d["candidates_sha256"] != sha(capture / "dev-retrieval.top30.json"):
        raise ValueError("原文候选有漂移")
    raw = read(folder / "dev-retrieval.top30.json")
    additions = read(folder / "parents.json")
    if additions.keys() != base.keys():
        raise ValueError("额外候选漏题")
    boundaries = read(folder / "dev.import.json")["boundaries"]
    variants = {"原文": base, "文档": {}, "文档和章节": {}}
    for i, r in additions.items():
        for h in r["document"] + r["section"]:
            doc = suite.documents[h["version_id"]]
            if (
                not in_scope(doc, queries[i])
                or h["doc_id"] != doc["doc_id"]
                or [h["start_char"], h["end_char"]] not in boundaries[h["version_id"]]
            ):
                raise ValueError("候选越过文档范围或不属于原文")
        variants["文档"][i] = expand(raw[i], [r["document"]])
        variants["文档和章节"][i] = expand(raw[i], [r["document"], r["section"]])
    stats, rows = compare(suite, variants)
    lines = [
        "# M6 · 同范围文档和章节语义召回",
        "",
        (
            "开发组 144 题。原文两路全序与 M6 初始实测逐题一致。"
            "每层只保留原文代表。主指标按题取平均，额外召回按组计数。"
        ),
        "",
        *score_table(stats),
        "",
    ]
    for name, layer in [("文档", "document"), ("文档和章节", "section")]:
        extra = recovered = missing = 0
        for i, hits in variants[name].items():
            extra += len(hits) - len(base[i])
            groups = suite.gold[i]["evidence_groups"]
            for a, b in zip(group_ranks(base[i], groups), group_ranks(hits, groups), strict=True):
                if a is None:
                    missing += 1
                    recovered += int(b is not None)
        ms = [r[layer + "_ms"] for r in additions.values() if layer + "_ms" in r]
        stats[name].update(
            added=extra,
            recovered=recovered,
            originally_missing=missing,
            layer_p50=percentile(ms, 0.5),
            layer_p95=percentile(ms, 0.95),
        )
        lines.extend(
            [
                (
                    f"- {name}累计增加 {extra} 条原文候选，找回 {recovered}/{missing} 组原先缺失的证据。"
                    f"本层额外查询 P50 / P95 为 {percentile(ms, 0.5)} / {percentile(ms, 0.95)} ms。"
                    f"退步题 {'、'.join(stats[name]['worse']) or '无'}。"
                )
            ]
        )
    lines += [
        "",
        (
            f"调用 {d['index_calls']} 次本机建库和 {d['query_calls']} 次查询编码，同个问题复用一次向量。"
            f"完整 HTTP P95 {d['p95']} ms，含两次聚合，不含离线名次投票。没有额外索引和外部调用。"
            "LM Studio Token 和实扣未知。"
        ),
        "",
        "[分组候选](parents.json) · [全序](orders.json) · [逐题](per-question.json) · [用量和指标](metrics.json)",
    ]
    save(folder / "orders.json", variants)
    save(folder / "metrics.json", {"stats": stats, "diagnostics": d})
    save(folder / "per-question.json", rows)
    (folder / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def run(folder, capture):
    verify()
    env = read(capture / "environment.json")
    if env["stage"] != "M6" or env["suite"] != "dev" or env["dataset_sha256"] != DIGEST:
        raise ValueError("仅允许开发组")
    folder.mkdir(exist_ok=False, parents=True)
    files = [
        Path(__file__),
        ROOT / "tests/m6_parent_capture.py",
        ROOT / "evaluation/M6分层召回补充设计.md",
        ROOT / "tests/office_collect.py",
        ROOT / "evaluation/e6_report.py",
    ]
    hashes = {p.name: sha(p) for p in files}
    save(
        folder / "manifest.json",
        {"capture": capture.name, "dataset_sha256": DIGEST, "files": hashes},
    )
    keys = ("HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "MYRAG_TEST_PASSWORD", "MYRAG_DB_PORT")
    subprocess.run(
        [sys.executable, "-B", "-m", "tests.m6_parent_capture", str(folder)],
        cwd=ROOT,
        env={k: os.environ[k] for k in keys if k in os.environ},
        check=True,
    )
    if any(sha(p) != hashes[p.name] for p in files):
        raise ValueError("采集过程中脚本或计划发生变化")
    report(folder, capture)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--capture", type=Path, required=True)
    args = parser.parse_args()
    run(args.output.resolve(), args.capture.resolve())
