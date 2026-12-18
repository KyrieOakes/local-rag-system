"""首轮偏差复测。保留原失败记录，仅回放 compare 建议和单份多分句总结，总上限四次。"""

import argparse
import json
from collections import Counter
from dataclasses import replace
from time import perf_counter

import httpx
import psycopg

from backend.testing import isolated_settings, live_server
from backend.worker import run_once
from tests import live_m4 as base
from tests.m1 import authenticated
from tests.m4 import inspect_result
from tests.m4_replay import Session


class _OncePerOperation(base._Budget):
    def reserve(self, meter, operation):
        if (
            operation not in ("embedding", "query_embedding", "query.answer", "reading.summary")
            or self.calls[operation]
        ):
            raise ValueError("拒绝重复请求和额外规划。")
        return super().reserve(meter, operation)


class _ReplayDecision(base._Restricted):
    def plan(self, question, *, model_id, meter, cancelled):
        if model_id != "1" or question != base.TOPIC or cancelled():
            raise ValueError("仅允许回放指定主题。")
        self.budget.advice = "compare"
        # 首轮实际记录了操作，未保存原始词表。回放不添加模型推测词。
        return {"operation": self.budget.advice, "terms": []}


def _run(session, files, report):
    # 同一组资料，单独将首轮漏掉的 B 放在一个批次。
    batch, first = base._upload(session.client, [files["B"]])
    _, rest = base._upload(session.client, [files[k] for k in "ADG"])
    run_once(session.server.settings, session.embedding)
    session.register({k: files[k] for k in "BADG"}, first + rest)
    start = perf_counter()
    result = (
        session.client.post("query", json={**base.OWNER, "question": base.TOPIC})
        .raise_for_status()
        .json()
    )
    budget = session.chat.budget
    report["replayed_suggestion"] = budget.advice
    report["topic"] = {
        **base._audit(session, result, "topic"),
        "elapsed_ms": base._ms(start),
        "operation": result["operation"],
        "trace_id": result["trace_id"],
        "model_supported": budget.proposals.get(result["trace_id"]) == [["G"]],
    }
    start = perf_counter()
    task, traces = base._batch(session, batch)
    result = task["result"]
    session.requests.append({})
    tracked, bound = inspect_result(session, result)
    correct = files["B"].content.decode().splitlines()[-1]
    report["summary"] = {
        **tracked,
        "elapsed_ms": base._ms(start),
        "trace_id": traces[0],
        "status": task["status"],
        "audit_passed": bound == [("B", correct)] and tracked["quotes_valid"],
        "model_supported": budget.proposals.get(traces[0]) == [["B"]],
        "confirmed_quotes": [text for key, text in bound if key == "B" and text == correct],
    }


def collect(out, embedding, chat, ledger, run_id, *, confirm_bailian=False):
    live = base._validate(embedding, chat, ledger, confirm_bailian)
    files = base._fixtures()
    if base._usage(ledger, run_id):
        raise ValueError("实验标签已使用。")
    out.mkdir(parents=True, exist_ok=False)
    report = {
        "live": live,
        "run_id": run_id,
        "passed": False,
        "digests": base.DIGESTS,
        "prompt_version": base.PROMPT_VERSION,
    }
    try:
        with isolated_settings() as config:
            local = replace(config, run_id=run_id)
            budget = _OncePerOperation(local, ledger, files)
            emb = _ReplayDecision(embedding, budget)
            gen = _ReplayDecision(chat, budget)
            with (
                live_server(settings=local, embedding=emb, chat=gen, planner_mode="auto") as server,
                authenticated(server) as http,
            ):
                http.timeout = httpx.Timeout(100, connect=5)
                _run(Session(server, http, emb, gen, None), files, report)
    except (
        ValueError,
        RuntimeError,
        AssertionError,
        KeyError,
        IndexError,
        httpx.HTTPError,
        psycopg.Error,
    ) as exc:
        report["failure_type"] = type(exc).__name__
    rows = base._usage(ledger, run_id)
    report["passed"] = bool(
        "summary" in report
        and report["replayed_suggestion"] == "compare"
        and report["topic"]["operation"] == "topic"
        and report["topic"]["status"] == "answered"
        and report["summary"]["status"] == "completed"
        and all(
            report[k]["model_supported"] and report[k]["audit_passed"] for k in ("topic", "summary")
        )
        and Counter(x["operation"] for x in rows)
        == Counter(("embedding", "query_embedding", "query.answer", "reading.summary"))
        and all(x["status"] == "success" and x["attempt"] == 1 for x in rows)
    )
    for filename, data in (("answers", report), ("usage", rows)):
        (out / f"{filename}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
        )
    lines = [
        "# M4 · 两个偏差的限额复测",
        "",
        f"实验 {run_id}，{'真实百炼传输' if live else '本机模拟'}。本轮{'通过' if report['passed'] else '未通过'}。提示词 {base.PROMPT_VERSION}。",
        "",
        "首轮规划建议 compare，未记录模型给出的词表。本轮固定复现这项建议，词表留空，验证服务端仍会锁定编号并走主题检索。使用相同四份虚构资料，将首轮提取不完整的 B 单独放在一个批次。仅重新执行入库、问题向量化、主题回答和 B 的摘要。没有重新调用规划模型，没有重跑完整三场景。",
        "",
        "| 场景 | 最终引用 | 原句核验 | 模型独立提取 | 本机耗时（毫秒） |",
        "|---|---|---|---|---|",
    ]
    for key in ("topic", "summary"):
        item = report.get(key)
        if item:
            lines.append(
                f"| {key} | {'、'.join(item['source_ids'])} | {item['audit_passed']} | {item['model_supported']} | {item['elapsed_ms']} |"
            )
    lines += [
        "",
        f"共 {len(rows)} 次请求，供应商报告 {base._total(rows, 'total_tokens') or '未知'} token，标价估算 {base._total(rows, 'estimated_cny') or '未知'} 元。未提供实扣。",
        "",
        "[回答与引用](answers.json) · [逐条用量](usage.json)",
    ]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report


def main(argv=None):
    """旧版结果可离线回放，禁止重新向云端提交向量请求。"""
    parser = argparse.ArgumentParser(description="M5.5 已停用旧版云向量实验。", allow_abbrev=False)
    parser.parse_args(argv)
    parser.error("请使用 python -B -m tests.live_local reports/M5.5/新目录。")


if __name__ == "__main__":
    main()
