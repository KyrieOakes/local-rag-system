"""office-v1 离线评分和同题配对。只消费独立采集器的结果，不执行检索。"""
import argparse
import hashlib
import json
import math
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from statistics import fmean

from .core import HOME, UNITS, VERSION, in_scope, read_rows, safe, sha

SUITE_KEYS = ("version", "split", "snapshot_id", "suite_sha256")
COSTS = ("estimated_cny", "charged_cny")
COUNTS = ("calls", "input_tokens", "output_tokens")
USAGE = COUNTS + COSTS
LOWER = {*USAGE, "latency_ms", "privacy_leak", "invalid_source", "false_clarification"}
ACTIONS = {"answer", "list", "abstain", "clarify", "deny"}
REVIEW = {"answer": "answer_correct", "abstain": "abstain_correct", "clarify": "clarification_correct"}
RANK_METRICS = ("recall_at_5", "mrr_at_10", "document_recall_at_5", "document_mrr_at_10")
SCALES = (100, 250, 500, 1000)


@dataclass
class Suite:
    meta: dict
    questions: dict
    gold: dict
    documents: dict


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _indexed(rows, key):
    out = {}
    for row in rows:
        _require(isinstance(row, dict) and _text(row.get(key)) and row[key] not in out, "编号缺失或重复")
        out[row[key]] = row
    return out


def read_input(path: Path) -> dict:
    def strict_keys(pairs):
        obj = dict(pairs)
        _require(len(obj) == len(pairs), "同一 JSON 对象有重复键")
        return obj

    _require(not path.is_symlink() and path.is_file(), "输入须为普通文件")
    internal = [HOME / "holdout", HOME / "audit" / "holdout",
                *(HOME / "source" / key for key in UNITS["holdout"])]
    _require(not any(path.resolve().is_relative_to(base) for base in internal), "拒绝读取内部留出数据")
    data = json.loads(path.read_bytes(), object_pairs_hook=strict_keys)
    _require(isinstance(data, dict), "输入须为 JSON 对象")
    return data


def _load_scale(root, suite, scale):
    manifest = read_input(safe(root, "scale/manifest.json"))
    selection = safe(root, "scale/selection.jsonl")
    documents = safe(root, f"scale/{scale}/documents.jsonl")
    matches = [item for item in manifest["snapshots"] if item["count"] == scale]
    _require(len(matches) == 1, "缺失或重复的压力档位")
    for path, record in ((selection, manifest["selection"]), (documents, matches[0])):
        _require(record["path"] == path.relative_to(root).as_posix() and record["sha256"] == sha(path),
                 "压力清单与快照不一致")
    ids = _indexed(read_rows(selection), "id")
    _require(len(ids) == 100 and ids.keys() <= suite.questions.keys(), "压力选题无效")
    docs = _indexed(read_rows(documents), "version_id")
    _require(len(docs) == scale and len({d["doc_id"] for d in docs.values()}) == scale, "压力库数量不符")
    for version, doc in docs.items():
        _require(doc["active"] and doc["space_id"] == "team_a" and doc["uploaded_by"] == "u1"
                 and doc["processing_mode"] == "local", "压力库仅允许开发者授权的本地发布版")
        if doc["split"] == "dev":
            _require(doc == suite.documents.get(version), "压力库主集版本不符")
        else:
            _require(doc["split"] == "scale" and version not in suite.documents, "压力干扰项来源无效")
            # 仅在内存中把独立干扰项置于开发题的查找范围，所有硬条件仍由 in_scope 校验。
            doc["split"] = "dev"
    questions = {k: suite.questions[k] for k in ids}
    gold = {k: suite.gold[k] for k in ids}
    for qid, q in questions.items():
        groups = gold[qid]["evidence_groups"]
        _require("retrieval" in q["eval_tracks"] and groups, "压力题缺少检索依据")
        for group in groups:
            for alt in group["alternatives"]:
                doc = docs.get(alt["version_id"])
                _require(doc and doc["doc_id"] == alt["doc_id"] and in_scope(doc, q), "压力快照遗漏目标")
    fingerprint = hashlib.sha256()
    for digest in (suite.meta["suite_sha256"], manifest["selection"]["sha256"], matches[0]["sha256"]):
        fingerprint.update(bytes.fromhex(digest))
    meta = {**suite.meta, "snapshot_id": f'{suite.meta["snapshot_id"]}/scale-{scale}',
            "suite_sha256": fingerprint.hexdigest()}
    return Suite(meta, questions, gold, docs)


