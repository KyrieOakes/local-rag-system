# API Design

本机使用 Splash 时，RAG API 地址为 `http://127.0.0.1:8001`。通用示例沿用 `http://127.0.0.1:8000`。

除 SSE 外，响应均为 JSON。应用会在响应中返回 `X-Request-ID`；客户端也可传入不超过 128 字符的 `X-Request-ID`，该值同时用于会话 exchange 的 `turn_id` 幂等键。

如果 `APP_API_KEY` 非空，除 `/`、`/health` 和不带 `provider` 的 `/health/ready` 外的端点都需要：

```http
X-API-Key: <APP_API_KEY>
```

## 1. Health

### `GET /`

进程信息：

```json
{"message": "Local RAG System 正在运行"}
```

### `GET /health`

只检查应用进程，不访问外部依赖：

```json
{"status": "ok"}
```

### `GET /health/ready`

检查 Qdrant、默认回答模型和 Embedding 模型。模型检查读取各自的 `/models`，核对 `data[].id`，不发推理请求。本机回环地址直接连接。桌面端用 `GET /health/ready?provider=local` 或 `?provider=cloud` 指定本次要检查的回答模型，返回对应模型 ID 和回环端口。远程地址的端口为 `null`。带参数的检查遵循应用鉴权，非法取值返回 422。

全部可达时返回 200：

```json
{
  "status": "ready",
  "dependencies": {
    "qdrant": {"status": "ok"},
    "llm": {"status": "ok"},
    "embedding": {"status": "ok"}
  }
}
```

任一依赖不可用时返回 503。失败项含安全的原因码 `reason`，发生异常时保留类型 `error`。不返回异常正文、URL、路径或密钥。以下为不带参数的响应。

```json
{
  "status": "not_ready",
  "dependencies": {
    "qdrant": {"status": "unavailable", "error": "ResponseHandlingException", "reason": "unreachable"},
    "llm": {"status": "ok"},
    "embedding": {"status": "ok"}
  }
}
```

例如，选择本地回答时，Embedding 端口拒绝连接的响应项如下。

```json
{"status":"unavailable","error":"URLError","reason":"connection_refused","model":"text-embedding-qwen3-embedding-4b","port":1234}
```

另有 `timeout`、`unauthorized`、`wrong_endpoint`、`invalid_response`、`http_error`、`rate_limited`、`model_missing` 和 `not_configured`。其中 `model_missing` 表示模型列表有效，但没有配置的 ID。

## 2. Documents

支持 `.pdf`、`.txt`、`.md`、`.markdown`、`.docx`。默认单文件硬上限由 `UPLOAD_MAX_BYTES` 控制，默认 25 MiB。

### `POST /documents/upload`

`multipart/form-data`：

```text
file=<binary>
```

成功 200：

```json
{
  "status": "indexed",
  "filename": "guide.md",
  "source": "guide.md",
  "document_id": "0de2d27e-...",
  "chunks": 12,
  "change_type": "new",
  "cleanup_pending": false
}
```

单文件上传按 NFC 规范化的文件名确定身份。返回值另含 `version_id` 和 `batch_id`。默认 `expected_version=new`，同名且内容和管线配置相同时返回 `up_to_date`。已有不同内容时响应 409，只有在表单里传入当前 `expected_version` 才会替换。响应不暴露服务端存储路径。

`cleanup_pending=true` 表示新版本已经激活，但旧版本清理失败并留在 SQLite 持久化队列等待下次幂等重试；此时不会回滚已经激活的新版本。

错误：

| 状态码 | 场景 |
|---:|---|
| 400 | 扩展名不支持、PDF/DOCX/UTF-8 内容校验失败 |
| 413 | 超过上传字节上限 |
| 500 | 保存或摄取内部失败；临时文件会尝试清理 |

### `POST /documents/upload-batch`

同一个 `files` 字段传多个文件。旧客户端可只传 `files`；文件夹客户端同时按相同顺序重复传递 `relative_paths`：

```text
files=<binary README.md>
relative_paths=project/backend/README.md
files=<binary README.md>
relative_paths=project/frontend/README.md
```

`relative_paths` 如果出现，数量必须与 `files` 完全相同，否则返回 400。每个路径必须是 NFC 规范化后的安全相对路径，末段必须与对应 `UploadFile.filename` 一致。绝对路径、`..`、驱动器前缀、空路径段、过长或过深路径会被逐文件拒绝。逻辑路径只用于 source/身份，服务端存储仍使用 `data/raw` 下的 UUID 文件。

可选的 `expected_versions` 和 `copy_sources` 都与 `files` 逐项对齐。前者为 `new` 或用户确认的旧版本编号。后者为 `-` 或另存时的同目录同格式原始逻辑路径，用于复用相同内容。另存时 multipart 文件名必须与目标路径末段一致。不同内容的旧版本默认保留。路径冲突返回单项 `status=error` 和 `code=conflict`。

浏览器将一次操作拆成多次请求时发送相同的 UUID `batch_id`、从零开始的 `offset` 和整个操作的 `total`。每段位置互不重叠。结果按提交顺序返回，允许部分成功。若批次记录写入失败则 `batch_id` 为空，已激活的文件仍保留。


```json
{
  "batch_id": "fd5f8097-acde-4cfe-a7d3-e2963a591f6a",
  "results": [
    {
      "status": "indexed",
      "version_id": "1df0...",
      "document_id": "0de2d27e-...",
      "filename": "project/backend/README.md",
      "source": "project/backend/README.md",
      "chunks": 12
    },
    {
      "filename": "fake.pdf",
      "status": "error",
      "error": "Invalid PDF content"
    }
  ]
}
```

