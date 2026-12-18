"""M7 仅在显式运行时，用虚构会议和两版通知验证真实云端多轮与本机向量。"""

import argparse
from collections import Counter
from pathlib import Path
from time import perf_counter

from backend.app.judge import EVIDENCE, FOLLOWUP, INTENT, REVIEW
from backend.app.local_index import index_batch
from backend.app.models import LOCAL_MODEL, load_local_embedding
from backend.testing import live_server
from backend.worker import run_once
from tests.m1 import Upload, authenticated, fixture
from tests.m2 import send
from tests.m4 import exact_quote
from tests.office_collect import ledger
from tests.office_judge import totals
from tests.office_source import save
from tests.run_m61_cloud import client, target_for


def exercise(server, http, lm, rows):
    raw = {}

    def publish(files):
        items = send(http, files)
        assert all(item["status"] == "received" for item in items)
        raw.update(
            {
                i["version_id"]: f.content.decode("utf-8-sig")
                for i, f in zip(items, files, strict=True)
            }
        )
        assert run_once(server.settings, lm) == len(files)
        while index_batch(server.settings, lm):
            pass
        return items

    info = {"space_id": "team_a", "conversation_id": "synthetic-meetings"}

    def ask(name, question, expected, **kwargs):
        req = dict(info, question=question, request_id=f"m7-{len(rows) + 1}", **kwargs)
        start = perf_counter()
        answer = http.post("query", json=req, timeout=95).raise_for_status().json()
        sources = {s["id"]: s for s in answer["sources"]}
        exact = all(exact_quote(raw[s["version_id"]], s) for s in sources.values())
        exact &= all(
            c["source_ids"] and all(sources[k]["quote"] == c["text"] for k in c["source_ids"])
            for c in answer["claims"]
        )
        row = {
            "case": name,
            "status": answer["status"],
            "operation": answer["operation"],
            "documents": len(answer["documents"]),
            "source_count": len(sources),
            "exact_quotes": exact,
            "judgment": answer.get("judgment"),
            "elapsed_ms": round((perf_counter() - start) * 1000),
            "passed": bool(exact and answer["status"] == expected),
        }
        rows.append(row)
        return answer, req

    old = Upload("工作餐通知.md", "# 工作餐通知\n午餐单价为八元。\n第一批安排在周一送达。".encode())
    _, chosen, v1 = publish([fixture("D"), fixture("E"), old])
    (v2,) = publish(
        [
            Upload(
                old.name,
                "# 工作餐通知\n午餐单价为八元。\n第一批改为周二送达。".encode(),
                v1["version_id"],
            )
        ]
    )
    question = "讨论性能测试的是哪次会？"
    reply, _ = ask("识别多场会议", question, "clarify")
    options = (reply.get("clarification") or {}).get("options", [])
    option = next((o for o in options if "E.md" in o["label"]), None)
    rows[-1]["passed"] &= bool(option and any("D.md" in o["label"] for o in options))
    if option:
        card = reply["clarification"]
        selected, _ = ask(
            "用户确认会议",
            question,
            "answered",
            feedback={"id": card["id"], "revision": card["revision"], "option_id": option["id"]},
        )
        rows[-1]["passed"] &= selected["read_ids"] == [chosen["document_id"]]
        follow, req = ask(
            "继承会议与二次判读",
            "评审为什么顺延？请核实原因。",
            "answered",
            review_mode="selective",
        )
        rows[-1]["passed"] &= follow["read_ids"] == [
            chosen["document_id"]
        ] and "峰值流量样本" in str(follow["claims"])
        before = len(ledger(server, 0))
        replay = http.post("query", json=req).raise_for_status().json()
        restored = (
            http.get("query/requests/" + req["request_id"], params=info).raise_for_status().json()
        )
        history = (
            http.get("conversations/" + info["conversation_id"], params={"space_id": "team_a"})
            .raise_for_status()
            .json()
        )
        extra = len(ledger(server, 0)) - before
        rows.append(
            {
                "case": "重入和刷新",
                "status": restored["status"],
                "extra_calls": extra,
                "passed": replay == follow == restored["result"] == history["turns"][-1]["result"]
                and extra == 0,
            }
        )
        reset, _ = ask("转到新问题", "另外，列出资料库里所有文件。", "answered")
        rows[-1]["passed"] &= reset["operation"] == "catalog" and reset["coverage"]["matched"] == 3
    versions = (
        http.get(f"documents/{v2['document_id']}/versions", params={"space_id": "team_a"})
        .raise_for_status()
        .json()["versions"]
    )
    refs = [{k: v[k] for k in ("document_id", "version_id", "build_id")} for v in versions]
    for label, prompt, terms in [
        ("变更原句", "请对比两版工作餐通知的送达时间。", ("周一", "周二")),
        ("相同原句", "两版工作餐通知的午餐单价是否一致？分别核对两版。", ("八元",)),
    ]:
        diff, _ = ask(label, prompt, "answered", scope={"version_refs": refs, "clear": True})
        rows[-1]["passed"] &= {s["version_id"] for s in diff["sources"]} == {
            v1["version_id"],
            v2["version_id"],
        } and all(word in str(diff["claims"]) for word in terms)
    return len(rows) == 7