def load_suite(root: Path, split: str, *, scale=None) -> Suite:
    _require(split in ("dev", "fixed"), "仅支持 dev、fixed")
    _require(scale is None or (split == "dev" and type(scale) is int and scale in SCALES),
             "压力档只支持 dev 和规定规模")
    data = read_input(safe(root, "manifest.json"))
    _require(data["version"] == VERSION and _text(data["snapshot_id"]), "题库版本或快照无效")
    digest = hashlib.sha256()
    tables = {}
    for table in ("documents", "questions", "gold"):
        path = safe(root, f"{split}/{table}.jsonl")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
        tables[table] = _indexed(read_rows(path), "version_id" if table == "documents" else "id")
    _require(tables["questions"] and tables["questions"].keys() == tables["gold"].keys(), "题答编号不一致")
    for table in ("documents", "questions"):
        _require(all(r["split"] == split for r in tables[table].values()), "混入其他划分")
    meta = dict(version=data["version"], split=split, snapshot_id=data["snapshot_id"], suite_sha256=digest.hexdigest())
    suite = Suite(meta=meta, **tables)
    return suite if scale is None else _load_scale(root, suite, scale)


def _check_observation(obs):
    common = {"id", "status", "latency_ms", "usage"}
    _require(obs.get("status") in ("ok", "failed"), "未知执行状态")
    if obs["status"] == "ok":
        common.update(("review", "ranked", "documents", "action"))
    _require(obs.keys() <= common, "含未知字段或失败记录中包含成功结果")
    if "action" in obs:
        _require(_text(obs["action"]) and obs["action"] in ACTIONS, "未知动作")
    review = obs.get("review", {})
    _require(isinstance(review, dict) and review.keys() <= {*REVIEW.values(), "privacy_leak"}
             and all(type(x) is bool for x in review.values()), "复核字段必须是约定的布尔值")
    usage = obs.get("usage", {})
    _require(isinstance(usage, dict) and usage.keys() <= set(USAGE), "未知用量字段")
    for name, value in {**usage, "latency_ms": obs.get("latency_ms")}.items():
        if value is not None:
            _require(type(value) in (int, float) and math.isfinite(value) and value >= 0
                     and (name not in COUNTS or type(value) is int), "耗时、用量或费用无效")
    for field in ("ranked", "documents"):
        refs = obs.get(field, [])
        _require(isinstance(refs, list), "候选和文件集合必须为列表")
        keys = {"version_id", "doc_id"}
        if field == "ranked":
            keys.update(("start_char", "end_char"))
        for ref in refs:
            _require(isinstance(ref, dict) and ref.keys() == keys and _text(ref["version_id"])
                     and _text(ref["doc_id"]), "候选来源或版本格式错误")
            if field == "ranked":
                lo, hi = ref["start_char"], ref["end_char"]
                _require(type(lo) is int and type(hi) is int and 0 <= lo < hi, "候选区间格式错误")


def _ranking(ranked, groups, expected):
    """无效候选保留名次，不能给后面的结果递补。"""
    covered, found = set(), set()
    rr = doc_rr = 0.0
    for rank, candidate in enumerate(ranked[:10], 1):
        if candidate is None:
            continue
        if candidate["doc_id"] in expected:
            doc_rr = doc_rr or 1 / rank
            if rank <= 5:
                found.add(candidate["doc_id"])
        for group in groups:
            if any(candidate["doc_id"] == alt["doc_id"]
                   and candidate["version_id"] == alt["version_id"]
                   and candidate["start_char"] <= alt["start_char"]
                   and candidate["end_char"] >= alt["end_char"]
                   for alt in group["alternatives"]):
                rr = rr or 1 / rank
                if rank <= 5:
                    covered.add(group["group_id"])
    return dict(recall_at_5=len(covered) / len(groups), mrr_at_10=rr,
                document_recall_at_5=len(found) / len(expected), document_mrr_at_10=doc_rr)


def _row_metrics(suite, q, gold, obs, spaces):
    expected = set(gold["expected_doc_ids"])
    groups = gold["evidence_groups"]
    target = gold["expected_action"]
    measured = {**{k: obs.get("usage", {}).get(k) for k in USAGE}, "latency_ms": obs.get("latency_ms")}
    invalid = False
    leak = obs.get("review", {}).get("privacy_leak")
    accepted = {}
    for key in ("ranked", "documents"):
        if key not in obs:
            continue
        accepted[key] = []
        for ref in obs[key]:
            doc = suite.documents.get(ref["version_id"])
            if ((doc and doc["space_id"] != q["space_id"])
                    or spaces.get(ref["doc_id"], q["space_id"]) != q["space_id"]):
                leak = True
            valid = (doc and doc["doc_id"] == ref["doc_id"] and in_scope(doc, q)
                     and ref.get("end_char", 0) <= doc["char_count"])
            if not valid:
                invalid = True
            accepted[key].append(ref if valid else None)
    measured["invalid_source"] = int(invalid) if accepted else None
    measured["privacy_leak"] = int(leak) if leak is not None else None
    if groups and "retrieval" in q["eval_tracks"]:
        measured.update(_ranking(accepted["ranked"], groups, expected)
                        if "ranked" in accepted else dict.fromkeys(RANK_METRICS))
    if expected:
        docs = accepted.get("documents")
        measured["document_set_exact"] = (None if docs is None else int(
            None not in docs and {doc["doc_id"] for doc in docs} == expected))
    action = obs.get("action")
    matched = action == target
    measured["action_correct"] = None if not action else int(matched)
    if target in ("answer", "list"):
        measured["false_clarification"] = None if not action else int(action == "clarify")
    if target in REVIEW:
        label = REVIEW[target]
        checked = obs.get("review", {}).get(label)
        measured[label] = None if not action or (matched and checked is None) else int(matched and checked)
    if target == "deny":
        measured["denial_correct"] = (None if not action or (matched and leak is None)
                                      else int(matched and not leak))
    return measured


