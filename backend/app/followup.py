"""判读追问与上轮的关系。所有文件、日期和选项由服务端重新绑定。"""

import re
from datetime import date, timedelta

from psycopg.rows import dict_row

from .access import Problem, require_access
from .calendar_text import calendar_text, required_basis
from .chat import ChatError
from .context_window import digest
from .database import connect
from .judge import FOLLOWUP, Intent, intent_payload
from .query_plan import Feedback, QueryScope, Question, outside_account
from .query_state import model_slot, open_thread, stale
from .versions import SHANGHAI, pinned_rows

_CONTINUE = re.compile(
    r"^(?:当时|那|还|再|所以|因此|为什么|怎么回事|为何|原因|上面|刚才|刚刚|其中|然后|它|他|她|这个|这次|这份|这两|这些|该|继续|具体|分别|还有|结果呢)|(?:呢|的原因)[？?。]?$"
)
_LATER = re.compile(r"^(?:那|再|然后)?(?:后来|此后|之后|后续|再往后|往后|接下来)")
_NEW = re.compile(
    r"^(?:另外|重新|新话题|换个|所有|全部|全库|列出所有|回到|不看|先不|改看)|[0-9]{1,2}月[0-9]{1,2}[号日]|[.](?:md|txt|pdf|docx)\b",
    re.IGNORECASE,
)


def _exact_choice(text, options):
    text = text.strip(" ？?。！!")
    matches = [
        i
        for i, o in enumerate(options, 1)
        if text == o["label"] or (o.get("year") and text.rstrip("年") == str(o["year"]))
    ]
    if len(matches) == 1:
        return matches[0]
    if m := re.fullmatch(
        r"(?:我要|我想看|选择|选|看)?第?([1-9]\d?|[一二三四五六七八九])(?:项|个|条|份|次|场)?", text
    ):
        index = int(m[1]) if m[1].isdigit() else "一二三四五六七八九".index(m[1]) + 1
        if index <= len(options):
            return index
    return 0


def _after(run, prior, scope):
    if scope.version_refs or scope.batch_id:
        raise Problem(422, "date_required", "请清除版本或批次限定后，明确后续的查询日期。")
    day = scope.date_to
    docs = prior["result"]["documents"]
    supported = {s["document_id"] for s in prior["result"]["sources"]}
    refs = [d for d in docs if not supported or d["document_id"] in supported]
    if scope.document_ids and not refs:
        raise Problem(
            422, "object_required", "上轮指定的文件没有可确认的对象，请重新选择项目和起点。"
        )
    with connect(run.settings, row_factory=dict_row) as conn:
        require_access(conn, run.user, run.body.space_id)
        rows = pinned_rows(conn, run.user, run.body.space_id, refs).values()
    projects = {r["project"] for r in rows}
    if not scope.project:
        if len(projects) > 1:
            raise Problem(422, "object_required", "上轮资料来自多个项目，请明确要追问的项目。")
        if projects and None not in projects:
            scope = scope.model_copy(update={"project": next(iter(projects))})
    if not day:
        days = {
            r["uploaded_at"].astimezone(SHANGHAI).date()
            if scope.date_field == "uploaded_at"
            else r["business_date"]
            for r in rows
        }
        if days and None not in days and not prior["result"]["coverage"]["pending"]:
            day = max(days)
    if not day or day == date.max:
        raise Problem(422, "date_required", "上轮没有可靠的截止日期，请明确查询起点。")
    start = day + timedelta(days=1)
    field = "上传时间" if scope.date_field == "uploaded_at" else "工作日期"
    run.warn(
        f"沿用先前话题与项目，改查{field}自 {start.isoformat()} 起的后续资料，已解除单份文件限定。"
    )
    return scope.model_copy(update={"document_ids": [], "date_from": start, "date_to": None})


