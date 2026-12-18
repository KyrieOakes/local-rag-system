"""单次生成预算与会话内滚动摘要。估算只用于分批，账本始终采用实际回报。"""

import json
import re
from dataclasses import dataclass
from math import ceil

RECENT = 4
HISTORY_TARGET = 2048
_ASCII = re.compile(r"[A-Za-z0-9_]+")
_HAN = re.compile(r"[\u3000-\u303f\u3400-\u9fff\uff01-\uff5e]+")
_SPACES = re.compile(r" +")
_OTHER = re.compile(r"[^\x00-\x7f\u3000-\u303f\u3400-\u9fff\uff01-\uff5e]+")


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def estimate(text):
    """离线保守估算，代码、转义和标点保留更高权重，不下载词表。"""
    if not text:
        return 0
    n = len(text)
    n -= sum(len(s) - ceil(len(s) / 2) for s in _ASCII.findall(text))
    n -= sum(len(s) - ceil(len(s) / 4) for s in _SPACES.findall(text))
    n += sum(len(s) for s in _HAN.findall(text)) / 5
    n += sum(len(s.encode()) - len(s) for s in _OTHER.findall(text))
    return ceil(n)


@dataclass(frozen=True)
class Limits:
    limit: int = 32768
    target: int = 16384

    @classmethod
    def read(cls, env, prefix):
        def number(key, default):
            raw = env.get(prefix + key, str(default))
            if not re.fullmatch("[0-9]{4,7}", raw) or not 8192 <= int(raw) <= 2097152:
                raise ValueError(key)
            return int(raw)

        limit = number("CONTEXT_WINDOW", 32768)
        return cls(limit, min(limit, number("TARGET_CONTEXT", 16384)))

    def capacity(self, task):
        if task == "compare":
            return max(self.target, min(self.limit, 32768, self.target * 2))
        return self.target

    def stage(self, operation, task):
        """优先按阶段装批。长题、单条长证据可借用日常空间。"""
        if operation == "judge_intent":
            return 2048
        if operation == "judge_followup":
            return 4096
        if operation == "judge_evidence" and task != "compare":
            return min(self.target, 8192 if task == "topic" else 12288)
        return self.capacity(task)

    @property
    def margin(self):
        return min(1024, self.target // 16)


def cost(body, limits):
    system, user = body["messages"]
    schema = body.get("response_format", {})
    prefix = estimate(system["content"]) + 48
    if "json_schema" in schema:
        prefix += estimate(encode(schema))
    content = estimate(user["content"])
    return {
        "system": prefix,
        "payload": content,
        "reserved_output": body["max_tokens"],
        "margin": limits.margin,
        "reserved": prefix + content + body["max_tokens"] + limits.margin,
    }


def record(stats, operation, budget, usage):
    """只留单次峰值。总消耗由统一用量接口按 trace_id 求和。"""
    stats["calls"] += 1
    if budget["reserved"] > stats["peak_reserved"]:
        stats.update(peak_reserved=budget["reserved"], estimate=budget, stage=operation)
    total = usage.total_tokens
    if total is None:
        stats["missing"] += 1
    elif stats["peak_tokens"] is None or total > stats["peak_tokens"]:
        stats.update(
            peak_tokens=total,
            peak_operation=operation,
            input=usage.input_tokens,
            output=usage.output_tokens,
            estimated_input=budget["system"] + budget["payload"],
        )


def snapshot(limits):
    return {
        "limit": limits.limit,
        "target": limits.target,
        "calls": 0,
        "missing": 0,
        "peak_reserved": 0,
        "peak_tokens": None,
        "history_turns": 0,
        "compressed": 0,
    }


def shorten(text, size):
    if len(text) <= size:
        return text
    return text[: size - size // 3 - 1] + "…" + text[-(size // 3) :]


def digest(entry):
    """只压缩提问与定位线索。去掉旧答案，防止将转述带回证据。"""
    item = {"question": shorten(entry["question"], 72)}
    if entry.get("titles"):
        item["titles"] = [shorten(title, 28) for title in entry["titles"][:3]]
    return item


def pack_history(entries, budget=HISTORY_TARGET):
    items = list(entries[-RECENT:])
    count = 0
    for i in range(len(items)):
        if estimate(encode(items)) <= budget:
            break
        items[i] = digest(items[i])
        count += 1
    while items and estimate(encode(items)) > budget:
        items.pop(0)
    return items, count
