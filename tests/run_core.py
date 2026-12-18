"""M7.5 Core 独立小样。仅把程序生成的虚构日报送至所选 DeepSeek 官网。"""

import argparse
import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

from backend.testing import isolated_settings, live_server
from tests.core_samples import QUESTION, logs, seed
from tests.m1 import authenticated
from tests.m4 import exact_quote
from tests.office_collect import ledger
from tests.office_judge import totals
from tests.run_m61_cloud import client, target_for


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--live", action="store_true", required=True)
    args.parse_args()
    tag = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d-%H%M%S")
    out = Path("reports/M7.5") / (tag + "-核心阅读对照")
    chat = client()
    assert target_for(chat).provider == "deepseek"
    files = list(logs())
    out.mkdir(parents=True, exist_ok=False)
    print(out, flush=True)
    results = []
    with (
        isolated_settings() as settings,
        live_server(settings=replace(settings, run_id="M75-Core-" + tag), chat=chat) as server,
        authenticated(server) as http,
    ):
        seed(server, http, files)
        for style in ["extract", "natural"]:
            start = monotonic()
            offset = len(ledger(server, 0))
            try:
                data = (
                    http.post(
                        "query",
                        json={
                            "question": QUESTION,
                            "space_id": "team_a",
                            "answer_style": style,
                        },
                        timeout=610,
                    )
                    .raise_for_status()
                    .json()
                )
            finally:
                events = ledger(server, offset)
                (out / (style + "-usage.json")).write_text(
                    json.dumps(events, ensure_ascii=False, indent=2)
                )
            sources = {s["id"]: s for s in data["sources"]}
            quotes = {f.name: f.content.decode() for f in files}
            claims = data["claims"]
            ok = bool(sources) and all(
                exact_quote(quotes[s["filename"]], s) for s in sources.values()
            )
            cited = {k for c in claims for k in c["source_ids"]}
            summary = " ".join(c["text"] for c in claims)
            record = {
                "style": style,
                "status": data["status"],
                "route": data["operation"],
                "duration_ms": round((monotonic() - start) * 1000),
                "coverage": data["coverage"],
                "stages": [e["operation"] for e in events],
                "usage": totals(events),
                "citations_valid": ok and set(sources) == cited,
                "modules_cited": sum(
                    any(f"模块{i}的" in sources[k]["quote"] for k in cited) for i in range(1, 15)
                ),
                "rewritten": any(
                    c["text"] not in [s["quote"] for s in sources.values()] for c in claims
                ),
                "answer": summary,
                "warnings": data["warnings"],
            }
            results.append(record)
            (out / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
            print(record, flush=True)
    assert record["coverage"]["read"] == record["modules_cited"] == 14
    assert record["rewritten"] and record["citations_valid"] and record["status"] == "answered"


if __name__ == "__main__":
    main()
