"""离线采集阶段 2 业务基线、解析专项及 E1 对照。仅访问隔离的本机测试服务。"""

import argparse
import hashlib
import json
import subprocess
import sys
import traceback
from datetime import datetime
from pathlib import Path
from time import perf_counter
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "tests/baseline"
PARSE = ROOT / "evaluation/parse"
PHASE = 2
PARSE_IDS = ("PARSE-01", "PARSE-02", "PARSE-12")
TOPICS = {
    "BASE-01": "可见目录与跨空间隔离",
    "BASE-02": "空文件单独失败",
    "BASE-03": "重复上传后的接收与发布版本",
    "BASE-04": "跨空间目录与原件下载",
    "BASE-05": "片段位置与原件逐行核对",
    "BASE-06": "替换期间向量失败、重启与旧索引",
    "BASE-07": "倒序向量与逐片段绑定",
    "PARSE-01": "Markdown 标题、列表、围栏代码及定位",
    "PARSE-02": "带 BOM 的 TXT、混合换行与段落范围",
    "PARSE-12": "20 份同批上传、损坏项隔离与整批重放",
}


def _save(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


def _observe(case, meta):
    from backend.testing import live_server
    from tests import m1, m2

    if case not in {"BASE-01", "BASE-02", "BASE-04"}:
        return m2.observe_case(case)
    provider = m2.simulate()
    with live_server(embedding=provider.client) as server:
        if "postgresql" not in meta:
            with server.connect() as db:
                pg, vector = db.execute("""
                    SELECT current_setting('server_version'),
                    (SELECT extversion FROM pg_extension WHERE extname='vector')
                """).fetchone()
                assert vector
                meta.update(postgresql=pg, pgvector=vector)
        row, audit = m1.observe(server, case)
        assert not provider.calls
        return row, audit


def _environment():
    from tests.run_m1 import environment

    meta = environment()
    meta["phase"] = PHASE
    meta["evaluation_sha256"] = {
        str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (
            BASE / "check.py",
            PARSE / "check.py",
            PARSE / "manifest.json",
            PARSE / "sha256.json",
            ROOT / "evaluation/e1.py",
        )
    }
    meta["embedding"] = {
        "transport": "httpx.MockTransport",
        "model": "text-embedding-v4",
        "dimensions": 1024,
        "batch_size": 2,
    }
    return meta


def _summary(meta, diag, rows, audits, parsed, experiment):
    errors = diag["errors"]
    skipped = diag["skipped"]
    timings = diag["elapsed_ms"]
    lines = [
        "# M2 · 文字资料入库验收",
        "",
        (
            f"本轮{'未通过' if errors or skipped else '通过'}。运行于 {meta['started']}，"
            f"采集与检查共耗时 {diag['total_ms']:.1f} ms。"
        ),
        "",
        (
            f"Python {meta.get('python', '未获取')}，PostgreSQL {meta.get('postgresql', '未确认')}，"
            f"pgvector {meta.get('pgvector', '未确认')}。业务时钟 {meta.get('clock', '未获取')}，按清单切换上传时间。"
        ),
        "",
        (
            "采用独立测试库模式、临时原件目录、真实本机 HTTP 和演示身份。"
            "BASE-01、02、04 复验接收与权限，其余业务和解析题运行真实 Worker。"
            "每题一次，耗时含建库、服务启停、测量和清理，不能当作接口延迟。"
        ),
        "",
        "## 累计业务与解析专项",
        "",
    ]
    for label, prefix, raw, pending in [
        ("阶段 2 业务", "BASE", rows, 17),
        ("解析专项", "PARSE", parsed, 9),
    ]:
        ids = [k for k in TOPICS if k.startswith(prefix)]
        missed = sum(k in skipped for k in ids)
        failed = sum(k in errors for k in ids)
        passed = sum(k in raw and k not in errors for k in ids)
        lines.append(
            f"- {label}应跑 {len(ids)} 项，通过 {passed}，失败 {failed}，未执行 {missed}，"
            f"另有 {pending} 项尚未生效。"
        )
    lines.extend(
        [
            "",
            "| 编号 | 核对内容 | 结果 | 采集耗时（ms） | 模拟向量请求 |",
            "|---|---|---|---:|---:|",
        ]
    )
    for case, title in TOPICS.items():
        status = "未执行" if case in skipped else ("失败" if case in errors else "通过")
        duration = f"{timings[case]:.1f}" if case in timings else "—"
        calls = (
            len(audits.get(case, {}).get("simulated_http_status", []))
            if case in rows or case in parsed
            else "—"
        )
        lines.append(f"| {case} | {title} | {status} | {duration} | {calls} |")
    lines.extend(
        [
            "",
            (
                "[阶段 2 检查器](checker.txt) · [实测文件](observed.json) · "
                "[数据库快照与调用摘要](snapshots.json) · [解析结果](parse.json)"
            ),
        ]
    )
    if "BASE-06" in rows and "BASE-06" not in errors:
        state = rows["BASE-06"]
        codes = audits["BASE-06"]["simulated_http_status"]
        lines.extend(
            [
                "",
                (
                    f"BASE-06 的模拟请求状态依次为 {'、'.join(map(str, codes))}。"
                    f"故障后有效版本为 {state['active_version']}，"
                    f"新版本片段{'可见' if state['partial_index_visible'] else '不可见'}。"
                ),
            ]
        )
    if "BASE-07" in rows and "BASE-07" not in errors:
        checked = sum(audits["BASE-07"]["checked_chunks"].values())
        lines.extend(
            [
                "",
                (
                    f"BASE-07 以原件片段摘要计算模拟向量，每批倒序返回。逐一核对数据库中 {checked} 个片段，"
                    f"错误绑定 {rows['BASE-07']['wrong_vector_bindings']} 个。"
                ),
            ]
        )
    if "PARSE-12" in parsed and "PARSE-12" not in errors:
        batch = parsed["PARSE-12"]
        lines.extend(
            [
                "",
                (
                    f"PARSE-12 发布 {batch['completed_count']}/{batch['file_count']} 份，"
                    f"失败文件 {'、'.join(batch['failed_files']) or '无'}，"
                    f"整批重放后新增重复版本 {batch['duplicate_imports_after_retry']} 个。"
                ),
            ]
        )
    lines.extend(
        [
            "",
            experiment or "## E1 · 切块与证据召回\n\n未获得完整对照结果。",
            "",
            "[E1 逐题数据](e1.json) · [运行环境与摘要](environment.json) · [耗时和诊断](diagnostics.json)",
            "",
            "## 诊断与边界",
            "",
        ]
    )
    for name, reason in (errors | skipped).items():
        lines.append(f"- {name}　{reason}")
    if not errors and not skipped:
        lines.append("未出现非预期失败，已生效项无漏跑。")
    lines.extend(
        [
            "",
            (
                "输入均为虚构资料。向量服务通过 MockTransport 模拟，不衡量真实向量的语义质量。"
                "未调用云模型，未产生云端 token 用量或费用。未测账户可用性、云端计费、浏览器、办公文档、OCR、混合检索与回答。"
                "E1 的 token 为切块估算量。模拟请求和离线估算均不计为真实模型调用。"
            ),
            "",
            "## 本地复现",
            "",
            "从项目根目录执行，每轮使用新报告目录。",
            "",
            "```bash",
            'source "$HOME/miniconda3/etc/profile.d/conda.sh"',
            "conda activate localrag",
            "make db",
            'python -m tests.run_m2 --output "reports/M2/$(TZ=Asia/Shanghai date +%Y%m%d-%H%M%S)-基础入库"',
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def collect(out):
    started = perf_counter()
    times, errors, skipped = {}, {}, {}
    diag = {"elapsed_ms": times, "errors": errors, "skipped": skipped}
    logs = []
    rows, audits, parsed = {}, {}, {}
    meta = {"started": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")}

    def measure(name, func, *args):
        start = perf_counter()
        try:
            return func(*args)
        except Exception as exc:  # noqa: BLE001 — 各项独立采集，禁止将异常正文和连接参数写入报告。
            frame = traceback.extract_tb(exc.__traceback__)[-1]
            errors[name] = f"{type(exc).__name__} ({Path(frame.filename).name}:{frame.lineno})"
            return None
        finally:
            times[name] = round((perf_counter() - start) * 1000, 3)

    def check(name, script, *args):
        result = subprocess.run(
            [sys.executable, str(script), *args], text=True, capture_output=True, check=False
        )
        logs.append(f"{name} (exit {result.returncode})\n{result.stdout}")
        if result.returncode:
            errors[name] = f"检查器退出码 {result.returncode}"
        return result

    measure("BASE 文件", check, "BASE 文件", BASE / "check.py")
    measure("PARSE 文件", check, "PARSE 文件", PARSE / "check.py")
    details = measure("环境", _environment)
    if details:
        meta.update(details)
    if "BASE 文件" not in errors:
        manifest = json.loads((BASE / "manifest.json").read_bytes())
        required = {case["id"] for case in manifest["cases"] if case["phase"] <= PHASE}
        if required != {k for k in TOPICS if k.startswith("BASE")}:
            errors["BASE 文件"] = "阶段 2 用例清单与采集器不匹配"
    for case in TOPICS:
        if not case.startswith("BASE"):
            continue
        if "BASE 文件" in errors:
            skipped[case] = "基线文件未通过校验"
            continue
        result = measure(case, _observe, case, meta)
        if result is not None:
            rows[case], audits[case] = result
        else:
            errors.setdefault(case, "未采集到业务实测记录")
    measured = out / "observed.json"
    _save(measured, {"version": meta.get("baseline_version", "baseline-v1"), "observations": rows})
    _save(out / "snapshots.json", audits)
    result = measure(
        "阶段 2",
        check,
        "阶段 2",
        BASE / "check.py",
        "--phase",
        str(PHASE),
        "--results",
        str(measured),
    )
    if result and result.returncode in (0, 1):
        for line in result.stdout.splitlines():
            name, _, message = line.partition(" ")
            if name in TOPICS and name not in skipped and message.startswith("未通过"):
                errors.setdefault(name, message)
    else:
        for case in rows:
            errors.setdefault(case, "检查器未完成比对，无法确认是否通过")
    (out / "checker.txt").write_text("\n".join(logs), encoding="utf-8")

    def sample(number):
        from tests.m2 import observe_parse

        return observe_parse(number)

    for case in PARSE_IDS:
        if "PARSE 文件" in errors:
            skipped[case] = "解析样本未通过校验"
            continue
        data = measure(case, sample, int(case[-2:]))
        if isinstance(data, dict):
            parsed[case] = data
            if data.get("passed") is not True:
                errors[case] = "解析结构或原文与独立标注不符"
        else:
            errors.setdefault(case, "未采集到解析结果")
    _save(out / "parse.json", parsed)

    def experiment():
        from evaluation import e1

        raw = e1.run()
        if not raw["variants"] or set(raw["variants"]) != set(e1.VARIANTS):
            raise ValueError("缺少对照组")
        if any(set(v["scores"]) != set(raw["dataset"]["gold"]) for v in raw["variants"].values()):
            raise ValueError("缺少实验题目")
        return raw, e1.summary(raw)

    raw, report = {}, None
    if errors or skipped:
        skipped["E1"] = "前置检查未通过，未执行"
    else:
        measured_e1 = measure("E1", experiment)
        if measured_e1 is not None:
            raw, report = measured_e1
            meta["e1_sha256"] = raw["dataset"]["sha256"]
            if any(v["location_success"] != 1 for v in raw["variants"].values()):
                errors["E1"] = "存在无法回原件定位的片段"
    _save(out / "e1.json", raw)
    _save(out / "environment.json", meta)
    diag["total_ms"] = round((perf_counter() - started) * 1000, 3)
    _save(out / "diagnostics.json", diag)
    summary = _summary(meta, diag, rows, audits, parsed, report)
    (out / "summary.md").write_text(summary, encoding="utf-8")
    for name, reason in (errors | skipped).items():
        print(name, reason, file=sys.stderr)
    print("M2 本地评测未通过" if errors or skipped else "M2 本地评测通过", out / "summary.md")
    return int(bool(errors or skipped))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("评测必须启用 Python 断言")
    args.output.mkdir(parents=True, exist_ok=True)
    if any(args.output.iterdir()):
        parser.error("报告目录已含文件，请使用新的运行目录")
    return collect(args.output)


if __name__ == "__main__":
    sys.exit(main())
