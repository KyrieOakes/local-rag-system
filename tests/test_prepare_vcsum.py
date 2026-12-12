"""Tiny synthetic inputs only. No model, user data or external service required."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from scripts import prepare_vcsum as prep


def sample():
    data = {}
    meetings, highlights = [], []
    for n, split in enumerate(prep.SPLITS):
        base = dict(id=str(n), av_num=n, eos_index=[0])
        meeting = dict(**base, speaker=[2], context=[[f"会议{n}。", "原话。"]])
        meetings.append(meeting)
        highlights.append(dict(**base, highlights=[[]]))
        data[f"long_{split}.txt"] = [dict(**base, summary="隐藏的参考摘要")]
        data[f"short_{split}.txt"] = [dict(meeting, id=f"{n}_0", agenda="隐藏的标题", discussion="标注")]
    data[prep.FILES[0]] = meetings
    data[prep.FILES[1]] = highlights
    return {f: '\n'.join(map(json.dumps, rows)).encode() for f, rows in data.items()}


class VCSumTest(unittest.TestCase):
    def test_direct_zip_and_release_integrity(self):
        data = sample()
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            root = Path(tmp)
            raw = root / "vcsum_data"
            raw.mkdir()
            with ZipFile(root / 'VCSum-main.zip', 'w') as z:
                for f, payload in data.items():
                    z.writestr("VCSum-main/vcsum_data/" + f, payload)
                    (raw / f).write_bytes(payload)
            self.assertEqual(prep.read_inputs(root), data)
            dest = root / 'out'
            with patch.object(prep, 'CONTEXT_SHA', prep.digest(data[prep.FILES[0]])), \
                    patch.object(prep, 'QUESTIONS', [(0, 0, 4, 6, '说了什么？')]):
                report = prep.prepare(root, dest)
                self.assertEqual(report, prep.prepare(root, dest))
                self.assertEqual(report['selected'], ['0'])
                manifest = json.loads((dest / 'manifest.jsonl').read_text())
                text = Path(manifest['path']).read_text()
                span = manifest['spans'][0]
                self.assertEqual(text[span['start']:span['end']], '会议0。原话。')
                self.assertNotIn('隐藏', text)
                question = json.loads((dest / 'references/retrieval_dev.jsonl').read_text())
                self.assertEqual(question['relevant_sources'][0]['text'], '原话')
                (dest / 'manifest.jsonl').write_text("manual edits")
                with self.assertRaisesRegex(ValueError, "differs"):
                    prep.prepare(root, dest)
                self.assertEqual((dest / 'manifest.jsonl').read_text(), 'manual edits')
            (raw / prep.FILES[0]).write_text("different")
            with self.assertRaisesRegex(ValueError, "Conflicting"):
                prep.read_inputs(root)

    def test_bad_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            zpath = Path(tmp) / 'bad.zip'
            with ZipFile(zpath, 'w') as z:
                z.writestr('../vcsum_data/overall_context.txt', 'untrusted')
            with self.assertRaisesRegex(ValueError, "Unsafe"):
                prep.read_inputs(zpath)

    def test_bad_line_and_duplicate_id(self):
        data = sample()
        for raw in (b'invalid', data[prep.FILES[0]].splitlines()[0]):
            with self.assertRaisesRegex(ValueError, "overall_context.txt:4"):
                prep.audit({**data, prep.FILES[0]: data[prep.FILES[0]] + b'\n' + raw})

    def test_video_and_split_mismatch(self):
        data = sample()
        with self.assertRaisesRegex(ValueError, "Orphan segment"):
            prep.audit({**data, 'short_dev.txt': data['short_train.txt']})
        with self.assertRaisesRegex(ValueError, 'Invalid split'):
            prep.audit({**data, 'long_test.txt': data['long_dev.txt']})

    def test_bad_topic_boundary_keeps_original_turns(self):
        data = sample()
        data[prep.FILES[0]] = data[prep.FILES[0]].replace(b'[0]', b'[1]', 1)
        meetings, _, report = prep.audit(data)
        self.assertIn(['0', 'invalid eos_index', [1]], report['warnings'])
        self.assertEqual(len(meetings['0']['context']), 1)
