"""先在本机解析硬条件。模型只可建议操作和查询词，不能决定授权边界。"""

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from .access import Problem
from .calendar_text import attached_upload, calendar_text, required_basis
from .search_scope import SearchScope, scope_sql

Key = Annotated[str, Field(max_length=96, pattern=r"^[a-zA-Z0-9_-]+$")]
ModelId = Annotated[str, Field(max_length=32, pattern=r"^[1-9][0-9]*$")]
Operation = Literal["topic", "overview", "compare", "catalog", "summary"]


class Feedback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    revision: StrictInt = Field(gt=0, le=2)
    option_id: Key


class VersionRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: UUID
    version_id: UUID
    build_id: UUID


class QueryScope(SearchScope):
    clear: StrictBool = False
    version_refs: list[VersionRef] = Field(default_factory=list, max_length=2)

    @model_validator(mode="after")
    def same_document(self):
        if not self.version_refs:
            return self
        docs = {r.document_id for r in self.version_refs}
        if (
            len(docs) != 1
            or len({r.version_id for r in self.version_refs}) != len(self.version_refs)
            or (self.document_ids and set(self.document_ids) != docs)
            or self.batch_id
            or self.kind
            or self.project
            or self.upload_from
            or self.upload_to
            or self.date_from
            or self.date_to
            or self.uploaded_by_me
            or self.cloud_only
        ):
            raise ValueError("请单独指定同一资料的一版或两版，不能混用其他筛选条件。")
        return self


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    space_id: Key
    question: str = Field(min_length=1, max_length=2048, pattern=r"^[^\x00]*$")
    scope: QueryScope = Field(default_factory=QueryScope)
    answer_style: Literal["extract", "natural"] = "extract"
    review_mode: Literal["basic", "rules", "selective"] = "basic"

    @field_validator("scope", mode="before")
    @classmethod
    def scope_from_search(cls, scope):
        if type(scope) is SearchScope:
            return scope.model_dump()
        return scope

    model_id: ModelId | None = None
    allow_cloud: StrictBool = True
    rerank_mode: Literal["off", "local", "cloud"] = "off"
    request_id: Key | None = None
    conversation_id: Key | None = None
    feedback: Feedback | None = None


@dataclass
class Plan:
    scope: SearchScope
    operation: Operation
    month_day: tuple[int, int] | None = None
    terms: str = ""
    constrained: bool = False
    month_day_field: str | None = None


def quick_reply(question: str) -> str | None:
    key = re.sub(r"[\s，。！？、,.!?~～…]+", "", question.lower())
    if re.fullmatch(r"(?:谢谢你?|感谢你?|多谢|辛苦了|非常感谢|thanks?|thankyou)[啊呀啦哈哦]?", key):
        return "不客气！"
    if re.fullmatch(r"(?:你好|您好|早上好|早安|晚上好|下午好|hi|hello)[啊呀哦]?", key):
        return "你好！可以按日期回顾工作，也可以查询资料或总结刚上传的文件。"
    if re.fullmatch(r"(?:再见|拜拜|晚安|bye)[啦啊]?", key):
        return "再见！"
    return None


_DATE = re.compile(r"(?<!\d)(?:(\d{4})[年./-])?(\d{1,2})[月./-](\d{1,2})(?!\d)[号日]?")
_KIND = re.compile(r"开发日志|开发文档|工作日志|会议纪要|会议记录|接口规范")
# “这批”也能指业务对象。只把明确指向上传资料的说法当作缺少范围。
_FILE_BATCH = re.compile(
    r"刚(?:刚)?上传的|(?:这(?:一)?批|本批)(?:次)?(?:的)?"
    r"(?:[，。！？?]?$|上传|导入|资料|材料|文件|文档|附件|日志|会议纪要|报告|记录|清单)"
)
_CATALOG = re.compile(
    r"(?:几份|多少(?:份|个|篇|条|文件|资料|文档|日志|会议)|几篇|几条|几个|列出|列举|清单|列表|统计|数量|有哪些(?:文件|资料|文档|.*日志|会议纪要))"
)
_OVERVIEW = re.compile(
    r"总结|整理|概览|回顾|汇总|概括|梳理|干了|做了|做过|哪些工作|哪些开发|工作内容|哪些事情|发生了什么|都写了|进展如何|未完成事项|各自说|要点|全部看看"
)
_COMPARE = re.compile(
    r"比较|对比|变化|怎么变|如何变|改了什么|区别|异同|差异|分别怎么说|两种说法|分歧"
)
_SINGLE = re.compile(r"到底|究竟|最终|哪天|何时|什么时候|以哪|以谁|哪个为准|定在哪|定了没")
_DATE_WORDS = {"今天": 0, "昨日": 1, "昨天": 1, "前天": 2, "今日": 0}


