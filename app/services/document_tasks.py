"""One turn planner for the synchronous and streaming chat endpoints.

An upload is a clue to the source, not necessarily a request to list files.
Keep the purpose, depth and immutable selection independent of model routing.
Existing batch, meeting and project resolvers remain specialized tools.
"""
from __future__ import annotations

import re
from uuid import uuid4

from app.core.config import settings
from app.rag.clarification_store import StaleChoice
from app.rag.conversation_store import get_conversation_store
from app.rag.feedback import verify_versions
from app.schemas.clarification import (
    DocumentClarification, DocumentOption, DocumentPlan, DocumentRef, RecoveryQuery, RecoveryTask,
)
from app.services import document_intent as intent, document_recall, recent_uploads, upload_intent as commands
from app.services.document_catalog import candidates
from app.services.upload_intent import Request
from app.services.workspace import reading


def _new(plan, question):
    return RecoveryTask(
        session_id=uuid4().hex, revision=1, collection=settings.qdrant_collection, document_plan=plan,
        query=RecoveryQuery(original_query=question, target=plan.topic or "文档", known_clues=[],
                            uncertain_clues=[], exclusions=[]),
    )


def _next(task, plan):
    return task.model_copy(update=dict(revision=task.revision + 1, document_plan=plan,
                                       pending=None, status="SEARCHING"))


def _end(task, reason, *, cancelled=False):
    task.status = "CANCELLED" if cancelled else "INSUFFICIENT"
    task.document_plan = task.document_plan.model_copy(update={"documents": []})
    return Request("end_selection" if cancelled else "no_match", task.query.original_query,
                   transition=task, explanation=reason)


def _ask(task, reason=""):
    plan = task.document_plan
    if task.clarification_count >= 2:
        return _end(task, "还不能确定是哪份文件，我先不合并内容。可以用完整文件名重新找。")
    docs = plan.documents
    task.clarification_count += 1
    task.status = "WAITING_FOR_USER"
    label = plan.topic or "文件"
    if len(docs) == 1:
        question = reason or "找到一份可能相关的资料。你指的是这份吗？"
    else:
        kind = label if label in ("简历", "合同", "发票", "报名表") else "资料"
        purpose = "你想用哪一份填表？" if plan.objective == "application" else "你要查哪一份？"
        question = reason or f"我找到了 {len(docs)} 份可能相关的{kind}。{purpose}"
    task.pending = DocumentClarification(
        session_id=task.session_id, revision=task.revision, question=question, local_only=plan.local_only,
        private_read=True, options=[
            DocumentOption(option_id=str(i), label=doc.source, source=doc.source, position=i)
            for i, doc in enumerate(docs, 1)
        ],
    )
    return Request("clarify_documents", task.query.original_query, transition=task, explanation=question)


def _read(task, allow_remote):
    plan = task.document_plan
    if len(plan.documents) != 1:
        raise StaleChoice()
    verify_versions(task.collection, plan.documents)
    task.status = "COMPLETED"
    goal = {"extract": "按字段整理并核对原文", "question": "在选定原件内回答问题",
            "summary": "按要求概括原文", "locate": "已核对文件版本"}[plan.operation]
    return Request(plan.operation, plan.last_question, allow_remote=bool(allow_remote and not plan.local_only),
                   transition=task, explanation=f"《{plan.documents[0].source}》 · {goal}")


_ORDINAL_DETAIL = re.compile(
    r"((?:我选|选|就是|就选|是|看|先看)?第[零一二三四五六七八九十两\d]{1,3}[个份篇本条项])"
    r"(?:的|里(?:面)?)?((?:只|帮我|提取|整理|列出|把|给我|我想看|我只要|详细|具体|总结|概括|分析).+)$"
)


