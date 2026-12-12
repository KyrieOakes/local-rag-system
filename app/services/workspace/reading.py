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
_NOTE_PROMPT = """你在为同事写一份中文简报。你收到其中一份资料，其他文件由别的步骤处理。
只提交这份资料能直接支持的一个重点。先选一段连续原文，再用一句话讲清楚，顺序不可颠倒。如给出优先依据，就从中选能直接支撑主题的句子。
返回 {"items":[{"quote":"材料中的一段原话","answer":"直接说发生了什么"}]}。没有相关内容返回 {"items":[]}。
quote 连续逐字复制 4 到 160 字，保留限定、否定、提议状态、代码标点和单位。
新旧行为相邻时，问现在如何处理只引用新做法，别混入已废弃的旧规则。若答案列出多个要素，引文要包含它们。
answer 用易懂的口语，在 60 字内说清关键变化、取舍或结论。每个事实都必须由这一段 quote 单独支持。
写清动作的具体对象，尤其是多个对象都可能遇到同一问题时。不要添加原文没有的否定、承诺、比较或推论。
无需与其他文件作比较。用户说“我”指材料体现的工作。
概括时紧扣标题和开头对用户痛点的描述。先找使用者现在可以怎么做，避免实现细节和附带的小修复。
功能类优先与标题直接相关的界面或用法，不能用底层存储实现代替。实测类优先具体选择及其理由。
评估类优先评估方法和覆盖场景。只报样本中看到的现象，不从少量个例推出总体可靠性。
“不能声称有提升”只表示证据不足，不能改成“没有提升”。结论和限制放不下时，保留原文的选择和直接理由。
回答尽量沿用关键词，句子不要用分号，禁止把测试次数当成效果。
不复述问题，不解释缺少其他文档，不以“主要提升”“材料显示”“这份文件”开头，不报路径、文件名或标签。
严禁把与当前问题无关的限制、接口清单、验证细节当成回答。"""
_DIRECT_PROMPT = """同事指着这份文件问你一个问题。先给正面答案，最多再补一个直接相关的理由或边界。
只输出 {"items":[{"quote":"一句连续原文","answer":"简洁的中文直接回答"}]}。没有依据返回 {"items":[]}。
先抄能回答问题的原文，再改写。quote 必须连续逐字复制 4 到 160 字，保留原文标点、数字、单位和代码符号。
第一条必须直接回答问题。问“选哪个”先答选中的那一个，不复述落选项或默认设置。问“为什么”只写理由，不重复问题里的否定句。
问“怎么做”先说方法。涉及比较时准确区分对象，不要交换两个选项的结果，不从样本推断总体。
只回答本轮问题所指的操作。不同操作的条件不能互换。用户问能否证明时，先说能否，再沿用原文中的原因。
问“如果发生了某种情况怎么办”时，直接说后果和下一步，不能只列事前检查。注意接口返回和提示语里的实际处理结果。
引用提示语时取完整的连续自然语言部分，包括结果和后续操作。结果和下一步都来自同一条提示时放在第一点答完。
一条只讲一件事，严格由对应 quote 支持，保留原文关键词、专名、数字写法、限定和否定语气。
不同位置的事实要分条，不补背景、无关限制或新结论。不要写文件名、编号、引用标记。"""
_META_ANSWER = re.compile(r"无法(?:判断|说明|确认|确定)|不足以|(?:材料|原文|资料|文件)(?:只|没|未)(?:涉及|提及|有|说|列)|其他文件")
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
    compact = re.sub(r"无法|不能够|不足以|没法", "不能", compact)
    return re.sub(r"(?:还没(?:有)?|仍没(?:有)?|仍未|尚未|暂未)(?:决定|确定)", "尚未决定", compact)


_LIMITED = re.compile(r"(?:不能|不可|不足以|无法|未能)(?:据此|直接|由此|就此|仅凭.{1,8})?(?:声称|推断|证明|说明|估计|判断|得出|确认|确定|宣称|断定)")