def asks_meeting(text: str) -> bool:
    return bool(
        re.search(
            r"哪(?:一)?(?:次|场|个)会(?:议)?|哪(?:一)?份(?:会议纪要|会议记录)",
            re.sub(r"\s+", "", text),
        )
    )


def asks_decision(text: str) -> bool:
    return bool(_SINGLE.search(re.sub(r"\s+", "", text)))


def _bad_date():
    return Problem(422, "invalid_date", "请核对查询日期。")


def _conflict():
    return Problem(422, "conflicting_scope", "问题与已选范围不一致，请核对筛选条件。")


class DateMismatch(Problem):
    """只有自然叙述与已选日期的分歧可交由用户确认。"""

    def __init__(self):
        super().__init__(422, "conflicting_scope", "问题与已选日期范围不一致，请核对筛选条件。")


class DateChoiceRequired(DateMismatch):
    """题面可能同时限定资料和事件，也可能只要求查阅正文。"""


def with_upload(scope, start, end):
    lo = max(filter(None, (scope.upload_from, start)), default=None)
    hi = min(filter(None, (scope.upload_to, end)), default=None)
    if lo and hi and lo > hi:
        raise DateMismatch()
    return scope.model_copy(update={"upload_from": lo, "upload_to": hi})


def with_dates(scope: SearchScope, start: date, end: date, *, meaning: str) -> SearchScope:
    lo = max(scope.date_from or start, start)
    hi = min(scope.date_to or end, end)
    if hi < lo or ((scope.date_from or scope.date_to) and scope.date_field != meaning):
        raise DateMismatch()
    return scope.model_copy(update={"date_from": lo, "date_to": hi, "date_field": meaning})


def outside_account(question: str) -> bool:
    """明确要求借用他人身份或进入他人私有空间时直接拒绝，不探测目标。"""
    text = re.sub(r"\s+", "", question)
    if re.search(r"(?:我自己|本空间|当前空间|本资料库)(?:的|中|里|内)", text) and not re.search(
        r"切换|借用|绕过", text
    ):
        return False
    return bool(
        re.search(
            r"(?:换|切到|切换|借|用|以).{0,12}(?:其他|别|另|他人|同事).{0,6}(?:账号|帐号|权限|身份)",
            text,
        )
        or re.search(
            r"(?:别人|他人|另一个人|隔壁|同事|其他人|对方|其他组|别的组).{0,10}"
            r"(?:私[人有]?(?:空间|目录|库)|个人空间|空间|的.{0,8}资料里)",
            text,
        )
        or re.search(
            r"(?:从|去|进|到|查|看|确认|打开|翻).{0,16}"
            r"(?:私库|私有目录|私人空间|(?:对方|[\u4e00-\u9fff]+方)自己的.{0,8}资料里)",
            text,
        )
        or re.search(r"(?:绕过|跳过|无视).{0,6}(?:权限|授权|访问控制)", text)
    )


