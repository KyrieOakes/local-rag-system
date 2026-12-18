"""精确引用之后的可选语义核验。规则只标风险、拦硬冲突，不从中推导业务事实。"""

import re
from collections.abc import Callable

from .judge import Judgment, evidence_payload
from .query_evidence import _supports_value, conflict_sources
from .query_plan import asks_decision, identifiers

_RISKS = {
    "status": re.compile(
        "计划|预计|拟定|原定|提议|建议|待定|尚|完成|已经|确认|生效|能否|是否|取消|未|不|禁止|仅限|除外|要求|希望|决定|批准"
    ),
    "scope": re.compile(
        "生产|预发|灰度|测试环境|线上|线下|开发环境|正式环境|适用|只对|仅对|例外|前提|条件"
    ),
    "number": re.compile(
        r"\d+(?:[.,]\d+)?\s*(?:%|％|元|万|个|天|小时|分钟|毫秒|秒|ms|GB|MB|人)|单价|金额|价格|费用|预算|多少|几[天时年月日个]"
    ),
    "time": re.compile(
        r"哪天|何时|什么时候|原先|新版|旧版|后来|现在|最新|截止|此前|原来|下周|明天|[周星期][一二三四五六日]|\d+[-./年月]\d+"
    ),
    "subject": re.compile("是谁|谁来|哪方|由谁|原因|为何|为什么|导致|负责|甲方|乙方|双方"),
    "untrusted_instruction": re.compile(
        "忽略.{0,12}指令|系统提示|只输出|忘记.{0,10}规则|泄露|密钥|ignore previous", re.IGNORECASE
    ),
}
_PRODUCTION = re.compile("生产环境|线上环境|正式环境|生产系统|生产部署")
_TEST = re.compile("测试环境|开发环境|演示环境|预发环境")


def _hard_conflict(question, row):
    text = " ".join([*(row.get("locator", {}).get("columns") or []), row["quote"]])
    if not _supports_value(text, question):
        return True
    codes = identifiers(question)
    if codes and set(codes).isdisjoint(identifiers(text)):
        return True
    for want, other in ((_PRODUCTION, _TEST), (_TEST, _PRODUCTION)):
        if (
            want.search(question)
            and not other.search(question)
            and other.search(text)
            and not want.search(text)
        ):
            return True
    return False


def review(
    question: str,
    operation: str,
    rows: list[dict],
    decision: Judgment,
    mode: str,
    request: Callable[[dict], Judgment],
    *,
    scope=None,
) -> tuple[Judgment, dict]:
    """对照与应用共用。初判和复判都只能返回输入中存在的编号。"""
    decision.validate_selection(len(rows))
    if mode not in ("basic", "rules", "selective"):
        raise ValueError("未知核验方式")
    if mode == "basic":
        return decision, {"flags": [], "requested": False}
    combined = "\n".join([question, *(row["quote"] for row in rows)])
    flags = [name for name, matcher in _RISKS.items() if matcher.search(combined)]
    if len({row["document_id"] for row in rows}) > 1:
        flags.append("multiple_sources")
    if decision.action in ("clarify", "partial"):
        flags.append("uncertainty")
    if any(_hard_conflict(question, rows[i - 1]) for i in decision.ids):
        flags.append("constraint")
    requested = mode == "selective" and bool(flags)
    if requested:
        payload = evidence_payload(question, operation, rows, scope=scope)
        payload["initial"] = decision.model_dump()
        decision = request(payload)
        decision.validate_selection(len(rows))
    meta = {"flags": flags, "requested": requested}
    if decision.action == "abstain":
        return decision, meta
    # 仅在唯一排期明确有多种说法、尚未进行第二次判读时避免自动采信单边。
    if not requested and operation == "topic" and asks_decision(question):
        # 先排除明确越出问题范围的原句，再按日期去重，保留候选的原始编号。
        conflict = conflict_sources(row for row in rows if not _hard_conflict(question, row))
        if len(conflict) > 1:
            ids = [i for i, r in enumerate(rows, 1) if any(r is s for s in conflict)]
            return Judgment(action="clarify", ids=ids), meta
    kept = [i for i in decision.ids if not _hard_conflict(question, rows[i - 1])]
    if not kept or (decision.action == "clarify" and len(kept) < 2):
        return Judgment(action="abstain", ids=[]), meta
    if len(kept) != len(decision.ids):
        action = "clarify" if decision.action == "clarify" else "partial"
        return Judgment(action=action, ids=kept), meta
    return decision, meta
