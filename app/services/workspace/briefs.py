"""Produce a working draft from the same bounded, versioned timeline the reader saw."""
from collections import defaultdict
from datetime import date, timedelta
import logging
import re

from app.core.inference_coordinator import inference_coordinator
from app.rag.answer_guard import DECIDED
from app.services.document_reader import DocumentReadError
from .library import validate
from .model import on_device, structured
from .reading import supported_summary
from .timeline import timeline

logger = logging.getLogger(__name__)
_TITLES = {
    "meeting": ("会前简报", (("settled", "已经定下的事"), ("review", "说法待核对"),
                          ("actions", "会上要问"), ("background", "为什么这样选"), ("ideas", "曾提出的想法"))),
    "handover": ("项目交接", (("settled", "接手先看"), ("background", "遇到过的问题和取舍"),
                           ("actions", "待接手事项"), ("review", "需要找人确认"), ("ideas", "其他提议"))),
    "weekly": ("项目周报", (("settled", "本周决定和进展"), ("background", "问题和取舍"),
                         ("actions", "后续跟进"), ("review", "待核对"), ("ideas", "讨论中的提议"))),
}
_KIND = {
    "decision": "settled", "change": "settled", "progress": "settled",
    "issue": "background", "rejected": "background", "context": "background",
    "proposal": "ideas", "task": "actions",
}
_LIMITS = {"settled": 4, "actions": 4, "background": 3, "ideas": 2}
_PROMPT = """将已有时间线整理成指定场合的中文工作草稿。关注点只用于排序，不能补充事实。
只输出 {"rows":[{"index":1,"text":"一条简明的中文"}]}。每条原文至多一行，
沿用原文编号，每行只用该条记录的信息，不跨条拼接，不要列出编号或来源。
先写与关注点相关的事项，再写其他重要内容。保留方案名、日期原写法、否定与提议语气。
对于会前简报中标为“提问”的记录，将待办改写为一句具体的追问，以问号结尾。
其他记录用自然陈述句，保留待办、变更、否决和建议的性质。不得虚构负责人、截止日或完成状态。
每条最多六十字，跳过冗余记录。"""
_SUGGEST = re.compile(r"建议|提议|希望|想法|拟议|拟于|暂定|预计|计划|可以考虑|讨论|考虑|可能|尚未|待定")
_WORK = re.compile(r"待办|尚需|还[缺要需]|需|待|请|跟进|补齐|复核|核对|确认")
_FINISHED = re.compile(r"已完成|已确认|已落实|已解决|已通过|全部完成|完成了")


def _period(events, mode, week_ending):
    if mode != "weekly":
        return events, None
    latest = max((e["date"] for e in events if e["date"]), default=None)
    if not week_ending and not latest:
        return [], None
    end = week_ending or date.fromisoformat(latest)
    start = end - timedelta(days=6)
    span = {"start": start.isoformat(), "end": end.isoformat()}
    return [e for e in events if e["date"] and span["start"] <= e["date"] <= span["end"]], span


def _review(report, choices, visible, weekly):
    conflicts = {c["id"]: c for c in report["conflicts"]}
    for key, preferred in choices.items():
        if key not in conflicts or not any(o["id"] == preferred for o in conflicts[key]["options"]):
            raise DocumentReadError(409, "选择与当前资料不符，请回到时间线重新核对。")
    notes, blocked = [], set()
    for key, conflict in conflicts.items():
        blocked.update(conflict["records"])
        refs = [o["id"] for o in conflict["options"] if o["id"] in visible]
        if not refs:
            refs = [i for i in conflict["records"] if i in visible][:1]
        if not refs:
            continue
        if weekly and len(refs) < len(conflict["options"]):
            # Do not import values from before or after the requested week.
            text = conflict["field"] + "需结合其他时段的记录核对。"
        else:
            values = "、".join(o["value"] for o in conflict["options"])
            text = f'{conflict["field"]}有不同记录（{values}），仍需核对。'
            preference = next((o for o in conflict["options"] if o["id"] == choices.get(key)), None)
            if preference:
                text += f'个人暂用「{preference["value"]}」。'
        notes.append({"text": text, "refs": refs, "origin": "review", "kind": "review"})
    for change in report["revisions"]:
        # Retain historical decisions in a historical report, never present
        # them as the current value in a meeting brief.
        candidates = [i for i in change["records"] if i in visible]
        blocked.update(candidates[:-1])
    return notes, blocked


_TOPIC = re.compile(
    r"(?:提议|建议|考虑|计划|拟定)(?:增加|新增|引入|启用|采用|使用|改用|实行|做|改为)?"
    r"([\u3400-\u9fffA-Za-z0-9]{3,24}?)(?:方案)?(?=[，。！？；\s]|$)"
)