def _choose(previous, question, feedback, allow_remote):
    """Only a positive reference to one offered option can authorize a read."""
    text = commands._compact(question)
    plan = previous.document_plan
    pending = previous.pending
    if not feedback and (commands._NEW_TOPIC.search(text) or intent.recent_only(text)
                         or re.search(r"重新找|重选|换一份|我刚上传|我刚才上传", text)):
        return None
    if feedback and (previous.session_id, previous.revision) != (feedback.session_id, feedback.revision):
        raise StaleChoice()
    choice = feedback.option_id if feedback else ""
    plan = plan.model_copy(update={"local_only": plan.local_only or intent.local_only(text)})
    task = _next(previous, plan)
    if choice in {"none", "cancel"} or (not feedback and (intent._END.fullmatch(text) or text == "都不要")):
        return _end(task, "已停止查找，没有合并或读取候选文件的详细信息。", cancelled=True)
    if choice and choice not in {o.option_id for o in pending.options}:
        raise StaleChoice()
    clean = commands._LOCAL_ONLY.sub("", text)
    if not choice:
        exact = [o for o in pending.options if clean == commands._compact(o.label)]
        if len(exact) == 1:
            choice = exact[0].option_id
        elif len(plan.documents) == 1 and re.fullmatch(
            r"(?:是的?|对的?|没错|确认|(?:是的?|对的?|没错|确认|嗯)?(?:就是|就选|选|用|是)?(?:这[个份]|它))(?:吧|了)?",
            clean,
        ):
            choice = "1"
        elif ordinal := document_recall._ORDINAL_REPLY.fullmatch(clean):
            choice = str(commands._number(ordinal[1]))
        elif (commands._BYPASS.search(text) or intent._SWITCH.search(text) or intent._OTHER_FILE.search(text)
              or intent.changes_document(question, plan)):
            return None
        elif detail := _ORDINAL_DETAIL.fullmatch(clean):
            if not commands._ORDINAL.search(detail[2]):
                ordinal = document_recall._ORDINAL_REPLY.fullmatch(detail[1])
                updated = intent.continue_plan(detail[2], plan, allow_remote=False)
                if ordinal and updated:
                    choice = str(commands._number(ordinal[1]))
                    task.document_plan = plan = updated
    verify_versions(task.collection, plan.documents)
    if choice and 1 <= int(choice) <= len(plan.documents):
        plan.documents = [plan.documents[int(choice) - 1]]
        return _read(task, allow_remote)
    if not choice:
        # Positions belong to the current card, never to an older batch.
        # Include folders when two files share the same basename.
        docs = [dict(position=i, source=d.source.replace("/", " ")) for i, d in enumerate(plan.documents, 1)]
        narrowed, hits, definite = document_recall._hint(clean, docs)
        if not narrowed:
            return _end(task, "已排除这些文件。可以补充其他文件名再找。")
        if hits or len(narrowed) < len(docs):
            plan.documents = [plan.documents[row["position"] - 1] for row in narrowed]
            if definite and len(narrowed) == 1:
                return _read(task, allow_remote)
        elif not (document_recall._TENTATIVE.search(text) or document_recall._ALL_REPLY.fullmatch(text)
                  or document_recall._EXCLUSION.fullmatch(text)
                  or re.search(r"不记得|不知道|哪份|那[份个]|就是|我选|全部|简历|信息|填表|都要", text)):
            return None
    prompt = "你指的是这份吗？确认后我再整理。" if len(plan.documents) == 1 else "这些资料需要分开核对。先选哪一份？"
    return _ask(task, prompt)


def _prior_scope(store, cid, question):
    """Bridge a saved upload result, including pre-upgrade transcripts, by version only."""
    text = commands._compact(question)
    repeat = intent._AGAIN.fullmatch(text)
    if not (repeat or intent._ALL_AGAIN.fullmatch(text) or intent._FORM.search(text)
            or intent._FIELDS.search(text) or intent._SECTION.search(text)):
        return None, None
    turns = store.recent_exchanges(cid)
    if not turns or turns[0][1] not in commands._ROUTES:
        return None, None
    unique = {}
    for source in turns[0][2]:
        if not all(source.get(k) for k in ("document_id", "version_id", "source", "upload_batch_id")):
            return None, None
        doc = DocumentRef.model_validate(source)
        unique[doc.document_id] = doc
    if len(unique) != 1:
        return None, None
    old = turns[0][0]
    for prompt, route, refs in turns:
        if route not in commands._ROUTES or not any(
            (r.get("document_id"), r.get("version_id")) == (d.document_id, d.version_id)
            for r in refs for d in unique.values()
        ):
            break
        if intent._RESUME.search(prompt) or intent._APPLICATION.search(prompt):
            old = prompt
            break
    resume = bool(intent._RESUME.search(old) or intent._APPLICATION.search(old))
    if repeat and not resume and not intent._FORM.search(old):
        # “详细点” after an ordinary read changes depth, not the user's task.
        return None, None
    if not resume and not (repeat or intent._ALL_AGAIN.fullmatch(text) or intent._FORM.search(text)
                           or intent._FIELDS.search(text)):
        return None, None
    base = DocumentPlan(kind="resume" if resume else "document", topic="简历" if resume else "",
                        objective="application" if resume else "fields", operation="extract", last_question=old[:600],
                        documents=list(unique.values()), local_only=intent.local_only(old))
    return base, list(unique.values())


