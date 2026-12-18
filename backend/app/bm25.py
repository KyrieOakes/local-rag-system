"""E1 和在线检索共用打分。长度、文档频率与 N 均限于本次授权范围。"""

import math
from collections import Counter


def scores(counts, lengths, query, k1=1.2, b=0.75):
    size = len(counts)
    if not size or not sum(lengths):
        return [0.0] * size
    terms = set(query)
    freq = Counter(t for row in counts for t in row if t in terms and row[t] > 0)
    idf = {t: math.log1p((size - n + 0.5) / (n + 0.5)) for t, n in freq.items()}
    average = sum(lengths) / size
    result = []
    for row, length in zip(counts, lengths, strict=True):
        norm = k1 * (1 - b + b * length / average)
        result.append(
            sum(
                idf[t] * (k1 + 1) * row[t] / (row[t] + norm)
                for t in sorted(row.keys() & idf.keys())
            )
        )
    return result
