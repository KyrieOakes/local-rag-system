"""Paired, locally stored memory-recovery experiments. See evaluation/README.md."""
import argparse
from collections import Counter
from hashlib import md5, sha256
import json
import logging
from pathlib import Path
import subprocess
from time import perf_counter

from app.core.config import settings
from app.rag.candidate_aggregator import aggregate_candidates
from app.rag.evidence_evaluator import Decision, evaluate, model_judge, model_rewrite
from app.rag.feedback import interpret, refine
from app.rag.ingestion.checksum_store import ChecksumStore
from app.rag.prompt import EVIDENCE_PROMPT, SHORT_ANSWER_PROMPT
from app.rag.query_processor import process_query, _parse_recovery, QUERY_PROCESSING_SYSTEM_PROMPT
from app.rag.recovery_pipeline import resolve
from app.rag.retriever import retrieve_relevant_documents
from app.schemas.clarification import RecoveryTask
from app.services.rag_service import _rerank_results, retrieval_plan

ROOT = Path("data/processed/vcsum/recovery")
ARMS = ("A", "B", "C", "D", "E", "E+")
COUNTS = dict(explicit=6, unique=6, ambiguous=9, wrong=6, joint=3, absent=6)


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def snapshot(root, split):
    cases = read(root / 'cases.jsonl')
    other = root.parent / ('test' if split == 'dev' else 'dev') / 'corpus'
    if other.exists() and {p.name for p in other.iterdir() if p.is_dir()} & {
            p.name for p in (root/'corpus').iterdir() if p.is_dir()}:
        raise ValueError('Shared group across splits')
    expected = {k: n if split == 'dev' else n*2//3 for k, n in COUNTS.items()}
    if Counter(c['kind'] for c in cases) != expected or len({c['case_id'] for c in cases}) != len(cases):
        raise ValueError('Unexpected counts or duplicate cases')
    corpus = root / 'corpus'
    rows = ChecksumStore().list_for_scan_root(str(corpus.resolve()), settings.qdrant_collection)
    indexed = {r['source']: r['content_md5'] for r in rows if r['chunk_count']}
    files = {p.relative_to(corpus).as_posix(): md5(p.read_bytes()).hexdigest()
             for p in corpus.rglob('*.md')}
    if files != indexed:
        raise ValueError('index_missing or stale documents')
    for c in cases:
        if not c['case_id'].removeprefix(split).isdecimal() or not c['case_id'].startswith(split):
            raise ValueError('Unexpected case ID')
        if c['kind'] == 'joint' and len({r['source'] for r in c['evidence']}) < 2:
            raise ValueError('Joint case requires independent documents')
        if c['split'] != split or bool(c['facts']) != bool(c['target']):
            raise ValueError(c['case_id'])
        for fact, ref in zip(c['facts'], c['evidence'], strict=True):
            if ref['source'] not in files or (corpus / ref['source']).read_text()[ref['start']:ref['end']] != fact:
                raise ValueError('Evidence mismatch')
    return cases, digest([files, cases, sorted(r['pipeline_fingerprint'] for r in rows)])


def route(question, frozen):
    if not frozen:
        start = perf_counter()
        result = process_query(question)
        return result, perf_counter()-start
    if frozen['question'] != question:
        raise ValueError('Wrong routing input')
    if not frozen['recovery']:
        return {}, frozen['seconds']
    result = _parse_recovery(frozen['recovery'], question)
    if not result or result['rewritten_query'] != frozen['rewritten_query']:
        raise ValueError('Invalid frozen clues')
    return result, frozen['seconds']


def experiment(case, frozen=None, arms=ARMS):
    """Cache only identical calls within a case. Charge each arm full measured cost."""
    processed, route_seconds = route(case['question'], frozen)
    cache = {}
    plan = retrieval_plan(processed, settings.top_k)
    if not processed.get('recovery'):
        return [dict(case_id=case['case_id'], arm=arm, actions=['ROUTING_MISS'], refs=[],
                     first=route_seconds, total=route_seconds, groups=[], reason='routing',
                     selected=None, raw=[], rerank=[], asks=0, extra=0) for arm in arms]

    def run(arm):
        cost = route_seconds
        stages, reasons, raw, actions = [], [], [], []
        task = RecoveryTask(session_id='evaluation', collection=settings.qdrant_collection,
                            query=processed['recovery'])

        def timed(key, call):
            nonlocal cost
            if key not in cache:
                start = perf_counter()
                result = call()
                cache[key] = result, perf_counter()-start
            value, elapsed = cache[key]
            cost += elapsed
            return value

        def search(text, state):
            mode = 'dense' if arm == 'A' else 'hybrid'
            key = (mode, text, state.selected_group, tuple(state.excluded_groups))
            hits = timed(key, lambda: retrieve_relevant_documents(
                text, plan.width, mode=mode, group_id=state.selected_group,
                excluded_groups=tuple(state.excluded_groups)))
            raw.append(list(dict.fromkeys(d.metadata['group_id'] for d, _ in hits)))
            if arm not in ('A', 'B') and plan.should_rerank(len(hits)):
                hits = timed(('rerank', key), lambda: _rerank_results(text, hits, len(hits), True))
                stages.append('applied' if all('rerank_score' in d.metadata for d, _ in hits) else 'fallback')
            else:
                stages.append('skipped')
            return aggregate_candidates(hits, state.query)

        def decide(groups):
            decision = evaluate(
                groups,
                lambda data: timed(('judge', data), lambda: model_judge(data)),
                rewrite=lambda data: timed(('rewrite', data), lambda: model_rewrite(data)),
            )
            reasons.append(decision.reason)
            if arm in ('A', 'B', 'C') and decision.action == 'CLARIFY':
                return Decision('INSUFFICIENT', reason='disabled')
            return decision

        initial = search(processed['rewritten_query'], task)
        current = initial
        first = None
        labels = []
        while True:
            out = resolve(task, current, search, decide=decide, auto_search=arm == 'E+')
            actions.extend(out.actions)
            first = first or cost
            pending = out.task.pending
            if not pending:
                break
            labels.append([o.label for o in pending.options])
            # Reveal only the scripted business phrase when it appears in a unique option.
            feedback = scripted_feedback(case.get('clue'), pending.options)
            if not feedback:
                reasons.append('unmapped_question')
                break
            choice = interpret(out.task, feedback, None)
            if not choice:
                reasons.append('feedback_parse')
                break
            updated = refine(out.task, choice, feedback)
            task = updated['task']
            current = (initial.model_copy(update={'query': task.query}) if arm == 'D'
                       else search(updated['rewritten_query'], task))
        refs = [dict(group=c.group_id, source=c.evidence.source, id=c.evidence.evidence_id,
                     utterance=c.evidence.utterance, quote=c.quote, claim_index=c.claim_index) for c in out.citations]
        return dict(case_id=case['case_id'], arm=arm, actions=actions, refs=refs,
                    groups=[g.group_id for g in initial.candidates], raw=raw, labels=labels,
                    selected=out.task.selected_group, first=first, total=cost, rerank=stages,
                    reason=reasons[-1], asks=out.task.clarification_count, extra=out.task.extra_searches,
                    query=processed['recovery'].model_dump(), answer=out.answer)

    return [run(arm) for arm in arms]


def scripted_feedback(clue, options):
    if not clue:
        return None
    matches = [i for i, opt in enumerate(options) if clue in opt.label]
    return ['第一个', '第二个', '第三个'][matches[0]] if len(matches) == 1 else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('split', choices=['dev', 'test'])
    parser.add_argument('--routes', type=Path)
    parser.add_argument('--run', default='v1')
    parser.add_argument('--production-only', action='store_true', help='Only run the E+ interactive policy')
    args = parser.parse_args()
    logging.disable(logging.INFO)
    if settings.llm_provider != 'local' or settings.qdrant_collection != f'memory_eval_zh_{args.split}_v1':
        parser.error('Use local inference and a dedicated collection for this split')
    root = ROOT / args.split
    cases, data_hash = snapshot(root, args.split)
    routes = read(args.routes) if args.routes else [None]*len(cases)
    if len(routes) != len(cases):
        parser.error('Expected one route per case')
    config = {k: getattr(settings, k) for k in (
        'llm_model', 'embedding_model', 'reranker_type', 'reranker_model', 'llm_context_window',
        'context_safety_margin_tokens', 'evidence_output_tokens', 'reranker_candidate_top_n', 'reranker_max_chars',
        'qdrant_collection', 'hybrid_fusion', 'hybrid_prefetch_top_n')}
    if config['reranker_type'] != 'cross_encoder':
        parser.error('Use the configured cross encoder')
    if not args.run or not args.run.replace('-', '').replace('_', '').isalnum():
        parser.error('Invalid run name')
    arms = ('E+',) if args.production_only else ARMS
    implementation = digest([Path('app/rag', name+'.py').read_text() for name in
                             ('evidence_evaluator', 'answer_guard', 'recovery_pipeline')])
    meta = dict(arms=list(arms), implementation=implementation, config=config, code=subprocess.check_output(['git','rev-parse','HEAD'], text=True).strip(),
                runner=sha256(Path(__file__).read_bytes()).hexdigest(), dataset=data_hash,
                prompts=digest([EVIDENCE_PROMPT, SHORT_ANSWER_PROMPT, QUERY_PROCESSING_SYSTEM_PROMPT]), routes=digest(routes))
    out = root / args.run
    out.mkdir(exist_ok=True)
    manifest = out / 'config.json'
    if manifest.exists() and json.loads(manifest.read_text()) != meta:
        raise ValueError('Changed inputs, choose a new --run')
    manifest.write_text(json.dumps(meta, indent=2))
    for case, frozen in zip(cases, routes, strict=True):
        path = out / (case['case_id']+'.json')
        if not path.exists():
            rows = experiment(case, frozen, arms)
            tmp = path.with_suffix('.tmp')
            tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2))
            tmp.replace(path)
            print(case['case_id'], rows[-1]['actions'], rows[-1]['reason'], flush=True)


if __name__ == '__main__':
    main()
