"""连接查询图和所选模型判读。候选只存在于单次请求，检查点不保留正文。"""

from collections import defaultdict

from .chat import ChatError
from .judge import EVIDENCE, INTENT, REVIEW, Intent, fit_evidence, intent_payload
from .query_state import model_slot, stale
from .semantic_review import review


def _judge(run, operation):
    if operation == INTENT:
        payload = intent_payload(run.body)
    else:
        payload, limit = fit_evidence(
            run.evidence_question,
            run.evidence_operation,
            run.inputs,
            scope=run.plan.scope,
            fits=lambda data, size: run.fits(EVIDENCE, data, stage=False),
        )
        if not limit:
            run.result.update(
                status="unavailable", message="候选原文超过模型输入上限，请缩小范围。"
            )
            run.result["judgment"]["action"] = "unavailable"
            return None
        if limit < len(run.inputs):
            run.partial = True
            run.warn(f"包含表头等上下文后超过模型输入上限，仅核对前 {limit} 条候选。")
            run.inputs = run.inputs[:limit]
            run.result["judgment"]["candidates"] = limit
    return _request(run, operation, payload)


def _request(run, operation, payload):
    try:
        with model_slot(run.settings, run.detached, run._model_check):
            run.guard()
            run.observe(operation)
            decision = run.app.chat.judge(
                operation,
                payload,
                model_id=run.model_id,
                meter=run._meter(operation),
                cancelled=run._model_check,
            )
            run.guard()
            return decision
    except ChatError as exc:
        run.guard()
        run.result.update(
            status="unavailable",
            message=f"模型判读未能完成。{exc}",
        )
        run.result["judgment"]["action"] = "unavailable"
        return None


def plan_intent(run, state):
    run.result["judgment"] = {"model": run.app.chat.model_name(run.model_id), "action": "intent"}
    if state.get("intent"):
        run.intent = Intent.model_validate(state["intent"])
    elif run.intent is None:
        run.progress(f"正在通过{run.model_label}判断要查清单、回顾资料还是寻找具体证据")
        run.intent = _judge(run, INTENT)
    if run.intent is not None:
        run.observe("intent_decision", **run.intent.model_dump())
    return run.intent


def _anchor(row):
    loc = row["locator"]
    return f"{row['document_id']}:{loc['start_char']}:{loc['end_char']}"


def _choices(rows):
    # 同一份文档里也可能有不同意见。绑定原文坐标，不能仅凭文件名恢复。
    options = []
    for row in rows:
        loc = row["locator"]
        label = f"{row['filename']} · 第 {loc['start_line']} 行 · {row['quote'][:90]}"
        options.append(({"label": label}, [_anchor(row)]))
    options.append(({"label": "对比全部说法"}, [_anchor(row) for row in rows]))
    return options


def select_evidence(run, state, *, intermediate=False):
    meta = run.result["judgment"]
    meta["candidates"] = len(run.inputs)
    if state.get("kind") == "evidence":
        by_anchor = {_anchor(row): row for row in run.inputs}
        if not all(key in by_anchor for key in state["selected"]):
            raise stale()
        run.inputs = [by_anchor[key] for key in state["selected"]]
        meta["action"] = "selected"
        run.warn("以下仅按你选定的原话呈现，选择依据不会使建议自动生效。")
        return
    if not run.inputs:
        meta["action"] = "unavailable" if run.coverage["failed"] else "empty"
        return
    if not run.natural:
        run.progress(f"正在通过{run.model_label}核对问题与原文，筛选直接证据和不同说法")
    decision = _judge(run, EVIDENCE)
    if decision is None:
        run.inputs = []
        return
    if run.body.review_mode != "basic":

        class ReviewFailed(Exception):
            pass

        def request(payload):
            run.progress("正在复核原句的对象、适用范围和状态")
            verdict = _request(run, REVIEW, payload)
            if verdict is None:
                raise ReviewFailed
            return verdict

        prior = decision
        try:
            decision, checks = review(
                run.evidence_question,
                run.evidence_operation,
                run.inputs,
                decision,
                run.body.review_mode,
                request,
                scope=run.plan.scope,
            )
        except ReviewFailed:
            meta["review"] = {
                "mode": run.body.review_mode,
                "requested": True,
                "status": "unavailable",
            }
            run.inputs = []
            return
        meta["review"] = {"mode": run.body.review_mode, **checks, "changed": prior != decision}
        if prior != decision:
            run.warn("复核后已调整证据或支持程度，仅展示经核验的原句。")
    selected = [run.inputs[i - 1] for i in decision.ids]
    action = decision.action
    if action == "clarify":
        if len({row["quote"] for row in selected}) < 2:
            run.result.update(status="unavailable", message="无法核实不同说法，请缩小范围后重试。")
            meta["action"] = "unavailable"
            run.inputs = []
            return
        run.warn("资料有不同说法，尚不能确认唯一有效的结论。")
        if run.plan.operation == "compare" or run.version_docs:
            action = "compare"
    if action == "partial" and not intermediate:
        run.partial = True
        run.warn("原文只能支持部分问题，未核实的内容已省略。")
    meta["action"] = action
    run.inputs = selected


def clarify_evidence(run, state):
    result = run.clarify(
        "evidence",
        "原文中存在不同说法。要以哪条为依据，还是一起对比？",
        _choices(run.inputs),
        state.get("revision", 0) + 1,
        state.get("day"),
    )
    # 复用已核实的片段序号。全篇重读可能截掉原先命中的长文末尾或 OCR 关联行。
    if result["next_step"] == "choose":
        keys = {s["document_id"] for s in run.inputs}
        result["windows"] = {doc: run.chunks[doc] for doc in keys if doc in run.chunks}
    return result


def grouped_claims(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["quote"]].append(row["id"])
    for text, ids in groups.items():
        yield {"text": text, "source_ids": ids}
