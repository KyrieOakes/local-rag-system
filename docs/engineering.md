# 检索调优与工程验证

[返回首页](../README.md) · [安装配置](setup.md) · [分层架构](architecture.md) · [HTTP 与流式协议](api_design.md) · [指标与实验设置](../evaluation/README.md)

## 定位问题

| 观察到的现象 | 优先检查 |
|---|---|
| 在错误的项目里找到了正确的句子 | 先看改写后的确定线索、候选分组与用户选择，再查引用 |
| 某篇文档一直查不到 | 核对集合名、文档版本和向量配置，再检查切分和排位 |
| 改动前后打分不同 | 固定模型、语料和评测题，分别检查召回、精排及生成 |
| 后端已启动但生成失败 | 检查 `/health/ready`、模型 ID 和服务 URL |

## 检索结构切换

如果同一个 `EMBEDDING_MODEL` 名称背后的权重或量化版本变了，请修改 `EMBEDDING_REVISION`，让摄取管线知道向量语义已经变化。

现有 collection 默认继续使用 `dense/dense` 配置。要启用融合检索，不要直接覆盖旧 collection；先改用新 collection 并重新摄取：

```dotenv
QDRANT_COLLECTION=local_rag_docs_hybrid_v1
RETRIEVAL_INDEX_SCHEMA=hybrid
RETRIEVAL_MODE=hybrid
DENSE_VECTOR_NAME=dense
SPARSE_VECTOR_NAME=bm25
BM25_MODEL=qdrant/bm25
BM25_TOKENIZER=multilingual
BM25_LANGUAGE=none
HYBRID_FUSION=rrf
HYBRID_PREFETCH_TOP_N=40
```

Hybrid point 同时保存 named dense vector 与启用 IDF 的 BM25 sparse vector。摄取和查询共用同一个 BM25 构造函数，避免 tokenizer/language 漂移。新 collection 验证失败时，只需切回旧 collection 和 `dense/dense` 配置。

## 召回与融合

`RETRIEVAL_MODE` 支持：

- `dense`：旧 schema 继续通过 LangChain/Qdrant 的 unnamed dense vector 检索；Hybrid schema 则查询 named dense vector。
- `bm25`：仅查询同 point 中的 BM25 sparse vector，适合 API 路径、错误码、函数名和专有名词。
- `hybrid`：每路预取 `HYBRID_PREFETCH_TOP_N`，再由 Qdrant 使用 RRF（默认）或 DBSF 融合并截取调用方要求的 Top K。

检索模式由 `.env` 的 `RETRIEVAL_MODE` 全局配置，不是 Query Router 针对每个问题动态决定。Router 当前只负责 RAG/direct/greeting 路由、意图识别和 query rewrite；进入 RAG 后统一执行已配置的 dense、BM25 或 hybrid 策略。

开启 Cross-Encoder 时，Service 仍先要求 Retriever 返回 `RERANKER_CANDIDATE_TOP_N` 条融合候选，再精排到 `RERANKER_FINAL_TOP_K`；关闭时 Retriever 直接返回 `TOP_K`。所有模式保持统一的 `(Document, score)` 契约，因此上下文预算、SSE 和 API 响应不需要区分底层检索器。

不要直接线性相加 dense cosine 与 BM25 原始分数，它们不在同一量纲。无调参证据时使用等权 RRF；DBSF 或带权 RRF 必须在独立验证集上评估。

## 精排

默认关闭：

```dotenv
RERANKER_TYPE=none
```

可选策略：

- `cross_encoder`：进程内通过 `sentence-transformers` 懒加载 Cross-Encoder；不是由 LM Studio 执行。模型加载或预测失败会退回按一阶段检索分数排序。
- `hybrid`：旧的轻量关键词覆盖精排，对一阶段检索分数归一化后与英文 token/CJK bigram 覆盖按 `alpha=0.7` 融合。它不是 BM25；当 `RETRIEVAL_MODE=hybrid` 时不推荐再次使用该策略，以免重复放大关键词信号。

