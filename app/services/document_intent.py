"""Turn an existing-document request into a purpose and a scoped operation.

Only this turn's words and the last server-side plan participate. A model may
suggest a target phrase or an operation, never document IDs, consent or scope.
"""
from __future__ import annotations

import re

from app.schemas.clarification import DocumentPlan
from app.services import field_extraction
from app.services import upload_intent as commands
from app.services.workspace import reading

_RESUME = re.compile(r"简历|履[历歷]|求职材料|个人档案|履歷|résumé|(?<![a-z])(?:cv|resume)(?![a-z])", re.I)
_APPLICATION = re.compile(r"网申|校招|求职登记|应聘登记|求职申请|招聘登记|求职表")
_FORM = re.compile(r"填.{0,8}(?:表|单|资料|信息|系统)|填报|录入|表单|按字段|填网申|报名表|登记表")
_FIELDS = re.compile(r"提取|抽取|按栏|按项|字段|制成表|做成表|表格|逐项|逐栏|分栏|摘出|抄出|"
                     r"(?:列|整理|列举|罗列|给我|看看).{0,16}(?:信息|资料|经历|明细|详情)|"
                     r"(?:个人|相关|详细|全部|所有|所有的|基本|完整)(?:资料|信息)|信息.{0,8}(?:列|整理|提炼)")
_COMPLETE = re.compile(r"所有|全部|完整|通通|都要|都给|每一?|一项不漏|不要漏|不要省|详细|详尽|具体点|全列|展开")
_SHORT = re.compile(r"简短|一句话|简要|简单|精简|只要大概|概括一下|简略")
_REVIEW = re.compile(
    r"分析|评价|面试怎么|为什么|为啥|改进|问题在哪|建议|亮点|优势|不足|匹配|对比|适合|如何|优化|"
    r"(?:做|干|负责|完成|解决|承担|学到)了?(?:些|过|的|的是)?(?:什么|啥|哪些)|效果|收获|贡献|"
    r"怎么(?:介绍|讲|改|做|实现|设计|解决|理解|推进|完成|样)"
)
_EXPERIENCE = re.compile(r"项目|实习|经历|科研|校园活动|工作内容|这段|那段")
_EXPERIENCE_POINTER = re.compile(
    r"(?:这|那)(?:段|个项目|项经历|次实习)|^面试怎么|^怎么讲|"
    r"^(?:那|具体|实际|主要|个人|我的)*(?:效果|收获|贡献)"
)
# A form may contain a question as a column heading. An explicit extraction
# instruction takes precedence over the words inside the field.
_FIELD_ONLY = re.compile(
    r"提取|抽取|字段|按栏|按项|逐项|逐栏|分栏|摘出|抄出|(?:只|仅)(?:看|列|要|需要|保留|展示)|"
    r"(?:填表|网申|校招|表格|申请表).{0,10}(?:填|录入)|"
    r"(?:列|摘录|贴出|给我).{0,18}(?:原文|原话|原句)|(?:原文|原话|原句).{0,8}(?:列|摘录|贴出)"
)
_BIND = re.compile(r"这份|那份|这张|那张|之前|刚才|前面|上次|先前|上传|给你发|发给你|发过|我的|文件|文档|资料|原件|pdf|附件|表单|当时")
_SWITCH = re.compile(r"换个(?:话题|问题)|另外问|不要看|忽略.{0,5}(?:简历|文件)|(?:不用|别|不想)(?:看|读|找|整理|提取)|"
                     r"天气|新闻|(?:怎么|如何|怎样)(?:写|制作|设计|上传|创建)(?:一份|好|个人|求职)?(?:简历|表格)|"
                     r"(?:帮我|给我|请你)(?:写|新建|生成|制作|编写)(?:一份|一个)?(?:简历|表格)|什么是(?:简历|网申)|简历模板")
_OTHER_FILE = re.compile(r"开发日志|周报|月报|会议纪要|会议记录|怎么上传|这个系统|最近上传了(?:什么|啥)|"
                         r"我刚(?:才|刚)?(?:上传|发|传)了(?:什么|啥)|另(?:一|外)(?:个|份|篇)|重新找|换一份|其他文件")
