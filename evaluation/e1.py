"""E1 结构切块实验。只把原件交给解析器，标注单独解析并按原文位置评分。"""

import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import mean
from time import perf_counter

from backend.app.bm25 import scores as bm25_scores
from backend.app.text_index import keywords, make_chunks, parse_text

ROOT = Path(__file__).with_name("e1_v1")
FILES = ("api.txt", "audit.md", "decision.md", "pilot.md", "shift.txt")
VARIANTS = {
    "fixed300": ("fixed", 300, 0.0),
    "structure300": ("structure", 300, 0.0),
    "structure600": ("structure", 600, 0.0),
    "structure300_10": ("structure", 300, 0.1),
    "structure600_10": ("structure", 600, 0.1),
}
METRICS = ("recall_at_5", "mrr_at_10", "document_recall_at_5", "document_mrr_at_10")
Span = tuple[str, int, int]


def locate(sources: dict[str, str], evidence: list) -> Span:
    filename, line, quote = evidence
    lines = sources[filename].splitlines(keepends=True)
    if not quote or not 1 <= line <= len(lines) or lines[line - 1].count(quote) != 1:
        raise ValueError(f"证据未唯一对应到原文 {filename} 第 {line} 行")
    start = sum(map(len, lines[: line - 1])) + lines[line - 1].index(quote)
    return filename, start, start + len(quote)


def _contains(span: Span, evidence: Span) -> bool:
    return span[0] == evidence[0] and span[1] <= evidence[1] and span[2] >= evidence[2]


def score_hits(ranked: list[Span], gold: list[Span]) -> dict:
    """重复召回同一证据只计一次，片段必须完整覆盖标准原文。"""
    if not gold or len(set(gold)) != len(gold):
        raise ValueError("每题需要非空、不重复的标准证据")
    documents = {span[0] for span in gold}
    covered = set()
    rr = doc_rr = 0.0
    for rank, span in enumerate(ranked[:10], 1):
        if not doc_rr and span[0] in documents:
            doc_rr = 1 / rank
        for number, evidence in enumerate(gold, 1):
            if _contains(span, evidence):
                if not rr:
                    rr = 1 / rank
                if rank <= 5:
                    covered.add(number)
    top_docs = {span[0] for span in ranked[:5]}
    return {
        "recall_at_5": len(covered) / len(gold),
        "mrr_at_10": rr,
        "document_recall_at_5": len(documents & top_docs) / len(documents),
        "document_mrr_at_10": doc_rr,
        "covered": sorted(covered),
    }


def _ranker(counts, k1=1.2, b=0.75):
    # 只对片段正文做 BM25。分词方式、公式和同分排序不随切块策略改变。
    lengths = [counter.total() for counter in counts]

    def top(query):
        scores = bm25_scores(counts, lengths, keywords(query), k1, b)
        nonzero = [i for i, value in enumerate(scores) if value > 0]
        return sorted(nonzero, key=scores.__getitem__, reverse=True)[:10]

    return top


def _variant(docs, sources, questions, gold, strategy, target, overlap):
    start = perf_counter()
    rows = [
        (name, chunk)
        for name, blocks in docs.items()
        for chunk in make_chunks(blocks, strategy=strategy, target=target, overlap=overlap)
    ]
    spans = [(name, c.start_char, c.end_char) for name, c in rows]
    counts = [Counter(keywords(c.text)) for _, c in rows]
    rank = _ranker(counts)
    indexed_ms = (perf_counter() - start) * 1000

    # 独立复核每个片段的字符和行号，统计可序列化的实验索引体积。
    valid = size = 0
    for (name, chunk), span, count in zip(rows, spans, counts, strict=True):
        text = sources[name]
        first, last = chunk.start_char, chunk.end_char
        if (
            text[first:last] == chunk.text
            and text.count("\n", 0, first) + 1 == chunk.start_line
            and text.count("\n", 0, last - 1) + 1 == chunk.end_line
        ):
            valid += 1
        encoded = json.dumps([span, chunk.text, count], ensure_ascii=False, separators=(",", ":"))
        size += len(encoded.encode("utf-8")) + 1
    if valid != len(rows):
        raise ValueError("E1 片段未准确映射原文")

    scores = {}
    for q in questions:
        qid = q["id"]
        start = perf_counter()
        indices = rank(q["query"])
        elapsed = (perf_counter() - start) * 1000
        top = [spans[i] for i in indices]
        scores[qid] = {
            **score_hits(top, gold[qid]),
            "top_10": top,
            "rank_ms": round(elapsed, 4),
        }

    return {
        "strategy": strategy,
        "target": target,
        "overlap": overlap,
        "chunks": len(rows),
        "index_bytes": size,
        "estimated_tokens": sum(c.token_count for _, c in rows),
        "location_success": valid / len(rows),
        "complete_evidence": sum(
            any(_contains(span, group) for span in spans)
            for groups in gold.values()
            for group in groups
        ),
        "index_ms": round(indexed_ms, 4),
        "scores": scores,
        **{metric: mean(score[metric] for score in scores.values()) for metric in METRICS},
    }