批量端点用逐文件 `status` 表示路径、格式、大小、内容或摄取失败，因此有效 multipart 请求通常返回 200。结果顺序与请求文件顺序一致。前端会过滤不支持的文件，重名路径先供用户选择。后端会独立校验并拒绝同一请求内仍重复的目标路径。

服务端以 `UPLOAD_INGESTION_CONCURRENCY` 限制一个请求内的并行文档数，并以进程级 `EMBEDDING_MAX_CONCURRENCY` 限制所有上传共享的 embedding HTTP 并发；这两个值不是无界线程数。

### `GET /documents`

```json
[
  {
    "document_id": "0de2d27e-...",
    "source": "guide.md",
    "file_type": ".md",
    "chunks": 12
  }
]
```

旧索引没有稳定 ID 时，`document_id` 可能为 `null`。当前登记项另有 `version_id` 和 `origin`（`upload` 或 `directory`）。仅可批量操作能核对版本的项目。

列表先显示手动上传的文件。按最近一次有效上传的批次从新到旧排列，同批保留提交顺序，即使分段请求乱序完成也沿用原顺序。再次上传相同版本时，文件只显示一次，并移到最近一次上传的位置。每个集合为问答保留最近 32 批回执。列表顺序单独保存，回执过期不会删除文件或改变已记录的顺序。

升级时从仍有效的回执恢复顺序。没有排序记录的上传文件使用登记时间，仅在时间确实更晚时排到已知批次前。同一秒内无法分辨的旧文件按 `source`、`document_id` 保持稳定顺序。目录扫描项和无法核对登记信息的旧索引项最后按原索引顺序返回。

### `POST /documents/delete-batch`

请求提供 1 至 100 个不重复的 UUID 及预期版本。多传路径、缺少版本或 ID 重复时返回 422，整批不执行。

```json
{"documents":[{"document_id":"230a6c86-f818-5d0c-9323-0fb80c67145c","version_id":"v1"}]}
```

服务端在生命周期锁内逐项核对。响应示例为已更新的文件。

```json
{"results":[{"document_id":"230a6c86-f818-5d0c-9323-0fb80c67145c","status":"changed","error":"文档已更新，已保留新版。请刷新后重新选择。"}]}
```

`deleted` 表示移除成功，`not_found` 表示已不存在，`error` 表示本项失败。目录扫描项保留外部原件。状态逐项返回，不保证整批回滚。

### `GET /documents/{document_id}/content`

以文档列表中的 UUID 读取当前集合的登记原件。沿用全局 `X-API-Key` 设置。路径、文件名或旧版无版本记录均不能代替编号。

```http
GET /documents/230a6c86-f818-5d0c-9323-0fb80c67145c/content HTTP/1.1
```

成功时返回文件字节。PDF 和 DOCX 可附加 `?as_text=true` 提取 UTF-8 纯文本，PDF 按原页码分隔有文字的页面。

```http
HTTP/1.1 200 OK
Content-Type: text/markdown; charset=utf-8
Content-Disposition: attachment; filename*=UTF-8''transcript.md
Cache-Control: private, no-store
X-Content-Type-Options: nosniff

## 发言 0 · 说话人 1
```

未登记或不可读取返回 404，文件与索引不一致或读取期间版本变化返回 409，超出 `UPLOAD_MAX_BYTES` 返回 413，格式不符返回 415。无效 UUID 或无法提取文字返回 422。原件预览不需要调用模型。

### `DELETE /documents/{identifier}`

新客户端应传 `document_id`。为兼容旧客户端，也可以传 source，但只有唯一匹配时才删除。

成功 200：

```json
{
  "document_id": "0de2d27e-...",
  "source": "guide.md",
  "deleted_chunks": 12,
  "file_deleted": true,
  "state_deleted": true,
  "status": "deleted"
}
```

错误：

| 状态码 | 场景 |
|---:|---|
| 404 | 没有对应文档 |
| 409 | 同一个 source 对应多个候选，必须改用 `document_id` |
| 500 | Qdrant、注册表或文件操作异常 |

409 响应只给出候选的 ID/source，不暴露内部存储路径；客户端不应自动任选一个。

## 3. RAG

### `GET /rag/model`

读取服务当前配置的回答模型，沿用 `X-API-Key` 鉴权。请求无需参数，不调用推理服务。成功时只返回提供方和模型 ID。

```json
{"provider":"local","model":"local/UD-Q4_K_M"}
```

当 `LLM_PROVIDER=cloud` 时，`provider` 为 `cloud`，`model` 为 `CLOUD_LLM_MODEL`。本地别名只用于前端显示。依赖可用性由 `GET /health/ready` 单独检查。

### `GET /rag/models`

按后端启动配置返回默认提供方和两个可选项。接口沿用应用鉴权，不探测服务，不返回密钥或端点地址。示例为 200 响应。

```json
{
  "default": "local",
  "options": [
    {"provider":"local","model":"local/UD-Q4_K_M","remote":false,"issue":null},
    {"provider":"cloud","model":"deepseek-v4-flash","remote":true,"issue":null}
  ]
}
```

`remote` 仅在本地配置指向回环地址时为假。`issue` 为配置缺失提示，有提示的选项不可选。主动指定未配置的提供方时返回 422，包括建立 SSE 前的校验。客户端不能提交任意端点、密钥或模型名来覆盖后端配置。

### 请求模型

```json
{
  "question": "How does the ingestion pipeline avoid data loss?",
  "provider": "local",
  "conversation_id": "conversation-1",
  "history": [
    {"role": "user", "content": "Tell me about ingestion."},
    {"role": "assistant", "content": "It is versioned."}
  ],
  "force_rag": false
}
```

