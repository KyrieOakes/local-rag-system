"""独立进程先冷后热。解析器只接收原始字节、媒体类型和所属方案，不接收标注。"""

import argparse
import hashlib
import json
import platform
import resource
import statistics
import sys
from pathlib import Path
from time import perf_counter


def _ms(start):
    return round((perf_counter() - start) * 1000, 3)


def _peak():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (
        1024**2 if sys.platform == "darwin" else 1024
    )


def _offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        raise OSError("解析评测禁止网络访问")


def probe(arm, files, rounds=3):
    start = perf_counter()
    from backend.app.ingestion.formats import media_type
    from backend.app.ingestion.projection import parse_binary, project

    setup = _ms(start)
    reads = []
    signatures = []
    last = {}
    for _ in range(rounds + 1):
        samples = []
        start = perf_counter()
        for path in files:
            tick = perf_counter()
            media = media_type(path.name)
            parsed = parse_binary(
                path.read_bytes(), media, hybrid=arm == "hybrid", layout=arm != "native"
            )
            _, doc = project(parsed, media)
            duration = _ms(tick)
            samples.append(
                {
                    "name": path.name,
                    "elapsed_ms": duration,
                    "peak_mib": round(_peak(), 2),
                    "metrics": doc["metrics"],
                    "pages": doc["pages"],
                }
            )
            last[path.name] = doc
        reads.append({"total_ms": _ms(start), "files": samples})
        signatures.append(
            hashlib.sha256(
                json.dumps({k: v["blocks"] for k, v in last.items()}, sort_keys=True).encode()
            ).hexdigest()
        )
    return {
        "arm": arm,
        "setup_ms": setup,
        "rounds": reads,
        "cold_ms": reads[0]["total_ms"] + setup,
        "warm_median_ms": statistics.median(x["total_ms"] for x in reads[1:]),
        "rss_mib": round(_peak(), 2),
        "output_hashes": signatures,
        "stable_blocks": len(set(signatures)) == 1,
        "platform": platform.machine(),
        "python": platform.python_version(),
        "observed": last,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=["native", "layout", "hybrid"])
    parser.add_argument("output", type=Path)
    parser.add_argument("files", nargs="+", type=Path)
    options = parser.parse_args()
    sys.addaudithook(_offline)
    measured = probe(options.arm, options.files)
    with options.output.open("x", encoding="utf-8") as dest:
        json.dump(measured, dest, ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    main()