def run(out):
    if not __debug__:
        raise ValueError("请开启断言检查")
    out.mkdir(parents=True, exist_ok=False)
    lm = load_local_embedding({"LOCAL_EMBEDDING_ENABLED": "true"})
    chat = client()
    target = target_for(chat)
    rows = []
    complete = False
    error = None
    with live_server(embedding=lm, chat=chat) as server, authenticated(server) as http:
        try:
            complete = exercise(server, http, lm, rows)
        except Exception as exc:  # noqa: BLE001 保留实测账本，不把 HTTP 内容写入报告
            error = type(exc).__name__
        finally:
            events = ledger(server, 0)
    save(out / "usage.json", events)
    counts = Counter(e["operation"] for e in events)
    cloud = [e for e in events if e["provider"] == target.provider]
    valid = all(
        e["status"] == "success"
        and e["scope"] == "evaluation"
        and (
            (
                e["operation"] in ("embedding", "query_embedding")
                and e["model"] == LOCAL_MODEL
                and e["provider"] == "lmstudio"
            )
            or (
                e["operation"] in (INTENT, EVIDENCE, FOLLOWUP, REVIEW)
                and e["model"] == target.model
                and e["provider"] == target.provider
            )
        )
        for e in events
    )
    valid &= all(
        counts[k] for k in ("embedding", "query_embedding", INTENT, EVIDENCE, FOLLOWUP, REVIEW)
    )
    ok = complete and valid and all(item["passed"] for item in rows)
    save(
        out / "results.json",
        {"passed": ok, "counts": counts, "rows": rows, "cloud": totals(cloud), "error": error},
    )
    lines = [
        "# M7 真实多轮联调",
        "",
        f"{target.title}，本机 2560 维向量，精排关闭。使用合成会议和通知，未导入用户资料。",
        "",
        f"通过 {sum(r['passed'] for r in rows)}/7，实际记录 {len(rows)} 项。计量链路{'通过' if valid else '存在缺口'}。",
        "",
        f"云端 {len(cloud)} 次，已知标价合计 {totals(cloud)['known_cny']:.6f} 元，实际扣费未知。",
        "",
        "| 情景 | 返回 | 核对 |",
        "|---|---|---|",
    ]
    lines.extend(
        f"| {r['case']} | {r['status']} | {'通过' if r['passed'] else '未通过'} |" for r in rows
    )
    lines.extend(["", "[逐项记录](results.json) · [调用明细](usage.json)", ""])
    (out / "summary.md").write_text("\n".join(lines))
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    raise SystemExit(run(parser.parse_args().output))
