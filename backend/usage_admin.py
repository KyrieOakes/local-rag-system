"""仅在本机命令行使用。归档独立百炼实测，或把已核实的账单金额与事件关联。"""

import argparse
import csv
import json
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from .app.config import Settings
from .app.database import connect
from .app.usage import Usage, price


def record_probe(settings, report):
    """实测服务会清理临时库，只带回一条不含正文的用量。相同实测可安全重放。"""
    stamp = datetime.fromisoformat(report["time"])
    if (
        stamp.utcoffset() is None
        or report["model"] != "text-embedding-v4"
        or report["provider"] != "阿里云百炼"
        or report["requests"] != 1
        or len(report["usage"]) != 1
    ):
        raise ValueError("只接收本项目单次向量实测的记录。")
    [row] = report["usage"]
    success = row["outcome"] in ("ok", "success")
    if row["items"] != 2 or type(row["elapsed_ms"]) is not int or row["elapsed_ms"] < 0:
        raise ValueError("实测记录格式无效。")
    # 旧版回放只记录了累计 token 和采集时间。该向量模型只计输入。
    u = Usage("embedding")
    u.observe({"usage": {"total_tokens": row["tokens"]}})
    market = report.get("market", "unknown")
    rates = price("bailian", report["model"], market, u)
    eid = uuid5(NAMESPACE_URL, "myrag/bailian-probe/" + stamp.isoformat())
    profile = f"probe.{int(report['dimensions'] or 0)}d"
    with connect(settings) as db:
        db.execute(
            """
          INSERT INTO model_usage(event_id,request_group,started_at,user_id,space_id,scope,
             provider,model,operation,profile,run_id,status,latency_ms,item_count,input_tokens,
             output_tokens,total_tokens,token_source,price_version,input_rate,output_rate,estimated_cny)
          VALUES(%s,%s,%s,'u1','team_a','evaluation','bailian',%s,'embedding',%s,'M2-probe',
                 %s,%s,2,%s,%s,%s,%s,%s,%s,%s,%s)
          ON CONFLICT(event_id) DO NOTHING
        """,
            (
                eid,
                eid,
                stamp,
                report["model"],
                profile,
                "success" if success else "failed",
                row["elapsed_ms"],
                u.input_tokens,
                u.output_tokens,
                u.total_tokens,
                u.source,
                rates.version,
                rates.input,
                rates.output,
                rates.estimated,
            ),
        )
    return eid


def reconcile(settings, stream):
    """仅补齐未知金额。整批事务，禁止重复分摊和静默覆盖历史账单。"""
    rows = csv.DictReader(stream)
    if rows.fieldnames != ["event_id", "actual_cny"]:
        raise ValueError("仅接受两列 event_id,actual_cny。")
    count = 0
    with connect(settings) as db:
        for n, row in enumerate(rows, 2):
            raw = row.get("actual_cny") or ""
            if None in row or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,12})?", raw):
                raise ValueError(f"第 {n} 行金额格式错误。")
            try:
                eid = UUID(row["event_id"])
            except (ValueError, TypeError):
                raise ValueError(f"第 {n} 行事件编号无效。") from None
            amount = Decimal(raw)
            existing = db.execute(
                "SELECT actual_cny FROM model_usage WHERE event_id=%s FOR UPDATE", (eid,)
            ).fetchone()
            if not existing or existing[0] not in (None, amount):
                raise ValueError(f"第 {n} 行不存在或金额与历史不符，整批取消。")
            if existing[0] is None:
                db.execute("UPDATE model_usage SET actual_cny=%s WHERE event_id=%s", (amount, eid))
                count += 1
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("archive-probe", "reconcile"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--market", choices=("cn-beijing", "unknown"))
    args = parser.parse_args()
    with args.path.open(encoding="utf-8-sig", newline="") as stream:
        if args.command == "archive-probe":
            sample = json.load(stream)
            if args.market:
                sample.setdefault("market", args.market)
            print("已归档评测事件", record_probe(Settings.load(), sample))
        else:
            print("本次新增实扣记录", reconcile(Settings.load(), stream))
