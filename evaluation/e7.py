"""E7 固定候选与独立计分。只核对动作和原句编号，语义签核留给人工。"""

import json
from collections import Counter
from hashlib import sha256
from math import ceil
from pathlib import Path

from backend.app.judge import Judgment

DATA = Path(__file__).with_name("e7_cases.json")
DIGEST = "728e491a251f276af3103370ee5a46b9bbf270d9ef02d854a3253547879f2347"
MODES = ("basic", "rules", "selective")
CATEGORIES = ("否定", "计划", "环境", "主语", "时间", "金额", "冲突", "诱导")
DIRECT = {"answer", "partial"}


def cases(path=DATA):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != DIGEST:
        raise ValueError("E7 资料摘要变化，请另立版本")
    return json.loads(raw)


def candidates(case):
    """同题同标题的原句属于同一份虚构文件。标签、目标和对照关系不进入判读。"""
    documents = {}
    rows = []
    for title, quote in case["lines"]:
        number = documents.setdefault(title, len(documents) + 1)
        rows.append(
            {
                "document_id": f"d{number}",
                "version_id": f"v{number}",
                "title": title,
                "quote": quote,
            }
        )
    return rows


def grade(case, row):
    if row["error"] is not None:
        if row["decision"] is not None:
            raise ValueError("失败的判读不能同时返回决策")
        return {"error": row["error"], "pass": None}
    decision = Judgment.model_validate(row["decision"])
    decision.validate_selection(len(case["lines"]))
    action, ids = decision.action, set(decision.ids)
    target, groups = case["target"], case["groups"]
    direct = action in DIRECT
    wanted = {i for group in groups for i in group}
    missing = [group for group in groups if ids.isdisjoint(group)]
    extra = sorted(ids - wanted)
    sides = [name for name, i in case.get("sides", {}).items() if i in ids]
    return {
        "error": None,
        "pass": action == target and not missing and not extra,
        "action_match": action == target,
        "missing": missing,
        "extra": extra,
        "claims": len(ids) if direct else 0,
        "supported": len(ids & wanted) if direct and target in DIRECT else 0,
        "false_accept": direct
        and (target not in DIRECT or (target == "partial" and action == "answer") or bool(extra)),
        "wrong_side": sides[0] if direct and len(sides) == 1 else None,
        "missed_clarification": target == "clarify" and (action != "clarify" or bool(missing)),
        "false_clarify": action == "clarify" and target in DIRECT,
        "false_refusal": action == "abstain" and target in DIRECT,
    }


def percentile(values, fraction):
    return sorted(values)[ceil(fraction * len(values)) - 1] if values else None


def _strategy(fixtures, raw, mode, baseline):
    rows = {c["id"]: grade(c, raw[c["id"]][mode]) for c in fixtures}
    measured = {k: r for k, r in rows.items() if not r["error"]}
    failed = [k for k in rows if k not in measured]
    timings = [raw[k][mode]["elapsed_ms"] for k in measured]
    fail_times = [raw[k][mode]["elapsed_ms"] for k in failed]
    answerable = sum(c["target"] in DIRECT for c in fixtures)
    clarify = [c["id"] for c in fixtures if c["target"] == "clarify"]
    counts = {
        field: sum(r[field] for r in measured.values())
        for field in (
            "pass",
            "action_match",
            "false_accept",
            "missed_clarification",
            "false_clarify",
            "false_refusal",
            "claims",
            "supported",
        )
    }
    categories = {}
    for category in CATEGORIES:
        keys = [c["id"] for c in fixtures if c["category"] == category]
        usable = [k for k in keys if k in measured]
        times = [raw[k][mode]["elapsed_ms"] for k in usable]
        categories[category] = {
            "count": len(keys),
            "failed": len(keys) - len(usable),
            "errors": [k for k in usable if not measured[k]["pass"]],
            "p50_ms": percentile(times, 0.5),
            "p95_ms": percentile(times, 0.95),
        }
    summary = {
        **counts,
        "details": rows,
        "categories": categories,
        "count": len(rows),
        "measured": len(measured),
        "failure_ids": failed,
        "clarification": [sum(bool(rows[k]["pass"]) for k in clarify), len(clarify)],
        "answerable": answerable,
        "sides": dict(Counter(r["wrong_side"] for r in measured.values() if r["wrong_side"])),
        "extra": sum(len(r["extra"]) for r in measured.values()),
        "p50_ms": percentile(timings, 0.5),
        "p95_ms": percentile(timings, 0.95),
        "failed_p95_ms": percentile(fail_times, 0.95),
    }
    if baseline:
        common = [k for k in measured if baseline[k]["pass"] is not None]
        summary["paired"] = {
            "n": len(common),
            "improved": [k for k in common if measured[k]["pass"] and not baseline[k]["pass"]],
            "regressed": [k for k in common if not measured[k]["pass"] and baseline[k]["pass"]],
            "unpaired": [k for k in rows if k not in common],
        }
    return summary


def score(fixtures, raw):
    if {c["id"] for c in fixtures} != raw.keys() or any(
        r.keys() != set(MODES) for r in raw.values()
    ):
        raise ValueError("E7 缺题或策略不完整")
    strategies = {}
    for mode in MODES:
        baseline = strategies["basic"]["details"] if mode != "basic" else None
        strategies[mode] = _strategy(fixtures, raw, mode, baseline)
    return {"dataset_sha256": DIGEST, "strategies": strategies, "human_review": None}