def run() -> dict:
    files = {name: (ROOT / "fixtures" / name).read_bytes() for name in FILES}
    data = (ROOT / "questions.json").read_bytes()
    digest = hashlib.sha256(data)
    for name, raw in files.items():
        digest.update(name.encode() + b"\x00" + hashlib.sha256(raw).digest())
    start = perf_counter()
    docs = {name: parse_text(name, raw) for name, raw in files.items()}
    parse_ms = (perf_counter() - start) * 1000
    sources = {name: raw.decode("utf-8-sig") for name, raw in files.items()}
    questions = json.loads(data)
    gold = {q["id"]: [locate(sources, item) for item in q["evidence"]] for q in questions}
    if len(gold) != len(questions) or not questions:
        raise ValueError("E1 问题编号有重复或漏项")

    return {
        "dataset": {
            "version": "e1-v1",
            "sha256": digest.hexdigest(),
            "documents": len(files),
            "questions": len(questions),
            "groups": sum(map(len, gold.values())),
            "gold": gold,
            "categories": {q["id"]: q["category"] for q in questions},
        },
        "parse_ms": round(parse_ms, 4),
        "variants": {
            key: _variant(docs, sources, questions, gold, *variant)
            for key, variant in VARIANTS.items()
        },
    }


def summary(result: dict) -> str:
    ds = result["dataset"]
    rows = [
        "## E1 · 切块与证据召回",
        "",
        (
            f"独立虚构集 {ds['version']}，{ds['documents']} 份原件，{ds['questions']} 个有答案的问题，"
            f"{ds['groups']} 组证据。单进程一次离线回放，原件解析一次后共享。"
            "同一套关键词 BM25（k1=1.2，b=0.75），只索引原文，同分按文件名和起点排序。"
            "未调用模型。该结果不衡量混合检索、无答案拒答或生成质量。"
        ),
        "",
        (
            "| 策略 / 目标 / 重叠 | 证据 Recall@5 | 证据 MRR@10 | 文档 Recall@5 | 文档 MRR@10 "
            "| 片段定位成功率 | 完整证据组 | 片段数 | 索引字节 | 估算 token |"
        ),
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    variants = result["variants"]
    for v in variants.values():
        label = "固定" if v["strategy"] == "fixed" else "结构"
        rows.append(
            f"| {label} / {v['target']} / {v['overlap']:.0%} "
            f"| {v['recall_at_5']:.1%} | {v['mrr_at_10']:.3f} "
            f"| {v['document_recall_at_5']:.1%} | {v['document_mrr_at_10']:.3f} "
            f"| {v['location_success']:.1%} | {v['complete_evidence']}/{ds['groups']} "
            f"| {v['chunks']} | {v['index_bytes']} | {v['estimated_tokens']} |"
        )
    rows.extend(
        [
            "",
            (
                "以同样的前 5 或前 10 个片段计算文档与证据指标。证据要求同一片段完整覆盖对应原件中的标注范围，"
                "重复只记一次，按题平均。完整证据组统计切块后至少有一个片段可独立覆盖的组。"
                "定位按所有片段的原件字符与行号复核。索引字节为位置、文本与词频的紧凑 UTF-8 JSONL 大小，"
                "不含数据库和向量。token 以连续至多 4 个英文或数字为一单位，空格同理，换行和其他字符各一单位，"
                "仅用于比较切块开销。"
            ),
            "",
            "### 证据 Recall@5 的逐项变化",
            "",
        ]
    )
    for before, after, title in [
        ("fixed300", "structure300", "固定转结构，目标 300"),
        ("structure300", "structure600", "结构 300 转 600，无重叠"),
        ("structure300", "structure300_10", "结构 300 增加 10% 重叠"),
        ("structure600", "structure600_10", "结构 600 增加 10% 重叠"),
    ]:
        a, b = variants[before], variants[after]
        change = (b["recall_at_5"] - a["recall_at_5"]) * 100
        diff = {
            key: score["recall_at_5"] - a["scores"][key]["recall_at_5"]
            for key, score in b["scores"].items()
        }
        gain = "、".join(key for key, d in diff.items() if d > 0) or "无"
        loss = "、".join(key for key, d in diff.items() if d < 0) or "无"
        rows.append(f"- {title}，{change:+.1f} 个百分点。改善题号 {gain}，退步题号 {loss}。")
    return "\n".join(rows)


if __name__ == "__main__":
    print(summary(run()))