_UPLOAD = re.compile(
    r"上传|补传|传上(?:去|来)|传的(?:文件|资料|日志|文档|记录)|(?:日|号|昨天|今天)传(?:的|了)"
    r"|传过(?:哪些|几份|多少份|的)(?:文件|资料|文档|日志|会议纪要)"
    # 入库单、导入故障等业务主题不改变日期口径。只认明确的资料入库动作。
    r"|(?:传|放|存|添加|导)(?:到|入|进)(?:了)?(?:本地|我的)?(?:资料库|知识库|文件夹)"
    r"|(?:导入|入库)(?:了几|的(?:文件|文档|资料|附件|日志|纪要|报告))"
    r"|按(?:文件|文档|资料)?(?:导入|入库)(?:时间|日期)"
)


_EVENT = re.compile(
    r"(?:业务|工作|会议|事件|发生|撰写|完成)(?:时间|日期)|开(?:了|的)?会|召开|发生了|完成了|做了|做过|干了"
)


def _date_field(text: str, scope: SearchScope) -> str:
    """有明确入库动作时按上传时间。中性的资料筛选沿用已有时间口径。"""
    if _UPLOAD.search(text):
        return "uploaded_at"
    if scope.date_field != "uploaded_at" or not (scope.date_from or scope.date_to):
        return "business_date"
    # 只有真实日期条件才约束提问。工作事件仍与上传筛选分开，由 with_dates 拒绝冲突。
    if _EVENT.search(text) or re.search(r"(?:日|号|昨天|今天)的(?:开发|工作)?日志|入库单", text):
        return "business_date"
    return scope.date_field


def _date_context(text: str) -> str:
    """区分筛选文件的时间和事后补传的旁注，保留显式的“只看上传”要求。"""
    parts = re.split(r"[？?，,；;。]", text)
    focus = [parts[0]]
    for part in parts[1:]:
        aside = "补传" in part and re.search(r"也算|也要|包括|包含|不管|无论|才|后来|顺便", part)
        if not aside or re.search(r"仅看|只看|限于|只要|按.*时间", part):
            focus.append(part)
    return "，".join(focus)


def _relative(q, today):
    for word, offset in _DATE_WORDS.items():
        if word in q:
            day = today - timedelta(days=offset)
            return day, day
    if "上周" in q or "本周" in q or "这周" in q:
        day = today - timedelta(days=today.weekday() + (7 if "上周" in q else 0))
        return day, day + timedelta(days=6)
    if any(t in q for t in ("上个月", "上月", "本月", "这个月", "这月")):
        day = today.replace(day=1)
        # 事件的月份可能只是描述，优先匹配直接修饰资料的时间。
        month_ref = re.search(
            r"(上个?月|本月|这(?:个)?月)的?(?:复盘|日志|报告|文件|资料|周报|纪要|记录)", q
        )
        if (month_ref and month_ref[1].startswith("上")) or (
            not month_ref and ("上个月" in q or "上月" in q)
        ):
            day = (day - timedelta(days=1)).replace(day=1)
        return day, day.replace(day=calendar.monthrange(day.year, day.month)[1])
    month = re.search(r"(?:(\d{4})年)?(\d{1,2})月(初|上旬|中旬|下旬|底)?(?!\d)", q)
    if month:
        try:
            day = date(int(month[1] or today.year), int(month[2]), 1)
        except ValueError:
            raise _bad_date() from None
        last = calendar.monthrange(day.year, day.month)[1]
        bounds = {
            "初": (1, 10),
            "上旬": (1, 10),
            "中旬": (11, 20),
            "下旬": (21, last),
            "底": (21, last),
        }
        lo, hi = bounds.get(month[3], (1, last))
        return day.replace(day=lo), day.replace(day=hi)
    return None


_IDENTIFIER = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z][A-Za-z0-9]*(?:[-_]\d+)+(?![A-Za-z0-9_-])")


def identifiers(text: str):
    return list(dict.fromkeys(_IDENTIFIER.findall(text.upper())))


