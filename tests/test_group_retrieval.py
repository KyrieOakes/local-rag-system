import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from app.rag import retriever
from app.rag.ingestion import checksum_store as registry
from app.rag.ingestion import ingest_pipeline as pipeline


class GroupTest(unittest.TestCase):
    def test_identity_and_fingerprint(self):
        f = pipeline.group_metadata
        self.assertEqual(f('a/b/notes.md', 'd')['group_id'], f('a/x.md', 'e')['group_id'])
        self.assertNotEqual(f('a/notes.md', 'd')['group_id'], f('b/notes.md', 'e')['group_id'])
        self.assertEqual(f('notes.md', 'd')['group_id'], 'doc:d')
        self.assertNotEqual(pipeline.build_pipeline_fingerprint('c', 'a/foo.md'),
                            pipeline.build_pipeline_fingerprint('c', 'b/foo.md'))

    def test_directory_incremental_and_active_versions(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(registry, "DB_PATH", Path(tmp) / 'state.db'), \
                patch.object(pipeline, 'embed_texts', side_effect=lambda texts, **kw: [[0.1]] * len(texts)), \
                patch.object(pipeline, 'bulk_upsert_chunks', return_value=1) as write, \
                patch.object(pipeline, 'delete_chunks_by_document_version'):
            root = Path(tmp) / 'corpus'
            for mid in (13, 65):
                path = root / f'vcsum-{mid}/transcript.md'
                path.parent.mkdir(parents=True)
                path.write_text('## 发言 5 · 说话人 1\n\n测试。')
            pipeline.ingest_directory(str(root), 'c')
            self.assertEqual(write.call_count, 2)
            rows = [c.args[0][0].metadata for c in write.call_args_list]
            self.assertEqual({m['group_id'] for m in rows}, {'vcsum:13', 'vcsum:65'})
            self.assertEqual(rows[0]['utterance'], 5)
            versions = {m['document_id']: m['version_id'] for m in rows}
            self.assertEqual(registry.active_versions('other', set(versions)), {})
            self.assertEqual(registry.active_versions('c', set(versions)), versions)
            pipeline.ingest_directory(str(root), 'c')
            self.assertEqual(write.call_count, 2)
            path.write_text('## 发言 5 · 说话人 1\n\n替换。')
            pipeline.ingest_directory(str(root), 'c')
            self.assertEqual(write.call_count, 3)
            current = registry.active_versions('c', set(versions))
            self.assertEqual(sum(current[k] != v for k, v in versions.items()), 1)

    @patch.object(retriever, 'get_embedding_model')
    @patch.object(retriever, 'get_qdrant_client')
    def test_all_branches_apply_group_before_limit(self, client, embed):
        embed.return_value.embed_query.return_value = [0.2]
        query = client.return_value.query_points
        query.return_value = SimpleNamespace(points=[])
        with patch.object(retriever.settings, "retrieval_index_schema", "hybrid"):
            for mode in ('dense', 'hybrid', 'bm25'):
                retriever.retrieve_relevant_documents("查找", mode=mode, group_id='vcsum:13')
                opts = query.call_args.kwargs
                scope = opts['query_filter']
                self.assertEqual(scope.must[0].key, 'metadata.group_id')
                self.assertEqual(scope.must[0].match.value, 'vcsum:13')
                if mode == 'hybrid':
                    self.assertEqual([p.filter for p in opts['prefetch']], [scope, scope])

    @patch.object(retriever, 'get_vectorstore')
    def test_legacy_dense_scope(self, store):
        store.return_value.similarity_search_with_score.return_value = []
        with patch.object(retriever.settings, 'retrieval_index_schema', 'dense'):
            retriever.retrieve_relevant_documents('a', mode='dense', group_id='project:a')
        opts = store.return_value.similarity_search_with_score.call_args.kwargs
        self.assertEqual(opts['filter'].must[0].match.value, 'project:a')

    @patch.object(retriever, 'active_versions', return_value={'d': 'new'})
    @patch.object(retriever, '_dense_search')
    def test_refill_rejects_stale_and_wrong_group(self, search, _active):
        def hit(group, version):
            return (SimpleNamespace(metadata=dict(group_id=group, document_id='d', version_id=version)), .9)
        stale, wrong, good = hit('a', 'old'), hit('b', 'new'), hit('a', 'new')
        search.side_effect = [[stale], [stale, wrong], [stale, wrong, good]]
        self.assertEqual(retriever.retrieve_relevant_documents('x', 1, mode='dense', group_id='a'), [good])
        self.assertEqual([c.args[1] for c in search.call_args_list], [1, 2, 4])
        with self.assertRaises(ValueError):
            retriever.retrieve_relevant_documents('x', group_id=' ')