约束：

| 字段 | 约束 |
|---|---|
| `question` | 必填，1–20000 字符 |
| `provider` | 可选，`local` 或 `cloud`，仅本次请求生效。省略或为 `null` 时使用 `LLM_PROVIDER` |
| `conversation_id` | 可空；1–64 位 `[A-Za-z0-9_-]` |
| `history` | 最多 100 条 |
| `history[].role` | `user` 或 `assistant` |
| `history[].content` | 最大 100000 字符 |
| `force_rag` | 默认 `false` |
| `upload_batch_id` | 可选。上传结果的批次 UUID 或系统恢复的 `legacy-` 编号，按当前集合校验 |
| `allow_remote_upload` | 严格布尔值，默认 `false`。仅允许本轮使用云端判断普通上传追问意图、解读相关片段和归纳核过的要点 |
| `allow_remote_fields` | 严格布尔值，默认 `false`。仅允许本轮将单份资料整理任务的相关问题和原文交给云端模型，包括选定文件后的解读 |
| `feedback` | 可选。提交当前会话的 `session_id`、`revision` 和 `option_id`，用于回答待确认的问题 |

`history` 不是服务端长期记忆的替代品，只用于并行请求、连接中断和旧版本遗留状态下的浏览器尾部对账。

### `POST /rag/query`

成功 200：

```json
{
  "question": "How does the ingestion pipeline avoid data loss?",
  "answer": "It writes a new version before deleting the old one...",
  "sources": [
    {
      "content": "...",
      "source": "architecture.md",
      "file_name": "architecture.md",
      "file_path": "docs/architecture.md",
      "chunk_index": 3,
      "page": null,
      "score": 0.83
    }
  ],
  "conversation_id": "conversation-1",
  "routing": "rag",
  "conversation_persisted": true
}
```

`routing`：

| 值 | 行为 |
|---|---|
| `greeting` | Layer 0 固定快速回复，无检索 |
| `direct` | Layer 1 直接回答，无检索 |
| `rag` | 常规检索和回答，`force_rag` 对普通问题强制检索 |
| `uploads` | 在本地核对上传记录、文件列表和需要补充的编号 |
| `upload_count` | 本机核对整批数量，含失败、待完成、不可用提示，不读取正文 |
| `upload_summary` | 按上传顺序分组，每轮最多解读 24 个可用版本，长文标明取样 |
| `upload_question` | 基于指定批次、编号或核实过的线索回答。文件名有多个匹配时先选编号 |
| `upload_clarify` | 等待确认候选文件。只返回标题等元数据，`sources` 为空 |
| `upload_end` | 取消、超过确认次数或没有匹配的文件 |
| `upload_form_clarify` | 等待确认一份资料，`action=CLARIFY`，`sources` 为空 |
| `upload_form_locate` | 已定位文件并核对版本，尚未整理内容 |
| `upload_form_fields` | 按所需栏目返回可核对的字段和出处 |
| `upload_form_partial` | 仅能整理部分字段，`action=PARTIAL`，正文说明限制 |
| `upload_form_answer` | 在选定版本内问答或概括，`action` 为 `ANSWER` 或 `PARTIAL` |
| `upload_form_empty` | 已定位文件，但无法读取、缺少所需授权或没有可核对的依据 |
| `upload_form_end` | 取消、无法确定文件或选定版本已失效，`action` 为 `CANCELLED` 或 `INSUFFICIENT` |

`sources[].score` 是当前 dense、BM25、RRF/DBSF 或 Rerank 策略的最终排序分数，不保证跨策略同量纲。客户端只应在相同策略与配置内比较，不应使用一个固定阈值解释所有分数。

错误：

| 状态码 | 场景 |
|---:|---|
| 409 | 选择已过期、跨会话提交或候选版本失效 |
| 413 | 当前问题无法装入配置的上下文窗口 |
| 422 | 请求模型校验失败 |
| 500 | 查询链路失败；响应不暴露内部异常 |

### 上传问答

两种问答接口都接受以下请求。未指定批次时，明确的最近上传问题按集合选择最新记录，简短追问使用服务端保存的上传批次和编号。兼容早期版本时，最多跨过两轮仍在追问该批的普通检索回复，仅使用更早的上传引用定位文件。换话题、中断或无有效批次时停止回溯。有效澄清反馈优先。客户端提供的 `history` 文本不能指定文件。上传问答的范围即使在强制检索模式下也保持不变。

```json
{"question":"我刚上传了什么文件？","conversation_id":"example"}
```

清单响应示意，仅列出关键字段。`content` 为空的条目只用于打开对应版本，不展示为引文。

```json
{"routing":"uploads","answer":"这次上传的是《甲/纪要.md》。","conversation_id":"example","sources":[{"source":"甲/纪要.md","content":"","document_id":"230a6c86-f818-5d0c-9323-0fb80c67145c","version_id":"v1","upload_batch_id":"fd5f8097-acde-4cfe-a7d3-e2963a591f6a","upload_position":1,"upload_unchanged":false}]}
```

用户明确选择使用云端解读时可发起下列追问。

```json
{"question":"帮我总结一下","conversation_id":"example","allow_remote_upload":true}
```

解读响应中的 `sources` 另含 `quote`、`content` 和 `evidence_id`。`upload_position` 从 1 开始，按整个上传操作的原顺序计数。一个文件可有多条依据，不生成检索分数。读取失败或版本变化时不改查全库。使用本地模型可直接解读。配置云端模型但本轮未授权普通上传解读时，可展示标明出处的本机摘录。SSE 增加 `uploads` 或 `reading` 进度阶段，之后复用 `routing`、`token`、`sources` 和 `done` 事件。

