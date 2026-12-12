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
from app.rag.prompt import EVIDENCE_PROMPT, SHORT_ANSWER_PROMPT
from app.rag.record_facts import conflict_in_answer
from app.schemas.clarification import CandidateEvidence, RecoveryQuery, RecoveryResult

logger = logging.getLogger(__name__)


class Excerpts(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    refs: list[int] = Field(default_factory=list, max_length=3)
    quotes: list[str] = Field(default_factory=list, max_length=3)


class ShortAnswer(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    text: str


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


def model_judge(payload: str, *, prompt: str = EVIDENCE_PROMPT) -> str:
    response = get_llm(max_tokens=settings.evidence_output_tokens).invoke([
        SystemMessage(content=prompt), HumanMessage(content=payload),
    ])
    if not response.content:
        logger.warning("Empty evidence response finish=%s budget=%d",
                       response.response_metadata.get("finish_reason"), settings.evidence_output_tokens)
    return response.content


def model_rewrite(payload: str) -> str:
    return model_judge(payload, prompt=SHORT_ANSWER_PROMPT)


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


def _meeting_choices(result: RecoveryResult, index: dict) -> Decision | None:
    """Find independent literal options when a model's citation cannot be used."""
    query = result.query
    if query.exclusions or query.uncertain_clues:
        return None
    topics = set(query.known_clues) - {"会议", "讨论", "开会", "最近", "会上", "应用"}
    if not any(len(t) >= 2 for t in topics):
        return None
    labels, refs = set(), []
    for group in result.candidates:
        if (group.group_type != "meeting" or group.conflicts
                or not topics.issubset(group.matched_clues)):
            continue
        # Only use passages actually in the evidence budget, never the bad refs.
        options = []
        for gid, evidence in index.values():
            if gid != group.group_id:
                continue
            for part in re.split(r"[，。；！？,;!?\n]", evidence.content):
                label = part.strip()
                if (4 <= len(label) <= 24 and label not in labels and label not in topics
                        and any(t in label for t in topics)
                        and _verified_quote(evidence.content, label)):
                    options.append(Citation(gid, evidence, label))
        if options:
            choice = min(options, key=lambda c: len(c.quote))
            refs.append(choice)
            labels.add(choice.quote)
    if len(refs) >= 2:
        return Decision("CLARIFY", tuple(refs), "meeting_options")
    return None


def _retry_short_answer(decision: Decision, query: RecoveryQuery, rewrite) -> Decision:
    # The second pass can supply only text. The verified excerpt and its
    # provenance are immutable, and an unsupported first draft is never sent.
    citation = decision.citations[0]
    payload = json.dumps({"question": query.original_query, "quote": citation.quote}, ensure_ascii=False)
    try:
        text = ShortAnswer.model_validate_json(rewrite(payload)).text.strip()
    except Exception as exc:
        logger.warning("Short answer retry unavailable (%s)", type(exc).__name__)
        return decision
    topic = " ".join([query.original_query, *query.known_clues])
    if not supported_text(text, [citation.quote], topic):
        return decision
    return Decision("ANSWER", (replace(citation, claim_index=0),), "grounded_answer", (text,))


def evaluate(result: RecoveryResult, judge=None, *, rewrite=None) -> Decision:
    # An injected judge must never silently use a real model for the retry.
    if judge is None:
        judge = model_judge
        if rewrite is None:
            rewrite = model_rewrite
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
    decision = _validate(verdict, index, query.original_query, query.known_clues)
    if decision.reason == "invalid_citation" and verdict.action in ("CLARIFY", "ANSWER"):
        return _meeting_choices(result, index) or decision
    if decision.action == "ANSWER" and decision.reason != "requested_quote":
        # A model may select just one of two conflicting spellings. Look only
        # within its selected group and the material actually sent to it.
        quoted = list(decision.citations)
        group_id = quoted[0].group_id
        if re.search(r"负责人|创始人|上线", query.original_query):
            for gid, evidence in index.values():
                if gid != group_id:
                    continue
                for sentence in re.split(r"[。；！？;!?\n]", evidence.content):
                    span = sentence.strip()
                    if re.search(r"负责人|创始人|上线", span) and _verified_quote(evidence.content, span):
                        quoted.append(Citation(gid, evidence, span))
        conflict = conflict_in_answer(query.original_query, quoted)
        if conflict:
            field, variants = conflict
            labels = "、".join(f"「{v}」" for v in variants)
            return Decision("INSUFFICIENT", tuple(replace(c, claim_index=None) for c in variants.values()),
                            "conflict", (f"同一组资料里，{field}有两种说法，分别是{labels}。仅凭这些原文还不能确认，请核对出处。",))
    if decision.reason == "quote_fallback" and len(decision.citations) == 1 and rewrite is not None:
        revised = _retry_short_answer(decision, query, rewrite)
        logger.info("Short answer retry result=%s", revised.reason)
        return revised
    return decision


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
    if re.search("原话|逐字|原文怎么|原文是|照原文|直接引用|(?:看|给我|贴出|摘录|只要)原文", question):
        return Decision("ANSWER", excerpts, "requested_quote")
    topic = " ".join([question, *clues])
    texts = tuple(c.text.strip() for c in verdict.claims)
    if (texts and len(set(texts)) == len(texts)
            and all(supported_text(t, c.quotes, topic) for t, c in zip(texts, verdict.claims))):
        return Decision("ANSWER", tuple(refs), "grounded_answer", texts)
    return Decision("ANSWER", excerpts, "quote_fallback")
