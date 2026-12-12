"""Conservative checks for a paraphrase of one or more literal excerpts.

This is a lexical safety net, not a semantic entailment model. A failed check
discards the paraphrase, never the independently verified citations.
"""
import re
import unicodedata

PROVISIONAL = re.compile(r"建议|提议|提案|拟[定于]|计划|预计|考虑|待定|待批|暂定|尚未|暂未|未定|未通过|未确认|未批准|没有最终|有望|可能|希望|想要|想鼓励")
DECIDED = re.compile(r"最终|最后(?:确定|决定|采用)|已经?(?:通过|确定|批准|采用|完成|实施|上线)|敲定|确认采用|决定|确定[为在于了]|正式")
NEGATED = re.compile(
    r"并非|(?:并|尚|暂|从)?未(?:能|获|被|有|定|确认|确定|通过|批准|采用|实施|决定|完成|上线|"
    r"核查|核对|修正|修复|参与|负责|执行|开展|验收|验证|落实|实现|解决|提交)|"
    r"没有|取消|否决|拒绝|不(?:会|是|能|再|要|采用|通过|批准|同意|考虑|支持|建议)"
)
_QUOTE_REQUEST = re.compile(
    r"原话|逐字|原文怎么|原文是|照原文|直接引用|(?:看|给我|贴出|摘录|只要|引用|抄出)(?:一下)?原文|"
    r"原句(?:怎么|是|给我)|\b(?:verbatim|exact words|direct quote)\b", re.I
)
_AVOID_QUOTE = re.compile(
    r"(?:(?<![分特区])别|不要|不用|无需|不必|不需要|不想)(?:再|直接|照搬|复制|抄|引用|看|贴|给我|用|输出|重复|逐字){0,4}$"
    r"|\b(?:not|without|avoid|no)\s+$", re.I
)
_BULLET = re.compile(r"^(?:[•●‣▪◦·][ \t]*|[-*+][ \t]+)")
_TIME = re.compile(r"(?:上上|下下|上|下|这|本)?(?:周|星期|礼拜)[一二三四五六日天末]|"
                   r"今天|明天|昨天|前天|后天|今晚|明早|上午|下午|凌晨|傍晚|中午|晚上|"
                   r"(?:[今明去后前]年|[上下本]个?月)|"
                   r"[零〇一二三四五六七八九十两\d]+点(?:半|[一三]刻|[零一二三四五六七八九十两\d]+分)?")


def requests_quote(question: str) -> bool:
    """A request to avoid quoting should still get an explanation."""
    for match in _QUOTE_REQUEST.finditer(question):
        if not _AVOID_QUOTE.search(question[:match.start()]):
            return True
    return False


def prose(text: str) -> str:
    """Drop a decorative list marker only from generated prose, never a citation."""
    clean = _BULLET.sub("", text.strip())
    return "" if re.search("[•●‣▪◦]", clean) else clean


def copied_passage(text: str, quotes: list[str]) -> bool:
    """Do not ask for a synonym just to vary a short name, date or direct fact."""
    compact = re.sub(r"[\W_]", "", text)
    return len(compact) >= 20 and compact in re.sub(r"[\W_]", "", "".join(quotes))


def preserves_times(text: str, basis: str) -> bool:
    return set(_TIME.findall(text)).issubset(_TIME.findall(basis))


_CARDINAL = r"[\d零〇一二两三四五六七八九十百千万亿]+"
_COUNT = re.compile(
    r"(?<![A-Za-z\d零〇一二两三四五六七八九十百千万亿])"
    r"(?:(?P<qualifier>不超过|不少于|至少|至多|最多|最少|超过|不到|不足|(?:大?约|大概)[有为]?|近|第|[+-])[ \t]*)?"
    rf"(?P<number>{_CARDINAL}(?:[ \t]*[.到至~—-][ \t]*{_CARDINAL})?)"
    r"[ \t]*(?P<unit>(?:多|余)?(?:个月|[个处项件条次份段位名场座家台篇轮套笔例所组张])(?:左右|以内|以上|以下)?)"
)
_DIGITS = str.maketrans("零〇一二两三四五六七八九", "001223456789")


def _count_key(match: re.Match) -> tuple:
    # Only convert unambiguous small cardinals. Keep ranges, approximations
    # and large/colloquial numbers literal instead of guessing their value.
    value = match["number"]
    if re.fullmatch(r"[零〇一二两三四五六七八九]|[二三四五六七八九]?十[一二三四五六七八九]?", value):
        digits = value.translate(_DIGITS)
        if "十" in digits:
            tens, _, ones = digits.partition("十")
            digits = (tens or "1") + (ones or "0")
        value = digits
    # The hedge can follow the noun, e.g. 五处入口左右.
    after = re.match(r"[\u3400-\u9fff]{1,6}(左右|上下|以内|以上|以下)", match.string[match.end():match.end() + 8])
    return match["qualifier"], value, match["unit"], after[1] if after else None


def _count_subject(match: re.Match) -> set[str]:
    # Local nouns distinguish two counts with the same classifier even when
    # the model reverses the clauses (三处入口 / 两处错误标注).
    tail = match.string[match.end():match.end() + 6].lstrip()
    word = re.match(r"[\u3400-\u9fff]+", tail)
    if word:
        noun = re.split(r"[和与及并或]", word[0])[0]
        return {noun[i:i+2] for i in range(max(1, len(noun) - 1))} - {""}
    return {match.string[max(0, match.start() - 2):match.start()]} - {""}


def quantity_comparison(answer: str, quote: str) -> tuple[str, str] | None:
    """Align verified counts to the source spelling for numeric checks only."""
    answer, quote = (unicodedata.normalize("NFKC", s) for s in (answer, quote))
    if answer == quote:
        return answer, quote
    evidence = list(_COUNT.finditer(quote))
    used = set()
    parts, start = [], 0
    for claimed in _COUNT.finditer(answer):
        units = [m for m in evidence if m["unit"] == claimed["unit"]]
        subject = _count_subject(claimed)
        scores = {m: len(subject & _count_subject(m)) for m in units}
        best = max(scores.values(), default=0)
        if not best and claimed[0] in {"一个", "一份", "一件", "一段", "一次", "一项", "一位"}:
            continue  # Generic framing, e.g. 一份工作, is not a new measurement.
        candidates = [m for m in units if scores[m] == best]
        if {_count_key(m) for m in candidates} != {_count_key(claimed)}:
            return None
        source = next((m for m in candidates if m not in used), None)
        if not source:
            return None
        used.add(source)
        parts.extend((answer[start:claimed.start()], source[0]))
        start = claimed.end()
    return "".join(parts) + answer[start:], quote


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
    if not preserves_times(text, evidence):
        return False
    comparison = quantity_comparison(text, evidence)
    if comparison is None:
        return False
    clean, basis = comparison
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
