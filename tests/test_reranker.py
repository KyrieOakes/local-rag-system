"""Regression tests for explicit vector-score reranker inputs."""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from langchain_core.documents import Document

from app.core.config import Settings
from app.rag.reranker import (
    CrossEncoderReranker,
    HybridFusionReranker,
    NoOpReranker,
    RerankCandidate,
    build_rerank_candidates,
)


class _Scores(list):
    def tolist(self):
        return list(self)


class _FakeCrossEncoderModel:
    def __init__(self, scores):
        self._scores = scores

    def predict(self, pairs, show_progress_bar=False):
        return _Scores(self._scores)


class RerankerTest(unittest.TestCase):
    def test_candidate_builder_preserves_tuple_vector_scores(self):
        document = Document(page_content="retrieved")

        candidates = build_rerank_candidates([(document, 0.73)])

        self.assertEqual(candidates, [RerankCandidate(document, 0.73)])

    def test_noop_returns_explicit_score_not_document_metadata_score(self):
        document = Document(
            page_content="retrieved",
            metadata={"score": 999.0},
        )

        result = NoOpReranker().rerank(
            query="query",
            candidates=[RerankCandidate(document, 0.73)],
            top_k=1,
        )

        self.assertEqual(result[0][1], 0.73)
        self.assertEqual(result[0][0].metadata["vector_score"], 0.73)
        self.assertEqual(result[0][0].metadata["retrieval_score"], 0.73)
        self.assertEqual(result[0][0].metadata["score"], 0.73)

    def test_hybrid_formula_uses_explicit_vector_score(self):
        vector_first = Document(
            page_content="unrelated text",
            metadata={"name": "vector", "score": -100.0},
        )
        keyword_first = Document(
            page_content="keyword",
            metadata={"name": "keyword", "score": 100.0},
        )
        middle = Document(
            page_content="other",
            metadata={"name": "middle"},
        )
        candidates = [
            RerankCandidate(vector_first, 0.9),
            RerankCandidate(keyword_first, 0.1),
            RerankCandidate(middle, 0.5),
        ]

        result = HybridFusionReranker(alpha=0.7).rerank(
            query="keyword",
            candidates=candidates,
            top_k=2,
        )

        self.assertEqual([doc.metadata["name"] for doc, _ in result], ["vector", "middle"])
        self.assertAlmostEqual(result[0][1], 0.7)
        self.assertAlmostEqual(result[1][1], 0.35)
        self.assertEqual(result[0][0].metadata["vector_score"], 0.9)

    def test_cross_encoder_preserves_vector_score_metadata(self):
        candidates = [
            RerankCandidate(Document(page_content="one", metadata={"name": "one"}), 0.9),
            RerankCandidate(Document(page_content="two", metadata={"name": "two"}), 0.1),
            RerankCandidate(Document(page_content="three", metadata={"name": "three"}), 0.5),
        ]
        reranker = CrossEncoderReranker()
        reranker._model = _FakeCrossEncoderModel([0.1, 0.8, 0.2])

        result = reranker.rerank(
            query="query",
            candidates=candidates,
            top_k=2,
        )

        self.assertEqual([doc.metadata["name"] for doc, _ in result], ["two", "three"])
        self.assertEqual(result[0][0].metadata["vector_score"], 0.1)
        self.assertEqual(result[0][0].metadata["rerank_score"], 0.8)
        self.assertEqual(result[0][1], 0.8)

    def test_hybrid_keyword_scoring_supports_cjk_bigrams(self):
        candidates = [
            RerankCandidate(
                Document(page_content="服务端上下文预算机制", metadata={"name": "relevant"}),
                0.1,
            ),
            RerankCandidate(
                Document(page_content="完全无关的内容", metadata={"name": "vector-only"}),
                0.9,
            ),
            RerankCandidate(
                Document(page_content="另一个普通文档", metadata={"name": "middle"}),
                0.5,
            ),
        ]

        result = HybridFusionReranker(alpha=0.2).rerank(
            query="上下文预算",
            candidates=candidates,
            top_k=1,
        )

        self.assertEqual(result[0][0].metadata["name"], "relevant")

    def test_cross_encoder_failure_falls_back_to_vector_order_and_scores(self):
        candidates = [
            RerankCandidate(Document(page_content="low", metadata={"name": "low"}), 0.1),
            RerankCandidate(Document(page_content="high", metadata={"name": "high"}), 0.9),
            RerankCandidate(Document(page_content="middle", metadata={"name": "middle"}), 0.5),
        ]
        reranker = CrossEncoderReranker()

        with patch.object(reranker, "_load_model", side_effect=RuntimeError("offline")):
            result = reranker.rerank(
                query="query",
                candidates=candidates,
                top_k=2,
            )

        self.assertEqual([doc.metadata["name"] for doc, _ in result], ["high", "middle"])
        self.assertEqual([score for _, score in result], [0.9, 0.5])

    def _mock_cross_encoder(self, **env):
        encoder = Mock()
        with patch.dict(os.environ, env, clear=True):
            settings = Settings(_env_file=None)
        self.enterContext(patch("app.rag.reranker.settings", settings))
        module = SimpleNamespace(CrossEncoder=encoder)
        self.enterContext(patch.dict(sys.modules, {"sentence_transformers": module}))
        return encoder

    def test_cross_encoder_loads_once_from_local_files_by_default(self):
        encoder = self._mock_cross_encoder()
        reranker = CrossEncoderReranker(model_name="test/model", device="mps")
        reranker._load_model()
        reranker._load_model()

        encoder.assert_called_once_with(
            "test/model", device="mps", local_files_only=True, trust_remote_code=False
        )

    def test_cross_encoder_can_opt_in_to_download_without_trusting_remote_code(self):
        encoder = self._mock_cross_encoder(RERANKER_LOCAL_FILES_ONLY="false")
        CrossEncoderReranker()._load_model()

        self.assertFalse(encoder.call_args.kwargs["local_files_only"])
        self.assertFalse(encoder.call_args.kwargs["trust_remote_code"])

    def test_missing_cache_falls_back_without_retrying_online_for_recovery(self):
        encoder = self._mock_cross_encoder()
        encoder.side_effect = OSError("not cached")
        candidates = [
            RerankCandidate(Document(page_content="first"), 0.9),
            RerankCandidate(Document(page_content="second"), 0.4),
        ]
        result = CrossEncoderReranker().rerank("query", candidates, top_k=2, rank_all=True)

        encoder.assert_called_once()
        self.assertTrue(encoder.call_args.kwargs["local_files_only"])
        self.assertEqual(result, [(c.document, c.retrieval_score) for c in candidates])
        for doc, score in result:
            self.assertEqual(doc.metadata["retrieval_score"], score)
            self.assertEqual(doc.metadata["vector_score"], score)
            self.assertNotIn("rerank_score", doc.metadata)

    def test_invalid_top_k_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "top_k must be greater than 0"):
            NoOpReranker().rerank(
                query="query",
                candidates=[],
                top_k=0,
            )


if __name__ == "__main__":
    unittest.main()
