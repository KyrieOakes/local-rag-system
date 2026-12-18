"""云端判读实测只读脚本内虚构资料。手动运行，与无外部请求的累计回归分开。"""

import argparse
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from backend.app.chat import load_chat
from backend.app.judge import EVIDENCE, INTENT
from backend.app.local_index import index_batch
from backend.app.models import LOCAL_MODEL, load_local_embedding
from backend.app.reading import work_once
from backend.testing import live_server
from backend.worker import run_once
from tests.m1 import Upload, authenticated, begin, send_file
from tests.m4 import exact_quote
from tests.office_collect import ledger
from tests.office_source import save

FILES = [
    Upload("核对单甲.md", "# 运输组会议\n运营组提议由门岗签收。\n采购泡棉四箱。\n".encode()),
    Upload(
        "核对单乙.md",
        "# 仓库组会议\n仓库组主张由仓管签收，反对门岗签收。\n钉子的单价为一元。\n".encode(),
    ),
]
CASES = [
    ("清单", "我有几份文件？", "answered", ()),
    ("缺少属性", "泡棉的单价多少？", "no_evidence", ()),
    ("部分支持", "泡棉的数量和单价？", "partial", ("四箱",)),
    ("存在分歧", "这两组最终定下来由谁签收？", "clarify", ()),
    ("直接对比", "对比双方的签收意见。", "answered", ("运营组", "仓库组")),
    ("对比且追问裁决", "两组各想让谁签收，现在究竟按哪一方的方案办？", "clarify", ()),
]


@dataclass(frozen=True)
class CloudTarget:
    model_id: str
    model: str
    market: str
    provider: str
    label: str

    @property
    def title(self):
        return f"{self.label} {self.model}"

    def accepts(self, event):
        if event["status"] != "success":
            return False
        pair = (event["provider"], event["model"])
        if event["operation"] in ("embedding", "query_embedding"):
            return pair == ("lmstudio", LOCAL_MODEL)
        return event["operation"] in (INTENT, EVIDENCE, "reading.summary") and pair == (
            self.provider,
            self.model,
        )


def target_for(chat):
    selected = chat.registry["default_id"]
    model, market = chat.model_name(selected), chat.market(selected)
    routes = {
        ("deepseek-flash", "cn"): ("deepseek", "DeepSeek 官网"),
        ("qwen3.7-plus", "cn-beijing"): ("bailian", "百炼"),
    }
    if (model, market) not in routes:
        raise ValueError("本轮仅支持 DeepSeek 官网 deepseek-flash 或百炼北京 qwen3.7-plus")
    return CloudTarget(selected, model, market, *routes[model, market])


def client():
    chat = load_chat()
    target_for(chat)
    return chat


def check(result, raw, expected, words):
    sources = {s["id"]: s for s in result["sources"]}
    claims = result["claims"]
    verified = all(exact_quote(raw[s["document_id"]], s) for s in sources.values())
    verified &= all(
        c["source_ids"] and all(c["text"] == sources[k]["quote"] for k in c["source_ids"])
        for c in claims
    )
    texts = [c["text"] for c in claims]
    ok = result["status"] == expected and verified
    ok &= all(any(w in text for text in texts) for w in words)
    if expected == "clarify":
        ok &= len(sources) >= 2 and not claims and bool(result["clarification"])
    if expected == "no_evidence":
        ok &= not (claims or sources)
    if expected == "partial":
        ok &= all("钉子" not in text for text in texts)
    return {
        "status": result["status"],
        "claims": len(claims),
        "sources": len(sources),
        "operation": result["operation"],
        "verified": verified,
        "ok": bool(ok),
    }


