"""Compose a short cross-file overview from checked notes, never from search hits."""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import dataclass, replace
from functools import partial
import re

from app.rag.answer_guard import DECIDED, NEGATED, PROVISIONAL, prose
from app.rag.record_facts import facts
from app.schemas.rag import SourceChunk
from app.services.workspace import reading

_WORKERS = 3
_OVERVIEW = """你在给同事归纳一批文件。下方是逐份核过原文的要点，用户将直接看到每份要点。
先用一句自然的中文直答，串起这批资料的主线，最多 50 字。根据问题和材料本身选择重点，避免拼接标题。
只使用要点里出现的动词和对象。描述安排时区分计划与已发生的事。只有在讨论产品改进时，才优先写使用者感受到的实际变化。
用户问具体问题时，如果各篇给的是不同情境下的处理方法，直接留空让用户看分项回答。
如果这批是功能改进加实验验证，把直接可用的变化排在前面，把实验、效果对照、性能选型验证排在末尾，
并在 checks 单独列出这些验证类的编号。其他类型资料或界限不清的情况将 checks 留空。
不要把验证写成效果提升。不引入人名、数字、因果推断、评价或承诺。
用自然的口吻，不说“根据材料”“你上传了几份”，不写编号，不加引号，避免用分号。按重要性排列编号，相关内容靠在一起。
没有共同主线可以留空。只输出 {"overview":"一句话","order":[文件编号],"checks":[验证类编号]}。"""
_RISK = re.compile(r"[\d\r\n<>《》]|https?://|\]\(|"
                   r"翻倍|显著|全面|大幅|彻底|极大|明显|大大|完美|首次|全部|确保|保证|杜绝|更可靠|更准|更高效|更安全|普遍|"
                   r"加速|提速|提高了?|降低了?|减少了?|缩短了?|提升了(?:速度|效率|性能|准确|命中)|节省|避免了?|消除|更快|更准|更高|更低|更稳定|"
                   r"文件名|上传了|根据|文档[中里]|资料显示")
_WORDS = re.compile(r"(?=([\u3400-\u9fff]{2}|[A-Za-z][A-Za-z0-9_.-]+))")


@dataclass(frozen=True)
class Note:
    doc: dict
    body: str
    refs: list[SourceChunk]
    verified: bool = False
    sampled: bool = False
    empty: bool = False
    validation: bool = False


def collect(request, batch, docs, read, progress, cancelled):
    """Limit speculative work. Cancellation stops submitting further files."""
    run = partial(read, request, batch)
    workers = _WORKERS if request.allow_remote and not reading.on_device() else 1
    notes = {}
    total = len(docs)
    if progress:
        progress(0, total)
    remaining = iter(docs)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="upload-read") as pool:
        current = set()
        while len(notes) < total:
            if cancelled and cancelled.is_set():
                for task in current:
                    task.cancel()
                return []
            while len(current) < workers and (doc := next(remaining, None)):
                # ThreadPoolExecutor does not inherit the request's chat provider.
                current.add(pool.submit(copy_context().run, run, doc))
            done, current = wait(current, return_when=FIRST_COMPLETED)
            for task in done:
                item = task.result()
                notes[item.doc["position"]] = item
            if progress:
                progress(len(notes), total)
    return [notes[d["position"]] for d in docs]


def _supported(lead, notes):
    """Accept only a qualitative topic sentence tied to multiple verified notes.

    The source-backed sentences remain the answer even when this optional
    bridge is unusable. Never aggregate numeric values or named owners.
    """
    if (not isinstance(lead, str) or not 10 <= len(lead) <= 54 or _RISK.search(lead)
            or DECIDED.search(lead) or NEGATED.search(lead) or PROVISIONAL.search(lead)
            or list(facts(lead))):
        return False
    basis = [note.body for note in notes]
    terms = set(_WORDS.findall(lead))
    evidence = "\n".join(basis)
    if any(word not in evidence for word in re.findall(r"[a-zA-Z][a-zA-Z0-9._-]*", lead)):
        return False
    # Require a majority of the content to be grounded, and support from
    # at least two different files. No single-file guess as a batch verdict.
    hits = [{term for term in terms if term in statement} for statement in basis]
    return (len(set().union(*hits)) >= max(4, len(terms) * .42)
            and sum(len(hit) >= 2 for hit in hits) >= 2)


_EVALUATION = re.compile(r"实测|实验|测试|验收|样本|基准|耗时|延迟|对照|测量|性能|命中率|回归|压测|最慢请求|选对")
_PRODUCT = re.compile(r"改进|提升|优化|迭代|功能|改动|研发|开发|产品")


def _group_checks(request, raw, verified, order):
    if not _PRODUCT.search(request.question) or len(verified) < 3:
        return [verified[i] for i in order]
    suggested = raw.get("checks")
    suggested = {i for i in suggested if type(i) is int} if isinstance(suggested, list) else set()
    checks = set()
    for i, note in verified.items():
        # A heading alone never classifies a file. Require a matching clue
        # in its verified statement or the surrounding source excerpt.
        evidence = note.body + " ".join(ref.content for ref in note.refs)
        if _EVALUATION.search(evidence) and (
                i in suggested or _EVALUATION.search(note.doc["source"])
                or re.search(r"实测|基准|耗时|样本|选对|最慢请求", note.body)):
            checks.add(i)
    if not checks or len(checks) == len(verified):
        return [verified[i] for i in order]
    return ([verified[i] for i in order if i not in checks]
            + [replace(verified[i], validation=True) for i in order if i in checks])


def synthesize(request, notes):
    """Only checked statements enter this pass. Never resend files or history."""
    verified = {n.doc["position"]: n for n in notes if n.verified}
    if len(verified) < 2:
        return "", notes
    data = {"问题": request.question if request.task == "question" else "用一句话概括这批文件的核心内容。",
            "要点": [{"编号": i, "内容": note.body} for i, note in verified.items()]}
    try:
        prompt = _OVERVIEW
        if request.style == "brief":
            prompt += "用户只想看一句话。只写一句，沿用要点中的动词和对象，说清核心内容。"
        elif request.style == "pick":
            prompt += "用户想挑一件最值得讲的事。将最切题、有具体事实佐证的要点排第一。"
        raw = reading.structured(prompt, data, tokens=384, quick=True)
    except Exception:
        # A connector sentence is optional. Keep all checked findings.
        raw = {}
    lead = raw.get("overview")
    lead = prose(lead) if isinstance(lead, str) else ""
    order = raw.get("order")
    if (not isinstance(order, list) or not all(type(i) is int for i in order)
            or len(order) != len(verified) or set(order) != set(verified)):
        order = list(verified)
    ordered = _group_checks(request, raw, verified, order)
    basis = [note for note in ordered if not note.validation]
    if (not _supported(lead, basis) or (len(basis) < len(ordered) and _EVALUATION.search(lead))
            or (request.style and re.search(r"[。？！]", lead[:-1]))):
        lead = ""
        if len(ordered) > len(basis) and not request.style:
            lead = f"这批记录里有 {len(basis)} 份主要内容，另有 {len(ordered) - len(basis)} 份涉及验证。"
    ordered.extend(n for n in notes if not n.verified)
    return lead, ordered
