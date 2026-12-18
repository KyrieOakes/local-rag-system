"""从浏览器记录计算 E4。相同等待时长分别比较，不把接收、心跳或文字动画算作结果。"""

import itertools
from math import ceil

MODES = {"json": "完整 JSON", "progress": "仅进度 SSE", "stream": "证据和结论增量 SSE"}


def quantile(values, p):
    values = sorted(v for v in values if v is not None)
    return values[ceil(len(values) * p) - 1] if values else None


def evaluate(row):
    mode, events, dom = row["mode"], row["events"], row["dom"]
    errors = []
    if row.get("error"):
        errors.append("浏览器执行失败")
    if row.get("requests", 1) != 1:
        errors.append("浏览器重复提交或漏发")
    if row["dispatches"] != 1:
        errors.append("模型调用数不符")
    names = [e["event"] for e in events]
    if not names or names[-1] != "done" or names.count("done") != 1:
        errors.append("缺少唯一正常终态")
    if [e["seq"] for e in events] != list(range(1, len(events) + 1)):
        errors.append("序号丢失或重复")
    wait = row["wait"] * 1000
    if not all(k in dom for k in ("source", "claim", "second", "done", "cancel")):
        errors.append("页面缺少引用、两条结论、取消或终态")
    if dom.get("done", 0) < wait * 0.95:
        errors.append("没有完成规定等待")
    if mode != "json":
        if (
            "progress" not in names
            or "accepted" not in names
            or dom.get("progress", wait) >= wait / 2
        ):
            errors.append("等待期间未及时渲染真实进度")
        if not events or events[0]["ms"] >= wait / 2:
            errors.append("流式事件未提前到达")
    if mode == "stream":
        arrivals = [e["ms"] for e in events if e["event"] == "claim"]
        if len(arrivals) != 2 or not (
            dom.get("source", wait) < arrivals[0]
            and dom.get("claim", wait * 2) < arrivals[-1]
            and arrivals[-1] - arrivals[0] >= wait * 0.4
        ):
            errors.append("证据或首条结论未在下一条到达前渲染")
    elif any(k in names for k in ("source", "claim")):
        errors.append("对照组提前收到增量事实")
    useful = min((dom[k] for k in ("source", "claim") if k in dom), default=None)
    visible = sorted([0, *row.get("changes", [])])
    if len(visible) == 1:
        visible = sorted([0, *(v for k, v in dom.items() if k != "cancel")])
    return {
        "useful_ms": useful,
        "progress_ms": dom.get("progress"),
        "source_ms": dom.get("source"),
        "claim_ms": dom.get("claim"),
        "done_ms": dom.get("done"),
        "silence_ms": max((b - a for a, b in itertools.pairwise(visible)), default=None),
        "errors": errors,
    }


def summary(records, cancellation, *, stage="M4"):
    lines = [
        f"# {stage} · E4 浏览器慢响应对照",
        "",
        "固定两份虚构开发日志和同一题。隔离 PostgreSQL、FastAPI、Vite 桌面网页与 Chromium 实测，模型传输在本机按时释放两条有证据的完整结论。两条分别在等待预算的 1/2 和结束时释放。每次重新打开页面，轮换三种模式的执行顺序，无真实云端扣费。",
        "",
        "浏览器从点击发送计时，记录响应读取时刻与 MutationObserver 观察到的 DOM 变化。首条可用结果取可打开的证据或核验结论首次出现。最长无反馈间隔只看阶段和内容变化，计时器、心跳和重复文本不计。DOM 时刻不包含屏幕合成延迟。",
        "",
        "各时间列单位为毫秒，同一格依次为 P50 / P95，采用最近秩。小样本 P95 接近最大值，不能外推线上服务延迟。破折号表示该模式没有增量进度或无有效样本。",
        "",
        "| 等待 | 模式 | 通过 / 总数 | 真实进度 | 首个可用结果 | 首条结论 | 最长无反馈 | 完成 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for wait in sorted({x["wait"] for x in records}):
        for mode, name in MODES.items():
            rows = [x for x in records if x["mode"] == mode and x["wait"] == wait]
            passed = [x for x in rows if not x["metrics"]["errors"]]
            cells = []
            for field in ("progress_ms", "useful_ms", "claim_ms", "silence_ms", "done_ms"):
                values = [x["metrics"][field] for x in passed]
                median = quantile(values, 0.50)
                cells.append(f"{median} / {quantile(values, 0.95)}" if median is not None else "—")
            lines.append(
                f"| {wait} 秒 | {name} | {len(passed)} / {len(rows)} | " + " | ".join(cells) + " |"
            )
    lines.extend(
        [
            "",
            (
                f"另测取消后新增模型调用 {cancellation['after_cancel']} 次。"
                f"取消前已发起 {cancellation['before_cancel']} 次，已发出的请求仍可能计费。"
                f"取消后后台传输关闭核验{'通过' if cancellation['closed'] else '未通过'}。"
            ),
            "",
            "逐事件时刻、DOM 时刻及失败项见 [e4.json](e4.json)。[实验环境](environment.json) 记录浏览器、依赖和脚本摘要。",
        ]
    )
    return "\n".join(lines) + "\n"
