"""Reading assistance scoped to a single immutable document snapshot."""
from __future__ import annotations

from dataclasses import dataclass
import re

from app.core.inference_coordinator import inference_coordinator
from app.rag.answer_guard import DECIDED, NEGATED, PROVISIONAL
from app.rag.evidence_evaluator import _verified_quote
from app.rag.record_facts import facts
from app.services.document_reader import DocumentReadError, read_document
from .library import MAX_TEXT, validate
from .model import on_device, structured

_PROMPT = """你在帮同事阅读一份文件。只回答本次问题，直接说结论，用简洁自然的中文解释。
只依据资料。选中了文字就只分析所选部分，邻句用于核对语境。上次问题仅用于理解代词。
输出 {"items":[{"answer":"用自己的话回答的一句中文","quote":"材料中的连续原句"}]}。
每一点都要有自己的原文依据。quote 从材料中逐字复制连续的 4 至 160 个字符，
不得拼接、改标点或漏掉否定和限定条件。回答保留原有专名、数字写法和不确定性，
区分提议、否决、待办和已经确定的事。回答不加引号、编号或引用标签。最多三点。
原文没有回答问题或存在无法消解的矛盾就返回 {"items":[]}。"""
_TASKS = {
    "summary": "用一到三点概括最重要的内容。涉及方案时保留决定和待确认事项的区别。",
    "explain": "直接解释选中文字的含义，把术语换成日常说法。保留关键名词，避免整句照抄或只复述背景。不要补充原文未提及的事实、效果或实现细节。",
    "question": "根据资料回答这个问题。",
}
_SPACE = re.compile(r"[\s*~#\x60|>_]+")
_VALUE = re.compile(r"\d+(?:[.,:/-]\d+)*(?:%|万元|亿元|万|亿|元|年|月|日|号|倍|天|人|点|时|分|秒)?"
                    r"|[一二三四五六七八九十百千万两]+(?:万|亿|元|年|月|日|倍|天|人|点|时|分|秒|家)"
                    r"|[a-zA-Z][a-zA-Z0-9._-]*")
_LIMIT = 4300


@dataclass(frozen=True)
class Passage:
    offset: int
    text: str


def _locate(text: str, part: str, occurrence: int = 0) -> tuple[int, int] | None:
    """Map visible Markdown text to a verifiable span. Never use it as evidence itself."""
    needle = _SPACE.sub("", part)
    if len(needle) < 2 or occurrence < 0:
        return None
    flat = _SPACE.sub("", text)
    start = -len(needle)
    for _ in range(occurrence + 1):
        start = flat.find(needle, start + len(needle))
        if start < 0:
            return None
    # Walk only markup runs. Avoid allocating a Python integer per character.
    end = start + len(needle)
    for match in _SPACE.finditer(text):
        if match.start() >= end:
            break
        width = match.end() - match.start()
        if match.start() <= start:
            start += width
        end += width
    return start, end


def passages(text, intent, question, selection="", occurrence=0):
    if selection:
        span = _locate(text, selection, occurrence)
        if not span:
            raise DocumentReadError(409, "没有在这版原文中找到选区，请重新选择连续文字。")
        start, end = span
        if end - start > 2700:
            raise DocumentReadError(422, "这段文字包含较多排版，请缩小选区。")
        # Keep boundary conditions like “尚未” or “不批准” next to the selection.
        left = max(start - 120, 0)
        before = re.split(r"[。！？\n]", text[left:start])[-1]
        after = re.split(r"(?<=[。！？\n])", text[end:end+120])[0] if text[end-1] not in "。！？" else ""
        at = start - len(before)
        return [Passage(at, text[at:end + len(after)])], text[start:end], "selection"
    if len(text) > MAX_TEXT:
        raise DocumentReadError(413, "这份文件很长，请选中一段文字后再提问。")
    if len(text) <= _LIMIT:
        return [Passage(0, text)], "", "document"
    # Keep offsets stable, sample across the whole file for summaries. Rank
    # word and Chinese bigram overlap for questions. Never sample another file.
    width = 680
    starts = list(range(0, len(text) - width, width - 80)) + [len(text) - width]
    terms = set(re.findall(r"(?=([\u3400-\u9fff]{2}|[a-zA-Z0-9]{2,32}))", question.lower()))
    if terms and intent == "question":
        def relevance(start):
            block = text[start:start+width].lower()
            return sum(1 for term in terms if term in block)
        top = sorted(starts, key=relevance, reverse=True)[:6]
    else:
        top = [starts[round((len(starts)-1) * i / 5)] for i in range(6)]
    return [Passage(n, text[n:n+width]) for n in sorted(set(top))], "", "excerpts"


