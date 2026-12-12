"""Explicit facts shared by timeline and conversational review.

Only compare named fields. A later file, by itself, is not a correction.
"""
from dataclasses import dataclass
from datetime import date
import re


_DAY = re.compile(r"(?<!\d)(\d{4})(?:年|[-/.])(\d{1,2})(?:月|[-/.])(\d{1,2})(?!\d)日?")
_EXPLICIT = re.compile(r"(?:延期|推迟|延后|变更|更改|调整|改|提前|改任)(?:至|为|到)|接替|取代|更正为")
_UNCERTAIN = re.compile(r"建议|预计|提议|计划|拟于|尚未|暂定|待定|尚无|考虑|暂未|待确认|是否|希望|不确定|没有|可能|如果|假如|未确定|不再|不是|并非|尚待|暂由|暂时|未确认|没定|未决定|取消|反对|否决|[？?]")
_LEAD = re.compile(
    r"(?P<field>(?:验收|产品|技术|实施|项目|交付|测试|研发|业务|运维)?负责人|创始人)"
    r"(?:的名字)?(?:(?:仍然|依然|仍|还|继续)(?:是|为|由)|是|为|叫做?|调整为|由|更改为|改为|变更为|更正为|[:：])?\s*"
    r"(?P<name>[\u3400-\u9fff]{2,4}?)(?=[\s、。！,.，；;：:）)]|$|有请|女士|老师|先生|负责|担任)"
)
_LAUNCH = re.compile(r"上线(?:日期|时间|日)?(?:已经?|将)?(?:定于|定在|是|为|改为|调整至|延期至|推迟到|延后至|提前至|确定为|确定在|[:：])?\s*$")


@dataclass(frozen=True)
class Fact:
    field: str
    value: str
    change: bool = False


def iso_date(text: str) -> str | None:
    match = _DAY.search(text)
    if match:
        try:
            return date(*map(int, match.groups())).isoformat()
        except ValueError:
            return None
    return None


def facts(line: str):
    if _UNCERTAIN.search(line):
        return
    for match in _LEAD.finditer(line):
        name = match["name"]
        if re.search(r"已|应该|昨天|提出|还|会议|确认|表示|需要|通知|负责|是谁|确定|待定|沟通|签字|说明|汇报|讨论|计划|安排|待确认|候选|另行|未定|未知|空缺|不详|缺失|待选|暂无|待指定|尚待", name):
            continue
        # Avoid interpreting sentences such as “负责人审核” as names.
        if match["field"] != "创始人" and match.start("name") == match.end("field"):
            continue
        yield Fact(match["field"], name, bool(_EXPLICIT.search(match[0])))
    dates = list(_DAY.finditer(line))
    for match in reversed(dates):
        before = line[:match.start()]
        after = line[match.end():]
        if (_LAUNCH.search(before) or re.match(r"\s*(?:正式)?上线", after)
                or ("上线" in before and _EXPLICIT.search(before[-8:]))):
            value = iso_date(match[0])
            if value:
                yield Fact("上线日期", value, bool(_EXPLICIT.search(before[-14:])))
            break


def conflict_in_answer(question, citations):
    """Compare literal spans within one verified group only."""
    if len(citations) < 2 or len({c.group_id for c in citations}) > 1:
        return None
    by_key = {}
    for citation in citations:
        for fact in facts(citation.quote):
            if fact.field == "创始人":
                # Two founders on a panel can be different people. Require an
                # organisation or other shared anchor in the question and quotes.
                prefix = citation.quote.split("创始人")[0]
                anchors = {prefix[i:i+4] for i in range(len(prefix)-3) if prefix[i:i+4] in question}
                if not anchors or "创始人" not in question:
                    continue
                keys = [(fact.field, a) for a in sorted(anchors)]
            elif fact.field in question or (fact.field == "上线日期" and "上线" in question):
                keys = [(fact.field, "")]
            else:
                continue
            for key in keys:
                values = by_key.setdefault(key, {})
                values[fact.value] = citation
                if len(values) == 2:
                    return fact.field, values
    return None
