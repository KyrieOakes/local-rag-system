"""单独复现 M5 选型。仅用于虚构样例，Docling 为可选的 Word 比较组。"""

import argparse
import hashlib
import json
import os
import statistics
import subprocess
import sys
import unicodedata
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from time import perf_counter

from evaluation.e5 import _gold, cases, grade, normal
from evaluation.e5_probe import _ms, _offline, _peak, probe
from evaluation.parse.check import ROOT, validate

SIZES = (1536, 1280, 1024, 960, 768)
WORD = ("docling", "ooxml", "ooxml_ocr")


def _word(name):
    source = ROOT / cases()[8]["path"]
    start = perf_counter()
    if name == "docling":
        from docling.document_converter import DocumentConverter, InputFormat

        converter = DocumentConverter(allowed_formats=[InputFormat.DOCX])
        packages = {k: version(k) for k in ("docling", "docling-core", "docling-parse")}

        def convert():
            result = converter.convert(source)
            if result.status.value != "success":
                raise ValueError("Docling 未能完成转换")
            items = [item for item, _ in result.document.iterate_items()]
            return {
                "items": len(items),
                "anchored": sum(bool(p.prov) for p in items),
                "kinds": [str(p.label) for p in items],
                "cells": [[c.text for c in row] for row in result.document.tables[0].data.grid],
                "text": result.document.export_to_markdown(),
            }
    else:
        from backend.app.ingestion.projection import versions
        from backend.app.ingestion.word import parse_docx

        packages = versions()

        def convert():
            doc = parse_docx(source.read_bytes(), hybrid=name == "ooxml_ocr")
            return {
                "items": len(doc.parts),
                "anchored": sum(
                    bool(p.locator.get("paragraph") or p.locator.get("row")) for p in doc.parts
                ),
                "kinds": [p.kind for p in doc.parts],
                "cells": [p.cells for p in doc.parts if p.kind == "table_row"],
                "text": "\n".join(p.text for p in doc.parts),
            }

    setup = _ms(start)
    times, results = [], []
    for _ in range(4):
        start = perf_counter()
        sample = convert()
        times.append(_ms(start))
        results.append(sample)
    data = results[-1]
    matrix = cases()[8]["expect"]["blocks"][2]["rows"]
    return {
        "name": name,
        "packages": packages,
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "setup_ms": setup,
        "samples_ms": times,
        "warm_ms": statistics.median(times[1:]),
        "peak_mib": round(_peak(), 2),
        "stable": all(x == data for x in results),
        "table_exact": data["cells"] == matrix,
        "figure_text": "待补发5台" in normal(data["text"]),
        "items": data["items"],
        "anchored": data["anchored"],
        "kinds": data["kinds"],
    }


def _scans():
    """额外压力样本由原件渲染到内存，不改动冻结集或计入正式分数。"""
    from PIL import Image

    from backend.app.ingestion.pdf import parse_pdf, render_page

    results = []
    for n in (3, 6, 7):
        case = cases()[n]
        scan = BytesIO()
        with Image.open(BytesIO(render_page((ROOT / case["path"]).read_bytes(), 1))) as img:
            img.convert("RGB").save(scan, "PDF", resolution=144, quality=95)
        parsed = parse_pdf(scan.getvalue())
        actual = normal("".join(p.text for p in parsed.parts))
        expected = normal("".join(_gold(case["expect"])[0]))
        results.append(
            {
                "case": case["id"],
                "exact": actual == expected,
                "nfkc": unicodedata.normalize("NFKC", actual)
                == unicodedata.normalize("NFKC", expected),
                "review": parsed.review,
                "ocr_calls": sum(p["ocr_calls"] for p in parsed.pages),
            }
        )
    return results


def _size(side):
    from backend.app.ingestion import ocr

    # 一次性子进程内切换，避免前一组已加载的模型和峰值内存污染本组。
    ocr.DETECT_SIDE = side
    inputs = cases()
    data = probe("hybrid", [ROOT / c["path"] for c in inputs.values()], rounds=2)
    grades = {}
    for n, c in inputs.items():
        observed = data["observed"][Path(c["path"]).name]
        if observed["metrics"].get("ocr_calls"):
            assert observed["metrics"]["det_limit_side"] == side
        grades[n] = grade(c, observed, observed["quality"] == "ok")
    data.pop("observed")
    return {"size": side, "measure": data, "grades": grades, "scans": _scans()}


def _child(name):
    sys.addaudithook(_offline)
    if name in WORD:
        return _word(name)
    return _size(int(name))