def _resolve(question, cid, batch_id, allow_remote, feedback):
    text = commands._compact(question)
    store = get_conversation_store()
    previous = store.document_turn(cid)
    if not isinstance(previous, RecoveryTask):
        previous = None
    if previous and previous.pending and (feedback or not batch_id):
        result = _choose(previous, question, feedback, allow_remote)
        if result:
            return result
    if feedback:
        return None
    if not batch_id and previous and not previous.pending and previous.document_plan.documents:
        if intent._END.fullmatch(text):
            return _end(_next(previous, previous.document_plan), "已结束这份资料的整理。", cancelled=True)
        updated = intent.continue_plan(question, previous.document_plan, allow_remote=allow_remote)
        if updated:
            task = _next(previous, updated)
            try:
                return _read(task, allow_remote)
            except StaleChoice:
                return _end(task, "原来选中的资料已更新或删除，我没有换用其他版本。请重新指定文件。")
    plan = intent.start(question, allow_remote=allow_remote)
    pinned = None
    if (not batch_id and not previous and not intent.recent_only(text) and
            (not plan or not plan.topic) and not commands._NEW_TOPIC.search(text)):
        base, pinned = _prior_scope(store, cid, question)
        if base:
            plan = intent.continue_plan(question, base, allow_remote=allow_remote) or plan
    if not plan:
        return None
    matches = candidates(plan, question, batch_id=batch_id, pinned=pinned)
    task = _new(plan, question)
    if not matches.documents:
        return _end(task, matches.reason)
    plan.documents = matches.documents
    if matches.confirm:
        return _ask(task)
    return _read(task, allow_remote)


def route(question, cid, *, batch_id=None, allow_remote=False, allow_fields=False, feedback=None):
    local = intent.local_only(commands._compact(question))
    if len(question) > 600:
        # A long form must never silently fall through to the cloud chat.
        if intent.requires_private_scope(question) or get_conversation_store().document_turn(cid):
            plan = DocumentPlan(kind="document", topic="", objective="fields", operation="locate",
                                last_question="", local_only=True)
            return _end(_new(plan, ""), "这条请求超过了 600 字。请只保留文件名和需要的栏目，不必粘贴个人资料。")
    else:
        # Generic upload disclosure cannot silently authorize sending personal fields.
        request = _resolve(question, cid, batch_id, allow_fields and not local, feedback)
        if request:
            return request
    # The batch resolver retains its own paging and multi-document semantics.
    # Newer detail requests should not be reduced to a metadata-only listing.
    request = recent_uploads.route(question, cid, batch_id=batch_id,
                                   allow_remote=allow_remote and not local, feedback=feedback)
    if request or not local or reading.on_device():
        return request
    # A local-only turn cannot enter the ordinary remote query processor.
    plan = DocumentPlan(kind="document", topic="", objective="fields", operation="locate",
                        last_question="", local_only=True)
    return _end(_new(plan, ""), "这轮只在本机处理，还没确定要查哪份资料。可以写出文件名和所需字段，或切换到本地模型后再问。")


def execute(request, progress=None, cancelled=None):
    if request.transition and request.transition.document_plan:
        from app.services.document_answer import respond
        return respond(request, cancelled=cancelled)
    return recent_uploads.answer(request, progress=progress, cancelled=cancelled)
