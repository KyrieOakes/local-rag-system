"""Execute a version-locked reading task. Answer paragraphs and evidence stay separate."""
from __future__ import annotations

from dataclasses import dataclass
import re

from app.rag.feedback import verify_versions
from app.schemas.rag import SourceChunk
from app.services import document_intent, field_extraction
from app.services.document_reader import DocumentReadError, read_document
from app.services.recent_uploads import Reply
from app.services.workspace import reading
from app.services.workspace.library import digest


@dataclass(frozen=True)
class DocumentReply(Reply):
    partial: bool = False


def _ref(doc, index=None, quote=None, context="", page=None):
    return SourceChunk(
        document_id=doc.document_id, version_id=doc.version_id, source=doc.source,
        content=context or quote or "", quote=quote, page=page, claim_index=index,
        evidence_id=digest(doc.document_id, doc.version_id, str(index), str(page), quote) if quote else None,
    )


def _form(request, doc, cancelled):
    plan = request.transition.document_plan
    raw, _, _, _ = read_document(doc.document_id, as_text=True, expected_version=doc.version_id,
                                 keep_empty_pages=True)
    text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    result = field_extraction.extract(text, kind=plan.kind, question=plan.last_question, detail=plan.detail,
                                      allow_remote=request.allow_remote, cancelled=cancelled)
    if not result.sections:
        return DocumentReply(result.notice or "没有可核对的字段，请查看原件。", [_ref(doc)], "upload_form_empty")

    # Each section is one independently copyable paragraph. Bind each source
    # to an exact page-local span. Never attribute a value to a different page.
    pages = {}
    if doc.source.lower().endswith(".pdf"):
        markers = list(re.finditer(r"(?m)^第 ([1-9]\d{0,5}) 页$", text))
        for i, marker in enumerate(markers):
            stop = markers[i + 1].start() if i + 1 < len(markers) else len(text)
            pages[int(marker[1])] = text[marker.end():stop]
    paragraphs = [""]
    refs, missed = [], False
    for section in result.sections:
        page = section.page if pages else None
        body = pages.get(page, "") if page is not None else text
        if not section.quotes or any(not q or q not in body for q in section.quotes):
            missed = True
            continue
        index = len(paragraphs)
        paragraphs.append(section.heading + "\n" + section.body)
        for quote in section.quotes:
            offset = body.index(quote)
            context = body[max(0, offset - 60):offset + len(quote) + 60]
            refs.append(_ref(doc, index, quote, context, page - 1 if page else None))
    if not refs:
        return DocumentReply("没能把整理结果对应到原文，请打开原件核对。", [_ref(doc)], "upload_form_empty")
    headings = list(dict.fromkeys(re.sub(r"（\d+）$", "", p.partition("\n")[0]) for p in paragraphs[1:]))
    labels = (line.split("：", 1)[0] for part in paragraphs[1:] for line in part.splitlines()[1:] if "：" in line)
    plan.columns = list(dict.fromkeys([*plan.columns, *(s for s in labels if 2 <= len(s) <= 16)]))[:128]
    plan.last_group = headings[0] if len(headings) == 1 and len(headings[0]) <= 32 else ""
    plan.last_answer_digest = ""
    if len(headings) == 1:
        intro = f"这是《{doc.source}》里能核对到的{headings[0]}。"
    else:
        intro = f"《{doc.source}》里有 {len(headings)} 类信息可以核对。"
        if plan.objective == "application":
            intro += "填表时可以逐项复制。"
    paragraphs[0] = intro + result.notice
    if missed:
        paragraphs[0] += "有些内容无法核对，已略过。"
    partial = missed or not result.complete
    route = "upload_form_partial" if partial else "upload_form_fields"
    return DocumentReply("\n\n".join(paragraphs), refs, route, verified=True, partial=partial)


def _entry_windows(text, choice):
    """Pin each quote to the corresponding page without sending adjacent entries."""
    markers = list(re.finditer(r"(?m)^第 ([1-9]\d{0,5}) 页$", text))
    pages = {int(m[1]): (m.end(), markers[i+1].start() if i+1 < len(markers) else len(text))
             for i, m in enumerate(markers)}
    result = []
    for quotes in field_extraction.experience_quote_groups(text, choice):
        passages = _assemble_entry(text, pages, quotes)
        if not passages:
            return []
        result.extend(passages)
    return result