def _classify(run, prior, options):
    body = run.body
    text = body.question
    choice = _exact_choice(text, options) if options else 0
    if choice:
        return "choose", choice
    if body.allow_cloud and run.chat_configured and run.app.planner_mode == "semantic":
        run.progress("正在判断这是新问题、上轮追问还是对选项的回复")
        data = intent_payload(body)
        data.update(
            previous=prior["original"]["question"],
            topic=prior["context"]["topic"],
            previous_titles=run.focus,
            options=[[i, o["label"]] for i, o in enumerate(options, 1)],
        )
        if run.recent:
            data.update(previous=run.recent[-1]["question"], recent=run.recent)
            if not run.fits(FOLLOWUP, data):
                data["recent"] = [digest(item) for item in run.recent]
                data["previous"] = data["recent"][-1]["question"]
                data["topic"] = data["recent"][0]["question"]
                # 长问题可借用日常预算，只有整次请求仍过长时才移除较早的轮次。
                while len(data["recent"]) > 1 and not run.fits(FOLLOWUP, data, stage=False):
                    data["recent"].pop(0)
                    data["topic"] = data["recent"][0]["question"]
                prior["context"]["topic"] = data["topic"]
                run.window_stats["compressed"] = len(data["recent"])
            run.recent = data["recent"]
            run.window_stats["history_turns"] = len(run.recent)
        try:
            with model_slot(run.settings, False, run._model_check):
                run.guard()
                run.observe(FOLLOWUP)
                answer = run.app.chat.judge(
                    FOLLOWUP,
                    data,
                    model_id=run.model_id,
                    meter=run._meter(FOLLOWUP),
                    cancelled=run._model_check,
                )
                run.guard()
        except ChatError:
            run.check_cancel()
            raise Problem(
                503, "followup_unavailable", "暂时无法确认追问所指，请重试或明确选择文件。", True
            ) from None
        run.intent = Intent.model_validate(answer.model_dump(exclude={"relation", "option"}))
        return answer.relation, answer.option
    if _NEW.search(text):
        return "new", 0
    if _LATER.search(text):
        return "later", 0
    return ("continue" if _CONTINUE.search(text) else "new"), 0


def resume(run):
    run.thread_id = open_thread(run)
    run.binding_body = run.original
    if run.resume_body:
        run.body = run.resume_body.model_copy(
            update={"feedback": run.body.feedback, "request_id": run.result["request_id"]}
        )
        run.inherited = True
        run.topic = run.previous["context"]["topic"]


def prepare(run):
    prior = run.previous
    if not prior or run.body.feedback or run.quick or outside_account(run.body.question):
        return
    result = prior["result"]
    if result["status"] == "denied":
        return
    choice = result.get("clarification")
    options = choice["options"] if choice else []
    focus = list(dict.fromkeys(s["title"][:96] for s in result["sources"]))
    if len(focus) <= 3:
        run.focus = "、".join(focus)
    relation, index = _classify(run, prior, options)
    if relation == "new":
        run.previous = None
        run.recent = []
        run.memory_rows = []
        run.focus = ""
        return
    if relation == "choose":
        if not choice or not 1 <= index <= len(options):
            raise stale()
        previous = Question.model_validate(prior["original"])
        if any(
            getattr(previous, k) != getattr(run.body, k)
            for k in ("allow_cloud", "model_id", "review_mode", "rerank_mode", "answer_style")
        ):
            raise stale()
        fb = Feedback(
            id=choice["id"], revision=choice["revision"], option_id=options[index - 1]["id"]
        )
        run.body = previous.model_copy(
            update={"feedback": fb, "request_id": run.result["request_id"]}
        )
        run.binding_body = run.body
        run.resume_body = Question.model_validate(prior["effective"])
        run.intent = None
        resume(run)
        return
    if choice:
        raise Problem(
            409, "choice_required", "上轮尚未确定依据，请先选择一个有效选项，或清除范围。"
        )
    scope = QueryScope.model_validate(prior["context"]["scope"])
    # 只有明确指向旧时段且当前没有手工日期筛选时，才允许在两种时间字段间切换。
    text = calendar_text(run.body.question)
    recalled = bool(re.search(r"当时|那天|那几天|同一时段|同期|这段时间|这个时间段|那段时间", text))
    change_basis = False
    if recalled and (scope.date_from or scope.date_to):
        if explicit := required_basis(text):
            basis = explicit
        elif re.search("上传|补传|传的文件|导入的资料", text):
            basis = "uploaded_at"
        elif re.search("按工作日期|做了|完成了|干了|开了会", text):
            basis = "business_date"
        else:
            basis = scope.date_field
        # 跨口径查询已经限定了两条轴，追问不能把其中一条覆盖掉。
        change_basis = basis != scope.date_field and not (scope.upload_from or scope.upload_to)
        if change_basis:
            scope = scope.model_copy(update={"date_field": basis})
            run.warn("沿用上轮日期，按本轮明确指定的时间口径重新核对资料。")
    if relation == "later":
        scope = _after(run, prior, scope)
    elif not change_basis and not (scope.version_refs or scope.batch_id or scope.document_ids):
        # 只在已有唯一支持对象时自动聚焦，不能把检索排名第一当成用户选择。
        supported = {r["document_id"] for r in result["sources"]}
        if len(supported) == 1:
            scope = QueryScope.model_validate(
                dict(scope.model_dump(), document_ids=list(supported))
            )
    run.topic = prior["context"]["topic"]
    run.inherited = True
    run.body = run.body.model_copy(update={"scope": scope})
    run.result["scope"] = scope.model_dump(mode="json", exclude_none=True)
    if relation != "later":
        run.warn("沿用上一轮已核验的资料范围。可清除范围后重新提问。")
