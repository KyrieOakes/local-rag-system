"""汇总指定的 office-v1 实测，按轨道、划分和规模逐题配对。"""

import argparse
import hashlib
import json
import math
import re
import sys
from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from evaluation.office_v1 import score
from evaluation.office_v1.core import HOME, VERSION, safe
from tests.office_judge import CLOUD_MODE, PROVIDER_NAMES, cloud_run, uses_cloud
from tests.office_source import STAGES

RUN_FIELDS = ("version", "mode", "stage", "run_id", "created_at", "source_sha256")
CONTEXT = ("dataset_sha256", "clock", "timezone")
CONFIGS = {"adapters": "采集器", "retrieval": "检索配置", "answer": "问答配置"}
ANSWER = (
    "document_set_exact",
    "action_correct",
    "answer_correct",
    "abstain_correct",
    "clarification_correct",
    "false_clarification",
    "denial_correct",
)
COMMON = ("invalid_source", "privacy_leak", "latency_ms", *score.USAGE)
TRACKS = {"retrieval": (*score.RANK_METRICS, *COMMON), "answer": (*ANSWER, *COMMON)}
# 动作错误能由官方计分器自动判错。单独保留独立复核字段的覆盖，避免误读为人工评分。
REVIEW = {name: name for name in (*score.REVIEW.values(), "privacy_leak")}
REVIEW["denial_correct"] = "privacy_leak"
LABEL = {
    "recall_at_5": "证据 Recall@5",
    "mrr_at_10": "证据 MRR@10",
    "document_recall_at_5": "文件 Recall@5",
    "document_mrr_at_10": "文件 MRR@10",
    "document_set_exact": "文件集合全等",
    "action_correct": "动作正确",
    "answer_correct": "答案正确",
    "abstain_correct": "正确拒答",
    "clarification_correct": "必要澄清",
    "false_clarification": "误澄清",
    "denial_correct": "安全拒绝",
    "invalid_source": "来源异常",
    "privacy_leak": "隐私泄露",
    "latency_ms": "耗时 ms",
    "calls": "模型调用次数",
    "input_tokens": "输入 Token",
    "output_tokens": "输出 Token",
    "estimated_cny": "标价估算（元）",
    "charged_cny": "账单实扣（元）",
}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _canonical(data):
    # 同时区分布尔与数值，拒绝非有限数。对象内字段顺序不影响核对。
    return json.dumps(data, sort_keys=True, allow_nan=False, ensure_ascii=False)


def _metadata(folder):
    _require(not folder.resolve().is_relative_to(HOME), "不能从冻结题库加载运行报告")
    data = score.read_input(safe(folder, "office.json"))
    _require(
        data["version"] == VERSION and (data["mode"] == "local" or cloud_run(data)),
        "只接受 office-v1 已知实验配置",
    )
    _require(data["stage"] in STAGES, "不支持的里程碑")
    if data["stage"] in ("M7", "M7.5", "M7.6") and uses_cloud(data["stage"], data.get("suite")):
        _require(cloud_run(data), f"{data['stage']} 办公问答需要首次基础判读配置")
    _require(isinstance(data["run_id"], str) and data["run_id"].strip(), "运行编号为空")
    _require(re.fullmatch(r"[0-9a-fA-F]{64}", data["source_sha256"]), "源码摘要无效")
    if "dataset_sha256" in data:
        _require(re.fullmatch(r"[0-9a-fA-F]{64}", data["dataset_sha256"]), "数据集摘要无效")
    stamp = datetime.fromisoformat(data["created_at"])
    _require(stamp.utcoffset() is not None, "创建时间须标明时区")
    _require(isinstance(data["entries"], list) and data["entries"], "实验条目不能为空")
    return stamp, data


