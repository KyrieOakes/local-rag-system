-- M5.5 不复用旧向量。新向量只绑定已发布片段，授权模式不参与向量空间选择。
CREATE TABLE local_embeddings (
    build_id uuid NOT NULL,
    ordinal int NOT NULL,
    profile text NOT NULL,
    source_hash text NOT NULL,
    embedding vector(2560) NOT NULL CHECK(vector_norm(embedding)>0),
    PRIMARY KEY(build_id, ordinal),
    FOREIGN KEY(build_id, ordinal) REFERENCES chunks(build_id, ordinal) ON DELETE CASCADE
);

-- 在写入时物化词长，检索时只需传回命中词频。适用于既有发布版本。
CREATE FUNCTION bm25_length(terms tsvector) RETURNS int
LANGUAGE SQL IMMUTABLE STRICT PARALLEL SAFE AS $$
    SELECT coalesce(sum(cardinality(positions)),0)::int FROM unnest(terms)
$$;
ALTER TABLE chunks ADD COLUMN bm25_length int GENERATED ALWAYS AS (bm25_length(search_terms)) STORED;