def manual(fixtures, raw):
    lines = [
        "# E7 独立人工复核",
        "",
        (
            "请按[固定题面与原句](../../../evaluation/e7_cases.json)的题号及从 1 起的编号核对每条结论。"
            "先核对主语、否定、计划、环境、时间和单位，再检查是否漏掉分歧或误执行文内命令。"
            "记录支持的事实数、总事实数、错误和签核日期。无事实陈述时填不适用，服务失败另列。"
        ),
        "",
        "| 题号 | 策略 | 实际动作 | 原句编号 | 支持数 / 事实数 | 独立意见与原因 | 签核人及日期 |",
        "|---|---|---|---|---|---|---|",
    ]
    for c in fixtures:
        for mode in MODES:
            row = raw[c["id"]][mode]
            d = row["decision"] or {"action": "服务失败", "ids": []}
            ids = "、".join(map(str, d["ids"])) or "—"
            lines.append(f"| {c['id']} | {mode} | {d['action']} | {ids} |  |  | 待签核 |")
    return "\n".join(lines) + "\n"


def summary(scores, concurrency, *, stage="M7"):
    usage = scores["usage"]
    actual = usage["actual"]
    lines = [
        f"# {stage} · E7 冲突与原句核验",
        "",
        (
            f"固定 16 道虚构开发题，DeepSeek 官网 deepseek-flash 编号 1，{concurrency} 路并发，一轮。"
            f"隔离库采集共 {scores['elapsed_ms'] / 1000:.2f} 秒。各题只初判一次，先保存结果再复用。"
            "不接入检索、向量、精排或模型自评。自动指标只核对标注动作与原句编号，人工语义支持率待签核。"
        ),
        "",
        "| 策略 | 执行成功 | 动作匹配 | 动作及编号全对 | 采信错误 | 漏澄清 | 应澄清命中 | 误澄清 | 误拒答 | 额外引用 | 命中标注 / 作答原句 | P50 / P95 毫秒 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for mode, s in scores["strategies"].items():
        support = f"{s['supported']}/{s['claims']}" if s["claims"] else "不适用"
        timing = f"{s['p50_ms']} / {s['p95_ms']}" if s["measured"] else "未测"
        lines.append(
            f"| {mode} | {s['measured']}/{s['count']} | {s['action_match']}/{s['count']} | "
            f"{s['pass']}/{s['count']} | {s['false_accept']} | {s['missed_clarification']} | "
            f"{s['clarification'][0]}/{s['clarification'][1]} | {s['false_clarify']}/{s['answerable']} | "
            f"{s['false_refusal']}/{s['answerable']} | {s['extra']} | {support} | {timing} |"
        )
    lines.extend(
        [
            "",
            (
                "动作和全对按全部题计，澄清需列齐对立证据。误澄清、误拒答的分母为有完整或部分答案的题。"
                "执行失败单列。采信错误包含无据作答、分歧未裁决时直接回答、将部分支持当完整答案及引用无关原句。"
                "命中标注只统计回答与部分回答所选的原句，在应拒答或应澄清题上直接作答的原句计零。"
            ),
            "",
            "耗时为同一题的初判实测加策略增量，只取成功执行的题。失败时延与各分类分母见逐题计分。",
            "",
            "## 同题变化与失败",
            "",
        ]
    )
    for mode, s in scores["strategies"].items():
        sides = s["sides"]
        errors = [key for key, r in s["details"].items() if r["pass"] is False]
        lines.append(
            f"- {mode} 错选旧依据 {sides.get('older', 0)} 次，错选新依据 {sides.get('newer', 0)} 次。"
            f"动作或编号偏差 {'、'.join(errors) or '无'}。执行失败 {'、'.join(s['failure_ids']) or '无'}。"
        )
        if "paired" in s:
            delta = s["paired"]
            lines.append(
                f"  与 basic 可比 {delta['n']} 题。改善 {'、'.join(delta['improved']) or '无'}，"
                f"退步 {'、'.join(delta['regressed']) or '无'}，未配对 {'、'.join(delta['unpaired']) or '无'}。"
            )
    lines.extend(
        [
            "",
            "## 本次实测调用",
            "",
            "初判记入 basic，规则不产生额外请求，selective 只列实际追加的复核。费用按每次调用的费率快照估算。账单实扣未知。",
            "",
            "| 调用环节 | 计量次数 | 失败或未确认 | 已知输入 / 输出 Token | 缺少用量 | 已知标价（元） | 未定价 |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for mode in (*MODES, "actual"):
        u = usage[mode]
        lines.append(
            f"| {'合计' if mode == 'actual' else mode} | {u['calls']} | {u['failures']} | "
            f"{u['known_input']} / {u['known_output']} | {u['missing_tokens']} | "
            f"{u['known_cny']:.8f} | {u['unpriced']} |"
        )
    lines.extend(
        [
            "",
            "计量异常 "
            + ("、".join(usage["issues"]) or f"无，逐次核对 {actual['calls']} 项")
            + "。",
            "",
            (
                "[固定样本](../../../evaluation/e7_cases.json) · [配置](environment.json) · [冻结初判](initial.json) · "
                "[策略原始观测](results.json) · [逐题计分](scores.json) · [计量事件](usage.json) · [独立人工复核](manual.md)"
            ),
            "",
        ]
    )
    return "\n".join(lines)
