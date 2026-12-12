"""Evaluate fuzzy variants of VCSum dev questions without running answer generation."""
import argparse
import hashlib
import json
from pathlib import Path

from app.core.config import settings
from app.rag.candidate_aggregator import RANK_CONSTANT, aggregate_candidates
from app.rag.query_processor import _parse_query_processing_response, process_query
from app.rag.retriever import retrieve_relevant_documents
from app.services.rag_service import _rerank_results, retrieval_plan

# Original user-style paraphrases. Targets and excerpts are loaded separately.
PROMPTS = {
    "zh01": "我记得有人讲美国文学，开场说有两个关键词，具体是哪两个来着？",
    "zh02": "好像是之前讲数字基建的时候，说了一个信任基础，是什么来着？",
    "zh03": "之前听投资人聊流浪地球，忘了他们什么时候决定做这个项目的？",
    "zh04": "我记得有次聊到全家去看科幻电影，好像是流浪地球，选的什么档期来着？",
    "zh05": "我记得有场开源俱乐部的讨论，好像在南科大，想让学长当什么？",
    "zh06": "之前有场论坛说投资组合，嘉宾给它起的什么名字来着？",
    "zh07": "上次有人说比特币的发明是在讽刺法币，讽刺的是哪一点来着？",
    "zh08": "我记得金融科技那场有人打了个比方，数字产业化的数据隔离像什么来着？",
    "zh09": "之前有场论坛，好像跟农业农村转型有关，完整主题怎么说的？",
    "zh10": "记得之前讨论汽车芯片，主持人问到第三个问题，是从哪类供应商的角度来着？",
}
ROOT = Path("data/processed/vcsum")
DATASET = ROOT / "v1/references/retrieval_dev.jsonl"


def first_rank(items, predicate):
    return next((i for i, item in enumerate(items, 1) if predicate(item)), None)


def evaluate_case(case, question, frozen=None):
    gold = case['relevant_sources'][0]
    target = "vcsum:" + Path(gold["file_path"]).parent.name.removeprefix("vcsum-")
    row = dict(id=case['id'], question=question, target_group=target)
    if frozen is None:
        processed = process_query(question)
    else:
        if frozen["question"] != question or frozen["id"] != case["id"]:
            raise ValueError("Frozen routing input differs")
        processed = {"intent": frozen["intent"]}
        if frozen["intent"] == "memory_recovery":
            payload = dict(frozen["clues"], intent="memory_recovery", needs_rag=True)
            processed = _parse_query_processing_response(json.dumps(payload), question)
            if not processed or processed["rewritten_query"] != frozen["query"]:
                raise ValueError("Frozen clues no longer match the input or rewrite")
    row['intent'] = processed['intent']
    plan = retrieval_plan(processed, settings.top_k)
    if not plan.recovery:
        return dict(row, group_loss="routing", evidence_loss="routing")
    query = processed['rewritten_query']
    raw = retrieve_relevant_documents(query, top_k=plan.width)
    ranked = raw
    state = 'skipped'
    if plan.should_rerank(len(raw)):
        ranked = _rerank_results(query, raw, len(raw), rank_all=True)
        state = 'applied' if all('rerank_score' in d.metadata for d, _ in ranked) else 'fallback'
    window, result = plan.finish(ranked)
    best = aggregate_candidates(ranked, plan.recovery, best_only=True)
    before = aggregate_candidates(raw, plan.recovery)

    def is_target(pair):
        return pair[0].metadata.get("group_id") == target

    def supports(pair):
        doc = pair[0]
        return (is_target(pair) and doc.metadata.get('utterance') == gold['utterance']
                and gold['text'] in doc.page_content)

    def ids(groups):
        return [c.group_id for c in groups.candidates]

    raw_group = first_rank(raw, is_target)
    raw_fact = first_rank(raw, supports)
    ranked_fact = first_rank(ranked, supports)
    group_hit = target in ids(result)
    fact_hit = any(supports(pair) for pair in window)
    group_loss = None
    if not group_hit:
        if not raw_group:
            group_loss = 'retrieval'
        elif target in ids(before) and target not in ids(best):
            group_loss = 'rerank'
        else:
            group_loss = 'aggregation'
    evidence_loss = None
    if not fact_hit:
        if not raw_fact:
            evidence_loss = 'retrieval'
        elif raw_fact <= plan.final_k:
            evidence_loss = 'rerank'
        else:
            evidence_loss = 'outside_window'
    return dict(row, query=query, clues=plan.recovery.model_dump(), reranker=state,
                retrieved=len(raw), raw_group_rank=raw_group, raw_evidence_rank=raw_fact,
                candidate_ranks={c.group_id: [e.rank for e in c.evidence] for c in result.candidates},
                before_group_hit=target in ids(before),
                reranked_evidence_rank=ranked_fact, before_rerank=ids(before),
                best_only=ids(best), aggregate=ids(result), group_hit=group_hit,
                best_hit=target in ids(best), evidence_hit=fact_hit,
                candidate_evidence_hit=any(
                    c.group_id == target and any(e.utterance == gold['utterance'] and
                    gold['text'] in e.content for e in c.evidence) for c in result.candidates),
                group_loss=group_loss, evidence_loss=evidence_loss)


