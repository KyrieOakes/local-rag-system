"""目录筛选与原文检索。上传时间和工作日可同时限制候选。"""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from time import perf_counter
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .access import Problem, User
from .fusion import Policy, fuse
from .models import EmbeddingError
from .retrieval import SearchRange, elapsed
from .search_scope import SearchScope
from .usage import Meter

router = APIRouter()

# M5.6 开发组锁定的配置。问答、检索页与离线回放共用同一融合实现。
POLICY = Policy(k=5, bm25_pct=50, guard="dense1")


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    space_id: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    question: str = Field(default="", max_length=2048, pattern=r"^[^\x00]*$")
    scope: SearchScope = Field(default_factory=SearchScope)
    limit: int = Field(default=10, ge=1, le=50)
    offset: int = Field(default=0, ge=0, le=10_000_000)
    allow_cloud: StrictBool = False
    allow_rerank: StrictBool = False
    rerank_mode: Literal["off", "local", "cloud"] | None = None


# 仅处理明确单日的目录请求。正文里的时间词留在查询中，防止误作硬条件。
_CATALOG = re.compile(
    r"(?P<my>我)?(?P<year>\d{4})[年-](?P<month>\d{1,2})[月-](?P<day>\d{1,2})[日号]?"
    r"(?P<actor>我)?(?P<action>上传|记录|撰写|写|开)?[的了]?"
    r"(?P<prefix>有几份|几份|有哪些|多少份|有多少份|哪几份)?"
    r"(?P<kind>开发日志|工作日志|会议纪要|会议记录|接口规范|文件|资料|文档)"
    r"(?P<suffix>有几份|几份|有哪些|有多少份|多少份|有哪几份)?[？?。]?"
)


def plan(body: SearchRequest):
    q, scope = body.question, body.scope
    match = _CATALOG.fullmatch(re.sub(r"\s+", "", q))
    if not match or not (match["prefix"] or match["suffix"]):
        return q, scope
    uploaded = match["action"] == "上传"
    me = bool(match["my"] or match["actor"])
    if me and not uploaded:
        raise Problem(422, "author_unknown", "作者或参会人尚未核实，请通过资料范围筛选。")
    try:
        day = date(int(match["year"]), int(match["month"]), int(match["day"]))
    except ValueError:
        raise Problem(422, "invalid_date", "请核对查询日期。") from None
    meaning = "uploaded_at" if uploaded else "business_date"
    kind = match["kind"] if match["kind"] not in {"文件", "文档", "资料"} else None
    extra = uploaded and (scope.upload_from or scope.upload_to)
    lo, hi = (scope.upload_from, scope.upload_to) if extra else (scope.date_from, scope.date_to)
    if (
        (lo and day < lo)
        or (hi and day > hi)
        or (not extra and (lo or hi) and scope.date_field != meaning)
        or (kind and scope.kind and scope.kind != kind)
    ):
        raise Problem(422, "conflicting_scope", "问题与已选范围不一致，请核对筛选条件。")
    dates = (
        {"upload_from": day, "upload_to": day}
        if extra
        else {"date_field": meaning, "date_from": day, "date_to": day}
    )
    return "", scope.model_copy(
        update={
            **dates,
            "kind": kind or scope.kind,
            "uploaded_by_me": scope.uploaded_by_me or me,
        }
    )


def _meter(area: SearchRange, snapshot, *, rerank=False):
    client = area.client
    return Meter(
        area.settings,
        area.user,
        area.space,
        area.settings.run_id,
        f"search.rrf-{POLICY.name}.{client.dimensions}d.{client.profile[:12]}",
        market="cn" if rerank else client.market,
        scope="app" if area.settings.schema == "app" else "evaluation",
        query_embedding=not rerank,
        trace_id=area.trace_id,
        before_dispatch=lambda: area.confirm(snapshot),
    )


def _recall(area, snapshot, question, allowed, diag):
    """本机向量覆盖完整后并行检索，资料的云端授权仅用于后续独立处理。"""
    dense = []
    notice = None
    can_embed = False
    if area.client.local:
        coverage = area.coverage(snapshot)
        diag.update(dense_provider="lmstudio", dense_coverage=coverage)
        if not area.client.configured:
            diag["reason"] = "embedding_config"
            notice = "请检查本机向量配置，已保留 BM25 结果。"
        elif coverage["ready"] < coverage["total"]:
            diag["reason"] = "embedding_pending"
            notice = (
                f"本地向量已就绪 {coverage['ready']}/{coverage['total']} 段，本次全范围使用 BM25。"
            )
        else:
            can_embed = bool(coverage["ready"])
    elif not allowed:
        notice = "本次仅在本地检索关键词。"
    elif snapshot.cloud < snapshot.count or snapshot.blocked:
        diag["reason"] = "local_scope"
        notice = "范围含仅本地资料，问题未外发，已在全部所选资料中检索关键词。"
    elif not area.client.configured or not snapshot.compatible:
        diag["reason"] = "embedding_config" if not area.client.configured else "profile_mismatch"
        notice = "向量配置缺失或与已发布索引不一致，已保留关键词结果。"
    else:
        can_embed = True

    if can_embed:
        with ThreadPoolExecutor(max_workers=1) as pool:
            local = pool.submit(area.keyword, snapshot, question)
            start = perf_counter()
            area.confirm(snapshot)
            diag["dense_attempted"] = True
            try:
                meter = _meter(area, snapshot)
                result = (
                    area.client.embed_query(question, meter=meter)
                    if area.client.local
                    else area.client.embed([question], meter=meter)
                )
                vector = result.vectors[0]
            except EmbeddingError as exc:
                diag["reason"] = exc.code
                notice = "语义检索暂不可用，已保留关键词结果。"
            else:
                dense = area.dense(snapshot, vector)
                diag["dense_ran"] = True
            diag["dense_ms"] = elapsed(start)
            keyword, diag["keyword_ms"] = local.result()
    else:
        keyword, diag["keyword_ms"] = area.keyword(snapshot, question)
    diag.update(keyword_ran=True, keyword_count=len(keyword), dense_count=len(dense))
    return keyword, dense, notice


