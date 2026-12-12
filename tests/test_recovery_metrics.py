import unittest
from types import SimpleNamespace
from unittest.mock import patch

from evaluation.recovery_metrics import score, summarize
from evaluation.run_recovery_eval import scripted_feedback, route, experiment


class RecoveryMetricsTests(unittest.TestCase):
    def setUp(self):
        self.case = dict(case_id='dev01', kind='explicit', target='p', facts=['甲'],
                         source_type='project', allowed=['ANSWER'],
                         evidence=[dict(source='a', start=0, end=1, utterance=0)])
        self.hit = dict(source='a', quote='甲', group='p', utterance=0)
        self.row = dict(case_id='dev01', arm='E', refs=[self.hit], actions=['ANSWER'],
                        reason='verified_spans', groups=['p'], raw=[['p']], asks=0, extra=0,
                        selected=None, first=1, total=2, rerank=['applied'])
        self.corpus = {'a':'甲乙', 'b':'丙'}

    def test_missing_denominator_and_latency(self):
        summary = summarize([score(self.case, self.row, self.corpus)])
        self.assertIsNone(summary['refusal']['percent'])
        self.assertEqual(summary['success']['percent'], 100)
        self.assertEqual(summary['total'], [2, 2])

    def test_wrong_or_contradictory_reference(self):
        for change in [dict(group='q'), dict(source='b'), dict(utterance=1), dict(quote='乙')]:
            row = {**self.row, 'refs':[self.hit, {**self.hit, **change}]}
            self.assertFalse(score(self.case, row, self.corpus)['success'])

    def test_joint_requires_both(self):
        self.case.update(kind='joint', facts=['甲','丙'])
        self.case['evidence'].append(dict(source='b', start=0, end=1, utterance=0))
        self.assertFalse(score(self.case, self.row, self.corpus)['success'])
        self.row['refs'].append(dict(self.hit, source='b', quote='丙'))
        self.assertTrue(score(self.case, self.row, self.corpus)['success'])

    def test_refusal_not_model_error(self):
        self.case.update(kind='absent', facts=[], evidence=[], target=None)
        self.row.update(actions=['INSUFFICIENT'], refs=[], answer='证据不足', reason='invalid_response')
        self.assertFalse(score(self.case, self.row, self.corpus)['success'])
        self.row.update(reason='no_fact')
        self.assertTrue(score(self.case, self.row, self.corpus)['success'])

    def test_guess_can_succeed_without_clarifying_but_counts_wrong_action(self):
        self.case.update(kind='ambiguous', allowed=['CLARIFY'])
        row = score(self.case, self.row, self.corpus)
        self.assertTrue(row['success'])
        self.assertFalse(row['correct_action'])

    def test_script_never_selects_by_gold_id(self):
        opts = [SimpleNamespace(label='支付超时'), SimpleNamespace(label='夜间对账')]
        self.assertEqual(scripted_feedback('对账', opts), '第二个')
        self.assertIsNone(scripted_feedback('支付', opts*2))
        self.assertIsNone(scripted_feedback('出行', opts))

    def test_invalid_route_stays_in_denominator(self):
        with self.assertRaises(ValueError):
            route('甲', {'question':'乙'})
        with patch('evaluation.run_recovery_eval.process_query', return_value={}):
            rows = experiment(dict(case_id='dev01', question='甲'))
        self.assertEqual(len(rows), 6)
        self.assertTrue(all(not score(self.case, r, self.corpus)['success'] for r in rows))