#### 多文件与追问

批次清单最多展示 12 份。整批解读按原编号分页，超过 24 份可在同一会话紧接着回复「继续」。出现未完成或失效项时会提示，可用文件的编号保持不变。以下示例仅列关键字段。

```json
{"question":"就这几份吗？","conversation_id":"example"}
```

```json
{"routing":"upload_count","answer":"这次上传一共 5 份。","conversation_id":"example","conversation_persisted":true}
```

```json
{"question":"所以我主要改进了什么？","conversation_id":"example","allow_remote_upload":true}
```

```json
{"routing":"upload_question","answer":"〔2〕导入前可以核对文件路径。\n\n〔1〕支持按项目找回历史对话。","sources":[{"source":"导入.md","upload_position":2,"claim_index":0,"quote":"导入前可以核对文件路径。"},{"source":"会话.md","upload_position":1,"claim_index":1,"quote":"支持按项目找回历史对话。"}]}
```

- `claim_index` 从 0 开始，指向以两个换行分隔的段落，包含开头概括和分组标题的位置。段落可以按主题重排。`upload_position` 始终指向原上传编号，恢复单份、打开原件时仍核对 ID 和版本。
- `sources[].upload_has_more` 为 `true` 表示还有下一页。只含上传信息、`content` 为空的条目用于保持选择范围，不能当作支持结论的引文。整批摘要在文本末尾附文件清单，页面以可展开列表呈现。
- 批量解读在 `status` 事件的 `metadata.completed_files` 和 `metadata.total_files` 中报告处理进度。处理完成的文件也可能缺少依据，进度不代表已成功生成同等数量的答案。
- 核对数量不需要云端。模糊追问在本轮允许时可能用到问题和候选文件名。模型只能提出当前有效范围内的编号。读取原文后先逐项核对引文、数值和限定条件，再将通过核对的要点归纳。未通过的草稿不作为 `token` 流出。

#### 按资料类型缩小范围

用户可以直接说“最近几篇开发日志都写了些什么”。系统在当前集合的最近上传批次中识别 `DevLog` 等名称，按上传顺序概括各个匹配的有效版本。名称和主题筛选限定本次处理范围，文件名本身不能证明正文结论。第一项来源的 `upload_scope` 记录范围内的原始上传编号。换话题、明确重选批次或版本失效后不再沿用。

明确的月份或日期可筛选日志文件名。结果只覆盖一个匹配批次，文件名日期不能证明实际上传时间。按个人开发回顾推测日志或建议较早批次时，先通过 `upload_clarify` 确认再解读。指定 `upload_batch_id` 或明确要求刚上传的一批时不切换批次。

如果用户只想找一篇，且标题线索指向两篇，返回文件选择卡片。下例是虚构资料。

```json
{"question":"那篇讲上传的开发日志写了啥？","conversation_id":"recall"}
```

响应摘录

```json
{
  "action": "CLARIFY",
  "routing": "upload_clarify",
  "sources": [],
  "clarification": {
    "kind": "documents",
    "session_id": "doc1",
    "revision": 1,
    "question": "最近这批里有 2 份和“上传”相关的开发日志。你指的是哪一份？",
    "allow_all": true,
    "local_only": false,
    "options": [
      {"option_id":"1","position":2,"label":"批量导入","source":"DevLog-2026-08-09-批量导入.md"},
      {"option_id":"2","position":3,"label":"上传问答","source":"DevLog-2026-08-09-上传问答.md"}
    ]
  }
}
```

选择第二项。本轮允许云端解读时才传 `allow_remote_upload: true`。

```json
{"question":"第二个","conversation_id":"recall","allow_remote_upload":true,"feedback":{"session_id":"doc1","revision":1,"option_id":"2"}}
```

- `option_id` 仅在当前卡片上有效。这里第二项对应 `upload_position=3`。前端也可以只发送原会话和“第二个”或补充线索。服务端重新核验集合、批次、选项和版本。旧卡片、跨会话或文件被替换时，同步接口返回 409，流式返回 `phase=clarification` 的 `error` 事件。
- `all` 限 `allow_all=true` 时选择卡片上全部候选。`none` 和 `cancel` 结束查找。试探性线索可以缩小范围，最多追问两轮。超过 24 个待选项时先显示清单，提示补主题或原上传编号。
- `local_only=true` 表示坚持本地处理。云端授权按本轮判断，首次提问时的许可不会自动授权下一次解读。核对数量、仅列标题和确认前的文件筛选无需读取正文。
- 确认范围后，有核验过的回答才返回 `ANSWER`。缺少证据、只有原文预览或超过追问上限时返回 `INSUFFICIENT`。取消时返回 `CANCELLED`。多文件中有些未能核实时，应结合逐项提示和实际引文判断覆盖面。
- `status` 的 `scope` 步骤给出本次判断的 `detail` 和 `metadata.candidate_count`。文件确认另含 `metadata.needs_confirmation`。有待选项时不进入 `reading`。确认卡片由 `clarification` 事件传递，最终动作在 `done.action`。

#### 找到一份资料，按字段整理或继续提问

同步和流式接口都接受这类请求。未限定批次时，可以跨批次查找当前集合内仍有效的手动上传文件，包括回执已过期的文件。指定 `upload_batch_id` 或明确说“刚上传的”时只查对应批次。文件名相同时可写完整相对路径。指定的文件找不到时不会换用近似文件。

```json
{"question":"请按字段整理我之前上传的合同里的甲方、乙方和合同金额。","conversation_id":"contract"}
```

