"""Find candidate documents locally. Search samples are never answer evidence."""
from __future__ import annotations

from dataclasses import dataclass
import re
from pathlib import PurePosixPath

from app.core.config import settings
from app.schemas.clarification import DocumentPlan, DocumentRef
from app.services.document_intent import _NAME, recent_only
from app.services.document_recall import _norm
from app.services.upload_intent import _FILE
from app.services.upload_receipts import receipt, upload_order
from app.services.workspace import library

# Independent signals cover resumes whose filenames contain only a name.
_PROFILE_SIGNALS = tuple(re.compile(pattern, re.I) for pattern in (
    r"姓名|出生年月|政治面貌|籍贯|个人信息|基本信息|个人资料|联系方式|联系电话|手机号|电子邮箱|e-?mail|@",
    r"教育(?:背景|经历|信息)|学历|毕业院校|本科|硕士|研究生|education|\bdegree\b",
    r"实习(?:经历|经验)|工作(?:经历|经验)|项目(?:经历|经验)|校园经历|职业经历|experience|internship",
    r"求职意向|应聘岗位|期望职位|获奖(?:情况|经历)|专业技能|技能证书|自我评价|skills",
))
_PROFILE_NAME = re.compile(r"简历|履历|求职材料|个人档案|résumé|resume|(?<![a-z])cv(?![a-z])", re.I)
_EXAMPLE = re.compile(r"写作|写好|怎么写|如何|生成器|优化指南|技巧|攻略|简历筛选|模板|范文|示例简历")
_SNAPSHOT_KEYS = ("document_id", "version_id", "source")
# Chinese commands often touch the filename on both sides. Require a real
# delimiter or a command boundary on the left, never a shorter filename suffix.
_FILE_LEAD = re.compile(
    r"""(?:[\s《「“"‘'【（(，,。！？!?:：、]|(?:上传|导入|发给你|之前|上次|发过|给你发)(?:过)?的?|"""
    r"文件|附件|文档|材料|名为|叫做?|这份|那份|这张|那张|用|把|从|看|读取|打开|选择|改成|换成|"
    r"(?:提取|抽取|整理|总结|分析|概括|核对|查看)(?:一下)?)$"
)


@dataclass(frozen=True)
class Matches:
    documents: list[DocumentRef]
    confirm: bool = False
    reason: str = ""


def _profile(row, sample):
    name = PurePosixPath(row["source"]).stem
    if _EXAMPLE.search(name):
        return 0
    text = re.sub(r"\s+", "", sample)
    signals = sum(bool(pattern.search(text)) for pattern in _PROFILE_SIGNALS)
    titled = _PROFILE_NAME.search(name) or _PROFILE_NAME.match(text[:40])
    if signals >= 2 and (titled or _PROFILE_SIGNALS[0].search(text) or signals >= 3):
        return 2
    if titled or signals >= 2:
        return 1
    return 0


def _documents(rows):
    return [DocumentRef(**{key: row[key] for key in _SNAPSHOT_KEYS}) for row in rows]


def general_hits(hits, protected_ids):
    """Keep form material out of unrelated remote retrieval and recovery calls.

    A hit can be a project paragraph with no personal field in it. Check the
    underlying upload once, not only the individual matching paragraph.
    """
    ids = {doc.metadata.get("document_id") for doc, _ in hits} - {None, ""}
    blocked = set(protected_ids)
    if ids - blocked:
        rows = [r for r in library.registry() if r["origin"] == "upload"
                and r["document_id"] in ids and r["document_id"] not in blocked]
        samples, _ = library.local_previews(rows)
        for row in rows:
            key = row["document_id"]
            if key not in samples or _profile(row, samples[key]):
                blocked.add(key)

    result = []
    for doc, score in hits:
        meta = doc.metadata
        if meta.get("document_id") in blocked:
            continue
        name = meta.get("source") or meta.get("file_name") or ""
        if _profile({"source": name}, doc.page_content):
            continue
        result.append((doc, score))
    return result


