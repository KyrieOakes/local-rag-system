"""重跑 M1～M3、phase 4 累计检查、提前场景与 E3，全部外部传输用本地模拟。"""

import argparse
import hashlib
import json
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

from backend.app.chat import PROMPT_VERSION
from evaluation import e3
from tests import m4, run_m3
from tests.m1 import BASELINE, MANIFEST
from tests.m4_replay import MODEL
from tests.run_m1 import failure, save

PHASE = 4
CASES = tuple(c["id"] for c in MANIFEST["cases"] if c["phase"] <= PHASE)
EARLY = m4.EARLY


def plan(phase):
    if phase == PHASE:
        return CASES, EARLY
    if phase != 5:
        raise ValueError("问答累计验收只支持阶段 4 和 5")
    cases = tuple(c["id"] for c in MANIFEST["cases"] if c["phase"] <= phase)
    return cases, {k: v for k, v in EARLY.items() if k not in cases}


def stage_label(out, phase):
    if phase != 5:
        return "M4"
    # 第五阶段的累计入口由 M7 系列共用，子报告还会多一层 m4 目录。
    return next((s for s in ("M7.6", "M7.5") if s in out.parts[-3:-1]), "M7")


def _summary(out, diag, rows, meta, experiment):
    errors, skipped, states = diag["errors"], diag["skipped"], diag["status"]
    phase = diag["phase"]
    cases, extras = plan(phase)
    stage = stage_label(out, phase)
    additional = "附加场景" if phase == 5 else "提前场景"

    def totals(items):
        n = [sum(states[k] == s for k in items) for s in ("通过", "失败", "未执行")]
        return f"应跑 {len(items)} 项，通过 {n[0]}，失败 {n[1]}，未执行 {n[2]}"

    lines = [
        f"# {stage} · 问答和逐份阅读回归",
        "",
        (
            f"本次本机回放{'未通过' if errors or skipped else '通过'}。采集耗时 {diag['elapsed_ms']['total']:.1f} ms。"
            f"PostgreSQL {meta.get('postgresql', '未确认')}，pgvector {meta.get('pgvector', '未确认')}。"
            f"业务时钟 {MANIFEST['now']}，各题按清单切换上传时间。"
        ),
        "",
        (
            f"阶段 {phase} 累计{totals(cases)}。未纳入正式检查的场景有 {len(MANIFEST['cases']) - len(cases)} 项。"
            "每项在独立测试库模式与临时原件目录执行一次。单项耗时含建库、上传、Worker 和清理。"
        ),
        "",
        "| 用例 | 结果 | 采集耗时 ms | 语义核对或补充场景 |",
        "|---|---|---:|---|",
    ]
    for key in (*cases, *extras):
        if key == next(iter(extras)):
            lines.extend(
                [
                    "",
                    f"{additional}单独计数，{totals(extras)}。",
                    "",
                    "| 场景 | 结果 | 采集耗时 ms | 检查内容 |",
                    "|---|---|---:|---|",
                ]
            )
        ms = diag["elapsed_ms"].get(key)
        duration = "—" if ms is None else f"{ms:.1f}"
        note = rows.get(key, {}).get("audit_note", "") or extras.get(key, "")
        lines.append(f"| {key} | {states[key]} | {duration} | {note} |")
    lines.extend(
        [
            "",
            (
                f"[阶段 {phase} 检查器](checker.txt) · [累计实测](observed.json) · [{additional}](early.json) · "
                "[定位和操作快照](snapshots.json) · [环境](environment.json) · [诊断](diagnostics.json)"
            ),
            "",
        ]
    )
    if (out / "m3/summary.md").is_file():
        lines.extend(
            [
                "本次重跑的 [M3 与 E2](m3/summary.md) 及 [M2、解析专项和 E1](m3/m2/summary.md) 单独留档。",
                "",
            ]
        )
    lines.extend(
        [
            experiment or "## E3 · 本轮没有得到完整结果",
            "",
            "[E3 逐题指标与计量](e3.json)",
            "",
            "## 运行边界",
            "",
            (
                f"本机 HTTP、数据库、LangGraph 和原件核验走真实代码。{MODEL}、向量和精排均使用本地模拟传输。"
                "生成回放逐句复述所给证据，按原件字节、版本、定位、引用、数值和限定状态独立核对。"
                "未产生真实云端调用，不代表真实模型语义质量。浏览器 E4、获准的真实模型和办公大样本需分别留档。"
            ),
            "",
        ]
    )
    if errors or skipped:
        lines.extend(f"- {k}　{v}" for k, v in (errors | skipped).items())
    else:
        lines.append(f"本次已生效的回归、{additional}和 E3 均已执行。")
    lines.extend(
        [
            "",
            "## 复现",
            "",
            "~~~bash",
            'source "$HOME/miniconda3/etc/profile.d/conda.sh"',
            "conda activate localrag",
            "make db",
            f'python -m tests.run_{"m7" if phase == 5 else "m4"} --output "reports/{stage}/$(TZ=Asia/Shanghai date +%Y%m%d-%H%M%S)-问答回归"',
            "~~~",
            "",
        ]
    )
    return "\n".join(lines)


