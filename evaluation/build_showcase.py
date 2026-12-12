"""Export an aggregate dashboard and private, matching per-case replays."""
import argparse
from collections import Counter
from datetime import date
from hashlib import md5, sha256
import json
from pathlib import Path
import re
from types import SimpleNamespace

from app.rag.ingestion.checksum_store import ChecksumStore
from evaluation.recovery_metrics import rate, score, summarize, supports
from evaluation.run_recovery_eval import ARMS, COUNTS, ROOT, digest, read, scripted_feedback

DEST = Path("frontend/src/evaluation/snapshot.json")
PUBLIC_SETTINGS = (
    "llm_model", "embedding_model", "reranker_model", "reranker_candidate_top_n",
    "hybrid_fusion", "hybrid_prefetch_top_n", "evidence_output_tokens",
)
SOURCES = ("meeting", "project")
VERSION = "answer-v2"


def validated_cases(root, split, manifest):
    """Reject partial runs, frozen routing, and changes to data or index versions."""
    cases = read(root / "cases.jsonl")
    counts = {k: v if split == "dev" else v * 2 // 3 for k, v in COUNTS.items()}
    ids = {c["case_id"] for c in cases}
    if (len(ids) != len(cases) or any(not re.fullmatch(split + r"\d+", i) for i in ids)
            or Counter(c["kind"] for c in cases) != counts
            or any(c["split"] != split or c["source_type"] not in SOURCES
                   or (c["kind"] == "absent") != (not c["target"]) for c in cases)):
        raise ValueError("Incomplete or inconsistent question set")
    collection = manifest["config"]["qdrant_collection"]
    if (manifest["arms"] != list(ARMS) or collection != f"memory_eval_zh_{split}_v1"
            or manifest["routes"] != digest([None] * len(cases))):
        raise ValueError("Expected a full paired run with live routing")
    corpus = root / "corpus"
    files = {p.relative_to(corpus).as_posix(): md5(p.read_bytes()).hexdigest()
             for p in corpus.rglob("*.md")}
    rows = ChecksumStore().list_for_scan_root(str(corpus.resolve()), collection)
    fingerprints = sorted(r["pipeline_fingerprint"] for r in rows)
    if (files != {r["source"]: r["content_md5"] for r in rows if r["chunk_count"]}
            or digest([files, cases, fingerprints]) != manifest["dataset"]):
        raise ValueError("The benchmark or index has changed since the experiment")
    return cases, {name: (corpus / name).read_text() for name in files}


def trial_details(case, raw, result, corpus):
    refs = []
    for ref in raw["refs"]:
        matched = [fact for fact, gold in zip(case["facts"], case["evidence"], strict=True)
                   if ref["group"] == case["target"] and supports(corpus, ref, fact, gold)]
        refs.append({k: ref[k] for k in ("source", "utterance", "quote", "claim_index")}
                    | {"matches": matched})
    # Reconstruct the ordinal reply with the same rule as the runner. No target ID.
    turns = [{"labels": labels, "reply": scripted_feedback(
        case.get("clue"), [SimpleNamespace(label=s) for s in labels]
    )} for labels in raw.get("labels", [])]
    return dict(success=result["success"], failure=result["failure"], hit=result["hit"],
                evidence=result["evidence_ok"], correct=result["answer_correct"],
                linked=result["linked_correct"], actions=raw["actions"], reason=raw["reason"],
                turns=turns, answer=raw.get("answer"), refs=refs, seconds=round(raw["total"], 2))


def paired(left, right):
    """Do not mix refusal changes into gains on answerable questions."""
    if left.keys() != right.keys():
        raise ValueError("Mismatched questions")
    changes = [int(right[k]["success"]) - int(row["success"])
               for k, row in left.items() if row["kind"] != "absent"]
    return dict(gained=changes.count(1), lost=changes.count(-1))


def aggregate(rows):
    """Allow only counts, rates and timings across the repository boundary."""
    arms = []
    prev = None
    for arm in ARMS:
        current = {r["case_id"]: r for r in rows if r["arm"] == arm}
        stats = summarize(list(current.values()))
        item = dict(key=arm, success=stats["success"], refusal=stats["refusal"],
                    ambiguous=stats["ambiguous"], latency=stats["total"])
        if prev:
            item.update(paired(prev, current))
            item["projectAmbiguousGains"] = sum(
                row["kind"] == "ambiguous" and row["source_type"] == "project"
                and row["success"] and not prev[cid]["success"] for cid, row in current.items()
            )
        arms.append(item)
        prev = current
    final = list(current.values())
    kinds = {}
    for kind in COUNTS:
        group = [r for r in final if r["kind"] == kind]
        kinds[kind] = rate(sum(r["success"] for r in group), len(group))
    sources = {}
    for source in SOURCES:
        group = [r for r in final if r["source_type"] == source]
        sources[source] = dict(count=len(group), success=summarize(group)["success"])
    details = {k: stats[k] for k in (
        "recall", "action", "clarification", "unnecessary", "evidence", "citations",
        "fact_coverage", "statement_binding", "paraphrased", "fallback", "first",
        "max_asks", "max_extra", "mixed",
    )}
    return dict(count=len(final), arms=arms, kinds=kinds, sources=sources, details=details)


def export_split(root, split, run, manifest):
    cases, corpus = validated_cases(root, split, manifest)
    folder = root / run
    metrics = json.loads((folder / "metrics-v2.json").read_text())
    if metrics["metric_version"] != VERSION:
        raise ValueError("Wrong metric version")
    rows, replay = [], []
    for case in cases:
        cid = case["case_id"]
        raw = json.loads((folder / f"{cid}.json").read_text())
        if tuple(r["arm"] for r in raw) != ARMS or any(r["case_id"] != cid for r in raw):
            raise ValueError("Mismatched or missing trials")
        trials = {}
        for record in raw:
            result = score(case, record, corpus)
            rows.append(result)
            trials[record["arm"]] = trial_details(case, record, result, corpus)
        replay.append(dict(id=cid, kind=case["kind"], source=case["source_type"],
                           question=case["question"], facts=case["facts"], trials=trials))
    if rows != metrics["rows"] or any(
        summarize([r for r in rows if r["arm"] == arm]) != metrics["results"][arm]["all"]
        for arm in ARMS
    ):
        raise ValueError("Scores do not match metrics-v2.json; re-score before export")
    data = json.dumps(dict(run=run, split=split, cases=replay), ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False).encode()
    summary = dict(**aggregate(rows), dataset=manifest["dataset"], replayKey=sha256(data).hexdigest())
    return summary, data


def build(run, day, root=ROOT, dest=DEST):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", run):
        raise ValueError("Invalid run name")
    meta = {s: json.loads((root / s / run / "config.json").read_text()) for s in ("test", "dev")}
    test, dev = meta.values()
    if (any(test[k] != dev[k] for k in ("code", "runner", "implementation", "prompts"))
            or test["config"] != dict(dev["config"], qdrant_collection="memory_eval_zh_test_v1")
            or test["dataset"] == dev["dataset"]):
        raise ValueError("Run manifests do not match")
    splits, replays = {}, {}
    for name, manifest in meta.items():
        splits[name], data = export_split(root / name, name, run, manifest)
        replays[splits[name]["replayKey"]] = data
    public = dict(run=run, date=day.isoformat(), code=test["code"], metric=VERSION,
                  settings={k: test["config"][k] for k in PUBLIC_SETTINGS}, splits=splits)
    folder = root / "replays"
    folder.mkdir(exist_ok=True)
    if folder.is_symlink():
        raise ValueError("Invalid replays folder")
    for key, data in replays.items():
        path = folder / f"{key}.json"
        if path.is_symlink():
            raise ValueError("Invalid replay path")
        path.write_bytes(data)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(public, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="Experiment date (YYYY-MM-DD)")
    args = parser.parse_args()
    build(args.run, args.date)