```dotenv
RERANKER_TYPE=cross_encoder
RERANKER_MODEL=BAAI/bge-reranker-base
RERANKER_CANDIDATE_TOP_N=20
RERANKER_FINAL_TOP_K=5
RERANKER_DEVICE=cpu
RERANKER_LOCAL_FILES_ONLY=true
RERANKER_TRUST_REMOTE_CODE=false
```

启用 `cross_encoder` 后，默认只读 `RERANKER_MODEL` 指定的本地目录或 Hugging Face 缓存。首次精排加载模型时不联网检查 `modules.json`。缓存缺失或不完整导致加载失败时，服务记录警告，按首轮分数返回候选。已有完整缓存的用户只需重启后端。

新机器可提前在运行后端的同一用户和环境下联网准备默认模型，也可将 `RERANKER_MODEL` 指向已备好的模型目录。

```bash
hf download BAAI/bge-reranker-base --include '*.json' --include 'sentencepiece.bpe.model' --include 'model.safetensors'
```

若允许请求期间联网加载，设置 `RERANKER_LOCAL_FILES_ONLY=false` 并重启后端。此时即使已有权重，Hub 元数据检查也可能超时重试。`RERANKER_TRUST_REMOTE_CODE` 独立控制模型自定义代码的执行权限。评测脚本也复用同一精排器，比较结果前请核实日志中有精排完成记录。

系统先召回 `candidate_top_n`，再保留 `final_top_k`。不要把“存在 Rerank 模块”表述为“线上指标一定提升”；应运行同一 golden dataset 的对照实验。

## Embedding 并发与 LM Studio

上传摄取不再串行执行每个 embedding HTTP batch。默认配置为：

```dotenv
EMBEDDING_BATCH_SIZE=32
EMBEDDING_MAX_CONCURRENCY=2
UPLOAD_INGESTION_CONCURRENCY=2
```

`EMBEDDING_BATCH_SIZE` 是每个请求携带的 chunk 数；`EMBEDDING_MAX_CONCURRENCY` 是整个后端进程同时访问 embedding endpoint 的硬上限；`UPLOAD_INGESTION_CONCURRENCY` 是一个 multipart 批次内同时加载、切分和写入的文档上限。多个请求完成顺序可以不同，但代码按原 batch/chunk 索引归并，Qdrant point 顺序和文档版本语义不变。

作为起点可以用默认的 2。一次本机 Qwen3-Embedding-4B 对照测试中，固定文件并发为 4 时，向量并发 3 和 4 处理同组长短文件的中位耗时分别为 8.638 秒和 8.602 秒。差距很小，3 的最慢请求耗时更短，因此这台机器把两个并发上限都设为 3。客户端并发不等于模型内部的并行度。

复现命令为 `python -m scripts.benchmark_upload_embeddings`。只调用本机向量接口，使用虚构中文数据，不修改索引。参见[实验方法与结果](../logs/DevLog-2026-12-12-多文件向量并发实测.md)和[逐轮记录](benchmarks/embedding-2026-12-12.csv)。

## 资料选择和回答依据

上传记录由 SQLite 解析，限定范围后再读取对应版本。项目和会议按线索与原文分组。对同一对象的归属有歧义时，先确认候选，再验证内容。流程图、状态与异常见[主动澄清的开发记录](../logs/DevLog-2026-12-12-资料范围识别与主动澄清.md)。

## 模糊记忆找回

例如“我记得之前聊过流浪地球，选的什么档期来着？”路由识别为 memory_recovery 时，在同一次模型调用中提取问题目标、确定和不确定的线索以及排除项。所有短语都要回到当前用户输入中核验。无法解析时沿用原问题检索。

