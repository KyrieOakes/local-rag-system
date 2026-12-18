-- 资料目录与原件接收。M1 不写索引发布指针。
CREATE TABLE users (
    id text PRIMARY KEY,
    display_name text NOT NULL
);
CREATE TABLE spaces (
    id text PRIMARY KEY,
    timezone text NOT NULL DEFAULT 'Asia/Shanghai'
);
CREATE TABLE memberships (
    user_id text NOT NULL REFERENCES users,
    space_id text NOT NULL REFERENCES spaces,
    role text NOT NULL CHECK (role IN ('owner', 'reader')),
    enabled boolean NOT NULL DEFAULT true,
    PRIMARY KEY (user_id, space_id)
);
INSERT INTO users VALUES ('u1', '林澄'), ('u2', '许言');
INSERT INTO spaces(id) VALUES ('team_a'), ('team_x');
INSERT INTO memberships(user_id, space_id, role) VALUES
    ('u1', 'team_a', 'owner'), ('u2', 'team_x', 'owner');

CREATE TABLE documents (
    id uuid PRIMARY KEY,
    space_id text NOT NULL REFERENCES spaces,
    owner_id text NOT NULL REFERENCES users,
    relative_path text NOT NULL,
    title text NOT NULL,
    latest_received_version_id uuid NOT NULL,
    active_version_id uuid,
    active_build_id uuid,
    CHECK ((active_version_id IS NULL) = (active_build_id IS NULL)),
    UNIQUE (space_id, relative_path)
);
CREATE TABLE document_versions (
    id uuid PRIMARY KEY,
    document_id uuid NOT NULL REFERENCES documents,
    storage_key uuid NOT NULL UNIQUE,
    media_type text NOT NULL,
    size_bytes bigint NOT NULL CHECK (size_bytes > 0),
    content_hash text NOT NULL,
    index_profile text NOT NULL,
    uploaded_by text NOT NULL REFERENCES users,
    uploaded_at timestamptz NOT NULL,
    status text NOT NULL DEFAULT 'received',
    UNIQUE (document_id, id)
);
-- 组合外键禁止一个文件指向另一个文件的版本。新文件和首个版本在同一事务落地。
ALTER TABLE documents
    ADD FOREIGN KEY (id, latest_received_version_id)
        REFERENCES document_versions(document_id, id) DEFERRABLE INITIALLY DEFERRED,
    ADD FOREIGN KEY (id, active_version_id)
        REFERENCES document_versions(document_id, id);

CREATE TABLE upload_batches (
    id uuid PRIMARY KEY,
    user_id text NOT NULL REFERENCES users,
    space_id text NOT NULL REFERENCES spaces,
    created_at timestamptz NOT NULL,
    idempotency_key text NOT NULL,
    manifest_hash text NOT NULL,
    UNIQUE (user_id, space_id, idempotency_key)
);
CREATE TABLE upload_items (
    batch_id uuid NOT NULL REFERENCES upload_batches,
    position integer NOT NULL CHECK (position > 0),
    relative_path text NOT NULL,
    size_bytes bigint NOT NULL CHECK (size_bytes >= 0),
    conflict_policy text NOT NULL CHECK (conflict_policy IN ('skip','copy','replace')),
    expected_version_id uuid,
    status text NOT NULL CHECK (status IN ('pending','received','reused','failed','skipped')),
    error_code text,
    message text,
    retryable boolean NOT NULL DEFAULT false,
    document_id uuid REFERENCES documents,
    version_id uuid,
    FOREIGN KEY (document_id, version_id) REFERENCES document_versions(document_id, id),
    CHECK ((status IN ('received','reused')) = (document_id IS NOT NULL AND version_id IS NOT NULL)),
    PRIMARY KEY (batch_id, position)
);
