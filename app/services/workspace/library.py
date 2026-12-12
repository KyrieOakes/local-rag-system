"""Versioned, local catalogue of the same files that can be opened in the reader."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re

from app.core.config import settings
from app.rag.ingestion.checksum_store import ChecksumStore, active_versions
from app.rag.ingestion.ingest_pipeline import group_metadata
from app.rag.record_facts import facts
from app.services.document_reader import DocumentReadError, _registered_path, read_document

# Browsing never starts an unbounded extraction job. Older files remain selectable.
MAX_PREVIEWS = 96
PREVIEW_BYTES = 32 * 1024 * 1024
MAX_SOURCES = 24
MAX_TEXT = 600_000


def digest(*parts: str) -> str:
    return sha256("\0".join(parts).encode()).hexdigest()[:24]


def registry() -> list[dict]:
    return ChecksumStore().current_records(settings.qdrant_collection)


def validate(versions: dict[str, str]) -> None:
    if active_versions(settings.qdrant_collection, set(versions)) != versions:
        raise DocumentReadError(409, "资料已更新，请刷新工作台后再试。")


def text_of(doc_id: str) -> str:
    data, _, _, _ = read_document(doc_id, as_text=True)
    try:
        return data.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError as exc:
        raise DocumentReadError(422, "无法识别编码，请将原文另存为 UTF-8。") from exc


@dataclass(frozen=True)
class Source:
    document_id: str
    version_id: str
    source: str
    text: str

    @property
    def group(self):
        return group_metadata(self.source, self.document_id)


def read_sources(versions: dict[str, str]) -> list[Source]:
    """Neither paths nor document text supplied by the browser are authoritative."""
    if not 1 <= len(versions) <= MAX_SOURCES:
        raise DocumentReadError(422, f"一次请选择 1 至 {MAX_SOURCES} 份文档。")
    collection = settings.qdrant_collection
    store = ChecksumStore()
    records = [store.get_by_document_id(key, collection) for key in versions]
    if not all(row and row["version_id"] and row["version_id"] == expected
               for row, expected in zip(records, versions.values())):
        raise DocumentReadError(409, "资料已更新或移除，请刷新后重新选择。")
    total = 0
    sources = []
    for row in records:
        text = text_of(row["document_id"])
        total += len(text)
        if total > MAX_TEXT:
            raise DocumentReadError(413, "所选资料较长，请减少文档数量或在阅读器中选中一段提问。")
        sources.append(Source(row["document_id"], row["version_id"], row["source"], text))
    validate(versions)
    return sources


def sample(text: str, size: int) -> str:
    if len(text) <= size:
        return text
    n = size // 3
    middle = len(text) // 2 - n // 2
    return "\n…\n".join([text[:n], text[middle:middle+n], text[-n:]])


@lru_cache(maxsize=192)
def _preview(collection: str, doc_id: str, version: str, stamp: tuple) -> str:
    return sample(text_of(doc_id), 5000)


def _preview_stamp(record: dict) -> tuple:
    info = _registered_path(record).stat()
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size


def local_previews(rows: list[dict]):
    """Bounded, version-keyed local text samples. Never sent to an LLM by this step."""
    left = PREVIEW_BYTES
    content = {}
    errors = {}
    for i, row in enumerate(rows):
        key = row["document_id"]
        try:
            stamp = _preview_stamp(row)
            if i >= MAX_PREVIEWS or stamp[-1] > left:
                continue
            left -= stamp[-1]
            content[key] = _preview(row["collection_name"], key, row["version_id"], stamp)
        except DocumentReadError as exc:
            errors[key] = str(exc)
        except (OSError, RuntimeError):
            errors[key] = "无法读取原件，请检查文档。"
    return content, errors


_SPLIT = re.compile(
    r"这个|那个|然后|现在|因为|所以|那么|我们|大家|他们|你们|也是|自己|一个|这样|其实|就是|认为|"
    r"可以|觉得|能够|什么|时候|没有|关于|如果|今天|比如|已经|非常|一下|很多|特别|可能|进行|"
    r"对于|还是|这里|方面|一些|包括|里面|说话人|发言|会议日期|[的了是我他她你它和跟把在都要有与但及也会呢啊吧吗从来去就给为能很做说让而不]"
)
_GENERIC = {"一种", "或者", "而且", "越来", "确实", "这样", "进行", "所有", "需要", "应该", "很多", "工作", "问题", "项目", "负责人", "当时", "老师", "公司", "项目组", "知道", "直接",
            "比较", "事情", "团队", "东西", "中国", "目前", "所以", "一个", "时间", "讨论", "第一",
            "第二", "第三", "企业", "包括", "需要", "看到", "最后", "可能", "我们", "发展", "通过"}
_DATE_LINE = re.compile(r"^(?:会议)?(?:日期|时间)\s*[:：]|^\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?$")
_HEADERS = re.compile(r"^#{1,6}\s.+$|^第 \d+ 页$", re.M)


@lru_cache(maxsize=128)
def topics(body: str) -> tuple[str, ...]:
    """Prefer recurring whole phrases and closed n-grams to arbitrary prefixes."""
    body = _HEADERS.sub("", body)
    explicit = re.findall(r"《([^》\n]{2,14})》|(?:^|[\s。，；])([\u4e00-\u9fffA-Za-z0-9]{2,8})项目", body)
    words = Counter()
    spans = Counter()
    for raw in re.findall(r"[\u4e00-\u9fff]+|[A-Za-z][A-Za-z0-9.+-]{1,16}", body):
        for part in _SPLIT.split(raw):
            if 2 <= len(part) <= 8:
                words[part] += 1
            if not 2 <= len(part) <= 48:
                continue
            for n in range(2, min(8, len(part)) + 1):
                spans.update(part[i:i+n] for i in range(len(part)-n+1))
    for book, project in explicit:
        term = book or re.split(r"本次|关于|^在|^由|的|与|是", project)[-1]
        if 2 <= len(term) <= 12 and not _SPLIT.search(term):
            spans[term] += 8
            words[term] += 4
    candidates = sorted(spans, key=lambda k: (spans[k] + 1.6 * words[k]) * len(k) ** .65, reverse=True)
    internal = set()
    for phrase, count in spans.items():
        if len(phrase) > 2 and count > 1:
            for piece in (phrase[1:], phrase[:-1]):
                if spans[piece] == count and not words[piece]:
                    internal.add(piece)
    found = []
    for term in candidates:
        if (term in _GENERIC or term in internal or spans[term] < 2 or re.match(r"^(?:[一二三四五六七八九十]+[年月日]|怎么|这种|所有|根据)", term)
                or (len(term) > 3 and term.endswith(("项目", "项")))
                or any(term in other or other in term for other in found)):
            continue
        found.append(term)
        if len(found) == 4:
            break
    return tuple(found)


def _pitch(text: str) -> str:
    parts = [s.strip() for s in re.split(r"(?<=[。！？])|\n", _HEADERS.sub("", text))]
    candidates = [s for s in parts if len(s) >= 7 and not _DATE_LINE.match(s) and not s.startswith("…")]
    if not candidates:
        return ""
    line = max(candidates, key=lambda s: (
        bool(re.search(r"最终|决定|确认|延期|反馈|提议|讨论|建议|负责|待办|关注", s)),
        14 <= len(s) <= 56,
    ))
    return line[:70] + ("…" if len(line) > 70 else "")


def _question(title, topic, body):
    subject = topic or title
    lines = [part for part in re.split(r"[。！？\n]", body) if subject in part]
    if any(re.search(r"最终采用|确认采用|敲定方案", s) for s in lines) or re.search(
            re.escape(subject) + r"项目[^\n]{0,96}最终采用", body):
        suffix = "项目" if subject + "项目" in body else ""
        return f"我记得有个{subject}{suffix}，最后采用了什么方案来着？"
    if any("上线日期" in s or "上线时间" in s for s in lines):
        return f"关于{subject}，文中如何描述上线时间？"
    if any(re.search("建议|提议", s) for s in lines):
        return f"关于{subject}，有人提过哪些建议？"
    return f"关于{subject}，原文提到了哪些要点？"


def project_question(name, body):
    """A project card should not ask a second generic question on the same topic."""
    if not body.strip() or len(name) > 32 or re.search(r"[<>\n]|@rag", name, re.I):
        return ""
    lines = re.split(r"[。！？；\n]", body)
    fields = [f for line in lines if len(line) <= 460 for f in facts(line)]
    if any(f.field == "上线日期" and f.change for f in fields):
        return f"{name}的上线日期后来改到什么时候了？"
    if any("待确认" in s or "仍需确认" in s for s in lines):
        return f"{name}还有哪些事要确认？"
    lead = next((f.field for f in fields if f.field.endswith("负责人")), None)
    if lead:
        return f"{name}的{lead}是谁？"
    if any(f.field == "上线日期" for f in fields):
        return f"{name}什么时候上线？"
    if any("待办" in s or "跟进" in s for s in lines):
        return f"{name}还有哪些事要跟进？"
    if any("最终采用" in s for s in lines):
        return f"{name}最终采用了什么方案？"
    if any("建议" in s or "提议" in s for s in lines):
        return f"{name}有哪些建议值得回顾？"
    return ""


def catalogue(*, include_samples=False) -> dict:
    rows = registry()
    sketches, errors = local_previews(rows)
    validate({r["document_id"]: r["version_id"] for r in rows})
    folders = {}
    for row in rows:
        key = row["document_id"]
        info = group_metadata(row["source"], key)
        group_id = digest(settings.qdrant_collection, info["group_id"])
        name = info["group_name"]
        if info["group_type"] == "document":
            name = Path(name).stem
        group = folders.setdefault(group_id, dict(id=group_id, name=name, kind=info["group_type"], documents=[]))
        group["documents"].append({
            "document_id": key, "source": row["source"], "version_id": row["version_id"],
            "problem": errors.get(key), "previewed": key in sketches,
        })
    groups = list(folders.values())
    for group in groups:
        docs = group["documents"]
        pieces = [sketches[d["document_id"]] for d in docs if d["document_id"] in sketches]
        body = "\n".join(pieces)[:18000]
        group["revision"] = digest(*(f'{d["document_id"]}:{d["version_id"]}:{d["problem"]}' for d in docs))
        terms = topics(body)
        group["topics"] = terms
        group["excerpt"] = _pitch(body)
        if group["kind"] == "project":
            group["project_question"] = project_question(group["name"], body)
        group["question"] = _question(group["name"][:24], terms[0] if terms else "", body) if body.strip() else ""
        if include_samples:
            group["_sample"] = "\n".join(sample(p, 415) for p in pieces[:3])
    by_term = {}
    for group in groups:
        for term in group["topics"]:
            by_term.setdefault(term, []).append(group["id"])
    for group in groups:
        group["related"] = list(dict.fromkeys(
            key for term in group["topics"] if len(term) >= 3 or term.isascii()
            for key in by_term[term][:5] if key != group["id"]
        ))[:3]
        group["recall"] = bool(group["related"] and group["kind"] == "project" and
                               group["question"].startswith("我记得有个"))
    return {"revision": digest(*(g["revision"] for g in groups)), "groups": groups}
