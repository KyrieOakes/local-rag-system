"""显式选择的发布版本独立于默认检索视图，禁止跨资料、跨版本拼接。"""

from collections import Counter
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from psycopg.rows import dict_row

from .access import Problem, User, require_access
from .database import connect
from .index_checks import InvalidBuild, verified_source, verify_build
from .query_evidence import extract_quotes, public_document
from .query_plan import Key, Plan
from .query_state import stale

router = APIRouter()
SHANGHAI = ZoneInfo("Asia/Shanghai")
# 同一文档仍需有可检索的发布版本。仅旧的、实际发布过的修订可被显式读取。
_PUBLISHED = """
    FROM documents d
    JOIN memberships m ON m.space_id=d.space_id AND m.enabled
    JOIN index_builds a ON a.id=d.active_build_id AND a.document_id=d.id
        AND a.version_id=d.active_version_id AND a.status='ready'
    JOIN index_builds b ON b.document_id=d.id AND b.published_at IS NOT NULL
        AND (b.id=a.id OR b.status='superseded')
    JOIN document_versions v ON v.id=b.version_id AND v.document_id=d.id
        AND v.index_profile=b.profile
"""

_FIELDS = """
    d.id AS document_id,v.id AS version_id,b.id AS build_id,d.title AS filename,
    COALESCE(NULLIF(b.metadata #>> '{title,value}',''),d.title) AS title,
    v.uploaded_at,(a.id=b.id) AS current,a.id AS active_build_id,
    (b.metadata #>> '{business_date,value}')::date AS business_date,
    COALESCE(b.metadata #>> '{project,value}',
             CASE WHEN strpos(d.relative_path,'/')>0 THEN split_part(d.relative_path,'/',1) END) AS project
"""


@router.get("/documents/{document_id}/versions")
def list_versions(request: Request, user: User, document_id: UUID, space_id: Key):
    with connect(request.app.state.settings, row_factory=dict_row) as conn:
        require_access(conn, user, space_id)
        rows = conn.execute(
            f"""SELECT {_FIELDS} {_PUBLISHED}
            WHERE m.user_id=%s AND d.space_id=%s AND d.id=%s
            ORDER BY current DESC,v.uploaded_at DESC,b.published_at DESC,b.id
            FOR SHARE OF d,m,a,b,v""",
            (user, space_id, document_id),
        ).fetchall()
        if not rows:
            raise Problem(404, "not_found", "没有可访问的已发布版本。")
        return {
            "versions": [
                dict(public_document(row), current=row["current"], uploaded_at=row["uploaded_at"])
                for row in rows
            ]
        }


def mark_history(run):
    """普通查询只查修订数量，不允许旧版正文参加召回和判读。"""
    docs = run.result["documents"]
    if not docs or run.background or run.plan.operation not in ("topic", "compare", "overview"):
        return
    with connect(run.settings, row_factory=dict_row) as conn:
        require_access(conn, run.user, run.body.space_id)
        rows = conn.execute(
            f"""SELECT d.id,count(*) AS n {_PUBLISHED}
            WHERE m.user_id=%s AND d.space_id=%s AND d.id=ANY(%s::uuid[])
              AND b.id<>a.id GROUP BY d.id""",
            (run.user, run.body.space_id, [d["document_id"] for d in docs]),
        ).fetchall()
    if rows:
        counts = {str(r["id"]): r["n"] for r in rows}
        for doc in docs:
            if n := counts.get(doc["document_id"]):
                doc["historical_versions"] = n
        run.warn(
            f"有 {len(rows)} 份资料保留历史修订。本轮只查当前发布版，可选择单份资料后打开版本比较。"
        )


def check_download(conn, user, document, version, build):
    if (
        not build
        or not conn.execute(
            f"""SELECT b.id {_PUBLISHED}
        WHERE m.user_id=%s AND d.id=%s AND v.id=%s AND b.id=%s
        FOR SHARE OF d,m,a,b,v""",
            (user, document, version, build),
        ).fetchone()
    ):
        raise stale()


def pinned_rows(conn, user, space, refs, *, content=False):
    """批量重验引用。普通证据必须仍为当前版，显式对照还绑定当时的发布指针。"""
    if not refs:
        return {}
    ids = {str(ref["build_id"]) for ref in refs}
    extra = (
        ",v.storage_key,v.media_type,v.size_bytes,v.content_hash,p.payload,p.digest"
        if content
        else ""
    )
    join = "LEFT JOIN parsed_documents p ON p.build_id=b.id" if content else ""
    rows = conn.execute(
        f"""SELECT {_FIELDS} {extra} {_PUBLISHED} {join}
        WHERE m.user_id=%s AND d.space_id=%s AND b.id=ANY(%s::uuid[])
        ORDER BY v.uploaded_at,b.published_at,b.id FOR SHARE OF d,m,a,b,v""",
        (user, space, list(ids)),
    ).fetchall()
    by_id = {str(row["build_id"]): row for row in rows}
    for ref in refs:
        row = by_id.get(str(ref["build_id"]))
        if (
            not row
            or any(str(row[k]) != str(ref[k]) for k in ("document_id", "version_id"))
            or (not ref.get("historical") and not row["current"])
            or (
                ref.get("active_build_id") and str(row["active_build_id"]) != ref["active_build_id"]
            )
        ):
            raise stale()
    return by_id