服务端在本机按文件名和必要的文字样本筛选，样本只用于定位。存在多个匹配或唯一候选仍不确定时，请用户确认。候选超过 24 份时提示补充文件名或文件夹。以下是待确认响应的部分字段。

```json
{
  "routing":"upload_form_clarify",
  "action":"CLARIFY",
  "sources":[],
  "clarification":{
    "kind":"documents","session_id":"form1","revision":1,
    "question":"我找到了 2 份可能相关的合同。你想用哪一份填表？",
    "private_read":true,"allow_all":false,"local_only":false,
    "options":[
      {"option_id":"1","position":1,"label":"展会/场地合同.txt","source":"展会/场地合同.txt"},
      {"option_id":"2","position":2,"label":"年会/场地合同.txt","source":"年会/场地合同.txt"}
    ]
  }
}
```

这种卡片的 `position` 从 1 开始，只表示当前卡片顺序。用最新卡片的 `option_id` 选择一份，也可在同一会话回复“第一个”或补充线索。最多确认两轮，仍不确定就结束，不默认选第一份，也不合并候选。旧选择返回 409 或流式 `phase=clarification` 错误。

```json
{"question":"第一个","conversation_id":"contract","feedback":{"session_id":"form1","revision":1,"option_id":"1"},"allow_remote_fields":false}
```

- `private_read=true` 的确认和后续提问均需逐轮判断 `allow_remote_fields`。首次提问的许可、普通上传的 `allow_remote_upload` 和工作台的 `allow_remote` 均不能代替本轮许可。`local_only=true` 时只在本机处理。配置云端模型且未授权时，仍可用本地规则整理可读字段，需要模型解读的问题会提示缺少授权。
- 返回的字段按栏目分段。每条引文含 `document_id`、`version_id`、`source`、`quote`、`content`、`evidence_id` 和 `claim_index`。开头说明占第 0 段，第一组字段从第 1 段开始。可定位的 PDF 页码 `page` 从 0 开始。仅用于打开原件的空 `content` 不充当引文。
- 只读到部分内容、部分字段无法核验或解读只能保留摘录时，检查同步响应的 `action=PARTIAL` 或流式 `done.action=PARTIAL`。客户端应保留已核实的内容及限制说明。没有可核实内容时返回 `INSUFFICIENT`。
- 同一会话可以接着说“只看合同金额”“全部详细信息”或追问具体条款。服务端复核选定版本，原件更新或删除后提示重新指定。换文件或换话题后停止沿用原范围。整理请求超过 600 字时会提示缩短请求。

### `POST /rag/query/stream`

响应类型：`text/event-stream`。

每个事件都使用 JSON 编码的 `data`，包括 token 字符串：

```text
event: routing
data: {"routing":"rag","conversation_id":"conversation-1"}

event: status
data: {"phase":"routing","state":"running","message":"Analyzing intent and rewriting the query…"}

event: status
data: {"phase":"retrieval","state":"completed","message":"Knowledge-base search complete","elapsed_ms":214,"detail":"20 candidates retrieved","metadata":{"retrieved_candidates":20}}

event: token
data: "It writes"

event: sources
data: [{"content":"...","source":"architecture.md","score":0.83}]

event: done
data: {"elapsed_ms":4821,"conversation_persisted":true}
```

状态 `state` 为 `running`、`completed`、`skipped` 或非致命的 `warning`。phase 按真实执行顺序可能为：

- `memory`：恢复服务端摘要、待压缩完整轮次、近期消息并与客户端尾部对账；
- `routing`：意图识别、RAG gate 和 query rewrite；
- `scope`、`uploads`、`reading` 分别报告范围确认、上传记录核对和原文解读或字段整理进度。
- `retrieval`：dense/BM25/hybrid 检索；
- `rerank`：可选精排，候选不足时为 `skipped`；
- `context`：统一历史/文档/token 预算；
- `generation`：LLM token 生成；
- `responding`：无需 RAG 的直接响应；
- `finalizing`：附加来源并等待会话 exchange 与 memory job 同事务保存；trace 另行异步写入。

`completed` 通常携带实测 `elapsed_ms`；`detail` 和 `metadata` 提供候选数、Rerank 输入输出、上下文 token、完整 pending/recent turn 数、摘要 revision/token 和最终总耗时。客户端不应伪造阶段完成状态。

答案生成完成但 SQLite 保存失败时不会发送 `error`，因为答案本身仍然有效。服务端发送 `finalizing` 的 `state=warning`，并以 `done.conversation_persisted=false` 结束；客户端应保留答案、提示用户复制或重试，并避免把未落库状态伪装成已保存。

流中错误：

```text
event: error
data: {
  "message": "Unable to retrieve relevant documents.",
  "phase": "retrieval",
  "conversation_id": "conversation-1"
}

event: done
data: {}
```

错误 phase：

- `context`
- `routing`
- `retrieval`
- `rerank`
- `generation`

失败路径不会再发送正常 `sources`，也不会把已经输出的部分 token 保存为完整回答。客户端断开触发取消时同样不保存。

## 4. Conversations

### `GET /conversations`

按最近更新时间倒序：

```json
[
  {
    "id": "conversation-1",
    "title": "How does ingestion work?",
    "created_at": 1785450000.0,
    "updated_at": 1785450010.0,
    "message_count": 2
  }
]
```

同题对话可通过两个可选字段区分。缺少有效依据时省略字段，旧客户端可以继续展示标题。