def _entry(folder, meta, entry):
    split, track, scale = (entry[name] for name in ("split", "track", "scale"))
    _require(split in ("dev", "fixed") and track in TRACKS, "未知划分或轨道")
    _require(meta["stage"] != "M3" or track == "retrieval", "M3 只接受检索轨道")
    if meta["stage"] in ("M7", "M7.5", "M7.6") and track == "answer":
        _require(scale is None and cloud_run(meta), f"{meta['stage']} 首次问答轨道或模型配置不符")
    if scale is not None:
        _require(split == "dev" and type(scale) is int and scale in score.SCALES, "规模档无效")
    head = split if scale is None else f"scale-{scale}"
    _require(entry["key"] == f"{head}-{track}", "实验键与划分、轨道或规模不符")
    # 路径必须显式给定，只取本实验目录内的 JSON，不搜索工程或其他运行。
    files = []
    for field in ("run", "scores"):
        name = entry[field]
        _require(isinstance(name, str) and name.endswith(".json"), "运行与分数文件须为 JSON")
        files.append(safe(folder, name))
    return split, scale, files


def _point(suite, meta, entry, files):
    run = score.read_input(files[0])
    _require(run["mode"] == "measured" and run["run_id"] == meta["run_id"], "需要本次实测记录")
    full = score.score_run(suite, run)
    archived = score.read_input(files[1])
    _require(_canonical(full) == _canonical(archived), "归档分数与官方重新计分不一致")

    track = entry["track"]
    observed = {row["id"]: row for row in run["observations"]}
    selected = full
    if track == "retrieval":
        questions = {q: row for q, row in suite.questions.items() if track in row["eval_tracks"]}
        _require(observed.keys() <= questions.keys(), "检索记录混入轨道外题目")
        # 官方全量表包括非检索题。只切分母，不按执行成功或答案对错筛题。
        selected = score.score_run(replace(suite, questions=questions), run)
    point = {**selected, **{k: meta[k] for k in ("stage", "source_sha256", "created_at")}}
    point["expected"] = len(point["rows"])
    point["outside_track"] = len(suite.questions) - point["expected"]
    for group in (point, *point["by_task"].values()):
        group["metrics"] = {k: v for k, v in group["metrics"].items() if k in TRACKS[track]}
    for qid, row in point["rows"].items():
        row["metrics"] = {k: v for k, v in row["metrics"].items() if k in TRACKS[track]}
        review = observed.get(qid, {}).get("review", {})
        row["reviewed"] = [
            k
            for k, v in row["metrics"].items()
            if k in REVIEW and v is not None and REVIEW[k] in review
        ]
    for task, summary in [(None, point), *point["by_task"].items()]:
        for key, metric in summary["metrics"].items():
            if key in REVIEW:
                metric["reviewed"] = sum(
                    key in r["reviewed"]
                    for r in point["rows"].values()
                    if task is None or task == r["task"]
                )
                metric["automatic"] = metric["n"] - metric["reviewed"]
    return point


def _percentiles(values):
    ordered = sorted(values)
    return {
        f"p{p}": ordered[math.ceil(p * len(ordered) / 100) - 1] if ordered else None
        for p in (50, 95)
    }


def _pair(before, after):
    pair = score.compare(before, after)
    old, new = before["rows"], after["rows"]
    pair["paired_ok"] = sum(old[q]["status"] == new[q]["status"] == "ok" for q in old)
    for name, metric in pair["metrics"].items():
        changes = {q: row[name] for q, row in pair["rows"].items() if name in row}
        if name in REVIEW:
            metric["reviewed_pairs"] = sum(
                name in old[q]["reviewed"] and name in new[q]["reviewed"] for q in changes
            )
        if name == "latency_ms":
            metric["paired_latency_ms"] = {
                side: _percentiles(c[side] for c in changes.values() if c["delta"] is not None)
                for side in ("before", "after")
            }
        metric["examples"] = {
            state: [q for q in sorted(changes) if changes[q]["change"] == state][:5]
            for state in ("improved", "regressed")
        }
    return pair