def confirm_refs(conn, settings, user, space, refs, sources=(), cache=None):
    """旧答案不能只验清单。含引用的版本须从原件重新校验引用区间。"""
    builds = pinned_rows(conn, user, space, refs, content=bool(sources))
    checked = {} if cache is None else cache
    for source in sources:
        key = source["build_id"]
        row = builds.get(key)
        if not row or any(str(row[k]) != source[k] for k in ("document_id", "version_id")):
            raise stale()
        if key not in checked:
            try:
                if len(checked) >= 4:
                    checked.pop(next(iter(checked)))
                checked[key] = verified_source(settings, row, row["build_id"])[0]
            except InvalidBuild:
                raise stale() from None
        pos = source["locator"]
        if checked[key][pos["start_char"] : pos["end_char"]] != source["quote"]:
            raise stale()


def _differences(old, new):
    # 计数保留重复句次数。仅逐字相同时抵消，不推断哪个口径已生效。
    def only(left, right):
        budget = Counter(row["quote"] for row in right)
        for row in left:
            if budget[row["quote"]]:
                budget[row["quote"]] -= 1
            else:
                yield row

    return list(only(old, new)), list(only(new, old))


def read_versions(run, max_sources, max_chars):
    scope = run.body.scope
    run.plan = Plan(
        scope, "compare" if len(scope.version_refs) == 2 else "overview", constrained=True
    )
    refs = [dict(v.model_dump(mode="json"), historical=True) for v in scope.version_refs]
    groups = []
    docs = []
    with connect(run.settings, row_factory=dict_row) as conn:
        require_access(conn, run.user, run.body.space_id)
        rows = pinned_rows(conn, run.user, run.body.space_id, refs, content=True)
        for i, (build, row) in enumerate(rows.items()):
            run.check_cancel()
            label = "当前版" if row["current"] else "历史版"
            stamp = row["uploaded_at"].astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")
            label = f"{label} · {stamp} · {str(row['version_id'])[:8]}"
            doc = dict(
                public_document(row),
                historical=True,
                current=row["current"],
                active_build_id=str(row["active_build_id"]),
                version_label=label,
                title=f"{label} · {row['title']}",
            )
            docs.append(doc)
            try:
                verify_build(conn, run.settings, row["build_id"])
                raw, anchors = verified_source(run.settings, row, row["build_id"])
                chunks = conn.execute(
                    """SELECT ordinal,start_char,end_char,heading_path
                    FROM chunks WHERE build_id=%s ORDER BY ordinal""",
                    (build,),
                ).fetchall()
                for chunk in chunks:
                    chunk.update(uploaded_at=row["uploaded_at"], business_date=row["business_date"])
                quotes, clipped = extract_quotes(
                    doc, raw, chunks, anchors, {}, limit=max_sources // len(rows), context=True
                )
            except InvalidBuild:
                raise stale() from None
            group = []
            budget = max_chars // len(rows)
            for q in quotes:
                budget -= len(q["quote"])
                if budget < 0:
                    clipped = True
                    break
                group.append(dict(q, historical=True, version_label=label, current=row["current"]))
            groups.append(group)
            if clipped:
                run.partial = True
                run.coverage["failed"] += 1
            else:
                run.coverage["read"] += 1
                if doc["document_id"] not in run.result["read_ids"]:
                    run.result["read_ids"].append(doc["document_id"])
    run.version_docs = docs
    run.coverage["matched"] = len(docs)
    run.result.update(
        operation=run.plan.operation, documents=docs, matched_ids=[docs[0]["document_id"]]
    )
    run.emit("scope", scope=run.result["scope"])
    run.emit("coverage", coverage=run.coverage.copy())
    if run.partial:
        run.warn("至少一版超出全文核验预算，仅展示节选，不推断完整差异。")
    if len(groups) == 2:
        run.warn("按上传时间并列明确选择的版本，不以先后判定哪项安排生效。")
        if not run.partial:
            removed, added = _differences(*groups)
            run.result["changes"] = {"earlier_only": len(removed), "later_only": len(added)}
            if removed or added:
                for group, change in ((removed, "earlier_only"), (added, "later_only")):
                    for q in group:
                        q["change"] = change
                # 仍需保留共同原句。例如其他排期有变化时，用户可能只问单价是否相同。
                for group in groups:
                    for q in group:
                        q.setdefault("change", "both")
                run.warn(
                    f"仅较早版本出现 {len(removed)} 条，仅较晚版本出现 {len(added)} 条。按可引用正文逐行对比。"
                )
            else:
                run.warn("两版可引用正文逐行比对后内容相同，未比较版式和标题。")
    run.inputs = [q for group in groups for q in group]
