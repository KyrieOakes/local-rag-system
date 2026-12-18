"""按冻结原件核对行号、字符跨度和结构，索引实现不读取标注。"""

import itertools
import json
from pathlib import Path

import pytest

from backend.app.text_index import keywords, make_chunks, parse_text, source_line

ROOT = Path(__file__).resolve().parents[2]
PARSE = ROOT / "evaluation/parse"


def fixture(case_id):
    cases = json.loads((PARSE / "manifest.json").read_bytes())["cases"]
    spec = next(case for case in cases if case["id"] == case_id)
    path = PARSE / spec["path"]
    raw = path.read_bytes()
    blocks = parse_text(path.name, raw)
    verify_offsets(raw.decode("utf-8-sig"), blocks)
    verify_offsets(raw.decode("utf-8-sig"), make_chunks(blocks))
    return blocks, spec["expect"]


def verify_offsets(text, parts):
    # 为每个码点独立标注行号，CRLF 两个字符同属一行。
    rows = [row for row, line in enumerate(text.splitlines(keepends=True), 1) for _ in line]
    for part in parts:
        first = part.start_char
        last = part.end_char
        assert 0 <= first < last <= len(text)
        assert text[first:last] == part.text
        assert part.start_line == rows[first]
        assert part.end_line == rows[last - 1]
        assert source_line(part.text, part.start_line, len(part.text) - 1) == part.end_line


def test_parse_01_markdown():
    blocks, expected = fixture("PARSE-01")
    assert [b.kind for b in blocks] == [
        "heading",
        "heading",
        "list_item",
        "list_item",
        "heading",
        "code",
        "heading",
        "paragraph",
    ]
    path = []
    for block, heading in zip(
        [b for b in blocks if b.kind == "heading"], expected["headings"], strict=True
    ):
        assert block.heading_level == heading["level"]
        assert block.start_line == block.end_line == heading["line"]
        path = path[: heading["level"] - 1] + [heading["text"]]
        assert list(block.heading_path) == path
    for block, item in zip(blocks[2:4], expected["list"], strict=True):
        assert block.start_line == block.end_line == item["line"]
        assert block.text == "- " + item["text"]
        assert block.heading_path == blocks[1].heading_path
    block = blocks[5]
    code = expected["code"]
    assert [block.start_line, block.end_line] == code["lines"]
    fence = chr(96) * 3
    assert block.text == fence + code["language"] + "\n" + code["text"] + "\n" + fence
    assert block.heading_path == blocks[4].heading_path
    assert blocks[-1].text == expected["paragraph"]["text"]
    assert blocks[-1].start_line == expected["paragraph"]["line"]
    assert blocks[-1].heading_path == blocks[-2].heading_path
    assert any(chunk.text == block.text for chunk in make_chunks(blocks))


def test_parse_02_original_mixed_endings():
    blocks, expected = fixture("PARSE-02")
    for block, paragraph in zip(blocks, expected["paragraphs"], strict=True):
        assert block.kind == "paragraph"
        assert block.text.splitlines() == paragraph["text"].splitlines()
        assert [block.start_line, block.end_line] == paragraph["lines"]
    assert blocks[0].start_char == 0
    assert "\r" in blocks[1].text
    assert source_line(blocks[1].text, 3, blocks[1].text.index("其中")) == 4


def test_baseline_b_line_in_paragraph():
    raw = (ROOT / "tests/baseline/fixtures/B.md").read_bytes()
    quote = "搜索页已经增加项目筛选，性能测试尚未完成。"
    chunks = make_chunks(parse_text("B.md", raw))
    [found] = [chunk for chunk in chunks if quote in chunk.text]
    offset = found.text.index(quote)
    assert source_line(found.text, found.start_line, offset) == 3
    assert raw.decode()[found.start_char + offset :].startswith(quote)


def test_heading_nesting_closing_fences_and_ordered_list():
    text = (
        "# 章 ##\n### 子节\n1. 甲\n  续行\n2) 乙\n~~~~txt\n~~~\n# 仍在代码中\n~~~~\n## 下一节\n正文"
    )
    blocks = parse_text("日志.MARKDOWN", text.encode())
    assert [b.kind for b in blocks] == [
        "heading",
        "heading",
        "list_item",
        "list_item",
        "code",
        "heading",
        "paragraph",
    ]
    assert blocks[2].text == "1. 甲\n  续行"
    assert blocks[4].heading_path == ("章", "子节")
    assert blocks[4].end_line == 9
    assert blocks[-1].heading_path == ("章", "下一节")
    verify_offsets(text, blocks)
    [plain] = parse_text("日志.TXT", text.encode())
    assert plain.kind == "paragraph"
    assert plain.heading_path == ()