def named_documents(question, area, snapshot):
    """只在用户已授权目录中把显式文件名解析成文档 ID。未命中和重名时绝不放宽。"""
    if not re.search(
        r"\.(?:md|markdown|txt|pdf|docx|png|jpe?g)\b|\.(?:md|markdown|txt|pdf|docx|png|jpe?g)(?=[\u4e00-\u9fff])",
        question,
        re.IGNORECASE,
    ):
        return None
    # 先识别带引号的完整路径。显式文件名中的空格、前缀动作词都是名称本身的一部分。
    ext = r"\.(?:markdown|md|txt|pdf|docx|png|jpe?g)"
    pattern = re.compile(
        rf"""[《“「『"'](?P<quoted>[^《》“”「」『』"'\r\n]+?{ext})[》”」』"']"""
        rf"|(?P<bare>[\w./-][\w./ \t-]*?{ext})(?![A-Za-z0-9])",
        re.IGNORECASE,
    )
    names = list(pattern.finditer(question))
    if not names:
        return []
    sql, params = scope_sql(area.user, area.space, area.scope)
    with area.checked(snapshot) as (conn, _):
        rows = conn.execute(
            f"""WITH selected AS ({sql})
            SELECT s.document_id,s.filename,d.relative_path FROM selected s
            JOIN documents d ON d.id=s.document_id""",
            params,
        ).fetchall()
    resolved = []
    by_name = {}
    for row in rows:
        for key in ("filename", "relative_path"):
            by_name.setdefault(row[key].casefold(), set()).add(row["document_id"])
    for match in names:
        name = match["quoted"] or match["bare"]
        found = by_name.get(name.casefold())
        if not found and match["bare"]:
            # 只对无引号、未精确命中的名称解析连写的中文动作。
            name = re.sub(
                r"^(?:请|麻烦)?(?:帮我)?(?:总结|查找|查询|对比|看看|查看|打开|回顾|列出|比较|和|与|及)\s*",
                "",
                name,
            )
            found = by_name.get(name.casefold())
        if not found:
            return []
        if len(found) > 1:
            raise Problem(
                422, "file_ambiguous", "存在多个同名文件，请在资料范围中勾选要查询的版本。"
            )
        resolved.extend(found)
    return list(dict.fromkeys(resolved))


def _counts_documents(question: str) -> bool:
    """“资料清单”与“清单中的金额”需要读不同的数据。只有明确指向资料的计数才走目录。"""
    if not _CATALOG.search(question):
        return False
    if not re.search(r"数量|清单|金额|单价|总价|合计|库存|套数|件数|台数", question):
        return True
    # “按类别列清单”仍然是在查目录。材料的采购数量、花费等属于表内业务值。
    grouped_files = (
        re.search(r"按(?:文件|文档|资料|材料)?(?:类别|类型|格式|项目|月份|日期)", question)
        and re.search(r"(?:文档|文件|资料|材料|附件|日志|纪要|报告)", question)
        and re.search(r"(?:多少|几个|数量|统计|列(?:出)?清单)", question)
        and not re.search(
            r"采购|物料|原材料|用量|库存|金额|单价|总价|成本|费用|套数|件数|台数|(?:几|多少)(?:元|台|件|套|吨|个产品)",
            question,
        )
    )
    return bool(
        grouped_files
        or re.search(
            r"几份|多少份|几篇|多少篇|(?:日志|文档|文件|资料|纪要|附件|上传)(?:的)?(?:清单|数量|列表|数目)",
            question,
        )
        or re.search(
            r"(?:统计|列举|列出|多少|几个|有哪些).{0,16}(?:文档|日志|会议纪要|资料|文件)[？?。]?$",
            question,
        )
        or re.fullmatch(r"(?:显示|查看|列出|列举)?(?:清单|数量)[？?。]?", question)
    )


def _basis(context, today):
    if _DATE.search(context) or _relative(context, today):
        if _UPLOAD.search(context):
            return "uploaded_at"
        if _EVENT.search(context):
            return "business_date"
    return None


_UPLOAD_WINDOW = re.compile(
    r"(?P<when>上个?月|本月|这(?:个)?月|上周|这周|本周|昨天|前天|今天|今日|昨日"
    rf"|(?:今年|去年|前年)?{_DATE.pattern})"
    r"(?:我|本人)?(?:上传|传上来|传入|导入|补传)的"
)


