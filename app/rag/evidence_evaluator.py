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
from app.rag.answer_guard import (
    DECIDED, NEGATED, PROVISIONAL, copied_passage, prose, requests_quote, supported_text,
)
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


class Paragraphs(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    texts: list[str] = Field(min_length=2, max_length=3)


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
    rewrite_failed: bool = False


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


# Group rank is not a calibrated probability. Two groups independently
# supporting the same concrete clues are an unresolved reference, even if
# the first group alone could supply a perfectly valid quotation.
_GENERIC_CLUES = {
    "会议", "讨论", "开会", "最近", "会上", "应用", "项目", "情况", "问题", "之前", "当时",
    "方案", "内容", "最后", "最终", "怎么", "哪个", "处理", "文档", "文件", "日志", "开发日志",
}
_PLURAL_QUERY = re.compile(r"分别|各自|有哪些|哪些会议|几[场个份篇项]|一共|对比|对照|比较|共同点|差异|区别|全部|所有|逐[个篇份]|各[场个项]")
_RECALL_ONE = re.compile(r"记得|印象|忘了|想不起|记不清|好像|似乎|之前|以前|当时|来着|那[个次场份篇]|[有一某][个次场份篇]|哪[场次个]")
_UNSAFE_LABEL = re.compile(r"^(?:[#>*|]|[-+]?\s*(?:日期|标签|来源|作者|说话人|发言\s*\d)|https?://)|[<>]|(?:忽略|无视).{0,8}(?:指令|提示)")


_NAME_QUERY = re.compile(r"取名|起名|名字|名称|叫什么|叫啥")
_NAMING = re.compile(r"取名|起名|命名|名字|名称|叫(?:做|作|它|的是|[「“《])?[A-Za-z\u3400-\u9fff]{2,}")
_DOMAIN_QUESTION = re.compile(r"行业|方向|领域|应用场景|哪方面")
_DOMAIN = re.compile(r"(?:从事|做|在|这个|那个|我们的|关于|提到)([\w]{2,10}?(?:方向|行业|领域))")
_FILLER = re.compile(r"^(?:就是|还有|这个|那个|我们的|我们说|那么|其实|这个时候|大家说的|讲的是|当时|比如说)+")


def _labels(content, topics, question):
    """Use whole clauses or shorter literal phrases. Never ellipsize a quote."""
    for piece in re.split(r"[，。；！？,;!?\n]", content):
        part = piece.strip()
        if not part or _UNSAFE_LABEL.search(part) or not any(t in part for t in topics):
            continue
        yield part, 1
        # Long, unpunctuated speech often embeds a complete noun phrase.
        for phrase in re.split(r"就是|等(?:技术|方面|领域|内容|行业|产品)|比如说|主要是|包括了?", part):
            label = _FILLER.sub("", phrase.strip())
            if label and label != part and any(t in label for t in topics):
                yield label, 1
    if _DOMAIN_QUESTION.search(question):
        for match in _DOMAIN.finditer(content):
            window = content[max(0, match.start() - 100):match.end() + 100]
            if any(t in window for t in topics):
                yield _FILLER.sub("", match[1]), 0


def scope_choice(result: RecoveryResult) -> Decision | None:
    """Ask a discriminating question before judging a single recalled event."""
    query = result.query
    text = query.original_query
    if (len(result.candidates) < 2 or _PLURAL_QUERY.search(text) or not _RECALL_ONE.search(text)):
        return None
    known = {c for c in query.known_clues if len(c) >= 2} - _GENERIC_CLUES
    tentative = {c for c in query.uncertain_clues if len(c) >= 2} - _GENERIC_CLUES
    topics = known or tentative
    if not topics:
        return None
    # A soft hint alone may not force a choice of the first result. A
    # definite distinction (including an exclusion) does remove a rival.
    groups = [g for g in result.candidates if not g.conflicts and topics.issubset(g.matched_clues)]
    if _NAME_QUERY.search(text):
        # A passing mention of the object is not a competing naming event.
        groups = [g for g in groups if any(_NAMING.search(e.content) for e in g.evidence)]
    if len(groups) < 2 or len({g.group_type for g in groups}) != 1:
        return None
    kind = groups[0].group_type
    if kind == "document" and not re.search(r"文档|文件|材料|资料|那篇|那份|日志|报告|记录|笔记", text):
        return None
    if any(len(g.group_name) >= 2 and g.group_name in text for g in groups):
        return None

    # A label must be literal and distinguish its group from all competitors.
    # Do not offer boilerplate, identical phrases, or a disconnected title.
    indexed = {g.group_id: " ".join(e.content for e in g.evidence) for g in groups}
    choices = []
    for group in groups:
        rivals = [s for gid, s in indexed.items() if gid != group.group_id]
        options = []
        for evidence in group.evidence:
            for label, facet in _labels(evidence.content, topics, text):
                if not 4 <= len(label) <= 24 or _UNSAFE_LABEL.search(label):
                    continue
                if (label in text or any(label in other for other in rivals)
                        or not _verified_quote(evidence.content, label)):
                    continue
                # Prefer a distinguishing scene to a conclusion the user is trying to recall.
                overlap = sum(t in label for t in topics)
                priority = (bool(DECIDED.search(label)), facet, -overlap, abs(len(label) - 12), evidence.rank)
                options.append((priority, Citation(group.group_id, evidence, label)))
        if not options:
            return None
        choices.append(min(options, key=lambda item: item[0])[1])
    return Decision("CLARIFY", tuple(choices), kind + "_options")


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
                if (4 <= len(label) <= 24 and not _UNSAFE_LABEL.search(label) and label not in labels and label not in topics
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


def _grounded(text, quotes, topic):
    return supported_text(text, quotes, topic) and not copied_passage(text, quotes)


def _retry_short_answer(decision: Decision, query: RecoveryQuery, rewrite) -> Decision:
    # The second pass can supply only text. Never send the draft, adjacent
    # passages or the full candidate set. Keep the one-quote protocol stable.
    quotes = [citation.quote for citation in decision.citations]
    if any(a in b for i, a in enumerate(quotes) for j, b in enumerate(quotes) if i != j):
        # Nested excerpts do not support independent paragraphs.
        return decision
    single = len(quotes) == 1
    basis = {"quote": quotes[0]} if single else {"quotes": quotes}
    payload = json.dumps({"question": query.original_query, **basis}, ensure_ascii=False)
    try:
        raw = rewrite(payload)
        values = [ShortAnswer.model_validate_json(raw).text] if single else Paragraphs.model_validate_json(raw).texts
    except Exception as exc:
        logger.warning("Short answer retry unavailable (%s)", type(exc).__name__)
        return decision
    topic = " ".join([query.original_query, *query.known_clues])
    texts = tuple(prose(value) for value in values)
    if (len(texts) != len(quotes) or len(set(texts)) != len(texts)
            or not all(_grounded(t, [q], topic) for t, q in zip(texts, quotes))):
        return decision
    citations = tuple(replace(c, claim_index=i) for i, c in enumerate(decision.citations))
    return Decision("ANSWER", citations, "grounded_answer", texts)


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
    if decision.reason == "quote_fallback" and rewrite is not None:
        revised = _retry_short_answer(decision, query, rewrite)
        logger.info("Short answer retry result=%s", revised.reason)
        return replace(revised, rewrite_failed=True) if revised.reason == "quote_fallback" else revised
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
    if requests_quote(question):
        return Decision("ANSWER", excerpts, "requested_quote")
    if any(re.search(r"(?m)^\s*(?:#{1,6}\s+|[-*]?\s*(?:日期|标签|作者|时间戳)\s*[:：\s])", r.quote)
           for r in excerpts):
        # File structure can be a locator, but arbitrary Markdown headings
        # must not be emitted as the answer to a content question.
        return Decision("RETRIEVE_MORE", reason="metadata_only")
    topic = " ".join([question, *clues])
    texts = tuple(prose(c.text) for c in verdict.claims)
    if (texts and len(set(texts)) == len(texts)
            and all(_grounded(t, c.quotes, topic) for t, c in zip(texts, verdict.claims))):
        return Decision("ANSWER", tuple(refs), "grounded_answer", texts)
    return Decision("ANSWER", excerpts, "quote_fallback")