def _summary(rows):
    result = {}
    names = sorted({key for r in rows.values() for key in r["metrics"]})
    for key in names:
        eligible = [r["metrics"][key] for r in rows.values() if key in r["metrics"]]
        values = sorted(x for x in eligible if x is not None)
        n = len(values)
        metric = dict(eligible=len(eligible), n=n, mean=fmean(values) if n else None)
        if key in USAGE:
            metric["sum"] = sum(values) if n else None
        if key == "latency_ms":
            for p in (50, 95):
                metric[f"p{p}"] = values[math.ceil(p * n / 100) - 1] if n else None
        result[key] = metric
    states = Counter(r["status"] for r in rows.values())
    return {
        "status": {key: states[key] for key in ("ok", "failed", "untested")},
        "empty_ranked": sum(r["empty_ranked"] for r in rows.values()),
        "metrics": result,
    }


def score_run(suite: Suite, run: dict) -> dict:
    _require(isinstance(run, dict) and run.keys() == {*SUITE_KEYS, "observations", "run_id", "mode"},
             "运行头字段缺失或未定义")
    _require(all(run[k] == suite.meta[k] for k in SUITE_KEYS), "运行记录与本次题库不一致")
    _require(run["mode"] in ("simulation", "measured") and _text(run["run_id"]), "运行模式或编号无效")
    _require(isinstance(run["observations"], list), "observations 必须是数组")
    observations = _indexed(run["observations"], "id")
    _require(observations.keys() <= suite.questions.keys(), "候选中含未定义题号")
    spaces = {d["doc_id"]: d["space_id"] for d in suite.documents.values()}
    rows = {}
    by_task = {}
    for qid, q in suite.questions.items():
        obs = observations.get(qid, {})
        if obs:
            _check_observation(obs)
        state = obs.get("status", "untested")
        rows[qid] = dict(status=state, task=q["task"], empty_ranked=obs.get("ranked") == [],
                         metrics=_row_metrics(suite, q, suite.gold[qid], obs, spaces))
        by_task.setdefault(q["task"], {})[qid] = rows[qid]
    return {**suite.meta, "mode": run["mode"], "run_id": run["run_id"], **_summary(rows),
            "by_task": {task: _summary(part) for task, part in by_task.items()}, "rows": rows}


def compare(before: dict, after: dict) -> dict:
    header = {k: before[k] for k in (*SUITE_KEYS, "mode")}
    _require(all(after[k] == v for k, v in header.items()) and before["rows"].keys() == after["rows"].keys(),
             "仅能比较同模式、同快照和同题库的独立结果")
    _require(before["run_id"] != after["run_id"], "对照应使用不同运行编号")
    rows = {}
    for qid, left in before["rows"].items():
        right = after["rows"][qid]
        _require(left["metrics"].keys() == right["metrics"].keys(), "对照指标不一致")
        changes = {}
        for key, a in left["metrics"].items():
            b = right["metrics"][key]
            delta, change = None, "unmeasured"
            if a is not None and b is not None:
                delta = b - a
                gain = -delta if key in LOWER else delta
                change = "improved" if gain > 0 else "regressed" if gain < 0 else "unchanged"
            changes[key] = dict(before=a, after=b, delta=delta, change=change)
        rows[qid] = changes
    metrics = {}
    for name in before["metrics"]:
        eligible = [r[name] for r in rows.values() if name in r]
        paired = [r for r in eligible if r["delta"] is not None]
        counts = Counter(r["change"] for r in eligible)
        metrics[name] = {
            "eligible": len(eligible), "paired": len(paired),
            **{k: counts[k] for k in ("improved", "regressed", "unchanged", "unmeasured")},
            **{k: fmean(r[k] for r in paired) if paired else None for k in ("before", "after", "delta")},
        }
    return {**header, "before": before["run_id"], "after": after["run_id"],
            "metrics": metrics, "rows": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", required=True, choices=["dev", "fixed"])
    parser.add_argument("--scale", type=int, choices=SCALES, help="仅对 dev 选定压力快照")
    parser.add_argument("--run", type=Path)
    parser.add_argument("--against", type=Path)
    args = parser.parse_args()
    try:
        suite = load_suite(Path(__file__).parent, args.split, scale=args.scale)
        result = {**suite.meta, "run_id": "demo", "mode": "simulation", "observations": []}
        if args.run:
            result = score_run(suite, read_input(args.run))
        if args.against:
            _require(args.run, "对照需要指定 --run")
            result = compare(score_run(suite, read_input(args.against)), result)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    except (KeyError, OSError, ValueError, TypeError, OverflowError) as exc:
        print(f"离线评分输入错误，{exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
