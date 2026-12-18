"""从实测数值生成 E5 报告，不把复核、原文命中和答案准确性混为一个分数。"""

import json
import statistics
from pathlib import Path

from evaluation.e5 import ARMS, QUESTIONS, TYPES


def _ids(values):
    return "、".join(f"Q{k:02d}" for k in values) or "无"


def _ratio(row, hit, key):
    return f"{row[hit]}/{row[key]}" if row[key] else "—"


def _pages(data):
    times = {}
    for batch in data["rounds"][1:]:
        for sample in batch["files"]:
            for p in sample["pages"]:
                times.setdefault(p["route"], []).append(p["elapsed_ms"])
    for route, samples in times.items():
        p50 = statistics.median(samples)
        p95 = statistics.quantiles(samples, n=100, method="inclusive")[94]
        yield f"| {route} | {len(samples)} | {p50:.2f} | {p95:.2f} |"


def _by_file(data, source):
    files = [f for r in source["rounds"][1:] for f in r["files"]]
    for n, name in TYPES.items():
        group = [s for s in files if s["name"].startswith(f"PARSE-{n:02d}.")]
        cold = next(s for s in source["rounds"][0]["files"] if s["name"] == group[0]["name"])
        measured = data[n]
        cell = _ratio(measured, "cell_hits", "cells")
        lines = f"{measured['unmatched_lines']} / {measured['duplicates']}"
        ms = statistics.median(s["elapsed_ms"] for s in group)
        yield (
            f"| {measured['id']} {name} | {measured['outcome']} | {measured['edits']}/"
            f"{measured['reference_chars']} ({measured['cer']:.2%}) | "
            f"{_ratio(measured, 'key_hits', 'keys')} | {cell} | {lines} | "
            f"{measured['ocr_calls']} | {ms:.1f} | {cold['peak_mib']:.1f} |"
        )


