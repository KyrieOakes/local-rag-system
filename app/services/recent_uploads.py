"""Resolve upload questions locally. Only immutable, active receipt versions may be read."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import partial

from app.services.upload_intent import (
    MAX_READ, broad_question, focus_terms, reading_question, relevant_subject, route as route,
)
from app.schemas.rag import SourceChunk
from app.services.document_reader import DocumentReadError, read_document
from app.services.upload_digest import Note, collect, synthesize
from app.services.upload_receipts import receipt
from app.services.workspace import reading
from app.services.workspace.library import digest

logger = logging.getLogger(__name__)
MAX_LIST = 12


@dataclass(frozen=True)
class Reply:
    text: str
    sources: list[SourceChunk]
    routing: str = "uploads"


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
            if re.match(r"^\s*(?:#|[-*]?\s*(?:日期|标签|时间戳|作者)(?:\s|[:：]))", line):
                continue
            sentence = re.split(r"(?<=[。！？])", line.strip().lstrip("#-*> ").strip(), maxsplit=1)[0]
            if 6 <= len(sentence) <= 240 and not re.match(r"^(?:https?://|[<|!\[`])", sentence):
                return message + f"先给你看一段原文。\n「{sentence}」", [_ref(batch, doc, sentence)]
    except (DocumentReadError, UnicodeError):
        pass
    return message + "可以打开原文查看。", [_ref(batch, doc)]


def _read(request, batch, doc, *, concise=False):
    if not reading.on_device() and not request.allow_remote:
        return Note(doc, *_excerpt(batch, doc, "尚未授权云端解读，这次只在本地读取。"))
    try:
        output = reading.assist(
            doc["document_id"], doc["version_id"], intent=request.task,
            question=reading_question(request) if request.task == "question" else "",
            allow_remote=request.allow_remote, include_context=True, concise=concise,
            broad=broad_question(request.question), focus_terms=focus_terms(request.question),
        )
    except DocumentReadError as exc:
        if exc.status == 503:
            return Note(doc, *_excerpt(batch, doc, "模型暂时不可用。"))
        if exc.status == 409 or exc.status == 404:
            return Note(doc, "原件已变化或无法读取，请重新上传后再试。", [_ref(batch, doc)])
        return Note(doc, str(exc), [_ref(batch, doc)])
    items = [item for item in output["items"]
             if relevant_subject(request.question, item["answer"], item["quote"], item.get("context", ""))]
    if not items:
        if request.task == "question":
            return Note(doc, "在这份文件里没有找到能核实的答案。", [_ref(batch, doc)],
                        empty=True, sampled=output["scope"] == "excerpts")
        return Note(doc, *_excerpt(batch, doc, "这次没能生成可核实的摘要。"))
    if concise:
        items = items[:1]
    sources = [_ref(batch, doc, item["quote"], item.get("context")) for item in items]
    lines = [item["answer"] for item in items]
    answer = lines[0] if len(lines) == 1 else "\n".join("• " + s for s in lines)
    return Note(doc, answer, sources, verified=True, sampled=output["scope"] == "excerpts")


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


def _count(data, docs):
    n = len(docs)
    text = (f"这次上传一共 {n} 份。" if data["submitted"] == n
            else f'这批共提交 {data["submitted"]} 份，目前有 {n} 份可用。')
    return Reply(text + _notice(data), [_ref(data["batch_id"], d) for d in docs[:MAX_LIST]], "upload_count")


def _prefer_direct(request, batch, notes):
    """When multiple files mention an issue, prefer current rules to background."""
    terms = focus_terms(request.question)
    if (not terms or request.task != "question" or broad_question(request.question)
            or re.search(r"旧版|旧流程|此前|以前|过去|原先", request.question)):
        return notes
    direct = {n.doc["position"] for n in notes if n.verified
              and any(reading.directly_mentions(ref.quote or "", terms) for ref in n.refs)}
    if not direct:
        return notes
    return [Note(n.doc, "", [_ref(batch, n.doc)], empty=True, sampled=n.sampled)
            if n.verified and n.doc["position"] not in direct else n for n in notes]


def _short_reply(request, batch, lead, notes):
    """Keep only supporting quotes readable, retaining receipt positions for follow-ups."""
    primary = [n for n in notes if n.verified and not n.validation]
    if request.style == "pick":
        cited = primary[:1]
        text = f'我会选第 {cited[0].doc["position"]} 份里的例子。' + cited[0].body
    elif lead:
        text, cited = lead, primary
    else:
        # If the model's bridge failed verification, use complete checked
        # statements. Never truncate the reason or a caveat mid-sentence.
        cited = []
        for note in primary[:3]:
            if cited and sum(len(n.body) for n in cited) + len(note.body) > 112:
                break
            cited.append(note)
        text = "，".join(n.body.rstrip("。") for n in cited) + "。"
        text = re.sub(r"。(?=.)", "，", text)
    if any(n.sampled for n in cited):
        text += "（依据原文节选）"
    refs = []
    for note in notes:
        if note in cited:
            refs.extend(note.refs)
        else:
            refs.append(_ref(batch, note.doc))
    return Reply(text, refs, "upload_question")


def _group(request, data, selected, progress, cancelled):
    batch = data["batch_id"]
    if request.after:
        selected = [d for d in selected if d["position"] > request.after]
    if not selected:
        return _count(data, data["documents"])
    page = selected[:MAX_READ]
    more = len(selected) - len(page)
    notes = collect(request, batch, page, partial(_read, concise=True), progress, cancelled)
    if not notes or (cancelled and cancelled.is_set()):
        return Reply("已停止解读。", [])
    if not _unchanged(data):
        return _changed()
    lead, notes = synthesize(request, _prefer_direct(request, batch, notes))
    verified = sum(n.verified for n in notes)
    if request.style and verified and not (more or request.after or _notice(data)):
        return _short_reply(request, batch, lead, notes)
    intro = []
    if request.after or more:
        intro.append(f'这批有 {len(data["documents"])} 份可用文件，本轮处理第 {page[0]["position"]} 到 {page[-1]["position"]} 份。')
    elif request.task == "summary":
        formats = {"md": "Markdown", "markdown": "Markdown", "pdf": "PDF", "docx": "Word", "txt": "纯文本"}
        kinds = {formats.get(d["source"].rsplit(".", 1)[-1].casefold(), "") for d in page}
        kind = kinds.pop() if len(kinds) == 1 else ""
        label = f" {kind} 文件" if kind else "文件"
        intro.append(f"你这次上传了 {len(page)} 份{label}。" if len(page) == len(data["documents"])
                     else f"这里是你选的 {len(page)} 份{label}。")
    if lead:
        intro.append(lead)
    elif request.task == "question" and not verified and all(n.empty for n in notes):
        intro.append(f"这 {len(page)} 份文件里没有找到能核实的答案。")
    paragraphs = ["".join(intro)] if intro else []
    refs, omitted = [], []
    checks_started = False
    for note in notes:
        if note.validation and not checks_started:
            paragraphs.append("验证与取舍")
            checks_started = True
        pos = note.doc["position"]
        if note.empty:
            omitted.append(str(pos))
        else:
            for ref in note.refs:
                if ref.evidence_id:
                    ref.claim_index = len(paragraphs)
            paragraphs.append(f"〔{pos}〕{note.body}")
        refs.extend(note.refs)
    if omitted and verified and broad_question(request.question):
        paragraphs.append("第 " + "、".join(omitted) + " 份里没有找到能核实这点的内容。")
    if any(n.sampled for n in notes):
        paragraphs.append("较长的文件依据多处原文节选作答。")
    if note := _notice(data):
        paragraphs.append(note)
    if more:
        paragraphs.append(f"还有 {more} 份，回复“继续”可以接着看。")
        for ref in refs:
            ref.upload_has_more = True
    # Include filenames for the plain API, history and clipboard. In the UI
    # these lines become compact links to the originals, in upload order.
    if request.task == "summary":
        paragraphs.append("本次文件\n" + "\n".join(f'{d["position"]}. {d["source"]}' for d in page))
    return Reply("\n\n".join(paragraphs), refs,
                 "upload_summary" if request.task == "summary" else "upload_question")


def _unchanged(data):
    current = receipt(data["batch_id"])
    return current and current["documents"] == data["documents"]


def _changed():
    return Reply("解读期间这批文件有变化。请再问一次，我会重新核对版本。", [])


def _answer(request, progress, cancelled):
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
    if request.task == "clarify":
        return _listing(data, docs, "你想接着问这批资料吗？可以说“概括这批”或指定下面的编号。")
    if request.task == "count":
        return _count(data, docs)
    selected = _select(request, docs)
    if not selected:
        return _listing(data, docs, "没能确认指定的文件，请按下面的编号再选一次。")
    if request.task == "list":
        return _listing(data, selected)
    if len(selected) > 1 or request.after:
        reply = _group(request, data, selected, progress, cancelled)
    else:
        doc = selected[0]
        note = _read(request, data["batch_id"], doc, concise=bool(request.style))
        title = f'《{doc["source"]}》'
        heading = (f"你这次上传的是{title}。" if len(docs) == 1 and not request.positions
                   and request.task == "summary" else title)
        text = note.body if request.task == "question" and note.verified else heading + "\n" + note.body
        if note.sampled:
            text += "\n（文档较长，本次依据多处原文节选。）"
        if status := _notice(data):
            text += "\n" + status
        reply = Reply(text, note.refs, "upload_summary" if request.task == "summary" else "upload_question")
    return reply if _unchanged(data) else _changed()


def answer(request, *, progress=None, cancelled=None):
    try:
        return _answer(request, progress, cancelled)
    except Exception:
        logger.exception("Could not resolve upload receipts")
        return Reply("这次没能读取上传记录。请刷新「我的文档」核对，或稍后重试。", [])
