"""用户在口语中给出相互矛盾的月份时，先在授权目录中核实两种解释。"""

import re
from datetime import timedelta

from .calendar_text import attached_upload, calendar_text, required_basis
from .query_plan import DateChoiceRequired, DateMismatch, _relative, parse
from .query_state import stale
from .retrieval import SearchRange

_MONTH = re.compile(
    r"(?P<relative>上个?月|本月|这个月|这月)(?P<link>[，,、？?。]|或者|还是|好像|应该是|也可能是|大概是|可能是|记得是|也许是|差不多是){1,4}(?P<absolute>(?:\d{4}年)?\d{1,2}月(?:初|上旬|中旬|下旬|底)?)(?![\d日号])"
)


def validate_calendar(body, today):
    try:
        parse(body, today, validate_only=True)
    except DateMismatch:
        # 题面中的日期可能只描述正文。明确筛选和日历错误仍在派发前拒绝。
        text = calendar_text(body.question)
        if required_basis(text) or attached_upload(text):
            raise


def resolve_calendar(run, state):
    if state.get("kind") == "date_choice" and run.snapshot.fingerprint != state["fingerprint"]:
        raise stale()
    try:
        run.plan = parse(
            run.body, run.today, intent=run.intent, date_choice=state.get("date_choice")
        )
    except DateChoiceRequired:
        if not run.intent or state.get("date_choice"):
            raise
        return run.clarify(
            "date_choice",
            "已选择资料日期范围。问题中的日期还要用来筛选资料吗？",
            [
                ({"label": "保留原筛选，只在正文中核实这个日期"}, "content"),
                ({"label": "同时限定上传日期和工作日期"}, "both"),
            ],
            state.get("revision", 0) + 1,
        )
    except DateMismatch:
        if not run.intent or required_basis(calendar_text(run.body.question)):
            raise
        run.result.update(status="no_evidence", message="题中日期与所选范围没有交集，未放宽筛选。")
        return {"next_step": "finish"}
    scope = run.plan.scope
    if scope.upload_from or scope.upload_to:
        run.warn(
            f"保留上传时间范围 {scope.upload_from or '不限'} 至 {scope.upload_to or '不限'}，工作日期按条目核对。"
        )
    if state.get("date_choice") == "content":
        run.warn("沿用已选资料范围，题中日期只作为正文线索。")
    return None


def resolve_periods(run, state):
    user_scope = run.body.scope
    if (
        user_scope.date_from
        or user_scope.date_to
        or run.plan.month_day
        or run.plan.scope.upload_from
        or run.plan.scope.upload_to
        or (run.intent and run.intent.time == "content")
    ):
        return None
    match = _MONTH.search(re.sub(r"\s+", "", run.body.question))
    if not match:
        return None
    windows = sorted({_relative(match[key], run.today) for key in ("relative", "absolute")})
    if len(windows) < 2 or windows[0][1] >= windows[1][0]:
        return None
    if state.get("kind") == "period" and run.snapshot.fingerprint != state["fingerprint"]:
        raise stale()
    scopes = {}
    choices = []
    for i, (start, end) in enumerate(windows, 1):
        scope = run.plan.scope.model_copy(update={"date_from": start, "date_to": end})
        area = SearchRange(
            run.settings, run.user, run.body.space_id, scope, run.app.embedding, run.trace_id
        )
        snap, _, _ = area.describe(False, 0, 0)
        if snap.count:
            key = str(i)
            scopes[key] = scope
            choices.append(({"label": f"{start} 至 {end} · {snap.count} 份"}, key))
    if not choices:
        run.result.update(status="no_evidence", message="提到的两个时段都没有匹配的可读资料。")
        return {"next_step": "finish"}
    if len(choices) == 1:
        run.plan.scope = next(iter(scopes.values()))
        run.warn("两个时间线索中仅一段有可读资料，已标明实际采用的日期范围。")
        return None
    if windows[0][1] + timedelta(days=1) == windows[1][0]:
        # 只在两段首尾相接时才能用整段取并集。不能把中间未选的日子一并算入。
        scopes["all"] = run.plan.scope.model_copy(
            update={"date_from": windows[0][0], "date_to": windows[1][1]}
        )
        choices.append(({"label": "两段都看"}, "all"))
    chosen = state.get("period")
    if chosen is None:
        return run.clarify("period", "两个时间线索指向不同月份，请选择要查看的时段。", choices, 1)
    if chosen not in scopes:
        raise stale()
    run.plan.scope = scopes[chosen]
    return None
