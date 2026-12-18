# 后端 · 变更时要守住的行为

以下模块路径相对 `app/`。从对应场景进入，接口字段及响应示例见[接口文档](../docs/api_design.md)。

## 回答模型与服务检查

- `GET /rag/model` 保留启动默认值，`GET /rag/models` 只给出安全选项。问答、工作台阅读、简报和建议接受可选 `provider`。通过 `api/model.py` 和 `llm/providers.py` 绑定请求上下文。SSE 结束前和上传解读线程中保持一致，模型调用与本机判断共用 `current_model()`。不要改全局配置、替换 Embedding 或借切换模型授予外发权限。
- `GET /health/ready` 默认检查启动配置，带 `provider` 时遵循应用鉴权并检查指定回答模型。回环地址直连，核对模型列表中的 ID。只返回安全原因码、异常类型及允许的模型名和端口，不返回密钥、地址或异常正文。回归见 `tests/test_model_selection.py` 和 `tests/test_health.py`。

## 问答、澄清和记忆

- `api/rag.py` 的 `POST /rag/query` 和 `POST /rag/query/stream` 共用 `services/rag_service.py` 的决策。先处理 `document_tasks.route` 的文档任务和上传批次，再处理记忆、待选反馈和普通路由。遇到权限不足、文件失效或请求本地处理时，不能绕路进入远程通用问答。普通路由解析失败才回退检索。
- JSON、SSE 和已保存的回答要保留同一组文档版本、段落与引文。按真实进度发送阶段、跳过、警告和错误，区分范围确认与证据核验。仅回忆分支返回 `recovery`。断开流时停止提交后续文件，不把半条回答存为完整问答。
- `rag/clarification_store.py` 按会话核对 `session_id`、`revision` 和 `option_id`，将选择、任务和问答原子保存。过期回复返回 409 或 SSE 错误。会话详情能恢复回忆和 `kind=documents` 两类待选任务。文档澄清独立于回忆开关。
- `rag/context_manager.py` 以服务端会话为准，合并客户端尾部前过滤旧上传轮次。原文留给本地展示，普通问答和压缩使用脱敏记录，跳过未标为 `summary_uploads_redacted` 的旧摘要。无关的远程检索和回忆也要过滤受保护上传和疑似简历。
- `rag/conversation_store.py` 保持 `turn_id` 幂等，完整问答与摘要任务同事务提交。近期窗口和待压缩轮次分开，按完整轮次截断。存储故障不能伪装成空列表或 404。后台摘要保留租约、重试和退出恢复，交互推理优先。除非明确需要云端历史回填与自动摘要，保持 `CLOUD_MEMORY_WORKER_ENABLED=false`。

## 文档任务和最近上传

- `services/document_catalog.py` 用文件名和有限本地预览定位。多个候选或唯一候选仍不确定时先确认。`DocumentPlan` 的服务端快照绑定对话、澄清会话、修订号、集合和有效版本。模型只能提供可核实的文字线索，不能选 ID、路径、批次或扩大范围。
- `document_answer.py` 和 `field_extraction.py` 对单份已校验原件逐页核对引文。追问栏目或经历时重开同一版本，不越出选中的经历。依据不全返回 `PARTIAL`，展开重复时可请求新线索。云端填表只认本轮 `allow_remote_fields`。
- `services/upload_receipts.py` 每个集合保留最近 32 批。提交位置只指向原 ID 和版本或失败记录。不能拿文件时间、目录扫描、助手措辞或其他批次补位。旧批次只能建议用户确认。换话题停止继承范围，分类要求澄清时先停下，不读正文。
- `services/document_recall.py` 在单批有效上传回执内按日志文件名日期筛选，列举和计数由 `recent_uploads.py` 在本机完成。文件名日期不能证明上传时间。用日期和开发经历推测日志、或建议较早批次时，解读前先确认。尊重明确指定的批次。
- `recent_uploads.py` 在本机列举和计数，列表最多 12 份，解读每页最多 24 份。筛选后沿用 `upload_scope`，仅有下一页才保存 `upload_has_more`。选项号从 1 开始独立编号，`upload_position` 是原批次位置。纯元数据不能充当证据。
- 远程文件名消歧和解读需本轮 `allow_remote_upload`。`upload_digest.py` 本地逐份读，云端每组最多 3 份。生成后复核批次和版本，只合并已核实的结论，长文取样须说明使用节选。

## 上传、索引和删除

