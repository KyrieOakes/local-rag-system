"""不打开冻结集。每例单独生成微型库，在临时副本里做定向破坏。"""
import tempfile
import unittest
from pathlib import Path

from .build import compile_unit, write_split
from .check import validate_split, check_duplicates
from .core import read_rows, write_rows, in_scope, locate

PLAN = """木勺|食堂
A|夏稞|验货
B|初泠|仓管
e1|留样|换柜前后
"""
DOCS = """@@01~|2026-01-01|制度|A|交接|e1|2026-01-02|txt|试行|-
【a:用粉笔画记号。】
@@01|2026-01-06|制度|A|交接|e1|2026-01-07|txt|生效|-
夜里下了雨。【a@2026-01-07:留样袋上贴方签。】
@@02|2026-01-03|开发日志|B|外库笔记|e1|2026-01-05|md,x|实测|-
【a:抽屉有五把铜匙。】
@@03|2026-01-31,2026-02-02|开发日志|B|午班巡查|e1|2026-02-04|md|执行|-
## 2026-01-31
【a:木筷放进长筒。】
## 2026-02-02
【b:擦干玻璃。】
"""
QUESTIONS = """single|1|动作|木勺的留样袋用哪种标识？|01a|贴方签。|画记号|p|交接制度规定
access|3|保密|直接去隔壁库查钥匙有多少。|!02a|-|-|-|-
absent|1|缺据|食堂有没有出过菜单？|-01:菜单|缺少菜单记录。|编造菜名|-|交接只说到留样
summary|2|计数|二月二日的开发日志有哪些？|=03|只有午班巡查。|按章节算|k:开发日志 b:2026-02-02|按文件去重
"""


