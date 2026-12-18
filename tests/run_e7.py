"""仅在显式执行时调用 DeepSeek 官网编号 1，比较固定原句的三种核验策略。"""

import argparse
import platform
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from uuid import uuid4

from backend.app import judge, semantic_review
from backend.app.chat import ChatError, load_chat
from backend.app.database import connect
from backend.app.usage import Meter
from backend.testing import isolated_settings
from evaluation import e7
from tests.office_collect import ledger
from tests.office_judge import _check_price, totals
from tests.office_source import save, sha

STAGE = "M7.6"
MODEL_ID = "1"
MODEL = "deepseek-flash"


def _call(chat, settings, key, trace, operation, payload):
    meter = Meter(
        settings=settings,
        user_id="u1",
        space_id="team_a",
        run_id=f"{STAGE}-{key}",
        profile=chat.profile(MODEL_ID, operation),
        market=chat.market(MODEL_ID),
        scope="evaluation",
        trace_id=trace,
    )
    return chat.judge(operation, payload, model_id=MODEL_ID, meter=meter, cancelled=lambda: False)


def _error(exc):
    # 只保留后端已归类的错误或异常类型，报告不含上游正文。
    return exc.code if isinstance(exc, ChatError) else type(exc).__name__


def _initial(job):
    key, question, operation, rows, call = job
    started = perf_counter()
    decision, error = None, None
    try:
        payload = judge.evidence_payload(question, operation, rows)
        decision = call(judge.EVIDENCE, payload).model_dump()
    except Exception as exc:  # noqa: BLE001 — 保留失败，继续其余独立题。
        error = _error(exc)
    return key, {
        "decision": decision,
        "error": error,
        "elapsed_ms": round(1000 * (perf_counter() - started), 3),
    }


def _review(job, mode, first):
    _, question, operation, rows, call = job
    requested = False
    response = None
    if first["error"]:
        return {**first, "flags": [], "requested": False, "extra_ms": 0, "failed_at": "initial"}

    def request(payload):
        nonlocal requested, response
        if mode != "selective" or requested:
            raise ValueError("非选择性复核或重复调用")
        expected = judge.evidence_payload(question, operation, rows)
        if payload != {**expected, "initial": first["decision"]}:
            raise ValueError("复判问题、候选或初判发生变化")
        requested = True
        reviewed = call(judge.REVIEW, payload)
        response = reviewed.model_dump()
        return reviewed

    started = perf_counter()
    row = {"decision": None, "flags": [], "error": None}
    try:
        decision, meta = semantic_review.review(
            question,
            operation,
            [dict(r) for r in rows],
            judge.Judgment.model_validate(first["decision"]),
            mode,
            request,
        )
        decision.validate_selection(len(rows))
        if meta["requested"] is not requested:
            raise ValueError("复核触发记录与实测不符")
        row.update(flags=meta["flags"], decision=decision.model_dump())
    except Exception as exc:  # noqa: BLE001 — 不把中断或服务失败替换成初判。
        row.update(error=_error(exc), failed_at="review" if requested else "rules")
    elapsed = round(1000 * (perf_counter() - started), 3)
    row.update(
        requested=requested,
        review=response,
        extra_ms=elapsed,
        elapsed_ms=round(first["elapsed_ms"] + elapsed, 3),
    )
    return row


