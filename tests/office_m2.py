"""复现 M2 解析和切块，采集时不接触标注。"""

import argparse
import sys
from pathlib import Path
from time import perf_counter

from backend.app import text_index
from tests.office_source import OFFICE, load_snapshot, save, sha, verify

PARSER_SHA = "ce5648d75be7043ad0d81027201b5f254268dc5a3fb9c08e7930847e2769c6bc"
PROFILES = [
    ("fixed", 300, 0),
    ("structure", 300, 0),
    ("structure", 600, 0),
    ("structure", 600, 0.1),
]


def collect(snapshot):
    spans, rows = {}, []
    for strategy, target, overlap in PROFILES:
        key = f"{strategy}-{target}-{round(overlap * 100)}"
        tokens = blocks = chunks = 0
        spans[key] = {}
        start = perf_counter()
        for doc in snapshot.documents:
            raw = (OFFICE / doc["path"]).read_bytes()
            original = raw.decode("utf-8-sig")
            parsed = text_index.parse_text(doc["relative_path"], raw)
            parts = text_index.make_chunks(
                parsed, strategy=strategy, target=target, overlap=overlap
            )
            if not parts or any(original[c.start_char : c.end_char] != c.text for c in parts):
                raise ValueError("原件定位失败")
            spans[key][doc["version_id"]] = [[c.start_char, c.end_char] for c in parts]
            blocks += len(parsed)
            chunks += len(parts)
            tokens += sum(c.token_count for c in parts)
        rows.append(
            {
                "profile": key,
                "versions": len(snapshot.documents),
                "blocks": blocks,
                "chunks": chunks,
                "estimated_units": tokens,
                "ms": round((perf_counter() - start) * 1000, 2),
            }
        )
    return rows, spans


def assess(spans, suite):
    quotes = covered = necessary = hit = 0
    failures = set()
    for qid, gold in suite.gold.items():
        for group in gold["evidence_groups"]:
            found = False
            for alt in group["alternatives"]:
                ok = any(
                    lo <= alt["start_char"] and hi >= alt["end_char"]
                    for lo, hi in spans[alt["version_id"]]
                )
                quotes += 1
                covered += int(ok)
                found |= ok
                if not ok:
                    failures.add(qid)
            if "retrieval" in suite.questions[qid]["eval_tracks"]:
                necessary += 1
                hit += int(found)
    return {
        "single_chunk": covered,
        "quotes": quotes,
        "retrieval_hit": hit,
        "retrieval_groups": necessary,
        "affected_questions": sorted(failures),
    }


def main(output):
    if sha(Path(text_index.__file__)) != PARSER_SHA:
        raise ValueError("解析器与 M2 记录不一致，不能作为原版 M2 复现")
    output.mkdir(parents=True, exist_ok=False)
    save(output / "validation.json", verify())
    results = {}
    for split in ("dev", "fixed"):
        results[split], spans = collect(load_snapshot(split))
        save(output / f"{split}.spans.json", spans)

    from evaluation.office_v1.score import load_suite
    from tests.office_source import read

    md = [
        "# M2 · 中文办公集原件与切块对照",
        "",
        "核对原 M2 [源文件摘要](../20261216-153606-基础入库/fingerprints.sha256)后，用同一份文字解析和切块实现重跑。每档读取公开划分内各个物理版本，逐段回到原件核对。先采集区间，再离线加载标注。历史修订计入工作量，只有有效版本能支持答案。",
        "",
        "| 划分 | 切块方式、目标长度、重叠百分比 | 版本 | 片段 | 估算单位 | 原句完整落入单片 | 检索题必要组可定位 | 耗时 ms |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for split, rows in results.items():
        suite = load_suite(OFFICE, split)
        spans = read(output / f"{split}.spans.json")
        for row in rows:
            row.update(assess(spans[row["profile"]], suite))
            md.append(
                (
                    "| " + split + " | {profile} | {versions} | {chunks} | {estimated_units} | "
                    "{single_chunk}/{quotes} | {retrieval_hit}/{retrieval_groups} | {ms} |"
                ).format(**row)
            )
    md += [
        "",
        "同一原句有多处可选出处时，任一处完整落入一片即覆盖该组。此处是所有片段都可见时的上限，不能当作前五名召回率。估算单位来自本地切块器，没有模型调用。耗时包括读取文件与逐段核对，每档一次，有文件缓存影响。",
        "",
        "只复现可验证的 M2 解析器。未还原整套 M2 服务、执行模型向量化或测量数据库占用。M3、M4 的实库处理包含按日期章节切分，另行记录。内部留出只做离线完整性检查。",
        "",
        "[分组数据及受影响题号](measurements.json) · [开发组区间](dev.spans.json) · [固定组区间](fixed.spans.json) · [校验](validation.json)",
        "",
        "从项目根目录激活 localrag，执行 python -B -m tests.office_m2 --output reports/M2/新的运行目录。",
    ]
    save(
        output / "measurements.json",
        {"python": sys.version.split()[0], "parser_sha256": PARSER_SHA, "results": results},
    )
    (output / "summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    main(parser.parse_args().output)