def supported_summary(answer: str, quote: str) -> bool:
    """Cheap fidelity checks, not proof of semantic entailment."""
    if not 2 <= len(answer) <= 200 or re.search(r"[\r\n<>]|https?://|\]\(", answer):
        return False
    answer, quote = _comparison_text(answer), _comparison_text(quote)
    if _LIMITED.search(quote) and not _LIMITED.search(answer):
        return False
    if not NEGATED.search(answer) and any(term not in quote for term in re.findall(
            r"更可靠|更准|更高效|更稳定|更安全|更快|大幅|明显提升|显著|大大|翻倍|提速|证明了|普遍|保证了", answer
    )):
        return False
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
    # A bare numeric choice may lack any two-character Chinese overlap
    # with a configured value (e.g. “是 7” vs “选择 LIMIT=7”). Require an
    # explicit decision, its exact first value and no negation/alternatives.
    number = re.fullmatch(r"(?:选择了?|选了?|是|选的是|选择的是)?\s*(\d+(?:\.\d+)?)\s*[。！]?", answer)
    if number and not (NEGATED.search(quote) or PROVISIONAL.search(quote)):
        choice = re.search(r"(?:选择了?|选定|选用|采用|定为|设为)\s*[`“”]?\s*"
                           r"(?:[A-Za-z_][A-Za-z_\d.]*\s*=\s*)?(\d+(?:\.\d+)?)"
                           r"(?=\s*(?:[`”，。；]|$))", quote)
        return bool(choice and number[1] == choice[1]
                    and not re.search(r"或|还是|不选|不采用|并非|[否未]决", quote))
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


_OVERVIEW_SECTION = re.compile(
    r"^#{1,4}[ \t]+(?:概览|摘要|概述|结论|核心变化|决议|主要变化|会议小结|执行摘要)[^\n]*\n"
    r"((?:(?!^#)[\s\S]){1,900})", re.M,
)


def _highlights(windows):
    """Use the author's summary first. Otherwise prioritize user-visible changes."""
    text = windows[0].text
    if not re.search(r"^# +", text, re.M):
        return ""
    section = _OVERVIEW_SECTION.search(text)
    if section and len(section[1].strip()) >= 25:
        return section[1].strip()[:450]
    for line in text.splitlines():
        if (re.search(r"支持|现在|可以|显示|展示|便于|避免|用户可", line) and 20 <= len(line) <= 250
                and not line.startswith(("#", "|", "```"))):
            return re.sub(r"^(?:[-*] +)?(?:`[^`]+`[、 ]*)+", "", line)
    return ""


_CONSEQUENCE = re.compile(r"怎么办|如何处理|怎么处理|会怎样|会怎么样|会发生什么|还能|能否|可以|怎么恢复|会被|如果|要是|万一")
_MESSAGE = re.compile(r'"(?:error|detail|message|msg)"\s*:\s*"([^"\n]{4,160})"', re.I)
_CHANGED = re.compile(r"(?:版本|文档|文件)(?:已经?|被(?:别人|同事|他人|人)?|发生|有|又)?(?:更新|变化|变[了更]|修改|改[了动]|不一致|不同)|新版")


def _outcomes(question, windows):
    """Surface relevant user-facing outcomes in API examples, without
    treating an unrelated error message as an answer or executing any JSON."""
    if not _CONSEQUENCE.search(question):
        return []
    terms = set(re.findall(r"(?=([\u3400-\u9fff]{2}))", question))
    result = []
    for window in windows:
        for msg in _MESSAGE.findall(window.text):
            if (_CHANGED.search(question) and _CHANGED.search(msg)) or any(t in msg for t in terms):
                result.append(msg)
                if len(result) == 2:
                    return result
    return result


def _matched_context(windows, terms):
    """Small, verbatim hints for a synonym. Verification still uses original windows."""
    if not terms:
        return []
    hints = []
    for segment in windows:
        for line in segment.text.splitlines():
            hits = [line.find(word) for word in terms if word in line]
            if hits:
                at = min(hits)
                excerpt = line[max(at - 90, 0):at+112]
                if excerpt not in hints:
                    hints.append(excerpt)
                if len(hints) == 3:
                    return hints
    return hints


_NEW_STATE = re.compile(r"[。！？]\s*(?=现在|如今|本次改为|改版后|调整后|变更后|现已)")


