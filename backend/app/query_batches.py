"""按请求分批阅读。每批只保留问题相关的原句，跨批归纳时始终能回到原件。"""

import json
import re
from collections import Counter
from time import monotonic

from .chat import ChatError
from .index_checks import InvalidBuild
from .judge import EVIDENCE, MAX_INPUT_BYTES, REVIEW, VERIFY, WRITE, evidence_payload, fit_evidence
from .query_evidence import read_document
from .query_judgment import grouped_claims, select_evidence
from .query_plan import asks_decision, identifiers
from .query_state import model_slot

MAX_ROWS = 128
MAX_CHARS = 22000
MAX_BATCHES = 48
# 每层压缩后都需要保留验证草稿的输入空间。
DRAFT_HEADROOM = 26000


def batches(run, rows, *, writing=False):
    """尽量在章节或文档边界换批。超长章节按完整原句继续，不丢弃后缀。"""

    def fits(data, size):
        if writing:
            return run.fits(WRITE, dict(data, style="answer"))
        if not run.fits(EVIDENCE, data, stage=size > 1):
            return False
        if run.body.review_mode == "selective":
            initial = {"action": "partial", "ids": list(range(1, size + 1))}
            return run.fits(REVIEW, dict(data, initial=initial))
        return True

    start = 0
    while start < len(rows):
        end = start
        size = 0
        boundary = start
        while end < len(rows) and end - start < MAX_ROWS:
            row = rows[end]
            if end > start and any(
                row.get(k) != rows[end - 1].get(k)
                for k in ("build_id", "heading_path", "business_date")
            ):
                boundary = end
            size += len(row["quote"])
            if size > MAX_CHARS:
                break
            end += 1
        if end < len(rows) and boundary > start + (end - start) // 2:
            end = boundary
        _, count = fit_evidence(
            run.evidence_question,
            run.evidence_operation,
            rows[start:end],
            scope=run.plan.scope,
            max_bytes=MAX_INPUT_BYTES - DRAFT_HEADROOM if writing else MAX_INPUT_BYTES,
            fits=fits,
        )
        if not count:
            raise ChatError("chat_input", "单条资料无法放入核验请求。")
        yield rows[start : start + count]
        start += count


def _collect(run, keys):
    rows = []
    clipped = set()
    if run.version_docs:
        rows = run.inputs
        if keys:
            rows = [r for r in rows if not keys.isdisjoint(identifiers(r["quote"]))]
        return rows, clipped
    total = run.coverage["matched"]
    run.progress(f"找到 {total} 份资料，正在核对原件和章节")
    size = 0
    for doc in run.documents:
        run.check_cancel()
        key = str(doc["document_id"])
        if len(rows) >= MAX_ROWS * MAX_BATCHES or size >= MAX_CHARS * MAX_BATCHES:
            run.partial = True
            run.warn("资料量较大，本次只整理已核对的部分，仍有文件未读。")
            break
        run.observe("read", document_id=key)
        try:
            group, incomplete = read_document(
                run.area,
                run.snapshot,
                doc,
                run.chunks.get(key),
                limit=MAX_ROWS * MAX_BATCHES - len(rows),
                context=True,
                codes=keys,
            )
        except InvalidBuild:
            clipped.add(key)
            run.warn("部分原件未通过核对，已排除对应内容。")
            continue
        if incomplete:
            clipped.add(key)
            run.warn("部分正文无法按完整原句核对，已标明缺口。")
        if keys:
            group = [r for r in group if not keys.isdisjoint(identifiers(r["quote"]))]
        rows.extend(group)
        size += sum(len(r["quote"]) for r in group)
        if not group and not incomplete:
            _complete_document(run, key)
    return rows, clipped


def _complete_document(run, key):
    run.result["read_ids"].append(key)
    run.coverage["read"] += 1
    run.coverage["pending"] -= 1


