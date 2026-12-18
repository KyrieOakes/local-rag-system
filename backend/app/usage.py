"""模型请求计量。每次真正向供应商请求都用独立事务预登记，按响应更新同一行。"""

import json
import logging
import re
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import psycopg

from .config import ROOT, Settings
from .database import connect

CARD = json.loads((ROOT / "backend/prices.json").read_text(encoding="utf-8"))
LOG = logging.getLogger(__name__)


def _object(value):
    return value if isinstance(value, dict) else {}


def _number(data, *fields):
    for key in fields:
        value = data.get(key)
        if type(value) is int and 0 <= value <= 10**12:
            return value
    return None


@dataclass
class Usage:
    operation: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    cached_tokens: int | None = None
    reasoning_tokens: int | None = None

    def observe(self, data):
        """流式帧只接收最后的累计快照。忽略正文、向量、上游报错与计费单位。"""
        frame = _object(data)
        rec = _object(frame.get("usage")) or _object(_object(frame.get("meta")).get("tokens"))
        if not rec:
            return
        prompt = _number(rec, "prompt_tokens", "input_tokens")
        output = _number(rec, "completion_tokens", "output_tokens")
        total = _number(rec, "total_tokens")
        if self.operation in {"embedding", "query_embedding"}:
            if total is None:
                total = prompt
            if prompt is None:
                prompt = total
            if output is None and prompt is not None:
                output = 0
        if total is None and prompt is not None and output is not None:
            total = prompt + output
        if total is None and prompt is None and output is None:
            return
        self.input_tokens, self.output_tokens, self.total_tokens = prompt, output, total
        inputs = _object(rec.get("prompt_tokens_details")) or _object(
            rec.get("input_tokens_details")
        )
        outputs = _object(rec.get("completion_tokens_details")) or _object(
            rec.get("output_tokens_details")
        )
        self.cached_tokens = _number(inputs, "cached_tokens")
        if self.cached_tokens is None:
            self.cached_tokens = _number(rec, "prompt_cache_hit_tokens")
        self.reasoning_tokens = _number(outputs, "reasoning_tokens")

    def observe_messages(self, data):
        """Splash 把缓存和新输入分开报告，流末帧只更新累计输出。"""
        frame = _object(data)
        rec = _object(_object(frame.get("message")).get("usage")) or _object(frame.get("usage"))
        if not rec:
            return
        prompt = _number(rec, "input_tokens")
        if prompt is not None:
            cached = _number(rec, "cache_read_input_tokens")
            created = _number(rec, "cache_creation_input_tokens")
            self.cached_tokens = cached
            self.input_tokens = prompt + (cached or 0) + (created or 0)
        output = _number(rec, "output_tokens")
        if output is not None:
            self.output_tokens = output
        reasoning = _number(
            _object(rec.get("output_tokens_details")), "thinking_tokens", "reasoning_tokens"
        )
        if reasoning is not None:
            self.reasoning_tokens = reasoning
        if self.input_tokens is not None and self.output_tokens is not None:
            self.total_tokens = self.input_tokens + self.output_tokens

    @property
    def source(self):
        return (
            "provider"
            if any(
                v is not None for v in (self.input_tokens, self.output_tokens, self.total_tokens)
            )
            else "unknown"
        )


@dataclass(frozen=True)
class Price:
    version: str | None = None
    input: Decimal | None = None
    output: Decimal | None = None
    cache: Decimal | None = None
    estimated: Decimal | None = None


_BEIJING = ZoneInfo("Asia/Shanghai")
# 国办发明电〔2025〕7号、〔2026〕10号。周末始终按官网空闲时段处理。
_HOLIDAYS = {
    2026: ((101, 103), (215, 223), (404, 406), (501, 505), (619, 621), (925, 927), (1001, 1007)),
    2027: ((101, 103), (205, 213), (403, 405), (501, 505), (609, 609), (915, 915), (1001, 1007)),
}


def _deepseek_period(at):
    local = at.astimezone(_BEIJING)
    if local.weekday() >= 5 or not (9 <= local.hour < 12 or 14 <= local.hour < 18):
        return "off_peak"
    periods = _HOLIDAYS.get(local.year)
    if periods is None:
        return None
    day = local.month * 100 + local.day
    return "off_peak" if any(start <= day <= end for start, end in periods) else "peak"