def _summary(rows):
    lines = [
        "# M5 本地解析工具对照",
        "",
        "## Word 路线",
        "",
        (
            "同一份 PARSE-08，在三个新进程中各运行 4 次，首轮与后 3 次中位数分开。"
            "启动只计导入与初始化。每种工具的内容单元定义不同，定位列只检查工具直接给出的字段。"
        ),
        "",
        "| 路线 | 启动 ms | 首轮 ms | 热中位 ms | 峰值 MiB | 有定位的单元 | 表格一致 | 读出截图数字 |",
        "|---|---:|---:|---:|---:|---:|---|---|",
    ]
    for name, title in zip(WORD, ("Docling 默认 DOCX", "OOXML", "OOXML 加截图 OCR"), strict=True):
        r = rows[name]
        lines.append(
            f"| [{title}]({name}.json) | {r['setup_ms']:.1f} | {r['samples_ms'][0]:.1f} | "
            f"{r['warm_ms']:.1f} | {r['peak_mib']:.1f} | {r['anchored']}/{r['items']} | "
            f"{'是' if r['table_exact'] else '否'} | {'是' if r['figure_text'] else '否'} |"
        )
    lines.extend(
        [
            "",
            (
                "Docling 检查每项的 prov，OOXML 检查原段号或表格行号。Docling 的图片占位与表格均保留，"
                "本例默认输出缺少直接对应的段落定位和截图内数值。项目保留可寻址的 OOXML 正文，对内嵌图单独识别。"
                "本次仅比较一个 Word 文件，没有检验 Docling 其他配置或 PDF 管线。"
            ),
            "",
            "## 本地 OCR 检测边长",
            "",
            (
                "各设置分别在新进程完成相同 9 个样本，6 次 OCR 为一轮。峰值为整进程在附加扫描实验前的峰值，含依赖。"
                "热耗时取 2 轮中位数。另把电子、双栏、表格的第 1 页渲染成 144 dpi 图像 PDF，"
                "单独检查这三张同源扫描件。通过复核门槛和正文匹配分栏报告。"
            ),
            "",
            "| 检测上限 px | 9 项达标 | 热整批 ms | 峰值 MiB | 扫描件严格匹配 | 仅宽窄等规范化后匹配 | 无需复核 |",
            "|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for size in SIZES:
        item = rows[str(size)]
        trial, scans = item["measure"], item["scans"]
        lines.append(
            f"| [{size}]({size}.json) | {sum(g['passed'] for g in item['grades'].values())}/9 | "
            f"{trial['warm_median_ms']:.1f} | {trial['rss_mib']:.1f} | "
            f"{sum(x['exact'] for x in scans)}/3 | {sum(x['nfkc'] for x in scans)}/3 | "
            f"{sum(not x['review'] for x in scans)}/3 |"
        )
    lines.extend(
        [
            "",
            (
                "正式 9 项逐页只去空白，含 1 项须有识别与定位后转复核。附加表格扫描件的括号全半角存在差异，"
                "NFKC 列仅供诊断，不影响正式结果。较小输入触发了额外复核。1024 px 为本批控制内存与复核量的选择，"
                "小样本无法估计真实扫描件错误率。内存、耗时受机器与缓存影响。"
            ),
            "",
            (
                "使用 localrag 可选依赖 backend/requirements-compare.txt。运行 make report-m5-tools 生成新目录。"
                "每个子进程阻止 Python 套接字连接并关闭自动联网，未使用模型 API。"
            ),
            "",
        ]
    )
    return "\n".join(lines)


def collect(out):
    validate()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError("报告目录已含文件")
    base = Path(sys.prefix)
    env = {
        **os.environ,
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "PYTHONNOUSERSITE": "1",
    }
    for key, path in (
        ("HF_HOME", "var/cache/huggingface"),
        ("XDG_CACHE_HOME", "var/cache"),
        ("DOCLING_ARTIFACTS_PATH", "share/myrag/docling"),
        ("TMPDIR", "var/tmp"),
        ("TORCH_HOME", "var/cache/torch"),
        ("MPLCONFIGDIR", "var/cache/matplotlib"),
    ):
        location = base / path
        location.mkdir(exist_ok=True, parents=True)
        env[key] = str(location)
    rows = {}
    for key in (*WORD, *map(str, SIZES)):
        path = out / f"{key}.json"
        print("选型", key, flush=True)
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "evaluation.e5_tools",
                "--child",
                key,
                "--output",
                str(path),
            ],
            check=True,
            timeout=300,
            env=env,
        )
        rows[key] = json.loads(path.read_bytes())
    assert len({rows[k]["source_sha256"] for k in WORD}) == 1
    assert all(rows[k]["stable"] for k in WORD)
    assert all(rows[str(s)]["measure"]["stable_blocks"] for s in SIZES)
    (out / "summary.md").write_text(_summary(rows), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", choices=[*WORD, *map(str, SIZES)], help=argparse.SUPPRESS)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("请启用断言。")
    if args.child:
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(_child(args.child), stream, ensure_ascii=False, indent=2)
    else:
        collect(args.output)


if __name__ == "__main__":
    main()
