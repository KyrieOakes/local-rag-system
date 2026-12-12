# Local RAG System

一个面向个人知识库的 local-first RAG 全栈项目：文档经过解析、分块并写入 Qdrant 的 dense/BM25 索引，查询经过路由、改写、可配置 dense/BM25/RRF 融合检索、可选精排和统一上下文预算后，由本地或云端 OpenAI-compatible 模型生成带来源的回答。

这个仓库不只包含演示页面，还包含版本化增量摄取、服务端长期记忆、SSE 流式协议、离线检索评估、自动化测试、CI 和容器部署配置。默认配置适合单机、单用户和可信局域网；它不是开箱即用的多租户 SaaS。

## V2 体验

**同事只记得做过一个银行接口项目。** 两份记录都对得上，他还能认出「收银台晚高峰」这个场景。先用有出处的线索让他认出项目，再核对决策、分歧和待办，带走一份会上能用的简报。

[两分钟演示和流程图](docs/product-v2.md) · [工作台](http://127.0.0.1:5174/#/workspace) · [评估](http://127.0.0.1:5174/#/evaluation) · [复跑方法](evaluation/README.md#工作台-v2-场景验收)

双击 [启动RAG工作台.command](启动RAG工作台.command)，或在 `localrag` 环境运行 `python -m scripts.run_memory_demo --workspace`。首次使用时将 [3 个虚构项目](examples/workspace) 写入 `workspace_zh_v2`，每次启动增量核对。前端 5174、API 8002 和独立会话库可与原会议库同时使用。会议库仍用 [启动RAG.command](启动RAG.command)。

1. **先找回。** 试问「我记得有个银行接口项目，最后采用了什么方案来着？」。多个候选都有其他可辨认线索时，点「记不清了，换个线索」。顺序保持不变，最多澄清两轮。
2. **再核对。** 问「青禾收银的上线日期后来改到什么时候了？」再追问「那验收负责人呢？」。看清一次明确的延期和两份尚未说清是否交接的记录。回答下方可以打开来源全文、项目时间线或简报。Markdown 支持排版和源码，PDF 可切到文字版划选，扫描件暂不做 OCR。
3. **从资料开始。** 侧边栏「工作台」可以搜主题、文件和关键词，也可组合散落的资料。时间线按原文的记录日排列，未标日期单列。可以暂用一条记录并撤销。个人偏好仅在当前浏览器生效，不改原件。
4. **带走结果。** 从时间线点「准备简报」，或在输入框写「帮我准备青禾收银的项目交接」再点建议。会前简报、交接和七天周报都能编辑、勾选、回看出处和导出 Markdown。草稿只在当前页面保留，刷新前请先导出。

生成模型跟随 `.env` 的 `LLM_PROVIDER`。选择 `cloud` 时，主动聊天可将问题、相关对话和检索上下文发送给配置的模型。阅读和简报另需同意。关闭「用 AI 整理」可用本机原文生成简报。首页推荐在云端模式只提取本地文字。云端自动摘要默认关闭，需要时设置 `CLOUD_MEMORY_WORKER_ENABLED=true` 并开启摘要服务。

工作台「评估 → V2 验收」可查看 22 个场景。模糊找回环节把首位候选和按线索点选的结果并排展示，历史会议研究单列。

## 当前能力

| 方向 | 已实现 | 关键边界 |
|---|---|---|
| 文档摄取 | PDF、TXT、MD、Markdown、DOCX；文件夹递归拖拽/选择；不支持格式逐项忽略；有界并发 embedding | 暂无 OCR、表格结构恢复和图片理解 |
| 增量更新 | 稳定 `document_id`、内容 MD5、管线指纹、版本化 point ID、新版本先写、原子激活、持久化队列清旧 | Qdrant 与 SQLite 之间是补偿式一致性，不是分布式事务 |
| 文档管理 | 按目录筛选、按版本批量删除、重名保护、旧 `source` 兼容 | 列表需要 scroll 全部 metadata，超大库应改为独立目录表 |
| 查询路由 | Layer 0 正则快速回复；Layer 1 LLM 结构化路由、意图识别和查询改写 | 路由仍受模型质量影响，异常时 fail-open 到 RAG |
| 检索与精排 | 兼容旧 dense collection；可选 BM25、dense+BM25 RRF/DBSF 融合与 Cross-Encoder | Hybrid 默认关闭，需新 collection 重建并用评估证明收益 |
| 对话上下文 | SQLite 原文、完整 turn 双上限 Sliding Window、待压缩缓冲、结构化滚动摘要、客户端尾部对账、统一 token 预算 | 离线 tokenizer 是保守估算；尚无跨会话用户画像 |
| 流式输出 | SSE 真实阶段 start/complete/warning、耗时、候选数、上下文 token、token/sources/error/done；前端实时流水线 | SSE 开始后不能再修改 HTTP 状态码 |
| 前端呈现 | 中文问答、会话搜索、候选澄清、原文高亮、评估与逐题复盘、批量导入、重名预览、批量删除、浅色和深色外观 | 支持标题和末轮出处搜索，暂未检索完整会话正文 |
| 可靠性 | 会话与 memory job 同事务、单 Worker/租约/退避重试、用户推理优先、WAL/busy timeout、turn 幂等 | 查询轨迹仍是 best-effort；任务队列只适合当前单机进程 |
| 安全 | 安全配置默认值、请求长度限制、上传大小/内容校验、提示词注入边界、可选 API Key | API Key 只适合简单边界保护，不替代用户体系、JWT、RBAC 或限流 |
| 质量保障 | 463 项 Python 测试、73 项前端测试、lint/build、GitHub Actions、评估 provenance | 独立场景验收需要真实服务，浏览器和负载测试未纳入 CI |

## 架构

```mermaid
flowchart LR
    UI["React 19 + Vite"] --> API["FastAPI"]
    API --> DOC["文档服务"]
    API --> RAG["RAG 编排服务"]
    API --> CONV["会话服务"]

    DOC --> INGEST["版本化摄取管线"]
    INGEST --> LOAD["Loader + Splitter"]
    LOAD --> EMBED["OpenAI-compatible Embedding"]
    EMBED --> QD["Qdrant"]
    INGEST --> REG["SQLite 文档注册表"]

    RAG --> MEM["上下文管理器"]
    MEM --> CONVDB["SQLite 会话库"]
    CONVDB --> MW["Memory Worker"]
    MW --> MEM
    RAG --> ROUTE["两层路由 + 查询改写"]
    ROUTE --> RETRIEVE["Dense / BM25 / RRF 融合召回"]
    RETRIEVE --> QD
    RETRIEVE --> RERANK["可选 Rerank"]
    RERANK --> GENERATE["Prompt + LLM"]
    GENERATE --> API

    RAG --> BG["有界后台执行器"]
    BG --> TRACE["JSONL 查询轨迹"]
```

系统有三条核心链路：

1. 摄取链路：扫描或上传 → 内容校验 → 加载 → 分块 → 批量 embedding → 新版本写入 Qdrant → SQLite 原子激活新版本并登记清理任务 → 幂等清理旧版本。
2. 查询链路：恢复会话 → 预算路由上下文 → 路由/改写 → dense/BM25/融合召回 → 可选精排 → 预算生成上下文 → LLM 生成 → 返回来源。
3. 完成后链路：完整回答生成后先把 exchange 与 memory job 在同一 SQLite 事务中落库，再向客户端报告最终成功；单独的 Memory Worker 在用户请求空闲时压缩旧记忆，查询轨迹仍通过有界线程池异步写入。失败或取消的流不会保存半截回答。

更详细的模块与时序说明见 [架构文档](docs/architecture.md)，HTTP 契约见 [API 设计](docs/api_design.md)。

## 模糊记忆找回

例如“我记得之前聊过流浪地球，选的什么档期来着？”路由识别为 memory_recovery 时，在同一次模型调用中提取问题目标、确定和不确定的线索以及排除项。所有短语都要回到当前用户输入中核验。无法解析时沿用原问题检索。

后端保留至少 20 个召回名额，精排后按会议、项目或独立文档聚合。每组至少有一条支持线索的证据，最多保留三条不同发言或片段，按排名加权并返回前三组。候选原文通过可选的 recovery 对象或 SSE 事件提供，sources 仍按生成上下文单独返回。开启主动澄清后，模型在一次证据判断中写出简短结论并为每条结论摘录原文。不同项目都符合线索时，系统先请用户确认。用户可点选、按序号选择、补充线索或结束。每次任务最多追问两次、自动补检一次。选择后在指定组中重新检索，点击「查看原文」可核对高亮原句。常规启动默认关闭主动澄清，设置 `ADAPTIVE_CLARIFICATION_ENABLED=true` 后重启可开启。设置 `MEMORY_RECOVERY_ENABLED=false` 可关闭整个回忆分支。

例如问「那部电影选的什么档期？」时，正文可直接答「选的是春节档。」下方会提示「想看看当时的原话吗？」并标明会议和发言。点击「查看原文」可以核对原话和上下文。明确要求原话时保留逐字摘录。对于只有一处已核实引文的回答，如果初次短答未通过检查，系统会把问题和该引文交给当前模型，最多再写一次。重写仍未通过或涉及多处引文时保留已核验的原话。无效引文和混用不同会议的结论不能直接作答。规则校验存在误判，详见[回答质量对照](docs/grounded-answer-evaluation.md)。

当多场会议都有同一条明确线索、模型的引文未能核验时，系统可从原始发言中重新选取不同的短句请用户确认。只问「我最近开了什么会」时，演示库无法从转录推断用户的实际参会时间，会先询问话题或发言人。带具体主题的查询仍走检索。

### 界面操作

- 输入记得的线索，或点示例填入问题。Enter 发送，Shift + Enter 换行。默认智能检索，可改为始终检索，也可在单个问题前加 `@rag`。
- 在侧栏「我的文档」点击文件名或「阅读」查看完整原文，支持下载原件。Markdown 可切换排版和源码，会议转录可跳转到指定发言。PDF 可切换原版和文字版。Word 文档展示提取文字，TXT 保留换行。
- 选择候选前可展开依据核对原句。继续补充线索或点选候选后，系统按当前会话缩小检索范围。
- ⌘K 搜索对话，⌘⇧O 新建对话。Windows 和 Linux 用 Ctrl 代替 ⌘。输入「银行 财务」可组合查标题和最近一轮引用的项目或会议，方向键选结果，回车打开。搜「待选择」可以接着认上次的线索。
- 侧栏底部显示回答模型。收起侧栏或使用手机时，模型名移到顶部。点击模型名可检查服务并选择外观。
- 后端 `GET /rag/model` 返回当前配置。双击启动也会读取 .env 中的 LLM_PROVIDER。local 显示本地模型，cloud 显示「云端-」加 CLOUD_LLM_MODEL 原名。切换后请重启已在运行的后端。

### macOS 双击启动

在 Finder 双击项目根目录的 [启动RAG.command](启动RAG.command)。启动器会激活 `localrag` 环境，启动 22 场中文会议模式，并在前后端可访问后打开浏览器。保留启动窗口，按 Ctrl+C 可结束本次启动的前后端。再次双击会打开已经运行的页面，不会切换现有服务的数据集。

本机端口离线时会尝试唤起已安装的 LM Studio 和 Docker Desktop，以及已有的 Qdrant 容器。只有 local 模式会尝试唤起 Splash。会议版需要已有索引。独立工作台会在首次启动时为示例文件建立单独的索引。

从项目目录运行 `./启动RAG.command --check` 可只检查依赖。停止原服务后运行 `./启动RAG.command --projects` 可改用含模拟项目的开发集合。

### 本机演示

在已有嵌入服务、Qdrant、前端依赖和索引的机器上，从项目根目录运行。生成模型可选本地 Splash 或云端 DeepSeek。

```bash
conda activate localrag
python -m scripts.run_memory_demo --projects
```

打开 [本机页面](http://127.0.0.1:5173)，点击“银行接口”再发送。确认“支付超时”后，点击「查看原文」核对原句。也可回复“好像提到支付超时”，观察系统是否先确认再回答。试试“我记得对账缓慢的项目，签约的合同编号是多少来着？”以验证无依据时停止。

- `--projects` 使用独立的开发集合 `memory_eval_zh_dev_v1`，包含模拟项目与部分会议。请保留该集合的评估快照，上传和删除会改变索引。
- 去掉 `--projects` 使用 22 场真实中文会议的 `memory_zh_v1`。可以问“我记得有场讨论人工智能的会议，具体讨论的是哪个行业的应用来着？”真实模型有时会直接回答或无法判断。
- 启动命令会打开本地 API 8001 和 Vite 5173，按 Ctrl+C 一起退出。两种模式分别使用独立会话库，沿用本机环境中的模型连接，进程内启用澄清和混合检索。普通启动的证据决策预算是 768，演示脚本使用 1536，可在命令前设 `EVIDENCE_OUTPUT_TOKENS`。该参数也会从上下文中预留相同空间。

### 评估与逐题复盘

打开侧边栏「评估」或访问[本机评估页](http://127.0.0.1:5173/#/evaluation)。它展示已完成的离线实测，切换聊天模型或上传文件不会重算报告。点左上角隐藏侧栏，屏幕共享时可以收起对话标题。

2026-12-12 的 `recall_20261212` 批次使用本机模型和两套独立集合，每道题运行 A 到 E+ 六种策略，按 `answer-v2` 计分。默认展示 24 道保留题。可答题中，C 通过 13/20，D 开启追问后通过 19/20。新增的 6 题全部是有脚本反馈的模拟歧义题。E+ 通过 19/20，另有 4/4 正确拒答。真实会议可答题通过 5/6，不能将总体结果外推到真实用户。

点「复盘 6 道变化题」比较追问前后，再点「E+ 未通过」查看引文冲突。「评测方法」说明分母、原文位置、延迟和运行配置。公开仓库只保存汇总，逐题复盘需要[本地导出](evaluation/README.md#评估页导出)和[只读接口](docs/api_design.md#评估记录)。[首轮报告](docs/memory-recovery-evaluation.md)和[早期正文对照](docs/grounded-answer-evaluation.md)仅用于追溯历史。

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

### 批量上传、重名和删除

点「上传文档」可以多选文件、反复添加文件夹，也可以直接把多个文件和文件夹一起拖到聊天页。先看清单再上传，支持 PDF、DOCX、Markdown 和 UTF-8 文本。浏览器能提供的目录层级从选中的文件夹开始，独立选择的文件只有文件名。

| 遇到的情况 | 界面如何处理 |
| --- | --- |
| `甲/复盘/纪要.md` 和 `乙/复盘/纪要.md` | 保留两个完整路径，分别阅读和检索 |
| 两个文件夹同名，内部相对路径也完全相同 | 默认在文件扩展名前加 ` (2)` 等编号，保留两份。可预览或跳过 |
| 与已有上传文档路径相同 | 可另存、跳过或明确替换。与对应原件的内容和索引配置相同会复用 |
| 同一批的第二份同名文件，或撞上目录扫描的文件 | 只允许另存或跳过 |
| 某个文件损坏或连接中断 | 显示分项结果，重试时只带回未完成项，重新核对版本 |

浏览器按每 20 份一组发送，一个操作共享同一个批次编号。服务端验证 NFC 相对路径、大小和文件内容，文件实际使用随机 UUID 存储。重名保护在摄取锁内执行。原先的加载、分块、向量化、激活与清理流程仍然适用。

在「我的文档」进入「批量选择」。可以按文件夹选、逐个选或全选当前搜索结果，修改搜索会清空选择。确认框列出完整路径。每次最多提交 100 个编号和版本，更新过的文件会保留。已上传的知识库副本和索引会删除，扫描目录只移除索引。用户自己电脑上用于选择上传的原件不受影响。

### 刚才上传了什么

假设刚刚一起传了几篇开发日志，可以按下面的顺序试用。

| 你问 | 系统怎么做 |
|---|---|
| 最近这几篇开发日志都写了什么？ | 新建对话也能按上传记录找出开发日志，逐篇概括，同批其他资料不参与。 |
| 记得有篇讲上传的开发日志，写了什么来着？ | 多篇标题符合时，先给你选。可以选一篇、一起看，或继续补线索。 |
| 那篇关于项目的呢？ | 沿用刚核对的范围。说“好像是查历史的”会要求再确认，直接选标题即可解读。 |
| 我刚才传了什么？ | 本机按上传顺序列出文件名，支持打开原件、总结一份或整批。仅列清单不调用模型。 |
| 我刚才上传了什么？帮我总结一下。 | 逐份核对当前版本，显示已处理的份数。每个要点旁的「原文」直接打开对应段落，文件清单可展开。 |
| 就这几个呢？ | 已经总结过就只核对本批数量。文档里提到的测试文件数不计入你的上传记录。 |
| 所以我主要提升了什么？ | 沿用同一批或明确选过的范围。多份材料里既有功能也有实验时，尝试把验证和取舍分开。 |
| 那个并发选了几？为什么？ | 按标题或已核实的线索找文件，再读这版原文。也可直接问「第 2 份里，版本变了怎么办」。 |
| 最值得讲哪一点？用一句话讲呢？ | 可以分两轮问。第二轮只缩写刚选中的例子，引用仍可打开。 |

- 清单先列前 12 份。解读整批时每轮最多 24 份，继续说「继续」读取余下文件，也可以「总结第 2 到 5 份」。编号对应原始上传位置，失败的文件不占用其他文件的编号。长文会标注节选。
- 文件被删除、替换或无法核验时会提示。不会用更早的版本代答。会话恢复后可以接着追问，如需重新选择整批，请明确说「总结这批上传的全部文件」。换话题可说「换个话题」或新建对话。
- 发送前查看输入框的云端提示。需要云端解读时会使用问题、相关文件名、原文片段及核过的要点。云端配置下明确说「只在本地」可查看本机摘录。上传、恢复会话、核对数量本身都不会自动请求生成摘要。
- 每个知识库保留最近 32 批记录，适合单人部署。同一知识库的不同窗口共享最近上传记录。首次升级可以从登记时间恢复最后一秒的手动上传，若同时有多份会说明不确定性。

#### 为什么有时先追问

先判断你要找哪一组资料，再检查它能支持什么结论。新对话不需要先问“我上传了什么”。“最近”按当前知识库的上传批次理解，无法据此推断写作日期。最新一批没有对应类型时，系统可以提示更早的一批，需要确认后才读取。指定“刚才上传”或手动选定批次时，不会另换一批。

找一篇却有多篇符合、记得的数量与记录不符，或者提供的线索还不能确定对象时，页面先展示可选标题。回复“第二个”按当前卡片编号选择。卡片第二项如果是原来的第三份文件，引用仍指向上传编号 3。点击“这几份都看”只会覆盖卡片中的候选。“不是导入那个”会先排除那一项。“第二个，具体怎么做的”会在第二项里查这个问题。单次最多确认两轮。可以随时结束，或者说“换个话题”。

使用快速启动器开启模糊回忆后，项目和会议也会先检查多个来源是否同样符合线索。例如问“之前银行接口项目最后怎么解决的”，两个项目都符合时先区分支付和对账。如果已经明确说了支付超时，就按该线索查证。展开回答旁的进度可查看候选数和判断依据。候选排名用来排序，不代表答对的概率。

参见[资料范围识别与主动澄清](logs/DevLog-2026-12-12-资料范围识别与主动澄清.md)。

参见[原文核验与连续追问的实测记录](logs/DevLog-2026-12-12-整批解读与连续追问.md)。

### Embedding 并发与 LM Studio

上传摄取不再串行执行每个 embedding HTTP batch。默认配置为：

```dotenv
EMBEDDING_BATCH_SIZE=32
EMBEDDING_MAX_CONCURRENCY=2
UPLOAD_INGESTION_CONCURRENCY=2
```

`EMBEDDING_BATCH_SIZE` 是每个请求携带的 chunk 数；`EMBEDDING_MAX_CONCURRENCY` 是整个后端进程同时访问 embedding endpoint 的硬上限；`UPLOAD_INGESTION_CONCURRENCY` 是一个 multipart 批次内同时加载、切分和写入的文档上限。多个请求完成顺序可以不同，但代码按原 batch/chunk 索引归并，Qdrant point 顺序和文档版本语义不变。

作为起点可以用默认的 2。一次本机 Qwen3-Embedding-4B 对照测试中，固定文件并发为 4 时，向量并发 3 和 4 处理同组长短文件的中位耗时分别为 8.638 秒和 8.602 秒。差距很小，3 的最慢请求耗时更短，因此这台机器把两个并发上限都设为 3。客户端并发不等于模型内部的并行度。

复现命令为 `python -m scripts.benchmark_upload_embeddings`。只调用本机向量接口，使用虚构中文数据，不修改索引。参见[实验方法与结果](logs/DevLog-2026-12-12-多文件向量并发实测.md)和[逐轮记录](docs/benchmarks/embedding-2026-12-12.csv)。

## 快速开始

### 环境要求

- Python 3.11
- Conda 环境 `localrag`（仓库开发约定）
- Node.js 22
- Docker / Docker Compose
- 一个提供 OpenAI-compatible API 的 LLM 服务和 embedding 服务，例如 LM Studio 或 Ollama；也可把 LLM 切换到云端

### 云端生成与本地检索

工作台快照使用 DeepSeek。已有云端配置时，只需在项目根目录的 `.env` 设置 `LLM_PROVIDER=cloud`，保留本机向量配置和 Qdrant，重启正在运行的后端。单独换聊天模型无需重建索引。首次配置需在本机的 `.env` 或进程环境单独提供 `CLOUD_LLM_API_KEY`，密钥不能放进前端或版本库。

```dotenv
LLM_PROVIDER=cloud
CLOUD_LLM_BASE_URL=https://api.deepseek.com
CLOUD_LLM_MODEL=deepseek-v4-flash
CLOUD_MEMORY_WORKER_ENABLED=false
```

使用 `./启动RAG工作台.command --check` 检查服务连通性，再用虚构项目提问验证生成。普通对话可能将问题、相关历史及检索片段发送到云端。原文阅读和关闭 AI 的简报可以在本机完成。

### 本机使用 Splash 与 VCSum

选择本地聊天时，生成与向量化可以分开运行。Splash 在 8000 提供 OpenAI 兼容接口，模型 ID 为 `local/UD-Q4_K_M`。LM Studio 在 1234 提供 `text-embedding-qwen3-embedding-4b`。在项目根目录的 .env 设置下列本机选项，保留原有 DeepSeek 云端配置。开发用的 frontend/.env 也要设置相同的 VITE_API_BASE_URL。

```dotenv
LLM_PROVIDER=local
LLM_BASE_URL=http://127.0.0.1:8000/v1
LLM_MODEL=local/UD-Q4_K_M
EMBEDDING_BASE_URL=http://127.0.0.1:1234/v1
EMBEDDING_MODEL=text-embedding-qwen3-embedding-4b
QDRANT_URL=http://127.0.0.1:6333
QDRANT_COLLECTION=memory_zh_v1
RETRIEVAL_INDEX_SCHEMA=hybrid
RETRIEVAL_MODE=hybrid
RAG_API_PORT=8001
VITE_API_BASE_URL=http://127.0.0.1:8001
```

先启动模型服务和 Docker Desktop，再执行以下命令。独立终端中进入 frontend，运行 npm run dev。RAG_API_PORT 控制 Compose 的宿主机映射，直接运行 Uvicorn 要显式指定端口。此处建议在宿主机启动后端，容器内的 127.0.0.1 无法直接访问宿主机服务。

```bash
conda activate localrag
docker compose up -d qdrant
uvicorn app.main:app --host 127.0.0.1 --port 8001
# 另一个终端检查 curl http://127.0.0.1:8001/health/ready
```

按 [中文语料准备和复测说明](evaluation/README.md#vcsum) 初始化新集合。切回原混合库时还原 QDRANT_COLLECTION，保留其原始向量配置。以下 8000 端口的通用示例适用于没有运行 Splash 的环境。已有配置时不要用模板覆盖。

### 1. 配置

```bash
conda activate localrag
pip install -r requirements.txt
cp .env.example .env

cd frontend
npm ci
cp .env.example .env
cd ..
```

至少确认这些值与实际加载的模型一致：

```dotenv
LLM_PROVIDER=local
LLM_BASE_URL=http://127.0.0.1:1234/v1
LLM_MODEL=qwen3-8b-mlx

EMBEDDING_BASE_URL=http://127.0.0.1:1234/v1
EMBEDDING_MODEL=text-embedding-qwen3-embedding-4b
EMBEDDING_REVISION=
EMBEDDING_BATCH_SIZE=32
EMBEDDING_MAX_CONCURRENCY=2
UPLOAD_INGESTION_CONCURRENCY=2

QDRANT_URL=http://127.0.0.1:6333
QDRANT_COLLECTION=local_rag_docs
RETRIEVAL_INDEX_SCHEMA=dense
RETRIEVAL_MODE=dense
```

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

### 2. 启动依赖与应用

```bash
# Qdrant & 后端
docker compose up -d
conda activate localrag
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

# 前端（另一个终端）
cd frontend
npm run dev
```

打开 `http://127.0.0.1:5173`。

检查：

```bash
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/health/ready
```

`/health` 只表示进程存活；`/health/ready` 会检查 Qdrant、LLM endpoint 和 embedding endpoint，任何依赖不可达时返回 503。

### 3. 摄取文档

Web UI 支持上传。复现实验时保持 memory_zh_v1 只含开发集原文，另选集合接收日常资料。批量更新前先确认完整语料已经发布。

```bash
conda activate localrag
python -m scripts.verify_vcsum
python ingest.py --input_dir data/processed/vcsum/v1/corpus --collection_name memory_zh_v1 --batch_size 32
```

内容与管线指纹都未变化的文档会跳过。被删除的文件会在同一集合和扫描根目录内同步清理。向量维度改变或单个集合意外清空后，优先用新集合名完整重建，再切换查询配置。所有集合共用 data/ingestion_state.db，删除它会影响其他库的版本校验。

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/` | 服务信息 |
| `GET` | `/health` | liveness |
| `GET` | `/health/ready` | Qdrant、LLM、embedding readiness |
| `POST` | `/documents/upload` | 单文件上传；默认上限 25 MiB |
| `POST` | `/documents/upload-batch` | 按逻辑路径和预期版本导入，按输入顺序逐个返回结果 |
| `POST` | `/documents/delete-batch` | 按文档编号和版本批量删除，逐项返回状态 |
| `GET` | `/documents` | 列出索引中的逻辑文档及 `document_id` |
| `GET` | `/documents/{document_id}/content` | 读取当前原件，PDF 或 DOCX 可用 `?as_text=true` 读取文字 |
| `DELETE` | `/documents/{identifier}` | 优先按 `document_id` 删除；旧 source 仅在无歧义时兼容 |
| `POST` | `/rag/query` | 完整 JSON 问答 |
| `POST` | `/rag/query/stream` | SSE 流式问答 |
| `GET` | `/conversations` | 会话列表 |
| `GET` | `/conversations/{id}` | 会话详情 |
| `DELETE` | `/conversations/{id}` | 删除会话 |

### 查询请求

```json
{
  "question": "这个项目如何处理超长上下文？",
  "conversation_id": "conversation-1",
  "history": [],
  "force_rag": false
}
```

- `question`：1–20000 字符。
- `conversation_id`：1–64 位字母、数字、下划线或连字符；为空时创建新会话。
- `history`：最多 100 条，只允许 `user` / `assistant`；用于服务端落库竞态对账。
- `force_rag`：强制走知识库检索；前端的 `@rag` 前缀会设置它。

成功响应：

```json
{
  "question": "这个项目如何处理超长上下文？",
  "answer": "服务端会先统一计算输入预算……",
  "sources": [
    {
      "content": "...",
      "source": "architecture.md",
      "file_name": "architecture.md",
      "file_path": "docs/architecture.md",
      "chunk_index": 2,
      "page": null,
      "score": 0.82
    }
  ],
  "conversation_id": "conversation-1",
  "routing": "rag",
  "conversation_persisted": true
}
```

常规 `routing` 为 `greeting`、`direct` 或 `rag`。查上传记录、核对数量、总结和文件内问答分别返回 `uploads`、`upload_count`、`upload_summary` 和 `upload_question`。两种请求共用可选的 `upload_batch_id` 和 `allow_remote_upload`。上传问答按编号读取已登记的版本，详见 [API 说明](docs/api_design.md)。

`sources[].score` 是当前策略的排序分数。不同策略的分数量纲可能不同。回答下方的「查看原文」会显示返回的原文片段，可在多处引用之间切换。多条结论旁的「原文」可直达对应片段。引文与片段逐字匹配时才会高亮。

### SSE 事件

正常路径：

```text
status(memory running/completed)
→ status(routing running/completed) → routing
→ status(retrieval running/completed)
→ [status(rerank running/completed|skipped)]
→ status(context running/completed)
→ status(generation running) → token*
→ status(generation completed)
→ status(finalizing running) → sources
→ status(finalizing completed|warning) → done
```

各阶段由后端推送，包含耗时、改写问题、候选数和使用的片段数。点击回答旁的状态可展开本轮详情。若 SQLite 保存失败，`finalizing` 发出 `warning`，`done.conversation_persisted=false`。前端保留答案并提示先复制。

助手回答由 ReactMarkdown 负责块级排版，正文使用 `white-space: normal`，避免本地模型常见的标准 `\n\n` 段落分隔被 `pre-wrap` 二次放大；用户消息仍保留手动换行，Markdown 代码块继续保留缩进、连续空格和原始换行。后端不会为了显示效果粗暴合并模型换行，以免破坏代码、列表、引用和表格语义。

失败路径：

```text
[routing] → [status*] → error → done
```

`error.data.phase` 可能是 `context`、`routing`、`retrieval`、`rerank` 或 `generation`。错误文本对客户端做了泛化，内部异常只记录在服务端日志。流被取消或生成失败时，不会把部分回答保存为完整会话。

### 可选 API Key

在后端 `.env` 配置：

```dotenv
APP_API_KEY=replace-with-a-random-secret
```

除 `/`、`/health` 和 `/health/ready` 外，请求需要：

```http
X-API-Key: replace-with-a-random-secret
```

前端对应设置 `VITE_API_KEY`。注意：Vite 变量会编译进浏览器产物，因此它只能作为简单的本地/内网共享口令，不能作为真正的用户密钥管理方案。

使用 `docker compose --profile full` 时，在仓库根目录的 `.env` 中同时设置 `APP_API_KEY` 和相同的 `VITE_API_KEY`；后者会作为 build arg 写入浏览器 bundle。单独运行 Vite 时，则在 `frontend/.env` 中设置 `VITE_API_KEY`。

## Retrieval 与融合

`RETRIEVAL_MODE` 支持：

- `dense`：旧 schema 继续通过 LangChain/Qdrant 的 unnamed dense vector 检索；Hybrid schema 则查询 named dense vector。
- `bm25`：仅查询同 point 中的 BM25 sparse vector，适合 API 路径、错误码、函数名和专有名词。
- `hybrid`：每路预取 `HYBRID_PREFETCH_TOP_N`，再由 Qdrant 使用 RRF（默认）或 DBSF 融合并截取调用方要求的 Top K。

检索模式由 `.env` 的 `RETRIEVAL_MODE` 全局配置，不是 Query Router 针对每个问题动态决定。Router 当前只负责 RAG/direct/greeting 路由、意图识别和 query rewrite；进入 RAG 后统一执行已配置的 dense、BM25 或 hybrid 策略。

开启 Cross-Encoder 时，Service 仍先要求 Retriever 返回 `RERANKER_CANDIDATE_TOP_N` 条融合候选，再精排到 `RERANKER_FINAL_TOP_K`；关闭时 Retriever 直接返回 `TOP_K`。所有模式保持统一的 `(Document, score)` 契约，因此上下文预算、SSE 和 API 响应不需要区分底层检索器。

不要直接线性相加 dense cosine 与 BM25 原始分数，它们不在同一量纲。无调参证据时使用等权 RRF；DBSF 或带权 RRF 必须在独立验证集上评估。

## Rerank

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
RERANKER_TRUST_REMOTE_CODE=false
```

系统先召回 `candidate_top_n`，再保留 `final_top_k`。不要把“存在 Rerank 模块”表述为“线上指标一定提升”；应运行同一 golden dataset 的对照实验。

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
docker compose config
git diff --check
```

截至 2026-12-12，后端离线测试为 463 项，前端 Node 测试为 73 项。它们覆盖配置校验、完整 turn Sliding Window、待压缩缓冲、结构化摘要/版本/旧游标迁移、memory outbox 的事务/合并/租约恢复、Worker 用户优先与重试、上下文预算、会话幂等、路由回退、dense/BM25/RRF/DBSF 检索、Rerank、检索指标与 Notebook 口径、版本化摄取/激活回滚/延迟清理、有界并发 embedding、文件夹递归遍历/过滤/同名路径、真实 SSE 阶段事件与持久化警告、来源归并与原文阅读顺序、上传内容校验、文档删除、API 状态码、取消、日志并发写入、报告重算与逐题回放完整性。

这些测试大量 mock 了 Qdrant、LLM、embedding 和文件边界，因此通过不代表真实模型链路、Docker 网络、完整浏览器交互或负载性能已经被证明。另在独立测试集合用浏览器验证了混合批次导入、重名、部分失败、搜索和批量删除。Dense + BM25 还额外使用 Qdrant 1.18.2 的隔离临时 collection 验证了同 point 写入与 RRF 查询，但仍不等价于带真实 embedding/LLM 的全链路 E2E。

## Docker

仅启动 Qdrant：

```bash
docker compose up -d
```

启动 Qdrant、后端和前端：

```bash
cp .env.example .env
docker compose --profile full up --build -d
```

full profile 中，后端通过 `host.docker.internal` 访问宿主机的模型服务；可用 `DOCKER_LLM_BASE_URL` 和 `DOCKER_EMBEDDING_BASE_URL` 覆盖。前端默认发布在 `http://127.0.0.1:5173`。

容器配置用于提升开发、演示和部署环境的一致性；基础镜像仍使用可移动 tag，Python 依赖也不是带 hash 的完整锁文件，因此不宣称 bit-for-bit 可复现。它同样不代表已经具备滚动发布、自动备份、密钥托管或横向扩容能力。SQLite 和本地文件卷决定了当前更适合单节点。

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
tests/                   463 项离线 unittest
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

这些边界是面试中应主动说明的工程取舍，不应包装成已经实现的企业级能力。

## 面试材料与迭代记录

- [项目说明与进度](logs/项目说明与进度.md)：历史阶段和实现演进。
- [Dev Logs](logs/)：每轮功能、故障和设计决策的结构化记录。