def summarize(rows):
    summary = {k: sum(bool(r.get(k)) for r in rows) for k in (
        'raw_group_rank', 'raw_evidence_rank', 'before_group_hit', 'best_hit', 'group_hit',
        'candidate_evidence_hit', 'evidence_hit')}
    summary.update(
        total=len(rows),
        recovery=sum(r['intent'] == 'memory_recovery' for r in rows),
        reranked=sum(r.get('reranker') == 'applied' for r in rows),
        best_top1=sum(r['target_group'] in r.get('best_only', [])[:1] for r in rows),
        aggregate_top1=sum(r['target_group'] in r.get('aggregate', [])[:1] for r in rows),
    )
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'results/candidates-dev.json')
    parser.add_argument('--replay', type=Path, help="Reuse routing only. Re-run retrieval and ranking.")
    args = parser.parse_args()
    if not settings.memory_recovery_enabled:
        parser.error("Enable MEMORY_RECOVERY_ENABLED for the candidate evaluation")
    if settings.llm_provider != 'local' or settings.qdrant_collection != 'memory_zh_v1':
        parser.error("Set LLM_PROVIDER=local and QDRANT_COLLECTION=memory_zh_v1")
    cases = {c["id"]: c for c in map(json.loads, DATASET.read_text(encoding='utf-8').splitlines())}
    if cases.keys() != PROMPTS.keys():
        parser.error("Expected the complete VCSum v1 development question set")
    frozen = {}
    if args.replay:
        if args.replay.resolve() == args.output.resolve():
            parser.error("Do not overwrite the replay source")
        prior = json.loads(args.replay.read_text(encoding="utf-8"))
        if prior['settings']['dataset_sha256'] != hashlib.sha256(DATASET.read_bytes()).hexdigest():
            parser.error("Dataset checksum differs")
        frozen = {r["id"]: r for r in prior["cases"]}
        if frozen.keys() != PROMPTS.keys():
            parser.error("Incomplete frozen routing")
    rows = []
    for key, text in PROMPTS.items():
        row = evaluate_case(cases[key], text, frozen.get(key))
        rows.append(row)
        print(key, row['intent'], row['group_loss'], row['evidence_loss'], flush=True)
    summary = summarize(rows)
    report = dict(schema="candidate-dev-v1", settings=dict(
        collection=settings.qdrant_collection, llm=settings.llm_model, embedding=settings.embedding_model,
        replay=args.replay.name if args.replay else None, chunk_size=settings.chunk_size,
        chunk_overlap=settings.chunk_overlap, fusion=settings.hybrid_fusion,
        prefetch=settings.hybrid_prefetch_top_n,
        prompt_set_sha256=hashlib.sha256(json.dumps(PROMPTS, sort_keys=True).encode()).hexdigest(),
        retrieval=settings.retrieval_mode, reranker=settings.reranker_type,
        model=settings.reranker_model, rank_constant=RANK_CONSTANT,
        final_k=settings.reranker_final_top_k if settings.reranker_type!='none' else settings.top_k,
        dataset_sha256=hashlib.sha256(DATASET.read_bytes()).hexdigest()),
        summary=summary, cases=rows)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(summary)


if __name__ == "__main__":
    main()
