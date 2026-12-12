"""Render a single contrast using server-verified evidence labels."""
from app.rag.evidence_evaluator import Decision
from app.schemas.clarification import Choice, Clarification, RecoveryTask


def ask(task: RecoveryTask, decision: Decision) -> Clarification:
    options = [Choice(option_id=str(i), group_id=r.group_id, label=r.quote, evidence=r.evidence)
               for i, r in enumerate(decision.citations, 1)]
    labels = "、".join(f"「{o.label}」" for o in options)
    return Clarification(
        session_id=task.session_id, revision=task.revision,
        question=f"你记得当时讨论的是哪一项？{labels}",
        options=options, remaining_clarifications=2-task.clarification_count,
    )