- 单文件用规范化原名，文件夹用规范化相对路径，目录 CLI 用规范绝对路径标识。相对路径只做身份和元数据。校验内容、路径及重复项，上传字节只落在 `data/raw/` 的 UUID 文件。未变复用原件，HTTP 替换须匹配当前版本。
- `rag/ingestion/ingest_pipeline.py` 在生命周期锁内调度有界并发，单文件失败隔离，按返回索引还原分块顺序。先写 Qdrant 新版本，再由 `checksum_store.py` 原子激活并登记旧版清理。激活失败精确回滚新版本，清理失败保留新版本和重试记录。两库没有共同事务。
- 内容或指纹变化会触发版本化摄取。改分块、分组、相对来源、embedding、向量结构或 BM25 配置时核对[指纹与迁移](../docs/engineering.md)。写入和查询共享分词及语言配置。保留旧无名 dense 和新命名 dense/sparse 向量的兼容路径。
- `GET /documents` 先列手动上传，`document_upload_order` 独立于回执保留期。批内按清单顺序，只从有效回执补排名，未排名用登记时间。替换、删除清理旧排名。
- `GET /documents/{document_id}/content` 通过 UUID 定位，禁止传入文件系统路径。按当前集合、登记根目录、有效版本和哈希校验原件，返回 `X-Document-Version`。`POST /documents/delete-batch` 在锁内校验 1–100 个不同 ID 和预期版本，禁止按路径回退，保留目录原件。兼容的按来源删除有歧义时返回 409。

## 检索与回忆

- `rag/retriever.py` 对 dense、BM25 和融合的两个预取分支应用同一 `group_id`。批量核验有效版本，最多补取两次，兼容旧无版本数据。精排失败保留首轮顺序，保留 `retrieval_score` 和兼容别名 `vector_score`。
- `rag/reranker.py` 的 CrossEncoder 默认只从本地目录或缓存加载。缺模型时按首轮分数回退，不自动联网重试。仅显式设置 `RERANKER_LOCAL_FILES_ONLY=false` 才允许联网加载，独立于 `RERANKER_TRUST_REMOTE_CODE`。回归见 `tests/test_reranker.py`。
- 普通服务默认开启 `MEMORY_RECOVERY_ENABLED`，默认关闭依赖它的 `ADAPTIVE_CLARIFICATION_ENABLED`。演示脚本打开两者，按集合隔离会话库。明确比较走普通检索，模糊提示不能锁定组，只有时间和参会信息时可追问主题或说话人。
- `RetrievalPlan` 的回忆池至少请求 20 条，候选最多 3 组、每组最多 3 条独立证据。`rag/recovery_pipeline.py` 每任务最多两次澄清、一次追加检索。换线索也计次，只可按原组顺序换一次，备用线索留在服务端。
- `evidence_evaluator.py` 只接受实际提示窗口内的逐字引文。`answer_guard.py` 逐段核对时间、数量、单位、否定与不确定性。最多改写一次，固定每段的证据再核验，明确要原文时跳过改写。失败时标明原文摘录。保持从 0 开始的 `claim_index` 和 `page`。

## 工作台

- `services/workspace/` 的目录和建议绑定有效版本。只有本机回环模型可自动生成建议。`/workspace/read` 固定单份版本，仅在提交的证据窗口验证偏移，远程阅读须显式 `allow_remote`。
- `services/workspace/model.py` 仅为回环地址上的 `local/UD-Q4_K_M` 结构化调用设置 `reasoning_effort="none"`。聊天和 `POST /workspace/read` 的整篇总结共用 `reading.py`，最多补救一次，先复核版本。转述失败时保留可定位的原文摘录，禁止在诊断日志里记录材料或模型正文。
- `/workspace/timeline` 最多处理 24 份、120 个事件。保留未知日期、修订与冲突，只比较同项目或明确选中的散文件的同类字段。`lookup.py` 的短追问只沿用服务端上一条已核验的项目引用。
- `/workspace/brief` 重算时间线并检查修订号，只发送合格记录。分歧保留用户选择和所有相关引用，周报按选定七天计算。浏览器核对不改原件。

## 启动与部署

- `GET /health` 检查进程，`GET /health/ready` 探测依赖。启动器和 `--check` 都要遵循 `LLM_PROVIDER`，云端模式跳过 Splash。演示脚本用进程环境覆盖配置，不改 `.env`。工作台启动会增量导入虚构样本。
- Compose 固定 Qdrant 版本，完整部署通过 `host.docker.internal` 访问宿主模型。保留两份 `.dockerignore` 对本地配置的排除。后端镜像只安装 `requirements.txt` 的运行依赖。
- 只测向量化时用 `scripts/benchmark_upload_embeddings.py` 的合成数据与回环服务，固定 `--file-workers`，不重建索引。不要把该结果当成端到端上传吞吐量。

## 回归用例

在根目录激活 `localrag` 后，例如 `python -m unittest discover -s tests -p 'test_document_tasks.py'`。按本次可能破坏的行为选测试。

| 场景 | `tests/` 下的入口 |
| --- | --- |
| 过期选择、串档、隐私泄漏 | `test_document_tasks.py`、`test_recent_uploads.py`、`test_private_history.py`、`test_private_retrieval.py` |
| 替换中断、乱序、误删 | `test_ingestion_lifecycle.py`、`test_batch_lifecycle.py`、`test_library_order.py` |
| 跨组引用、澄清次数、断流 | `test_group_retrieval.py`、`test_recovery_pipeline.py`、`test_rag.py` |
| 时间线、阅读、简报与启动器 | `test_workspace_*.py`、`test_quick_launch.py` |
