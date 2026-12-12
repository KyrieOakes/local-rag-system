"""Compare embedding fan-out on repeatable Chinese inputs without touching any index."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
from statistics import median
import threading
import time
from unittest.mock import patch
from urllib.parse import urlsplit

from app.core.config import settings
from app.rag.ingestion import batch_embedder

PROFILES = {
    "short": [1] * 12,
    "mixed": [34, 15, 7, 6, 3, 2, 1, 1],
    "long": [93],
}
PARAGRAPHS = (
    "项目组复核了供应商交付的测试环境。本轮先检查登录、审批和数据导出，之后再决定是否扩大试点范围。",
    "交付负责人建议将接口联调安排在周三。验收标准和回滚计划还需要产品组确认，不能视为已经通过。",
    "会议决定保留小范围试运行。运营同事负责收集试用反馈，技术组负责排查重复提交和超时的问题。",
    "新版报表增加了按地区和月份筛选的能力。财务负责人会在下周提交对账清单，当前没有确定上线日期。",
)


def corpus(profile, iteration):
    """All configurations within one round receive byte-identical, ordered inputs."""
    documents = []
    for i, count in enumerate(PROFILES[profile]):
        chunks = []
        for j in range(count):
            prefix = f"验证轮次{iteration}，虚构项目{i + 1}，会议记录第{j + 1}段。"
            chunks.append(prefix + "".join(PARAGRAPHS[(i + j + k) % len(PARAGRAPHS)]
                                            for k in range(5 + (i + j) % 5)))
        documents.append(chunks)
    return documents


def trial(documents, concurrency, workers):
    lock = threading.Lock()
    active = peak = failed = 0
    latencies = []
    embed = batch_embedder._embed_batch

    def measured(*args, **kwargs):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(active, peak)
        start = time.perf_counter()
        try:
            return embed(*args, **kwargs)
        finally:
            with lock:
                active -= 1
                latencies.append(time.perf_counter() - start)

    def one(texts):
        vectors = batch_embedder.embed_texts(texts, settings.embedding_batch_size)
        if len(vectors) != len(texts) or any(not v for v in vectors):
            raise ValueError("incomplete embedding response")
        return len(vectors)

    total = 0
    with patch.object(settings, "embedding_max_concurrency", concurrency), \
            patch.object(batch_embedder, "_embed_batch", measured):
        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            tasks = [pool.submit(one, doc) for doc in documents]
            for task in tasks:
                try:
                    total += task.result()
                except Exception:
                    failed += 1
        elapsed = time.perf_counter() - start
    return dict(concurrency=concurrency, files=workers, vectors=total, requests=len(latencies),
                peak=peak, failed_documents=failed, seconds=round(elapsed, 3),
                vectors_per_second=round(total / elapsed, 2),
                request_p95=round(sorted(latencies)[math.ceil(.95 * len(latencies)) - 1], 3) if latencies else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--profile", nargs="+", choices=PROFILES, default=list(PROFILES))
    parser.add_argument("--limits", type=int, nargs="+", choices=range(1, 9), default=[2, 3, 4])
    parser.add_argument("--file-workers", type=int, choices=range(1, 9), help="默认与向量并发相同")
    args = parser.parse_args()
    if args.rounds <= 0 or len(set(args.limits)) != len(args.limits):
        parser.error("轮数应为正数，且并发值不重复。")
    if urlsplit(settings.embedding_base_url).hostname not in {"127.0.0.1", "localhost", "::1"}:
        parser.error("本工具只测本机向量服务。")
    print(json.dumps(dict(model=settings.embedding_model, batch_size=settings.embedding_batch_size)), flush=True)
    batch_embedder.embed_texts(["先进行一次向量预热。"], settings.embedding_batch_size)
    all_rows = []
    for i in range(args.rounds):
        first = i % len(args.limits)
        order = args.limits[first:] + args.limits[:first]
        for profile in args.profile:
            documents = corpus(profile, i)
            for limit in order:
                result = trial(documents, limit, args.file_workers or limit)
                row = dict(profile=profile, round=i + 1, **result)
                print(json.dumps(row), flush=True)
                all_rows.append(row)
                if result["failed_documents"]:
                    raise SystemExit("本轮存在失败，停止测试，请检查服务及请求限制。")
    for profile in args.profile:
        for limit in args.limits:
            runs = [r for r in all_rows if r["profile"] == profile and r["concurrency"] == limit]
            print(json.dumps(dict(summary=profile, concurrency=limit, files=args.file_workers or limit,
                                  median_seconds=round(median(r["seconds"] for r in runs), 4),
                                  median_p95=round(median(r["request_p95"] for r in runs), 4))), flush=True)


if __name__ == "__main__":
    main()
