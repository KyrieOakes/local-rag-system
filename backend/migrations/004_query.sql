-- 查询 ID 由服务端生成。不要把提问、资料片段、认证信息或模型响应写入用量与步骤。
ALTER TABLE model_usage ADD COLUMN trace_id uuid;
CREATE INDEX usage_trace ON model_usage(user_id,space_id,trace_id) WHERE trace_id IS NOT NULL;

CREATE TABLE query_steps (
    trace_id uuid NOT NULL,
    seq smallint NOT NULL,
    user_id text NOT NULL REFERENCES users,
    space_id text NOT NULL REFERENCES spaces,
    run_id text NOT NULL,
    stage text NOT NULL, item_count int NOT NULL CHECK (item_count >= 0),
    elapsed_ms int NOT NULL CHECK (elapsed_ms >= 0),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(trace_id,seq)
);

-- 应用自己校验选择与授权，LangGraph 只持有控制状态和服务端生成的线程标识。
CREATE TABLE query_choices (
    id uuid PRIMARY KEY,
    thread_id uuid NOT NULL UNIQUE,
    user_id text NOT NULL REFERENCES users,
    space_id text NOT NULL REFERENCES spaces,
    revision smallint NOT NULL CHECK(revision BETWEEN 1 AND 2),
    binding text NOT NULL,
    option_ids text[] NOT NULL,
    expires_at timestamptz NOT NULL DEFAULT now()+interval '20 minutes'
);
CREATE INDEX expiring_choices ON query_choices(expires_at);

-- 在线与后台共用的两个模型在途名额。后台只能使用第 2 个。
CREATE TABLE chat_slots (
    slot int PRIMARY KEY CHECK (slot IN (1,2)),
    lease uuid, expires_at timestamptz
);
INSERT INTO chat_slots(slot) VALUES(1),(2);

CREATE TABLE reading_tasks (
    id uuid PRIMARY KEY,
    user_id text NOT NULL REFERENCES users, space_id text NOT NULL REFERENCES spaces,
    batch_id uuid NOT NULL REFERENCES upload_batches, model_id text NOT NULL,
    profile text NOT NULL, allow_cloud boolean NOT NULL, ready_only boolean NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK(status IN
       ('queued','running','completed','partial','cancelled','scope_changed','failed')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    lease uuid, lease_until timestamptz,
    UNIQUE(user_id,space_id,batch_id,model_id,profile,allow_cloud,ready_only),
    CHECK ((lease IS NULL) = (lease_until IS NULL))
);
CREATE INDEX reading_queue ON reading_tasks(updated_at) WHERE status IN ('queued','running','partial');

-- 逐项锁定清单。仅在同一用户的本机资料库中缓存已核验的结构化要点，返回前重验版本。
CREATE TABLE reading_items (
    task_id uuid NOT NULL REFERENCES reading_tasks ON DELETE CASCADE,
    position int NOT NULL CHECK(position>0),
    status text NOT NULL DEFAULT 'pending' CHECK(status IN
       ('pending','read','failed','skipped','cancelled')),
    document_id uuid, version_id uuid, build_id uuid,
    mode text CHECK(mode IN ('local','cloud')),
    message text NOT NULL DEFAULT '',
    outcome jsonb, trace_id uuid,
    PRIMARY KEY (task_id,position),
    FOREIGN KEY (document_id, version_id, build_id) REFERENCES index_builds(document_id,version_id,id)
);
