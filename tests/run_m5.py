"""M5 至 M7.6 累计回归。重跑 M1～M4、PARSE 全集、E5 和两条办公版配对演示。"""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from time import perf_counter

from backend.app.ingestion.formats import CHUNKER, PARSER
from backend.app.ingestion.projection import versions
from evaluation import e5, e5_probe, e5_summary
from evaluation.parse.check import FROZEN_LIST_SHA256
from tests import m5, m5_demo, run_m4
from tests.office_source import HYBRID_STAGES
from tests.run_m1 import failure, save

PARSE = tuple(f"PARSE-{n:02d}" for n in range(1, 13))


def _combine(prior, arms):
    rows = dict(prior)
    checks = arms.get("hybrid", {}).get("details", {})
    for item in checks.values():
        key = item["id"]
        if key in rows:
            raise ValueError("解析专项编号重复")
        rows[key] = dict(item, file_count=1, passed=item["passed"] and item["same_as_probe"])
    return dict(sorted(rows.items()))


def _validate_parse(rows):
    if set(rows) != set(PARSE) or not all(
        r["passed"] is True and r["id"] == k for k, r in rows.items()
    ):
        return False
    batch = rows["PARSE-12"]
    return (
        all(rows[k]["file_count"] == 1 for k in PARSE[:-1])
        and batch["file_count"] == 20
        and batch["completed_count"] == 19
        and batch["failed_files"] == ["08.txt"]
        and batch["duplicate_imports_after_retry"] == 0
        and rows["PARSE-10"]["status"] == "needs_review"
        and rows["PARSE-10"]["chunks"] == 0
        and all(
            rows[k]["status"] == "ready" and rows[k]["correct"]
            for k in PARSE[2:11]
            if k != "PARSE-10"
        )
    )


def _validate_e5(arms):
    n = len(e5.QUESTIONS)
    if list(arms) != list(e5.ARMS):
        return False
    for a in arms.values():
        if (
            a["retrieval_count"] != n
            or a["model_calls"]
            or a["cloud_tokens"]
            or not a["stable"]
            or not all(d["same_as_probe"] for d in a["details"].values())
        ):
            return False
    end = arms["hybrid"]
    return (
        end["passed"]
        and not end["outcomes"].get("错误放行")
        and end["exact"] == n
        and end["target_cited"] == n
        and not end["citation_misses"]
        and end["sources_verified"] >= n
        and sum(end["response_status"].values()) == n
    )


def _counts(status, keys):
    ok = sum(status.get(k) == "通过" for k in keys)
    bad = sum(status.get(k) == "失败" for k in keys)
    return f"应跑 {len(keys)} 项，通过 {ok}，失败 {bad}，未执行 {len(keys) - ok - bad}"


def _summary(out, diag, rows, experiment, demo):
    statuses = diag["status"]
    errors = diag["errors"]
    # 兼容没有阶段字段的旧版报告。M7 正式采集仍强制验证第五阶段。
    phase = (
        diag["phase"]
        if out.parent.name in ("M7", "M7.5", "M7.6")
        else diag.get("phase", run_m4.PHASE)
    )
    cases, extras = run_m4.plan(phase)
    stage = run_m4.stage_label(out, phase) if phase == 5 else out.parent.name
    phase_note = "冻结业务集按正式阶段 5 验收。" if phase == 5 else "冻结业务集保留阶段 4 验收。"
    lines = [
        f"# {stage} 累计办公格式与问答回归"
        if stage in HYBRID_STAGES
        else "# M5 办公格式与问答回归",
        "",
        (
            f"本次累计回归{'未通过' if errors else '通过'}，含隔离服务与报告采集共 {diag['elapsed_ms']['total'] / 1000:.1f} 秒。"
            f"{phase_note}"
        ),
        "",
        "- 累计业务回归　" + _counts(statuses, cases),
        "- 附加场景　" + _counts(statuses, extras),
        "- 冻结解析专项　" + _counts(statuses, PARSE),
        "",
    ]
    if _validate_parse(rows):
        count = sum(r["file_count"] for r in rows.values())
        last = rows["PARSE-12"]
        ready = (
            sum(r.get("status") == "ready" for r in rows.values())
            + last["completed_count"]
            + sum(rows[k]["passed"] for k in PARSE[:2])
        )
        lines.extend(
            [
                (
                    f"共 {count} 份原件，{ready} 份完成。Markdown 与 TXT 各 1 份，新增办公原件中 8 份可用，"
                    "模糊件 1 份只可复核。20 份混合批次独立完成 "
                    f"{last['completed_count']} 份，损坏的 {'、'.join(last['failed_files'])} 单独失败，"
                    f"重试重复导入 {last['duplicate_imports_after_retry']} 份。专项达标不代表每份原件都识别正确。"
                ),
                "",
            ]
        )
    lines.extend(
        [
            "[解析专项逐项结果](parse.json) · [诊断](diagnostics.json) · [版本与摘要](environment.json)",
            "",
        ]
    )
    if (out / "m4/summary.md").is_file():
        lines.extend(
            [
                f"[累计实测、E3 与前序报告](m4/summary.md) · [阶段 {phase} 检查器](m4/checker.txt)",
                "",
            ]
        )
    if errors:
        lines.extend(["## 本次异常", "", *[f"- {k}　{v}" for k, v in errors.items()], ""])
    if experiment:
        lines.extend([experiment, ""])
    if demo:
        lines.extend([demo, "[两条演示的原始观测](demo.json)", ""])
    lines.extend(
        [
            "## 复测范围",
            "",
            (
                "在项目根目录激活 localrag 后运行 make report。make check 还执行冻结摘要、Python 与前端测试和生产构建。"
                "M1～M4 的模型协议走本地模拟。办公格式走实际本机解析、真实 HTTP 与临时数据库，未向外部模型发送数据。"
                "浏览器、工具选型、银行 PDF 导入和长期办公集单独归档，均不计入本次累计通过数。"
            ),
            "",
        ]
    )
    return "\n".join(lines)


