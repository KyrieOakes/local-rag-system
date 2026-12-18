"""解析和切块使用去掉开头 UTF-8 BOM 的原文。字符范围左闭右开，行号从 1 起。"""

import re
import unicodedata
from array import array
from bisect import bisect_right
from dataclasses import dataclass, field
from itertools import islice
from pathlib import PurePath

_BREAK = re.compile(r"\r\n?|\n")
_LINE = re.compile(r"([^\r\n]*)(?:\r\n?|\n|$)")
_HEADING = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*)|$)")
_SETEXT = re.compile(r" {0,3}(=+|-+)[ \t]*")
_LIST = re.compile(r"[ \t]*(?:[-+*]|\d{1,9}[.)])(?:[ \t]+|$)")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
# 估算单位为连续 1 至 4 个英文、数字或空格，一个换行，或单个其他字符。
_UNIT = re.compile(r"[A-Za-z0-9]{1,4}|[ \t]{1,4}|\r\n|.", re.DOTALL)
_TERM = re.compile(r"[a-z0-9]+(?:[-_.][a-z0-9]+)*|[^\W\d_a-z]+|\d+")


@dataclass(frozen=True, slots=True)
class Block:
    text: str
    kind: str
    start_line: int
    end_line: int
    start_char: int
    end_char: int
    heading_path: tuple[str, ...]
    heading_level: int = 0
    # 仅用于合并片段时无损还原段间换行与空白，不计入片段或标题。
    gap_before: str = field(default="", repr=False)
    # 二进制原件每个定位块有独立锚点。文本保留原有的同章节合并行为。
    anchor: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class Chunk(Block):
    token_count: int


def source_line(text: str, start_line: int, offset: int) -> int:
    """将片段内某字符的下标还原成原文行号。CRLF 只计一次。"""
    if not 0 <= offset < len(text) or start_line < 1:
        raise ValueError("原文位置超出范围")
    return start_line + sum(
        1 for match in _BREAK.finditer(text, 0, offset + 1) if match.end() <= offset
    )


def parse_text(filename: str, raw: bytes) -> list[Block]:
    suffix = PurePath(filename).suffix.lower()
    if suffix not in {".md", ".markdown", ".txt"}:
        raise ValueError("仅支持 Markdown 和 TXT")
    text = raw.decode("utf-8-sig")
    if not text.strip() or "\x00" in text:
        raise ValueError("正文为空或包含空字节")

    markdown = suffix != ".txt"
    blocks: list[Block] = []
    headings: list[tuple[int, str]] = []
    kind = ""
    fence = ""
    first = last = start = end = 0

    def flush():
        nonlocal kind
        if kind:
            previous = blocks[-1].end_char if blocks else 0
            blocks.append(
                Block(
                    text[start:end],
                    kind,
                    first,
                    last,
                    start,
                    end,
                    tuple(label for _, label in headings),
                    headings[-1][0] if kind == "heading" else 0,
                    text[previous:start],
                )
            )
            kind = ""

    def finish_heading(level: int, title: str):
        nonlocal kind
        while headings and headings[-1][0] >= level:
            headings.pop()
        headings.append((level, title))
        kind = "heading"
        flush()

    for number, match in enumerate(_LINE.finditer(text), 1):
        if not match[0]:  # 正则末尾的空匹配
            break
        line = match[1]
        if fence:
            last, end = number, match.end(1)
            if re.fullmatch(r" {0,3}" + fence[0] + "{" + str(len(fence)) + r",}[ \t]*", line):
                flush()
                fence = ""
            continue
        if not line.strip():
            flush()
            continue
        if markdown and kind == "paragraph" and (marker := _SETEXT.fullmatch(line)):
            title = " ".join(text[start:end].splitlines()).strip()
            last, end = number, match.end(1)
            finish_heading(1 if marker[1][0] == "=" else 2, title)
            continue
        heading = _HEADING.fullmatch(line) if markdown else None
        opening = _FENCE.fullmatch(line) if markdown else None
        if opening and opening[1][0] == "`" and "`" in opening[2]:
            opening = None
        item = markdown and _LIST.match(line)
        if heading or opening or item:
            flush()
        if not kind:
            start, first = match.start(), number
            kind = "paragraph"
        last, end = number, match.end(1)

        if heading:
            title = (heading[2] or "").strip()
            # 只有空白后的井号才是标题结束标记。保留 C# 等字面标题。
            prefix = title.rstrip("#")
            finish_heading(
                len(heading[1]), prefix.rstrip() if not prefix or prefix[-1].isspace() else title
            )
        elif opening:
            fence, kind = opening[1], "code"
        elif item:
            kind = "list_item"
    flush()
    return blocks


