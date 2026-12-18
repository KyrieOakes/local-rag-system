"""原件、有效版本、时间片段和完整原句一起核验。全篇阅读与节选分开计算。"""

import re

from .index_checks import InvalidBuild, location, verified_source
from .query_plan import identifiers
from .search_scope import chunk_date_sql, heading_path_sql, scope_sql

_NOTE = re.compile(
    r"^(?:日期|工作日期|业务日期|会议日期|类型|项目|作者|时间)\s*[:：]|^(?:\d{4}[-年./])?\d{1,2}[-月./]\d{1,2}(?:日|号|\s|$)"
)
_LINE = re.compile(r"[^\r\n]+")
_TIME = re.compile(
    r"(?:(?:这|本|上|下)(?:个)?)?(?:星期|周|礼拜)[一二三四五六日天1-7]|(?:\d{4}[年.-])?\d{1,2}[月.-]\d{1,2}[号日]?|[今明后]天"
)
_SCHEDULE = re.compile("上线|排期|发布|原定|计划|建议|改到|改为|调整|延期|顺延|交付|投产|定于|推迟")
_SKIP = re.compile(r"^\s*(?:\x60{3}|~~~|[-=| :]{3,}$)")
_CUE = re.compile("上线|排期|调整|发布|建议|原定|计划|交付|投产|改为|改到")
_MAX_QUOTE = 1200


def public_document(doc):
    return {
        key: str(doc[key]) for key in ("document_id", "version_id", "build_id", "filename", "title")
    }


def _ocr_ranges(blocks, chunks, selected, codes):
    """编号只在同图、同列的短记录中向下关联，所有行必须通过同一查询范围。"""
    visible = {
        c["block_ordinal"] for c in chunks if c["body"] == blocks[c["block_ordinal"] - 1]["text"]
    }
    targets = {c["block_ordinal"] for c in chunks if c["ordinal"] in selected}
    pictures = {}
    for b in blocks:
        if b["kind"] != "ocr":
            continue
        pos = b["locator"]
        key = (pos.get("page"), pos.get("region"), pos.get("figure"))
        if key[1] or key[2]:
            pictures.setdefault(key, []).append(b)
    linked = {}
    for rows in pictures.values():
        if len(rows) > 8 or sum(len(identifiers(b["text"])) for b in rows) != 1:
            continue
        for i, first in enumerate(rows):
            n = first["ordinal"]
            if n not in targets or n not in visible or codes.isdisjoint(identifiers(first["text"])):
                continue
            # 仅短标识行可以带下文。完整句或横排并列的另一条记录独立核对。
            if len(first["text"]) > 48 or re.search(r"[。！？；]", first["text"]):
                continue
            prior = first
            for offset, other in enumerate(rows[i + 1 : i + 3], 1):
                here, there = prior["locator"], other["locator"]
                if (
                    other["ordinal"] != n + offset
                    or other["ordinal"] not in visible
                    or here.get("column") != there.get("column")
                    or here.get("paragraph") != there.get("paragraph")
                    or here["bbox"][1] >= there["bbox"][1]
                    or abs(here["bbox"][0] - there["bbox"][0]) > 0.18
                    or _NOTE.search(other["text"])
                    or len(other["text"]) > 180
                ):
                    break
                prior = other
                linked[n] = other["ordinal"]
    return linked


def _original(area, snapshot, doc, ordinals, codes):
    sql, params = scope_sql(area.user, area.space, area.scope)
    params.update(build=doc["build_id"])
    extra = ""
    if ordinals is not None:
        extra = "AND c.ordinal=ANY(%(ordinals)s::int[])"
        params.update(ordinals=ordinals)
        if codes:
            extra = "AND (c.ordinal=ANY(%(ordinals)s::int[]) OR (c.block_ordinal IS NOT NULL AND c.ordinal=ANY(%(near)s::int[])))"
            params.update(near=sorted({i + j for i in ordinals for j in (1, 2)}))
    with area.checked(snapshot) as (conn, _):
        row = conn.execute(
            f"""
            WITH scoped AS ({sql})
            SELECT v.storage_key,v.size_bytes,v.content_hash,v.media_type,p.payload,p.digest
            FROM scoped s JOIN document_versions v ON v.id=s.version_id
            LEFT JOIN parsed_documents p ON p.build_id=s.build_id
            WHERE s.build_id=%(build)s
        """,
            params,
        ).fetchone()
        if not row:
            raise InvalidBuild("资料版本已变更。")
        chunks = conn.execute(
            f"""
            WITH scoped AS ({sql})
            SELECT c.ordinal,c.start_char,c.end_char,c.start_line,c.end_line,c.body,c.block_ordinal,
                   {heading_path_sql(area.scope)} AS heading_path,s.uploaded_at,
                   CASE WHEN b.metadata ? 'date_spans' THEN (
                       SELECT span.day FROM jsonb_to_recordset(b.metadata->'date_spans')
                           AS span(day date, start_line int, end_line int)
                       WHERE c.start_line>=span.start_line AND c.end_line<=span.end_line
                   ) ELSE s.business_date END AS business_date
            FROM scoped s JOIN published_chunks c
              ON (s.document_id,s.version_id,s.build_id)=(c.document_id,c.version_id,c.build_id)
             AND {chunk_date_sql(area.scope)}
            JOIN index_builds b ON b.id=s.build_id
            WHERE s.build_id=%(build)s {extra} ORDER BY c.ordinal
        """,
            params,
        ).fetchall()
    original, anchors = verified_source(area.settings, row, doc["build_id"])
    if not chunks or any(original[c["start_char"] : c["end_char"]] != c["body"] for c in chunks):
        raise InvalidBuild("片段无法回到原件。")
    for chunk in chunks:
        location(anchors, chunk["start_char"], chunk["end_char"], chunk["block_ordinal"] or -1)
    linked = {}
    if codes and anchors and ordinals:
        selected = set(ordinals)
        for first, last in _ocr_ranges(anchors, chunks, selected, codes).items():
            linked[anchors[first - 1]["start_char"]] = anchors[first - 1 : last]
        chunks = [c for c in chunks if c["ordinal"] in selected]
    return original, chunks, anchors, linked


