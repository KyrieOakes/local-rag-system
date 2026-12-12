"""Rank groups of independent evidence without comparing model score scales."""
from collections import defaultdict
from dataclasses import dataclass
import hashlib
import json
import re
import unicodedata

from langchain_core.documents import Document

from app.schemas.clarification import (
    CandidateEvidence, CandidateGroup, RecoveryQuery, RecoveryResult,
)

RANK_CONSTANT = 10
MAX_GROUPS = 3
MAX_EVIDENCE = 3
MIN_RECOVERY_WIDTH = 20
Ranked = list[tuple[Document, float | None]]


def _fingerprint(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:24]


def _normalize(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())


def _snippet(text: str) -> str:
    # Different speaker/turn headers must not turn a repeated statement into new evidence.
    return re.sub(r"^## 发言 \d+ · 说话人 [^\n]*\n?", "", text.strip()).strip()


def _identity(doc: Document):
    m = doc.metadata
    source = str(m.get("source") or m.get("file_name") or
                 str(m.get("file_path") or "").rsplit("/", 1)[-1] or "文档")
    doc_key = m.get("document_id") or m.get("file_path") or m.get("source") or m.get("file_name")
    doc_key = doc_key or _fingerprint(doc.page_content)
    group = m.get("group_id") or f"doc:{_fingerprint(doc_key)}"
    kind = m.get("group_type")
    if kind not in ("meeting", "project", "document"):
        kind = "document"
    return group, kind, m.get("group_name") or source, doc_key, source


def _partial_match(term: str, text: str) -> bool:
    """Require two distinct CJK bigrams close together, with at least half covered."""
    if len(term) < 4 or not re.fullmatch(r"[\u4e00-\u9fff]+", term):
        return False
    pairs = {term[i:i+2] for i in range(len(term) - 1)}
    need = max(2, (len(pairs) + 1) // 2)
    # Limit collisions from words in unrelated parts of a long speech.
    for i in range(len(text) - 1):
        if text[i:i+2] not in pairs:
            continue
        if re.search(r"(?:不是|并非|未采用|没有使用|不使用)$", text[max(0, i-4):i]):
            continue
        window = text[i:i+len(term)+6]
        if sum(pair in window for pair in pairs) >= need:
            return True
    return False


def _coverage(query: RecoveryQuery, text: str) -> tuple[list[str], list[str], list[str]]:
    """Keep partial lexical support separate from literal hits and explicit conflicts."""
    matches, partial, conflicts = [], [], []
    for term in query.known_clues + query.uncertain_clues + query.exclusions:
        key = _normalize(term)
        if key not in text:
            if term not in query.exclusions and _partial_match(key, text):
                partial.append(term)
            continue
        negated = re.compile(r"(?:不是|并非|未采用|没有使用|不使用)" + re.escape(key))
        affirmative = key in negated.sub("", text)
        if term in query.exclusions:
            if affirmative:
                conflicts.append(term)
        else:
            if negated.search(text):
                conflicts.append(term)
            if affirmative:
                matches.append(term)
    return matches, partial, conflicts


@dataclass
class _Hit:
    ref: CandidateEvidence
    text: str
    turn_key: tuple
    matches: list[str]
    partial: list[str]
    conflicts: list[str]


def _independent(hits: list[_Hit]) -> list[_Hit]:
    """Anchor the group in one supported clue, then preserve high-ranked semantic hits."""
    anchor = next((h for h in hits if h.matches or h.partial), None)
    if anchor is None:
        return []
    selected = [anchor]
    texts, turns = {anchor.text}, {anchor.turn_key}
    for hit in hits:
        if hit.text in texts or hit.turn_key in turns:
            continue
        selected.append(hit)
        texts.add(hit.text)
        turns.add(hit.turn_key)
        if len(selected) == MAX_EVIDENCE:
            break
    return sorted(selected, key=lambda h: h.ref.rank)


def aggregate_candidates(
    ranked: Ranked,
    query: RecoveryQuery,
    *,
    best_only: bool = False,
    rank_constant: int = RANK_CONSTANT,
) -> RecoveryResult:
    """Use original 1-based ranks. Limit votes per group, document turn and quote."""
    if rank_constant < 0:
        raise ValueError("rank_constant must be nonnegative")
    grouped: dict[str, list[_Hit]] = defaultdict(list)
    names = {}
    for rank, (doc, _) in enumerate(ranked, 1):
        group, kind, name, doc_key, source = _identity(doc)
        m = doc.metadata
        text = _normalize(_snippet(doc.page_content))
        if not text:
            continue
        turn = m.get("utterance")
        turn_key = (doc_key, turn) if turn is not None else (doc_key, None, rank)
        matches, partial, conflicts = _coverage(query, text)
        names.setdefault(group, (kind, name))
        ref = CandidateEvidence(
            evidence_id=_fingerprint(group, doc_key, m.get("version_id"), m.get("chunk_index"), text),
            rank=rank, source=source, document_id=m.get("document_id"),
            version_id=m.get("version_id"), chunk_index=m.get("chunk_index"),
            utterance=turn, page=m.get("page"), content=doc.page_content,
        )
        grouped[group].append(_Hit(ref, text, turn_key, matches, partial, conflicts))

    candidates = []
    for group, hits in grouped.items():
        selected = _independent(hits)
        if not selected:
            continue
        refs = [h.ref for h in selected]
        kind, name = names[group]
        votes = refs[:1] if best_only else refs
        matched = list(dict.fromkeys(q for h in selected for q in h.matches))
        candidates.append(CandidateGroup(
            group_id=group, group_type=kind, group_name=name,
            rank_score=sum(1.0 / (rank_constant + e.rank) for e in votes),
            evidence=refs,
            matched_clues=matched,
            partial_clues=list(dict.fromkeys(q for h in selected for q in h.partial if q not in matched)),
            conflicts=list(dict.fromkeys(q for h in selected for q in h.conflicts)),
        ))
    candidates.sort(key=lambda c: (-c.rank_score, c.evidence[0].rank, c.group_id))
    return RecoveryResult(query=query, rank_constant=rank_constant, ranked_chunks=len(ranked),
                          candidates=candidates[:MAX_GROUPS])