def _assemble_entry(text, pages, quotes):
    result = []
    for quote, page in quotes:
        start, end = pages.get(page, (0, len(text)))
        boundary = result[-1].offset + len(result[-1].text) if result else 0
        offset = text.find(quote, max(boundary, start), end)
        if offset < 0 or page and page not in pages:
            return []
        if result:
            previous = result[-1]
            # A title and its duty can support one sentence. Only join
            # physically adjacent lines. Never fill a gap with other fields.
            if (boundary <= offset and not text[boundary:offset].strip()
                    and offset + len(quote) - previous.offset <= 160):
                result[-1] = reading.Passage(previous.offset, text[previous.offset:offset + len(quote)])
                continue
        result.append(reading.Passage(offset, quote))
    return result


def _answer_signature(doc, refs, parts, entry):
    """Compare only verified facts, with no second copy of the previous answer."""
    answer = re.sub(r"[\s，。！？、]", "", "".join(parts))
    if entry:
        # A model can pad a two-field entry by saying the same thing twice.
        # Collapse that variation only when *every* quoted value is present.
        lines = [line.strip() for ref in refs for line in ref.quote.splitlines() if line.strip()]
        values = [re.fullmatch(r"[^：:]{1,12}[：:]\s*(.+)", line) for line in lines]
        if values and all(v and v[1] in "".join(parts) for v in values):
            answer = "all-values"
    return digest(doc.document_id, doc.version_id, answer, *(ref.evidence_id for ref in refs))


def _answer(request, doc):
    plan = request.transition.document_plan
    entry = document_intent.reading_scope(plan)
    if plan.kind == "resume":
        plan.last_group = entry[0] if entry else ""
    if not reading.on_device() and not request.allow_remote:
        message = "文件已经找到。这类问题需要模型解读，本轮没有把资料发到云端。"
        if not plan.local_only:
            message += "可以切到本地模型，或勾选本轮允许云端解读后再提问。"
        return DocumentReply(message, [_ref(doc)], "upload_form_empty")
    output = reading.assist(
        doc.document_id, doc.version_id, intent=plan.operation, question=plan.last_question,
        previous=plan.last_group or ("按校招填表需要整理这份资料"
                                     if plan.kind == "resume" and plan.objective == "application" else ""),
        allow_remote=request.allow_remote, include_context=True,
        restrict=(lambda text: _entry_windows(text, entry)) if entry else None,
    )
    refs, parts, index = [], [], 0
    for item in output["items"]:
        refs.append(_ref(doc, index, item["quote"], item.get("context", ""), item.get("page")))
        parts.append(item["answer"])
        index += 1 + item["answer"].count("\n\n")
    if not parts:
        return DocumentReply("在选定的这份资料里没找到能核实的答案。", [_ref(doc)], "upload_form_empty")
    partial = output["scope"] == "excerpts" or any(i.get("excerpt") for i in output["items"])
    signature = _answer_signature(doc, refs, parts, entry)
    if plan.last_question.endswith(" 请详细展开。") and plan.last_answer_digest == signature:
        # Expanding a sparse entry must not invent achievements, or present
        # the same sentence as new information. Keep the original evidence.
        if entry and "面试" in plan.last_question:
            prompt = ("这段经历里，我没找到更多能核实的细节。面试时可以用一个具体例子把它讲清楚。"
                      "你还记得当时是怎么做的，又是怎么检查结果的吗？")
        else:
            prompt = "再核对了一遍，这次找到的依据和刚才相同。你想进一步了解哪一部分？"
        for ref in refs:
            ref.claim_index = 0
        return DocumentReply(prompt, refs, "upload_form_answer", partial=True)
    plan.last_answer_digest = signature
    if output["scope"] == "excerpts":
        parts.append("这份资料较长，本次只核对了相关片段。")
    return DocumentReply("\n\n".join(parts), refs, "upload_form_answer", True, partial)


def respond(request, *, cancelled=None):
    task = request.transition
    if task.pending:
        return DocumentReply(task.pending.question, [], "upload_form_clarify")
    if request.task in ("end_selection", "no_match"):
        return DocumentReply(request.explanation, [], "upload_form_end")
    doc, = task.document_plan.documents
    verify_versions(task.collection, [doc])
    try:
        if request.task == "locate":
            return DocumentReply(f"找到了《{doc.source}》。可以接着告诉我想提取哪些信息。",
                                 [_ref(doc)], "upload_form_locate", True)
        if request.task == "extract":
            reply = _form(request, doc, cancelled)
        else:
            reply = _answer(request, doc)
    except UnicodeDecodeError:
        reply = DocumentReply("无法读取这份文件的编码，请改用 UTF-8 文本。", [_ref(doc)], "upload_form_empty")
    except DocumentReadError as exc:
        message = str(exc)
        if exc.status == 422 and doc.source.lower().endswith(".pdf"):
            message = "这份 PDF 没有可提取的文字。请上传带文字层的版本，或先做文字识别。"
        reply = DocumentReply(message, [_ref(doc)], "upload_form_empty")
    verify_versions(task.collection, [doc])
    return reply
