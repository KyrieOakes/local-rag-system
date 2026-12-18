"""E3 规划与阅读。独立虚构样本，固定 Top 5，四组真实本地 HTTP 回放，云端传输全模拟。"""

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from itertools import groupby
from statistics import median
from time import perf_counter

from backend.testing import isolated_settings
from backend.worker import run_once
from tests.m1 import MANIFEST, Upload
from tests.m2 import send
from tests.m4 import inspect_result
from tests.m4_replay import MODEL, SPACE, scenario

K = 5
ARMS = ("top_k", "enumerate", "rule", "model")
FROZEN_SHA256 = "1ef7b512e80cd582d7b2127a9dc71fff15c3820402eabc7803dd8907188c0e8b"
# 样本编号、工作日、上传日、标题、完整证据句。一天内可能有多份短笔记。
# 月份固定为 2026 年 12 月，M 开头的会议纪要与目标日志主题重叠。
DOCUMENTS = (
    ("R01", 8, 8, "任务清单", ("离线任务草稿已经恢复。", "跨设备续写尚未启用。")),
    ("R02", 8, 8, "看板", ("看板增加了负责人筛选。",)),
    ("R03", 8, 8, "下载", ("报表导出改为后台执行。",)),
    ("R04", 8, 8, "提醒", ("到期通知提前到上午九点。",)),
    ("R05", 8, 8, "数据同步", ("同步间隔缩短为 15 分钟。", "弱网复测计划下周完成。")),
    ("R06", 8, 9, "预览", ("预览页完成了横向滚动修复。",)),
    ("R07", 8, 9, "主题", ("夜间模式目前仅对体验组开放。",)),
    ("R08", 8, 10, "日历", ("日历已支持跨月查看。",)),
    ("R09", 7, 8, "导入", ("批次导入上限调整为 40 份。",)),
    ("R10", 9, 9, "检索", ("关键词高亮问题已经修复。", "语音输入未进入本轮开发。")),
    ("R11", 9, 10, "撤销", ("撤销窗口延长到 12 秒。",)),
    ("R12", 10, 10, "归档", ("归档预览已上线。", "归档还原功能仍待评审。")),
    ("M01", 8, 8, "数据同步评审", ("建议将同步间隔改为 5 分钟。",)),
    ("M02", 9, 10, "归档评审", ("建议下次会议讨论归档还原功能。",)),
)


@dataclass(frozen=True)
class Task:
    number: str
    question: str
    day: int
    field: str
    required: tuple[str, ...]

    @property
    def date(self):
        return f"2026-12-{self.day:02d}"

    def explicit_scope(self):
        # 只提供题面已知的日期和文档类别，绝不把标注的文档 ID 当作筛选条件。
        return {
            "kind": "开发日志",
            "date_field": self.field,
            "date_from": self.date,
            "date_to": self.date,
            "uploaded_by_me": self.field == "uploaded_at",
        }


_D8 = ("R01", "R02", "R03", "R04", "R05", "R06", "R07", "R08")
_D9 = ("R10", "R11")
_TASKS = (
    Task("E3-01", "2026 年 12 月 8 日记录的开发日志都做了哪些工作？", 8, "business_date", _D8),
    Task(
        "E3-02",
        "2026 年 12 月 8 日我上传的开发日志都做了哪些工作？",
        8,
        "uploaded_at",
        ("R01", "R02", "R03", "R04", "R05", "R09"),
    ),
    Task("E3-03", "回顾 2026 年 12 月 9 日开发日志中的进展。", 9, "business_date", _D9),
    Task(
        "E3-04",
        "总结 2026 年 12 月 9 日我上传的开发日志。",
        9,
        "uploaded_at",
        ("R06", "R07", "R10"),
    ),
    Task("E3-05", "2026 年 12 月 10 日的开发日志做了什么？", 10, "business_date", ("R12",)),
    Task(
        "E3-06",
        "回顾 2026 年 12 月 10 日我上传的开发日志。",
        10,
        "uploaded_at",
        ("R08", "R11", "R12"),
    ),
    Task(
        "E3-07",
        "2026 年 12 月 8 日的开发日志，那天留下的内容能串起来说说吗？",
        8,
        "business_date",
        _D8,
    ),
    Task("E3-08", "2026 年 12 月 9 日的开发日志，帮我捋一捋吧。", 9, "business_date", _D9),
    Task("E3-09", "总结 2026 年 12 月 11 日的开发日志。", 11, "business_date", ()),
)
_FACTS = {label: facts for label, _, _, _, facts in DOCUMENTS}


