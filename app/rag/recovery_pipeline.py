"""Bounded recall decisions. State only becomes visible on a successful exchange."""
import logging
import time
from dataclasses import dataclass

from app.rag.clarification import ask, suggested_label
from app.rag.recognition import next_cue
from app.rag.evidence_evaluator import Citation, Decision, evaluate, scope_choice
from app.schemas.clarification import RecoveryResult, RecoveryTask

logger = logging.getLogger(__name__)


@dataclass
class Outcome:
    task: RecoveryTask
    result: RecoveryResult
    answer: str
    citations: tuple[Citation, ...]
    actions: list[str]


def resolve(task, initial, search, *, decide=evaluate, auto_search=True, hint=None):
    """search(query_text, task) must respect the selected and excluded groups."""
    task = task.model_copy(deep=True)
    task.revision += 1
    previous = task.pending
    task.pending = None
    task.proposed_option = None
    task.alternative = None
    result = initial
    actions = []
    while True:
        start = time.perf_counter()
        allowed = [g for g in result.candidates if g.group_id not in task.excluded_groups
                   and (task.selected_group is None or task.selected_group == g.group_id)]
        result = result.model_copy(update={"candidates": allowed})
        # Identifying the right record precedes checking facts within it.
        # Selected groups and explicit comparisons do not need this check.
        decision = scope_choice(result) or decide(result)
        logger.info("Recall action=%s reason=%s groups=%d refs=%s asks=%d retries=%d elapsed_ms=%d",
                    decision.action, decision.reason, len(allowed),
                    [c.evidence.evidence_id for c in decision.citations],
                    task.clarification_count, task.extra_searches, (time.perf_counter()-start)*1000)
        if decision.action != "RETRIEVE_MORE":
            break
        if not auto_search or task.extra_searches or task.selected_group:
            decision = Decision("INSUFFICIENT", reason="search_limit")
            break
        actions.append(decision.action)
        task.extra_searches += 1
        q = task.query
        # Remove tentative constraints first, otherwise retry the original wording.
        text = " ".join([*q.known_clues, q.target]) if q.uncertain_clues and q.known_clues else q.original_query
        result = search(text, task)
    if decision.action == "CLARIFY":
        labels = [c.quote for c in decision.citations]
        repeated = previous and set(labels) == {o.label for o in previous.options}
        suggestion = suggested_label(hint, decision) if hint and previous else None
        if task.clarification_count >= 2 or (repeated and not suggestion) or task.selected_group:
            decision = Decision("INSUFFICIENT", reason="clarification_limit")
        else:
            task.clarification_count += 1
            task.status = "WAITING_FOR_USER"
            task.pending = ask(task, decision)
            task.alternative = next_cue(task.pending, result)
            task.pending.has_alternative = task.alternative is not None
            if suggestion:
                task.proposed_option = next(o.option_id for o in task.pending.options if o.label == suggestion)
                task.pending.question = f"补充的线索更接近「{suggestion}」。要按这一项查吗？"
            return Outcome(task, result, task.pending.question, (), actions + ["CLARIFY"])
    if decision.action == "ANSWER":
        task.status = "COMPLETED"
        if decision.statements:
            answer = "\n\n".join(decision.statements)
        else:
            answer = "\n\n".join(f"「{c.quote}」" for c in decision.citations)
            if decision.rewrite_failed:
                answer = "没能核实完整的转述，以下是相关原文摘录。\n\n" + answer
        return Outcome(task, result, answer, decision.citations, actions + ["ANSWER"])
    task.status = "INSUFFICIENT"
    if decision.reason == "conflict" and decision.statements:
        return Outcome(task, result, decision.statements[0], decision.citations, actions + ["INSUFFICIENT"])
    answer = "现有原文不足以确认你问的事实。可以补充当时讨论的业务、时间或关键词。"
    if previous and task.selected_group:
        option = next((o for o in previous.options if o.group_id == task.selected_group), None)
        if option:
            answer = f"你选的那份记录提到了「{option.label}」，但还不足以确认答案。你还记得当时举过什么例子吗？"
    if decision.reason == "proposal_only":
        answer = "找到的是讨论或提议，现有资料不足以确认最终决定。"
    if decision.reason in ("invalid_response", "invalid_citation", "context_limit"):
        answer = "暂时无法核实引用的原文，请缩小问题范围后重试。"
    return Outcome(task, result, answer, (), actions + ["INSUFFICIENT"])
