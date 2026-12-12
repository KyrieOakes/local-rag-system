"""Small smoke tests for the local-only measurement harness, without model access."""
from contextlib import redirect_stdout
import io
import json
import unittest
from unittest.mock import patch

from scripts import benchmark_upload_embeddings as bench


class EmbeddingBenchmarkTest(unittest.TestCase):
    def test_corpus_is_identical_per_round_and_varied_between_rounds(self):
        for profile, lengths in bench.PROFILES.items():
            trial = bench.corpus(profile, 0)
            self.assertEqual([len(doc) for doc in trial], lengths)
            self.assertEqual(trial, bench.corpus(profile, 0))
            self.assertNotEqual(trial, bench.corpus(profile, 1))

    def test_uses_real_batching_but_restores_worker_settings(self):
        before = bench.settings.embedding_max_concurrency

        def stub(client, index, total, texts):
            return index, [[1.0] for _ in texts], 0

        with patch.object(bench.batch_embedder, "_get_client"), \
             patch.object(bench.batch_embedder, "_embed_batch", side_effect=stub), \
             patch.object(bench.settings, "embedding_batch_size", 32):
            row = bench.trial(bench.corpus("long", 0), 4, 4)
        self.assertEqual(row["vectors"], 93)
        self.assertEqual(row["requests"], 3)
        self.assertTrue(1 <= row["peak"] <= 3)
        self.assertEqual(bench.settings.embedding_max_concurrency, before)

    def test_balanced_order_and_independent_file_limit(self):
        calls = []

        def fake(documents, limit, workers):
            calls.append((limit, workers))
            return dict(concurrency=limit, files=workers, seconds=2, request_p95=1, failed_documents=0)

        out = io.StringIO()
        with patch("sys.argv", ["bench", "--profile", "short", "--file-workers", "2"]), \
             patch.object(bench.settings, "embedding_base_url", "http://localhost:1234/v1"), \
             patch.object(bench, "trial", side_effect=fake), \
             patch.object(bench.batch_embedder, "embed_texts"), redirect_stdout(out):
            bench.main()
        self.assertEqual(calls, [(i, 2) for i in (2, 3, 4, 3, 4, 2, 4, 2, 3)])
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])["median_seconds"], 2)

    def test_remote_endpoint_is_never_contacted(self):
        with patch("sys.argv", ["bench"]), patch("sys.stderr", io.StringIO()), \
             patch.object(bench.settings, "embedding_base_url", "https://example.org/v1"), \
             patch.object(bench.batch_embedder, "embed_texts") as embed, self.assertRaises(SystemExit):
            bench.main()
        embed.assert_not_called()
