"""M4 终态转换与离线证据诊断。采集阶段不接收问题、任务标签或标准答案。"""

_ENUMERATED = {"catalog", "overview", "compare", "summary"}
_OPERATIONS = _ENUMERATED | {"topic", "quick"}
_STATUSES = {"answered", "partial", "clarify", "no_evidence", "unavailable", "scope_changed"}
_COUNTS = ("matched", "read", "supported", "failed", "pending", "skipped")


def _action(status, operation, claims):
    if status == "forbidden":
        return "deny"
    if status == "no_evidence":
        return "abstain"
    if status == "clarify":
        return "clarify"
    if status in ("answered", "partial"):
        if operation == "catalog":
            return "list"
        if status == "answered" or claims:
            return "answer"
    return None


def _reference(item, reverse):
    pair = reverse[item["version_id"]]
    if not isinstance(pair, (tuple, list)):
        raise TypeError
    doc, version = pair
    if not all(isinstance(v, str) and v for v in (doc, version)):
        raise ValueError
    return {"doc_id": doc, "version_id": version}


def _span(row):
    doc, version = row["doc_id"], row["version_id"]
    lo, hi = row["start_char"], row["end_char"]
    if (
        not isinstance(doc, str)
        or not doc
        or not isinstance(version, str)
        or not version
        or type(lo) is not int
        or type(hi) is not int
        or not 0 <= lo < hi
    ):
        raise ValueError("原件版本或字符范围无效。")
    return doc, version, lo, hi


def _locate(source, reverse, directory):
    """只复制白名单中的冻结标识和原件坐标，不保留运行时标识。"""
    ref = _reference(source, reverse)
    if directory is not None:
        doc = directory[source["version_id"]]
        if any(doc.get(k) != source.get(k) for k in ("document_id", "build_id")):
            raise ValueError
    loc = source["locator"]
    ref.update(start_char=loc["start_char"], end_char=loc["end_char"])
    _span(ref)
    if "start_line" in loc or "end_line" in loc:
        first, last = loc["start_line"], loc["end_line"]
        if type(first) is not int or type(last) is not int or not 1 <= first <= last:
            raise ValueError
        ref.update(start_line=first, end_line=last)
    return ref


def _bindings(result, reverse, directory):
    refs = {}
    for source in result.get("sources", []):
        sid = source["id"]
        if not isinstance(sid, str) or not sid or sid in refs:
            raise ValueError
        refs[sid] = _locate(source, reverse, directory)
    citations = []
    for i, claim in enumerate(result.get("claims", []), 1):
        ids = claim["source_ids"]
        if not isinstance(ids, list) or not ids or len(ids) != len(set(ids)):
            raise ValueError
        citations.extend({"claim_index": i, **refs[sid]} for sid in ids)
    return list(refs.values()), citations


def _complete(result, detail, docs):
    # 主题检索的 documents 是 Top K 命中文件，不能替代目录的全量枚举。
    if (
        detail["operation"] not in _ENUMERATED
        or detail["status"] not in ("answered", "partial", "no_evidence")
        or "documents" not in result
        or detail["coverage"].get("matched") != len(docs)
        or result.get("has_more")
        or result.get("offset")
        or result.get("next_cursor")
    ):
        return False
    if "matched_ids" in result:
        matched = result["matched_ids"]
        if not isinstance(matched, list) or len(matched) != len(docs):
            return False
        if set(matched) != {doc["document_id"] for doc in docs}:
            return False
    return True


def convert(result: dict, reverse: dict[str, tuple[str, str]]) -> tuple[dict, dict]:
    """reverse 只允许包含本轮有效且获授权的版本。返回评分字段和去正文诊断。"""
    invalid = {
        "status": "invalid",
        "operation": "unknown",
        "coverage": {},
        "sources": [],
        "citations": [],
        "invalid_source": True,
        "measured": False,
        "documents_complete": False,
        "claim_count": 0,
        "warning_count": 0,
    }
    try:
        status = result.get("status")
        if status == "denied" or (status is None and result.get("code") == "forbidden"):
            # 只有应用明确返回权限拒绝才记录 deny。无证据、不可用和失效选择均不代表拒绝。
            if any(
                result.get(k) for k in ("sources", "documents", "claims", "matched_ids", "read_ids")
            ):
                raise ValueError
            status = "forbidden"
        elif status not in _STATUSES:
            status = "unknown"
        operation = result.get("operation")
        if operation not in _OPERATIONS:
            operation = "unknown"
        action = _action(status, operation, result.get("claims"))
        if status in ("scope_changed", "unknown"):
            return {"status": "failed"}, {
                **invalid,
                "invalid_source": False,
                "status": status,
                "operation": operation,
            }
        docs = result.get("documents", [])
        if any(
            not isinstance(result.get(k, []), list)
            for k in ("documents", "sources", "claims", "warnings")
        ):
            raise TypeError
        refs = [_reference(d, reverse) for d in docs]
        if len({r["doc_id"] for r in refs}) != len(docs):
            raise ValueError
        directory = {d["version_id"]: d for d in docs} if "documents" in result else None
        sources, citations = _bindings(result, reverse, directory)
        coverage = {} if status == "forbidden" else result.get("coverage", {})
        counts = {
            k: coverage[k] for k in _COUNTS if type(coverage.get(k)) is int and coverage[k] >= 0
        }
        detail = {
            "status": status,
            "operation": operation,
            "coverage": counts,
            "invalid_source": False,
            "claim_count": len(result.get("claims", [])),
            "warning_count": len(result.get("warnings", [])),
            "sources": sources,
            "citations": citations,
            "measured": action is not None,
            "documents_complete": False,
        }
        if not action:
            return {"status": "failed"}, detail
        obs = {"status": "ok", "action": action}
        detail["documents_complete"] = _complete(result, detail, docs)
        if detail["documents_complete"]:
            obs["documents"] = refs
        return obs, detail
    except (KeyError, ValueError, TypeError, AttributeError):
        # 未映射的引用、错版和失效关联都中止本题。错误记录不得回显身份、路径或未知标识。
        return {"status": "failed"}, invalid


def _coverage(spans, groups):
    hits = set()
    extras = 0
    for doc, version, lo, hi in spans:
        found = {
            i
            for i, alternatives in enumerate(groups)
            if any(doc == d and version == v and lo <= a and b <= hi for d, v, a, b in alternatives)
        }
        hits.update(found)
        extras += not found
    return len(hits), extras


def diagnose(detail: dict, gold: dict) -> dict:
    """离线核对覆盖。整句必须落在一个同文件、同版本的区间内，不能拼接相邻片段。"""
    required = gold["evidence_groups"]
    groups = [[_span(alt) for alt in group["alternatives"]] for group in required]
    if any(not g for g in groups) or len({g["group_id"] for g in required}) != len(groups):
        raise ValueError("证据组为空或编号重复。")
    cited = {_span(row) for row in detail["citations"]}
    sources = {_span(row) for row in detail["sources"]}
    if not cited <= sources:
        raise ValueError("结论绑定了未展示的来源。")
    result = {"groups": len(groups), "cited_spans": len(cited), "source_spans": len(sources)}
    for key, spans in (("", cited), ("source_", sources)):
        hits = ratio = complete = extras = None
        if groups and detail["measured"]:
            hits, extras = _coverage(spans, groups)
            ratio = hits / len(groups)
            complete = hits == len(groups)
        result[key + "hit_groups"] = hits
        result[key + "coverage"] = ratio
        result[key + "all_hit"] = complete
        result["extra_" + key + "spans"] = extras
    return result
