"""仅查看本人在当前授权空间的请求。列表和逐条导出共用同一组筛选条件。"""

import csv
import unicodedata
from contextlib import ExitStack
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from tempfile import SpooledTemporaryFile
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.background import BackgroundTask

from .access import User, require_access
from .database import connect

router = APIRouter()
SHANGHAI = ZoneInfo("Asia/Shanghai")
TextFilter = Annotated[str, Field(max_length=512, pattern=r"^[^\x00]*$")]


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    space_id: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    days: int = Field(default=30, ge=0)
    scope: Literal["app", "evaluation", "all"] = "app"
    group_by: Literal["model", "day", "operation", "profile", "run"] = "model"
    start_date: date | None = None
    end_date: date | None = None
    provider: TextFilter | None = None
    model: TextFilter | None = None
    operation: TextFilter | None = None
    run_id: TextFilter | None = None
    profile: TextFilter | None = None
    trace_id: UUID | None = None

    @model_validator(mode="after")
    def ordered_dates(self):
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("开始日期不能晚于结束日期")
        return self


FilterQuery = Annotated[Filters, Query()]


def selection(filters: Filters, user: str, now: datetime) -> tuple[str, list]:
    """显式起止日期覆盖 days。按上海自然日闭区间筛选，SQL 使用可索引的半开时间区间。"""
    clauses = ["user_id=%s", "space_id=%s"]
    args = [user, filters.space_id]
    if filters.scope != "all":
        clauses.append("scope=%s")
        args.append(filters.scope)
    for column in ("provider", "model", "operation", "run_id", "profile", "trace_id"):
        value = getattr(filters, column)
        if value is not None:
            clauses.append(f"{column}=%s")
            args.append(value)
    start, end = filters.start_date, filters.end_date
    if not start and not end and filters.days:
        end = now.astimezone(SHANGHAI).date()
        start = date.fromordinal(max(1, end.toordinal() - filters.days + 1))
    if start and start != date.min:
        clauses.append("started_at >= %s")
        args.append(datetime.combine(start, time.min, SHANGHAI))
    if end and end != date.max:
        clauses.append("started_at < %s")
        args.append(datetime.combine(end + timedelta(days=1), time.min, SHANGHAI))
    return " AND ".join(clauses), args


_GROUPS = {
    "model": ("model",),
    "day": ("day",),
    "operation": ("operation",),
    "profile": ("profile", "model", "operation"),
    "run": ("run_id", "model", "operation"),
}

# NULL 保持未知。SUM 只累加已知部分，单列缺失数。金额在数据库中用 numeric 求和。
_STATS = """
    count(*) AS calls,
    count(*) FILTER (WHERE status='success') AS succeeded,
    count(*) FILTER (WHERE status='failed') AS failed,
    count(*) FILTER (WHERE status IN ('pending','unknown')) AS unknown,
    count(*) FILTER (WHERE attempt>1) AS retries,
    sum(input_tokens) FILTER (WHERE token_source='provider') AS input_tokens,
    sum(cached_tokens) FILTER (WHERE token_source='provider') AS cached_tokens,
    sum(output_tokens) FILTER (WHERE token_source='provider') AS output_tokens,
    sum(total_tokens) FILTER (WHERE token_source='provider') AS total_tokens,
    count(*) FILTER (WHERE token_source<>'provider' OR total_tokens IS NULL) AS missing_tokens,
    sum(estimated_cny) AS estimated_cny,
    count(*) FILTER (WHERE estimated_cny IS NULL) AS unpriced,
    sum(actual_cny) AS actual_cny,
    count(*) FILTER (WHERE actual_cny IS NULL) AS unbilled,
    avg(latency_ms) AS avg_latency_ms
"""