后端保留至少 20 个召回名额，精排后按会议、项目或独立文档聚合。每组至少有一条支持线索的证据，最多保留三条不同发言或片段，按排名加权并返回前三组。候选原文通过可选的 recovery 对象或 SSE 事件提供，sources 仍按生成上下文单独返回。开启主动澄清后，模型在一次证据判断中写出简短结论并为每条结论摘录原文。不同项目都符合线索时，系统先请用户确认。用户可点选、按序号选择、补充线索或结束。每次任务最多追问两次、自动补检一次。选择后在指定组中重新检索，点击「查看原文」可核对高亮原句。常规启动默认关闭主动澄清，设置 `ADAPTIVE_CLARIFICATION_ENABLED=true` 后重启可开启。设置 `MEMORY_RECOVERY_ENABLED=false` 可关闭整个回忆分支。

例如问「那部电影选的什么档期？」时，正文可直接答「选的是春节档。」下方会提示「想看看当时的原话吗？」并标明会议和发言。点击「查看原文」可以核对原话和上下文。明确要求原话时保留逐字摘录。对于只有一处已核实引文的回答，如果初次短答未通过检查，系统会把问题和该引文交给当前模型，最多再写一次。重写仍未通过或涉及多处引文时保留已核验的原话。无效引文和混用不同会议的结论不能直接作答。规则校验存在误判，详见[回答质量对照](grounded-answer-evaluation.md)。

当多场会议都有同一条明确线索、模型的引文未能核验时，系统可从原始发言中重新选取不同的短句请用户确认。只问「我最近开了什么会」时，演示库无法从转录推断用户的实际参会时间，会先询问话题或发言人。带具体主题的查询仍走检索。

## 上下文是怎么处理的

服务端是模型上下文的权威来源。请求中的 `history` 只用于并行请求、连接中断或旧版本异步落库遗留场景下的客户端尾部对账。

一次请求会按以下顺序处理：

1. 根据 `conversation_id` 读取结构化滚动摘要、摘要 revision/token 指标和游标之后的原始消息。
2. 使用最长重叠匹配，把客户端尾部中尚未持久化的消息补到服务端历史，避免重复。
3. 使用 `turn_id`（旧记录回退到相邻角色）把历史组成完整 user+assistant turn；模型输入拆成“结构化摘要 + 待压缩完整轮次 + 最近 Sliding Window”三段，任何一段都不暴露半轮对话。
4. 路由阶段先扣除路由输出预留和安全余量，再从最新完整 turn 向前选择历史。
5. 生成阶段统一计算 system prompt、当前问题、结构化摘要、近期 turn、检索文档、输出预留和安全余量。
6. 优先保留最新完整 turn 和排名靠前的文档；最新一轮过长时同时截断 user/assistant 内容，最后一个文档块也可确定性截断。
7. 当前问题本身都无法装入窗口时，同步接口返回 413，SSE 返回 `phase=context` 的 error 后结束。
8. 可压缩旧 turn 达到 4 轮或 2048 tokens 时，SQLite outbox 唤醒单并发 Worker，把它们合并为包含 overview/goals/constraints/decisions/entities/open questions 的严格 JSON；解析或预算校验失败时不推进游标，并按租约与指数退避重试。完整原文始终保留在 SQLite 中。

SSE `memory` 状态里的 `recent turns` 和 `pending turns` 是经过本次 token 预算后实际纳入 Prompt 的完整轮次数，不是数据库总轮数，也不表示摘要 Worker 已经开始执行。`has_summary=true` 或界面出现 `rolling summary restored` 才表示本次 Prompt 恢复了滚动摘要；`summary_revision>0` 只表示该会话已经成功生成过摘要版本。

核心预算关系：

```text
可用输入 tokens
= LLM_CONTEXT_WINDOW
- LLM_RESERVED_OUTPUT_TOKENS
- CONTEXT_SAFETY_MARGIN_TOKENS
```

默认 `CONTEXT_TOKENIZER_ENCODING=offline_multilingual` 不依赖网络，并对中文做保守计数。它的目标是避免溢出，不是精确复刻 Qwen、DeepSeek 等模型的 tokenizer。

