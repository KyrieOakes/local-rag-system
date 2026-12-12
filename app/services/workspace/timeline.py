"""Order explicit records and surface unresolved discrepancies without inventing dates."""
from collections import defaultdict
from dataclasses import asdict, dataclass
import re

from app.rag.record_facts import facts, iso_date
from .library import Source, digest


@dataclass(frozen=True)
class Event:
    id: str
    document_id: str
    source: str
    date: str | None
    date_basis: str
    kind: str
    quote: str
    offset: int
    location: str


_DATE = r"\d{4}(?:年|[./-])\d{1,2}(?:月|[./-])\d{1,2}日?"
_STAMP = re.compile(r"^(?:(?:会议|评审|记录|访谈|讨论|签发|发生|复盘|开会|更新|创建)?(?:时间|日期)\s*[:：]\s*|[【\[]?)(" + _DATE + r")(?!\d)")
_TURN = re.compile(r"^(发言 \d+|第 \d+ 页)")
_TASK = re.compile(r"^待办|跟进|待确认|还缺|尚需|还需|待解决|需[要]?确认|待补|行动项|请.{1,10}在.{1,10}前")
_PROPOSE = re.compile(r"建议|提议|提案|拟定|拟于|预计|计划|考虑|还在讨论|仍在讨论|暂定|待定|尚未确定|还没有确定|希望|有望|也许|可能|假设|如果|是否|[？?]")
_REJECT = re.compile(r"未通过|没通过|不通过|否决|拒绝|放弃|取消|不采用|未采用|不再使用|不同意|暂缓|不批准|不予|未批准|未获批")
_REVISE = re.compile(r"(延期|变更|推迟|改|调整|提前|延后|更正)(至|为|到)|转为|接替|取代")
_DECIDE = re.compile(r"最终|敲定|已确认|已决定|决定|确定采用|明确采用|一致同意|达成一致|正式|批准|已通过|确认上线|结论[：:]|定于")
_PROGRESS = re.compile(r"已完成|完成了|已交付|已部署|已上线|已发布|已经|验证通过|已验收")
_PROBLEM = re.compile(r"问题|出现|发现|风险|异常|反馈|遇到|无法|失败|超时|不足|投诉|缓慢|报错|报障|阻塞|不能|转圈")
_LIMIT = 120


def classify(quote):
    if _TASK.search(quote):
        return "task"
    if _REJECT.search(quote):
        return "rejected"
    if _PROPOSE.search(quote):
        return "proposal"
    if re.search("未决定|未确定|尚未|没有决定|不确定|并未|未确认|未完成|没确定|没有最终|不代表|可能性", quote):
        return "context"
    if _REVISE.search(quote):
        return "change"
    if _DECIDE.search(quote):
        return "decision"
    if _PROGRESS.search(quote):
        return "progress"
    if _PROBLEM.search(quote):
        return "issue"
    return "context"


def events(source: Source):
    day, date_basis, location = None, "", ""
    offset = 0
    for raw in source.text.splitlines(keepends=True):
        start = offset
        offset += len(raw)
        line = raw.strip()
        if not line:
            continue
        clean = line.lstrip("#-* >\t").replace("**", "")
        stamp = _STAMP.match(clean)
        day_for_line, basis = day, date_basis
        if stamp:
            rest = clean[stamp.end():].lstrip("】] \t")
            when = iso_date(stamp[1])
            if not rest or line.startswith("#") or re.match(r"^(会议|记录|日期|时间|访谈|评审)", clean):
                # Explicit meeting metadata or a section heading. Never use
                # future dates inside the body as a document timestamp.
                day, date_basis = when, stamp[1] if when else ""
                day_for_line, basis = day, date_basis
                if not rest or line.startswith("#") or re.fullmatch(r"\d{1,2}:\d{2}.*", rest):
                    continue
            elif rest.startswith(("，", ",", "：", ":", "。", "｜", "·")):
                day_for_line, basis = when, stamp[1] if when else ""
        turn = _TURN.match(clean)
        if turn:
            location = turn[1]
            if line.startswith("#") or clean == location:
                continue
        if line.startswith("#") or re.fullmatch("[-=_*]+", line):
            continue
        for match in re.finditer(r"[^。！？；\n]+[。！？；]?", raw):
            piece = match[0]
            quote = piece.strip().lstrip(" \t>*-").strip()
            if len(quote) < 5 or len(quote) > 460:
                continue
            at = start + match.start() + piece.index(quote)
            yield Event(digest(source.document_id, source.version_id, str(at), quote),
                        source.document_id, source.source, day_for_line, basis,
                        classify(quote), quote, at, location)


def _audit(rows: list[Event], sources: list[Source]):
    # Each folder/meeting has its own namespace. Never reconcile unrelated
    # owners across projects even when browsing multiple documents together.
    # Loose uploads are compared only if someone explicitly combined them.
    # Identical field names in two different projects still stay separate.
    by_scope = {s.document_id: ("selected" if s.group["group_type"] == "document"
                                else s.group["group_id"]) for s in sources}
    fields = defaultdict(list)
    for event in rows:
        if event.kind in {"proposal", "task", "rejected"}:
            continue
        for fact in facts(event.quote):
            if fact.field == "创始人":
                continue  # speaker identity needs a shared organisation in the question
            fields[(by_scope[event.document_id], fact.field)].append((event, fact))
    conflicts, revisions = [], []
    for (_, field), records in fields.items():
        if len({f.value for _, f in records}) < 2:
            continue
        final_event, last = records[-1]
        old = [(e, f) for e, f in records if f.value != last.value]
        # A later restatement of the new value should preserve an explicit
        # revision. Any undated contradiction still requires manual review.
        changed = any(f.change and f.value == last.value and event.date and
                      all(e.date and e.date < event.date for e, _ in old)
                      for event, f in records)
        by_value = {}
        for event, fact in records:
            by_value[fact.value] = {"id": event.id, "value": fact.value}
        entry = {"id": digest(field, *(e.id for e, _ in records)), "field": field,
                 "records": [e.id for e, _ in records], "options": list(by_value.values())}
        if changed:
            revisions.append({**entry, "current": final_event.id})
        else:
            conflicts.append(entry)
    return conflicts, revisions


def timeline(sources: list[Source]) -> dict:
    # Cap rendered items, with space reserved for every file. Surface the
    # truncation so that an incomplete timeline cannot pass as an exhaustive audit.
    selected, omitted = [], 0
    per_file = max(3, _LIMIT // len(sources))
    for source in sources:
        rows = list(events(source))
        priority = sorted(rows, key=lambda e: (
            not bool(list(facts(e.quote))),
            e.kind not in {"change", "decision", "rejected", "task"},
            e.kind == "context", e.offset))
        highlights = [e for e in priority if e.kind != "context" or list(facts(e.quote))]
        picked = (highlights or rows[:3])[:per_file]
        selected.extend(picked)
        omitted += max(0, len(highlights) - len(picked))
    selected.sort(key=lambda e: (e.date or "9999-99-99", e.source, e.document_id, e.offset))
    conflicts, revisions = _audit(selected, sources)
    return {
        "events": [asdict(row) for row in selected],
        "conflicts": conflicts, "revisions": revisions, "omitted": omitted,
        "revision": digest(*sorted(s.document_id + s.version_id for s in sources)),
    }
