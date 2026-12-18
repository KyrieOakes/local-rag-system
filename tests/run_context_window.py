"""同一批虚构日志，固定 Splash 服务，单独改变应用预算。仅 --live 发出本机请求。"""

import argparse
import json
from dataclasses import replace
from pathlib import Path
from time import monotonic

from backend.app.chat import load_chat
from backend.app.models import SPLASH_MODEL, SPLASH_URL, _settings
from backend.testing import isolated_settings, live_server
from tests.core_samples import QUESTION, logs, seed
from tests.m1 import authenticated
from tests.m4 import exact_quote
from tests.office_collect import ledger
from tests.run_splash import verify_usage


def measure(server, http, original, out, label, question, cid):
    offset = len(ledger(server, 0))
    start = monotonic()
    try:
        result = (
            http.post(
                "query",
                json={
                    "space_id": "team_a",
                    "model_id": "2",
                    "conversation_id": cid,
                    "question": question,
                    "answer_style": "natural",
                },
                timeout=610,
            )
            .raise_for_status()
            .json()
        )
    finally:
        events = ledger(server, offset)
        (out / f"{label}-usage.json").write_text(json.dumps(events, indent=2))
    sources = {s["id"]: s for s in result["sources"]}
    cited = {k for c in result["claims"] for k in c["source_ids"]}
    record = {
        "status": result["status"],
        "elapsed_ms": round(1000 * (monotonic() - start)),
        "coverage": result["coverage"],
        "citations_valid": bool(cited)
        and set(sources) == cited
        and all(exact_quote(original[s["filename"]], s) for s in sources.values()),
        "modules": sum(
            any(f"模块{i}的" in sources[k]["quote"] for k in cited) for i in range(1, 15)
        ),
        "calls": len(events),
        "failed_calls": sum(e["status"] != "success" for e in events),
        "rewritten": any(
            c["text"] not in [s["quote"] for s in sources.values()] for c in result["claims"]
        ),
        "fallback": any("保留已核对的原句" in w for w in result["warnings"]),
        "tokens": sum(e["total_tokens"] for e in events)
        if all(e["total_tokens"] is not None for e in events)
        else None,
        "window": result.get("window"),
    }
    print(label, record, flush=True)
    (out / f"{label}.json").write_text(json.dumps(record, indent=2, ensure_ascii=False))
    verify_usage(http, events, result["trace_id"])
    assert all(e["provider"] == "splash" for e in events)
    assert record["window"]["calls"] == len(events)
    assert record["window"]["peak_tokens"] == max(
        e["total_tokens"] for e in events if e["total_tokens"] is not None
    )
    assert record["window"]["peak_reserved"] <= record["window"]["target"]
    return record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--output", type=Path, required=True)
    out = parser.parse_args().output
    env = {k: v for k, v in _settings(None).items() if k.startswith("LLM_2_")}
    if (
        env.get("LLM_2_MODEL") != SPLASH_MODEL
        or env.get("LLM_2_BASE_URL", "").rstrip("/") != SPLASH_URL
    ):
        raise RuntimeError("请核对本机 Qwen4 编号和地址。")
    out.mkdir(exist_ok=False, parents=True)
    files = list(logs())
    original = {f.name: f.content.decode() for f in files}
    records = []
    with isolated_settings() as db:
        for size in (8, 16, 32, 128):
            label = f"{size}k"
            chat = load_chat(
                {
                    **env,
                    "LLM_DEFAULT_ID": "2",
                    "LLM_2_CONTEXT_WINDOW": str(size * 1024),
                    "LLM_2_TARGET_CONTEXT": str(size * 1024),
                }
            )
            assert chat.model_name("2") == SPLASH_MODEL
            with (
                live_server(settings=replace(db, run_id=f"m76-{size}k"), chat=chat) as server,
                authenticated(server) as http,
            ):
                if not records:
                    seed(server, http, files)
                records.append(measure(server, http, original, out, label, QUESTION, label))
                if size == 16:
                    follow = measure(
                        server, http, original, out, "follow", "这些模块里，哪些还有待办？", label
                    )
                    assert follow["window"]["history_turns"] == 1
                    path = f"conversations/{label}/context"
                    params = {"space_id": "team_a"}
                    offset = len(ledger(server, 0))
                    before = http.get(path, params=params).raise_for_status().json()
                    after = (
                        http.post(
                            path + "/compress",
                            params={**params, "request_id": before["request_id"]},
                        )
                        .raise_for_status()
                        .json()
                    )
                    assert len(ledger(server, 0)) == offset and after["compressed"] == 2
                    assert after == http.get(path, params=params).raise_for_status().json()
                    (out / "compression.json").write_text(
                        json.dumps(
                            {
                                "before_estimate": before["tokens"],
                                "after_estimate": after["tokens"],
                                "calls": 0,
                            }
                        )
                    )
                    continued = measure(
                        server,
                        http,
                        original,
                        out,
                        "compressed",
                        "请再回顾这些模块的修复和待办。",
                        label,
                    )
                    assert continued["window"]["compressed"] == 2
                    records.extend((follow, continued))
    assert all(
        r["citations_valid"]
        and not r["fallback"]
        and not r["failed_calls"]
        and r["rewritten"]
        and r["modules"] == 14
        and r["status"] == "answered"
        and r["coverage"]["read"] == 14
        for r in records
    )


if __name__ == "__main__":
    main()
