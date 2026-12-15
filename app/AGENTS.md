# 后端 · 变更时要守住的行为

## 回答模型与服务检查

- `GET /rag/model` 保留启动默认值，`GET /rag/models` 只给出安全选项。问答、工作台阅读、简报和建议接受可选 `provider`。通过 `api/model.py` 和 `llm/providers.py` 绑定请求上下文。SSE 结束前和上传解读线程中保持一致，模型调用与本机判断共用 `current_model()`。不要改全局配置、替换 Embedding 或借切换模型授予外发权限。
- `GET /health/ready` 默认检查启动配置，带 `provider` 时遵循应用鉴权并检查指定回答模型。回环地址直连，核对模型列表中的 ID。只返回安全原因码、异常类型及允许的模型名和端口，不返回密钥、地址或异常正文。回归见 `tests/test_model_selection.py` 和 `tests/test_health.py`。

## 检索与回忆

- `rag/reranker.py` 的 CrossEncoder 默认只从本地目录或缓存加载。缺模型时按首轮分数回退，不自动联网重试。仅显式设置 `RERANKER_LOCAL_FILES_ONLY=false` 才允许联网加载，独立于 `RERANKER_TRUST_REMOTE_CODE`。回归见 `tests/test_reranker.py`。

## 开发日志与原文总结

- `services/document_recall.py` 在单批有效上传回执内按日志文件名日期筛选，列举和计数由 `recent_uploads.py` 在本机完成。文件名日期不能证明上传时间。用日期和开发经历推测日志、或建议较早批次时，解读前先确认。尊重明确指定的批次。
- `services/workspace/model.py` 仅为回环地址上的 `local/UD-Q4_K_M` 结构化调用设置 `reasoning_effort="none"`。聊天和 `POST /workspace/read` 的整篇总结共用 `reading.py`，最多补救一次，先复核版本。转述失败时保留可定位的原文摘录，禁止在诊断日志里记录材料或模型正文。
