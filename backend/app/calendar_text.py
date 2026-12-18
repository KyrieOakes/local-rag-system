"""日期字面量只从题面提取。模型仅判别日期用途，不生成日历值。"""

import re

from .access import Problem

_DIGITS = "零一二三四五六七八九"
_CHINESE = re.compile(
    r"(?<![〇零一二三四五六七八九十])(?P<m>[一二三四五六七八九十]{1,2})月"
    r"(?:(?P<d>[一二三四五六七八九十]{1,3})(?=[日号]))?"
    r"(?![一二三四五六七八九十])"
)
_EXCLUDED_BASIS = re.compile(
    r"(?:不(?:要|用|必|是)?|别|无需|无需再)(?:按|以|看)(?:实际|文件|资料)?"
    r"(?:工作|业务|会议|事件|上传|传入|补传|导入)(?:日期|时间|日)(?:为准|来算|算)?"
)
_TITLE = re.compile(r"《[^《》\r\n]{1,512}》")


def _number(s):
    if "十" not in s:
        return _DIGITS.index(s) if len(s) == 1 else None
    left, right = s.split("十", 1)
    if len(left) > 1 or len(right) > 1 or "十" in right:
        return None
    return 10 * (_DIGITS.index(left) if left else 1) + (_DIGITS.index(right) if right else 0)


def _normalize(match):
    month = _number(match["m"])
    day = _number(match["d"]) if match["d"] else ""
    if month is None or day is None:
        return match[0]
    return f"{month}月{day}"


def calendar_text(question):
    # 书名中的日历字样不缩小目录，原问题完整用于检索和判读。
    text = _TITLE.sub("《标题》", re.sub(r"\s+", "", question))
    return _CHINESE.sub(_normalize, _EXCLUDED_BASIS.sub("，", text))


def required_basis(context):
    work = re.search(
        r"(?:按|仅看|只看|限定)(?:实际)?(?:工作|业务|会议|事件)(?:日期|时间|日)", context
    )
    upload = re.search(
        r"(?:按|仅看|只看|限定)(?:文件|资料)?(?:上传|传入|导入)(?:日期|时间|日)", context
    )
    if work and upload:
        raise Problem(422, "conflicting_scope", "请分别指定工作日和上传时间的筛选范围。")
    if work:
        return "business_date"
    if upload:
        return "uploaded_at"
    return None


def attached_upload(context):
    # 时间直接修饰传入动作时保留该约束，不能把上传日期当成普通正文线索。
    return bool(
        re.search(
            r"(?:[0-9](?:日|号|月)?|昨天|今天|前天|上周|本周|上个?月|本月)"
            r"(?:我|本人|自己)?(?:刚|才|曾经|已)?(?:上传|传上|补传|传的|导入的资料)",
            context,
        )
    )