def collect(out, *, phase=run_m4.PHASE):
    cases, extras = run_m4.plan(phase)
    start = perf_counter()
    errors, times, statuses = {}, {}, {}
    diag = {"phase": phase, "errors": errors, "elapsed_ms": times, "status": statuses}

    def measure(key, fn, *args):
        before = perf_counter()
        try:
            return fn(*args)
        except Exception as exc:  # noqa: BLE001 — 独立检查继续运行，不将请求正文和连接信息写入报告。
            errors[key] = failure(exc)
            return None
        finally:
            times[key] = round((perf_counter() - before) * 1000, 3)

    meta = {
        "phase": phase,
        "parser": PARSER,
        "chunker": CHUNKER,
        "packages": versions(),
        "parse_manifest_sha256": FROZEN_LIST_SHA256,
        "source_sha256": {
            Path(m.__file__).name: hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()
            for m in (e5, e5_probe, e5_summary, m5, m5_demo)
        },
    }
    save(out / "environment.json", meta)
    previous = out / "m4"
    previous.mkdir()
    rc = measure("累计业务回归", run_m4.collect, previous, phase)
    if rc != 0:
        errors.setdefault("累计业务回归", "前序验收未通过，请检查 m4/diagnostics.json。")

    def read(path):
        return json.loads(path.read_bytes())

    prev = measure(f"阶段 {phase} 观测", read, previous / "diagnostics.json") or {}
    if prev.get("phase") != phase:
        errors["验收阶段"] = "累计验收阶段与入口不一致。"
    for key in (*cases, *extras):
        statuses[key] = prev.get("status", {}).get(key, "未执行")
        if statuses[key] != "通过":
            errors.setdefault(key, statuses[key])
    baseline = measure("文字解析", read, previous / "m3/m2/parse.json") or {}
    arms = measure("E5", m5.run, out / "e5") or {}
    rows = measure("汇总解析", _combine, baseline, arms) or {}
    save(out / "parse.json", rows)
    for key in PARSE:
        statuses[key] = (
            "未执行" if key not in rows else "通过" if rows[key].get("passed") is True else "失败"
        )
    if not measure("解析门槛", _validate_parse, rows):
        errors.setdefault("解析门槛", "解析记录缺失或未达标，请检查 parse.json。")
    if not measure("E5 门槛", _validate_e5, arms):
        errors.setdefault("E5 门槛", "最终路线、定位、引用或同源条件未通过。")
    experiment = measure("E5 报告", e5_summary.summary, arms, out / "e5") if arms else None

    demo = measure("配对演示", m5_demo.run)
    save(out / "demo.json", demo or {})
    if not demo or not demo.get("passed"):
        errors.setdefault("配对演示", "演示未完成或两种格式核对不一致，请检查 demo.json。")
    description = measure("演示报告", m5_demo.summary, demo) if demo else None
    times["total"] = round(1000 * (perf_counter() - start), 3)
    diag["passed"] = not errors
    save(out / "diagnostics.json", diag)
    (out / "summary.md").write_text(
        _summary(out, diag, rows, experiment, description), encoding="utf-8"
    )
    for k, v in errors.items():
        print(k, v, file=sys.stderr)
    stage = out.parent.name if out.parent.name in HYBRID_STAGES else "M5"
    if phase == 5:
        stage = run_m4.stage_label(out, phase)
    print(stage, "回归未通过" if errors else "回归通过", out / "summary.md")
    return int(bool(errors))


def main(*, phase=run_m4.PHASE):
    parser = argparse.ArgumentParser(
        description=f"阶段 {phase} 累计回归、解析专项、E5 和配对演示。"
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("请启用断言。")
    args.output.mkdir(exist_ok=True, parents=True)
    if any(args.output.iterdir()):
        parser.error("报告目录必须为空。")
    return collect(args.output, phase=phase)


if __name__ == "__main__":
    sys.exit(main())
