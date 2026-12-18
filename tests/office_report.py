"""采集进程结束后，离线重新读取白名单和标准证据。"""

from collections import Counter
from statistics import fmean

from evaluation.office_v1 import score
from evaluation.office_v1.core import in_scope
from tests.office_answers import diagnose
from tests.office_judge import (
    PROVIDER_NAMES,
    RUN_IDS,
    answer_run_id,
    cloud_run,
    counts,
    totals,
    uses_cloud,
    validate_judged,
)
from tests.office_source import HYBRID_STAGES, OFFICE, SCALES, read, save

TASKS = {
    "single": "单文事实",
    "multi": "多文综合",
    "time": "时间范围",
    "fuzzy": "模糊回忆",
    "conflict": "分歧",
    "summary": "汇总统计",
    "absent": "无证据",
    "access": "权限",
}


def pct(value):
    return "未测" if value is None else f"{value:.2%}"


def ratio(values):
    measured = [v for v in values if v is not None]
    return pct(fmean(measured)) if measured else "未测"


def consistent(rows, details, suite, track, hybrid=False, *, judged=None):
    ids = {
        i
        for i, q in suite.questions.items()
        if track == "answer" or "retrieval" in q["eval_tracks"]
    }
    if {r["id"] for r in rows} != ids or len(rows) != len(ids) or set(details) != ids:
        raise ValueError("未完整采集适用题目或存在重复，不能汇总")
    for r in rows:
        events = details[r["id"]].get("events", []) if hybrid else []
        if judged:
            from tests.office_collect import usage

            detail = details[r["id"]]
            success = any(
                e["operation"] == "judge_intent" and e["status"] == "success" for e in events
            )

            if (
                not hybrid
                or track != "answer"
                or r.get("review")
                or r["usage"] != usage(events)
                or success != bool(detail.get("intent"))
            ):
                raise ValueError("判读采集范围或用量不正确")
            validate_judged(
                events,
                run_id=answer_run_id(detail, judged),
                status=r["status"],
                detail=detail,
                config=judged,
            )
            continue
        if (
            r.get("review")
            or r.get("usage", {}).get("calls") != len(events)
            or any(
                e.get("provider") != "lmstudio"
                or e.get("operation") != "query_embedding"
                or e.get("status") != "success"
                for e in events
            )
        ):
            raise ValueError("原始采集不允许人工复核或非预期的模型调用")
    for row in rows:
        if row["status"] == "ok" and (
            ("ranked" in row) != (track == "retrieval") or ("action" in row) != (track == "answer")
        ):
            raise ValueError("记录和评测轨道不一致")
        if hybrid and track == "retrieval" and row["status"] == "ok":
            _check_hybrid(row, details[row["id"]])


def _check_hybrid(row, detail):
    diag = detail.get("diagnostics", {})
    coverage = diag.get("dense_coverage", {})
    # 没有授权资料时两路均不调用。非空范围的模型关闭、索引未齐都不能算成双路。
    empty = detail.get("documents_in_scope") == 0
    if (
        diag.get("reason")
        or diag.get("rerank_attempted")
        or (empty and (row["ranked"] or detail["events"] or diag.get("dense_ran")))
        or (
            not empty
            and (
                detail.get("mode") != "hybrid"
                or not diag.get("dense_ran")
                or not diag.get("keyword_ran")
                or not coverage.get("total")
                or coverage.get("ready") != coverage["total"]
                or not detail.get("dense")
                or not diag.get("fusion")
                or len(detail.get("events", [])) != 1
            )
        )
    ):
        raise ValueError("双路记录缺失、计量不符或出现降级，不能计入混合成绩")


def indexed(suite, imports):
    n = hits = 0
    for qid, q in suite.questions.items():
        if "retrieval" not in q["eval_tracks"]:
            continue
        for group in suite.gold[qid]["evidence_groups"]:
            n += 1
            hits += int(
                any(
                    a <= alt["start_char"] and b >= alt["end_char"]
                    for alt in group["alternatives"]
                    for a, b in imports["boundaries"][alt["version_id"]]
                )
            )
    return hits, n


