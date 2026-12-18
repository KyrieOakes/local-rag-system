"""结构化元数据及检索范围。目录按资料去重，两条召回路径另限命中日期的原文行。"""

import re
from dataclasses import replace
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from .text_index import Block, Chunk, make_chunks

_Filter = Annotated[str, Field(min_length=1, max_length=512, pattern=r"^[^\x00]+$")]


class SearchScope(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    document_ids: list[UUID] = Field(default_factory=list)
    batch_id: UUID | None = None
    project: _Filter | None = None
    kind: _Filter | None = None
    date_field: Literal["business_date", "uploaded_at"] = "business_date"
    date_from: date | None = None
    date_to: date | None = None
    # 同时限定两种时间时，主范围用于按工作日限制原文，附加范围只过滤上传时刻。
    upload_from: date | None = None
    upload_to: date | None = None
    uploaded_by_me: StrictBool = False
    cloud_only: StrictBool = False

    @field_validator("date_from", "date_to", "upload_from", "upload_to", mode="before")
    @classmethod
    def calendar_date(cls, value):
        if value is None or type(value) is date:
            return value
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError("日期应使用 YYYY-MM-DD")
        return value

    @model_validator(mode="after")
    def ordered_dates(self):
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("起始日期不能晚于结束日期")
        if self.upload_from or self.upload_to:
            if self.date_field != "business_date":
                raise ValueError("不能同时设置两个上传时间范围")
            if self.upload_from and self.upload_to and self.upload_from > self.upload_to:
                raise ValueError("上传起始日期不能晚于结束日期")
        return self

    @property
    def filter_days(self) -> bool:
        return self.date_field == "business_date" and bool(self.date_from or self.date_to)


_FIELD = re.compile(r"(项目|类型|工作日期|业务日期|会议日期|日期)\s*[:：]\s*(\S.{0,511})")
_FULL_DATE = r"(?:\d{4}-\d{1,2}-\d{1,2}|\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)"
_KINDS = (
    "开发日志|工作日志|会议纪要|会议记录|接口规范|产品需求|技术方案|项目周报|复盘|制度|变更记录"
)
_HEADER = re.compile(rf"({_FULL_DATE})(?:(?:\s*[·|]\s*|\s+)({_KINDS}))?")
_AUTHOR = re.compile(r"作者\s*[:：]\s*\S.{0,511}")
_CAPTION = re.compile(rf"({_FULL_DATE})[\s·|：:]+(.+)")
_NEWLINE = re.compile(r"\r\n?|\n")
_DATE_PREFIX = re.compile(r"^(?:\d{4}\s*[-年]\s*)?\d{1,2}\s*[-月]\s*\d{1,2}(?:日|\b)")


def _iso_day(value: str) -> str | None:
    try:
        year, month, day = re.findall(r"\d+", value)
        if not re.fullmatch(_FULL_DATE, value):
            return None
        return date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None


def _undated_txt_header(lines: list[str]) -> bool:
    """仅首段的连续三行可开启无日期表头。作者行用来辨认结构，不推断上传人。"""
    if len(lines) < 3 or not re.fullmatch(_KINDS, lines[1].strip()):
        return False
    title, marker = lines[0].strip(), lines[2].strip()
    if (
        not 0 < len(title) <= 512
        or title.endswith(("。", "！", "？", "；", "!", "?", ";"))
        or _HEADER.fullmatch(title)
        or _FIELD.fullmatch(title)
        or re.match(r"(?:作者|上传日期|上传时间)\s*[:：]", title)
    ):
        return False
    field = _FIELD.fullmatch(marker)
    return bool(_AUTHOR.fullmatch(marker) or (field and field[1] == "项目"))


def extract_metadata(blocks: list[Block], relative_path: str = "") -> dict:
    """正文中的提及、文件夹和上传时间均不能补工作日期。"""
    fields = {"scope_version": 1}
    entries = []
    in_header = True
    current_level = 0
    for block in blocks:
        undated = False
        if block.kind == "heading":
            title = block.heading_path[-1]
            fields.setdefault(
                "title", {"value": title, "line": block.start_line, "source": "heading"}
            )
            lines = [title]
        elif block.kind == "paragraph":
            lines = _NEWLINE.split(block.text)
            if (
                block.start_line == 1
                and not block.anchor
                and (not relative_path or relative_path.lower().endswith(".txt"))
                and _undated_txt_header(lines)
            ):
                undated = True
                fields.update(
                    scope_version=2,
                    title={"value": lines[0].strip(), "line": 1, "source": "title_line"},
                    kind={"value": lines[1].strip(), "line": 2, "source": "kind_line"},
                )
        else:
            in_header = False
            continue
        for number, line in enumerate(lines, block.start_line):
            line = line.strip()
            if undated and (number <= 2 or _AUTHOR.fullmatch(line)):
                continue
            # 有日期题头时仍按原有日期和类型规则读取。
            if (
                number == 1
                and block.kind == "paragraph"
                and len(lines) > 1
                and _HEADER.fullmatch(lines[1].strip())
                and not _HEADER.fullmatch(line)
                and not _FIELD.fullmatch(line)
            ):
                fields.setdefault("title", {"value": line, "line": 1, "source": "title_line"})
                continue
            explicit = _FIELD.fullmatch(line)
            if explicit and explicit[1] in ("项目", "类型"):
                if in_header:
                    key = "project" if explicit[1] == "项目" else "kind"
                    fields.setdefault(
                        key, {"value": explicit[2], "line": number, "source": "field"}
                    )
                continue

            found = _HEADER.fullmatch(line)
            if explicit:
                day, source = _iso_day(explicit[2]), "field"
            elif found:
                day = _iso_day(found[1])
                source = "dated_header" if found[2] else "date_heading"
                if found[2]:
                    fields.setdefault("kind", {"value": found[2], "line": number, "source": source})
            elif block.kind == "heading" and (caption := _CAPTION.fullmatch(line)):
                # 日期区间只表明覆盖范围，不能归入第一天。
                day = None
                if not caption[2].startswith(
                    ("至", "到", "-", "–", "—", "~", "～")
                ) and not re.search(_FULL_DATE, caption[2]):
                    day = _iso_day(caption[1])
                source = "date_heading"
            elif block.kind == "heading" and (
                (current_level and block.heading_level <= current_level) or _DATE_PREFIX.match(line)
            ):
                # 同级无日期标题或日期不明确的新条目结束上一节，不沿用前一日。
                day, source = None, "undated_heading"
            else:
                if block.kind == "paragraph":
                    in_header = False
                continue
            current_level = block.heading_level
            entries.append({"day": day, "start_line": number, "source": source})
        if undated:
            in_header = False  # 后续段落即使以“项目：”开头也属于正文。

    if "project" not in fields and "/" in relative_path:
        fields["project"] = {
            "value": relative_path.split("/", 1)[0],
            "line": None,
            "source": "folder",
        }
    days = {entry["day"] for entry in entries}
    if len(days) == 1 and None not in days:
        entry = entries[0]
        fields["business_date"] = {
            "value": entry["day"],
            "line": entry["start_line"],
            "source": entry["source"],
        }
    elif len(days) > 1:
        for index, entry in enumerate(entries):
            entry["end_line"] = (
                entries[index + 1]["start_line"] - 1
                if index + 1 < len(entries)
                else blocks[-1].end_line
            )
        fields["date_spans"] = entries
    return fields


def make_scoped_chunks(
    blocks: list[Block], metadata: dict, *, target: int, overlap: float = 0
) -> list[Chunk]:
    """多日 TXT 可能在同一段落内换日。仅在切块副本中分开条目，保留原始解析结果。"""
    if "date_spans" not in metadata:
        return make_chunks(blocks, target=target, overlap=overlap)
    boundaries = {entry["start_line"] for entry in metadata["date_spans"]}
    parts = []
    for block in blocks:
        if block.kind != "paragraph":
            parts.append(block)
            continue
        first = block.start_line
        gap = block.gap_before
        pos = 0
        for row, newline in enumerate(_NEWLINE.finditer(block.text), first + 1):
            if row not in boundaries:
                continue
            parts.append(
                replace(
                    block,
                    kind="entry",
                    text=block.text[pos : newline.start()],
                    start_line=first,
                    end_line=row - 1,
                    gap_before=gap,
                    start_char=block.start_char + pos,
                    end_char=block.start_char + newline.start(),
                )
            )
            first, pos, gap = row, newline.end(), newline[0]
        if first in boundaries:
            parts.append(
                replace(
                    block,
                    kind="entry",
                    text=block.text[pos:],
                    start_line=first,
                    start_char=block.start_char + pos,
                    gap_before=gap,
                )
            )
        else:
            parts.append(block)
    return make_chunks(parts, target=target, overlap=overlap)


# 文件夹回退同时兼容 M2 已发布、尚未存储项目字段的原件。
_PROJECT = """COALESCE(b.metadata #>> '{project,value}',
    CASE WHEN strpos(d.relative_path,'/')>0 THEN split_part(d.relative_path,'/',1) END)"""
_KIND = "b.metadata #>> '{kind,value}'"
_DAY = "(b.metadata #>> '{business_date,value}')::date"
_CLOUD = "(b.processing_mode='cloud' AND latest.processing_mode='cloud')"

# M2 仅记录首个日期题头，旧块可能横跨多个日期。仅在显式业务日期过滤时检查旧块，
# 如还有日期题头则保留该资料的普通可见性，但不把整篇内容归到首日。
_LEGACY_MULTI = r"""EXISTS (
    SELECT 1 FROM blocks legacy
    WHERE legacy.build_id=b.id AND legacy.kind IN ('heading','paragraph')
    AND CASE WHEN legacy.start_line=(b.metadata #>> '{business_date,line}')::int
             THEN regexp_replace(legacy.body,'^[^\r\n]*','') ELSE legacy.body END
        ~ '(^|[\r\n])[ \t]*(#{1,6}[ \t]+)?(((工作|业务|会议)?日期[ \t]*[:：])|([0-9]{4}[ \t]*[-年][ \t]*)?[0-9]{1,2}[ \t]*[-月][ \t]*[0-9]{1,2})'
)"""
_FILTER_DAY = f"""CASE WHEN b.metadata ? 'scope_version' OR NOT (b.metadata ? 'business_date')
    THEN {_DAY} WHEN {_LEGACY_MULTI} THEN NULL ELSE {_DAY} END"""


def _bounds(scope: SearchScope) -> str:
    tests = ["span.day IS NOT NULL"]
    if scope.date_from:
        tests.append("span.day >= %(scope_from)s")
    if scope.date_to:
        tests.append("span.day <= %(scope_to)s")
    return " AND ".join(tests)


def _select(user_id: str, space_id: str, scope: SearchScope, missing: bool) -> tuple[str, dict]:
    filters = ["d.space_id=%(scope_space)s", "m.user_id=%(scope_user)s", "m.enabled"]
    params = {"scope_space": space_id, "scope_user": user_id}
    if scope.document_ids:
        filters.append("d.id = ANY(%(scope_ids)s::uuid[])")
        params["scope_ids"] = scope.document_ids
    if scope.batch_id:
        filters.append("""EXISTS (
            SELECT 1 FROM upload_batches ub JOIN upload_items ui ON ui.batch_id=ub.id
            WHERE ub.id=%(scope_batch)s AND ub.space_id=d.space_id AND ub.user_id=m.user_id
            AND ui.document_id=d.id AND ui.version_id=v.id AND ui.status IN ('received','reused')
        )""")
        params["scope_batch"] = scope.batch_id
    if scope.project:
        filters.append(f"{_PROJECT}=%(scope_project)s")
        params["scope_project"] = scope.project
    if scope.kind:
        filters.append(f"{_KIND}=%(scope_kind)s")
        params["scope_kind"] = scope.kind
    if scope.uploaded_by_me:
        filters.append("v.uploaded_by=m.user_id")
    if scope.cloud_only:
        filters.append(_CLOUD)

    # 未定工作日计数、目录、召回、阅读和历史复核都必须继承同一上传窗口。
    if scope.date_field == "uploaded_at":
        upload_from, upload_to = scope.date_from, scope.date_to
    else:
        upload_from, upload_to = scope.upload_from, scope.upload_to
    if upload_from:
        params["upload_from"] = upload_from
        filters.append("v.uploaded_at >= (%(upload_from)s::timestamp AT TIME ZONE 'Asia/Shanghai')")
    if upload_to:
        params["upload_to"] = upload_to
        filters.append(
            "v.uploaded_at < ((%(upload_to)s::date+1)::timestamp AT TIME ZONE 'Asia/Shanghai')"
        )

    dates_join = ""
    day = _DAY
    title = "COALESCE(NULLIF(b.metadata #>> '{title,value}',''),d.title)"
    if missing:
        filters.append(f"{_FILTER_DAY} IS NULL AND NOT (b.metadata ? 'date_spans')")
    else:
        if scope.filter_days:
            if scope.date_from:
                params["scope_from"] = scope.date_from
            if scope.date_to:
                params["scope_to"] = scope.date_to
            # 按条目实际日期判定。最早和最晚之间的空白日没有匹配项。
            dates_join = f"""
                JOIN LATERAL (
                    SELECT min(span.day) AS lo, max(span.day) AS hi
                    FROM (
                        SELECT {_FILTER_DAY} AS day
                        UNION ALL
                        SELECT day FROM jsonb_to_recordset(b.metadata->'date_spans') AS item(day date)
                    ) span WHERE {_bounds(scope)}
                ) matched ON matched.lo IS NOT NULL
            """
            day = "CASE WHEN matched.lo=matched.hi THEN matched.lo END"
            # 首个标题可能只属于第一天。全篇标题可共享，分日标题仅在单日命中时作为文档名。
            title = f"""CASE
                WHEN NOT (b.metadata ? 'date_spans')
                  OR (b.metadata #>> '{{title,line}}')::int <
                     (b.metadata #>> '{{date_spans,0,start_line}}')::int
                  OR (matched.lo=matched.hi AND EXISTS (
                    SELECT 1 FROM jsonb_to_recordset(b.metadata->'date_spans')
                        AS entry(day date,start_line int,end_line int)
                    WHERE entry.day=matched.lo AND (b.metadata #>> '{{title,line}}')::int
                        BETWEEN entry.start_line AND entry.end_line
                  )) THEN {title} ELSE d.title END"""

    # 最新原件收紧了外发权限时，仍可查询旧的有效版本，但立即限制为仅本地。
    return (
        f"""
        SELECT d.id AS document_id,v.id AS version_id,b.id AS build_id,
            {title} AS title,
            d.title AS filename,{_PROJECT} AS project,{_KIND} AS kind,
            {day} AS business_date,v.uploaded_at,
            CASE WHEN {_CLOUD} THEN 'cloud' ELSE 'local' END AS processing_mode,b.profile
        FROM documents d
        JOIN memberships m ON m.space_id=d.space_id
        JOIN document_versions v ON v.document_id=d.id AND v.id=d.active_version_id
        JOIN index_builds b ON b.id=d.active_build_id AND b.document_id=d.id
            AND b.version_id=v.id AND b.profile=v.index_profile AND b.status='ready'
        JOIN index_builds latest ON latest.document_id=d.id AND latest.version_id=d.latest_received_version_id
        {dates_join}
        WHERE {" AND ".join(filters)}
    """,
        params,
    )


def scope_sql(user_id: str, space_id: str, scope: SearchScope) -> tuple[str, dict]:
    """返回可嵌入 WITH scoped AS (...) 的去重目录，以及 psycopg 命名参数。"""
    return _select(user_id, space_id, scope, missing=False)


def unknown_dates(conn, user_id: str, space_id: str, scope: SearchScope) -> int:
    """仅统计因业务日期不明确而被排除的文档，其他显式筛选与授权条件不变。"""
    if not scope.filter_days:
        return 0
    sql, params = _select(user_id, space_id, scope, missing=True)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT count(*) AS n FROM ({sql}) excluded", params)
        return cur.fetchone()["n"]


def heading_path_sql(scope: SearchScope) -> str:
    """按工作日过滤时，只保留首条记录前的公共标题和片段所在条目内的标题。"""
    if not scope.filter_days:
        return "c.heading_path"
    # 层级可跨过段内日期行，不能只根据标题文字判断。用完整路径前缀回到最近的标题块。
    return """CASE WHEN NOT (b.metadata ? 'date_spans') THEN c.heading_path ELSE ARRAY(
        SELECT c.heading_path[level.i]
        FROM generate_subscripts(c.heading_path,1) AS level(i)
        JOIN LATERAL (
            SELECT h.start_line,h.end_line FROM blocks h
            WHERE h.build_id=c.build_id AND h.kind='heading' AND h.start_line<=c.start_line
              AND h.heading_path=c.heading_path[1:level.i]
            ORDER BY h.ordinal DESC LIMIT 1
        ) src ON true
        WHERE src.end_line < (b.metadata #>> '{date_spans,0,start_line}')::int
           OR EXISTS (
               SELECT 1 FROM jsonb_to_recordset(b.metadata->'date_spans')
                   AS entry(start_line int,end_line int)
               WHERE src.start_line>=entry.start_line AND src.end_line<=entry.end_line
                 AND c.start_line>=entry.start_line AND c.end_line<=entry.end_line
           )
        ORDER BY level.i
    ) END"""


def chunk_date_sql(scope: SearchScope, document: str = "s", chunk: str = "c") -> str:
    """供关键词与向量召回共用的 JOIN 限制。调用方传入静态 SQL 别名并复用目录参数。"""
    if not scope.filter_days:
        return "TRUE"
    if not all(re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", name) for name in (document, chunk)):
        raise ValueError("无效的 SQL 表别名")
    return f"""EXISTS (
        SELECT 1 FROM index_builds scope_build WHERE scope_build.id={document}.build_id
          AND (NOT (scope_build.metadata ? 'date_spans') OR EXISTS (
            SELECT 1 FROM jsonb_to_recordset(scope_build.metadata->'date_spans')
                AS span(day date,start_line int,end_line int)
            WHERE {_bounds(scope)} AND {chunk}.start_line>=span.start_line
              AND {chunk}.end_line<=span.end_line
          ))
    )"""
