"""Conservative, evidence-anchored scoring. No model or remote calls."""
from collections import Counter
import math

from .quality import answer_checks


def supports(corpus, ref, fact, gold):
    if (ref["source"] != gold["source"] or ref["utterance"] != gold["utterance"]
            or fact not in ref["quote"]):
        return False
    text = corpus[ref["source"]]
    start, end = gold["start"], gold["end"]
    # A quote from an unrelated occurrence in the same file does not count.
    return (text[start:end] == fact and
            ref["quote"] in text[max(0, end-len(ref["quote"])):start+len(ref["quote"])])


def score(case, row, corpus):
    target = case['target']
    refs = row['refs']
    actions = row['actions']
    facts = list(zip(case['facts'], case['evidence'], strict=True))
    matrix = [[ref['group'] == target and supports(corpus, ref, f, g) for f, g in facts]
              for ref in refs]
    supported = sum(map(any, matrix))
    matched = all(any(line[i] for line in matrix) for i in range(len(facts)))
    mixed = bool(row['selected'] and any(r['group'] != row['selected'] for r in refs))
    within = row['asks'] <= 2 and row['extra'] <= 1
    unique_files = len({r['source'] for r in refs})
    first = actions[0]
    final = actions[-1]
    refusal = (final == 'INSUFFICIENT' and not refs and row['reason'] in
               {'no_fact', 'proposal_only', 'empty'} and '不足' in row.get('answer', ''))
    clarified = bool(case['kind'] == 'ambiguous' and first == 'CLARIFY' and
                     row['selected'] == target and within)
    quality = answer_checks(row, case["facts"], matrix)
    if target:
        evidence_ok = bool(
            refs and final == 'ANSWER' and supported == len(refs) and matched and within
            and not mixed and (case['kind'] != 'joint' or unique_files >= 2)
        )
        success = evidence_ok and quality["answer_correct"] and quality["linked_correct"]
    else:
        evidence_ok = success = refusal and within
    hit = target in row['groups'][:3]
    failure = None
    if not success:
        if not within:
            failure = 'budget'
        elif row['reason'] in ('routing', 'context_limit', 'feedback_parse', 'unmapped_question'):
            failure = row['reason']
        elif target and target not in (row['raw'] or [[]])[0]:
            failure = 'retrieval'
        elif target and not hit:
            failure = 'aggregation'
        elif mixed:
            failure = 'cross_group'
        elif case['kind'] == 'ambiguous' and not clarified:
            failure = 'no_clarification' if row['arm'] in ('A','B','C') else 'invalid_clarification'
        elif row['reason'] in ('invalid_response', 'invalid_citation'):
            failure = row['reason']
        elif evidence_ok:
            failure = 'answer_mismatch' if not quality['answer_correct'] else 'misbound_claim'
        elif refs and supported != len(refs):
            failure = 'unsupported_claim'
        else:
            failure = 'generation'
    return dict(case_id=case['case_id'], kind=case['kind'], source_type=case['source_type'],
                **quality, evidence_ok=evidence_ok, arm=row['arm'], hit=hit, correct_action=first in case['allowed'],
                clarified=clarified, asked=first == 'CLARIFY', mixed=mixed, success=success,
                failure=failure, claims=len(refs), supported=supported,
                missing=int(final == 'ANSWER' and not refs), asks=row['asks'], extra=row['extra'],
                first=row['first'], total=row['total'], rerank=row['rerank'])


def rate(n, d):
    return dict(n=n, d=d, percent=round(100*n/d, 1) if d else None)


def summarize(rows):
    def subset(key, cond=lambda row: True):
        group = [r for r in rows if cond(r)]
        return rate(sum(r[key] for r in group), len(group))

    def latency(key):
        seconds = sorted(r[key] for r in rows)
        return [round(seconds[math.ceil(len(rows)*p)-1], 2) if rows else None for p in (.5, .95)]

    return dict(
        recall=subset('hit', lambda r: r['kind'] != 'absent'),
        action=subset('correct_action'),
        clarification=subset('clarified', lambda r: r['kind'] == 'ambiguous' and r['asked']),
        unnecessary=subset('asked', lambda r: r['kind'] in ('explicit', 'unique', 'joint')),
        refusal=subset('success', lambda r: r['kind'] == 'absent'),
        evidence=subset('evidence_ok', lambda r: r['kind'] != 'absent'),
        answer_correct=subset('answer_correct', lambda r: r['kind'] != 'absent'),
        fact_coverage=rate(sum(r['covered'] for r in rows), sum(r['facts'] for r in rows)),
        statement_binding=rate(sum(r['bound'] for r in rows), sum(r['statements'] for r in rows)),
        paraphrased=sum(r['paraphrased'] for r in rows), fallback=sum(r['fallback'] for r in rows),
        success=subset('success', lambda r: r['kind'] != 'absent'),
        ambiguous=subset('success', lambda r: r['kind'] == 'ambiguous'),
        citations=rate(sum(r['supported'] for r in rows), sum(r['claims'] for r in rows)),
        missing=sum(r['missing'] for r in rows), mixed=sum(r['mixed'] for r in rows),
        asks=round(sum(r['asks'] for r in rows)/len(rows), 3) if rows else None,
        max_asks=max((r['asks'] for r in rows), default=0),
        max_extra=max((r['extra'] for r in rows), default=0),
        first=latency('first'), total=latency('total'),
        rerank=Counter(state for r in rows for state in r['rerank']),
        failures=Counter(r['failure'] for r in rows if not r['success']),
    )