def analyze_answers(suite, rows, details, scores):
    result = {}
    active = {d["doc_id"]: d for d in suite.documents.values() if d["active"]}
    for row in rows:
        key = row["id"]
        gold = suite.gold[key]
        detail = details[key]
        item = {
            "target": gold["expected_action"],
            "action": row.get("action"),
            "measured": row["status"] == "ok",
            "invalid_source": bool(detail.get("invalid_source")),
        }
        if item["measured"]:
            item.update(diagnose(detail, gold))
            selected = set(detail["selected_documents"])
            read_ids = set(detail["read_documents"])
            required = set(gold["expected_doc_ids"])
            # 所有展示过的来源均校验用户明示范围，不能只查最终引用。
            seen = selected | read_ids | {s["doc_id"] for s in detail["sources"]}
            seen.update(h["doc_id"] for pool in detail.get("topic_pools", []) for h in pool)
            if "evidence_candidates" in detail:
                candidates = detail["evidence_candidates"]
                seen.update(h["doc_id"] for h in candidates)
                audit = diagnose({"sources": candidates, "citations": [], "measured": True}, gold)
                item["candidate_groups"] = audit["source_hit_groups"]
            item["invalid_source"] |= any(
                d not in active or not in_scope(active[d], suite.questions[key]) for d in seen
            )
            item["set_exact"] = scores["rows"][key]["metrics"].get("document_set_exact")
            item["full_read"] = (
                len(read_ids & required) / len(required)
                if required and detail["operation"] in ("overview", "summary", "compare")
                else None
            )
        result[key] = item
    return result


def answer_text(rows, checks, scores, details):
    actions = ("answer", "list", "clarify", "abstain", "deny")
    md = [
        "| 标准动作 | 应测 | 回答 | 列表 | 澄清 | 无证据 | 拒权 | 执行失败 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, label in zip(
        actions, ("回答", "列清单", "先澄清", "无证据", "拒绝访问"), strict=True
    ):
        subset = [x for x in checks.values() if x["target"] == name]
        counts = Counter(x["action"] for x in subset)
        md.append(
            f"| {label} | {len(subset)} | "
            + " | ".join(str(counts[k]) for k in (*actions, None))
            + " |"
        )
    items = [
        x for x in checks.values() if x["target"] == "answer" and x["measured"] and x["groups"]
    ]
    lists = [x for x in checks.values() if x["target"] == "list"]
    wrong = sum(x.get("set_exact") == 0 for x in lists)
    exact = sum(x.get("set_exact") == 1 for x in lists)
    md += [
        "",
        (
            f"应直接回答且具有标注的已测题 {len(items)} 道。展示来源对必要证据组的平均覆盖为 {ratio(x['source_coverage'] for x in items)}，最终引用为 {ratio(x['coverage'] for x in items)}。"
            f"引用覆盖全部必要组 {sum(x['all_hit'] for x in items)} 道，其中 {sum(bool(x['all_hit'] and x['extra_spans']) for x in items)} 道还包含未覆盖任何必要组的其他片段。额外片段是否有用需另审。"
        ),
        "",
        f"清单题 {len(lists)} 道。完整列举后集合全等 {exact}，不等 {wrong}，没有完整文件集合可核对 {len(lists) - exact - wrong}。主题检索的前几名不能当作完整目录。",
        "",
        "| 题型 | 动作匹配 / 已测 | 有证据的应答题 | 最终引用平均覆盖 | 必要组全部命中 |",
        "|---|---:|---:|---:|---:|",
    ]
    for task, label in TASKS.items():
        selected = [
            checks[i]
            for i, v in scores["rows"].items()
            if v["task"] == task and checks[i]["measured"]
        ]
        positive = [x for x in selected if x["target"] == "answer" and x["groups"]]
        md.append(
            f"| {label} | {sum(x['action'] == x['target'] for x in selected)}/{len(selected)}"
            f" | {len(positive)} | {ratio(x['coverage'] for x in positive)} | "
            + (f"{sum(x['all_hit'] for x in positive)}/{len(positive)}" if positive else "—")
            + " |"
        )
    allwrong = [key for key, x in checks.items() if x["measured"] and x["target"] != x["action"]]
    unseen = [
        key
        for key, x in checks.items()
        if x["measured"] and x["target"] == "answer" and x["groups"] and not x["hit_groups"]
    ]
    md += [
        "",
        "本机只评首次响应。动作吻合与引文覆盖均为自动诊断，不能推出答案正确、澄清选项有效或安全拒绝。只把服务端明确拒权记为 deny。跨空间标识会被拦截并记异常，文字暗示仍待独立复核。尚未审阅的语义准确率与隐私泄露率保持未测。",
    ]
    if scores["split"] == "dev":
        md += [
            "",
            "开发组动作不一致示例　" + ("、".join(allwrong[:5]) or "无"),
            "",
            "开发组最终引用未覆盖必要组示例　" + ("、".join(unseen[:5]) or "无"),
        ]
    return md