# Closed operations, open nouns. A literal filename always beats a generic type.
_NOUN = re.compile(r"合同|协议|发票|通知书|通知|订单|账单|报价单|收据|成绩单|报名表|登记表|申请表|证书|清单|推荐信|邀请函|录取信")
_NAME = re.compile(r"《([^》\n]{1,100})》|[「“]([^」”\n]{1,100})[」”]")
_LOCAL = re.compile(r"只用本地|不(?:发|传|上)(?:到)?云|不走云端|禁止外发|不调用云端|本机处理|本地处理|不要上传到")
_END = re.compile(r"(?:算了|停止|取消|结束|不用了|都不是|都不对|两个都不是|别查了|不看了)(?:吧|了)?$")
_RECENT = re.compile(r"这批|这次上传|刚(?:才|刚)?(?:给你)?(?:发|传|上传|导入)|刚才.{0,5}上传|本次上传|刚上传")
_ALL_AGAIN = re.compile(
    r"^(?:那|把|再|给我|我想看|我要|看|还是|要|请|麻烦)*+(?:全部|所有|完整|全都|整份|详细)"
    r"(?:的|信息|资料|都|内容|详细|明细|全部|列出来|给我|展示|列一下|要|呢|一下|吧|说说|版本|经历|详情|点|一点|展开)*+$"
)
_AGAIN = commands._AGAIN
_SECTION = re.compile(r"基本信息|个人信息|联系方式|姓名|手机(?:号码?)?|电话|邮箱|地址|籍贯|政治面貌|出生|年龄|学校|本科|学历|学位|专业|硕士|研究生|毕业|教育|实习|校园经历|"
                      r"工作经历|工作经验|获奖|奖项|技能|证书|证照|奖学金|求职意向|研究方向|项目(?:经历|经验|介绍|呢|都|有|列表|时间)|在校|自我评价|语言能力|科研")
_SECTION_CONTEXT = re.compile(r"原件|原文|文中|资料里|这份|这栏|一栏|那栏|网申|面试|应聘|求职|怎么(?:讲|介绍|改|填)|"
                              r"提取|抽取|列出|只列|只看|只要|只需要|展开|补充|漏了|写全|整理|还缺")
_SECTION_WORDS = re.compile(
    r"请问|请|帮我|给我|我要|我想看|我的?|你|再|那|还有|和|与|及|或者|、|的|也|都|一并|单独|只|说说|讲讲|"
    r"详细|具体|完整|全部|情况|信息|资料|内容|明细|背景|经历|证书|岗位|单位|院校|名称|号码|起止|日期|时间|"
    r"就读|读的|学的|读|学|上过|上的|填的|写的|有没有|有|是|多少|什么|哪[个里些所家年]|几[段年月次个条]|呢|吗|吧|呀"
)
_PRONOUN = re.compile(r"^(?:那[份篇段个项批些张次本里]|这份|这个|它|上面|这里|还有|里面|其中|原文|文中|简历里|刚才那|你说的|你漏|漏了|剩下|补充|有没有漏|写的|哪个|只看|只要|只列|具体来说|日期呢|时间呢|金额呢|甲方|乙方|付款|单位呢|地址呢|在哪一页|给我整理|怎么填|负责人|谁负责)")
_PLAN_PROMPT = """识别用户要在已有的一份文件上继续做什么。不要直接回答，只返回 JSON。
{"operation":"extract|question|summary|other","target":"用户原文中连续的文件名或资料类型"}
extract 表示为填表、复制、登记逐项整理信息，哪怕出现“上传”、“列出”，也不是查上传记录。
question 表示问具体内容。summary 表示概括这份文件。明确换题、创作、通用知识或无法确定用 other。
target 只写用户原话中逐字出现的目标名词，不写动作、形容词、日期、编号或问题。追问省略文档名可留空。"""


def local_only(text):
    return bool(commands._LOCAL_ONLY.search(text) or _LOCAL.search(text))


def requires_private_scope(question: str) -> bool:
    """Recognize protected requests locally even when too long to construct a plan."""
    text = commands._compact(question)
    return bool(local_only(text) or _RESUME.search(text) or _APPLICATION.search(text)
                or _FORM.search(text) or _FIELDS.search(text)
                or re.search(r"联系方式|姓名|手机号|身份证号|电子邮箱|家庭住址|教育经历|实习经历", text))


