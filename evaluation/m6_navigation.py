"""E6 在已授权、已核验的候选中聚合。摘要只在内存中用于导航。"""

import re
from collections import Counter, defaultdict

from backend.app.bm25 import scores
from backend.app.fusion import _protect
from backend.app.text_index import keywords


def parents(rows, level):
    """每个父级只投给一个原文。无标题的平面文本不重复投章节票。"""
    if level not in ("document", "section"):
        raise ValueError("未知导航层")
    groups = defaultdict(list)
    for i, row in enumerate(rows):
        heading = tuple(row["heading_path"])
        if level == "section" and not heading:
            continue
        key = row["build_id"], heading if level == "section" else ()
        groups[key].append(i)
    result = []
    for indices in groups.values():
        phrases = {}
        for i in sorted(indices, key=lambda j: rows[j]["start_char"]):
            hit = rows[i]
            lead = re.split(r"[。！？\r\n]", hit["body"].strip(), maxsplit=1)[0][:80]
            for part in (hit.get("title", ""), *hit["heading_path"], lead):
                if part:
                    phrases[part] = None
        result.append((indices[0], "\n".join(phrases)[:512]))
    return result


def navigate(rows, query, *, sections):
    """把父级名次加到各自的原文代表上，保留未命中摘要的候选。"""
    terms = set(keywords(query))
    terms = {t for t in terms if len(t) > 1 or t.isascii()} or terms
    votes = [1 / (5 + i) for i in range(1, len(rows) + 1)]
    for level in ("document", "section") if sections else ("document",):
        groups = parents(rows, level)
        counts = [Counter(keywords(text)) for _, text in groups]
        values = scores(counts, [c.total() for c in counts], terms)
        order = sorted((j for j, v in enumerate(values) if v > 0), key=lambda j: -values[j])
        for rank, j in enumerate(order, 1):
            votes[groups[j][0]] += 0.5 / (5 + rank)
    ranked = [rows[i] for i in sorted(range(len(rows)), key=lambda i: -votes[i])]
    return _protect(ranked, "dense1")