- `last_source_group` 是最后一条回复所有已存引文共同指向的项目名或会议名。仅用于辨认历史。最近一轮换了话题、引用分属多组或只来自单独文件时均不补写。旧版本材料能否打开仍由原文接口判断。
- `awaiting_choice` 在当前集合最后一轮有待确认的文件，或已启用主动澄清且有待选会议、项目时返回 `true`。会话列表不展示候选名。
- 只读 SQLite。按会话与最后一条消息限定任务，任务或来源元数据过大、不可解码时忽略相应提示。列表不返回原话、选项、文件路径、全文或任务对象。未添加新的全文搜索端点。

### `GET /conversations/{id}`

返回会话元数据和全部原始消息。assistant 消息可包含 `sources` 与 `routing`。当前待确认的消息还可包含 `clarification`，刷新后应使用最新卡片。单份资料整理的问答保存在本机会话，后续普通问答不把这组原始消息作为模型上下文。

不存在返回 404。

### `DELETE /conversations/{id}`

成功：

```json
{"ok": true, "deleted": "conversation-1"}
```

不存在返回 404。

## 5. 错误与安全约定

- 422 由 Pydantic/FastAPI 请求验证生成。
- 可操作的用户输入错误使用 400/409/413。
- 未预期异常向客户端返回稳定、泛化文本，细节写服务端日志。
- readiness 公开，便于 Docker/Kubernetes 探测；业务接口可由可选 API Key 保护。
- SSE 一旦发出响应头，后续错误必须通过 event 表达。
- `X-Request-ID` 用于关联服务端日志、阶段耗时和幂等会话写入。

## recovery

当服务启动时启用 MEMORY_RECOVERY_ENABLED 并识别出 memory_recovery 意图时，同步响应多一个 recovery 字段。流式接口在上下文准备阶段、首个 token 前发出一次同名事件，前端解析器可通过 onRecovery 接收。没有候选时 candidates 为空数组。以下为说明结构的模拟示例。

```json
{
  "query": {
    "original_query": "好像去年提到缓存，最后怎么处理的",
    "target": "怎么处理的",
    "known_clues": ["缓存"],
    "uncertain_clues": ["去年"],
    "exclusions": []
  },
  "rank_constant": 10,
  "ranked_chunks": 20,
  "candidates": [{
    "group_id": "vcsum:42",
    "group_type": "meeting",
    "group_name": "会议 42",
    "rank_score": 0.09090909090909091,
    "matched_clues": ["缓存"],
    "partial_clues": [],
    "conflicts": [],
    "evidence": [{
      "evidence_id": "example",
      "rank": 1,
      "source": "vcsum-42/transcript.md",
      "document_id": "doc-42",
      "version_id": "v1",
      "chunk_index": 4,
      "utterance": 3,
      "page": null,
      "content": "会上决定给热点数据加缓存。"
    }]
  }]
}
```

- query 含本轮输入中的原话。排除词不加入正向改写，模糊时间不用于硬过滤。请求结构没有新增可由模型或前端指定的 group_id。
- group_type 可取 meeting、project、document。rank_score 是组内独立证据的 1/(10+rank) 之和，rank 从 1 开始。分数只用于同次排序，不能当作概率。
- matched_clues 表示字面支持，partial_clues 表示中文近邻字对部分匹配，conflicts 记录明确否定或命中排除词的提示。每组 evidence 最多 3 条，保留原文与稳定引用标识。
- recovery 用于查看检索候选。它不进入已保存的聊天文本，不表示已确认项目，也不代表最终引用。SSE 可能在候选之后出现生成错误，仍要检查 error 和 done。最终来源只看 sources。普通响应不增加此字段。

## 模糊回忆与主动澄清

设置 `MEMORY_RECOVERY_ENABLED=true` 和 `ADAPTIVE_CLARIFICATION_ENABLED=true`，重启后端。第二个开关默认关闭。普通问答沿用原协议，比较和概括继续走原路由。 文件选择卡片独立于这两个开关。会议与项目的单一对象回忆会在作答前比较候选的明确线索、排除条件和可核实的原文差别。多个候选同样符合时优先询问，已说明具体对象时直接核查。展开 `scope` 可看到候选数和本次决定，分数仅作排序。

### 选择上一轮的候选

`POST /rag/query` 和 `POST /rag/query/stream` 共用请求体。示例中的会话和版本须替换为上一轮返回值。

```json
{
  "conversation_id": "abc",
  "question": "第二个",
  "feedback": {"session_id": "s1", "revision": 1, "option_id": "2"}
}
```

- 选项为当前任务内的字符串编号，控制按钮使用 `none`、`unsure`、`cancel`。客户端不能传组过滤条件。纯文本可以只发原会话 ID 和“第二个”“好像提到过缓存”等内容。
- 同步返回可选的 `action`、`recovery` 和 `clarification`。行动结果包括 ANSWER、CLARIFY、INSUFFICIENT、CANCELLED。RETRIEVE_MORE 是内部动作。每个任务最多追问两次、自动补检一次。
- 流式返回 routing、status、token，保存成功后才推送 recovery、可选的 clarification、sources、done。done 携带 action。错误以 error 终止，过期或跨会话选择在同步请求返回 409，在流式请求返回 phase 为 clarification 的 error。网络中断后先检查历史再重试。
- clarification 提供 session_id、revision、question、remaining_clarifications 和 options。每个选项包含 option_id、group_id、label、evidence。evidence 含 evidence_id、source、content 和可用的 utterance、page、chunk_index。会议发言编号与转录标题一致，页码和片段下标从零开始。
- `GET /conversations/{id}` 只在当前待确认的助手消息上返回 clarification。追问依据来自选项，最终依据来自 sources。后者新增可选 quote、group_id、utterance、evidence_id，quote 是 content 的连续子串。旧消息仍可按文件名渲染。
- 前端以中文显示步骤、进度和错误，保留模型标识、文件名和用户原文。当前标签页仅保存待确认的会话 ID，刷新后向服务端恢复选项。任务完成或新建会话后清除该引用。