def _ranges(chunks):
    merged = []
    for chunk in chunks:
        lo, hi = chunk["start_char"], chunk["end_char"]
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    return merged


def read_document(
    area, snapshot, doc, ordinals=None, *, limit=96, codes=None, context=False, wanted=None
):
    """投影为原文完整行。超长行只选完整句，避免截断否定条件。"""
    return extract_quotes(
        doc,
        *_original(area, snapshot, doc, ordinals, codes),
        limit=limit,
        context=context,
        wanted=wanted,
    )


def extract_quotes(doc, raw, chunks, anchors, linked, *, limit, context, wanted=None):
    spans = _ranges(chunks)
    # 标题用于检索上下文，不把孤立的段落标题当作已完成事项。
    headings = {
        line_no
        for b in anchors
        if b["kind"] == "heading"
        for line_no in range(b["start_line"], b["end_line"] + 1)
    }
    out = []
    index = 0
    chunk_index = 0
    truncated = False
    line_no = 1
    previous = 0
    for line in _LINE.finditer(raw):
        line_no += len(re.findall(r"\r\n?|\n", raw[previous : line.start()]))
        previous = line.end()
        value = line[0].strip()
        start = line.start() + len(line[0]) - len(line[0].lstrip())
        end = start + len(value)
        while index < len(spans) and spans[index][1] <= start:
            index += 1
        if index == len(spans):
            break
        if not value or start < spans[index][0] or start >= spans[index][1]:
            continue
        if wanted and not any(start <= lo < end for lo, _ in wanted):
            continue
        if end > spans[index][1]:
            truncated = True
            continue
        if (
            line_no in headings
            or value.startswith("#")
            or (
                anchors
                and re.fullmatch(
                    r"(?:\d{4}\s*年\s*)?\d{1,2}\s*月\s*\d{1,2}\s*日|第\s*\d+\s*页", value
                )
            )
            or _NOTE.search(value)
            or _SKIP.search(value)
        ):
            continue
        pieces = [value] if len(value) <= _MAX_QUOTE else re.split(r"(?<=[。！？])", value)
        offset = start
        for part in pieces:
            pos = offset
            offset += len(part)
            if not part.strip():
                continue
            # 澄清恢复时只核验用户选择的坐标。不要让目录顺序改变消耗已选原句的预算。
            if wanted and not any(lo == pos for lo, _ in wanted):
                continue
            if len(part) > _MAX_QUOTE:
                truncated = True
                continue
            if len(out) >= limit:
                return out, True
            info = location(anchors, pos, offset)
            last = line_no
            if group := linked.get(pos):
                # 只引用连续的原文切片，绝不拼接两个不相邻的句子。
                last = group[-1]["end_line"]
                offset = group[-1]["end_char"]
                part = raw[pos:offset]
                info["confidence"] = min(b["confidence"] for b in group)
            if wanted and (pos, offset) not in wanted:
                continue
            if context:
                # 仅随当前通过权限、日期和原件核验的片段提供目录语境，不能替代证据。
                while chunk_index + 1 < len(chunks) and chunks[chunk_index]["end_char"] <= pos:
                    chunk_index += 1
                chunk = chunks[chunk_index]
                day = chunk.get("business_date")
                upload = chunk.get("uploaded_at")
                info.update(
                    heading_path=chunk.get("heading_path") or [],
                    business_date=day.isoformat() if day else None,
                    uploaded_at=upload.isoformat() if upload else None,
                )
            out.append(
                {
                    **public_document(doc),
                    **info,
                    "locator": {
                        **info.get("locator", {}),
                        "start_char": pos,
                        "end_char": offset,
                        "start_line": line_no,
                        "end_line": last,
                    },
                    "quote": part,
                }
            )
    return out, truncated


def checked_claim(raw, sources: dict):
    """只接受完整证据的抽取。改写、错引和拼接都回退到已经核验的原句。"""
    if not isinstance(raw, dict) or not isinstance(raw.get("text"), str):
        return None
    ids = raw.get("source_ids")
    if not isinstance(ids, list) or not ids or len(ids) > len(sources):
        return None
    if any(not isinstance(k, str) or k not in sources for k in ids) or len(set(ids)) != len(ids):
        return None
    target = sources[ids[0]]["quote"]
    if any(_normal(sources[k]["quote"]) != _normal(raw["text"]) for k in ids):
        return None
    return {"text": target, "source_ids": ids}