def price(provider, model, market, usage, *, at=None):
    """价目表为普通同步调用。保存当次快照，未知地区和缺分项时不猜费用。"""
    if provider in {"lmstudio", "local_rerank", "splash"}:
        return Price(version="local-v1", estimated=Decimal(0))
    for row in CARD["rates"]:
        if (provider, model, market) != (row["provider"], row["model"], row["market"]):
            continue
        if "period" in row and row["period"] != _deepseek_period(at or datetime.now(_BEIJING)):
            continue
        n, m, k = usage.input_tokens, usage.output_tokens, usage.cached_tokens or 0
        if "max_input" in row and (n is None or n > row["max_input"]):
            continue
        i, o = Decimal(row["input"]), Decimal(row["output"])
        cached = Decimal(row["cache"]) if "cache" in row else None
        cost = None
        if n is not None and m is not None and k <= n and (not k or cached is not None):
            cost = ((n - k) * i + m * o + k * (cached or 0)) / 1_000_000
        return Price(CARD["version"], i, o, cached, cost)
    return Price()


def _error(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        return f"http_{exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.TransportError):
        return "transport"
    if isinstance(exc, (ValueError, TypeError, OverflowError)):
        return "invalid_response"
    return "interrupted"


@dataclass(frozen=True)
class Meter:
    settings: Settings
    user_id: str
    space_id: str
    run_id: str
    profile: str
    market: str = "unknown"
    scope: str = "app"
    request_group: UUID = field(default_factory=uuid4)
    build_ids: tuple[UUID, ...] = ()
    query_embedding: bool = False
    trace_id: UUID | None = None
    before_dispatch: Callable[[], None] | None = field(default=None, repr=False, compare=False)
    window_stats: dict | None = field(default=None, repr=False, compare=False)

    def _start(self, provider, model, operation, item_count):
        event = uuid4()
        if (
            not all(
                re.fullmatch(r"[A-Za-z0-9_./:+-]{1,128}", s) and not s.lower().startswith("sk-")
                for s in (provider, model, operation, self.profile, self.run_id)
            )
            or not 1 <= item_count <= 100000
        ):
            raise ValueError("用量标签只能使用非敏感标识。")
        with connect(self.settings) as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,1))", (str(self.request_group),)
            )
            conn.execute(
                """
              INSERT INTO model_usage(event_id,request_group,user_id,space_id,scope,provider,model,
                 operation,profile,run_id,item_count,build_ids,trace_id,status,attempt)
              SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::uuid[],%s,'pending',coalesce(max(attempt),0)+1
              FROM model_usage WHERE request_group=%s AND operation=%s AND user_id=%s AND space_id=%s
            """,
                (
                    event,
                    self.request_group,
                    self.user_id,
                    self.space_id,
                    self.scope,
                    provider,
                    model,
                    operation,
                    self.profile,
                    self.run_id,
                    item_count,
                    list(self.build_ids),
                    self.trace_id,
                    self.request_group,
                    operation,
                    self.user_id,
                    self.space_id,
                ),
            )
        return event

    @contextmanager
    def track(self, *, provider, model, operation, item_count=1):
        if operation == "embedding" and self.query_embedding:
            operation = "query_embedding"
        event = self._start(provider, model, operation, item_count)
        # 预登记本身会等待数据库。提交给客户端前再次校验，拒绝的预留不算一次出站调用。
        if self.before_dispatch is not None:
            try:
                self.before_dispatch()
            except BaseException:
                with connect(self.settings) as conn:
                    conn.execute(
                        "DELETE FROM model_usage WHERE event_id=%s AND status='pending'", (event,)
                    )
                raise
        usage = Usage(operation)
        status, error = "unknown", "interrupted"
        dispatched = datetime.now(_BEIJING)
        start = time.monotonic()
        try:
            yield usage
            status, error = "success", None
        except BaseException as exc:
            error = _error(exc)
            status = "unknown" if error == "interrupted" else "failed"
            raise
        finally:
            elapsed = round(1000 * (time.monotonic() - start))
            rates = price(provider, model, self.market, usage, at=dispatched)
            # 如果结算时数据库不可用，保留预登记。不能为补记用量重发一次付费请求。
            try:
                with connect(self.settings) as conn:
                    conn.execute(
                        """
                      UPDATE model_usage SET status=%s,error_code=%s,latency_ms=%s,
                        input_tokens=%s,output_tokens=%s,total_tokens=%s,cached_tokens=%s,
                        reasoning_tokens=%s,token_source=%s,price_version=%s,input_rate=%s,
                        output_rate=%s,cache_rate=%s,estimated_cny=%s
                      WHERE event_id=%s AND status IN ('pending','unknown')
                    """,
                        (
                            status,
                            error,
                            elapsed,
                            usage.input_tokens,
                            usage.output_tokens,
                            usage.total_tokens,
                            usage.cached_tokens,
                            usage.reasoning_tokens,
                            usage.source,
                            rates.version,
                            rates.input,
                            rates.output,
                            rates.cache,
                            rates.estimated,
                            event,
                        ),
                    )
            except psycopg.Error:
                LOG.warning("用量记录 %s 等待核对。", event)
