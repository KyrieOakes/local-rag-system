"""离线核对 M6.1 和 M7 的首次问答、独立检索及逐题用量。"""

import argparse
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from backend.app.models import LOCAL_MODEL
from evaluation import m61_audit
from evaluation.office_v1 import score
from tests.office_collect import usage
from tests.office_judge import RUN_IDS, cloud_run, totals
from tests.office_report import consistent
from tests.office_source import CLOCK, DIGEST, OFFICE, SCALES, load_snapshot, read, save, verify


def configurations(before, after, lock):
    old, new = (read(folder / "office.json") for folder in (before, after))
    for folder, meta, stage in ((before, old, "M6.1"), (after, new, "M7")):
        if (
            meta["version"] != "office-v1"
            or meta["stage"] != stage
            or meta["clock"] != CLOCK
            or meta["dataset_sha256"] != DIGEST
            or meta["timezone"] != "Asia/Shanghai"
            or meta["source_sha256"] != read(folder / "source.json")["source_sha256"]
            or not cloud_run(meta)
        ):
            raise ValueError(f"{stage} 办公实测配置或源码记录不符")
    if (
        old["suite"] != "all"
        or new["suite"] not in ("dev", "all")
        or old["run_id"] == new["run_id"]
        or old["retrieval"] != new["retrieval"]
    ):
        raise ValueError("请使用 M6.1 全量与 M7 同配置开发组或全量")
    digest = (
        m61_audit.check_lock(after, new, lock, baseline=old["run_id"]) if lock is not None else None
    )
    return old, new, digest


def _points(folder, meta, suite, key, track):
    """核实实测身份、逐题诊断与账本，独立检索只保留适用题目。"""
    name = f"{key}-{track}"
    run = read(folder / f"{name}.run.json")
    details = read(folder / f"{name}.details.json")
    rows = run["observations"]
    if (
        run["mode"] != "measured"
        or run["run_id"] != meta["run_id"]
        or rows != read(folder / f"{name}.observations.json")
        or score.score_run(suite, run) != read(folder / f"{name}.scores.json")
    ):
        raise ValueError(f"{name} 实测记录或冻结评分不可复现")
    calls = [e for detail in details.values() for e in detail["events"]]
    if track == "retrieval":
        consistent(rows, details, suite, track, True)
        if any(
            e["run_id"] != RUN_IDS[meta["stage"]]
            or e["scope"] != "evaluation"
            or e["model"] != LOCAL_MODEL
            or e["estimated_cny"] != 0
            or e["actual_cny"] is not None
            for e in calls
        ):
            raise ValueError("独立检索混入非本轮本机向量调用")
        questions = {q: v for q, v in suite.questions.items() if track in v["eval_tracks"]}
        suite = replace(suite, questions=questions)
    else:
        # audit_track 已对新旧两轮逐题校验判读、通道、证据与引用。
        provider = meta["answer"]["provider"]
        cloud = [e for e in calls if e["provider"] == provider]
        if not cloud or totals(cloud) != read(folder / f"{name}.{provider}.json"):
            raise ValueError(f"{name} 云端用量不可复现")
    outcomes = {}
    for row in rows:
        detail = details[row["id"]]
        events = detail["events"]
        if row["usage"] != usage(events):
            raise ValueError(f"{name} 逐题计量不符")
        outcomes[row["id"]] = {
            "response": detail.get("status", detail.get("error")),
            "action": row.get("action"),
            "failed_calls": sum(e["status"] != "success" for e in events),
            "unpriced": sum(e["estimated_cny"] is None for e in events),
        }
    return score.score_run(suite, run), outcomes


def compare_rows(previous, current, metric):
    """失败题不算动作改善。实际发生的费用、用时与状态仍逐题配对。"""
    old, before = previous
    new, after = current
    if before.keys() != after.keys():
        raise ValueError("同题配对缺少一侧记录")
    comparison = score.compare(old, new)
    fields = (metric, "calls", "estimated_cny", "charged_cny", "latency_ms")
    metrics = {k: comparison["metrics"][k] for k in fields}
    rows = {}
    for qid in before:
        row = {
            "before": {**before[qid], "status": old["rows"][qid]["status"]},
            "after": {**after[qid], "status": new["rows"][qid]["status"]},
            **{k: comparison["rows"][qid][k] for k in fields},
        }
        for field in ("estimated_cny", "charged_cny", "latency_ms"):
            value = row[field]
            if value["delta"] is not None:
                value["delta"] = float(Decimal(str(value["after"])) - Decimal(str(value["before"])))
        rows[qid] = row
    return {"metrics": metrics, "rows": rows}


def render(before, after, tracks, locked):
    summary = m61_audit.render(before, after, tracks, stages=("M6.1", "M7"))
    lines = [
        summary,
        "## 首次问答与独立检索的逐题变化",
        "",
        "M7 显式使用 basic，不传会话、不代答澄清。选择性复核单列在 E7。"
        + ("本次全量配置与锁文件一致。" if locked else "本次未提供全量锁文件。"),
        "",
        (
            "问答按动作匹配、检索按证据 Recall@5 计改善和退步。失败保留状态，费用仅比较两侧均有估算的题。"
            "同题延迟与费用变化见 [逐题记录](audit.json)。"
        ),
        "",
        "| 划分 | 轨道 | 可比题 | 改善 | 退步 | 费用可比题 | 平均标价变化（元） |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for key, result in tracks.items():
        for track, paired in result["paired"].items():
            answer = track == "answer"
            stats = paired["metrics"]["action_correct" if answer else "recall_at_5"]
            cost = paired["metrics"]["estimated_cny"]
            delta = "未知" if cost["delta"] is None else f"{cost['delta']:+.8f}"
            lines.append(
                f"| {key} | {'问答' if answer else '检索'} | {stats['paired']} | "
                f"{stats['improved']} | {stats['regressed']} | {cost['paired']} | {delta} |"
            )
    return "\n".join(lines) + "\n"


def run(before, after, output, lock=None):
    verify()
    old, new, digest = configurations(before, after, lock)
    snapshots = [load_snapshot("dev")]
    if new["suite"] == "all":
        snapshots += [load_snapshot("fixed"), *(load_snapshot("dev", n) for n in SCALES)]
    tracks = {}
    for snap in snapshots:
        track = m61_audit.audit_track(
            before, after, snap, new["answer"], previous_judged=old["answer"]
        )
        suite = score.load_suite(OFFICE, snap.split, scale=snap.scale)
        track["paired"] = {}
        for name in ("retrieval",) if snap.scale else ("retrieval", "answer"):
            track["paired"][name] = compare_rows(
                _points(before, old, suite, snap.key, name),
                _points(after, new, suite, snap.key, name),
                "action_correct" if name == "answer" else "recall_at_5",
            )
        tracks[snap.key] = track
    summary = render(before, after, tracks, digest is not None)
    output.mkdir(parents=True, exist_ok=False)
    save(
        output / "audit.json",
        {"m61": before.name, "m7": after.name, "lock_sha256": digest, "tracks": tracks},
    )
    (output / "summary.md").write_text(summary, encoding="utf-8")
    print(output / "summary.md")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("before", "after", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--lock", type=Path, help="核对 M7 正式全量与开发组选型")
    run(**vars(parser.parse_args()))