def _rerank(area, snapshot, reranker, query, fused, limit, diag):
    # 仅在显式授权硅基流动后传递已确认的候选，原文位置和版本信息始终保留在后端。
    if not reranker.configured:
        diag["reason"] = "rerank_disabled"
        return fused[:limit], "所选精排服务未启用或缺少配置，保留原排序。"
    items = [
        {
            "chunk_id": f"{hit['build_id']}:{hit['ordinal']}",
            "processing_mode": reranker.mode,
            "text": hit["body"],
            "hit": hit,
        }
        for hit in fused
    ]
    area.confirm(snapshot)
    result = reranker.rerank(
        query,
        items,
        limit,
        allow_cloud=reranker.mode == "cloud",
        meter=_meter(area, snapshot, rerank=True),
    )
    diag.update(rerank_attempted=result.attempted, rerank_applied=result.applied)
    if not result.applied:
        diag["reason"] = result.error_code or "rerank_unavailable"
        provider = "本地" if reranker.mode == "local" else "硅基流动"
        return fused[:limit], f"{provider}精排暂不可用，已保留融合顺序。"
    return [item["hit"] for item in result.candidates], None


def retrieve(state, user: str, body: SearchRequest, *, trace_id=None, expected=None, planned=False):
    started = perf_counter()
    query, scope = (body.question, body.scope) if planned else plan(body)
    if query and body.offset:
        raise Problem(422, "invalid_offset", "仅资料清单支持翻页。")
    area = SearchRange(state.settings, user, body.space_id, scope, state.embedding, trace_id)
    snapshot, missing, docs = area.describe(not query, body.limit, body.offset)
    if expected is not None and snapshot != expected:
        raise Problem(409, "scope_changed", "资料范围已改变，请重新查询。", True)
    diag = {
        "lexical": "bm25",
        "keyword_ran": False,
        "dense_attempted": False,
        "dense_ran": False,
        "keyword_count": 0,
        "dense_count": 0,
        "keyword_ms": None,
        "dense_ms": None,
        "rerank_attempted": False,
        "rerank_applied": False,
        "reason": None,
    }
    mode, hits, notice = ("keyword" if query else "catalog"), [], None
    if snapshot.count and query:
        kw, dense, notice = _recall(area, snapshot, query, body.allow_cloud, diag)
        fused = fuse(kw, dense, POLICY, query)
        if diag["dense_ran"]:
            diag["fusion"] = POLICY.name
            diag["rrf_k"] = POLICY.k
            diag["dense_first_guard"] = POLICY.guard == "dense1"
        diag.update(fused_count=len(fused), fused_documents=len({h["document_id"] for h in fused}))
        hits = fused[: body.limit]
        if diag["dense_ran"]:
            mode = "hybrid"
        selected = body.rerank_mode or (
            "cloud" if body.allow_rerank and body.allow_cloud else "off"
        )
        diag["rerank_mode"] = selected
        if selected != "off" and fused and (area.client.local or diag["dense_ran"]):
            ranker = state.local_reranker if selected == "local" else state.reranker
            hits, ranking_notice = _rerank(area, snapshot, ranker, query, fused, body.limit, diag)
            notice = " ".join(x for x in [notice, ranking_notice] if x) or None
        area.confirm(snapshot)
        if state.search_observer is not None and state.settings.schema != "app":
            state.search_observer({"keyword": kw, "dense": dense, "fused": fused})
    diag["elapsed_ms"] = elapsed(started)
    empty = not snapshot.count or (query and not hits)
    status = "degraded" if diag["reason"] else ("empty" if empty else "ok")
    return {
        "mode": mode,
        "status": status,
        "date_field": scope.date_field,
        "timezone": "Asia/Shanghai",
        "count": snapshot.count,
        "unknown_dates": missing,
        "documents": docs,
        "hits": hits,
        "diagnostics": diag,
        "notice": notice,
    }


@router.post("/search")
def search(request: Request, user: User, body: SearchRequest):
    return retrieve(request.app.state, user, body)
