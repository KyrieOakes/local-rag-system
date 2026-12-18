"""M7.5 开发组复查。显式 --live 会调用本机向量与云端问答，结果仅代表本次子集。"""

import argparse
import os
from dataclasses import replace
from datetime import datetime
from multiprocessing import get_context
from pathlib import Path
from zoneinfo import ZoneInfo

from tests.office_judge import CLOUD_MODE, DEFAULT_LIMIT, CloudBudget, config_for, counts, totals
from tests.office_parallel import concurrency
from tests.office_source import CLOCK, DIGEST, OFFICE, ROOT, checked, load_snapshot, read, save, sha

BASE = ROOT / "reports/M7/20261217-172810-办公集与规模"
REVIEW = ROOT / "reports/M7/20261217-173841-M7里程碑/review.json"
KEY = "dev-answer"


def selection():
    """在采集进程外选题。对照只用 M7 实测动作匹配的题，最终按冻结顺序派发。"""
    review = [r["id"] for r in read(REVIEW)["dev"]["review"]]
    evidence = read(BASE / f"{KEY}.evidence.json")
    rows = read(BASE / f"{KEY}.scores.json")["rows"]
    controls = {}
    for target in sorted({e["target"] for e in evidence.values()}):
        eligible = [
            k
            for k in sorted(rows)
            if k not in review
            and evidence[k]["target"] == target
            and rows[k]["status"] == "ok"
            and rows[k]["metrics"]["action_correct"] == 1
        ]
        controls[target] = eligible[:2]
    selected = set(review).union(*controls.values())
    ids = [r["id"] for r in read(BASE / f"{KEY}.observations.json") if r["id"] in selected]
    if len(ids) != len(review) + 2 * len(controls) or len(ids) != len(selected):
        raise ValueError("M7 复查与对照题不完整或有重复")
    return {"ids": ids, "review": review, "controls": controls}


def capture(output, ids, workers):
    """独立进程只接收题号，不接收历史动作、分组或标注。"""
    from backend.app.chat import load_chat
    from tests.office_collect import backend_hash, collect

    snap = load_snapshot("dev")
    questions = [q for q in snap.questions if q["id"] in ids]
    if [q["id"] for q in questions] != ids:
        raise ValueError("开发组题号与冻结顺序不一致")
    budget = CloudBudget(os.getenv("OFFICE_CNY_LIMIT", DEFAULT_LIMIT))
    answer = config_for(load_chat(), stage="M7.5")
    config = {
        "stage": "M7.5",
        "experiment": "M7.5-focus",
        "suite": "dev",
        "mode": CLOUD_MODE,
        "run_id": output.name,
        "dataset_sha256": DIGEST,
        "clock": CLOCK,
        "created_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "retrieval": {"allow_cloud": False, "allow_rerank": False},
        "answer": {**answer, "concurrency": workers},
        "stop_after_cny": str(budget.limit),
    }
    save(output / "environment.json", config)
    digest, files = backend_hash(ROOT / "backend")
    save(output / "source.json", {"source_sha256": digest, "files": files})
    print(
        f"开发组 {len(ids)} 题 · {answer['model']} · 并发 {workers} · 观察线 {budget.limit} 元",
        flush=True,
    )
    collect(
        replace(snap, questions=questions),
        output,
        ["answer"],
        hybrid=True,
        judge=True,
        budget=budget,
    )
    if backend_hash(ROOT / "backend")[0] != digest:
        raise ValueError("采集期间后端发生变化，保留原始记录")


