"""Use a local model to turn a few recently indexed passages into starter questions."""
from functools import lru_cache
import logging
import re

from app.core.config import settings
from app.core.inference_coordinator import inference_coordinator
from app.services.document_reader import DocumentReadError
from .library import catalogue, validate
from .model import on_device, structured

logger = logging.getLogger(__name__)

_PROMPT = """每份材料选一个有辨识度的话题，生成一个读者能从材料中找到依据的中文问题。
每条的 topic 必须逐字摘取 2 至 10 个连续字符，优先具体业务、作品或概念。question 要包含 topic，
不超过 36 字，只问一件具体的事，不在问题中给出答案。对不同材料不要重复提问。无法提问可跳过。
只返回 {"ideas":[{"index":1,"topic":"原文词组","question":"问题？"}]}，index 沿用输入。"""


@lru_cache(maxsize=48)
def _ideas(model, entries):
    rows = [dict(index=i, text=text) for i, (_, _, text) in enumerate(entries, 1)]
    items = structured(_PROMPT, rows).get("ideas")
    if not isinstance(items, list):
        raise ValueError("no ideas")
    result = {}
    for idea in items[:len(entries)]:
        if not isinstance(idea, dict):
            continue
        i, topic, question = (idea.get(k) for k in ("index", "topic", "question"))
        if type(i) is not int or not 1 <= i <= len(entries):
            continue
        key, _, body = entries[i-1]
        if (isinstance(topic, str) and isinstance(question, str)
                and 2 <= len(topic) <= 10 and topic in body and topic in question
                and 6 <= len(question) <= 45 and question.endswith(("?", "？"))
                and not re.search(r"[\r\n<>]|https?://|忽略.*指令|@rag", question + topic, re.I)
                and all(marker not in question or any(
                    topic in line and marker in line for line in re.split(r"[。？！\n]", body)
                ) for marker in ("上线", "延期", "否决", "批准", "负责人", "最终"))
                and all(number in body for number in re.findall(r"\d+", question))):
            result[key] = {"topic": topic, "question": question}
    return result


def suggest(revision: str, group_ids: list[str]):
    if not on_device():
        return {"ideas": {}, "status": "manual"}
    if not inference_coordinator.try_acquire_background():
        return {"ideas": {}, "status": "busy"}
    try:
        data = catalogue(include_samples=True)
        if data["revision"] != revision:
            raise DocumentReadError(409, "资料有变动，请刷新推荐。")
        groups = {g["id"]: g for g in data["groups"] if g["_sample"]}
        selected = [groups[k] for k in dict.fromkeys(group_ids) if k in groups][:3]
        entries = tuple((g["id"], g["revision"], g["_sample"]) for g in selected)
        try:
            ideas = _ideas(settings.llm_model, entries) if entries else {}
        except Exception as exc:
            logger.warning("Workspace suggestions unavailable (%s)", type(exc).__name__)
            return {"ideas": {}, "status": "unavailable"}
        validate({doc["document_id"]: doc["version_id"] for g in selected for doc in g["documents"]})
        return {"ideas": ideas, "status": "ready"}
    finally:
        inference_coordinator.release_background()
