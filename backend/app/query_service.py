"""问答与逐份阅读共用的业务层。每次请求独有上下文，图只接收控制信息。"""

from collections import defaultdict
from datetime import date
from hashlib import sha256
from time import monotonic
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from .access import Problem
from .chat import ChatError
from .context_window import Limits
from .context_window import snapshot as window_snapshot
from .index_checks import InvalidBuild
from .judge import EVIDENCE
from .query_batches import MAX_BATCHES, MAX_CHARS, MAX_ROWS, compose, read_batches
from .query_evidence import (
    checked_claim,
    conflict_sources,
    public_document,
    read_document,
    relevant,
)
from .query_judgment import clarify_evidence, grouped_claims, plan_intent, select_evidence
from .query_periods import resolve_calendar, resolve_periods, validate_calendar
from .query_plan import (
    Question,
    asks_decision,
    asks_meeting,
    identifiers,
    matching_dates,
    named_documents,
    outside_account,
    quick_reply,
    with_dates,
    with_upload,
)
from .query_state import model_slot, stale
from .retrieval import SearchRange
from .search import SearchRequest, retrieve
from .usage import Meter
from .versions import mark_history, read_versions

MAX_DOCUMENTS = 100
TOPIC_LIMIT = 20
EXTENDED_LIMIT = 30
MAX_SOURCES = MAX_ROWS
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _expandable(run):
    """模糊线索只影响读取深度，不调用精排，也不扩大已选资料范围。"""
    return (
        run.judging
        and run.intent
        and run.intent.rerank
        and run.plan.operation == "topic"
        and run.body.rerank_mode == "off"
        and not run.plan.scope.document_ids
        and not run.plan.scope.batch_id
        and not identifiers(run.body.question)
    )


def topic_window(run, hits):
    if len(hits) <= TOPIC_LIMIT or not _expandable(run):
        return hits[:TOPIC_LIMIT]
    # 按片段正文保守预留预算。超过上限则停在此前的完整前缀，始终保留原来的前二十。
    lines = chars = 0
    for rank, hit in enumerate(hits[:EXTENDED_LIMIT]):
        text = hit["body"]
        lines += sum(bool(line.strip()) for line in text.splitlines())
        chars += len(text)
        if lines > MAX_SOURCES or chars > MAX_CHARS:
            return hits[: max(rank, TOPIC_LIMIT)]
    return hits[:EXTENDED_LIMIT]


def empty_result(request_id, model_id, scope, operation="topic"):
    return {
        "request_id": request_id,
        "status": "answered",
        "route": "knowledge",
        "operation": operation,
        "model_id": model_id,
        "scope": scope.model_dump(mode="json", exclude_none=True),
        "coverage": {
            "matched": 0,
            "read": 0,
            "supported": 0,
            "failed": 0,
            "pending": 0,
            "skipped": 0,
        },
        "matched_ids": [],
        "read_ids": [],
        "documents": [],
        "message": "",
        "claims": [],
        "sources": [],
        "warnings": [],
        "clarification": None,
    }


def _utc_day(state):
    return state.clock().astimezone(SHANGHAI).date()


