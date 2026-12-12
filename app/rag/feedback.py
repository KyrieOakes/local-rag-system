"""Interpret feedback against the exact, persisted order of the last question."""
import re

from app.core.config import settings
from app.rag.candidate_aggregator import RANK_CONSTANT
from app.rag.clarification import choice_term
from app.rag.clarification_store import StaleChoice
from app.rag.conversation_store import get_conversation_store
from app.rag.ingestion.checksum_store import active_versions
from app.rag.recovery_pipeline import Outcome
from app.schemas.clarification import Feedback, RecoveryResult, RecoveryTask


def enabled():
    return settings.memory_recovery_enabled and settings.adaptive_clarification_enabled


def verify_versions(collection, refs):
    versioned = [ref for ref in refs if ref.version_id]
    if versioned:
        versions = active_versions(collection, {r.document_id for r in versioned})
        if any(versions.get(r.document_id) != r.version_id for r in versioned):
            raise StaleChoice()


def interpret(task: RecoveryTask, text: str, feedback: Feedback | None):
    pending = task.pending
    if feedback:
        if (task.session_id, task.revision) != (feedback.session_id, feedback.revision):
            raise StaleChoice()
        if feedback.option_id not in {"cancel", "none", "unsure", *(o.option_id for o in pending.options)}:
            raise StaleChoice()
        return feedback.option_id
    text = text.strip().rstrip("。！!，")
    if (task.proposed_option and text in {"对", "是", "是的", "没错", "就这个", "对，就是这个", "就是这个", "按这个查"}
            and any(o.option_id == task.proposed_option for o in pending.options)):
        return task.proposed_option
    ordinal = re.fullmatch(r"(?:我选|就选|选|就是|是)?第?([一二三两123])(?:个|项|条|场)?(?:吧|那个)?", text)
    if ordinal:
        n = ordinal[1]
        return {"一":"1", "二":"2", "两":"2", "三":"3"}.get(n, n)
    if text in ("算了", "结束", "取消", "不用了"):
        return "cancel"
    if text in ("都不是", "两个都不是", "都不对"):
        return "none"
    if text in ("记不清", "记不清了", "不记得了", "不知道", "忘了", "换个线索", "换个角度", "还是记不清"):
        return "unsure"
    for opt in pending.options:
        if text in (opt.label, "是"+opt.label, "选"+opt.label):
            return opt.option_id
    if re.search(r"换个话题|另外|新问题|换个问题|[?？]|怎么|什么|请问|帮我|介绍|总结|比较", text):
        return None
    term = choice_term(text)
    matches = [opt for opt in pending.options if term and term in opt.label.casefold()]
    if len(matches) == 1:
        definite = re.search(r"^(?:我指的是|我说的是|我选|选|就选|就是)|那(?:一?个|次|场|项|种)(?:吧|了)?$", text)
        if definite and not re.search(r"好像|应该|似乎|可能|不确定|大概|貌似|记不清", text):
            return matches[0].option_id
        return "hint"
    if re.match(r"好像|似乎|应该|可能|还|貌似|我记得|记得|提到|大概|当时|有个|跟|关于|是", text):
        return "hint"
    return None


def resume(cid, question, feedback):
    task = get_conversation_store().pending_task(cid) if enabled() else None
    if not task or task.document_selection or task.document_plan:
        if feedback:
            raise StaleChoice()
        return None
    choice = interpret(task, question, feedback)
    if choice is None:
        return None
    if task.collection != settings.qdrant_collection:
        raise StaleChoice()
    return refine(task, choice, question)


def refine(task, choice, question):
    task = task.model_copy(deep=True)
    opts = task.pending.options
    query = task.query
    task.status = "REFINING"
    if choice != "cancel":
        verify_versions(task.collection, [o.evidence for o in opts])
    alternative, task.alternative = task.alternative, None
    if choice == "unsure" and alternative and task.clarification_count < 2:
        verify_versions(task.collection, [o.evidence for o in alternative.options])
        task.clarification_count += 1
        task.revision += 1
        task.pending = alternative
        task.status = "WAITING_FOR_USER"
        result = RecoveryResult(query=query, rank_constant=RANK_CONSTANT, ranked_chunks=0, candidates=[])
        return dict(needs_rag=True, intent="memory_recovery", recovery=query,
                    outcome=Outcome(task, result, alternative.question, (), ["CLARIFY"]))
    if choice in ("cancel", "unsure"):
        task.pending = None
        task.revision += 1
        task.status = "CANCELLED" if choice == "cancel" else "INSUFFICIENT"
        message = "已结束这次查找。"
        if choice == "unsure":
            message = "先停在这里。还没有足够的线索确认是哪一次，下面的原文可以留着核对。\n\n" + "\n\n".join(
                f"{o.evidence.source} · 「{o.label}」" for o in opts)
        result = RecoveryResult(query=query, rank_constant=RANK_CONSTANT, ranked_chunks=0, candidates=[])
        return dict(needs_rag=True, intent="memory_recovery", recovery=query,
                    outcome=Outcome(task, result, message, (), [task.status]))
    if choice == "none":
        task.excluded_groups.extend(o.group_id for o in opts)
        text = " ".join([*query.known_clues, query.target])
    elif choice == "hint":
        clue = question.strip()[:100]
        query.uncertain_clues = [*query.uncertain_clues[-7:], clue]
        text = f"{query.original_query} {clue}"
    else:
        selected = next((o for o in opts if o.option_id == choice), None)
        if not selected:
            raise StaleChoice()
        task.selected_group = selected.group_id
        query.known_clues = [*query.known_clues[-7:], selected.label]
        text = f"{query.original_query} {selected.label}"
    return dict(needs_rag=True, intent="memory_recovery", recovery=query,
                rewritten_query=text, task=task, hint=question if choice == "hint" else None)
