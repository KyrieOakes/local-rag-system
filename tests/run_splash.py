"""Qwen4 定向联调。--live 使用虚构日志、隔离库、本机 Splash 和 DeepSeek 官网。"""

import argparse
import csv
import json
from dataclasses import replace
from datetime import datetime
from io import StringIO
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

from backend.app.chat import load_chat
from backend.app.local_index import index_batch
from backend.app.models import DEEPSEEK_FLASH, SPLASH_MODEL, load_local_embedding
from backend.app.reading import work_once
from backend.testing import isolated_settings, live_server
from backend.tests.test_reading import task_for
from backend.worker import run_once
from tests.core_samples import QUESTION, logs
from tests.m1 import authenticated, begin, send_file
from tests.m4 import exact_quote
from tests.office_collect import ledger


def prepare(server, http, lm):
    files = list(logs(2, 2))
    batch = begin(http, files)
    for pos, f in enumerate(files, 1):
        send_file(http, batch, pos, f)
    assert run_once(server.settings, lm) == len(files)
    while index_batch(server.settings, lm):
        pass
    return batch, {f.name: f.content.decode() for f in files}


def verify_usage(http, events, trace_id):
    params = {"scope": "evaluation", "space_id": "team_a", "days": 0, "trace_id": trace_id}
    api = http.get("usage", params=params).raise_for_status().json()
    csv_data = http.get("usage/export", params=params).raise_for_status().content
    rows = list(csv.DictReader(StringIO(csv_data.decode("utf-8-sig"))))
    assert len(rows) == len(events) == api["summary"]["calls"]
    assert {e["event_id"] for e in rows} == {e["event_id"] for e in api["recent"]}
    for key in ("input_tokens", "output_tokens", "total_tokens", "cached_tokens"):
        total = sum(e[key] or 0 for e in events)
        assert total == (api["summary"][key] or 0) == sum(int(e[key] or 0) for e in rows)


def exercise(server, http, chat, lm, results, save):
    batch, originals = prepare(server, http, lm)
    for index, (conversation, model_id) in enumerate(
        [("base", "1"), ("mix", "2"), ("mix", "1"), ("mix", "2")]
    ):
        before = len(ledger(server, 0))
        payload = {
            "conversation_id": conversation,
            "request_id": "turn" + str(index),
            "question": QUESTION
            if index < 2
            else ("那还有哪些没完成？" if index == 2 else "再回顾一下刚才这些日志的修复和待办。"),
            "model_id": model_id,
            "space_id": "team_a",
            "answer_style": "natural",
        }
        start = monotonic()
        out = http.post("query", json=payload, timeout=610).raise_for_status().json()
        elapsed = round((monotonic() - start) * 1000)
        events = ledger(server, before)
        calls = [e for e in events if e["provider"] != "lmstudio"]
        result = {
            "turn": index,
            "model_id": model_id,
            "status": out["status"],
            "coverage": out["coverage"],
            "elapsed_ms": elapsed,
            "stages": [e["operation"] for e in calls],
            "verified": bool(out["sources"])
            and all(exact_quote(originals[s["filename"]], s) for s in out["sources"]),
            "warnings": out["warnings"],
            "input": sum(e["input_tokens"] or 0 for e in calls),
            "output": sum(e["output_tokens"] or 0 for e in calls),
            "cached": sum(e["cached_tokens"] or 0 for e in calls),
        }
        results.append(result)
        print(result, flush=True)
        save()
        assert calls and all(e["model"] == chat.model_name(model_id) for e in calls)
        assert all(e["provider"] == ("splash" if model_id == "2" else "deepseek") for e in calls)
        assert all(e["input_tokens"] + e["output_tokens"] == e["total_tokens"] for e in calls)
        verify_usage(http, events, out["trace_id"])
        assert http.post("query", json=payload).json() == out and len(
            ledger(server, before)
        ) == len(events)
        result["ledger_csv_replay"] = True

    before = len(ledger(server, 0))
    task = task_for(http, batch, model_id="2", allow_cloud=True)
    for _ in originals:
        assert work_once(server.settings, chat=chat, embedding=lm)
    task = http.get("reading-tasks/" + task["task_id"]).raise_for_status().json()
    calls = ledger(server, before)
    record = {
        "worker": task["status"],
        "read": task["result"]["coverage"]["read"],
        "calls": len(calls),
    }
    results.append(record)
    print(record, flush=True)
    assert len(calls) == len(originals) == record["read"]
    assert all(
        e["operation"] == "reading.summary"
        and e["provider"] == "splash"
        and e["total_tokens"] == e["input_tokens"] + e["output_tokens"]
        and e["status"] == "success"
        for e in calls
    )
    assert all(r["verified"] and r["status"] == "answered" for r in results[:-1])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    tag = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d-%H%M%S")
    folder = Path("reports/M7.5") / (tag + "-Qwen4实测")
    chat = load_chat()
    assert chat.model_name("1") == DEEPSEEK_FLASH and chat.model_name("2") == SPLASH_MODEL
    lm = load_local_embedding({"LOCAL_EMBEDDING_ENABLED": "true"})
    folder.mkdir(parents=True, exist_ok=False)
    print(folder, flush=True)
    with (
        isolated_settings() as settings,
        live_server(
            settings=replace(settings, run_id="splash-" + tag), chat=chat, embedding=lm
        ) as server,
        authenticated(server) as http,
    ):
        results = []

        def save():
            for key, value in (("results", results), ("usage", ledger(server, 0))):
                (folder / (key + ".json")).write_text(
                    json.dumps(value, ensure_ascii=False, indent=2) + "\n"
                )

        try:
            exercise(server, http, chat, lm, results, save)
        finally:
            save()


if __name__ == "__main__":
    main()
