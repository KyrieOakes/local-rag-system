-- 游标只描述已持久化的状态。正文仍仅保存在原有分项结果中，重连前复核。
ALTER TABLE reading_tasks
    ADD COLUMN revision bigint NOT NULL DEFAULT 1 CHECK (revision > 0),
    ADD COLUMN hidden_positions integer[] NOT NULL DEFAULT '{}',
    ADD COLUMN retry_round integer NOT NULL DEFAULT 0 CHECK (retry_round >= 0);

ALTER TABLE reading_items
    ADD COLUMN retryable boolean NOT NULL DEFAULT false,
    ADD COLUMN retry_round integer NOT NULL DEFAULT 0 CHECK (retry_round >= 0),
    ADD CONSTRAINT reading_retry_only_failed CHECK (NOT retryable OR status = 'failed');

CREATE INDEX reading_by_owner ON reading_tasks(user_id,space_id,updated_at DESC,id);
