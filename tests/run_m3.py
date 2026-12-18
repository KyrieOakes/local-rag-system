"""累计执行阶段 3、解析专项、E1 和模拟向量 E2，保留逐题结果与脱敏诊断。"""

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from time import perf_counter

from evaluation import e2
from tests import m3, run_m2
from tests.m1 import BASELINE, MANIFEST
from tests.run_m1 import failure, save

PHASE = 3
CASES = [c["id"] for c in MANIFEST["cases"] if c["phase"] <= PHASE]


def _summary(out, diag, rows, meta, experiment):
    errors, skipped = diag["errors"], diag["skipped"]
    statuses = diag["status"]
    passed = sum(state == "通过" for state in statuses.values())
    not_run = sum(state == "未执行" for state in statuses.values())
    failed = len(CASES) - passed - not_run
    lines = [
        "# M3 · 基础检索与范围控制",
        "",
        (
            f"本轮{'未通过' if errors or skipped else '通过'}。耗时 {diag['elapsed_ms']['total']:.1f} ms。"
            f"本机 PostgreSQL {meta.get('postgresql', '未确认')}、pgvector {meta.get('pgvector', '未确认')}，"
            f"固定业务时钟 {MANIFEST['now']}，按资料清单切换上传时间。"
        ),
        "",
        (
            f"阶段 3 应跑 {len(CASES)} 项，通过 {passed}，失败 {failed}，未执行 {not_run}。"
            f"其余 {len(MANIFEST['cases']) - len(CASES)} 项尚未生效。每题一次，独立测试库模式与临时原件目录。"
            "计时含真实 HTTP、建库、入库和清理，不用作单次检索延迟。"
        ),
        "",
        "| 用例 | 结果 | 采集耗时（ms） |",
        "|---|---|---:|",
    ]
    for case in CASES:
        elapsed = diag["elapsed_ms"].get(case)
        ms = f"{elapsed:.1f}" if elapsed is not None else "—"
        lines.append(f"| {case} | {statuses[case]} | {ms} |")
    lines.extend(
        [
            "",
            "[阶段 3 检查器](checker.txt) · [实测结果](observed.json) · [快照与分支候选](snapshots.json)",
        ]
    )
    if (out / "m2/summary.md").is_file():
        lines.extend(
            ["", "本轮重跑[前两阶段、解析专项和 E1](m2/summary.md)。解析专项与业务回归独立计数。"]
        )
    for case in m3.CASES:
        if statuses[case] != "通过":
            continue
        row = rows[case]
        if case in ("BASE-08", "BASE-09"):
            lines.append(
                f"- {case} 按 {row['date_field']} 命中 {row['count']} 份，文件为 {'、'.join(row['matched_ids'])}。"
            )
        elif case == "BASE-10":
            lines.append(
                f"- {case} 两路均执行，融合第一份为 {row['top_document']}，未出现其他空间的资料。"
            )
        elif case == "BASE-11":
            lines.append(
                f"- {case} 仅允许 A。关键词与向量候选分别有 {row['keyword_outside_count']} 和 {row['dense_outside_count']} 条越界。"
            )
        else:
            lines.append(f"- {case} 模拟硅基流动超时，调用前后逐条核对融合顺序，未应用精排结果。")
    lines.extend(
        [
            "",
            experiment or "## E2 · 未得到可比较的完整结果",
            "",
            "[E2 逐题结果](e2.json) · [运行环境与摘要](environment.json) · [耗时与诊断](diagnostics.json)",
            "",
            "## 诊断和未测项",
            "",
        ]
    )
    if errors or skipped:
        lines.extend(f"- {key}　{value}" for key, value in (errors | skipped).items())
    else:
        lines.append("已生效的业务和解析专项均无漏跑，未出现非预期失败。")
    lines.extend(
        [
            "",
            (
                "本地 HTTP 和测试数据库使用真实进程。对外模型传输均为模拟，无云端 token 用量或费用。"
                "真实模型、浏览器、无证据拒答、问答生成和 OCR 另行验收。模拟向量依赖词面相似度，"
                "不能用来选择线上检索权重或推断真实语义检索效果。"
            ),
            "",
            "## 复现",
            "",
            "~~~bash",
            'source "$HOME/miniconda3/etc/profile.d/conda.sh"',
            "conda activate localrag",
            "make db",
            'python -m tests.run_m3 --output "reports/M3/$(TZ=Asia/Shanghai date +%Y%m%d-%H%M%S)-基础检索"',
            "~~~",
            "",
        ]
    )
    return "\n".join(lines)


