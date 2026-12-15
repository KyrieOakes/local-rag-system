# 后端 · 变更时要守住的行为

## 检索与回忆

- `rag/reranker.py` 的 CrossEncoder 默认只从本地目录或缓存加载。缺模型时按首轮分数回退，不自动联网重试。仅显式设置 `RERANKER_LOCAL_FILES_ONLY=false` 才允许联网加载，独立于 `RERANKER_TRUST_REMOTE_CODE`。回归见 `tests/test_reranker.py`。