_RECENT = """
    event_id, trace_id, started_at, provider, model, operation, status, attempt, latency_ms,
    CASE WHEN token_source='provider' THEN input_tokens END AS input_tokens,
    CASE WHEN token_source='provider' THEN cached_tokens END AS cached_tokens,
    CASE WHEN token_source='provider' THEN output_tokens END AS output_tokens,
    CASE WHEN token_source='provider' THEN total_tokens END AS total_tokens,
    estimated_cny, actual_cny, profile, run_id, scope, token_source
"""


@router.get("/usage")
def usage(request: Request, user: User, filters: FilterQuery):
    where, args = selection(filters, user, request.app.state.clock())
    fields = _GROUPS[filters.group_by]
    columns = ", ".join(fields)
    order = "day DESC" if filters.group_by == "day" else f"calls DESC, {columns}"
    with connect(request.app.state.settings, row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        require_access(conn, user, filters.space_id)
        rows = conn.execute(
            f"""
            SELECT {columns}, GROUPING({columns}) AS is_total, {_STATS}
            FROM (
                SELECT *, (started_at AT TIME ZONE 'Asia/Shanghai')::date AS day
                FROM model_usage WHERE {where}
            ) events
            GROUP BY GROUPING SETS ((), ({columns}))
            ORDER BY is_total DESC, {order}
            """,
            args,
        ).fetchall()
        recent = conn.execute(
            f"""
            SELECT {_RECENT} FROM model_usage WHERE {where}
            ORDER BY started_at DESC, event_id DESC LIMIT 50
            """,
            args,
        ).fetchall()

    # GROUPING SETS 的空集合即总计，即使没有任何记录也会返回一条。
    summary = rows[0]
    for name in (*fields, "is_total"):
        summary.pop(name)
    groups = rows[1:]
    for group in groups:
        group.pop("is_total")
        group["label"] = " · ".join(str(group.pop(key) or "未标记") for key in fields)
    for row in recent:
        row["started_at"] = row["started_at"].astimezone(SHANGHAI).isoformat()
    return {"summary": summary, "groups": groups, "recent": recent}


# 仅允许导出脱敏列，不包含用户、空间、资料、供应商请求编号或任何正文。
_COLUMNS = (
    "event_id",
    "request_group",
    "trace_id",
    "started_at",
    "scope",
    "provider",
    "model",
    "operation",
    "profile",
    "run_id",
    "item_count",
    "attempt",
    "status",
    "error_code",
    "latency_ms",
    "token_source",
    "input_tokens",
    "output_tokens",
    "cached_tokens",
    "reasoning_tokens",
    "total_tokens",
    "price_version",
    "input_rate",
    "output_rate",
    "cache_rate",
    "estimated_cny",
    "actual_cny",
)


def csv_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.astimezone(SHANGHAI).isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, str):
        normalized = unicodedata.normalize("NFKC", value).lstrip(" \t\r\n\v\f\ufeff")
        if normalized.startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
            return "'" + value
    return str(value)


@router.get("/usage/export")
def export_usage(request: Request, user: User, filters: FilterQuery):
    where, args = selection(filters, user, request.app.state.clock())
    # 服务端游标分批读取。发送前关闭数据库事务，避免慢下载长期占用连接和成员锁。
    with ExitStack() as stack:
        out = stack.enter_context(
            SpooledTemporaryFile(max_size=1024 * 1024, mode="w+", encoding="utf-8", newline="")
        )
        out.write("\ufeff")
        writer = csv.writer(out)
        writer.writerow(_COLUMNS)
        with connect(request.app.state.settings, row_factory=dict_row) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            require_access(conn, user, filters.space_id)
            with conn.cursor(name="usage_export") as cursor:
                cursor.execute(
                    f"""
                    SELECT {", ".join(_COLUMNS)} FROM model_usage WHERE {where}
                    ORDER BY started_at DESC, event_id DESC
                    """,
                    args,
                )
                for row in cursor:
                    writer.writerow([csv_cell(row[key]) for key in _COLUMNS])
        out.seek(0)
        return StreamingResponse(
            iter(lambda: out.read(65536), ""),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="myrag-usage.csv"'},
            background=BackgroundTask(stack.pop_all().close),
        )