def directly_mentions(quote, terms):
    """Do not give an old problem statement priority over an actual rule."""
    current = _NEW_STATE.split(quote)[-1]
    return any(term in current for term in terms) and not re.match(
        r"^(?:旧版|旧流程|此前|以前|过去|原先)", current.lstrip()
    )


def _current_item(item, windows, selected):
    """An old, tentative rule and its replacement can appear in one quote.

    Only try a standalone, explicitly current sentence. Do not clip within a
    clause or carry information unique to the old rule into the new answer.
    The narrowed source must pass all quote and fact checks independently.
    """
    if not isinstance(item, dict) or not isinstance(item.get("quote"), str) or not isinstance(item.get("answer"), str):
        return []
    answer, original = item["answer"], item["quote"]
    parts = _NEW_STATE.split(original, maxsplit=1)
    if len(parts) < 2 or not PROVISIONAL.search(parts[0]) or not any(original in p.text for p in windows):
        return []
    old, current = parts
    if any(word in old and word not in current for word in re.findall(r"(?=([\u3400-\u9fff]{2}))", answer)):
        return []
    return checked_items({"items": [{"answer": answer, "quote": current}]}, windows, selected)


def _upload_items(raw, windows, selected, direct):
    # A correct supporting detail cannot take the place of a rejected
    # primary answer. A second attempt must pass the same evidence checks.
    values = raw.get("items")
    if not isinstance(values, list) or not values:
        return []
    primary = checked_items({"items": values[:1]}, windows, selected)
    if not primary and not selected:
        primary = _current_item(values[0], windows, selected)
    if not primary or (_META_ANSWER.search(primary[0]["answer"]) and not _LIMITED.search(primary[0]["quote"])):
        return []
    if direct:
        extras = checked_items({"items": values[1:3]}, windows, selected)
        primary.extend(item for item in extras if item["answer"] != primary[0]["answer"])
    return primary[:2]


_RESULT_PROMPT = """用一句中文转述材料中已经发生的结果和用户接下来要做的事。
保留原有专名、数字、限定及肯定或否定语气，不补充规则或原因。只输出 {"answer":"一句转述"}。"""


def _retry_payload(prompt, payload, raw, messages, hints):
    # If an operation was matched to a real response, a yes/no question can
    # bias the paraphrase towards a polarity the response doesn't contain.
    # Rephrase that exact message in isolation, then check it as usual.
    values = raw.get("items")
    if messages and isinstance(values, list) and values and isinstance(values[0], dict):
        quote = values[0].get("quote")
        if quote in messages:
            return _RESULT_PROMPT, {"材料": [quote]}
    if messages:
        instruction = ("如候选结果与用户的假设匹配，只返回一条。先在 quote 填写完整的那条提示语，"
                       "再只使用该提示里的信息简短说明结果和下一步，保留肯定或否定语气。"
                       "省略接口、代码和解释。没有匹配时返回空列表。")
    elif hints:
        instruction = ("再次核对相关原文。若有明确措施，仅用原句里的词写明该对象如何处理，"
                       "不要把以前的情况和当前规则合在同一条引文。没有对应证据时仍返回空列表。")
    else:
        instruction = ("上一版缺少直接支持第一条答案的原句。请只回答核心问题，用原文中的"
                       "关键词和数字，不要添加引文里没有的其他数值、比较、否定或结论。"
                       "如果回答选项，请写出实际选定的那一项。只引用直接有关的句子，"
                       "证据不足时保留“无法估计”“不能声称”等限定。")
    return prompt, {**payload, "校对": instruction}