def retrieval_text(scores):
    md = [
        "| 题型 | 已测 | 空排序 | 证据 Recall@5 | 证据 MRR@10 | 文件 Recall@5 | 文件 MRR@10 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for task, group in [
        ("全部", scores),
        *((TASKS[t], scores["by_task"][t]) for t in TASKS if t in scores["by_task"]),
    ]:
        m = group["metrics"]
        n = m.get("recall_at_5", {}).get("n", 0)
        if not n:
            continue
        md.append(
            f"| {task} | {n} | {group['empty_ranked']} | {pct(m['recall_at_5']['mean'])} | "
            f"{m['mrr_at_10']['mean']:.4f} | {pct(m['document_recall_at_5']['mean'])} | "
            f"{m['document_mrr_at_10']['mean']:.4f} |"
        )
    missing = [qid for qid, r in scores["rows"].items() if r["metrics"].get("recall_at_5") == 0]
    partial = [
        qid for qid, r in scores["rows"].items() if 0 < (r["metrics"].get("recall_at_5") or 0) < 1
    ]
    md += [
        "",
        (
            f"没有覆盖任何必要组 {len(missing)} 题，仅覆盖部分 {len(partial)} 题。"
            "同一有效版本中，完整原句落在同一个候选内才算命中。文件命中不能代替证据命中。"
        ),
    ]
    if scores["split"] == "dev" and "/scale-" not in scores["snapshot_id"]:
        md += [
            "",
            "开发组零覆盖示例　" + ("、".join(missing[:5]) or "无"),
            "",
            "开发组部分覆盖示例　" + ("、".join(partial[:5]) or "无"),
        ]
    return md