def _closed_proposals(events, sources):
    """Omit stale suggestions only when a later decision names the same subject."""
    groups = {s.document_id: s.group["group_id"] for s in sources}
    outcomes = [e for e in events if e["kind"] in ("rejected", "decision") and e["date"]]
    for event in events:
        if event["kind"] != "proposal" or not event["date"]:
            continue
        match = _TOPIC.search(event["quote"])
        if not match:
            continue
        if any(out["date"] > event["date"] and match[1] in out["quote"]
               and groups[event["document_id"]] == groups[out["document_id"]] for out in outcomes):
            yield event["id"]


def _rank(events, blocked, focus):
    tokens = set(re.findall(r"(?=(\w{2}))", focus.lower()))

    def importance(e):
        return (sum(t in e["quote"].lower() for t in tokens), e["kind"] == "change",
                e["kind"] in ("decision", "rejected"), e["date"] or "", e["offset"])

    remaining = _LIMITS.copy()
    result, seen = [], set()
    for event in sorted(events, key=importance, reverse=True):
        section = _KIND[event["kind"]]
        if event["id"] in blocked or not remaining[section] or event["quote"] in seen:
            continue
        remaining[section] -= 1
        seen.add(event["quote"])
        result.append(event)
    return result


def _good(text, event, mode):
    if not isinstance(text, str) or len(text) > 120 or not supported_summary(text, event["quote"]):
        return False
    kind = event["kind"]
    if kind == "task":
        if DECIDED.search(text) or _FINISHED.search(text):
            return False
        if mode == "meeting":
            return text.endswith(("？", "?"))
        return bool(_WORK.search(text))
    if kind == "proposal":
        return not DECIDED.search(text) and bool(_SUGGEST.search(text))
    if kind == "rejected":
        return bool(re.search("未通过|未被|否决|不采|不再|暂缓|放弃|拒绝|没通过|不通过|取消|不予|不批准|不同意", text))
    if kind == "change":
        return bool(re.search("改为|改至|延期|调整|延后|推迟|提前|变更|更正|接替|取代|转为", text))
    return not _FINISHED.search(text) or _FINISHED.search(event["quote"]) is not None


def _organize(mode, focus, candidates):
    rows = [{"index": i, "用途": "提问" if mode == "meeting" and e["kind"] == "task" else "记录",
             "原文": e["quote"]} for i, e in enumerate(candidates, 1)]
    data = {"用途": _TITLES[mode][0], "关注点": focus, "记录": rows}
    try:
        with inference_coordinator.interactive():
            response = structured(_PROMPT, data, tokens=1750)
    except Exception as exc:
        logger.info("Brief uses source excerpts after %s", type(exc).__name__)
        return {}
    results = {}
    raw = response.get("rows")
    if not isinstance(raw, list):
        return {}
    for item in raw[:len(rows) * 2]:
        if not isinstance(item, dict):
            continue
        index, text = item.get("index"), item.get("text")
        if type(index) is not int or not 1 <= index <= len(rows):
            continue
        event = candidates[index-1]
        if _good(text, event, mode):
            results.setdefault(event["id"], text.strip())
    return results


def generate(sources, revision, *, mode, choices, week_ending=None,
             focus="", use_ai=True, allow_remote=False):
    report = timeline(sources)
    if report["revision"] != revision:
        raise DocumentReadError(409, "时间线已更新，请重新打开项目。")
    if mode != "weekly" and week_ending:
        raise DocumentReadError(422, "只有周报可以设置截止日期。")
    events, period = _period(report["events"], mode, week_ending)
    reviews, blocked = _review(report, choices, {e["id"] for e in events}, mode == "weekly")
    blocked.update(_closed_proposals(events, sources))
    candidates = _rank(events, blocked, focus.strip())
    versions = {s.document_id: s.version_id for s in sources}
    validate(versions)
    edited = {}
    if candidates and use_ai:
        if not on_device() and not allow_remote:
            raise DocumentReadError(403, "请确认是否允许当前远程模型阅读相关原文，或改用原文整理。")
        edited = _organize(mode, focus.strip(), candidates)
    validate(versions)
    by_key = defaultdict(list)
    by_key["review"] = reviews
    # An absent or rejected model row never erases a decision or a task.
    order = {key: i for i, key in enumerate(edited)}
    candidates.sort(key=lambda e: order.get(e["id"], len(edited)))
    for event in candidates:
        quote, key, kind = event["quote"], event["id"], event["kind"]
        text = edited.get(key, quote)
        origin = "ai" if key in edited else "quote"
        if mode == "meeting" and kind == "task" and origin == "quote":
            text = f'「{quote}」这件事目前进展如何？'
            origin = "prompt"
        by_key[_KIND[kind]].append({"text": text, "refs": [key], "origin": origin, "kind": kind})
    title, headings = _TITLES[mode]
    sections = [{"name": name, "title": heading, "items": by_key[name]}
                for name, heading in headings if by_key[name]]
    return {"title": title, "mode": mode, "revision": revision, "period": period,
            "sections": sections, "considered": len(events), "omitted": report["omitted"],
            "undated": sum(e["date"] is None for e in report["events"]),
            "ai_count": len(edited), "fallback": bool(use_ai and candidates and not edited)}
