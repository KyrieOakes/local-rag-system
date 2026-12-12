"""Resolve upload questions locally. Only immutable, active receipt versions may be read."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from app.rag.conversation_store import get_conversation_store
from app.schemas.rag import SourceChunk
from app.services.document_reader import DocumentReadError, read_document
from app.services.upload_receipts import receipt
from app.services.workspace import reading
from app.services.workspace.library import digest

logger = logging.getLogger(__name__)
MAX_READ = 4
MAX_LIST = 12
_RECENT = re.compile(r"刚才|刚刚|方才|刚|这次|最近|最新|上一次|上次|最后一次|最后一[份个]|新近|新上传|新导入|才传|才上传")
_UPLOAD = re.compile(r"上传|导入|传给(?:你|系统)|(?:刚|刚才|刚刚|才|最近|上次|这次)(?:我)?传|传了(?:什|啥|哪)|发给你")
_LIST = re.compile(r"什[么麼]|啥|哪个|哪份|哪些|哪几|几[个份篇]|多少|文件名|名字|叫什么|找出|列出|列表|清单|传了没|传成功|收到了吗")
_SUMMARY = re.compile(r"总结|概括|提炼|归纳|梳理|介绍|摘要|概述|简述|概览|主要内容|什么内容|啥内容|大意|要点|重点|讲讲|说说|解读|分析一下|读一下|"
                      r"(?:讲|写|提到|说|谈|聊|记录)(?:的|了|的是|了些|的是些)?(?:什么|啥|哪些|哪方面)|内容是(?:什么|啥)")
_DETAIL = re.compile(r"谁|负责|金额|时间|何时|几[月号点]|日期|什么时候|多久|截止|结论|决策|待办|风险|进度|为什么|如何|怎么|是否|有没有|哪天|哪位|安排|哪一[天项]|(?:里|中|里面).{0,25}[吗呢]")
_HELP = re.compile(r"怎么(?:样)?(?:才能|可以|批量)?上传|如何上传|支持.{0,6}上传|上传(?:功能|接口|格式|大小限制|教程|速度|步骤)|上传.{0,8}(?:失败|出错|报错|不了)|"
                   r"上传到(?:哪|哪里|云|服务器)|无法上传|不能上传|(?:昨天|前天|上周|上个月)(?:我)?(?:上传|导入|传给)|(?:我)?刚才(?:问|说|提问)|什么是上传|怎么用上传|别上传|不要上传|不想上传|没上传")
_NEGATIVE = re.compile(r"(?:不需要|先别|无需|不必|不用|不要|别)(?:帮我|你|再)?(?:总结|概括|解读|摘要|分析|回答|读)")
_ORDINAL = re.compile(r"第([零〇一二两三四五六七八九十\d]{1,7})(?![零〇一二两三四五六七八九十\d章节季度页行年月周天])(?:[个份篇条本文档件]*[到至~～\-]第?([零〇一二两三四五六七八九十\d]{1,7}))?[份个篇本]?")
_POLITE = re.compile(r"^(?:(?:好(?:的|啊|吧)?|可以|那就|那(?![份批篇本些个])|就|你|我|请|再|麻烦|一下|帮我|给我|顺便|能不能|能|把|先|也|简单|接着|这次|对了|嗯|哎|能否|可不可以|可以帮忙|帮忙|继续|详细|请问|能帮我|只|具体|一起|分别|都|全部|想|看看|看下))*")
_FOLLOW = re.compile(r"(?:这|那|它|文中|文件|文档|里面|其中|上面|刚才|刚刚|内容|作者|前面|刚传|刚刚传|上一份|刚上传|原文|第|主要|讲了|写了|负责人|谁|总结|概括|梳理|按顺序|摘要|提炼|归纳|讲讲|说说|解读|读一下|最后一份)")
_STANDALONE_SUMMARY = re.compile(r"(?:总结|概括|提炼|归纳|梳理|介绍|摘要|概述|简述|讲讲|说说|解读)(?:一下|下|一遍|给我|看|它们?|这批|那批|这些|[这那][份个]|的|内容|文档|文件|资料|重点|要点|吧|啊|呗|行吗|吗|呢|好不好|可以吗)*$")


@dataclass(frozen=True)
class Request:
    task: str
    question: str
    batch: str | None = None
    positions: tuple[int, ...] = ()
    allow_remote: bool = False


@dataclass(frozen=True)
class Reply:
    text: str
    sources: list[SourceChunk]
    routing: str = "uploads"


def _number(token):
    if token.isdecimal():
        return int(token)
    chars = "零一二三四五六七八九"
    token = token.replace("两", "二").replace("〇", "零")
    if "十" in token:
        left, right = token.split("十", 1)
        return (chars.find(left) if left else 1) * 10 + chars.find(right)
    return chars.find(token)


def _positions(text):
    selected = []
    for first, end in _ORDINAL.findall(text):
        start = _number(first)
        last = _number(end) if end else start
        if not 1 <= start <= last < start + MAX_READ:
            return (-1,)
        selected.extend(range(start, last + 1))
    return tuple(dict.fromkeys(selected))


def route(question, cid, *, batch_id=None, allow_remote=False):
    """A new upload reference wins. A pronoun needs a server-backed conversation anchor."""
    if len(question) > 600:
        return None
    text = re.sub(r"[\s，,。！？!?；;：:「」“”《》]", "", question).casefold()
    if not text or _HELP.search(text):
        return None
    summary = bool(_SUMMARY.search(text))
    positions = _positions(text)
    file_query = bool(_LIST.search(text))
    explicit = bool(_UPLOAD.search(text) and (
        _RECENT.search(text) or re.search(r"我(?:的|曾经)?(?:上传|导入|传给你|发给你)|(?:上传|导入|传)了|本次上传|这批上传", text)
        or (summary and re.search(r"(?:上传|导入)的(?:文件|资料|文档)", text))
    ))
    short = _POLITE.sub("", text, count=1)
    follow = bool(len(text) <= 100 and (_FOLLOW.match(short) or positions))
    detail = bool(_DETAIL.search(text))
    if not explicit:
        if not follow or not (summary or positions or detail or file_query or "最后一份" in text):
            return None
        if not positions and not _STANDALONE_SUMMARY.fullmatch(short) and not re.match(
                r"[这那](?:份|批|篇|本|些|个(?:文件|文档|资料))|它|文中|文件|文档|里面|其中|上面|刚才|刚刚|内容|原文|上一份|最后一份|主要|负责人|谁负责|作者|讲了|写了", short):
            return None
        if not batch_id:
            try:
                routing, prior = get_conversation_store().latest_reply(cid)
            except Exception:
                logger.exception("Cannot read previous upload context")
                return None
            if routing not in {"uploads", "upload_summary", "upload_question"}:
                return None
            batches = {s.get("upload_batch_id") for s in prior if s.get("upload_batch_id")}
            if len(batches) != 1:
                return Request("missing", question)
            batch_id = batches.pop()
            prior_positions = {s["upload_position"] for s in prior if s.get("upload_position")}
            if (not positions and len(prior_positions) == 1
                    and not re.search(r"这批|所有|全部|最后一份|其他|其余|另一份", text)):
                positions = tuple(prior_positions)
    if not positions and re.search(r"另一份|其他文件|其余文件", text):
        positions = (-1,)  # Clarify instead of silently reading the previously selected file.
    if "最后一份" in text and not positions:
        positions = (-2,)
    task = "list"
    if not _NEGATIVE.search(text):
        if summary:
            task = "summary"
        elif detail and not re.search(r"上传(?:了)?(?:什么|啥|哪些)|文件名|叫什么名字", text):
            task = "question"
        elif positions and not file_query:
            task = "summary"
    if re.search(r"别发.{0,4}云|不要.{0,4}云|只在本地|仅本地|不传.{0,3}云", text):
        allow_remote = False
    return Request(task, question, batch_id, positions, allow_remote)


def _ref(batch, doc, quote="", content=""):
    return SourceChunk(
        document_id=doc["document_id"], version_id=doc["version_id"], source=doc["source"],
        upload_batch_id=batch, upload_position=doc["position"], upload_unchanged=doc["unchanged"],
        content=content or quote, quote=quote or None,
        evidence_id=digest(doc["document_id"], doc["version_id"], quote) if quote else None,
    )


def _notice(data):
    notes = []
    if data["legacy"]:
        notes.append("这是升级前最近登记的上传文件" if data["submitted"] == 1
                     else "这些文件在升级前同一秒登记，无法确定是否同批上传")
    for key, label in (("failed", "未上传成功"), ("pending", "尚未收到结果"), ("unavailable", "已被更新或移除")):
        if data[key]:
            notes.append(f'{data[key]} 份{label}')
    return ("（" + "，".join(notes) + "）") if notes else ""


def _listing(data, docs, intro=""):
    lines = [intro] if intro else []
    shown = docs[:MAX_LIST]
    if len(docs) == 1:
        suffix = "，内容和已有版本相同，已直接复用" if docs[0]["unchanged"] else ""
        lines.append(f'这次上传的是《{docs[0]["source"]}》{suffix}。')
    elif docs:
        lines.append(f"这批上传中有 {len(docs)} 份可用文档。")
        lines.extend(f'{d["position"]}. {d["source"]}' + ("（已复用）" if d["unchanged"] else "") for d in shown)
        if len(shown) < len(docs):
            lines.append(f"这里只列出前 {MAX_LIST} 份，其余文件可在「我的文档」中查看。")
    if note := _notice(data):
        lines.append(note)
    return Reply("\n".join(lines), [_ref(data["batch_id"], d) for d in shown])


def _excerpt(batch, doc, message):
    """Give a labelled, literal preview during outages. No unverified model output."""
    try:
        data, *_ = read_document(doc["document_id"], as_text=True, expected_version=doc["version_id"])
        text = data.decode("utf-8-sig").replace("\r\n", "\n")
        for line in text.splitlines():
            sentence = re.split(r"(?<=[。！？])", line.strip().lstrip("#-*> ").strip(), maxsplit=1)[0]
            if 6 <= len(sentence) <= 240 and not re.match(r"^(?:https?://|[<|!\[`])", sentence):
                return message + f"先给你看一段原文。\n「{sentence}」", [_ref(batch, doc, sentence)]
    except (DocumentReadError, UnicodeError):
        pass
    return message + "可以打开原文查看。", [_ref(batch, doc)]


def _read(request, batch, doc):
    if not reading.on_device() and not request.allow_remote:
        return _excerpt(batch, doc, "尚未授权云端解读，这次只在本地读取。")
    try:
        output = reading.assist(
            doc["document_id"], doc["version_id"], intent=request.task,
            question=request.question if request.task == "question" else "",
            allow_remote=request.allow_remote, include_context=True,
        )
    except DocumentReadError as exc:
        if exc.status == 503:
            return _excerpt(batch, doc, "模型暂时不可用。")
        if exc.status == 409 or exc.status == 404:
            return "原件已变化或无法读取，请重新上传后再试。", [_ref(batch, doc)]
        return str(exc), [_ref(batch, doc)]
    items = output["items"]
    if not items:
        if request.task == "question":
            return "在这份文件里没有找到能核实的答案。", [_ref(batch, doc)]
        return _excerpt(batch, doc, "这次没能生成可核实的摘要。")
    sources = [_ref(batch, doc, item["quote"], item.get("context")) for item in items]
    lines = [item["answer"] for item in items]
    answer = lines[0] if len(lines) == 1 else "\n".join("• " + s for s in lines)
    if output["scope"] == "excerpts":
        answer += "\n（文档较长，本次依据多处原文节选。）"
    return answer, sources


def _select(request, docs):
    if request.positions == (-2,):
        return docs[-1:]
    if request.positions:
        index = {d["position"]: d for d in docs}
        if any(i not in index for i in request.positions):
            return []
        return [index[i] for i in request.positions]
    text = request.question.casefold()
    quoted = re.findall(r"[《「“]([^》」”]+?\.(?:md|markdown|pdf|docx|txt))[》」”]", text)
    if quoted:
        choices = []
        for label in quoted:
            matches = [d for d in docs if d["source"].casefold() == label] if "/" in label else [
                d for d in docs if d["source"].split("/")[-1].casefold() == label
            ]
            if len(matches) != 1:
                return []
            if matches[0] not in choices:
                choices.append(matches[0])
        return choices
    paths = [d for d in docs if "/" in d["source"] and d["source"].casefold() in text]
    if paths:
        return paths
    matches = [d for d in docs if d["source"].split("/")[-1].casefold() in text]
    if matches:
        return matches if len(matches) == 1 else []
    if re.search(r"\.(?:md|markdown|pdf|docx|txt)(?![a-z0-9])", text):
        return []
    return docs


def _answer(request):
    if request.task == "missing":
        return Reply("上一轮没有定位到可用的上传文件。请确认上传成功后再试。", [])
    data = receipt(request.batch)
    if not data:
        if request.batch:
            return Reply("找不到这批上传记录了。请在「我的文档」中核对，或重新上传。", [])
        return Reply("当前知识库还没有上传记录。点「上传文档」选择文件，等上传完成后我就能帮你总结。", [])
    docs = data["documents"]
    if not docs:
        return Reply("这批上传中暂时没有可读取的文件。" + _notice(data) + "请在「我的文档」中核对或重新上传。", [])
    selected = _select(request, docs)
    if not selected:
        return _listing(data, docs, "没能确认指定的文件，请按下面的编号再选一次。")
    if request.task == "list":
        return _listing(data, selected)
    if len(selected) > MAX_READ:
        return _listing(data, selected, f"一次最多能解读 {MAX_READ} 份。你可以说“总结第 2 份”或“总结第 1 到 4 份”。")
    if len(selected) > 1 and request.task == "question":
        return _listing(data, selected, "你想问哪份文件？可以带上编号，比如“第 2 份里谁负责？”")
    answers, sources = [], []
    for doc in selected:
        body, refs = _read(request, data["batch_id"], doc)
        title = f'《{doc["source"]}》'
        if len(selected) == 1:
            heading = f"你这次上传的是{title}。" if not request.positions else f"{title}"
        else:
            heading = f'{doc["position"]}. {title}'
        answers.append(heading + "\n" + body)
        sources.extend(refs)
    # Never emit an answer for a version removed or changed while generating.
    current = receipt(data["batch_id"])
    if not current or current["documents"] != docs:
        return Reply("解读期间这批文件有变化。请再问一次，我会重新核对版本。", [])
    text = "\n\n".join(answers)
    if note := _notice(data):
        text += "\n" + note
    return Reply(text, sources, "upload_summary" if request.task == "summary" else "upload_question")


def answer(request):
    try:
        return _answer(request)
    except Exception:
        logger.exception("Could not resolve upload receipts")
        return Reply("这次没能读取上传记录。请刷新「我的文档」核对，或稍后重试。", [])
