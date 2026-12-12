"""Render a single contrast using server-verified evidence labels."""
import re

from app.rag.evidence_evaluator import Decision
from app.schemas.clarification import Choice, Clarification, RecoveryTask


def ask(task: RecoveryTask, decision: Decision) -> Clarification:
    options = [Choice(option_id=str(i), group_id=r.group_id, label=r.quote, evidence=r.evidence)
               for i, r in enumerate(decision.citations, 1)]
    labels = "、".join(f"「{o.label}」" for o in options)
    prompt = "你记得当时讨论的是哪一项？"
    if decision.reason == "meeting_options":
        prompt = "有几场会议提到这个话题。下面哪句原话更像你记得的那场？"
    elif decision.reason == "project_options":
        prompt = "有几个项目都符合你说的线索。你还记得当时是哪种情况吗？"
    elif decision.reason == "document_options":
        prompt = "有几份资料都提到了这件事。哪段更像你要找的？"
    return Clarification(
        session_id=task.session_id, revision=task.revision,
        question=prompt + labels,
        options=options, remaining_clarifications=2-task.clarification_count,
    )


def choice_term(text: str) -> str:
    """Keep the user's actual distinguishing words without pointing phrases."""
    term = re.sub(r"^(?:我记得|我指的是|我说的是|我选|就选|选|就是|好像|可能|似乎|还|当时|应该|是|提到过?|有个|关于|跟|记得|\s)+",
                  "", text.strip("。！ ？"))
    term = re.sub(r"(?:说的|相关的|那个|那次|那场|那项|那一个|这个|那种|的|吧|啊|啦|了)+$", "", term).strip()
    return "" if len(term) < 2 or re.search(r"不|没|排除", term) else term.casefold()


def suggested_label(hint: str, decision: Decision) -> str | None:
    """A tentative hint may suggest a choice, never select it."""
    term = choice_term(hint)
    if not term:
        return None
    matches = [c.quote for c in decision.citations if term in c.quote.casefold()]
    return matches[0] if len(matches) == 1 else None