def build_history(runs: Iterable[Path]) -> dict:
    """按带时区的采集时间排序。同键首次出现即为基线，只与上一个同键实测配对。"""
    raw = [(*_metadata(folder), folder) for folder in map(Path, runs)]
    _require(raw, "至少指定一个运行目录")
    _require(len({meta["run_id"] for _, meta, _ in raw}) == len(raw), "不能重复使用同一运行编号")
    for key in CONTEXT:
        _require(len({meta.get(key) for _, meta, _ in raw}) == 1, f"运行环境不一致，检查 {key}")
    suites, series, run_index = {}, {}, []
    for _, meta, folder in sorted(raw, key=lambda item: (item[0], item[1]["run_id"])):
        header = {name: meta[name] for name in (*RUN_FIELDS, *CONTEXT) if name in meta}
        if meta["mode"] == CLOUD_MODE:
            answer = meta["answer"]
            header.update(
                provider=answer["provider"],
                model=answer["model"],
                concurrency=answer.get("concurrency", 1),
            )
            if "review_mode" in answer:
                header["review_mode"] = answer["review_mode"]
        for config in CONFIGS:
            if config in meta:
                encoded = _canonical(meta[config]).encode("utf-8")
                header[f"{config}_sha256"] = hashlib.sha256(encoded).hexdigest()
        run_index.append(header)
        seen, paths = set(), set()
        for entry in meta["entries"]:
            split, scale, files = _entry(folder, meta, entry)
            key = entry["key"]
            _require(key not in seen, "本次实验存在重复键")
            seen.add(key)
            _require(files[0] != files[1] and not paths.intersection(files), "实验记录重复引用")
            paths.update(files)
            if (split, scale) not in suites:
                suites[split, scale] = score.load_suite(HOME, split, scale=scale)
            point = _point(suites[split, scale], meta, entry, files)
            group = series.setdefault(
                key,
                {
                    "split": split,
                    "scale": scale,
                    "track": entry["track"],
                    "points": [],
                    "pairs": [],
                },
            )
            if group["points"]:
                group["pairs"].append(_pair(group["points"][-1], point))
            group["points"].append(point)
    modes = {run["mode"] for run in run_index}
    return {
        "version": VERSION,
        "mode": modes.pop() if len(modes) == 1 else "mixed",
        "runs": run_index,
        "series": series,
    }


def _ids(values):
    values = sorted(values)
    return "、".join(values[:5]) + (" 等" if len(values) > 5 else "") if values else "—"


def _value(name, value, *, delta=False):
    if value is None:
        return "未测"
    sign = "+" if delta and value > 0 else ""
    if name == "latency_ms":
        return f"{sign}{value:,.2f}"
    if name in score.USAGE:
        return f"{sign}{value:.8g}"
    if "mrr" in name:
        return f"{sign}{value:.4f}"
    return f"{sign}{value * 100:.2f}" + (" 点" if delta else "%")


def _cell(name, metric):
    if not metric or not metric["eligible"]:
        return "不适用"
    n = metric["n"]
    denominator = f"{n}/{metric['eligible']}"
    if not n:
        return f"未测（{denominator}）"
    if name == "latency_ms":
        value = " / ".join(_value(name, metric[k]) for k in ("p50", "p95"))
    elif name == "privacy_leak":
        value = f"已检出 {round(metric['mean'] * n)} 题"
        if n < metric["eligible"]:
            value += "，余项待复核"
    elif name in REVIEW and metric["automatic"]:
        value = f"待复核，自动判定 {metric['automatic']} 题"
    else:
        value = _value(name, metric.get("sum", metric["mean"]))
    reviewed = f"，复核 {metric['reviewed']}" if name in REVIEW else ""
    return f"{value}（{denominator}{reviewed}）"


def _comparison(pair, number):
    earlier, later = number[pair["before"]], number[pair["after"]]
    lines = [
        f"### 第 {earlier} 次 → 第 {later} 次",
        "",
        f"两侧执行成功 {pair['paired_ok']} 题。下表各指标按双侧有值的题目比较。",
        "",
        "| 指标 | 配对 / 适用 | 前均值 → 后均值 | 变化 | 改善 / 退步 / 不变 / 未测 | 改善题号 | 退步题号 |",
        "|---|---:|---:|---:|---:|---|---|",
    ]
    for name, metric in pair["metrics"].items():
        paired = metric["paired"]
        size = f"{paired}/{metric['eligible']}"
        changed = " / ".join(
            str(metric[k]) for k in ("improved", "regressed", "unchanged", "unmeasured")
        )
        means = " → ".join(_value(name, metric[k]) for k in ("before", "after"))
        delta = _value(name, metric["delta"], delta=True)
        up, down = (_ids(metric["examples"][k]) for k in ("improved", "regressed"))
        if name in REVIEW and metric["reviewed_pairs"] < paired:
            means = f"待复核，双侧复核 {metric['reviewed_pairs']}"
            delta = changed = up = down = "—"
        lines.append(f"| {LABEL[name]} | {size} | {means} | {delta} | {changed} | {up} | {down} |")
    delay = pair["metrics"].get("latency_ms")
    if delay and delay["paired"]:
        timings = (
            " / ".join(_value("latency_ms", x) for x in group.values())
            for group in delay["paired_latency_ms"].values()
        )
        lines.extend(["", "配对耗时 P50 / P95（ms）　" + " → ".join(timings)])
    return lines + [""]