def _named_rows(query, rows):
    """None means no filename. An explicit, missing name must never fall back."""
    files = list(_FILE.finditer(query))
    if not files:
        return None
    titles = list(_NAME.finditer(query))
    selected = set()
    for file in files:
        title = next((m[1] or m[2] for m in titles if m.start() < file.start() < m.end()), None)
        before = query[:file.end()]
        matches = []
        for row in rows:
            path = row["source"].casefold()
            for name in (path, PurePosixPath(path).name):
                if title is not None:
                    matched = name == title
                else:
                    prefix = before.removesuffix(name)
                    matched = prefix != before and (not prefix or _FILE_LEAD.search(prefix))
                if matched:
                    matches.append((len(name), row["document_id"]))
                    break
        if not matches:
            return []
        longest = max(length for length, _ in matches)
        selected.update(key for length, key in matches if length == longest)
    return [row for row in rows if row["document_id"] in selected]


def candidates(plan: DocumentPlan, question: str, *, batch_id=None, pinned=None) -> Matches:
    """Search registered uploads across batches unless this turn imposes a stricter scope."""
    by_id = {r["document_id"]: r for r in library.registry() if r["origin"] == "upload"}
    if pinned:
        rows = [by_id[d.document_id] for d in pinned if d.document_id in by_id and
                by_id[d.document_id]["version_id"] == d.version_id]
        if len(rows) != len(pinned):
            return Matches([], reason="刚才选中的资料已被更新或删除，请重新指定文件。")
    elif batch_id or recent_only(question):
        data = receipt(batch_id)
        if not data:
            return Matches([], reason="没有找到这批上传记录，请核对文件是否已上传完成。")
        rows = [by_id[d["document_id"]] for d in data["documents"] if d["document_id"] in by_id
                and by_id[d["document_id"]]["version_id"] == d["version_id"]]
    else:
        versions = {key: doc["version_id"] for key, doc in by_id.items()}
        rows = [by_id[key] for key in upload_order(settings.qdrant_collection, versions)]
    if not rows:
        return Matches([], reason="这个范围里还没有可用的上传文档。可以先上传原件，再告诉我想整理哪些信息。")

    # A path or unique literal filename wins only inside the authorized set.
    query = question.casefold()
    named = _named_rows(query, rows)
    if named is not None:
        if not named:
            return Matches([], reason="没找到这个文件名对应的上传原件。请核对路径或从「我的文档」中确认文件名。")
        rows = named
    elif plan.topic and plan.topic != "简历":
        needle = _norm(plan.topic)
        matches = [r for r in rows if needle and needle in _norm(r["source"])]
        if not matches:
            previews, _ = library.local_previews(rows)
            matches = [r for r in rows if needle and needle in _norm(previews.get(r["document_id"], "")[:200])]
        rows = matches
    confirm = False
    if plan.kind == "resume" and rows:
        previews, _ = library.local_previews(rows)
        rated = [(_profile(row, previews.get(row["document_id"], "")), row) for row in rows]
        rows = [row for strength, row in rated if strength]
        # Skipped, large or unreadable uploads can hide another version. Never
        # silently interpret one sampled hit as an exhaustive unique match.
        confirm = not all(strength == 2 for strength, _ in rated if strength) or len(previews) < len(rated)
    if not rows:
        label = plan.topic or "指定类型"
        return Matches([], reason=f"在可核对的上传文件里没找到符合“{label}”的资料。还记得文件名吗？也可以到「我的文档」里确认原件是否有可读文字。")
    if named is None and len(rows) > 1:
        specific = [r for r in rows if len(stem := _norm(PurePosixPath(r["source"]).stem)) >= 2
                    and stem != _norm(plan.topic) and stem in _norm(query)]
        if specific:
            rows = specific
    if len(rows) > library.MAX_SOURCES:
        return Matches([], reason=f"有 {len(rows)} 份可能相关的文件。请补充文件名或文件夹，我再缩小范围。")
    return Matches(_documents(rows), confirm or len(rows) != 1)
