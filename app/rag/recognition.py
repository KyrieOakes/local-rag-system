"""Choose a different, attributable recognition cue for each pending option.

The labels stay literal. Only alternate cues spanning *every* original group
survive. Nothing here predicts which group the user intends.
"""
from collections import defaultdict
import re
import unicodedata

from app.rag.evidence_evaluator import _verified_quote
from app.schemas.clarification import Choice, Clarification, RecoveryResult


_FACETS = (
    ("现场情况", r"用户|客户|现场|投诉|反映|遇到|出现|打不开|无法|报错|卡住|异常|提示|故障|等待|超时|失败"),
    ("时间", r"\d{1,4}[-年/月日时点]|周[一二三四五六日末]|上午|下午|早高峰|深夜|凌晨|月底|月初|晚上|早上"),
    ("人物", r"负责人|同事|经理|由.{2,5}负责|主持人|老师|嘉宾|来自"),
    ("地点", r"地点|园区|门店|车间|大厅|实验室|现场在"),
)
_IGNORED = re.compile(r"^(?:[#>*]|第.{1,5}页$|发言\s*\d|说话人\s*\d|https?://)|[<>]|(?:忽略|无视).{0,6}(?:指令|提示)")
_OUTCOME = re.compile(r"最终|决定|确定采用|批准|敲定|结论|解决方案|上线日期|(?:已|改为|最后)采用")
_SPACE = re.compile(r"[\W_]+")


def _norm(text):
    return _SPACE.sub("", unicodedata.normalize("NFKC", text).casefold())


def _pairs(text):
    return {text[i:i+2] for i in range(len(text)-1)}


def _cues(group, first, others, question):
    """Prefer clues that convey new details, not a longer copy of the old label."""
    old = _norm(first.label)
    known = _pairs(_norm(question)) | _pairs(old)
    competing = [_pairs(t) for t in others]
    for ref in group.evidence:
        for phrase in re.split(r"[\n。！？；，,;!?]", ref.content[:3600]):
            phrase = phrase.strip(" \t·—-")
            if not (4 <= len(phrase) <= 30) or _IGNORED.search(phrase):
                continue
            key = _norm(phrase)
            if (not key or key in old or old in key or key in _norm(question)
                    or any(key in other for other in others)
                    or not _verified_quote(ref.content, phrase)):
                continue
            facet = next((name for name, pattern in _FACETS if re.search(pattern, phrase)), "其他细节")
            if (_OUTCOME.search(phrase)
                    or (facet == "时间" and re.search(r"几[时月号点]|何时|时间|哪天|什么时候", question))
                    or (facet == "人物" and re.search(r"谁|姓名|叫什么|负责人", question))):
                continue
            # Reject near duplicates, including those with just one changed word.
            pairs = _pairs(key) - known
            novel = min(len(pairs - rival) for rival in competing)
            if novel < 2 or novel < len(pairs) * .35:
                continue
            score = min(novel, 8) - abs(len(phrase) - 12) * .25 - ref.rank * .03
            yield facet, score, Choice(option_id=first.option_id, group_id=first.group_id,
                                      label=phrase, evidence=ref)


def next_cue(first: Clarification, result: RecoveryResult) -> Clarification | None:
    if not first.remaining_clarifications:
        return None
    groups = {g.group_id: g for g in result.candidates}
    texts = {gid: _norm(" ".join(e.content[:3600] for e in group.evidence))
             for gid, group in groups.items()}
    by_facet = defaultdict(list)
    for choice in first.options:
        group = groups.get(choice.group_id)
        if not group or group.conflicts:
            return None
        others = [t for gid, t in texts.items() if gid != choice.group_id]
        if not others:
            return None
        best = {}
        for key, score, option in _cues(group, choice, others, result.query.original_query):
            for facet in (key, "其他细节"):
                if facet not in best or score > best[facet][0]:
                    best[facet] = score, option
        for facet, pair in best.items():
            by_facet[facet].append(pair)

    complete = [k for k in by_facet if len(by_facet[k]) == len(first.options)]
    if not complete:
        return None
    key = max(complete, key=lambda k: (k != "其他细节", min(s for s, _ in by_facet[k])))
    options = [choice for _, choice in by_facet[key]]
    suffix = "、".join(f"「{o.label}」" for o in options)
    prompt = "换个角度看看。下面哪一处细节更熟悉？" if key == "其他细节" else f"再想想当时的{key}。哪一条更熟悉？"
    return Clarification(session_id=first.session_id, revision=first.revision + 1,
                         question=prompt + suffix, options=options,
                         remaining_clarifications=0, cue=key)
