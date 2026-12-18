-- 每个接收版本只有一个可重试的构建。M1 原件仅在本机处理。
ALTER TABLE upload_batches ADD COLUMN processing_mode text NOT NULL DEFAULT 'local'
    CHECK (processing_mode IN ('local','cloud'));

CREATE TABLE index_builds (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id uuid NOT NULL,
    version_id uuid NOT NULL UNIQUE,
    processing_mode text NOT NULL CHECK (processing_mode IN ('local','cloud')),
    profile text NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN
        ('queued','parsing','indexing','validating','ready','failed','needs_review','rolled_back','superseded')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    next_run_at timestamptz NOT NULL DEFAULT now(),
    lease_id uuid,
    lease_until timestamptz,
    attempts int NOT NULL DEFAULT 0,
    error_code text,
    index_error text,
    chunk_count int NOT NULL DEFAULT 0,
    block_count int NOT NULL DEFAULT 0,
    metadata jsonb NOT NULL DEFAULT '{}',
    parser_profile text NOT NULL DEFAULT 'text-v1',
    chunk_profile text NOT NULL DEFAULT 'structure-600-0-v1',
    keyword_profile text NOT NULL DEFAULT 'zh-v1',
    model text,
    revision text,
    dimensions int,
    previous_build_id uuid REFERENCES index_builds,
    published_at timestamptz,
    FOREIGN KEY(document_id,version_id) REFERENCES document_versions(document_id,id),
    UNIQUE(document_id,version_id,id),
    CHECK ((lease_id IS NULL) = (lease_until IS NULL)),
    CHECK (status <> 'ready' OR (published_at IS NOT NULL AND chunk_count > 0 AND block_count > 0)),
    CHECK (processing_mode = 'cloud' OR (model IS NULL AND dimensions IS NULL))
);
CREATE INDEX pending_jobs ON index_builds(next_run_at,created_at)
 WHERE status IN ('queued','parsing','indexing','validating');
ALTER TABLE documents ADD CONSTRAINT active_index
 FOREIGN KEY (id,active_version_id,active_build_id)
 REFERENCES index_builds(document_id,version_id,id);

CREATE TABLE blocks (
    build_id uuid NOT NULL REFERENCES index_builds,
    ordinal int NOT NULL CHECK (ordinal>0),
    kind text NOT NULL,
    body text NOT NULL,
    heading_level int NOT NULL,
    heading_path text[] NOT NULL,
    start_line int NOT NULL CHECK(start_line>0),
    end_line int NOT NULL CHECK(end_line>=start_line),
    start_char int NOT NULL CHECK(start_char>=0),
    end_char int NOT NULL CHECK(end_char=start_char+char_length(body)),
    PRIMARY KEY(build_id,ordinal)
);
CREATE TABLE chunks (
    build_id uuid NOT NULL REFERENCES index_builds,
    ordinal int NOT NULL CHECK(ordinal>0),
    body text NOT NULL,
    heading_path text[] NOT NULL,
    start_line int NOT NULL CHECK(start_line>0),
    end_line int NOT NULL CHECK(end_line>=start_line),
    start_char int NOT NULL CHECK(start_char>=0),
    end_char int NOT NULL CHECK(end_char=start_char+char_length(body)),
    token_count int NOT NULL CHECK(token_count>0),
    search_terms tsvector NOT NULL,
    embedding vector,
    PRIMARY KEY(build_id,ordinal)
);
CREATE INDEX keywords_gin ON chunks USING gin(search_terms);

-- 后续检索只从匹配的发布组合取候选，并额外按请求者的权限与空间过滤。
CREATE VIEW published_chunks AS
 SELECT d.space_id,d.id AS document_id,b.version_id,b.processing_mode,b.profile,c.*
 FROM documents d JOIN index_builds b ON b.id=d.active_build_id
 AND b.version_id=d.active_version_id AND b.document_id=d.id AND b.status='ready'
 JOIN chunks c ON c.build_id=b.id;

CREATE TABLE worker_heartbeat (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    worker_id uuid, seen_at timestamptz, last_success timestamptz
);
INSERT INTO worker_heartbeat(singleton) VALUES(true);
INSERT INTO index_builds(document_id,version_id,processing_mode,profile)
 SELECT d.id,v.id,'local',v.index_profile FROM documents d
 JOIN document_versions v ON v.id=d.latest_received_version_id;