def fingerprint():
    data = {
        "version": "e3-text-v1",
        "clock": MANIFEST["now"],
        "space": SPACE,
        "documents": DOCUMENTS,
        "tasks": [vars(task) for task in _TASKS],
    }
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _verify():
    if fingerprint() != FROZEN_SHA256:
        raise ValueError("E3 冻结资料、问题或标注发生变化")
    assert len({task.number for task in _TASKS}) == len(_TASKS)
    assert len(_FACTS) == len(DOCUMENTS)
    for task in _TASKS:
        inputs = tuple(
            key
            for key, work, sent, *_ in DOCUMENTS
            if key.startswith("R") and (work if task.field == "business_date" else sent) == task.day
        )
        assert inputs == task.required


def _publish(session):
    batches = []
    for sent, group in groupby(sorted(DOCUMENTS, key=lambda row: row[2]), key=lambda row: row[2]):
        session.server.set_time(f"2026-12-{sent:02d}T09:00:00+08:00")
        files = {}
        for key, work, _, title, facts in group:
            kind = "开发日志" if key.startswith("R") else "会议纪要"
            text = f"# {title}\n2026-12-{work:02d} · {kind}\n" + "\n".join(facts) + "\n"
            files[key] = Upload(key + ".md", text.encode())
        batches.append((files, send(session.client, list(files.values()), mode="cloud")))
    session.server.set_time(MANIFEST["now"])
    run_once(session.server.settings, session.embedding)
    for files, items in batches:
        session.register(files, items)
    assert len(session.mapping) == len(DOCUMENTS) == len(session.labels)
    session.index_batches = session.query_batches.copy()
    session.query_batches.clear()


def _top_k(session, task, scope, question):
    body = {
        "space_id": SPACE,
        "scope": scope,
        "question": question,
        "limit": K,
        "allow_cloud": True,
    }
    result = session.client.post("search", json=body).raise_for_status().json()
    assert len(result["hits"]) <= K and result["date_field"] == task.field
    assert not result["diagnostics"]["rerank_attempted"]
    if result["count"]:
        assert result["mode"] == "hybrid" and result["hits"]
    ordered = []
    for hit in result["hits"]:
        doc = session.labels[hit["document_id"]]
        assert all(hit[k] == v for k, v in session.mapping[doc].items())
        if doc not in ordered:
            ordered.append(doc)
    if ordered:
        scope["document_ids"] = [session.mapping[k]["document_id"] for k in ordered]
    else:
        # 空 document_ids 在产品中代表不限文档，只有确认目录为空时才可继续。
        assert result["count"] == 0
    return ordered


def _facts(task):
    return {
        f"{key}.{number}": (key, text)
        for key in task.required
        for number, text in enumerate(_FACTS[key], 1)
    }


def _grade(task, result, tracked, bound):
    required, targets = set(task.required), _facts(task)
    matched, read = set(tracked["matched_ids"]), set(tracked["read_ids"])
    excerpts = read if result["operation"] == "topic" else set()
    covered = (read - excerpts) & required
    claims = {(key, "".join(text.split())) for key, text in bound}
    correct = {
        fact
        for fact, (key, text) in targets.items()
        if any(k == key and "".join(text.split()) in claim for k, claim in claims)
    }
    scope = result["scope"]
    date_ok = (
        scope.get("date_field") == task.field
        and scope.get("date_from") == scope.get("date_to") == task.date
    )
    return {
        "status": result["status"],
        "operation": result["operation"],
        "date_field": scope.get("date_field"),
        "date_correct": date_ok,
        "matched": sorted(matched),
        "scope_exact": matched == required,
        "required_files": len(required),
        "covered": sorted(covered),
        "missed": sorted(required - covered),
        "misread": sorted(read - required),
        "excerpts": sorted(excerpts),
        "required_facts": len(targets),
        "correct": sorted(correct),
        "missing_facts": sorted(targets.keys() - correct),
        "supported_by": tracked["source_ids"],
    }