def collect(out):
    started = perf_counter()
    times, errors, skipped = {}, {}, {}
    diag = {"errors": errors, "skipped": skipped, "elapsed_ms": times}
    previous = out / "m2"
    previous.mkdir()

    def measure(name, fn, *args, **kwargs):
        start = perf_counter()
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 — 保留脱敏的错误分类和代码位置，继续独立项目。
            errors[name] = failure(exc)
            return None
        finally:
            times[name] = round((perf_counter() - start) * 1000, 3)

    def cumulative():
        code = run_m2.collect(previous)
        if code:
            errors["M2"] = "前置验收失败，详见 m2/diagnostics.json"

        def read(name):
            return json.loads((previous / name).read_bytes())

        prior = read("diagnostics.json")
        if "BASE 文件" in prior["errors"]:
            raise ValueError
        times.update({case: t for case, t in prior["elapsed_ms"].items() if case in CASES})
        return (
            read("observed.json")["observations"],
            read("snapshots.json"),
            read("environment.json"),
        )

    base = measure("M2", cumulative)
    rows, audits, meta = base or ({}, {}, {})
    meta.update(
        phase=PHASE,
        e2_code_sha256=hashlib.sha256(Path(e2.__file__).read_bytes()).hexdigest(),
        e2_dataset_sha256=e2.FROZEN_SHA256,
        m3_transport="httpx.MockTransport",
    )
    if base is None:
        skipped.update({case: "前置数据不可用" for case in CASES})
    else:
        for case in m3.CASES:
            result = measure(case, m3.observe_case, case)
            if result is not None:
                rows[case], audits[case] = result
    save(out / "environment.json", meta)
    save(out / "snapshots.json", audits)
    measured = out / "observed.json"
    save(measured, {"version": MANIFEST["version"], "observations": rows})
    check = measure(
        "阶段 3",
        subprocess.run,
        [
            sys.executable,
            str(BASELINE / "check.py"),
            "--phase",
            str(PHASE),
            "--results",
            str(measured),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if check is None or check.returncode:
        errors.setdefault("阶段 3", "累计检查未通过")
    output = check.stdout if check else ""
    (out / "checker.txt").write_text(output, encoding="utf-8")
    for line in output.splitlines():
        case, _, reason = line.partition(" ")
        if case in CASES and case not in skipped and reason.startswith("未通过"):
            errors.setdefault(case, reason)
    for case in CASES:
        if case in skipped:
            continue
        if case not in rows:
            errors.setdefault(case, "缺少实测值")
        elif check is None or check.returncode not in (0, 1):
            errors.setdefault(case, "检查器未完成比对")
    diag["status"] = {
        k: "未执行" if k in skipped else "失败" if k in errors else "通过" for k in CASES
    }

    raw, report = {}, None
    if errors or skipped:
        skipped["E2"] = "前置回归未通过，未执行"
    else:
        result = measure("E2", e2.run)
        if result is not None:
            raw = result
            report = measure("E2 汇总", e2.summary, result)
    save(out / "e2.json", raw)
    times["total"] = round((perf_counter() - started) * 1000, 3)
    save(out / "diagnostics.json", diag)
    (out / "summary.md").write_text(_summary(out, diag, rows, meta, report), encoding="utf-8")
    for key, reason in (errors | skipped).items():
        print(key, reason, file=sys.stderr)
    print("M3 本地评测未通过" if errors or skipped else "M3 本地评测通过", out / "summary.md")
    return int(bool(errors or skipped))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("请使用启用 assert 的 Python")
    args.output.mkdir(parents=True, exist_ok=True)
    if any(args.output.iterdir()):
        parser.error("报告目录已含文件，请换用新目录")
    return collect(args.output)


if __name__ == "__main__":
    sys.exit(main())
