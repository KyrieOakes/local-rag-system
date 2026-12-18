# Local RAG System · myRAG V3 项目交接

**快照日期**　2026-12-18（上海）　｜　**进度**　M7.6 滚动上下文与桌面工作区已接入　｜　**版本**　3.0.0　｜　**回归**　BASE phase 5　｜　**下一阶段**　M8 全面验收待开展

从项目根目录开始。接手先读 [AGENTS.md](AGENTS.md)、[开发文档第 13 章](项目设计/企业会议与文档知识库-开发文档-v1.0.md#delivery)、[M7.6 设计](项目设计/M7.6-上下文管理与滚动摘要.md)、[项目流程图](项目流程图.html)和[最新日志](Logs/2026-12-18-05-V3仓库交接.md)。开发文档文件名为 v1.0，正文为 v1.9.3。

**接手要点**

- V3 独立代码线从原工作区的 0.7.8 迭代而来。新环境从 [README](README.md) 开始。操作与验证详见[使用指南](使用指南.md)。源代码版本、M7.6 开发里程碑和 v1.9.3 设计文档分别管理。
- V3 交接前 `make check` 通过 Python 960 项、前端 145 项、BASE 24 项、附加 3 项和 PARSE 12 项。独立导出的源码通过离线检查和生产构建。[输入框模型切换记录](Logs/2026-12-18-04-回答模型移到输入框.md)涵盖草稿与并排阅读。
- 下文保留研发时的本机运行记录。历史报告、测试库、截图、外部银行数据集和备份均不随仓库分发。桌面模型选择器位于聊天输入框内的上下文圆环左侧。

- **0.7.8 开发快照。** 12 月 18 日 16:16 首次重载，16:21 确认空闲后加载定稿的本机核验提示。API、网页、Worker、数据库和本机向量服务正常。已从 15174 核实两种模型的日常目标均为 16,384，DeepSeek 应用上限 32,768，本机 Qwen4 上限 131,072。保留原来的用量标签、模型服务启动参数、数据库与索引。刷新原有网页即可看到输入框旁的上下文圆环。
- **[M7.6 上下文管理](项目设计/M7.6-上下文管理与滚动摘要.md)**　按请求预留输出、分批阅读。普通自然问答共用最近 4 轮，约 2K 历史预算。自动压缩优先精简较早轮次，手动压缩保留短提问和标题。逐轮摘要保存在会话行的 JSONB 中，可随会话删除。切换不调用模型，下一轮可把近期线索送给选定的云端编号。新建会话可以隔开上下文。
- **M7.6 验证与限制（本地 `reports/M7.6/20261218-155500-上下文管理/summary.md`）**　同一批 14 份虚构日志在本机 8K、16K、32K、128K 应用预算下都读完并可回引。16K 组 10 次生成，累计 36,274 Token，单次峰值 4,681。应用实测切换 Qwen4 → DeepSeek → Qwen4，三个请求都正确继承并独立计量。50 轮协议模拟验证滑动淘汰。早期追问出现本机核验格式异常，补充本机输出约束，保留退步记录。尚未测试变更物理窗口的显存影响。重跑四档用 `make report-m76-window`。
- **0.7.8 定稿累计回归（本地 `reports/M7.6/20261218-161837-办公格式与问答回归/summary.md`）**　`make check` 通过 Python 959/959、前端 145/145，可靠性观察 20/20。BASE 阶段 5 通过 24/24，附加 3/3，PARSE 12/12。桌面原文核验 36/36、多轮恢复 18/18。详见[开发日志](Logs/2026-12-18-03-上下文管理与滚动摘要.md)。
- **代码入口**　[单次预算与滚动摘要](backend/app/context_window.py)、[会话继承与压缩](backend/app/conversations.py)、[动态批次](backend/app/query_batches.py)、[桌面上下文](frontend/src/query/ContextPanel.tsx)。预览、手动压缩和历史重放不触发推理。摘要只用于理解上下文，答案重新定位本轮原文。

- **上一版 0.7.7。** 12 月 18 日 15:28 确认应用无在途任务后重载。API、网页、数据库、Worker 与向量服务正常。刷新页面即可在问答、上传总结和批次总结里选择模型。已在 `.env` 添加 2 号本机 Qwen4，1 号 DeepSeek 仍默认。无数据库迁移、索引或向量模型变更。切换只影响新提交。已有任务按原配置完成，历史只读。配置检查不等于模型在线。
- **本机 Qwen4 切换与计量（本地 `reports/M7.5/20261218-151130-Qwen4本机切换/summary.md`）**　桌面与 API 走同一注册表。Splash 仅用 `http://127.0.0.1:8000/v1/messages` 和 `local/UD-Q4_K_M`，在 [模型适配器](backend/app/splash.py)核对结束标志和 JSON。计量包含缓存读取，流式末帧更新输出。手工切换三轮和批次总结已联调，同题长日志 14/14 可引用。后端接口 `allow_cloud=false` 仍表示只检索和摘录。云端精排单选，与 LLM 独立。累计验收（本地 `reports/M7.5/20261218-152734-办公格式与问答回归/summary.md`）通过 Python 952 项、前端 144 项、阶段 5 业务 24 项、附加 3 项和解析 12 项。浏览器首轮与回归重叠超时，单独运行通过 36 项原文和 18 项多轮检查。

- **上一版 0.7.6 记录。** 12 月 18 日 15:01 在确认空闲后通过项目启动器切换并重新加载定稿。15174 的 API、网页、Worker、数据库和本机向量服务检查正常。已有网页需要刷新。未改 .env、解析版本、模型修订或数据库结构。源文件回退参考 .local/core/before-1435.tar.gz，覆盖修改前的应用后端、提示、前端源码和依赖锁，不含原件与数据库。请先在独立目录核对。
- **核心交付与退步记录（本地 `reports/M7.5/20261218-145832-核心交付/summary.md`）**　make check 通过 928 项 Python 和 141 项前端测试。三份异质日志的自然回答最终分为已完成与待办两段。原句模式仍可用于复现旧版。大范围回顾限 500 份、48 个证据批次和 600 秒。转后台仅在同一 API 进程继续，历史重入不补发。

- **[M7.5 Core](项目设计/M7.5-Core-智能阅读与自然回答.md)**　桌面默认自然问答。入口是 [QueryPanel](frontend/src/query/QueryPanel.tsx)、[分批与归纳](backend/app/query_batches.py)、[转后台与停止](backend/app/query.py)和[原文视图](frontend/src/library/TextPreview.tsx)。旧 API 默认抽取。原句选择、归纳、转述核验分别计量。临时摘要不写入库。新用例和旧办公集分开报告。M8 仍需接通自然回答的采集与计量，不能把抽取式评分当成转述正确率。
- **同题长日志（本地 `reports/M7.5/20261218-150040-核心阅读对照/results.json`）**　同库 DeepSeek 实测已读及引用由 2/14 提升到 14/14。定稿用时 9.095 秒，10 次调用，标价估算 0.00900784 元。单个虚构案例。另有真实两轮桌面问答（本地 `reports/M7.5/20261218-144712-桌面全链路/summary.md`）和桌面专项（本地 `reports/M7.5/20261218-145341-核心桌面/checks.json`）。

- **[M8 桌面工作区](#desktop-ui)**　界面截图、交互约定、代码入口和验收结果见第 2.1 节。此前 12 月 17 日的桌面报告保留，当前累计回归已切到 M7.6，继续按阶段 5 验收。
- **模型分工已确定。** LLM 默认直连 DeepSeek 官网 `deepseek-flash`，可在本机 Splash 的 Qwen4 与 DeepSeek 之间切换。百炼 `qwen3.7-plus` 可以另设编号。LM Studio 只做文档和问题向量化。精排可关闭、走本地或走硅基流动，默认关闭。
- **默认检索配置未换。** [search.py](backend/app/search.py) 的 `POLICY` 为等权 k=5、去重后向量首位保护。[fusion.py](backend/app/fusion.py) 的 `BASELINE` 为旧版 k=60。M6 保留结构切块 600/0，不用分层投票。只有用户选择才启用精排。详见选型（本地 `reports/M6/20261217-132535-开发组选型/summary.md`）和交互对照（本地 `reports/M6/20261217-134418-全序与问答证据核验/index.html`）。
- **12 月 17 日运行快照。** [本机服务](http://127.0.0.1:15174/) 于上海时间 18:48 空闲后从 0.7.0 升级到 0.7.5，API 与 Worker 后台运行。重复打开[启动器](启动myRAG.command)可复用。切换前后应用资料 0 份，用量记录 36 条，迁移仍为 8 项。演示原件只进隔离库，未改本机 `.env`，保留应用用量标签 `M5.6`。见服务与前端核对（本地 `reports/M7.5/20261217-183718-M7.5联调汇总/checks.json`）。
- **M7.5 已打通。** 桌面联调（本地 `reports/M7.5/20261217-184558-桌面全链路/summary.md`）从选取 Markdown、PDF 到发布、混合检索和两轮云端回答，两次均回到 PDF 原句。复现步骤在 [README](使用指南.md#从上传到原文定位)。新增无日期 TXT 目录识别、上传与工作双窗口、按节日期和标题核验、模糊主题按需扩读及批次语义修复。选择性复核仍默认关闭。
- **M7 已实现。** 继续追问、历史会话、按请求恢复、明确版本查阅与比较、按修订恢复批量任务、选择性复核。点击「新对话」放弃关联，点击「清除条件」只重置之后的范围。两者均保留已存记录，读取时重新核验权限。
- **上版基准。** M7 正式全量（本地 `reports/M7/20261217-173841-M7里程碑/summary.md`）问答实测 319/320，动作匹配开发组 189/200、固定组 110/119。M7.5 只做开发复测（本地 `reports/M7.5/20261217-184555-开发组定向复测/summary.md`），26 道同题动作匹配由 15 到 26，必要证据组完整的应答题由 2/15 到 11/15。不能外推为全量问答正确率。
- **问答会产生真实用量。** `make report-m75-flow`、`make report-m75-focus`、`make report-e7` 使用真实模型。`make report` 用模拟模型做累计业务与解析回归。见[M7.5 验证设计](evaluation/M7.5遗留问题优化.md)与汇总（本地 `reports/M7.5/20261217-183718-M7.5联调汇总/summary.md`）。

## 1. 项目目标与当前架构

让员工在本机管理会议纪要、开发日志和办公文档，按时间或批次回顾工作，按线索查找事实，点击回答中的证据回到对应版本的原文。优先保证范围正确、引用可查、故障可见和模型成本可追溯。当前面向个人开发和面试演示，只有两个演示身份，尚无企业认证。

```text
React + TypeScript 桌面网页
    → FastAPI /api/v1 → 身份、空间、授权、版本、日期范围
        ├─ 上传 → 本地原件 + PostgreSQL 队列 → Python Worker
        │            → 解析和复核 → 发布文本、词频、定位 → 补建本机向量
        ├─ 检索 → 同范围 BM25 与 pgvector 余弦 → RRF → 去重与保护 → 可选精排
        ├─ 问答 → LangGraph 单图 → 云端判断意图 → 清单、回顾或检索 → 核验原件 → 同一模型分批选句 → 桌面归纳及核验 → JSON / SSE
        └─ 模型请求 → 统一用量账本 → 费用面板与导出
```

PostgreSQL 存目录、版本、索引构建、任务、问题、会话结果快照、控制状态和用量。原件留在本机文件目录。旧批次的 local 字段不限制可见资料的云端问答。问答与批次总结的 `allow_cloud` 默认 true，显式传 false 才只检索、摘录。上传本身不请求生成模型。缺少所选模型配置会提示，已派发的判读失败不假装没有证据。

## 2. 已实现功能与代码入口

路径相对项目根目录。后端业务主要在 `backend/app/`。依赖版本以 [Python 依赖](backend/requirements.txt) 和 [前端锁文件](frontend/package-lock.json) 为准。

| 功能 | 核心入口 | 核对要点 |
|---|---|---|
| 启动、配置与存储 | [Makefile](Makefile)、[manage.py](backend/manage.py)、[main.py](backend/app/main.py)、[config.py](backend/app/config.py)、[database.py](backend/app/database.py)、[迁移 001～008](backend/migrations/) | API 与 Worker 共用业务逻辑。本机 PostgreSQL + pgvector，开发库和测试库分离 |
| 身份、上传和资料管理 | [access.py](backend/app/access.py)、[uploads.py](backend/app/uploads.py)、[originals.py](backend/app/originals.py)、[library.py](backend/app/library.py) | 演示身份 u1/u2，批次、去重、部分失败、版本、原件下载、预览、索引重试和回滚 |
| 后台解析和发布 | [worker.py](backend/worker.py)、[text_index.py](backend/app/text_index.py)、[formats.py](backend/app/ingestion/formats.py)、[word.py](backend/app/ingestion/word.py)、[pdf.py](backend/app/ingestion/pdf.py)、[ocr.py](backend/app/ingestion/ocr.py) | Markdown/TXT、受限 DOCX、PDF、PNG/JPEG。可疑资料转 `needs_review`。当前切块目标 600 估算 Token，重叠 0 |
| 范围、向量和检索 | [search_scope.py](backend/app/search_scope.py)、[local_index.py](backend/app/local_index.py)、[bm25.py](backend/app/bm25.py)、[retrieval.py](backend/app/retrieval.py)、[search.py](backend/app/search.py)、[fusion.py](backend/app/fusion.py) | `POST /api/v1/search` 处理目录或主题检索。目录统计不调用向量服务。两路使用相同空间、有效版本和章节条件 |
| 双时间范围与原句 | [日期表达](backend/app/calendar_text.py)、[日期规划](backend/app/query_plan.py)、[原句输入](backend/app/judge.py) | 上传日按上海时间，工作日按记录。多日文件的标题、日期和引用均限定到所选条目 |
| 问答和澄清 | [query.py](backend/app/query.py)、[query_graph.py](backend/app/query_graph.py)、[query_state.py](backend/app/query_state.py)、[query_plan.py](backend/app/query_plan.py)、[query_service.py](backend/app/query_service.py)、[judge.py](backend/app/judge.py)、[query_judgment.py](backend/app/query_judgment.py) | `/api/v1/query` 与 `/api/v1/query/stream` 共用 `QueryRun`。寒暄、统计、回顾、主题检索、年份与分歧澄清。检查点由本机 PostgresSaver 管理 |
| 会话与历史版本 | [会话](backend/app/conversations.py)、[追问](backend/app/followup.py)、[多时段](backend/app/query_periods.py)、[修订](backend/app/versions.py)、[复核](backend/app/semantic_review.py) | 同会话串行，同请求重入只读，已完成结果重验。明确选择同一资料的一个或两个修订，不按上传先后自动裁决 |
| 逐份阅读与原文验证 | [reading.py](backend/app/reading.py)、[query_evidence.py](backend/app/query_evidence.py)、[index_checks.py](backend/app/index_checks.py)、[projection.py](backend/app/ingestion/projection.py) | 批次阅读和缓存、引用校验、字符区间映射到页框或 Word 段落与表格。区分命中、已读、支持和失败 |
| 模型与用量 | [models.py](backend/app/models.py)、[chat.py](backend/app/chat.py)、[本地精排服务](local_rerank/server.py)、[usage.py](backend/app/usage.py)、[usage_api.py](backend/app/usage_api.py)、[费率](backend/prices.json) | 向量、LLM、精排分开配置。记录请求、失败、重试、实验标签与费率快照。用量查询和 CSV 导出 |
| 网页 | [App.tsx](frontend/src/App.tsx)、[Library.tsx](frontend/src/library/Library.tsx)、[SearchPage.tsx](frontend/src/library/SearchPage.tsx)、[QueryPanel.tsx](frontend/src/query/QueryPanel.tsx)、[SourcePreview.tsx](frontend/src/library/SourcePreview.tsx)、[Usage.tsx](frontend/src/Usage.tsx) | 资料、检索、流式问答、证据定位和费用。接口定义见 [shared/api.ts](frontend/src/shared/api.ts) 与 [query/api.ts](frontend/src/query/api.ts) |
| M7.5 定向验证 | [桌面全链路](tests/run_m75_flow.py)、[开发组复测](tests/run_m75_focus.py)、[规模回放](evaluation/m75_recall.py) | 前两项调用真实模型，规模回放只复算 M7 的已存检索结果 |
| 评测与追踪 | [累计验收](tests/run_m7.py)、[同题核验](evaluation/m7_audit.py)、[多轮联调](tests/run_m7_cloud.py)、[办公入口](tests/run_office.py)、[采集](tests/office_collect.py)、[计分](tests/office_report.py)、[M5.6 回放](evaluation/rrf_replay.py)、[M6 采集](tests/run_e6.py)、[M6 复核](evaluation/m6_audit.py)、[M6.1 判读核验](evaluation/m61_audit.py)、[精排深度](evaluation/m61_depth.py)、[历史对照](evaluation/office_history.py) | 应用只收到题面和明示范围。打分进程独立读标注。正式实测与离线重放分开留档 |

<a id="desktop-ui"></a>

### 2.1 M8 桌面工作区

[打开本机应用](http://127.0.0.1:15174/) · 首页截图（本地 `output/playwright/model-position/home.png`） · 聊天与原文并排（本地 `reports/M7.5/20261217-222516-桌面多轮与恢复/05-historical-source.png`） · [设计提案](项目设计/M8-桌面前端设计Prompt.md) · [操作说明](使用指南.md#桌面工作区) · [改版记录](Logs/2026-12-17-09-M8桌面工作区.md)

| 区域 | 当前行为 | 代码入口 |
|---|---|---|
| 工作区 | 侧栏展开 264 px、收起 56 px。历史按上海时间分组，独立滚动。左下角固定模型用量和服务状态，点击状态可检查数据库、原件存储、Worker 与模型配置 | [App](frontend/src/App.tsx) · [历史列表](frontend/src/query/ConversationList.tsx) |
| 问答 | 首页输入框最大 720 px，首次发送后移到底部。回答模型选择器（本地 `output/playwright/model-position/home.png`）位于输入框内，在上下文圆环左侧。正文最大 760 px，支持 Markdown、列表、表格及行内引用。按真实 SSE 事件显示进度、证据与核验结论 | [QueryPanel](frontend/src/query/QueryPanel.tsx) · [AnswerView](frontend/src/query/AnswerView.tsx) |
| 原文 | 点击引用并排查看对应版本的页码或段落、日期与高亮原句。关闭后恢复聊天位置和草稿。工作日缺失时只标明可核实的上传时间 | [ChatReader](frontend/src/query/ChatReader.tsx) · [SourcePreview](frontend/src/library/SourcePreview.tsx) |
| 文档与任务 | 「＋」上传文件或文件夹。「我的文档」内筛选和复核。「全部资料」内选择资料并比较版本。「总结任务」可从服务器恢复进度 | [Library](frontend/src/library/Library.tsx) · [ReadingPanel](frontend/src/query/ReadingPanel.tsx) |

- **视觉**　[基础样式](frontend/src/app.css)和[聊天样式](frontend/src/query/desktop.css)使用白色画布、浅灰绿侧栏、松绿强调色和薄荷绿选中态。正文 16 px，行高 28 px，导航 14 px，辅助信息 12–13 px。导航悬停 150 ms，侧栏与证据展开 180 ms，输入框和原文面板 220 ms。仅覆盖桌面端。
- **数据边界**　默认 DeepSeek Flash 云端问答，Embedding 仅用本机。高级设置中的精排和选择性复核默认关闭。历史标题沿用服务返回的时间与短编号。恢复会话时重新核验权限与版本，禁止自动重发生成请求。
- **本机更新**　前端依赖已锁定，需要同步时先执行 `npm --prefix frontend ci`。服务已运行时执行 `make build` 后刷新。
- **验证**　12 月 17 日验证报告（本地 `reports/M8/20261217-222720-桌面工作区/summary.md`）记录了 Python 917/917、前端 139/139、浏览器原文 36/36、多轮与恢复 18/18。首页核对了 1440、1280、1024、900 px 四种宽度。E4 两秒模拟验证了先证据后结论，取消后没有新增调用。
- **待办**　提案中的空库专属问候、在服务详情显示版本号尚未落地。全面验收时在隔离库用真实模型复测上传、两轮追问、PDF 定位和历史恢复。办公全量与规模对照沿用第 8 节的 M7 完整基线。

## 3. 已确定的方案与原因

1. **本地向量空间唯一。** 文档、检索问题和问答需要的查询向量都走 `http://127.0.0.1:1234/v1/embeddings` 的 `text-embedding-qwen3-embedding-4b`，2560 维。原文直接编码，查询加固定指令。统一模型与修订可避免 1024 维历史数据混入。生产读取 [006 迁移](backend/migrations/006_local_retrieval.sql) 的 `local_embeddings`，验证当前构建、正文与配置。旧 `legacy_fixture` 只供协议模拟。
2. **先提供可用的文字检索。** Worker 发布通过核验的文本后异步补齐向量，默认每批 8 段、两路并发请求。覆盖不齐或模型失败时，在整个授权范围降级为 BM25 并提示，避免只查已就绪的部分资料。更换 RRF 参数无需重新编码已有资料。
3. **找事实和列清单分开。** 统计按目录去重，回顾先枚举再逐份读，主题检索才并行召回。BM25 与本地精确余弦各取至多 30 段，按构建及片段序号合并。同版本重叠达到较短段的 90% 时保留在前者。去重后仍存在的向量第一若跌出前五，则提至第五，其余顺延。原分数不变，前端不得按分数再次排序。主题问答常规看前 20 段，模型指出线索模糊且未限定文件、批次、编号或精排时可在原序中最多看 30 段，受输入上限约束。办公检索返回 10，主指标看前 5。
4. **模型判读与可核验引用。** 默认 DeepSeek 官网，使用同一编号做意图、追问、证据判读、可选复核和批次总结。清单通常只需意图判读。桌面问答再逐批选句、组织回答、核验转述，SSE 先证据后结论。历史抽取模式沿用原句。用户选择已给出的不同意见后复核原件，不再请求模型。
5. **精排与扩读分开。** 用户通过 `rerank_mode` 选择关闭、本机或硅基流动 `BAAI/bge-reranker-v2-m3`。默认关闭，失败保留融合顺序，不跨服务回退。意图中的 `rerank` 只影响[主题阅读深度](backend/app/query_service.py)，不启动精排。
6. **日期按用途处理。** 上传日限定文件，工作日限定条目，两者可同时生效。只问正文中的日期时保留原筛选。相同字段的日期取交集。云端判读下，自然提问无交集返回 `no_evidence`，用途有歧义且会影响结果时先澄清。明确冲突的硬条件仍报错。见[日期规划](backend/app/query_plan.py)和[澄清与恢复](backend/app/query_periods.py)。
7. **恢复只读。** 在线请求断开后可恢复已提交结果，未提交则显示中断。批量阅读按修订号提供最新快照。已成功、已取消、用量不明的分项均不自动重派。新发布、撤权、原件改写会使相关旧记录失效。

## 4. 未完成任务与优先级

| 优先级 | 关注点 | 完成标志 |
|---|---|---|
| M8 桌面改版已接入 | 首页问答、侧栏历史、并排阅读与高级设置 | [桌面日志](Logs/2026-12-17-09-M8桌面工作区.md)。未做移动端适配 |
| P1 · M8 全面验收 | 以 M7 为上次全量基准，复查四道漏引、额外引用、日期冲突、权限动作与规模 | 先验实际模型、双路检索和用量标签，再跑完整累计、办公组与四档规模。分列未执行、退步及人工复核 |
| 后排 | 灾备与回滚演练、生产并发和额外展示材料 | 用户另行安排。既有权限、原件和计量检查继续生效 |

<a id="issues"></a>

## 5. 已知问题、技术债和验证盲区

- **M7.5 仍需复核。** 定向复测（本地 `reports/M7.5/20261217-184555-开发组定向复测/summary.md`）中 34 组必要证据均送入模型，引用 30 组。有 4 道应答题各缺一组，额外引用 3 段。双日期场景通过独立回归，固定组历史冲突尚未重测。无日期 TXT 仅匹配新构建，不自动改写旧构建。千份档沿用 M7 的 78.67%，离线回放（本地 `reports/M7.5/20261217-180720-规模诊断/summary.md`）没有得出足以替换当前排序的方案。
- **M7 结果与缺口。** M7 复核清单（本地 `reports/M7/20261217-173841-M7里程碑/review.json`）记录开发组 7 道应答题误拒、1 道转澄清、3 道清单题返回无证据。动作匹配上升 2 题，必要组完整覆盖却从 125/144 降到 122/144。固定组 `Q-51389bad106f4168` 仍被日期冲突校验拒绝，未调用模型，保留退出非零。5 道越权题只显示无证据，未返回结论或来源。切勿针对固定组调参。
- **M6.1 的回答动作与权限表述。** 开发组 9 道应答题返回无证据，1 道转澄清，另有 3 道清单题返回无证据。固定组 6 道要求明确拒绝越权的题里，1 道明确拒绝，5 道返回无证据，均无结论、来源或引用。动作差异需独立复查，不能推断已完成生产权限审计。见逐题线索（本地 `reports/M6.1/20261217-162142-M6.1里程碑/review.json`）。
- **并发口径。** DeepSeek 官网办公问答评测默认 8 路，应用仍为两名额。M6.1 时 12 路与累计回归重叠时本机数据库曾断连，原因未确定。将两者错开后分别完成。此前 13 次意图响应未通过严格协议，旧提示重放未复现，改为明确示例后正式 590 次官网请求均成功。详见开发选型（本地 `reports/M6.1/20261217-160952-DeepSeek开发组选型/summary.md`）。
- **历史范围冲突。** M5.6 两次失败（本地 `reports/M5.6/20261217-122545-办公集与规模/fixed-answer.details.json`）都在日期求交时把题面时间解释为工作日期，而筛选要求上传时间。M6 的 `Q-6ddda91449c88f73` 已能返回无证据。另一题 `Q-51389bad106f4168` 仍同时触发业务日期线索和上传日期筛选，在 `with_dates` 返回 `http_422_conflicting_scope`。这是 M6 至 M7 的历史规则行为，尚无独立人工结论说明二者的真实意图。详见M6 逐题记录（本地 `reports/M6/20261217-133023-办公集与规模/fixed-answer.details.json`）。保留失败与分母。
- **召回和排序。** 千份档前五证据召回 78.67%，离 80% 观察线差 1.33 个百分点。180 组证据中有 37 组没进前五，31 组已在两路候选中，6 组均未召回。固定组纯向量 92.22% 仍高于融合 90.19%。证据去向（本地 `reports/M6/20261217-134418-全序与问答证据核验/summary.md`）区分检索、问答主题候选和最终引用。
- **旧索引回退。** 新上传默认标记为 `cloud`。同路径替换原 `local` 文件时，旧索引可能与新版本的处理模式或构建配置不一致。[回退检查](backend/app/library.py)仍要求二者兼容，无需为了使用云端判读重新上传或转换旧资料。
- **验证限制。** 动作匹配与引用覆盖均不能换算成答案正确率。开发组和固定组的额外引用仍需核对。模糊 OCR 曾漏金额开头与否定词，必须复核。办公问答在隔离库扩充调度名额，未验证日常应用并发容量、企业登录与灾备、云端精排质量。先前撤回的本机生成试验与 0.7.7 单独接入的 Splash 不混用，办公集仍沿用原云端配置。

<a id="validation"></a>

## 6. 运行、测试与验证

### 6.1 从本机启动

双击根目录 [启动myRAG.command](启动myRAG.command) 会复用已就绪的实例。执行 `./启动myRAG.command --check` 可只读检查版本、端口、向量和服务。修改 `.env` 或后端后，先确认没有在途任务，再执行 `./启动myRAG.command --restart --detach --no-open` 切换并保持后台。`--stop` 只停止本项目服务。

手动启动前先检查已有服务，避免重复启动。打开 Docker Desktop，在 LM Studio 加载上述向量模型并监听 `127.0.0.1:1234`。保留现有 `.env`，只参考 [.env.example](.env.example) 的字段。在后端配置 LLM 编号与密钥。当前默认编号 1 使用 `https://api.deepseek.com` 和 `deepseek-flash`，不在 LM Studio 加载生成模型。要使用 2 号 Qwen4 需先启动 Splash，使用独立的本机令牌或保留空值。首次安装或依赖变化再用 `make setup`。环境和启动说明见 [README](README.md)。

```bash
cd myrag-v3
source "$HOME/miniconda3/etc/profile.d/conda.sh"
conda activate localrag
python -c 'import sys; print(sys.executable, sys.version)'
docker compose ps
curl --noproxy '*' -fsS http://127.0.0.1:15174/api/v1/health/ready
# 若未启动，在此前台终端运行
make start
```

- 解释器应为 `$HOME/miniconda3/envs/localrag/bin/python`。本次核实为 Python 3.11.15。`make start` 会初始化缺失配置、启动数据库、迁移开发库、构建前端并运行 API 和 Worker。数据库回环端口 15433，开发库 `myrag_dev`，测试库 `myrag_test`。更新版本后使用启动器检查服务状态。首次双击新启动的前台实例需保留终端，后台模式请用 `--detach`。
- 访问 [桌面网页](http://127.0.0.1:15174/)。就绪接口应返回数据库、存储与 Worker 正常。另用虚构资料确认向量已就绪，检索返回 `mode=hybrid`、`dense_ran=true`、`fusion=k5-50-dense1`、`rerank_attempted=false`。就绪接口本身不能证明向量服务可用。
- 可用 [三页 PDF](evaluation/parse/fixtures/PARSE-05.pdf) 试问“XQ-714 待复核多少台？”，检查引用能否回到第 3 页，以及本次用量。不要把完整办公集导进开发库。仅在单独测试本地精排时启动 `make rerank-local`，其服务地址为 `127.0.0.1:8082`，网页仍须另选本次精排。

### 6.2 M7.5 联调与定向复测

| 记录 | 核实结果 |
|---|---|
| 本轮汇总（本地 `reports/M7.5/20261217-183718-M7.5联调汇总/summary.md`）与核验记录（本地 `reports/M7.5/20261217-183718-M7.5联调汇总/checks.json`） | Python 定向测试首次 393/394，修正 E7 计量夹具后重跑该模块 6/6，去重后 394 项通过。前端问答 39/39，构建和四种桌面宽度通过 |
| 累计回归（本地 `reports/M7.5/20261217-184450-办公格式与问答回归/summary.md`） | 阶段 5 业务 24/24、补充 3/3、解析 12/12。模型协议模拟 |
| 桌面全链路（本地 `reports/M7.5/20261217-184558-桌面全链路/summary.md`） | 实际浏览器与服务，两个构建、5 个 2560 维向量。检索、首问、追问均未降级 |
| 开发组复测（本地 `reports/M7.5/20261217-184555-开发组定向复测/summary.md`）与E7（本地 `reports/M7.5/20261217-184629-E7语义核验/summary.md`） | 26 道定向题动作匹配，清单 5/5。E7 的初判、规则、选择性复核各 16/16 动作和原句编号全对。人工语义待签核 |

### 6.2.1 上版 M7 验收与正式对照

| 范围 | 最终记录 |
|---|---|
| 本地回归（本地 `reports/M7/20261217-172914-本地检查与修复记录/summary.md`） | Python 852/852，前端 135/135，生产构建通过。BASE 第五阶段 24/24，补充 3/3，PARSE 12/12。可靠性 20/20（本地 `reports/M7/20261217-172121-可靠性增量/summary.md`）从当轮 pytest 提取 |
| 桌面（本地 `reports/M7/20261217-171931-桌面多轮与恢复/summary.md`）与原件（本地 `reports/M7/20261217-171935-浏览器原文核验/summary.md`） | 14/14 和 36/36，使用模拟模型。独立的官方 API 多轮联调（本地 `reports/M7/20261217-171644-云端多轮联调/summary.md`）通过 7/7 |
| E4 流式（本地 `reports/M7/20261217-170913-浏览器流式对照/summary.md`）、E7 核验（本地 `reports/M7/20261217-171711-E7语义核验/summary.md`）、E8 负载（本地 `reports/M7/20261217-172011-E8混合负载/summary.md`） | 18 次时序、16 题三种策略、9 档 114 次查询。二次核验仅按需选择，混合负载实测保留一个在线名额明显缩短在线等待。人工表未签核 |
| 正式全量（本地 `reports/M7/20261217-172810-办公集与规模/summary.md`） | 开发组 189/200，固定组 110/119，执行 319/320。检索 634/634，三路全序与 M6.1 一致。八阶段趋势（本地 `reports/M7/20261217-173832-办公集里程碑对照/index.html`） |
| 计量（本地 `reports/M7/20261217-173832-云端实际调用与计量/summary.md`） | 本轮 1008 次云端请求含 1 次无效响应，标价估算 1.34725452 元，实扣未知。1922 次本机向量请求均成功 |

用 开发组锁定（本地 `reports/M7/20261217-172806-开发组选型/summary.md`）的 `locked.json` 和 `evaluation.m7_audit` 离线复算。执行方法见[办公集长期对照](evaluation/办公集长期对照.md)。无须为查看报告重复付费执行。

### 6.3 上版 M6.1 验收与正式对照

| 检查 | 本轮结论 |
|---|---|
| 项目启动与流程图 | 0.6.1 后台和 10 种视口（本地 `reports/M6.1/20261217-161753-启动与流程图验收/summary.md`），复用正常，A4 横向一页 |
| 离线与累计 | `make offline` 的 Python 619 项通过，169 项留待集成。单独运行 `make check`，Python 788 项、前端 124 项通过。阶段 4、提前场景、PARSE 与 E5（本地 `reports/M6.1/20261217-162013-办公格式与问答回归/summary.md`） 分列 |
| 联调与浏览器 | 真实 DeepSeek 7 项（本地 `reports/M6.1/20261217-160457-云端默认链路联调/summary.md`）、原件定位 36 项（本地 `reports/M6.1/20261217-160502-浏览器原文核验/summary.md`）、真实云端交互 18 项（本地 `reports/M6.1/20261217-160502-浏览器云端判读/summary.md`） |
| 正式问答 | 对照 M6（本地 `reports/M6.1/20261217-162027-正式配置与全量逐题核验/summary.md`），开发组 160 → 187/200，固定组 89 → 110/119。该两组的逐题引用覆盖从 85.65%、79.87% 升至 90.28%、94.57%。固定组失败计零为 93.52%。额外区间分别从 1387、1068 减至 61、22 |
| 负担与用量 | 8 路问答阶段共约 70 秒。每题 P95 为 2596 和 2718 ms。两组共 590 次真实云请求，估算 0.685713 元。所有试验的已知费用（本地 `reports/M6.1/20261217-161625-云端实际调用与计量/summary.md`）含失败和中断，账单未知 |
| 独立检索 | 正式全量（本地 `reports/M6.1/20261217-161024-办公集与规模/summary.md`） 的 BM25、向量和 RRF 在 634 次检索上与 M6 全序一致。千份档前五 78.67%，低于 80% 观察线，P95 为 267 ms。精排仍按需选择 |

按[办公集长期对照](evaluation/办公集长期对照.md)的 M6.1 小节运行 `evaluation.m61_audit --lock`，另用 `evaluation.office_history` 复算七阶段趋势（本地 `reports/M6.1/20261217-162027-办公集里程碑对照/index.html`）。复查已有记录不会产生云端调用。开发组和固定组按轨道独立比较，不使用固定组调参。

### 6.4 M6 历史实测记录

| 入口 | M6 结果 |
|---|---|
| `make offline` | office-v1 摘要 1242 份、冻结套件 63 项、BASE 24 项与 PARSE 12 项完整性。Python 498 项、前端 115 项通过，139 项集成测试在此命令中不执行 |
| `make check` | Python 637 项、前端 115 项与生产构建通过。阶段 4 正式 18/18、提前 6/6、PARSE 12/12，另验 E1、E2、E3、E5 和两条办公格式配对演示。见累计报告（本地 `reports/M6/20261217-134306-办公格式与问答回归/summary.md`） |
| `make report-m6-browser` | 1440 × 960 浏览器的 36 项检查通过。含工作与上传时间对照、冲突后更正范围、原件定位和切换身份。见页面截图（本地 `reports/M6/20261217-134212-浏览器原文核验/summary.md`） |
| `make office-dev` | 仅开发组。实调本机向量，在隔离库核对分路、全序、费用与问答。见锁定前复测（本地 `reports/M6/20261217-132244-办公开发/summary.md`） |
| `make report-m6-navigation`、`make report-m6-parents` | 候选内摘要投票、全范围文档与章节向量分开验证。前者离线回放，后者重建隔离库 |
| `make report-m6-chunks`、`make report-m6-rerank` | 四组独立切块实验与开发组关闭/本机精排成对实测。精排前启动本机服务 |
| `make office-all` | 实测 634 次检索和 320 次问答（本地 `reports/M6/20261217-133023-办公集与规模/summary.md`），保留 1 次执行失败，未发现无效来源或隐蔽降级 |

| 分组 | 检索次数 | 证据 Recall@5，M5.6 → M6 | M6 HTTP P95 |
|---|---:|---:|---:|
| 开发 | 144 | 89.93% → 89.93% | 247.7 ms |
| 固定 | 90 | 90.19% → 90.19% | 250.0 ms |
| 100 份 | 100 | 88.67% → 88.67% | 233.5 ms |
| 250 份 | 100 | 83.83% → 83.83% | 249.2 ms |
| 500 份 | 100 | 81.50% → 81.50% | 248.1 ms |
| 1000 份 | 100 | 78.67% → 78.67% | 257.7 ms |

千份档模糊题 66.67%（15 题）。同一批 100 道开发题重复四轮，不累计为新题。正式六组 623 批建库、904 次查询编码，全部通过本机 LM Studio，云端请求 0。占位 Token、实扣费用与本机电费未知。

开发组问答动作 160/200，固定组 89/119，另有 1 次失败。在两侧均成功的 118 题上固定组动作得分未变，恢复执行的样本实际返回无证据，期望为清单。引用覆盖分别为 85.65% 和 79.87%。覆盖全部必要组的题中仍有 108/119 与 62/66 含额外引用。各组指标及限制见六阶段复算（本地 `reports/M6/20261217-134200-办公集里程碑对照/summary.md`）和趋势图（本地 `reports/M6/20261217-134200-办公集里程碑对照/index.html`）。

### 6.5 只核验 M6 已有结果

按[办公集长期对照](evaluation/办公集长期对照.md)最后一节执行 `python -B -m evaluation.m6_audit`，传入 M5.6、M6 正式运行目录、锁定清单（本地 `reports/M6/20261217-132535-开发组选型/lock.json`）和新输出目录。它会复算全序、问答前二十和开发组退步题（本地 `reports/M6/20261217-134418-全序与问答证据核验/regressions.json`）。旧版 `evaluation.rrf_audit` 仍专用于 M5.5 到 M5.6。里程碑计分用 `evaluation.office_history`，不能把阶段标签改为新版本后沿用旧实测。

## 7. 已尝试但未采用的方案

| 方案 | 取舍和依据 |
|---|---|
| 等权 k=60 作为默认融合 | 双路第 30 的合计 2/90 大于单路第一的 1/61，可能让正确片段掉出前五。开发组仅改 k=5 达到 88.89%，加首位保护达到 89.93% |
| 动态加权、非等权、前二十保护 | 108 组中动态最佳 88.25%，144 题中 131 题走默认权重。静态 40/60、不补位的最佳结果为 88.48%。等权 k=5 的前二十保护未触发。按预定主指标保留当前配置。开发组 MRR@10 从 0.7774 略降至 0.7759，继续观察。参数矩阵（本地 `reports/M5.6/20261217-122428-融合离线选型/summary.md`） · 交互演示（本地 `reports/M5.6/20261217-122428-融合离线选型/index.html`） |
| 沿用云端 Embedding 或混用历史索引 | 旧协议存在于历史阶段。现阶段要求问题和文档均在同一本机向量空间，避免授权、维度和模型修订错配。保留旧数据与模拟测试，不拼接或截断成共同维度 |
| 四路请求作为入库默认值 | 同机并发实验（本地 `reports/M5.5/20261217-114723-本机并发对照/summary.md`）双路 13.63、四路 13.84 段/秒，边际收益有限。沿用单实例两路请求。多实例及整机峰值未测 |
| 默认 Docling 处理 Word | 工具对照（本地 `reports/M5/20261216-182202-解析工具对照/summary.md`）中一份 DOCX 的部分输出缺定位并漏截图数值，受限 OOXML 加 OCR 能直接定位。样本仅一份，Docling 仍是可选对照 |
| 候选内抽取式摘要（本地 `reports/M6/20261217-131023-E6分层导航/summary.md`） | 文档、再加章节的证据 Recall@5 分别为 86.23%、82.70%，低于 89.93% |
| 全授权范围的文档和章节向量（本地 `reports/M6/20261217-132056-E6分层语义召回/summary.md`） | 两级都加时找回 1/3 组缺失证据，但前五降至 84.55%，还增加数据库计算 |
| 更短的切块或加入重叠（本地 `reports/M6/20261217-130657-E1与E2切块对照/summary.md`） | 四组前五均为 89.93%，短文为主，无法推断长文收益 |
| 默认开启本机精排（本地 `reports/M6/20261217-131157-E6本机精排/summary.md`） | 前五达 95.49%，15 题改善、4 题退步。完整 HTTP P95 从 262.0 到 2718.4 ms，保留按需开启 |

<a id="next"></a>

## 8. 下一阶段计划与验收标准

**M8 桌面改版已接入。** 全面验收待开展，按[开发文档第 13 章](项目设计/企业会议与文档知识库-开发文档-v1.0.md#delivery)执行，本轮不提前启动。

1. 沿用新版桌面操作，全面验收时再用真实模型复测上传、连续问答和原文回查。
2. 核对评测入口。当前 [Makefile](Makefile) 使用 M7.6。[检索阶段](tests/office_source.py)已列 M8，[云端问答](tests/office_judge.py)的 `RUN_IDS` 尚无 M8，[送判原句采集](tests/office_collect.py)同时识别 M7.5 和 M7.6，仍需接入 M8。仅改阶段名会漏测云端问答和证据。
3. 接入后先用开发组核实调用、计量与候选，再跑累计、办公、规模与专项。全量比较沿用 M7 完整基线（本地 `reports/M7/20261217-172810-办公集与规模/summary.md`），保留 319/320 的执行分母。M7.5 的 26 道定向题单列，内部留出 80 题仍只做离线完整性检查。
4. 人工核实证据与结论是否一致，核对多余或遗漏依据、模糊 OCR 与服务异常等边界。有依据后才更新总体结论。工程可靠性扩展及展示材料另排。

## 9. 开发约束与受保护范围

- 仅在本项目工作，保留 V2 归档和旧版数据。仓库操作见 [AGENTS.md](AGENTS.md)。所有 Python 操作含临时脚本都用 Miniconda `localrag`。有 `.codegraph/` 时，理解或跨文件定位代码先调用 CodeGraph，传项目绝对路径。不要自行建索引。
- 不改 [baseline-v1](项目设计/tests/baseline/README.md) 原件、断言和摘要，保留 `tests/baseline` 相对软链接。不改 [office-v1](evaluation/office_v1/README.md) 数据、计分器、说明和摘要。保留 [PARSE](evaluation/parse/README.md) 冻结样本与旧报告。新用例独立追加。不得把标注、题号、证据或审计资料喂入应用、索引或模型。
- 只用开发组调参。固定组只验收，规模档只作规模对照。80 道内部留出仅供离线完整性检查。银行工作簿不入库，银行 PDF 导入与办公效果分报。
- 权限与版本校验覆盖召回、缓存、阅读、引用、下载和推送。待复核资料不得向量化、检索或支持结论。不得绕过 `access.py`、`index_checks.py`、`query_evidence.py`。变更解析语义需更新解析版本，旧检查点必须失效。已应用 SQL 迁移有摘要校验，结构变化追加迁移。
- 所选云端模型处理当前权限内的问题和所需原句，精排独立设置。本地保存检查点，不启用外部追踪。所有模型 HTTP 请求统一计量，账单、标价估算、未知量和 OCR 成本分开。不要输出 `.env`、密钥、正文或上游完整错误。遵循[成本说明](evaluation/模型用量与成本.md)和[日志规范](Logs/README.md)。

## 10. Git、文件状态与回滚

V3 的 `main` 以重构项目为根提交。旧版归档分支 `V2.0.0` 保留于 `3edef0e13c65c4e285a1e3ce9d5147bff7bf229c`。恢复旧版时请使用独立工作目录，避免覆盖当前数据。

以下为建立 V3 代码线之前的本机记录。M7 开工前备份为 `.local/backups/20261217-1634-before-m7/source.tar.gz`。逐文件复核 M6.1 源码（本地 `reports/M6.1/20261217-162142-M6.1里程碑/fingerprints.sha256`） 的 324 项与报告（本地 `reports/M6.1/20261217-162142-M6.1里程碑/reports.sha256`）的 580 项，均无差异。

M7.5 开工前的源码存放于 `.local/backups/20261217-180313-before-m75/source.tar.gz`。归档的 355 项与上次源码摘要一致。M7.5 发布时的源码（本地 `reports/M7.5/20261217-183718-M7.5联调汇总/fingerprints.sha256`）、改动范围（本地 `reports/M7.5/20261217-183718-M7.5联调汇总/changes.json`）及报告（本地 `reports/M7.5/20261217-183718-M7.5联调汇总/reports.sha256`）可核对。发布后仅修订了交接、开发约定与当日日志，原版三份文档保存在 `.local/backups/20261217-2141-m75-docs/`。本轮未变更数据库结构、向量修订或解析版本。需要回退时先保存当前数据，在独立位置核对 0.7.0 源码与原件，注意新版 TXT 元数据及会话范围的兼容性。

上版清单见 M7 源码（本地 `reports/M7/20261217-173841-M7里程碑/fingerprints.sha256`）、改动范围（本地 `reports/M7/20261217-173841-M7里程碑/changes.json`）和评测结果（本地 `reports/M7/20261217-173841-M7里程碑/reports.sha256`）。切换前私有备份位于 `.local/backups/20261217-173849-before-070/`。其中 `database.dump` 是应用数据库归档，`private.tar.gz` 含原件目录与本机配置。仅本机当前账户可读，严禁作为报告附件或提交到源码。已检查归档目录与摘要。需要回滚时应停止写入，先保留升级后的新数据，在隔离位置匹配恢复旧源码、配置、原件和数据库，再检查版本绑定、用量、API 与 Worker。完整还原演练已按用户要求后排。