## 文档增量更新为什么不会先删坏数据

每个逻辑文档都有稳定 `document_id`。版本由以下信息共同决定：

```text
version_id = hash(document_id + content_md5 + pipeline_fingerprint)
```

`pipeline_fingerprint` 包含 collection、embedding endpoint/model/revision、chunk size、overlap、splitter 版本和索引 schema；Hybrid schema 还包含 BM25 model/tokenizer/language 与向量名。因此内容没变但切分、embedding 或 lexical 索引语义变了，也会触发重建。

替换流程是：

```text
加载/切分/embedding
        ↓
同步写入新 version points
        ↓
SQLite 原子激活新 version
并持久化旧 version 清理任务
        ↓
幂等删除旧 version points
并完成清理任务
        ↓
上传替换时删除旧 UUID 文件
```

在加载、embedding 或新版本 upsert 失败时，旧版本不会先被删除；SQLite 激活事务失败时，已写入的新版本会按精确的 `document_id + version_id` 回滚。激活成功但旧版清理失败时，新版保持可用，SQLite 的 durable cleanup queue 保留任务，后续摄取会幂等重试；响应用 `cleanup_pending` 明确这一状态。现有 collection 的向量维度也会在 upsert 前校验，避免切换 embedding 后写入一半才失败。

目录摄取还会把“本次扫描中已经消失、且注册路径确实位于该扫描根目录内”的文档从 Qdrant 和注册表中清理，防止越界误删。

## 检索评估

CLI 复用生产 retriever，可选 query processor 和 reranker：

```bash
conda activate localrag
python evaluation/run_retrieval_eval.py \
  --dataset data/processed/vcsum/v1/references/retrieval_dev.jsonl --output-dir data/processed/vcsum/results \
  --top-k 5 \
  --retrieval-mode dense \
  --experiment-name vector-baseline

python evaluation/run_retrieval_eval.py \
  --dataset data/processed/vcsum/v1/references/retrieval_dev.jsonl --output-dir data/processed/vcsum/results \
  --top-k 5 \
  --retrieval-mode hybrid \
  --hybrid-fusion rrf \
  --hybrid-prefetch-top-n 40 \
  --use-query-processor \
  --use-reranker \
  --reranker-type cross_encoder \
  --rerank-top-n 20 \
  --experiment-name qp-hybrid-rrf-cross-encoder
```

当前指标语义为 `evidence-label-v2`：

- Recall 的分母是完整 golden evidence 集合，未命中的标注不会从分母消失。
- Precision 按 top-k 检索槽位计算，同一 evidence 的重复 chunk 不会重复加分。
- MRR 保留首个相关证据的真实检索 rank。
- NDCG 保留噪声与重复结果占据的原始 rank，并支持分级相关性。
- context quality 继续在 chunk 层统计无关率、重复率和综合冗余。

CLI 与 Notebook 报告都记录 dataset SHA-256、Git SHA/dirty 状态、检索配置快照和 settings/pipeline fingerprint。旧报告如果没有 `metric_semantics_version: evidence-label-v2`，不能与新结果直接比较；Notebook 第 16 节会跳过旧语义，并拒绝混合 dataset、demo/live 模式、top-k 或 pipeline fingerprint 不一致的实验。

```bash
jupyter notebook evaluation/retrieval_eval_pipeline.ipynb
```

Notebook 支持离线 demo、真实检索和多实验图表对比。LIVE 模式会真实执行所选 Rerank 并记录 attempted/applied/fallback；DEMO 模式明确禁用 Rerank，使用稳定 SHA-256 随机种子，只用于图表演示。主指标始终只评估前 `TOP_K`，额外候选仅供 Top-K 敏感度分析。检索评估只衡量“取回了什么”，不等同于最终回答忠实度、完整性或用户体验评估。

首次使用 Notebook 时安装可视化依赖；它们与后端运行依赖分开，避免生产镜像携带 Jupyter：

```bash
pip install -r requirements-eval.txt
```

## 验证

