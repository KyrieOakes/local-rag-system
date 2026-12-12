"""Constrain decisions to quoted spans that actually reached the model."""
from dataclasses import dataclass, replace
import json
import logging
import re
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import settings
from app.llm.local_llm import get_llm
from app.rag.answer_guard import DECIDED, NEGATED, PROVISIONAL, supported_text
from app.rag.context_manager import count_tokens
from app.rag.prompt import EVIDENCE_PROMPT
from app.schemas.clarification import CandidateEvidence, RecoveryResult

logger = logging.getLogger(__name__)


class Excerpts(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    refs: list[int] = Field(default_factory=list, max_length=3)
    quotes: list[str] = Field(default_factory=list, max_length=3)


class Claim(Excerpts):
    text: str = ""


class Verdict(Excerpts):
    action: Literal["ANSWER", "CLARIFY", "RETRIEVE_MORE", "INSUFFICIENT"]
    claims: list[Claim] = Field(default_factory=list, max_length=3)


@dataclass(frozen=True)
class Citation:
    group_id: str
    evidence: CandidateEvidence
    quote: str
    claim_index: int | None = None


@dataclass(frozen=True)
class Decision:
    action: str
    citations: tuple[Citation, ...] = ()
    reason: str = ""
    statements: tuple[str, ...] = ()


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
    prefix, _, suffix = text.partition(quote)
    if re.search(r"(?:并未|不|未|取消|没有|并非|否决了?)\s*$", prefix):
        return False
    # A clipped object can otherwise hide "建议采用…" or "…尚未获批".
    before = re.split(r"[，。；！？,;!?\n]", prefix)[-1][-14:]
    after = re.split(r"[，。；！？,;!?\n]", suffix)[0][:12]
    if NEGATED.search(before) or re.match(r"(?:暂时|仍然|仍)?(?:未获批|未通过|被否决|尚未确定)", after):
        return False
    return not PROVISIONAL.search(before) or bool(PROVISIONAL.search(quote))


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
    return _validate(verdict, index, query.original_query, query.known_clues)


def _validate(verdict: Verdict, index: dict, question: str, clues: list[str]) -> Decision:
    invalid = Decision("INSUFFICIENT", reason="invalid_citation")
    if verdict.claims and (verdict.action != "ANSWER" or verdict.refs or verdict.quotes):
        return invalid
    if verdict.action in ("INSUFFICIENT", "RETRIEVE_MORE"):
        return invalid if verdict.refs or verdict.quotes else Decision(verdict.action, reason="no_fact")
    # Flat references are reserved for clarification and legacy extractive answers.
    parts = verdict.claims or [verdict]
    refs = []
    for i, part in enumerate(parts):
        if (not part.refs or len(set(part.refs)) != len(part.refs)
                or len(part.refs) != len(part.quotes)):
            return invalid
        for key, quote in zip(part.refs, part.quotes):
            if key not in index or not _verified_quote(index[key][1].content, quote):
                return invalid
            refs.append(Citation(*index[key], quote, i if verdict.claims else None))
    if len(refs) > 3:
        return invalid
    groups = {r.group_id for r in refs}
    if verdict.action == "CLARIFY":
        if (len(groups) != len(refs) or len(groups) < 2
                or len(set(verdict.quotes)) != len(refs) or any(len(q) > 24 for q in verdict.quotes)):
            return invalid
        return Decision("CLARIFY", tuple(refs), "verified_spans")
    if len(groups) != 1:
        return invalid
    if re.search("最终|最后.{0,6}(?:选|采用|决定|怎么处理|确定)|决定|定了|敲定|批准", question):
        if any(PROVISIONAL.search(r.quote) or
               (PROVISIONAL.search(r.evidence.content) and not DECIDED.search(r.quote)) for r in refs):
            return Decision("INSUFFICIENT", reason="proposal_only")
    # An extractive answer is displayed as a list of quotes without statement links.
    excerpts = tuple(replace(r, claim_index=None) for r in refs)
    if re.search("原话|逐字|原文怎么|原文是|照原文|直接引用", question):
        return Decision("ANSWER", excerpts, "requested_quote")
    topic = " ".join([question, *clues])
    texts = tuple(c.text.strip() for c in verdict.claims)
    if (texts and len(set(texts)) == len(texts)
            and all(supported_text(t, c.quotes, topic) for t, c in zip(texts, verdict.claims))):
        return Decision("ANSWER", tuple(refs), "grounded_answer", texts)
    return Decision("ANSWER", excerpts, "quote_fallback")