class QueryRun:
    def __init__(
        self,
        state,
        user,
        body: Question,
        *,
        send=None,
        cancelled=None,
        background=False,
        extra_guard=None,
        trace_id=None,
    ):
        self.app, self.user, self.body = state, user, body
        self.original = self.binding_body = body
        self.settings = state.settings
        self.turn_seq = self.previous = self.resume_body = self.replay = None
        self.topic = None
        self.focus = ""
        self.inherited = False
        self.version_docs = []
        self.choice_scope = None
        self.model_id = body.model_id or state.chat.registry["default_id"]
        self.trace_id = trace_id or uuid4()
        self.result = empty_result(body.request_id or uuid4().hex, self.model_id, body.scope)
        self.result["trace_id"] = str(self.trace_id)
        self.memory_rows = []
        self.recent = []
        self.limits = getattr(state.chat, "windows", {}).get(self.model_id, Limits())
        self.window_stats = window_snapshot(self.limits)
        self.background = background
        self.public_send = send
        self.cancelled = cancelled or (lambda: False)
        self.extra_guard = extra_guard
        self.deadline = monotonic() + (600 if body.answer_style == "natural" else 90)
        self.detached = False
        self.extract_only = False
        self.steps = []
        self.areas = []
        self.chat_enabled = False
        self.cloud = False
        self.inputs = []
        self.documents = []
        self.chunks = defaultdict(list)
        self.plan = None
        self.intent = None
        self.judging = False
        self.answered_ids = set()
        self.partial = False
        self.gaps = 0
        self.quick = None if body.feedback or background else quick_reply(body.question)
        self.thread_id = None
        self.source_thread_id = None
        self.today = _utc_day(state)

    @property
    def natural(self):
        return self.judging and self.body.answer_style == "natural"

    @property
    def evidence_operation(self):
        if (
            not self.version_docs
            and self.plan.scope.kind == "会议纪要"
            and asks_meeting(self.body.question)
        ):
            return "locate"
        return self.plan.operation

    @property
    def evidence_question(self):
        question = self.body.question
        if self.topic and self.topic != question:
            recent = ""
            if len(self.recent) > 1:
                hints = "、".join(item["question"][:80] for item in self.recent[1:])
                recent = f"近期提问仅用于理解指代「{hints}」。"
            question = f"上一轮话题「{self.topic}」，相关资料「{self.focus}」。{recent}这次只回答追问「{question}」"
        if len(self.version_docs) == 2:
            return (
                f"已指定两个修订，请逐版选择所问的原句。两版内容相同也各引一次。问题「{question}」"
            )
        return question

    @property
    def coverage(self):
        return self.result["coverage"]

    def check_cancel(self):
        if self.cancelled():
            raise Problem(499, "cancelled", "本次请求已停止。")
        if monotonic() > self.deadline:
            raise Problem(503, "timeout", "本次处理超时，请缩小范围后重试。", True)

    def guard(self):
        self.check_cancel()
        for area, snap in self.areas:
            area.confirm(snap)
        if self.extra_guard:
            self.extra_guard()

    def emit(self, event, **payload):
        self.check_cancel()
        if self.public_send:
            self.public_send(event, payload)

    def warn(self, message):
        if message and message not in self.result["warnings"]:
            self.result["warnings"].append(message)
            self.emit("warning", message=message)

    def progress(self, message):
        self.emit("progress", message=message)

    def observe(self, event, **attrs):
        if self.app.query_observer is not None and self.settings.schema != "app":
            if event == EVIDENCE:
                # 隔离复测用原件区间核对实际送判内容，正文和本地标识不进评测报告。
                attrs["candidates"] = [
                    {
                        **{key: row[key] for key in ("document_id", "version_id", "build_id")},
                        "start_char": row["locator"]["start_char"],
                        "end_char": row["locator"]["end_char"],
                        "sha256": sha256(row["quote"].encode()).hexdigest(),
                    }
                    for row in self.inputs
                ]
            self.app.query_observer({"event": event, "model_id": self.model_id, **attrs})

    def scope(self, scope, *, catalog=False):
        self.area = SearchRange(
            self.settings, self.user, self.body.space_id, scope, self.app.embedding, self.trace_id
        )
        limit = (
            500 if self.natural and catalog and self.plan.operation == "overview" else MAX_DOCUMENTS
        )
        self.snapshot, missing, self.documents = self.area.describe(catalog, limit, 0)
        # 快照在模型调用、推送与收尾时反复复核。范围因澄清缩小时保留原检查。
        if not self.areas or self.areas[-1][0].scope != scope:
            self.areas.append((self.area, self.snapshot))
        elif self.areas[-1][1] != self.snapshot:
            raise stale()
        self.result["scope"] = scope.model_dump(mode="json", exclude_none=True)
        if missing:
            self.warn(f"另有 {missing} 份资料缺少明确工作日期，未按上传时间代替。")

    def _ready(self):
        snap = self.snapshot
        if snap.excluded:
            self.coverage["skipped"] = snap.excluded
            self.warn(f"本次按历史上传标记筛选，另有 {snap.excluded} 份资料未纳入。")
        if snap.pending or snap.failed:
            self.warn(
                f"所选空间或清单中有 {snap.pending} 份仍在入库、{snap.failed} 份暂不可读，尚不能核实其内容。"
            )
            if (
                self.body.scope.document_ids
                or self.body.scope.batch_id
                or not any(
                    (
                        self.plan.scope.kind,
                        self.plan.scope.project,
                        self.plan.scope.date_from,
                        self.plan.scope.date_to,
                    )
                )
            ):
                self.partial = True
                self.gaps = snap.pending + snap.failed
                self.coverage.update(matched=self.gaps, pending=snap.pending, failed=snap.failed)
        if not snap.count and self.gaps:
            self.result.update(status="unavailable", message="选定的资料尚未就绪或无法读取。")
            return False
        if not self.snapshot.count:
            self.result.update(
                status="no_evidence", message="当前范围没有匹配的可读资料，请核对日期或筛选条件。"
            )
            return False
        return True

    @property
    def chat_configured(self):
        return any(
            m["id"] == self.model_id and m["configured"] for m in self.app.chat.registry["models"]
        )

    @property
    def model_label(self):
        local = any(
            m["id"] == self.model_id and m.get("local") for m in self.app.chat.registry["models"]
        )
        return "本机 Qwen4" if local else "云端模型"

    def _configure_chat(self):
        # 旧入库标记不限制生成。问答、批次总结和每次选择的精排相互独立。
        self.cloud = self.body.allow_cloud
        self.chat_enabled = self.cloud and self.chat_configured
        self.judging = (
            self.chat_enabled and not self.background and self.app.planner_mode == "semantic"
        )
        if self.cloud and not self.chat_enabled:
            self.warn("所选回答模型尚未配置，本次仅检索并摘录已核验原文。")
        elif not self.cloud:
            self.warn("本次已关闭模型问答，仅检索并摘录已核验原文。")
        if not self.judging and self.body.review_mode != "basic":
            self.warn("本次未启用模型判读，未执行额外语义复核。")

    def clarify(self, kind, question, choices, revision, day=None):
        if revision > 2:
            self.result.update(status="partial", message="仍有多个解释，请在资料范围内手动筛选。")
            return {"next_step": "finish"}
        options = [{"id": str(i), **data[0]} for i, data in enumerate(choices, 1)]
        values = {str(i): data[1] for i, data in enumerate(choices, 1)}
        obj = {"id": str(uuid4()), "revision": revision, "question": question, "options": options}
        self.choice_scope = {
            "scope": self.area.scope.model_dump(mode="json"),
            "fingerprint": self.snapshot.fingerprint,
        }
        self.result.update(status="clarify", message=question, clarification=obj)
        return {
            "next_step": "choose",
            "revision": revision,
            "kind": kind,
            "options": values,
            "fingerprint": self.snapshot.fingerprint,
            "day": day,
            "today": self.today.isoformat(),
            **({"intent": self.intent.model_dump()} if self.intent else {}),
        }

    def resolve(self, state):
        self.progress("正在核对可见资料、日期和有效版本")
        self.today = date.fromisoformat(state["today"]) if state.get("today") else self.today
        if not self.background and outside_account(self.body.question):
            self.result.update(
                status="denied",
                scope={},
                message="只能查询当前账号获准查看的资料，不能代查其他账号或私人空间。",
            )
            return {"next_step": "finish"}
        if self.body.scope.version_refs:
            self._configure_chat()
            factor = MAX_BATCHES if self.natural else 1
            read_versions(self, MAX_SOURCES * factor, MAX_CHARS * factor)
            if self.judging:
                self.result["judgment"] = {
                    "model": self.app.chat.model_name(self.model_id),
                    "action": "intent",
                }
            return {"next_step": "read"}
        self.scope(self.body.scope)
        self._configure_chat()
        if state.get("intent") and not self.judging:
            raise stale()
        if self.judging and self.snapshot.count:
            validate_calendar(self.body, self.today)
            if plan_intent(self, state) is None:
                return {"next_step": "finish"}
        if stop := resolve_calendar(self, state):
            return stop
        if self.topic and self.topic != self.body.question and self.plan.operation == "topic":
            self.plan.terms = f"{self.plan.terms} {self.focus} {self.topic}"[:2048]
        if self.background:
            self.plan.operation = "summary"
        self.result["operation"] = self.plan.operation
        if not self.background and (stop := resolve_periods(self, state)):
            return stop
        if self.plan.scope != self.body.scope:
            self.scope(self.plan.scope)
        names = named_documents(self.body.question, self.area, self.snapshot)
        if names is not None:
            if not names:
                if state.get("kind"):
                    raise stale()
                self.result.update(status="no_evidence", message="当前范围中未找到指定文件。")
                return {"next_step": "finish"}
            self.plan.scope = self.plan.scope.model_copy(update={"document_ids": names})
            self.scope(self.plan.scope)
        kind = state.get("kind")
        selected = state.get("selected")
        if kind == "year" and self.snapshot.fingerprint != state["fingerprint"]:
            raise stale()
        if not self._ready():
            if kind:
                raise stale()
            return {"next_step": "finish"}
        active_day = state.get("day")
        if self.plan.month_day:
            days = matching_dates(
                self.area, self.snapshot, self.plan.month_day, field=self.plan.month_day_field
            )
            if not days:
                self.result.update(status="no_evidence", message="没有找到这一日期的可读资料。")
                return {"next_step": "finish"}
            if kind not in ("year", "evidence", "conflict") and not active_day and len(days) > 1:
                return self.clarify(
                    "year",
                    "这一天在多个年份都有记录，请选择年份。",
                    [
                        ({"year": d.year, "label": f"{d.isoformat()} · {count} 份"}, d.isoformat())
                        for d, count in days
                    ],
                    state.get("revision", 0) + 1,
                )
            active_day = selected if kind == "year" else active_day or days[0][0].isoformat()
            day = date.fromisoformat(active_day)
            if day not in {d for d, _ in days}:
                raise stale()
            if (
                self.plan.month_day_field == "uploaded_at"
                and self.plan.scope.date_field == "business_date"
            ):
                self.plan.scope = with_upload(self.plan.scope, day, day)
                self.warn(f"同时限定上传日为 {day.isoformat()}。")
            else:
                self.plan.scope = with_dates(
                    self.plan.scope, day, day, meaning=self.plan.scope.date_field
                )
            self.scope(self.plan.scope)
        if kind in ("conflict", "evidence"):
            if self.snapshot.fingerprint != state["fingerprint"] or not selected:
                raise stale()
            doc_ids = list(dict.fromkeys(UUID(value.split(":")[0]) for value in selected))
            self.plan.scope = self.plan.scope.model_copy(update={"document_ids": doc_ids})
            self.plan.operation = "compare" if len(selected) > 1 else "overview"
            self.plan.constrained = True
            self.scope(self.plan.scope)
            if self.snapshot.count != len(doc_ids):
                raise stale()
            if kind == "evidence":
                for doc_id in doc_ids:
                    if ordinals := state.get("windows", {}).get(str(doc_id)):
                        self.chunks[str(doc_id)] = ordinals
        self.emit("scope", scope=self.result["scope"])
        return {"next_step": "plan", "day": active_day}

    def _meter(self, operation):
        chat = self.app.chat
        return Meter(
            self.settings,
            self.user,
            self.body.space_id,
            self.settings.run_id,
            chat.profile(self.model_id, operation),
            market=chat.market(self.model_id),
            scope="app" if self.settings.schema == "app" else "evaluation",
            trace_id=self.trace_id,
            before_dispatch=self.guard,
            window_stats=self.window_stats,
        )

    def fits(self, operation, payload, *, stage=True):
        check = getattr(self.app.chat, "fits", None)
        return check is None or check(self.model_id, operation, payload, stage=stage)

    def _model_check(self):
        return self.cancelled() or monotonic() > self.deadline

    def decide(self, state):
        mode = self.app.planner_mode
        plan = self.plan
        if (
            self.chat_enabled
            and not self.judging
            and not self.background
            and not state.get("kind")
            and (mode == "model" or (mode == "auto" and not plan.constrained))
        ):
            self.progress("正在确认问题需要统计、阅读还是查找具体证据")
            try:
                with model_slot(self.settings, False, self._model_check):
                    self.guard()
                    self.observe("plan")
                    advice = self.app.chat.plan(
                        self.body.question,
                        model_id=self.model_id,
                        meter=self._meter("plan"),
                        cancelled=self._model_check,
                    )
                op = advice["operation"]
                # 比较同一对象的多个参数依然要先检索该对象。模型不能把编号丢掉后读遍整库。
                keys = identifiers(self.body.question)
                bounded = any(
                    (
                        plan.scope.document_ids,
                        plan.scope.batch_id,
                        plan.scope.date_from,
                        plan.scope.date_to,
                        plan.scope.project,
                        plan.scope.kind,
                    )
                )
                if (
                    not plan.constrained
                    and not keys
                    and op in {"topic", "catalog", "overview", "compare"}
                    and (bounded or op in ("topic", "catalog"))
                ):
                    plan.operation = op
                hints = [word for word in advice["terms"] if word in self.body.question]
                if hints:
                    plan.terms = " ".join(dict.fromkeys([*keys, *hints]))
            except ChatError:
                self.check_cancel()
                self.warn("模型规划暂不可用，已按本地规则继续处理。")
        self.result["operation"] = plan.operation
        if self.intent and plan.operation == "catalog":
            self.result["judgment"]["action"] = "catalog"
        if (
            self.judging
            and plan.operation == "compare"
            and not (plan.scope.document_ids or plan.scope.batch_id)
            and self.snapshot.count > TOPIC_LIMIT
        ):
            self.warn("对比范围较大，本次按相关性查找证据。如需逐份比较，请指定文件或批次。")
            return {"next_step": "retrieve"}
        return {
            "next_step": {"catalog": "catalog", "topic": "retrieve"}.get(
                plan.operation, "enumerate_docs"
            )
        }

    def set_documents(self, matched):
        result = self.result
        result["documents"] = [public_document(doc) for doc in self.documents]
        mark_history(self)
        if self.judging and self.plan.operation == "catalog":
            for shown, doc in zip(result["documents"], self.documents, strict=True):
                day = doc.get("business_date")
                shown.update(
                    business_date=day.isoformat() if day else None,
                    uploaded_at=doc["uploaded_at"].astimezone(SHANGHAI).isoformat(),
                )
        result["matched_ids"] = [doc["document_id"] for doc in result["documents"]]
        self.coverage["matched"] = matched + self.gaps
        if self.plan.operation != "catalog":
            self.coverage["pending"] += matched
        if matched > len(self.documents):
            self.partial = True
            self.warn(
                f"共 {matched} 份，只展开前 {len(self.documents)} 份，请缩小范围查看其余资料。"
            )
        self.emit("coverage", coverage=self.coverage.copy())

    def enumerate_docs(self, state):
        self.progress("正在按资料去重并列出已发布版本")
        self.scope(self.plan.scope, catalog=True)
        self.set_documents(self.snapshot.count)
        return {"next_step": "read"}

    def catalog(self, state):
        self.enumerate_docs(state)
        field = "上传时间" if self.plan.scope.date_field == "uploaded_at" else "工作日期"
        self.result.update(
            status="partial" if self.partial else "answered",
            message=f"按{field}统计，当前范围共 {self.snapshot.count} 份可读资料。",
        )
        return {"next_step": "finish"}

    def retrieve(self, state):
        self.progress("正在查找问题对应的证据")
        self.guard()
        self.observe("retrieve")
        # 排期分歧的另一份纪要可能只写“建议改到…”，明确指定的资料必须都检查。
        if (
            not self.judging
            and asks_decision(self.body.question)
            and (self.plan.scope.document_ids or self.plan.scope.batch_id)
        ):
            return {"next_step": "enumerate_docs"}
        answer = retrieve(
            self.app,
            self.user,
            SearchRequest(
                space_id=self.body.space_id,
                scope=self.plan.scope,
                question=self.plan.terms,
                allow_cloud=self.cloud,
                rerank_mode=self.body.rerank_mode,
                limit=EXTENDED_LIMIT if _expandable(self) else TOPIC_LIMIT,
            ),
            trace_id=self.trace_id,
            expected=self.snapshot,
            planned=self.judging,
        )
        if answer["notice"] and (self.cloud or answer["status"] == "degraded"):
            self.warn(answer["notice"])
        seen = set()
        self.documents = []
        hits = topic_window(self, answer["hits"])
        if len(hits) > TOPIC_LIMIT:
            self.warn(
                f"问题线索较宽，已按原排序将核对范围从前 {TOPIC_LIMIT} 段扩至前 {len(hits)} 段。"
            )
            self.observe("topic_window", limit=len(hits))
        if (
            not self.judging
            and asks_decision(self.body.question)
            and not identifiers(self.body.question)
        ):
            # 同一授权范围内再查可能省略了事件名称的调整和延期建议，只使用本地关键词。
            related, _ = self.area.keyword(self.snapshot, "原定 调整 建议 改到 改为 顺延 延期 排期")
            hits = [*hits, *related]
        for hit in hits:
            key = hit["document_id"]
            self.chunks[key].append(hit["ordinal"])
            if key not in seen:
                seen.add(key)
                self.documents.append(public_document(hit))
        self.set_documents(len(self.documents))
        return {"next_step": "read"}

    def _extract(self, state):
        size = 0
        selected = defaultdict(set)
        if state.get("kind") == "evidence":
            for anchor in state["selected"]:
                doc_id, start, end = anchor.split(":")
                selected[doc_id].add((int(start), int(end)))
        for doc in self.documents:
            self.check_cancel()
            if len(self.inputs) >= MAX_SOURCES or size >= MAX_CHARS:
                self.partial = True
                self.warn("本轮证据预算已用完，剩余资料未读，请缩小范围。")
                break
            key = str(doc["document_id"])
            self.observe("read", document_id=key)
            try:
                rows, truncated = read_document(
                    self.area,
                    self.snapshot,
                    doc,
                    self.chunks.get(key),
                    limit=MAX_SOURCES - len(self.inputs),
                    context=self.judging,
                    wanted=selected.get(key),
                    codes=set(identifiers(self.body.question))
                    if self.judging or self.plan.operation == "topic"
                    else None,
                )
            except InvalidBuild:
                self.partial = True
                self.coverage["failed"] += 1
                self.warn(f"有 {self.coverage['failed']} 份原件无法核验，已排除对应内容。")
            else:
                for row in rows:
                    if size + len(row["quote"]) > MAX_CHARS:
                        truncated = True
                        break
                    self.inputs.append(row)
                    size += len(row["quote"])
                if truncated:
                    self.partial = True
                    self.coverage["failed"] += 1
                    if self.background:
                        # 逐份总结只接收完整核验的单文档，未读完的响应无法保存。
                        self.inputs.clear()
                        self.result.update(
                            status="unavailable",
                            message="超过单份总结的核验预算，未请求回答模型。请按章节检索或拆分资料。",
                        )
                    else:
                        self.warn("存在超出本轮核验预算的长资料，仅展示可核验节选。")
                else:
                    self.result["read_ids"].append(key)
                    self.coverage["read"] += 1
            self.coverage["pending"] -= 1
            self.emit("coverage", coverage=self.coverage.copy())
        if self.chunks:
            self.warn("按相关性查找，回答基于命中节选，未通读整个资料库。")
        keys = set(identifiers(self.body.question))
        if self.judging:
            if keys:
                # 显式编号属于目标约束。模型不能让其他编号的行成为依据。
                self.inputs = [
                    row for row in self.inputs if not keys.isdisjoint(identifiers(row["quote"]))
                ]
            select_evidence(self, state)

    def read(self, state):
        keys = set(identifiers(self.body.question))
        if self.natural and state.get("kind") != "evidence":
            read_batches(self, state, keys)
        else:
            self._extract(state)
        if self.plan.operation == "topic" or self.judging:
            if not self.judging:
                self.inputs = relevant(self.inputs, self.plan.terms, cloud=self.chat_enabled)
            found = {key for row in self.inputs for key in identifiers(row["quote"])}
            if keys - found and self.inputs:
                self.partial = True
                self.warn(
                    "未找到以下编号的直接证据，不能套用其他编号的结果。"
                    + "、".join(sorted(keys - found))
                )
        if self.version_docs and self.plan.operation == "compare" and self.judging and self.inputs:
            sides = {row["build_id"] for row in self.inputs}
            if len(sides) < 2:
                self.partial = True
                self.warn("仅一版命中有效证据，不能推断另一版。")
        for index, row in enumerate(self.inputs, 1):
            row["id"] = f"s{index}"
            self.result["sources"].append(row)
            self.emit("source", source=row)
        return {"next_step": "assess"}

    def assess(self, state):
        if self.result["status"] == "unavailable":
            return {"next_step": "finish"}
        if not self.inputs:
            if self.natural and self.partial:
                self.result.update(
                    status="partial", message="已读部分没有找到直接依据，仍有资料未能完整核对。"
                )
            elif self.coverage["failed"]:
                self.result.update(
                    status="unavailable" if not self.coverage["read"] else "partial",
                    message="部分原件暂时无法核验，未生成无依据的结论。",
                )
            else:
                self.result.update(
                    status="no_evidence", message="范围内有资料，但未找到支持本题的正文证据。"
                )
            return {"next_step": "finish"}
        if (
            not self.version_docs
            and state.get("kind") not in ("conflict", "evidence")
            and asks_meeting(self.body.question)
            and self.plan.operation == "topic"
        ):
            meetings = {}
            for row in self.inputs:
                meetings.setdefault(row["document_id"], row)
            if len(meetings) > 1:
                choices = [
                    ({"label": f"{row['filename']} · {row['quote'][:90]}"}, [key])
                    for key, row in meetings.items()
                ]
                return self.clarify(
                    "conflict",
                    "多次会议都提到了这个主题，请选择要继续查看的会议。",
                    choices,
                    state.get("revision", 0) + 1,
                    state.get("day"),
                )
        if self.judging:
            if self.result["judgment"]["action"] == "clarify":
                return clarify_evidence(self, state)
            return {"next_step": "answer"}
        conflict = conflict_sources(self.inputs)
        if conflict and state.get("kind") != "conflict":
            self.warn("资料中的排期说法不同，尚不能确认哪一份是最终决定。")
            if self.plan.operation != "compare" and asks_decision(self.body.question):
                ids = list(dict.fromkeys(s["document_id"] for s in conflict))
                if len(ids) > 1:
                    choices = [
                        ({"label": f"{s['filename']} · {s['quote'][:90]}"}, [s["document_id"]])
                        for s in conflict
                    ]
                    choices.append(({"label": "对比全部说法"}, ids))
                    return self.clarify(
                        "conflict",
                        "排期有分歧，请选择参考依据。",
                        choices,
                        state.get("revision", 0) + 1,
                        state.get("day"),
                    )
        return {"next_step": "answer"}

    def add_claim(self, item):
        result = self.result
        if any(
            c["source_ids"] == item["source_ids"] and c["text"] == item["text"]
            for c in result["claims"]
        ):
            return
        source_by_id = {s["id"]: s for s in self.inputs}
        self.answered_ids.update(source_by_id[k]["document_id"] for k in item["source_ids"])
        self.coverage["supported"] = len(self.answered_ids)
        if self.version_docs:
            self.coverage["supported"] = len(
                {
                    source_by_id[k]["build_id"]
                    for c in (*result["claims"], item)
                    for k in c["source_ids"]
                }
            )
        claim = {"id": f"c{len(result['claims']) + 1}", **item}
        result["claims"].append(claim)
        self.emit("claim", claim=claim)

    def answer(self, state):
        self.progress("正在按原件核对每条结论")
        refs = {s["id"]: s for s in self.inputs}
        fallback = not self.chat_enabled
        incorrect = False
        if (
            self.natural
            and not self.extract_only
            and self.result["judgment"]["action"] != "selected"
        ):
            for item in compose(self):
                self.add_claim(item)
        elif self.judging:
            # 模型已按原文编号作答。由服务端逐字还原，避免再发一次原文和漏引同文档中的对立说法。
            for item in grouped_claims(self.inputs):
                self.add_claim(item)
        elif self.chat_enabled:
            evidence = [{"id": s["id"], "quote": s["quote"]} for s in self.inputs]
            try:
                split = getattr(self.app.chat, "generation_batches", None)
                parts = (
                    split(self.model_id, self.evidence_question, self.plan.operation, evidence)
                    if split
                    else [evidence]
                )
                for part in parts:
                    with model_slot(self.settings, self.background, self._model_check):
                        self.guard()
                        self.observe("generate")
                        for raw in self.app.chat.generate(
                            self.evidence_question,
                            part,
                            operation=self.plan.operation,
                            model_id=self.model_id,
                            meter=self._meter(self.plan.operation),
                            cancelled=self._model_check,
                        ):
                            self.check_cancel()
                            item = checked_claim(raw, refs)
                            if item is None:
                                incorrect = True
                                continue
                            self.add_claim(item)
            except ChatError:
                self.check_cancel()
                self.partial = True
                fallback = True
                self.warn("回答模型暂不可用或生成中断，已保留核实过的原文。")
        if incorrect:
            self.warn("部分生成内容无法逐字核实，已排除。")
            fallback = not self.result["claims"]
        if self.cloud and not self.chat_enabled:
            self.partial = True
        if fallback:
            rows = self.inputs
            if self.plan.operation == "topic":
                rows = relevant(rows, self.plan.terms)
            for source in rows:
                self.add_claim({"text": source["quote"], "source_ids": [source["id"]]})
        elif not self.judging and self.plan.operation in {"overview", "summary"}:
            # 云端遗漏的资料按原文补足，避免一份长资料占据全部模型输出。
            missing = {s["document_id"] for s in self.inputs} - self.answered_ids
            if missing:
                self.warn("汇总遗漏的资料已补充核验过的原句。")
                for source in self.inputs:
                    if source["document_id"] in missing:
                        self.add_claim({"text": source["quote"], "source_ids": [source["id"]]})
        if self.partial:
            status = "partial" if self.result["claims"] else "unavailable"
            message = (
                f"本次已读 {self.coverage['read']}/{self.coverage['matched']} 份，结果存在缺口。"
            )
        elif not self.result["claims"]:
            status = "no_evidence"
            message = "找到相关片段，但没有足够证据回答本题。"
        else:
            status = "answered"
            message = "以下为相关节选中的原文。" if self.chunks else "以下要点均可打开原件核对。"
        if self.natural:
            c = self.coverage
            if self.chunks:
                message = (
                    "已核对命中的相关段落。"
                    if not self.partial
                    else "本次仅能确认部分内容，详见下方说明。"
                )
            elif c["read"] < c["matched"]:
                message = f"已核对 {c['read']}/{c['matched']} 份资料。"
                if c["failed"]:
                    message += f"有 {c['failed']} 份未能完整核对。"
                if c["pending"]:
                    message += f"还剩 {c['pending']} 份未读。"
            else:
                message = f"已核对 {c['read']} 份资料。" if c["read"] > 1 else ""
        self.result.update(status=status, message=message)
        self.emit("coverage", coverage=self.coverage.copy())
        return {"next_step": "finish"}