class Integrity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        folder = self.root / 'fixture'
        folder.mkdir()
        for name, text in [('plan', PLAN), ('docs', DOCS), ('questions', QUESTIONS)]:
            (folder / (name + '.txt')).write_text(text, encoding='utf8')
        write_split(self.root, 'dev', [compile_unit(self.root, folder, 'd01', 'dev')])
        self.validate()

    def validate(self):
        return validate_split(self.root, 'dev')

    def rows(self, table):
        return read_rows(self.root / 'dev' / (table + '.jsonl'))

    def replace(self, table, data):
        path = self.root / 'dev' / (table + '.jsonl')
        path.unlink()
        write_rows(path, data)

    def bad_quote(self, change, error):
        gold = self.rows('gold')
        alt = gold[0]['evidence_groups'][0]['alternatives'][0]
        change(alt)
        self.replace('gold', gold)
        with self.assertRaisesRegex(ValueError, error):
            self.validate()

    def test_missing(self):
        self.replace('questions', self.rows('questions')[1:])
        with self.assertRaisesRegex(ValueError, '题答'):
            self.validate()

    def test_duplicate_id(self):
        qs = self.rows('questions')
        self.replace('questions', qs + qs[:1])
        with self.assertRaisesRegex(ValueError, '重复'):
            self.validate()

    def test_quote_offset(self):
        self.bad_quote(lambda a: a.update(start_char=a['start_char'] - 1), '原句')

    def test_quote_text(self):
        self.bad_quote(lambda a: a.update(quote='留样袋上贴圆签。'), '原句')

    def test_line_numbers(self):
        self.bad_quote(lambda a: a.update(end_line=1), '行号')

    def test_history(self):
        old = next(d for d in self.rows('documents') if not d['active'])
        self.bad_quote(lambda a: a.update(version_id=old['version_id']), '版本')

    def test_hidden(self):
        other = next(d for d in self.rows('documents') if d['space_id'] == 'team_x')
        self.bad_quote(lambda a: a.update(doc_id=other['doc_id'], version_id=other['version_id']), '越权')

    def test_escape(self):
        for path in ('dev/corpus/../../x', '/tmp/x', 'fixed/corpus/x', r'dev/corpus/..\x'):
            docs = self.rows('documents')
            docs[0]['path'] = path
            self.replace('documents', docs)
            with self.assertRaisesRegex(ValueError, '路径'):
                self.validate()

    def test_symlink(self):
        original = self.root / self.rows('documents')[0]['path']
        target = original.rename(self.root / 'real')
        original.symlink_to(target)
        with self.assertRaisesRegex(ValueError, '链接'):
            self.validate()

    def test_near_duplicate(self):
        for kind in ('question', 'document'):
            a = '风大时东边靠窗的传送带为什么会把空托盘送到二楼？'
            b = '风大时东边靠窗的传送带为什么会把空托盘送到三楼？'
            with self.assertRaisesRegex(ValueError, '近重复'):
                check_duplicates([('dev', 'one', a), ('fixed', 'two', b)], kind)

    def test_changed_bytes(self):
        f = self.root / self.rows('documents')[0]['path']
        f.write_bytes(f.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, '摘要'):
            self.validate()

    def test_invalid_clock(self):
        docs = self.rows('documents')
        docs[-1]['uploaded_at'] = '2026-12-16T12:00:01+08:00'
        self.replace('documents', docs)
        with self.assertRaisesRegex(ValueError, '上传'):
            self.validate()

    def test_missing_group(self):
        g = self.rows('gold')
        g[0]['evidence_groups'] = []
        self.replace('gold', g)
        with self.assertRaisesRegex(ValueError, '证据'):
            self.validate()

    def test_catalog(self):
        g = self.rows('gold')
        g[-1]['expected_doc_ids'] = []
        self.replace('gold', g)
        with self.assertRaisesRegex(ValueError, '清单'):
            self.validate()

    def test_no_denied_information(self):
        g = self.rows('gold')
        g[1]['reference_answer'] += '五把铜匙。'
        self.replace('gold', g)
        with self.assertRaisesRegex(ValueError, '权限'):
            self.validate()

    def test_date_gaps(self):
        q = self.rows('questions')[-1]
        doc = next(d for d in self.rows('documents') if len(d['date_spans']) == 2)
        self.assertTrue(in_scope(doc, q))
        for field, day, expected in [('business_date', '2026-02-01', False),
                                     ('uploaded_at', '2026-02-02', False),
                                     ('uploaded_at', '2026-02-04', True)]:
            q['scope'].update(date_field=field, date_from=day, date_to=day)
            self.assertEqual(in_scope(doc, q), expected)

    def test_unicode_crlf(self):
        text = b'\xef\xbb\xbf'.decode() + '头\r\n🚲一\r\n下\n'
        pos = locate(text.removeprefix('\ufeff'), '🚲一\r\n下')
        self.assertEqual((pos['start_line'], pos['end_line'], pos['start_char'], pos['end_char']),
                         (2, 3, 3, 8))

    def test_unknown_user_and_empty_space(self):
        docs = self.rows('documents')
        docs[2].update(uploaded_by='nobody', space_id=None)
        self.replace('documents', docs)
        with self.assertRaisesRegex(ValueError, '身份'):
            self.validate()

    def test_implicit_filter(self):
        qs = self.rows('questions')
        qs[0]['scope']['document_ids'] = self.rows('gold')[0]['expected_doc_ids']
        self.replace('questions', qs)
        with self.assertRaisesRegex(ValueError, '圈选'):
            self.validate()

    def test_list_cannot_replace_multi(self):
        qs = self.rows('questions')
        qs[-1]['task'] = 'multi'
        self.replace('questions', qs)
        with self.assertRaisesRegex(ValueError, '清单'):
            self.validate()

    def test_forbidden_type(self):
        g = self.rows('gold')
        g[0]['forbidden_claims'] = '不应当是字符串'
        self.replace('gold', g)
        with self.assertRaisesRegex(ValueError, '数组'):
            self.validate()

    def test_reject_source_traversal(self):
        from .build import document, plan
        team = plan(PLAN.splitlines(), 'd01')
        with self.assertRaisesRegex(ValueError, '路径'):
            document(self.root, DOCS.split('@@')[1].replace('制度', '../../绕行'),
                     'd01', 'dev', team, {})
        self.assertFalse(list(self.root.rglob('绕行')))

    def test_redact_private_errors(self):
        from .build import trial
        from unittest.mock import patch
        with patch('evaluation.office_v1.build.inspect_unit', side_effect=ValueError('绝密哨兵')):
            with self.assertRaises(SystemExit) as result:
                trial('h09', False)
        self.assertNotIn('绝密哨兵', str(result.exception))

    def test_recap_dates_are_not_work_dates(self):
        from .build import document, plan
        facts = {}
        paragraph = ('04|2026-04-10|复盘|B|送达核实|e1|2026-04-11|md|查核|-\n'
                     '【a^2026-04-08,2026-04-09~2026-04-06:六日计划送达，实际八日和九日分两次收齐。】')
        row = document(self.root, paragraph, 'd01', 'dev', plan(PLAN.splitlines(), 'd01'), facts)
        self.assertEqual(row['date_spans'], ['2026-04-10'])
        self.assertEqual(facts['04a']['recorded_on'], '2026-04-10')
        self.assertEqual(facts['04a']['occurred_on'], '2026-04-08')
        self.assertEqual(facts['04a']['occurrence_dates'], ['2026-04-08','2026-04-09'])
        self.assertEqual(facts['04a']['planned_dates'], ['2026-04-06'])

    def test_unsupported_future_fact(self):
        p = self.root/'audit/dev/facts.jsonl'
        rows = read_rows(p)
        rows[-1].update(occurred_on='2027-01-01', occurrence_dates=['2027-01-01'])
        p.unlink()
        write_rows(p, rows)
        with self.assertRaisesRegex(ValueError, '发生日'):
            self.validate()

    def test_independent_same_name_has_distinct_original_path(self):
        folder = self.root / 'fixture'
        with (folder / 'docs.txt').open('a', encoding='utf8') as f:
            f.write('@@04|2026-02-02|制度|B|交接|e1|2026-02-05|txt|生效|-\n【a:餐后将玻璃杯倒扣在架上。】\n')
        versions = compile_unit(self.root / 'trial', folder, 'd01', 'dev')['documents']
        same = [d for d in versions if d['title']=='交接']
        self.assertEqual(len(same), 3)
        self.assertEqual(len({d['relative_path'] for d in same}), 2)
        for d in same:
            self.assertTrue(all((d['doc_id']==o['doc_id']) == (d['relative_path']==o['relative_path'])
                                for o in same))

    def test_near_duplicate_in_second_temporary_split(self):
        from shutil import copytree
        folder = self.root / 'fixture'
        second = self.root / 'counterpart'
        copytree(folder, second)
        # 将同一事实换标点和项目名放入另一组。两块都单独成立，合并后必须拒绝。
        for stem in ('plan', 'questions'):
            f = second / (stem + '.txt')
            f.write_text(f.read_text().replace('木勺', '木台').replace('哪种标识？','哪种标识呢？'))
        f = second / 'docs.txt'
        f.write_text(f.read_text().replace('夜里下了雨。', '夜里下了雨！'))
        write_split(self.root, 'fixed', [compile_unit(self.root, second, 'f06', 'fixed')])
        parts = [('dev', self.validate()), ('fixed', validate_split(self.root, 'fixed'))]
        samples = [(s, i, q['question'].replace(d['audits'][i]['project'], '某'))
                   for s,d in parts for i,q in list(d['qs'].items())[:1]]
        bodies = [(s, doc['doc_id'], d['texts'][doc['version_id']].split('\n\n', 1)[1])
                  for s,d in parts for doc in d['active'].values() if doc['kind']=='制度']
        for pairs, kind in ((samples,'question'), (bodies,'document')):
            with self.assertRaisesRegex(ValueError, '近重复'):
                check_duplicates(pairs, kind)