```bash
conda activate localrag
python -m compileall app evaluation
python -m unittest discover tests/

cd frontend
npm ci
npm test
npm run lint
npm run build

cd ..
docker compose config --quiet
git diff --check
```

V2.0.0 在 2026-12-13 通过 574 项后端离线测试和 81 项前端测试。覆盖文档摄取与版本、混合检索、会话记忆、主动澄清、连续追问和逐项填表。可查看[文档任务验证记录](../logs/DevLog-2026-12-12-文档任务与逐项填表.md)了解测试场景、原文核对和隐私边界。

这些测试大量 mock 了 Qdrant、LLM、embedding 和文件边界，因此通过不代表真实模型链路、Docker 网络、完整浏览器交互或负载性能已经被证明。另在独立测试集合用浏览器验证了混合批次导入、重名、部分失败、搜索和批量删除。Dense + BM25 还额外使用 Qdrant 1.18.2 的隔离临时 collection 验证了同 point 写入与 RRF 查询，但仍不等价于带真实 embedding/LLM 的全链路 E2E。

## 项目结构

```text
app/
├── api/                 HTTP/SSE 路由
├── core/                类型化配置、有界后台执行器、推理优先级协调
├── llm/                 OpenAI-compatible ChatOpenAI 工厂
├── rag/
│   ├── ingestion/       注册表、版本化摄取、Qdrant bulk writer
│   ├── bm25.py           摄取/查询共享的 Qdrant BM25 配置
│   ├── context_manager.py
│   ├── conversation_store.py
│   ├── memory_worker.py
│   ├── query_processor.py
│   ├── retriever.py
│   ├── reranker.py
│   ├── chain.py
│   └── query_logger.py
├── schemas/             Pydantic 请求/响应模型
├── services/            文档、摄取、RAG 业务编排
└── utils/               上传文件安全处理

evaluation/              golden dataset、指标、CLI、Notebook
frontend/                React/Vite 单页应用与 Nginx 镜像
tests/                   574 项离线 unittest
docs/                    架构与 API 说明
logs/                    DevLog、项目进度、查询轨迹
ingest.py                目录摄取 CLI
docker-compose.yml       Qdrant；full profile 含前后端
```

## 已知限制与下一步

- 单机、单用户模型：没有账户体系、租户隔离、RBAC、限流或配额。
- SQLite 适合当前规模，但不适合多实例并发写；横向扩展需迁移会话/注册表并引入共享任务队列。
- 文档列表通过 Qdrant scroll 聚合，大规模知识库应使用独立 catalog 与分页。
- 没有 OCR、多模态解析、结构化表格恢复和跨文档语义去重。
- BM25 + dense 双路召回已经实现但默认不自动迁移旧 collection；启用前必须在新 Hybrid collection 全量重建并运行同语义评估。旧 `RERANKER_TYPE=hybrid` 仍只是后置关键词覆盖精排。
- 会话摘要已有结构 schema、revision 和 token 指标，但仍依赖 LLM，尚无事实保留率评估；也还没有跨会话用户画像或旧历史语义检索。
- 会话消息和 query trace 尚未持久化每次回答实际使用的 provider/model 快照，历史回答无法按 DeepSeek、Hermes、Qwen 或具体模型 revision 精确归因。
- Memory Worker 只在无活跃查询时启动新摘要任务，但同步模型调用开始后无法抢占；单机部署可避免同时启动多个摘要，横向扩展仍需共享队列和分布式租约。
- JSONL 和阶段耗时提供调试线索，但还没有 Prometheus/OpenTelemetry、告警和 trace 后端。
- 中文回忆已有本机六策略实测。仍需跨域独立样本、人工语义复核、真实依赖持续集成、并发和背压压测。
- 前端已拆分会话、输入、回答和文档组件。浏览器端到端测试尚需纳入 CI。

版本演进可查阅[项目说明与进度](../logs/项目说明与进度.md)和[每次开发记录](../logs/)。