def _check_early(key, row):
    if key == "M4-CATALOG":
        for case in ("BASE-08", "BASE-09"):
            _check_early(case, row[case])
    elif key.startswith("BASE-"):
        case = next(item for item in MANIFEST["cases"] if item["id"] == key)
        assert {name: row[name] for name in case["expect"]} == case["expect"]
        if case.get("audit"):
            assert row.get("audit_passed") is True and row.get("audit_note", "").strip()
    else:
        assert row["passed"] is True


def collect(out, phase=PHASE):
    cases, extras = plan(phase)
    stage = stage_label(out, phase)
    observe = m4.observe_case
    if phase == 5:
        from tests import m7_baseline

        observe = m7_baseline.observe_case
    start = perf_counter()
    times, errors, skipped = {}, {}, {}
    diagnostics = {"phase": phase, "errors": errors, "skipped": skipped, "elapsed_ms": times}
    previous = out / "m3"
    previous.mkdir()

    def measure(key, fn, *args, **kwargs):
        before = perf_counter()
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 — 只记录类型和位置，继续采集其余独立用例。
            errors[key] = failure(exc)
            return None
        finally:
            times[key] = round((perf_counter() - before) * 1000, 3)

    def cumulative():
        if run_m3.collect(previous):
            errors["M3"] = "前置检查未通过，详见 m3/diagnostics.json"

        def load(name):
            return json.loads((previous / name).read_bytes())

        prior = load("diagnostics.json")
        times.update({k: v for k, v in prior["elapsed_ms"].items() if k in cases})
        if prior["skipped"].keys() & set(run_m3.CASES):
            raise ValueError
        return (
            load("observed.json")["observations"],
            load("snapshots.json"),
            load("environment.json"),
        )

    base = measure("M3", cumulative)
    rows, traces, meta = base or ({}, {}, {})
    meta.update(
        phase=phase,
        graph={name: version(name) for name in ("langgraph", "langgraph-checkpoint-postgres")},
        m4={
            "model": MODEL,
            "transport": "httpx.MockTransport",
            "prompt": PROMPT_VERSION,
            "mock_tokens": "字符估算模拟回包",
            "index_batches_max": 10,
            "repetitions": 1,
        },
        e3_code_sha256=hashlib.sha256(Path(e3.__file__).read_bytes()).hexdigest(),
        e3_dataset_sha256=e3.FROZEN_SHA256,
    )
    early = {}
    if base is None:
        skipped.update({k: "前置数据不可用" for k in (*cases, *extras)})
    else:
        for key in (*cases, *extras):
            if key in run_m3.CASES:
                continue
            result = measure(key, observe, key)
            if result is None:
                errors.setdefault(key, "没有实测记录")
                continue
            row, traces[key] = result
            if key in extras:
                early[key] = row
                try:
                    _check_early(key, row)
                except (AssertionError, KeyError, TypeError):
                    errors[key] = "附加场景未通过，详见 early.json"
            else:
                rows[key] = row
    save(out / "environment.json", meta)
    save(out / "snapshots.json", traces)
    save(out / "early.json", early)
    measured = out / "observed.json"
    save(measured, {"version": MANIFEST["version"], "observations": rows})
    check = measure(
        f"阶段 {phase}",
        subprocess.run,
        [
            sys.executable,
            str(BASELINE / "check.py"),
            "--phase",
            str(phase),
            "--results",
            str(measured),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if check is None or check.returncode:
        errors.setdefault(f"阶段 {phase}", "累计检查未通过")
    output = check.stdout if check else ""
    (out / "checker.txt").write_text(output, encoding="utf-8")
    for line in output.splitlines():
        key, _, reason = line.partition(" ")
        if key in cases and key not in skipped and reason.startswith("未通过"):
            errors.setdefault(key, reason)
    for key in cases:
        if key in skipped:
            continue
        if key not in rows:
            errors.setdefault(key, "缺少实测值")
        elif check is None or check.returncode not in (0, 1):
            errors.setdefault(key, "未能完成比对")
    diagnostics["status"] = {
        k: "未执行" if k in skipped else "失败" if k in errors else "通过"
        for k in (*cases, *extras)
    }
    report, experiment = None, {}
    if errors or skipped:
        skipped["E3"] = "前置回归未通过，未执行"
    else:
        result = measure("E3", e3.run)
        if result is not None:
            experiment = result
            report = measure("E3 汇总", e3.summary, result)
        if not report:
            errors.setdefault("E3", "实验没有完整结果")
    save(out / "e3.json", experiment)
    times["total"] = round((perf_counter() - start) * 1000, 3)
    save(out / "diagnostics.json", diagnostics)
    (out / "summary.md").write_text(
        _summary(out, diagnostics, rows | early, meta, report), encoding="utf-8"
    )
    for key, reason in (errors | skipped).items():
        print(key, reason, file=sys.stderr)
    print(stage, "回放未通过" if errors or skipped else "回放通过", out / "summary.md")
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