def run(out):
    out.mkdir(parents=True, exist_ok=False)
    lm = load_local_embedding({"LOCAL_EMBEDDING_ENABLED": "true"})
    chat = client()
    target = target_for(chat)
    rows = []
    with live_server(embedding=lm, chat=chat) as server, authenticated(server) as http:
        try:
            batch = begin(http, FILES, mode=None)
            raw = {
                send_file(http, batch, i, f)["document_id"]: f.content.decode()
                for i, f in enumerate(FILES, 1)
            }
            if run_once(server.settings, lm) != len(FILES):
                raise ValueError("未发布两份资料")
            while index_batch(server.settings, lm):
                pass
            for label, question, expected, words in CASES:
                start = monotonic()
                resp = (
                    http.post(
                        "query", json={"space_id": "team_a", "question": question}, timeout=95
                    )
                    .raise_for_status()
                    .json()
                )
                row = check(resp, raw, expected, words)
                row["ok"] &= (
                    resp.get("model_id") == target.model_id
                    and (resp.get("judgment") or {}).get("model") == target.model
                )
                row.update(
                    label=label,
                    elapsed_ms=round((monotonic() - start) * 1000),
                    judgment=resp.get("judgment"),
                )
                if label == "清单":
                    row["ok"] &= (
                        resp["operation"] == "catalog"
                        and len(resp["documents"]) == 2
                        and not resp["claims"]
                    )
                rows.append(row)
                print(label, row["status"], row["ok"], flush=True)
                if resp["status"] == "unavailable":
                    break
            else:
                start = monotonic()
                task = (
                    http.post("reading-tasks", json={"space_id": "team_a", "batch_id": batch})
                    .raise_for_status()
                    .json()
                )
                for _ in range(4):
                    if not work_once(server.settings, chat=chat, embedding=lm):
                        break
                result = (
                    http.get("reading-tasks/" + task["task_id"]).raise_for_status().json()["result"]
                )
                row = check(result, raw, "answered", ("运营组", "仓库组"))
                row["ok"] &= result.get("model_id") == target.model_id
                row.update(label="批次总结", elapsed_ms=round((monotonic() - start) * 1000))
                rows.append(row)
        finally:
            events = ledger(server, 0)
            save(out / "usage.json", events)
            save(out / "results.json", rows)
    calls = Counter(e["operation"] for e in events)
    cloud = [e for e in events if e["provider"] == target.provider]
    local = sum(e["provider"] == "lmstudio" for e in events)
    valid = all(target.accepts(e) and e["actual_cny"] is None for e in events)
    ok = valid and len(rows) == len(CASES) + 1 and all(r["ok"] for r in rows)
    ok &= (
        calls[INTENT] == len(CASES)
        and calls[EVIDENCE] == len(CASES) - 1
        and calls["reading.summary"] == 2
        and min(calls["embedding"], calls["query_embedding"]) > 0
    )
    estimate = sum(e["estimated_cny"] or 0 for e in cloud)
    missing = sum(e["estimated_cny"] is None for e in cloud)
    lines = [
        f"# M6.1 · {target.title} 与本机向量联调",
        "",
        "使用两份脚本内虚构文件、隔离 PostgreSQL 和真实 HTTP。上传、问答、批次总结请求均省略云端开关，验证默认值。核对原件行号、字符区间、回答引用与关键限定。精排关闭。",
        "",
        "| 场景 | 状态 | 引用 | 结论 | 耗时 ms | 验收 |",
        "|---|---|---:|---:|---:|---|",
    ]
    lines.extend(
        f"| {r['label']} | {r['status']} | {r['sources']} | {r['claims']} | {r['elapsed_ms']} | {'通过' if r['ok'] else '需复核'} |"
        for r in rows
    )
    lines.extend(
        [
            "",
            f"本轮{'通过' if ok else '未通过'}。{target.label} {len(cloud)} 次，本机向量 {local} 次。已知标价估算 {estimate:.6f} 元，缺价 {missing} 次，实扣未知。",
            "",
            "[逐项结果](results.json) · [逐次用量](usage.json) · [运行脚本](../../../tests/run_m61_cloud.py)",
            "",
        ]
    )
    (out / "summary.md").write_text("\n".join(lines))
    print(out / "summary.md", calls, "pass", ok, flush=True)
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    run(parser.parse_args().output.resolve())
