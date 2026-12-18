"""授权与校验在两路召回前完成。这里只使用排名、片段身份和题面特征。"""

import re
from dataclasses import dataclass
from typing import Literal

_EXACT = re.compile(r'[A-Za-z]+[-_]?\d+|“[^”]+”|「[^」]+」|"[^"]+"')
_VAGUE = re.compile(r"好像|似乎|印象|记得|记不清|忘了|大概|之前是不是|是不是有|有一[个份次篇]")
_COMPARE = re.compile(r"对比|比较|分别|变化|变更|冲突|分歧|不一致|区别|差异|调整|前后")


@dataclass(frozen=True)
class Policy:
    k: int
    bm25_pct: int | None
    guard: Literal["off", "pool", "dense1"] = "off"

    def __post_init__(self):
        if self.k < 1 or self.bm25_pct is not None and not 0 < self.bm25_pct < 100:
            raise ValueError("无效的 RRF 参数")
        if self.guard not in ("off", "pool", "dense1"):
            raise ValueError("未知候选保护方式")

    @property
    def name(self):
        return f"k{self.k}-{self.bm25_pct or 'dynamic'}-{self.guard}"

    def route(self, query: str):
        if self.bm25_pct is not None:
            return "static", self.bm25_pct
        if _EXACT.search(query):
            return "exact", 75
        if _VAGUE.search(query):
            return "vague", 10
        if _COMPARE.search(query):
            return "compare", 40
        return "default", 30


BASELINE = Policy(60, 50)


def _protect(rows, guard):
    """保留已在预算中的候选，只把缺席者补到边界，去重结果不变。"""
    if guard == "off":
        return rows
    limit, dense, keyword = (20, 3, 2) if guard == "pool" else (5, 1, 0)

    def protected(row):
        return (row["dense_rank"] or 999) <= dense or (row["keyword_rank"] or 999) <= keyword

    missing = [h for h in rows[limit:] if protected(h)]
    if not missing:
        return rows
    prefix = rows[:limit]
    displaced = []
    for i in range(limit - 1, -1, -1):
        if not protected(prefix[i]):
            displaced.append(prefix.pop(i))
            if len(displaced) == len(missing):
                break
    return prefix + missing + displaced[::-1] + [h for h in rows[limit:] if not protected(h)]


def fuse(
    keyword: list[dict], dense: list[dict], policy: Policy = BASELINE, query: str = ""
) -> list[dict]:
    """名次从 1 开始。等分保留稳定的原始次序。只抑制同一版本高度重叠的片段。"""
    _, pct = policy.route(query)
    merged = {}
    for branch, rows in (("keyword_rank", keyword), ("dense_rank", dense)):
        weight = (pct if branch == "keyword_rank" else 100 - pct) / 50
        for rank, row in enumerate(rows, 1):
            key = (row["build_id"], row["ordinal"])
            hit = merged.setdefault(key, dict(row, score=0.0, keyword_rank=None, dense_rank=None))
            if hit[branch] is None:
                hit[branch] = rank
                hit["score"] += weight / (policy.k + rank)
    accepted = []
    spans = {}
    for hit in sorted(merged.values(), key=lambda h: -h["score"]):
        start, end = hit["start_char"], hit["end_char"]
        prior = spans.setdefault(hit["version_id"], [])
        if any(min(end, b) - max(start, a) >= 0.9 * min(end - start, b - a) for a, b in prior):
            continue
        prior.append((start, end))
        accepted.append(hit)
    return _protect(accepted, policy.guard)
