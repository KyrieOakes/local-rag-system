"""从开发组锁定清单生成离线对照页。只带出题号、分数及数值汇总。"""

import json
import re
from pathlib import Path

from tests.office_source import ROOT, checked, read


def locked_inputs(lock, root):
    inputs = []
    for name, digest in lock["inputs"].items():
        path = checked(root, name, digest)
        if path.name == "metrics.json":
            inputs.append((path.parent, read(path)))
    return inputs


def paired(base, trial):
    if base.keys() != trial.keys() or not all(re.fullmatch(r"Q-[0-9a-f]{16}", i) for i in base):
        raise ValueError("逐题分母或题号异常")
    return [
        [i, base[i]["r5"], trial[i]["r5"], base[i]["mrr10"], trial[i]["mrr10"]]
        for i in sorted(base)
    ]


def payload(lock):
    arms = {}
    reference = None
    for folder, report in locked_inputs(lock, ROOT):
        relative = (folder / "per-question.json").relative_to(ROOT).as_posix()
        if relative not in lock["inputs"]:
            raise ValueError("缺少锁定的逐题结果")
        rows = read(folder / "per-question.json")
        metrics = report.get("stats", report)
        diag = report.get("diagnostics", {})
        if "本机精排" in metrics:
            key, main = "rerank", "关闭"
        elif "300-0" in metrics:
            key, main = "chunk", "600-0"
        else:
            key, main = ("semantic" if diag else "lexical"), "原文"
        if reference is None:
            reference = rows[main]
        control = paired(reference, rows[main])
        if len(control) != 144 or any(a != b or c != d for _, a, b, c, d in control):
            raise ValueError("开发组基准不一致")
        for name, item in metrics.items():
            if name == main:
                continue
            data = paired(rows[main], rows[name])
            if (
                {i for i, a, b, *_ in data if b > a} != set(item["better"])
                or {i for i, a, b, *_ in data if b < a} != set(item["worse"])
                or sum(a == b for _, a, b, *_ in data) != item["same"]
            ):
                raise ValueError("逐题变化与汇总不一致")
            keep = ("r5", "doc5", "mrr10", "tasks", "r10", "r20", "added", "recovered")
            arm = {
                "base": {k: metrics[main][k] for k in keep if k in metrics[main]},
                "trial": {k: item[k] for k in keep if k in item},
                "rows": data,
            }
            if key in ("rerank", "chunk"):
                after = diag["local" if key == "rerank" else name]
                arm["http"] = [diag["600-0"]["p95"], after["p95"]]
                if key == "chunk":
                    arm["chunks"] = [diag["600-0"]["active_chunks"], after["active_chunks"]]
            arms[f"{key}/{name}"] = arm
    if len(arms) != 8:
        raise ValueError("M6 开发组应有八组对照")
    return arms


def render(arms, stats):
    counts = {key: s["counts"] for key, s in stats.items()}
    data = json.dumps({"arms": arms, "counts": counts}, ensure_ascii=False, allow_nan=False)
    html = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    return html.replace("__REPORT__", data.replace("<", r"\u003c"))