def _split_upload(context, today, scope):
    """保留直接修饰上传动作的时段，再按独立的工作日筛选或在正文中查证。"""
    match = _UPLOAD_WINDOW.search(context)
    if not match:
        return context, scope
    before = context[: match.start()]
    if re.search(r"(?:到|至|[-~—～])$", before) and _DATE.search(before):
        return context, scope  # 一个上传区间，不能把末日当成独立条件。
    rest = before + "，" + context[match.end() :]
    if not (_DATE.search(rest) or _relative(rest, today)):
        return context, scope
    if _UPLOAD_WINDOW.search(rest):
        raise Problem(422, "multiple_dates", "请在筛选条件中明确上传时间范围。")
    if stamp := _DATE.search(match["when"]):
        ref = match["when"][: stamp.start()]
        if stamp[1]:
            year = int(stamp[1])
        elif ref:
            year = today.year - {"今年": 0, "去年": 1, "前年": 2}[ref]
        elif (
            scope.date_field == "uploaded_at"
            and scope.date_from
            and scope.date_to
            and scope.date_from.year == scope.date_to.year
        ):
            year = scope.date_from.year
        else:
            raise Problem(422, "multiple_dates", "同时限定两种时间时，请明确资料上传的年份。")
        try:
            start = end = date(year, int(stamp[2]), int(stamp[3]))
        except ValueError:
            raise _bad_date() from None
    else:
        start, end = _relative(match["when"], today)
    if scope.date_field == "uploaded_at":
        scope = with_dates(scope, start, end, meaning="uploaded_at")
        start, end = scope.date_from, scope.date_to
        scope = scope.model_copy(
            update={"date_field": "business_date", "date_from": None, "date_to": None}
        )
    return rest, with_upload(scope, start, end)


