"""从同一次 pytest 的 JUnit 结果抽取可靠性增量集。结果只含用例名、状态与耗时。"""

import argparse
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

from tests.office_source import save, sha

# 显式名单可以发现误删、跳过和重复采集，禁止以当前收集到的数量作为分母。
CASES = {
    "turns": {
        "durable_turn_is_idempotent_and_rechecks_membership_on_replay": "重入、账号隔离与撤权",
        "followup_is_bound_to_chosen_meeting_until_clear": "会议选择、连续追问与清除范围",
        "history_is_redacted_after_new_publication_and_comparison_is_explicit": "版本替换、旧答案隐藏和显式对照",
    },
    "dialog": {
        "natural_choice_followup_new_question_and_review_are_pinned_and_metered": "自然语言选择、换题和二次核验计量",
        "dual_month_options_do_not_leak_unselected_rows": "两种月份解释只读用户所选范围",
        "later_uses_business_day_not_upload_order_and_explains_new_range": "后续时段及主题继承",
        "duplicate_or_out_of_order_turn_while_running_never_starts_second_model": "并发重入、乱序与 JSON / SSE 复用",
        "disconnected_stream_does_not_launch_a_later_call_or_replay_automatically": "断开交互流不再自动派发",
        "secondary_throttling_and_prompt_injection_never_release_unreviewed_claims": "正文诱导与复核限流",
        "hidden_removed_choice_or_changed_original_never_reaches_cloud": "改写原件后隐藏旧证据且不再调用模型",
        "anaphoric_upload_date_reuses_days_but_not_prior_result_set": "同一时段改问本人上传资料",
        "revocation_between_model_and_sse_delivery_drops_content_and_blocks_recovery": "模型返回时撤权阻断推送及恢复",
        "expired_choice_and_mixed_version_refs_stop_before_any_model": "过期与跨文档选项在调用前拒绝",
    },
    "reading": {
        "summary_retry_replays_only_failed_positions_once_and_keeps_success_trace": "仅重试确定失败的阅读项",
        "task_resume_cursor_and_list_never_publish_another_owners_or_revoked_originals": "批量游标与撤权恢复",
        "idle_stream_withdraws_changed_bytes_restores_then_stops_on_version_change": "空闲订阅撤下变更原件",
        "cancelled_task_does_not_accept_late_commit_or_reissue_a_completed_summary": "取消后迟到结果不得落库",
        "interrupted_paid_or_ambiguous_request_stays_blocked_even_for_new_task": "未知扣费状态不得重复派发",
        "lost_original_requires_restore_before_manual_retry": "原件缺失与恢复",
        "timeout_preserves_local_quotes_without_automatic_or_manual_duplicate": "模型超时保留已核实原句",
    },
}


def extract(path):
    results = defaultdict(list)
    for case in ET.parse(path).iterfind(".//testcase"):
        module = case.attrib["classname"].rsplit(".", 1)[-1]
        results[(module, case.attrib["name"])].append(case)
    rows = []
    for file, tests in CASES.items():
        for name, label in tests.items():
            module = "test_m7_" + file
            key = "test_" + name
            found = results[(module, key)]
            status = "duplicate" if found else "missing"
            elapsed = None
            if len(found) == 1:
                case = found[0]
                status = next(
                    (tag for tag in ("failure", "error", "skipped") if case.find(tag) is not None),
                    "passed",
                )
                elapsed = round(float(case.attrib["time"]) * 1000)
            rows.append(
                {
                    "id": f"REL-{len(rows) + 1:02d}",
                    "test": f"backend/tests/{module}.py::{key}",
                    "label": label,
                    "status": status,
                    "ms": elapsed,
                }
            )
    return rows


def report(path, output):
    rows = extract(path)
    counts = Counter(row["status"] for row in rows)
    output.mkdir(parents=True, exist_ok=False)
    save(output / "results.json", {"source_sha256": sha(path), "counts": counts, "rows": rows})
    lines = [
        "# M7 可靠性增量集",
        "",
        f"通过 {counts['passed']}/{len(rows)}，未通过或未执行 {len(rows) - counts['passed']} 项。",
        "",
        "从同轮 pytest 结果提取。每项使用虚构资料、一次性数据库和本地模型协议回放。计时含建库和清理，不代表线上延迟。",
        "失败、重复、未执行和跳过均不能计为通过。真实调用与效果见单独的 E7 和办公评测。",
        "",
        "| 编号 | 场景 | 状态 | 毫秒 |",
        "|---|---|---|---:|",
    ]
    lines.extend(
        f"| {r['id']} | {r['label']} | {r['status']} | {r['ms'] if r['ms'] is not None else '—'} |"
        for r in rows
    )
    lines.extend(["", "[用例与来源摘要](results.json)", ""])
    (output / "summary.md").write_text("\n".join(lines))
    print(lines[2])
    return 0 if len(rows) == 20 and counts["passed"] == len(rows) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--junit", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    raise SystemExit(report(args.junit, args.output))
