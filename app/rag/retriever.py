"""Dense, BM25, and fused Qdrant retrieval behind one stable contract."""

import logging
import time

from langchain_core.documents import Document
from qdrant_client import models

from app.core.config import settings
from app.rag.bm25 import build_bm25_document
from app.rag.embeddings import get_embedding_model
from app.rag.ingestion.checksum_store import active_versions
from app.rag.vectorstore import get_qdrant_client, get_vectorstore

logger = logging.getLogger(__name__)


def _validate_retrieval_request(mode: str, top_k: int) -> None:
    if top_k < 1:
        raise ValueError("top_k must be at least 1")
    if mode not in {"dense", "bm25", "hybrid"}:
        raise ValueError(f"Unsupported retrieval mode: {mode}")
    if mode in {"bm25", "hybrid"} and settings.retrieval_index_schema != "hybrid":
        raise ValueError(
            f"Retrieval mode {mode!r} requires RETRIEVAL_INDEX_SCHEMA=hybrid"
        )


def _scored_points_to_results(points: list) -> list[tuple[Document, float]]:
    results: list[tuple[Document, float]] = []
    for point in points:
        payload = point.payload or {}
        content = payload.get("page_content")
        metadata = payload.get("metadata") or {}
        if not isinstance(content, str) or not isinstance(metadata, dict):
            raise ValueError(
                f"Qdrant point {point.id!s} is missing the expected RAG payload"
            )
        results.append(
            (
                Document(page_content=content, metadata=dict(metadata)),
                float(point.score),
            )
        )
    return results


def _query_points(
    *,
    query,
    top_k: int,
    using: str | None = None,
    prefetch: list[models.Prefetch] | None = None,
    scope: models.Filter | None = None,
) -> list[tuple[Document, float]]:
    response = get_qdrant_client().query_points(
        collection_name=settings.qdrant_collection,
        query=query,
        using=using,
        prefetch=prefetch,
        query_filter=scope,
        limit=top_k,
        with_payload=True,
        with_vectors=False,
    )
    return _scored_points_to_results(list(response.points))


def _dense_search(
    question: str, top_k: int, scope: models.Filter | None = None,
) -> list[tuple[Document, float]]:
    if settings.retrieval_index_schema == "dense":
        return get_vectorstore().similarity_search_with_score(
            query=question,
            k=top_k,
            **({"filter": scope} if scope else {}),
        )
    dense_query = get_embedding_model().embed_query(question)
    return _query_points(
        scope=scope,
        query=dense_query,
        using=settings.dense_vector_name,
        top_k=top_k,
    )


def _bm25_search(
    question: str, top_k: int, scope: models.Filter | None = None,
) -> list[tuple[Document, float]]:
    return _query_points(
        scope=scope,
        query=build_bm25_document(question),
        using=settings.sparse_vector_name,
        top_k=top_k,
    )


def _fusion_query(fusion: str):
    if fusion == "rrf":
        return models.RrfQuery(rrf=models.Rrf())
    if fusion == "dbsf":
        return models.FusionQuery(fusion=models.Fusion.DBSF)
    raise ValueError(f"Unsupported hybrid fusion: {fusion}")


def _hybrid_search(
    question: str,
    top_k: int,
    *,
    fusion: str,
    prefetch_top_n: int,
    scope: models.Filter | None = None,
) -> list[tuple[Document, float]]:
    dense_query = get_embedding_model().embed_query(question)
    prefetch_k = max(top_k, prefetch_top_n)
    return _query_points(
        scope=scope,
        query=_fusion_query(fusion),
        prefetch=[
            models.Prefetch(
                query=dense_query,
                using=settings.dense_vector_name,
                limit=prefetch_k,
                filter=scope,
            ),
            models.Prefetch(
                query=build_bm25_document(question),
                using=settings.sparse_vector_name,
                limit=prefetch_k,
                filter=scope,
            ),
        ],
        top_k=top_k,
    )


def retrieve_relevant_documents(
    question: str,
    top_k: int = 5,
    *,
    group_id: str | None = None,
    excluded_groups: tuple[str, ...] = (),
    mode: str | None = None,
    hybrid_fusion: str | None = None,
    hybrid_prefetch_top_n: int | None = None,
) -> list[tuple[Document, float]]:
    """Retrieve ranked chunks while preserving ``(Document, score)`` callers."""
    effective_mode = mode or settings.retrieval_mode
    _validate_retrieval_request(effective_mode, top_k)
    step_start = time.perf_counter()
    logger.info(
        "[RAG][RETRIEVAL] 开始 mode=%s top_k=%d",
        effective_mode,
        top_k,
    )

    scope = None
    if group_id is not None:
        if not group_id.strip():
            raise ValueError("group_id cannot be blank")
        scope = models.Filter(must=[
            models.FieldCondition(key="metadata.group_id", match=models.MatchValue(value=group_id))
        ])

    if excluded_groups:
        scope = scope or models.Filter()
        scope.must_not = [models.FieldCondition(
            key="metadata.group_id", match=models.MatchAny(any=list(excluded_groups))
        )]

    def fetch(limit: int):
        if effective_mode == "dense":
            return _dense_search(question, limit, scope)
        if effective_mode == "bm25":
            return _bm25_search(question, limit, scope)
        return _hybrid_search(
            question, limit, scope=scope,
            fusion=hybrid_fusion or settings.hybrid_fusion,
            prefetch_top_n=(
                hybrid_prefetch_top_n
                if hybrid_prefetch_top_n is not None
                else settings.hybrid_prefetch_top_n
            ),
        )

    # Old points can remain after activation until durable cleanup succeeds.
    # Refill a bounded number of times, keeping the same group filter throughout.
    limit = top_k
    for _ in range(3):
        candidates = fetch(limit)
        versions = active_versions(settings.qdrant_collection, {
            doc.metadata["document_id"] for doc, _ in candidates
            if doc.metadata.get("version_id") and doc.metadata.get("document_id")
        })
        results = []
        for doc, score in candidates:
            meta = doc.metadata
            if group_id is not None and meta.get("group_id") != group_id:
                continue
            if meta.get("group_id") in excluded_groups:
                continue
            version = meta.get("version_id")
            if version and versions.get(meta.get("document_id")) != version:
                continue
            results.append((doc, score))
            if len(results) == top_k:
                break
        if len(results) == top_k or len(candidates) < limit:
            break
        limit *= 2

    logger.info(
        "[RAG][RETRIEVAL] 完成 mode=%s 命中=%d 耗时=%.3fs",
        effective_mode,
        len(results),
        time.perf_counter() - step_start,
    )
    return results