def assist(document_id, version_id, *, intent, question="", selection="", occurrence=0,
           previous="", allow_remote=False, include_context=False, concise=False, broad=False, focus_terms=()):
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
    # A broad review needs coverage of the entire document. Ranking generic
    # terms such as “提升” can otherwise sample only the first few sections.
    sampling = "summary" if include_context and broad else intent
    windows, selected, scope = passages(text, sampling, question + " " + previous, selection, occurrence)
    payload = {"任务": _TASKS[intent], "问题": question, "选中文字": selected,
               "材料": [p.text for p in windows]}
    if concise or (include_context and broad):
        title = re.search(r"^# +(.{2,100})$", windows[0].text, re.M)
        if title:
            payload["文章主题（只用于判断重点）"] = title.group(1)
        if intent == "summary" or broad:
            if focus := _highlights(windows):
                payload["优先依据"] = focus
            payload["任务"] = ("如有优先依据，先从其中提取结论。紧扣主题概括这篇解决什么问题，用户可以做什么。"
                             "用户主要关心产品和操作上的变化。不要讲接口名、代码或数据库实现。"
                             "实测或评估类只说怎么验证、看到什么结果，后续再跨篇归纳。")
        else:
            payload["任务"] = ("严格只找用户问的那件事。如果只有其他话题、相似场景或背景，必须返回空列表。"
                             "如果问题没指明是哪类对象，写清这份材料具体处理的对象及做法。"
                             "只说遇到过该问题却没有写处理方式时，返回空列表。")
    messages = _outcomes(question, windows) if include_context and intent == "question" and not broad else []
    if messages:
        payload["候选结果（仅在条件和操作吻合时采用）"] = messages
        payload["任务"] = ("核对问题中的情形是否有对应结果。匹配时第一条 quote 逐字复制整条中文提示语，"
                         "第一条 answer 只说发生后的结果和用户下一步能做什么。"
                         "不补充状态码、操作前检查、其他项目或是谁操作的。条件不同就忽略此提示。")
    hints = _matched_context(windows, focus_terms) if include_context and intent == "question" else []
    if hints:
        payload["近义说法"] = list(focus_terms)
        payload["相关原文"] = hints
        payload["任务"] = ("这些词可以表达同一件事。问题未指定对象时，以这份资料里明确提到的对象为准，"
                         "把对象名称和对应的处理办法一起说清。若用户指定了对象，其他对象的规则不能套用。"
                         "只提及旧问题、没有对应措施的文件，返回空列表。")
    if include_context and intent == "summary" and not concise:
        payload["任务"] = ("用一到三点说明要解决的问题、采取的做法和有原文依据的结果或局限。"
                         "先讲使用者能感受到的变化。实测写明范围，避免清单式地罗列文件名、接口和数据格式。")
    if previous and intent == "question":
        payload["上次问题"] = previous
    validate({document_id: version_id})
    try:
        with inference_coordinator.interactive():
            direct = include_context and intent == "question" and not concise and not broad
            if concise or direct or (include_context and broad and intent == "question"):
                prompt = _DIRECT_PROMPT if direct else _NOTE_PROMPT
                raw = structured(prompt, payload, tokens=640, quick=True)
                items = _upload_items(raw, windows, selected, direct)
                if not items and (raw.get("items") or messages or hints or intent == "summary"):
                    validate({document_id: version_id})
                    retry, narrowed = _retry_payload(prompt, payload, raw, messages, hints)
                    raw = structured(retry, narrowed, tokens=640, quick=True)
                    if retry == _RESULT_PROMPT:
                        # The original literal is already known. Don't ask
                        # the model to copy it again or pick a different one.
                        raw = {"items": [{"quote": narrowed["材料"][0], "answer": raw.get("answer")}]}
                    items = _upload_items(raw, windows, selected, direct)
            else:
                raw = structured(_PROMPT, payload, tokens=1200, quick=include_context)
                items = checked_items(raw, windows, selected)
                if not items and include_context and intent == "summary":
                    validate({document_id: version_id})
                    if focus := _highlights(windows):
                        payload["优先依据"] = focus
                    raw = structured(_NOTE_PROMPT, payload, tokens=640, quick=True)
                    items = _upload_items(raw, windows, selected, False)
    except DocumentReadError:
        raise
    except Exception as exc:
        raise DocumentReadError(503, "暂时无法生成解读。可以继续阅读原文，或稍后重试。") from exc
    validate({document_id: version_id})
    if include_context:
        for item in items:
            start = item["offset"]
            item["context"] = text[max(0, start - 96):start + len(item["quote"]) + 96]
    return {"version_id": version_id, "scope": scope, "items": items,
            "status": "answered" if items else "insufficient"}