def test_unclosed_fence_does_not_invent_a_heading():
    text = "# 标题\r\n~~~\r\n# 示例\r\n"
    heading, code = parse_text("a.md", text.encode())
    assert heading.kind == "heading"
    assert code.kind == "code"
    assert code.end_line == 3


def test_setext_and_atx_heading_paths():
    text = "青禾项目\r\n===\r\n\r\n联调\r\n---\r\n\r\n### 进度 ###\r\n记录"
    blocks = parse_text("sample.md", text.encode())
    assert [b.heading_level for b in blocks] == [1, 2, 3, 0]
    assert blocks[-1].heading_path == ("青禾项目", "联调", "进度")
    assert blocks[0].end_line == 2
    verify_offsets(text, blocks)


def test_high_overlap_always_extends_past_previous_sentence():
    text = "甲乙丙丁戊己庚辛。" + "甲" * 30
    chunks = make_chunks(parse_text("a.md", text.encode()), target=10, overlap=0.9)
    assert all(right.end_char > left.end_char for left, right in itertools.pairwise(chunks))
    assert chunks[-1].end_char == len(text)


@pytest.mark.parametrize("raw", [b"", b" \n\r\t", b"\xff", b"ab\0cd"])
def test_no_index_for_invalid_text(raw):
    with pytest.raises(ValueError):
        parse_text("notes.txt", raw)


def test_only_known_formats_and_one_document_at_a_time():
    with pytest.raises(ValueError):
        parse_text("sample.pdf", b"abc")
    with pytest.raises(ValueError):
        make_chunks(parse_text("a.txt", b"a") + parse_text("b.txt", b"b"))


def test_sentence_boundaries_overlap_and_lossless_location():
    text = "甲乙丙丁。戊己庚辛。壬癸子丑。寅卯辰巳。\r\n\r\n新一段。"
    blocks = parse_text("中文.txt", text.encode())
    chunks = make_chunks(blocks, target=12)
    assert chunks[0].text == "甲乙丙丁。戊己庚辛。"
    assert all(0 < c.token_count <= 12 for c in chunks)
    verify_offsets(text, chunks)
    overlap = make_chunks(blocks, target=10, overlap=0.1)
    assert overlap[0].end_char - overlap[1].start_char == 1
    verify_offsets(text, overlap)
    fixed = make_chunks(blocks, target=12, strategy="fixed")
    assert fixed[0].text == text[:12]
    verify_offsets(text, fixed)


@pytest.mark.parametrize("target", [1, 2, 5, 31, 300])
@pytest.mark.parametrize("strategy", ["fixed", "structure"])
def test_spans_cover_all_nonblank_source_in_order(target, strategy):
    text = "  \n # 简报\r\n\r\n" + ("🙂很长的段落。 API-204 编号。\r\n" * 13)
    text += "\r\n## 后记\r\n- 再次确认\n\n~~~\n标题：# 演示\n~~~\n"
    blocks = parse_text("a.md", text.encode())
    chunks = make_chunks(blocks, target=target, overlap=0.1, strategy=strategy)
    verify_offsets(text, chunks)
    end = 0
    for chunk in chunks:
        assert not text[end : chunk.start_char].strip()
        assert end < chunk.end_char
        assert chunk.text.strip()
        assert 0 < chunk.token_count <= target
        end = chunk.end_char
    assert not text[end:].strip()


@pytest.mark.parametrize(
    "params", [{"target": 0}, {"overlap": -1}, {"overlap": 1}, {"strategy": "other"}]
)
def test_chunk_configuration_rejected(params):
    with pytest.raises(ValueError):
        make_chunks(parse_text("a.md", b"x"), **params)


def test_keywords_identifiers_normalization_and_chinese():
    words = keywords("沙箱联调 API-204、ＡＰＩ-２０４, 3.5 秒。")
    assert words.count("api-204") == 2
    assert {"沙箱", "联调", "3.5", "秒"}.issubset(words)
    assert "调a" not in words
    assert keywords(" \n，。-") == []
