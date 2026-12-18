"""小型独立发行与隔离回归，不加载真实题目。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from .core import HOME, read_rows, write_json
from .release import no_overwrite, private_stage, tree, build_pair
from .check import check_duplicates


class Packaging(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=HOME)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_existing_empty_dir(self):
        no_overwrite(self.root)
        (self.root/'fixed').mkdir()
        with self.assertRaisesRegex(ValueError, '拒绝覆盖'):
            no_overwrite(self.root)

    def test_refuse_reissue(self):
        p = self.root/'manifest.json'
        write_json(p, {'original': True})
        with patch('evaluation.office_v1.release.HOME', self.root):
            with self.assertRaisesRegex(ValueError, '拒绝覆盖'):
                build_pair(freeze=True)
        self.assertEqual(json.loads(p.read_bytes()), {'original': True})

    def test_dangling_link(self):
        (self.root/'dev').symlink_to(self.root/'unavailable')
        with self.assertRaisesRegex(ValueError, '拒绝覆盖'):
            no_overwrite(self.root)

    def test_duplicate_json_keys(self):
        p = self.root/'input'
        p.write_bytes(b'{"id":"a","id":"b"}\n')
        with self.assertRaisesRegex(ValueError, '重复'):
            read_rows(p)

    def test_unstable_generation(self):
        with patch('evaluation.office_v1.release.HOME', self.root), patch(
                'evaluation.office_v1.release.generate', side_effect=[{'hash':'a'}, {'hash':'b'}]):
            with self.assertRaisesRegex(ValueError, '两次重建'):
                build_pair(freeze=True)
        self.assertFalse(list(self.root.iterdir()))

    def test_no_private_path(self):
        with self.assertRaises(ValueError) as result:
            with private_stage('04'):
                raise RuntimeError('模拟私密路径')
        self.assertNotIn('模拟私密路径', str(result.exception))
        self.assertTrue(result.exception.__suppress_context__)

    def test_private_collision(self):
        rows = [('dev','a','这组材料涉及采购和货物仓储。'),
                ('holdout','模拟私密ID','这组材料涉及采购和货物仓储！')]
        with self.assertRaisesRegex(ValueError, '近重复') as result:
            check_duplicates(rows, 'document')
        self.assertNotIn('模拟私密ID', str(result.exception))

    def test_escaped_file_in_tree(self):
        (self.root/'dev').mkdir()
        (self.root/'dev'/'alias').symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, '链接'):
            tree(self.root, 'dev')

    def test_desktop_metadata_ignored_but_other_data_detected(self):
        folder = self.root / 'dev'
        folder.mkdir()
        (folder / '.DS_Store').write_bytes(b'desktop')
        (folder / 'untagged.txt').write_bytes(b'intruder')
        self.assertEqual(tree(self.root,'dev'), {'dev/untagged.txt'})