### 回答与引用的对应关系

启用主动澄清后，`ANSWER` 可按问题复杂程度返回一到三段正文。每段由一个或多个原句支持。以下是一次请求和响应的部分字段，示例使用模拟文档。

```json
{"question":"我记得上次讨论过接口改造，最终采用什么方案，谁验收？"}
```

```json
{
  "action":"ANSWER",
  "answer":"接口改造采用异步队列。\n\n验收负责人是林青。",
  "sources":[
    {"claim_index":0,"source":"纪要.md","content":"接口改造最终采用异步队列。","quote":"最终采用异步队列","evidence_id":"a","group_id":"project-1"},
    {"claim_index":1,"source":"验收.md","content":"验收负责人是林青，已完成交接。","quote":"验收负责人是林青","evidence_id":"b","group_id":"project-1"}
  ]
}
```

`claim_index` 是按空行分段后从 0 开始的序号。多条来源可以指向同一段。同一规则适用于同步响应、流式 `sources` 和会话记录。客户端先拼接全部 token，再根据序号展示引用。明确索取原话、改写降级或旧记录可能没有序号，仍按列表显示所有依据。常规 RAG 响应无需提供该字段。

模型选中的原句须为送入本次判断的连续文本。编号越界、跨组或引用不实会停止回答。明确索取原话时保留原句。原句可信但转述重复照抄、引入新数字或颠倒否定关系时，可仅用问题和已核实的引文再组织一次回答。仍未通过核验时标明原文摘录或说明依据不足。字面规则无法覆盖所有语义变化。

## 评估记录

### `GET /evaluation/replays/{key}`