def _source_kind(text):
    """Distinguish an input document from a form to fill or a resume section."""
    for noun in _NOUN.finditer(text):
        if noun[0] in {"证书", "清单", "登记表", "报名表", "申请表"}:
            before, after = text[max(0, noun.start()-10):noun.start()], text[noun.end():noun.end()+3]
            if not (re.search(r"(?:上传|发给你|那份|这份|这个|这张|那张|原件)(?:过|的|了)?$", before)
                    or re.match(r"(?:文件|原件|里面|里|中|上)", after)):
                continue
        return noun[0]
    return ""


def _document_title(question):
    for match in _NAME.finditer(question):
        label = (match[1] or match[2]).strip()
        if not label:
            continue
        # “教育经历” and “学校、专业” can be quoted form labels.
        if _SECTION.search(label) and not _SECTION_WORDS.sub("", _SECTION.sub("", commands._compact(label))):
            continue
        return label
    return ""


def changes_document(question: str, plan: DocumentPlan) -> bool:
    """A new literal target cannot inherit a previous document's identity."""
    text = commands._compact(question)
    if _document_title(question) or commands._FILE.search(text):
        return True
    if _RESUME.search(text) and plan.kind != "resume":
        return True
    noun = _source_kind(text)
    return bool(noun and noun not in plan.topic and not any(noun in d.source for d in plan.documents))


def _section_followup(text):
    # A field name can also be part of a new topic (“学校的招聘会什么时候开始”).
    # Accept an explicit document task or an elliptical question about fields.
    return bool(_RESUME.search(text) or _FORM.search(text) or _FIELDS.search(text)
                or _FIELD_ONLY.search(text) or _SECTION_CONTEXT.search(text)
                or not _SECTION_WORDS.sub("", _SECTION.sub("", text)))


def _column_followup(text, plan):
    """Treat a short request about a displayed column as a lookup, not a new search."""
    if not plan.columns or len(text) > 50 or _REVIEW.search(text):
        return False
    key = field_extraction.column_key(text)
    return len(key) >= 2 and any(key in commands._compact(label) for label in plan.columns)


def recent_only(text):
    return bool(_RECENT.search(text) and "之前" not in text)


def _suggest(question, previous=None):
    data = {"本轮问题": question}
    if previous:
        data["上轮任务"] = {"用途": previous.objective, "操作": previous.operation, "资料类型": previous.kind}
    try:
        raw = reading.structured(_PLAN_PROMPT, data, tokens=160, quick=True)
    except Exception:
        return None, ""
    if not isinstance(raw, dict) or raw.get("operation") not in ("extract", "question", "summary"):
        return None, ""
    target = raw.get("target")
    if not isinstance(target, str) or (target and (not 2 <= len(target) <= 40 or target not in question)):
        return None, ""
    return raw["operation"], target


def _action(text, *, form=False, resume=False):
    if form or _FIELD_ONLY.search(text):
        return "extract"
    if _REVIEW.search(text):
        return "question"
    if _FIELDS.search(text) or (resume and (_SECTION.search(text) or field_extraction.experience_choice(text))):
        return "extract"
    if commands._SUMMARY.search(text) or _SHORT.search(text):
        return "summary"
    if re.search(r"里|如何|哪|多少|有没|什么|为啥|吗|是不是|怎么|几个|谁|咋样", text):
        return "question"
    if _COMPLETE.search(text):
        return "extract"
    return "locate"


def start(question, *, allow_remote):
    """Only substantive operations can preempt the ordinary upload command path."""
    text = commands._compact(question)
    if _SWITCH.search(text) or commands._BYPASS.search(text) or _END.fullmatch(text):
        return None
    title = _document_title(question)
    noun = _source_kind(text)
    named = bool(title or commands._FILE.search(text))
    form = bool(_FORM.search(text))
    fields = bool(_FIELDS.search(text))
    resume = bool(_RESUME.search(text) or (not noun and _APPLICATION.search(text) and (form or fields)))
    if not resume and not ((form or fields) and (named or noun or _BIND.search(text))):
        return None
    if (not resume and _OTHER_FILE.search(text) and not form and not re.search(r"提取|抽取|按字段", text)):
        return None
    private = local_only(text)
    topic = title or ("简历" if resume else noun or ("文件" if named else ""))
    action = _action(text, form=form, resume=resume)
    if not topic and not named and (reading.on_device() or (allow_remote and not private)):
        operation, target = _suggest(question)
        if operation and target and not re.fullmatch("文件|文档|资料|材料|信息|内容|原文|附件", target):
            topic = target
    objective = "application" if form or _APPLICATION.search(text) else "fields" if action == "extract" else "reading"
    return DocumentPlan(kind="resume" if resume else "document", topic=topic, objective=objective,
                        operation=action, detail=not _SHORT.search(text) or bool(_COMPLETE.search(text)),
                        local_only=private, last_question=question)


