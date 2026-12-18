"""M6.1 同题对照。只离线读取已完成的报告，保留所有失败和未测分母。"""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from statistics import mean

from evaluation.e6 import REFERENCE, percentile
from evaluation.m6_audit import evidence_paths
from evaluation.office_v1 import score
from evaluation.rrf_replay import load_candidates, measure
from tests.office_collect import usage
from tests.office_judge import PROVIDER_NAMES, cloud_run, run_label, totals
from tests.office_report import analyze_answers, consistent
from tests.office_source import (
    CLOCK,
    DIGEST,
    OFFICE,
    SCALES,
    load_snapshot,
    read,
    save,
    verify,
)

LABELS = {
    "answer": "应答",
    "list": "清单",
    "clarify": "澄清",
    "abstain": "无证据",
    "deny": "越权拒绝",
}


def measured(events):
    groups = {}
    for op in sorted({e["operation"] for e in events}):
        part = [e for e in events if e["operation"] == op]

        def total(key, part=part):
            return sum(e[key] for e in part) if all(e[key] is not None for e in part) else None

        timings = [e["latency_ms"] for e in part if e["latency_ms"] is not None]
        groups[op] = {
            **totals(part),
            "provider": part[0]["provider"],
            "model": part[0]["model"],
            "tokens": total("total_tokens"),
            "input": total("input_tokens"),
            "output": total("output_tokens"),
            "p50": percentile(timings, 0.5),
            "p95": percentile(timings, 0.95),
        }
    return groups


def actions(checks):
    positive = [v for v in checks.values() if v["target"] == "answer"]
    ok = [v for v in positive if v["measured"] and v.get("groups")]
    if not ok:
        raise ValueError("无可核实的应答题")
    return {
        "n": len(checks),
        "measured": sum(v["measured"] for v in checks.values()),
        "right": sum(v["action"] == v["target"] for v in checks.values()),
        "failed": [q for q, v in checks.items() if not v["measured"]],
        "targets": {
            k: [
                sum(x["target"] == x["action"] == k for x in checks.values()),
                sum(x["target"] == k for x in checks.values()),
            ]
            for k in LABELS
        },
        "exact": sum(x["target"] == "list" and x.get("set_exact") == 1 for x in checks.values()),
        "false_abstain": sum(x["action"] == "abstain" for x in positive),
        "false_clarify": sum(x["action"] == "clarify" for x in positive),
        "positive": len(positive),
        "eligible": len(ok),
        "coverage": mean(x["coverage"] for x in ok),
        "conservative": sum(x["coverage"] for x in ok) / len(positive),
        "complete": sum(x["all_hit"] for x in ok),
        "spans": sum(x["cited_spans"] for x in ok),
        "extra": sum(x["extra_spans"] for x in ok),
        "hit_groups": sum(x["hit_groups"] for x in ok),
        "groups": sum(x["groups"] for x in ok),
    }


def pair(before, after):
    if before.keys() != after.keys() or any(
        before[q]["target"] != v["target"] for q, v in after.items()
    ):
        raise ValueError("同题配对缺题或标准动作不同")
    delta = {"actions": {}, "coverage": {}}
    common = [q for q, v in after.items() if v["measured"] and before[q]["measured"]]
    required = [q for q in common if after[q]["target"] == "answer" and after[q].get("groups")]
    for key, group, value in (
        ("actions", common, lambda x: int(x["action"] == x["target"])),
        ("coverage", required, lambda x: x["coverage"]),
    ):
        gain = {q: value(after[q]) - value(before[q]) for q in group}
        delta[key] = {
            "paired": len(group),
            "better": [q for q in group if gain[q] > 0],
            "worse": [q for q in group if gain[q] < 0],
            "equal": sum(v == 0 for v in gain.values()),
            "delta": mean(gain.values()) if gain else None,
        }
    return {
        "before": actions(before),
        "after": actions(after),
        "change": delta,
        "unpaired": sorted(before.keys() - set(common)),
    }


def _require_fields(record, expected, label):
    # 逐字段比较 JSON 类型，避免 false 和 0、true 和 1 被当成相同配置。
    if not isinstance(record, dict):
        raise TypeError(f"{label}记录格式错误")
    for field, value in expected.items():
        if field not in record or json.dumps(record[field], sort_keys=True) != json.dumps(
            value, sort_keys=True
        ):
            raise ValueError(f"{label}字段不一致 {field}")