def _normal(value):
    return re.sub(r"\s+", "", value).rstrip("。！!.")


def conflict_sources(sources):
    """处理明确的排期分歧。上传日期和同一句重复出现均不构成新结论。"""
    quotes = []
    seen = set()
    for source in sources:
        text = source["quote"]
        if not _SCHEDULE.search(text):
            continue
        matches = _TIME.findall(text)
        if not matches:
            continue
        when = matches[-1]
        if when not in seen:
            seen.add(when)
            quotes.append(source)
    return quotes if len(quotes) > 1 else []


_STOP = re.compile(
    "到底|时候|什么|哪天|怎么|是否|相关|有没有|麻烦|请问|多少|资料|我的|查找|文档|日志|安排|之间|如何|具体|详细|情况|分别|一下|帮我|最新|哪个|时间|问题|这个|这些|为何|为什么|关于|目前|会议纪要|开发日志|查下|进度|有哪些|在哪|最终|的|了|吗|是|和|在|有|请|查|我|都|及|与|啊|呢"
)


_UNIT_ANSWER = re.compile(
    r"(?:多少|几)(毫秒|分钟|小时|秒|天|周|个月|年|元|块钱|万元|台|件|张|公斤|千克|米|毫米|厘米|GB|MB|ms|%)(?![a-zA-Z])",
    re.IGNORECASE,
)
_MONEY_FIELD = re.compile("单价|总额|金额|总价|预算|费用|报销|价格|报价|税率|费率|成本|票价|多少钱")
_MONEY_EVIDENCE = re.compile(
    r"单价|总额|金额|总价|预算|费用|报销|价格|报价|税率|费率|成本|票价|元|[％%￥¥]|人民币"
)


def _supports_value(quote, question):
    """问明确数值或单位时，不能把仅提及同一主题的句子当成答案。"""
    if _MONEY_FIELD.search(question) and not _MONEY_EVIDENCE.search(quote):
        return False
    units = _UNIT_ANSWER.findall(question)
    if not units:
        return True
    for unit in units:
        aliases = {
            "ms": ("毫秒", "ms"),
            "毫秒": ("毫秒", "ms"),
            "块钱": ("元", "块钱"),
            "个月": ("个月", "月"),
            "分钟": ("分钟", "分"),
        }.get(unit.lower(), (unit.lower(),))
        if any(word in quote.lower() for word in aliases):
            return True
    return False


def relevant(sources, terms, *, cloud=False):
    """节选候选经基本相关性检查。允许已授权的生成模型选择语义候选。"""
    clean = _STOP.sub(" ", terms.lower())
    chunks = re.findall(r"[\u4e00-\u9fff]+|[a-z0-9][a-z0-9_.-]*", clean)
    pairs = {
        p
        for c in chunks
        for p in ([c] if c.isascii() or len(c) == 1 else [c[i : i + 2] for i in range(len(c) - 1)])
    }
    ids = set(identifiers(terms))
    # 同一张表的各行共享表头。问题点名某一行时，表头本身不能证明其他行也回答了该问题。
    direct = pairs - {"尚未", "已经", "目前", "没有", "不得", "不能", "本次", "本页"}
    selected_tables = set()
    direct_office = set()
    if not cloud and direct:
        for i, source in enumerate(sources):
            loc = source.get("locator", {})
            if source.get("source") not in ("native", "ocr") or not any(
                p in source["quote"].lower() for p in direct
            ):
                continue
            direct_office.add(i)
            if loc.get("table") and loc.get("row", 0) > 1:
                selected_tables.add((source.get("document_id"), loc.get("page"), loc["table"]))
    weights = []
    for i, s in enumerate(sources):
        loc = s.get("locator", {})
        # 表格中的单位常只在表头。仅使用来自同页、同表且列数相符的表头。
        header = (
            " ".join(loc.get("columns", [])) if loc.get("table") and loc.get("row", 0) > 1 else ""
        )
        scheduled = _CUE.search(terms) and _SCHEDULE.search(s["quote"]) and _TIME.search(s["quote"])
        if (
            direct_office
            and not scheduled
            and i not in direct_office
            and s.get("source") in ("native", "ocr")
        ):
            key = (s.get("document_id"), loc.get("page"), loc.get("table"))
            # 表头可以补充单位。只命中了资料名或通用否定词的正文不能独立作答。
            if key in selected_tables or not (header and any(p in header.lower() for p in direct)):
                continue
        context = header + " " + s["quote"]
        if not _supports_value(context, terms):
            continue
        hay = (context + " " + s["title"]).lower()
        if ids and ids.isdisjoint(identifiers(s["quote"])):
            continue
        total = sum(1 for p in pairs if p in hay)
        if scheduled:
            total += 2
        if total or cloud:
            weights.append((-total, i, s))
    return [s for _, _, s in sorted(weights)[:24]]
