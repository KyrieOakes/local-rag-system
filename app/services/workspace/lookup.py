"""Ground narrow project questions in exactly the records used by the timeline."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re
from uuid import uuid4

from app.core.config import settings
from app.rag.candidate_aggregator import RANK_CONSTANT
from app.rag.conversation_store import get_conversation_store
from app.rag.evidence_evaluator import Citation
from app.rag.ingestion.ingest_pipeline import group_metadata
from app.rag.record_facts import facts
from app.rag.recovery_pipeline import Outcome
from app.schemas.clarification import CandidateEvidence, RecoveryQuery, RecoveryResult, RecoveryTask
from app.services.document_reader import DocumentReadError
from .library import MAX_SOURCES, read_sources, registry
from .timeline import timeline


# Only a request for one value is eligible. Explanations, comparisons,
# quotations and questions about actual delivery stay on the normal route.
_WHEN = r"(?:何时|什么时候|什么时间|哪天|哪一天|几号|几月几[日号]|哪一?个?日期)"
_ROLE = r"(?:验收|产品|技术|实施|项目|交付|测试|研发|业务|运维)?"
_TARGET = re.compile(
    r"(?:这个项目|该项目|它|这边)?(?:的)?(?:现在|目前|后来|最新|最终|最后|到底|具体|原定|原来|最初){0,2}的?"
    r"(?:(?P<date>" + _WHEN + r"(?:正式)?上线|上线(?:的?日期|时间|日)?(?:后来|最终|现在|最后|原定)?"
    r"(?:是|定在|定于|改到|改成|调整到|调整为|延期至|推迟到|延到|提前到|延期到|改为|确定在)?"
    + _WHEN + r"?)|(?P<role>" + _ROLE + r")负责人(?:现在|到底|后来|最后)?(?:是|换成|改为|叫)?(?:谁|哪位|什么名字)?"
    r"|(?:由)?谁(?:来|在)?负责的?(?P<work>" + _ROLE + r"))(?:了|的|来着|呢|啊|呀|吧){0,3}"
)


@dataclass(frozen=True)
class Lookup:
    group_id: str
    name: str
    field: str
    query: RecoveryQuery
    versions: dict[str, str]
    stale: bool = False


def _compact(text):
    return re.sub(r"[\s，,。！？!?《》「」“”]", "", text).casefold()


def route(question, cid):
    """Resolve a literal project name or a short, server-grounded follow-up."""
    if len(question) > 140 or not re.search("上线|负责", question):
        return None
    text = re.sub(r"^(?:请问一下|请问|帮我查一下|帮我查查|我想知道|我记得|关于|那么|那|还有){0,2}", "", _compact(question))
    followup = _TARGET.fullmatch(text)
    prior = get_conversation_store().latest_sources(cid) if followup else []
    if followup and (not prior or not all(s.get("group_id") and s.get("evidence_id") and
                                          s.get("version_id") and s.get("document_id") for s in prior)):
        return None
    projects = {}
    for row in registry():
        group = group_metadata(row["source"], row["document_id"])
        if group["group_type"] == "project":
            key = (group["group_id"], group["group_name"])
            projects.setdefault(key, {})[row["document_id"]] = row["version_id"]
    matches = []
    for (group_id, name), versions in projects.items():
        if followup:
            if not all(s["group_id"] == group_id for s in prior):
                continue
            match = followup
        else:
            subject = _compact(name)
            if not subject or len(name) > 100 or text.count(subject) != 1:
                continue
            prefix, rest = text.split(subject)
            if prefix and not re.fullmatch(r"(?:目前|现在|后来|原定|最后|原来|最初)?(?:由?谁[在来]?负责)?", prefix):
                continue
            match = _TARGET.fullmatch(prefix + rest) or _TARGET.fullmatch(prefix + rest.removeprefix("项目"))
        if match and len(match[0]) <= 100:
            matches.append((group_id, name, versions, match))
    if len(matches) != 1:
        return None
    group_id, name, versions, match = matches[0]
    field = "上线日期" if match["date"] else (match["role"] or match["work"] or "") + "负责人"
    # Keep recovery metadata literal even for “谁负责<项目>的验收”.
    target = match[0] if match[0] in question else ("上线" if match["date"] else "负责")
    query = RecoveryQuery(original_query=question, target=target,
                          known_clues=[name] if not followup and name in question else [],
                          uncertain_clues=[], exclusions=[])
    lookup = Lookup(group_id, name, field, query, versions,
                    any(versions.get(s["document_id"]) != s["version_id"] for s in prior))
    return dict(needs_rag=True, intent="project_lookup", rewritten_query=f"{name} · {field}",
                recovery=query, lookup=lookup)


def _display(value):
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        d = date.fromisoformat(value)
        return f"{d.year}年{d.month}月{d.day}日"
    return value


def _result(lookup, answer, records=(), *, confirmed=False):
    task = RecoveryTask(session_id=uuid4().hex, collection=settings.qdrant_collection,
                        query=lookup.query, selected_group=lookup.group_id, revision=1,
                        status="COMPLETED" if confirmed else "INSUFFICIENT")
    # No vector ranking or synthetic candidate scores for exact lookups.
    result = RecoveryResult(query=lookup.query, rank_constant=RANK_CONSTANT, ranked_chunks=0, candidates=[])
    citations = []
    for index, row in enumerate(records, 1):
        key, quote = row["document_id"], row["quote"]
        ref = CandidateEvidence(evidence_id=row["id"], rank=index, document_id=key,
                                version_id=lookup.versions[key], source=row["source"], content=quote)
        citations.append(Citation(lookup.group_id, ref, quote, claim_index=0))
    return Outcome(task, result, answer, tuple(citations), ["ANSWER" if confirmed else "INSUFFICIENT"])


def answer(lookup: Lookup):
    name, field = lookup.name, lookup.field
    if lookup.stale:
        return _result(lookup, "上一次引用的资料已更新。请写上项目名，我会按当前版本重新核对。")
    if len(lookup.versions) > MAX_SOURCES:
        return _result(lookup, f"{name}的文件较多，请在工作台选出要核对的几份记录。")
    try:
        sources = read_sources(lookup.versions)
    except DocumentReadError:
        return _result(lookup, f"还没能核对{name}的全部资料，请刷新工作台并确认原文可以打开。")
    report = timeline(sources)
    if report["omitted"]:
        return _result(lookup, f"{name}的记录较多，无法完整核对{field}。请在工作台缩小资料范围。")
    values = [(row, f) for row in report["events"] if row["kind"] not in ("proposal", "task", "rejected")
              for f in facts(row["quote"]) if f.field == field]
    if not values:
        related = [row for row in report["events"] if ("上线" if field == "上线日期" else field) in row["quote"]]
        return _result(lookup, f"从{name}现有的项目记录里，还不能确认{field}。", related[-2:])

    conflict = next((c for c in report["conflicts"] if c["field"] == field), None)
    if conflict:
        examples = {fact.value: row for row, fact in values}
        selected = list(examples.items())[:3]
        descriptions = [(f'{_display(row["date"])}的记录' if row["date"] else "未注明日期的记录")
                        + "写的是" + _display(value) for value, row in selected]
        more = "等" if len(examples) > len(selected) else ""
        return _result(lookup, f"{name}的{field}还不能确定。" + "，".join(descriptions)
                       + more + "。还需要一份明确的变更说明。", [r for _, r in selected])

    latest, final = values[-1]
    revision = next((c for c in report["revisions"] if c["field"] == field), None)
    current = _display(final.value)
    if revision:
        if re.search("原定|原来|最初", lookup.query.original_query):
            first, origin = values[0]
            if origin.change:
                return _result(lookup, f"现有资料从调整后的记录开始，还无法确认{name}最初的{field}。", [first])
            return _result(lookup, f"最早的记录里，{name}的{field}是{_display(origin.value)}。", [first], confirmed=True)
        # Cite the actual change, even if a subsequent recap repeats the value.
        update = next(r for r, f in reversed(values) if f.value == final.value and f.change and r["date"])
        old, prior = next((r, f) for r, f in reversed(values) if f.value != final.value)
        was = _display(prior.value)
        change = "延期到" if "延期" in update["quote"] else "调整为"
        return _result(lookup, f"{name}的{field}从{was}{change}{current}。", [old, update], confirmed=True)
    if re.search("原定|原来|最初", lookup.query.original_query) and any(f.change for _, f in values):
        return _result(lookup, f"只查到了变更后的{field}是{current}，原来的安排还需要核实。", [latest])
    return _result(lookup, f"按现有记录，{name}的{field}是{current}。", [latest], confirmed=True)