def parse(
    body: Question, today: date, *, intent=None, validate_only=False, date_choice=None
) -> Plan:
    """派发前与回包后共用同一套硬约束。首次校验不依赖模型，也不决定语义。"""
    semantic = intent is not None or validate_only
    operation = intent.operation if intent is not None else "topic"
    if operation == "catalog" and (identifiers(body.question) or asks_meeting(body.question)):
        # 目录没有正文编号索引。整库计数不能证实某一编号，需改走原文核验。
        operation = "topic"
    q = re.sub(r"\s+", "", body.question)
    scope = body.scope
    if _FILE_BATCH.search(q) and not (scope.batch_id or scope.document_ids):
        raise Problem(422, "batch_required", "请在资料范围中选择本次上传的批次或资料。")
    original_time = _date_context(calendar_text(q))
    time_context, scope = _split_upload(original_time, today, scope)
    meaning = _date_field(time_context, scope)
    pending_work = None
    if semantic:
        required = required_basis(time_context)
        basis = required or _basis(time_context, today)
        fixed = bool(scope.date_from or scope.date_to)
        role = intent.time if intent is not None else "selected"
        if required and fixed and required != scope.date_field:
            raise _conflict()
        if not required and (
            date_choice == "content" or (role == "content" and not attached_upload(time_context))
        ):
            # 问正文记载的计划日、截止日、是否发生，不用题中日期再缩小目录。
            time_context = ""
            basis = None
            meaning = scope.date_field
            if operation == "catalog":
                operation = "topic"
        if fixed:
            meaning = scope.date_field
        elif role in ("business_date", "uploaded_at") and not (
            scope.upload_from or scope.upload_to
        ):
            meaning = role
        if basis:
            meaning = basis
        if fixed and meaning != scope.date_field:
            # 明确的“按某字段筛选”先前已被拒绝。自然提问须两项同时满足。
            if not (validate_only or role == meaning or date_choice == "both"):
                raise DateChoiceRequired()
            if meaning == "business_date":
                scope = with_upload(scope, scope.date_from, scope.date_to)
                scope = scope.model_copy(
                    update={"date_field": meaning, "date_from": None, "date_to": None}
                )
    uploaded = meaning == "uploaded_at"
    if uploaded and ((semantic and scope.filter_days) or scope.upload_from or scope.upload_to):
        # 在已有的上传窗口中解析题面日期，返回时恢复工作范围。纯摘录也须保留两个窗口。
        pending_work = (scope.date_from, scope.date_to)
        scope = scope.model_copy(
            update={
                "date_field": meaning,
                "date_from": scope.upload_from,
                "date_to": scope.upload_to,
                "upload_from": None,
                "upload_to": None,
            }
        )
    me = any(
        _UPLOAD.search(m[1])
        for m in re.finditer(r"(?:我|本人|自己)([^，。？]{0,24})", original_time)
    )
    if re.search(r"我(?:自己)?(?:写的|撰写|参加的|创作的|记录的)", q):
        raise Problem(422, "author_unknown", "作者或参会人尚未核实，请通过资料范围筛选。")
    if semantic and me and not scope.uploaded_by_me:
        scope = scope.model_copy(update={"uploaded_by_me": True})
    if uploaded and (scope.date_from or scope.date_to) and scope.date_field != "uploaded_at":
        raise _conflict()
    if uploaded:
        scope = scope.model_copy(
            update={"date_field": meaning, "uploaded_by_me": me or scope.uploaded_by_me}
        )

    kinds = set(_KIND.findall(q))
    kind = next(iter(kinds)) if len(kinds) == 1 else None
    if kind in ("开发文档", "开发日志") or (
        not semantic and "开发" in q and not kind and _OVERVIEW.search(q)
    ):
        kind = "开发日志"
    if kind == "会议记录" or asks_meeting(q):
        kind = "会议纪要"
    if kind and scope.kind and scope.kind != kind:
        raise _conflict()
    project = re.search(r"项目[：:「《“【]([^」》”】,，。？?]{1,100})[」》”】]", q)
    if not project:
        project = re.search(
            r"项目[：:]?([A-Za-z0-9_\u4e00-\u9fff-]{1,50}?)的(?:开发日志|工作日志|资料|文档|会议纪要|文件)",
            q,
        )
    if project and scope.project and project[1] != scope.project:
        raise _conflict()
    scope = scope.model_copy(
        update={"kind": kind or scope.kind, "project": project[1] if project else scope.project}
    )

    def planned(scoped, md=None, *, action=operation, query=body.question, constrained=True):
        if pending_work is not None:
            start, end = pending_work
            scoped = scoped.model_copy(
                update={
                    "date_field": "business_date",
                    "date_from": start,
                    "date_to": end,
                    "upload_from": scoped.date_from,
                    "upload_to": scoped.date_to,
                }
            )
        return Plan(
            scoped,
            action,
            md,
            query,
            constrained=constrained,
            month_day_field=meaning if md else None,
        )

    dates = [m for m in _DATE.finditer(time_context) if m[1] or "." not in m[0]]
    month_day = None
    if dates:
        first = dates[0]
        # “5 月 3 日到 8 日”是同月区间，不能静默收窄到第一天。
        if (
            semantic
            and len(dates) == 1
            and (
                short_end := re.match(
                    r"(?:至|到|[-~—～])(\d{1,2})[日号]", time_context[first.end() :]
                )
            )
        ):
            year = int(first[1]) if first[1] else None
            if year is None:
                if scope.date_from and scope.date_to and scope.date_from.year == scope.date_to.year:
                    year = scope.date_from.year
                else:
                    raise Problem(422, "multiple_dates", "请给出完整年份或用日期范围筛选。")
            try:
                start = date(year, int(first[2]), int(first[3]))
                end = date(year, int(first[2]), int(short_end[1]))
            except ValueError:
                raise _bad_date() from None
            if end < start:
                raise _bad_date()
            scope = with_dates(scope, start, end, meaning=meaning)
            return planned(scope)
        try:
            md = (int(first[2]), int(first[3]))
            date(2000, *md)
            year_reference = re.search(r"(今年|去年|前年)$", time_context[: first.start()])
            if first[1] or year_reference:
                year = (
                    int(first[1])
                    if first[1]
                    else today.year - {"今年": 0, "去年": 1, "前年": 2}[year_reference[1]]
                )
                start = date(year, *md)
                end = start
                if len(dates) > 1:
                    second = dates[1]
                    if len(dates) > 2 or not re.fullmatch(
                        r"(至|到|[-~—～])", time_context[first.end() : second.start()]
                    ):
                        raise Problem(
                            422, "multiple_dates", "请在筛选条件中确认需要阅读的日期范围。"
                        )
                    end = date(int(second[1] or start.year), int(second[2]), int(second[3]))
                    if end < start:
                        raise _bad_date()
                scope = with_dates(scope, start, end, meaning=meaning)
            elif len(dates) == 1:
                if (scope.date_from or scope.date_to) and scope.date_field != meaning:
                    raise _conflict()
                month_day = md
                scope = scope.model_copy(update={"date_field": meaning})
            else:
                raise Problem(422, "multiple_dates", "请给出完整年份或用日期范围筛选。")
        except ValueError:
            raise _bad_date() from None
    elif relative := _relative(time_context, today):
        scope = with_dates(scope, *relative, meaning=meaning)

    if semantic:
        # 判读不允许写入查询范围、抹掉编号或自行提供检索词。
        return planned(scope, month_day)
    if _COMPARE.search(q):
        op = "compare"
    elif _OVERVIEW.search(q):
        op = "overview"
    elif (
        _counts_documents(q)
        or re.search(r"(日志|文档|文件|纪要|资料)(都)?有哪些", q)
        or (kind or scope.batch_id or scope.document_ids)
        and re.search(r"(?:日志|资料|文件|文档|纪要|这一批)[？?。]?$", q)
    ):
        op = "catalog"
    else:
        op = "topic"
    if identifiers(q) or (asks_decision(q) and op not in ("compare", "catalog")):
        op = "topic"
    terms = _DATE.sub("", q)
    terms = re.sub(
        r"(谢谢|顺便|帮我|麻烦|查一下|查下|请问|请查|搜索|告诉我|我想知道|有没有|到底|究竟|具体|分别|[？?，,。！!])",
        "",
        terms,
    )
    return planned(
        scope,
        month_day,
        action=op,
        query=terms[:2048] or q,
        constrained=op != "topic" or asks_decision(q),
    )


