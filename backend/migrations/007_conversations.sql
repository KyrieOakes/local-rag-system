-- 对话仅在请求显式指定会话时保存。多进程以数据库行锁串行预留，模型等待不持锁。
CREATE TABLE conversations (
    user_id text NOT NULL,
    space_id text NOT NULL,
    conversation_id text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(user_id,space_id,conversation_id),
    FOREIGN KEY(user_id,space_id) REFERENCES memberships(user_id,space_id)
);
CREATE INDEX conversation_recent ON conversations(user_id,space_id,updated_at DESC);

CREATE TABLE conversation_turns (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id text NOT NULL,
    space_id text NOT NULL,
    conversation_id text NOT NULL,
    request_id text NOT NULL,
    trace_id uuid NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL CHECK (status IN ('running','done','interrupted')),
    original jsonb NOT NULL,
    effective jsonb,
    context jsonb,
    result jsonb,
    UNIQUE(user_id,space_id,request_id),
    FOREIGN KEY(user_id,space_id,conversation_id)
        REFERENCES conversations(user_id,space_id,conversation_id) ON DELETE CASCADE,
    CHECK ((status='done')=(result IS NOT NULL))
);
CREATE INDEX conversation_recent_turns ON conversation_turns(user_id,space_id,conversation_id,seq DESC);
CREATE UNIQUE INDEX conversation_busy ON conversation_turns(user_id,space_id,conversation_id)
    WHERE status='running';
