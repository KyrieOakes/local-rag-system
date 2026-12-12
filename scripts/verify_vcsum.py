"""Check a prepared release against production chunking and optional live Qdrant."""
import argparse
import json
from pathlib import Path

from app.core.config import settings
from app.rag.ingestion.ingest_pipeline import _load_and_split_file
from app.rag.ingestion.checksum_store import active_versions
from app.rag.retriever import retrieve_relevant_documents
from app.rag.vectorstore import get_qdrant_client
from evaluation.retrieval_metrics.evaluator import evaluate_retrieval_case
from evaluation.retrieval_metrics.matching import build_retrieved_item, relevant_source_from_dict
from scripts.prepare_vcsum import digest


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def check(root, live=False):
    expected = {}
    by_path = {}
    manifest = rows(root / 'manifest.jsonl')
    actual_paths = {p.resolve() for p in (root / 'corpus').rglob('*') if p.is_file()}
    if not manifest or {Path(m['path']).resolve() for m in manifest} != actual_paths:
        raise ValueError("Manifest and corpus files differ")
    for m in manifest:
        path = Path(m['path'])
        if m['split'] != 'dev' or digest(path.read_bytes()) != m['sha256']:
            raise ValueError(f"Unexpected split or changed input {path}")
        source = path.resolve().relative_to((root / 'corpus').resolve()).as_posix()
        chunks = _load_and_split_file(
            path, source=source, document_id='offline', version_id='offline',
            pipeline_fingerprint='offline', content_md5='offline',
        )
        by_path[m['path']] = chunks
        for chunk in chunks:
            meta = chunk.metadata
            turn = meta['utterance']
            if meta['group_id'] != 'vcsum:' + m['id'] or m['spans'][turn]['utterance'] != turn:
                raise ValueError(f"Unexpected metadata in {path}")
            expected[(source, meta['chunk_index'])] = (chunk.page_content, meta['group_id'], turn)
    cases = rows(root / 'references/retrieval_dev.jsonl')
    misses = []
    for case in cases:
        label = case['relevant_sources'][0]
        path = label['file_path']
        if Path(path).read_text(encoding='utf-8')[label['start']:label['end']] != label['text']:
            raise ValueError(f"Invalid offsets {case['id']}")
        items = [build_retrieved_item(content=c.page_content, metadata=c.metadata, score=1.0)
                 for c in by_path[path] if c.metadata['utterance'] == label['utterance']]
        if not items or not evaluate_retrieval_case(
            items, [relevant_source_from_dict(label)], len(items)
        ).matched_relevant_ids:
            misses.append(case['id'])
    result = dict(meetings=len(manifest), chunks=len(expected), cases=len(cases), misses=misses)
    if not cases or misses:
        raise ValueError(f"Unreachable gold evidence: {result}")
    if live:
        result.update(check_index(expected))
    return result


def check_index(expected):
    client = get_qdrant_client()
    collection = settings.qdrant_collection
    pending = expected.copy()
    offset = None
    while True:
        points, offset = client.scroll(collection, limit=128, offset=offset,
                                       with_payload=True, with_vectors=False)
        versions = active_versions(collection, {p.payload['metadata']['document_id'] for p in points})
        for p in points:
            meta = p.payload['metadata']
            key = meta['source'], meta['chunk_index']
            if versions.get(meta['document_id']) != meta['version_id'] or pending.pop(key, None) != (
                p.payload['page_content'], meta['group_id'], meta['utterance']
            ):
                raise ValueError(f"Stale, duplicate or unexpected point {p.id}")
        if offset is None:
            break
    if pending:
        raise ValueError(f"{len(pending)} missing points")
    probes = 0
    for mode in ('dense', 'bm25', 'hybrid'):
        for group in ('vcsum:60', 'vcsum:224'):
            hits = retrieve_relevant_documents('我们', top_k=3, mode=mode, group_id=group)
            if not hits or any(d.metadata['group_id'] != group for d, _ in hits):
                raise ValueError(f"Failed scope check {mode}/{group}")
            probes += 1
    return dict(collection=collection, checked_points=len(expected), group_probes=probes)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('data/processed/vcsum/v1'))
    parser.add_argument('--live', action='store_true')
    args = parser.parse_args()
    print(json.dumps(check(args.root, args.live)))