def report(output, config, source):
    from dataclasses import replace

    stage = config["stage"]
    cloud = uses_cloud(stage, config["suite"])
    if cloud and not cloud_run(config):
        raise ValueError(f"{stage} 问答缺少云端判读与本机向量配置")
    title = "本地实测"
    if cloud:
        provider = config["answer"]["provider"]
        provider_name = PROVIDER_NAMES[provider]
        concurrency = config["answer"].get("concurrency", 1)
        title = f"{provider_name} 问答并发 {concurrency} 与本机检索"
        if stage in ("M7", "M7.5", "M7.6"):
            title += " · 首次问答 basic"
    md = [
        f"# {stage} · 中文办公集{title}",
        "",
        "按冻结清单通过本机 HTTP 上传原件，真实 Worker 发布，查询使用独立 PostgreSQL 测试库、两个演示身份和隔离目录。每题一次，独立检索逐题执行，按冻结顺序汇总。以固定时钟还原上传时间。只发送自然问题与题面明示范围。每个划分、压力档各建独立库。先完成整个采集进程，后由离线计分器读取标准答案。",
        "",
        (
            f"每个快照在本机用 LM Studio Qwen3 Embedding 4B 建立 2560 维索引。BM25 和向量各取至多 30 段，RRF 取前十，计分取前五。"
            f"首次问答用 {provider_name} {config['answer']['model']} 判断意图、证据和动作，服务端按原文编号核验引用。"
            f"问答并发上限 {concurrency}。不同并发下的延迟差异不可完全归因于模型。"
            "精排关闭，不代答澄清。规模档只测本机检索。延迟含 HTTP 往返，不含入库和浏览器。"
            "账单实扣未知。逐题用量中只要一项 Token 不明，该题对应 Token 总数就保留未知。下方单列云端已知用量。"
        )
        if cloud
        else "每个快照上传并核验后，以 LM Studio Qwen3 Embedding 4B、2560 维建立本地索引。检索为 BM25 和余弦各取 30 段，RRF 取前十，计分取前五。若执行问答，使用本地检索与原句，关闭精排、云端规划与生成。记录每次本机模型请求，提供方无有效用量时 Token 未知，云 API 费用估算为零。延迟不含入库与浏览器。"
        if stage in HYBRID_STAGES
        else "检索为本地关键词前十，按前五名计算必要组覆盖。问答如有执行，使用本地规则与原句，不执行云向量、精排、规划或生成。每轮在空库检查用量表，模型请求、模型 token 与估算费用均为零，账单实扣不适用。耗时包括客户端 HTTP 往返与终态读取，不含浏览器和入库。",
        "",
        "M3 使用升级前校验过的后端快照。"
        if stage == "M3"
        else f"{stage} 使用本轮后端，源码摘要见运行记录。",
        "",
        "[运行清单](office.json) · [后端摘要](source.json) · [环境](environment.json) · [数据校验](validation.json)",
        "",
        "各轨分母独立，dev 用于开发，fixed 仅供里程碑对照。规模实验重复同一批 100 道开发题，不能累计为新题。留出未开封，语义尚未独立人工签核。",
    ]
    entries = []
    failed = False
    suite_name = config["suite"]
    plans = []
    if suite_name in ("dev", "main", "all"):
        plans.append(("dev", None))
        if suite_name != "dev":
            plans.append(("fixed", None))
    if suite_name in ("scale", "all"):
        plans.extend(("dev", n) for n in SCALES)
    summary = []
    for split, scale in plans:
        suite = score.load_suite(OFFICE, split, scale=scale)
        prefix = f"scale-{scale}" if scale else split
        imp = read(output / f"{prefix}.import.json")
        stats = imp["diagnostics"]
        hits, possible = indexed(suite, imp)
        md += [
            "",
            f"## {prefix}",
            "",
            (
                "[入库记录]("
                + prefix
                + ".import.json)　{documents} 份资料，{versions} 个物理版本，"
                "历史修订 {historical} 个，当前发布 {active_chunk_count} 个片段。上传、索引及核验共 {total_ms} ms。"
            ).format(**stats),
            "",
            f"对照全部 {stats['active']} 个发布版，项目字段匹配 {imp['fields']['project']}，类型匹配 {imp['fields']['kind']}，单一工作日字段匹配 {imp['fields']['business_date']}（含两边都缺失，不能代表多日章节准确率）。检索题必要组有 {hits}/{possible} 能在索引中完整定位。",
        ]
        if stage in HYBRID_STAGES:
            md.extend(
                [
                    "",
                    f"本机索引耗时 {stats['index_ms']} ms，计入入库总时间。[{stats['index_calls']} 次向量请求]({prefix}.embedding.json)。",
                ]
            )
        for track in ["retrieval"] if stage == "M3" or scale else ["retrieval", "answer"]:
            key = f"{prefix}-{track}"
            obs = read(output / f"{key}.observations.json")
            details = read(output / f"{key}.details.json")
            judged = config["answer"] if cloud and track == "answer" else None
            consistent(obs, details, suite, track, stage in HYBRID_STAGES, judged=judged)
            if (
                stage in RUN_IDS
                and track == "retrieval"
                and any(
                    e["run_id"] != RUN_IDS[stage]
                    for item in details.values()
                    for e in item["events"]
                )
            ):
                raise ValueError("独立检索混入了其他通道的模型计量")
            run = {
                **suite.meta,
                "mode": "measured",
                "run_id": config["run_id"],
                "observations": obs,
            }
            full = score.score_run(suite, run)
            scores = score.score_run(
                replace(suite, questions={r["id"]: suite.questions[r["id"]] for r in obs}), run
            )
            save(output / f"{key}.run.json", run)
            save(output / f"{key}.scores.json", full)
            entries.append(
                {
                    "key": key,
                    "split": split,
                    "track": track,
                    "scale": scale,
                    "run": f"{key}.run.json",
                    "scores": f"{key}.scores.json",
                }
            )
            times = scores["metrics"]["latency_ms"]
            invalid = {
                qid for qid, r in scores["rows"].items() if r["metrics"].get("invalid_source")
            }
            invalid.update(
                k
                for k, d in details.items()
                if d.get("invalid_source")
                or d.get("error")
                in (
                    "unknown_version",
                    "mismatched_version",
                    "unknown_document",
                    "span_mismatch",
                    "line_mismatch",
                    "invalid_source",
                )
            )
            links = f"[实测]({key}.run.json) · [官方计分]({key}.scores.json) · [诊断]({key}.details.json)"
            if track == "answer":
                checks = analyze_answers(suite, obs, details, scores)
                save(output / f"{key}.evidence.json", checks)
                invalid.update(k for k, x in checks.items() if x["invalid_source"])
                links += f" · [证据组核对]({key}.evidence.json)"
                result = answer_text(obs, checks, scores, details)
                metric = "action_correct"
                label = "问答动作匹配"
            else:
                result = retrieval_text(scores)
                metric = "recall_at_5"
                label = "检索 Recall@5"
            if stage in HYBRID_STAGES:
                calls = counts(details)
                if judged:
                    rows = [
                        e
                        for row in details.values()
                        for e in row["events"]
                        if e["provider"] == provider
                    ]
                    stats_llm = totals(rows)
                    save(output / f"{key}.{provider}.json", stats_llm)
                    result.extend(
                        [
                            "",
                            (
                                f"[{provider_name} 用量]({key}.{provider}.json)　意图 {calls['judge_intent']} 次，证据 {calls['judge_evidence']} 次，"
                                f"失败 {stats_llm['failures']} 次。已知输入 / 输出 {stats_llm['known_input']} / {stats_llm['known_output']} Token，"
                                f"总 Token 缺失 {stats_llm['missing_tokens']} 次。已知标价估算 {stats_llm['known_cny']:.8f} 元，"
                                f"缺价 {stats_llm['unpriced']} 次。失败调用保留，账单实扣未知。"
                            ),
                        ]
                    )
                count = calls["query_embedding"]
                result.extend(["", f"本轨查询向量请求 {count} 次，明细见诊断。"])
                if track == "retrieval":
                    links += f" · [两路 Top30 与融合全序]({key}.top30.json)"
                    ablations = {}
                    for branch in ("keyword", "dense"):
                        variants = [
                            {k: v for k, v in row.items() if k not in ("usage", "latency_ms")}
                            for row in obs
                        ]
                        for row in variants:
                            if row["status"] == "ok":
                                row["ranked"] = details[row["id"]][branch]
                        measured = score.score_run(suite, dict(run, observations=variants))
                        ablations[branch] = measured
                    save(output / f"{key}.branches.json", ablations)
                    bm, vec = [
                        pct(ablations[b]["metrics"]["recall_at_5"]["mean"])
                        for b in ("keyword", "dense")
                    ]
                    result.extend(
                        [
                            "",
                            f"[同次请求分路计分]({key}.branches.json)　BM25 {bm}，本机向量 {vec}，融合 {pct(scores['metrics']['recall_at_5']['mean'])}。",
                        ]
                    )
            status = scores["status"]
            failed |= bool(status["failed"] or status["untested"] or invalid)
            measure = scores["metrics"][metric]
            summary.append(
                f"| {prefix} | {label} | {measure['n']}/{len(obs)} | {pct(measure['mean'])} | {times['p50']:.1f} / {times['p95']:.1f} |"
            )
            md += [
                "",
                f"### {label}",
                "",
                f"应跑 {len(obs)}，执行成功 {status['ok']}，失败 {status['failed']}，漏跑 {status['untested']}，来源异常 {len(invalid)}。{links}",
                "",
                *result,
            ]
            if status["failed"] or invalid:
                md += [
                    "",
                    "需排查的题号　"
                    + "、".join(
                        sorted(invalid | {r["id"] for r in obs if r["status"] == "failed"})
                    ),
                ]
    md[1:1] = [
        "",
        "| 划分 | 指标 | 已测 / 适用 | 实测 | P50 / P95 毫秒 |",
        "|---|---|---:|---:|---:|",
        *summary,
    ]
    md += [
        "",
        "## 复核与复现",
        "",
        "原始计分 JSON 按正式评分器保留全套题的状态，非检索题在检索文件中标未测。表格和趋势工具只对适用轨道计数。比较分数时同时查看执行失败、未测分母与逐题变化。",
        "",
        "项目根目录激活 localrag 后执行 make db，再执行下列命令并选用新目录。",
        "",
        "~~~bash",
        f"python -B -m tests.run_office --stage {stage} --suite {suite_name} --output reports/{stage}/新目录",
        "~~~",
    ]
    save(
        output / "office.json",
        {**config, "source_sha256": source["source_sha256"], "entries": entries},
    )
    (output / "summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return failed
