"""Conservative checks for a paraphrase of one or more literal excerpts.

This is a lexical safety net, not a semantic entailment model. A failed check
discards the paraphrase, never the independently verified citations.
"""
import re
import unicodedata

PROVISIONAL = re.compile(r"建议|提议|提案|拟[定于]|计划|预计|考虑|待定|待批|暂定|尚未|暂未|未定|未通过|未确认|未批准|没有最终|有望|可能|希望|想要|想鼓励")
DECIDED = re.compile(r"最终|最后(?:确定|决定|采用)|已经?(?:通过|确定|批准|采用|完成|实施|上线)|敲定|确认采用|决定|确定[为在于了]|正式")
NEGATED = re.compile(r"并非|(?:并|尚|暂|从)?未(?:能|获|被|有|定|确认|确定|通过|批准|采用|实施|决定|完成|上线)|没有|取消|否决|拒绝|不(?:会|是|能|再|要|采用|通过|批准|同意|考虑|支持|建议)")
_NUMBER = re.compile(
    r"[+-]?\d+(?:[.,:/-]\d+)*(?:%|万元|亿元|万|亿|元|年|月|日|号|倍|天|人|点|时|分|秒)?"
    r"|[零〇一二三四五六七八九十百千两半]+(?:万元|亿元|年|月|日|号|倍|天|人|点|时|分|秒)"
    r"|(?:今|明|去|后|前)年|(?:上|下|本)个?月"
)
_IDENTIFIER = re.compile(r"[a-zA-Z][a-zA-Z0-9._-]*")
_HAN = re.compile(r"[\u3400-\u9fff]+")
# Allow neutral Chinese connective words around literal names, terms and values.
_FRAME = re.compile(
    r"^那[个次场部]|成为|他们|我们|根据|材料|会议|记录|会上|当时|这次|这场|这部|提到|提及|讨论|表示|认为|其中|"
    r"具体|即|也就是|场景|原话说|最后|主要|分别|可以|看出|选择|选用|选在|采用|定在|方案|项目|问题|答案|"
    r"时间|名为|名字|名称|叫做|称为|关键词|比喻|描述|两个|一个|进行|这个|角度|"
    r"[说问对的是为于了在与和及或有将把叫从中这该选指用到个由]"
)


def _supported_terms(text: str, basis: str) -> bool:
    # Chinese has no word spaces. Allow adjacent attested terms to be joined
    # without requiring the new bigram across their boundary to occur verbatim.
    for fragment in _FRAME.split(text):
        for word in _HAN.findall(fragment):
            if word in basis:
                continue
            ends = {0}
            for end in range(2, len(word) + 1):
                if any(word[start:end] in basis for start in ends if end - start >= 2):
                    ends.add(end)
            if len(word) not in ends:
                return False
    return True


def supported_text(text: str, quotes: list[str], question: str) -> bool:
    """Check each statement only against its own citations, not other statements."""
    if len(text) < 2 or len(text) > 180 or re.search(r"[\r\n<>]|https?://|\]\(", text):
        return False
    evidence = " ".join(quotes)
    # A quote cannot be used to turn a hypothetical outcome into a decision.
    if bool(NEGATED.search(evidence)) != bool(NEGATED.search(text)):
        return False
    if PROVISIONAL.search(evidence) and not PROVISIONAL.search(text):
        return False
    if DECIDED.search(text) and not DECIDED.search(evidence):
        return False
    clean = unicodedata.normalize("NFKC", text)
    basis = unicodedata.normalize("NFKC", evidence)
    for pattern in (_NUMBER, _IDENTIFIER):
        if set(pattern.findall(clean)) - set(pattern.findall(basis)):
            return False
    if clean in basis:
        return True
    if not _supported_terms(clean, basis + " " + question):
        return False
    # The question may supply the topic, but it cannot supply the entire answer.
    return any(clean[i:i+2] in basis and clean[i:i+2] not in question
               for i in range(len(clean)-1) if re.fullmatch(r"\w{2}", clean[i:i+2]))