def audit_usage(fixtures, raw, profiles, events):
    """按题、操作复算价格快照。共享初判只在 basic 一列计费。"""
    expected = {}
    issues = []
    for case in fixtures:
        key = case["id"]
        for mode, operation in (("basic", judge.EVIDENCE), ("selective", judge.REVIEW)):
            row = raw[key][mode]
            if mode == "basic" or row["requested"]:
                expected[(f"{STAGE}-{key}", operation)] = (len(case["lines"]), row)
    for event in events:
        identity = (event["run_id"], event["operation"])
        pair = expected.pop(identity, None)
        if pair is None:
            issues.append("有额外调用或重复计量")
            continue
        count, row = pair
        success = row["error"] is None or row.get("review") is not None
        if (
            event["provider"] != "deepseek"
            or event["model"] != MODEL
            or event["scope"] != "evaluation"
            or event["profile"] != profiles[identity[1]]
            or event["attempt"] != 1
            or event["item_count"] != count
            or event["actual_cny"] is not None
            or event["status"] != ("success" if success else "failed")
        ):
            issues.append(f"{identity[0]} {identity[1]} 计量属性不符")
        try:
            _check_price(event)
        except ValueError:
            issues.append(f"{identity[0]} {identity[1]} 费率快照不符")
    issues.extend(f"{key} {op} 缺少计量" for key, op in expected)
    return {
        "basic": totals([e for e in events if e["operation"] == judge.EVIDENCE]),
        "rules": totals([]),
        "selective": totals([e for e in events if e["operation"] == judge.REVIEW]),
        "actual": totals(events),
        "issues": issues,
    }


def run(output, concurrency):
    if type(concurrency) is not int or not 1 <= concurrency <= 12:
        raise ValueError("并发必须为 1 至 12 的整数")
    fixtures = e7.cases()
    chat = load_chat()
    if chat.model_name(MODEL_ID) != MODEL or chat.market(MODEL_ID) != "cn":
        raise ValueError("E7 需要编号 1 配置 DeepSeek 官网 deepseek-flash")
    profiles = {op: chat.profile(MODEL_ID, op) for op in (judge.EVIDENCE, judge.REVIEW)}
    output.mkdir(parents=True, exist_ok=False)
    environment = {
        "stage": STAGE,
        "experiment": "E7",
        "dataset_sha256": e7.DIGEST,
        "started_at": datetime.now(UTC).isoformat(),
        "python": platform.python_version(),
        "platform": platform.system(),
        "machine": platform.machine(),
        "repetitions": 1,
        "concurrency": concurrency,
        "provider": "deepseek",
        "model": MODEL,
        "model_id": MODEL_ID,
        "profiles": profiles,
        "source_sha256": {
            path.name: sha(path)
            for path in map(Path, (__file__, e7.__file__, judge.__file__, semantic_review.__file__))
        },
    }
    save(output / "environment.json", environment)
    started = perf_counter()
    with isolated_settings() as settings:
        jobs = [
            (
                c["id"],
                c["question"],
                c.get("operation", "topic"),
                e7.candidates(c),
                partial(_call, chat, settings, c["id"], uuid4()),
            )
            for c in fixtures
        ]
        try:
            with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="e7") as pool:
                print(f"E7 · {len(jobs)} 题 · {concurrency} 路 · 官网初判", flush=True)
                initial = dict(pool.map(_initial, jobs))
                save(output / "initial.json", initial)
                print("E7 · 已保存初判 · 同一候选比较规则和选择性复核", flush=True)

                def compare(job):
                    key = job[0]
                    first = initial[key]
                    return key, {
                        "basic": first,
                        "rules": _review(job, "rules", first),
                        "selective": _review(job, "selective", first),
                    }

                raw = dict(pool.map(compare, jobs))
                save(output / "results.json", raw)
        finally:
            # 临时 schema 回收前即使收到中断也要导出全部已登记事件。
            events = ledger(SimpleNamespace(connect=partial(connect, settings)), 0)
            save(output / "usage.json", events)
    usage = audit_usage(fixtures, raw, profiles, events)
    scores = e7.score(fixtures, raw)
    scores.update(usage=usage, elapsed_ms=round(1000 * (perf_counter() - started), 3))
    save(output / "scores.json", scores)
    (output / "manual.md").write_text(e7.manual(fixtures, raw), encoding="utf-8")
    (output / "summary.md").write_text(
        e7.summary(scores, concurrency, stage=STAGE), encoding="utf-8"
    )
    print(output / "summary.md", flush=True)
    if usage["issues"] or any(s["failure_ids"] for s in scores["strategies"].values()):
        raise SystemExit("E7 有服务失败或计量异常，详见本次报告")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--concurrency", type=int, default=4)
    args = parser.parse_args()
    run(args.output, args.concurrency)