def read_batches(run, state, keys):
    rows, failed = _collect(run, keys)
    # 只合并相同构建、同一原文区间的重复命中。不同版本或同句异处仍独立核对。
    unique = {}
    for row in rows:
        loc = row["locator"]
        key = (row["build_id"], loc["start_char"], loc["end_char"], row["quote"])
        unique.setdefault(key, row)
    run.window_stats["duplicates"] = len(rows) - len(unique)
    rows = list(unique.values())
    remaining = Counter(r["document_id"] for r in rows)
    if run.chunks:
        run.warn("本次按相关性查找，回答基于命中的原文节选。")
    try:
        groups = list(batches(run, rows))
    except ChatError:
        run.inputs = []
        run.result.update(
            status="unavailable", message="单条原文与问题超出本次上下文，请缩短问题或调整窗口。"
        )
        run.result["judgment"]["action"] = "unavailable"
        return
    selected = []
    conflicts = []
    count = 0
    actions = []
    meta = run.result["judgment"]
    for index, group in enumerate(groups, 1):
        run.check_cancel()
        if index > MAX_BATCHES or monotonic() > run.deadline - 85:
            run.partial = True
            run.warn("本轮阅读已暂停，以下只汇总已核实的部分。")
            break
        run.inputs = group
        run.progress(
            f"正在阅读第 {index}/{len(groups)} 批资料，提取相关内容"
            if len(groups) > 1
            else "正在核对问题和原文"
        )
        select_evidence(run, state, intermediate=len(groups) > 1)
        action = meta["action"]
        if action == "unavailable":
            if not selected:
                return
            run.partial = True
            run.warn("后续批次暂时无法判读，保留之前已核实的内容。")
            run.result.update(status="partial", message="")
            break
        count += len(group)
        actions.append(action)
        selected.extend(run.inputs)
        if action == "clarify":
            conflicts.extend(run.inputs)
        if not run.version_docs:
            for row in group:
                key = row["document_id"]
                remaining[key] -= 1
                if not remaining[key] and key not in failed:
                    _complete_document(run, key)
            run.emit("coverage", coverage=run.coverage.copy())
    if failed:
        run.partial = True
        run.coverage["failed"] += len(failed)
        run.coverage["pending"] -= len(failed)
    run.inputs = conflicts or selected
    # 各批独立成立的说法合在一起可能有冲突。需要唯一决定时必须跨批判断。
    if (
        len(actions) > 1
        and selected
        and not conflicts
        and (
            run.plan.operation == "topic"
            or asks_decision(run.body.question)
            or "partial" in actions
        )
    ):
        if len(selected) <= MAX_ROWS and len(list(batches(run, selected))) == 1:
            run.progress("正在对照不同资料的说法和适用条件")
            select_evidence(run, state)
        elif asks_decision(run.body.question):
            run.partial = True
            run.warn("不同资料中的安排尚未核对为唯一决定，以下并列展示原句。")
            meta["action"] = "compare"
            run.extract_only = True
        elif "partial" in actions:
            run.partial = True
            run.warn("部分问题仍缺少直接依据，仅汇总能核实的内容。")
            meta["action"] = "partial"
    elif conflicts:
        meta["action"] = "clarify"
    else:
        if "partial" in actions:
            run.partial = True
        meta["action"] = next(
            (kind for kind in ("partial", "compare", "answer") if kind in actions), "abstain"
        )
    meta.update(candidates=count, batches=len(actions))
    run.emit("coverage", coverage=run.coverage.copy())


_NUMBER = re.compile(r"\d+(?:\.\d+)?(?:[%％]|万元|元|毫秒|小时|分钟|秒|GB|MB|人|台|份|个)?")
_LINK = re.compile(r"!?\[.*?\]\(|\[\^?\d+\]|〔\d+〕|https?://|<[/!a-zA-Z]")


def anchored(claim, rows):
    """编号只在当前批内有效。每段独立核对数值，禁止借用其他段或问题里的数字。"""
    text = claim.text
    evidence = "\n".join(
        " ".join(
            [
                row["quote"],
                str(row.get("business_date") or ""),
                *row.get("heading_path", []),
                *(row.get("locator", {}).get("columns") or []),
            ]
        )
        for row in rows
    )
    if _LINK.search(text) or set(identifiers(text)) - set(identifiers(evidence)):
        return False
    return not set(_NUMBER.findall(text)) - set(_NUMBER.findall(evidence))


def _call(run, operation, payload):
    if monotonic() > run.deadline - (65 if operation == WRITE else 25):
        raise ChatError("timeout")
    with model_slot(run.settings, run.detached, run._model_check):
        run.guard()
        run.observe(operation)
        result = run.app.chat.judge(
            operation,
            payload,
            model_id=run.model_id,
            meter=run._meter(operation),
            cancelled=run._model_check,
        )
        run.guard()
        return result


def _compose(run, group, final):
    data = evidence_payload(
        run.evidence_question, run.evidence_operation, group, scope=run.plan.scope
    )
    draft = _call(run, WRITE, dict(data, style="answer" if final else "notes"))
    notes = []
    used = set()
    for claim in draft.claims:
        cited = [group[i - 1] for i in claim.ids]
        if not anchored(claim, cited):
            raise ChatError("unsupported")
        used.update(claim.ids)
        ids = list(dict.fromkeys(k for row in cited for k in row["links"]))
        notes.append(
            {
                "quote": claim.text.strip(),
                "links": ids,
                "title": "已核实的分组要点",
            }
        )
    if len(used) != len(group):
        raise ChatError("missing_source")
    run.progress("正在逐项核对引用、数字和完成状态")
    check = dict(data, draft=draft.model_dump())
    if len(json.dumps(check, ensure_ascii=False, separators=(",", ":")).encode()) > MAX_INPUT_BYTES:
        raise ChatError("chat_input")
    if not _call(run, VERIFY, check).approved:
        raise ChatError("unsupported")
    return notes


def compose(run):
    """临时笔记不写入数据库或索引。只有全部通过的段落才能推送。"""
    rows = [dict(row, links=[row["id"]]) for row in run.inputs]
    try:
        for _ in range(4):
            parts = list(batches(run, rows, writing=True))
            final = len(parts) == 1
            notes = []
            for n, group in enumerate(parts, 1):
                run.progress(
                    "正在合并重复事项，整理回答" if final else f"正在归纳第 {n}/{len(parts)} 组要点"
                )
                for note in _compose(run, group, final):
                    note["document_id"] = len(notes)
                    notes.append(note)
            if final:
                return [{"text": r["quote"], "source_ids": r["links"]} for r in notes]
            if len(notes) >= len(rows):
                break
            rows = notes
    except ChatError:
        run.guard()
    run.warn("自动归纳未通过核验或暂时不可用，以下保留已核对的原句。")
    return list(grouped_claims(run.inputs))