def check_parallel(folder, key, config, details):
    if "concurrency" not in config:
        return
    count = config["concurrency"]
    path = folder / f"{key}-answer.parallel.json"
    if not path.is_file():
        if count == 1:  # 串行采集不生成并发统计。
            return
        raise ValueError(f"{key} 缺少并发统计")
    questions = {str(i): 0 for i in range(1, count + 1)}
    events = questions.copy()
    for detail in details.values():
        worker = detail.get("worker", 1 if count == 1 else None)
        if type(worker) is not int or not 1 <= worker <= count:
            raise ValueError(f"{key} 并发通道编号异常")
        questions[str(worker)] += 1
        events[str(worker)] += len(detail["events"])
    _require_fields(
        read(path),
        {
            "questions": len(details),
            "concurrency": count,
            "test_slots": max(2, count),
            "questions_per_worker": questions,
            "events_per_worker": events,
        },
        f"{key} 并发统计",
    )


def answer_run(folder, suite, key, judged):
    rows = read(folder / f"{key}-answer.observations.json")
    details = read(folder / f"{key}-answer.details.json")
    consistent(rows, details, suite, "answer", True, judged=judged)
    if judged:
        check_parallel(folder, key, judged, details)
    expected = read(folder / f"{key}-answer.evidence.json")
    saved = read(folder / f"{key}-answer.scores.json")
    run = read(folder / f"{key}-answer.run.json")
    if rows != run["observations"] or score.score_run(suite, run) != saved:
        raise ValueError("问答计分不可复现")
    checks = analyze_answers(suite, rows, details, saved)
    if checks != expected or any(x["invalid_source"] for x in checks.values()):
        raise ValueError("引用核验不一致或来源异常")
    for row in rows:
        item = details[row["id"]]
        events = item["events"]
        n = sum(e["operation"] == "query_embedding" for e in events)
        if row["usage"] != usage(events) or n != len(item["topic_pools"]):
            raise ValueError("问答向量和模型事件不符")
        if (
            judged
            and row.get("action") == "answer"
            and not (
                item.get("judgment", {}).get("action")
                in ("answer", "partial", "compare", "selected")
                and item["claim_count"]
                and item["citations"]
            )
        ):
            raise ValueError("应答未通过云端判读或缺少引用")
    return checks, details


def audit_track(before, after, snap, judged, *, previous_judged=None):
    suite = score.load_suite(OFFICE, snap.split, scale=snap.scale)
    key = snap.key
    prompts = {q["id"]: q["question"] for q in snap.track("retrieval")}
    a, b = [load_candidates(folder, key, prompts, REFERENCE) for folder in (before, after)]
    imported, old = [read(p / f"{key}.import.json") for p in (after, before)]
    diag = imported["diagnostics"]
    index = read(after / f"{key}.embedding.json")
    if (
        imported["boundaries"] != old["boundaries"]
        or diag["index_profile"] != old["diagnostics"]["index_profile"]
        or diag["dimensions"] != 2560
        or diag["chunk_profile"] != "structure-600-0-v1"
        or diag["index_calls"] != len(index)
        or diag["active_chunk_count"] != sum(e["item_count"] for e in index)
        or any(
            e["operation"] != "embedding" or e["profile"] != "index." + diag["index_profile"]
            for e in index
        )
    ):
        raise ValueError("切块、向量空间或入库账本变化")
    observations = read(after / f"{key}-retrieval.observations.json")
    details = read(after / f"{key}-retrieval.details.json")
    consistent(observations, details, suite, "retrieval", True)
    calls = [*index, *(e for item in details.values() for e in item["events"])]
    if any(
        e["provider"] != "lmstudio"
        or e["run_id"] != run_label(judged)
        or e["model"] != "text-embedding-qwen3-embedding-4b"
        or e["status"] != "success"
        or e["estimated_cny"] != 0
        for e in calls
    ):
        raise ValueError("本机向量未按配置成功调用")
    delta = {}
    metrics = {}
    for branch in ("keyword", "dense", "fused"):
        delta[branch] = [q for q in a if a[q][branch] != b[q][branch]]
        metrics[branch], _ = measure(suite, branch, {q: v[branch] for q, v in b.items()})
        baseline = (
            read(after / f"{key}-retrieval.scores.json")
            if branch == "fused"
            else read(after / f"{key}-retrieval.branches.json")[branch]
        )
        if abs(baseline["metrics"]["recall_at_5"]["mean"] - metrics[branch]["r5"]) > 1e-10:
            raise ValueError("分路计分不一致")
    result = {
        "questions": len(a),
        "order_change": delta,
        "metrics": metrics,
        "p95": percentile([r["latency_ms"] for r in observations], 0.95),
    }
    if not snap.scale:
        previous, _ = answer_run(before, suite, key, previous_judged)
        current, answers = answer_run(after, suite, key, judged)
        result["comparison"] = pair(previous, current)
        result["evidence_paths"] = {
            q: evidence_paths(
                suite.gold[q]["evidence_groups"],
                record,
                answers[q] if current[q]["measured"] else None,
            )
            for q, record in b.items()
        }
        calls.extend(e for item in answers.values() for e in item["events"])
        # answer_run 已按每题 worker 逐一核实问答通道标签。入库及独立检索仍是固定标签。
        provider = judged["provider"]
        cloud = [
            e for item in answers.values() for e in item["events"] if e["provider"] == provider
        ]
        result["provider"] = provider
        result["concurrency"] = judged.get("concurrency", 1)
        result[provider] = totals(cloud)
        if not cloud or result[provider] != read(after / f"{key}-answer.{provider}.json"):
            raise ValueError("缺少云端实测或汇总与账本不符")
        result["status"] = dict(Counter(v.get("status", v.get("error")) for v in answers.values()))
        result["latency"] = [
            read(p / f"{key}-answer.scores.json")["metrics"]["latency_ms"] for p in (before, after)
        ]
    if any(
        e["provider"] not in ("lmstudio", judged["provider"])
        or e["scope"] != "evaluation"
        or e["actual_cny"] is not None
        for e in calls
    ):
        raise ValueError("模型配置或计量标签错误")
    result["usage"] = measured(calls)
    return result