def _comparison_text(text):
    # Keep literal offsets and displayed quotes intact. Compare common Chinese
    # negative forms and optional spacing between a number and its unit.
    compact = re.sub(r"(?<=\d)[ \t\u3000]+(?=%|万元|亿元|万|亿|元|年|月|日|号|倍|天|人|点|时|分|秒)", "", text)
    return re.sub(r"(?:还没(?:有)?|仍没(?:有)?|仍未|尚未|暂未)(?:决定|确定)", "尚未决定", compact)


def supported_summary(answer: str, quote: str) -> bool:
    """Cheap fidelity checks, not proof of semantic entailment."""
    if not 2 <= len(answer) <= 200 or re.search(r"[\r\n<>]|https?://|\]\(", answer):
        return False
    answer, quote = _comparison_text(answer), _comparison_text(quote)
    if set(_VALUE.findall(answer)) - set(_VALUE.findall(quote)):
        return False
    if bool(NEGATED.search(answer)) != bool(NEGATED.search(quote)):
        return False
    if PROVISIONAL.search(quote) and not PROVISIONAL.search(answer):
        return False
    if DECIDED.search(answer) and not DECIDED.search(quote):
        return False
    literal = {(f.field, f.value) for f in facts(quote)}
    if any((f.field, f.value) not in literal for f in facts(answer)):
        return False
    if answer.strip("。") in quote:
        return True
    shared = {answer[i:i+2] for i in range(len(answer)-1)
              if re.fullmatch(r"\w{2}", answer[i:i+2]) and answer[i:i+2] in quote}
    return len(shared) >= 2


def checked_items(raw, windows, selected):
    items = []
    candidates = raw.get("items")
    if not isinstance(candidates, list):
        return []
    for item in candidates[:3]:
        if not isinstance(item, dict):
            continue
        answer, quote = item.get("answer"), item.get("quote")
        if not isinstance(answer, str) or not isinstance(quote, str):
            continue
        quote, answer = quote.strip(), answer.strip()
        if not 4 <= len(quote) <= 160 or any(q["answer"] == answer for q in items):
            continue
        for segment in windows:
            match = _locate(segment.text, quote)
            if not match:
                continue
            start, end = match
            literal = segment.text[start:end]
            if selected and selected not in literal and literal not in selected:
                continue
            if (not _verified_quote(segment.text, literal)
                    or not supported_summary(answer, literal)):
                continue
            items.append({"answer": answer, "quote": literal, "offset": segment.offset + start})
            break
    return items


def assist(document_id, version_id, *, intent, question="", selection="", occurrence=0,
           previous="", allow_remote=False, include_context=False):
    if not on_device() and not allow_remote:
        raise DocumentReadError(403, "当前模型不在本机，需确认后才能发送原文片段。")
    question, selection = question.strip(), selection.strip()
    if intent == "question" and not question:
        raise DocumentReadError(422, "请先写下你想问的问题。")
    if intent == "explain" and not selection:
        raise DocumentReadError(422, "请先选中要解释的原文。")
    data, _, _, _ = read_document(document_id, as_text=True, expected_version=version_id)
    try:
        text = data.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError as exc:
        raise DocumentReadError(422, "请将原文另存为 UTF-8。") from exc
    if not text.strip():
        raise DocumentReadError(422, "原件中没有可用于回答的文字。")
    windows, selected, scope = passages(text, intent, question + " " + previous, selection, occurrence)
    payload = {"任务": _TASKS[intent], "问题": question, "选中文字": selected,
               "材料": [p.text for p in windows]}
    if previous and intent == "question":
        payload["上次问题"] = previous
    validate({document_id: version_id})
    try:
        with inference_coordinator.interactive():
            raw = structured(_PROMPT, payload, tokens=1200)
    except Exception as exc:
        raise DocumentReadError(503, "暂时无法生成解读。可以继续阅读原文，或稍后重试。") from exc
    validate({document_id: version_id})
    items = checked_items(raw, windows, selected)
    if include_context:
        for item in items:
            start = item["offset"]
            item["context"] = text[max(0, start - 96):start + len(item["quote"]) + 96]
    return {"version_id": version_id, "scope": scope, "items": items,
            "status": "answered" if items else "insufficient"}