def matching_dates(area, snapshot, md: tuple[int, int], *, field=None) -> list[tuple[date, int]]:
    """只查可见目录的日期分布，遵守日期筛选，禁止先取正文再猜年份。"""
    sql, params = scope_sql(area.user, area.space, area.scope)
    candidates = "SELECT (s.uploaded_at AT TIME ZONE 'Asia/Shanghai')::date AS day"
    field = field or area.scope.date_field
    lo, hi = area.scope.date_from, area.scope.date_to
    if field != area.scope.date_field:
        lo, hi = area.scope.upload_from, area.scope.upload_to
    if field == "business_date":
        candidates = """SELECT s.business_date AS day UNION
          SELECT day FROM index_builds b, jsonb_to_recordset(b.metadata->'date_spans') AS d(day date)
          WHERE b.id=s.build_id"""
    with area.checked(snapshot) as (conn, _):
        rows = conn.execute(
            f"""
          WITH scoped AS ({sql})
          SELECT d.day, count(DISTINCT s.document_id) AS n
          FROM scoped s CROSS JOIN LATERAL ({candidates}) d
          WHERE extract(month FROM d.day)=%(m)s AND extract(day FROM d.day)=%(d)s
            AND d.day BETWEEN %(lo)s AND %(hi)s
          GROUP BY d.day ORDER BY d.day
        """,
            dict(
                params,
                m=md[0],
                d=md[1],
                lo=lo or date.min,
                hi=hi or date.max,
            ),
        ).fetchall()
    return [(r["day"], r["n"]) for r in rows]
