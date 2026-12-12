"""Constrain decisions to quoted spans that actually reached the model."""
from dataclasses import dataclass
import json
import logging
import re
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import settings
from app.llm.local_llm import get_llm
from app.rag.context_manager import count_tokens
from app.rag.prompt import EVIDENCE_PROMPT
from app.schemas.clarification import CandidateEvidence, RecoveryResult

logger = logging.getLogger(__name__)


class Verdict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    action: Literal["ANSWER", "CLARIFY", "RETRIEVE_MORE", "INSUFFICIENT"]
    refs: list[int] = Field(max_length=3)
    quotes: list[str] = Field(max_length=3)


@dataclass(frozen=True)
class Citation:
    group_id: str
    evidence: CandidateEvidence
    quote: str


@dataclass(frozen=True)
class Decision:
    action: str
    citations: tuple[Citation, ...] = ()
    reason: str = ""


def model_judge(payload: str) -> str:
    response = get_llm(max_tokens=settings.evidence_output_tokens).invoke([
        SystemMessage(content=EVIDENCE_PROMPT), HumanMessage(content=payload),
    ])
    if not response.content:
        logger.warning("Empty evidence response finish=%s budget=%d",
                       response.response_metadata.get("finish_reason"), settings.evidence_output_tokens)
    return response.content


def _verified_quote(text: str, quote: str) -> bool:
    if not 2 <= len(quote) <= 160 or quote not in text:
        return False
    # Refuse a span that silently drops a nearby negation.
    prefix = text[:text.index(quote)]
    return not re.search(r"(?:并未|不|未|取消|没有|并非|否决了?)\s*$", prefix)


def evaluate(result: RecoveryResult, judge=model_judge) -> Decision:
    if not result.candidates:
        return Decision("RETRIEVE_MORE", reason="empty")
    query = result.query
    rows, index = [], {}
    budget = (settings.llm_context_window - settings.context_safety_margin_tokens
              - settings.evidence_output_tokens - count_tokens(EVIDENCE_PROMPT) - 64)
    def render():
        return json.dumps({"query": query.model_dump(), "evidence": rows}, ensure_ascii=False)

    # Include each group's best evidence before filling the remaining budget.
    for i in range(3):
        for g, group in enumerate(result.candidates, 1):
            if i >= len(group.evidence):
                continue
            evidence = group.evidence[i]
            key = len(rows) + 1
            rows.append(dict(id=key, group=g, text=evidence.content))
            if count_tokens(render()) > budget:
                rows.pop()
                continue
            index[key] = group.group_id, evidence
    if len({gid for gid, _ in index.values()}) != len(result.candidates):
        return Decision("INSUFFICIENT", reason="context_limit")
    try:
        raw = judge(render()).strip()
        raw = re.sub(r"^\x60{3}(?:json)?\s*|\s*\x60{3}$", "", raw)
        verdict = Verdict.model_validate_json(raw)
    except Exception as exc:
        logger.warning("Evidence decision unavailable (%s)", type(exc).__name__)
        return Decision("INSUFFICIENT", reason="invalid_response")
    invalid = Decision("INSUFFICIENT", reason="invalid_citation")
    if verdict.action in ("INSUFFICIENT", "RETRIEVE_MORE"):
        return invalid if verdict.refs or verdict.quotes else Decision(verdict.action, reason="no_fact")
    if not verdict.refs or len(set(verdict.refs)) != len(verdict.quotes) or len(verdict.refs) != len(verdict.quotes):
        return invalid
    refs = []
    for key, quote in zip(verdict.refs, verdict.quotes):
        if key not in index or not _verified_quote(index[key][1].content, quote):
            return invalid
        refs.append(Citation(*index[key], quote))
    groups = {r.group_id for r in refs}
    if verdict.action == "ANSWER":
        if len(groups) != 1:
            return invalid
        if re.search("最终|最后|决定|定了|敲定|批准", query.original_query):
            if any(re.search("提议|建议|待定|拟定|暂未|未批准|尚未|未通过|计划中", r.quote)
                   or (re.search("提议|建议|待定|暂未|尚未|未通过|未批准", r.evidence.content)
                       and not re.search("最终|已通过|已批准|敲定|确认采用", r.quote)) for r in refs):
                return Decision("INSUFFICIENT", reason="proposal_only")
    elif (len(groups) != len(refs) or len(groups) < 2 or
          len(set(verdict.quotes)) != len(refs) or any(len(q) > 24 for q in verdict.quotes)):
        return invalid
    return Decision(verdict.action, tuple(refs), reason="verified_spans")