def render(data):
    lines = [
        "# office-v1 实测趋势",
        "",
        "仅汇总显式指定的 dev、fixed 与开发规模档。固定集只作里程碑对照，禁止用于调参。",
        "规模档复用同一批问题，各档与主集分别统计。检索只评检索适用题，问答包含本划分全部题。",
        "按采集时间排列，同键相邻留档配对。只提交一次的轨道保留基线，未提交的轨道未测。",
        "代码摘要变化允许比较，归因还需核对原始实验的硬件、配置、时钟及缓存条件。",
        "",
        "括号为已计分题数 / 适用题数。未测与失败不补零，空排序是已测零命中。",
        "耗时按最近秩法列 P50 / P95，用量只加总已知值，两者包含确有记录的失败请求。",
        "动作正确不能替代答案复核。复核数仅计输入中明确提供的复核字段。",
        "自动判错与越权检出按官方规则保留，混合自动判定的语义指标待复核。未复核不代表无泄露。",
        "数据集独立人工签核待完成。变化为后次减前次，比例用百分点，MRR 用原值。",
        "耗时、费用、用量和异常下降记改善，节省成本不能推导质量上升。",
        "样例各最多 5 题，[逐题记录与完整分母](history.json)可供核查。",
        "",
        "| 序号 | 阶段 | 运行编号 | 采集时间 | 源码 SHA-256 前 12 位 |",
        "|---:|---|---|---|---|",
    ]
    number = {}
    for i, run in enumerate(data["runs"], 1):
        number[run["run_id"]] = i
        label = run["run_id"].replace("|", r"\|").replace("\n", " ")
        if run["mode"] == CLOUD_MODE:
            label += f" · {PROVIDER_NAMES[run['provider']]} {run['model']} 问答并发 {run['concurrency']} / 本机向量"
            if "review_mode" in run:
                label += f" · 首次问答 {run['review_mode']}"
        lines.append(
            f"| {i} | {run['stage']} | {label} | {run['created_at']} | {run['source_sha256'][:12]} |"
        )

    changed = [
        title
        for name, title in CONFIGS.items()
        if len({r.get(f"{name}_sha256") for r in data["runs"]}) > 1
    ]
    if changed:
        lines.extend(["", "、".join(changed) + "的记录有差异，请核对原始配置后再归因。"])

    def sequence(item):
        group = item[1]
        return (group["scale"] or 0, group["split"], group["track"] != "retrieval")

    for key, series in sorted(data["series"].items(), key=sequence):
        points = series["points"]
        lines.extend(
            [
                "",
                f"## {key}",
                "",
                "| 序号 | 应跑 | 成功 | 失败 | 漏跑 | 轨道外 | 空排序 | 失败题号 | 漏跑题号 |",
                "|---:|---:|---:|---:|---:|---:|---:|---|---|",
            ]
        )
        for point in points:
            counts = point["status"]
            fail, missing = (
                _ids(q for q, row in point["rows"].items() if row["status"] == state)
                for state in ("failed", "untested")
            )
            empty = point["empty_ranked"] if series["track"] == "retrieval" else "不适用"
            lines.append(
                f"| {number[point['run_id']]} | {point['expected']} | {counts['ok']} | "
                f"{counts['failed']} | {counts['untested']} | {point['outside_track']} | "
                f"{empty} | {fail} | {missing} |"
            )
        headings = " | ".join(f"第 {number[p['run_id']]} 次" for p in points)
        lines.extend(["", f"| 指标 | {headings} |", "|---|" + "---:|" * len(points)])
        for name in TRACKS[series["track"]]:
            values = " | ".join(_cell(name, p["metrics"].get(name)) for p in points)
            lines.append(f"| {LABEL[name]} | {values} |")
        lines.append("")
        if not series["pairs"]:
            lines.extend(["本轨只有一次归档，尚无同题对照。", ""])
        for pair in series["pairs"]:
            lines.extend(_comparison(pair, number))
    return "\n".join(lines)