def _one(session, task, arm):
    reading = arm in ("top_k", "enumerate")
    scope = task.explicit_scope() if reading else {}
    question = "请逐份总结。" + task.question if reading else task.question
    start = perf_counter()
    old = len(session.query_batches)
    selected = _top_k(session, task, scope, question) if arm == "top_k" else []
    result = session.query(question, scope=scope)
    elapsed = round((perf_counter() - start) * 1000, 3)
    tracked, bound = inspect_result(session, result)
    score = _grade(task, result, tracked, bound)
    calls = session.requests[-1]["chat"]
    score.update(
        selected=selected,
        elapsed_ms=elapsed,
        query_embedding_calls=len(session.query_batches) - old,
        plan_calls=sum(c["type"] == "plan" for c in calls),
        answer_calls=sum(c["type"] == "generate" for c in calls),
        mock_input=sum(c["input_units"] for c in calls),
        mock_output=sum(c["output_units"] for c in calls),
    )
    return score


def _metrics(rows):
    totals = {
        key: sum(row[key] for row in rows)
        for key in (
            "required_files",
            "required_facts",
            "date_correct",
            "scope_exact",
            "plan_calls",
            "answer_calls",
            "query_embedding_calls",
            "mock_input",
            "mock_output",
        )
    }
    return {
        **totals,
        "questions": len(rows),
        "covered_files": sum(len(row["covered"]) for row in rows),
        "correct_facts": sum(len(row["correct"]) for row in rows),
        "misread": sum(len(row["misread"]) for row in rows),
        "excerpts": sum(len(row["excerpts"]) for row in rows),
        "clarifications": sum(row["status"] == "clarify" for row in rows),
        "failures": sum(
            row["status"] in {"unavailable", "scope_changed", "cancelled"} for row in rows
        ),
        "no_evidence": sum(
            row["status"] == "no_evidence" for row in rows if not row["required_files"]
        ),
        "unanswerable": sum(not row["required_files"] for row in rows),
        "elapsed_ms": round(sum(row["elapsed_ms"] for row in rows), 3),
        "p50_ms": round(median(row["elapsed_ms"] for row in rows), 3),
    }


def _usage(session):
    # 模拟用量只存在于本次隔离库。核对每次出站与账本，保留分操作聚合，不导出请求内容。
    with session.server.connect() as conn:
        rows = conn.execute("""
            SELECT operation, status, count(*), sum(input_tokens)::bigint,
                   sum(output_tokens)::bigint, sum(total_tokens)::bigint
            FROM model_usage WHERE scope='evaluation' GROUP BY operation, status ORDER BY 1,2
        """).fetchall()
    assert all(status == "success" for _, status, *_ in rows)
    return {
        op: {"calls": calls, "input": inp, "output": out, "total": total}
        for op, _, calls, inp, out, total in rows
    }


def run():
    _verify()
    scores = {task.number: {} for task in _TASKS}
    with isolated_settings() as settings:
        with scenario(settings=settings, planner_mode="rule") as session:
            _publish(session)
            files, mapping, index_batches = session.files, session.mapping, session.index_batches
            for i, task in enumerate(_TASKS):
                pair = ("top_k", "enumerate") if i % 2 == 0 else ("enumerate", "top_k")
                for arm in (*pair, "rule"):
                    scores[task.number][arm] = _one(session, task, arm)
        with scenario(settings=settings, planner_mode="model") as session:
            session.files, session.mapping = files, mapping
            for task in _TASKS:
                scores[task.number]["model"] = _one(session, task, "model")
            ledger = _usage(session)

    metrics = {arm: _metrics([row[arm] for row in scores.values()]) for arm in ARMS}
    counts = Counter()
    for m in metrics.values():
        counts["query.plan"] += m["plan_calls"]
        counts["query.answer"] += m["answer_calls"]
        counts["query_embedding"] += m["query_embedding_calls"]
    counts["embedding"] = len(index_batches)
    assert Counter({k: row["calls"] for k, row in ledger.items()}) == counts
    for key, field in (("input", "mock_input"), ("output", "mock_output")):
        assert sum(ledger[op][key] for op in ("query.plan", "query.answer")) == sum(
            m[field] for m in metrics.values()
        )
    return {
        "dataset": {
            "version": "e3-text-v1",
            "sha256": FROZEN_SHA256,
            "documents": len(DOCUMENTS),
            "questions": len(_TASKS),
        },
        "transport": "mock",
        "model": MODEL,
        "top_k": K,
        "index_batches": index_batches,
        "scores": scores,
        "metrics": metrics,
        "ledger": ledger,
    }