def grade(folder, suite):
    from evaluation.office_v1 import score
    from tests.office_report import analyze_answers, consistent

    config = read(folder / "environment.json")
    if config["dataset_sha256"] != DIGEST or config["clock"] != CLOCK:
        raise ValueError("题库摘要或时钟与 M7 不一致")
    obs = read(folder / f"{KEY}.observations.json")
    details = read(folder / f"{KEY}.details.json")
    if folder == BASE:
        obs = [r for r in obs if r["id"] in suite.questions]
        details = {i: details[i] for i in suite.questions}
    if [r["id"] for r in obs] != list(suite.questions):
        raise ValueError("实测题序不符")
    consistent(obs, details, suite, "answer", hybrid=True, judged=config["answer"])
    run = {**suite.meta, "mode": "measured", "run_id": config["run_id"], "observations": obs}
    scores = score.score_run(suite, run)
    checks = analyze_answers(suite, obs, details, scores)
    if folder == BASE:
        original = read(BASE / f"{KEY}.scores.json")
        if any(scores["rows"][i] != original["rows"][i] for i in suite.questions):
            raise ValueError("M7 子集复算与原记录不一致")
    else:
        save(folder / f"{KEY}.run.json", run)
        save(folder / f"{KEY}.scores.json", scores)
        save(folder / f"{KEY}.evidence.json", checks)
    cloud = [
        e
        for d in details.values()
        for e in d["events"]
        if e["provider"] == config["answer"]["provider"]
    ]
    usage = {"operations": counts(details), "cloud": totals(cloud), "config": config["answer"]}
    return scores, checks, details, usage