def reading_scope(plan):
    """Resolve a reference before reading. Never use the previous answer as evidence."""
    if plan.kind != "resume":
        return None
    question = commands._compact(plan.last_question)
    scope = field_extraction.experience_scope(question)
    if scope or not plan.last_group or not _EXPERIENCE_POINTER.search(question):
        return scope
    if not field_extraction.requested_groups(question):
        return field_extraction.experience_scope(plan.last_group)
    return None


def continue_plan(question, plan, *, allow_remote):
    """Adjust output depth without replacing the goal or reopening the library."""
    text = commands._compact(question)
    if (_SWITCH.search(text) or commands._NEW_TOPIC.search(text) or commands._BYPASS.search(text)
            or _OTHER_FILE.search(text) or recent_only(text)):
        return None
    if changes_document(question, plan):
        return None
    if plan.kind == "resume" and plan.last_group:
        ordinal = re.fullmatch(r"(?:那|再看|只看)?(第[一二三四五六七八九十两\d]{1,3}(?:个|段|项|份))(?:呢|吧)?", text)
        if ordinal and field_extraction.experience_choice(ordinal[1] + plan.last_group):
            question = text = ordinal[1] + plan.last_group
    entry = plan.kind == "resume" and field_extraction.experience_choice(text)
    # Retain the selected experience, even after a pronoun replaces its number.
    column = _column_followup(text, plan)
    prior_column = field_extraction.column_key(text) in {
        "职责", "名称", "角色", "描述", "时间", "技术栈", "单位", "岗位", "内容", "项目职责", "项目名称", "起止时间",
    }
    if (not entry and plan.kind == "resume" and len(question) <= 550
            and (prior_column or _EXPERIENCE_POINTER.search(text))):
        prior = field_extraction.experience_choice(plan.last_question)
        topics = field_extraction.requested_groups(text)
        if prior and (not topics or topics == (prior[0],)):
            question = f"第{prior[1]}段{prior[0]}，{question}"
            text, entry = commands._compact(question), prior
    review = plan.kind == "resume" and _REVIEW.search(text) and (
        _EXPERIENCE.search(text) or re.match(r"^(?:那|具体|实际|主要|个人|我的)*(?:效果|收获|贡献)", text)
    )
    if plan.kind == "resume" and _SECTION.search(text) and not (entry or column or review or _section_followup(text)):
        return None
    private = plan.local_only or local_only(text)
    detail = bool(_COMPLETE.search(text)) or not _SHORT.search(text)
    if (entry and not review) or column:
        operation = "extract"
    elif _AGAIN.fullmatch(text):
        operation = plan.operation if plan.operation != "locate" else "extract"
        detail = not _SHORT.search(text) or "太简短" in text
        original = re.sub(r" 请(?:详细展开|简短回答)。$", "", plan.last_question)
        style = " 请详细展开。" if detail else " 请简短回答。"
        question = original + style if len(original) + len(style) <= 600 else original
    elif _ALL_AGAIN.fullmatch(text):
        operation = "extract"
        # An unqualified request for everything removes any earlier section filter.
        question = "请逐项整理这份资料的完整信息。"
    elif (review or _FIELDS.search(text) or _FORM.search(text) or _RESUME.search(text) or
          (plan.kind == "resume" and _SECTION.search(text)) or _PRONOUN.search(commands.followup_body(text)) or
          commands._STANDALONE_SUMMARY.fullmatch(text)):
        operation = _action(text, form=bool(_FORM.search(text)), resume=plan.kind == "resume")
        if operation == "locate":
            operation = "question"
    elif (len(text) <= 60 and re.search(r"呢$|来着$|上次|怎么填|还缺|还差|要不要写", text)
          and (reading.on_device() or (allow_remote and not private))):
        operation, target = _suggest(question, plan)
        if not operation or (target and target not in plan.documents[0].source and target != plan.topic):
            return None
    else:
        return None
    return plan.model_copy(update=dict(last_question=question, operation=operation, detail=detail, local_only=private))
