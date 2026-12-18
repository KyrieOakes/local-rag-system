-- 实际向外发送一次请求前先登记一行。令牌缺失与零用量必须分开。
CREATE TABLE model_usage (
    event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    request_group uuid NOT NULL DEFAULT gen_random_uuid(),
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    user_id text NOT NULL REFERENCES users,
    space_id text NOT NULL REFERENCES spaces,
    scope text NOT NULL DEFAULT 'app' CHECK (scope IN ('app','evaluation')),
    provider text NOT NULL, model text NOT NULL, operation text NOT NULL,
    profile text NOT NULL, run_id text NOT NULL,
    item_count int NOT NULL DEFAULT 1 CHECK (item_count>0),
    status text NOT NULL CHECK(status IN ('pending','success','failed','unknown')),
    attempt int NOT NULL DEFAULT 1 CHECK(attempt>0),
    latency_ms integer CHECK (latency_ms>=0),
    provider_request_id text, error_code text,
    input_tokens bigint CHECK(input_tokens>=0), output_tokens bigint CHECK(output_tokens>=0),
    cached_tokens bigint CHECK(cached_tokens>=0), reasoning_tokens bigint CHECK(reasoning_tokens>=0),
    total_tokens bigint CHECK(total_tokens>=0),
    token_source text NOT NULL DEFAULT 'unknown' CHECK(token_source IN ('unknown','provider','estimated')),
    price_version text, input_rate numeric(24,12), output_rate numeric(24,12),
    cache_rate numeric(24,12), estimated_cny numeric(24,12) CHECK(estimated_cny>=0),
    actual_cny numeric(24,12) CHECK(actual_cny>=0),
    -- 仅内部构建标识，方便将横跨多个文档的请求归到同一实验，汇总始终按 event_id。
    build_ids uuid[] NOT NULL DEFAULT '{}'
);
CREATE INDEX usage_owner_time ON model_usage(user_id,space_id,started_at DESC);
CREATE INDEX usage_runs ON model_usage(user_id,space_id,scope,run_id);
CREATE INDEX usage_group_attempt ON model_usage(request_group,attempt);
CREATE INDEX usage_pending ON model_usage(started_at) WHERE status='pending';
