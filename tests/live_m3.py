"""手动执行 E2。仅限经摘要校验的五份虚构原件与二十道既有问题，按次计费。"""

import argparse
import json
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path

from psycopg.rows import dict_row

from backend.app.config import Settings
from backend.app.database import connect
from backend.app.models import EmbeddingClient
from backend.app.retrieval import BRANCH_N, RRF_K
from backend.testing import isolated_settings
from evaluation import e2


@dataclass(frozen=True)
class _EvaluationClient:
    """隔离数据和开发账本。真实 HTTP 发起前已在持久账本登记，清理临时库无需转录。"""

    client: EmbeddingClient
    ledger: Settings

    def __getattr__(self, name):
        return getattr(self.client, name)

    def embed(self, texts, *, meter):
        if (
            meter.scope != "evaluation"
            or meter.settings.schema == "app"
            or (meter.user_id, meter.space_id) != ("u1", "team_a")
        ):
            raise ValueError("实测仅允许隔离测试的固定演示账号。")
        return self.client.embed(texts, meter=replace(meter, settings=self.ledger, build_ids=()))


def _usage(settings, run_id):
    with connect(settings, row_factory=dict_row) as conn:
        return conn.execute(
            """
            SELECT operation,profile,model,status,item_count,latency_ms,total_tokens,
                   token_source,estimated_cny,price_version,actual_cny,error_code
            FROM model_usage WHERE scope='evaluation' AND run_id=%s
              AND user_id='u1' AND space_id='team_a'
            ORDER BY started_at,event_id
        """,
            (run_id,),
        ).fetchall()


def _save(file, value):
    file.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )


def _total(rows, key):
    values = [row[key] for row in rows]
    if not values or None in values:
        return "未提供"
    total = sum(values)
    return format(total, "f") if isinstance(total, Decimal) else str(total)


def collect(out: Path, client, ledger: Settings, run_id: str):
    out.mkdir(parents=True, exist_ok=False)
    if _usage(ledger, run_id):
        raise ValueError("实测标签已经存在，请勿重复记账。")
    live = ledger.schema == "app"
    if live and client._transport is not None:
        raise ValueError("模拟结果不能记入开发账本。")
    report = [
        f"# M3 · E2 {'百炼实测' if live else '模拟计量验证'}",
        "",
        "实验标签 " + run_id,
        "",
        (
            f"模型 {client.model}，{client.dimensions} 维。每路最多 {BRANCH_N} 段，RRF k={RRF_K}。"
            "精排关闭。仅限冻结的 E1 虚构样本，未使用 M2.5 数据。"
        ),
        "",
        "[脱敏用量记录](usage.json)",
        "",
    ]
    result = None
    try:
        with isolated_settings() as settings:
            result = e2.run(
                client=_EvaluationClient(client, ledger), settings=replace(settings, run_id=run_id)
            )
        _save(out / "e2.json", result)
    finally:
        rows = _usage(ledger, run_id)
        _save(out / "usage.json", rows)
        report.extend(
            [
                "| 阶段 | 请求数 | 成功 | 输入条数 | token | 标价估算（元） | 实扣（元） |",
                "|---|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for label, op in (("入库", "embedding"), ("查询", "query_embedding"), ("总计", None)):
            part = [r for r in rows if op is None or r["operation"] == op]
            report.append(
                f"| {label} | {len(part)} | {sum(r['status'] == 'success' for r in part)} "
                f"| {_total(part, 'item_count')} | {_total(part, 'total_tokens')} "
                f"| {_total(part, 'estimated_cny')} | {_total(part, 'actual_cny')} |"
            )
        report.extend(
            [
                "",
                "任一请求缺少对应数据则该项合计显示未提供。标价按请求时的版本估算，实扣以账单为准。",
                "",
            ]
        )
        if result is None:
            report.append("回放中断，未产出完整比较。保留已登记的用量，未自动重试。")
        else:
            report.extend(["[逐题结果](e2.json)", "", e2.summary(result)])
        (out / "summary.md").write_text("\n".join(report) + "\n", encoding="utf-8")


def main(argv=None):
    """旧版结果可离线回放，禁止重新向云端提交向量请求。"""
    parser = argparse.ArgumentParser(description="M5.5 已停用旧版云向量实验。", allow_abbrev=False)
    parser.parse_args(argv)
    parser.error("请使用 python -B -m tests.live_local reports/M5.5/新目录。")


if __name__ == "__main__":
    main()