def _sections(blocks: list[Block], fixed: bool):
    """结构切块只合并同章节的相邻正文，列表、标题和代码独立保留。"""
    first = blocks[0]
    for i, block in enumerate(blocks[1:], 1):
        if not fixed and (
            first.kind != "paragraph"
            or block.kind != "paragraph"
            or first.heading_path != block.heading_path
            or first.anchor != block.anchor
        ):
            yield first, blocks[i - 1].end_char
            first = block
    yield first, blocks[-1].end_char


def _cut(tokens: list[re.Match], target: int, kind: str, shared: int) -> int:
    if len(tokens) <= target:
        return len(tokens)
    if kind != "fixed":
        # 长段优先在后半段的自然边界切断，找不到时才硬切。
        for count in range(target, max(target // 2, shared), -1):
            token = tokens[count - 1][0]
            if token in ("\n", "\r", "\r\n") or (kind != "code" and token in "。！？；!?;"):
                return count
    return target


def make_chunks(
    blocks: list[Block], *, target: int = 300, overlap: float = 0.0, strategy: str = "structure"
) -> list[Chunk]:
    """在单份原件内切块。重叠按本地估算单位计算，不能跨结构边界。"""
    if (
        not isinstance(target, int)
        or target < 1
        or not 0 <= overlap < 1
        or strategy not in ("structure", "fixed")
    ):
        raise ValueError("切块目标、重叠比例或策略无效")
    if not blocks:
        return []
    cursor = 0
    for block in blocks:
        cursor += len(block.gap_before)
        if cursor != block.start_char or cursor + len(block.text) != block.end_char:
            raise ValueError("片段必须来自同一原件，且保持原文顺序")
        cursor = block.end_char
    source = "".join(b.gap_before + b.text for b in blocks)
    lines = array("I", [0])
    lines.extend(m.end() for m in _BREAK.finditer(source))
    chunks: list[Chunk] = []
    fixed = strategy == "fixed"
    shared = int(target * overlap)
    for first, stop in _sections(blocks, fixed):
        pos = first.start_char
        kind = "fixed" if fixed else first.kind
        while pos < stop:
            tokens = list(islice(_UNIT.finditer(source, pos, stop), target + 1))
            count = _cut(tokens, target, kind, shared)
            end = tokens[count - 1].end()
            excerpt = source[pos:end]
            if excerpt.strip():
                chunks.append(
                    Chunk(
                        excerpt,
                        kind,
                        bisect_right(lines, pos),
                        bisect_right(lines, end - 1),
                        pos,
                        end,
                        () if fixed else first.heading_path,
                        0 if fixed else first.heading_level,
                        token_count=count,
                        anchor=first.anchor,
                    )
                )
            if end == stop:
                break
            pos = tokens[count - shared - 1].end()
    return chunks


def keywords(text: str) -> list[str]:
    """中日韩文字保留相邻双字及单字。英文标识、版本号和小数维持整词。"""
    normalized = unicodedata.normalize("NFKC", text).casefold()
    terms = []
    for match in _TERM.finditer(normalized):
        word = match[0]
        if word.isascii() or word.isdigit():
            terms.append(word)
        else:
            terms.extend(word)
            terms.extend(word[i : i + 2] for i in range(len(word) - 1))
    return terms