def render(before, after, tracks, *, stages=("M6", "M6.1")):
    baseline, stage = stages
    provider_name = PROVIDER_NAMES[tracks["dev"]["provider"]]
    concurrency = tracks["dev"]["concurrency"]
    lines = [
        f"# {stage} · {provider_name} 问答并发 {concurrency} · 同题核验",
        "",
        f"[{baseline} 对照](../../{baseline}/{before.name}/summary.md) · [{stage} 实测](../{after.name}/summary.md) · [逐题配对与原文去向](audit.json)",
        "",
        (
            "按各自轨道复算冻结评分，逐题核对 BM25、向量与融合全序、原文分段和索引版本。问答单独检查模型决策、引用区间与计量。"
            "独立检索逐题执行，按冻结顺序汇总。问答并发设置变化会影响延迟。动作匹配和引用覆盖不能代替人工正确性。"
        ),
        "",
        "| 轨道 | 题数 | 三路全序变化题数 | BM25 | 向量 | 融合 Recall@5 | 搜索 P95 ms |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for key, r in tracks.items():
        changes = " / ".join(str(len(v)) for v in r["order_change"].values())
        metrics = " | ".join(f"{m['r5']:.2%}" for m in r["metrics"].values())
        lines.append(f"| {key} | {r['questions']} | {changes} | {metrics} | {r['p95']} |")
    for key, r in tracks.items():
        if "comparison" not in r:
            continue
        c = r["comparison"]
        a, b = c["before"], c["after"]
        lines.extend(
            ["", f"## {key} 问答", "", f"| 指标 | {baseline} | {stage} |", "|---|---:|---:|"]
        )
        for action, label in LABELS.items():
            lines.append(
                f"| {label}动作 | "
                + " | ".join("/".join(map(str, x["targets"][action])) for x in (a, b))
                + " |"
            )
        for label, field in [
            ("清单集合完全一致题数", "exact"),
            ("应答却无证据", "false_abstain"),
            ("应答却澄清", "false_clarify"),
            ("应答题完整覆盖数", "complete"),
            ("结论引用区间", "spans"),
            ("额外引用区间", "extra"),
        ]:
            lines.append(f"| {label} | {a[field]} | {b[field]} |")
        for label, top, bot in [
            ("动作匹配 / 已测", "right", "measured"),
            ("执行完成", "measured", "n"),
            ("必要组命中数", "hit_groups", "groups"),
            ("覆盖率分母", "eligible", "positive"),
        ]:
            lines.append(f"| {label} | {a[top]}/{a[bot]} | {b[top]}/{b[bot]} |")
        for label, field in [("逐题平均引用覆盖", "coverage"), ("应答题保守覆盖", "conservative")]:
            lines.append(f"| {label} | {a[field]:.2%} | {b[field]:.2%} |")
        for pct in ("p50", "p95"):
            lines.append(
                f"| 首次问答 {pct.upper()} ms | {r['latency'][0][pct]:.1f} | {r['latency'][1][pct]:.1f} |"
            )
        lines.extend(
            [
                "",
                "覆盖指标只取应直接回答的有标注题，保守值对执行失败计零。额外引用指未完整覆盖任一标注组的去重区间，不能直接判为无用。",
            ]
        )
        for k, label in [("actions", "动作"), ("coverage", "引用覆盖")]:
            diff = c["change"][k]
            lines.extend(
                [
                    "",
                    f"{label}同题可比 {diff['paired']} 道，改善 {len(diff['better'])}，退步 {len(diff['worse'])}，持平 {diff['equal']}。"
                    + "退步题号 "
                    + ("、".join(diff["worse"]) or "无")
                    + "。",
                ]
            )
        lines.extend(["", "执行失败未配对 " + ("、".join(c["unpaired"]) or "无") + "。"])
    lines.extend(
        [
            "",
            f"## {provider_name} 判读与本机向量用量",
            "",
            "逐请求汇总，失败调用计入。Token 缺项时分项总数保持未知，已知数仍可在审计 JSON 中核对。标价只合计有费率和用量的请求，本机向量按零元估算，账单实扣未知。",
            "",
            "| 分组 | 提供方 | 操作 | 次数 | 失败 | 输入 / 输出 Token | 未知总量次数 | 已知标价估算（元） | 缺价次数 | P50 / P95 ms |",
            "|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for key, r in tracks.items():
        for op, c in r["usage"].items():
            tokens = " / ".join(
                str(c[f]) if c[f] is not None else "未知" for f in ("input", "output")
            )
            lines.append(
                f"| {key} | {c['provider']} | {op} | {c['calls']} | {c['failures']} | {tokens} | {c['missing_tokens']} | "
                f"{c['known_cny']:.8f} | {c['unpriced']} | {c['p50']} / {c['p95']} |"
            )
    return "\n".join(lines) + "\n"


def check_lock(after, chosen, lock, *, baseline=None):
    fields = (
        "stage",
        "mode",
        "dataset_sha256",
        "source_sha256",
        "adapters",
        "clock",
        "answer",
        "retrieval",
    )
    if chosen.get("suite") != "all" or any(k not in chosen for k in fields):
        raise ValueError("锁定核验需要完整的全量评测配置")
    raw = lock.read_bytes()
    record = json.loads(raw)
    _require_fields(record, {k: chosen[k] for k in fields}, "锁定配置")
    if baseline is not None:
        if record.get("baseline", baseline) != baseline:
            raise ValueError("锁定的对照轮次不一致")
        limits = record.get("limits", {})
        if not isinstance(limits, dict) or any(
            k in limits and limits[k] != chosen.get(k) for k in ("suite", "stop_after_cny")
        ):
            raise ValueError("锁定的范围或费用观察线不一致")
    _require_fields(
        read(after / "source.json"), {"source_sha256": chosen["source_sha256"]}, "锁定源码"
    )
    return sha256(raw).hexdigest()


def run(before, after, output, lock=None):
    verify()
    ref, chosen = (read(p / "office.json") for p in (before, after))
    result = {"m6": before.name, "m61": after.name}
    if lock is not None:
        result["lock_sha256"] = check_lock(after, chosen, lock)
    if (
        any(env["clock"] != CLOCK or env["dataset_sha256"] != DIGEST for env in (ref, chosen))
        or ref["stage"] != "M6"
        or ref["mode"] != "local"
        or ref["suite"] != "all"
        or chosen["stage"] != "M6.1"
        or chosen["suite"] not in ("dev", "all")
        or not cloud_run(chosen)
        or ref["retrieval"] != chosen["retrieval"]
    ):
        raise ValueError("仅接受 M6 和 M6.1 同范围记录")
    snapshots = [load_snapshot("dev")]
    if chosen["suite"] == "all":
        snapshots += [load_snapshot("fixed"), *(load_snapshot("dev", n) for n in SCALES)]
    tracks = {s.key: audit_track(before, after, s, chosen["answer"]) for s in snapshots}
    output.mkdir(parents=True, exist_ok=False)
    save(output / "audit.json", {**result, "tracks": tracks})
    (output / "summary.md").write_text(render(before, after, tracks))
    print(output / "summary.md")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("before", "after", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--lock", type=Path, help="按正式评测前的 lock.json 核验全量配置和源码")
    run(**vars(parser.parse_args()))
