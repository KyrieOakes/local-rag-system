"""从项目根目录运行 python -m tests.run_m1 --output reports/M1/<新目录>。"""

import argparse
import hashlib
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import traceback
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from zoneinfo import ZoneInfo

from tests.e0 import fault_checks, measure_batch
from tests.m1 import BASELINE, DATASETS, MANIFEST, observe


def save(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def environment():
    root = Path(__file__).resolve().parents[1]
    code = hashlib.sha256()
    for folder in ("backend", "tests"):
        for file in sorted((root / folder).rglob("*")):
            if file.suffix in {".py", ".sql", ".txt"} and file.is_file():
                code.update(file.relative_to(root).as_posix().encode() + b"\0")
                code.update(hashlib.sha256(file.read_bytes()).digest())
    return {
        "started": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "clock": MANIFEST["now"],
        "timezone": MANIFEST["timezone"],
        "platform": platform.platform(),
        "logical_cpus": os.cpu_count(),
        "python": platform.python_version(),
        "packages": {name: version(name) for name in ["fastapi", "httpx", "uvicorn", "psycopg"]},
        "backend_tests_sha256": code.hexdigest(),
        "baseline_version": MANIFEST["version"],
        "manifest_sha256": hashlib.sha256((BASELINE / "manifest.json").read_bytes()).hexdigest(),
        "fixture_list_sha256": hashlib.sha256((BASELINE / "sha256.json").read_bytes()).hexdigest(),
    }


def collect_e0(live_server, rounds, results):
    for mode in ("timing", "memory"):
        for index in range(rounds):
            for workers in (1, 3) if index % 2 == 0 else (3, 1):
                with live_server() as server:
                    run = measure_batch(server, workers, memory=(mode == "memory"))
                results[mode].append({"round": index + 1, **run})
    with live_server() as server:
        results["faults"] = fault_checks(server)


def e0_summary(results):
    sample = results["timing"][0]
    total = sample["file_count"]
    counts = sample["counts"]
    success = counts["received"] + counts["reused"]
    faults = results["faults"]
    lines = [
        (
            f"每批同一组 {total} 份虚构文本，共 {sample['size_bytes']:,} 字节。"
            f"每批成功 {success}/{total}（{success / total:.0%}），其中新接收 {counts['received']} 份、"
            f"复用 {counts['reused']} 份。预期拒绝损坏资料 {counts['failed']} 份，非预期失败 0 份。"
            f"{success}/{success} 份有效原件逐字节一致，额外创建的版本数为 0。"
        ),
        "",
        (
            "| 并发上限 | 实测同时在途 PUT 峰值 | 计时 / 内存批次 | 批次 P50 / P95（ms） | "
            "最短至最长（ms） | Python 峰值中位数与范围（KiB） |"
        ),
        "|---|---:|---:|---:|---:|---:|",
    ]
    medians = []
    for n in (1, 3):
        measured = [r for r in results["timing"] if r["workers"] == n]
        times = sorted(r["batch_ms"] for r in measured)
        peaks = [r["python_peak_bytes"] / 1024 for r in results["memory"] if r["workers"] == n]
        simultaneous = max(r["peak_client_puts"] for r in measured)
        p95 = times[math.ceil(0.95 * len(times)) - 1]
        medians.append(statistics.median(times))
        lines.append(
            f"| {n} | {simultaneous} | {len(times)} / {len(peaks)} | {medians[-1]:.2f} / {p95:.2f} "
            f"| {min(times):.2f}–{max(times):.2f} | {statistics.median(peaks):.1f}"
            f"（{min(peaks):.1f}–{max(peaks):.1f}） |"
        )
    before, after = medians
    reduction = f"{(before - after) / before:.1%}" if before else "不适用"
    lines += [
        "",
        f"3 并发相对串行的中位数差值为 {after - before:+.2f} ms，相对降幅为 {reduction}。",
        "",
        (
            "按轮交替两组次序，各用新数据库模式和临时目录，预先上传首份有效资料。"
            "计时从创建批次前到最后一次读取批次结束，包含各项 PUT，排除建库、预热与事后核验。"
            "在途数由客户端统计。P95 取按时延升序排列后第 ⌈0.95 × 批次数⌉ 个值，"
            "少于 20 批时等于最大值。内存轮独立运行 tracemalloc，统计客户端与 API 合计 Python "
            "分配峰值，不含 PostgreSQL、原生内存、浏览器或预热。内存轮不计入耗时。"
        ),
        "",
        (
            f"另一次故障演练中，请求断流后为 {faults['interrupted_status']}，尚未入库。"
            f"原位置重传一次恢复，重复提交一次未新增版本。两路同时替换，一路成功，另一路返回 "
            f"{faults['conflict']}，最终 {faults['final_documents']} 份资料、{faults['final_versions']} 个版本。"
            "小文件和少量轮次只反映这次本机表现，保留串行对照，继续观察并发收益。"
        ),
    ]
    return lines


def failure(exc):
    # 不把连接串、令牌或本机目录写入报告。
    frame = traceback.extract_tb(exc.__traceback__)[-1]
    return f"{type(exc).__name__} ({Path(frame.filename).name}:{frame.lineno})"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    if not __debug__ or args.rounds < 1:
        parser.error("请使用未关闭 assert 的 Python，并且至少执行一轮")
    out = args.output
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error("报告目录必须为空，请为本次运行使用独立目录")

    from backend.testing import live_server

    checker = [sys.executable, str(BASELINE / "check.py")]
    subprocess.run(checker, check=True)
    meta = environment()
    rows, snapshots, errors = {}, {}, {}
    for case_id in DATASETS:
        try:
            with live_server() as server:
                if "postgresql" not in meta:
                    with server.connect() as conn:
                        pg, vector = conn.execute(
                            "SELECT current_setting('server_version'), "
                            "(SELECT extversion FROM pg_extension WHERE extname='vector')"
                        ).fetchone()
                        assert vector, "测试库缺少向量扩展"
                        meta.update(postgresql=pg, pgvector=vector)
                row, audit = observe(server, case_id)
            rows[case_id], snapshots[case_id] = row, audit
        except Exception as exc:  # noqa: BLE001 — 保留脱敏诊断，继续收集其余独立用例并在末尾失败。
            errors[case_id] = failure(exc)
            print(case_id, errors[case_id], file=sys.stderr)
    save(out / "environment.json", meta)
    save(out / "snapshots.json", snapshots)
    measured = out / "observed.json"
    save(measured, {"version": MANIFEST["version"], "observations": rows})
    check = subprocess.run(
        [*checker, "--phase", "1", "--results", str(measured)],
        capture_output=True,
        text=True,
        check=False,
    )
    diagnostics = check.stdout + check.stderr
    print(diagnostics, end="")
    (out / "checker.txt").write_text(diagnostics, encoding="utf-8")
    target = (
        f"运行时间 {meta['started']}，{meta['platform']}，Python {meta['python']}。"
        f"测试时钟固定于 {meta['clock']}，导入各文件时按清单调整。"
    )
    database = (
        f"环境检测到 PostgreSQL {meta['postgresql']} 和 pgvector {meta['pgvector']}。"
        if "postgresql" in meta
        else "未确认数据库环境，详见下方失败信息。"
    )
    summary = [
        "# M1 · 原件接收与资料隔离",
        "",
        target + database,
        "",
        "## 冻结业务验收",
        "",
        (
            f"阶段 1 应跑 {len(DATASETS)} 项，每题一次。通过本地真实 HTTP 采集 {len(rows)} 项，"
            f"缺少 {len(DATASETS) - len(rows)} 项观测。测试按题隔离数据库模式和临时原件目录，"
            "使用演示身份。BASE-03 只验收接收版本，同时检查索引发布指针仍为空。"
        ),
        "",
        "```text",
        diagnostics.strip(),
        "```",
        "",
        (
            "[实测文件](observed.json) · [HTTP 与数据库快照](snapshots.json) · "
            "[环境与摘要](environment.json) · [检查器输出](checker.txt)"
        ),
        "",
        "## E0 上传对照",
        "",
    ]
    if check.returncode or errors:
        summary.append("业务验收未通过，E0 未运行。")
    else:
        results = {"timing": [], "memory": []}
        try:
            collect_e0(live_server, args.rounds, results)
            summary.extend(e0_summary(results))
        except Exception as exc:  # noqa: BLE001 — 即使实验中断也留存已完成的轮次，退出码非零。
            errors["E0"] = failure(exc)
            summary.append("实验中断，仅保留已完成轮次，不推断性能。")
            print("E0", errors["E0"], file=sys.stderr)
        save(out / "e0.json", results)
        summary += ["", "[E0 逐项实测与故障结果](e0.json)"]
    if errors:
        summary += ["", "## 需要排查", ""]
        summary += [f"- {case_id} {message}" for case_id, message in errors.items()]
    summary += [
        "",
        "## 复现与边界",
        "",
        "在项目根目录按项目说明安装依赖后运行。每次使用新报告目录。",
        "",
        "```bash",
        'source "$HOME/miniconda3/etc/profile.d/conda.sh"',
        "conda activate localrag",
        "python -m backend.manage init",
        "docker compose up -d --wait postgres",
        (
            f"python -m tests.run_m1 --rounds {args.rounds} "
            '--output "reports/M1/$(TZ=Asia/Shanghai date +%Y%m%d-%H%M%S)-原件接收"'
        ),
        "```",
        "",
        "本次命令未测浏览器、解析和后续检索能力，未调用云模型。阶段 2 至 5 的 20 项尚未生效。",
        "",
    ]
    (out / "summary.md").write_text("\n".join(summary), encoding="utf-8")
    return check.returncode or int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