def summary(arms, path: Path):
    final = arms["hybrid"]
    src = json.loads((path / "hybrid-probe.json").read_bytes())
    example = src["observed"]["PARSE-10.jpg"]
    info = example["metrics"]
    lines = [
        "## E5 同一批办公原件的三组对照",
        "",
        (
            "每组在新进程测一次冷启动和三次热解析，再在独立数据库跑上传、Worker、检索和原文定位。"
            "对照组只在隔离环境关闭相应步骤。每组提交相同的 9 份原件和 18 道诊断题。"
            "编号、表格位置、扫描区和否定词逐一核对。正确解析、误放行和拦截分列，文档数不包含原有文字批次。"
        ),
        "",
        "| 方案 | 正确解析 | 错误放行 | 转复核 | 关键短语 | 表格单元格 | 首条命中 | Recall@5 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for key, title in ARMS.items():
        d = arms[key]
        outcomes = d["outcomes"]
        lines.append(
            f"| [{title}](e5/{key}-live.json) | {outcomes.get('正确解析', 0)} | "
            f"{outcomes.get('错误放行', 0)} | {outcomes.get('拦截待复核', 0)} | "
            f"{_ratio(d, 'key_hits', 'keys')} | {_ratio(d, 'cell_hits', 'cells')} | "
            f"{_ratio(d, 'first', 'retrieval_count')} | {_ratio(d, 'exact', 'retrieval_count')} |"
        )
    lines.extend(
        [
            "",
            (
                "每题只有一个标注目标，前五条中须有同一文件、同一页且含指定原句的片段。"
                "关键短语不计百页 PDF 的 100 个编号，编号另按页检查。表格按行列核对，空格位必须保留。"
            ),
            "",
        ]
    )
    for key in ("layout", "hybrid"):
        d = arms[key]
        lines.append(
            f"- {ARMS[key]}相对上组新增命中 {_ids(d['improved'])}。退步 {_ids(d['regressed'])}。"
        )
    lines.extend(
        [
            "",
            "### 最终路线的逐份结果",
            "",
            "| 原件 | 结果 | 编辑数/原文字数 (CER) | 关键值 | 单元格 | 未匹配行 / 重复行 | OCR 次数 | 热中位 ms | 首轮截至此处峰值 MiB |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|",
            *_by_file(final["details"], src),
            "",
            (
                "CER 按页累计字符插入、删除和替换数，分母为标注字符数，只去空白，保留标点和表格分隔符。"
                "未匹配行包含缺行和文字不同的行。另行核对阅读顺序、页码、列、图片归属、原图边界框和转正方向。"
                "内存为进程累计峰值，不能将不同文件的峰值相加。"
            ),
            "",
        ]
    )
    blur = final["details"][10]
    if blur["status"] == "needs_review":
        amounts = [b for b in example["blocks"] if "元" in b["text"]]
        lines.append(
            "PARSE-10 的标注金额为 8,601.80 元，原件还包含「未通过」和「不得付款」。"
            f"本轮命中 {blur['key_hits']}/{blur['keys']} 个关键短语，未发布，未进入检索。"
        )
        if amounts:
            lines.append(
                f"本机识别候选为「{amounts[0]['text']}」，该行识别分数 {amounts[0]['confidence']:.3%}。"
                "行内分数无法发现漏掉的字，复核同时考虑图像质量。"
            )
        lines.extend(["复核原因　" + " ".join(blur["review"]), ""])
    lines.extend(
        [
            "### 运行开销",
            "",
            "| 方案 | 整批冷 ms | 整批热中位 ms | 峰值 MiB | 页 P50 / P95 ms | 版面页 | OCR 次数 | Worker ms | 检索中位 ms |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for k, title in ARMS.items():
        r = arms[k]
        lines.append(
            f"| [{title}](e5/{k}-probe.json) | {r['cold_ms']:.1f} | {r['warm_ms']:.1f} | "
            f"{r['rss_mib']:.1f} | {r['warm_page_p50']:.2f} / {r['warm_page_p95']:.2f} | "
            f"{r['layout_pages']} | {r['ocr_calls']} | {r['worker_ms']:.1f} | {r['retrieval_ms']:.1f} |"
        )
    routes = final["routes"]
    count = sum(routes.values())
    lines.extend(
        [
            "",
            (
                f"最终路线共 {count} 页 PDF 与独立图片，原生 {routes.get('native', 0)} 页，"
                f"整页 OCR {routes.get('page_ocr', 0)} 页，局部 OCR {routes.get('region_ocr', 0)} 页。"
                f"图片或页面触发占比 {final['ocr_pages']}/{count}。局部区域识别 {final['region_calls']} 次，"
                f"另有 Word 内嵌图 {final['figure_calls']}/{final['figures']} 次。"
                f"使用 {info.get('ocr_model', '未记录')}，检测边长 {info.get('det_limit_side', '未记录')} px。"
            ),
            "",
            (
                "百页样本使总体 P95 偏向原生页。以下按实际路线分别统计，三个热轮次的计时不能视为新增独立样本。"
                "Word 图片不计作 PDF 页。Worker 含数据库与模型初始化等额外工作，和探针的解析耗时分开看。"
            ),
            "",
            "| 热解析路线 | 页次 | P50 ms | P95 ms |",
            "|---|---:|---:|---:|",
            *_pages(src),
            "",
            "### 问答和定位",
            "",
            (
                f"混合路线有 {final['target_cited']}/{len(QUESTIONS)} 题在答案与对应引用中同时包含目标，"
                f"其中 {final['target_first']} 题首条引用即匹配。缺少目标的题目 {_ids(final['citation_misses'])}。"
                f"共检查 {final['preview_count']} 张预览，{final['sources_verified']} 条引用逐一核对版本、字符区间和原图位置，"
                f"其中 {final['non_target_sources']} 条来自标注目标以外的文件，可能含补充证据。"
            ),
            "",
            (
                "返回状态为 "
                + "、".join(f"{k} {n} 次" for k, n in final["response_status"].items())
                + "。全库范围包括被拦截的模糊原件，因此显示部分结果。"
                "这些题来自可见的格式专项，每题仅检查一项目标。缺少独立语义评分，不能把命中或引用覆盖当作答案准确率。"
            ),
            "",
            (
                f"三组共 {sum(x['model_calls'] for x in arms.values())} 次模型 HTTP 调用，"
                f"{sum(x['cloud_tokens'] for x in arms.values())} 个云端 Token。"
                "本机 OCR 按调用、页次、耗时统计。逐题记录见 [采集结果](e5/hybrid-live.json)，完整对照见 [指标](e5/metrics.json)。"
            ),
            "",
        ]
    )
    return "\n".join(lines)