def report(output, sample):
    from evaluation.office_v1 import score

    suite = score.load_suite(OFFICE, "dev")
    suite = replace(suite, questions={i: suite.questions[i] for i in sample["ids"]})
    old, left, previous, before = grade(BASE, suite)
    new, right, current, after = grade(output, suite)
    pair = score.compare(old, new)
    save(output / "comparison.json", pair)
    save(output / "usage.json", {"M7": before, "M7.5": after})
    lines = [
        "# M7.5 开发组首次问答复查",
        "",
        (
            f"[M7 同题实测]({os.path.relpath(BASE / 'summary.md', output)})中选取"
            f"[复查清单]({os.path.relpath(REVIEW, output)})的 {len(sample['review'])} 题，"
            "另按题号取每类目标动作原先匹配的前两题。按冻结题序运行，仅代表本次选样。"
        ),
        "",
        (
            "沿用 M7 基础判读。完整导入开发组，在隔离库本机建向量索引，不用精排。"
            "同题各取一次，问答计量不含建库。必要组和额外引用的汇总仅计具备标注的已测应答题。"
            "动作、证据覆盖均需另做语义复核。并发不同会影响时延。账单实扣未知。"
        ),
        "",
        "| 版本 | 并发 | 失败 | 动作匹配 / 已测 | 必要组齐备 | 额外引用 | 清单集合全等 / 应测 | P95 ms |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    rounds = [("M7", old, left, before), ("M7.5", new, right, after)]
    for name, scores, checks, usage in rounds:
        action = scores["metrics"]["action_correct"]
        answers = [
            x for x in checks.values() if x["target"] == "answer" and x["measured"] and x["groups"]
        ]
        lists = [x for x in checks.values() if x["target"] == "list"]
        lines.append(
            f"| {name} | {usage['config']['concurrency']} | {scores['status']['failed']} | "
            f"{sum(x['action'] == x['target'] for x in checks.values())}/{action['n']} | "
            f"{sum(x['all_hit'] for x in answers)}/{len(answers)} | {sum(x['extra_spans'] for x in answers)} | "
            f"{sum(x.get('set_exact') == 1 for x in lists)}/{len(lists)} | {scores['metrics']['latency_ms']['p95']} |"
        )
    lines += [
        "",
        "| 版本 | 问题向量 | 意图 | 证据 | 云端失败 | 已知输入 / 输出 Token | 缺用量 / 缺价 | 标价估算（元） |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, _, _, usage in rounds:
        calls, cloud = usage["operations"], usage["cloud"]
        lines.append(
            f"| {name} | {calls['query_embedding']} | {calls['judge_intent']} | {calls['judge_evidence']} | "
            f"{cloud['failures']} | {cloud['known_input']} / {cloud['known_output']} | "
            f"{cloud['missing_tokens']} / {cloud['unpriced']} | {cloud['known_cny']:.8f} |"
        )
    lines += [
        "",
        "## 同题变化",
        "",
        (
            "日期列为题面筛选字段及意图判读，uploaded_at 指上传时间，business_date 指工作日期。"
            "未判读记为 —。候选按主题召回的版本和原文坐标全序比较。"
            "必要组命中数下降与动作退步分列，额外引用是否有用需人工核对。"
        ),
        "",
        "| 题号 | 组别 | 目标 | 动作 | 命中组数 | 额外引用 | 日期筛选 | 时间判读 | 候选顺序 | 变化 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]

    def change(a, b):
        return f"{a if a is not None else '—'} → {b if b is not None else '—'}"

    for i, q in suite.questions.items():
        a, b = left[i], right[i]
        first, last = previous[i], current[i]
        group = "复查" if i in sample["review"] else "对照"
        notes = []
        if not b["measured"]:
            notes.append(last.get("error") or "执行失败")
        for key, label in (("action_correct", "动作"), ("document_set_exact", "集合")):
            delta = pair["rows"][i].get(key, {}).get("delta")
            if delta:
                notes.append(label + ("改善" if delta > 0 else "退步"))
        if (
            a["target"] == "answer"
            and a["measured"]
            and b["measured"]
            and a["groups"]
            and a["hit_groups"] != b["hit_groups"]
        ):
            notes.append("证据改善" if b["hit_groups"] > a["hit_groups"] else "证据退步")
        if b["invalid_source"] or new["rows"][i]["metrics"].get("invalid_source"):
            notes.append("来源异常")
        pools = first.get("topic_pools"), last.get("topic_pools")
        order = "—" if not any(pools) else "一致" if pools[0] == pools[1] else "变化"
        dates = change(first.get("intent", {}).get("time"), last.get("intent", {}).get("time"))
        lines.append(
            f"| {i} | {group} | {a['target']} | {change(a['action'], b['action'])} | "
            f"{change(a.get('hit_groups'), b.get('hit_groups'))} | "
            f"{change(a.get('extra_spans'), b.get('extra_spans'))} | {q['scope'].get('date_field', '—')} | "
            f"{dates} | {order} | {'、'.join(notes) or '—'} |"
        )
    reviewed = [
        r for r in right.values() if r["target"] == "answer" and r["groups"] and r["measured"]
    ]
    if reviewed and all(r.get("candidate_groups") is not None for r in reviewed):
        ready = sum(r["candidate_groups"] for r in reviewed)
        total = sum(r["groups"] for r in reviewed)
        matched = sum(r["hit_groups"] for r in reviewed)
        widened = [d["topic_limit"] for d in current.values() if d.get("topic_limit")]
        lines += [
            "",
            "## 判读输入与最终引用",
            "",
            (
                f"在 {len(reviewed)} 道有必要证据标注的已测应答题中，共 {total} 组，"
                f"实际送判 {ready} 组，最终引用 {matched} 组。每组只计一次，逐句按已核验版本和原件字符区间比对。"
                f"有 {len(widened)} 道题将主题阅读范围扩到前 20 段以外。检索前五口径保持不变。"
            ),
        ]
    lines += [
        "",
        "[配对计分](comparison.json) · [计量](usage.json) · [本机建库](dev.embedding.json) · [逐题诊断](dev-answer.details.json)",
    ]
    with (output / "summary.md").open("x", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
    return new["status"]["failed"] or any(
        x["invalid_source"] or new["rows"][i]["metrics"].get("invalid_source")
        for i, x in right.items()
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--concurrency", type=concurrency, default=4)
    args = parser.parse_args()
    # 仅核验开发组用到的冻结文件，原件、题面和清单由 load_snapshot 再按摘要核验。
    hashes = read(checked(OFFICE, "sha256.json", DIGEST))
    for name in ("dev/gold.jsonl", "score.py", "core.py"):
        checked(OFFICE, name, hashes[name])
    sample = selection()
    output = args.output.resolve()
    if output.is_relative_to(OFFICE) or output.name == BASE.name:
        parser.error("输出须为冻结包之外的新目录，运行编号不能与 M7 重复")
    output.mkdir(parents=True, exist_ok=False)
    save(output / "sample.json", {**sample, "runner_sha256": sha(Path(__file__))})
    child = get_context("spawn").Process(
        target=capture, args=(output, sample["ids"], args.concurrency)
    )
    child.start()
    child.join()
    if child.exitcode:
        raise SystemExit("采集未完成，保留本次计量与中断记录")
    failed = report(output, sample)
    print(output / "summary.md")
    if failed:
        raise SystemExit("存在执行失败或来源异常，详见本轮报告")


if __name__ == "__main__":
    main()