def summary(data):
    labels = {
        "top_k": f"固定 Top {data['top_k']}",
        "enumerate": "枚举逐份阅读",
        "rule": "规则规划",
        "model": "受限模型规划回放",
    }
    metrics, dataset = data["metrics"], data["dataset"]
    lines = [
        "## E3 · 规划和逐份阅读",
        "",
        (
            f"{dataset['version']}，独立虚构短文 {dataset['documents']} 份，每组同题 {dataset['questions']} 问，各执行一次。"
            "覆盖工作日期、上传日期、自由表述、空日期与同主题的会议纪要干扰。标注按原文句子核对，要求结论引用对应文档和可定位原句。"
        ),
        "",
        "| 方案 | 完整阅读 / 应读 | 关键事实 / 应答 | 日期正确 / 问题 | 集合全等 | 误读 / 节选 | 澄清 / 故障 | 正确空答 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm, name in labels.items():
        m = metrics[arm]
        lines.append(
            f"| {name} | {m['covered_files']}/{m['required_files']} | {m['correct_facts']}/{m['required_facts']} "
            f"| {m['date_correct']}/{m['questions']} | {m['scope_exact']}/{m['questions']} "
            f"| {m['misread']} / {m['excerpts']} | {m['clarifications']} / {m['failures']} "
            f"| {m['no_evidence']}/{m['unanswerable']} |"
        )
    lines.extend(
        [
            "",
            "| 方案 | 规划 / 生成调用 | 查询向量调用 | 模拟输入 / 输出单位 | 中位耗时 ms | 合计耗时 ms |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for arm, name in labels.items():
        m = metrics[arm]
        lines.append(
            f"| {name} | {m['plan_calls']} / {m['answer_calls']} | {m['query_embedding_calls']} "
            f"| {m['mock_input']} / {m['mock_output']} | {m['p50_ms']:.1f} | {m['elapsed_ms']:.1f} |"
        )
    lines.append("")
    for a, b in (("top_k", "enumerate"), ("rule", "model")):
        old, new = metrics[a], metrics[b]
        docs = 100 * (new["covered_files"] - old["covered_files"]) / old["required_files"]
        facts = 100 * (new["correct_facts"] - old["correct_facts"]) / old["required_facts"]
        dates = 100 * (new["date_correct"] - old["date_correct"]) / old["questions"]
        ms = new["elapsed_ms"] - old["elapsed_ms"]
        regressions, gains = [], []
        for number, scores in data["scores"].items():
            left, right = scores[a], scores[b]
            if any(set(left[k]) - set(right[k]) for k in ("correct", "covered")) or (
                left["date_correct"] and not right["date_correct"]
            ):
                regressions.append(number)
            if any(set(right[k]) - set(left[k]) for k in ("correct", "covered")) or (
                right["date_correct"] and not left["date_correct"]
            ):
                gains.append(number)
        lines.append(
            f"- {labels[a]} → {labels[b]}，完整阅读率 {docs:+.1f}、关键事实覆盖率 {facts:+.1f}、日期口径准确率 {dates:+.1f} 个百分点，"
            f"总耗时 {ms:+.1f} ms，耗时降幅 {-ms / old['elapsed_ms']:+.1%}。"
            f"改善题 {', '.join(gains) or '无'}。退步题 {', '.join(regressions) or '无'}。"
        )
    lines.extend(
        [
            "",
            (
                "阅读对照固定显式日期、类别和规则规划，同一问题前均加「请逐份总结」。一组先用混合检索取前五段，再逐份读候选所属文件，另一组枚举全部匹配资料。"
                "两组按问题交替先后。规划对照只提交原问题，移除显式筛选，在同一隔离库先跑规则再打开受限规划。日期、权限与版本始终由后端校验。"
                "统计以题和文件或事实的组合为单位，相同文件出现在不同题时分别计入。只读节选不算完整阅读。"
            ),
            "",
            (
                "耗时覆盖实际本地请求，排除事后原件核对。数据库缓存未清空，未模拟网络时延。"
                "模型传输使用固定回放，仅按输入线索建议操作、逐句复述证据。模拟输入输出按短英文数字串和单个其他字符估算，"
                "已与隔离账本核对，不代表真实分词、实付费用或真实模型能力。向量为本地词频映射，未提供 token。"
                "保留完整回顾先枚举的约束。是否采用模型规划还需独立真实模型和更大样本评估。"
            ),
        ]
    )
    return "\n".join(lines)