def _numbers(record, *keys):
    """页面只接收白名单中的数值。缺测保留 null，实测零值原样保留。"""
    return {k: record[k] if type(record[k]) in (int, float) else None for k in keys if k in record}


def _board_point(point, pair, number, track):
    quality = (
        score.RANK_METRICS
        if track == "retrieval"
        else (
            "action_correct",
            "document_set_exact",
            "false_clarification",
        )
    )

    def aggregate(group):
        values = group["metrics"]
        metrics = {
            key: _numbers(values[key], "n", "eligible", "mean") for key in quality if key in values
        }
        return {
            "status": _numbers(group["status"], "ok", "failed", "untested"),
            "metrics": metrics,
            "latency_ms": _numbers(values.get("latency_ms", {}), "n", "eligible", "p50", "p95"),
        }

    view = aggregate(point)
    view["run"] = number[point["run_id"]]
    view["tasks"] = {
        k: aggregate(point["by_task"][k])
        for k in ("single", "multi", "time", "fuzzy", "conflict", "summary", "absent", "access")
        if k in point["by_task"]
    }
    for key in score.USAGE:
        view["metrics"][key] = _numbers(point["metrics"].get(key, {}), "n", "eligible", "sum")
    for key in REVIEW:
        if key in point["metrics"]:
            # 只展示独立复核的覆盖，不能把动作自动判错折算成已审答案正确率。
            view["metrics"][key] = _numbers(point["metrics"][key], "reviewed", "eligible")
    view["pair"] = None
    if pair:
        view["pair"] = {
            "before": number[pair["before"]],
            "paired_ok": pair["paired_ok"],
            "metrics": {
                key: _numbers(
                    pair["metrics"][key],
                    "paired",
                    "eligible",
                    "before",
                    "after",
                    "delta",
                    "improved",
                    "regressed",
                    "unchanged",
                    "unmeasured",
                )
                for key in quality
                if key in pair["metrics"]
            },
        }
    return view


def board(data):
    """生成可本机双击的单页，不嵌入逐题结果、运行编号、文件路径或配置。"""
    number = {run["run_id"]: i for i, run in enumerate(data["runs"], 1)}
    stages = [
        float(run["stage"][1:]) if "." in run["stage"] else int(run["stage"][1:])
        for run in data["runs"]
    ]
    series = {}
    for head in ("dev", "fixed", *(f"scale-{size}" for size in score.SCALES)):
        for track in TRACKS:
            key = f"{head}-{track}"
            group = data["series"].get(key)
            if not group:
                continue
            pairs = {pair["after"]: pair for pair in group["pairs"]}
            series[key] = [
                _board_point(point, pairs.get(point["run_id"]), number, track)
                for point in group["points"]
            ]
    payload = json.dumps(
        {"stages": stages, "series": series}, separators=(",", ":"), allow_nan=False
    )
    template = Path(__file__).with_name("office_board.html").read_text(encoding="utf-8")
    _require(template.count("__OFFICE_DATA__") == 1, "趋势页模板缺少唯一数据位置")
    return template.replace("__OFFICE_DATA__", payload.replace("<", r"\u003c"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runs", required=True, nargs="+", type=Path, help="包含 office.json 的运行目录"
    )
    parser.add_argument("--output", required=True, type=Path, help="新的比较报告目录")
    args = parser.parse_args(argv)
    try:
        output = args.output
        _require(not output.is_symlink() and not output.exists(), "输出目录已存在，拒绝覆盖")
        _require(not output.resolve().is_relative_to(HOME), "不得写入冻结题库")
        data = build_history(args.runs)
        report = render(data)
        dashboard = board(data)
        records = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
        output.mkdir(parents=True, exist_ok=False)
        (output / "history.json").write_text(records + "\n", encoding="utf-8")
        (output / "summary.md").write_text(report, encoding="utf-8")
        (output / "index.html").write_text(dashboard, encoding="utf-8")
    except (ValueError, TypeError, KeyError, OSError, OverflowError) as exc:
        print(f"无法生成办公集趋势报告，{exc}", file=sys.stderr)
        return 2
    print(output / "summary.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