评估页按需读取[导出工具](../evaluation/README.md#评估页导出)准备的本机逐题记录。`key` 是前端汇总指定的 64 位小写十六进制 SHA-256。请求不接受服务器路径、集合名或查询文本，不调用模型。

下面是请求形式和缩略结构示意，省略其余题目与策略。示例仅用于说明字段。

```http
GET /evaluation/replays/{key} HTTP/1.1
Host: 127.0.0.1:8001
```

```json
{
  "run": "sample",
  "split": "test",
  "cases": [
    {
      "id": "example",
      "kind": "absent",
      "source": "project",
      "question": "这次例会的座位号是多少？",
      "facts": [],
      "trials": {
        "E+": {
          "success": true, "failure": null, "hit": false,
          "evidence": true, "correct": false, "linked": false,
          "actions": ["INSUFFICIENT"], "reason": "no_fact", "turns": [],
          "answer": "原文不足以确认。", "refs": [], "seconds": 1.2
        }
      }
    }
  ]
}
```

- `200` 返回经过摘要核对的 JSON 字节，`Cache-Control: private, no-store`，`X-Content-Type-Options: nosniff`。`turns` 通过当次选项和脚本规则重建。`refs` 包含相对来源、发言编号、原文片段、段落序号及匹配事实。
- `401` 表示已配置密钥但未提供正确的 `X-API-Key`。未配置密钥时，仅允许环回客户端，其他来源返回 `403`。请勿通过未鉴权的本机反向代理对外公开本服务。
- `404` 表示本机无文件、文件不可读或为符号链接。`409` 表示大于 3 MiB 或摘要不匹配。`422` 表示键格式错误。
- 原件与完整逐题数据保存在 Git 忽略目录。公开汇总不含题目、正确答案和引文。

## 第二组线索

`POST /rag/query` 和 `POST /rag/query/stream` 沿用相同的反馈结构。示意请求如下。

```json
{"conversation_id":"example","question":"记不清了","feedback":{"session_id":"example-task","revision":1,"option_id":"unsure"}}
```

首次返回的 `clarification.has_alternative` 表示是否能换线索。再次追问的响应节选如下。

```json
{"action":"CLARIFY","clarification":{"revision":2,"remaining_clarifications":0,"cue":"时间","has_alternative":false}}
```

按钮提交以当前 `session_id` 和 `revision` 为准。第二次仍无法确认则结束，失效按钮返回 409 或流式 error。

## 工作台目录与推荐

`GET /workspace` 按当前集合的有效版本返回 `revision` 和 `groups`。每组包含稳定 `id`、随资料变化的 `revision`、类型、主题词、节选、关联组编号、建议问题及带版本的文档列表。浏览器只持有逻辑名称。示意响应节选如下。

```json
{"revision":"0123456789abcdef12345678","groups":[{"id":"f123456789abcdef12345678","name":"收银","kind":"project","topics":["银行接口"]}]}
```

`POST /workspace/ideas` 只接受当前目录版本及 1 至 3 个组编号。服务端限本机回环地址和 local 提供商。云端模式或繁忙时返回空建议，前端使用目录结果。目录已变更返回 409。

```json
{"revision":"0123456789abcdef12345678","groups":["f123456789abcdef12345678"]}
```

```json
{"status":"ready","ideas":{"f123456789abcdef12345678":{"topic":"银行接口","question":"银行接口遇到哪些问题？"}}}
```

## 决策时间线与冲突核对

`POST /workspace/timeline` 接收 1 至 24 份不重复的文档及版本，合计上限 60 万字符。示例仅列关键字段。资料更新或移除时返回 409，超限时返回 413。所有原文都由服务端读取。

```json
{"documents":[{"document_id":"2656df2d-190b-41eb-99e1-ace254904020","version_id":"v1"}]}
```

```json
{"revision":"0123456789abcdef12345678","events":[{"id":"5ff061d785d0693dec00ddbb","date":"2026-03-28","date_basis":"2026-03-28","kind":"change","quote":"上线日期延期至2026年5月1日。","offset":21}],"conflicts":[],"revisions":[],"omitted":0}
```

`offset` 按服务端统一换行后的原文，以 Unicode 码位从 0 起算。`date` 可为空。`conflicts` 与 `revisions` 都携带 `field`、`id` 和 `options` 数组，选项包含事件 `id` 与提取的 `value`，已调整项额外提供 `current` 事件编号。`omitted` 是受展示上限影响而未列出的匹配数。

## 单篇阅读与可定位引用

`GET /documents/{document_id}/content` 新增可选 `version_id`。校验通过后通过 `X-Document-Version` 返回实际版本，旧引用与登记版本不符时返回 409。新回答的 `sources` 也携带可用的 `document_id` 和 `version_id`。

`POST /workspace/read` 接收问答 `question`、解释 `explain` 或要点 `summary`。仅接受一份文档，选区最多 1,600 字，问题和上次问题分别最多 420 字，`occurrence` 从 0 开始。远程模型须显式提交 `allow_remote=true`。

```json
{"document_id":"2656df2d-190b-41eb-99e1-ace254904020","version_id":"v1","intent":"explain","selection":"同步重试","occurrence":0}
```

```json
{"version_id":"v1","scope":"selection","status":"answered","items":[{"answer":"评审没有通过同步重试方案。","quote":"评审否决了同步重试方案。","offset":13}]}
```

`scope` 的可选值为 `selection`、`document` 和 `excerpts`，分别表示选区、全文和取样片段。`items[].answer` 是面向问题的正文，`quote` 保留可定位的原句，`offset` 是引文在规范化原文中从 0 开始的字符位置。普通解读按需给出一至三段，明确要求展开时最多五段。退回原文摘录的条目带 `excerpt=true`。找不到可核对的依据时返回 `insufficient` 和空列表。拒绝远程发送返回 403，选区或版本失效返回 409，模型异常返回 503。

整篇总结逐条核验。模型输出不完整或没有可定位的引文时，服务端复核版本后最多重试一次。已有原句时，校对只处理未通过的转述或大段照抄，保留其他条目。重新生成和校对共用一次补救机会。

## 生成会前、交接和周报草稿

`POST /workspace/brief` 接收文档编号与版本、当前时间线 `revision`、用途 `mode`，以及可选的关注点 `focus`、个人选择 `choices`、周报截止日 `week_ending`。`choices` 只接受当前冲突编号到对应选项编号的映射，无效或过时选择返回 409。服务端会重新读取资料并计算时间线，不能从浏览器提交结论或原文。示意请求和响应节选如下。

```json
{"documents":[{"document_id":"2656df2d-190b-41eb-99e1-ace254904020","version_id":"v1"}],"revision":"0123456789abcdef12345678","mode":"weekly","week_ending":"2026-03-28","choices":{},"focus":"试点","use_ai":false}
```

```json
{"title":"项目周报","period":{"start":"2026-03-22","end":"2026-03-28"},"sections":[{"title":"后续跟进","name":"actions","items":[{"kind":"task","origin":"quote","refs":["5ff061d785d0693dec00ddbb"],"text":"待办事项仍需跟进。"}]}],"fallback":false,"ai_count":0}
```

另有 `meeting` 和 `handover` 两种用途。周报仅使用指定日期及之前六天的记录，默认截至时间线最新记录。`refs` 关联原始时间线节点。`use_ai` 默认为真，非回环服务需明确允许 `allow_remote`。AI 不可用或改写全部未通过时 `fallback` 为真，人工主动选择原文整理时为假。

## 生成模型切换

桌面端从 `GET /rag/models` 选择提供方。在 `POST /rag/query`、`/rag/query/stream`、`/workspace/read`、`/workspace/brief` 和 `/workspace/ideas` 请求体里传同一个可选的 `provider`。只有本机回环模型可自动生成建议。选择不改变 `allow_remote_upload`、`allow_remote_fields` 和 `allow_remote` 的授权要求。启动器、后台摘要和其他标签页不受影响。检查所选模型用 `GET /health/ready?provider=local` 或 `?provider=cloud`。验证实际生成需另发虚构问题。

## 工作台场景验收

验收使用现有的 `/rag/query`、`/workspace`、`/workspace/ideas`、`/workspace/timeline`、`/workspace/read`、`/workspace/brief` 和文档读取接口。`#/evaluation` 的「V2 验收」读取构建时附带的 `workspace.json`，打开页面不会再次访问大模型。该页面只展示测试条件、检查结果、配置摘要与耗时。

## 会话中的项目记录核对

`POST /rag/query` 与 `POST /rag/query/stream` 的请求参数不变。开启主动澄清后，能唯一定位项目的部分中文日期与负责人问题可走 `project_lookup`。流式状态说明本次核对是否调用模型。返回 `ANSWER` 或 `INSUFFICIENT`，保留版本与原句。没有向量排名时 `recovery.ranked_chunks` 为 0，`candidates` 为空。浏览器传入的历史文字无权指定检索项目。

## 工作台首页的项目问题

`GET /workspace` 的项目组可包含 `project_question`。该字段是从本地可读取样本生成的提问建议，空字符串表示没有足够内容。建议只填入编辑框，需用户主动发送。`POST /workspace/read` 与 `POST /workspace/brief` 保留服务端远程授权检查。

## 项目选择对照

更新 `#/evaluation` 的静态快照为 schema 2。`pairs` 只记录两个指定虚构任务的编号、目标、首位候选和点选项目。缺失为 null，计入分母。没有新服务端端点，也没有附带云端响应文本。
