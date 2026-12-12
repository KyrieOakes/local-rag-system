"""Score a complete paired run from the local dataset and its locked evidence."""
import argparse
import json
from pathlib import Path

from . import score, summarize


def report(root: Path, run: str):
    cases = [json.loads(l) for l in (root/'cases.jsonl').read_text().splitlines()]
    folder = root/run
    corpus = {p.relative_to(root/'corpus').as_posix(): p.read_text()
              for p in (root/'corpus').rglob('*.md')}
    rows = []
    full = ['A','B','C','D','E','E+']
    arms = json.loads((folder/'config.json').read_text()).get('arms', full)
    if arms not in (full, ['E+']):
        raise ValueError('Unexpected arm selection')
    for case in cases:
        raw = json.loads((folder/(case['case_id']+'.json')).read_text())
        if [r['arm'] for r in raw] != arms or any(r['case_id'] != case['case_id'] for r in raw):
            raise ValueError('Missing or mismatched paired trials')
        rows.extend(score(case, row, corpus) for row in raw)
    results = {}
    for arm in arms:
        subset = [r for r in rows if r['arm'] == arm]
        results[arm] = {'all': summarize(subset)}
        for source in ('meeting', 'project'):
            results[arm][source] = summarize([r for r in subset if r['source_type'] == source])
    flags = {(r['case_id'],r['arm']): r['success'] for r in rows}
    pairs = {}
    for left, right in zip(arms, arms[1:]):
        pairs[left+'→'+right] = {c['case_id']:flags[c['case_id'],right] for c in cases
                                if flags[c['case_id'],left] != flags[c['case_id'],right]}
    data = dict(metric_version="answer-v2", results=results, pairs=pairs, rows=rows)
    (folder/'metrics-v2.json').write_text(json.dumps(data, indent=2, ensure_ascii=False))
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',default='v1')
    args = parser.parse_args()
    for split in ('dev','test'):
        summary = report(Path('data/processed/vcsum/recovery')/split, args.run)
        for arm, groups in summary.items():
            data = groups['all']
            print(split, arm, ' '.join(f"{data[k]['n']}/{data[k]['d']}" for k in
                ['recall','action','clarification','unnecessary','refusal','evidence','answer_correct','fact_coverage','statement_binding','success','ambiguous','citations']),
                data['first'], data['total'], data['rerank'], data['failures'])
